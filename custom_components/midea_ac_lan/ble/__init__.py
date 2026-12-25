"""Midea appliances via the Home Assistant Bluetooth proxy."""

# BLE state and catalog mappings contain heterogeneous protocol values.
# ruff: file-ignore[any-type, docstring-missing-returns, docstring-missing-exception, magic-value-comparison]
import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from time import monotonic
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .appliances import DEVICES, DISH, HEATER, HOOD, PURIFIER
from .client import Link, connect, open_link
from .migration import adopt_legacy_dishwasher

PLATFORMS = [
    "sensor",
    "binary_sensor",
    "switch",
    "select",
    "number",
    "climate",
    "button",
    "lock",
]

CONF_BLE_PERSISTENT = "ble_persistent"
CONF_BLE_REFRESH_INTERVAL = "refresh_interval"
BACKOFF_STEPS = (15, 30, 60, 120, 300)


def default_persistent(profile: Any) -> bool:
    """Return whether a BLE appliance profile defaults to a persistent link."""
    return profile != PURIFIER


def default_refresh_interval(profile: Any) -> int:
    """Return the default BLE query interval in seconds for a profile."""
    if profile == HEATER:
        return 20
    if profile == HOOD:
        return 60
    if profile == PURIFIER:
        return 900
    return 90


class Appliance(DataUpdateCoordinator):
    """Appliance interface for exact-model Bluetooth appliances."""

    def __init__(self, hass: Any, entry: Any) -> None:
        """Initialize the model-specific Bluetooth state."""
        profile = DEVICES[entry.data["sn8"]]
        options = getattr(entry, "options", None) or {}
        interval_raw = options.get(
            CONF_BLE_REFRESH_INTERVAL,
            default_refresh_interval(profile),
        )
        interval = max(10, int(interval_raw))
        super().__init__(
            hass,
            logging.getLogger(__name__),
            name=entry.title,
            config_entry=entry,
            update_interval=timedelta(seconds=interval),
            always_update=False,
        )
        self.lock = asyncio.Lock()
        self.profile = profile
        self.address = entry.data["address"]
        self.allow_cycle = options.get("allow_dishwasher_cycle", False) is True
        self.persistent = bool(
            options.get(CONF_BLE_PERSISTENT, default_persistent(profile)),
        )
        self._link: Link | None = None
        self._closed = False
        self._consecutive_failures = 0
        self._next_retry_at = 0.0

    @property
    def is_connected(self) -> bool:
        """Whether a persistent BLE link is currently active."""
        return self._link is not None and self._link.is_connected

    def can_wake_reconnect(self, now: float) -> bool:
        """Return whether an advertisement should trigger a reconnect refresh."""
        return not self._closed and now >= self._next_retry_at

    def _record_success(self) -> None:
        """Reset exponential reconnect backoff after a healthy exchange."""
        self._consecutive_failures = 0
        self._next_retry_at = 0.0

    def _record_failure(self, now: float) -> None:
        """Advance exponential reconnect backoff after a failed exchange."""
        idx = min(self._consecutive_failures, len(BACKOFF_STEPS) - 1)
        self._consecutive_failures += 1
        self._next_retry_at = now + BACKOFF_STEPS[idx]

    @callback
    def _on_disconnected(self, _client: Any, link_ref: list[Link]) -> None:
        """Drop the cached persistent link when the BLE peer disconnects."""
        if not link_ref:
            return
        dropped = link_ref[0]
        dropped.mark_disconnected()
        if self._link is dropped:
            self._link = None

    @callback
    def _on_push(self, state: dict[str, Any]) -> None:
        """Publish an unsolicited status notification from the persistent link."""
        if not self._closed:
            self._record_success()
            self.async_set_updated_data(state)

    async def _drop_link(self) -> None:
        """Close and discard the cached persistent link."""
        link = self._link
        self._link = None
        if link is not None:
            await link.close()

    async def _ensure_link(self) -> Link:
        """Return the cached persistent link or establish a fresh one."""
        if self._link is not None and self._link.is_connected:
            return self._link
        await self._drop_link()
        link_ref: list[Link] = []
        disconnected_early = False

        def on_disc(cli: Any) -> None:
            nonlocal disconnected_early
            if not link_ref:
                disconnected_early = True
            self._on_disconnected(cli, link_ref)

        link = await open_link(
            self.hass,
            self.profile,
            self.address,
            disconnected_callback=on_disc,
            on_push=self._on_push,
        )
        link_ref.append(link)
        if disconnected_early:
            link.mark_disconnected()
        if self._closed:
            await link.close()
            raise ConnectionError("Bluetooth appliance coordinator is closed")
        self._link = link
        return link

    async def _execute_persistent(
        self,
        op: Callable[[Any], Awaitable[Any]],
        *,
        reused: bool,
    ) -> Any:
        """Run one operation on a persistent link, retrying once after a stale drop."""
        link = await self._ensure_link()
        try:
            return await op(link)
        except Exception:
            await self._drop_link()
            if not reused:
                raise
            link = await self._ensure_link()
            try:
                return await op(link)
            except Exception:
                await self._drop_link()
                raise

    async def _run_with_link(
        self,
        op: Callable[[Any], Awaitable[Any]],
        *,
        limit_seconds: float,
        respect_backoff: bool,
    ) -> Any:
        """Execute one BLE operation using persistent reuse or a short session."""
        if self._closed:
            raise ConnectionError("Bluetooth appliance coordinator is closed")
        if not self.persistent:
            if respect_backoff and not self.last_update_success:
                now = monotonic()
                if now < self._next_retry_at:
                    raise ConnectionError("Backing off BLE reconnect")
            try:
                async with (
                    asyncio.timeout(limit_seconds),
                    connect(self.hass, self.profile, self.address) as link,
                ):
                    result = await op(link)
            except Exception:
                self._record_failure(monotonic())
                raise
            else:
                self._record_success()
                return result

        # Persistent mode: reuse existing session; on failure drop and retry once.
        reused = self._link is not None and self._link.is_connected
        if not reused and respect_backoff and not self.last_update_success:
            now = monotonic()
            if now < self._next_retry_at:
                raise ConnectionError("Backing off BLE reconnect")
        try:
            async with asyncio.timeout(limit_seconds):
                result = await self._execute_persistent(op, reused=reused)
        except Exception:
            self._record_failure(monotonic())
            raise
        else:
            self._record_success()
            return result

    async def async_close(self) -> None:
        """Close any active persistent BLE session to free the proxy slot."""
        self._closed = True
        async with self.lock:
            await self._drop_link()

    async def _async_update_data(self) -> Any:
        """Apply async update data."""
        async with self.lock:
            try:
                return await self._run_with_link(
                    lambda link: link.query(),
                    limit_seconds=55,
                    respect_backoff=True,
                )
            except Exception as err:
                raise UpdateFailed(f"{type(err).__name__}: {err}") from err

    async def write(self, key: str, value: Any) -> None:
        """Serialize a setting write and publish only confirmed readback."""
        async with self.lock:
            try:
                state = await self._run_with_link(
                    lambda link: link.set_option(
                        key,
                        value,
                        allow_cycle=self.allow_cycle,
                    ),
                    limit_seconds=60,
                    respect_backoff=False,
                )
                self.async_set_updated_data(state)
            except Exception as err:
                raise HomeAssistantError(f"Setting {key} unconfirmed: {err}") from err


