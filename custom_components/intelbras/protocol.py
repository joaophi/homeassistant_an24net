# Shared with the proxy, which runs Python 3.13: keep annotations lazy
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from enum import Enum
from typing import TypedDict, cast

from .isec import isec_to_str

_LOGGER = logging.getLogger(__name__)

START_COMMAND = 0x94
MAC_COMMAND = 0xC4
VERSION_COMMAND = 0xC0
TIME_COMMAND = 0x80
PING_COMMAND = 0xF7
PUSH_COMMAND = 0xB4
OK = 0xFE
MY_HOME = 0xE9
ISEC = 0xE7
XOR_COMMAND = 0xFB
CONNECTION_COMMAND = 0xE5
PROXY_COMMAND = 0xF2

# Seconds without any data from the panel before the connection is dropped
READ_IDLE_TIMEOUT = 30
# Seconds to wait before reconnecting after the connection fails or drops
RECONNECT_DELAY = 5

# Proxy subcommands
PROXY_UPSTREAM_PUSH = 0x01

# MY_HOME framing
DELIMITER = 0x21

# Sync type codes
SYNC_COMMAND = 0x00
SYNC_EVENT = 0x30
SYNC_NAME = 0x31
SYNC_USER = 0x32
SYNC_ZONE = 0x33
SYNC_FETCH = 0x39
SYNC_EMPTY = 0xF0

# Sync response marker
SYNC_MARKER = 0xE0

# Connection data constants
ETHERNET = 0x45
TYPE_ANDROID = 0x06

# Connection response codes
CONN_SUCCESS = 0xE6
CONN_NOT_FOUND = 0xE4
CONN_BUSY = 0xE8
CONN_PROXY = 0x0F

# MY_HOME error responses
ERR_WRONG_PASSWORD = 0xE1
ERR_OPEN_ZONE = 0xE4


def arm(*, stay: bool) -> bytes:
    # Stay arm is "arm partition B" (41 42 on the wire), as sent by the official
    # app; the panel then reports only partition B armed. 41 41 50 (partition A
    # + stay modifier) is accepted but arms fully on the ANM 24 Net G2.
    return b"\x42" if stay else b"\x41"


def panic(*, audible: bool) -> bytes:
    return b"\x01" if audible else b"\x00"


def pgm(*, on: bool) -> bytes:
    return b"\x4c\x31" if on else b"\x44\x31"


class MyHomeCommands(Enum):
    ARM = (0x41, arm)
    BYPASS = 0x42
    DISARM = 0x44
    PANIC = (0x45, panic)
    STATUS = 0x5A
    MESSAGES = 0xF1
    PGM = (0x50, pgm)

    def __init__(self, code: int, factory: Callable[..., bytes] = bytes) -> None:
        self.code = code
        self.factory = factory


def _compact_ranges(nums: list[int]) -> str:
    """Format a list of integers with consecutive runs collapsed.

    [1, 2, 3, 6, 9, 10, 11] → "[1..3, 6, 9..11]"
    Uses .. only for 3+ consecutive numbers.
    """
    if not nums:
        return "[]"
    groups: list[list[int]] = [[nums[0]]]
    for n in nums[1:]:
        if n == groups[-1][-1] + 1 or n == groups[-1][-1] - 1:
            groups[-1].append(n)
        else:
            groups.append([n])
    parts = [
        f"{g[0]}..{g[-1]}" if len(g) > 2 else ", ".join(str(x) for x in g)
        for g in groups
    ]
    return f"[{', '.join(parts)}]"


def _sync_type_name(t: int) -> str:
    return {
        SYNC_EVENT: "EVENT",
        SYNC_NAME: "NAME",
        SYNC_USER: "USER",
        SYNC_ZONE: "ZONE",
    }.get(t, f"0x{t:02x}")


