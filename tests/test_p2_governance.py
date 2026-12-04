import json
import os
import time
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from config import TestConfig
from fastmail import create_app
from fastmail.models import (
    AuditLog,
    Entrega,
    EntregaDigitalizacao,
    EntregaEvento,
    SacOcorrencia,
)
from fastmail.security.alerts import SecurityAlertManager
from scripts import backup_restore
from scripts.retention_purge import main as purge_main


def _database_url(path):
    return "sqlite:///" + path.as_posix()


def test_retention_cli_defaults_to_dry_run_and_execute_purges_expired_data(
    tmp_path, capsys
):
    database_path = tmp_path / "retention.sqlite"
    engine = create_engine(_database_url(database_path))
    from fastmail.extensions import db

    db.metadata.create_all(engine)

    uploads = tmp_path / "instance" / "uploads" / "digitalizacoes"
    uploads.mkdir(parents=True)
    scan_file = uploads / "scan.pdf"
    scan_file.write_bytes(b"private scan")
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    expired_backup = backup_dir / "expired.fmb"
    expired_backup.write_bytes(b"encrypted")
    old_mtime = time.time() - 120 * 24 * 60 * 60
    os.utime(expired_backup, (old_mtime, old_mtime))

    with Session(engine) as session:
        delivery = Entrega(
            codigo_entrega="RETENTION-OLD",
            codigo_barras="RETENTION-OLD-BARCODE",
            status_codigo="ENTREGUE",
            status_label="Entregue",
            finalizado=True,
            data_baixa=date.today() - timedelta(days=800),
        )
        session.add(delivery)
        session.flush()
        delivery_id = delivery.id
        pending_delivery = Entrega(
            codigo_entrega="RETENTION-PENDING",
            codigo_barras="RETENTION-PENDING-BARCODE",
            status_codigo="PENDENTE",
            status_label="Pendente",
            finalizado=False,
            data_movimento=date.today() - timedelta(days=800),
        )
        session.add_all(
            [
                pending_delivery,
                EntregaDigitalizacao(
                    entrega_id=delivery_id,
                    nome_arquivo="scan.pdf",
                    caminho_relativo="uploads/digitalizacoes/scan.pdf",
                    created_at=datetime.now() - timedelta(days=800),
                ),
                EntregaEvento(
                    entrega_id=delivery_id,
                    status_codigo="ENTREGUE",
                    status_label="Entregue",
                    descricao="private event",
                ),
                SacOcorrencia(
                    protocolo="SAC-RETENTION-OLD",
                    entrega_id=delivery_id,
                    motivo="Atraso na Entrega",
                    descricao="private complaint",
                ),
                AuditLog(
                    acao="ENTREGA",
                    entidade="Entrega",
                    entidade_id=str(delivery_id),
                    resumo="private audit information",
                    detalhes_json='{"recipient":"Person Name"}',
                    ip_origem="192.0.2.4",
                    created_at=datetime.now() - timedelta(days=10),
                ),
            ]
        )
        session.commit()

    arguments = [
        "--database-url",
        _database_url(database_path),
        "--uploads-dir",
        str(uploads),
        "--backup-dir",
        str(backup_dir),
    ]
    assert purge_main(arguments) == 0
    dry_run = json.loads(capsys.readouterr().out)
    assert dry_run["mode"] == "dry-run"
    assert dry_run["deliveries_expired"] == 1
    assert dry_run["audit_logs_anonymized"] == 1
    assert dry_run["digitalizations_expired"] == 1
    assert dry_run["backups_expired"] == 1
    assert scan_file.exists()
    assert expired_backup.exists()
    with Session(engine) as session:
        assert session.get(Entrega, delivery_id) is not None
        assert session.scalar(
            select(Entrega).where(
                Entrega.codigo_entrega == "RETENTION-PENDING"
            )
        ) is not None
        assert session.scalar(select(AuditLog).limit(1)).resumo == (
            "private audit information"
        )

    assert purge_main(arguments + ["--execute"]) == 0
    executed = json.loads(capsys.readouterr().out)
    assert executed["mode"] == "execute"
    assert executed["deliveries_expired"] == 1
    assert executed["digitalization_files_removed"] == 1
    assert executed["backup_files_removed"] == 1
    assert not scan_file.exists()
    assert not expired_backup.exists()
    with Session(engine) as session:
        assert session.get(Entrega, delivery_id) is None
        assert session.scalar(
            select(Entrega).where(
                Entrega.codigo_entrega == "RETENTION-PENDING"
            )
        ) is not None
        audit = session.scalar(select(AuditLog).limit(1))
        assert audit.usuario_nome == "RETENCAO"
        assert audit.entidade_id == ""
        assert audit.resumo == "Evento anonimizado por política de retenção"
        assert audit.detalhes_json == "{}"
        assert audit.ip_origem == ""
        assert session.scalar(select(EntregaEvento.id).limit(1)) is None
        assert session.scalar(select(SacOcorrencia.id).limit(1)) is None

    engine.dispose()


