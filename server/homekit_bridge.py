#!/usr/bin/env python3
"""Expose EcoLife sensors to Apple Home (HomeKit) via HAP-python.

Publishes one HomeKit accessory per device behind a single bridge "EcoLife".
Each accessory has Temperature, Humidity and Air Quality services (with
PM2.5 / PM10 / VOC densities). Values are refreshed from the same SQLite the
dashboard uses, so renames and readings stay in sync.

The setup code is available to the server owner in homekit.pin.
Pressure has no native HomeKit characteristic, so it
is not exposed here (it remains on the web dashboard).
"""
import logging
import os
import secrets
import signal
import sqlite3
from contextlib import closing

from pyhap.accessory import Accessory, Bridge
from pyhap.accessory_driver import AccessoryDriver
from pyhap.const import CATEGORY_SENSOR

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s")
log = logging.getLogger("eco-homekit")

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("ECO_DB", os.path.join(HERE, "eco.db"))
PERSIST = os.environ.get("ECO_HK_PERSIST", os.path.join(HERE, "homekit.state"))
PINFILE = os.environ.get("ECO_HK_PINFILE", os.path.join(HERE, "homekit.pin"))
PORT = int(os.environ.get("ECO_HK_PORT", "51826"))

# Apple rejects trivial setup codes; HAP-python does not persist the pincode, so
# we generate a valid one once and reuse it across restarts.
_INVALID_PINS = {d * 8 for d in "0123456789"} | {"12345678", "87654321"}


def _gen_pin():
    while True:
        d = "".join(secrets.choice("0123456789") for _ in range(8))
        if d not in _INVALID_PINS:
            return f"{d[:3]}-{d[3:5]}-{d[5:]}"


def get_pincode():
    p = os.environ.get("ECO_HK_PINCODE")
    if p:
        return p
    if os.path.exists(PINFILE):
        with open(PINFILE) as f:
            saved = f.read().strip()
        if saved:
            return saved
    p = _gen_pin()
    with open(PINFILE, "w") as f:
        f.write(p)
    return p


def ro():
    c = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def name_overrides():
    try:
        with closing(ro()) as c:
            return {r["uuid"]: r["name"] for r in c.execute("SELECT uuid,name FROM device_names")}
    except sqlite3.OperationalError:
        return {}


def list_devices():
    ov = name_overrides()
    with closing(ro()) as c:
        # A row without a uuid cannot become an accessory: the accessory id is
        # derived from it, and HomeKit needs that id to stay the same across
        # restarts.
        uuids = [
            r["uuid"]
            for r in c.execute(
                "SELECT DISTINCT uuid FROM measurements WHERE uuid IS NOT NULL"
            )
        ]
        skipped = c.execute(
            "SELECT count(*) FROM measurements WHERE uuid IS NULL"
        ).fetchone()[0]
        if skipped:
            log.warning("ignoring %d measurement(s) with no device id", skipped)
        out = []
        for u in uuids:
            row = c.execute(
                "SELECT name FROM measurements WHERE uuid=? ORDER BY device_time DESC LIMIT 1", (u,)
            ).fetchone()
            out.append((u, ov.get(u) or (row["name"] if row else u)))
    return out


def latest(uuid):
    with closing(ro()) as c:
        r = c.execute(
            "SELECT pm25,pm10,voc,temp,humidity FROM measurements WHERE uuid=? "
            "ORDER BY device_time DESC LIMIT 1", (uuid,)
        ).fetchone()
    return dict(r) if r else None


def air_quality(pm25):
    # HomeKit AirQuality: 0 Unknown, 1 Excellent, 2 Good, 3 Fair, 4 Inferior, 5 Poor
    if pm25 is None:
        return 0
    if pm25 <= 13:
        return 1
    if pm25 <= 35:
        return 2
    if pm25 <= 55:
        return 3
    if pm25 <= 75:
        return 4
    return 5


def stable_aid(uuid):
    return int(uuid[:8], 16) % 2_000_000_000 + 2


class EcoSensor(Accessory):
    category = CATEGORY_SENSOR

    def __init__(self, driver, name, uuid):
        super().__init__(driver, name, aid=stable_aid(uuid))
        self.dev_uuid = uuid
        self.set_info_service(
            firmware_revision="1.0", manufacturer="EcoLife", model="ECL01",
            serial_number=uuid,
        )
        serv_t = self.add_preload_service("TemperatureSensor")
        self.c_temp = serv_t.configure_char("CurrentTemperature")
        serv_h = self.add_preload_service("HumiditySensor")
        self.c_hum = serv_h.configure_char("CurrentRelativeHumidity")
        serv_aq = self.add_preload_service(
            "AirQualitySensor", chars=["PM2.5Density", "PM10Density", "VOCDensity"]
        )
        self.c_aq = serv_aq.configure_char("AirQuality")
        self.c_pm25 = serv_aq.configure_char("PM2.5Density")
        self.c_pm10 = serv_aq.configure_char("PM10Density")
        self.c_voc = serv_aq.configure_char("VOCDensity")
        self._refresh()

    def _refresh(self):
        r = latest(self.dev_uuid)
        if not r:
            return
        if r["temp"] is not None:
            self.c_temp.set_value(round(r["temp"], 1))
        if r["humidity"] is not None:
            self.c_hum.set_value(round(max(0, min(100, r["humidity"])), 1))
        if r["pm25"] is not None:
            self.c_pm25.set_value(round(max(0, min(1000, r["pm25"])), 1))
            self.c_aq.set_value(air_quality(r["pm25"]))
        if r["pm10"] is not None:
            self.c_pm10.set_value(round(max(0, min(1000, r["pm10"])), 1))
        if r["voc"] is not None:
            self.c_voc.set_value(round(max(0, min(1000, r["voc"])), 1))

    @Accessory.run_at_interval(60)
    async def run(self):
        self._refresh()


def build_bridge(driver):
    bridge = Bridge(driver, "EcoLife")
    devices = list_devices()
    for uuid, name in devices:
        bridge.add_accessory(EcoSensor(driver, name, uuid))
    log.info("HomeKit bridge with %d sensor(s): %s", len(devices), [n for _, n in devices])
    return bridge


def main():
    driver = AccessoryDriver(port=PORT, persist_file=PERSIST, pincode=get_pincode().encode())
    bridge = build_bridge(driver)
    driver.add_accessory(accessory=bridge)
    signal.signal(signal.SIGTERM, driver.signal_handler)
    driver.start()


if __name__ == "__main__":
    main()
