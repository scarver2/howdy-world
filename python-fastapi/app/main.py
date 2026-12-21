# python-fastapi/app/main.py
import os
import re

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
# from fastapi.staticfiles import StaticFiles

# The proxy serves this app under a fixed prefix and strips it. The server gets
# that prefix from deployment config (ROOT_PATH -> uvicorn --root-path, see the
# Dockerfile), never from request headers, so a client that reaches the backend
# directly cannot choose it. With it, /docs loads <prefix>/openapi.json and the
# schema lists <prefix> as its server.
# Plain path segments only: no dot segments, nothing that needs escaping.
_ROOT_PATH = re.compile(r"(?:/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)*")


def validate_root_path(root_path: str) -> str:
    if not _ROOT_PATH.fullmatch(root_path) or any(
        segment in (".", "..") for segment in root_path.split("/")
    ):
        raise ValueError(f"invalid ROOT_PATH: {root_path!r}")
    return root_path


# Fail at startup rather than serve docs under a bad prefix.
validate_root_path(os.environ.get("ROOT_PATH", ""))

HOWDY_HTML = """<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>Howdy from Python FastAPI</title>
</head>
<body>
  <h1>Howdy, World!</h1>
</body>
</html>
"""


def create_app() -> FastAPI:
    app = FastAPI(title="Howdy World")

    @app.get("/", response_class=HTMLResponse)
    def root():
        return HOWDY_HTML

    # app.mount("/", StaticFiles(directory="public", html=True), name="public")
    return app


app = create_app()
