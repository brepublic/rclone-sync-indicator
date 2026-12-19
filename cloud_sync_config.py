#!/usr/bin/env python3
"""Configuration loader for the cloud sync indicator."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path


APP_NAME = "Cloud Sync"


@dataclass(frozen=True)
class Provider:
    key: str
    display_name: str
    local_directory: Path
    remote: str
    automatic_unit: str
    manual_unit: str
    timer_unit: str
    log_file: Path
    rclone_options: tuple[str, ...]

    def rclone_command(self, rclone_binary: str = "/usr/bin/rclone") -> list[str]:
        return [
            rclone_binary,
            "bisync",
            str(self.local_directory),
            self.remote,
            *self.rclone_options,
            "--log-level",
            "INFO",
            "--log-file",
            str(self.log_file),
        ]


def load_providers(path: Path = Path(__file__).with_name("config.toml")) -> dict[str, Provider]:
    with path.open("rb") as stream:
        config = tomllib.load(stream)

    providers = {}
    for key, name in (("icloud", "iCloud"), ("onedrive", "OneDrive")):
        section = config.get(key)
        if not isinstance(section, dict):
            raise ValueError(f"Missing [{key}] in {path}")
        local = section.get("local_directory")
        remote = section.get("remote")
        options = section.get("rclone_options")
        if not isinstance(local, str) or not Path(local).expanduser().is_absolute():
            raise ValueError(f"{key}.local_directory must be absolute or start with ~/")
        if not isinstance(remote, str) or not re.match(r"^[^/:\s-][^/:]*:", remote):
            raise ValueError(f"{key}.remote must specify an rclone remote such as name:")
        if not isinstance(options, list) or not all(isinstance(arg, str) for arg in options):
            raise ValueError(f"{key}.rclone_options must be an array of strings")

        unit = f"rclone-{key}-bisync"
        providers[key] = Provider(
            key=key,
            display_name=name,
            local_directory=Path(local).expanduser(),
            remote=remote,
            automatic_unit=f"{unit}.service",
            manual_unit=f"{unit}-manual.service",
            timer_unit=f"{unit}.timer",
            log_file=Path.home() / ".local/state/rclone" / f"{key}-bisync.log",
            rclone_options=tuple(
                "--filters-file=" + str(Path(arg.split("=", 1)[1]).expanduser())
                if arg.startswith("--filters-file=") else arg for arg in options
            ),
        )
    return providers
