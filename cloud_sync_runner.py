#!/usr/bin/env python3
"""Run one rclone bisync operation and record privacy-safe durable state."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from cloud_sync_config import Provider, load_providers
from cloud_sync_state import (
    STATE_SCHEMA_VERSION,
    provider_state_path,
    read_provider_state,
    runtime_directory,
    state_directory,
)


EXIT_BUSY = 75
EXIT_CONFIGURATION = 78


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary_path = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        temporary_path.unlink(missing_ok=True)
        raise


def _base_state(provider: Provider, previous: dict[str, Any] | None) -> dict[str, Any]:
    previous = previous or {}
    return {
        "schema_version": STATE_SCHEMA_VERSION,
        "provider": provider.key,
        "last_success_at": previous.get("last_success_at"),
    }


def run_provider(
    provider: Provider,
    trigger: str,
    *,
    state_dir: Path | None = None,
    runtime_dir: Path | None = None,
    rclone_binary: str = "/usr/bin/rclone",
    is_mount: Callable[[Path], bool] = os.path.ismount,
    run_command: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run,
) -> int:
    state_dir = state_dir or state_directory()
    runtime_dir = runtime_dir or runtime_directory()
    runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    state_path = provider_state_path(provider, state_dir)
    lock_path = runtime_dir / f"{provider.key}.lock"

    with lock_path.open("a+", encoding="utf-8") as lock_stream:
        try:
            fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"{provider.display_name} is already syncing", file=sys.stderr)
            return 0 if trigger == "automatic" else EXIT_BUSY

        previous = read_provider_state(provider, state_dir)
        started_at = utc_now()
        state = _base_state(provider, previous)
        state.update(
            {
                "status": "running",
                "trigger": trigger,
                "started_at": started_at,
                "completed_at": None,
                "exit_code": None,
                "failure_kind": None,
            }
        )
        atomic_write_json(state_path, state)

        if is_mount(provider.local_directory):
            completed_at = utc_now()
            state.update(
                {
                    "status": "failed",
                    "completed_at": completed_at,
                    "exit_code": EXIT_CONFIGURATION,
                    "failure_kind": "local-path-is-mount-point",
                }
            )
            atomic_write_json(state_path, state)
            print(
                f"Refusing {provider.display_name} bisync: local mirror is a mount point",
                file=sys.stderr,
            )
            return EXIT_CONFIGURATION

        command = provider.rclone_command(rclone_binary)
        try:
            result = run_command(command, check=False)
            exit_code = int(result.returncode)
            if exit_code < 0:
                exit_code = 128 + abs(exit_code)
        except KeyboardInterrupt:
            exit_code = 130
        except OSError as error:
            print(f"Could not execute rclone: {error.strerror or error}", file=sys.stderr)
            exit_code = 127

        completed_at = utc_now()
        if exit_code == 0:
            state.update(
                {
                    "status": "success",
                    "last_success_at": completed_at,
                    "failure_kind": None,
                }
            )
        else:
            state.update(
                {
                    "status": "failed",
                    "failure_kind": "rclone-exit-code",
                }
            )
        state.update({"completed_at": completed_at, "exit_code": exit_code})
        atomic_write_json(state_path, state)
        return exit_code


def parse_args(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", choices=("icloud", "onedrive"))
    parser.add_argument("trigger", choices=("automatic", "manual"))
    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> int:
    args = parse_args(arguments)
    try:
        provider = load_providers()[args.provider]
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return EXIT_CONFIGURATION
    return run_provider(provider, args.trigger)


if __name__ == "__main__":
    raise SystemExit(main())