def test_retention_cli_rejects_scan_path_traversal_without_writing(
    tmp_path, capsys
):
    database_path = tmp_path / "retention.sqlite"
    engine = create_engine(_database_url(database_path))
    from fastmail.extensions import db

    db.metadata.create_all(engine)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    outside = tmp_path / "private.pdf"
    outside.write_bytes(b"must remain")
    with Session(engine) as session:
        delivery = Entrega(
            codigo_entrega="RETENTION-PATH",
            codigo_barras="RETENTION-PATH-BARCODE",
            status_codigo="ENTREGUE",
            status_label="Entregue",
            finalizado=True,
            data_baixa=date.today() - timedelta(days=800),
        )
        session.add(delivery)
        session.flush()
        session.add(
            EntregaDigitalizacao(
                entrega_id=delivery.id,
                nome_arquivo="private.pdf",
                caminho_relativo="uploads/digitalizacoes/../../private.pdf",
                created_at=datetime.now() - timedelta(days=800),
            )
        )
        session.commit()

    assert purge_main(
        [
            "--database-url",
            _database_url(database_path),
            "--uploads-dir",
            str(uploads),
            "--execute",
        ]
    ) == 1
    output = capsys.readouterr()
    assert json.loads(output.err)["mode"] == "failed"
    assert "private.pdf" not in output.err
    assert outside.read_bytes() == b"must remain"
    with Session(engine) as session:
        assert session.scalar(select(Entrega.id).limit(1)) is not None
    engine.dispose()


def test_retention_cli_restores_files_when_database_transaction_fails(
    tmp_path, capsys
):
    database_path = tmp_path / "retention-rollback.sqlite"
    engine = create_engine(_database_url(database_path))
    from fastmail.extensions import db

    db.metadata.create_all(engine)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    scan_file = uploads / "scan.pdf"
    scan_file.write_bytes(b"private scan")
    with Session(engine) as session:
        delivery = Entrega(
            codigo_entrega="RETENTION-ROLLBACK",
            codigo_barras="RETENTION-ROLLBACK-BARCODE",
            status_codigo="ENTREGUE",
            status_label="Entregue",
            finalizado=True,
            data_baixa=date.today() - timedelta(days=800),
        )
        session.add(delivery)
        session.flush()
        session.add(
            EntregaDigitalizacao(
                entrega_id=delivery.id,
                nome_arquivo="scan.pdf",
                caminho_relativo="uploads/digitalizacoes/scan.pdf",
                created_at=datetime.now() - timedelta(days=800),
            )
        )
        session.commit()
        session.connection().exec_driver_sql(
            "CREATE TRIGGER reject_delivery_delete "
            "BEFORE DELETE ON entregas BEGIN SELECT RAISE(ABORT, 'blocked'); END"
        )
        session.commit()

    assert purge_main(
        [
            "--database-url",
            _database_url(database_path),
            "--uploads-dir",
            str(uploads),
            "--execute",
        ]
    ) == 1
    output = capsys.readouterr()
    assert json.loads(output.err)["mode"] == "failed"
    assert "RETENTION-ROLLBACK" not in output.err
    assert scan_file.read_bytes() == b"private scan"
    with Session(engine) as session:
        assert session.scalar(select(Entrega.id).limit(1)) is not None
        assert session.scalar(select(EntregaDigitalizacao.id).limit(1)) is not None
    engine.dispose()


