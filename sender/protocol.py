"""Wire format shared by the sender and the Android receiver.

All multi-byte integers are big-endian. Control messages are UTF-8 JSON.
"""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from typing import Any

from .config import PROTOCOL_VERSION


@dataclass(frozen=True)
class RtpPacket:
    version: int
    marker: bool
    payload_type: int
    seq: int
    timestamp: int
    ssrc: int
    payload: bytes


def pack_rtp(seq: int, timestamp: int, ssrc: int, payload_type: int,
             marker: bool, payload: bytes) -> bytes:
    b0 = 0x80
    b1 = (0x80 if marker else 0x00) | (payload_type & 0x7F)
    return struct.pack(
        "!BBHII", b0, b1, seq & 0xFFFF, timestamp & 0xFFFFFFFF,
        ssrc & 0xFFFFFFFF,
    ) + payload


def unpack_rtp(data: bytes) -> RtpPacket | None:
    if len(data) < 12:
        return None
    b0, b1, seq, timestamp, ssrc = struct.unpack_from("!BBHII", data, 0)
    if (b0 >> 6) != 2 or (b0 & 0x0F):
        return None
    return RtpPacket(
        version=2,
        marker=bool(b1 & 0x80),
        payload_type=b1 & 0x7F,
        seq=seq,
        timestamp=timestamp,
        ssrc=ssrc,
        payload=data[12:],
    )


def fragment_h264(nal: bytes, mtu: int = 1200) -> list[bytes]:
    """Split a NAL unit into RTP payloads (RFC 6184 single NAL / FU-A)."""
    if not nal:
        return []
    if len(nal) <= mtu:
        return [nal]
    indicator = (nal[0] & 0xE0) | 28
    nal_type = nal[0] & 0x1F
    body = nal[1:]
    step = mtu - 2
    chunks = [body[i:i + step] for i in range(0, len(body), step)]
    result = []
    for index, chunk in enumerate(chunks):
        start = 0x80 if index == 0 else 0x00
        end = 0x40 if index == len(chunks) - 1 else 0x00
        result.append(bytes((indicator, start | end | nal_type)) + chunk)
    return result


def reassemble_h264(payloads: list[bytes]) -> list[bytes]:
    """Rebuild NAL units from RTP payloads. Reference for the receiver."""
    nals: list[bytes] = []
    buffer = bytearray()
    for payload in payloads:
        if not payload:
            continue
        if (payload[0] & 0x1F) == 28:
            if len(payload) < 3:
                continue
            indicator, fu_header = payload[0], payload[1]
            nal_type = fu_header & 0x1F
            if fu_header & 0x80:
                buffer = bytearray([(indicator & 0xE0) | nal_type])
            buffer.extend(payload[2:])
            if fu_header & 0x40 and buffer:
                nals.append(bytes(buffer))
                buffer.clear()
        else:
            if buffer:
                nals.append(bytes(buffer))
                buffer.clear()
            nals.append(payload)
    if buffer:
        nals.append(bytes(buffer))
    return nals


def encode_message(message: dict[str, Any]) -> bytes:
    return json.dumps(
        message, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")


def decode_message(data: bytes) -> dict[str, Any] | None:
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def make_beacon(sender_id: str, name: str, signaling_port: int,
                capabilities: dict[str, Any]) -> bytes:
    return encode_message({
        "t": "beacon", "v": PROTOCOL_VERSION, "id": sender_id,
        "name": name, "sig": signaling_port, "caps": capabilities,
    })


def parse_beacon(data: bytes) -> dict[str, Any] | None:
    msg = decode_message(data)
    if not msg or msg.get("t") != "beacon" or msg.get("v") != PROTOCOL_VERSION:
        return None
    return msg


def make_hello(receiver_id: str, name: str, width: int, height: int,
               fps: int, codecs: list[str]) -> bytes:
    return encode_message({
        "t": "hello", "v": PROTOCOL_VERSION, "id": receiver_id,
        "name": name, "display": {"w": width, "h": height, "fps": fps},
        "codecs": codecs,
    })


def make_start(video: dict[str, Any], audio: dict[str, Any],
               duration: float = 0.0, seekable: bool = False,
               cues: list[dict[str, Any]] | None = None) -> bytes:
    """Media description for a new stream.

    ``duration`` / ``seekable`` / ``cues`` are push-mode extras: the receiver
    needs the total length to draw a seek bar, and the whole cue list up front
    so subtitles can be switched by the server's ``progress`` position alone
    (no per-cue messages, no client-side clock drift after a seek).
    """
    return encode_message({
        "t": "start", "v": PROTOCOL_VERSION, "video": video, "audio": audio,
        "duration": round(float(duration), 3),
        "seekable": bool(seekable),
        "cues": cues or [],
    })


def make_progress(pos: float, dur: float) -> bytes:
    """Periodic playback position (seconds), the single clock for UI/subtitles."""
    return encode_message({
        "t": "progress", "pos": round(float(pos), 3),
        "dur": round(float(dur), 3),
    })


def make_flush(pos: float) -> bytes:
    """Tell the receiver to drop a partially assembled AU after a seek."""
    return encode_message({"t": "flush", "pos": round(float(pos), 3)})


def make_seek(pos: float) -> bytes:
    """Receiver -> sender: jump to *pos* seconds (used by tests / panel)."""
    return encode_message({"t": "seek", "pos": round(float(pos), 3)})


def make_stats(latency_ms: int, fps: int, bitrate_kbps: int,
               dropped: int, encode_ms: int = 0, skipped: int = 0) -> bytes:
    return encode_message({
        "t": "stats", "latency_ms": latency_ms, "fps": fps,
        "bitrate_kbps": bitrate_kbps, "dropped": dropped,
        "encode_ms": encode_ms, "skipped": skipped,
    })


def is_message(msg: dict[str, Any] | None, kind: str) -> bool:
    return bool(msg) and msg.get("t") == kind
