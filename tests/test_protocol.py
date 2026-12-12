"""Protocol layer unit tests. Run: python -m unittest discover -s tests -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sender.config import PT_AAC, PT_H264
from sender.protocol import (
    decode_message,
    fragment_h264,
    make_beacon,
    make_flush,
    make_hello,
    make_progress,
    make_seek,
    make_start,
    pack_rtp,
    parse_beacon,
    reassemble_h264,
    unpack_rtp,
)


class RtpTests(unittest.TestCase):
    def test_roundtrip(self):
        payload = b"\x65\x88\x84\x00"
        packet = pack_rtp(7, 90000, 0x12345678, PT_H264, True, payload)
        parsed = unpack_rtp(packet)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.seq, 7)
        self.assertEqual(parsed.timestamp, 90000)
        self.assertEqual(parsed.ssrc, 0x12345678)
        self.assertEqual(parsed.payload_type, PT_H264)
        self.assertTrue(parsed.marker)
        self.assertEqual(parsed.payload, payload)

    def test_marker_clear(self):
        parsed = unpack_rtp(pack_rtp(0, 0, 1, PT_AAC, False, b"aac"))
        self.assertIsNotNone(parsed)
        self.assertFalse(parsed.marker)
        self.assertEqual(parsed.payload_type, PT_AAC)

    def test_reject_bad_input(self):
        self.assertIsNone(unpack_rtp(b""))
        self.assertIsNone(unpack_rtp(b"\x00" * 12))


class H264FragmentTests(unittest.TestCase):
    def test_small_nal_single_packet(self):
        nal = b"\x65" + b"x" * 100
        fragments = fragment_h264(nal, 1200)
        self.assertEqual(len(fragments), 1)
        self.assertEqual(fragments[0], nal)

    def test_large_nal_roundtrip(self):
        nal = b"\x65" + bytes(range(256)) * 20
        fragments = fragment_h264(nal, 1200)
        self.assertGreater(len(fragments), 4)
        self.assertLessEqual(max(len(f) for f in fragments), 1200)
        self.assertEqual(fragments[0][1] & 0x80, 0x80)
        for fragment in fragments[1:]:
            self.assertEqual(fragment[1] & 0x80, 0)
        for fragment in fragments[:-1]:
            self.assertEqual(fragment[1] & 0x40, 0)
        self.assertEqual(fragments[-1][1] & 0x40, 0x40)
        self.assertEqual(reassemble_h264(fragments), [nal])

    def test_mixed_packets(self):
        nal_a = b"\x67" + b"a" * 3000
        nal_b = b"\x68" + b"b" * 10
        payloads = fragment_h264(nal_a, 1200) + fragment_h264(nal_b, 1200)
        self.assertEqual(reassemble_h264(payloads), [nal_a, nal_b])

    def test_empty_nal(self):
        self.assertEqual(fragment_h264(b""), [])


class MessageTests(unittest.TestCase):
    def test_beacon(self):
        raw = make_beacon("id-1", "客厅电脑", 42101, {"codecs": ["h264"]})
        msg = parse_beacon(raw)
        self.assertIsNotNone(msg)
        self.assertEqual(msg["name"], "客厅电脑")
        self.assertEqual(msg["sig"], 42101)
        self.assertIsNone(parse_beacon(b"garbage"))

    def test_hello_and_start(self):
        hello = decode_message(make_hello("r1", "投影", 1920, 1080, 60, ["h264"]))
        self.assertIsNotNone(hello)
        self.assertEqual(hello["display"]["fps"], 60)
        start = decode_message(make_start({"port": 42102}, {"port": 42103}))
        self.assertIsNotNone(start)
        self.assertEqual(start["video"]["port"], 42102)

    def test_start_push_extras(self):
        cues = [{"s": 1.5, "e": 3.0, "text": "中文字幕"}]
        start = decode_message(make_start(
            {"port": 42102}, {"port": 42103}, 391.2, True, cues,
        ))
        self.assertEqual(start["duration"], 391.2)
        self.assertTrue(start["seekable"])
        self.assertEqual(start["cues"], cues)
        # Legacy callers (mirror mode) rely on the default arguments.
        plain = decode_message(make_start({"port": 42102}, {"port": 42103}))
        self.assertEqual(plain["duration"], 0.0)
        self.assertFalse(plain["seekable"])
        self.assertEqual(plain["cues"], [])

    def test_seek_progress_flush(self):
        self.assertEqual(
            decode_message(make_seek(30.5)), {"t": "seek", "pos": 30.5},
        )
        self.assertEqual(
            decode_message(make_progress(3.25, 120.5)),
            {"t": "progress", "pos": 3.25, "dur": 120.5},
        )
        self.assertEqual(
            decode_message(make_flush(3.25)), {"t": "flush", "pos": 3.25},
        )


if __name__ == "__main__":
    unittest.main()
