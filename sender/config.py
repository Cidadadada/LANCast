"""Network and quality constants shared by all sender modules."""

PROTOCOL_VERSION = 1

DISCOVERY_PORT = 42100
SIGNALING_PORT = 42101
VIDEO_PORT = 42102
AUDIO_PORT = 42103
WEB_PORT = 42104

BEACON_INTERVAL = 2.0
BEACON_TIMEOUT = 8.0

PT_H264 = 96
PT_AAC = 97
CLOCK_VIDEO = 90000
CLOCK_AUDIO = 48000
# 1400 stays below the 1500-byte Ethernet MTU (12B RTP + 20B IP + 8B UDP
# leaves ~1460 payload), so no IP fragmentation on a normal LAN. Compared to
# 1200 this cuts 4K RTP packet count — and the Python sendto() overhead plus
# per-packet loss probability — by about 15%.
DEFAULT_MTU = 1400

# Quality presets are TARGET ceilings except the two "native" entries.
# Desktop content (text, thin lines) needs far more bits than video, so the
# rates below are intentionally generous. The user's LAN is fast (gigabit /
# WiFi6) and the 27" 4K monitor is the primary display, hence native60 is the
# default: it captures the real screen resolution instead of downscaling to
# 1080p, which used to make text on a 4K panel unreadable.
#
# width=0 / height=0 means "follow the actual primary monitor resolution".
QUALITY_PRESETS = {
    "native60": {"width": 0, "height": 0, "fps": 60, "bitrate": 0, "native": True},
    "native30": {"width": 0, "height": 0, "fps": 30, "bitrate": 0, "native": True},
    "4k75": {"width": 3840, "height": 2160, "fps": 75, "bitrate": 100_000_000},
    "4k60": {"width": 3840, "height": 2160, "fps": 60, "bitrate": 80_000_000},
    "4k30": {"width": 3840, "height": 2160, "fps": 30, "bitrate": 50_000_000},
    "1440p60": {"width": 2560, "height": 1440, "fps": 60, "bitrate": 40_000_000},
    "1080p120": {"width": 1920, "height": 1080, "fps": 120, "bitrate": 32_000_000},
    "1080p60": {"width": 1920, "height": 1080, "fps": 60, "bitrate": 20_000_000},
    "1080p30": {"width": 1920, "height": 1080, "fps": 30, "bitrate": 12_000_000},
    "720p60": {"width": 1280, "height": 720, "fps": 60, "bitrate": 10_000_000},
}
DEFAULT_QUALITY = "native60"

# Short GOP: after a WiFi packet loss the decoder recovers at the next IDR
# frame. 30 frames = 0.5s at 60fps, 1s at 30fps, 0.25s at 120fps.
MAX_KEYFRAME_INTERVAL = 30


def effective_bitrate(width: int, height: int, fps: int,
                      preset_bitrate: int) -> int:
    """Return the bits/s to hand to the encoder.

    Native presets have no fixed bitrate: derive one from the real pixel
    throughput. 0.12 bits per pixel-frame keeps desktop text legible while
    staying inside a gigabit LAN (4K60 -> ~60 Mbps, 1080p60 -> ~15 Mbps).
    """
    if preset_bitrate:
        return preset_bitrate
    return max(8_000_000, min(120_000_000, int(width * height * fps * 0.12)))
