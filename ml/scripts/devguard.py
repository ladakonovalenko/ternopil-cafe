"""Safety helpers shared by the dev-run tools (standard library only, so any venv can import it).

Why this exists
---------------
The dev-run scripts (preflight, build_embeddings, dev_latency, run_local_backend) all talk to ONE database:
the Neon DEV branch. Production must never be reachable from them. This module is the single place that

  * reads ml/.env (a tiny parser, no python-dotenv needed);
  * returns DEV_DATABASE_URL and refuses it if it looks like production:
      - it equals DATABASE_URL (the production string, if it happens to be in the environment), or
      - its HOST equals the host of DATABASE_URL, or
      - its HOST equals PROD_DB_HOST_HINT (an optional line in ml/.env: put only the production HOST name there,
        never a password - a host name is not a secret). A Neon "-pooler" suffix is ignored in the comparison;
  * describes the target without ever printing the user or the password.

Host names of different Neon branches differ (every branch has its own endpoint, ep-xxxx), so the host check is a real
safeguard - but it is a safeguard, not a proof. Always read the printed host and compare it with the Neon console.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ML_DIR = Path(__file__).resolve().parents[1]
ENV_PATH = ML_DIR / ".env"


def parse_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines; '#' comments, optional single/double quotes. No variable expansion."""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip().removeprefix("export ").strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:                       # inline comment after an unquoted value
            value = value.split(" #", 1)[0].rstrip()
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            out[key] = value
    return out


def load_ml_env(path: Path | None = None) -> None:
    """Put ml/.env into os.environ WITHOUT overriding variables that are already set (same rule as python-dotenv)."""
    for key, value in parse_env_file(path or ENV_PATH).items():       # ENV_PATH looked up at call time (tests patch it)
        os.environ.setdefault(key, value)


def host_of(url: str) -> str:
    """Host of a connection string; for the unix-socket form (?host=/path) returns that path."""
    parsed = urlparse(url)
    if parsed.hostname:
        return parsed.hostname.lower()
    return (parse_qs(parsed.query).get("host") or [""])[0].lower()


def core_host(host: str) -> str:
    """Neon pooled and direct endpoints differ only by '-pooler' in the first label: treat them as the same server."""
    return host.replace("-pooler", "", 1)


def describe_target(url: str) -> str:
    """Host + database name only - never the user or the password."""
    parsed = urlparse(url)
    return f"{host_of(url) or '?'}/{parsed.path.lstrip('/')}"


def prod_problems(dev_url: str, prod_url: str | None = None, prod_host_hint: str | None = None) -> list[str]:
    """Reasons to refuse `dev_url` as a DEV database. Empty list = no reason found (not a proof of safety)."""
    problems: list[str] = []
    if not dev_url:
        return ["DEV_DATABASE_URL is empty"]
    dev_host = core_host(host_of(dev_url))
    if not dev_host:
        problems.append("cannot read a host from DEV_DATABASE_URL")
    if prod_url:
        if prod_url == dev_url:
            problems.append("DEV_DATABASE_URL equals DATABASE_URL (production)")
        elif dev_host and dev_host == core_host(host_of(prod_url)):
            problems.append("DEV_DATABASE_URL points at the same host as DATABASE_URL (production)")
    if prod_host_hint and dev_host and dev_host == core_host(prod_host_hint.strip().lower()):
        problems.append("DEV_DATABASE_URL points at the host listed in PROD_DB_HOST_HINT (production)")
    return problems


def get_dev_url(*, exit_on_problem: bool = True) -> str:
    """DEV_DATABASE_URL from ml/.env (or the session), refused if it looks like production."""
    load_ml_env()
    dev_url = os.environ.get("DEV_DATABASE_URL", "")
    if not dev_url:
        msg = ("DEV_DATABASE_URL is not set. Copy ml/.env.example to ml/.env and paste the connection string "
               "of your Neon DEV branch.")
        if exit_on_problem:
            sys.exit(msg)
        raise RuntimeError(msg)
    problems = prod_problems(dev_url, os.environ.get("DATABASE_URL"), os.environ.get("PROD_DB_HOST_HINT"))
    if problems:
        msg = "Refusing to run: " + "; ".join(problems) + ". Create a Neon branch and use ITS connection string."
        if exit_on_problem:
            sys.exit(msg)
        raise RuntimeError(msg)
    return dev_url
