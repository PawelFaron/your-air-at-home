"""Offline smoke tests. No network, secrets, production database or hardware needed."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in ("server", "provision")]

import dashboard
import homekit_bridge
import provision


class TestServer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.registry = Path(tmp.name) / "devices.json"
        self.registry.write_text("[]")
        db = str(Path(tmp.name) / "test.db")
        with patch.dict(os.environ, ECO_DEVICES=str(self.registry), ECO_DB=db):
            import eco_server
        self.collector = eco_server
        for obj, name, value in [
            (eco_server, "DB_PATH", db), (dashboard, "DB_PATH", db),
            (homekit_bridge, "DB_PATH", db), (provision, "REGISTRY", self.registry)
        ]:
            field = patch.object(obj, name, value)
            field.start()
            self.addCleanup(field.stop)
        self.collector.init_db()
        dashboard._startup()

    def test_measurement_history_and_rename(self):
        self.assertEqual(json.loads(dashboard.latest().body), [])
        uid = "0abc1234"
        sample = dict(uuid=uid, deviceTime=int(time.time()), sequenceNo=1, measures=[
            dict(type="TEMP", value=21.1), dict(type="HUMIDITY", value=48),
            dict(type="PM25", value=1500), dict(type="PM10", value=2320),
            dict(type="PRESSURE", value=101200), dict(type="VOC", value=33)
        ])
        for _ in range(2):
            self.collector.store_measure("Room", sample)
        self.collector.store_status("Room", dict(UUID=uid, RSSI=-55, bright=20))
        self.assertEqual(dashboard.health()["measurements"], 1)
        latest, = json.loads(dashboard.latest().body)
        self.assertEqual(latest["rssi"], -55)
        for metric, value in dict(temp=21.1, humidity=48, pm25=15, pm10=23.2,
                                  pressure=1012, voc=33).items():
            self.assertAlmostEqual(latest[metric], value)
        dashboard.rename(dashboard.Rename(uuid=uid, name="Kuchnia"))
        self.assertEqual(json.loads(dashboard.latest().body)[0]["name"], "Kuchnia")
        self.assertEqual(homekit_bridge.list_devices(), [(uid, "Kuchnia")])
        self.assertEqual(homekit_bridge.latest(uid)["temp"], 21.1)
        self.assertEqual(json.loads(dashboard.history(uid).body)[0]["temp"], 21.1)

    def test_missing_id_not_exposed(self):
        self.collector.store_measure("Invalid", dict(deviceTime=int(time.time())))
        self.assertEqual(homekit_bridge.list_devices(), [])
        self.assertEqual(json.loads(dashboard.latest().body), [])

    def test_registry_replaces_only_matching_sensor(self):
        for uid, name in [("1", "Office"), ("2", "Kitchen"), ("1", "Desk")]:
            provision.save_registry(dict(uuid=uid, name=name))
        registry = provision.read_registry()
        self.assertEqual({d["uuid"]: d["name"] for d in registry}, {"1": "Desk", "2": "Kitchen"})
        self.assertEqual(len(registry), 2)
        self.assertEqual(self.registry.stat().st_mode & 0o777, 0o600)

    def test_invalid_registry_survives(self):
        self.registry.write_text("[")
        with self.assertRaises(json.JSONDecodeError):
            provision.save_registry(dict(uuid="1", name="Room"))
        self.assertEqual(self.registry.read_text(), "[")


    def test_archive(self):
        from fastapi.testclient import TestClient
        import remote
        from contextlib import closing
        now = int(time.time())
        start = now - 170 * 86400
        with closing(self.collector.db()) as db, db:
            db.executemany("INSERT INTO measurements(uuid,device_time,temp,pm25) VALUES(?,?,?,?)",
                [("s",17,9,1), ("s",start,15,5), ("s",start+60,20,None),
                 ("s",start+120,25,7), ("other",start,60,8), ("s",now+86400,19,1)])
        key = self.registry.parent / "access"
        login = ("air", remote.generate(key))
        with TestClient(remote.create_app(key)) as client:
            for route in ["series", "range"]:
                self.assertEqual(client.get("/api/"+route).status_code, 401)
            client.auth = login
            bounds = client.get("/api/range?uuid=s").json()
            self.assertEqual((bounds["first"],bounds["last"]), (start,start+120))
            self.assertIsNone(client.get("/api/range?uuid=empty").json()["first"])
            params = dict(uuid="s", metric="temp", start=start, end=start+120)
            def series(**changes):
                return client.get("/api/series", params=params | changes)
            self.assertEqual(series().json(), [[start,15],[start+60,20]])
            self.assertEqual(series(metric="pm25").json(), [[start,5]])
            self.assertEqual(series(start=start+120,end=start+121).json(), [[start+120,25]])
            self.assertEqual(series(end=start+32*86400).status_code, 200)
            for bad in (dict(end=start),dict(end=start-1),dict(end=start+32*86400+1),
                        dict(metric="name"),dict(uuid="")):
                self.assertEqual(series(**bad).status_code, 422)
        with TestClient(dashboard.app) as local:
            self.assertEqual(local.get("/api/series",params=params).json(), [[start,15],[start+60,20]])

    def test_compression_and_late_measurements(self):
        import eco_archive as arc
        from contextlib import closing
        stamp = (int(time.time()) // arc.WEEK - 3) * arc.WEEK
        uid = "room"
        def add(t, seq):
            self.collector.store_measure("Pokój", dict(uuid=uid, deviceTime=t, sequenceNo=seq,
                measures=[dict(type="TEMP", value=21.125), dict(type="PM25", value=seq*11)]))
        for i in range(9):
            add(stamp + 60*i, i)
        add(stamp + 120, 42)
        add(stamp + arc.WEEK, 43)
        add(int(time.time()) - 10, 44)
        self.collector.store_measure("Offline",dict(uuid="old",deviceTime=stamp,sequenceNo=1,measures=[]))
        self.collector.store_measure("Offline",dict(uuid="old",deviceTime=stamp+1,sequenceNo=2,measures=[]))
        def snapshots():
            return (dashboard.health()["measurements"],dashboard.data_range(uid),
                    dashboard.history(uid, hours=24*60).body, dashboard.compare(uid, "temp","day"),
                    dashboard.series(uid, "pm25", stamp, stamp + 28*arc.DAY).body,
                    dashboard.series(uid, "temp", stamp+60, stamp+180).body,
                    homekit_bridge.latest(uid))
        before = snapshots()
        with closing(self.collector.db()) as db:
            with db:
                db.executemany("INSERT INTO status(uuid,bright,recv_at) VALUES(?,?,?)",
                               [(uid,20,stamp), (uid,0,stamp+1), (uid,10,stamp+2)])
            def raw():
                return [db.execute(f"SELECT * FROM {t} ORDER BY id").fetchall() for t in arc.COLUMNS]
            original = raw()
            arc.pack(db,stamp+240)
            self.assertEqual(snapshots(),before)
            self.assertEqual([r[-1] for r in raw()[1]], [stamp+2])
            self.assertIn("old", [s["uuid"] for s in json.loads(dashboard.latest().body)])
            add(stamp+60,1)
            self.assertEqual(snapshots(),before)
            add(stamp+1,45)
            last = snapshots()
            self.assertEqual(last[0],before[0]+1)
            for _ in range(2):
                arc.pack(db,int(time.time())-arc.DAY)
                self.assertEqual(snapshots(),last)
            arc.verify(db,restore=True)
            recovered = raw()
            self.assertEqual(recovered[0][:-1],original[0])
            self.assertEqual(recovered[1],original[1])
            self.assertEqual(snapshots(),last)

    def test_bad_compression_preserves_originals(self):
        from contextlib import closing
        import eco_archive as arc
        t = int(time.time()) - 200000
        with closing(self.collector.db()) as db:
            with db:
                db.executemany("INSERT INTO measurements(uuid,device_time,seq,recv_at) VALUES(?,?,1,?)",
                               [("s",t,t), ("s",t+60,t+60)])
            with patch.object(arc, "decode", return_value=[]), self.assertRaises(ValueError):
                arc.pack(db,t+1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM measurements").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM history_blocks").fetchone()[0],0)
            arc.pack(db,t+1)
            with db:
                db.execute("UPDATE history_blocks SET payload=x'123456'")
            with self.assertRaises(arc.zstd.ZstdError):
                arc.verify(db,restore=True)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM history_blocks").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM measurements").fetchone()[0],1)

    def test_rotated_logs(self):
        import datetime as dt
        import eco_archive as arc
        folder = self.registry.parent
        today = dt.date.today()
        log = folder/"eco_server.log"
        log.write_text("active")
        days = [folder/("eco_server.log."+str(today-dt.timedelta(days=i))) for i in (1,6)]
        for path in days:
            path.write_bytes(b"diagnostics"*10000)
        expired = folder/("eco_server.log."+str(today-dt.timedelta(days=7))+".zst")
        expired.touch()
        arc.compress_logs(folder)
        self.assertFalse(expired.exists())
        self.assertEqual(log.read_text(),"active")
        for path in days:
            self.assertFalse(path.exists())
            with arc.zstd.open(str(path)+".zst","rb") as f:
                self.assertEqual(f.read(), b"diagnostics"*10000)

    def test_led_queue(self):
        import base64
        import lighting
        from Crypto.Cipher import AES
        from fastapi.testclient import TestClient
        api = TestClient(dashboard.app)
        dev = dict(uuid="abc", token="testonly", key=base64.b64encode(os.urandom(16)))
        self.collector.store_status("Room", dict(UUID="abc", bright=20))
        db = self.collector.db()
        self.addCleanup(db.close)

        def beat(bright=20, uid="abc"):
            iv = os.urandom(16)
            frame = b"Z" + base64.b64encode(dev["token"].encode()) + base64.b64encode(iv)
            with db:
                data = lighting.reply(db, dev, {"UUID": uid, "bright": bright}, frame)
            if data:
                self.assertEqual(data[1:25], base64.b64encode(iv))
                raw = AES.new(base64.b64decode(dev["key"]), AES.MODE_CBC, iv).decrypt(base64.b64decode(data[25:]))
                return data[:1], json.JSONDecoder().raw_decode(raw.decode("latin1"))[0]

        url = "/api/led"
        def stage():
            return api.get(url+"?uuid=abc").json()["stage"]
        change = dict(uuid="abc", brightness=0)
        self.assertEqual(stage(), "idle")
        for bad in [dict(brightness=x) for x in (3, True, -10, "10", 110)] + [dict(start=7), dict(start=7,end=6), dict(start=0,end=25)]:
            self.assertEqual(api.post(url, json=change | bad).status_code, 422)
        self.assertEqual(api.post(url, json=change, headers={"origin":"https://example.org"}).status_code, 403)
        self.assertIsNone(beat())
        self.assertEqual(api.post(url, json=change).json()["stage"], "queued")
        self.assertIsNone(beat(uid="other"))
        self.assertEqual(beat(), (b"S", {"cm":"BRIGHT","data":"0"}))
        self.assertEqual(stage(), "sent")
        self.collector.store_status("Room", dict(UUID="abc", bright=0))
        self.assertIsNone(beat(0))
        self.assertEqual(stage(), "confirmed")
        self.assertIsNone(beat(0))
        api.post(url, json=dict(change, brightness=30))
        api.post(url, json=dict(change, brightness=40, start=6, end=24))
        self.assertEqual(beat(), (b"R", {"cm":"BRIGHT","data":"40"}))
        self.assertEqual(beat(), (b"S", {"cm":"BRIGHTIME","data":[6,24]}))
        with db:
            db.execute("UPDATE led_requests SET created=0")
        self.assertIsNone(beat())
        self.assertEqual(stage(), "expired")
        self.assertEqual(api.get(url+"?uuid=abc").json()["brightness"], 40)
        with db:
            db.execute("UPDATE status SET recv_at=0")
        self.assertEqual(api.post(url, json=change).status_code, 409)


    def test_tcp_led_delivery(self):
        """A status frame receives one command and a later frame confirms it."""
        import asyncio
        import base64
        from Crypto.Cipher import AES
        from Crypto.Util.Padding import pad
        from fastapi.testclient import TestClient

        key = os.urandom(16)
        dev = dict(uuid="s1", name="Test", token="testonly", key=base64.b64encode(key).decode())
        api = TestClient(dashboard.app)
        url = "/api/led?uuid=s1"

        async def exercise():
            server = await asyncio.start_server(self.collector.handle, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]

            async def status(bright):
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                iv = os.urandom(16)
                raw = json.dumps(dict(UUID="s1", bright=bright)).encode()
                encrypted = AES.new(key, AES.MODE_CBC, iv).encrypt(pad(raw, 16))
                writer.write(b"Z" + base64.b64encode(b"testonly") + base64.b64encode(iv)
                             + base64.b64encode(encrypted) + b"\n")
                await writer.drain()
                reply = await asyncio.wait_for(reader.read(), 2)
                writer.close()
                await writer.wait_closed()
                return reply

            async with server:
                self.assertEqual(await status(20), b"")
                self.assertEqual(api.get(url).json()["reported"], 20)
                self.assertEqual(api.post("/api/led", json=dict(uuid="s1", brightness=0)).status_code, 200)
                self.assertEqual((await status(20))[:1], b"S")
                self.assertEqual(api.get(url).json()["stage"], "sent")
                self.assertEqual(await status(0), b"")
                result = api.get(url).json()
                self.assertEqual((result["stage"], result["reported"]), ("confirmed", 0))

        with patch.object(self.collector, "DEVICES", [dev]):
            asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
