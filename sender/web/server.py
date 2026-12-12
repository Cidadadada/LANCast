"""HTTP routes for the local control panel."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from aiohttp import web

VIDEO_SUFFIXES = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".ts", ".m4v"}


def _open_file_dialog(kind: str = "video") -> dict:
    """Open a native Windows "Open File" dialog and return the chosen path.

    Runs in a worker thread (via asyncio.to_thread) so the modal dialog never
    blocks the aiohttp event loop / active stream. Uses the Win32 common dialog
    directly through ctypes, avoiding a tkinter dependency. ``kind`` selects
    the video or subtitle filter.
    """
    if os.name != "nt":
        return {"ok": False, "error": "原生文件对话框仅支持 Windows"}
    try:
        import ctypes
        from ctypes import wintypes

        class OPENFILENAMEW(ctypes.Structure):
            _fields_ = [
                ("lStructSize", wintypes.DWORD),
                ("hwndOwner", wintypes.HWND),
                ("hInstance", wintypes.HINSTANCE),
                ("lpstrFilter", wintypes.LPCWSTR),
                ("lpstrCustomFilter", wintypes.LPWSTR),
                ("nMaxCustFilter", wintypes.DWORD),
                ("nFilterIndex", wintypes.DWORD),
                ("lpstrFile", wintypes.LPWSTR),
                ("nMaxFile", wintypes.DWORD),
                ("lpstrFileTitle", wintypes.LPWSTR),
                ("nMaxFileTitle", wintypes.DWORD),
                ("lpstrInitialDir", wintypes.LPCWSTR),
                ("lpstrTitle", wintypes.LPCWSTR),
                ("Flags", wintypes.DWORD),
                ("nFileOffset", wintypes.WORD),
                ("nFileExtension", wintypes.WORD),
                ("lpstrDefExt", wintypes.LPCWSTR),
                ("lCustData", wintypes.LPARAM),
                ("lpfnHook", ctypes.c_void_p),
                ("lpTemplateName", wintypes.LPCWSTR),
                ("pvReserved", ctypes.c_void_p),
                ("dwReserved", wintypes.DWORD),
                ("FlagsEx", wintypes.DWORD),
            ]

        OFN_EXPLORER = 0x00080000
        OFN_FILEMUSTEXIST = 0x00001000
        OFN_PATHMUSTEXIST = 0x00000800
        OFN_HIDEREADONLY = 0x00000004
        OFN_ENABLESIZING = 0x00800000

        # NULL-separated pairs, terminated by a double NULL.
        if kind == "subtitle":
            filter_text = (
                "字幕文件 (*.srt;*.ass;*.ssa;*.vtt)"
                "\0*.srt;*.ass;*.ssa;*.vtt\0"
                "所有文件 (*.*)\0*.*\0\0"
            )
            dialog_title = "选择字幕文件"
        else:
            filter_text = (
                "视频文件 (*.mp4;*.mkv;*.avi;*.mov;*.webm;*.flv;*.ts;*.m4v)"
                "\0*.mp4;*.mkv;*.avi;*.mov;*.webm;*.flv;*.ts;*.m4v\0"
                "所有文件 (*.*)\0*.*\0\0"
            )
            dialog_title = "选择要推送的视频文件"
        file_buffer = ctypes.create_unicode_buffer(32768)

        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = None
        ofn.lpstrFilter = filter_text
        ofn.nFilterIndex = 1
        # Cast the buffer to LPWSTR so it matches the field type exactly.
        ofn.lpstrFile = ctypes.cast(file_buffer, wintypes.LPWSTR)
        ofn.nMaxFile = len(file_buffer)
        ofn.lpstrTitle = dialog_title
        ofn.Flags = OFN_EXPLORER | OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_HIDEREADONLY | OFN_ENABLESIZING

        get_open_name = ctypes.windll.comdlg32.GetOpenFileNameW
        get_open_name.argtypes = [ctypes.POINTER(OPENFILENAMEW)]
        get_open_name.restype = wintypes.BOOL
        ok = get_open_name(ctypes.byref(ofn))
        if not ok:
            # CommDlgExtendedError == 0 means the user cancelled.
            return {"ok": False, "error": "已取消", "cancelled": True}
        path = file_buffer.value
        if not path:
            return {"ok": False, "error": "未选择文件"}
        return {"ok": True, "path": path}
    except Exception as exc:
        return {"ok": False, "error": f"打开对话框失败: {exc}"}


async def _pick_file(request: web.Request) -> web.Response:
    result = await asyncio.to_thread(_open_file_dialog, "video")
    return web.json_response(result)


async def _pick_subtitle(request: web.Request) -> web.Response:
    result = await asyncio.to_thread(_open_file_dialog, "subtitle")
    return web.json_response(result)


async def _index(request: web.Request) -> web.Response:
    return web.FileResponse(Path(__file__).parent / "index.html")


async def _favicon(request: web.Request) -> web.Response:
    return web.FileResponse(Path(__file__).parent / "favicon.svg")


async def _status(request: web.Request) -> web.Response:
    return web.json_response(request.app["controller"].status())


async def _config(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    err = request.app["controller"].configure(payload)
    if err:
        return web.json_response({"ok": False, **err})
    return web.json_response({"ok": True})


async def _media(request: web.Request) -> web.Response:
    controller = request.app["controller"]
    files = []
    folder = controller.media_dir
    if folder is not None and folder.exists():
        for entry in sorted(folder.iterdir()):
            if entry.is_file() and entry.suffix.lower() in VIDEO_SUFFIXES:
                files.append({"name": entry.name, "path": str(entry)})
    return web.json_response({"files": files})


async def _browse(request: web.Request) -> web.Response:
    path = request.query.get("path")
    return web.json_response(request.app["controller"].browse(path))


async def _push(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    path = payload.get("path")
    if not isinstance(path, str) or not path:
        return web.json_response({"ok": False, "error": "缺少文件路径"}, status=400)
    subtitle = payload.get("subtitle")
    if not isinstance(subtitle, str):
        subtitle = None
    return web.json_response(
        request.app["controller"].start_push(path, subtitle)
    )


async def _stop(request: web.Request) -> web.Response:
    return web.json_response(request.app["controller"].stop_push())


async def _seek(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    try:
        pos = float(payload.get("pos", 0))
    except (TypeError, ValueError):
        return web.json_response({"ok": False, "error": "无效的时间位置"}, status=400)
    return web.json_response(await request.app["controller"].seek(pos))


def create_web_app(controller) -> web.Application:
    """Control panel on WEB_PORT."""
    app = web.Application()
    app["controller"] = controller
    app.router.add_get("/", _index)
    app.router.add_get("/favicon.svg", _favicon)
    app.router.add_get("/api/status", _status)
    app.router.add_post("/api/config", _config)
    app.router.add_get("/api/media", _media)
    app.router.add_get("/api/browse", _browse)
    app.router.add_post("/api/pick-file", _pick_file)
    app.router.add_post("/api/pick-subtitle", _pick_subtitle)
    app.router.add_post("/api/push", _push)
    app.router.add_post("/api/stop", _stop)
    app.router.add_post("/api/seek", _seek)
    return app


def create_signal_app(controller) -> web.Application:
    """Signaling WebSocket on SIGNALING_PORT."""
    app = web.Application()
    app.router.add_get("/ws", controller.websocket_handler)
    return app
