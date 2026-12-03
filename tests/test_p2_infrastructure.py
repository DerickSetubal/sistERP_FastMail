import io
import json
import logging
import sqlite3
import zipfile

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import inspect
from sqlalchemy.exc import OperationalError

from config import TestConfig, _normalize_database_url
from fastmail import create_app
from fastmail.extensions import db
from scripts.backup_restore import BackupError, create_backup, restore_backup


def test_database_url_and_clean_database_migration():
    assert _normalize_database_url(
        "postgresql://user:pass@db.example/fastmail"
    ) == "postgresql+psycopg://user:pass@db.example/fastmail"

    class FreshDatabaseConfig(TestConfig):
        SEED_DEMO_DATA = False

    app = create_app(FreshDatabaseConfig)
    with app.app_context():
        assert inspect(db.engine).get_table_names() == []

    result = app.test_cli_runner().invoke(args=["init-db"])
    assert result.exit_code == 0, result.output

    with app.app_context():
        tables = set(inspect(db.engine).get_table_names())
        assert {"alembic_version", "entregas", "usuarios"} <= tables


def test_healthcheck_is_generic_and_does_not_log_database_errors(
    monkeypatch, caplog
):
    app = create_app(TestConfig)
    client = app.test_client()

    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}
    assert TestConfig.SECRET_KEY.encode() not in response.data

    with app.app_context():
        monkeypatch.setattr(
            db.engine,
            "connect",
            lambda: (_ for _ in ()).throw(
                OperationalError(
                    "SELECT 1",
                    {},
                    Exception("personal@example.test secret-value"),
                )
            ),
        )
    with caplog.at_level(logging.WARNING, logger=app.logger.name):
        failed = client.get("/healthz")
    assert failed.status_code == 503
    assert failed.get_json() == {"status": "unavailable"}
    assert b"personal@example.test" not in failed.data
    assert b"secret-value" not in failed.data
    assert "personal@example.test" not in caplog.text
    assert "secret-value" not in caplog.text


def test_backup_encryption_restore_and_path_traversal_rejection(tmp_path):
    database = tmp_path / "source.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE records (value TEXT NOT NULL)")
        connection.execute(
            "INSERT INTO records (value) VALUES (?)",
            ("private-recipient@example.test",),
        )

    key = Fernet.generate_key().decode("ascii")
    artifact = tmp_path / "backup.fmb"
    create_backup("sqlite:///" + database.as_posix(), artifact, key)
    encrypted = artifact.read_bytes()
    assert encrypted.startswith(b"FASTMAIL-BACKUP-V1\n")
    assert b"private-recipient@example.test" not in encrypted
    assert key.encode("ascii") not in encrypted

    target = tmp_path / "restore"
    result = restore_backup(artifact, target, key)
    assert result["database_restored"] is True
    with sqlite3.connect(target / "database.sqlite") as connection:
        value = connection.execute("SELECT value FROM records").fetchone()[0]
    assert value == "private-recipient@example.test"

    metadata = {
        "created_at": "2026-12-03T00:00:00+00:00",
        "database": "database.sqlite",
        "database_fingerprint": None,
        "database_kind": "sqlite",
        "format": 1,
    }
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("metadata.json", json.dumps(metadata))
        bundle.writestr("database.sqlite", b"SQLite snapshot")
        bundle.writestr("uploads/../../escape.txt", b"outside")
    malicious = tmp_path / "malicious.fmb"
    malicious.write_bytes(
        b"FASTMAIL-BACKUP-V1\n"
        + Fernet(key.encode("ascii")).encrypt(archive.getvalue())
    )
    with pytest.raises(BackupError, match="caminhos"):
        restore_backup(malicious, tmp_path / "malicious-restore", key)
    assert not (tmp_path / "escape.txt").exists()
