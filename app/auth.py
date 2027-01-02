"""
app/auth.py
───────────
Password gate for private dashboard tabs (the M3 paper tab).

Only an scrypt hash is stored (env var PAPER_TAB_PASSWORD_HASH on Railway);
the password itself never is. Verification is constant-time, and failures are
throttled per browser session and globally.

    python -m app.auth new-password --out C:\\Users\\<you>\\forecast_tool_secrets\\paper_tab_password.txt

writes a fresh random password to that file (outside the repo, never printed)
and prints only its hash, for Railway.
"""

import argparse
import base64
import hashlib
import hmac
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional

N, R, P, DKLEN = 2 ** 14, 8, 1, 32
MAX_FAILS, LOCK_S = 5, 15 * 60                 # per session
GLOBAL_FAILS, GLOBAL_WINDOW_S, GLOBAL_LOCK_S = 20, 10 * 60, 10 * 60


def hash_password(password: str, salt: Optional[bytes] = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=DKLEN, maxmem=64 * 1024 * 1024)
    b = lambda x: base64.b64encode(x).decode()
    return f"scrypt${N}${R}${P}${b(salt)}${b(dk)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt, want = encoded.strip().split("$")
        if scheme != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(base64.b64decode(want)), maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(got, base64.b64decode(want))
    except Exception:                              # noqa: BLE001 — malformed hash = no access
        return False


class Throttle:
    """Lock a session after MAX_FAILS failures; lock everyone after GLOBAL_FAILS in GLOBAL_WINDOW_S."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._fails: Dict[str, list] = {}
        self._global: list = []
        self._global_until = 0.0
        self._lock = threading.Lock()

    def locked_for(self, key: str) -> float:
        now = self.clock()
        with self._lock:
            if now < self._global_until:
                return self._global_until - now
            f = self._fails.get(key, [])
            if len(f) >= MAX_FAILS and now - f[-1] < LOCK_S:
                return LOCK_S - (now - f[-1])
        return 0.0

    def fail(self, key: str) -> None:
        now = self.clock()
        with self._lock:
            f = [t for t in self._fails.get(key, []) if now - t < LOCK_S]
            self._fails[key] = f + [now]
            self._global = [t for t in self._global if now - t < GLOBAL_WINDOW_S] + [now]
            if len(self._global) >= GLOBAL_FAILS:
                self._global_until = now + GLOBAL_LOCK_S

    def success(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


THROTTLE = Throttle()


def _new_password(args) -> int:
    out = Path(args.out).expanduser().resolve()
    repo = Path(__file__).resolve().parents[1]
    if repo in out.parents:
        raise SystemExit("Refusing to write the password inside the repository.")
    if out.exists():
        raise SystemExit(f"{out} exists; delete it first to rotate.")
    out.parent.mkdir(parents=True, exist_ok=True)
    pw = secrets.token_urlsafe(18)                 # 24 chars, ~144 bits
    out.write_text(pw + "\n", encoding="utf-8")
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass
    print("Password written to:", out)
    print("Set this on the Railway web service as PAPER_TAB_PASSWORD_HASH:")
    print(hash_password(pw))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new-password")
    n.add_argument("--out", required=True)
    n.set_defaults(fn=_new_password)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
