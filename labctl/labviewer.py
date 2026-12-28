"""labviewer - shows lab machines' screens in a window, without disturbing them.

    labviewer NAME [NAME ...] [--interval SECONDS] [--zoom 0.5|1] [--new-window]

Each machine has a tab. If labviewer is already open, the machines are added to
that window (--new-window opens another one). Only the tab in front is
refreshed; the others wait. Ctrl+Tab and Ctrl+Shift+Tab switch tabs, Ctrl+W
closes one.

The speaker button (or Ctrl+M) plays the sound of the machine in front; it is
off at first. QEMU sends it over VNC; VirtualBox plays it on the host itself.

It watches live over VNC when the machine has it (machines started by
labctl after VNC was added), and otherwise refreshes a screenshot taken
through QEMU's control connection. It is view-only at first: it sends no keys
or mouse input until the keyboard button (or Ctrl+I) allows it for the machine
in front. Then a click on a QEMU machine's picture captures the keyboard and
mouse; Right Ctrl lets go, Right Ctrl+Del sends Ctrl+Alt+Del. A VirtualBox
machine takes input like any Remote Desktop window (Ctrl+Alt+End there). Python standard library only (tkinter).
"""

import argparse
import os
import queue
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

try:
    import hostsound  # noqa: E402
except (ImportError, OSError, AttributeError):
    hostsound = None

try:
    import hostinput  # noqa: E402
except (ImportError, OSError, AttributeError):
    hostinput = None

labctl.WATCH_ONLY = True

