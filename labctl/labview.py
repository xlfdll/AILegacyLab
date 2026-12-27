"""labview - shows a lab machine's screen in a window, without disturbing it.

    labview NAME [--interval SECONDS] [--zoom 0.5|1]

It watches live over VNC when the machine has it (machines started by
labctl after VNC was added), and otherwise refreshes a screenshot taken
through QEMU's control connection. It is view-only: it never sends keys or
mouse input to the machine. Python standard library only (tkinter).
"""

import argparse
import os
import socket
import struct
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))    # labctl.py, next to this file
import labctl  # noqa: E402
try:
    import rdpview  # noqa: E402  (VirtualBox machines: live view over RDP)
except (ImportError, OSError):
    rdpview = None

BANNER = ("labview - Watch the Screen of an AI Legacy Lab Machine\n"
          "Version 1.0\n"
          "(C) 2026 Xlfdll Workstation")


class Frame:
    """The latest screen image, shared between the reader thread and the window."""

    def __init__(self):
        self.lock = threading.Lock()
        self.width = self.height = 0
        self.bgrx = bytearray()        # VNC: 4 bytes a pixel, B G R X
        self.png = None                # screenshots: PNG file to load
        self.dirty = False
        self.status = "connecting..."
        self.done = False
        self.rdp = None                # VirtualBox: (port, width, height) of a live RDP view


# ---- VNC (RFB 3.8, view-only) ------------------------------------------------

def recv_exact(sock, n):
    data = bytearray()
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("the VNC connection closed")
        data += chunk
    return bytes(data)


