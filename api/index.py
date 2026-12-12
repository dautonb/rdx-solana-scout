"""Vercel Python entry point: exposes the ASGI app."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rugscout.app import app  # noqa: E402,F401
