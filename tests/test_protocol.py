"""Tests for the AMT protocol parsers, encoders and log formatters."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.intelbras import protocol as p
from custom_components.intelbras.isec import isec_to_str


def bitmask(zones: tuple[int, ...]) -> bytes:
    """24-bit little-endian zone bitmask (zones are 1-based)."""
    return sum(1 << (z - 1) for z in zones).to_bytes(3, "little")


def status_bytes(
    *,
    open: tuple[int, ...] = (),
    violated: tuple[int, ...] = (),
    annulled: tuple[int, ...] = (),
    enabled: tuple[int, ...] = (1, 2, 3),
    stay: tuple[int, ...] = (),
    low_battery: tuple[int, ...] = (),
    armed_a: bool = False,
    armed_b: bool = False,
    siren: bool = False,
    pgm: bool = False,
    no_energy: bool = False,
    upstream_push: bool = True,
) -> bytes:
    """A STATUS reply laid out as in protocol.md; the last byte is the proxy's."""
    data = bytearray(54)
    data[0:3] = bitmask(open)
    data[6:9] = bitmask(violated)
    data[12:15] = bitmask(annulled)
    data[20] = 1  # partitioned panel
    data[21] = (1 if armed_a else 0) | (2 if armed_b else 0)
    data[28] = 1 if no_energy else 0
    data[30] = 0b01011
    data[37] = (4 if siren else 0) | (64 if pgm else 0)
    data[38:41] = bitmask(low_battery)
    data[43:46] = bytes([1, 0, 3])
    data[47:50] = bitmask(enabled)
    data[50:53] = bitmask(stay)
    data[53] = 1 if upstream_push else 0
    return bytes(data)


def sync_reply(type: int, names: list[str]) -> bytes:
    """A MESSAGES reply: names at byte 9, 0x00-terminated."""
    body = b"".join(n.encode("latin-1") + b"\x00" for n in names)
    return bytes([0x00, 0xF1, 0, 0, 0, 0, type, p.SYNC_MARKER, 0]) + body


def event_record(index: int, qualifier: int, code: int, zone: int) -> bytes:
    """A 15-byte ring buffer record (BCD date 2026-12-11 15:30:45)."""
    d1, d2, d3 = (int(c) for c in f"{code:03d}")
    rec = bytearray(15)
    rec[1] = index
    rec[2:8] = bytes([0x26, 0x12, 0x11, 0x15, 0x30, 0x45])
    rec[8] = (qualifier << 4) | d1
    rec[9] = ((d2 or 0xA) << 4) | (d3 or 0xA)
    rec[12] = int(f"{zone:02d}", 16) if zone else 0x0A
    return bytes(rec)


def test_parse_status() -> None:
    s = p.parse_status(
        status_bytes(
            open=[1, 24],
            violated=[2],
            annulled=[3],
            stay=[1],
            low_battery=[2],
            armed_a=True,
            armed_b=True,
            siren=True,
            pgm=True,
            no_energy=True,
        )
    )
    assert s["version"] == "1.0.3"
    assert s["partitionedPanel"]
    assert s["partitionAArmed"] and s["partitionBArmed"] and s["sirenTriggered"]
    assert s["pgm"] and s["no_energy"]
    assert s["battery"] == {
        "envoltorio": True,
        "primeiroNivel": True,
        "segundoNivel": False,
        "terceiroNivel": True,
        "envoltorioPisc": False,
    }
    zones = s["zones"]
    assert [i + 1 for i, z in enumerate(zones) if z["enabled"]] == [1, 2, 3]
    assert zones[0]["open"] and zones[23]["open"] and not zones[1]["open"]
    assert zones[1]["violated"] and zones[2]["annulled"]
    assert zones[0]["stay"] and zones[1]["low_battery"]
    assert s["upstream_push"] is None  # only the client knows about the proxy


@pytest.mark.parametrize(
    ("kwargs", "text"),
    [
        ({}, "disarmed"),
        ({"armed_a": True}, "armed_away"),
        ({"armed_b": True}, "armed_stay"),
        ({"siren": True, "armed_a": True}, "triggered"),
        (
            {
                "open": [1, 2, 3],
                "violated": [2],
                "stay": [3],
                "annulled": [1],
                "pgm": True,
                "no_energy": True,
            },
            "disarmed open=[1..3] violated=[2] stay=[3] annulled=[1] pgm=on NO_ENERGY",
        ),
    ],
)
def test_status_to_str(kwargs: dict, text: str) -> None:
    assert p.status_to_str(p.parse_status(status_bytes(**kwargs))) == text


@pytest.mark.parametrize(
    ("nums", "text"),
    [([], "[]"), ([1, 2, 3, 6, 9, 10, 11], "[1..3, 6, 9..11]"), ([5, 4], "[5, 4]")],
)
def test_compact_ranges(nums: list[int], text: str) -> None:
    assert p._compact_ranges(nums) == text


