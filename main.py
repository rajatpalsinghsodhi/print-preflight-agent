"""Vercel/ASGI entrypoint — re-export the FastAPI app."""
from backend.server import app  # noqa: F401