def status_to_str(s: Status) -> str:
    parts: list[str] = []
    if s["sirenTriggered"]:
        parts.append("triggered")
    elif s["partitionAArmed"]:
        parts.append("armed_away")
    elif s["partitionBArmed"]:
        parts.append("armed_stay")
    else:
        parts.append("disarmed")
    open_z = [i + 1 for i, z in enumerate(s["zones"]) if z["enabled"] and z["open"]]
    violated_z = [
        i + 1 for i, z in enumerate(s["zones"]) if z["enabled"] and z["violated"]
    ]
    stay_z = [i + 1 for i, z in enumerate(s["zones"]) if z["enabled"] and z["stay"]]
    annulled_z = [
        i + 1 for i, z in enumerate(s["zones"]) if z["enabled"] and z["annulled"]
    ]
    if open_z:
        parts.append(f"open={_compact_ranges(open_z)}")
    if violated_z:
        parts.append(f"violated={_compact_ranges(violated_z)}")
    if stay_z:
        parts.append(f"stay={_compact_ranges(stay_z)}")
    if annulled_z:
        parts.append(f"annulled={_compact_ranges(annulled_z)}")
    if s["pgm"]:
        parts.append("pgm=on")
    if s["no_energy"]:
        parts.append("NO_ENERGY")
    return " ".join(parts)


def my_home_to_str(data: bytes) -> str:
    if data[0] == OK:
        return "OK"
    if data[0] == ERR_WRONG_PASSWORD:
        return "ERR_WRONG_PASSWORD"
    if data[0] == ERR_OPEN_ZONE:
        return "ERR_OPEN_ZONE"
    if data[0] == DELIMITER and data[-1] == DELIMITER:
        command = data[5]
        data = data[6:-1]
        if command == MyHomeCommands.ARM.code and data == MyHomeCommands.ARM.factory(
            stay=True
        ):
            cmd_str = "ARM_STAY"
        elif command == MyHomeCommands.ARM.code:
            cmd_str = "ARM"
        elif command == MyHomeCommands.DISARM.code:
            cmd_str = "DISARM"
        elif (
            command == MyHomeCommands.PANIC.code
            and data == MyHomeCommands.PANIC.factory(audible=True)
        ):
            cmd_str = "PANIC_AUDIBLE"
        elif (
            command == MyHomeCommands.PANIC.code
            and data == MyHomeCommands.PANIC.factory(audible=False)
        ):
            cmd_str = "PANIC_SILENT"
        elif command == MyHomeCommands.STATUS.code:
            cmd_str = "STATUS"
        elif command == MyHomeCommands.PGM.code and data == MyHomeCommands.PGM.factory(
            on=True
        ):
            cmd_str = "PGM_ON"
        elif command == MyHomeCommands.PGM.code and data == MyHomeCommands.PGM.factory(
            on=False
        ):
            cmd_str = "PGM_OFF"
        elif command == MyHomeCommands.PGM.code:
            cmd_str = f"PGM: {data.hex(':')}"
        elif command == MyHomeCommands.BYPASS.code:
            bitmask = int.from_bytes(data[:3], byteorder="little")
            zones = [i + 1 for i in range(24) if bitmask & (1 << i)]
            cmd_str = f"BYPASS {_compact_ranges(zones)}"
        elif (
            command == SYNC_COMMAND
            and len(data) > 5
            and data[2] == MyHomeCommands.MESSAGES.code
        ):
            if data[5] == SYNC_FETCH and len(data) > 7:
                indices = [data[i + 1] for i in range(7, len(data) - 1, 2)]
                cmd_str = f"MESSAGES {_compact_ranges(indices)}"
            else:
                cmd_str = f"MESSAGES {_sync_type_name(data[5])}"
        else:
            cmd_str = f"0x{command:02x}" + (f": {data.hex(':')}" if data else "")
        return cmd_str
    with contextlib.suppress(Exception):
        type, messages = parse_sync(data)
        return f"SYNC = {_sync_type_name(type)}, MESSAGES = {messages}"

    if len(data) > 6 and data[1] == MyHomeCommands.MESSAGES.code:
        if data[6] == SYNC_EMPTY:
            return "MESSAGES: empty"
        if data[6] == SYNC_EVENT and len(data) > 9:
            return f"MESSAGES: cursor pointer={data[9]}"
        if data[6] == SYNC_FETCH and len(data) > 8:
            n = len(data[8:]) // 15
            return f"MESSAGES: {n} events"

    with contextlib.suppress(Exception):
        return f"STATUS: {status_to_str(parse_status(data))}"

    return data.hex(":")


def push_event_to_str(data: bytes) -> str:
    """Decode PUSH payload to human-readable string."""
    with contextlib.suppress(Exception):
        event = parse_push_event(data)
        event_name = CID_EVENT_TYPES.get(
            (event["qualifier"], event["code"]),
            f"q={event['qualifier']} code={event['code']}",
        )
        parts = [event_name]
        if event["zone"]:
            parts.append(f"zone={event['zone']}")
        parts.append(event["timestamp"])
        return " ".join(parts)
    return data.hex(":")


