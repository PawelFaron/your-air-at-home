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
app.add_middleware(GZipMiddleware, minimum_size=2048, compresslevel=2)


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
    rows = q(
        "SELECT device_time,pm25,pm10,voc,temp,humidity,pressure FROM measurements "
        "WHERE uuid=? AND device_time>=? AND device_time<? ORDER BY device_time ASC",
        (uuid, lo, hi),
    )
    return JSONResponse(rows)


# Before clock sync an ECL01 can report seconds since boot as dates in 1970.
# Ignore those dates in the picker. Keep the original measurements intact.
FIRST_VALID_TIME = 946684800  # 2000-01-01 UTC


@app.get("/api/range")
def data_range(uuid: str = Query(min_length=1, max_length=128)):
    # Two index seeks, including on databases with years of measurements.
    sql = ("SELECT device_time FROM measurements WHERE uuid=? "
           "AND device_time BETWEEN ? AND ? ORDER BY device_time ")
    params = (uuid, FIRST_VALID_TIME, int(time.time()))
    def edge(order):
        rows = q(sql + order + " LIMIT 1", params)
        return rows[0]["device_time"] if rows else None
    lo, hi = edge("ASC"), edge("DESC")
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
    conn = ro()
    try:
        conn.row_factory = None
        rows = conn.execute(
            f"SELECT device_time, {metric} FROM measurements WHERE uuid=? "
            f"AND device_time>=? AND device_time<? AND {metric} IS NOT NULL "
            "ORDER BY device_time, id",
            (uuid, max(start, FIRST_VALID_TIME), end),
        ).fetchall()
    finally:
        conn.close()
    return JSONResponse(rows)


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

    rows = q(
        f"SELECT device_time, {metric} v FROM measurements WHERE uuid=? AND {metric} IS NOT NULL "
        "ORDER BY device_time ASC",
        (uuid,),
    )
    buckets = {}
    for r in rows:
        d = dt.datetime.fromtimestamp(r["device_time"])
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
        b["vals"].append(r["v"])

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
    n = q("SELECT COUNT(*) c FROM measurements")[0]["c"]
    last = q("SELECT MAX(recv_at) m FROM measurements")[0]["m"]
    return {"measurements": n, "last_recv_at": last, "age_sec": (int(time.time()) - last) if last else None}


@app.get("/")
def index():
    return FileResponse(os.path.join(WEB_DIR, "index.html"))


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
