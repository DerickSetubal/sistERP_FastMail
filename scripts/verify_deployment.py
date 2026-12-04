from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]
REQUEST_TIMEOUT_SECONDS = 8
MAX_RESPONSE_BYTES = 1024 * 1024
_HEALTH_SENSITIVE = re.compile(
    rb"traceback|stack trace|werkzeug|debugger|sqlalchemy|psycopg|sqlite|"
    rb"(?:flask|waitress|gunicorn|python)[/ ]\d|"
    rb"secret[_ -]?key|api[_ -]?key\s*[:=]|password\s*[:=]",
    re.IGNORECASE,
)
_CONSOLE_SENSITIVE = re.compile(
    rb"werkzeug|debugger|debug console|debugger pin|\bpin\s*:",
    re.IGNORECASE,
)


class NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _validate_base_url(base_url: str) -> tuple[str, str]:
    try:
        parsed = urlsplit(base_url)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("base URL inválida.") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "base URL deve ser uma origem HTTP(S), sem credenciais, caminho ou query."
        )
    return base_url.rstrip("/"), parsed.scheme


def _header_values(headers: Any, name: str) -> list[str]:
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        return [str(value) for value in (get_all(name) or [])]
    getlist = getattr(headers, "getlist", None)
    if callable(getlist):
        return [str(value) for value in getlist(name)]
    value = headers.get(name)
    return [str(value)] if value is not None else []


def _response(opener: Any, url: str, method: str, body: bytes | None = None,
              headers: dict[str, str] | None = None) -> dict[str, Any]:
    request = Request(url, data=body, headers=headers or {}, method=method)
    try:
        response = opener.open(request, timeout=REQUEST_TIMEOUT_SECONDS)
    except HTTPError as error:
        response = error
    except (URLError, TimeoutError, OSError, ValueError):
        return {"status": None, "headers": Message(), "body": b"", "error": True}

    try:
        content = response.read(MAX_RESPONSE_BYTES + 1)
        too_large = len(content) > MAX_RESPONSE_BYTES
        return {
            "status": getattr(response, "status", getattr(response, "code", None)),
            "headers": response.headers,
            "body": content[:MAX_RESPONSE_BYTES],
            "error": too_large,
        }
    except (URLError, TimeoutError, OSError, ValueError):
        return {"status": getattr(response, "status", None),
                "headers": response.headers, "body": b"", "error": True}
    finally:
        response.close()


def _check(
    name: str,
    passed: bool,
    detail: str,
    http_status: int | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": name,
        "status": "PASS" if passed else "FAIL",
        "detail": detail,
    }
    if http_status is not None:
        result["http_status"] = http_status
    return result


def _http_ok(result: dict[str, Any], status: int) -> bool:
    return result["status"] == status and not result["error"]


def _api_body(valid: bool) -> bytes:
    if not valid:
        return b"{}"
    return json.dumps(
        {
            "codigo_barras": "SYNTHETIC-VERIFY-DEPLOYMENT",
            "nome_arquivo": "verify-deployment.jpg",
            "imagem_base64": base64.b64encode(
                b"\xff\xd8\xffsynthetic-image"
            ).decode("ascii"),
        },
        separators=(",", ":"),
    ).encode("utf-8")


def _session_cookie(headers: Any) -> str | None:
    for value in _header_values(headers, "Set-Cookie"):
        if value.partition("=")[0].strip().lower() == "session":
            return value
    return None


