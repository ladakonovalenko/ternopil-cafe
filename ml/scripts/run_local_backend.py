r"""Start the backend on YOUR computer, pointed at the Neon DEV branch, with semantic search switched ON.

    backend\.venv\Scripts\python ml\scripts\run_local_backend.py          # PowerShell, repo root

Why a script and not "set the variables by hand": it keeps the dev string out of your PowerShell history, and it
sets the variables ONLY for the backend process it starts (your terminal session is not changed, so nothing leaks into
other commands). Production is refused by devguard.py. Needs uvicorn in the venv it runs under:
    backend\.venv\Scripts\pip install "uvicorn[standard]"

What it sets for the child process: DATABASE_URL = DEV_DATABASE_URL (from ml/.env), GEMINI_API_KEY (ml/.env),
IP_HASH_SALT and ADMIN_API_KEY = throw-away local values, SEMANTIC_SEARCH_ENABLED = true. Stop it with Ctrl+C.
Note: /search/semantic checks the rate limit, which WRITES one row per request to `rate_limits` - in the DEV branch only.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import devguard  # noqa: E402

BACKEND_DIR = devguard.ML_DIR.parent / "backend"


def build_env(base: dict[str, str]) -> dict[str, str]:
    """Environment for the child process. Pure function (tested): never leaves a production string in DATABASE_URL."""
    dev_url = devguard.get_dev_url()
    key = base.get("GEMINI_API_KEY", "")
    if not key:
        sys.exit("GEMINI_API_KEY is not set (put it in ml/.env).")
    env = dict(base)
    env.update({"DATABASE_URL": dev_url, "GEMINI_API_KEY": key, "IP_HASH_SALT": "local-dev-only-salt",
                "ADMIN_API_KEY": "local-dev-only-admin-key",      # required by the backend at import; a throw-away value
                "SEMANTIC_SEARCH_ENABLED": "true"})
    env.pop("VERCEL_ENV", None)
    return env


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--port", type=int, default=8000)
    args = p.parse_args()

    devguard.load_ml_env()
    prod_url = os.environ.get("DATABASE_URL")            # the PRODUCTION string, if it is in this session
    dev_before = os.environ.get("DEV_DATABASE_URL", "")
    env = build_env(dict(os.environ))
    if prod_url and env["DATABASE_URL"] == prod_url:
        sys.exit("Refusing: the backend would get the production DATABASE_URL.")
    print(f"Backend -> http://127.0.0.1:{args.port}   database: {devguard.describe_target(env['DATABASE_URL'])}  (DEV)")
    print("SEMANTIC_SEARCH_ENABLED=true for this process only. Stop with Ctrl+C.")
    if not dev_before:
        print("(DEV_DATABASE_URL came from ml/.env)")
    try:
        subprocess.run([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(args.port)],
                       cwd=BACKEND_DIR, env=env, check=False)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
