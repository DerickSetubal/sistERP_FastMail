import io
import json
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from cryptography.fernet import Fernet
from sqlalchemy import make_url
import pytest

from scripts import backup_restore, drill_restore


def test_restore_drill_isolated_and_outputs_only_safe_metrics(
    monkeypatch, tmp_path, capsys
):
    source = tmp_path / "source.sqlite"
    with sqlite3.connect(source) as connection:
        connection.execute(
            "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"
        )
        connection.execute(
            "INSERT INTO alembic_version (version_num) VALUES (?)",
            ("997d95801cb4",),
        )
        connection.execute(
            "CREATE TABLE entregas (id INTEGER PRIMARY KEY, destinatario_nome TEXT)"
        )
        connection.execute(
            "INSERT INTO entregas (destinatario_nome) VALUES (?)",
            ("Pessoa privada person@example.test",),
        )

    uploads = tmp_path / "uploads"
    scans = uploads / "digitalizacoes"
    scans.mkdir(parents=True)
    (scans / "scan.pdf").write_bytes(b"private-scan-content")
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + source.as_posix())
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", key)
    monkeypatch.delenv("DRILL_RESTORE_DATABASE_URL", raising=False)
    report_path = tmp_path / "restore-report.json"

    result = drill_restore.main(
        [
            "--uploads-dir",
            str(uploads),
            "--temp-parent",
            str(tmp_path),
            "--json-report",
            str(report_path),
            "--max-rpo-seconds",
            "3600",
            "--max-rto-seconds",
            "120",
        ]
    )
    assert result == 0
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert report["status"] == "ok"
    assert report["engine"] == "sqlite"
    assert report["database_kind"] == "sqlite"
    assert report["integrity_check"] == "ok"
    assert report["tables_verified"] == 2
    assert report["alembic_revision"] == "997d95801cb4"
    assert report["verdict"] == "PASS"
    assert report["max_rpo_seconds"] == 3600
    assert report["max_rto_seconds"] == 120
    assert report["uploads_verified"] == 1
    assert report["backup_artifact_bytes"] > 0
    assert report["rpo_observed_seconds"] >= 0
    assert report["rto_observed_seconds"] >= 0
    assert report["total_duration_seconds"] >= report["rto_observed_seconds"]
    for private_value in (
        "Pessoa privada",
        "person@example.test",
        "private-scan-content",
        key,
        str(source),
        str(uploads),
    ):
        assert private_value not in output.out + output.err

    saved_report = report_path.read_text(encoding="utf-8")
    assert json.loads(saved_report) == report
    for private_value in (
        "Pessoa privada",
        "person@example.test",
        "private-scan-content",
        key,
        str(source),
        str(uploads),
    ):
        assert private_value not in saved_report

    assert sorted(path.name for path in Path(tmp_path).iterdir()) == [
        "restore-report.json",
        "source.sqlite",
        "uploads",
    ]


def test_postgres_backup_uses_pg_dump_and_keeps_password_out_of_arguments(
    monkeypatch, tmp_path
):
    database_password = "primary-db-password"
    database_url = (
        "postgresql+psycopg://fastmail:"
        f"{database_password}@primary-db:5432/fastmail?sslmode=require"
    )
    key = Fernet.generate_key().decode("ascii")
    artifact = tmp_path / "postgres-backup.fmb"
    captured = []

    def fake_run(command, **kwargs):
        captured.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=b"custom-format-dump", stderr=b"")

    monkeypatch.setattr(backup_restore.subprocess, "run", fake_run)

    result = backup_restore.create_backup(database_url, artifact, key)

    command, options = captured[0]
    assert result["database_kind"] == "postgresql"
    assert command[:4] == [
        "pg_dump",
        "--format=custom",
        "--no-owner",
        "--no-acl",
    ]
    assert "--dbname" in command
    assert database_password not in " ".join(command)
    assert options["env"]["PGPASSWORD"] == database_password
    assert database_password.encode() not in artifact.read_bytes()


