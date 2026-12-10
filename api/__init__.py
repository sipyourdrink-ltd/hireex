"""FastAPI bridge between HireEx core and the Next.js dashboard (ticket 230).

This package is intentionally thin: routes do a single SELECT/UPDATE or
delegate to ``core/`` helpers. Anything more belongs in ``core/``.
"""
