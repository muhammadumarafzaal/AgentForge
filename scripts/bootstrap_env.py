"""Create a local .env from .env.example with freshly generated secrets.

Refuses to overwrite an existing .env: replacing CREDENTIAL_ENCRYPTION_KEY
would make already stored provider credentials unreadable.
"""

import base64
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / ".env.example"
TARGET = ROOT / ".env"

GENERATORS = {
    "generate": lambda: secrets.token_urlsafe(32),
    "generate-fernet": lambda: base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
}


def main() -> int:
    if TARGET.exists():
        print(".env already exists; leaving it unchanged.")
        return 0
    lines = []
    for line in SOURCE.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and not line.startswith("#") and value in GENERATORS:
            line = f"{key}={GENERATORS[value]()}"
        lines.append(line)
    TARGET.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("Created .env with generated secrets.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
