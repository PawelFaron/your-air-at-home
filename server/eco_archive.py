"""Lossless, self-contained SQLite history. Times and chunk boundaries are UTC."""

import argparse
import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing
from itertools import accumulate, repeat
from pathlib import Path

import zstandard as zstd

DAY = 86400
WEEK = 7 * DAY
FIRST = 946684800  # Leave pre-sync timestamps and incomplete legacy rows alone.
COLUMNS = {
    "measurements": "id uuid name device_time seq pm25 pm10 voc temp humidity pressure recv_at".split(),
    "status": "id uuid name rssi bright v5 color fw recv_at".split(),
}
CLOCK = {"measurements": "device_time", "status": "recv_at"}
FORMAT = b"eco1\n"


def init_db(db):
    db.execute("""CREATE TABLE IF NOT EXISTS history_blocks(
        kind TEXT NOT NULL, uuid TEXT NOT NULL, bucket INTEGER NOT NULL,
        lo INTEGER NOT NULL, hi INTEGER NOT NULL, received INTEGER,
        n INTEGER NOT NULL, payload BLOB NOT NULL,
        PRIMARY KEY(kind,uuid,bucket))""")


def _deltas(values):
    return [values[0]] + [b - a for a, b in zip(values, values[1:])]


def _column(values):
    # Never round a sensor value. The dictionary contains the original doubles.
    if values.count(values[0]) == len(values):
        return ["constant", values[0]]
    if all(type(v) is int for v in values):
        return ["delta", _deltas(values)]
    if all(type(v) is float for v in values):
        keys = sorted(set(values))
        codes = {v: i for i, v in enumerate(keys)}
        return ["dictionary", keys, _deltas([codes[v] for v in values])]
    return ["plain", values]


def _values(line, n):
    mode, *args = json.loads(line)
    if mode == "constant":
        return repeat(args[0], n)
    if mode == "delta":
        return accumulate(args[0])
    if mode == "dictionary":
        return map(args[0].__getitem__, accumulate(args[1]))
    if mode == "plain":
        return args[0]
    raise ValueError("Unknown archive column")


def encode(rows):
    lines = [
        json.dumps(_column(col), separators=(",", ":"), allow_nan=False).encode()
        for col in zip(*rows, strict=True)
    ]
    return zstd.ZstdCompressor(level=22, write_checksum=True).compress(FORMAT + b"\n".join(lines))


def decode(kind, payload, n, fields=None):
    raw = zstd.ZstdDecompressor().decompress(payload)
    columns = COLUMNS[kind]
    lines = raw[len(FORMAT) :].split(b"\n")
    if not raw.startswith(FORMAT) or len(lines) != len(columns):
        raise ValueError("Unknown archive format")
    selected = fields or columns
    rows = list(zip(*(_values(lines[columns.index(k)], n) for k in selected), strict=True))
    if len(rows) != n:
        raise ValueError("Invalid archive length")
    return rows


