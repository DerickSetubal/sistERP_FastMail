#!/usr/bin/env python
"""Generate strong values to copy into the deployment environment."""

import secrets


def main() -> None:
    print(f"SECRET_KEY={secrets.token_urlsafe(48)}")
    print(f"DIGITALIZACAO_API_KEY={secrets.token_urlsafe(48)}")
    print(f"INITIAL_ADMIN_PASSWORD={secrets.token_urlsafe(48)}")


if __name__ == "__main__":
    main()
