# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: one standalone LANCast sender exe (no Python needed)."""
import glob
import importlib.util
import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = [
    (r'D:\SCCASC\hdmiapp\sender\web\index.html', 'sender\web'),
    (r'D:\SCCASC\hdmiapp\sender\web\favicon.svg', 'sender\web'),
]
# PyAV ships native ffmpeg DLLs in av.libs - collect_data_files pulls them in.
datas += collect_data_files('av')
datas += collect_data_files('dxcam')
datas += collect_data_files('soundcard')

# dxcam's Windows wheel ships an OPTIONAL compiled Cython extension at
# dxcam/processor/_numpy_kernels.cp3xx-win_amd64.pyd.  collect_data_files()
# only sees the .c/.pyx sources; the .pyd is a binary and was left out of the
# one-file archive.  At runtime dxcam's dynamic import then failed and it
# silently fell back to the cv2 processor -- cv2 is not a dependency of this
# project, so the capture thread died with "No module named 'cv2'".
# Bundle the compiled kernel explicitly so the fast path is always available.
binaries = []
_dxcam_spec = importlib.util.find_spec('dxcam')
if _dxcam_spec is not None and _dxcam_spec.origin:
    _dxcam_dir = os.path.dirname(_dxcam_spec.origin)
    for _pyd in glob.glob(
        os.path.join(_dxcam_dir, 'processor', '_numpy_kernels*.pyd')
    ):
        binaries.append((_pyd, os.path.join('dxcam', 'processor')))

hiddenimports = []
hiddenimports += collect_submodules('aiohttp')
hiddenimports += collect_submodules('av')
hiddenimports += collect_submodules('dxcam')
hiddenimports += ['dxcam.processor._numpy_kernels']
hiddenimports += [
    'sender', 'sender.main', 'sender.session', 'sender.protocol', 'sender.config',
    'sender.capture', 'sender.capture.screen', 'sender.capture.audio',
    'sender.capture.media', 'sender.capture.subtitle',
    'sender.encode', 'sender.encode.video', 'sender.encode.audio',
    'sender.net', 'sender.net.discovery', 'sender.net.streamer',
    'sender.web', 'sender.web.server',
]

a = Analysis(
    [r'D:\SCCASC\hdmiapp\packaging\run_sender.py'],
    pathex=[r'D:\SCCASC\hdmiapp'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'numpy.testing'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='LANCast-Sender',
    icon=r'D:\SCCASC\hdmiapp\branding\lancast.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
