"""Manage authenticated GATT sessions through HA's Bluetooth manager."""

# BLE state and catalog mappings contain heterogeneous protocol values.
# ruff: file-ignore[any-type, docstring-missing-returns, docstring-missing-exception, magic-value-comparison]
import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from time import monotonic
from typing import Any

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth

from .appliances import idle, match_advertisement, parse, setting
from .controls import command, matches, status_fields
from .protocol import NOTIFY, SERVICE, WRITE, Session


class Link:
    """Link interface for exact-model Bluetooth appliances."""

    def __init__(
        self,
        client: Any,
        profile: Any,
        address: str,
        *,
        on_push: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        """Initialize the model-specific Bluetooth state."""
        self.profile = profile
        self.client = client
        self.session = Session(profile.kind, profile.sn8, address)
        self.buf = bytearray()
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=32)
        self._on_push = on_push
        self._waiting = False
        self._disconnected = False

    @property
    def is_connected(self) -> bool:
        """Whether the underlying GATT connection is still usable."""
        if self._disconnected:
            return False
        connected = getattr(self.client, "is_connected", True)
        return connected if isinstance(connected, bool) else True

    def mark_disconnected(self) -> None:
        """Mark the link disconnected after a peer drop or explicit close."""
        self._disconnected = True

    async def close(self) -> None:
        """Disconnect cleanly without propagating teardown errors."""
        self._disconnected = True
        with suppress(Exception):
            await self.client.disconnect()

    def _decode_status(self, raw: bytes) -> dict[str, Any] | None:
        """Parse a status/report UART frame for this appliance, or return None."""
        if (
            len(raw) < 11
            or raw[9:10] not in {b"\x03", b"\x04"}
            or raw[2:3] != bytes([self.profile.kind])
        ):
            return None
        state = parse(self.profile, raw)
        if "controls" not in state:
            state["controls"] = status_fields(self.profile, raw)
        return state

    def _handle_push(self, raw: bytes) -> None:
        """Decode unsolicited appliance status frames when idle."""
        if self._on_push is None or self.session.key is None:
            return
        try:
            received, body = self.session.decode(raw)
            if received != 4:
                return
            state = self._decode_status(body)
        except Exception:  # ruff: ignore[blind-except] - Malformed unsolicited frames must not break BLE notify handling.
            return
        if state is not None:
            self._on_push(state)

    def notified(self, _: Any, chunk: bytes | bytearray) -> None:
        """Reassemble bounded notification fragments into complete frames."""
        self.buf.extend(chunk)
        while len(self.buf) >= 3:
            if self.buf[:2] != b"\xaa\x55" or self.buf[2] < 4:
                self.buf.clear()
                return
            size = self.buf[2] + 2
            if len(self.buf) < size:
                return
            raw = bytes(self.buf[:size])
            del self.buf[:size]
            if not self._waiting and self._on_push is not None and self.session.key:
                self._handle_push(raw)
                continue
            if not self.queue.full():
                self.queue.put_nowait(raw)

    def _drain_queue(self) -> None:
        """Discard stale queued frames before issuing a fresh request."""
        while not self.queue.empty():
            self.queue.get_nowait()

    async def send(self, data: Any) -> None:
        """Send one acknowledged GATT write."""
        await self.client.write_gatt_char(WRITE, data, response=True)

    async def receive(self, cmd: int, wait_seconds: float) -> Any:
        """Wait for the requested handshake or appliance response."""
        self._waiting = True
        try:
            async with asyncio.timeout(wait_seconds):
                while True:
                    received, body = self.session.decode(await self.queue.get())
                    if received == cmd:
                        return body
        finally:
            self._waiting = False

    async def step(self, cmd: int, make_packet: Any) -> Any:
        """Retry one handshake step with bounded timeouts."""
        packet = make_packet()
        for attempt in range(3):
            if cmd == 1 and attempt:
                packet = make_packet()
            await self.send(packet)
            try:
                return await self.receive(cmd, 1.7)
            except TimeoutError:
                continue
        raise TimeoutError(f"No reply to BLE handshake step {cmd}")

    async def handshake(self) -> None:
        """Authenticate a fresh encrypted session with the appliance."""
        s = self.session
        await self.step(1, lambda: s.packet(1, s.open_id))
        peer = await self.step(2, lambda: s.packet(2, b""))
        result = await self.step(3, lambda: s.confirm(peer))
        if result[:1] != b"\x01":
            raise ValueError("Appliance rejected BLE session")

    async def query(self) -> Any:
        """Read fresh appliance status, ignoring unrelated replies."""
        self._drain_queue()
        for delay in (0.18, 1, 1.5, 2):  # ruff: ignore[too-many-nested-blocks] - Bounded retries contain a filtered receive loop.
            await self.send(self.session.request(self.profile.query))
            try:  # ruff: ignore[too-many-statements-in-try-clause] - Only packet parsing and bounded receive can time out.
                async with asyncio.timeout(delay):
                    while True:
                        raw = await self.receive(4, delay)
                        if raw[9:10] == b"\x03" and raw[2:3] == bytes(
                            [self.profile.kind],
                        ):
                            state = parse(self.profile, raw)
                            if "controls" not in state:
                                state["controls"] = status_fields(self.profile, raw)
                            return state
            except TimeoutError:
                continue
        raise TimeoutError("No fresh appliance status")

    async def set_option(
        self,
        key: str,
        value: Any,
        *,
        allow_cycle: bool = False,
    ) -> Any:
        """Write only after reading status and require device confirmation."""
        if key.startswith("control_"):
            field = key.removeprefix("control_")
            state = await self.query()
            observed = state["controls"]
            frame = command(
                self.profile,
                field,
                value,
                observed,
                allow_cycle=allow_cycle,
            )
            if field.endswith("_stove_off") and observed.get(field) not in {
                "off",
                "working",
            }:
                raise ValueError("Burner has not reported state")
            if field == "new_filter_reset" and observed.get(field) not in {
                "normal",
                "abnormal",
            }:
                raise ValueError("Filter status has not been reported")
            if field != "new_filter_reset" and matches(field, value, observed):
                return state
            await self.send(self.session.request(frame))
            if field == "continuous_cold_water" and value == "off":
                stop_frame = command(
                    self.profile,
                    "cold_water_master",
                    "off",
                    observed,
                    allow_cycle=allow_cycle,
                )
                await self.send(self.session.request(stop_frame))
            # One write only. Poll until the appliance confirms the desired state.
            delays = (
                (1.5, 2.5, 3.0, 4.0, 4.0)
                if field == "continuous_cold_water"
                else (0.45, 0.8, 1.5)
            )
            for delay in delays:
                await asyncio.sleep(delay)
                state = await self.query()
                if matches(field, value, state["controls"]):
                    return state
            raise ValueError(f"Appliance did not confirm {field}")
        frame = setting(self.profile, key, value)
        state = await self.query()
        if state[key] == value:
            return state
        if not idle(self.profile, state):
            raise ValueError("Only adjustable while appliance is idle")
        await self.send(self.session.request(frame))
        # Some modules discard the first business message after a pause. Only
        # retry an idempotent setting after querying its actual state.
        for attempt in range(3):
            await asyncio.sleep(0.55)
            state = await self.query()
            if state[key] == value:
                return state
            if not idle(self.profile, state):
                break
            if attempt == 0:
                await self.send(self.session.request(frame))
        raise ValueError("Appliance setting not confirmed by readback")


