"""Vercel FastAPI entrypoint (also works with uvicorn)."""
import sys
import os

# Ensure project root is on the path for backend/engine imports
ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.server import app  # noqa: E402,F401
