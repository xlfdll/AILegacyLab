"""serialbridge - relays a VirtualBox machine's COM1 (labagent) to labctl.

VirtualBox serves COM1 on a named pipe (its TCP server mode listens on every
network interface; a pipe only on this computer). A pipe client that gives up
while the guest isn't reading COM1 yet (during boot) leaves VirtualBox's pipe
server unable to accept anyone else for the rest of the run, so this process,
started by labctl with the machine, holds one connection for the whole run and
serves labctl on a TCP port on 127.0.0.1, as QEMU does:

  pythonw serialbridge.py PIPE PORT

- Guest output that arrives while no labctl client is connected is dropped.
- Data for the guest that it doesn't take within WRITE_TIMEOUT seconds (it
  isn't reading COM1 yet) is dropped, instead of blocking the pipe.
- It exits when the pipe closes (the machine stopped).
"""
import os
import socket
import sys
import threading
import time

BANNER = ("serialbridge - Relay a VirtualBox Machine's Serial Port to labctl\n"
          "Version 1.0\n"
          "(C) 2026 Xlfdll Workstation")
WRITE_TIMEOUT = 2


class PipeConn:
    """The client end of a Windows named pipe, with overlapped I/O: reads and
    writes with timeouts, and a read and a write pending at the same time."""

    def __init__(self, name, timeout=10):
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k.CreateEventW.restype = wintypes.HANDLE
        k.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        for f in (k.ReadFile, k.WriteFile):
            f.restype = wintypes.BOOL
            f.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
        k.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
                                          wintypes.BOOL]
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.WaitForSingleObject.restype = wintypes.DWORD
        k.CancelIo.argtypes = [wintypes.HANDLE]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]

        class OVERLAPPED(ctypes.Structure):
            _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                        ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD), ("hEvent", wintypes.HANDLE)]
        self.OVERLAPPED = OVERLAPPED
        self.timeout = timeout
        deadline = time.time() + (timeout or 10)
        while True:
            h = k.CreateFileW(name, 0xC0000000, 0, None, 3, 0x40000000, None)   # read/write, OPEN_EXISTING, OVERLAPPED
            if h and h != wintypes.HANDLE(-1).value:
                break
            err = ctypes.get_last_error()
            if err != 231 or time.time() > deadline:            # ERROR_PIPE_BUSY: wait for a free instance
                raise ConnectionRefusedError(err, f"can't open {name} (error {err})")
            k.WaitNamedPipeW(name, 1000)
        self.h = h

    def settimeout(self, timeout):
        self.timeout = timeout

    def _io(self, fn, buf, n, timeout):
        event = self.k.CreateEventW(None, True, False, None)
        try:
            return self._io_with(fn, buf, n, timeout, event)
        finally:
            self.k.CloseHandle(event)

    def _io_with(self, fn, buf, n, timeout, event):
        ov = self.OVERLAPPED(hEvent=event)
        done = self.wt.DWORD(0)
        if not fn(self.h, buf, n, None, self.ct.byref(ov)):
            err = self.ct.get_last_error()
            if err == 109:                                      # ERROR_BROKEN_PIPE
                return 0
            if err != 997:                                      # ERROR_IO_PENDING
                raise OSError(err, f"pipe error {err}")
            ms = 0xFFFFFFFF if timeout is None else int(timeout * 1000)
            if self.k.WaitForSingleObject(event, ms) != 0:
                self.k.CancelIo(self.h)
                self.k.GetOverlappedResult(self.h, self.ct.byref(ov), self.ct.byref(done), True)
                raise socket.timeout("timed out")
        if not self.k.GetOverlappedResult(self.h, self.ct.byref(ov), self.ct.byref(done), True):
            err = self.ct.get_last_error()
            if err == 109:
                return 0
            raise OSError(err, f"pipe error {err}")
        return done.value

    def recv(self, n):
        buf = self.ct.create_string_buffer(n)
        got = self._io(self.k.ReadFile, buf, n, self.timeout)
        return buf.raw[:got]

    def write(self, data, timeout):
        """Writes data; returns the bytes written (0: the pipe closed).
        Raises socket.timeout if the other end doesn't take it in time."""
        return self._io(self.k.WriteFile, self.ct.c_char_p(bytes(data)), len(data), timeout)

    def close(self):
        if self.h:
            self.k.CloseHandle(self.h)
            self.h = None



def main(argv):
    if len(argv) != 2:
        print(BANNER + "\n\nusage: serialbridge PIPE PORT", file=sys.stderr)
        return 2
    name, port = argv[0], int(argv[1])
    deadline = time.time() + 60                 # VirtualBox creates the pipe as the machine starts
    while True:
        try:
            pipe = PipeConn(name, 1)
            break
        except OSError:
            if time.time() > deadline:
                return 1
            time.sleep(0.5)
    pipe.settimeout(None)
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", port))
    server.listen(1)
    state = {"client": None}
    lock = threading.Lock()

    def from_guest():
        try:
            while True:
                data = pipe.recv(65536)
                if not data:
                    break
                with lock:
                    c = state["client"]
                if c:
                    try:
                        c.sendall(data)
                    except OSError:
                        pass
        except OSError:
            pass
        os._exit(0)                             # the machine stopped

    threading.Thread(target=from_guest, daemon=True).start()
    while True:
        c, _ = server.accept()
        with lock:
            old, state["client"] = state["client"], c
        if old:
            old.close()
        try:
            while True:
                data = c.recv(65536)
                if not data:
                    break
                while data:
                    try:
                        sent = pipe.write(data, WRITE_TIMEOUT)
                    except socket.timeout:
                        break                   # the guest isn't reading: drop it
                    if not sent:
                        os._exit(0)
                    data = data[sent:]
        except OSError:
            pass
        with lock:
            if state["client"] is c:
                state["client"] = None
        c.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