def test_http_security_alerts_are_aggregated_and_exclude_request_data(
    monkeypatch,
):
    sent = []

    class FakeResponse:
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeOpener:
        def open(self, request, timeout):
            sent.append((request, timeout))
            return FakeResponse()

    monkeypatch.setattr(
        "fastmail.security.alerts.build_opener", lambda handler: FakeOpener()
    )

    class AlertConfig(TestConfig):
        ALERT_WEBHOOK_URL = "https://alerts.example.test/hook?token=webhook-secret"
        ALERT_THRESHOLD = 2
        ALERT_WINDOW_SECONDS = 60
        ALERT_COOLDOWN_SECONDS = 300

    app = create_app(AlertConfig)

    @app.get("/test-forbidden")
    def test_forbidden():
        return "denied", 403

    client = app.test_client()
    sensitive_url = "/test-forbidden?email=person@example.test&recipient=Private+Name"
    assert client.get(sensitive_url).status_code == 403
    assert client.get(sensitive_url).status_code == 403
    assert len(sent) == 1

    request, timeout = sent[0]
    payload = json.loads(request.data)
    assert timeout == 3
    assert payload["event"] == "http_403_burst"
    assert payload["metrics"] == {"count": 2, "window_seconds": 60}
    encoded_payload = request.data.decode("utf-8")
    for private_value in (
        "person@example.test",
        "Private Name",
        "webhook-secret",
        "test-forbidden",
    ):
        assert private_value not in encoded_payload
    assert urlsplit(request.full_url).scheme == "https"


def test_alert_sender_only_serializes_allowlisted_metadata(monkeypatch):
    captured = []

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeOpener:
        def open(self, request, timeout):
            captured.append(request.data.decode("utf-8"))
            return FakeResponse()

    monkeypatch.setattr(
        "fastmail.security.alerts.build_opener", lambda handler: FakeOpener()
    )
    manager = SecurityAlertManager(
        "https://alerts.example.test/hook",
        threshold=1,
        window_seconds=30,
        cooldown_seconds=10,
    )
    manager.notify(
        "backup_failure",
        action="backup",
        recipient="private@example.test",
        secret="sensitive-token",
    )
    payload = json.loads(captured[0])
    assert payload["event"] == "backup_failure"
    assert payload["metrics"] == {"action": "backup"}
    assert "private@example.test" not in captured[0]
    assert "sensitive-token" not in captured[0]

    for status in (401, 403, 429):
        manager.observe_status(status)
        manager.observe_status(status)
    events = [json.loads(payload)["event"] for payload in captured[1:]]
    assert events == [
        "http_401_burst",
        "http_403_burst",
        "http_429_burst",
    ]


def test_backup_cli_reports_missing_encryption_key_as_safe_alert(
    monkeypatch, tmp_path, capsys
):
    alerts = []
    monkeypatch.delenv("BACKUP_ENCRYPTION_KEY", raising=False)
    monkeypatch.setattr(
        backup_restore,
        "send_alert",
        lambda url, event, **metrics: alerts.append((url, event, metrics)) or True,
    )
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://alerts.example.test/hook")

    result = backup_restore.main(
        ["backup", "--output", str(tmp_path / "backup.fmb")]
    )
    assert result == 2
    assert alerts == [
        (
            "https://alerts.example.test/hook",
            "backup_failure",
            {"action": "backup"},
        )
    ]
    assert "BACKUP_ENCRYPTION_KEY" in capsys.readouterr().err
