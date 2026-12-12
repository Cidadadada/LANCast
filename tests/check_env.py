"""Environment smoke test for the sender stack."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np


def check_video():
    import av
    from sender.encode.video import VideoEncoder
    from sender.net.streamer import split_annexb

    print("av:", av.__version__)
    print("nvenc available:", "h264_nvenc" in av.codecs_available)
    print("libx264 available:", "libx264" in av.codecs_available)
    encoder = VideoEncoder(320, 240, 30, 500_000, prefer_hw=False)
    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    packets = encoder.encode(frame, 0, keyframe=True)
    print("video packets:", len(packets), [len(p) for p in packets])
    print("sps/pps bytes:", len(encoder.sps or b""), len(encoder.pps or b""))
    if packets:
        print("NAL sizes:", [len(n) for n in split_annexb(packets[0])])
    encoder.close()


def check_audio():
    from sender.encode.audio import AudioEncoder

    encoder = AudioEncoder()
    pcm = np.zeros((1024, 2), dtype=np.float32)
    packets = encoder.encode(pcm, 0)
    print("audio packets:", len(packets), [len(p) for p in packets])
    encoder.close()


def check_capture():
    import dxcam

    try:
        camera = dxcam.create(output_idx=0, output_color="RGB")
        print("dxcam: created", camera)
        camera.release()
    except Exception as exc:
        print("dxcam: unavailable here -", type(exc).__name__, exc)


def check_speakers():
    import soundcard as sc

    try:
        names = [speaker.name for speaker in sc.all_speakers()]
        print("speakers:", names[:5])
    except Exception as exc:
        print("soundcard: unavailable here -", type(exc).__name__, exc)


if __name__ == "__main__":
    for label, fn in (
        ("VIDEO", check_video),
        ("AUDIO", check_audio),
        ("CAPTURE", check_capture),
        ("SPEAKERS", check_speakers),
    ):
        print(f"--- {label} ---")
        try:
            fn()
        except Exception as exc:
            print(f"FAILED: {type(exc).__name__}: {exc}")
