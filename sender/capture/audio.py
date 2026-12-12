"""WASAPI loopback capture of system audio."""
from __future__ import annotations

import numpy as np


class AudioSource:
    """Captures what the default speaker is playing."""

    def __init__(self, sample_rate: int = 48000, channels: int = 2,
                 frames: int = 1024) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self.frames = frames
        self._speaker = None
        self._running = False

    def start(self) -> None:
        import soundcard as sc

        self._speaker = sc.default_speaker()
        self._running = True

    def read(self):
        if not self._running or self._speaker is None:
            return None
        try:
            return self._speaker.record(
                numframes=self.frames,
                samplerate=self.sample_rate,
                channels=self.channels,
            )
        except Exception:
            return np.zeros((self.frames, self.channels), dtype=np.float32)

    def stop(self) -> None:
        self._running = False
