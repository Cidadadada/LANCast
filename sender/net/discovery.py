"""UDP beacon broadcaster for LAN device discovery."""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import subprocess
from dataclasses import dataclass

from ..config import BEACON_INTERVAL, DISCOVERY_PORT, SIGNALING_PORT
from ..protocol import make_beacon

# Windows ipconfig prints two different label sets depending on system locale.
_IPV4_LABEL = r"(?:IPv4|IP|IPv4\s*地址|IP\s*地址)[^\n:]*[:：]\s*((?:\d{1,3}\.){3}\d{1,3})"
_MASK_LABEL = r"(?:子网掩码|Subnet\s*Mask|掩码)[^\n:]*[:：]\s*((?:\d{1,3}\.){3}\d{1,3})"


@dataclass(frozen=True)
class _Interface:
    ip: str
    broadcast: str


def _interfaces() -> list[_Interface]:
    """Enumerate local IPv4 interfaces and their directed broadcast addresses.

    A single 255.255.255.255 send goes out the default-route interface, which
    is often a virtual/VPN adapter rather than the LAN the receiver sits on.
    Sending to each interface's directed broadcast (e.g. 192.168.0.255) from a
    socket bound to that interface reaches the actual LAN segment.
    """
    try:
        out = subprocess.run(
            ["ipconfig"], capture_output=True, text=True,
            encoding="gbk", errors="ignore", timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []

    found: list[_Interface] = []
    seen: set[str] = set()
    # Each IPv4 line is followed (within a few hundred chars) by its mask.
    for ip, mask in re.findall(_IPV4_LABEL + r"[\s\S]{0,300}?" + _MASK_LABEL, out):
        if ip in seen:
            continue
        seen.add(ip)
        try:
            net = ipaddress.IPv4Network(f"{ip}/{mask}", strict=False)
        except ValueError:
            continue
        if net.is_loopback or net.is_link_local:
            continue
        found.append(_Interface(ip, str(net.broadcast_address)))
    return found


def broadcast_targets() -> list[tuple[str, str]]:
    """(bind_ip, target) pairs for every usable interface, plus fallback."""
    pairs: list[tuple[str, str]] = []
    for iface in _interfaces():
        pairs.append((iface.ip, iface.broadcast))
    # 0.0.0.0 lets the OS pick the default interface; keep it as a fallback
    # for networks where directed broadcast is blocked but limited works.
    pairs.append(("0.0.0.0", "255.255.255.255"))
    return pairs


class BeaconBroadcaster:
    """Announces this sender on every LAN segment every two seconds."""

    def __init__(self, sender_id: str, name: str,
                 capabilities: dict) -> None:
        self._payload = make_beacon(
            sender_id, name, SIGNALING_PORT, capabilities,
        )
        self._running = False
        self._sockets: list[tuple[socket.socket, str]] = []

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        for bind_ip, target in broadcast_targets():
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            try:
                sock.bind((bind_ip, 0))
            except OSError:
                sock.close()
                continue
            self._sockets.append((sock, target))
        self._running = True
        try:
            while self._running:
                for sock, target in self._sockets:
                    try:
                        await loop.run_in_executor(
                            None, sock.sendto, self._payload,
                            (target, DISCOVERY_PORT),
                        )
                    except OSError:
                        # One interface gone (e.g. WiFi toggled) must not kill
                        # discovery on the remaining ones.
                        pass
                await asyncio.sleep(BEACON_INTERVAL)
        finally:
            for sock, _ in self._sockets:
                sock.close()
            self._sockets.clear()
            self._running = False

    def stop(self) -> None:
        self._running = False