def frame_hex(command: int, data: bytes) -> str:
    """Return the full wire-frame as a hex string."""
    if command in (PING_COMMAND, OK):
        return f"{command:02x}"
    return create_command(command, data).hex(":")


def command_to_str(command: int, data: bytes) -> str:
    if command == START_COMMAND:
        return "START"
    if command == MAC_COMMAND:
        return "MAC" + (f": {data.hex(':')}" if data else "")
    if command == VERSION_COMMAND:
        return "VERSION" + (f": {data.decode('ascii')}" if data else "")
    if command == TIME_COMMAND:
        if not data:
            return "TIME"
        if len(data) == 1:
            return f"TIME: tz={-data[0]}"
        return f"TIME: 20{bcd(data[0]):02d}-{bcd(data[1]):02d}-{bcd(data[2]):02d} {bcd(data[4]):02d}:{bcd(data[5]):02d}:{bcd(data[6]):02d}"
    if command == PING_COMMAND:
        return "PING"
    if command == PUSH_COMMAND:
        return "PUSH" + (f": {push_event_to_str(data)}" if data else "")
    if command == OK:
        return "OK"
    if command == XOR_COMMAND:
        return "XOR"
    if command == CONNECTION_COMMAND:
        mac_str = f": mac={data[9:15].hex(':')}" if len(data) >= 15 else ""
        return "CONNECTION" + mac_str
    if command == ISEC:
        return "ISEC" + (f": {isec_to_str(data)}" if data else "")
    if command == MY_HOME:
        return "MY_HOME" + (f": {my_home_to_str(data)}" if data else "")
    if command == PROXY_COMMAND:
        if data[0] == PROXY_UPSTREAM_PUSH:
            state = "enabled" if data[1] else "disabled"
            return f"PROXY: upstream push {state}"
        return f"PROXY: 0x{data[0]:02x} {data[1:].hex(':')}"
    return f"0x{command:02x}" + (f": {data.hex(':')}" if data else "")


def create_command(command: int, data: bytes = b"") -> bytes:
    data = bytes([len(data) + 1, command, *data])
    return bytes([*data, checksum(data)])


def connection_data(mac: bytes) -> bytes:
    uuid = b""
    token = b""
    return bytes(
        [
            TYPE_ANDROID,
            *uuid.zfill(8),
            *mac,
            checksum(token),
            ETHERNET,
            *b"\x00" * 4,
            0x03,
            0x00,  # LANGUAGE
            *token,
        ]
    )


def encrypt(data: bytes, key: int) -> bytes:
    return bytes([x ^ key for x in data])


class BatteryStatus(TypedDict):
    envoltorio: bool
    primeiroNivel: bool
    segundoNivel: bool
    terceiroNivel: bool
    envoltorioPisc: bool


class ZoneStatus(TypedDict):
    open: bool
    violated: bool
    annulled: bool
    stay: bool
    enabled: bool
    low_battery: bool


class Status(TypedDict):
    version: str
    partitionedPanel: bool
    partitionAArmed: bool
    partitionBArmed: bool
    sirenTriggered: bool
    battery: BatteryStatus
    zones: list[ZoneStatus]
    pgm: bool
    no_energy: bool
    upstream_push: bool | None


def parse_status(data: bytes) -> Status:
    open_zones = int.from_bytes(data[:3], byteorder="little")
    violated_zones = int.from_bytes(data[6:9], byteorder="little")
    annulled_zones = int.from_bytes(data[12:15], byteorder="little")
    stay_zones = int.from_bytes(data[50:53], byteorder="little")
    enabled_zones = int.from_bytes(data[47:50], byteorder="little")
    low_battery = int.from_bytes(data[38:41], byteorder="little")

    return {
        # Firmware version x.y.z at 43-45; byte 19 is always 0 on the G2.
        "version": f"{data[43]}.{data[44]}.{data[45]}",
        "partitionedPanel": bool(data[20] & (1 << 0)),
        "partitionAArmed": bool(data[21] & (1 << 0)),
        "partitionBArmed": bool(data[21] & (1 << 1)),
        "sirenTriggered": bool(data[37] & (1 << 2)),
        "battery": {
            "envoltorio": bool(data[30] & (1 << 0)),
            "primeiroNivel": bool(data[30] & (1 << 1)),
            "segundoNivel": bool(data[30] & (1 << 2)),
            "terceiroNivel": bool(data[30] & (1 << 3)),
            "envoltorioPisc": bool(data[30] & (1 << 4)),
        },
        "zones": [
            {
                "open": bool(open_zones & (1 << i)),
                "violated": bool(violated_zones & (1 << i)),
                "annulled": bool(annulled_zones & (1 << i)),
                "stay": bool(stay_zones & (1 << i)),
                "enabled": bool(enabled_zones & (1 << i)),
                "low_battery": bool(low_battery & (1 << i)),
            }
            for i in range(24)
        ],
        "pgm": bool(data[37] & (1 << 6)),
        "no_energy": bool(data[28] & (1 << 0)),
        "upstream_push": None,
    }


