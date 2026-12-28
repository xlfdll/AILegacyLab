"""Tests labagent on the host: it serves a named pipe instead of a COM port.

    python -I tests/agent_pipe_test.py build/labagent.exe
"""
import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import tempfile
import time

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateNamedPipeW.restype = wt.HANDLE
NAME = r"\\.\pipe\labagent-test-%d" % os.getpid()


class Pipe:
    def __init__(self):
        self.h = k32.CreateNamedPipeW(NAME, 3, 0, 1, 65536, 65536, 0, None)    # duplex, byte mode
        self.buf = b""

    def accept(self):
        k32.ConnectNamedPipe(wt.HANDLE(self.h), None)

    def send(self, data):
        n = wt.DWORD()
        assert k32.WriteFile(wt.HANDLE(self.h), data, len(data), ctypes.byref(n), None)

    def _recv(self):
        b = ctypes.create_string_buffer(65536)
        n = wt.DWORD()
        if not k32.ReadFile(wt.HANDLE(self.h), b, 65536, ctypes.byref(n), None):
            raise EOFError
        self.buf += b.raw[:n.value]

    def line(self):
        while b"\n" not in self.buf:
            self._recv()
        l, self.buf = self.buf.split(b"\n", 1)
        return l.decode("latin-1")

    def data(self, n):
        while len(self.buf) < n:
            self._recv()
        d, self.buf = self.buf[:n], self.buf[n:]
        return d


def run(p, header, payload=b""):
    p.send(header.encode() + b"\n" + payload)
    out = b""
    while True:
        l = p.line()
        if l.startswith("OUT "):
            out += p.data(int(l[4:]))
        else:
            return l, out


def main():
    exe = sys.argv[1]
    p = Pipe()
    proc = subprocess.Popen([exe, NAME[4:]])        # "pipe\name"
    p.accept()
    fails = 0

    def check(what, ok, detail=""):
        nonlocal fails
        print(("ok   " if ok else "FAIL ") + what + (f"  ({ascii(detail)})" if detail else ""))
        fails += not ok

    p.send(b"\nPING\n")
    r = p.line(); check("PING", r.startswith("OK LabAgent 1.0 NT"), r)
    cmd = b"echo hello& echo err 1>&2& exit /b 7"
    r, out = run(p, f"SHELL 0 {len(cmd)}", cmd)
    check("SHELL output and exit code", r == "EXIT 7" and b"hello" in out and b"err" in out, f"{r} {out!r}")
    cmd = b"ping -n 6 127.0.0.1"
    r, out = run(p, f"SHELL 1000 {len(cmd)}", cmd)
    check("SHELL timeout", r == "TIMEOUT", r)
    # A timeout ends what the command started, too (a job object).
    late = os.path.join(tempfile.gettempdir(), "labagent-late-%d.txt" % os.getpid())
    cmd = f'start /b cmd /c "ping -n 4 127.0.0.1 >nul & echo late> {late}" & ping -n 30 127.0.0.1'.encode()
    r, out = run(p, f"SHELL 1000 {len(cmd)}", cmd)
    time.sleep(5)
    check("SHELL timeout ends started programs", r == "TIMEOUT" and not os.path.exists(late), r)
    if os.path.exists(late):
        os.remove(late)
    # Shell commands longer than wsprintf's 1024 characters arrive whole.
    cmd = b"echo " + b"x" * 1500 + b"END"
    r, out = run(p, f"SHELL 0 {len(cmd)}", cmd)
    check("SHELL command of 1500 characters", r == "EXIT 0" and b"xEND" in out, f"{r} {len(out)} bytes")
    # Commands get an empty input: without one, xcopy quits silently.
    cmd = b"sort <nul & set /p x= & echo input ok"
    r, out = run(p, f"SHELL 5000 {len(cmd)}", cmd)
    check("SHELL has an empty input", b"input ok" in out and len(out) < 20, f"{r} {out!r}")
    cmd = b"cmd.exe /c exit 3"
    r, out = run(p, f"RUN 0 {len(cmd)}", cmd)
    check("RUN", r == "EXIT 3", r)
    tmp = os.path.join(tempfile.gettempdir(), "labagent-test.bin")
    blob = bytes(range(256)) * 300 + b"\n\r\x00end"
    p.send(f"PUT {len(blob)} {tmp}\n".encode())
    acks = 0
    for i in range(0, len(blob), 4096):          # one chunk per acknowledgment
        p.send(blob[i:i + 4096])
        if i + 4096 < len(blob):
            acks += p.line() == "ACK"
    r = p.line(); check("PUT (acknowledged chunks)", r == "OK" and acks == (len(blob) - 1) // 4096, f"{r}, {acks} ACKs")
    p.send(f"GET {tmp}\n".encode())
    r = p.line()
    got = p.data(int(r[5:])) if r.startswith("DATA ") else b""
    check("GET returns the same bytes", got == blob, f"{len(got)} bytes")
    p.send(b"GET C:\\no\\such\\file\n")
    r = p.line(); check("GET missing file", r.startswith("ERR "), r)
    p.send(b"PUT 5 C:\\no\\such\\dir\\x\nabcde")
    r = p.line(); check("PUT to a bad path consumes the data", r.startswith("ERR "), r)
    p.send(b"PING\n")
    r = p.line(); check("still in step afterwards", r.startswith("OK LabAgent"), r)
    big = b"QUIT\nSHUTDOWN\n" + b"x" * 4100           # refused: its payload must not run as commands
    p.send(f"SHELL 0 {len(big)}\n".encode() + big)
    r = p.line(); check("oversized command refused", r == "ERR bad command", r)
    p.send(b"PING\n")
    r = p.line(); check("its payload was skipped", r.startswith("OK LabAgent"), r)
    longpath = "C:\\" + "\\".join(["d" * 60] * 9) + "\\x"     # about 560 characters
    p.send(f"GET {longpath}\n".encode())
    r = p.line(); check("error with a long path", r.startswith("ERR "), r[:60])
    p.send(b"PING\n")
    r = p.line(); check("agent alive after it", r.startswith("OK LabAgent"), r)
    p.send(b"FOO\n")
    r = p.line(); check("unknown command", r.startswith("ERR unknown"), r)
    p.send(b"QUIT\n")
    r = p.line(); check("QUIT", r == "OK", r)
    check("agent exited", proc.wait(5) == 0)
    os.remove(tmp)
    print("all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
