"""Sobe a API: `uv run aurora-api` ou `uv run python -m aurora`."""
import os

import uvicorn

from . import config  # noqa: F401  (carrega o .env antes de ler AURORA_HOST/PORT)


def main() -> None:
    uvicorn.run(
        "aurora.api:create_app",
        factory=True,
        host=os.environ.get("AURORA_HOST", "127.0.0.1"),
        port=int(os.environ.get("AURORA_PORT", "8000")),
    )


if __name__ == "__main__":
    main()
