from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, inspect, make_url, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Config
from fastmail.security.alerts import send_alert
from scripts.backup_restore import BackupError, create_backup, restore_backup


DEFAULT_MAX_RPO_SECONDS = 24 * 60 * 60
DEFAULT_MAX_RTO_SECONDS = 4 * 60 * 60


class DrillError(Exception):
    """Expected backup/restore drill failure."""


def _engine_name(database_url: str) -> str | None:
    try:
        backend = make_url(database_url).get_backend_name()
    except (SQLAlchemyError, TypeError, ValueError):
        return None
    return backend if backend in {"sqlite", "postgresql"} else None


def _postgres_identity(database_url: str) -> tuple[str, int, str]:
    try:
        url = make_url(database_url)
    except (SQLAlchemyError, TypeError, ValueError) as exc:
        raise DrillError("URL PostgreSQL de origem ou destino inválida.") from exc
    if url.get_backend_name() != "postgresql" or not url.database:
        raise DrillError("O alvo do drill deve ser um banco PostgreSQL nomeado.")
    return (url.host.lower() if url.host else "", url.port or 5432, url.database)


def _verify_database(database_url: str | URL) -> tuple[int, str]:
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            tables = set(inspect(connection).get_table_names())
            required_tables = {"alembic_version", "entregas"}
            if not required_tables.issubset(tables):
                raise DrillError("Schema restaurado incompleto.")
            version = connection.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            ).scalar_one_or_none()
            if not isinstance(version, str) or not re.fullmatch(
                r"[A-Za-z0-9_.-]{1,128}", version
            ):
                raise DrillError("Schema restaurado sem revisão Alembic válida.")
            connection.execute(text("SELECT 1"))
            return len(tables), version
    except SQLAlchemyError as exc:
        raise DrillError("Não foi possível verificar o banco restaurado.") from exc
    finally:
        engine.dispose()


def _restored_upload_count(root: Path) -> int:
    upload_root = root / "uploads"
    if not upload_root.exists():
        return 0
    if upload_root.is_symlink() or not upload_root.is_dir():
        raise DrillError("Diretório de uploads restaurado inválido.")
    count = 0
    for path in upload_root.rglob("*"):
        if path.is_symlink():
            raise DrillError("Uploads restaurados contêm link simbólico.")
        if path.is_file():
            count += 1
    return count


def run_drill(
    database_url: str,
    encryption_key: str,
    uploads_dir: str | None = None,
    postgres_target_url: str | None = None,
    temp_parent: str | Path | None = None,
    max_rpo_seconds: int = DEFAULT_MAX_RPO_SECONDS,
    max_rto_seconds: int = DEFAULT_MAX_RTO_SECONDS,
) -> dict[str, object]:
    if max_rpo_seconds < 0 or max_rto_seconds < 0:
        raise DrillError("As metas de RPO/RTO devem ser não negativas.")

    source_kind = _engine_name(database_url)
    if source_kind is None:
        raise DrillError("DATABASE_URL inválida ou tipo de banco não suportado.")
    if source_kind == "postgresql" and not postgres_target_url:
        raise DrillError(
            "DRILL_RESTORE_DATABASE_URL deve apontar para banco PostgreSQL descartável."
        )
    if source_kind == "sqlite" and postgres_target_url:
        raise DrillError(
            "DRILL_RESTORE_DATABASE_URL só se aplica a origem PostgreSQL."
        )
    if source_kind == "postgresql" and postgres_target_url:
        if _postgres_identity(database_url) == _postgres_identity(postgres_target_url):
            raise DrillError(
                "O alvo PostgreSQL deve ser diferente do banco de origem."
            )

    parent = Path(temp_parent or tempfile.gettempdir())
    if parent.is_symlink() or not parent.is_dir():
        raise DrillError("Diretório temporário não autorizado.")
    parent = parent.resolve()

    started_total = time.monotonic()
    try:
        source_table_count, source_revision = _verify_database(database_url)
        with tempfile.TemporaryDirectory(
            prefix="fastmail-restore-drill-", dir=parent
        ) as temporary_directory:
            workspace = Path(temporary_directory)
            artifact = workspace / "drill.fmb"
            target = workspace / "restored"

            backup = create_backup(
                database_url,
                artifact,
                encryption_key,
                uploads_dir,
            )
            if backup.get("database_kind") != source_kind:
                raise DrillError("Tipo de banco do backup incompatível.")

            restore_started = time.monotonic()
            restored = restore_backup(
                artifact,
                target,
                encryption_key,
                postgres_target_url,
            )

            if source_kind == "sqlite":
                restored_url = URL.create(
                    "sqlite",
                    database=str(target / "database.sqlite"),
                )
            else:
                restored_url = make_url(postgres_target_url)
            if restored.get("database_kind") != source_kind:
                raise DrillError("Tipo de banco restaurado incompatível.")

            table_count, restored_revision = _verify_database(restored_url)
            if restored_revision != source_revision:
                raise DrillError("A revisão Alembic restaurada não corresponde à origem.")
            upload_count = _restored_upload_count(target)
            restore_seconds = round(time.monotonic() - restore_started, 3)

            created_at = datetime.fromisoformat(str(backup["created_at"]))
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            rpo_seconds = max(
                0,
                int((datetime.now(timezone.utc) - created_at).total_seconds()),
            )
            total_seconds = round(time.monotonic() - started_total, 3)
            passed = (
                rpo_seconds <= max_rpo_seconds
                and restore_seconds <= max_rto_seconds
            )
            return {
                "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
                "status": "ok",
                "engine": source_kind,
                "database_kind": source_kind,
                "integrity_check": "ok",
                "tables_verified": table_count,
                "alembic_revision": restored_revision,
                "uploads_verified": upload_count,
                "backup_artifact_bytes": int(backup["artifact_bytes"]),
                "rpo_observed_seconds": rpo_seconds,
                "rto_observed_seconds": restore_seconds,
                "total_duration_seconds": total_seconds,
                "max_rpo_seconds": max_rpo_seconds,
                "max_rto_seconds": max_rto_seconds,
                "verdict": "PASS" if passed else "FAIL",
                "source_tables_verified": source_table_count,
            }
    except (BackupError, OSError, SQLAlchemyError, ValueError, subprocess.SubprocessError) as exc:
        raise DrillError("Drill de backup/restauração não concluído.") from exc