def test_postgres_restore_uses_an_empty_distinct_target_and_pg_restore(
    monkeypatch, tmp_path
):
    source_url = "postgresql://source-user:source-secret@primary-db/fastmail"
    target_password = "restore-target-secret"
    target_url = (
        "postgresql://restore-user:"
        f"{target_password}@restore-db/fastmail_drill_restore?sslmode=require"
    )
    key = Fernet.generate_key().decode("ascii")
    source = make_url(source_url)
    metadata = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "database": "database.dump",
        "database_fingerprint": backup_restore._postgres_fingerprint(source),
        "database_kind": "postgresql",
        "format": 1,
    }
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("metadata.json", json.dumps(metadata))
        bundle.writestr("database.dump", b"safe custom dump fixture")
    artifact = tmp_path / "postgres-backup.fmb"
    artifact.write_bytes(
        backup_restore._MAGIC + Fernet(key.encode()).encrypt(archive.getvalue())
    )

    class FakeResult:
        def scalar_one(self):
            return 0

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement):
            return FakeResult()

    class FakeEngine:
        def connect(self):
            return FakeConnection()

        def dispose(self):
            pass

    monkeypatch.setattr(
        backup_restore, "create_engine", lambda database_url: FakeEngine()
    )
    commands = []

    def fake_postgres_tool(command, environment):
        commands.append((command, environment))
        return b""

    monkeypatch.setattr(backup_restore, "_run_postgres_tool", fake_postgres_tool)

    result = backup_restore.restore_backup(
        artifact, tmp_path / "restore", key, target_url
    )

    assert result["database_kind"] == "postgresql"
    assert result["database_restored"] is True
    assert [command[0][0] for command in commands] == ["pg_restore", "pg_restore"]
    restore_command, restore_environment = commands[1]
    assert "--dbname" in restore_command
    assert "fastmail_drill_restore" in restore_command
    assert target_password not in " ".join(restore_command)
    assert restore_environment["PGPASSWORD"] == target_password
    assert backup_restore._postgres_fingerprint(source) == (
        backup_restore._postgres_fingerprint(
            make_url("postgresql://different-user:other-secret@primary-db:5432/fastmail")
        )
    )


def test_postgres_drill_uses_separate_target_and_sanitized_report(
    monkeypatch, tmp_path
):
    source_url = (
        "postgresql+psycopg://source-user:source-password@primary-db:5432/fastmail"
    )
    target_url = (
        "postgresql+psycopg://restore-user:target-password@restore-db:5432/"
        "fastmail_drill_restore"
    )
    key = Fernet.generate_key().decode("ascii")
    target_urls = []
    monkeypatch.setattr(
        drill_restore,
        "_verify_database",
        lambda database_url: (3, "997d95801cb4"),
    )
    monkeypatch.setattr(
        drill_restore,
        "create_backup",
        lambda *args: {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "database_kind": "postgresql",
            "artifact_bytes": 100,
        },
    )

    def fake_restore(artifact, target, encryption_key, postgres_target_url):
        target_urls.append(postgres_target_url)
        return {"database_kind": "postgresql"}

    monkeypatch.setattr(drill_restore, "restore_backup", fake_restore)
    monkeypatch.setattr(drill_restore, "_restored_upload_count", lambda root: 0)

    report = drill_restore.run_drill(
        source_url,
        key,
        postgres_target_url=target_url,
        temp_parent=tmp_path,
    )
    serialized = json.dumps(report)

    assert target_urls == [target_url]
    assert report["engine"] == "postgresql"
    assert report["alembic_revision"] == "997d95801cb4"
    assert report["verdict"] == "PASS"
    assert "source-password" not in serialized
    assert "target-password" not in serialized
    assert key not in serialized


def test_postgres_drill_rejects_source_database_even_with_different_user(
    monkeypatch, tmp_path
):
    source_url = "postgresql://source-user:source-secret@primary-db/fastmail"
    same_database_different_user = (
        "postgresql://restore-user:other-secret@primary-db:5432/fastmail"
    )
    monkeypatch.setattr(
        drill_restore,
        "create_backup",
        lambda *args: (_ for _ in ()).throw(AssertionError("must not dump source")),
    )

    with pytest.raises(drill_restore.DrillError, match="diferente"):
        drill_restore.run_drill(
            source_url,
            Fernet.generate_key().decode("ascii"),
            postgres_target_url=same_database_different_user,
            temp_parent=tmp_path,
        )


def test_rto_limit_failure_is_reported_alerts_and_returns_nonzero(
    monkeypatch, tmp_path, capsys
):
    database_url = "sqlite:///nonexistent-safe-fixture.db"
    key = Fernet.generate_key().decode("ascii")
    report_path = tmp_path / "rto-fail.json"
    alerts = []
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", key)
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://alerts.example.test/hook")
    monkeypatch.setattr(
        drill_restore,
        "send_alert",
        lambda *args, **kwargs: alerts.append((args, kwargs)) or True,
    )
    def failed_drill(*args, **kwargs):
        return {
            "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
            "status": "ok",
            "engine": "sqlite",
            "integrity_check": "ok",
            "tables_verified": 2,
            "alembic_revision": "997d95801cb4",
            "rpo_observed_seconds": 0,
            "rto_observed_seconds": 5.0,
            "max_rpo_seconds": 3600,
            "max_rto_seconds": args[-1],
            "verdict": "FAIL",
        }

    monkeypatch.setattr(drill_restore, "run_drill", failed_drill)

    result = drill_restore.main(
        [
            "--json-report",
            str(report_path),
            "--max-rpo-seconds",
            "3600",
            "--max-rto-seconds",
            "1",
        ]
    )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert result == 1
    assert report["rto_observed_seconds"] == 5.0
    assert report["verdict"] == "FAIL"
    assert alerts[0][0][1] == "backup_failure"
    assert alerts[0][1] == {"action": "restore"}
    assert key not in report_path.read_text(encoding="utf-8")
    assert "nonexistent-safe-fixture.db" not in capsys.readouterr().err


