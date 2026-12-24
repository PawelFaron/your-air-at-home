"""Authenticated iPhone API. Bind only to loopback behind an HTTPS proxy."""
import base64
import datetime as dt
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import sys
import tempfile

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse

import dashboard

ACCESS = Path(__file__).with_name(".eco-remote.sha256")
USER = "air"


def generate(path=ACCESS):
    # A generated 192-bit API key doubles as the Basic password. Never use
    # this fast fingerprint for a user-selected password.
    password = secrets.token_urlsafe(24)
    header = b"Basic " + base64.b64encode(f"{USER}:{password}".encode("ascii"))
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(hashlib.sha256(header).hexdigest().encode("ascii"))
    os.replace(f.name, path)
    return password


class RequireLogin:
    def __init__(self, app, fingerprint):
        self.app = app
        self.fingerprint = fingerprint

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = scope["headers"]
        auth = [value for name, value in headers if name == b"authorization"]
        if len(auth) != 1 or not hmac.compare_digest(hashlib.sha256(auth[0]).digest(), self.fingerprint):
            response = JSONResponse({"detail": "Login required"}, 401, headers={
                "Cache-Control": "no-store", "WWW-Authenticate": 'Basic realm="Your Air at Home"'
            })
            return await response(scope, receive, send)
        if scope["method"] == "POST" and (
            dict(headers).get(b"content-type", b"").split(b";")[0].strip().lower() != b"application/json"
            or any(k == b"origin" for k, v in headers)
        ):
            return await JSONResponse({"detail": "App JSON requests only"}, 403)(scope, receive, send)

        async def private_send(message):
            if message["type"] == "http.response.start":
                message["headers"].append((b"cache-control", b"no-store"))
            await send(message)

        await self.app(scope, receive, private_send)


def history(uuid: str = Query(min_length=1, max_length=128),
            hours: float = Query(24, gt=0, le=168), date: str | None = None):
    if date is not None:
        try:
            start = dt.date.fromisoformat(date)
            if not 1970 <= start.year <= 9998 or date != start.isoformat():
                raise ValueError
        except ValueError:
            raise HTTPException(400, "Invalid date")
    return dashboard.history(uuid, hours, date)


def create_app(path=ACCESS):
    fingerprint = bytes.fromhex(path.read_text(encoding="ascii"))
    if len(fingerprint) != 32:
        raise ValueError("Invalid remote access configuration")
    api = FastAPI(openapi_url=None, redirect_slashes=False)
    api.add_middleware(RequireLogin, fingerprint=fingerprint)
    api.get("/api/latest")(dashboard.latest)
    api.get("/api/history")(history)
    api.post("/api/rename")(dashboard.rename)
    return api


if __name__ == "__main__":
    if sys.argv[1:] != ["generate"]:
        sys.exit("Usage: python remote.py generate")
    print(generate())