def readings(db, uid, lo, hi, metrics):
    """One snapshot includes either the source rows or their replacement block."""
    if not metrics or not set(metrics).issubset(COLUMNS["measurements"][5:11]):
        raise ValueError("Invalid measurement columns")
    fields = ["device_time", "id", *metrics]
    db.row_factory = None
    db.execute("BEGIN")
    rows = db.execute(
        f"SELECT {','.join(fields)} FROM measurements WHERE uuid=? AND device_time>=? "
        "AND device_time<? ORDER BY device_time,id",
        (uid, lo, hi),
    ).fetchall()
    blocks = db.execute(
        "SELECT n,payload FROM history_blocks WHERE kind='measurements' AND uuid=? "
        "AND bucket BETWEEN ? AND ? AND hi>=? AND lo<? ORDER BY bucket",
        (uid, int(lo // WEEK), int(hi // WEEK), lo, hi),
    ).fetchall()
    db.commit()
    for n, payload in blocks:
        rows.extend(r for r in decode("measurements", payload, n, fields) if lo <= r[0] < hi)
    if blocks:
        rows.sort(key=lambda r: (r[0], r[1]))
    return [(r[0], *r[2:]) for r in rows]


def _block(db, kind, uid, bucket):
    return db.execute(
        "SELECT n,payload FROM history_blocks WHERE kind=? AND uuid=? AND bucket=?",
        (kind, uid, bucket),
    ).fetchone()


def duplicate(db, uid, stamp, seq):
    """SQLite's live UNIQUE constraint cannot see archived retransmissions."""
    if not uid or not isinstance(stamp, (int, float)) or seq is None:
        return False
    block = db.execute(
        """SELECT n,payload FROM history_blocks WHERE kind='measurements'
        AND uuid=? AND bucket=? AND ? BETWEEN lo AND hi""",
        (uid, stamp // WEEK, stamp),
    ).fetchone()
    return bool(
        block and (stamp, seq) in decode("measurements", block[1], block[0], ["device_time", "seq"])
    )


def _pack_block(db, kind, uid, bucket, cutoff, high_id):
    clock = CLOCK[kind]
    cols = COLUMNS[kind]
    begin = max(FIRST, bucket * WEEK)
    end = min((bucket + 1) * WEEK, cutoff)
    # Pin the latest row even for an offline device. Keep the largest rowid
    # live so SQLite cannot reuse an archived id on the next insert.
    where = f"""uuid=? AND {clock}>=? AND {clock}<? AND id<?
        AND recv_at IS NOT NULL AND id != (SELECT id FROM {kind} WHERE uuid=? ORDER BY {clock} DESC,id DESC LIMIT 1)"""
    args = (uid, begin, end, high_id, uid)
    query = f"SELECT {','.join(cols)} FROM {kind} WHERE {where} ORDER BY {clock},id"
    fresh = db.execute(query, args).fetchall()
    if not fresh:
        return 0
    old = _block(db, kind, uid, bucket)
    rows = decode(kind, old[1], old[0]) if old else []
    rows.extend(fresh)
    idx = cols.index(clock)
    rows.sort(key=lambda r: (r[idx], r[0]))
    payload = encode(rows)
    if decode(kind, payload, len(rows)) != rows:
        raise ValueError("Archive round trip failed")
    # All expensive compression is outside the writer transaction. Never
    # delete rows if another writer changed the source during compression.
    with db:
        db.execute("BEGIN IMMEDIATE")
        if _block(db, kind, uid, bucket) != old or db.execute(query, args).fetchall() != fresh:
            raise RuntimeError("History changed while compressing. Retry the maintenance job.")
        db.execute(
            "INSERT OR REPLACE INTO history_blocks VALUES(?,?,?,?,?,?,?,?)",
            (
                kind,
                uid,
                bucket,
                rows[0][idx],
                rows[-1][idx],
                max(r[-1] for r in rows),
                len(rows),
                payload,
            ),
        )
        if db.execute(f"DELETE FROM {kind} WHERE {where}", args).rowcount != len(fresh):
            raise RuntimeError("Archive row count mismatch")
    return len(fresh)


def pack(db, cutoff):
    init_db(db)
    for kind, clock in CLOCK.items():
        high_id = db.execute(f"SELECT MAX(id) FROM {kind}").fetchone()[0]
        groups = db.execute(
            f"""SELECT DISTINCT uuid, {clock}/? FROM {kind}
            WHERE uuid IS NOT NULL AND uuid!='' AND recv_at IS NOT NULL AND {clock}>=? AND {clock}<?
            ORDER BY 1,2""",
            (WEEK, FIRST, cutoff),
        ).fetchall()
        count = 0
        for uid, bucket in groups:
            count += _pack_block(db, kind, uid, bucket, cutoff, high_id)
        print(kind, "packed:", count, flush=True)


def compress_logs(folder):
    """Pack completed collector logs only. Leave the active log and journal alone."""
    import datetime as dt

    today = dt.date.today()
    for path in folder.glob("eco_server.log.????-??-??*"):
        match = re.fullmatch(r"eco_server\.log\.(\d{4}-\d\d-\d\d)(\.zst)?", path.name)
        if not match or path.is_symlink() or not path.is_file():
            continue
        age = (today - dt.date.fromisoformat(match[1])).days
        if match[2]:
            if age >= 7:
                path.unlink()
            continue
        if age <= 0:
            continue
        target = path.with_name(path.name + ".zst")
        if target.exists():
            continue
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
            name = Path(tmp.name)
            try:
                with path.open("rb") as src:
                    zstd.ZstdCompressor(level=22, write_checksum=True).copy_stream(
                        src, tmp, size=os.fstat(src.fileno()).st_size
                    )
                tmp.flush()
                os.fsync(tmp.fileno())
                with (
                    path.open("rb") as src,
                    name.open("rb") as packed,
                    zstd.ZstdDecompressor().stream_reader(packed) as reader,
                ):
                    while chunk := reader.read(65536):
                        if chunk != src.read(len(chunk)):
                            raise ValueError("Compressed log verification failed")
                    if src.read(1):
                        raise ValueError("Truncated log")
                os.replace(name, target)
                path.unlink()
            finally:
                name.unlink(missing_ok=True)


def verify(db, restore=False):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite integrity check failed")
    init_db(db)
    for kind, cols in COLUMNS.items():
        blocks = db.execute(
            "SELECT uuid,bucket FROM history_blocks WHERE kind=?", (kind,)
        ).fetchall()
        total = 0
        for uid, bucket in blocks:
            with db:
                db.execute("BEGIN IMMEDIATE" if restore else "BEGIN")
                n, payload = _block(db, kind, uid, bucket)
                rows = decode(kind, payload, n)
                if restore:
                    db.executemany(
                        f"INSERT INTO {kind} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                        rows,
                    )
                    db.execute(
                        "DELETE FROM history_blocks WHERE kind=? AND uuid=? AND bucket=?",
                        (kind, uid, bucket),
                    )
                total += n
        print(kind, "restored:" if restore else "verified:", total, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("pack", "verify", "unpack"))
    parser.add_argument(
        "--db", default=os.environ.get("ECO_DB", str(Path(__file__).with_name("eco.db")))
    )
    parser.add_argument(
        "--days", type=int, default=1, help="Keep at least this many recent days uncompressed"
    )
    parser.add_argument(
        "--logs", action="store_true", help="Compress rotated EcoLife logs and retain seven dates"
    )
    parser.add_argument(
        "--vacuum", action="store_true", help="Reclaim free space after initial bulk packing"
    )
    args = parser.parse_args()
    if args.days < 1:
        parser.error("--days must be positive")
    with closing(
        sqlite3.connect(Path(args.db).resolve().as_uri() + "?mode=rw", uri=True, timeout=30)
    ) as db:
        if args.action == "pack":
            pack(db, int(time.time()) - args.days * DAY)
        else:
            verify(db, restore=args.action == "unpack")
        # Return space after a bulk migration. During steady operation SQLite
        # reuses freed pages, so avoid a whole-file write every six hours.
        bulk = (
            args.action == "pack"
            and db.execute("PRAGMA freelist_count").fetchone()[0]
            > db.execute("PRAGMA page_count").fetchone()[0] // 2
        )
        if args.vacuum or bulk:
            db.execute("VACUUM")
    if args.logs:
        compress_logs(Path(args.db).resolve().parent)
