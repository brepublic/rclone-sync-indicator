#!/usr/bin/env python3
"""GNOME AppIndicator for the automated iCloud and OneDrive bisync jobs."""

from __future__ import annotations

import logging
import os
import signal
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import AyatanaAppIndicator3 as AppIndicator
from gi.repository import Gio, GLib, GLibUnix, Gtk

from cloud_sync_config import APP_NAME, Provider, load_providers
from cloud_sync_state import read_provider_state


LOGGER = logging.getLogger("cloud-sync-indicator")
REFRESH_SECONDS = 2
RUNNING_STATES = {"active", "activating", "reloading"}


def _unpack(value: GLib.Variant | None, default: Any = None) -> Any:
    if value is None:
        return default
    try:
        return value.unpack()
    except (AttributeError, TypeError, ValueError):
        return default


def format_timestamp(value: str | int | None) -> str:
    if not value:
        return "Never"
    try:
        if isinstance(value, int):
            moment = datetime.fromtimestamp(value / 1_000_000).astimezone()
        else:
            moment = datetime.fromisoformat(value).astimezone()
    except (OSError, OverflowError, TypeError, ValueError):
        return "Unknown"

    now = datetime.now().astimezone()
    if moment.date() == now.date():
        return f"Today, {moment:%H:%M}"
    if (now.date() - moment.date()).days == 1:
        return f"Yesterday, {moment:%H:%M}"
    return moment.strftime("%d %b %Y, %H:%M")


class SystemdClient:
    """Small read/write client for the current user's systemd manager."""

    BUS_NAME = "org.freedesktop.systemd1"
    ROOT_PATH = "/org/freedesktop/systemd1"
    MANAGER_INTERFACE = "org.freedesktop.systemd1.Manager"
    UNIT_INTERFACE = "org.freedesktop.systemd1.Unit"
    SERVICE_INTERFACE = "org.freedesktop.systemd1.Service"

    def __init__(self) -> None:
        self.connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.manager = Gio.DBusProxy.new_sync(
            self.connection,
            Gio.DBusProxyFlags.NONE,
            None,
            self.BUS_NAME,
            self.ROOT_PATH,
            self.MANAGER_INTERFACE,
            None,
        )
        self._proxies: dict[tuple[str, str], Gio.DBusProxy] = {}

    def _proxy(self, unit_name: str, interface: str) -> Gio.DBusProxy | None:
        key = (unit_name, interface)
        if key in self._proxies:
            return self._proxies[key]
        try:
            response = self.manager.call_sync(
                "LoadUnit",
                GLib.Variant("(s)", (unit_name,)),
                Gio.DBusCallFlags.NONE,
                2_000,
                None,
            )
            object_path = response.unpack()[0]
            proxy = Gio.DBusProxy.new_sync(
                self.connection,
                Gio.DBusProxyFlags.NONE,
                None,
                self.BUS_NAME,
                object_path,
                interface,
                None,
            )
        except GLib.Error as error:
            LOGGER.warning("Could not load %s: %s", unit_name, error.message)
            return None
        self._proxies[key] = proxy
        return proxy

    def property(
        self, unit_name: str, interface: str, property_name: str, default: Any = None
    ) -> Any:
        proxy = self._proxy(unit_name, interface)
        if proxy is None:
            return default
        return _unpack(proxy.get_cached_property(property_name), default)

    def active_state(self, unit_name: str) -> str:
        return self.property(unit_name, self.UNIT_INTERFACE, "ActiveState", "unknown")

    def unit_file_state(self, unit_name: str) -> str:
        return self.property(unit_name, self.UNIT_INTERFACE, "UnitFileState", "unknown")

    def service_result(self, unit_name: str) -> str:
        return self.property(unit_name, self.SERVICE_INTERFACE, "Result", "unknown")

    def service_exit_timestamp(self, unit_name: str) -> int:
        return self.property(
            unit_name, self.SERVICE_INTERFACE, "ExecMainExitTimestamp", 0
        )

    def start_unit(
        self, unit_name: str, callback: Callable[[GLib.Error | None], None]
    ) -> None:
        def finished(proxy: Gio.DBusProxy, result: Gio.AsyncResult, _data: Any) -> None:
            try:
                proxy.call_finish(result)
            except GLib.Error as error:
                callback(error)
                return
            callback(None)

        self.manager.call(
            "StartUnit",
            GLib.Variant("(ss)", (unit_name, "replace")),
            Gio.DBusCallFlags.NONE,
            5_000,
            None,
            finished,
            None,
        )