def vnc_reader(port, frame):
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    sock.settimeout(None)
    if not recv_exact(sock, 12).startswith(b"RFB "):
        raise ConnectionError("not a VNC server")
    sock.sendall(b"RFB 003.008\n")
    types = recv_exact(sock, recv_exact(sock, 1)[0])
    if 1 not in types:
        raise ConnectionError("the VNC server wants a password")
    sock.sendall(b"\x01")                                   # security: none
    if struct.unpack(">I", recv_exact(sock, 4))[0] != 0:
        raise ConnectionError("the VNC server refused the connection")
    sock.sendall(b"\x01")                                   # shared: don't disconnect other viewers
    w, h = struct.unpack(">HH", recv_exact(sock, 4))
    recv_exact(sock, 16)
    recv_exact(sock, struct.unpack(">I", recv_exact(sock, 4))[0])
    # 32-bit little-endian true color: bytes arrive as B G R X.
    sock.sendall(struct.pack(">B3xBBBBHHHBBB3x", 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
    sock.sendall(struct.pack(">BxHii", 2, 2, 0, -223))      # raw, and screen size changes
    with frame.lock:
        frame.width, frame.height = w, h
        frame.bgrx = bytearray(w * h * 4)
        frame.status = "live (VNC)"
    sock.sendall(struct.pack(">BBHHHH", 3, 0, 0, 0, w, h))
    while not frame.done:
        kind = recv_exact(sock, 1)[0]
        if kind == 0:                                       # framebuffer update
            n = struct.unpack(">xH", recv_exact(sock, 3))[0]
            for _ in range(n):
                x, y, rw, rh, enc = struct.unpack(">HHHHi", recv_exact(sock, 12))
                if enc == 0:
                    data = recv_exact(sock, rw * rh * 4)
                    with frame.lock:
                        stride = frame.width * 4
                        for row in range(rh):
                            if y + row >= frame.height:
                                break
                            start = (y + row) * stride + x * 4
                            frame.bgrx[start:start + rw * 4] = data[row * rw * 4:(row + 1) * rw * 4]
                        frame.dirty = True
                elif enc == -223:                           # the guest changed resolution
                    with frame.lock:
                        frame.width, frame.height = rw, rh
                        frame.bgrx = bytearray(rw * rh * 4)
                        frame.dirty = True
                else:
                    raise ConnectionError(f"unexpected VNC encoding {enc}")
            with frame.lock:
                w, h = frame.width, frame.height
            sock.sendall(struct.pack(">BBHHHH", 3, 1, 0, 0, w, h))
        elif kind == 1:                                     # color map (not used at 32 bits)
            n = struct.unpack(">xHH", recv_exact(sock, 5))[1]
            recv_exact(sock, n * 6)
        elif kind == 2:                                     # bell
            pass
        elif kind == 3:                                     # clipboard text
            recv_exact(sock, struct.unpack(">3xI", recv_exact(sock, 7))[0])
        else:
            raise ConnectionError(f"unexpected VNC message {kind}")
    sock.close()


# ---- screenshots through QMP ----------------------------------------------------

def rdp_reader(name, frame):
    """VirtualBox machine with its RDP server on: hands the window a live
    RDP view and waits until the machine stops. False if it has no RDP."""
    info = labctl.vbox.info(labctl.path, name)
    if info.get("vrde") != "on":
        return False
    deadline = time.time() + 15                     # just started: the server takes a moment
    while not (info.get("vrdeport", "").isdigit() and int(info["vrdeport"]) > 0 and info.get("VideoMode")):
        if time.time() > deadline or frame.done or not labctl.run_state(name):
            return False
        time.sleep(0.5)
        info = labctl.vbox.info(labctl.path, name)
    try:
        w, h = (int(x) for x in info.get("VideoMode", "1024,768").split(",")[:2])
    except ValueError:
        w, h = 1024, 768
    with frame.lock:
        frame.rdp = (int(info["vrdeport"]), w or 1024, h or 768)
        frame.status = "live (RDP)"
    while not frame.done and labctl.run_state(name):
        time.sleep(1)
    with frame.lock:
        frame.rdp = None
        frame.status = "the machine has stopped"
    return True


def screendump_reader(name, frame, interval):
    png = labctl.path("out", f"{name}-labview.png")
    try:
        while not frame.done and labctl.run_state(name):
            try:
                labctl.screenshot(name, png)
                vb = (labctl.run_state(name) or {}).get("engine") == "vbox"
                with frame.lock:
                    frame.png = png
                    frame.dirty = True
                    frame.status = f"screenshot every {interval:g} s" + (" (VirtualBox)" if vb else " (no VNC on this machine)")
            except (OSError, labctl.LabError, socket.timeout):
                pass                                        # busy or rebooting: skip a frame
            time.sleep(interval)
    finally:
        with frame.lock:
            frame.status = "the machine has stopped"
        time.sleep(1.5)                                     # let the window load the last frame
        try:
            os.remove(png)
        except OSError:
            pass


# ---- machine information ----------------------------------------------------------

def qcow2_virtual_size(file):
    """A qcow2 disk's size as the guest sees it (from its header)."""
    try:
        with open(file, "rb") as f:
            head = f.read(32)
        if head[:4] == b"QFI\xfb":
            return struct.unpack(">Q", head[24:32])[0]
    except OSError:
        pass
    return None


def vdi_virtual_size(file):
    """A VDI disk's size as the guest sees it (from its header)."""
    try:
        with open(file, "rb") as f:
            head = f.read(0x180)
        if struct.unpack("<I", head[0x40:0x44])[0] == 0xBEDA107F:
            return struct.unpack("<Q", head[0x170:0x178])[0]
    except (OSError, struct.error):
        pass
    return None


def size_text(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024


def drive_file(command, drive_id):
    """The file attached to a drive (cd0, fd0) in QEMU's command line."""
    for i, arg in enumerate(command):
        if arg == "-drive" and i + 1 < len(command) and f"id={drive_id}," in command[i + 1] + ",":
            for part in command[i + 1].split(","):
                if part.startswith("file="):
                    f = part[5:]
                    return f[len("fat:floppy:"):] + " (folder)" if f.startswith("fat:floppy:") else f
    return None


def machine_info(name):
    m = labctl.load_machine(name)
    st = labctl.run_state(name)
    profile = labctl.PROFILES.get(m["profile"], {})
    lines = [f"Machine:\t{name}",
             f"Engine:\t{'VirtualBox' if m.get('engine') == 'vbox' else 'QEMU'}",
             f"Profile:\t{m['profile']} ({profile.get('note', '?')})",
             f"CPU:\t{m['cpu']}",
             f"Memory:\t{m['memory']} MB",
             f"Video:\t{m['vga']}",
             f"Sound:\t{', '.join(m['sound']) or 'none'}"]
    disk = m["disk"]
    used = os.path.getsize(disk) if os.path.exists(disk) else 0
    virt = qcow2_virtual_size(disk) if disk.endswith(".qcow2") else vdi_virtual_size(disk)
    lines.append(f"Disk:\t{disk}")
    lines.append(f"\t{size_text(virt) if virt else '?'} disk, {size_text(used)} used on the host")
    lines.append(f"Share:\t{labctl.path('share') if m.get('share', True) else 'not attached'}")
    if st:
        if st.get("engine") == "vbox":
            st = dict(st, vnc=None, qmp="-")
        cmd = st.get("command", [])
        share_off = m.get("share", True) and not any(a.startswith("file=fat:") and "index=1" in a for a in cmd)
        if share_off:
            lines[-1] = "Share:\tnot attached this time"
        lines += [f"CD:\t{st.get('cd') or drive_file(cmd, 'cd0') or 'empty'}"]
        fd = drive_file(cmd, "fd0")
        if fd:
            lines.append(f"Floppy:\t{fd}")
        started = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.get("started", 0)))
        lines += ["",
                  f"State:\trunning since {started}",
                  f"Changes:\t{'kept on the disk' if st.get('keep') else 'thrown away when it stops'}",
                  f"Ports:\tVNC {st['vnc'] if st.get('vnc') else 'none'}, agent {st['serial']}, control {st['qmp']} (127.0.0.1)",
                  f"Process:\t{st['pid']}"]
    else:
        lines += ["", "State:\tstopped"]
    return "\n".join(lines)


# ---- the window -------------------------------------------------------------------

def run_window(name, frame, half=False):
    root = tk.Tk()
    root.title(f"{name} - labview")
    root.configure(background="#202020")
    root.resizable(False, False)        # the window follows the guest's screen size
    label = tk.Label(root, background="#202020", borderwidth=0)
    label.pack()
    bar = tk.Frame(root, background="#202020")
    bar.pack(fill="x")
    status = tk.Label(bar, anchor="w", background="#202020", foreground="#a0a0a0", font=("Segoe UI", 9))
    status.pack(side="left", fill="x", expand=True)
    info = tk.Label(bar, text="\u24d8", background="#202020", foreground="#a0a0a0", font=("Segoe UI", 11),
                    cursor="hand2", padx=6)
    info.pack(side="right")
    zoom = tk.Label(bar, text="0.5x" if half else "1x", background="#202020", foreground="#a0a0a0", font=("Segoe UI", 9, "bold"),
                    cursor="hand2", padx=6)
    zoom.pack(side="right")

    def show_info(_event=None):
        try:
            text = machine_info(name)
        except (OSError, labctl.LabError) as e:
            text = str(e)
        messagebox.showinfo(f"{name} - Machine Specs", text, parent=root)

    info.bind("<Button-1>", show_info)
    info.bind("<Enter>", lambda e: info.configure(foreground="#ffffff"))
    info.bind("<Leave>", lambda e: info.configure(foreground="#a0a0a0"))
    image = {"photo": None, "full": None, "half": half}
    live = {"view": None, "holder": None, "key": None, "retry": 0.0, "tick": 0}

    def rdp_size():
        _, w, h = live["key"]
        return (w // 2, h // 2) if image["half"] else (w, h)

    def rdp_open(key):
        live["key"] = key
        w, h = rdp_size()
        holder = tk.Frame(root, width=w, height=h, background="#000000")
        label.pack_forget()
        holder.pack(before=bar)
        root.update_idletasks()
        try:
            view = rdpview.RdpView(holder.winfo_id(), w, h)
            view.connect("127.0.0.1", key[0], key[1], key[2])
        except OSError as e:
            holder.destroy()
            label.pack(before=bar)
            live["retry"] = time.time() + 5
            with frame.lock:
                frame.status = f"RDP: {e}"
            return
        live["view"], live["holder"] = view, holder

    def rdp_close():
        if live["view"]:
            _, w, h = live["key"]
            live["view"].close()
            live["holder"].destroy()
            show(tk.PhotoImage(width=w, height=h))          # keep the window's size, blank
            label.pack(before=bar)
        live["view"] = live["holder"] = live["key"] = None

    def show(full):
        """Shows a full-size image at the current zoom (1x or 0.5x)."""
        image["full"] = full
        image["photo"] = full.subsample(2, 2) if image["half"] else full
        label.configure(image=image["photo"])

    def toggle_zoom(_event=None):
        image["half"] = not image["half"]
        zoom.configure(text="0.5x" if image["half"] else "1x")
        if live["view"]:
            w, h = rdp_size()
            live["holder"].configure(width=w, height=h)
            live["view"].resize(w, h)
        if image["full"] is not None:
            show(image["full"])

    zoom.bind("<Button-1>", toggle_zoom)
    zoom.bind("<Enter>", lambda e: zoom.configure(foreground="#ffffff"))
    zoom.bind("<Leave>", lambda e: zoom.configure(foreground="#a0a0a0"))

    def refresh():
        with frame.lock:
            want = frame.rdp
        if want and want != live["key"] and live["view"]:
            rdp_close()                                     # screen mode or port changed
        if want and not live["view"] and time.time() >= live["retry"]:
            rdp_open(want)
        elif not want and live["view"]:
            rdp_close()
        live["tick"] += 1
        if live["view"] and live["tick"] % 15 == 0 and live["view"].connected() == 0:
            rdp_close()                                     # dropped: try again shortly
            live["retry"] = time.time() + 3
        with frame.lock:
            dirty, frame.dirty = frame.dirty, False
            text = frame.status
            if dirty and frame.png is None and frame.width:
                w, h, bgrx = frame.width, frame.height, bytes(frame.bgrx)
            else:
                w = h = 0
                bgrx = None
            png = frame.png if dirty else None
        if bgrx:
            rgb = bytearray(w * h * 3)
            rgb[0::3] = bgrx[2::4]
            rgb[1::3] = bgrx[1::4]
            rgb[2::3] = bgrx[0::4]
            show(tk.PhotoImage(data=b"P6 %d %d 255\n" % (w, h) + bytes(rgb), format="PPM"))
        elif png:
            try:
                show(tk.PhotoImage(file=png))
            except tk.TclError:
                pass                                        # file being written: next time
        status.configure(text=f"  {text}  -  view only")
        # A stopped machine turns the status bar red.
        stopped = text == "the machine has stopped"
        bg = "#a01c1c" if stopped else "#202020"
        if bar.cget("background") != bg:
            for w in (bar, status, zoom, info):
                w.configure(background=bg)
            status.configure(foreground="#ffffff" if stopped else "#a0a0a0")
        if not frame.done:
            root.after(66, refresh)                         # about 15 frames a second

    def close():
        frame.done = True
        rdp_close()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    refresh()
    root.mainloop()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="labview", description=BANNER, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", help="the machine")
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between screenshots without VNC")
    ap.add_argument("--zoom", type=float, choices=[0.5, 1.0], default=1.0, help="start at this zoom (the 1x/0.5x button switches)")
    args = ap.parse_args(argv)
    try:
        labctl.load_machine(args.name)
    except labctl.LabError as e:
        print(f"labview: {e}", file=sys.stderr)
        return 1
    frame = Frame()

    def reader():
        """Watches the machine for as long as the window is open: when it
        stops, waits for it to start again and picks it up (VNC or
        screenshots, whichever that run has)."""
        while not frame.done:
            st = labctl.run_state(args.name)
            if not st:
                with frame.lock:
                    frame.status = "the machine has stopped"
                time.sleep(1)
                continue
            try:
                if st.get("vnc"):
                    vnc_reader(st["vnc"], frame)
                elif st.get("engine") == "vbox" and rdpview and rdp_reader(args.name, frame):
                    pass
                else:
                    screendump_reader(args.name, frame, args.interval)
            except (OSError, ConnectionError) as e:
                time.sleep(1)
                if labctl.run_state(args.name):     # still running: VNC may not be up yet
                    with frame.lock:
                        frame.status = f"reconnecting ({e.__class__.__name__})"
            time.sleep(0.5)

    threading.Thread(target=reader, daemon=True).start()
    run_window(args.name, frame, args.zoom == 0.5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
