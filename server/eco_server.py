#!/usr/bin/env python3
"""
EcoLife self-hosted collector.

Protocol (reverse-engineered):
  * TCP :58300  -> type 'Z' status heartbeat (~every 30s): RSSI, LED color,
                   brightness, 5V rail. May receive pending LED settings.
  * UDP :58300  -> type 'D' measurements (~every 60s): PM2.5, PM10, VOC, TEMP,
                   HUMIDITY, PRESSURE as JSON. Fire-and-forget.

Both are AES-128-CBC encrypted with a per-device key. Frame layout:
  <type char> + base64(token) + base64(IV[16]) + base64(ciphertext) + '\n'

All measurements are stored locally in SQLite.
"""
import asyncio
import lighting
import eco_archive
import base64
import datetime as dt
import json
import os
import pathlib
import sqlite3

from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

ROOT = pathlib.Path(__file__).resolve().parent
REGISTRY = pathlib.Path(os.environ.get("ECO_DEVICES", ROOT / "devices.json"))
DB_PATH = os.environ.get("ECO_DB", str(ROOT / "eco.db"))
DEVICES = json.loads(REGISTRY.read_text()) if REGISTRY and REGISTRY.exists() else []

# raw -> human conversions
CONV = {"PM25": 0.01, "PM10": 0.01, "PRESSURE": 0.01, "TEMP": 1.0, "HUMIDITY": 1.0, "VOC": 1.0}


def ts():
    return dt.datetime.now().isoformat(timespec="milliseconds")


def emit(s):
    print(s, flush=True)


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    conn = db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS measurements(
            id INTEGER PRIMARY KEY,
            uuid TEXT, name TEXT, device_time INTEGER, seq INTEGER,
            pm25 REAL, pm10 REAL, voc REAL, temp REAL, humidity REAL, pressure REAL,
            recv_at INTEGER,
            UNIQUE(uuid, device_time, seq)
        );
        CREATE INDEX IF NOT EXISTS idx_meas ON measurements(uuid, device_time);
        CREATE TABLE IF NOT EXISTS status(
            id INTEGER PRIMARY KEY,
            uuid TEXT, name TEXT, rssi INTEGER, bright INTEGER, v5 INTEGER,
            color TEXT, fw TEXT, recv_at INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_status ON status(uuid, recv_at);
        """
    )
    lighting.init_db(conn)
    eco_archive.init_db(conn)
    conn.commit()
    conn.close()


def store_measure(name, rec):
    if not rec.get("uuid") or not rec.get("deviceTime"):
        return
    vals = {m["type"]: m["value"] for m in rec.get("measures", [])}

    def g(t):
        v = vals.get(t)
        return None if v is None else v * CONV.get(t, 1.0)

    conn = db()
    try:
        # Serialize the duplicate check with a concurrent archive commit.
        conn.execute("BEGIN IMMEDIATE")
        if eco_archive.duplicate(conn, rec.get("uuid"), rec.get("deviceTime"), rec.get("sequenceNo")):
            return
        conn.execute(
            """INSERT OR IGNORE INTO measurements
               (uuid,name,device_time,seq,pm25,pm10,voc,temp,humidity,pressure,recv_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                rec.get("uuid"), name, rec.get("deviceTime"), rec.get("sequenceNo"),
                g("PM25"), g("PM10"), g("VOC"), g("TEMP"), g("HUMIDITY"), g("PRESSURE"),
                int(dt.datetime.now().timestamp()),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def store_status(name, j):
    conn = db()
    try:
        conn.execute(
            """INSERT INTO status (uuid,name,rssi,bright,v5,color,fw,recv_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                j.get("UUID"), name, j.get("RSSI"), j.get("bright"), j.get("V5"),
                json.dumps(j.get("color")), j.get("espFwVer"),
                int(dt.datetime.now().timestamp()),
            ),
        )
        conn.commit()
    finally:
        conn.close()


# ----------------------------------------------------------------- crypto -----
def match_device(first: bytes):
    try:
        s = first.decode("latin-1")
    except Exception:  # noqa: BLE001
        return None
    for dev in DEVICES:
        tb = base64.b64encode(dev["token"].encode()).decode()
        if tb in s:
            return dev
    return None


def decrypt(first: bytes, dev: dict):
    s = first.decode("latin-1").rstrip("\r\n")
    tb = base64.b64encode(dev["token"].encode()).decode()
    i = s.find(tb)
    rest = s[i + len(tb):]
    iv_b64, ct_b64 = rest[:24], rest[24:]
    pt = AES.new(base64.b64decode(dev["key"]), AES.MODE_CBC, base64.b64decode(iv_b64)).decrypt(
        base64.b64decode(ct_b64 + "=" * (-len(ct_b64) % 4))
    )
    try:
        pt = unpad(pt, 16)
    except ValueError:
        pass
    return s[:i], pt


def json_from(pt: bytes, opener: str):
    txt = pt.decode("utf-8", "ignore")
    k = txt.find(opener)
    if k < 0:
        raise ValueError("no json")
    obj, _ = json.JSONDecoder().raw_decode(txt[k:])
    return obj


# -------------------------------------------------------------- tcp (status) --
async def handle(reader, writer):
    peer = writer.get_extra_info("peername")
    cid = f"{peer[0]}:{peer[1]}"
    try:
        first = await asyncio.wait_for(reader.read(8192), timeout=20)
    except asyncio.TimeoutError:
        writer.close()
        return
    if not first:
        writer.close()
        return
    dev = match_device(first)

    if dev:
        try:
            mtype, pt = decrypt(first, dev)
            if mtype == "Z":
                j = json_from(pt, "{")
                store_status(dev["name"], j)
                conn = db()
                try:
                    with conn:
                        answer = lighting.reply(conn, dev, j, first)
                        if answer:
                            writer.write(answer)
                finally:
                    conn.close()
                if answer:
                    await writer.drain()
        except Exception as e:  # noqa: BLE001
            emit(f"[{ts()}] {cid} Z decrypt-err {e!r}")
    writer.close()


# --------------------------------------------------------- udp (measurements) -
class UDPProto(asyncio.DatagramProtocol):
    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        cid = f"{addr[0]}:{addr[1]}/udp"
        dev = match_device(data)
        if not dev:
            return
        try:
            mtype, pt = decrypt(data, dev)
            if mtype == "D":
                arr = json_from(pt, "[")
                for rec in arr:
                    store_measure(dev["name"], rec)
        except Exception as e:  # noqa: BLE001
            emit(f"[{ts()}] {cid} UDP decrypt/parse-err {e!r} len={len(data)}")


async def main():
    init_db()
    loop = asyncio.get_running_loop()
    server = await asyncio.start_server(handle, "0.0.0.0", 58300)
    await loop.create_datagram_endpoint(UDPProto, local_addr=("0.0.0.0", 58300))
    emit(f"[{ts()}] eco_server TCP+UDP :58300 | db={DB_PATH} | {len(DEVICES)} device(s)")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
