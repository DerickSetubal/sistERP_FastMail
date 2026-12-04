from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from sqlalchemy import create_engine, delete, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import BASE_DIR, Config
from fastmail.models import (
    AuditLog,
    Entrega,
    EntregaDigitalizacao,
    EntregaEvento,
    ListaItem,
    SacOcorrencia,
)

_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


class PurgeError(Exception):
    """Expected retention-purge safety or execution failure."""


def _validated_directory(value: str | Path, label: str) -> Path:
    path = Path(value)
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise PurgeError(f"Diretório {label} ausente ou não autorizado.")
    try:
        return path.resolve()
    except (OSError, RuntimeError) as exc:
        raise PurgeError(f"Diretório {label} não pode ser validado.") from exc


def _scan_file_path(upload_root: Path, relative_value: str) -> Path:
    relative = PurePosixPath(relative_value)
    if (
        "\\" in relative_value
        or len(relative.parts) < 3
        or relative.parts[:2] != ("uploads", "digitalizacoes")
        or any(part in {"", ".", ".."} for part in relative.parts)
        or any(
            part.endswith((".", " "))
            or ":" in part
            or any(character in part for character in '<>|"?*')
            or part.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
            for part in relative.parts
        )
    ):
        raise PurgeError("Registro de digitalização contém caminho inválido.")

    candidate = upload_root.joinpath(*relative.parts[2:])
    try:
        candidate.resolve(strict=False).relative_to(upload_root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise PurgeError("Arquivo de digitalização fora do diretório autorizado.") from exc

    current = upload_root
    for part in relative.parts[2:]:
        current = current / part
        if current.is_symlink():
            raise PurgeError("Arquivo de digitalização contém link simbólico.")
    return candidate


def _backup_candidates(directory: Path, cutoff: datetime) -> list[Path]:
    if directory.is_symlink() or not directory.is_dir():
        raise PurgeError("Diretório de backups ausente ou não autorizado.")
    root = _validated_directory(directory, "de backups")
    candidates = []
    try:
        for path in root.iterdir():
            if path.suffix.lower() != ".fmb":
                continue
            if path.is_symlink() or not path.is_file():
                raise PurgeError(
                    "O diretório de backups contém artefato não autorizado."
                )
            if datetime.fromtimestamp(path.stat().st_mtime) < cutoff:
                candidates.append(path)
    except OSError as exc:
        raise PurgeError("Diretório de backups não pode ser lido.") from exc
    return candidates


def _quarantine_files(upload_root: Path) -> tuple[Path, list[Path]]:
    quarantine = upload_root / ".retention-purge-quarantine"
    if not quarantine.exists():
        return quarantine, []
    if quarantine.is_symlink() or not quarantine.is_dir():
        raise PurgeError("Área de quarentena de expurgo inválida.")
    try:
        files = list(quarantine.iterdir())
    except OSError as exc:
        raise PurgeError("Área de quarentena não pode ser lida.") from exc
    if any(path.is_symlink() or not path.is_file() for path in files):
        raise PurgeError("Área de quarentena contém arquivos não autorizados.")
    return quarantine, files


def _stage_files(
    paths: list[Path], quarantine: Path
) -> list[tuple[Path, Path]]:
    staged: list[tuple[Path, Path]] = []
    unique_paths = list(dict.fromkeys(paths))
    if not unique_paths:
        return staged
    quarantine.mkdir(mode=0o700, exist_ok=True)
    if quarantine.is_symlink() or not quarantine.is_dir():
        raise PurgeError("Área de quarentena de expurgo inválida.")
    try:
        for original in unique_paths:
            if not original.exists():
                continue
            if original.is_symlink() or not original.is_file():
                raise PurgeError("Arquivo de digitalização não autorizado.")
            staged_path = quarantine / uuid.uuid4().hex
            os.replace(original, staged_path)
            staged.append((staged_path, original))
    except (OSError, PurgeError):
        if _restore_staged_files(staged):
            raise PurgeError(
                "Falha ao restaurar arquivo para a quarentena autorizada."
            )
        raise
    return staged


def _restore_staged_files(staged: list[tuple[Path, Path]]) -> int:
    errors = 0
    for staged_path, original in reversed(staged):
        try:
            if staged_path.exists() and not original.exists():
                original.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staged_path, original)
        except OSError:
            errors += 1
    return errors


