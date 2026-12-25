"""Bluetooth config, lifecycle, entity identity and transport dispatch regressions."""

# BLE state and catalog mappings contain heterogeneous protocol values.
# ruff: file-ignore[any-type]
import importlib
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components import midea_ac_lan
from custom_components.midea_ac_lan import ble, config_flow
from custom_components.midea_ac_lan.ble import control_entities as ce
from custom_components.midea_ac_lan.ble import migration
from custom_components.midea_ac_lan.ble.appliances import DISH, HEATER, HOOD, PURIFIER
from custom_components.midea_ac_lan.ble.controls import group
from tests.ha import MockConfigEntry

ADDRESS = "02:00:00:00:00:01"


def entry(profile: Any = PURIFIER, options: dict[str, Any] | None = None) -> Any:
    """Apply entry."""
    return MockConfigEntry(
        domain="midea_ac_lan",
        title="BLE test",
        data={
            "transport": "bluetooth",
            "address": ADDRESS,
            "sn8": profile.sn8.decode(),
            "type": profile.kind,
        },
        options=options or {},
    )


async def test_coordinator_poll_write_and_errors(hass: Any) -> None:
    """Verify short-lived coordinator poll, write, backoff, and errors."""
    e = entry(PURIFIER)
    e.add_to_hass(hass)
    coordinator = ble.Appliance(hass, e)
    assert not coordinator.persistent
    assert coordinator.update_interval.total_seconds() == 900
    link = SimpleNamespace(
        query=AsyncMock(return_value={"power": False}),
        set_option=AsyncMock(return_value={"power": True}),
    )

    @asynccontextmanager
    async def connection(*_args: Any) -> Any:
        """Yield the mocked appliance link for a coordinator request.

        Yields
        ------
        SimpleNamespace
            Mock query and setting methods.

        """
        yield link

    with (
        patch.object(ble, "connect", connection),
        patch.object(ble, "monotonic", return_value=100.0) as clock,
    ):
        assert await coordinator._async_update_data() == {"power": False}
        await coordinator.write("control_power", "on")
        assert coordinator.data == {"power": True}
        link.set_option.assert_awaited_once_with(
            "control_power",
            "on",
            allow_cycle=False,
        )
        link.query.side_effect = ConnectionError("offline")
        with pytest.raises(UpdateFailed, match="offline"):
            await coordinator._async_update_data()
        # Exponential backoff blocks immediate poll retries while offline.
        coordinator.last_update_success = False
        clock.return_value = 105.0
        with pytest.raises(UpdateFailed, match="Backing off"):
            await coordinator._async_update_data()
        # Explicit writes bypass poll backoff.
        link.set_option.side_effect = ValueError("not confirmed")
        with pytest.raises(HomeAssistantError, match="unconfirmed"):
            await coordinator.write("control_power", "on")


def _make_fake_link(query_res: Any = None, write_res: Any = None) -> Any:
    """Create a fake BLE Link with mutable connection state."""
    fake = SimpleNamespace(
        is_connected=True,
        query=AsyncMock(return_value=query_res or {"power": True}),
        set_option=AsyncMock(return_value=write_res or {"power": False}),
        close=AsyncMock(),
        mark_disconnected=Mock(),
    )

    def _mark() -> None:
        fake.is_connected = False

    fake.mark_disconnected.side_effect = _mark
    return fake


