"""Generate all LANCast icon assets from branding/lancast.svg.

Build-time helper only. Requires ``pip install resvg-py`` into ./_tools:
    python -m pip install --target branding/_tools resvg-py
Then run:
    python branding/build_icons.py
"""
from __future__ import annotations

import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BRAND = ROOT / "branding"
TOOLS = BRAND / "_tools"
import sys  # noqa: E402

sys.path.insert(0, str(TOOLS))
import resvg_py  # noqa: E402

def render(svg: str, size: int, out: Path) -> bytes:
    png = resvg_py.svg_to_bytes(svg_string=svg, width=size, height=size)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(png)
    return png


def png_size(data: bytes) -> tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    return struct.unpack(">II", data[16:24])


def build_ico(entries: list[tuple[int, int, bytes]], out: Path) -> None:
    """ICO container with PNG-compressed entries (supported by modern Windows)."""
    header = struct.pack("<HHH", 0, 1, len(entries))
    offset = 6 + 16 * len(entries)
    directory = bytearray()
    payload = bytearray()
    for width, height, data in entries:
        directory += struct.pack(
            "<BBBBHHII",
            width if width < 256 else 0,
            height if height < 256 else 0,
            0, 0, 1, 32, len(data), offset,
        )
        payload += data
        offset += len(data)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(header + bytes(directory) + bytes(payload))


def main() -> None:
    source = (BRAND / "lancast.svg").read_text(encoding="utf-8")
    round_svg = source.replace('rx="224"', 'rx="512"')
    # Adaptive foreground: content only, no opaque background/glow.
    foreground_svg = "\n".join(
        line for line in source.splitlines()
        if 'width="1024" height="1024"' not in line
        and 'cx="760"' not in line
    )

    # Windows icon (exe + taskbar). PNG-compressed ICO keeps gradients/alpha.
    ico_entries = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        data = render(source, size, BRAND / f"icon_{size}.png")
        ico_entries.append((size, size, data))
    build_ico(ico_entries, BRAND / "lancast.ico")
    print("Generated", BRAND / "lancast.ico")

    # Android legacy launcher icons.
    res = ROOT / "receiver" / "app" / "src" / "main" / "res"
    densities = {
        "mipmap-mdpi": 48,
        "mipmap-hdpi": 72,
        "mipmap-xhdpi": 96,
        "mipmap-xxhdpi": 144,
        "mipmap-xxxhdpi": 192,
    }
    for folder, size in densities.items():
        render(source, size, res / folder / "ic_launcher.png")
        render(round_svg, size, res / folder / "ic_launcher_round.png")
    print("Generated legacy launcher icons")

    # Adaptive icon foreground (108dp canvas at each density).
    adaptive = {
        "mipmap-mdpi": 108,
        "mipmap-hdpi": 162,
        "mipmap-xhdpi": 216,
        "mipmap-xxhdpi": 324,
        "mipmap-xxxhdpi": 432,
    }
    for folder, size in adaptive.items():
        render(foreground_svg, size, res / folder / "ic_launcher_foreground.png")
    print("Generated adaptive icon foregrounds")

    # Shared 512px PNG (useful for docs / store listings).
    render(source, 512, BRAND / "lancast_512.png")


if __name__ == "__main__":
    main()
