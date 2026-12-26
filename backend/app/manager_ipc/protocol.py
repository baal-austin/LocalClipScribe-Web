"""Bounded binary framing and strict JSON; no transport or model dependencies."""

import hashlib
import hmac
import json
import struct
from enum import IntEnum
from uuid import UUID

MAGIC = b"LCSIPC2\0"
VERSION = 2
HEADER = struct.Struct("!8sBBQ16s16sI")
MAX_PAYLOAD = 65536
MAX_SEQUENCE = (1 << 64) - 1
ZERO = UUID(int=0)


class Rejected(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class Kind(IntEnum):
    HELLO = 1
    CHALLENGE = 2
    AUTH = 3
    AUTH_OK = 4
    PING = 5
    PONG = 6
    INFER = 7
    INFER_ACCEPTED = 8
    INFER_RESULT = 9
    CANCEL = 10
    CANCELLED = 11
    ERROR = 12
    DRAIN = 13
    SHUTDOWN = 14


def strict_json(raw):
    if len(raw) > MAX_PAYLOAD:
        raise Rejected("OVERSIZE")
    try:
        text = raw.decode("utf-8", errors="strict")
        depth = 0
        quoted = False
        escaped = False
        for char in text:
            if quoted:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    quoted = False
            elif char == '"':
                quoted = True
            elif char in "[{":
                depth += 1
                if depth > 16:
                    raise Rejected("JSON_DEPTH")
            elif char in "]}":
                depth -= 1

        def pairs(items):
            out = {}
            for key, value in items:
                if key in out:
                    raise Rejected("JSON_DUPLICATE_KEY")
                out[key] = value
            return out

        def integer(value):
            if len(value) > 20:
                raise Rejected("JSON_INTEGER")
            result = int(value)
            if not -(1 << 63) <= result < (1 << 63):
                raise Rejected("JSON_INTEGER")
            return result

        def forbidden(value):
            raise Rejected("JSON_NUMBER")

        result = json.loads(
            text,
            object_pairs_hook=pairs,
            parse_int=integer,
            parse_float=forbidden,
            parse_constant=forbidden,
        )
        nodes = [0]

        def check(value, depth=0):
            nodes[0] += 1
            if depth > 16 or nodes[0] > 4096:
                raise Rejected("JSON_COMPLEXITY")
            if isinstance(value, dict):
                if len(value) > 128:
                    raise Rejected("JSON_COMPLEXITY")
                for key, item in value.items():
                    if len(key) > 128 or any(0xD800 <= ord(c) <= 0xDFFF for c in key):
                        raise Rejected("JSON_KEY")
                    check(item, depth + 1)
            elif isinstance(value, list):
                if len(value) > 1024:
                    raise Rejected("JSON_COMPLEXITY")
                for item in value:
                    check(item, depth + 1)
            elif isinstance(value, str) and (
                len(value) > 8192 or any(0xD800 <= ord(c) <= 0xDFFF for c in value)
            ):
                raise Rejected("JSON_STRING")

        check(result)
        if not isinstance(result, dict):
            raise Rejected("JSON_OBJECT")
        return result
    except (UnicodeError, ValueError, RecursionError, OverflowError):
        raise Rejected("INVALID_JSON") from None


def json_bytes(value):
    try:
        raw = json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode(
            "ascii"
        )
    except (ValueError, TypeError, RecursionError):
        raise Rejected("INVALID_JSON") from None
    strict_json(raw)
    return raw


def mac(key, domain, data):
    return hmac.new(key, domain + b"\0" + data, hashlib.sha256).digest()


def encode(kind, sequence, request, generation, payload, key, domain):
    raw = json_bytes(payload)
    try:
        header = HEADER.pack(
            MAGIC,
            VERSION,
            int(Kind(kind)),
            sequence,
            UUID(str(request)).bytes,
            UUID(str(generation)).bytes,
            len(raw),
        )
    except (ValueError, TypeError, struct.error, OverflowError):
        raise Rejected("HEADER") from None
    body = header + raw
    return body + mac(key, domain, body)


def read_wire(pipe, timeout, limit=MAX_PAYLOAD):
    import time

    end = time.monotonic() + timeout
    header = pipe.read_exact(HEADER.size, end)
    magic, version, kind, _seq, _rid, _gen, length = HEADER.unpack(header)
    if magic != MAGIC:
        raise Rejected("MAGIC")
    if version != VERSION:
        raise Rejected("VERSION")
    try:
        Kind(kind)
    except ValueError:
        raise Rejected("TYPE") from None
    if length > min(limit, MAX_PAYLOAD):
        raise Rejected("OVERSIZE")
    return header + pipe.read_exact(length + 32, end)


def decode(wire, key, domain):
    if len(wire) < HEADER.size + 32:
        raise Rejected("INCOMPLETE")
    magic, version, kind, seq, rid, gen, length = HEADER.unpack(wire[: HEADER.size])
    if magic != MAGIC or version != VERSION:
        raise Rejected("VERSION")
    if length > MAX_PAYLOAD or len(wire) != HEADER.size + length + 32:
        raise Rejected("LENGTH")
    try:
        kind = Kind(kind)
    except ValueError:
        raise Rejected("TYPE") from None
    if not hmac.compare_digest(mac(key, domain, wire[:-32]), wire[-32:]):
        raise Rejected("MAC")
    return kind, seq, UUID(bytes=rid), UUID(bytes=gen), strict_json(wire[HEADER.size : -32])