async def test_persistent_coordinator_reuses_link_and_handles_push(
    hass: Any,
) -> None:
    """Verify persistent BLE session reuse, single retry on drop, and push updates."""
    e = entry(HEATER)
    e.add_to_hass(hass)
    coordinator = ble.Appliance(hass, e)
    assert coordinator.persistent
    assert coordinator.update_interval.total_seconds() == 20
    assert ble.default_refresh_interval(HOOD) == 60
    assert ble.default_refresh_interval(DISH) == 90

    link1 = _make_fake_link({"power": True})
    link2 = _make_fake_link({"power": True, "burning": True})
    captured_cbs: list[tuple[Any, Any]] = []

    async def fake_open(
        _hass: Any,
        _profile: Any,
        _address: str,
        *,
        disconnected_callback: Any = None,
        on_push: Any = None,
    ) -> Any:
        captured_cbs.append((disconnected_callback, on_push))
        return link1 if len(captured_cbs) == 1 else link2

    with patch.object(ble, "open_link", side_effect=fake_open) as opener:
        # First poll opens link1; second poll and write reuse link1 without reopening.
        assert await coordinator._async_update_data() == {"power": True}
        assert coordinator.is_connected
        assert await coordinator._async_update_data() == {"power": True}
        await coordinator.write("control_power", "off")
        assert opener.call_count == 1

        # Push callback updates coordinator state directly.
        _, on_push = captured_cbs[0]
        on_push({"power": True, "outlet": 48})
        assert coordinator.data == {"power": True, "outlet": 48}

        # Error on reused link drops link1 and transparently retries once on link2.
        link1.query.side_effect = TimeoutError("stale")
        assert await coordinator._async_update_data() == {
            "power": True,
            "burning": True,
        }
        assert opener.call_count == 2
        link1.close.assert_awaited_once()

        # Peer disconnect callback clears cached link2 and ignores empty/stale refs.
        on_disc2, _ = captured_cbs[1]
        on_disc2(None)
        assert not coordinator.is_connected
        coordinator._on_disconnected(None, [])
        coordinator._on_disconnected(None, [link1])


async def test_persistent_coordinator_backoff_retry_failure_and_close(
    hass: Any,
) -> None:
    """Verify persistent reconnect backoff, retry teardown, and close guards."""
    e = entry(HEATER)
    e.add_to_hass(hass)
    coordinator = ble.Appliance(hass, e)

    # Reconnect failure when retry also fails drops both links and advances backoff.
    link3 = _make_fake_link()
    link4 = _make_fake_link()
    link3.query.side_effect = TimeoutError("stale3")
    link4.query.side_effect = TimeoutError("stale4")
    coordinator._link = link3
    with (
        patch.object(ble, "open_link", new=AsyncMock(return_value=link4)),
        patch.object(ble, "monotonic", return_value=200.0) as clock,
        pytest.raises(UpdateFailed, match="stale4"),
    ):
        await coordinator._async_update_data()
    link3.close.assert_awaited_once()
    link4.close.assert_awaited_once()

    # Exponential backoff blocks immediate reconnects until window elapses.
    coordinator.last_update_success = False
    assert not coordinator.can_wake_reconnect(210.0)
    assert coordinator.can_wake_reconnect(215.0)
    clock.return_value = 210.0
    with (
        patch.object(ble, "monotonic", return_value=210.0),
        pytest.raises(UpdateFailed, match="Backing off"),
    ):
        await coordinator._async_update_data()

    # Closing while open_link resolves releases the newly created link.
    link5 = _make_fake_link()

    async def close_mid_open(*_a: Any, **_kw: Any) -> Any:
        coordinator._closed = True
        return link5

    coordinator._link = None
    with (
        patch.object(ble, "open_link", side_effect=close_mid_open),
        pytest.raises(ConnectionError, match="closed"),
    ):
        await coordinator._ensure_link()
    link5.close.assert_awaited_once()

    # Closing releases active link and blocks further requests and pushes.
    coordinator._closed = False
    link6 = _make_fake_link()
    coordinator._link = link6
    coordinator.data = {"power": True}
    await coordinator.async_close()
    link6.close.assert_awaited_once()
    coordinator._on_push({"power": False})
    assert coordinator.data == {"power": True}
    assert not coordinator.can_wake_reconnect(999.0)
    with pytest.raises(UpdateFailed, match="closed"):
        await coordinator._async_update_data()


