"""Canonical enhanced V2 entrypoint.

Run with: ``uvicorn app.v2_final:app --app-dir apps/api-server``.
"""
from app.v2_gateway_final import app

__all__ = ["app"]
