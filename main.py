#!/usr/bin/env python3
"""EchoDrop entry point."""

import logging

from src.echodrop.server import serve


def setup_logging() -> None:
    """Configure application-wide logging."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


if __name__ == "__main__":
    setup_logging()
    serve()