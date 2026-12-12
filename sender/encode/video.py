"""H.264 encoder with automatic hardware selection and software fallback.

Candidate order: NVIDIA NVENC -> AMD AMF -> Intel QSV -> Windows MediaFoundation
-> libx264.  A codec is only accepted after it opens AND encodes a probe frame
successfully; this avoids picking a driver that advertises the encoder but
fails on real data.  The result is cached per-process so mirror/push hot
switches do not probe failing drivers again.
"""
from __future__ import annotations

from fractions import Fraction

import av
import numpy as np

from ..config import MAX_KEYFRAME_INTERVAL
from ..net.streamer import split_annexb

# (ffmpeg name, display name, is_hardware, pixel format, extra options)
_CANDIDATES = (
    ("h264_nvenc", "NVENC", True, "yuv420p", {
        "preset": "p1", "tune": "ll", "rc": "cbr", "bf": "0",
        "forced_idr": "1", "g": str(MAX_KEYFRAME_INTERVAL),
    }),
    # balanced trades ~10-20ms extra latency for a large quality gain vs
    # "speed". The user's LAN and RX 6650 XT have ample headroom, and the
    # RGB round trip was removed so the budget is available again.
    ("h264_amf", "AMF", True, "yuv420p", {
        "usage": "ultralowlatency", "quality": "balanced", "rc": "cbr",
        "bf": "0", "forced_idr": "1", "g": str(MAX_KEYFRAME_INTERVAL),
    }),
    # QSV requires NV12 surface format; feeding yuv420p makes open() fail.
    ("h264_qsv", "QSV", True, "nv12", {
        "preset": "veryfast", "look_ahead": "0", "forced_idr": "1",
        "g": str(MAX_KEYFRAME_INTERVAL),
    }),
    ("h264_mf", "MediaFoundation", True, "nv12", {
        "rate_control": "cbr", "g": str(MAX_KEYFRAME_INTERVAL),
    }),
    # CRF is the ONLY reliable quality control for libx264 in this PyAV
    # build.  ABR with tune=zerolatency produced ~200 bytes/frame regardless
    # of the requested rate, making desktop text unreadable.
    ("libx264", "x264", False, "yuv420p", {
        "preset": "veryfast", "tune": "zerolatency", "profile": "high",
        "x264-params": "crf={crf}:aq-mode=2:aq-strength=1.0:deblock=0,0",
    }),
)

# Remember which candidate worked on this machine.  Values are ffmpeg names;
# an empty/missing key means "not probed yet".  A cached name is tried first,
# and the full chain still runs if it ever fails (driver update, device swap).
_PROBE_CACHE: dict[str, str] = {}


def _cache_key() -> str:
    """GPU capability is resolution-independent, so one machine-wide key."""
    return "h264"


def _valid_sps_pps(sps: bytes | None, pps: bytes | None) -> bool:
    """QSV/MF extradata can parse to 1-byte junk; require real NAL sizes."""
    return bool(sps and pps and len(sps) >= 4 and len(pps) >= 2)


def _bitrate_to_crf(bitrate: int) -> int:
    """Map a nominal bitrate to an x264 CRF value.

    Bitrate-based ABR is broken with zerolatency in this PyAV build, so the
    profiles are effectively quality tiers expressed in kbps. Higher nominal
    rates map to lower CRF (better quality). Desktop text stays legible up to
    CRF 18; 4K gets a lower CRF because each pixel is smaller on screen.
    """
    if bitrate >= 30_000_000:
        return 12
    if bitrate >= 14_000_000:
        return 15
    if bitrate >= 9_000_000:
        return 17
    return 18


def extract_sps_pps(extradata: bytes) -> tuple[bytes | None, bytes | None]:
    """Parse SPS/PPS from either Annex-B or AVCC extradata.

    QSV/MediaFoundation expose Annex-B (00 00 00 01 + NAL) while NVENC/AMF
    use an AVCDecoderConfigurationRecord.  Reading Annex-B as AVCC yielded a
    1-byte junk SPS (NAL type 10) and broke the seek recovery header.
    """
    if not extradata or len(extradata) < 7:
        return None, None
    if b"\x00\x00\x01" in extradata:
        sps = pps = None
        for nal in split_annexb(extradata):
            nal_type = nal[0] & 0x1F
            if nal_type == 7 and sps is None:
                sps = nal
            elif nal_type == 8 and pps is None:
                pps = nal
        return sps, pps
    index = 5
    sps = pps = None
    count = extradata[index] & 0x1F
    index += 1
    for _ in range(count):
        if index + 2 > len(extradata):
            return sps, pps
        length = int.from_bytes(extradata[index:index + 2], "big")
        index += 2
        sps = extradata[index:index + length]
        index += length
    if index >= len(extradata):
        return sps, pps
    count = extradata[index]
    index += 1
    for _ in range(count):
        if index + 2 > len(extradata):
            return sps, pps
        length = int.from_bytes(extradata[index:index + 2], "big")
        index += 2
        pps = extradata[index:index + length]
        index += length
    return sps, pps


