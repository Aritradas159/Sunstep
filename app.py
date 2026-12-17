"""Vercel Python/FastAPI entrypoint for Sunstep.

Exposes the FastAPI ASGI instance named `app` at the project root so both
`uvicorn app:app` (local) and Vercel's zero-config Python/FastAPI runtime
discover it automatically.
"""

from backend.main import app

__all__ = ["app"]