class PowerMonitor:
    def __init__(self) -> None:
        self.proxy: Gio.DBusProxy | None = None
        try:
            connection = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            self.proxy = Gio.DBusProxy.new_sync(
                connection,
                Gio.DBusProxyFlags.NONE,
                None,
                "org.freedesktop.UPower",
                "/org/freedesktop/UPower",
                "org.freedesktop.UPower",
                None,
            )
        except GLib.Error as error:
            LOGGER.warning("UPower unavailable; using sysfs fallback: %s", error.message)

    def on_battery(self) -> bool | None:
        if self.proxy is not None:
            value = _unpack(self.proxy.get_cached_property("OnBattery"), None)
            if isinstance(value, bool):
                return value
        return self._sysfs_on_battery()

    @staticmethod
    def _read(path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return None

    def _sysfs_on_battery(self) -> bool | None:
        root = Path("/sys/class/power_supply")
        mains_seen = False
        for device in root.glob("*"):
            supply_type = self._read(device / "type")
            if supply_type in {"Mains", "USB", "USB_C"}:
                online = self._read(device / "online")
                if online is not None:
                    mains_seen = True
                    if online == "1":
                        return False
        if mains_seen:
            return True
        for device in root.glob("*"):
            if self._read(device / "type") == "Battery":
                status = self._read(device / "status")
                if status:
                    return status.casefold() == "discharging"
        return None


@dataclass
class ProviderWidgets:
    heading: Gtk.MenuItem
    status: Gtk.MenuItem
    success: Gtk.MenuItem
    attempt: Gtk.MenuItem
    action: Gtk.MenuItem


class CloudSyncIndicator:
    def __init__(self) -> None:
        self.providers = load_providers()
        self.systemd = SystemdClient()
        self.power = PowerMonitor()
        self.last_overall_status: str | None = None

        self.indicator = AppIndicator.Indicator.new(
            "cloud-sync-indicator",
            "folder-remote-symbolic",
            AppIndicator.IndicatorCategory.SYSTEM_SERVICES,
        )
        self.indicator.set_title(APP_NAME)

        self.menu = Gtk.Menu()
        self.title_item = self._info_item(APP_NAME)
        self.power_item = self._info_item("Power state: Checking…")
        self.menu.append(self.title_item)
        self.menu.append(self.power_item)
        self.menu.append(Gtk.SeparatorMenuItem())

        self.provider_widgets: dict[str, ProviderWidgets] = {}
        for index, provider in enumerate(self.providers.values()):
            if index:
                self.menu.append(Gtk.SeparatorMenuItem())
            heading = self._info_item(provider.display_name)
            status = self._info_item("Status: Checking…")
            success = self._info_item("Last successful: Checking…")
            attempt = self._info_item("Last attempt: Checking…")
            action = Gtk.MenuItem(label=f"Sync {provider.display_name} now")
            action.connect("activate", self._on_manual_sync, provider.key)
            for item in (heading, status, success, attempt, action):
                self.menu.append(item)
            self.provider_widgets[provider.key] = ProviderWidgets(
                heading=heading,
                status=status,
                success=success,
                attempt=attempt,
                action=action,
            )

        self.menu.append(Gtk.SeparatorMenuItem())
        refresh_item = Gtk.MenuItem(label="Refresh")
        refresh_item.connect("activate", lambda *_args: self.update())
        self.menu.append(refresh_item)
        quit_item = Gtk.MenuItem(label="Quit")
        quit_item.connect("activate", lambda *_args: Gtk.main_quit())
        self.menu.append(quit_item)

        self.menu.show_all()
        self.indicator.set_menu(self.menu)
        self.indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        self.update()
        GLib.timeout_add_seconds(REFRESH_SECONDS, self._periodic_update)

    @staticmethod
    def _info_item(label: str) -> Gtk.MenuItem:
        item = Gtk.MenuItem(label=label)
        item.set_sensitive(False)
        return item

    def _provider_running(self, provider: Provider) -> bool:
        automatic = self.systemd.active_state(provider.automatic_unit)
        manual = self.systemd.active_state(provider.manual_unit)
        return automatic in RUNNING_STATES or manual in RUNNING_STATES

    def _timer_enabled(self, provider: Provider) -> bool:
        return self.systemd.unit_file_state(provider.timer_unit) in {
            "enabled",
            "enabled-runtime",
        }

    def _on_manual_sync(self, _item: Gtk.MenuItem, provider_key: str) -> None:
        provider = self.providers[provider_key]
        widgets = self.provider_widgets[provider_key]
        widgets.action.set_label(f"Starting {provider.display_name} sync…")
        widgets.action.set_sensitive(False)

        def started(error: GLib.Error | None) -> None:
            if error is not None:
                LOGGER.error("Could not start %s: %s", provider.manual_unit, error.message)
                widgets.status.set_label(f"Status: Could not start — {error.message}")
            self.update()

        self.systemd.start_unit(provider.manual_unit, started)

    def _bootstrap_state(self, provider: Provider) -> tuple[str | None, int | None]:
        result = self.systemd.service_result(provider.automatic_unit)
        timestamp = self.systemd.service_exit_timestamp(provider.automatic_unit)
        if result == "success" and timestamp:
            return "success", timestamp
        if result not in {"success", "unknown", "", "none"} and timestamp:
            return "failed", timestamp
        return None, None

    def _update_provider(self, provider: Provider, on_battery: bool | None) -> str:
        widgets = self.provider_widgets[provider.key]
        state = read_provider_state(provider)
        running = self._provider_running(provider)
        timer_enabled = self._timer_enabled(provider)
        mounted = os.path.ismount(provider.local_directory)

        if state:
            state_status = state.get("status")
            last_success = state.get("last_success_at")
            attempt_time = state.get("completed_at") or state.get("started_at")
            trigger = state.get("trigger", "unknown")
            exit_code = state.get("exit_code")
        else:
            state_status, attempt_time = self._bootstrap_state(provider)
            last_success = attempt_time if state_status == "success" else None
            trigger = "automatic"
            exit_code = None

        if mounted:
            overall = "failed"
            widgets.status.set_label("Status: ✕ Unsafe — local mirror is mounted")
        elif running:
            overall = "syncing"
            widgets.status.set_label(f"Status: ↻ Syncing ({trigger})…")
        elif state_status == "failed":
            overall = "failed"
            suffix = f" (exit {exit_code})" if exit_code is not None else ""
            widgets.status.set_label(
                f"Status: ✕ Last attempt failed at {format_timestamp(attempt_time)}{suffix}"
            )
        elif state_status == "success":
            overall = "paused" if on_battery else "healthy"
            widgets.status.set_label("Status: ✓ Synced")
        else:
            overall = "paused" if on_battery else "unknown"
            widgets.status.set_label("Status: ? No completed sync recorded")

        if not timer_enabled and overall not in {"failed", "syncing"}:
            overall = "disabled"
            widgets.status.set_label("Status: Automatic timer disabled")

        widgets.success.set_label(f"Last successful: {format_timestamp(last_success)}")
        if state_status == "running":
            widgets.attempt.set_label(
                f"Current attempt: {trigger}, started {format_timestamp(state.get('started_at'))}"
            )
        elif attempt_time:
            result_text = "" if state_status == "success" else "failed, "
            widgets.attempt.set_label(
                f"Last attempt: {trigger}, {result_text}{format_timestamp(attempt_time)}"
            )
        else:
            widgets.attempt.set_label("Last attempt: Unknown")

        if mounted:
            widgets.action.set_label(f"Sync {provider.display_name} now — unavailable")
            widgets.action.set_sensitive(False)
        elif running:
            widgets.action.set_label(f"{provider.display_name} is syncing…")
            widgets.action.set_sensitive(False)
        else:
            verb = "Retry" if state_status == "failed" else "Sync"
            battery_note = " — ignores battery" if on_battery else ""
            widgets.action.set_label(f"{verb} {provider.display_name} now{battery_note}")
            widgets.action.set_sensitive(True)
        return overall

    def update(self) -> bool:
        on_battery = self.power.on_battery()
        if on_battery is True:
            self.power_item.set_label("Automatic syncs: ⏸ Paused — on battery")
        elif on_battery is False:
            self.power_item.set_label("Automatic syncs: Active — AC power")
        else:
            self.power_item.set_label("Automatic syncs: Power state unknown")

        statuses = [
            self._update_provider(provider, on_battery)
            for provider in self.providers.values()
        ]
        if "failed" in statuses:
            overall = "failed"
            icon = "dialog-error-symbolic"
        elif "syncing" in statuses:
            overall = "syncing"
            icon = "emblem-synchronizing-symbolic"
        elif on_battery is True:
            overall = "paused"
            icon = "media-playback-pause-symbolic"
        elif all(status == "healthy" for status in statuses):
            overall = "healthy"
            icon = "folder-remote-symbolic"
        else:
            overall = "unknown"
            icon = "dialog-question-symbolic"

        if overall != self.last_overall_status:
            self.indicator.set_icon_full(icon, f"{APP_NAME}: {overall}")
            self.last_overall_status = overall
        return True

    def _periodic_update(self) -> bool:
        try:
            return self.update()
        except Exception:
            LOGGER.exception("Unexpected refresh failure")
            return True


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    ready, _arguments = Gtk.init_check()
    if not ready:
        LOGGER.error("GTK graphical session is not ready")
        return 1
    try:
        CloudSyncIndicator()
    except (GLib.Error, OSError, ValueError) as error:
        LOGGER.error("Could not initialize indicator: %s", error)
        return 1
    GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, Gtk.main_quit)
    GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, Gtk.main_quit)
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
