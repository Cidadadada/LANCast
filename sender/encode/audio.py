"""Low-latency AAC-LC encoder via PyAV."""
from __future__ import annotations

from fractions import Fraction

import av
import numpy as np


class AudioEncoder:
    """Encodes interleaved float32 stereo PCM into AAC-LC packets."""

    FRAME_SIZE = 1024

    def __init__(self, sample_rate: int = 48000, channels: int = 2,
                 bitrate: int = 96000) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self.frame_size = self.FRAME_SIZE
        self.codec = av.CodecContext.create("aac", "w")
        self.codec.sample_rate = sample_rate
        self.codec.layout = "stereo" if channels == 2 else "mono"
        self.codec.format = "fltp"
        self.codec.time_base = Fraction(1, sample_rate)
        self.codec.bit_rate = bitrate
        self.codec.open()
        self.extradata = bytes(self.codec.extradata or b"")
        silent = np.zeros((self.frame_size, self.channels), dtype=np.float32)
        self.encode(silent, 0)

    def encode(self, pcm, timestamp: int) -> list[bytes]:
        array = np.asarray(pcm, dtype=np.float32)
        if array.ndim == 1:
            array = array.reshape(-1, 1)
        if array.shape[0] < self.frame_size:
            array = np.pad(
                array, ((0, self.frame_size - array.shape[0]), (0, 0)),
            )
        elif array.shape[0] > self.frame_size:
            array = array[:self.frame_size]
        planar = np.ascontiguousarray(array.T)
        layout = "stereo" if self.channels == 2 else "mono"
        frame = av.AudioFrame.from_ndarray(planar, format="fltp", layout=layout)
        frame.sample_rate = self.sample_rate
        frame.pts = timestamp
        return [bytes(packet) for packet in self.codec.encode(frame)]

    def close(self) -> None:
        return None  # PyAV 19 releases codecs on garbage collection.
