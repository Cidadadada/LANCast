"""End-to-end smoke test: local sender + simulated receiver.

Run: python tests/test_e2e.py
Starts the real sender process, negotiates over WebSocket, captures RTP
packets over UDP and validates H.264 / AAC payloads.
"""
import asyncio
import json
import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import aiohttp

from sender.config import AUDIO_PORT, VIDEO_PORT
from sender.protocol import decode_message, reassemble_h264, unpack_rtp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


async def read_udp(sock, queue):
    loop = asyncio.get_running_loop()
    while True:
        try:
            data, _ = await loop.run_in_executor(None, sock.recvfrom, 65535)
        except OSError:
            return
        packet = unpack_rtp(data)
        if packet is not None:
            await queue.put(packet)


async def main():
    proc = None
    if os.environ.get("SKIP_LAUNCH") != "1":
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "sender.main",
            cwd=ROOT,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.sleep(2.5)
    video_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    audio_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    video_sock.bind(("127.0.0.1", VIDEO_PORT))
    audio_sock.bind(("127.0.0.1", AUDIO_PORT))
    video_sock.settimeout(5)
    audio_sock.settimeout(5)
    loop = asyncio.get_running_loop()
    try:
        async with aiohttp.ClientSession() as session:
            mode = os.environ.get("CAST_MODE", "mirror")
            config = {"quality": "720p60", "mode": mode}
            if os.environ.get("CAST_MEDIA"):
                config["media_path"] = os.environ["CAST_MEDIA"]
            async with session.post(
                "http://127.0.0.1:42104/api/config", json=config,
            ) as response:
                print("config:", response.status, mode)

            async with session.ws_connect("ws://127.0.0.1:42101/ws") as ws:
                hello = json.dumps({
                    "t": "hello", "v": 1, "id": "test-receiver",
                    "name": "测试投影",
                    "display": {"w": 1920, "h": 1080, "fps": 60},
                    "codecs": ["h264"], "audio": ["aac"],
                })
                await ws.send_str(hello)
                start = decode_message((await ws.receive_str()).encode())
                print("start:", start["t"], start["video"]["w"],
                      start["video"]["h"], start["audio"]["codec"])

                await ws.send_str(json.dumps({"t": "ready"}))

                video_packets = []
                audio_packets = []
                queue: asyncio.Queue = asyncio.Queue()
                readers = [
                    asyncio.create_task(read_udp(video_sock, queue)),
                    asyncio.create_task(read_udp(audio_sock, queue)),
                ]
                deadline = loop.time() + 3.0
                while loop.time() < deadline and (
                    len(video_packets) < 40 or len(audio_packets) < 10
                ):
                    try:
                        packet = await asyncio.wait_for(queue.get(), timeout=0.5)
                    except asyncio.TimeoutError:
                        continue
                    if packet.payload_type == 96:
                        video_packets.append(packet)
                    elif packet.payload_type == 97:
                        audio_packets.append(packet)
                for reader in readers:
                    reader.cancel()

                print("video RTP packets:", len(video_packets))
                print("audio RTP packets:", len(audio_packets))
                if video_packets:
                    payloads = [p.payload for p in video_packets]
                    nals = reassemble_h264(payloads)
                    types = sorted({nal[0] & 0x1F for nal in nals if nal})
                    print("NAL types:", types)
                    print("RTP seq range:", video_packets[0].seq,
                          "->", video_packets[-1].seq)
                await ws.send_str(json.dumps({"t": "stop"}))
    finally:
        video_sock.close()
        audio_sock.close()
        if proc is not None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                proc.kill()


if __name__ == "__main__":
    asyncio.run(main())