async def open_link(
    hass: Any,
    profile: Any,
    address: str,
    *,
    disconnected_callback: Callable[[Any], None] | None = None,
    on_push: Callable[[dict[str, Any]], None] | None = None,
) -> Link:
    """Open and authenticate a BLE GATT link through HA's Bluetooth manager."""
    info = bluetooth.async_last_service_info(hass, address, connectable=True)

    def get_device() -> Any:
        """Apply get device."""
        return bluetooth.async_ble_device_from_address(
            hass,
            address,
            connectable=True,
        )

    device = get_device()
    if not device or not info or match_advertisement(info) != profile:
        raise ConnectionError("Matching COLMO advertisement unavailable")
    if monotonic() - info.time > 90:
        raise ConnectionError("Waiting for a new appliance advertisement")
    kwargs: dict[str, Any] = {
        "max_attempts": 3,
        "ble_device_callback": get_device,
    }
    if disconnected_callback is not None:
        kwargs["disconnected_callback"] = disconnected_callback
    client = await establish_connection(
        BleakClientWithServiceCache,
        device,
        profile.name,
        **kwargs,
    )

    def _require_service() -> None:
        if client.services.get_service(SERVICE) is None:
            raise ValueError("Appliance BLE service absent")

    try:
        _require_service()
        link = Link(client, profile, address, on_push=on_push)
        await client.start_notify(NOTIFY, link.notified)
        await link.handshake()
    except BaseException:
        with suppress(Exception):
            await client.disconnect()
        raise
    else:
        return link


@asynccontextmanager
async def connect(hass: Any, profile: Any, address: str) -> Any:
    """Open a short authenticated proxy session and always disconnect.

    Yields
    ------
    Link
        The authenticated link, valid only within this context.

    """
    link = await open_link(hass, profile, address)
    try:
        yield link
    finally:
        await link.close()