def purge(
    database_url: str,
    uploads_dir: str | Path,
    backup_dir: str | Path | None = None,
    operational_days: int = 730,
    audit_days: int = 730,
    scan_days: int = 180,
    backup_days: int = 90,
    execute: bool = False,
) -> dict[str, int | str | bool]:
    if min(operational_days, audit_days, scan_days, backup_days) < 1:
        raise PurgeError("Os prazos de retenção devem ser positivos.")

    upload_root = _validated_directory(uploads_dir, "de digitalizações")
    now = datetime.now()
    operational_cutoff = now - timedelta(days=operational_days)
    audit_cutoff = now - timedelta(days=audit_days)
    scan_cutoff = now - timedelta(days=scan_days)
    backup_cutoff = now - timedelta(days=backup_days)
    backups = (
        _backup_candidates(Path(backup_dir), backup_cutoff)
        if backup_dir is not None
        else []
    )
    quarantine, pending_quarantine = _quarantine_files(upload_root)

    engine = None
    scan_paths: list[Path] = []
    file_errors = 0
    staged_files: list[tuple[Path, Path]] = []
    try:
        engine = create_engine(database_url)
        with Session(engine) as session:
            with session.begin():
                deliveries = session.execute(
                    select(Entrega.id, Entrega.destinatario_id).where(
                        Entrega.finalizado.is_(True),
                        func.coalesce(
                            Entrega.data_baixa, Entrega.data_movimento
                        ) < operational_cutoff.date(),
                    )
                ).all()
                delivery_ids = [row.id for row in deliveries]
                delivery_id_set = set(delivery_ids)

                stale_scan_query = (
                    select(EntregaDigitalizacao)
                    .join(Entrega)
                    .where(
                        or_(
                            EntregaDigitalizacao.entrega_id.in_(delivery_ids)
                            if delivery_ids
                            else False,
                            (
                                Entrega.finalizado.is_(True)
                                & (
                                    func.coalesce(
                                        Entrega.data_baixa,
                                        Entrega.data_movimento,
                                    )
                                    < scan_cutoff.date()
                                )
                                & (
                                    EntregaDigitalizacao.created_at
                                    < scan_cutoff
                                )
                            )
                        )
                    )
                )
                scans = list(session.scalars(stale_scan_query))
                for scan in scans:
                    scan_paths.append(
                        _scan_file_path(upload_root, scan.caminho_relativo)
                    )

                stale_audit = AuditLog.created_at < audit_cutoff
                delivery_audit = (
                    (AuditLog.entidade == "Entrega")
                    & AuditLog.entidade_id.in_(
                        [str(delivery_id) for delivery_id in delivery_ids]
                    )
                    if delivery_ids
                    else False
                )
                audit_condition = or_(stale_audit, delivery_audit)
                counts: dict[str, int | str | bool] = {
                    "audit_logs_anonymized": session.scalar(
                        select(func.count()).select_from(AuditLog).where(audit_condition)
                    )
                    or 0,
                    "backups_expired": len(backups),
                    "deliveries_expired": len(delivery_ids),
                    "digitalizations_expired": len(scans),
                    "digitalization_files_found": sum(
                        path.is_file() for path in set(scan_paths)
                    ),
                    "quarantine_files_pending": len(pending_quarantine),
                    "mode": "execute" if execute else "dry-run",
                    "backup_files_removed": 0,
                    "digitalization_files_removed": 0,
                    "file_errors": 0,
                }

                if execute:
                    staged_files = _stage_files(scan_paths, quarantine)
                    session.execute(
                        update(AuditLog)
                        .where(audit_condition)
                        .values(
                            usuario_id=None,
                            usuario_nome="RETENCAO",
                            entidade_id="",
                            resumo="Evento anonimizado por política de retenção",
                            detalhes_json="{}",
                            ip_origem="",
                        )
                    )
                    if scans:
                        session.execute(
                            delete(EntregaDigitalizacao).where(
                                EntregaDigitalizacao.id.in_([scan.id for scan in scans])
                            )
                        )
                    if delivery_id_set:
                        session.execute(
                            delete(EntregaEvento).where(
                                EntregaEvento.entrega_id.in_(delivery_id_set)
                            )
                        )
                        session.execute(
                            delete(SacOcorrencia).where(
                                SacOcorrencia.entrega_id.in_(delivery_id_set)
                            )
                        )
                        session.execute(
                            delete(ListaItem).where(
                                ListaItem.entrega_id.in_(delivery_id_set)
                            )
                        )
                        session.execute(
                            delete(Entrega).where(Entrega.id.in_(delivery_id_set))
                        )

        if execute:
            for path in pending_quarantine + [
                staged for staged, _ in staged_files
            ]:
                try:
                    if path.exists():
                        path.unlink()
                        counts["digitalization_files_removed"] += 1
                except OSError:
                    file_errors += 1
            for path in backups:
                try:
                    path.unlink()
                    counts["backup_files_removed"] += 1
                except OSError:
                    file_errors += 1
            counts["file_errors"] = file_errors
            counts["quarantine_files_pending"] = file_errors
            if file_errors:
                counts["mode"] = "partial_failure"
        return counts
    except (PurgeError, OSError) as exc:
        restore_errors = _restore_staged_files(staged_files)
        if restore_errors:
            raise PurgeError(
                "Expurgo revertido; arquivos permanecem na quarentena autorizada."
            ) from exc
        if isinstance(exc, PurgeError):
            raise
        raise PurgeError("Expurgo não concluído; transação revertida.") from exc
    except SQLAlchemyError as exc:
        restore_errors = _restore_staged_files(staged_files)
        if restore_errors:
            raise PurgeError(
                "Expurgo revertido; arquivos permanecem na quarentena autorizada."
            ) from exc
        raise PurgeError("Expurgo não concluído; transação revertida.") from exc
    finally:
        if engine is not None:
            engine.dispose()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Pré-visualiza ou executa expurgo de dados vencidos."
    )
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL") or Config.SQLALCHEMY_DATABASE_URI,
    )
    parser.add_argument(
        "--uploads-dir",
        default=str(BASE_DIR / "instance" / "uploads" / "digitalizacoes"),
    )
    parser.add_argument(
        "--backup-dir", default=os.environ.get("BACKUP_DIRECTORY") or None
    )
    parser.add_argument("--operational-days", type=int, default=730)
    parser.add_argument("--audit-days", type=int, default=730)
    parser.add_argument("--scan-days", type=int, default=180)
    parser.add_argument("--backup-days", type=int, default=90)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Somente informa as contagens; é o modo padrão.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        counts = purge(
            args.database_url,
            args.uploads_dir,
            args.backup_dir,
            args.operational_days,
            args.audit_days,
            args.scan_days,
            args.backup_days,
            execute=args.execute and not args.dry_run,
        )
    except (PurgeError, SQLAlchemyError, OSError):
        print(
            json.dumps(
                {"mode": "failed", "error": "expurgo não concluído"},
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1
    print(json.dumps(counts, sort_keys=True))
    return 1 if counts["mode"] == "partial_failure" else 0


if __name__ == "__main__":
    raise SystemExit(main())
