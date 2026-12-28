# cddap.py
# CDDAP - Coordinated Deadline-Driven Action Protocol (version 1)
#
# This file has everything that the server and the client share:
#   1. the constants (version, message types, flags, sizes)
#   2. encode_packet()  -> builds header + payload
#   3. decode_packet()  -> checks a packet and splits it into header fields + payload
#   4. small helpers for time

import struct
import sys
import time

# ----------------------------------------------------------------------
# 1. Constants
# ----------------------------------------------------------------------
VERSION = 1

# Header (18 bytes, network byte order "!"):
#   B  version (high 4 bits) + message type (low 4 bits)   1 byte
#   B  flags                                               1 byte
#   H  client id (0 = server)                              2 bytes
#   I  sequence number                                     4 bytes
#   B  action command                                      1 byte
#   B  payload length                                      1 byte
#   Q  timestamp (microseconds, sender clock)              8 bytes
HEADER_FORMAT = "!BBHIBBQ"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)  # = 18
MAX_PAYLOAD = 255
BUFFER_SIZE = 2048

# Message types
INIT = 0
INIT_ACK = 1
SYNC_REQ = 2
SYNC_RESP = 3
EXECUTE_AT = 4
ACTION_CONFIRM = 5
DATA = 6
ACK = 7
ERROR = 8

MSG_NAMES = [
    "INIT",
    "INIT_ACK",
    "SYNC_REQ",
    "SYNC_RESP",
    "EXECUTE_AT",
    "ACTION_CONFIRM",
    "DATA",
    "ACK",
    "ERROR",
]

# Action commands
ACTION_NONE = 0
ACTION_BREACH = 1
ACTION_ABORT = 2  # reserved, the client ignores it for now
ACTION_NAMES = ["NONE", "BREACH", "ABORT"]

# Flags
FLAG_RETRANSMIT = 1  # bit 0: this packet is sent again
FLAG_MISSED = 2  # bit 1: ACTION_CONFIRM only, the command was not executed

# Error codes (payload of an ERROR packet)
ERR_MALFORMED = 1
ERR_NOT_INITIALIZED = 2
ERR_UNSUPPORTED = 3

# Payload formats
INIT_ACK_FORMAT = "!I"  # session id
SYNC_REQ_FORMAT = "!I"  # client's last RTT in microseconds
SYNC_RESP_FORMAT = "!QQH"  # t1 echo, t2, next sync interval (ms)
EXECUTE_AT_FORMAT = "!Q"  # target time in server clock (us)
ACTION_CONFIRM_FORMAT = "!QQq"  # exec time (server clock), target echo, offset (us)

# Payload size of each message type (INIT and DATA carry text of any length)
PAYLOAD_SIZES = {
    INIT_ACK: struct.calcsize(INIT_ACK_FORMAT),
    SYNC_REQ: struct.calcsize(SYNC_REQ_FORMAT),
    SYNC_RESP: struct.calcsize(SYNC_RESP_FORMAT),
    EXECUTE_AT: struct.calcsize(EXECUTE_AT_FORMAT),
    ACTION_CONFIRM: struct.calcsize(ACTION_CONFIRM_FORMAT),
    ACK: 0,
    ERROR: 1,
}

IS_WINDOWS = sys.platform.startswith("win")


# ----------------------------------------------------------------------
# 2. Encode a packet
# ----------------------------------------------------------------------
def encode_packet(
    msg_type, client_id, seq, timestamp, action=ACTION_NONE, flags=0, payload=b""
):
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("payload is too big")

    first_byte = (VERSION << 4) | msg_type
    header = struct.pack(
        HEADER_FORMAT,
        first_byte,
        flags,
        client_id,
        seq,
        action,
        len(payload),
        timestamp,
    )
    return header + payload


# ----------------------------------------------------------------------
# 3. Decode a packet
# ----------------------------------------------------------------------
def decode_packet(packet):
    if len(packet) < HEADER_SIZE:
        raise ValueError("packet is shorter than the header")

    header = packet[:HEADER_SIZE]
    first_byte, flags, client_id, seq, action, payload_len, timestamp = struct.unpack(
        HEADER_FORMAT, header
    )

    version = first_byte >> 4
    msg_type = first_byte & 0x0F

    if version != VERSION:
        raise ValueError("wrong version")
    if msg_type >= len(MSG_NAMES):
        raise ValueError("unknown message type")
    if action >= len(ACTION_NAMES):
        raise ValueError("unknown action")

    payload = packet[HEADER_SIZE:]
    if len(payload) != payload_len:
        raise ValueError("payload length does not match the header")
    if msg_type in PAYLOAD_SIZES and payload_len != PAYLOAD_SIZES[msg_type]:
        raise ValueError("wrong payload size for this message type")

    return {
        "type": msg_type,
        "flags": flags,
        "client_id": client_id,
        "seq": seq,
        "action": action,
        "timestamp": timestamp,
        "payload": payload,
    }


# ----------------------------------------------------------------------
# 4. Time helpers
# ----------------------------------------------------------------------
def now_us(skew_us=0):
    # Current time in microseconds. skew_us makes a client clock wrong on purpose.
    return time.time_ns() // 1000 + skew_us


def sleep_until(target_us, skew_us=0):
    # Wait until our clock reaches target_us.
    # time.sleep() is not exact (about 1 ms on Linux, 15 ms on Windows), so we sleep
    # most of the time and then busy-wait for the last few milliseconds.
    if IS_WINDOWS:
        spin_us = 20000
    else:
        spin_us = 3000

    while True:
        left = target_us - now_us(skew_us)
        if left <= 0:
            return now_us(skew_us)
        if left > spin_us:
            time.sleep((left - spin_us) / 1000000)


def packet_info(packet):
    # Short text about a packet, used in the CSV logs.
    try:
        p = decode_packet(packet)
        return (
            MSG_NAMES[p["type"]],
            p["client_id"],
            p["seq"],
            p["timestamp"],
            p["flags"],
            ACTION_NAMES[p["action"]],
        )
    except ValueError:
        return "INVALID", "", "", "", "", ""
