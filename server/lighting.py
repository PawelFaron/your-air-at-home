"""Per-device LED settings. Protocol fields documented by szupi-ipuzs/ecolife_ha_local."""
import base64
import json
import os
import sqlite3
import time
from contextlib import closing

from Crypto.Cipher import AES

TTL = 180
ACTIVE = ("queued", "schedule", "sent")


def init_db(db):
    db.execute("""CREATE TABLE IF NOT EXISTS led_requests(
        uuid TEXT PRIMARY KEY, brightness INTEGER NOT NULL, start INTEGER, end INTEGER,
        stage TEXT NOT NULL, created INTEGER NOT NULL, attempts INTEGER NOT NULL)""")


def reply(db, dev, status, frame):
    """Only respond to registered devices and only after an explicit save."""
    uid = dev.get("uuid")
    if not uid or status.get("UUID") != uid:
        return
    db.execute("BEGIN IMMEDIATE")
    row = db.execute("SELECT brightness,start,end,stage,created,attempts FROM led_requests WHERE uuid=?",
                     (uid,)).fetchone()
    if not row or row[3] not in ACTIVE:
        return
    level, start, end, stage, created, attempts = row
    payload = None
    more = False
    if not 0 <= time.time() - created < TTL:
        stage = "expired"
    elif stage == "schedule":
        payload = {"cm": "BRIGHTIME", "data": [start, end]}
        stage = "sent"
    elif stage == "sent" and str(status.get("bright")) == str(level):
        stage = "confirmed"
    elif attempts >= 3:
        stage = "expired"
    else:
        payload = {"cm": "BRIGHT", "data": str(level)}
        more = stage == "queued" and start is not None
        stage = "schedule" if more else "sent"
        attempts += 1
    db.execute("UPDATE led_requests SET stage=?, attempts=? WHERE uuid=?", (stage, attempts, uid))
    if payload is None:
        return
    offset = 1 + len(base64.b64encode(dev["token"].encode()))
    iv = base64.b64decode(frame[offset:offset + 24], validate=True)
    raw = json.dumps(payload, separators=(",", ":")).encode()
    cipher = AES.new(base64.b64decode(dev["key"]), AES.MODE_CBC, iv)
    encrypted = cipher.encrypt(raw + os.urandom(-len(raw) % 16))
    return (b"R" if more else b"S") + base64.b64encode(iv) + base64.b64encode(encrypted)


def routes(app, path):
    from fastapi import HTTPException, Query, Request, Response
    from pydantic import BaseModel, Field, StrictInt

    class Change(BaseModel):
        uuid: str = Field(min_length=1, max_length=128)
        brightness: StrictInt
        start: StrictInt | None = None
        end: StrictInt | None = None

    def current(db, uid):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='led_requests' AND type='table'").fetchone():
            raise HTTPException(503, "Update and restart the collector")
        row = db.execute("SELECT bright,recv_at FROM status WHERE uuid=? ORDER BY recv_at DESC,id DESC LIMIT 1",
                         (uid,)).fetchone()
        if not row or not isinstance(row[0], int) or not 0 <= row[0] <= 100:
            raise HTTPException(409, "No LED telemetry")
        reported, stamp = row
        now = int(time.time())
        request = db.execute("SELECT brightness,start,end,stage,created FROM led_requests WHERE uuid=?",
                             (uid,)).fetchone()
        target, start, end, stage, created = request or (reported, None, None, "idle", now)
        if stage in ACTIVE and not 0 <= now - created < TTL:
            stage = "expired"
        if stage == "confirmed" and reported != target:
            stage = "idle"
        return dict(uuid=uid, reported=reported, age=now-stamp, brightness=target if stage in (*ACTIVE, "expired") else reported,
                    start=start, end=end, stage=stage)

    @app.get("/api/led")
    def get_led(response: Response, uuid: str = Query(min_length=1, max_length=128)):
        response.headers["Cache-Control"] = "no-store"
        with closing(sqlite3.connect(path())) as db:
            return current(db, uuid)

    @app.post("/api/led")
    def set_led(request: Request, change: Change):
        if "origin" in request.headers or request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(403, "App JSON requests only")
        a, b = change.start, change.end
        if not 0 <= change.brightness <= 100 or change.brightness % 10:
            raise HTTPException(422, "Brightness must be 0 to 100 in steps of 10")
        if (a is None) != (b is None) or (a is not None and not 0 <= a < b <= 24):
            raise HTTPException(422, "Invalid hours")
        with closing(sqlite3.connect(path())) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = current(db, change.uuid)
            if not 0 <= previous["age"] <= TTL:
                raise HTTPException(409, "Device offline")
            if a is None:
                a, b = previous["start"], previous["end"]
            db.execute("INSERT OR REPLACE INTO led_requests VALUES(?,?,?,?, 'queued', ?, 0)",
                       (change.uuid, change.brightness, a, b, int(time.time())))
            return current(db, change.uuid)