@pytest.mark.parametrize("profile", [DISH, PURIFIER])
async def test_setup_advertisement_backoff_and_unload(profile: Any) -> None:
    """Verify setup advertisement backoff and unload."""
    e = Mock()
    e.data = {"transport": "bluetooth"}
    coord = Mock(
        profile=profile,
        address=ADDRESS,
        last_update_success=True,
        persistent=profile == DISH,
        is_connected=profile == DISH,
    )
    coord.async_refresh = AsyncMock()
    coord.async_request_refresh = AsyncMock()
    coord.async_close = AsyncMock()
    coord.can_wake_reconnect = Mock(return_value=True)
    task = Mock()
    task.done.return_value = False

    def create_task(_hass: Any, coro: Any, _name: Any) -> Any:
        """Apply create task."""
        coro.close()
        return task

    e.async_create_background_task.side_effect = create_task
    hass = Mock()
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    hass.config_entries.async_reload = AsyncMock()
    with (
        patch.object(ble, "Appliance", return_value=coord),
        patch.object(ble.bluetooth, "async_register_callback") as register,
        patch.object(ble, "adopt_legacy_dishwasher") as adopt,
        patch.object(ble, "monotonic", return_value=100) as clock,
    ):
        assert await midea_ac_lan.async_setup_entry(hass, e)
        assert e.runtime_data is coord
        assert adopt.call_count == int(profile == DISH)
        callback = register.call_args.args[1]
        info = SimpleNamespace(time=100)
        callback(info, None)  # already healthy & connected
        e.async_create_background_task.assert_not_called()
        coord.last_update_success = False
        callback(SimpleNamespace(time=0), None)  # stale report
        e.async_create_background_task.assert_not_called()
        coord.can_wake_reconnect.return_value = False
        callback(info, None)  # in backoff cooldown
        e.async_create_background_task.assert_not_called()
        coord.can_wake_reconnect.return_value = True
        callback(info, None)
        assert e.async_create_background_task.call_count == 1
        clock.return_value = 131
        info.time = 131
        callback(info, None)  # still running
        assert e.async_create_background_task.call_count == 1
        task.done.return_value = True
        callback(info, None)
        assert e.async_create_background_task.call_count == 2
        listener = e.add_update_listener.call_args.args[0]
        await listener(hass, e)
        hass.config_entries.async_reload.assert_awaited_once_with(e.entry_id)
        assert await midea_ac_lan.async_unload_entry(hass, e)
        coord.async_close.assert_awaited_once()


@pytest.mark.parametrize("profile", [DISH, HOOD, HEATER, PURIFIER])
@pytest.mark.parametrize(
    "platform",
    [
        "sensor",
        "binary_sensor",
        "switch",
        "lock",
        "number",
        "select",
        "button",
        "climate",
    ],
)
async def test_platforms_dispatch_ble_without_lan_devices(
    profile: Any,
    platform: Any,
) -> None:
    """Verify platforms dispatch ble without lan devices."""
    coord = SimpleNamespace(
        profile=profile,
        address=ADDRESS,
        data={},
        last_update_success=True,
        allow_cycle=False,
        write=AsyncMock(),
    )
    e = SimpleNamespace(data={"transport": "bluetooth"}, runtime_data=coord)
    module = importlib.import_module("custom_components.midea_ac_lan." + platform)
    add = Mock()
    await module.async_setup_entry(Mock(), e, add)
    entities = [entity for call in add.call_args_list for entity in call.args[0]]
    for entity in entities:
        assert entity.unique_id.startswith(ADDRESS + "_")
        assert entity.device_info["identifiers"] == {("midea_ac_lan", ADDRESS)}
        if platform == "sensor":
            assert entity.native_value is None
            coord.data[entity.key] = 0
            assert entity.native_value is not None
        elif platform == "binary_sensor":
            assert entity.is_on is None
            coord.data[entity.key] = True
            assert entity.is_on is True
        elif platform == "switch" and not isinstance(entity, ce.Control):
            assert entity.is_on is None
            coord.data[entity.key] = False
            assert entity.is_on is False
            await entity.async_turn_on()
            await entity.async_turn_off()


