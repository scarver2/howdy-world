# python-fastapi/app/main.py
import re

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
# from fastapi.staticfiles import StaticFiles

app = FastAPI(title="Howdy World")

# The proxy serves this app under /python-fastapi/ and strips that prefix.
# It passes the prefix in X-Forwarded-Prefix; using it as root_path makes
# /docs load /python-fastapi/openapi.json. (Starlette's slash redirects ignore
# root_path; the proxy maps those under the prefix.)
# The value lands in the docs HTML, so accept only plain path segments.
_PREFIX = re.compile(r"/[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*")


class ForwardedPrefix:
    def __init__(self, asgi_app):
        self.asgi_app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            for name, value in scope.get("headers", []):
                if name == b"x-forwarded-prefix":
                    prefix = value.decode("latin-1").rstrip("/")
                    if _PREFIX.fullmatch(prefix):
                        scope = dict(scope, root_path=prefix)
                    break
        await self.asgi_app(scope, receive, send)


app.add_middleware(ForwardedPrefix)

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

@app.get("/", response_class=HTMLResponse)
def root():
    return HOWDY_HTML

# app.mount("/", StaticFiles(directory="public", html=True), name="public")
