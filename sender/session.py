"""Lifecycle of a single casting session."""
from __future__ import annotations

import asyncio
import base64
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .capture.audio import AudioSource
from .capture.media import MediaEOF, MediaSource
from .capture.screen import ScreenSource
from .capture.subtitle import find_subtitle, load_cues
from .config import (
    AUDIO_PORT, CLOCK_AUDIO, CLOCK_VIDEO, DEFAULT_QUALITY, PT_AAC, PT_H264,
    QUALITY_PRESETS, VIDEO_PORT, effective_bitrate,
)
from .encode.audio import AudioEncoder
from .encode.video import VideoEncoder
from .net.streamer import Streamer, split_annexb
from .protocol import make_flush, make_progress, make_stats


class _FileAudioSource:
    """Adapts MediaSource.read_audio to the AudioSource.read() interface."""

    def __init__(self, media: MediaSource, frame_size: int) -> None:
        self._media = media
        self._frame_size = frame_size

    def read(self):
        return self._media.read_audio(self._frame_size)

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None


class CastSession:
    """Owns source, encoders and transport for one receiver."""

    def __init__(self, receiver_ip: str, mode: str = "mirror",
                 quality: str = DEFAULT_QUALITY, media_path: str | None = None,
                 subtitle_path: str | None = None,
                 prefer_hw: bool = True) -> None:
        self.receiver_ip = receiver_ip
        self.mode = mode
        self.quality = quality
        self.media_path = media_path
        self.subtitle_path = subtitle_path
        self.prefer_hw = prefer_hw
        self.preset = QUALITY_PRESETS[quality]
        self._running = False
        self._tasks: list[asyncio.Task] = []
        self._source = None
        self._frames = None
        self._audio_source = None
        self._encoder = None
        self._audio_encoder = None
        self.streamer = None
        self.error = None
        self._keyframe_requested = False
        self.duration = 0.0
        self.cues: list[dict] = []
        self.seekable = False
        # Filled by prepare(); the control panel shows the *actual* resolution
        # and bitrate in use, not just the selected preset label.
        self.video_info: dict | None = None
        self._decode_executor: ThreadPoolExecutor | None = None
        self._send_message = None
        # Controller hook for a clean end of a pushed file. It is wired when
        # the session is created so only the currently active session can
        # ask the controller to switch back to mirror mode.
        self.on_end = None
        # Incremented on seek so the audio pacing loop can reset its wall-clock
        # origin; media timestamps already restart from the file's new PTS.
        self._seek_epoch = 0
        self.stats = {
            "fps": 0, "bitrate_kbps": 0, "dropped": 0, "latency_ms": 0,
            "encode_ms": 0, "skipped": 0,
        }

    def prepare(self) -> dict:
        """Initialize encoders and return the media description for start."""
        preset = self.preset
        width, height = preset["width"], preset["height"]
        fps = preset["fps"]
        src_w = src_h = 0

        audio_rate = 48000
        audio_channels = 2
        if self.mode == "mirror":
            self._source = ScreenSource(fps)
            self._source.start()
            src_w, src_h = self._source.size()
            if src_w > 0 and src_h > 0:
                # yuv420p needs even dimensions; real monitor modes are even.
                src_w -= src_w % 2
                src_h -= src_h % 2
                if preset.get("native"):
                    # 27" 4K panel: encode every physical pixel instead of
                    # downscaling to a fixed 1080p ceiling (text was blurry).
                    width, height = src_w, src_h
                elif src_w <= width and src_h <= height:
                    # Smaller monitor than the preset: never upscale a 1366x768
                    # desktop to 1080p, which only interpolates and blurs text.
                    width, height = src_w, src_h
                # Otherwise keep the preset as a deliberate ceiling.
            elif preset.get("native"):
                # DXGI has not produced a frame yet (rare): keep the encoder
                # valid with a sane fallback instead of trying 0x0.
                width, height = 1920, 1080
        else:
            # Guard against "push" mode with no/empty/invalid path.  This can
            # happen when the receiver reconnects after the user switched to
            # push mode in the panel but never picked a file: av.open(None)
            # would raise the cryptic "File object has no read() method".
            if not self.media_path or not Path(self.media_path).is_file():
                raise ValueError(
                    "视频推送模式需要先选择有效的视频文件（当前未选择或文件不存在）"
                )
            self._source = MediaSource(self.media_path)
            self.duration = float(getattr(self._source, "duration", 0.0) or 0.0)
            self.seekable = self.duration > 0
            # A 30fps file must play at 30fps, not at the preset's 60fps.
            # PyAV's codec.framerate needs an integer (sources often report
            # fractional rates like 30.015); pacing uses the exact float.
            fps = max(1, round(self._source.fps))
            subtitle = find_subtitle(self.media_path, self.subtitle_path)
            self.cues = load_cues(subtitle)
            if subtitle:
                print(f"[push] 字幕 {subtitle}: {len(self.cues)} 条")
            # ONE dedicated worker for every operation touching a PyAV
            # container. seek() is queued here as well, so it can never race
            # with a concurrent decode (the Invalid data crash from before).
            self._decode_executor = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="lancast-decode",
            )
            # Expose the file's own size as "source resolution" so the panel
            # shows the real media size instead of a stale "waiting" label.
            src_w = max(0, int(self._source.width or 0))
            src_h = max(0, int(self._source.height or 0))
            # Quality presets must apply to push as well. The old code always
            # overwrote width/height with the file size, so switching to
            # 1080p while playing a 4K file left the encoder at 3840x2160 and
            # the panel's "actual resolution" never changed. Keep the same
            # ceiling semantics as mirror mode: native follows the source,
            # fixed presets never upscale and preserve the source aspect.
            if src_w > 0 and src_h > 0:
                if preset.get("native") or width <= 0 or height <= 0:
                    width, height = src_w, src_h
                else:
                    scale = min(1.0, width / src_w, height / src_h)
                    width = max(2, int(src_w * scale))
                    height = max(2, int(src_h * scale))
            else:
                width = width or 1920
                height = height or 1080
            # yuv420p requires even dimensions. Many files (e.g. 854x480 or
            # 1280x720 with odd crops) fail codec.open() otherwise, which used
            # to surface as "push silently fell back to mirror + dxcam warning
            # flood" with no useful error. Normalise to even here.
            width -= width % 2
            height -= height % 2
            print(f"[push] 文件 {self.media_path}: {width}x{height}, "
                  f"音轨 {self._source.sample_rate}Hz/{self._source.channels}ch, "
                  f"时长 {self.duration:.1f}s")
            self._frames = self._source.frames()
            # Push mode must play the video file's own audio track, not the
            # system speaker loopback used in mirror mode.
            audio_rate = self._source.sample_rate
            audio_channels = self._source.channels

        bitrate = effective_bitrate(width, height, fps, preset["bitrate"])
        self.video_info = {
            "width": width, "height": height, "fps": fps, "bitrate": bitrate,
            "source_width": src_w, "source_height": src_h,
            "preset": self.quality,
        }
        print(f"[video] 档位 {self.quality}: 编码 {width}x{height}@{fps}fps, "
              f"目标码率 {bitrate // 1000}kbps"
              + (f", 屏幕 {src_w}x{src_h}" if src_w and src_h else ""))
        self._encoder = VideoEncoder(
            width, height, fps, bitrate, self.prefer_hw,
        )
        if not self._encoder.sps or not self._encoder.pps:
            dummy = np.zeros((height, width, 3), dtype=np.uint8)
            probes = self._encoder.encode(dummy, 0, keyframe=True)
            for packet in probes:
                for nal in split_annexb(packet):
                    nal_type = nal[0] & 0x1F
                    if nal_type == 7:
                        self._encoder.sps = nal
                    elif nal_type == 8:
                        self._encoder.pps = nal

        if self.mode == "push":
            # read_audio(nframes) matches AudioSource.read()'s shape contract.
            frame_size = AudioEncoder.FRAME_SIZE
            self._audio_source = _FileAudioSource(self._source, frame_size)
        else:
            self._audio_source = AudioSource(audio_rate, audio_channels)
            self._audio_source.start()
        self._audio_encoder = AudioEncoder(audio_rate, audio_channels)
        self.streamer = Streamer(self.receiver_ip)

        video = {
            "codec": "h264", "w": width, "h": height, "fps": fps,
            "profile": 100, "port": VIDEO_PORT,
            "ssrc": self.streamer._video_ssrc, "clock": CLOCK_VIDEO,
            "pt": PT_H264,
            "sps": base64.b64encode(self._encoder.sps or b"").decode("ascii"),
            "pps": base64.b64encode(self._encoder.pps or b"").decode("ascii"),
        }
        audio = {
            "codec": "aac", "rate": audio_rate, "channels": audio_channels,
            "port": AUDIO_PORT, "ssrc": self.streamer._audio_ssrc,
            "clock": CLOCK_AUDIO, "pt": PT_AAC,
            "frame_size": self._audio_encoder.frame_size,
            "asc": base64.b64encode(self._audio_encoder.extradata).decode("ascii"),
        }
        return {
            "video": video, "audio": audio,
            "duration": self.duration, "seekable": self.seekable,
            "cues": self.cues,
        }

    async def begin(self, send_message) -> None:
        if self._running:
            # A duplicate "ready" (e.g. the receiver recreated its surface
            # and sent ready twice) must not stack a second set of loops on
            # the same session — two loops share one encoder/generator and
            # corrupt the stream.
            return
        loop = asyncio.get_running_loop()
        self._send_message = send_message
        self._running = True
        self._tasks = [
            asyncio.create_task(self._video_loop(loop)),
            asyncio.create_task(self._audio_loop(loop)),
            asyncio.create_task(self._stats_loop(send_message)),
            asyncio.create_task(self._progress_loop(send_message)),
        ]

    def _encode_rgb_and_send(self, frame, timestamp: int,
                             keyframe: bool) -> float:
        """Runs on a worker thread: encode a numpy RGB frame (mirror mode)."""
        started = time.monotonic()
        packets = self._encoder.encode(frame, timestamp, keyframe)
        if packets:
            self.streamer.send_video_packets(packets, timestamp)
        return (time.monotonic() - started) * 1000.0

    def _encode_frame_and_send(self, frame, timestamp: int,
                               keyframe: bool) -> float:
        """Runs on a worker thread: encode a native AVFrame and emit RTP."""
        started = time.monotonic()
        packets = self._encoder.encode_frame(frame, timestamp, keyframe)
        if packets:
            self.streamer.send_video_packets(packets, timestamp)
        return (time.monotonic() - started) * 1000.0

    async def _video_loop(self, loop) -> None:
        """Dispatch to the mode-appropriate pacing strategy."""
        try:
            if self.mode == "push":
                await self._push_video_loop(loop)
            else:
                await self._mirror_video_loop(loop)
        except Exception as exc:
            self.error = str(exc)
        finally:
            self._running = False

    def _update_video_stats(self, frames: int, encode_ms: float,
                            window: float) -> tuple[int, float]:
        """Refresh once-per-second stats; returns reset counters."""
        now = time.monotonic()
        if now - window >= 1.0:
            self.stats["fps"] = round(frames / (now - window))
            self.stats["encode_ms"] = round(encode_ms, 1)
            return 0, now
        return frames, window

    async def _mirror_video_loop(self, loop) -> None:
        """Live screen capture: wall-clock pacing with adaptive fps.

        4K/75 fps mirror used to collapse to ~39 fps with thousands of skipped
        frames whenever the sender also played a video: desktop decode/render,
        DXGI capture and H.264 encoding all compete for the same GPU. Lowering
        the capture rate to a sustainable value keeps the projected picture
        smooth; raising it again is only attempted when encoding has plenty of
        headroom. RTP timestamps still follow the wall clock, so no stream
        renegotiation is needed when the effective rate changes.
        """
        target_fps = int(self.preset["fps"])
        fps = target_fps
        interval = 1.0 / fps
        keyframe_every = max(fps // 2, 15)
        start = time.monotonic()
        deadline = start
        frame_index = 0
        frames = 0
        skipped = 0
        window = start
        encode_ms = 0.0
        keyframe = True
        slow_since = 0.0
        fast_since = 0.0
        while self._running:
            now = time.monotonic()
            if now > deadline + interval:
                missed = int((now - deadline) / interval) + 1
                deadline += missed * interval
                skipped += missed
                self.stats["skipped"] = skipped
                await asyncio.sleep(0)
                continue

            frame = await loop.run_in_executor(None, self._source.read)
            if frame is None or frame.size == 0:
                deadline += interval
                if deadline < time.monotonic():
                    deadline = time.monotonic() + interval
                await asyncio.sleep(max(0.0, deadline - time.monotonic()))
                continue

            timestamp = int(
                (time.monotonic() - start) * CLOCK_VIDEO
            ) & 0xFFFFFFFF
            if self._keyframe_requested or frame_index % keyframe_every == 0:
                keyframe = True
                self._keyframe_requested = False
            elapsed = await loop.run_in_executor(
                None, self._encode_rgb_and_send, frame, timestamp, keyframe,
            )
            encode_ms = encode_ms * 0.9 + elapsed * 0.1
            keyframe = False
            frame_index += 1
            frames += 1
            frames, window = self._update_video_stats(frames, encode_ms, window)

            # Hysteresis: downgrade after 1.5s of a saturated encoder budget,
            # upgrade only after 8s of clear headroom. Avoid oscillating on a
            # single expensive frame (an IDR is always slower than a P-frame).
            budget_ms = interval * 1000.0
            check = time.monotonic()
            changed = False
            if encode_ms > budget_ms * 0.85:
                slow_since = check if slow_since <= 0 else slow_since
                fast_since = 0.0
                if check - slow_since >= 1.5 and fps > 30:
                    fps = 60 if fps > 60 else 30
                    changed = True
            elif encode_ms < budget_ms * 0.55:
                fast_since = check if fast_since <= 0 else fast_since
                slow_since = 0.0
                if check - fast_since >= 8.0 and fps < target_fps:
                    fps = min(target_fps, 60 if fps < 60 else target_fps)
                    changed = True
            else:
                slow_since = 0.0
                fast_since = 0.0
            if changed:
                interval = 1.0 / fps
                keyframe_every = max(fps // 2, 15)
                deadline = check
                print(f"[mirror] 自适应帧率 {fps}fps "
                      f"(编码 {encode_ms:.1f}ms)", flush=True)

            next_deadline = deadline + interval
            delay = next_deadline - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            deadline = next_deadline

    async def _push_video_loop(self, loop) -> None:
        """File playback: media-PTS pacing, never drop frames.

        Two fixes over the old wall-clock loop:
        1. RTP timestamps come from the FILE's PTS (same clock as audio), so
           a 30fps file renders at 30fps and stays in sync after seek.
        2. No "skip when behind" guard — that logic belongs to live capture.
           Dropping file frames is exactly what produced the stutter and the
           843 skipped-frame counter. If encode is slow, playback simply
           falls behind real time rather than tearing the file apart.
        """
        fps = self._source.fps
        keyframe_every = max(int(fps) // 2, 15)
        origin = time.monotonic()
        frame_index = 0
        frames = 0
        window = origin
        encode_ms = 0.0
        self.stats["skipped"] = 0
        keyframe = True
        seen_epoch = self._seek_epoch
        while self._running:
            # Decode on the single-thread executor: seek() shares it, so a
            # container reposition can never race a decode (PyAV is not
            # thread-safe, this was the old "Invalid data" crash).
            decode_epoch = self._seek_epoch
            try:
                frame, pts = await loop.run_in_executor(
                    self._decode_executor, self._source.next_frame_raw,
                )
            except (MediaEOF, StopIteration):
                # Reaching EOF is normal playback completion, not an error.
                # Notify the controller once so it can switch the receiver
                # back to live mirror instead of leaving a black/frozen frame
                # and a spurious "出错" badge in the panel.
                print("[push] 片源播放完毕，准备切回屏幕镜像", flush=True)
                if self.on_end is not None:
                    try:
                        self.on_end()
                    except Exception as exc:
                        print(f"[push] 播放结束回调失败: {exc}", flush=True)
                break
            if frame is None:
                await asyncio.sleep(0)
                continue

            # If a seek completed while this frame was being decoded, this is
            # a stale pre-seek frame. Dropping it keeps the forced-IDR request
            # for the FIRST frame from the new position instead of spending it
            # on an old frame that the receiver is about to discard.
            if decode_epoch != self._seek_epoch:
                continue

            timestamp = int(pts * CLOCK_VIDEO) & 0xFFFFFFFF
            if self._seek_epoch != seen_epoch:
                seen_epoch = self._seek_epoch
                keyframe = True
                frame_index = 0  # restart periodic-IDR schedule at new spot
                origin = time.monotonic()  # media clock restarts at t=0 after seek
            elif self._keyframe_requested or frame_index % keyframe_every == 0:
                keyframe = True
            self._keyframe_requested = False
            elapsed = await loop.run_in_executor(
                None, self._encode_frame_and_send, frame, timestamp, keyframe,
            )
            encode_ms = encode_ms * 0.9 + elapsed * 0.1
            keyframe = False
            frame_index += 1
            frames += 1
            frames, window = self._update_video_stats(frames, encode_ms, window)

            # Pace against wall clock using the file's own frame timing.
            # If we are late, do NOT skip: catch up by sending the next frame
            # immediately, keeping every frame of the file intact.
            delay = origin + frame_index / fps - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)

    def request_keyframe(self) -> None:
        self._keyframe_requested = True

    async def seek(self, seconds: float) -> float:
        """Jump to a new media position WITHOUT renegotiating the stream.

        Rebuilding the session (new start -> new SurfaceView size) is exactly
        what used to trigger the hot-switch race fixed in the previous round,
        so seek only moves the demux position, forces an IDR and asks the
        receiver to drop its half-assembled AU. Encoder, SPS/PPS, SSRC and
        UDP ports all stay untouched.
        """
        if self.mode != "push" or self._source is None:
            return 0.0
        loop = asyncio.get_running_loop()
        pos = await loop.run_in_executor(
            self._decode_executor, self._source.seek, float(seconds),
        )
        self._keyframe_requested = True
        self._seek_epoch += 1
        if self._send_message is not None:
            try:
                await self._send_message(make_flush(pos))
            except Exception:
                pass
        return pos

    async def _progress_loop(self, send_message) -> None:
        """Position heartbeat: the only clock for the seek bar and subtitles."""
        while self._running:
            await asyncio.sleep(0.5)
            if self.mode != "push":
                continue
            pos = float(getattr(self._source, "position", 0.0) or 0.0)
            try:
                await send_message(make_progress(pos, self.duration))
            except Exception:
                pass

    async def _audio_loop(self, loop) -> None:
        timestamp = 0
        expected = 0
        origin = time.monotonic()
        frame_duration = (
            self._audio_encoder.frame_size / self._audio_encoder.sample_rate
        )
        local_epoch = self._seek_epoch
        try:
            while self._running:
                if self.mode == "push" and local_epoch != self._seek_epoch:
                    # seek() moved the file: restart wall-clock pacing so audio
                    # does not dump a burst of buffered frames after the jump.
                    local_epoch = self._seek_epoch
                    expected = 0
                    origin = time.monotonic()
                pcm = await loop.run_in_executor(
                    self._decode_executor, self._audio_source.read,
                )
                if pcm is None:
                    await asyncio.sleep(0.02)
                    continue
                if self.mode == "push":
                    # Use the file's audio media clock so A/V share one origin
                    # with the video PTS (critical after seek).
                    timestamp = int(
                        self._source.audio_position * CLOCK_AUDIO
                    ) & 0xFFFFFFFF
                packets = await loop.run_in_executor(
                    None, self._audio_encoder.encode, pcm, timestamp,
                )
                for packet in packets:
                    self.streamer.send_audio(packet, timestamp)
                if self.mode == "mirror":
                    timestamp = (
                        timestamp + self._audio_encoder.frame_size
                    ) & 0xFFFFFFFF
                # Both modes pace to wall time from the file/PCM sample clock;
                # push timestamps come from the file's audio PTS above.
                expected += 1
                delay = origin + expected * frame_duration - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
        except Exception as exc:
            self.error = str(exc)

    async def _stats_loop(self, send_message) -> None:
        previous = 0
        while self._running:
            await asyncio.sleep(1.0)
            current = self.streamer.bytes_sent
            self.stats["bitrate_kbps"] = round((current - previous) * 8 / 1000)
            previous = current
            self.stats["dropped"] = self.streamer.dropped
            try:
                await send_message(make_stats(
                    self.stats["latency_ms"], self.stats["fps"],
                    self.stats["bitrate_kbps"], self.stats["dropped"],
                    int(self.stats["encode_ms"]), self.stats["skipped"],
                ))
            except Exception:
                pass

    def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            task.cancel()
        self._tasks.clear()
        if self.streamer is not None:
            self.streamer.close()
        # The decode worker MUST finish before the PyAV containers are closed.
        # A worker still inside next_frame()/read_audio() while av.close()
        # frees the container is a use-after-free that segfaults ffmpeg
        # intermittently. wait=True blocks the event loop briefly (one decode
        # at most) but makes teardown deterministic.
        if self._decode_executor is not None:
            try:
                self._decode_executor.shutdown(wait=True, cancel_futures=True)
            except TypeError:
                self._decode_executor.shutdown(wait=True)
            self._decode_executor = None
        if self._source is not None:
            closer = getattr(self._source, "stop", None) or getattr(
                self._source, "close", None,
            )
            if closer:
                closer()
        if self._audio_source is not None:
            self._audio_source.stop()
        if self._encoder is not None:
            self._encoder.close()
        if self._audio_encoder is not None:
            self._audio_encoder.close()
