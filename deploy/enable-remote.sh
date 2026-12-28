#!/usr/bin/env bash
# Enable the HTTPS backend for an existing installation. Configure HTTPS separately on the reverse proxy.
set -euo pipefail
umask 077
src=$(cd "$(dirname "$0")/.." && pwd)
dest=$(realpath "${ECO_DIR:-$HOME/ecolife}")
if [[ $EUID == 0 || $dest != "$HOME/"* || ! $dest =~ ^/[A-Za-z0-9._/-]+$ || ! -f $dest/eco.db || ! -d $dest/venv ]]; then
  echo "Run as the regular user who installed the server. Check ECO_DIR." >&2
  exit 1
fi
cd "$dest"
if [[ ! -e .eco-remote.sha256 && ! -t 1 ]]; then
  echo "Run interactively to receive your generated password." >&2
  exit 1
fi
sudo loginctl enable-linger "$(id -un)"
install -m 600 "$src/server/lighting.py" lighting.py
install -m 600 "$src/server/remote.py" remote.py
mkdir -p "$HOME/.config/systemd/user"
sed "s|@DIR@|$dest|g" "$src/deploy/eco-remote.service.in" > "$HOME/.config/systemd/user/eco-remote.service"
if [[ ! -e .eco-remote.sha256 ]]; then
  echo "Save this password now. Username: air"
  venv/bin/python remote.py generate
fi
systemctl --user daemon-reload
systemctl --user enable eco-remote
systemctl --user restart eco-remote
code=$(curl -sS --noproxy '*' --retry 8 --retry-connrefused --retry-delay 1 -o /dev/null -w '%{http_code}' http://127.0.0.1:8081/api/latest)
[[ $code == 401 ]] || { echo "Expected HTTP 401, received $code. Do not publish." >&2; exit 1; }
systemctl --user is-active --quiet eco-remote
echo "API ready on 127.0.0.1:8081. No public route has been added."
