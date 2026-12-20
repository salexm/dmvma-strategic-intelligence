"""TLS trust for outbound HTTPS: verify certificates against the operating system's store.

Python's default bundle (certifi) ignores certificates trusted by the OS. On the dev machine
an antivirus product inspects HTTPS and re-signs certificates with a root that only the
Windows store trusts, so certifi-based verification fails. ``truststore`` (the mechanism
pip itself uses) verifies against the OS store instead — Windows, macOS, or the system
OpenSSL paths on Linux/CI. Verification and hostname checks stay mandatory; disabling
verification is never an option in this codebase.
"""

from __future__ import annotations

import ssl
from functools import lru_cache

import truststore


@lru_cache
def ssl_context() -> ssl.SSLContext:
    ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = True
    return ctx