def test_parse_sync() -> None:
    names = ["Sala", "Cozinha", "Garagem"]
    assert p.parse_sync(sync_reply(p.SYNC_ZONE, names)) == (p.SYNC_ZONE, names)
    # Mapped (Portuguese) characters; a full 14-char field ends there and the
    # byte after it (the field separator) is skipped
    data = (
        sync_reply(p.SYNC_NAME, [])
        + bytes([ord("P"), 130, 129, 138, 136])
        + b"ABCDEFGHIJ"
    )
    assert p.parse_sync(data)[1] == ["PêàçúABCDEFGHI"]
    # An unterminated last field loses its last byte (the frame checksum)
    assert p.parse_sync(sync_reply(p.SYNC_NAME, []) + b"Sala\x7f")[1] == ["Sala"]
    with pytest.raises(ValueError):
        p.parse_sync(b"\x00\x00" + bytes(10))


def test_event_record_and_cid() -> None:
    assert p.parse_event_record(event_record(7, 1, 130, 12)) == {
        "timestamp": "2026-12-11T15:30:45",
        "qualifier": 1,
        "code": 130,
        "zone": 12,
        "ring_index": 7,
    }
    assert p.parse_event_record(event_record(0, 3, 401, 0))["zone"] == 0
    assert p.cid_decode(0x14, 0x0A) == (1, 400)


def test_parse_push_event() -> None:
    data = bytearray(28)
    data[7] = 1
    data[8:11] = bytes([1, 3, 0x0A])
    data[13:16] = bytes([0x0A, 1, 2])
    data[16:22] = bytes([11, 12, 26, 15, 30, 5])
    assert p.parse_push_event(bytes(data)) == {
        "timestamp": "2026-12-11T15:30:05",
        "qualifier": 1,
        "code": 130,
        "zone": 12,
        "ring_index": -1,
    }
    assert p.push_event_to_str(bytes(data)) == "burglary zone=12 2026-12-11T15:30:05"
    data[8:11] = bytes([9, 9, 9])
    data[13:16] = bytes([0x0A, 0x0A, 0x0A])
    assert p.push_event_to_str(bytes(data)) == "q=1 code=999 2026-12-11T15:30:05"
    assert p.push_event_to_str(b"\x01\x02") == "01:02"


def test_encoders() -> None:
    assert p.checksum(b"\x01\x02") == 0xFC
    assert p.create_command(0xE9, b"\x01") == bytes(
        [2, 0xE9, 1, p.checksum(bytes([2, 0xE9, 1]))]
    )
    assert p.encrypt(b"\x0f\xf0", 0xFF) == b"\xf0\x0f"
    assert p.my_home_data("1234", 0x5A) == b"\x211234\x5a\x21"
    assert p.null_zone_data([1, 9, 24]) == bytes([0x01, 0x01, 0x80])
    assert p.bcd(0x45) == 45
    mac = bytes.fromhex("aabbccddeeff")
    conn = p.connection_data(mac)
    assert conn[0] == p.TYPE_ANDROID and conn[9:15] == mac
    sync = p.sync_data(p.SYNC_ZONE, b"\x00\x01")
    assert (
        sync[2] == 0xF1 and sync[5] == p.SYNC_ZONE and sync[-1] == p.checksum(sync[:-1])
    )
    assert p.frame_hex(p.PING_COMMAND, b"") == "f7"
    assert p.frame_hex(0xE9, b"\x01") == p.create_command(0xE9, b"\x01").hex(":")


def my_home(command: int, data: bytes = b"") -> bytes:
    return p.my_home_data("1234", command, data)


@pytest.mark.parametrize(
    ("data", "text"),
    [
        (bytes([p.OK]), "OK"),
        (bytes([p.ERR_WRONG_PASSWORD]), "ERR_WRONG_PASSWORD"),
        (bytes([p.ERR_OPEN_ZONE]), "ERR_OPEN_ZONE"),
        (my_home(0x41, b"\x42"), "ARM_STAY"),
        (my_home(0x41, b"\x41"), "ARM"),
        (my_home(0x44), "DISARM"),
        (my_home(0x45, b"\x01"), "PANIC_AUDIBLE"),
        (my_home(0x45, b"\x00"), "PANIC_SILENT"),
        (my_home(0x5A), "STATUS"),
        (my_home(0x50, b"\x4c\x31"), "PGM_ON"),
        (my_home(0x50, b"\x44\x31"), "PGM_OFF"),
        (my_home(0x50, b"\x01"), "PGM: 01"),
        (my_home(0x42, p.null_zone_data([1, 2, 3, 5])), "BYPASS [1..3, 5]"),
        (my_home(0x00, p.sync_data(p.SYNC_ZONE)), "MESSAGES ZONE"),
        (
            my_home(0x00, bytes([0, 0, 0xF1, 0, 4, p.SYNC_FETCH, 0, 0, 5, 0, 6, 0])),
            "MESSAGES [5, 6]",
        ),
        (my_home(0x77, b"\x01"), "0x77: 01"),
        (my_home(0x77), "0x77"),
        (sync_reply(p.SYNC_NAME, ["ANM"]), "SYNC = NAME, MESSAGES = ['ANM']"),
        (bytes([0, 0xF1, 0, 0, 0, 0, p.SYNC_EMPTY]), "MESSAGES: empty"),
        (
            bytes([0, 0xF1, 0, 0, 0, 0, p.SYNC_EVENT, 0, 0, 42]),
            "MESSAGES: cursor pointer=42",
        ),
        (
            bytes([0, 0xF1, 0, 0, 0, 0, p.SYNC_FETCH, 0]) + bytes(30),
            "MESSAGES: 2 events",
        ),
        (status_bytes(), "STATUS: disarmed"),
        (b"\x01\x02", "01:02"),
    ],
)
def test_my_home_to_str(data: bytes, text: str) -> None:
    assert p.my_home_to_str(data) == text


