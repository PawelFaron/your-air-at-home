#!/usr/bin/env python3
"""EcoLife dashboard: JSON API + static frontend (served from ./web).

Reads the SQLite written by eco_server.py. The API also stores LED requests and a small
`device_names` table that lets you rename devices from the UI without touching
the per-device registry or rewriting measurement rows. Everything is keyed by
the stable device `uuid`, so renaming never loses history.
"""
import datetime as dt
import os
import sqlite3
import lighting
import eco_archive
from contextlib import closing
import statistics
import time

from fastapi import FastAPI, Query, HTTPException
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("ECO_DB", os.path.join(HERE, "eco.db"))
WEB_DIR = os.path.join(HERE, "web")

METRICS = ("pm25", "pm10", "voc", "temp", "humidity", "pressure")
DOW_PL = ["Pn", "Wt", "Śr", "Cz", "Pt", "So", "Nd"]

app = FastAPI(title="EcoLife", docs_url=None, redoc_url=None)
lighting.routes(app, lambda: DB_PATH)
app.add_middleware(GZipMiddleware, minimum_size=2048, compresslevel=9)


def ro():
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def rw():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@app.on_event("startup")
def _startup():
    with closing(rw()) as c, c:
        c.execute("CREATE TABLE IF NOT EXISTS device_names(uuid TEXT PRIMARY KEY, name TEXT)")


def name_overrides():
    try:
        with closing(ro()) as c:
            return {r["uuid"]: r["name"] for r in c.execute("SELECT uuid,name FROM device_names")}
    except sqlite3.OperationalError:
        return {}


def q(sql, args=()):
    with closing(ro()) as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


# --------------------------------------------------------------------- latest -
@app.get("/api/latest")
def latest():
    ov = name_overrides()
    out = []
    for d in q("SELECT DISTINCT uuid FROM measurements WHERE uuid IS NOT NULL AND uuid != ''"):
        uuid = d["uuid"]
        m = q("SELECT * FROM measurements WHERE uuid=? ORDER BY device_time DESC LIMIT 1", (uuid,))
        if not m:
            continue
        row = m[0]
        s = q("SELECT rssi,fw FROM status WHERE uuid=? ORDER BY recv_at DESC LIMIT 1", (uuid,))
        st = s[0] if s else {}
        row["name"] = ov.get(uuid) or row.get("name")
        row["rssi"] = st.get("rssi")
        row["fw"] = st.get("fw")
        row["age_sec"] = int(time.time()) - (row.get("recv_at") or 0)
        out.append(row)
    out.sort(key=lambda r: (r["name"] or "").lower())
    return JSONResponse(out)


# -------------------------------------------------------------------- history -
def _day_bounds(date_str: str):
    d = dt.datetime.strptime(date_str, "%Y-%m-%d")
    lo = d.replace(hour=0, minute=0, second=0, microsecond=0)
    return lo.timestamp(), (lo + dt.timedelta(days=1)).timestamp()


@app.get("/api/history")
def history(uuid: str, hours: float = 24.0, date: str | None = None):
    if date:
        lo, hi = _day_bounds(date)
    else:
        hi = time.time() + 1
        lo = hi - hours * 3600
    with closing(ro()) as db:
        rows = eco_archive.readings(db, uuid, lo, hi, METRICS)
    keys = ("device_time", *METRICS)
    return JSONResponse([dict(zip(keys, row)) for row in rows])


# Before clock sync an ECL01 can report seconds since boot as dates in 1970.
# Ignore those dates in the picker. Keep the original measurements intact.
FIRST_VALID_TIME = 946684800  # 2000-01-01 UTC


@app.get("/api/range")
def data_range(uuid: str = Query(min_length=1, max_length=128)):
    edges = q("""SELECT MIN(lo) lo, MAX(hi) hi FROM (
        SELECT MIN(device_time) lo, MAX(device_time) hi FROM measurements
        WHERE uuid=? AND device_time BETWEEN ? AND ?
        UNION ALL
        SELECT MIN(lo), MAX(hi) FROM history_blocks
        WHERE kind='measurements' AND uuid=?)""", (uuid, FIRST_VALID_TIME, int(time.time()), uuid))
    lo, hi = edges[0]["lo"], edges[0]["hi"]
    def fmt(t):
        return dt.datetime.fromtimestamp(t).date().isoformat() if t else None
    return {"min": fmt(lo), "max": fmt(hi), "first": lo, "last": hi}


