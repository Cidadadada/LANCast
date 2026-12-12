"""Local video file source used by push mode."""
from __future__ import annotations

import numpy as np
import av


class MediaEOF(Exception):
    """The source file has no more frames.

    ``StopIteration`` cannot cross a Future: on Python 3.13 asyncio turns it
    into ``RuntimeError: StopIteration interacts badly with generators and
    cannot be raised into a Future``. PyAV's decode generator raises exactly
    that at EOF, and push decoding runs in an executor, so translate it here
    into a normal exception the video loop can recognise as a clean end of
    playback instead of an error.
    """


class MediaSource:
    """Decodes a local video file into RGB24 frames and its audio track.

    Video is exposed via ``next_frame()`` / ``frames()``; audio via
    ``read_audio(nframes)`` which returns interleaved float32 PCM shaped
    (nframes, channels), matching AudioSource's interface.

    IMPORTANT: video and audio are consumed concurrently from two threads
    (video loop and audio loop). PyAV codec contexts are NOT thread-safe:
    decoding two streams of ONE container from two threads corrupts codec
    state and raises `avcodec_send_packet(): Invalid data found`. We therefore
    open TWO independent containers — one per stream — and CastSession runs
    every decode and seek on ONE dedicated single-thread executor, so no two
    operations ever touch a container at the same time.
    """

    def __init__(self, path: str) -> None:
        self._path = path
        # Video container, touched only by next_frame() on the decode thread.
        self._container = av.open(path)
        streams = self._container.streams.video
        if not streams:
            self._container.close()
            raise ValueError(f"No video stream in {path}")
        self._stream = streams[0]
        self._stream.thread_type = "AUTO"
        self.width = int(self._stream.width or 0)
        self.height = int(self._stream.height or 0)
        # Real frame rate of the FILE. Push playback must follow this, not the
        # control-panel preset: forcing a 30fps file through a 60fps wall clock
        # used to make every encode miss its 16.7ms budget and trip the
        # "skip frame" guard hundreds of times (visible stutter + A/V drift).
        self.fps = 30.0
        try:
            rate = self._stream.average_rate or self._stream.base_rate
            if rate and float(rate) > 0:
                self.fps = float(rate)
        except Exception:
            pass

        # Audio container, touched only by read_audio() on the decode thread.
        # A separate av.open() is essential for thread safety.
        self._audio_container = None
        self._audio_stream = None
        audio_streams = self._container.streams.audio
        if audio_streams:
            self._audio_container = av.open(path)
            self._audio_stream = self._audio_container.streams.audio[0]
            self._audio_stream.thread_type = "AUTO"
            self.audio_rate = int(self._audio_stream.rate or 48000)
            self.audio_channels = int(self._audio_stream.channels or 2)
        else:
            self.audio_rate = 48000
            self.audio_channels = 2
        self.has_audio = self._audio_stream is not None

        # Total length in seconds. container.duration is expressed in
        # AV_TIME_BASE units (microseconds); fall back to the video stream's
        # own duration for containers that do not expose a global duration.
        self.duration = 0.0
        try:
            if self._container.duration:
                self.duration = float(self._container.duration) / 1_000_000.0
        except Exception:
            pass
        if self.duration <= 0:
            try:
                self.duration = float(self._stream.duration or 0) * float(
                    self._stream.time_base or 0
                )
            except Exception:
                self.duration = 0.0
        # Media time of the most recently decoded video frame. This is the
        # authoritative clock for the seek bar and subtitles: it comes from
        # the file's own PTS, so it stays exact after a seek and never drifts
        # with network jitter or the sender's wall-clock pacing.
        self.position = 0.0
        # File PTS (seconds) of the frame currently held by next_frame_raw().
        self.frame_pts = 0.0
        self._first_pts = None

        self._frame_iter = None
        self._audio_iter = None
        self._audio_buffer = np.zeros((0, self.audio_channels), dtype=np.float32)
        # Media-time clock shared with video so A/V stay in sync on seek.
        self.audio_position = 0.0
        self._first_audio_pts = None

    @property
    def sample_rate(self) -> int:
        return self.audio_rate

    @property
    def channels(self) -> int:
        return self.audio_channels

    def _decode_one(self):
        """Decode one frame and record its absolute/relative PTS."""
        if self._frame_iter is None:
            self._frame_iter = self._container.decode(self._stream)
        try:
            frame = next(self._frame_iter)
        except StopIteration:
            raise MediaEOF("视频已播放完毕") from None
        tb = float(self._stream.time_base or 0)
        pts = 0.0
        if frame.pts is not None and tb > 0:
            pts = float(frame.pts) * tb
        self.position = pts
        # Normalise to the first frame so playback always starts at t=0 even
        # when the container has a non-zero start_time (common in MP4s).
        if self._first_pts is None:
            self._first_pts = pts
        self.frame_pts = max(0.0, pts - self._first_pts)
        return frame

    def next_frame_raw(self):
        """Decode one frame and return the native AVFrame + relative PTS.

        Push mode uses this so the encoder can consume the decoder's YUV
        planes directly. Converting every 4K frame to RGB24 ndarray and back
        cost ~65ms/frame — the main reason the encode loop fell behind.
        Only ever called on the decode executor.
        """
        return self._decode_one(), self.frame_pts

    def next_frame(self):
        """Decode one frame as an RGB24 ndarray (legacy path)."""
        return self._decode_one().reformat(format="rgb24").to_ndarray()

    def frames(self):
        """Generator form kept for compatibility with existing callers/tests."""
        while True:
            try:
                yield self.next_frame()
            except (StopIteration, MediaEOF):
                return

    def seek(self, seconds: float) -> float:
        """Move BOTH containers to *seconds* and reset decode/buffers.

        Must run on the same single-thread executor as next_frame()/
        read_audio(): PyAV containers are not thread-safe, and a concurrent
        decode during seek corrupts codec state. Resetting _frame_iter makes
        the next decode start demuxing from the new position.
        """
        target = max(0.0, float(seconds))
        if self.duration > 0:
            target = min(target, max(0.0, self.duration - 0.05))
        offset = int(target * 1_000_000)  # AV_TIME_BASE = microseconds
        # Close the old decode generators BEFORE moving the container. If they
        # are merely dropped for the GC, PyAV's generator finalizer can flush
        # into an already-repositioned container and crash ffmpeg with an
        # intermittent, timing-dependent segmentation fault.
        if self._frame_iter is not None:
            try:
                self._frame_iter.close()
            except Exception:
                pass
            self._frame_iter = None
        if self._audio_iter is not None:
            try:
                self._audio_iter.close()
            except Exception:
                pass
            self._audio_iter = None
        self._container.seek(offset)
        if self._audio_container is not None:
            try:
                self._audio_container.seek(offset)
            except Exception:
                # Some containers have no seekable audio stream; video can
                # still be repositioned, audio simply restarts.
                pass
        self._frame_iter = None
        self._audio_iter = None
        self._audio_buffer = np.zeros((0, self.audio_channels), dtype=np.float32)
        self.position = target
        self._first_pts = None
        self.frame_pts = 0.0
        self.audio_position = 0.0
        self._first_audio_pts = None
        return target

    def _ensure_audio_iter(self) -> None:
        if self._audio_iter is None and self._audio_stream is not None:
            self._audio_iter = self._audio_container.decode(self._audio_stream)

    def read_audio(self, nframes: int):
        """Return up to *nframes* interleaved float32 samples (nframes, channels).

        Returns None when the file has no audio track or it has ended. Partial
        tail frames are zero-padded so the AAC encoder always gets full frames.
        """
        if not self.has_audio:
            return None
        self._ensure_audio_iter()
        need = nframes - self._audio_buffer.shape[0]
        while need > 0 and self._audio_iter is not None:
            try:
                frame = next(self._audio_iter)
            except StopIteration:
                self._audio_iter = None
                break
            except Exception:
                # A single undecodable packet must not kill the whole audio
                # loop (that used to stop playback). Skip and continue.
                continue
            # Track the audio frame's media-time PTS, normalised to the first
            # sample so it shares the same t=0 origin as video.
            try:
                atb = float(self._audio_stream.time_base or 0)
                if frame.pts is not None and atb > 0:
                    apts = float(frame.pts) * atb
                    if self._first_audio_pts is None:
                        self._first_audio_pts = apts
                    self.audio_position = max(0.0, apts - self._first_audio_pts)
            except Exception:
                pass
            # PyAV 19 AudioFrame.to_ndarray() has no format arg and returns
            # planar data (channels, samples) for fltp. Transpose to interleaved
            # (samples, channels) to match AudioSource.read()'s contract.
            pcm = np.asarray(frame.to_ndarray(), dtype=np.float32)
            if pcm.ndim == 1:
                pcm = pcm.reshape(-1, 1)
            else:
                pcm = pcm.T
            if pcm.shape[1] != self.audio_channels:
                if pcm.shape[1] > self.audio_channels:
                    pcm = pcm[:, : self.audio_channels]
                else:
                    pcm = np.repeat(pcm, self.audio_channels, axis=1)
            self._audio_buffer = np.concatenate(
                [self._audio_buffer, pcm], axis=0,
            )
            need = nframes - self._audio_buffer.shape[0]

        if self._audio_buffer.shape[0] == 0:
            return None
        take = min(nframes, self._audio_buffer.shape[0])
        out = self._audio_buffer[:take].copy()
        self._audio_buffer = self._audio_buffer[take:]
        if take < nframes:
            pad = np.zeros((nframes - take, self.audio_channels), dtype=np.float32)
            out = np.concatenate([out, pad], axis=0)
        return out

    def close(self) -> None:
        self._frame_iter = None
        self._audio_iter = None
        self._container.close()
        if self._audio_container is not None:
            self._audio_container.close()
