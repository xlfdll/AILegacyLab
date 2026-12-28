"""hostsound - plays a stream of sound on this computer (Windows waveOut).

Used by labviewer for a machine's sound. Standard library only (ctypes).
"""

import ctypes
import threading
from ctypes import wintypes

winmm = ctypes.WinDLL("winmm")      # OSError off Windows: labviewer then has no sound

RATE, CHANNELS = 44100, 2           # 16-bit signed samples
BYTES_PER_SECOND = RATE * CHANNELS * 2
LEAD = 0.15                         # silence played first, so late data leaves no gaps
MAX_QUEUED = 1.0                    # more than this waiting: drop data, to stay near live
WHDR_DONE = 1


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("tag", wintypes.WORD), ("channels", wintypes.WORD), ("rate", wintypes.DWORD),
                ("bytes_per_second", wintypes.DWORD), ("align", wintypes.WORD), ("bits", wintypes.WORD),
                ("extra", wintypes.WORD)]


class WAVEHDR(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("length", wintypes.DWORD), ("recorded", wintypes.DWORD),
                ("user", ctypes.c_void_p), ("flags", wintypes.DWORD), ("loops", wintypes.DWORD),
                ("next", ctypes.c_void_p), ("reserved", ctypes.c_void_p)]


HDR = ctypes.POINTER(WAVEHDR)
winmm.waveOutOpen.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.UINT, ctypes.POINTER(WAVEFORMATEX),
                              ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
for _f in (winmm.waveOutPrepareHeader, winmm.waveOutWrite, winmm.waveOutUnprepareHeader):
    _f.argtypes = [wintypes.HANDLE, HDR, wintypes.UINT]
winmm.waveOutReset.argtypes = winmm.waveOutClose.argtypes = [wintypes.HANDLE]


class Player:
    def __init__(self):
        fmt = WAVEFORMATEX(1, CHANNELS, RATE, BYTES_PER_SECOND, CHANNELS * 2, 16, 0)
        self.handle = wintypes.HANDLE()
        self.lock = threading.Lock()
        self.queue = []                 # (header, its data) not finished yet
        err = winmm.waveOutOpen(ctypes.byref(self.handle), 0xFFFFFFFF, ctypes.byref(fmt), None, None, 0)
        if err:
            self.handle = None
            raise OSError(f"cannot open the sound device (error {err})")

    def _clean(self):
        while self.queue and self.queue[0][0].flags & WHDR_DONE:
            winmm.waveOutUnprepareHeader(self.handle, self.queue.pop(0)[0], ctypes.sizeof(WAVEHDR))

    def _write(self, data):
        buf = ctypes.create_string_buffer(data, len(data))
        hdr = WAVEHDR(ctypes.cast(buf, ctypes.c_void_p), len(data))
        winmm.waveOutPrepareHeader(self.handle, hdr, ctypes.sizeof(WAVEHDR))
        if winmm.waveOutWrite(self.handle, hdr, ctypes.sizeof(WAVEHDR)) == 0:
            self.queue.append((hdr, buf))

    def play(self, data):
        with self.lock:
            if not self.handle or not data:
                return
            self._clean()
            if not self.queue:
                self._write(bytes(int(RATE * LEAD) * CHANNELS * 2))
            if sum(h.length for h, _ in self.queue) < MAX_QUEUED * BYTES_PER_SECOND:
                self._write(data)

    def close(self):
        with self.lock:
            if self.handle:
                winmm.waveOutReset(self.handle)
                self._clean()
                winmm.waveOutClose(self.handle)
                self.handle = None
