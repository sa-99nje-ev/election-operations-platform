"""Generate local Redis credentials and a hashed ACL file without printing secrets."""
import argparse
import os
import re
import secrets
import sys
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.core.redis_security import USERS, render_acl, rate_limit_acl  # noqa: E402

NAMES = ("REDIS_DISPATCHER_PASSWORD", "REDIS_WORKER_PASSWORD", "REDIS_HEALTHCHECK_PASSWORD")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initialize", action="store_true", help="Append missing Redis credentials to local .env")
    args = parser.parse_args()
    path = ROOT / ".env"
    if not path.is_file():
        raise SystemExit("Existing .env required; refusing to create unrelated credentials")
    content = path.read_text(encoding="utf-8-sig")
    cfg = dotenv_values(path)
    additions = []
    passwords = {}
    for user, name in zip((*USERS,"ratelimit"), (*NAMES,"REDIS_RATE_LIMIT_PASSWORD"), strict=True):
        matches = re.findall(rf"(?m)^\s*(?:export\s+)?{name}\s*=.*$", content)
        if len(matches) > 1:
            raise SystemExit(f"Duplicate {name}; review .env without sharing secrets")
        value = cfg.get(name)
        if not value:
            if matches or not args.initialize:
                raise SystemExit(f"Missing or empty {name}; remove empty entry then use --initialize")
            value = secrets.token_hex(32)
            additions.append(f"{name}={value}")
        if os.getenv(name) not in (None, value):
            raise SystemExit(f"Conflicting process environment variable {name}")
        passwords[user] = value
    if len(set(passwords.values())) != len(passwords):
        raise SystemExit("Redis credentials must be distinct")
    acl = render_acl({user:passwords[user] for user in USERS}) + rate_limit_acl(passwords["ratelimit"])
    if additions:
        with path.open("a", encoding="utf-8") as stream:
            stream.write("\n# Redis ACL credentials (local only)\n" + "\n".join(additions) + "\n")
    target = ROOT / ".redis" / "users.acl"
    target.parent.mkdir(exist_ok=True)
    target.write_text(acl, encoding="utf-8", newline="\n")
    # Redis image's unprivileged server must be able to read this hash-only ACL file.
    if os.name != "nt":
        target.chmod(0o644)
    print("Redis ACL file generated; credentials not printed. Restart required for ACL changes.")


if __name__ == "__main__":
    main()
