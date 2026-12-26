# Your Air at Home · EcoLife ECL01 server

[Polski](README.md) · [Setup guide](https://pawelfaron.github.io/your-air-at-home/en/help.html#setup) · [iPhone app](https://pawelfaron.github.io/your-air-at-home/en/) · [Privacy](https://pawelfaron.github.io/your-air-at-home/en/privacy.html)

Collect readings from EcoLife AirSensor devices on your own computer. The server stores history in SQLite and serves a local dashboard with a bundled copy of Chart.js. Use it without an iPhone or a manufacturer account. The iOS app and setup guides support English and Polish. The web dashboard uses Polish labels.

## Install on Ubuntu 24.04

Use a regular account with sudo access. Reserve a local IPv4 address for the computer in your router. Leave ~/ecolife free for the initial installation. The script installs Python dependencies in a virtual environment and sets up systemd services. Internet access is required during installation.

```bash
sudo apt update
sudo apt install -y git python3-venv curl openssh-server
cd ~
git clone https://github.com/PawelFaron/your-air-at-home.git
cd your-air-at-home
ECO_DIR="$HOME/ecolife" bash deploy/install.sh
systemctl is-active eco-server eco-dashboard
curl -f http://localhost:8080/api/latest
hostname -I
```

An empty list means the server is ready. Open http://IP:8080 using your server’s LAN address instead of IP. On iPhone tap “Connect to server” and enter the same address.

**Restrict access to a trusted network.** The HTTP dashboard listens on all interfaces without authentication. Anyone with access can read measurements, rename sensors and control the LEDs. Never expose these ports to the internet. For remote access use a VPN or [the authenticated HTTPS API with Tailscale Funnel](https://pawelfaron.github.io/your-air-at-home/en/help.html#remote). The API listens only on 127.0.0.1:8081. Once connected, you can disable the dashboard.

| Service | Port | Access |
| --- | --- | --- |
| eco-server | TCP and UDP 58300 | Sensors |
| eco-dashboard | TCP 8080 | Phone and browser |
| SSH | TCP 22 | Administrator |
| eco-homekit (optional) | TCP 51826 and mDNS | Apple Home |

## Pairing from a Mac

Follow the [complete pairing instructions](https://pawelfaron.github.io/your-air-at-home/en/help.html#setup). Use a dedicated 2.4 GHz network with access to the server. The Mac temporarily switches to the sensor network without internet. ECL01 devices use legacy setup parameters. Pair in a trusted environment and use a unique Wi-Fi password.

Before pairing each device, download the current ~/ecolife/devices.json from the server into your local project directory. Copy provision/config.example.json to provision/config.json and enter Wi-Fi settings and a private server IPv4 address without a protocol or port. Install dependencies from provision/requirements.txt in a virtual environment and run the pairing command.

```bash
.venv/bin/python provision/auto_provision.py --name "Living room"
```

Hold the top of the ECL01 until the light turns white. After DONE, transfer the updated registry and restart eco-server as shown in the guide. Pairing the same UUID again replaces its entry. Keep config.json, devices.json, the database, bridge state and backups private. Remove unneeded local copies.

## Apple Home

After the first reading, start the optional bridge and retrieve its code on the server. In the Home app add an accessory and enter the code manually.

```bash
sudo systemctl enable --now eco-homekit
cat ~/ecolife/homekit.pin
```

Run `sudo systemctl restart eco-homekit` after adding or renaming sensors. Protect homekit.pin and homekit.state.

## Updating and troubleshooting

Back up the working directory privately with the services stopped or use SQLite’s backup mechanism. In the source directory run `git pull --ff-only` and rerun the installer with the same ECO_DIR. The database and registry are preserved. Monitor free disk space as history has no automatic expiry.

```bash
curl -f http://localhost:8080/api/health
journalctl -u eco-server -u eco-dashboard -n 40
```

## Testing

From the source directory run `~/ecolife/venv/bin/python -m pip install httpx && ~/ecolife/venv/bin/python -m unittest discover -s tests -v` after installation. Tests use a temporary database and registry without hardware.

## Project

This independent integration is unaffiliated with the manufacturer. Readings are for information only. This repository includes the server, macOS setup tool and GitHub Pages site in docs. See [asset credits and licences](README.md#projekt). Contact [ecolifesupport@pisz.to](mailto:ecolifesupport@pisz.to).

## ECL01 light controls

The server supports LED controls for the upcoming app version 1.1. Update the entire server including the eco-server service. You can keep your existing pairings. In a test with an iPhone, an ECL01 reported 0%, 10% and 20% brightness in sequence. We tested the schedule in simulation only.

- `GET /api/led?uuid=…` returns the sensor reading in `reported`, its age in seconds in `age` and command status in `stage`.
- `POST /api/led` accepts JSON with `uuid` and `brightness` from 0 to 100 in steps of 10. Zero turns off the LEDs. Optional `start` and `end` are whole hours within a single day. Use 0–24 for all day. Omit both to keep existing hours.
- Commands are delivered on the next TCP check-in and expire after three minutes. The `confirmed` state refers to brightness only. Sensors do not report their schedule.

Command reference from [EcoLife Local](https://github.com/szupi-ipuzs/ecolife_ha_local).

## Measurement history

The server retains readings indefinitely. Back up the database and monitor free space. In the upcoming app version 1.1 you can choose 1 day, 7 days, 30 days or a custom date range. Update the entire server using the instructions above.

- `GET /api/range?uuid=…` returns the first and last available Unix timestamps in seconds as `first` and `last`. It excludes spurious dates in 1970 before the sensor clock was set.
- `GET /api/series?uuid=…&metric=temp&start=…&end=…` returns timestamp and value pairs. Use Unix seconds, inclusive start and exclusive end. Each request spans up to 32 days. The app joins consecutive requests without dropping readings. Supported metrics are `temp`, `humidity`, `pm25`, `pm10`, `voc` and `pressure`.

## Lossless history compression

After a full server upgrade, the installer enables `eco-archive.timer`. Every six hours the server compresses measurements and status reports older than 24 hours. The latest reading for each sensor remains directly available even when that device goes offline. All history stays in `eco.db` without an expiry date.

The server stores one block per sensor, record type and UTC week using Zstandard level 22. It decompresses each new block and compares every field before replacing the original rows in one transaction. Charts read only the weeks they need. Large HTTP responses use gzip when supported by the client.

Use SQLite's backup mechanism before the first run. Copying only the main database file during WAL writes can miss recent changes. If more than half of the pages are free after packing, the server runs VACUUM to reclaim space. This may need temporary disk space and briefly delay writes.

Check the timer, start a manual run and verify the archive on a standard system installation.

```bash
systemctl list-timers eco-archive.timer
sudo systemctl start eco-archive.service
cd ~/ecolife
venv/bin/python eco_archive.py verify
```

Direct SQL queries on the `measurements` table omit compressed rows. For a full SQL export, restore the original tables in a separate snapshot. Allow enough disk space for uncompressed data.

```bash
cd ~/ecolife
umask 077
export_dir=$(mktemp -d "$HOME/ecolife-export.XXXXXXXX")
venv/bin/python -c 'import sqlite3, sys; sqlite3.connect("file:eco.db?mode=ro", uri=True).backup(sqlite3.connect(sys.argv[1]))' "$export_dir/eco.db"
venv/bin/python eco_archive.py unpack --db "$export_dir/eco.db"
```

Keep backups outside the public repository. Older servers cannot read compressed blocks.
