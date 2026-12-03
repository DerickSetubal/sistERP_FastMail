from __future__ import annotations

import json
import threading

import pytest
from flask import Flask, jsonify, request
from werkzeug.serving import make_server

from scripts.load_check import main


def _start_synthetic_server(app):
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_port}"


def test_load_check_reports_route_latency_status_and_transport_metrics(
    monkeypatch, capsys
):
    app = Flask(__name__)

    @app.before_request
    def require_test_header():
        if request.headers.get("X-Test-Header") != "synthetic-only":
            return jsonify({"error": "missing header"}), 403
        return None

    @app.post("/consulta/entregas")
    def query():
        form = request.form
        if (
            form.get("csrf_token") != "synthetic-csrf-token"
            or form.get("cod_barras") != "SYNTHETIC-BARCODE"
        ):
            return jsonify({"error": "invalid synthetic query"}), 400
        return jsonify({"result": "synthetic"}), 200

    @app.get("/operacao/listas")
    def listing():
        return jsonify({"items": []}), 200

    @app.get("/relatorios/entregadores/pendencias")
    def export():
        return "synthetic,csv\n", 200, {"Content-Type": "text/csv"}

    @app.post("/consulta/api/digitalizacao")
    def scan_api():
        payload = request.get_json()
        if request.headers.get("X-API-Key") != "synthetic-api-key":
            return jsonify({"error": "unauthorized"}), 401
        if (
            payload.get("codigo_barras") != "SYNTHETIC-SCAN-BARCODE"
            or not payload.get("imagem_base64", "").startswith("/9j/")
        ):
            return jsonify({"error": "invalid synthetic scan"}), 400
        return jsonify({"ok": True}), 201

    @app.get("/synthetic-failure")
    def synthetic_failure():
        return "synthetic failure", 503

    monkeypatch.setenv("LOAD_CHECK_HEADERS_JSON", '{"X-Test-Header":"synthetic-only"}')
    monkeypatch.setenv("LOAD_CHECK_CSRF_TOKEN", "synthetic-csrf-token")
    monkeypatch.setenv("LOAD_CHECK_QUERY_BARCODE", "SYNTHETIC-BARCODE")
    monkeypatch.setenv("LOAD_CHECK_API_KEY", "synthetic-api-key")
    monkeypatch.setenv("LOAD_CHECK_API_BARCODE", "SYNTHETIC-SCAN-BARCODE")
    server, thread, base_url = _start_synthetic_server(app)
    try:
        exit_code = main(
            [
                "--base-url",
                base_url,
                "--route",
                "consulta=POST:/consulta/entregas",
                "--route",
                "listing=GET:/operacao/listas",
                "--route",
                "export=GET:/relatorios/entregadores/pendencias?export=csv",
                "--route",
                "scan_api=POST:/consulta/api/digitalizacao",
                "--route",
                "failure=GET:/synthetic-failure",
                "--requests",
                "10",
                "--concurrency",
                "2",
                "--rate-limit",
                "10",
                "--timeout",
                "2",
                "--allow-mutations",
            ]
        )
        output = capsys.readouterr().out
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()

    assert exit_code == 0
    report = json.loads(output)
    assert report["totals"]["requests"] == 10
    assert report["totals"]["status_counts"]["2xx"] == 8
    assert report["totals"]["status_counts"]["5xx"] == 2
    assert report["totals"]["error_rate"] == 0.2
    assert report["totals"]["latency_ms"]["p50"] >= 0
    assert (
        report["totals"]["latency_ms"]["p95"]
        >= report["totals"]["latency_ms"]["p50"]
    )
    assert (
        report["totals"]["latency_ms"]["p99"]
        >= report["totals"]["latency_ms"]["p95"]
    )
    assert report["parameters"]["scan_payload_bytes"] == 1024
    assert all(route["requests"] == 2 for route in report["routes"])
    assert all(
        {"p50", "p95", "p99"} <= set(route["latency_ms"])
        for route in report["routes"]
    )
    assert "synthetic-api-key" not in output
    assert "SYNTHETIC-SCAN-BARCODE" not in output
    assert "/consulta/" not in output


def test_load_check_duration_mode_stays_within_bounded_parameters(capsys):
    app = Flask(__name__)

    @app.get("/healthz")
    def health():
        return "ok", 200

    server, thread, base_url = _start_synthetic_server(app)
    try:
        exit_code = main(
            [
                "--base-url",
                base_url,
                "--route",
                "health=GET:/healthz",
                "--duration-seconds",
                "0.5",
                "--concurrency",
                "2",
                "--rate-limit",
                "4",
            ]
        )
        report = json.loads(capsys.readouterr().out)
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()

    assert exit_code == 0
    assert 1 <= report["totals"]["requests"] <= 2
    assert report["parameters"]["duration_seconds"] == 0.5
    assert report["totals"]["error_rate"] == 0


def test_load_check_refuses_unsafe_targets_headers_and_mutations(
    monkeypatch, capsys
):
    with pytest.raises(SystemExit) as rejected_target:
        main(
            [
                "--base-url",
                "https://example.invalid",
                "--route",
                "health=GET:/healthz",
                "--requests",
                "1",
            ]
        )
    assert rejected_target.value.code == 2
    assert "target host is not allowed" in capsys.readouterr().err

    with pytest.raises(SystemExit) as rejected_mutation:
        main(
            [
                "--base-url",
                "http://127.0.0.1:5000",
                "--route",
                "scan_api=POST:/consulta/api/digitalizacao",
                "--requests",
                "1",
            ]
        )
    assert rejected_mutation.value.code == 2
    assert "requires --allow-mutations" in capsys.readouterr().err

    with pytest.raises(SystemExit) as rejected_scan_path:
        main(
            [
                "--base-url",
                "http://127.0.0.1:5000",
                "--route",
                "scan_api=POST:/other",
                "--requests",
                "1",
                "--allow-mutations",
            ]
        )
    assert rejected_scan_path.value.code == 2
    assert "must target /consulta/api/digitalizacao" in capsys.readouterr().err

    monkeypatch.setenv("LOAD_CHECK_HEADERS_JSON", '{"Host":"example.invalid"}')
    with pytest.raises(SystemExit) as rejected_header:
        main(
            [
                "--base-url",
                "http://127.0.0.1:5000",
                "--route",
                "health=GET:/healthz",
                "--requests",
                "1",
            ]
        )
    assert rejected_header.value.code == 2
    assert "contains an invalid header" in capsys.readouterr().err
