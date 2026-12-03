from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, inspect, make_url, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.engine import URL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Config
from scripts.backup_restore import BackupError, create_backup, restore_backup


class DrillError(Exception):
    """Expected backup/restore drill failure."""


def _verify_database(database_url: str | URL) -> int:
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
            if not version:
                raise DrillError("Schema restaurado sem versão Alembic.")
            connection.execute(text("SELECT 1"))
            return len(tables)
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
) -> dict[str, int | float | str]:
    try:
        source_kind = make_url(database_url).get_backend_name()
    except SQLAlchemyError as exc:
        raise DrillError("DATABASE_URL inválida.") from exc

    if source_kind not in {"sqlite", "postgresql"}:
        raise DrillError("Tipo de banco não suportado para drill.")
    if source_kind == "postgresql" and not postgres_target_url:
        raise DrillError(
            "DRILL_RESTORE_DATABASE_URL deve apontar para banco PostgreSQL descartável."
        )
    if source_kind == "sqlite" and postgres_target_url:
        raise DrillError(
            "DRILL_RESTORE_DATABASE_URL só se aplica a origem PostgreSQL."
        )

    parent = Path(temp_parent or tempfile.gettempdir())
    if parent.is_symlink() or not parent.is_dir():
        raise DrillError("Diretório temporário não autorizado.")
    parent = parent.resolve()

    started_total = time.monotonic()
    try:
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
                restored_database_kind = "sqlite"
            else:
                restored_url = make_url(postgres_target_url)
                restored_database_kind = "postgresql"
            if restored_database_kind != restored["database_kind"]:
                raise DrillError("Tipo de banco restaurado incompatível.")
            table_count = _verify_database(restored_url)
            upload_count = _restored_upload_count(target)
            restore_seconds = round(time.monotonic() - restore_started, 3)

            created_at = datetime.fromisoformat(backup["created_at"])
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            rpo_seconds = max(
                0,
                int((datetime.now(timezone.utc) - created_at).total_seconds()),
            )
            return {
                "status": "ok",
                "database_kind": source_kind,
                "integrity_check": "ok",
                "tables_verified": table_count,
                "uploads_verified": upload_count,
                "backup_artifact_bytes": int(backup["artifact_bytes"]),
                "rpo_observed_seconds": rpo_seconds,
                "rto_observed_seconds": restore_seconds,
                "total_duration_seconds": round(
                    time.monotonic() - started_total, 3
                ),
            }
    except (BackupError, OSError, SQLAlchemyError) as exc:
        raise DrillError("Drill de backup/restauração não concluído.") from exc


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
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    database_url = os.environ.get("DATABASE_URL") or Config.SQLALCHEMY_DATABASE_URI
    encryption_key = os.environ.get("BACKUP_ENCRYPTION_KEY", "")
    if not encryption_key:
        print(
            json.dumps(
                {"status": "failed", "error": "drill não concluído"},
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1

    try:
        result = run_drill(
            database_url,
            encryption_key,
            arguments.uploads_dir,
            os.environ.get("DRILL_RESTORE_DATABASE_URL") or None,
            arguments.temp_parent,
        )
    except (BackupError, DrillError, OSError, SQLAlchemyError):
        print(
            json.dumps(
                {"status": "failed", "error": "drill não concluído"},
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1

    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
