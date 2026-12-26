#!/usr/bin/env bash
set -euo pipefail
umask 077
src=$(cd "$(dirname "$0")/.." && pwd)
dest=$(realpath -m "${ECO_DIR:-$HOME/ecolife}")
owner=$(id -un)
if [[ $EUID == 0 || $dest != "$HOME/"* || $dest == "$src" || $dest == "$src/"* || ! $dest =~ ^/[A-Za-z0-9._/-]+$ || ! $owner =~ ^[A-Za-z0-9._-]+$ ]]; then
  echo "Use a regular account and a separate directory under HOME without spaces." >&2
  exit 1
fi
if [[ -d $dest && ! -f $dest/.your-air-server && -n $(ls -A "$dest") ]]; then
  echo "Choose an empty directory for the first installation." >&2
  exit 1
fi
sudo -v
install -d -m 700 "$dest" "$dest/web"
touch "$dest/.your-air-server"
python3 -m venv "$dest/venv"
"$dest/venv/bin/python" -m pip install -r "$src/server/requirements.txt"
install -m 600 "$src"/server/*.py "$dest/"
install -m 600 "$src"/server/web/* "$dest/web/"
if [[ ! -e $dest/devices.json ]]; then printf '[]\n' >"$dest/devices.json"; fi
chmod 600 "$dest/devices.json"
cd "$dest"
venv/bin/python -c "import eco_server; eco_server.init_db()"
for unit in "$src"/deploy/*.service; do
  sed -e "s|@DIR@|$dest|g" -e "s|@USER@|$owner|g" "$unit" | sudo tee "/etc/systemd/system/$(basename "$unit")" >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable eco-server
sudo systemctl restart eco-server
if [[ -f .eco-remote.sha256 ]]; then
  # Keep a disabled HTTP dashboard disabled on upgrades.
  systemctl --user restart eco-remote
  if systemctl is-active --quiet eco-dashboard; then sudo systemctl restart eco-dashboard; fi
else
  sudo systemctl enable eco-dashboard
  sudo systemctl restart eco-dashboard
fi
if systemctl is-active --quiet eco-homekit; then sudo systemctl restart eco-homekit; fi
if [[ -f .eco-remote.sha256 ]]; then
  code=$(curl -sS --noproxy '*' --retry 8 --retry-connrefused --retry-delay 1 -o /dev/null -w '%{http_code}' http://127.0.0.1:8081/api/latest)
  [[ $code == 401 ]]
else
  curl -fsS --retry 8 --retry-connrefused --retry-delay 1 http://localhost:8080/api/health
  echo
fi

# Start maintenance only after upgrading both the writer and the readers.
sed -e "s|@DIR@|$dest|g" -e "s|@USER@|$owner|g" "$src/deploy/eco-archive.service.in" | sudo tee /etc/systemd/system/eco-archive.service >/dev/null
sudo install -m 644 "$src/deploy/eco-archive.timer" /etc/systemd/system/eco-archive.timer
sudo systemctl daemon-reload
sudo systemctl enable --now eco-archive.timer
