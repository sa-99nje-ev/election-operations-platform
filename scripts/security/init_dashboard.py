"""Generate a high-entropy local dashboard token; store only its SHA-256 digest in ignored .env."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
KEY = "DASHBOARD_ADMIN_TOKEN_SHA256"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rotate", action="store_true")
    args = parser.parse_args()
    path = ROOT / ".env"
    if not path.is_file() or path.is_symlink():
        raise SystemExit("Existing regular .env required")
    if subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=ROOT).returncode:
        raise SystemExit("Refusing to write credentials into an unignored file")
    before = path.read_text(encoding="utf-8-sig")
    pattern = re.compile(rf"(?m)^\s*(?:export\s+)?{KEY}\s*=.*$")
    matches = list(pattern.finditer(before))
    if len(matches) > 1:
        raise SystemExit("Duplicate dashboard configuration; review .env privately")
    existing = dotenv_values(path).get(KEY)
    if existing and not args.rotate:
        if not re.fullmatch(r"[0-9a-f]{64}", existing):
            raise SystemExit("Invalid digest; use --rotate")
        print("Dashboard token digest already configured; use --rotate to replace it.")
        return
    token = secrets.token_urlsafe(32)
    assignment = KEY + "=" + hashlib.sha256(token.encode("ascii")).hexdigest()
    # Preserve all other settings; atomic replacement in the same directory.
    after = pattern.sub(lambda _: assignment, before) if matches else before.rstrip("\n") + "\n" + assignment + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".env.dashboard-", dir=ROOT)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(after)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print("Dashboard username: eop-admin")
    print("Dashboard password (shown once; store privately, do NOT paste in chat): " + token)
    print("Recreate the dashboard container after rotation.")


if __name__ == "__main__":
    main()