@app.get("/api/series")
def series(uuid: str = Query(min_length=1, max_length=128),
           metric: str = Query(min_length=1, max_length=12),
           start: int = Query(ge=0), end: int = Query(ge=1, le=253402300799)):
    """One exact metric in UTC seconds. Adjacent pages share an exclusive end."""
    if metric not in METRICS or not 0 < end - start <= 32 * 86400:
        raise HTTPException(422, "Invalid metric or interval")
    with closing(ro()) as db:
        rows = eco_archive.readings(db, uuid, max(start, FIRST_VALID_TIME), end, [metric])
    return JSONResponse([row for row in rows if row[1] is not None])


# -------------------------------------------------------------------- compare -
def _stats(vals):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    n = len(vals)
    out = {
        "n": n,
        "avg": round(statistics.fmean(vals), 2),
        "min": round(vals[0], 2),
        "max": round(vals[-1], 2),
        "p50": round(statistics.median(vals), 2),
    }
    if n >= 2:
        qs = statistics.quantiles(vals, n=4, method="inclusive")
        out["p25"], out["p75"] = round(qs[0], 2), round(qs[2], 2)
    else:
        out["p25"] = out["p75"] = out["p50"]
    return out


@app.get("/api/compare")
def compare(uuid: str, metric: str = "temp", groupby: str = "dow"):
    if metric not in METRICS:
        return JSONResponse({"error": "bad metric"}, status_code=400)
    if groupby not in ("hour", "dow", "day", "week", "month"):
        return JSONResponse({"error": "bad groupby"}, status_code=400)

    with closing(ro()) as db:
        rows = eco_archive.readings(db, uuid, 0, 253402300800, [metric])
    buckets = {}
    for stamp, value in rows:
        if value is None:
            continue
        d = dt.datetime.fromtimestamp(stamp)
        if groupby == "hour":
            key, label, sort = d.hour, f"{d.hour:02d}:00", d.hour
        elif groupby == "dow":
            key, label, sort = d.weekday(), DOW_PL[d.weekday()], d.weekday()
        elif groupby == "day":
            key = label = d.strftime("%Y-%m-%d"); sort = d.timestamp()
        elif groupby == "week":
            key = label = d.strftime("%G-T%V"); sort = (d.isocalendar().year, d.isocalendar().week)
        else:  # month
            key = label = d.strftime("%Y-%m"); sort = (d.year, d.month)
        b = buckets.setdefault(key, {"label": label, "sort": sort, "vals": []})
        b["vals"].append(value)

    result = []
    for b in buckets.values():
        st = _stats(b["vals"])
        if st:
            st["label"] = b["label"]
            st["_sort"] = b["sort"]
            result.append(st)
    result.sort(key=lambda x: x["_sort"])
    for x in result:
        x.pop("_sort", None)
    return {"metric": metric, "groupby": groupby, "buckets": result}


# --------------------------------------------------------------------- rename -
class Rename(BaseModel):
    uuid: str
    name: str


@app.post("/api/rename")
def rename(r: Rename):
    nm = r.name.strip()[:40]
    if not nm:
        return JSONResponse({"error": "empty name"}, status_code=400)
    with closing(rw()) as c, c:
        c.execute(
            "INSERT INTO device_names(uuid,name) VALUES(?,?) "
            "ON CONFLICT(uuid) DO UPDATE SET name=excluded.name",
            (r.uuid, nm),
        )
    return {"ok": True, "uuid": r.uuid, "name": nm}


@app.get("/api/health")
def health():
    summary = q("""SELECT SUM(c) c, MAX(m) m FROM (
        SELECT COUNT(*) c, MAX(recv_at) m FROM measurements
        UNION ALL SELECT SUM(n), MAX(received) FROM history_blocks WHERE kind='measurements'
    )""")[0]
    n, last = summary["c"], summary["m"]
    return {"measurements": n, "last_recv_at": last, "age_sec": (int(time.time()) - last) if last else None}


@app.get("/")
def index():
    return FileResponse(os.path.join(WEB_DIR, "index.html"))


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
