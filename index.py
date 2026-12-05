"""Entry point for hosting on Vercel (vercel.json sends every request here).
Locally you still start the website with:  python -m api.app"""
import os

os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")   # the project folder is read-only on Vercel

from api.app import app  # noqa: E402,F401