CHAR_MAP = {
    126: 226,
    127: 227,
    128: 225,
    129: 224,
    130: 234,
    131: 233,
    132: 237,
    133: 244,
    134: 243,
    135: 245,
    136: 250,
    137: 252,
    138: 231,
    139: 193,
    140: 192,
    141: 195,
    142: 194,
    143: 201,
    144: 202,
    145: 205,
    146: 211,
    147: 212,
    148: 213,
    149: 218,
    150: 220,
    151: 199,
    158: 176,
    159: 185,
    160: 178,
    161: 179,
}


def parse_char(char: int) -> str:
    return chr(CHAR_MAP.get(char, char))


def parse_sync(data: bytes) -> tuple[int, list[str]]:
    if data[1] != MyHomeCommands.MESSAGES.code or data[7] != SYNC_MARKER:
        raise ValueError("Invalid sync data")
    type = data[6]
    result: list[str] = []
    buffer = ""
    idx = 9
    while idx < len(data):
        if data[idx] == 0x00 or len(buffer) >= 14:
            result.append(buffer.strip())
            buffer = ""
        else:
            buffer += parse_char(data[idx])
        idx += 1

    if buffer:
        result.append(buffer[:-1].strip())

    return type, result


def my_home_data(password: str, command: int, data: bytes = b"") -> bytes:
    return bytes([DELIMITER, *map(ord, password), command, *data, DELIMITER])


