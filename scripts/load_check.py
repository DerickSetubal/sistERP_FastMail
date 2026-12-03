from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import math
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


MAX_REQUESTS = 1000
MAX_CONCURRENCY = 8
MAX_DURATION_SECONDS = 60.0
MAX_RATE_PER_SECOND = 10.0
MAX_TIMEOUT_SECONDS = 10.0
MAX_SCAN_API_REQUESTS = 50
MAX_SCAN_API_DURATION_SECONDS = 30.0
MAX_ROUTES = 16
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
HEADER_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+\Z")


@dataclass(frozen=True)
class Route:
    label: str
    method: str
    path: str


@dataclass(frozen=True)
class RequestResult:
    label: str
    status: int | None
    latency_ms: float
    response_bytes: int
    transport_error: bool
    response_limit_error: bool


class NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _positive_number(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive number") from exc
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return number


def _positive_integer(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive integer") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _parse_route(value: str) -> Route:
    try:
        label, target = value.split("=", 1)
        method, path = target.split(":", 1)
    except ValueError as exc:
        raise ValueError("routes must use LABEL=METHOD:/path syntax") from exc
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", label):
        raise ValueError("route labels must contain only letters, digits, '_' or '-'.")
    method = method.upper()
    if method not in {"GET", "POST"}:
        raise ValueError("only GET and POST routes are supported.")
    if (
        not path.startswith("/")
        or path.startswith("//")
        or "\\" in path
        or any(ord(char) < 32 for char in path)
    ):
        raise ValueError("route paths must be local absolute paths.")
    route = Route(label=label, method=method, path=path)
    if label == "scan_api" and method != "POST":
        raise ValueError("scan_api must use POST.")
    if label == "scan_api" and path.split("?", 1)[0] != "/consulta/api/digitalizacao":
        raise ValueError("scan_api must target /consulta/api/digitalizacao.")
    if method == "POST" and label not in {"consulta", "scan_api"}:
        raise ValueError("POST is limited to consulta and the guarded scan_api route.")
    if label == "consulta" and path.split("?", 1)[0] != "/consulta/entregas":
        raise ValueError("consulta must target /consulta/entregas.")
    return route


def _validate_target(base_url: str, allowed_hosts: set[str]) -> str:
    parsed = urlsplit(base_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("base URL must be an HTTP(S) origin without credentials or path.")

    host = parsed.hostname.lower().rstrip(".")
    is_loopback = host == "localhost"
    try:
        is_loopback = is_loopback or ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass
    if not is_loopback and host not in allowed_hosts:
        raise ValueError(
            "target host is not allowed; use loopback or configure "
            "LOAD_CHECK_ALLOWED_HOSTS for an authorized test host."
        )
    return base_url.rstrip("/")


def _headers_from_environment() -> dict[str, str]:
    raw_headers = os.environ.get("LOAD_CHECK_HEADERS_JSON", "")
    if not raw_headers:
        return {}
    try:
        headers = json.loads(raw_headers)
    except json.JSONDecodeError as exc:
        raise ValueError("LOAD_CHECK_HEADERS_JSON must contain a JSON object.") from exc
    if not isinstance(headers, dict):
        raise ValueError("LOAD_CHECK_HEADERS_JSON must contain a JSON object.")

    normalized = {}
    for name, value in headers.items():
        if (
            not isinstance(name, str)
            or not HEADER_NAME.fullmatch(name)
            or not isinstance(value, str)
            or "\r" in value
            or "\n" in value
            or name.lower()
            in {
                "connection",
                "content-length",
                "host",
                "proxy-authorization",
                "transfer-encoding",
                "x-api-key",
            }
            or len(value) > 8192
        ):
            raise ValueError("LOAD_CHECK_HEADERS_JSON contains an invalid header.")
        normalized[name] = value
    header_size = sum(len(name) + len(value) for name, value in normalized.items())
    if len(normalized) > 20 or header_size > 16384:
        raise ValueError("LOAD_CHECK_HEADERS_JSON exceeds the header budget.")
    return normalized


def _consume_response(response, byte_limit: int) -> tuple[int, bool]:
    byte_count = 0
    while True:
        chunk = response.read(min(64 * 1024, byte_limit - byte_count + 1))
        if not chunk:
            return byte_count, False
        byte_count += len(chunk)
        if byte_count > byte_limit:
            return byte_count, True


def _quantile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * fraction, 3)


def _summarize(results: list[RequestResult]) -> dict[str, object]:
    total = len(results)
    status_counts = {
        "2xx": sum(
            result.status is not None and 200 <= result.status < 300
            for result in results
        ),
        "3xx": sum(
            result.status is not None and 300 <= result.status < 400
            for result in results
        ),
        "4xx": sum(
            result.status is not None and 400 <= result.status < 500
            for result in results
        ),
        "5xx": sum(
            result.status is not None and 500 <= result.status < 600
            for result in results
        ),
        "other": sum(
            result.status is not None
            and not 200 <= result.status < 600
            for result in results
        ),
    }
    transport_errors = sum(result.transport_error for result in results)
    response_limit_errors = sum(result.response_limit_error for result in results)
    error_count = sum(
        result.transport_error
        or result.response_limit_error
        or (
            result.status is not None
            and 400 <= result.status < 600
        )
        for result in results
    )
    latencies = [result.latency_ms for result in results]
    return {
        "requests": total,
        "status_counts": status_counts,
        "transport_errors": transport_errors,
        "response_limit_errors": response_limit_errors,
        "error_rate": round(error_count / total, 4) if total else 0.0,
        "latency_ms": {
            "p50": _quantile(latencies, 0.50),
            "p95": _quantile(latencies, 0.95),
            "p99": _quantile(latencies, 0.99),
        },
        "response_bytes": sum(result.response_bytes for result in results),
    }


def _request_body(
    route: Route, scan_payload_bytes: int
) -> tuple[bytes | None, dict[str, str]]:
    headers: dict[str, str] = {}
    if route.method == "GET":
        return None, headers
    if route.label == "consulta":
        token = os.environ.get("LOAD_CHECK_CSRF_TOKEN")
        if not token:
            raise ValueError(
                "LOAD_CHECK_CSRF_TOKEN is required for POST consulta routes."
            )
        barcode = os.environ.get(
            "LOAD_CHECK_QUERY_BARCODE", "SYNTHETIC-LOAD-CHECK"
        )
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        return urlencode(
            {"cod_barras": barcode, "csrf_token": token}
        ).encode("utf-8"), headers

    if route.label == "scan_api":
        api_key = os.environ.get("LOAD_CHECK_API_KEY")
        barcode = os.environ.get("LOAD_CHECK_API_BARCODE")
        if not api_key or not barcode:
            raise ValueError(
                "LOAD_CHECK_API_KEY and LOAD_CHECK_API_BARCODE are required "
                "for scan_api."
            )
        payload = {
            "codigo_barras": barcode,
            "nome_arquivo": "load-check.jpg",
            "imagem_base64": base64.b64encode(
                b"\xff\xd8\xff" + b"\x00" * (scan_payload_bytes - 3)
            ).decode("ascii"),
        }
        headers["Content-Type"] = "application/json"
        headers["X-API-Key"] = api_key
        return json.dumps(payload, separators=(",", ":")).encode("utf-8"), headers
    raise ValueError("unsupported POST route.")


def _execute_request(
    opener,
    base_url: str,
    route: Route,
    common_headers: dict[str, str],
    timeout: float,
    response_byte_limit: int,
    scan_payload_bytes: int,
) -> RequestResult:
    body, route_headers = _request_body(route, scan_payload_bytes)
    route_header_names = {name.lower() for name in route_headers}
    headers = {
        name: value
        for name, value in common_headers.items()
        if name.lower() not in route_header_names
    }
    headers.update(route_headers)
    request = Request(
        base_url + route.path,
        data=body,
        headers=headers,
        method=route.method,
    )
    start = time.perf_counter()
    status = None
    response_bytes = 0
    transport_error = False
    response_limit_error = False
    try:
        with opener.open(request, timeout=timeout) as response:
            status = response.status
            response_bytes, response_limit_error = _consume_response(
                response, response_byte_limit
            )
    except HTTPError as error:
        status = error.code
        try:
            response_bytes, response_limit_error = _consume_response(
                error, response_byte_limit
            )
        except (URLError, TimeoutError, OSError):
            transport_error = True
        finally:
            error.close()
    except (URLError, TimeoutError, OSError):
        transport_error = True
    latency_ms = (time.perf_counter() - start) * 1000
    return RequestResult(
        label=route.label,
        status=status,
        latency_ms=latency_ms,
        response_bytes=response_bytes,
        transport_error=transport_error,
        response_limit_error=response_limit_error,
    )


def run_load_check(
    base_url: str,
    routes: list[Route],
    requests_limit: int | None,
    duration_seconds: float | None,
    concurrency: int,
    rate_limit: float,
    timeout: float,
    response_byte_limit: int,
    common_headers: dict[str, str],
    scan_payload_bytes: int,
) -> dict[str, object]:
    base_url = _validate_target(
        base_url,
        {
            host.strip().lower().rstrip(".")
            for host in os.environ.get("LOAD_CHECK_ALLOWED_HOSTS", "").split(",")
            if host.strip()
        },
    )
    opener = build_opener(NoRedirectHandler())
    scheduler_lock = threading.Lock()
    results_lock = threading.Lock()
    results: list[RequestResult] = []
    issued = 0
    next_start = time.perf_counter()
    started = next_start
    effective_duration = duration_seconds or MAX_DURATION_SECONDS
    deadline = started + effective_duration
    interval = 1.0 / rate_limit

    def worker() -> None:
        nonlocal issued, next_start
        while True:
            with scheduler_lock:
                now = time.perf_counter()
                scheduled = max(now, next_start)
                if scheduled >= deadline:
                    return
                if requests_limit is not None and issued >= requests_limit:
                    return
                route = routes[issued % len(routes)]
                issued += 1
                next_start = scheduled + interval
            wait_seconds = scheduled - time.perf_counter()
            if wait_seconds > 0:
                time.sleep(wait_seconds)
            result = _execute_request(
                opener,
                base_url,
                route,
                common_headers,
                timeout,
                response_byte_limit,
                scan_payload_bytes,
            )
            with results_lock:
                results.append(result)

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = [executor.submit(worker) for _ in range(concurrency)]
        for future in futures:
            future.result()

    elapsed_seconds = time.perf_counter() - started
    per_route = []
    for route in routes:
        per_route.append(
            {
                "label": route.label,
                **_summarize(
                    [result for result in results if result.label == route.label]
                ),
            }
        )
    return {
        "parameters": {
            "requests_limit": requests_limit,
            "duration_seconds": duration_seconds,
            "concurrency": concurrency,
            "rate_limit_per_second": rate_limit,
            "timeout_seconds": timeout,
            "scan_payload_bytes": (
                scan_payload_bytes
                if any(route.label == "scan_api" for route in routes)
                else None
            ),
        },
        "elapsed_seconds": round(elapsed_seconds, 3),
        "totals": _summarize(results),
        "routes": per_route,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run a bounded benchmark against loopback or an explicitly "
            "allowlisted test host."
        )
    )
    parser.add_argument("--base-url", required=True, help="HTTP(S) origin only.")
    parser.add_argument(
        "--route",
        action="append",
        required=True,
        metavar="LABEL=METHOD:/path",
        help="Add a route; repeat for consultation, listing and export scenarios.",
    )
    parser.add_argument("--requests", type=_positive_integer)
    parser.add_argument("--duration-seconds", type=_positive_number)
    parser.add_argument("--concurrency", type=_positive_integer, default=2)
    parser.add_argument("--rate-limit", type=_positive_number, default=5.0)
    parser.add_argument("--timeout", type=_positive_number, default=5.0)
    parser.add_argument(
        "--max-response-bytes",
        type=_positive_integer,
        default=MAX_RESPONSE_BYTES,
    )
    parser.add_argument(
        "--allow-mutations",
        action="store_true",
        help="Required for the synthetic, data-writing scan_api route.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.requests is None and args.duration_seconds is None:
        parser.error("provide --requests, --duration-seconds, or both.")
    if args.requests is not None and args.requests > MAX_REQUESTS:
        parser.error(f"--requests cannot exceed {MAX_REQUESTS}.")
    if (
        args.duration_seconds is not None
        and args.duration_seconds > MAX_DURATION_SECONDS
    ):
        parser.error(f"--duration-seconds cannot exceed {MAX_DURATION_SECONDS:g}.")
    if args.concurrency > MAX_CONCURRENCY:
        parser.error(f"--concurrency cannot exceed {MAX_CONCURRENCY}.")
    if args.rate_limit > MAX_RATE_PER_SECOND:
        parser.error(f"--rate-limit cannot exceed {MAX_RATE_PER_SECOND:g}.")
    if args.timeout > MAX_TIMEOUT_SECONDS:
        parser.error(f"--timeout cannot exceed {MAX_TIMEOUT_SECONDS:g}.")
    if args.max_response_bytes > MAX_RESPONSE_BYTES:
        parser.error(f"--max-response-bytes cannot exceed {MAX_RESPONSE_BYTES}.")

    try:
        routes = [_parse_route(value) for value in args.route]
        if len(routes) > MAX_ROUTES:
            raise ValueError(f"at most {MAX_ROUTES} routes can be configured.")
        if len({route.label for route in routes}) != len(routes):
            raise ValueError("route labels must be unique.")
        if (
            any(route.label == "scan_api" for route in routes)
            and not args.allow_mutations
        ):
            raise ValueError("scan_api requires --allow-mutations.")
        if any(route.label == "scan_api" for route in routes):
            if args.requests is None or args.requests > MAX_SCAN_API_REQUESTS:
                raise ValueError(
                    f"scan_api requires --requests from 1 to {MAX_SCAN_API_REQUESTS}."
                )
            if (
                args.duration_seconds is not None
                and args.duration_seconds > MAX_SCAN_API_DURATION_SECONDS
            ):
                raise ValueError(
                    "scan_api duration cannot exceed "
                    f"{MAX_SCAN_API_DURATION_SECONDS:g} seconds."
                )
        if (
            args.requests is not None
            and args.requests / args.rate_limit > MAX_DURATION_SECONDS
        ):
            raise ValueError(
                "request count and rate limit exceed the 60-second run ceiling."
            )
        common_headers = _headers_from_environment()
        scan_payload_bytes = 0
        if any(route.label == "scan_api" for route in routes):
            raw_scan_bytes = os.environ.get("LOAD_CHECK_SCAN_BYTES", "1024")
            try:
                scan_payload_bytes = int(raw_scan_bytes)
            except ValueError as exc:
                raise ValueError(
                    "LOAD_CHECK_SCAN_BYTES must be an integer from 3 to 1048576."
                ) from exc
            if not 3 <= scan_payload_bytes <= 1024 * 1024:
                raise ValueError(
                    "LOAD_CHECK_SCAN_BYTES must be an integer from 3 to 1048576."
                )
        report = run_load_check(
            base_url=args.base_url,
            routes=routes,
            requests_limit=args.requests,
            duration_seconds=args.duration_seconds,
            concurrency=args.concurrency,
            rate_limit=args.rate_limit,
            timeout=args.timeout,
            response_byte_limit=args.max_response_bytes,
            common_headers=common_headers,
            scan_payload_bytes=scan_payload_bytes,
        )
    except ValueError as exc:
        parser.error(str(exc))

    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
