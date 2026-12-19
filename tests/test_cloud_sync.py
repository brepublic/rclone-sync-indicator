from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from cloud_sync_config import load_providers
from cloud_sync_state import read_provider_state
from cloud_sync_runner import EXIT_CONFIGURATION, run_provider

PROVIDERS = load_providers(PROJECT_DIR / "config.example.toml")


class ProviderConfigurationTests(unittest.TestCase):
    def test_custom_path_and_remote(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            example = (PROJECT_DIR / "config.example.toml").read_text()
            path.write_text(example.replace("~/iCloud", "~/Cloud Files").replace("icloud:", "apple:"))
            provider = load_providers(path)["icloud"]
            self.assertEqual(provider.local_directory, Path.home() / "Cloud Files")
            self.assertEqual(provider.remote, "apple:")
            path.write_text(example.replace("~/iCloud", "relative"))
            with self.assertRaisesRegex(ValueError, "local_directory"):
                load_providers(path)

    def test_icloud_command_preserves_existing_options(self) -> None:
        command = PROVIDERS["icloud"].rclone_command("rclone-test")
        self.assertEqual(command[:4], ["rclone-test", "bisync", str(Path.home() / "iCloud"), "icloud:"])
        self.assertIn("--create-empty-src-dirs", command)
        self.assertIn("--resilient", command)
        self.assertIn("--recover", command)
        self.assertIn("--max-lock", command)

    def test_onedrive_command_preserves_safety_options(self) -> None:
        command = PROVIDERS["onedrive"].rclone_command("rclone-test")
        self.assertIn("--check-access", command)
        self.assertIn("--max-delete", command)
        self.assertIn("25", command)
        self.assertIn("--disable", command)
        self.assertIn("ListR", command)
        self.assertIn(f"--filters-file={Path.home()}/.config/rclone/onedrive-bisync.filter", command)


class RunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state_dir = self.root / "state"
        self.runtime_dir = self.root / "runtime"
        self.provider = PROVIDERS["icloud"]

    def run_with_exit(self, exit_code: int) -> int:
        return run_provider(
            self.provider,
            "manual",
            state_dir=self.state_dir,
            runtime_dir=self.runtime_dir,
            is_mount=lambda _path: False,
            run_command=lambda _command, check: SimpleNamespace(returncode=exit_code),
        )

    def test_success_records_last_success(self) -> None:
        self.assertEqual(self.run_with_exit(0), 0)
        state = read_provider_state(self.provider, self.state_dir)
        self.assertIsNotNone(state)
        self.assertEqual(state["status"], "success")
        self.assertEqual(state["trigger"], "manual")
        self.assertEqual(state["exit_code"], 0)
        self.assertEqual(state["last_success_at"], state["completed_at"])

    def test_failure_preserves_previous_success(self) -> None:
        self.assertEqual(self.run_with_exit(0), 0)
        success_state = read_provider_state(self.provider, self.state_dir)
        self.assertEqual(self.run_with_exit(7), 7)
        failed_state = read_provider_state(self.provider, self.state_dir)
        self.assertEqual(failed_state["status"], "failed")
        self.assertEqual(failed_state["exit_code"], 7)
        self.assertEqual(
            failed_state["last_success_at"], success_state["last_success_at"]
        )

    def test_mount_point_is_rejected_without_running_rclone(self) -> None:
        calls = []
        result = run_provider(
            self.provider,
            "manual",
            state_dir=self.state_dir,
            runtime_dir=self.runtime_dir,
            is_mount=lambda _path: True,
            run_command=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
        self.assertEqual(result, EXIT_CONFIGURATION)
        self.assertEqual(calls, [])
        state = read_provider_state(self.provider, self.state_dir)
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["failure_kind"], "local-path-is-mount-point")

    def test_state_file_contains_no_command_or_log_contents(self) -> None:
        self.run_with_exit(0)
        state_path = self.state_dir / "icloud.json"
        document = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertNotIn("command", document)
        self.assertNotIn("output", document)
        self.assertNotIn("local_directory", document)


if __name__ == "__main__":
    unittest.main()