def verify_deployment(
    base_url: str,
    require_https: bool = False,
    opener: Any | None = None,
) -> dict[str, Any]:
    base_url, scheme = _validate_base_url(base_url)
    checks: list[dict[str, Any]] = []
    if require_https and scheme != "https":
        checks.append(
            _check(
                "https_required",
                False,
                "Modo produção exige base URL HTTPS.",
            )
        )
        return {
            "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
            "base_scheme": scheme,
            "require_https": require_https,
            "overall": "FAIL",
            "checks": checks,
        }

    client = opener or build_opener(NoRedirectHandler())

    health = _response(client, base_url + "/healthz", "GET")
    health_headers = " ".join(
        f"{name}: {value}" for name, value in health["headers"].items()
    ).encode("utf-8", errors="replace")
    health_body_safe = not _HEALTH_SENSITIVE.search(health["body"] + health_headers)
    checks.append(
        _check(
            "healthz",
            _http_ok(health, 200) and health_body_safe,
            "GET /healthz deve retornar 200 sem stack trace, versão interna ou segredos.",
            health["status"],
        )
    )

    console = _response(client, base_url + "/console", "GET")
    checks.append(
        _check(
            "debug_console",
            _http_ok(console, 404)
            and not _CONSOLE_SENSITIVE.search(console["body"]),
            "GET /console deve retornar 404 sem sinais de Werkzeug debugger/PIN.",
            console["status"],
        )
    )

    api_url = base_url + "/consulta/api/digitalizacao"
    api_cases = (
        ("scan_api_invalid_no_key", False, None),
        ("scan_api_valid_no_key", True, None),
        ("scan_api_invalid_wrong_key", False, "verify-deployment-wrong-key"),
        ("scan_api_valid_wrong_key", True, "verify-deployment-wrong-key"),
        ("scan_api_valid_default_key", True, "fastmail-scan-key"),
    )
    for name, valid_payload, api_key in api_cases:
        request_headers = {"Content-Type": "application/json"}
        if api_key is not None:
            request_headers["X-API-Key"] = api_key
        result = _response(
            client,
            api_url,
            "POST",
            _api_body(valid_payload),
            request_headers,
        )
        checks.append(
            _check(
                name,
                _http_ok(result, 401),
                "POST sem credencial válida deve retornar estritamente 401.",
                result["status"],
            )
        )

    csrf_body = urlencode(
        {
            "username": "SYNTHETIC-QA-INVALID",
            "password": "SYNTHETIC-QA-INVALID",
        }
    ).encode("utf-8")
    csrf_result = _response(
        client,
        base_url + "/auth/login",
        "POST",
        csrf_body,
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    checks.append(
        _check(
            "login_csrf",
            csrf_result["status"] in {400, 403} and not csrf_result["error"],
            "POST /auth/login sem token CSRF deve retornar 400 ou 403.",
            csrf_result["status"],
        )
    )

    login_page = _response(client, base_url + "/auth/login", "GET")
    login_headers = login_page["headers"]
    csp_values = _header_values(login_headers, "Content-Security-Policy")
    csp = ";".join(csp_values).lower()
    checks.append(
        _check(
            "content_security_policy",
            _http_ok(login_page, 200)
            and "frame-ancestors 'none'" in csp
            and "base-uri 'self'" in csp,
            "CSP deve incluir frame-ancestors 'none' e base-uri 'self'.",
            login_page["status"],
        )
    )
    nosniff = _header_values(login_headers, "X-Content-Type-Options")
    checks.append(
        _check(
            "x_content_type_options",
            _http_ok(login_page, 200)
            and any(value.strip().lower() == "nosniff" for value in nosniff),
            "X-Content-Type-Options deve ser nosniff.",
            login_page["status"],
        )
    )
    referrer = _header_values(login_headers, "Referrer-Policy")
    checks.append(
        _check(
            "referrer_policy",
            _http_ok(login_page, 200) and any(value.strip() for value in referrer),
            "Referrer-Policy deve estar presente.",
            login_page["status"],
        )
    )

    cookie = _session_cookie(login_headers)
    cookie_parts = [part.strip() for part in cookie.split(";")] if cookie else []
    cookie_attributes = {part.lower() for part in cookie_parts[1:]}
    checks.append(
        _check(
            "session_cookie_httponly",
            _http_ok(login_page, 200) and "httponly" in cookie_attributes,
            "Cookie de sessão deve incluir HttpOnly.",
            login_page["status"],
        )
    )
    checks.append(
        _check(
            "session_cookie_samesite",
            _http_ok(login_page, 200)
            and any(part.startswith("samesite=") for part in cookie_attributes),
            "Cookie de sessão deve declarar SameSite.",
            login_page["status"],
        )
    )
    if scheme == "https":
        checks.append(
            _check(
                "session_cookie_secure",
                _http_ok(login_page, 200) and "secure" in cookie_attributes,
                "Cookie de sessão HTTPS deve incluir Secure.",
                login_page["status"],
            )
        )
        hsts = _header_values(login_headers, "Strict-Transport-Security")
        checks.append(
            _check(
                "strict_transport_security",
                _http_ok(login_page, 200)
                and any(
                    re.search(r"(?:^|;)\s*max-age=\d+", value, re.IGNORECASE)
                    for value in hsts
                ),
                "Resposta HTTPS deve incluir Strict-Transport-Security com max-age.",
                login_page["status"],
            )
        )

    overall = (
        "PASS"
        if all(check["status"] == "PASS" for check in checks)
        else "FAIL"
    )
    return {
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "base_scheme": scheme,
        "require_https": require_https,
        "overall": overall,
        "checks": checks,
    }


def _write_json_report(path_value: str | Path, report: dict[str, Any]) -> None:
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


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verifica controles HTTP/HTTPS pós-deploy sem autenticação."
    )
    parser.add_argument("--base-url", required=True, help="Origem HTTP(S) do ambiente.")
    parser.add_argument(
        "--require-https",
        action="store_true",
        help="Falha se a origem não usar HTTPS (recomendado para produção).",
    )
    parser.add_argument(
        "--json-report",
        help="Caminho para salvar o laudo sanitizado em JSON.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    arguments = parser.parse_args(argv)
    try:
        report = verify_deployment(
            arguments.base_url,
            require_https=arguments.require_https,
        )
    except ValueError as exc:
        parser.error(str(exc))

    if arguments.json_report:
        try:
            _write_json_report(arguments.json_report, report)
        except OSError:
            print("ERRO: não foi possível gravar o laudo JSON.", file=sys.stderr)
            return 1

    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report["overall"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
