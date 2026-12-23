"""Run the API: ``API_ENV_FILE=../private/local/api.env python -m dmvma_intel.api``.

``python -m dmvma_intel.api --schema`` only rewrites ``docs/openapi.json``."""

from __future__ import annotations

import sys

import uvicorn

from dmvma_intel.api.app import create_app, schema_json
from dmvma_intel.api.settings import load_api_settings
from dmvma_intel.config import REPO_ROOT
from dmvma_intel.log import configure_logging

SCHEMA_PATH = REPO_ROOT / "docs" / "openapi.json"


def main() -> None:
    if sys.argv[1:] == ["--schema"]:
        SCHEMA_PATH.write_bytes(schema_json().encode())
        return
    settings = load_api_settings()
    configure_logging(settings.log_level)
    app = create_app(settings)
    # Internal mode listens on this computer only. A demo runs inside a container.
    host = "127.0.0.1" if settings.mode == "internal" else settings.host or "0.0.0.0"
    uvicorn.run(app, host=host, port=settings.port, access_log=False, log_config=None,
                server_header=False, proxy_headers=False)


if __name__ == "__main__":
    main()
