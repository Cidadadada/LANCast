"""Low-latency RTP packet sender over UDP."""
from __future__ import annotations

import socket

from ..config import (
    AUDIO_PORT, DEFAULT_MTU, PT_AAC, PT_H264, VIDEO_PORT,
)
from ..protocol import fragment_h264, pack_rtp


def split_annexb(data: bytes) -> list[bytes]:
    """Split an Annex-B byte stream into individual NAL units.

    Uses bytes.find (C-level scan) instead of a per-byte Python loop.  With
    1080p packets this is an order of magnitude faster and keeps the encode
    thread from falling behind.
    """
    starts: list[tuple[int, int]] = []
    index = 0
    size = len(data)
    while True:
        pos = data.find(b"\x00\x00\x01", index)
        if pos < 0:
            break
        body = pos + 3
        if pos > 0 and data[pos - 1] == 0:
            pos -= 1  # four-byte start code 00 00 00 01
        starts.append((pos, body))
        index = body
    nals: list[bytes] = []
    for position, (offset, body_start) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else size
        nal = data[body_start:end].rstrip(b"\x00")
        if nal:
            nals.append(nal)
    return nals


class Streamer:
    """Sends H.264 and Opus RTP packets to a single receiver."""

    def __init__(self, target_ip: str, video_ssrc: int = 0x4C414E43,
                 audio_ssrc: int = 0x4C414E44) -> None:
        self._video_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._audio_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._video_sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 << 20)
        self._audio_sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
        # Source port is ephemeral; VIDEO_PORT/AUDIO_PORT are destination ports.
        self._video_target = (target_ip, VIDEO_PORT)
        self._audio_target = (target_ip, AUDIO_PORT)
        self._video_ssrc = video_ssrc
        self._audio_ssrc = audio_ssrc
        self._video_seq = 0
        self._audio_seq = 0
        self.bytes_sent = 0
        self.frames_sent = 0
        self.dropped = 0

    def send_video(self, packet: bytes, timestamp: int,
                   mtu: int = DEFAULT_MTU) -> None:
        self.send_video_packets([packet], timestamp, mtu)

    def send_video_packets(self, packets: list[bytes], timestamp: int,
                           mtu: int = DEFAULT_MTU) -> None:
        """Packetize and send all NAL packets of one frame in a single call.

        Called from the encoder worker thread so RTP packing never blocks the
        asyncio event loop (which also carries WebSocket/control traffic).
        """
        payloads: list[bytes] = []
        for packet in packets:
            nals = split_annexb(packet)
            if not nals:
                nals = [packet]
            for nal in nals:
                payloads.extend(fragment_h264(nal, mtu))
        total = len(payloads)
        sock = self._video_sock
        target = self._video_target
        ssrc = self._video_ssrc
        sent = 0
        dropped = 0
        seq = self._video_seq
        for index, payload in enumerate(payloads):
            marker = index == total - 1
            rtp = pack_rtp(seq, timestamp, ssrc, PT_H264, marker, payload)
            seq = (seq + 1) & 0xFFFF
            try:
                sock.sendto(rtp, target)
                sent += len(rtp)
            except OSError:
                dropped += 1
        self._video_seq = seq
        self.bytes_sent += sent
        self.dropped += dropped
        self.frames_sent += 1

    def send_audio(self, packet: bytes, timestamp: int) -> None:
        rtp = pack_rtp(
            self._audio_seq, timestamp, self._audio_ssrc,
            PT_AAC, False, packet,
        )
        self._audio_seq = (self._audio_seq + 1) & 0xFFFF
        try:
            self._audio_sock.sendto(rtp, self._audio_target)
            self.bytes_sent += len(rtp)
        except OSError:
            self.dropped += 1

    def close(self) -> None:
        self._video_sock.close()
        self._audio_sock.close()
