from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path, PurePosixPath

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.exc import ArgumentError, SQLAlchemyError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Config
from fastmail.security.alerts import send_alert


_MAGIC = b"FASTMAIL-BACKUP-V1\n"
_PG_ENVIRONMENT = {
    "application_name": "PGAPPNAME",
    "connect_timeout": "PGCONNECT_TIMEOUT",
    "sslcert": "PGSSLCERT",
    "sslkey": "PGSSLKEY",
    "sslmode": "PGSSLMODE",
    "sslrootcert": "PGSSLROOTCERT",
    "target_session_attrs": "PGTARGETSESSIONATTRS",
}
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


class BackupError(Exception):
    """Expected backup or restore validation failure."""


def _fernet(key: str) -> Fernet:
    try:
        return Fernet(key.encode("ascii"))
    except (AttributeError, UnicodeEncodeError, ValueError) as exc:
        raise BackupError("BACKUP_ENCRYPTION_KEY inválida ou ausente.") from exc


def _database_url(value: str):
    try:
        url = make_url(value)
    except (ArgumentError, TypeError, ValueError) as exc:
        raise BackupError("DATABASE_URL inválida.") from exc
    driver = url.drivername
    if driver in {"sqlite", "sqlite+pysqlite"}:
        if not url.database or url.database == ":memory:" or url.database.startswith("file::memory:"):
            raise BackupError("Backup SQLite exige um arquivo de banco.")
        return "sqlite", url
    if driver in {"postgres", "postgresql", "postgresql+psycopg"}:
        if not url.database:
            raise BackupError("DATABASE_URL PostgreSQL deve informar o banco.")
        if set(url.query) - set(_PG_ENVIRONMENT):
            raise BackupError("DATABASE_URL contém opções PostgreSQL não suportadas.")
        return "postgresql", url
    raise BackupError("Tipo de banco não suportado.")


def _sqlite_snapshot(url) -> bytes:
    source_path = Path(url.database)
    if source_path.is_symlink() or not source_path.is_file():
        raise BackupError("Arquivo de banco SQLite não encontrado ou não autorizado.")
    source = None
    snapshot = None
    try:
        source = sqlite3.connect(str(source_path), timeout=30)
        snapshot = sqlite3.connect(":memory:")
        source.backup(snapshot)
        return snapshot.serialize()
    except (OSError, sqlite3.Error) as exc:
        raise BackupError("Não foi possível criar o snapshot SQLite.") from exc
    finally:
        if snapshot is not None:
            snapshot.close()
        if source is not None:
            source.close()


def _postgres_environment(url) -> dict[str, str]:
    environment = os.environ.copy()
    if url.password is not None:
        environment["PGPASSWORD"] = url.password
    for key, value in url.query.items():
        environment[_PG_ENVIRONMENT[key]] = str(value)
    return environment


def _postgres_arguments(url) -> list[str]:
    arguments: list[str] = []
    for option, value in (
        ("--host", url.host),
        ("--port", str(url.port) if url.port else None),
        ("--username", url.username),
        ("--dbname", url.database),
    ):
        if value:
            arguments.extend((option, value))
    return arguments


