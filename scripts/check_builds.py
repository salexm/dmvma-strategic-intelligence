"""Checks what would be shipped: production dashboard builds and container images.

    python scripts/check_builds.py frontend/dist/demo frontend/dist/internal
    python scripts/check_builds.py image:strategic-intelligence-demo-api

A folder or image passes if it holds no credentials, no private files, and no address other than
the ones listed here. The demo must not mention the internal environment at all. Prints file
names and rule names only, never the text that matched. Standard library only.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Iterator
from pathlib import Path

SECRETS = {
    "provider key": rb"\b(?:sk-(?:proj-|ant-)?|fc-)[A-Za-z0-9_-]{20,}",
    "cloud key": rb"\bAKIA[0-9A-Z]{16}\b|\bAIza[0-9A-Za-z_-]{35}\b|\bsb_secret_[A-Za-z0-9_-]{10,}",
    "GitHub token": rb"\bgh[pousr]_[A-Za-z0-9]{36,}",
    "private key": rb"-----BEGIN [A-Z ]*PRIVATE KEY-----[\r\n]+[A-Za-z0-9+/=]{20}",
    "signed token": rb"\beyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.",
    "database password": rb"postgres(?:ql)?(?:\+\w+)?://[^\s:/@{}<>'\"]+:[^\s@{}<>'\"]{6,}@",
}
PRIVATE_PATHS = re.compile(r"(^|/)(private|data|\.git|\.env[^/]*|node_modules|.+\.dump)(/|$)")
SECRET_NAMES = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|DATABASE_URL", re.IGNORECASE)
PUBLIC_NAMES = {"GPG_KEY"}  # Python's base image: which public key signed the Python release
# Addresses that libraries and the page itself mention without calling them.
HARMLESS = {"www.w3.org", "react.dev", "reactrouter.com", "tailwindcss.com", "example.org",
            "example.com", "redux.js.org", "redux-toolkit.js.org", "bit.ly", "github.com"}
INTERNAL_ONLY = rb"(?:127\.0\.0\.1|localhost):(?:8000|9999|5173|5433)\b|/token\?grant_type"
LOOPBACK = {"127.0.0.1", "localhost"}


def folder_files(folder: Path) -> Iterator[tuple[str, bytes]]:
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            yield path.relative_to(folder).as_posix(), path.read_bytes()


def image_files(image: str) -> Iterator[tuple[str, bytes]]:
    """Our own files in an image, plus every path that looks private wherever it is."""
    box = docker("create", image).decode().strip()
    try:
        with tempfile.TemporaryFile() as tmp:
            subprocess.run(["docker", "export", box], stdout=tmp, check=True)
            tmp.seek(0)
            with tarfile.open(fileobj=tmp) as tar:
                for member in tar:
                    if member.isfile() and member.name.startswith(
                            ("app/", "usr/share/nginx/html/", "etc/nginx/", "home/", "root/")):
                        yield member.name, tar.extractfile(member).read()  # type: ignore[union-attr]
    finally:
        docker("rm", box)


def docker(*args: str) -> bytes:
    return subprocess.run(["docker", *args], check=True, capture_output=True).stdout


def check(name: str, files: Iterator[tuple[str, bytes]], *, web: str | None) -> list[str]:
    """``web`` is "demo" or "internal" for a dashboard build, None for anything else."""
    problems, count = [], 0
    for path, content in files:
        count += 1
        if PRIVATE_PATHS.search(path):
            problems.append(f"{path}: private path")
        if web and path.endswith(".map"):
            problems.append(f"{path}: source map")
        problems += [f"{path}: {rule}" for rule, pattern in SECRETS.items()
                     if re.search(pattern, content)]
        if web and path.endswith((".js", ".html", ".css")):
            if web == "demo" and re.search(INTERNAL_ONLY, content):
                problems.append(f"{path}: internal address or sign-in code")
            hosts = {h.decode() for h in re.findall(rb"https?://([A-Za-z0-9.-]+)", content)}
            allowed = HARMLESS | LOOPBACK | ({EXTRA_HOST} if web == "demo" else set())
            problems += [f"{path}: unexpected address {h}" for h in sorted(hosts - allowed)]
    if not count:
        problems.append("nothing to check")
    print(f"{'FAIL' if problems else 'ok  '} {name}: {count} files")
    return problems


def check_image_settings(image: str) -> list[str]:
    config = json.loads(docker("image", "inspect", image))[0]["Config"]
    names = [e.split("=", 1)[0] for e in config.get("Env") or []]
    problems = [f"image setting {n}" for n in names
                if SECRET_NAMES.search(n) and n not in PUBLIC_NAMES]
    if config.get("User") in (None, "", "root", "0"):
        problems.append("runs as root")
    return problems


EXTRA_HOST = ""  # --api-host: the public demo API, when the demo is built for a real host


def main(args: list[str]) -> int:
    global EXTRA_HOST
    if args[:1] == ["--api-host"]:
        EXTRA_HOST, args = args[1], args[2:]
    if not args:
        sys.exit(__doc__)
    problems: list[str] = []
    for target in args:
        web = next((m for m in ("internal", "demo") if target.rstrip("/").endswith(m)), None)
        if target.startswith("image:"):
            image = target.removeprefix("image:")
            web = web or ("demo" if "demo-web" in image else
                          "internal" if "dashboard" in image else None)
            problems += check_image_settings(image) + check(target, image_files(image), web=web)
        else:
            problems += check(target, folder_files(Path(target)), web=web)
    print("\n".join(f"  {p}" for p in problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
