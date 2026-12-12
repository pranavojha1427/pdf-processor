"""Root ASGI entrypoint for Vercel and standard Uvicorn runners."""

from backend.app.main import app  # noqa: F401