def _postgres_fingerprint(url) -> str:
    identity = {
        "database": url.database,
        "host": (url.host or "").lower(),
        "port": url.port or 5432,
    }
    return hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _run_postgres_tool(command: list[str], environment: dict[str, str]) -> bytes:
    try:
        result = subprocess.run(
            command,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environment,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise BackupError("Utilitário PostgreSQL necessário não está instalado.") from exc
    if result.returncode:
        raise BackupError("Operação PostgreSQL falhou; detalhes foram omitidos.")
    return result.stdout


def _upload_files(root_value: str | Path | None):
    if root_value is None:
        return None, []
    root = Path(root_value)
    if root.is_symlink() or not root.is_dir():
        raise BackupError("O diretório de uploads autorizado é inválido.")
    root = root.resolve()
    files = []
    def fail_walk(error: OSError) -> None:
        raise BackupError("Não foi possível percorrer o diretório de uploads.") from error

    for current, directories, filenames in os.walk(
        root, followlinks=False, onerror=fail_walk
    ):
        current_path = Path(current)
        if any((current_path / name).is_symlink() for name in directories):
            raise BackupError("Uploads não podem conter links simbólicos.")
        directories.sort()
        for filename in sorted(filenames):
            path = current_path / filename
            if path.is_symlink() or not path.is_file():
                raise BackupError("Uploads contêm um arquivo não autorizado.")
            relative = path.relative_to(root).as_posix()
            files.append((relative, path, _file_signature(path)))
    return root, files


def _file_signature(path: Path) -> tuple[int, int, int]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ino


def create_backup(
    database_url: str,
    artifact_path: str | Path,
    encryption_key: str,
    uploads_dir: str | Path | None = None,
) -> dict[str, object]:
    started = time.monotonic()
    key = _fernet(encryption_key)
    kind, url = _database_url(database_url)
    try:
        upload_root, upload_files = _upload_files(uploads_dir)
    except OSError as exc:
        raise BackupError("Não foi possível acessar o diretório de uploads autorizado.") from exc
    created_at = datetime.now(timezone.utc).isoformat()
    database_name = "database.sqlite" if kind == "sqlite" else "database.dump"

    if kind == "sqlite":
        database_bytes = _sqlite_snapshot(url)
    else:
        dump_command = ["pg_dump", "--format=custom", "--no-owner", "--no-acl"]
        dump_command.extend(_postgres_arguments(url))
        database_bytes = _run_postgres_tool(
            dump_command, _postgres_environment(url)
        )
        if not database_bytes:
            raise BackupError("O dump PostgreSQL está vazio.")

    archive = BytesIO()
    metadata = {
        "created_at": created_at,
        "database": database_name,
        "database_fingerprint": (
            _postgres_fingerprint(url) if kind == "postgresql" else None
        ),
        "database_kind": kind,
        "format": 1,
    }
    try:
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr("metadata.json", json.dumps(metadata, separators=(",", ":")))
            bundle.writestr(database_name, database_bytes)
            for relative, path, signature in upload_files:
                content = path.read_bytes()
                if _file_signature(path) != signature:
                    raise BackupError("Uploads mudaram durante o backup.")
                bundle.writestr(f"uploads/{relative}", content)
            if upload_root is not None:
                current_files = _upload_files(upload_root)[1]
                if [
                    (name, signature) for name, _, signature in current_files
                ] != [(name, signature) for name, _, signature in upload_files]:
                    raise BackupError("Uploads mudaram durante o backup.")
    except (OSError, zipfile.BadZipFile) as exc:
        raise BackupError("Não foi possível ler o diretório de uploads.") from exc

    encrypted = _MAGIC + key.encrypt(archive.getvalue())
    destination = Path(artifact_path)
    if (
        destination.is_symlink()
        or destination.exists()
        or not destination.parent.is_dir()
    ):
        raise BackupError("O destino do backup é inválido.")
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{destination.name}.",
            suffix=".tmp",
            dir=destination.parent,
            delete=False,
        ) as output:
            temporary_path = Path(output.name)
            output.write(encrypted)
        os.replace(temporary_path, destination)
    except FileExistsError as exc:
        raise BackupError("Já existe uma gravação de backup em andamento.") from exc
    except OSError as exc:
        raise BackupError("Não foi possível gravar o artefato de backup.") from exc
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()

    return {
        "created_at": created_at,
        "database_kind": kind,
        "duration_seconds": round(time.monotonic() - started, 3),
        "artifact_bytes": len(encrypted),
    }