BANNER = ("LabViewer - Watch the Screens of AI Legacy Lab Machines\n"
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
        self.status = "Connecting..."
        self.done = False
        self.rdp = None                # VirtualBox: (port, width, height) of a live RDP view
        self.visible = threading.Event()    # set while the machine's tab is in front
        self.sock = None               # VNC connection, to end the reader when the tab closes
        self.send_lock = threading.Lock()   # the window (sound on/off) and the reader both send
        self.has_sound = False         # the machine's sound can be played
        self.vbox_name = None          # a VirtualBox machine with sound: its name
        self.sound_lock = threading.Lock()
        self.sound_on = False          # the window wants it played
        self.player = None
        self.has_keys = False          # the VNC server takes PC key numbers
        self.absolute = False          # the guest's mouse reports positions (a tablet), not movement
        self.at = (0, 0)               # the last position sent to such a mouse

    def send_key(self, number, symbol, down):
        self.send(struct.pack(">BBHII", 255, 0, 1 if down else 0, symbol, number))

    def send_mouse(self, dx, dy, buttons):
        if self.absolute:
            x = min(max(self.at[0] + dx, 0), max(self.width - 1, 0))
            y = min(max(self.at[1] + dy, 0), max(self.height - 1, 0))
            self.at = (x, y)
        else:                          # QEMU's form of movement: 0x7FFF is none
            x, y = (min(max(d, -2000), 2000) + 0x7FFF for d in (dx, dy))
        self.send(struct.pack(">BBHH", 5, buttons, x, y))

    def send(self, data):
        with self.send_lock:
            if self.sock:
                self.sock.sendall(data)

    def set_sound(self, on):
        """Turns the machine's sound on or off (also before it's connected)."""
        if on == self.sound_on:
            return
        self.sound_on = on
        if self.vbox_name:
            self.vbox_sound()
        elif self.has_sound:
            try:
                self.send(sound_request(on))
            except OSError:
                pass                   # disconnected: the reader notices
        if not on:
            self.stop_player()

    def vbox_sound(self):
        """VirtualBox plays the sound itself: switches its output (in the background)."""
        name = self.vbox_name

        def switch():
            with self.sound_lock:                           # in order; the last click counts
                labctl.vbox.set_sound(labctl.path, name, self.sound_on)
        thread = threading.Thread(target=switch)
        thread.start()
        return thread

    def stop_player(self):
        player, self.player = self.player, None
        if player:
            player.close()

    def close(self):
        self.done = True
        self.visible.set()
        self.set_sound(False)
        self.stop_player()
        if self.sock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def wait_visible(self, name):
        """Waits while the tab is hidden. False if the machine stopped or the
        tab closed meanwhile."""
        while not self.visible.wait(1):
            if not labctl.run_state(name):
                return False
        return not self.done


# ---- VNC (RFB 3.8) -----------------------------------------------------------

# QEMU's extensions. Sound: client and server message 255, submessage 1.
# Keys: client message 255, submessage 0. Mouse: movement instead of positions.
ENC_MOUSE, ENC_KEYS, ENC_SOUND = -257, -258, -259


def sound_request(on):
    return struct.pack(">BBH", 255, 1, 0 if on else 1)


def sound_message(sock, frame):
    sub, op = struct.unpack(">BH", recv_exact(sock, 3))
    if sub != 1:
        raise ConnectionError(f"unexpected QEMU message {sub}")
    if op == 1:                                             # the machine starts playing
        if frame.sound_on and not frame.player:
            try:
                frame.player = hostsound.Player()
            except OSError:
                pass                                        # no sound device here
    elif op == 0:                                           # it stopped: what's queued plays out
        pass
    elif op == 2:
        data = recv_exact(sock, struct.unpack(">I", recv_exact(sock, 4))[0])
        player = frame.player
        if player and frame.sound_on:
            player.play(data)


def recv_exact(sock, n):
    data = bytearray()
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("the VNC connection closed")
        data += chunk
    return bytes(data)


def vnc_reader(name, port, frame):
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        frame.sock = sock
        try:
            vnc_session(name, sock, frame)
        finally:
            frame.sock = None
            frame.has_sound = frame.has_keys = False
            frame.stop_player()


def vnc_session(name, sock, frame):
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
    # Raw, screen size changes, mouse movement, key numbers, and sound.
    encodings = [0, -223, ENC_MOUSE, ENC_KEYS] + ([ENC_SOUND] if hostsound else [])
    sock.sendall(struct.pack(f">BxH{len(encodings)}i", 2, len(encodings), *encodings))
    with frame.lock:
        frame.width, frame.height = w, h
        frame.bgrx = bytearray(w * h * 4)
        frame.png = None                                    # an earlier run may have used screenshots
        frame.status = "Live (VNC)"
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
                elif enc == ENC_MOUSE:                      # sent when the guest's mouse kind changes
                    frame.absolute = bool(x)
                elif enc == ENC_KEYS:
                    frame.has_keys = True
                elif enc == ENC_SOUND:                      # the server can send the sound
                    # 16-bit signed (3), stereo.
                    frame.send(struct.pack(">BBHBBI", 255, 1, 2, 3, hostsound.CHANNELS, hostsound.RATE))
                    frame.has_sound = True
                    if frame.sound_on:
                        frame.send(sound_request(True))
                else:
                    raise ConnectionError(f"unexpected VNC encoding {enc}")
            # The server sends changes only when asked, so a hidden tab just
            # doesn't ask; the next request brings everything that changed.
            if not frame.wait_visible(name):
                return
            with frame.lock:
                w, h = frame.width, frame.height
            frame.send(struct.pack(">BBHHHH", 3, 1, 0, 0, w, h))
        elif kind == 1:                                     # color map (not used at 32 bits)
            n = struct.unpack(">xHH", recv_exact(sock, 5))[1]
            recv_exact(sock, n * 6)
        elif kind == 2:                                     # bell
            pass
        elif kind == 3:                                     # clipboard text
            recv_exact(sock, struct.unpack(">3xI", recv_exact(sock, 7))[0])
        elif kind == 255:
            sound_message(sock, frame)
        else:
            raise ConnectionError(f"unexpected VNC message {kind}")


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
    port = int(info["vrdeport"])
    # A ready state saved before LabCtl used the host's sound device has "null".
    frame.has_sound = info.get("audio", "none") not in ("none", "null")
    if frame.has_sound:
        frame.vbox_name = name
        if frame.sound_on:
            frame.vbox_sound()
    ticks = 0
    while not frame.done and labctl.run_state(name):
        if ticks % 2 == 0 and (ticks == 0 or frame.visible.is_set()):
            # The screen mode changes while the machine starts, for example:
            # the window follows.
            if ticks:
                info = labctl.vbox.info(labctl.path, name)
            try:
                w, h = (int(x) for x in info.get("VideoMode", "").split(",")[:2])
            except ValueError:
                w = h = 0
            with frame.lock:
                if w and h:
                    frame.rdp = (port, w, h)
                elif not frame.rdp:
                    frame.rdp = (port, 1024, 768)
                frame.status = "Live (RDP)"
        ticks += 1
        time.sleep(1)
    with frame.lock:
        frame.rdp = None
        frame.has_sound = False
        frame.vbox_name = None
        frame.status = STOPPED
    return True


def screendump_reader(name, frame, interval):
    png = labctl.path("out", f"{name}-labviewer.png")
    try:
        while frame.wait_visible(name) and labctl.run_state(name):
            try:
                labctl.screenshot(name, png)
                vb = (labctl.run_state(name) or {}).get("engine") == "vbox"
                with frame.lock:
                    frame.png = png
                    frame.dirty = True
                    frame.status = f"Screenshot Every {interval:g} s" + (" (VirtualBox)" if vb else " (No VNC on This Machine)")
            except (OSError, labctl.LabError, socket.timeout):
                pass                                        # busy or rebooting: skip a frame
            time.sleep(interval)
    finally:
        with frame.lock:
            frame.status = STOPPED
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
             f"Sound:\t{', '.join(m['sound']) or 'None'}"]
    disk = m["disk"]
    used = os.path.getsize(disk) if os.path.exists(disk) else 0
    virt = qcow2_virtual_size(disk) if disk.endswith(".qcow2") else vdi_virtual_size(disk)
    lines.append(f"Disk:\t{disk}")
    lines.append(f"\t{size_text(virt) if virt else '?'} Disk, {size_text(used)} Used on the Host")
    lines.append(f"Share:\t{labctl.path('share') if m.get('share', True) else 'Not Attached'}")
    if st:
        if st.get("engine") == "vbox":
            st = dict(st, vnc=None, qmp="-")
        cmd = st.get("command", [])
        share_off = m.get("share", True) and not any(a.startswith("file=fat:") and "index=1" in a for a in cmd)
        if share_off:
            lines[-1] = "Share:\tNot Attached This Time"
        lines += [f"CD:\t{st.get('cd') or drive_file(cmd, 'cd0') or 'Empty'}"]
        fd = drive_file(cmd, "fd0")
        if fd:
            lines.append(f"Floppy:\t{fd}")
        started = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.get("started", 0)))
        lines += ["",
                  f"State:\tRunning Since {started}",
                  f"Changes:\t{'Kept on the Disk' if st.get('keep') else 'Thrown Away When It Stops'}",
                  f"Ports:\tVNC {st['vnc'] if st.get('vnc') else 'None'}, Agent {st['serial']}, Control {st['qmp']} (127.0.0.1)",
                  f"Process:\t{st['pid']}"]
    else:
        lines += ["", "State:\tstopped"]
    return "\n".join(lines)