def _nonnegative_seconds(value: str) -> int:
    try:
        seconds = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Informe segundos como inteiro.") from exc
    if seconds < 0:
        raise argparse.ArgumentTypeError("O limite deve ser não negativo.")
    return seconds


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Executa um drill de backup cifrado e restauração isolada."
    )
    parser.add_argument(
        "--uploads-dir",
        help="Diretório autorizado de uploads a incluir no backup.",
    )
    parser.add_argument(
        "--temp-parent",
        default=tempfile.gettempdir(),
        help="Diretório pai existente e protegido para os arquivos temporários.",
    )
    parser.add_argument(
        "--json-report",
        help="Caminho para gravar o relatório sanitizado do drill.",
    )
    parser.add_argument(
        "--max-rpo-seconds",
        type=_nonnegative_seconds,
        default=DEFAULT_MAX_RPO_SECONDS,
    )
    parser.add_argument(
        "--max-rto-seconds",
        type=_nonnegative_seconds,
        default=DEFAULT_MAX_RTO_SECONDS,
    )
    return parser


def _failure_report(
    database_url: str,
    started_total: float,
    max_rpo_seconds: int,
    max_rto_seconds: int,
) -> dict[str, object]:
    engine = _engine_name(database_url)
    return {
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "failed",
        "engine": engine,
        "database_kind": engine,
        "integrity_check": "failed",
        "tables_verified": None,
        "alembic_revision": None,
        "uploads_verified": None,
        "backup_artifact_bytes": None,
        "rpo_observed_seconds": None,
        "rto_observed_seconds": None,
        "total_duration_seconds": round(time.monotonic() - started_total, 3),
        "max_rpo_seconds": max_rpo_seconds,
        "max_rto_seconds": max_rto_seconds,
        "verdict": "FAIL",
    }


def _write_json_report(path_value: str | Path, report: dict[str, object]) -> None:
    path = Path(path_value)
    if path.is_symlink() or not path.parent.is_dir():
        raise OSError("Caminho do relatório não autorizado.")
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as output:
            temporary_path = Path(output.name)
            json.dump(report, output, ensure_ascii=False, sort_keys=True, indent=2)
            output.write("\n")
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    database_url = os.environ.get("DATABASE_URL") or Config.SQLALCHEMY_DATABASE_URI
    encryption_key = os.environ.get("BACKUP_ENCRYPTION_KEY", "")
    started_total = time.monotonic()

    try:
        if not encryption_key:
            raise DrillError("BACKUP_ENCRYPTION_KEY é obrigatória.")
        result = run_drill(
            database_url,
            encryption_key,
            arguments.uploads_dir,
            os.environ.get("DRILL_RESTORE_DATABASE_URL") or None,
            arguments.temp_parent,
            arguments.max_rpo_seconds,
            arguments.max_rto_seconds,
        )
        if result["verdict"] == "FAIL":
            send_alert(
                os.environ.get("ALERT_WEBHOOK_URL"),
                "backup_failure",
                action="restore",
            )
        if arguments.json_report:
            _write_json_report(arguments.json_report, result)
    except (
        BackupError,
        DrillError,
        OSError,
        SQLAlchemyError,
        ValueError,
        subprocess.SubprocessError,
    ):
        send_alert(
            os.environ.get("ALERT_WEBHOOK_URL"),
            "backup_failure",
            action="restore",
        )
        result = _failure_report(
            database_url,
            started_total,
            arguments.max_rpo_seconds,
            arguments.max_rto_seconds,
        )
        if arguments.json_report:
            try:
                _write_json_report(arguments.json_report, result)
            except OSError:
                print(
                    "ERRO: não foi possível gravar o relatório JSON do drill.",
                    file=sys.stderr,
                )
        print(json.dumps(result, sort_keys=True), file=sys.stderr)
        return 1

    output = json.dumps(result, sort_keys=True)
    if result["verdict"] == "FAIL":
        print(output, file=sys.stderr)
        return 1
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
