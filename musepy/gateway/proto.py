"""精简的数据编解码：只实现 Muse 通道用到的字段读写，不依赖第三方库。

移植自 Muse4AI（MIT License, Copyright (c) 2026 Andrew Babo）desktop/src/shared/gateway/proto.ts。
"""

from __future__ import annotations


class ProtoError(ValueError):
    """数据格式与预期不符。"""


def concat(*parts: bytes) -> bytes:
    return b"".join(parts)


def varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def field_varint(field: int, value: int) -> bytes:
    return varint(field << 3) + varint(value)


def field_bytes(field: int, data: bytes) -> bytes:
    return varint((field << 3) | 2) + varint(len(data)) + data


def field_string(field: int, text: str) -> bytes:
    return field_bytes(field, text.encode("utf-8"))


def read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    value = 0
    for _ in range(10):
        if pos >= len(buf):
            raise ProtoError("truncated varint")
        b = buf[pos]
        pos += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, pos
        shift += 7
    raise ProtoError("varint too long")


def decode_fields(buf: bytes) -> dict[int, list]:
    """解码一层消息，返回 {字段号: [值, ...]}。值是整数或字节。

    遇到不支持的编码类型或长度越界时抛出 ProtoError。
    """
    out: dict[int, list] = {}
    pos = 0
    size = len(buf)
    while pos < size:
        key, pos = read_varint(buf, pos)
        field = key >> 3
        wire = key & 7
        if wire == 0:
            value, pos = read_varint(buf, pos)
        elif wire == 2:
            length, pos = read_varint(buf, pos)
            if pos + length > size:
                raise ProtoError("length overrun")
            value = buf[pos:pos + length]
            pos += length
        elif wire == 5:
            if pos + 4 > size:
                raise ProtoError("fixed32 overrun")
            value = buf[pos:pos + 4]
            pos += 4
        elif wire == 1:
            if pos + 8 > size:
                raise ProtoError("fixed64 overrun")
            value = buf[pos:pos + 8]
            pos += 8
        else:
            raise ProtoError(f"wire type {wire}")
        out.setdefault(field, []).append(value)
    return out


def num(fields: dict[int, list], key: int, default: int = 0) -> int:
    vals = fields.get(key)
    if not vals:
        return default
    v = vals[0]
    if isinstance(v, int):
        return v
    if isinstance(v, bytes) and len(v) == 8:
        return int.from_bytes(v, "little")
    if isinstance(v, bytes) and len(v) == 4:
        return int.from_bytes(v, "little")
    return default


def get_bytes(fields: dict[int, list], key: int) -> bytes | None:
    vals = fields.get(key)
    for v in vals or []:
        if isinstance(v, bytes):
            return v
    return None


def get_str(fields: dict[int, list], key: int) -> str:
    data = get_bytes(fields, key)
    return data.decode("utf-8", errors="replace") if data is not None else ""
