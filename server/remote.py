"""Authenticated iPhone API. Bind only to loopback behind an HTTPS proxy."""
import asyncio
import base64
import getpass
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
from fastapi.middleware.gzip import GZipMiddleware

import dashboard
import lighting

ACCESS = Path(__file__).with_name(".eco-remote.sha256")
USER = "air"


def derive(header, salt):
    return hashlib.pbkdf2_hmac("sha256", header, salt, 600_000)


def set_password(password, path=ACCESS):
    if not password or any(c in password for c in "\r\n"):
        raise ValueError("A nonempty single-line password is required")
    header = b"Basic " + base64.b64encode(f"{USER}:{password}".encode())
    salt = secrets.token_bytes(16)
    record = "pbkdf2-sha256-600000:" + salt.hex() + ":" + derive(header, salt).hex()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(record.encode("ascii"))
    os.replace(f.name, path)


def generate(path=ACCESS):
    password = secrets.token_urlsafe(24)
    set_password(password, path)
    return password


class RequireLogin:
    def __init__(self, app, fingerprint, salt):
        self.app = app
        self.reader = os.getenv("ECO_READER_SHA256", "")
        self.fingerprint = fingerprint
        self.salt = salt
        # Earlier versions issued a 192-bit random key with a SHA-256 fingerprint.
        self.verified = None if salt else fingerprint
        self.check_lock = asyncio.Lock()

    async def accepts(self, header):
        if not header.startswith(b"Basic "):
            return False
        candidate = hashlib.sha256(header).digest()
        if self.verified is not None:
            return hmac.compare_digest(candidate, self.verified)
        # Serialize costly checks and cache only a successful match in RAM.
        async with self.check_lock:
            if self.verified is not None:
                return hmac.compare_digest(candidate, self.verified)
            actual = await asyncio.to_thread(derive, header, self.salt)
            if not hmac.compare_digest(actual, self.fingerprint):
                return False
            self.verified = candidate
            return True

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = scope["headers"]
        auth = [value for name, value in headers if name == b"authorization"]
        read_only = (self.reader and len(auth) == 1 and auth[0].startswith(b"Basic ")
                     and scope["method"] == "GET" and scope["path"] == "/api/latest"
                     and hmac.compare_digest(hashlib.sha256(auth[0]).hexdigest(), self.reader))
        if not read_only and (len(auth) != 1 or not await self.accepts(auth[0])):
            if auth:
                await asyncio.sleep(1)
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
    record = path.read_text(encoding="ascii")
    salt = None
    if record.startswith("pbkdf2-sha256-600000:"):
        _, encoded, record = record.split(":")
        salt = bytes.fromhex(encoded)
        if len(salt) != 16:
            raise ValueError("Invalid salt")
    fingerprint = bytes.fromhex(record)
    if len(fingerprint) != 32:
        raise ValueError("Invalid remote access configuration")
    api = FastAPI(openapi_url=None, redirect_slashes=False)
    api.add_middleware(GZipMiddleware, minimum_size=2048, compresslevel=2)
    api.add_middleware(RequireLogin, fingerprint=fingerprint, salt=salt)
    api.get("/api/latest")(dashboard.latest)
    api.get("/api/history")(history)
    # enable-remote.sh can also run against an older dashboard installation.
    if hasattr(dashboard, "series"):
        api.get("/api/series")(dashboard.series)
        api.get("/api/range")(dashboard.data_range)
    api.post("/api/rename")(dashboard.rename)
    lighting.routes(api, lambda: dashboard.DB_PATH)
    return api


if __name__ == "__main__":
    if sys.argv[1:] == ["generate"]:
        print(generate())
    elif sys.argv[1:] == ["password"]:
        password = getpass.getpass("New API password: ")
        if password != getpass.getpass("Confirm password: "):
            sys.exit("Passwords do not match")
        set_password(password)
    else:
        sys.exit("Usage: python remote.py generate|password")