def _valid_member(name: str, kind: str, database_name: str) -> bool:
    if "\\" in name or name.startswith("/"):
        return False
    path = PurePosixPath(name)
    if any(part in {"", ".", ".."} for part in path.parts):
        return False
    if any(
        part.endswith((".", " "))
        or ":" in part
        or any(character in part for character in '<>|"?*')
        or part.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
        for part in path.parts
    ):
        return False
    return (
        name in {"metadata.json", database_name}
        or (kind == "postgresql" and name == "database.dump")
        or (len(path.parts) > 1 and path.parts[0] == "uploads")
    )


def _read_archive(artifact_path: str | Path, encryption_key: str):
    try:
        encrypted = Path(artifact_path).read_bytes()
    except OSError as exc:
        raise BackupError("Não foi possível ler o artefato de backup.") from exc
    if not encrypted.startswith(_MAGIC):
        raise BackupError("Artefato de backup inválido.")
    try:
        archive_bytes = _fernet(encryption_key).decrypt(encrypted[len(_MAGIC):])
    except InvalidToken as exc:
        raise BackupError("Chave incorreta ou artefato de backup inválido.") from exc
    try:
        bundle = zipfile.ZipFile(BytesIO(archive_bytes), "r")
        metadata = json.loads(bundle.read("metadata.json"))
    except (
        zipfile.BadZipFile,
        KeyError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        ValueError,
    ) as exc:
        raise BackupError("Conteúdo do backup inválido.") from exc

    if not isinstance(metadata, dict):
        bundle.close()
        raise BackupError("Metadados do backup inválidos.")
    kind = metadata.get("database_kind")
    database_name = metadata.get("database")
    if (
        metadata.get("format") != 1
        or kind not in {"sqlite", "postgresql"}
        or database_name != ("database.sqlite" if kind == "sqlite" else "database.dump")
        or not isinstance(metadata.get("created_at"), str)
    ):
        bundle.close()
        raise BackupError("Metadados do backup inválidos.")
    try:
        datetime.fromisoformat(metadata["created_at"])
    except ValueError as exc:
        bundle.close()
        raise BackupError("Metadados do backup inválidos.") from exc

    names = set()
    try:
        for info in bundle.infolist():
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if (
                info.filename in names
                or not _valid_member(info.filename, kind, database_name)
                or mode not in {0, 0o100000}
            ):
                raise BackupError("O backup contém caminhos ou tipos não autorizados.")
            names.add(info.filename)
        if not {"metadata.json", database_name}.issubset(names):
            raise BackupError("O backup está incompleto.")
    except BackupError:
        bundle.close()
        raise
    return bundle, metadata


def _validate_postgres_target(source_fingerprint: str | None, target_url: str):
    kind, url = _database_url(target_url)
    if kind != "postgresql" or _postgres_fingerprint(url) == source_fingerprint:
        raise BackupError("O destino PostgreSQL deve ser um banco isolado.")
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            objects = connection.execute(
                text(
                    "SELECT count(*) FROM pg_catalog.pg_class AS c "
                    "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                    "WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') "
                    "AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')"
                )
            ).scalar_one()
    except SQLAlchemyError as exc:
        raise BackupError("Não foi possível validar o destino PostgreSQL.") from exc
    finally:
        engine.dispose()
    if objects:
        raise BackupError("O destino PostgreSQL não está vazio.")
    return url


def _write_target_file(root: Path, name: str, content: bytes) -> None:
    relative = PurePosixPath(name)
    destination = root.joinpath(*relative.parts)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.parent.resolve().is_relative_to(root):
        raise BackupError("Destino de restauração fora do diretório autorizado.")
    with destination.open("xb") as output:
        output.write(content)


