"""DXGI desktop capture using dxcam."""
from __future__ import annotations

# dxcam keeps a single DXCamera per (device, output, backend) in a module-level
# cache. Calling dxcam.create() again while that instance is alive only prints
# "DXCamera instance already exists ... returning existing instance" and hands
# back the very same object. Every mirror -> push -> mirror switch used to
# build a fresh ScreenSource and call create() again, which flooded the console
# with that warning. Keep one process-wide camera and only start/stop it.
# All mirror sessions capture the same output in the same format, so reusing
# it is safe (target_fps is a start() argument, not a create() argument).
_shared_camera = None


def _get_camera():
    global _shared_camera
    if _shared_camera is None:
        import dxcam  # Imported lazily: soundcard locks the COM apartment first.

        _shared_camera = dxcam.create(
            output_idx=0, output_color="RGB", processor_backend="numpy",
        )
    return _shared_camera


class ScreenSource:
    """Captures the primary monitor at the requested frame rate."""

    def __init__(self, target_fps: int = 60) -> None:
        self._target_fps = target_fps
        self._camera = None
        self._running = False
        self._last_frame = None

    def start(self) -> None:
        camera = _get_camera()
        self._camera = camera
        if not self._running:
            camera.start(target_fps=self._target_fps, video_mode=True)
            self._running = True
        first = camera.grab()
        if first is not None and first.size:
            self._last_frame = first

    def read(self):
        if not self._running or self._camera is None:
            return None
        frame = self._camera.get_latest_frame()
        if frame is not None and frame.size:
            self._last_frame = frame
        return self._last_frame

    def stop(self) -> None:
        self._running = False
        # Never call create() here and never drop the shared instance: dxcam
        # caches it, so a fresh create() would only re-print the warning.
        # Just stop grabbing; the next mirror session reuses this camera.
        if self._camera is not None:
            try:
                self._camera.stop()
            except Exception:
                pass

    def size(self) -> tuple[int, int]:
        frame = self.read()
        if frame is None:
            return (1920, 1080)
        return (int(frame.shape[1]), int(frame.shape[0]))
