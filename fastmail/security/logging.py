from __future__ import annotations

import copy
import logging
import re
from typing import Any


_REDACTED = "[REDACTED]"
_SENSITIVE_QUERY = re.compile(
    r"(?i)([?&](?:nome|name|destinatario|recipient|recipient[_-]?name|"
    r"destinatario[_-]?nome|endereco|logradouro|address|street|cep|ceps|"
    r"telefone|phone|documento|cpf|cnpj|email|e-mail|codigo_barras|"
    r"codigo_entrega|chave|codigo|codigos|q|query|search|token|api[_-]?key|secret|password|senha|"
    r"authorization|csrf_token)=)"
    r"[^&\s#]*"
)
_SENSITIVE_LABEL = re.compile(
    r"(?i)\b(nome|name|destinatario|recipient|recipient[_-]?name|"
    r"destinatario[_-]?nome|endereco|logradouro|address|street|cep|telefone|"
    r"phone|documento|cpf|cnpj|email|e-mail|codigo_barras|codigo_entrega|"
    r"chave|codigo|codigos|query|search|q|token|api[_-]?key|secret|password|"
    r"senha|authorization|csrf_token)\b(\s*[:=]\s*)[^,;&\r\n]+"
)
_BEARER_TOKEN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*")
_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_CPF_CNPJ = re.compile(
    r"(?<!\d)(?:\d{3}\.?\d{3}\.?\d{3}-?\d{2}|\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2})(?!\d)"
)
_CEP = re.compile(r"(?<!\d)\d{5}-?\d{3}(?!\d)")
_PHONE = re.compile(
    r"(?<!\d)(?:\+?55\s*)?(?:\(?\d{2}\)?\s*)?9?\d{4}[-\s]?\d{4}(?!\d)"
)
_TRACKING_CODE = re.compile(r"\b[A-Z]{2}\d{7,15}[A-Z]{2}\b", re.IGNORECASE)


def sanitize_sensitive_text(value: Any) -> str:
    text = str(value)
    text = _SENSITIVE_QUERY.sub(rf"\1{_REDACTED}", text)
    text = _SENSITIVE_LABEL.sub(
        lambda match: match.group(1) + match.group(2) + _REDACTED,
        text,
    )
    text = _BEARER_TOKEN.sub(f"Bearer {_REDACTED}", text)
    for pattern in (_EMAIL, _CPF_CNPJ, _CEP, _PHONE, _TRACKING_CODE):
        text = pattern.sub(_REDACTED, text)
    return text


def _sanitize_record(record: logging.LogRecord) -> None:
    try:
        message = record.getMessage()
    except (TypeError, ValueError, KeyError):
        message = "Log message redacted due to formatting error."
    record.msg = sanitize_sensitive_text(message)
    record.args = ()
    record.exc_info = None
    record.exc_text = None
    record.stack_info = None


class SensitiveDataFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        _sanitize_record(record)
        return True


class SanitizedFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        sanitized = copy.copy(record)
        _sanitize_record(sanitized)
        return super().format(sanitized)


def configure_sanitized_logging(app) -> None:
    safe_filter = SensitiveDataFilter()
    loggers = (
        logging.getLogger(),
        app.logger,
        logging.getLogger("werkzeug"),
        logging.getLogger("waitress"),
        logging.getLogger("sqlalchemy.engine"),
    )
    formatter = SanitizedFormatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    for logger in loggers:
        if not any(isinstance(item, SensitiveDataFilter) for item in logger.filters):
            logger.addFilter(safe_filter)
        for handler in logger.handlers:
            if not any(
                isinstance(item, SensitiveDataFilter) for item in handler.filters
            ):
                handler.addFilter(safe_filter)
            handler.setFormatter(formatter)

    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