async def setup_entry(hass: HomeAssistant, entry: Any) -> bool:
    """Set up Bluetooth polling and advertisement-triggered recovery."""
    coordinator = Appliance(hass, entry)
    # A sleeping appliance should still have a device page after HA restarts.
    if coordinator.profile == DISH:
        adopt_legacy_dishwasher(hass, entry, coordinator.address)
    await coordinator.async_refresh()
    wake_task = None

    @callback
    def on_advertisement(info: Any, _change: Any) -> None:
        """Throttle reconnect attempts for recently advertised sleeping devices."""
        nonlocal wake_task
        now = monotonic()
        if (
            coordinator.last_update_success
            or not coordinator.can_wake_reconnect(now)
            or now - info.time > 10
            or (wake_task and not wake_task.done())
        ):
            return
        wake_task = entry.async_create_background_task(
            hass,
            coordinator.async_request_refresh(),
            "Refresh COLMO after BLE advertisement",
        )

    entry.async_on_unload(
        bluetooth.async_register_callback(
            hass,
            on_advertisement,
            {"address": coordinator.address},
            bluetooth.BluetoothScanningMode.PASSIVE,
        ),
    )

    async def _close_on_stop(_event: Any) -> None:
        await coordinator.async_close()

    if hasattr(hass, "bus") and hasattr(hass.bus, "async_listen_once"):
        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _close_on_stop),
        )

    async def reload_options(hass: Any, changed: Any) -> None:
        """Reload the entry after an options change."""
        await hass.config_entries.async_reload(changed.entry_id)

    entry.async_on_unload(entry.add_update_listener(reload_options))
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def unload_entry(hass: HomeAssistant, entry: Any) -> bool:
    """Unload the Bluetooth entry platforms and release any active BLE link."""
    unloaded = bool(await hass.config_entries.async_unload_platforms(entry, PLATFORMS))
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is not None and hasattr(coordinator, "async_close"):
        await coordinator.async_close()
    return unloaded
