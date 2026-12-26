"""Entrypoint for the local API server."""

from __future__ import annotations

import os

import uvicorn


def main() -> None:
    certfile = os.environ.get("OMR_TLS_CERTFILE") or None
    keyfile = os.environ.get("OMR_TLS_KEYFILE") or None
    host = os.environ.get("OMR_HOST", "127.0.0.1")
    if bool(certfile) != bool(keyfile):
        raise SystemExit("Configure OMR_TLS_CERTFILE e OMR_TLS_KEYFILE juntos, ou deixe ambos vazios.")
    if host not in {"127.0.0.1", "localhost", "::1"} and not certfile:
        raise SystemExit("Acesso pela rede exige TLS: configure OMR_TLS_CERTFILE e OMR_TLS_KEYFILE.")
    uvicorn.run(
        "omr_api.main:app",
        host=host,
        port=int(os.environ.get("OMR_PORT", "8000")),
        reload=False,
        ssl_certfile=certfile,
        ssl_keyfile=keyfile,
    )


from omr_api.app import create_app

app = create_app()
