"""Local status files shared by the runner and indicator."""

import json
import os
from pathlib import Path
from typing import Any

from cloud_sync_config import Provider

STATE_SCHEMA_VERSION = 1


def state_directory() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    if base:
        return Path(base) / "cloud-sync-indicator"
    return Path.home() / ".local/state/cloud-sync-indicator"


def runtime_directory() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base:
        return Path(base) / "cloud-sync-indicator"
    return Path(f"/run/user/{os.getuid()}/cloud-sync-indicator")


def provider_state_path(provider: Provider, directory: Path | None = None) -> Path:
    return (directory or state_directory()) / f"{provider.key}.json"


def read_provider_state(
    provider: Provider, directory: Path | None = None
) -> dict[str, Any] | None:
    path = provider_state_path(provider, directory)
    try:
        with path.open("r", encoding="utf-8") as stream:
            state = json.load(stream)
    except (FileNotFoundError, json.JSONDecodeError, OSError, TypeError):
        return None

    if not isinstance(state, dict):
        return None
    if state.get("provider") != provider.key:
        return None
    return state