def restore_backup(
    artifact_path: str | Path,
    target_dir: str | Path,
    encryption_key: str,
    postgres_target_url: str | None = None,
) -> dict[str, object]:
    started = time.monotonic()
    bundle, metadata = _read_archive(artifact_path, encryption_key)
    target = Path(target_dir)
    try:
        if target.is_symlink():
            raise BackupError("O destino da restauração não pode ser link simbólico.")
        if target.exists() or not target.parent.is_dir():
            raise BackupError("O destino deve ser uma pasta nova dentro de uma área autorizada.")
        target.mkdir()
        root = target.resolve()

        kind = metadata["database_kind"]
        database_name = metadata["database"]
        target_database_url = None
        if kind == "postgresql" and postgres_target_url:
            target_database_url = _validate_postgres_target(
                metadata.get("database_fingerprint"), postgres_target_url
            )
        elif postgres_target_url:
            raise BackupError("DATABASE_URL de restauração só é válida para PostgreSQL.")

        for info in bundle.infolist():
            if info.is_dir():
                continue
            _write_target_file(root, info.filename, bundle.read(info))

        if kind == "sqlite":
            try:
                connection = sqlite3.connect(str(root / database_name))
                try:
                    integrity = connection.execute("PRAGMA integrity_check").fetchone()
                finally:
                    connection.close()
            except sqlite3.Error as exc:
                raise BackupError("O banco SQLite restaurado não passou na verificação.") from exc
            if integrity != ("ok",):
                raise BackupError("O banco SQLite restaurado não passou na verificação.")
        else:
            _run_postgres_tool(
                ["pg_restore", "--list", str(root / database_name)],
                os.environ.copy(),
            )
        if target_database_url is not None:
            command = ["pg_restore", "--exit-on-error", "--no-owner", "--no-acl"]
            command.extend(_postgres_arguments(target_database_url))
            command.append(str(root / database_name))
            _run_postgres_tool(command, _postgres_environment(target_database_url))

        created_at = datetime.fromisoformat(metadata["created_at"])
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        return {
            "database_kind": kind,
            "database_restored": kind == "sqlite" or target_database_url is not None,
            "backup_age_seconds": max(
                0, int((datetime.now(timezone.utc) - created_at).total_seconds())
            ),
            "restore_duration_seconds": round(time.monotonic() - started, 3),
        }
    except OSError as exc:
        raise BackupError("Não foi possível gravar no destino autorizado.") from exc
    except zipfile.BadZipFile as exc:
        raise BackupError("Conteúdo do backup inválido.") from exc
    finally:
        bundle.close()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Backup cifrado e restauração isolada do Fast Mail ERP."
    )
    commands = parser.add_subparsers(dest="action", required=True)
    backup = commands.add_parser("backup")
    backup.add_argument("--output", required=True)
    backup.add_argument("--uploads-dir")
    backup.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL") or Config.SQLALCHEMY_DATABASE_URI,
    )
    restore = commands.add_parser("restore")
    restore.add_argument("--artifact", required=True)
    restore.add_argument("--target", required=True)
    restore.add_argument("--database-url", help="Banco PostgreSQL novo e vazio para restaurar.")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    key = os.environ.get("BACKUP_ENCRYPTION_KEY", "")
    if not key:
        send_alert(
            os.environ.get("ALERT_WEBHOOK_URL"),
            "backup_failure",
            action=arguments.action,
        )
        print("BACKUP_ENCRYPTION_KEY é obrigatória.", file=sys.stderr)
        return 2
    try:
        if arguments.action == "backup":
            if not arguments.database_url:
                raise BackupError("DATABASE_URL não foi configurada.")
            result = create_backup(
                arguments.database_url,
                arguments.output,
                key,
                arguments.uploads_dir,
            )
        else:
            result = restore_backup(
                arguments.artifact,
                arguments.target,
                key,
                arguments.database_url,
            )
    except (
        BackupError,
        OSError,
        SQLAlchemyError,
        subprocess.SubprocessError,
    ) as exc:
        send_alert(
            os.environ.get("ALERT_WEBHOOK_URL"),
            "backup_failure",
            action=arguments.action,
        )
        message = (
            str(exc)
            if isinstance(exc, BackupError)
            else "Operação backup/restauração falhou."
        )
        print(f"backup_restore: {message}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