def null_zone_data(zones: list[int]) -> bytes:
    data = [0] * 3
    for i in zones:
        x = i - 1
        data[x // 8] |= 1 << (x % 8)
    return bytes(data)


def bcd(b: int) -> int:
    """Decode BCD byte."""
    return (b >> 4) * 10 + (b & 0x0F)


def cid_decode(b8: int, b9: int) -> tuple[int, int]:
    """Decode Contact ID qualifier and event code.

    Returns (qualifier, code). qualifier: 1=event/trouble, 3=restore.
    """
    q = b8 >> 4
    d1 = b8 & 0x0F
    d2 = (b9 >> 4) if (b9 >> 4) != 0xA else 0
    d3 = (b9 & 0x0F) if (b9 & 0x0F) != 0xA else 0
    return q, d1 * 100 + d2 * 10 + d3


CID_EVENT_TYPES: dict[tuple[int, int], str] = {
    (1, 130): "burglary",
    (3, 130): "burglary_restore",
    (1, 147): "rf_supervision_failure",
    (3, 147): "rf_supervision_restore",
    (1, 301): "power_failure",
    (3, 301): "power_restore",
    (1, 302): "system_battery_low",
    (3, 302): "system_battery_restore",
    (1, 384): "low_battery",
    (3, 384): "battery_restore",
    (1, 401): "disarm",
    (3, 401): "arm",
    (3, 456): "arm_stay",  # partial arm
    (1, 422): "pgm_activate",
    (3, 422): "pgm_deactivate",
}

ZONE_EVENT_TYPES = [
    "burglary",
    "burglary_restore",
    "rf_supervision_failure",
    "rf_supervision_restore",
    "low_battery",
    "battery_restore",
]

SYSTEM_EVENT_TYPES = [
    "power_failure",
    "power_restore",
    "system_battery_low",
    "system_battery_restore",
    "arm",
    "arm_stay",
    "disarm",
]


class EventRecord(TypedDict):
    timestamp: str
    qualifier: int
    code: int
    zone: int
    ring_index: int


def parse_event_record(rec: bytes) -> EventRecord:
    """Parse a 15-byte event record from the ring buffer."""
    q, code = cid_decode(rec[8], rec[9])
    return {
        "timestamp": (
            f"20{bcd(rec[2]):02d}-{bcd(rec[3]):02d}-{bcd(rec[4]):02d}"
            f"T{bcd(rec[5]):02d}:{bcd(rec[6]):02d}:{bcd(rec[7]):02d}"
        ),
        "qualifier": q,
        "code": code,
        "zone": bcd(rec[12]) if rec[12] != 0x0A else 0,
        "ring_index": rec[1],
    }


def parse_push_event(data: bytes) -> EventRecord:
    """Parse a PUSH_COMMAND (0xB4) payload.

    Format: [header] [account*4] [msg_type*2] [qualifier] [code*3]
            [group*2] [zone*3] [timestamp*6] [timestamp*6]
    Each CID field is one byte per digit (0x0A = 0).
    Timestamp is plain integers: day, month, year, hour, minute, second.
    """
    qualifier = data[7]
    d1 = data[8]
    d2 = data[9] if data[9] != 0x0A else 0
    d3 = data[10] if data[10] != 0x0A else 0
    code = d1 * 100 + d2 * 10 + d3

    z1 = data[13] if data[13] != 0x0A else 0
    z2 = data[14] if data[14] != 0x0A else 0
    z3 = data[15] if data[15] != 0x0A else 0
    zone = z1 * 100 + z2 * 10 + z3

    day, month, year = data[16], data[17], data[18]
    hour, minute, second = data[19], data[20], data[21]

    return {
        "timestamp": f"20{year:02d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}",
        "qualifier": qualifier,
        "code": code,
        "zone": zone,
        "ring_index": -1,
    }


def sync_data(type: int, indexes: bytes = b"\x00") -> bytes:
    data = bytes(
        [
            0x00,
            0x00,
            MyHomeCommands.MESSAGES.code,  # COMANDO_MENSAGENS
            0x00,
            len(indexes) + 2,
            type,
            SYNC_MARKER,
            *indexes,
        ]
    )
    return bytes([*data, checksum(data)])


def checksum(data: bytes) -> int:
    result = 0
    for byte in data:
        result ^= byte
    return result ^ 0xFF


class AMTError(Exception):
    """Base class for errors from the panel or the connection to it."""


class PanelNotConnectedError(AMTError):
    """The server has no connection from the panel."""


class PanelBusyError(AMTError):
    """Another client is already connected to the panel."""


class ConnectionFailedError(AMTError):
    """The server refused the connection for another reason."""


class ChecksumError(AMTError):
    def __init__(self, data: bytes, expected: int) -> None:
        self.data = data
        self.checksum = expected
        super().__init__(f"Invalid checksum: {data.hex(':')} != {expected:02x}")


async def read_command(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    [length] = await reader.readexactly(1)

    if length == PING_COMMAND:
        return PING_COMMAND, b""
    if length == OK:
        return OK, b""

    data = await reader.readexactly(length)
    [checksum_] = await reader.readexactly(1)
    if checksum_ != checksum(bytes([length, *data])):
        # The panel's MESSAGES replies (payload 00:f1:...) carry a length one
        # byte short, so the last data byte arrives where the checksum goes.
        # Keep those; any other reply with a bad checksum is corrupt.
        if data[0] == MY_HOME and data[1:3] == bytes(
            [SYNC_COMMAND, MyHomeCommands.MESSAGES.code]
        ):
            return data[0], bytes([*data[1:], checksum_])
        raise ChecksumError(bytes([length, *data]), checksum_)

    return data[0], data[1:]


async def send_command(
    writer: asyncio.StreamWriter,
    command: int,
    data: bytes = b"",
    key: int | None = None,
):
    if command in (PING_COMMAND, OK):
        data = bytes([command])
    else:
        data = create_command(command, data)

    if key is not None:
        data = encrypt(data, key)

    writer.write(data)
    await writer.drain()


class OpenZoneError(AMTError): ...


class WrongPasswordError(AMTError): ...


class ConnectionLostError(AMTError):
    """The connection dropped before the panel answered."""


def _root_error(ex: Exception) -> Exception:
    """Unwrap a TaskGroup's one-error group to the error that ended it."""
    if not isinstance(ex, ExceptionGroup):
        return ex
    group = cast("ExceptionGroup[Exception]", ex)
    if len(group.exceptions) != 1:
        return group
    return _root_error(group.exceptions[0])


# What a lost or failed connection to the panel can raise
CONNECTION_ERRORS = (AMTError, OSError, TimeoutError, EOFError)


class ClientAMT:
    def __init__(self, host: str, port: int, mac: str, pin: str) -> None:
        self.host = host
        self.port = port
        self.mac = bytes.fromhex(mac.replace(":", ""))
        self.pin = pin
        self._send = asyncio.Queue[tuple[int, bytes, asyncio.Future[None]]]()
        # One queue per request waiting for a reply; gets the error instead
        # when the connection drops
        self._receive: list[asyncio.Queue[tuple[int, bytes] | AMTError]] = []
        self._request_lock = asyncio.Lock()
        self.is_proxy = False
        # Called when PUSH_COMMAND (0xB4) is received from the panel.
        # Set by the coordinator to parse Contact ID events and dispatch them.
        self.on_push: Callable[[bytes], None] | None = None

    async def run(self) -> None:
        async def read(reader: asyncio.StreamReader) -> None:
            while True:
                # The coordinator polls every few seconds, so a long silence
                # means the connection is dead (e.g. half-open after a network
                # drop). Raise so the TaskGroup exits and we reconnect.
                async with asyncio.timeout(READ_IDLE_TIMEOUT):
                    command, data = await read_command(reader)
                if command == PUSH_COMMAND and self.on_push is not None:
                    self.on_push(data)
                for queue in self._receive:
                    with contextlib.suppress(asyncio.QueueFull):
                        queue.put_nowait((command, data))

        async def write(writer: asyncio.StreamWriter) -> None:
            while True:
                command, data, future = await self._send.get()
                if future.done():
                    # Request already timed out/cancelled; don't send stale commands.
                    continue
                try:
                    await send_command(writer, command, data)
                    if not future.done():
                        future.set_result(None)
                except Exception as ex:
                    if not future.done():
                        future.set_exception(ex)
                    raise

        while True:
            writer: asyncio.StreamWriter | None = None
            try:
                async with asyncio.timeout(10):
                    reader, writer = await asyncio.open_connection(self.host, self.port)

                    await send_command(writer, XOR_COMMAND)
                    key, _ = await read_command(reader)

                    data = connection_data(self.mac)
                    await send_command(writer, CONNECTION_COMMAND, data, key)

                    [result] = await reader.readexactly(1)
                    if result in (CONN_NOT_FOUND, 0xFD):
                        raise PanelNotConnectedError("Central não conectada")
                    if result == CONN_BUSY:
                        raise PanelBusyError("Outro dispositivo conectado")
                    if result != CONN_SUCCESS:
                        raise ConnectionFailedError("Erro")

                    [flags] = await reader.readexactly(1)
                    self.is_proxy = flags == CONN_PROXY

                async with asyncio.TaskGroup() as tg:
                    tg.create_task(read(reader))
                    tg.create_task(write(writer))
            except Exception as ex:
                # Any failure: fail pending requests, then reconnect below
                ex = _root_error(ex)
                _LOGGER.debug(
                    "Connection to %s:%s lost, reconnecting in %s s",
                    self.host,
                    self.port,
                    RECONNECT_DELAY,
                    exc_info=True,
                )
                while not self._send.empty():
                    _, _, future = self._send.get_nowait()
                    if not future.done():
                        future.set_exception(ex)
                # Requests already sent will never get their reply
                for queue in self._receive:
                    if queue.full():
                        queue.get_nowait()
                    queue.put_nowait(ConnectionLostError(f"Connection lost: {ex!r}"))
            finally:
                if writer is not None:
                    writer.close()
                    with contextlib.suppress(Exception):
                        await writer.wait_closed()
            await asyncio.sleep(RECONNECT_DELAY)

    async def _request(self, command: int, data: bytes = b"") -> bytes:
        async with self._request_lock:
            queue = asyncio.Queue[tuple[int, bytes] | AMTError](maxsize=16)
            self._receive.append(queue)
            try:
                future = asyncio.Future[None]()
                self._send.put_nowait(
                    (
                        command,
                        data,
                        future,
                    )
                )
                async with asyncio.timeout(10):
                    await future
                    while True:
                        item = await queue.get()
                        if isinstance(item, AMTError):
                            raise item
                        _command, _data = item
                        if _command == command:
                            return _data
            finally:
                self._receive.remove(queue)

    async def arm(self, password: str, *, stay: bool = False) -> None:
        data = await self._request(
            MY_HOME,
            my_home_data(
                password, MyHomeCommands.ARM.code, MyHomeCommands.ARM.factory(stay=stay)
            ),
        )
        if data == bytes([ERR_WRONG_PASSWORD]):
            raise WrongPasswordError
        if data == bytes([ERR_OPEN_ZONE]):
            raise OpenZoneError

    async def disarm(self, password: str) -> None:
        data = await self._request(
            MY_HOME,
            my_home_data(
                password, MyHomeCommands.DISARM.code, MyHomeCommands.DISARM.factory()
            ),
        )
        if data == bytes([ERR_WRONG_PASSWORD]):
            raise WrongPasswordError

    async def panic(self, password: str, *, silent: bool = False) -> None:
        data = await self._request(
            MY_HOME,
            my_home_data(
                password,
                MyHomeCommands.PANIC.code,
                MyHomeCommands.PANIC.factory(audible=not silent),
            ),
        )
        if data == bytes([ERR_WRONG_PASSWORD]):
            raise WrongPasswordError

    async def pgm(self, *, on: bool = True) -> None:
        await self._request(
            MY_HOME,
            my_home_data(
                self.pin, MyHomeCommands.PGM.code, MyHomeCommands.PGM.factory(on=on)
            ),
        )

    async def bypass(self, zones: list[int]) -> None:
        await self._request(
            MY_HOME,
            my_home_data(self.pin, MyHomeCommands.BYPASS.code, null_zone_data(zones)),
        )

    async def sync(self, type: int, indexes: bytes = bytes([0x00])) -> list[str]:
        data = await self._request(
            MY_HOME, my_home_data(self.pin, SYNC_COMMAND, sync_data(type, indexes))
        )
        return parse_sync(data)[1]

    async def set_upstream_push(self, *, enabled: bool) -> None:
        """Send upstream push enable/disable command to the proxy server."""
        future = asyncio.Future[None]()
        self._send.put_nowait(
            (
                PROXY_COMMAND,
                bytes([PROXY_UPSTREAM_PUSH, 0x01 if enabled else 0x00]),
                future,
            )
        )
        await future

    async def status(self) -> Status:
        data = await self._request(
            MY_HOME,
            my_home_data(
                self.pin, MyHomeCommands.STATUS.code, MyHomeCommands.STATUS.factory()
            ),
        )
        status = parse_status(data)
        if self.is_proxy:
            status["upstream_push"] = bool(data[-1])
        return status

    async def get_event_pointer(self) -> int:
        """Get event log write pointer (0–127) in the 128-entry ring buffer."""
        payload = bytes(
            [
                0x00,
                0x00,
                MyHomeCommands.MESSAGES.code,
                0x00,
                0x03,
                SYNC_EVENT,
                0x03,
                0x00,
            ]
        )
        payload = bytes([*payload, checksum(payload)])
        data = await self._request(
            MY_HOME, my_home_data(self.pin, SYNC_COMMAND, payload)
        )
        return data[9]

    async def fetch_events(self) -> list[EventRecord]:
        """Fetch all events from the ring buffer (newest first)."""
        pointer = await self.get_event_pointer()

        indices: list[int] = []
        pos = (pointer - 1) % 128
        for _ in range(128):
            indices.append(pos)
            pos = (pos - 1) % 128

        events: list[EventRecord] = []
        for batch_start in range(0, len(indices), 10):
            batch = indices[batch_start : batch_start + 10]
            index_bytes: list[int] = []
            for idx in batch:
                index_bytes.extend([0x00, idx])
            payload = bytes(
                [
                    0x00,
                    0x00,
                    MyHomeCommands.MESSAGES.code,
                    0x00,
                    len(index_bytes) + 2,
                    SYNC_FETCH,
                    0x00,
                    *index_bytes,
                ]
            )
            payload = bytes([*payload, checksum(payload)])

            data = await self._request(
                MY_HOME, my_home_data(self.pin, SYNC_COMMAND, payload)
            )

            if len(data) > 6 and data[6] == SYNC_EMPTY:
                continue

            event_data = data[8:]
            for i in range(len(batch)):
                offset = i * 15
                if offset + 15 > len(event_data):
                    break
                events.append(parse_event_record(event_data[offset : offset + 15]))

        return events
