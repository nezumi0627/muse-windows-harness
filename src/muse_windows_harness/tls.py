"""TLS client context: the system trust store.

Windows replacement for the SDK's ``tls.py``: the SDK's trust-store check
reads OpenSSL's CA file and hash-named CA directory, which don't exist on
Windows, so it would refuse every connection. ``ssl.create_default_context()``
loads the Windows system store instead, which is what provisioning already
uses for ``https://api.muse.ai``.
"""

from __future__ import annotations

import ssl
import threading

_context: ssl.SSLContext | None = None
_context_lock = threading.Lock()


def client_context() -> ssl.SSLContext:
    """The shared client context for every HTTPS and WSS connection."""
    global _context
    with _context_lock:
        if _context is None:
            _context = ssl.create_default_context()
        return _context