def test_restore_failure_alerts_and_writes_sanitized_failure_report(
    monkeypatch, tmp_path, capsys
):
    source_password = "source-url-secret"
    target_password = "target-url-secret"
    key = Fernet.generate_key().decode("ascii")
    report_path = tmp_path / "restore-fail.json"
    monkeypatch.setenv(
        "DATABASE_URL",
        f"postgresql://fastmail:{source_password}@primary-db/fastmail",
    )
    monkeypatch.setenv(
        "DRILL_RESTORE_DATABASE_URL",
        f"postgresql://drill:{target_password}@restore-db/fastmail_drill_restore",
    )
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", key)
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://alerts.example.test/hook")
    alerts = []
    monkeypatch.setattr(
        drill_restore,
        "send_alert",
        lambda *args, **kwargs: alerts.append((args, kwargs)) or True,
    )

    def fail_restore(*args, **kwargs):
        raise drill_restore.DrillError("simulated restore failure")

    monkeypatch.setattr(drill_restore, "run_drill", fail_restore)

    assert drill_restore.main(["--json-report", str(report_path)]) == 1
    report_text = report_path.read_text(encoding="utf-8")
    report = json.loads(report_text)
    stderr = capsys.readouterr().err
    assert report["status"] == "failed"
    assert report["engine"] == "postgresql"
    assert report["integrity_check"] == "failed"
    assert report["verdict"] == "FAIL"
    assert alerts[0][0][1] == "backup_failure"
    for secret in (source_password, target_password, key):
        assert secret not in report_text
        assert secret not in stderr


def test_run_drill_marks_rto_over_limit_as_failure(monkeypatch, tmp_path):
    clock_values = iter((0.0, 1.0, 4.0, 5.0))
    monkeypatch.setattr(
        drill_restore.time, "monotonic", lambda: next(clock_values)
    )
    monkeypatch.setattr(
        drill_restore,
        "_verify_database",
        lambda database_url: (2, "997d95801cb4"),
    )
    monkeypatch.setattr(
        drill_restore,
        "create_backup",
        lambda *args: {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "database_kind": "sqlite",
            "artifact_bytes": 100,
        },
    )
    monkeypatch.setattr(
        drill_restore,
        "restore_backup",
        lambda *args: {"database_kind": "sqlite"},
    )
    monkeypatch.setattr(drill_restore, "_restored_upload_count", lambda root: 0)

    report = drill_restore.run_drill(
        "sqlite:///safe-fixture.db",
        Fernet.generate_key().decode("ascii"),
        temp_parent=tmp_path,
        max_rto_seconds=2,
    )

    assert report["rto_observed_seconds"] == 3.0
    assert report["verdict"] == "FAIL"


def test_run_drill_marks_rpo_over_limit_as_failure(monkeypatch, tmp_path):
    old_backup_time = datetime.now(timezone.utc) - timedelta(days=2)
    monkeypatch.setattr(
        drill_restore,
        "_verify_database",
        lambda database_url: (2, "997d95801cb4"),
    )
    monkeypatch.setattr(
        drill_restore,
        "create_backup",
        lambda *args: {
            "created_at": old_backup_time.isoformat(),
            "database_kind": "sqlite",
            "artifact_bytes": 100,
        },
    )
    monkeypatch.setattr(
        drill_restore,
        "restore_backup",
        lambda *args: {"database_kind": "sqlite"},
    )
    monkeypatch.setattr(drill_restore, "_restored_upload_count", lambda root: 0)

    report = drill_restore.run_drill(
        "sqlite:///safe-fixture.db",
        Fernet.generate_key().decode("ascii"),
        temp_parent=tmp_path,
        max_rpo_seconds=3600,
    )

    assert report["rpo_observed_seconds"] >= 2 * 24 * 60 * 60
    assert report["verdict"] == "FAIL"


def test_backup_cli_alerts_on_postgres_dump_failure_without_leaking_uri(
    monkeypatch, tmp_path, capsys
):
    database_password = "primary-secret-do-not-print"
    monkeypatch.setenv(
        "DATABASE_URL",
        f"postgresql://fastmail:{database_password}@primary-db/fastmail",
    )
    monkeypatch.setenv(
        "BACKUP_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii")
    )
    alerts = []
    monkeypatch.setattr(
        backup_restore,
        "send_alert",
        lambda *args, **kwargs: alerts.append((args, kwargs)) or True,
    )
    monkeypatch.setattr(
        backup_restore.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=1,
            stdout=b"",
            stderr=database_password.encode(),
        ),
    )

    result = backup_restore.main(
        ["backup", "--output", str(tmp_path / "failed-backup.fmb")]
    )
    output = capsys.readouterr()

    assert result != 0
    assert alerts[0][0][1] == "backup_failure"
    assert database_password not in output.out + output.err
