"""LANCast sender entry point.

Run: python -m sender.main
"""
from __future__ import annotations

import asyncio
import socket
import time
import traceback
import uuid
from pathlib import Path

from aiohttp import WSMsgType, web

from .config import DEFAULT_QUALITY, QUALITY_PRESETS, SIGNALING_PORT, WEB_PORT
from .net.discovery import BeaconBroadcaster
from .protocol import decode_message, encode_message, make_start
from .session import CastSession
from .web.server import create_signal_app, create_web_app


class CastController:
    """Owns discovery, signaling and the active session."""

    def __init__(self) -> None:
        self.sender_id = str(uuid.uuid4())
        self.name = socket.gethostname()
        self.mode = "mirror"
        self.quality = DEFAULT_QUALITY
        self.media_path: str | None = None
        self.subtitle_path: str | None = None
        self.media_dir: Path | None = None
        self.session: CastSession | None = None
        self._ws: web.WebSocketResponse | None = None
        self._peer: str | None = None
        self._ping_time = 0.0
        self._last_error: str | None = None
        # Quality changes renegotiate the live session. In push mode we resume
        # at the old media position instead of restarting the file at 0.
        self._pending_seek: float | None = None
        # Rapid quality/mode clicks used to send several `start` frames in a
        # row. The receiver's SurfaceView/codec teardown could not keep up and
        # crashed, so all renegotiations are debounced and serialised here.
        self._restart_task: asyncio.Task | None = None
        self._restart_lock = asyncio.Lock()
        self._restart_generation = 0

    def status(self) -> dict:
        if self.session is not None:
            state = "STREAMING" if self.session._running else "BUFFERING"
            stats = self.session.stats
            error = self.session.error or self._last_error
            encoder = self.session._encoder
            video = self.session.video_info or {}
            duration = float(self.session.duration or 0.0)
            source = getattr(self.session, "_source", None)
            position = (
                float(getattr(source, "position", 0.0) or 0.0)
                if self.mode == "push" else 0.0
            )
        else:
            state = "CONNECTED" if self._ws is not None else "IDLE"
            stats = {"fps": 0, "bitrate_kbps": 0, "dropped": 0, "latency_ms": 0}
            error = self._last_error
            encoder = None
            video = {}
            duration = 0.0
            position = 0.0
        return {
            "status": state,
            "mode": self.mode,
            "quality": self.quality,
            "receiver": self._peer,
            "stats": stats,
            "error": error,
            # "hardware" stays boolean for backward compatibility; "encoder"
            # names the actual backend (NVENC/AMF/QSV/MediaFoundation/x264).
            "hardware": encoder.hardware if encoder is not None else None,
            "encoder": encoder.encoder_name if encoder is not None else None,
            "resolution": (f"{video['width']}x{video['height']}"
                           if video.get("width") else ""),
            "source_resolution": (f"{video['source_width']}x{video['source_height']}"
                                  if video.get("source_width") else ""),
            "target_fps": video.get("fps", 0),
            "quality_active": video.get("preset", ""),
            "sender_id": self.sender_id,
            "name": self.name,
            "duration": duration,
            "position": position,
            "has_subtitle": bool(self.subtitle_path),
        }

    def configure(self, payload: dict) -> dict | None:
        """Apply quality, renegotiating an active stream when it changes.

        Pushing is still an explicit action: this method never starts a stream
        or changes mode/path.  It only updates the quality preset and, if a
        receiver is already streaming, rebuilds the session so the new encode
        size/fps takes effect immediately (as the control panel promises).
        """
        target = payload.get("quality")
        changed = bool(target in QUALITY_PRESETS and target != self.quality)
        if changed:
            self.quality = target
        self._last_error = None
        if not changed:
            return None

        resume = 0.0
        if self.session is not None and self.mode == "push":
            source = getattr(self.session, "_source", None)
            resume = float(getattr(source, "position", 0.0) or 0.0)
        if self.mode == "push" and resume > 0.0:
            self._pending_seek = resume
        self._schedule_restart()
        return None

    def browse(self, path: str | None) -> dict:
        """List directories and video files at *path* on the sender machine."""
        from .web.server import VIDEO_SUFFIXES
        target = Path(path) if path else Path.home()
        try:
            target = target.expanduser().resolve()
            if not target.is_dir():
                target = target.parent
            entries = []
            for entry in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                if entry.name.startswith("."):
                    continue
                if entry.is_dir():
                    entries.append({"name": entry.name + "/", "path": str(entry), "dir": True})
                elif entry.is_file() and entry.suffix.lower() in VIDEO_SUFFIXES:
                    entries.append({"name": entry.name, "path": str(entry), "dir": False})
            return {"ok": True, "path": str(target), "parent": str(target.parent),
                    "entries": entries}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "path": str(target),
                    "parent": str(target.parent), "entries": []}

    def _cancel_restart(self) -> None:
        """Drop a queued hot switch (e.g. the receiver reconnected first)."""
        self._restart_generation += 1
        task = self._restart_task
        if task is not None and not task.done():
            task.cancel()
        self._restart_task = None

    def _schedule_restart(self, delay: float = 0.35) -> None:
        """Coalesce rapid quality/mode changes into one session rebuild.

        The Android receiver must release a SurfaceView, two decoders and two
        UDP sockets for every `start`. Several `start` frames within a few
        hundred milliseconds made that teardown race and could kill the app.
        Waiting for a short quiet period is enough to collapse a burst of
        select changes into the single state the user actually chose.
        """
        self._restart_generation += 1
        generation = self._restart_generation
        task = self._restart_task
        if task is not None and not task.done():
            task.cancel()

        async def runner() -> None:
            try:
                await asyncio.sleep(delay)
                async with self._restart_lock:
                    if generation != self._restart_generation:
                        return
                    self._restart_task = None
                    self._restart_session()
            except asyncio.CancelledError:
                return
            except Exception as exc:
                self._last_error = str(exc)
                print(f"[switch] 重新协商失败: {exc}", flush=True)

        self._restart_task = asyncio.create_task(runner())

    def _wire_session(self, session: CastSession) -> None:
        """Bind the EOF hook to this exact session, not whichever is current."""
        session.on_end = lambda ended=session: self._on_push_end(ended)

    def _on_push_end(self, ended: CastSession) -> None:
        """Pushed file reached EOF: switch back to mirror on its own.

        A late callback from an already replaced session is ignored, so a
        manual stop/quality switch can never be overridden by the old file.
        """
        if self.session is not ended or self.mode != "push":
            return
        self.mode = "mirror"
        self.media_path = None
        self.subtitle_path = None
        self._last_error = None
        self._pending_seek = None
        print("[push] 视频播放结束，自动切回屏幕镜像", flush=True)
        self._schedule_restart(0.15)

    def _restart_session(self) -> dict:
        """Stop the current session and negotiate a fresh one with the receiver.

        Sends a new `start` so the receiver tears down old decoders/UDP sockets
        and replies `ready`, which triggers begin() in the WS handler.  This is
        the single path used for push->push, mirror->push and push->mirror so
        every source switch is a clean, uniform renegotiation.  Returns an
        error dict on failure; empty dict when OK or when no receiver is
        connected (the next hello then builds the session).
        """
        self._stop_session()
        if self._ws is None or self._ws.closed:
            return {}
        try:
            session = CastSession(
                self._peer, self.mode, self.quality, self.media_path,
                subtitle_path=self.subtitle_path,
            )
            self._wire_session(session)
            media = session.prepare()
            self.session = session
            self._last_error = None
            asyncio.create_task(self._send(make_start(
                media["video"], media["audio"],
                media.get("duration", 0.0), media.get("seekable", False),
                media.get("cues", []),
            )))
            return {}
        except Exception as exc:
            self._last_error = str(exc)
            # Print the full traceback so a bad/unsupported video file is
            # diagnosable from the console instead of silently degrading.
            print(f"[push] 准备推送失败: {exc}")
            traceback.print_exc()
            # Keep controller consistent with the failed state: if push
            # preparation failed, fall back to mirror so the receiver can
            # still reconnect instead of being stuck.
            if self.mode == "push":
                self.mode = "mirror"
                self.media_path = None
                self.subtitle_path = None
            return {"error": str(exc)}

    def start_push(self, path: str, subtitle_path: str | None = None) -> dict:
        """Select a file and start pushing it immediately if a receiver is connected."""
        candidate = Path(path).expanduser()
        if not candidate.is_file():
            return {"ok": False, "error": f"文件不存在: {path}"}
        self.media_path = str(candidate)
        self.subtitle_path = subtitle_path or None
        self.mode = "push"
        self._last_error = None
        self._pending_seek = None
        self._schedule_restart()
        return {"ok": True, "path": str(candidate), "mode": "push"}

    def stop_push(self) -> dict:
        """Stop pushing and switch straight back to live mirror."""
        self.mode = "mirror"
        self.media_path = None
        self.subtitle_path = None
        self._last_error = None
        self._pending_seek = None
        self._schedule_restart()
        return {"ok": True, "mode": "mirror"}

    async def seek(self, pos: float) -> dict:
        """Control-panel seek entry point; shares CastSession.seek with WS."""
        if self.mode != "push" or self.session is None:
            return {"ok": False, "error": "当前未在视频推送模式"}
        try:
            actual = await self.session.seek(float(pos))
            return {"ok": True, "pos": actual}
        except Exception as exc:
            self._last_error = str(exc)
            return {"ok": False, "error": str(exc)}

    def _stop_session(self) -> None:
        if self.session is not None:
            self.session.stop()
            self.session = None

    async def _send(self, payload: bytes | str) -> None:
        """Send a signaling text frame.

        CastSession passes JSON strings here (its "ready"/stats messages),
        while other callers may pass UTF-8 bytes. aiohttp's send_str needs a
        str, so normalise both instead of assuming bytes.
        """
        if self._ws is not None and not self._ws.closed:
            text = payload if isinstance(payload, str) else payload.decode("utf-8")
            await self._ws.send_str(text)

    async def websocket_handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self._ws = ws
        self._peer = request.remote
        try:
            async for message in ws:
                if message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                    break
                if message.type != WSMsgType.TEXT:
                    continue
                raw = (
                    message.data.encode("utf-8")
                    if isinstance(message.data, str) else message.data
                )
                packet = decode_message(raw)
                if packet is None:
                    continue
                kind = packet.get("t")

                if kind == "hello":
                    # A reconnect supersedes any queued hot switch. Serialise
                    # with scheduled rebuilds so two starts can never overlap.
                    self._cancel_restart()
                    self._pending_seek = None
                    async with self._restart_lock:
                        self._stop_session()
                        try:
                            session = CastSession(
                                self._peer, self.mode, self.quality, self.media_path,
                                subtitle_path=self.subtitle_path,
                            )
                            self._wire_session(session)
                            media = session.prepare()
                            self.session = session
                            self._last_error = None
                            await ws.send_str(make_start(
                                media["video"], media["audio"],
                                media.get("duration", 0.0),
                                media.get("seekable", False),
                                media.get("cues", []),
                            ).decode("utf-8"))
                        except Exception as exc:
                            self._last_error = str(exc)
                            await ws.send_str(encode_message({
                                "t": "error", "message": str(exc),
                            }).decode("utf-8"))
                elif kind == "ready":
                    if self.session is not None:
                        await self.session.begin(self._send)
                        # A quality change renegotiated the stream; resume the
                        # file where it was instead of jumping back to 00:00.
                        pending = self._pending_seek
                        self._pending_seek = None
                        if pending and self.mode == "push":
                            asyncio.create_task(self.session.seek(pending))
                elif kind == "keyframe":
                    # Receiver hit packet loss and needs a fresh IDR to recover
                    # instead of waiting for the next scheduled GOP boundary.
                    if self.session is not None:
                        self.session.request_keyframe()
                elif kind == "seek":
                    # Receiver dragged the seek bar. Do NOT renegotiate: a new
                    # start would recreate the SurfaceView and reintroduce the
                    # hot-switch race. CastSession.seek only moves the demux
                    # position, forces an IDR and sends a flush.
                    if self.session is not None:
                        try:
                            await self.session.seek(float(packet.get("pos", 0)))
                        except (TypeError, ValueError):
                            pass
                elif kind == "ping":
                    self._ping_time = time.monotonic()
                    await ws.send_str(encode_message({"t": "pong"}).decode("utf-8"))
                elif kind == "pong":
                    if self._ping_time:
                        elapsed = time.monotonic() - self._ping_time
                        if self.session is not None:
                            self.session.stats["latency_ms"] = int(elapsed * 500)
                elif kind == "stop":
                    self._stop_session()
        finally:
            self._stop_session()
            self._ws = None
            self._peer = None
        return ws

    async def run(self) -> None:
        media_dir = Path.cwd() / "media"
        media_dir.mkdir(exist_ok=True)
        self.media_dir = media_dir
        capabilities = {
            "codecs": ["h264"],
            "audio": ["opus"],
            "res": [f"{p['width']}x{p['height']}@{p['fps']}"
                    for p in QUALITY_PRESETS.values() if p["width"] > 0]
                   + ["native@60", "native@30"],
        }
        broadcaster = BeaconBroadcaster(
            self.sender_id, self.name, capabilities,
        )
        beacon_task = asyncio.create_task(broadcaster.run())
        web_runner = web.AppRunner(create_web_app(self))
        await web_runner.setup()
        await web.TCPSite(web_runner, "0.0.0.0", WEB_PORT).start()
        signal_runner = web.AppRunner(create_signal_app(self))
        await signal_runner.setup()
        await web.TCPSite(signal_runner, "0.0.0.0", SIGNALING_PORT).start()
        print(f"[#] LANCast sender ready at http://localhost:{WEB_PORT}", flush=True)
        print(f"Device name: {self.name}", flush=True)
        try:
            await asyncio.Event().wait()
        finally:
            beacon_task.cancel()
            self._stop_session()
            await signal_runner.cleanup()
            await web_runner.cleanup()


def main() -> None:
    asyncio.run(CastController().run())


if __name__ == "__main__":
    main()
