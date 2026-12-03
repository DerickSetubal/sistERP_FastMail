import json
import sqlite3
from pathlib import Path

from cryptography.fernet import Fernet

from scripts import drill_restore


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

    result = drill_restore.main(
        [
            "--uploads-dir",
            str(uploads),
            "--temp-parent",
            str(tmp_path),
        ]
    )
    assert result == 0
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert report["status"] == "ok"
    assert report["database_kind"] == "sqlite"
    assert report["integrity_check"] == "ok"
    assert report["tables_verified"] == 2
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

    assert sorted(path.name for path in Path(tmp_path).iterdir()) == [
        "source.sqlite",
        "uploads",
    ]
