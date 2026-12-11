"""Vercel entrypoint for BlackBird.

Vercel's Python runtime looks for a ``handler`` class in files under ``api/``.
``blackbird.server:Handler`` is a ``BaseHTTPRequestHandler``, so it can be used
directly; the project root is added to ``sys.path`` so the package imports.
"""

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from blackbird.server import Handler as handler  # noqa: E402,F401
