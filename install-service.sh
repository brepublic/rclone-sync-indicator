#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
user_config_root="${XDG_CONFIG_HOME:-${HOME}/.config}"
unit_dir="${user_config_root}/systemd/user"

cd "$project_dir"
staging="$(mktemp -d)"
trap 'rm -rf -- "$staging"' EXIT

# Validate configuration and render all units before touching running services.
/usr/bin/python3 - "$staging" <<'PYTHON'
import sys
from pathlib import Path
from cloud_sync_config import load_providers

providers = load_providers()
project = str(Path.cwd()).replace("%", "%%").replace("$", "$$")
for source in Path("units").iterdir():
    text = source.read_text().replace("@PROJECT@", project)
    for provider in providers.values():
        if source.name in (provider.automatic_unit, provider.manual_unit):
            text = text.replace("@LOCAL@", str(provider.local_directory).replace("%", "%%"))
    Path(sys.argv[1], source.name).write_text(text)
PYTHON

mkdir -p "$HOME/.config/rclone" "$HOME/.local/state/rclone"
filter="$HOME/.config/rclone/onedrive-bisync.filter"
if [[ ! -e "$filter" ]]; then
    install -m 0644 filters/onedrive-bisync.filter "$filter"
fi

echo "Stopping the automatic timers while their service definitions are updated..."
systemctl --user stop rclone-icloud-bisync.timer rclone-onedrive-bisync.timer

for service in rclone-icloud-bisync.service rclone-onedrive-bisync.service; do
    while systemctl --user is-active --quiet "${service}"; do
        echo "Waiting for ${service} to finish safely..."
        sleep 2
    done
done

echo "Disabling the obsolete iCloud mount service..."
if systemctl --user disable --now rclone-icloud.service; then
    systemctl --user reset-failed rclone-icloud.service || true
fi

install -d -m 0755 "${unit_dir}"
for unit in "$staging"/*; do
    install -m 0644 "${unit}" "${unit_dir}/$(basename -- "${unit}")"
done

chmod 0755 \
    "${project_dir}/cloud_sync_indicator.py" \
    "${project_dir}/cloud_sync_runner.py" \
    "${project_dir}/install-service.sh"

systemctl --user daemon-reload
systemctl --user enable rclone-icloud-bisync.timer rclone-onedrive-bisync.timer
systemctl --user restart rclone-icloud-bisync.timer rclone-onedrive-bisync.timer
systemctl --user enable cloud-sync-indicator.service
systemctl --user restart cloud-sync-indicator.service

echo "Cloud Sync indicator and timers are installed and running."