@pytest.mark.parametrize(
    ("command", "data", "text"),
    [
        (p.START_COMMAND, b"", "START"),
        (p.MAC_COMMAND, b"\xaa\xbb", "MAC: aa:bb"),
        (p.MAC_COMMAND, b"", "MAC"),
        (p.VERSION_COMMAND, b"1.0.3", "VERSION: 1.0.3"),
        (p.TIME_COMMAND, b"", "TIME"),
        (p.TIME_COMMAND, b"\x03", "TIME: tz=-3"),
        (
            p.TIME_COMMAND,
            bytes([0x26, 0x12, 0x11, 4, 0x15, 0x30, 0x45]),
            "TIME: 2026-12-11 15:30:45",
        ),
        (p.PING_COMMAND, b"", "PING"),
        (p.PUSH_COMMAND, b"\x01", "PUSH: 01"),
        (p.OK, b"", "OK"),
        (p.XOR_COMMAND, b"", "XOR"),
        (
            p.CONNECTION_COMMAND,
            p.connection_data(bytes.fromhex("aabbccddeeff")),
            "CONNECTION: mac=aa:bb:cc:dd:ee:ff",
        ),
        (p.CONNECTION_COMMAND, b"", "CONNECTION"),
        (p.ISEC, b"\x01", "ISEC: 01"),
        (p.MY_HOME, bytes([p.OK]), "MY_HOME: OK"),
        (p.PROXY_COMMAND, b"\x01\x01", "PROXY: upstream push enabled"),
        (p.PROXY_COMMAND, b"\x01\x00", "PROXY: upstream push disabled"),
        (p.PROXY_COMMAND, b"\x09\x01\x02", "PROXY: 0x09 01:02"),
        (0x99, b"\x01", "0x99: 01"),
        (0x99, b"", "0x99"),
    ],
)
def test_command_to_str(command: int, data: bytes, text: str) -> None:
    assert p.command_to_str(command, data) == text


def isec_frame(cmd: int, payload: bytes, header: bytes = b"\x00\x00\x00\xf1") -> bytes:
    length = len(payload) + 2
    body = header + length.to_bytes(2, "big") + cmd.to_bytes(2, "big") + payload
    return body + bytes([p.checksum(body)])


@pytest.mark.parametrize(
    ("data", "text"),
    [
        (b"\x01\x02", "01:02"),
        (b"\x00" * 4 + b"\x00\x01" + b"\x00\x00\x00", "00:00:00:00:00:01:00:00:00"),
        (isec_frame(0xF0FE, b""), "ACK(0xf0fe)"),
        (isec_frame(0xF0FD, b"\x05\x01"), "NACK(0xf0fd) error=0x05 01"),
        (
            isec_frame(0x1234, b"\xab", header=b"\x01\x02\x03\x04"),
            "cmd(0x1234) ab hdr=01:02:03:04",
        ),
        (isec_frame(0x1234, b"\xab")[:-1] + b"\x00", "cmd(0x1234) ab BAD-CKSUM"),
        (isec_frame(0x1234, b"\xab") + b"\x99", "cmd(0x1234) ab +99"),
    ],
)
def test_isec_to_str(data: bytes, text: str) -> None:
    assert isec_to_str(data) == text


async def read_frame(frame: bytes) -> tuple[int, bytes]:
    reader = asyncio.StreamReader()
    reader.feed_data(frame)
    return await p.read_command(reader)


async def test_read_command_checksums() -> None:
    status = p.create_command(p.MY_HOME, status_bytes())
    assert await read_frame(status) == (p.MY_HOME, status_bytes())
    with pytest.raises(p.ChecksumError):
        await read_frame(status[:-1] + bytes([status[-1] ^ 0xFF]))

    # MESSAGES replies: length one byte short, last byte where the checksum goes
    reply = sync_reply(p.SYNC_NAME, []) + b"ANM"
    frame = bytes([len(reply), p.MY_HOME, *reply[:-1], reply[-1]])
    assert await read_frame(frame) == (p.MY_HOME, reply)


def test_root_error() -> None:
    error = OSError("reset")
    assert p._root_error(ExceptionGroup("tg", [ExceptionGroup("tg", [error])])) is error
    two = ExceptionGroup("tg", [error, TimeoutError()])
    assert p._root_error(two) is two
