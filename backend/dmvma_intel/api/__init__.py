"""Phase 6 web API. The only package that imports FastAPI.

It never opens files under ``private/`` or ``data/``, never loads provider API keys, and has no
route that can start research or call a language model.
"""
