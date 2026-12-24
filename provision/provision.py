"""Local pairing helpers for EcoLife AirSensor ECL01 on macOS."""
import base64
import json
import os
import pathlib
import secrets
import socket
import string
import subprocess
import tempfile

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

# Fixed ECL01 setup protocol parameters. Pair only on a trusted network.
PROV_KEY = base64.b64decode("Os8/3QWoxitwRGt6HaKDWA==")  # 16 bytes -> AES-128
PROV_IV = base64.b64decode("QEhlaSRlbmJlcmdfUnUoJg==")  # 16 bytes

AP_SSID = "ecolife-add-device"
AP_IP = "192.168.4.1"
AP_PORT = 6799
PING_PORT = 6899
DEVICE_NAME_TAG = "EcoStation"  # app sends this as "name" in the config blob

REGISTRY = pathlib.Path(__file__).resolve().parent.parent / "devices.json"
CONFIG_FILE = pathlib.Path(__file__).resolve().parent / "config.json"


def load_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text())
        except Exception as e:  # noqa: BLE001
            print(f"[!] Could not parse {CONFIG_FILE}: {e}")
    return {}


def gen_token(n: int = 8) -> str:
    # app: digits + uppercase + lowercase
    alphabet = string.digits + string.ascii_uppercase + string.ascii_lowercase
    return "".join(secrets.choice(alphabet) for _ in range(n))


def gen_key_b64() -> str:
    return base64.b64encode(os.urandom(16)).decode()


def aes_encrypt_config(payload: dict) -> bytes:
    """Encrypt JSON exactly like the app: AES-128-CBC/PKCS7, base64 of ciphertext."""
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ct = AES.new(PROV_KEY, AES.MODE_CBC, PROV_IV).encrypt(pad(raw, 16))
    return base64.b64encode(ct)  # bytes (ASCII)


def aes_decrypt_reply(reply: bytes, key_b64: str) -> str:
    """Decode device reply: base64 -> AES-128-CBC NoPadding with per-device key."""
    try:
        ct = base64.b64decode(reply)
        pt = AES.new(base64.b64decode(key_b64), AES.MODE_CBC, PROV_IV).decrypt(ct)
        # plaintext is JSON, possibly padded with garbage; cut at last '}'
        text = pt.decode("latin-1")
        end = text.rfind("}")
        return text[: end + 1] if end > 0 else text
    except Exception as e:  # noqa: BLE001
        return f"<decode failed: {e!r}> raw={reply[:64]!r}"


# ---------- macOS WiFi helpers ----------

def wifi_iface() -> str:
    out = subprocess.run(
        ["networksetup", "-listallhardwareports"], capture_output=True, text=True
    ).stdout
    lines = out.splitlines()
    for i, ln in enumerate(lines):
        if "Wi-Fi" in ln or "AirPort" in ln:
            for j in range(i, min(i + 3, len(lines))):
                if lines[j].startswith("Device:"):
                    return lines[j].split(":", 1)[1].strip()
    return "en0"


def tcp_ping(ip: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def send_config(payload: dict, read_reply_secs: float = 8.0) -> bytes:
    blob = aes_encrypt_config(payload)
    with socket.create_connection((AP_IP, AP_PORT), timeout=10) as s:
        s.sendall(blob)
        s.settimeout(read_reply_secs)
        chunks = []
        try:
            while True:
                d = s.recv(4096)
                if not d:
                    break
                chunks.append(d)
        except socket.timeout:
            pass
        return b"".join(chunks)



def read_registry():
    if not REGISTRY.exists():
        raise SystemExit("Download devices.json from your server first.")
    data = json.loads(REGISTRY.read_text())
    if not isinstance(data, list) or not all(isinstance(d, dict) and d.get("uuid") for d in data):
        raise SystemExit("Invalid devices.json. Check the registry on your server.")
    return data


def save_registry(entry):
    data = [d for d in read_registry() if d["uuid"] != entry["uuid"]]
    data.append(entry)
    with tempfile.NamedTemporaryFile("w", dir=REGISTRY.parent, delete=False) as f:
        json.dump(data, f, indent=2)
    os.replace(f.name, REGISTRY)
