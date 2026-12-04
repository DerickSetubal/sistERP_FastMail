from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import re
import secrets
import struct
import time
from urllib.parse import quote, urlencode

import qrcode
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from qrcode.image.svg import SvgPathImage

from flask import current_app


_RECOVERY_CODE = re.compile(r"[A-F0-9]{32}\Z")
_TOTP_STEP_SECONDS = 30


def _cipher() -> Fernet:
    key_material = (
        current_app.config.get("MFA_ENCRYPTION_KEY")
        or current_app.config.get("SECRET_KEY")
    )
    if not isinstance(key_material, str) or not key_material:
        raise RuntimeError("A MFA encryption key is required.")
    derived_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"fastmail:mfa:totp-secret:v1",
    ).derive(key_material.encode("utf-8"))
    return Fernet(base64.urlsafe_b64encode(derived_key))


def encrypt_totp_secret(secret: str) -> str:
    return _cipher().encrypt(secret.encode("ascii")).decode("ascii")


def decrypt_totp_secret(ciphertext: str) -> str:
    return _cipher().decrypt(ciphertext.encode("ascii")).decode("ascii")


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _totp_for_counter(secret: str, counter: int) -> str:
    padded_secret = secret + "=" * ((8 - len(secret) % 8) % 8)
    key = base64.b32decode(padded_secret, casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{code % 1_000_000:06d}"


def generate_totp_code(secret: str, timestamp: float | None = None) -> str:
    current_time = time.time() if timestamp is None else timestamp
    counter = int(current_time // _TOTP_STEP_SECONDS)
    return _totp_for_counter(secret, counter)


def verify_totp_code(
    secret: str,
    submitted_code: str,
    *,
    last_counter: int | None = None,
    timestamp: float | None = None,
) -> int | None:
    if not re.fullmatch(r"\d{6}", submitted_code or ""):
        return None
    current_time = time.time() if timestamp is None else timestamp
    current_counter = int(current_time // _TOTP_STEP_SECONDS)
    for counter in range(current_counter - 1, current_counter + 2):
        if counter < 0 or (last_counter is not None and counter <= last_counter):
            continue
        if hmac.compare_digest(_totp_for_counter(secret, counter), submitted_code):
            return counter
    return None


def recovery_code_hashes(codes: list[str]) -> str:
    records = []
    for code in codes:
        salt = secrets.token_hex(16)
        digest = hashlib.sha256(f"{salt}:{code}".encode("ascii")).hexdigest()
        records.append({"salt": salt, "digest": digest})
    return json.dumps(records, separators=(",", ":"))


def generate_recovery_codes() -> tuple[list[str], str]:
    raw_codes = [secrets.token_hex(16).upper() for _ in range(8)]
    display_codes = [
        "-".join(raw_code[index : index + 4] for index in range(0, 32, 4))
        for raw_code in raw_codes
    ]
    return display_codes, recovery_code_hashes(raw_codes)


def consume_recovery_code(
    stored_hashes: str | None, submitted_code: str
) -> str | None:
    normalized = (submitted_code or "").replace("-", "").replace(" ", "").upper()
    if not _RECOVERY_CODE.fullmatch(normalized):
        return None
    records = json.loads(stored_hashes or "[]")
    if not isinstance(records, list):
        return None
    for index, record in enumerate(records):
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("salt"), str)
            or not isinstance(record.get("digest"), str)
        ):
            continue
        candidate = hashlib.sha256(
            f"{record['salt']}:{normalized}".encode("ascii")
        ).hexdigest()
        if hmac.compare_digest(candidate, record["digest"]):
            remaining = records[:index] + records[index + 1 :]
            return json.dumps(remaining, separators=(",", ":"))
    return None


def totp_uri(secret: str, username: str) -> str:
    issuer = "Fast Mail"
    label = quote(f"{issuer}:{username}", safe="")
    query = urlencode(
        {
            "secret": secret,
            "issuer": issuer,
            "algorithm": "SHA1",
            "digits": 6,
            "period": _TOTP_STEP_SECONDS,
        }
    )
    return f"otpauth://totp/{label}?{query}"


def local_qr_svg_base64(uri: str) -> str:
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=4,
        border=2,
    )
    qr.add_data(uri)
    qr.make(fit=True)
    output = io.BytesIO()
    qr.make_image(image_factory=SvgPathImage).save(output)
    return base64.b64encode(output.getvalue()).decode("ascii")
