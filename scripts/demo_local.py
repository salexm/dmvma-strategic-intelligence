"""Run the public demo's API on this computer, with invented data only.

    .venv/Scripts/python scripts/demo_local.py            # visitors can look, not decide
    .venv/Scripts/python scripts/demo_local.py --reviews  # reviews on (they reset themselves)

The API refuses to start next to private/, data/ or .env, so this runs a copy of the code from a
temporary folder. The database is a throwaway container on its own port, kept in memory. Stop
with Ctrl+C; the container is removed.
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CONTAINER, DB_PORT = "dmvma_demo_db", 5434
KEEP = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG")


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["docker", *args], check=check, capture_output=True)


def start_database(password: str) -> str:
    docker("rm", "-f", CONTAINER, check=False)
    docker("run", "-d", "--name", CONTAINER, "-e", "POSTGRES_USER=demo_owner",
           "-e", f"POSTGRES_PASSWORD={password}", "-e", "POSTGRES_DB=demo",
           "-p", f"127.0.0.1:{DB_PORT}:5432", "--tmpfs", "/var/lib/postgresql/data",
           "postgres:17-alpine")
    for _ in range(60):  # over TCP: the image also runs a temporary server while it starts
        ready = docker("exec", CONTAINER, "pg_isready", "-h", "127.0.0.1", "-U", "demo_owner",
                       check=False)
        if ready.returncode == 0:
            return f"postgresql+pg8000://{{}}@127.0.0.1:{DB_PORT}/demo"
        time.sleep(1)
    raise SystemExit("The demo database did not start")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reviews", action="store_true", help="let demo reviewers decide")
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--web", nargs="*", default=["http://127.0.0.1:5174"],
                        help="web addresses allowed to call the API")
    args = parser.parse_args()
    owner_password, api_password = secrets.token_hex(16), secrets.token_hex(16)
    url = start_database(owner_password)
    env = {k: v for k, v in os.environ.items() if k.upper() in KEEP}  # no keys come along
    try:
        with tempfile.TemporaryDirectory(prefix="demo-", ignore_cleanup_errors=True) as folder:
            skip = shutil.ignore_patterns("__pycache__", "*.egg-info", "tests")
            for name in ("backend", "config"):
                shutil.copytree(REPO / name, Path(folder, name), ignore=skip)
            cwd = Path(folder, "backend")
            subprocess.run([sys.executable, "-m", "dmvma_intel.demo_seed"], cwd=cwd, check=True,
                           env=env | {"PYTHONPATH": str(cwd), "DEMO_API_PASSWORD": api_password,
                                      "DEMO_OWNER_DATABASE_URL":
                                          url.format(f"demo_owner:{owner_password}")})
            print(f"Demo API: http://127.0.0.1:{args.port}/api/v1/docs", flush=True)
            subprocess.run([sys.executable, "-m", "dmvma_intel.api"], cwd=cwd, env=env | {
                "PYTHONPATH": str(cwd), "API_MODE": "demo", "API_HOST": "127.0.0.1",
                "API_PORT": str(args.port), "API_CORS_ORIGINS": str(args.web).replace("'", '"'),
                "API_DEMO_ALLOW_REVIEWS": str(args.reviews).lower(),
                "API_DEMO_REQUESTS_PER_MINUTE": "2000",
                "API_DATABASE_URL": url.format(f"dmvma_demo_api:{api_password}")})
    except KeyboardInterrupt:
        pass
    finally:
        docker("rm", "-f", CONTAINER, check=False)


if __name__ == "__main__":
    main()