def _find_sps_pps(packets: list[bytes]) -> tuple[bytes | None, bytes | None]:
    """Hardware encoders often emit SPS/PPS inline in the first Annex-B packet
    instead of exposing them through ``codec.extradata``.
    """
    sps = pps = None
    for packet in packets:
        for nal in split_annexb(packet):
            nal_type = nal[0] & 0x1F
            if nal_type == 7 and sps is None:
                sps = nal
            elif nal_type == 8 and pps is None:
                pps = nal
        if sps is not None and pps is not None:
            break
    return sps, pps


class VideoEncoder:
    """Encodes RGB24 frames into Annex-B H.264 packets."""

    def __init__(self, width: int, height: int, fps: int, bitrate: int,
                 prefer_hw: bool = True) -> None:
        self.width = width
        self.height = height
        self.fps = fps
        self.hardware = False
        self.encoder_name = "x264"
        self.pix_fmt = "yuv420p"
        self.codec, self.sps, self.pps = self._create(
            width, height, fps, bitrate, prefer_hw,
        )
        # Hardware encoders delay output by several frames. Keep the requested
        # IDR pending until packets for it actually come out.
        self._pending_keyframe = False

    def _ordered_candidates(self, prefer_hw: bool) -> list[tuple]:
        candidates = list(_CANDIDATES)
        if not prefer_hw:
            return [c for c in candidates if not c[2]]
        cached = _PROBE_CACHE.get(_cache_key())
        if cached:
            candidates.sort(key=lambda c: 0 if c[0] == cached else 1)
        return candidates

    def _make_codec(self, name: str, pix_fmt: str, opts: dict,
                    width: int, height: int, fps: int, bitrate: int,
                    is_hw: bool):
        """Build and open one fresh codec context."""
        codec = av.CodecContext.create(name, "w")
        codec.width = width
        codec.height = height
        codec.pix_fmt = pix_fmt
        codec.time_base = Fraction(1, 90000)
        # MediaFoundation / QSV / AMF refuse to open without an explicit
        # frame rate; time_base alone is not enough.
        codec.framerate = Fraction(fps, 1)
        codec.gop_size = MAX_KEYFRAME_INTERVAL
        codec.max_b_frames = 0
        codec.options = opts
        if is_hw:
            # Hardware encoders use bitrate-based rate control; CRF is an
            # x264-only option.
            codec.bit_rate = bitrate
        codec.open()
        return codec

    def _probe(self, codec, probe_rgb, width: int, height: int,
               pix_fmt: str) -> tuple[bytes, bytes]:
        """Feed a few frames to prove the encoder really works.

        Hardware encoders (QSV/MF/AMF) commonly buffer 4-5 frames before the
        first packet appears. Feeding only one frame made a working AMD/NVIDIA
        path look broken, so the app silently fell back to x264. Never call
        encode() with no frame here: that flushes the context and makes it
        unusable for the real stream. The probe uses a throwaway codec.
        """
        packets: list[bytes] = []
        step = max(1, 90000 // 60)
        for index in range(8):
            frame = av.VideoFrame.from_ndarray(probe_rgb, format="rgb24")
            frame = frame.reformat(width=width, height=height, format=pix_fmt)
            frame.pts = index * step
            if index == 0:
                frame.pict_type = 1  # force IDR so NAL-7/8 are emitted
            packets += [bytes(p) for p in codec.encode(frame)]
            if packets:
                break
        if not packets:
            raise RuntimeError("probe produced no packet")
        sps, pps = extract_sps_pps(codec.extradata or b"")
        inline_sps, inline_pps = _find_sps_pps(packets)
        if sps is None or len(sps) < 4:
            sps = inline_sps
        if pps is None or len(pps) < 2:
            pps = inline_pps
        if not _valid_sps_pps(sps, pps):
            raise RuntimeError("probe produced no SPS/PPS")
        return sps, pps

    def _create(self, width: int, height: int, fps: int, bitrate: int,
                prefer_hw: bool):
        crf = _bitrate_to_crf(bitrate)
        last_error: Exception | None = None
        probe_rgb = np.zeros((height, width, 3), dtype=np.uint8)
        for name, label, is_hw, pix_fmt, options in self._ordered_candidates(prefer_hw):
            probe_codec = None
            stream_codec = None
            try:
                if name not in av.codecs_available:
                    continue
                opts = {
                    k: (v.format(crf=crf) if isinstance(v, str) and "{crf}" in v else v)
                    for k, v in options.items()
                }
                probe_codec = self._make_codec(
                    name, pix_fmt, opts, width, height, fps, bitrate, is_hw,
                )
                probe_sps, probe_pps = self._probe(
                    probe_codec, probe_rgb, width, height, pix_fmt,
                )
                try:
                    probe_codec.close()
                except Exception:
                    pass
                probe_codec = None

                # Fresh context for the real stream: the probe frames are
                # discarded so timestamps start clean at 0 again.
                stream_codec = self._make_codec(
                    name, pix_fmt, opts, width, height, fps, bitrate, is_hw,
                )
                sps, pps = extract_sps_pps(stream_codec.extradata or b"")
                if sps is None or len(sps) < 4:
                    sps = probe_sps
                if pps is None or len(pps) < 2:
                    pps = probe_pps
                if not _valid_sps_pps(sps, pps):
                    raise RuntimeError("stream codec produced no SPS/PPS")
                self.hardware = is_hw
                self.encoder_name = label
                self.pix_fmt = pix_fmt
                _PROBE_CACHE[_cache_key()] = name
                print(f"[encoder] 选定 {label}（{'硬件' if is_hw else '软件'}），"
                      f"{width}x{height}@{fps}fps", flush=True)
                return stream_codec, sps, pps
            except Exception as exc:
                last_error = exc
                print(f"[encoder] {label} 不可用: {exc}", flush=True)
                for leftover in (probe_codec, stream_codec):
                    if leftover is not None:
                        try:
                            leftover.close()
                        except Exception:
                            pass
        raise RuntimeError(f"No H.264 encoder available: {last_error}")

    def encode(self, rgb, timestamp: int, keyframe: bool = False) -> list[bytes]:
        frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
        return self.encode_frame(frame, timestamp, keyframe)

    def encode_frame(self, frame: "av.VideoFrame", timestamp: int,
                     keyframe: bool = False) -> list[bytes]:
        """Encode a decoder-produced AVFrame directly.

        reformat() is effectively free when the frame already has the target
        pixel format/size (measured ~0.2ms for 4K), so push mode avoids the
        RGB24 round trip entirely. I frame.pts=0 for the hardware encoder's
        internal reference while the RTP timestamp is carried separately.
        """
        if (frame.width != self.width or frame.height != self.height
                or frame.format is None or frame.format.name != self.pix_fmt):
            frame = frame.reformat(
                width=self.width, height=self.height, format=self.pix_fmt,
            )
        frame.pts = timestamp
        if keyframe:
            frame.pict_type = 1
            self._pending_keyframe = True
        packets = [bytes(packet) for packet in self.codec.encode(frame)]
        if self._pending_keyframe and packets:
            # Some hardware encoders ignore AVFrame.pict_type and emit a plain
            # slice (NAL 1) even for a requested IDR.  After a seek the receiver
            # waits for a clean random-access point, so guarantee one by
            # prepending our stored SPS/PPS when neither an IDR (5) nor SPS (7)
            # was emitted inline.  MediaCodec accepts SPS/PPS + slice as a
            # fresh start, which is also how initial playback begins.
            types = {
                nal[0] & 0x1F
                for packet in packets
                for nal in split_annexb(packet)
                if nal
            }
            if 5 not in types and 7 not in types and self.sps and self.pps:
                header = (
                    b"\x00\x00\x00\x01" + self.sps +
                    b"\x00\x00\x00\x01" + self.pps
                )
                packets[0] = header + packets[0]
            self._pending_keyframe = False
        return packets

    def close(self) -> None:
        return None  # PyAV 19 releases codecs on garbage collection.
