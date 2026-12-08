"""Vercel Python serverless entrypoint for The Lost & Found Detective."""

import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from db import DB_PATH, init_db  # noqa: E402
from seed import seed_database  # noqa: E402
from server import DetectiveHandler  # noqa: E402

_INITIALIZED = False


def _ensure_initialized() -> None:
    global _INITIALIZED
    if _INITIALIZED and os.path.exists(DB_PATH):
        return
    init_db(DB_PATH)
    if os.environ.get("SEED_DEMO_DATA", "false").lower() in ("1", "true", "yes"):
        seed_database(DB_PATH, reset=False)
    _INITIALIZED = True


class handler(DetectiveHandler):
    """Vercel serverless HTTP handler."""

    def do_GET(self) -> None:
        _ensure_initialized()
        super().do_GET()

    def do_POST(self) -> None:
        _ensure_initialized()
        super().do_POST()