# ---- one machine's tab -------------------------------------------------------------

STOPPED = "Machine Stopped"
DARK, STRIP, GRAY, WHITE, RED = "#202020", "#303030", "#a0a0a0", "#ffffff", "#a01c1c"
DIM, DIM_RED = "#505050", "#c06060"       # disabled buttons, on DARK and on RED
MUTED, SPEAKER = "\U0001f507", "\U0001f50a"
KEYBOARD = "\u2328"
DOT_RUNNING, DOT_STOPPED, DOT_WAITING = "#4cc261", "#e05050", "#c0a040"


def hover(widget, normal=GRAY):
    widget.bind("<Enter>", lambda e: widget.configure(foreground=WHITE))
    widget.bind("<Leave>", lambda e: widget.configure(foreground=normal))


def bgrx_to_rgb(bgrx):
    rgb = bytearray(len(bgrx) // 4 * 3)
    rgb[0::3] = bgrx[2::4]
    rgb[1::3] = bgrx[1::4]
    rgb[2::3] = bgrx[0::4]
    return bytes(rgb)


class MachineView:
    """A machine's picture (VNC, screenshots or RDP) and the thread that reads it."""

    def __init__(self, window, name, interval):
        self.window, self.name, self.interval = window, name, interval
        self.frame = Frame()
        self.area = tk.Frame(window.body, background=DARK)
        self.label = tk.Label(self.area, background=DARK, borderwidth=0)
        self.label.pack()
        self.photo = self.full = None
        self.masked = False                             # the picture is grayed out: the machine stopped
        self.view = self.holder = self.key = None       # the live RDP picture
        self.input_on = False                           # keys and mouse may go to this machine
        self.label.bind("<ButtonRelease-1>", lambda e: window.capture_input())
        self.shot = None                                # its latest copy, shown when it stops
        self.retry, self.ticks = 0.0, 0
        threading.Thread(target=self.reader, daemon=True).start()

    def reader(self):
        """Watches the machine for as long as the tab is open: when it stops,
        waits for it to start again and picks it up (VNC or screenshots,
        whichever that run has)."""
        name, frame = self.name, self.frame
        while not frame.done:
            st = labctl.run_state(name)
            if not st:
                with frame.lock:
                    frame.status = STOPPED
                time.sleep(1)
                continue
            try:
                if st.get("vnc"):
                    vnc_reader(name, st["vnc"], frame)
                elif st.get("engine") == "vbox" and rdpview and rdp_reader(name, frame):
                    pass
                else:
                    screendump_reader(name, frame, self.interval)
            except (OSError, ConnectionError) as e:
                time.sleep(1)
                if not frame.done and labctl.run_state(name):   # still running: VNC may not be up yet
                    with frame.lock:
                        frame.status = f"Reconnecting ({e.__class__.__name__})"
            time.sleep(0.5)

    def status(self):
        with self.frame.lock:
            return self.frame.status

    def dot(self):
        text = self.status()
        return DOT_STOPPED if text == STOPPED else DOT_WAITING if text.startswith(("Connecting", "Reconnecting", "RDP:")) else DOT_RUNNING

    def show(self):
        self.area.pack()
        self.set_zoom()                                     # it may have changed while hidden
        self.frame.set_sound(self.window.sound_on)
        self.frame.visible.set()

    def hide(self):
        self.frame.set_sound(False)
        self.frame.visible.clear()
        self.area.pack_forget()

    def close(self):
        self.frame.close()
        self.rdp_close()
        self.area.destroy()

    def mask(self):
        """Grays out the last picture of a stopped machine."""
        w, h = self.full.width(), self.full.height()
        ppm = self.full.data(format="ppm")
        if isinstance(ppm, str):
            ppm = ppm.encode("latin-1")
        rgb = ppm[-w * h * 3:]
        gray = bytes((r * 46 + g * 91 + b * 17 >> 8) + 64 for r, g, b in zip(rgb[0::3], rgb[1::3], rgb[2::3]))
        self.draw(tk.PhotoImage(data=b"P5 %d %d 255\n" % (w, h) + gray, format="PPM"))
        self.masked = True

    def draw(self, full):
        """Shows a full-size image at the current zoom (1x or 0.5x)."""
        self.masked = self.masked and full is self.full     # a new picture, or the same one resized
        self.full = full
        self.photo = full.subsample(2, 2) if self.window.half else full
        self.label.configure(image=self.photo)

    def set_zoom(self):
        if self.view:
            w, h = self.rdp_size()
            self.holder.configure(width=w, height=h)
            self.view.resize(w, h)
        if self.full is not None:
            self.draw(self.full)

    def set_input(self, on):
        self.input_on = on
        if self.view:
            self.view.allow_input(on)

    def input_text(self):
        """What the status bar says about input."""
        if not self.input_on:
            return "View Only"
        if self.view:
            return "Input On: Click the Picture; Ctrl+Alt+End Sends Ctrl+Alt+Del"
        if not self.frame.has_keys:
            return "Input On, but Not Available Now"
        if self.window.capture:
            return "Input Captured: Right Ctrl Releases It; Right Ctrl+Del Sends Ctrl+Alt+Del"
        return "Input On: Click the Picture to Take Control"

    def rdp_size(self):
        _, w, h = self.key
        return (w // 2, h // 2) if self.window.half else (w, h)

    def rdp_open(self, key):
        self.key = key
        w, h = self.rdp_size()
        holder = tk.Frame(self.area, width=w, height=h, background="#000000")
        self.label.pack_forget()
        holder.pack()
        self.window.root.update_idletasks()
        try:
            view = rdpview.RdpView(holder.winfo_id(), w, h)
            view.connect("127.0.0.1", key[0], key[1], key[2])
        except OSError as e:
            holder.destroy()
            self.label.pack()
            self.retry = time.time() + 5
            with self.frame.lock:
                self.frame.status = f"RDP: {e}"
            return
        self.view, self.holder = view, holder
        view.allow_input(self.input_on)

    def rdp_close(self):
        if self.view:
            _, w, h = self.key
            self.view.close()
            self.holder.destroy()
            self.draw(self.last_picture(w, h))
            self.label.pack()
        self.view = self.holder = self.key = None

    def keep_picture(self):
        """Copies the live RDP picture: it is gone once the machine stops."""
        shot = self.view.grab() if self.view.connected() == 1 else None
        if shot and shot[2].count(shot[2][:4]) * 4 < len(shot[2]) * 0.999:      # not while it's blank
            self.shot = shot

    def last_picture(self, w, h):
        """The copy as a w x h image, or a blank one to keep the window's size."""
        shot, self.shot = self.shot, None
        if shot:
            sw, sh, bgrx = shot
            image = tk.PhotoImage(data=b"P6 %d %d 255\n" % (sw, sh) + bgrx_to_rgb(bgrx), format="PPM")
            if (sw, sh) == (w, h):
                return image
            if (sw, sh) == (w // 2, h // 2):                # taken at 0.5x
                return image.zoom(2, 2)
        return tk.PhotoImage(width=w, height=h)

    def refresh(self):
        """Brings the picture up to date (only called for the tab in front)."""
        frame = self.frame
        with frame.lock:
            want = frame.rdp
        if want and want != self.key and self.view:
            self.rdp_close()                                # screen mode or port changed: connect again
        if want and not self.view and time.time() >= self.retry:
            self.rdp_open(want)
        elif not want and self.view:
            self.rdp_close()
        self.ticks += 1
        if self.view and self.ticks % 15 == 0:
            self.keep_picture()
        if self.view and self.ticks % 15 == 0 and self.view.connected() == 0:
            self.rdp_close()                                # dropped: try again shortly
            self.retry = time.time() + 3
        with frame.lock:
            dirty, frame.dirty = frame.dirty, False
            png = frame.png if dirty else None
            bgrx = None
            if dirty and not png and frame.width:
                w, h, bgrx = frame.width, frame.height, bytes(frame.bgrx)
        if bgrx:
            self.draw(tk.PhotoImage(data=b"P6 %d %d 255\n" % (w, h) + bgrx_to_rgb(bgrx), format="PPM"))
        elif png:
            try:
                self.draw(tk.PhotoImage(file=png))
            except tk.TclError:
                pass                                        # file being written: next time
        if self.full is not None and not self.masked and self.status() == STOPPED:
            self.mask()


# ---- the window -------------------------------------------------------------------

class Window:
    def __init__(self, names, interval, half, requests):
        self.interval, self.half, self.requests = interval, half, requests
        self.views, self.tabs, self.current = [], {}, None
        self.sound_on = False
        self.capture = None                 # the running hostinput.Capture
        root = self.root = tk.Tk()
        root.configure(background=DARK)
        root.resizable(False, False)        # the window follows the guest's screen size
        self.strip = tk.Frame(root, background=STRIP)
        self.strip.pack(fill="x")
        self.plus = tk.Label(self.strip, text="+", background=STRIP, foreground=GRAY, font=("Segoe UI", 12),
                             cursor="hand2", padx=10)
        self.plus.pack(side="left")
        self.plus.bind("<Button-1>", self.show_menu)
        hover(self.plus)
        self.body = tk.Frame(root, background=DARK)
        self.body.pack()
        self.bar = tk.Frame(root, background=DARK)
        self.bar.pack(fill="x")
        self.status = tk.Label(self.bar, anchor="w", background=DARK, foreground=GRAY, font=("Segoe UI", 9))
        self.status.pack(side="left", fill="x", expand=True)
        self.info = tk.Label(self.bar, text="\u24d8", background=DARK, foreground=GRAY, font=("Segoe UI", 11),
                             cursor="hand2", padx=6)
        self.info.pack(side="right")
        self.info.bind("<Button-1>", self.show_info)
        self.zoom = tk.Label(self.bar, text="0.5x" if half else "1x", background=DARK, foreground=GRAY,
                             font=("Segoe UI", 9, "bold"), cursor="hand2", padx=6)
        self.zoom.pack(side="right")
        self.zoom.bind("<Button-1>", self.toggle_zoom)
        self.sound = tk.Label(self.bar, text=MUTED, background=DARK, foreground=GRAY, font=("Segoe UI Symbol", 14),
                              cursor="hand2", padx=6)
        self.sound.pack(side="right")
        self.sound.bind("<Button-1>", self.toggle_sound)
        self.keys = tk.Label(self.bar, text=KEYBOARD, background=DARK, foreground=GRAY, font=("Segoe UI Symbol", 14),
                             cursor="hand2", padx=6)
        self.keys.pack(side="right")
        self.keys.bind("<Button-1>", self.toggle_input)
        self.hovered = None
        for b in (self.keys, self.sound):
            b.bind("<Enter>", lambda e, b=b: self.hover_button(b))
            b.bind("<Leave>", lambda e: self.hover_button(None))
        root.bind("<Control-i>", self.toggle_input)
        hover(self.info)
        hover(self.zoom)
        root.bind("<Control-m>", self.toggle_sound)
        root.bind("<Control-Tab>", lambda e: self.step(1))
        root.bind("<Control-Shift-Tab>", lambda e: self.step(-1))
        root.bind("<Control-w>", lambda e: self.close_tab(self.current))
        root.protocol("WM_DELETE_WINDOW", self.close)
        for n in names:
            self.open(n, select=False)
        self.select(self.views[0])

    def open(self, name, select=True):
        """Adds a machine's tab, or finds the one it has."""
        view = next((v for v in self.views if v.name == name), None)
        if not view:
            view = MachineView(self, name, self.interval)
            self.views.append(view)
            tab = tk.Frame(self.strip, background=STRIP, cursor="hand2")
            dot = tk.Label(tab, text="\u25cf", background=STRIP, foreground=DOT_WAITING, font=("Segoe UI", 8), padx=6)
            text = tk.Label(tab, text=name, background=STRIP, foreground=GRAY, font=("Segoe UI", 9), pady=5)
            cross = tk.Label(tab, text="\u00d7", background=STRIP, foreground=GRAY, font=("Segoe UI", 11), padx=6)
            for w in (dot, text, cross):
                w.pack(side="left")
            for w in (tab, dot, text):
                w.bind("<Button-1>", lambda e, v=view: self.select(v))
            for w in (tab, dot, text, cross):
                w.bind("<Button-2>", lambda e, v=view: self.close_tab(v))
            cross.bind("<Button-1>", lambda e, v=view: self.close_tab(v))
            hover(cross)
            tab.pack(side="left", before=self.plus)
            self.tabs[view] = (tab, dot, text, cross)
        if select:
            self.select(view)

    def select(self, view):
        if view is self.current:
            return
        self.release_input()
        if self.current:
            self.current.hide()
        self.current = view
        view.show()
        self.color_buttons()
        self.root.title(f"{view.name} - LabViewer")
        for v, (tab, dot, text, cross) in self.tabs.items():
            bg = DARK if v is view else STRIP
            for w in (tab, dot, text, cross):
                w.configure(background=bg)
            text.configure(foreground=WHITE if v is view else GRAY)

    def step(self, by):
        self.select(self.views[(self.views.index(self.current) + by) % len(self.views)])
        return "break"

    def close_tab(self, view):
        if len(self.views) == 1:
            self.close()
            return
        i = self.views.index(view)
        self.views.remove(view)
        if view is self.current:
            self.select(self.views[min(i, len(self.views) - 1)])
        self.tabs.pop(view)[0].destroy()
        view.close()

    def close(self):
        self.release_input()
        for v in self.views:
            v.close()
        self.views = []
        self.root.destroy()

    def show_menu(self, _event=None):
        """The + button: the machines that have no tab yet."""
        menu = tk.Menu(self.root, tearoff=False)
        shown = {v.name for v in self.views}
        try:
            names = sorted(f[:-5] for f in os.listdir(labctl.path("machines")) if f.endswith(".json"))
        except OSError:
            names = []
        for n in names:
            if n not in shown:
                menu.add_command(label=n + ("  (Running)" if labctl.run_state(n) else ""), command=lambda n=n: self.open(n))
        if menu.index("end") is None:
            menu.add_command(label="Every Machine Is Open", state="disabled")
        menu.tk_popup(self.plus.winfo_rootx(), self.plus.winfo_rooty() + self.plus.winfo_height())

    def show_info(self, _event=None):
        name = self.current.name
        try:
            text = machine_info(name)
        except (OSError, labctl.LabError) as e:
            text = str(e)
        messagebox.showinfo(f"{name} - Machine Specs", text, parent=self.root)

    def toggle_zoom(self, _event=None):
        self.half = not self.half
        self.zoom.configure(text="0.5x" if self.half else "1x")
        self.current.set_zoom()

    def sound_works(self):
        view = self.current
        return view.status() != STOPPED and view.frame.has_sound

    def input_works(self):
        view = self.current
        return view.status() != STOPPED and bool(view.view or view.frame.has_keys)

    def hover_button(self, button):
        self.hovered = button
        self.color_buttons()

    def color_buttons(self):
        """Colors the input and sound buttons; dim: no effect now (the machine
        is stopped or can't do it), clicks and shortcuts are ignored."""
        dim = DIM_RED if self.bar.cget("background") == RED else DIM
        for button, works, color in ((self.keys, self.input_works(), DOT_WAITING if self.current.input_on else GRAY),
                                     (self.sound, self.sound_works(), DOT_RUNNING if self.sound_on else GRAY)):
            color, cursor = (WHITE if button is self.hovered else color, "hand2") if works else (dim, "arrow")
            if str(button.cget("foreground")) != color or str(button.cget("cursor")) != cursor:
                button.configure(foreground=color, cursor=cursor)

    def toggle_sound(self, _event=None):
        if not self.sound_works():
            return
        self.sound_on = not self.sound_on
        self.sound.configure(text=SPEAKER if self.sound_on else MUTED)
        self.color_buttons()
        self.current.frame.set_sound(self.sound_on)

    def toggle_input(self, _event=None):
        """Allows input to the machine in front, or makes it view-only again."""
        if not self.input_works():
            return
        self.release_input()
        view = self.current
        view.set_input(not view.input_on)
        if not view.input_on:
            self.root.focus_force()
        self.color_buttons()

    def capture_input(self):
        """A click on a QEMU machine's picture: its keyboard and mouse from now on."""
        view = self.current
        frame = view.frame
        if self.capture or not hostinput or not view.input_on or view.view or not frame.has_keys:
            return
        self.root.focus_force()

        def mouse(dx, dy, buttons):
            scale = 2 if self.half else 1
            frame.send_mouse(dx * scale, dy * scale, buttons)

        capture = hostinput.Capture(self.root.winfo_id(), frame.send_key, mouse)
        if capture.active:
            self.capture = capture
            view.label.configure(cursor="none")

    def release_input(self):
        capture, self.capture = self.capture, None
        if capture:
            capture.stop()
            self.current.label.configure(cursor="")

    def to_front(self):
        self.root.deiconify()
        self.root.attributes("-topmost", True)              # Windows lets no background program take the focus
        self.root.after(200, lambda: self.root.attributes("-topmost", False))

    def refresh(self):
        while True:                                         # machines from later "labctl view" commands
            try:
                names = self.requests.get_nowait()
            except queue.Empty:
                break
            for n in names:
                self.open(n)
            self.to_front()
        if self.capture and not (self.capture.active and self.current.frame.has_keys and
                                 hostinput.in_front(self.root.winfo_id())):
            self.release_input()
        self.current.refresh()
        for v in self.views:
            dot, color = self.tabs[v][1], v.dot()
            if dot.cget("foreground") != color:
                dot.configure(foreground=color)
        text = self.current.status()
        if text != STOPPED:
            text += f"  -  {self.current.input_text()}"
            if self.sound_on and not self.current.frame.has_sound:
                text += "  -  No Sound on This Machine"
        self.status.configure(text=f"  {text}")
        # A stopped machine turns the status bar red.
        stopped = text == STOPPED
        bg = RED if stopped else DARK
        if self.bar.cget("background") != bg:
            for w in (self.bar, self.status, self.keys, self.sound, self.zoom, self.info):
                w.configure(background=bg)
            self.status.configure(foreground=WHITE if stopped else GRAY)
        self.color_buttons()
        self.root.after(66, self.refresh)                   # about 15 frames a second

    def run(self):
        self.refresh()
        self.root.mainloop()


# ---- one window for every "labctl view" ---------------------------------------------

HELLO = "labviewer 1"         # first line of a request and of its answer


def port_file():
    return labctl.path("run", "labviewer.port")


def hand_over(names):
    """Asks an open labviewer to show the machines. False if none is open."""
    try:
        with open(port_file()) as f:
            port = int(f.read())
        with socket.create_connection(("127.0.0.1", port), timeout=2) as c:
            c.sendall((HELLO + "\n" + " ".join(names) + "\n").encode())
            return c.makefile("r").readline().strip() == HELLO
    except (OSError, ValueError):
        return False


def listen(requests):
    """Takes machine names from later labviewer commands (this computer only)."""
    server = socket.create_server(("127.0.0.1", 0))
    os.makedirs(labctl.path("run"), exist_ok=True)
    with open(port_file(), "w") as f:
        f.write(str(server.getsockname()[1]))

    def serve():
        while True:
            try:
                c, _ = server.accept()
                with c:
                    c.settimeout(2)
                    lines = c.makefile("r")
                    if lines.readline(100).strip() != HELLO:
                        continue
                    names = lines.readline(4000).split()
                    for n in names:
                        labctl.load_machine(n)              # only machines that exist
                    requests.put(names)
                    c.sendall((HELLO + "\n").encode())
            except (OSError, ValueError, labctl.LabError):
                pass

    threading.Thread(target=serve, daemon=True).start()
    return server.getsockname()[1]


def forget(port):
    """Removes the port file, unless a newer window has replaced it."""
    try:
        with open(port_file()) as f:
            mine = f.read().strip() == str(port)
        if mine:
            os.remove(port_file())
    except OSError:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(prog="labviewer", description=BANNER, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="+", metavar="name", help="the machines, a tab each")
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between screenshots without VNC")
    ap.add_argument("--zoom", type=float, choices=[0.5, 1.0], default=1.0, help="start at this zoom (the 1x/0.5x button switches)")
    ap.add_argument("--new-window", action="store_true", help="open another window instead of adding tabs to the open one")
    args = ap.parse_args(argv)
    try:
        for n in args.names:
            labctl.load_machine(n)
    except labctl.LabError as e:
        print(f"LabViewer: {e}", file=sys.stderr)
        return 1
    if not args.new_window and hand_over(args.names):
        return 0
    requests = queue.Queue()
    port = None if args.new_window else listen(requests)
    try:
        Window(args.names, args.interval, args.zoom == 0.5, requests).run()
    finally:
        if port:
            forget(port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
