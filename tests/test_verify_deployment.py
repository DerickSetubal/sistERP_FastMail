from __future__ import annotations

import json
from urllib.parse import urlsplit

import pytest
from flask import Response

from config import TestConfig
from fastmail import create_app
from scripts import verify_deployment


class FlaskResponseAdapter:
    def __init__(self, response: Response):
        self.status = response.status_code
        self.headers = response.headers
        self._body = response.get_data()
        self._position = 0

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            size = len(self._body) - self._position
        content = self._body[self._position : self._position + size]
        self._position += len(content)
        return content

    def close(self) -> None:
        return None


class FlaskTestOpener:
    def __init__(self, app, mutation=None):
        self.app = app
        self.mutation = mutation
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        requested_url = urlsplit(request.full_url)
        headers = dict(request.header_items())
        headers["X-Forwarded-Proto"] = requested_url.scheme
        response = self.app.test_client().open(
            requested_url.path,
            method=request.get_method(),
            base_url="http://qa.synthetic.test",
            headers=headers,
            data=request.data,
        )
        if self.mutation:
            self.mutation(requested_url.path, request.get_method(), response)
        return FlaskResponseAdapter(response)


def _test_app(*, secure_cookies: bool = True):
    class DeploymentConfig(TestConfig):
        WTF_CSRF_ENABLED = True
        TRUSTED_PROXY_COUNT = 1
        ENABLE_HSTS = True
        SESSION_COOKIE_SECURE = secure_cookies

    return create_app(DeploymentConfig)


def test_verifier_checks_wsgi_through_trusted_https_proxy_and_writes_safe_report(
    monkeypatch, tmp_path, capsys
):
    opener = FlaskTestOpener(_test_app())
    monkeypatch.setattr(
        verify_deployment, "build_opener", lambda handler: opener
    )
    report_path = tmp_path / "deployment-report.json"
    api_key_sentinel = "verify-deployment-wrong-key"

    exit_code = verify_deployment.main(
        [
            "--base-url",
            "https://qa.synthetic.test",
            "--require-https",
            "--json-report",
            str(report_path),
        ]
    )

    stdout = capsys.readouterr().out
    report_text = report_path.read_text(encoding="utf-8")
    report = json.loads(report_text)
    assert exit_code == 0
    assert report["overall"] == "PASS"
    assert report["base_scheme"] == "https"
    assert {check["name"] for check in report["checks"]} >= {
        "healthz",
        "debug_console",
        "scan_api_invalid_no_key",
        "scan_api_valid_no_key",
        "scan_api_invalid_wrong_key",
        "scan_api_valid_wrong_key",
        "scan_api_valid_default_key",
        "login_csrf",
        "content_security_policy",
        "x_content_type_options",
        "referrer_policy",
        "session_cookie_httponly",
        "session_cookie_samesite",
        "session_cookie_secure",
        "strict_transport_security",
    }
    assert all(check["status"] == "PASS" for check in report["checks"])
    assert report == json.loads(stdout)
    assert api_key_sentinel not in report_text
    assert "SYNTHETIC-VERIFY-DEPLOYMENT" not in report_text
    assert "Set-Cookie" not in report_text
    scan_requests = [
        request
        for request in opener.requests
        if urlsplit(request.full_url).path == "/consulta/api/digitalizacao"
    ]
    assert len(scan_requests) == 5
    assert all(request.get_method() == "POST" for request in scan_requests)


def test_http_proxy_mode_does_not_require_hsts_or_secure_cookie():
    opener = FlaskTestOpener(_test_app(secure_cookies=False))

    report = verify_deployment.verify_deployment(
        "http://qa.synthetic.test",
        opener=opener,
    )

    assert report["overall"] == "PASS"
    check_names = {check["name"] for check in report["checks"]}
    assert "session_cookie_secure" not in check_names
    assert "strict_transport_security" not in check_names
    health_request = next(
        request for request in opener.requests if request.full_url.endswith("/healthz")
    )
    assert health_request.full_url.startswith("http://")


@pytest.mark.parametrize(
    ("missing_control", "failed_check"),
    [
        ("health_body", "healthz"),
        ("console", "debug_console"),
        ("scan_status", "scan_api_valid_no_key"),
        ("csrf_status", "login_csrf"),
        ("csp", "content_security_policy"),
        ("nosniff", "x_content_type_options"),
        ("referrer", "referrer_policy"),
        ("httponly", "session_cookie_httponly"),
        ("samesite", "session_cookie_samesite"),
        ("secure", "session_cookie_secure"),
        ("hsts", "strict_transport_security"),
    ],
)
def test_verifier_fails_when_a_required_control_is_missing(
    missing_control, failed_check
):
    def remove_control(path, method, response):
        if missing_control == "health_body" and path == "/healthz":
            response.set_data(b"Traceback: internal failure")
        elif missing_control == "console" and path == "/console":
            response.status_code = 200
            response.set_data(b"Werkzeug debugger PIN: 123456")
        elif (
            missing_control == "scan_status"
            and path == "/consulta/api/digitalizacao"
        ):
            response.status_code = 400
        elif (
            missing_control == "csrf_status"
            and path == "/auth/login"
            and method == "POST"
        ):
            response.status_code = 302
        elif path == "/auth/login" and method == "GET":
            if missing_control == "csp":
                response.headers.pop("Content-Security-Policy", None)
            elif missing_control == "nosniff":
                response.headers.pop("X-Content-Type-Options", None)
            elif missing_control == "referrer":
                response.headers.pop("Referrer-Policy", None)
            elif missing_control in {"httponly", "samesite", "secure"}:
                cookies = response.headers.getlist("Set-Cookie")
                response.headers.remove("Set-Cookie")
                for cookie in cookies:
                    if cookie.startswith("session="):
                        if missing_control == "httponly":
                            cookie = cookie.replace("; HttpOnly", "")
                        elif missing_control == "samesite":
                            cookie = cookie.replace("; SameSite=Lax", "")
                        elif missing_control == "secure":
                            cookie = cookie.replace("; Secure", "")
                    response.headers.add("Set-Cookie", cookie)
            elif missing_control == "hsts":
                response.headers.pop("Strict-Transport-Security", None)

    opener = FlaskTestOpener(_test_app(), mutation=remove_control)

    report = verify_deployment.verify_deployment(
        "https://qa.synthetic.test",
        require_https=True,
        opener=opener,
    )

    failures = {
        check["name"]
        for check in report["checks"]
        if check["status"] == "FAIL"
    }
    assert report["overall"] == "FAIL"
    assert failed_check in failures


def test_require_https_rejects_http_and_report_never_contains_url_credentials():
    report = verify_deployment.verify_deployment(
        "http://127.0.0.1:8000",
        require_https=True,
    )
    assert report["overall"] == "FAIL"
    assert report["checks"][0]["name"] == "https_required"

    with pytest.raises(ValueError, match="base URL"):
        verify_deployment.verify_deployment(
            "https://user:secret@qa.synthetic.test/private"
        )
