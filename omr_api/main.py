
"""Entrypoint for the API server."""

from __future__ import annotations

import os

import uvicorn

from omr_api.app import create_app

app = create_app()


def main() -> None:
    certfile = os.environ.get("OMR_TLS_CERTFILE") or None
    keyfile = os.environ.get("OMR_TLS_KEYFILE") or None

    host = os.environ.get("OMR_HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", os.environ.get("OMR_PORT", "8000")))

    if bool(certfile) != bool(keyfile):
        raise SystemExit(
            "Configure OMR_TLS_CERTFILE e OMR_TLS_KEYFILE juntos."
        )

    # A Render termina o HTTPS no proxy externo.
    # O tráfego entre o proxy e a aplicação é interno.
    is_render = os.environ.get("RENDER") == "true"

    if host not in {"127.0.0.1", "localhost", "::1"}:
        if not certfile and not is_render:
            raise SystemExit(
                "Acesso pela rede exige TLS."
            )

    uvicorn.run(
        app,
        host=host,
        port=port,
        reload=False,
        ssl_certfile=certfile,
        ssl_keyfile=keyfile,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
