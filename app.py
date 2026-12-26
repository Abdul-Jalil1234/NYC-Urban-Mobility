"""Vercel entrypoint.

Vercel's Python runtime looks for a WSGI application named `app` in this file.
All routing and logic live in the `backend` package.
"""

from backend.app import create_app

app = create_app()
