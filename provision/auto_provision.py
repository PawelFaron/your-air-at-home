#!/usr/bin/env python3
"""Pair one ECL01 with the configured LAN server from a Mac."""
import argparse
import ipaddress
import datetime as dt
import json
import pathlib
import subprocess
import sys
import time

# Reuse the verified crypto + socket helpers from provision.py
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from provision import (  # noqa: E402
    AP_IP,
    AP_PORT,
    AP_SSID,
    DEVICE_NAME_TAG,
    PING_PORT,
    REGISTRY,
    read_registry,
    aes_decrypt_reply,
    gen_key_b64,
    gen_token,
    load_config,
    save_registry,
    send_config,
    tcp_ping,
    wifi_iface,
)

IFACE = wifi_iface()


def ts() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def log(msg):
    print(msg, flush=True)


def sensor_reachable(timeout: float = 2.0) -> bool:
    return tcp_ping(AP_IP, PING_PORT, timeout) or tcp_ping(AP_IP, AP_PORT, timeout)


def raw_join(ssid):
    # Use the Mac's saved network when leaving setup mode.
    subprocess.run(["networksetup", "-setairportnetwork", IFACE, ssid], capture_output=True)


def poll_join_sensor(wait_min: float) -> bool:
    """Repeatedly attempt to join the sensor AP until reachable or timeout.

    Joining an absent SSID is harmless (returns 'Could not find network' and
    keeps us online), so we can safely poll until the user puts the sensor in
    pairing mode. Success is detected purely by reachability of 192.168.4.1.
    """
    deadline = time.time() + wait_min * 60
    attempt = 0
    while time.time() < deadline:
        attempt += 1
        raw_join(AP_SSID)
        # give association time; if AP absent this stays online and falls through
        check_deadline = time.time() + 12
        while time.time() < check_deadline:
            if sensor_reachable():
                log(f"sensor reachable after {attempt} attempt(s)")
                return True
            time.sleep(2)
        if attempt % 6 == 0:
            log(f"still waiting for pairing mode ... ({attempt} attempts)")
        time.sleep(3)
    return False


def main() -> int:
    cfg = load_config()
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="EcoSensor")
    ap.set_defaults(home_ssid=cfg.get("home_ssid"), home_pass=cfg.get("home_pass"),
                    report_host=cfg.get("report_host"), report_port=cfg.get("report_port", 58300))
    ap.add_argument("--wait-min", type=float, default=12.0, help="max minutes to wait for AP")
    args = ap.parse_args()
    read_registry()
    if not args.name.strip() or args.report_port != 58300:
        ap.error("Use a nonempty name and report_port 58300.")
    if not (args.home_ssid and args.home_pass and args.report_host):
        log("FATAL: missing home_ssid/home_pass/report_host (set provision/config.json)")
        return 2

    try:
        host = ipaddress.IPv4Address(args.report_host)
    except ValueError:
        ap.error("Enter the local IPv4 address of your server without http:// or port.")
    if not any(host in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        ap.error("Use a private LAN address.")
    token = gen_token(8)
    key_b64 = gen_key_b64()
    log("=== AUTO PROVISION START ===")
    log(f"name={args.name} report={args.report_host}:{args.report_port}")
    config = {
        "name": DEVICE_NAME_TAG,
        "SSID": args.home_ssid,
        "password": args.home_pass,
        "reportHost": args.report_host,
        "reportPort": args.report_port,
        "controlHost": args.report_host,
        "controlPort": args.report_port,
        "key": key_b64,
        "token": token,
    }

    log(f"polling to join sensor AP '{AP_SSID}' (up to {args.wait_min} min). "
        f"Put the sensor in pairing mode now.")
    reply = b""
    try:
        if not poll_join_sensor(args.wait_min):
            log("sensor AP never became reachable. Aborting.")
            return 3
        log(f"sensor reachable at {AP_IP}. Sending config to {AP_IP}:{AP_PORT} ...")
        reply = send_config(config)
        log(f"config sent. reply {len(reply)} bytes")
    except OSError:
        log("Could not send configuration. Check pairing mode and retry.")
        return 1
    finally:
        log("Returning to your saved Wi-Fi. Reconnect manually if necessary.")
        raw_join(args.home_ssid)

    uuid = ""
    decoded = ""
    if reply:
        decoded = aes_decrypt_reply(reply, key_b64)
        try:
            obj = json.loads(decoded)
            uuid = obj.get("UUID") or obj.get("uuid", "")
        except Exception:  # noqa: BLE001
            pass

    if not isinstance(uuid, str) or not uuid.strip():
        log("Missing sensor UUID. Registry unchanged. Pair again.")
        return 1
    entry = {
        "name": args.name,
        "token": token,
        "key": key_b64,
        "uuid": uuid,
        "report_host": args.report_host,
        "report_port": args.report_port,
        "provisioned_at": ts(),
    }
    save_registry(entry)
    log(f"saved to {REGISTRY}")
    log("DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
