"""ClientAMT tests against a fake panel server on localhost."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from unittest.mock import patch

import pytest

from custom_components.intelbras import protocol as p

from .test_protocol import event_record, status_bytes, sync_reply

# A real TCP server on 127.0.0.1 (the only host HA's test plugin allows)
pytestmark = pytest.mark.usefixtures("socket_enabled")

MAC = "aa:bb:cc:dd:ee:ff"
PIN = "1234"


class FakePanel:
    """Speaks the server side of the AMT protocol, one reply per request."""

    def __init__(self) -> None:
        self.key = 0x00
        self.result = p.CONN_SUCCESS
        self.flags = p.CONN_PROXY
        self.connections = 0
        self.connection_data: bytes = b""
        self.requests: list[tuple[int, bytes]] = []  # (MY_HOME inner command, payload)
        self.proxy_commands: list[bytes] = []
        self.errors: dict[int, int] = {}  # inner command -> error reply byte
        self.pointer = 3  # event log write pointer: records 0..2 exist
        self.writer: asyncio.StreamWriter | None = None
        self.silent = False  # read requests but never answer
        self.connected = asyncio.Event()

    async def handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.connections += 1
        self.writer = writer
        try:
            await p.read_command(reader)  # XOR
            writer.write(p.create_command(self.key))
            # CONNECTION, encrypted with the key
            [length] = p.encrypt(await reader.readexactly(1), self.key)
            frame = p.encrypt(await reader.readexactly(length + 1), self.key)
            self.connection_data = frame[1:-1]
            writer.write(bytes([self.result]))
            if self.result != p.CONN_SUCCESS:
                return
            writer.write(bytes([self.flags]))
            self.connected.set()
            while True:
                command, data = await p.read_command(reader)
                if command == p.PROXY_COMMAND:
                    self.proxy_commands.append(data)
                    continue
                inner, payload = data[1 + len(PIN)], data[2 + len(PIN) : -1]
                self.requests.append((inner, payload))
                if not self.silent:
                    writer.write(
                        p.create_command(p.MY_HOME, self.reply(inner, payload))
                    )
        except asyncio.IncompleteReadError, ConnectionResetError:
            pass
        finally:
            writer.close()

    def reply(self, inner: int, payload: bytes) -> bytes:
        if inner in self.errors:
            return bytes([self.errors[inner]])
        if inner == p.MyHomeCommands.STATUS.code:
            return status_bytes()
        if inner != p.SYNC_COMMAND:
            return bytes([p.OK])
        sync_type = payload[5]
        if sync_type == p.SYNC_NAME:
            return sync_reply(p.SYNC_NAME, ["ANM 24 NET"])
        if sync_type == p.SYNC_ZONE:
            return sync_reply(p.SYNC_ZONE, [f"Zona {i}" for i in payload[7:-1]])
        if sync_type == p.SYNC_EVENT:
            return bytes([0, 0xF1, 0, 0, 0, 0, p.SYNC_EVENT, 0, 0, self.pointer])
        # SYNC_FETCH: (0x00, index) pairs
        indexes = payload[8:-1:2]
        records = [event_record(i, 1, 130, i + 1) for i in indexes if i < self.pointer]
        if not records:
            return bytes([0, 0xF1, 0, 0, 0, 0, p.SYNC_EMPTY])
        return bytes([0, 0xF1, 0, 0, 0, 0, p.SYNC_FETCH, 0]) + b"".join(records)

    def send(self, data: bytes) -> None:
        assert self.writer is not None
        self.writer.write(data)


@pytest.fixture
async def panel() -> AsyncGenerator[FakePanel]:
    fake = FakePanel()
    server = await asyncio.start_server(fake.handle, "127.0.0.1", 0)
    fake.port = server.sockets[0].getsockname()[1]  # type: ignore[attr-defined]
    yield fake
    server.close()
    await server.wait_closed()


@pytest.fixture
async def client(panel: FakePanel) -> AsyncGenerator[p.ClientAMT]:
    amt = p.ClientAMT("127.0.0.1", panel.port, MAC, PIN)  # type: ignore[attr-defined]
    with patch.object(p, "RECONNECT_DELAY", 0.01):
        task = asyncio.create_task(amt.run())
        yield amt
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def wait_for(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.01)


async def test_status_through_proxy(panel: FakePanel, client: p.ClientAMT) -> None:
    status = await client.status()
    assert client.is_proxy
    assert status["upstream_push"] is True
    assert [i + 1 for i, z in enumerate(status["zones"]) if z["enabled"]] == [1, 2, 3]
    assert panel.connection_data[9:15] == bytes.fromhex(MAC.replace(":", ""))


async def test_direct_and_encrypted(panel: FakePanel, client: p.ClientAMT) -> None:
    """Straight to the cloud: XOR key in use, no proxy flag."""
    panel.key = 0x5A
    panel.flags = 0x0E
    # The fixture's client already connected with key 0; force a reconnect
    await wait_for(panel.connected.is_set)
    panel.connected.clear()
    panel.writer.close()  # type: ignore[union-attr]
    await wait_for(panel.connected.is_set)
    status = await client.status()
    assert not client.is_proxy
    assert status["upstream_push"] is None
    assert panel.connection_data[9:15] == bytes.fromhex(MAC.replace(":", ""))


async def test_actions(panel: FakePanel, client: p.ClientAMT) -> None:
    await client.arm(PIN)
    await client.arm(PIN, stay=True)
    await client.disarm(PIN)
    await client.panic(PIN)
    await client.pgm(on=True)
    await client.bypass([1, 9])
    assert panel.requests == [
        (0x41, b"\x41"),
        (0x41, b"\x42"),
        (0x44, b""),
        (0x45, b"\x01"),
        (0x50, b"\x4c\x31"),
        (0x42, bytes([1, 1, 0])),
    ]
    await client.set_upstream_push(enabled=False)
    await wait_for(lambda: panel.proxy_commands == [bytes([p.PROXY_UPSTREAM_PUSH, 0])])


@pytest.mark.parametrize(
    ("method", "error", "exception"),
    [
        ("arm", p.ERR_WRONG_PASSWORD, p.WrongPasswordError),
        ("arm", p.ERR_OPEN_ZONE, p.OpenZoneError),
        ("disarm", p.ERR_WRONG_PASSWORD, p.WrongPasswordError),
        ("panic", p.ERR_WRONG_PASSWORD, p.WrongPasswordError),
    ],
)
async def test_action_errors(
    panel: FakePanel, client: p.ClientAMT, method: str, error: int, exception: type
) -> None:
    code = {"arm": 0x41, "disarm": 0x44, "panic": 0x45}[method]
    panel.errors[code] = error
    with pytest.raises(exception):
        await getattr(client, method)(PIN)


async def test_sync_and_events(panel: FakePanel, client: p.ClientAMT) -> None:
    assert await client.sync(p.SYNC_NAME) == ["ANM 24 NET"]
    assert await client.sync(p.SYNC_ZONE, bytes([0, 1])) == ["Zona 0", "Zona 1"]

    events = await client.fetch_events()
    assert [e["ring_index"] for e in events] == [2, 1, 0]  # newest first
    assert events[0]["zone"] == 3
    # 13 batches of 10 indexes, after the pointer request
    assert len(panel.requests) == 2 + 1 + 13


async def test_sync_reply_with_bad_checksum(
    panel: FakePanel, client: p.ClientAMT
) -> None:
    """MESSAGES replies can arrive with a wrong checksum: keep them.

    The last name has no terminator, so its last byte is the checksum, which
    parse_sync drops.
    """
    await wait_for(panel.connected.is_set)
    panel.silent = True
    task = asyncio.create_task(client.sync(p.SYNC_NAME))
    await wait_for(lambda: bool(panel.requests))
    frame = bytearray(p.create_command(p.MY_HOME, sync_reply(p.SYNC_NAME, []) + b"ANM"))
    frame[-1] ^= 0xFF
    panel.send(bytes(frame))
    assert await task == ["ANM"]


async def test_push_and_ping(panel: FakePanel, client: p.ClientAMT) -> None:
    pushed: list[bytes] = []
    client.on_push = pushed.append
    await wait_for(panel.connected.is_set)
    panel.send(bytes([p.PING_COMMAND]))
    panel.send(bytes([p.OK]))
    panel.send(p.create_command(p.PUSH_COMMAND, b"\x01\x02"))
    await wait_for(lambda: pushed == [b"\x01\x02"])


@pytest.mark.parametrize(
    ("result", "exception"),
    [
        (p.CONN_NOT_FOUND, p.PanelNotConnectedError),
        (0xFD, p.PanelNotConnectedError),
        (p.CONN_BUSY, p.PanelBusyError),
        (0x00, p.ConnectionFailedError),
    ],
)
async def test_handshake_refused(
    panel: FakePanel, client: p.ClientAMT, result: int, exception: type
) -> None:
    """Requests fail with the reason, while the client keeps retrying."""
    panel.result = result
    with pytest.raises(exception):
        await client.status()


async def test_corrupt_frame_reconnects(panel: FakePanel, client: p.ClientAMT) -> None:
    """A frame with a bad checksum drops the connection; the client reconnects."""
    await wait_for(panel.connected.is_set)
    panel.connected.clear()
    frame = bytearray(p.create_command(p.PUSH_COMMAND, b"\x01\x02"))
    frame[-1] ^= 0xFF
    panel.send(bytes(frame))

    await wait_for(panel.connected.is_set)
    assert panel.connections == 2
    assert (await client.status())["version"] == "1.0.3"


async def test_idle_connection_is_dropped(
    panel: FakePanel, client: p.ClientAMT
) -> None:
    """No data for READ_IDLE_TIMEOUT: reconnect (catches half-open sockets)."""
    await wait_for(panel.connected.is_set)
    with patch.object(p, "READ_IDLE_TIMEOUT", 0.05):
        # The current read started with the old timeout: reconnect once first
        panel.writer.close()  # type: ignore[union-attr]
        await wait_for(lambda: panel.connections >= 3)


async def test_corrupt_status_is_rejected(
    panel: FakePanel, client: p.ClientAMT
) -> None:
    """A STATUS reply with a bad checksum is not mistaken for a MESSAGES reply.

    With zones 1-8 closed it starts with 0x00, like a MESSAGES reply does.
    """
    await wait_for(panel.connected.is_set)
    panel.silent = True
    task = asyncio.create_task(client.status())
    await wait_for(lambda: bool(panel.requests))
    frame = bytearray(p.create_command(p.MY_HOME, status_bytes()))
    assert frame[2] == 0x00
    frame[-1] ^= 0xFF
    panel.send(bytes(frame))
    async with asyncio.timeout(1):
        with pytest.raises(p.ConnectionLostError):
            await task


async def test_request_fails_when_connection_drops(
    panel: FakePanel, client: p.ClientAMT
) -> None:
    """A request already sent fails right away, not after the 10 s timeout."""
    await wait_for(panel.connected.is_set)
    panel.silent = True
    task = asyncio.create_task(client.status())
    await wait_for(lambda: bool(panel.requests))
    panel.writer.close()  # type: ignore[union-attr]
    async with asyncio.timeout(1):
        with pytest.raises(p.ConnectionLostError, match="IncompleteReadError"):
            await task
