from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


_ALLOWED_EVENTS = {
    "database_unavailable",
    "backup_failure",
    "http_401_burst",
    "http_403_burst",
    "http_429_burst",
}
_logger = logging.getLogger(__name__)


def _safe_metrics(event: str, metrics: dict[str, object]) -> dict[str, int | str]:
    result: dict[str, int | str] = {}
    for key in ("count", "window_seconds"):
        value = metrics.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            result[key] = value
    action = metrics.get("action")
    if event == "backup_failure" and action in {"backup", "restore"}:
        result["action"] = action
    return result


def send_alert(
    webhook_url: str | None,
    event: str,
    **metrics: object,
) -> bool:
    if event not in _ALLOWED_EVENTS:
        _logger.warning("Security alert rejected: unsupported event")
        return False

    payload = {
        "event": event,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "service": "fastmail-erp",
        "metrics": _safe_metrics(event, metrics),
    }
    if not webhook_url:
        _logger.warning(
            "Security alert event=%s metrics=%s", event, payload["metrics"]
        )
        return True

    try:
        parsed = urlsplit(webhook_url)
    except ValueError:
        parsed = None
    if not parsed or parsed.scheme != "https" or not parsed.hostname:
        _logger.warning("Security alert delivery skipped event=%s", event)
        return False

    class NoRedirectHandler(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, new_url):
            return None

    try:
        request = Request(
            webhook_url,
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = build_opener(NoRedirectHandler)
        with opener.open(request, timeout=3) as response:
            if not 200 <= response.status < 300:
                _logger.warning("Security alert delivery failed event=%s", event)
                return False
    except (HTTPError, URLError, TimeoutError, OSError, TypeError, ValueError):
        _logger.warning("Security alert delivery failed event=%s", event)
        return False
    _logger.info("Security alert emitted event=%s", event)
    return True


class SecurityAlertManager:
    def __init__(
        self,
        webhook_url: str | None,
        threshold: int = 5,
        window_seconds: int = 60,
        cooldown_seconds: int = 300,
    ) -> None:
        self.webhook_url = webhook_url
        self.threshold = max(1, threshold)
        self.window_seconds = max(1, window_seconds)
        self.cooldown_seconds = max(1, cooldown_seconds)
        self._events: dict[int, deque[float]] = defaultdict(deque)
        self._last_alert: dict[int, float] = {}
        self._last_named_alert: dict[str, float] = {}
        self._lock = threading.Lock()

    def notify(self, event: str, **metrics: object) -> bool:
        return send_alert(self.webhook_url, event, **metrics)

    def notify_throttled(self, event: str, **metrics: object) -> None:
        now = time.monotonic()
        with self._lock:
            last_alert = self._last_named_alert.get(event)
            if (
                last_alert is not None
                and now - last_alert < self.cooldown_seconds
            ):
                return
            self._last_named_alert[event] = now
        self.notify(event, **metrics)

    def observe_status(self, status_code: int) -> None:
        if status_code not in {401, 403, 429}:
            return
        now = time.monotonic()
        with self._lock:
            timestamps = self._events[status_code]
            cutoff = now - self.window_seconds
            while timestamps and timestamps[0] < cutoff:
                timestamps.popleft()
            timestamps.append(now)
            last_alert = self._last_alert.get(status_code)
            if len(timestamps) < self.threshold or (
                last_alert is not None
                and now - last_alert < self.cooldown_seconds
            ):
                return
            count = len(timestamps)
            timestamps.clear()
            self._last_alert[status_code] = now

        self.notify(
            f"http_{status_code}_burst",
            count=count,
            window_seconds=self.window_seconds,
        )


def init_alerts(app) -> SecurityAlertManager:
    manager = SecurityAlertManager(
        app.config.get("ALERT_WEBHOOK_URL"),
        threshold=app.config.get("ALERT_THRESHOLD", 5),
        window_seconds=app.config.get("ALERT_WINDOW_SECONDS", 60),
        cooldown_seconds=app.config.get("ALERT_COOLDOWN_SECONDS", 300),
    )
    app.extensions["security_alerts"] = manager
    return manager