async def test_control_entities_readback_unknowns_and_commands() -> None:  # ruff: ignore[too-many-statements] - Exercise every control surface against one shared coordinator.
    """Verify control entities readback unknowns and commands."""
    coord = SimpleNamespace(
        profile=PURIFIER,
        address=ADDRESS,
        data={},
        last_update_success=True,
        write=AsyncMock(),
    )
    toggle = ce.Toggle(coord, "antifreeze", group(PURIFIER)["antifreeze"])
    assert toggle.is_on is None
    assert toggle.available
    coord.last_update_success = False
    assert not toggle.available
    coord.last_update_success = True
    coord.data = {
        "controls": {
            "antifreeze": "on",
            "zero_water_mode": "标准模式",
            "lightness": "35",
            "gear": "高速",
            "power": "on",
            "air_set_hour": "12",
        },
        "temperature": 42,
        "outlet": 40,
        "child_lock": True,
    }
    assert toggle.is_on is True
    await toggle.async_turn_on()
    await toggle.async_turn_off()
    zero_water = ce.Choice(
        coord,
        "zero_water_mode",
        group(PURIFIER)["zero_water_mode"],
    )
    assert zero_water.current_option == "标准模式"
    await zero_water.async_select_option("极致模式")
    oldlock = ce.ChildLock(coord, "cloud_lock", "Lock")
    assert oldlock.is_locked is True
    await oldlock.async_lock()
    await oldlock.async_unlock()
    choice = ce.Choice(coord, "gear", group(HOOD)["gear"])
    assert choice.current_option == "高速"
    await choice.async_select_option("关")
    brightness = ce.Brightness(coord, "lightness", group(HOOD)["lightness"])
    assert brightness.value == 35
    await brightness.async_set_native_value(40)
    with pytest.raises(ValueError, match="Integer"):
        await brightness.async_set_native_value(40.5)
    air_hour = ce.Brightness(coord, "air_set_hour", group(DISH)["air_set_hour"])
    assert (
        air_hour.native_min_value,
        air_hour.native_max_value,
        air_hour.native_step,
    ) == (0, 72, 1)
    assert air_hour.native_unit_of_measurement == "h"
    assert air_hour.native_value == 12
    await air_hour.async_set_native_value(24)
    thermostat = ce.Thermostat(coord, "water_heater", group(HEATER)["water_heater"])
    assert thermostat.min_temp == 32
    assert thermostat.max_temp == 65
    assert thermostat.hvac_mode == HVACMode.HEAT
    assert thermostat.native_target_temperature == 42
    assert thermostat.native_current_temperature == 40
    await thermostat.async_set_temperature(temperature=43)
    for mode in [HVACMode.OFF, HVACMode.HEAT]:
        await thermostat.async_set_hvac_mode(mode)
    with pytest.raises(ValueError, match="Unsupported"):
        await thermostat.async_set_hvac_mode(HVACMode.COOL)
    with pytest.raises(ValueError, match="whole"):
        await thermostat.async_set_temperature(temperature=42.5)
    hold = ce.Brightness(
        coord,
        "cold_hold_duration",
        group(HEATER)["cold_hold_duration"],
    )
    assert (hold.native_min_value, hold.native_max_value, hold.native_step) == (
        0.5,
        25.0,
        0.1,
    )
    assert hold.native_unit_of_measurement == "min"
    coord.data["controls"]["cold_hold_duration"] = "30"
    assert hold.native_value == pytest.approx(3.0)
    await hold.async_set_native_value(3.5)
    coord.write.assert_awaited_with("control_cold_hold_duration", "35")
    with pytest.raises(ValueError, match="Integer"):
        await hold.async_set_native_value(3.15)
    reset = ce.BurnerOff(
        coord,
        "new_filter_reset",
        group(HEATER)["new_filter_reset"],
    )
    assert not reset.available
    coord.data["controls"]["new_filter_reset"] = "normal"
    assert reset.available
    await reset.async_press()
    coord.write.assert_awaited_with("control_new_filter_reset", "press")
    coord.data = {"controls": {"power": "off", "antifreeze": "off"}}
    assert thermostat.hvac_mode == HVACMode.OFF
    assert toggle.is_on is False
    assert choice.current_option is None
    assert brightness.native_value is None
    assert zero_water.current_option is None
    assert air_hour.native_value is None
    coord.data = None
    assert thermostat.hvac_mode is None
    assert thermostat.native_current_temperature is None


