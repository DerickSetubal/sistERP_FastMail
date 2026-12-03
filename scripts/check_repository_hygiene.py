from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SENSITIVE_ASSIGNMENT = re.compile(
    r"""(?im)^\s*(?:SECRET(?:_KEY)?|PASSWORD|TOKEN|API[_-]?KEY|CREDENTIALS?|"""
    r"""PRIVATE[_-]?KEY|BACKUP_ENCRYPTION_KEY|DATABASE_URL|ALERT_WEBHOOK_URL|"""
    r"""AWS_SECRET_ACCESS_KEY)\s*=\s*"""
    r"""(?P<quote>['"])(?P<value>[^'"\r\n]*)(?P=quote)"""
)
PRIVATE_KEY_MARKER = re.compile(
    rb"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----"
)
TOKEN_PATTERNS = (
    re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(rb"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
    re.compile(rb"\bAIza[0-9A-Za-z_-]{35}\b"),
)
PRIVATE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".der", ".jks", ".keystore"}
PLACEHOLDER_PREFIXES = ("test-only-", "replace-with-")


def tracked_paths() -> list[str]:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"],
        check=True,
        capture_output=True,
    )
    return [
        path.decode("utf-8", errors="surrogateescape")
        for path in result.stdout.split(b"\0")
        if path
    ]


def check_repository() -> list[str]:
    findings = []
    for relative_path in tracked_paths():
        path = Path(relative_path)
        name = path.name.lower()
        if name == ".env" or (
            name.startswith(".env.")
            and name != ".env.example"
        ):
            findings.append(f"{relative_path}: real environment file is tracked")
            continue
        if path.suffix.lower() in PRIVATE_SUFFIXES:
            findings.append(f"{relative_path}: private-key file type is tracked")
            continue

        full_path = ROOT / path
        try:
            content = full_path.read_bytes()
        except OSError:
            findings.append(f"{relative_path}: tracked file cannot be read")
            continue
        if b"\0" in content:
            continue

        if PRIVATE_KEY_MARKER.search(content):
            findings.append(f"{relative_path}: private-key material detected")
        for pattern in TOKEN_PATTERNS:
            if pattern.search(content):
                findings.append(f"{relative_path}: credential-token pattern detected")
                break

        if path.as_posix() == ".env.example" or path.parts[0] == "tests":
            continue
        text = content.decode("utf-8", errors="replace")
        for match in SENSITIVE_ASSIGNMENT.finditer(text):
            value = match.group("value").strip()
            if not value or value.lower().startswith(PLACEHOLDER_PREFIXES):
                continue
            if path.as_posix() == "config.py" and value.lower().startswith("test-only-"):
                continue
            line_number = text.count("\n", 0, match.start()) + 1
            findings.append(
                f"{relative_path}:{line_number}: hard-coded sensitive configuration"
            )
    return findings


def main() -> int:
    findings = check_repository()
    if findings:
        print("Repository hygiene check failed:")
        for finding in findings:
            print(f"- {finding}")
        return 1
    print("Repository hygiene check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
