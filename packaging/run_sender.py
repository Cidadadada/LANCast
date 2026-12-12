"""PyInstaller entry point for the LANCast sender.

Bundles the whole sender into one standalone Windows .exe. No Python install,
no venv, no network required on the target machine.
"""
import os
import sys
import threading
import time
import traceback
import webbrowser

# PyInstaller --onefile extracts bundled data to sys._MEIPASS. Make sure the
# packaged sender package is importable ahead of anything on the host.
if getattr(sys, "frozen", False):
    bundle_dir = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    sys.path.insert(0, bundle_dir)
    os.chdir(os.path.dirname(sys.executable))

from sender.main import main  # noqa: E402


def _prepare_console() -> None:
    """Keep the console window predictable on Windows.

    QuickEdit mode pauses the whole process when somebody clicks inside the
    window to select/copy log lines; the next key press then appears to
    "close" the sender. Disable QuickEdit and give the window a clear title.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.SetConsoleTitleW("[#] LANCast Sender - keep this window open")
        std_input = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(std_input, ctypes.byref(mode)):
            enable_quick_edit = 0x0040
            enable_extended_flags = 0x0080
            new_mode = (mode.value & ~enable_quick_edit) | enable_extended_flags
            kernel32.SetConsoleMode(std_input, new_mode)
    except Exception:
        # Console tweaks are best-effort; never block startup on them.
        pass


def _open_panel() -> None:
    """Open the control panel shortly after the server binds its port."""
    time.sleep(3)
    webbrowser.open("http://localhost:42104")


def run() -> None:
    _prepare_console()
    print("[#] LANCast sender starting. Control panel: http://localhost:42104", flush=True)
    print("Keep this window open. Close it to stop the sender.", flush=True)
    # LANCAST_NO_BROWSER=1 is useful for silent/headless smoke tests.
    if os.environ.get("LANCAST_NO_BROWSER") != "1":
        threading.Thread(target=_open_panel, daemon=True).start()
    try:
        main()
    except KeyboardInterrupt:
        print("\nCtrl+C received. Stopping LANCast sender.")
    except Exception:
        print("\nFatal error in LANCast sender:")
        traceback.print_exc()
    finally:
        # Do not let the window vanish before the user can read an error.
        # Only wait on a real interactive console (not pipes / task runners).
        try:
            if sys.stdin is not None and sys.stdin.isatty():
                input("Sender stopped. Press Enter to close this window...")
        except (EOFError, OSError):
            pass


if __name__ == "__main__":
    run()