async def test_config_flow_discovery_filter_and_options() -> None:
    """Verify config flow discovery filter and options."""
    flow = config_flow.MideaLanConfigFlow()
    flow.hass = Mock()
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = Mock()
    flow.async_create_entry = Mock(return_value={"created": True})
    advertisements = [
        SimpleNamespace(
            address=ADDRESS,
            manufacturer_data={1704: b"x" + PURIFIER.sn8 + b"ED"},
        ),
        SimpleNamespace(address="unknown", manufacturer_data={}),
        SimpleNamespace(
            address="mismatch",
            manufacturer_data={1704: b"x" + PURIFIER.sn8 + b"E1"},
        ),
    ]
    with patch.object(
        ble.bluetooth,
        "async_discovered_service_info",
        return_value=advertisements,
    ):
        form = await flow.async_step_user({"action": "bluetooth"})
        assert form["step_id"] == "bluetooth_device"
        assert await flow.async_step_bluetooth_device({"address": ADDRESS}) == {
            "created": True,
        }
        assert flow.async_create_entry.call_args.kwargs["data"]["sn8"] == "63200872"
    with patch.object(ble.bluetooth, "async_discovered_service_info", return_value=[]):
        assert (await flow.async_step_bluetooth_device())[
            "reason"
        ] == "no_ble_appliances"
    dish = config_flow.MideaLanOptionsFlowHandler(entry(DISH))
    assert (await dish.async_step_init())["step_id"] == "init"
    result = await dish.async_step_init(
        {
            "ble_persistent": True,
            "refresh_interval": 90,
            "allow_dishwasher_cycle": True,
        },
    )
    assert result["data"] == {
        "ble_persistent": True,
        "refresh_interval": 90,
        "allow_dishwasher_cycle": True,
    }
    purifier_opt = config_flow.MideaLanOptionsFlowHandler(entry(PURIFIER))
    assert (await purifier_opt.async_step_init())["step_id"] == "init"
    unknown_ble = MockConfigEntry(
        domain="midea_ac_lan",
        title="Unknown BLE",
        data={"transport": "bluetooth", "address": ADDRESS, "sn8": "UNKNOWN"},
    )
    assert (
        await config_flow.MideaLanOptionsFlowHandler(unknown_ble).async_step_init()
    )["reason"] == "ble_no_options"


def test_legacy_migration_only_transfers_disabled_address_matched_entities() -> None:
    """Verify legacy migration only transfers disabled address matched entities."""
    hass = Mock()
    e = SimpleNamespace(entry_id="new")
    previous = SimpleNamespace(unique_id=ADDRESS, disabled_by=None, entry_id="old")
    hass.config_entries.async_entries.return_value = [previous]
    devices = Mock()
    entities = Mock()
    with (
        patch.object(migration.dr, "async_get", return_value=devices),
        patch.object(migration.er, "async_get", return_value=entities),
        patch.object(migration.dr, "async_entries_for_config_entry") as olddevices,
        patch.object(migration.er, "async_entries_for_config_entry") as oldentities,
    ):
        with pytest.raises(ConfigEntryNotReady, match="Disable"):
            migration.adopt_legacy_dishwasher(hass, e, ADDRESS)
        previous.disabled_by = "user"
        hass.config_entries.async_entries.return_value = [
            SimpleNamespace(unique_id="other"),
            previous,
        ]
        legacy = SimpleNamespace(
            id="legacy",
            identifiers={(migration.LEGACY_DOMAIN, ADDRESS)},
            area_id="kitchen",
        )
        olddevices.return_value = [SimpleNamespace(identifiers=set()), legacy]
        target = SimpleNamespace(id="target", area_id=None)
        devices.async_get_or_create.return_value = target
        base = {
            "device_id": "legacy",
            "platform": migration.LEGACY_DOMAIN,
            "unique_id": ADDRESS + "_status",
            "entity_id": "sensor.test",
            "disabled_by": migration.er.RegistryEntryDisabler.CONFIG_ENTRY,
        }
        oldentities.return_value = [
            SimpleNamespace(**{**base, "device_id": "other"}),
            SimpleNamespace(**{**base, "platform": "other"}),
            SimpleNamespace(**{**base, "unique_id": "other"}),
            SimpleNamespace(**base),
            SimpleNamespace(
                **{**base, "entity_id": "sensor.second", "disabled_by": "user"},
            ),
        ]
        migration.adopt_legacy_dishwasher(hass, e, ADDRESS)
        assert entities.async_update_entity_platform.call_count == 2
        entities.async_update_entity.assert_called_once_with(
            "sensor.test",
            disabled_by=None,
        )
        devices.async_update_device.assert_called_once_with("target", area_id="kitchen")
        target.area_id = "existing"
        migration.adopt_legacy_dishwasher(hass, e, ADDRESS)
        assert devices.async_update_device.call_count == 1
