"""labctl - controls the AI Legacy Lab's virtual machines (QEMU and VirtualBox).

Python 3.8 or later, standard library only. Settings, from the environment or
from .env in the project folder (NAME=value lines; the environment wins):
  AILAB_HOME   the lab's data folder (required)
  AILAB_QEMU   the QEMU folder (default: QEMU found on the PATH)
  AILAB_VBOX   the VirtualBox folder (default: its standard install folder)
  AILAB_NAME_PREFIX, AILAB_WORKGROUP   guests' computer names and workgroup

Layout of the data folder:
  machines\\NAME.json   a machine's definition
  disks\\NAME.qcow2     its disk
  share\\               shown to every guest as a read-only drive
  out\\                 screenshots and recordings
  run\\NAME.json        state of a running machine

The guest side is labagent (agent/win32), reached over the guest's COM1,
which QEMU connects to a TCP port on 127.0.0.1.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import time



def load_env_file():
    """Reads NAME=value lines from .env in the project folder into the
    environment, without overriding variables that are already set. Blank
    lines and lines starting with # are skipped; values may be quoted."""
    f = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    try:
        with open(f, encoding="utf-8-sig") as h:
            lines = h.read().splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = (part.strip() for part in line.split("=", 1))
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name and name not in os.environ:
            os.environ[name] = value


load_env_file()     # before vbox reads AILAB_VBOX
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vbox     # noqa: E402  (VirtualBox engine)

BANNER = ("LabCtl - Control the AI Legacy Lab Virtual Machines\n"
          "Version 1.0\n"
          "(C) 2026 Xlfdll Workstation")

HOME = os.environ.get("AILAB_HOME", "")
QEMU = os.environ.get("AILAB_QEMU", "")
NAME_PREFIX = os.environ.get("AILAB_NAME_PREFIX", "LAB-")
WORKGROUP = os.environ.get("AILAB_WORKGROUP", "WORKGROUP")
BASE_PORT = 47000          # machine i uses BASE_PORT + 10*i (+0 QMP, +1 serial)

# Emulated hardware per kind of system. Sound: the cards Windows has drivers
# for out of the box. "cpu" is kept old enough for the system's setup.
PROFILES = {
    "dos":    dict(cpu="486", memory=32, vga="std", sound=["sb16", "adlib"], disk="512M",
                   note="MS-DOS, Windows 3.x"),
    "win9x":  dict(cpu="pentium", memory=128, vga="cirrus", sound=["sb16", "adlib"], disk="2G",
                   note="Windows 95, 98, Me"),
    # stays_on: Windows can't switch the PC off after shutting down.
    # isa-cirrus-vga: a GD5430; NT 3.51's driver doesn't know -vga cirrus (GD5446).
    # chs: QEMU guesses a disk's BIOS geometry at every start, and differently
    # once it has a partition; NT 3.51 then stops with "A disk read error".
    "nt3":    dict(stays_on=True, cpu="486", memory=64, vga="none", extra=["-device", "isa-cirrus-vga"],
                   sound=["sb16,irq=7"], disk="1G", chs="lba",
                   note="Windows NT 3.1, 3.5, 3.51"),
    # IRQ 7: the BIOS table NT reads (MPS) keeps IRQ 5 for PCI, so an SB16 there gets none.
    # boot_once: its CD boots without asking for a key, so after the first
    # restart setup has to go on from the disk.
    "nt4":    dict(stays_on=True, cpu="pentium", memory=128, vga="cirrus", sound=["sb16,irq=7"], disk="2G",
                   boot_once=True, note="Windows NT 4.0"),
    # Windows 2000: 2 CPUs, or GUI setup restarts itself at the DTC step (a race; see
    # the README), and QEMU's disk-full workaround while installing.
    "w2k":    dict(stays_on=True, cpu="pentium3", memory=256, vga="cirrus", sound=["sb16"], disk="8G",
                   smp=2, install_extra=["-win2k-hack"], note="Windows 2000"),
    "xp":     dict(cpu="pentium3", memory=512, vga="cirrus", sound=["AC97"], disk="10G",
                   note="Windows XP, Server 2003"),
    # 64-bit guests need QEMU's x86_64 program. XP x64 has no Cirrus driver, and
    # is set up with the same files as 32-bit XP.
    "xp64":   dict(cpu="Opteron_G1", memory=512, vga="std", sound=["AC97"], disk="10G",
                   system="x86_64", setup="xp", note="Windows XP x64, Server 2003 x64"),
    "win7":   dict(cpu="coreduo", memory=1024, vga="std", sound=["AC97"], disk="20G",
                   note="Windows Vista, 7 (32-bit)"),
}


# VirtualBox's OS type per profile (labctl new --engine vbox).
VBOX_OSTYPE = {"dos": "DOS", "win9x": "Windows98", "nt3": "WindowsNT3x", "nt4": "WindowsNT4",
               "w2k": "Windows2000", "xp": "WindowsXP", "xp64": "WindowsXP_64", "win7": "Windows7"}


# Guest tools built in build\ (agent\win32\build.cmd), copied to the share by init.
GUEST_TOOLS = ("labagent.exe", "labdrv.exe", "labclick.exe", "labset.exe", os.path.join("dos", "labagent.exe"))


class LabError(Exception):
    pass


def is_vbox(m):
    return m.get("engine") == "vbox"


def vbox_call(fn, *args, **kw):
    try:
        return fn(path, *args, **kw)
    except vbox.VBoxError as e:
        raise LabError(f"VirtualBox: {e}")


# ---- paths and state -------------------------------------------------------

def qopt(value):
    """A value inside a QEMU option list: a literal comma is written twice."""
    return str(value).replace(",", ",,")


def path(*parts):
    if not HOME:
        raise LabError("set AILAB_HOME to the lab's data folder, in .env (see .env.example) "
                       "or the environment")
    return os.path.join(HOME, *parts)


def qemu_tool(name):
    """A QEMU program (qemu-img, qemu-system-i386, ...): from AILAB_QEMU, or the PATH."""
    exe = name + (".exe" if os.name == "nt" else "")
    if QEMU:
        f = os.path.join(QEMU, exe)
        if not os.path.exists(f):
            raise LabError(f"{f} not found: check AILAB_QEMU (in .env or the environment)")
        return f
    import shutil
    found = shutil.which(exe)
    if not found:
        raise LabError(f"{exe} not found: set AILAB_QEMU to QEMU's folder (in .env or the environment), "
                       f"or put it on the PATH")
    return found


def machine_file(name):
    return path("machines", name + ".json")


def load_machine(name):
    try:
        with open(machine_file(name), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise LabError(f"no machine named {name} (see labctl list)")


def save_json(file, data):
    os.makedirs(os.path.dirname(file), exist_ok=True)
    with open(file, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


WATCH_ONLY = False      # labviewer sets this: it must not clean up after a machine (see run_state)


def run_state(name):
    """The running machine's state, or None. Finding that a machine has shut
    down by itself, it cleans up: the run file, and a VirtualBox machine's
    throwaway changes. Not in labviewer, which polls all the time and would do
    it at the same moment as labctl stop (restoring a snapshot twice fails)."""
    try:
        with open(path("run", name + ".json"), encoding="utf-8") as f:
            st = json.load(f)
    except FileNotFoundError:
        return None
    if not pid_alive(st["pid"], st.get("started")):
        if WATCH_ONLY:
            return None
        os.remove(path("run", name + ".json"))
        if st.get("engine") == "vbox" and not st.get("keep"):
            try:                                  # the guest shut down by itself: discard its changes
                vbox.after_stop(path, load_machine(name), False)
            except (vbox.VBoxError, LabError, OSError):
                pass
        return None
    return st


def pid_alive(pid, started=None):
    """Whether process pid runs. With started (the time.time() labctl recorded
    when it started the machine), also whether it is that process and not a
    later one that got the same ID (after a crash or reboot of this computer)."""
    if os.name == "nt" and started:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        try:
            times = [ctypes.c_ulonglong() for _ in range(4)]
            if k32.GetProcessTimes(ctypes.c_void_p(h), *[ctypes.byref(t) for t in times]):
                created = times[0].value / 1e7 - 11644473600     # FILETIME to Unix time
                if created > started + 5 or created < started - 600:
                    return False
        finally:
            k32.CloseHandle(ctypes.c_void_p(h))
    if os.name == "nt":
        # Asked of Windows directly: starting tasklist would flash a console
        # window when called from labviewer (pythonw).
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        h = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
        k32.CloseHandle(ctypes.c_void_p(h))
        return bool(ok) and code.value == 259          # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def running(name):
    st = run_state(name)
    if not st:
        raise LabError(f"{name} is not running (labctl start {name})")
    return st


# ---- QMP (QEMU's control protocol) ---------------------------------------------

class QMP:
    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.file = self.sock.makefile("rb")
        self._read()                       # greeting
        self.cmd("qmp_capabilities")

    def _read(self):
        while True:
            line = self.file.readline()
            if not line:
                raise LabError("QEMU closed the control connection")
            msg = json.loads(line)
            if "event" not in msg:
                return msg

    def cmd(self, name, **args):
        req = {"execute": name}
        if args:
            req["arguments"] = args
        self.sock.sendall(json.dumps(req).encode() + b"\n")
        r = self._read()
        if "error" in r:
            raise LabError(f"QEMU: {r['error'].get('desc', r['error'])}")
        return r.get("return")

    def hmp(self, line):
        return self.cmd("human-monitor-command", **{"command-line": line})

    def close(self):
        # The file object keeps the socket open on its own: close both, or
        # QEMU (which serves one control client at a time) stays connected.
        self.file.close()
        self.sock.close()


def qmp(name):
    return QMP(running(name)["qmp"])


# ---- the guest agent ----------------------------------------------------------

class Agent:
    def __init__(self, port, timeout=10):
        """port: the guest's COM1 on 127.0.0.1 (QEMU's, or serialbridge's for
        VirtualBox machines)."""
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.sock.settimeout(timeout)
        self.buf = b""

    def settimeout(self, timeout):
        self.sock.settimeout(timeout)

    def _recv(self):
        data = self.sock.recv(65536)
        if not data:
            raise LabError("the serial connection closed")
        self.buf += data

    def line(self):
        while b"\n" not in self.buf:
            self._recv()
        line, self.buf = self.buf.split(b"\n", 1)
        return line.rstrip(b"\r").decode("latin-1")

    def data(self, n):
        while len(self.buf) < n:
            self._recv()
        d, self.buf = self.buf[:n], self.buf[n:]
        return d

    def send(self, header, payload=b""):
        self.sock.sendall(header.encode("latin-1") + b"\n" + payload)

    def close(self):
        self.sock.close()


PUT_CHUNK = 4096    # the agent acknowledges every chunk (labagent.c, CHUNK)


def agent_put(a, data, remote):
    """Sends a file to the agent, a chunk at a time: the serial port has no
    flow control, so the agent acknowledges each chunk before the next."""
    a.send(f"PUT {len(data)} {remote}")
    for i in range(0, len(data), PUT_CHUNK):
        a.sock.sendall(data[i:i + PUT_CHUNK])
        if i + PUT_CHUNK < len(data):
            r = a.line()
            if r != "ACK":
                return r
    return a.line()


PUT_SPLIT = 1 << 20  # larger files go in 1 MB pieces, joined in the guest


def put_file(a, m, data, remote):
    """Sends a file of any size. A long transfer in one PUT once broke the
    connection for good (8 MB, README Status), while 1 MB pieces work: a
    larger file is sent as pieces that the guest appends with copy /b.
    Returns "OK" or the agent's error line."""
    if len(data) <= PUT_SPLIT:
        return agent_put(a, data, remote)
    path = remote.replace("/", "\\")
    part, q = path + ".part", '"'
    if m["profile"] == "dos":                   # 8.3 names, and no quotes in COPY
        part, q = path[:max(path.rfind("\\"), path.rfind(":")) + 1] + "LABPART.$$$", ""
    r = agent_put(a, data[:PUT_SPLIT], path)
    for i in range(PUT_SPLIT, len(data), PUT_SPLIT):
        if r != "OK":
            return r
        r = agent_put(a, data[i:i + PUT_SPLIT], part)
        if r != "OK":
            return r
        code = agent_shell_quiet(a, m, f'copy /b {q}{path}{q}+{q}{part}{q} {q}{path}{q} >nul')
        if code != 0:
            agent_shell_quiet(a, m, f'del {q}{part}{q}')
            return f"ERR joining the pieces of {path} failed (copy /b exit code {code})"
    agent_shell_quiet(a, m, f'del {q}{part}{q}')
    return r


def agent(name, timeout=10):
    return Agent(running(name)["serial"], timeout)


def ping(name, timeout=3):
    """The agent's PING reply, or None if it does not answer."""
    try:
        a = agent(name, timeout)
    except OSError:
        return None
    try:
        a.buf = b""
        a.send("PING")
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                line = a.line()
            except (OSError, socket.timeout):
                return None
            if line.lower().startswith("ok labagent"):      # older agents: lowercase
                return line[3:]
        return None
    finally:
        a.close()


def exit_code(line):
    """The exit code from an agent's EXIT line, for sys.exit: the low byte, but
    never 0 for a failure whose low byte happens to be 0 (256, 0xC0000100...)."""
    code = int(line[5:])
    return (code & 0xFF) or (1 if code else 0)


# The agent's limits (labagent.c): payloads up to 4000 bytes. Through the shell,
# cmd.exe on Windows NT 4.0 and 2000 takes lines up to 2047 characters,
# "%COMSPEC% /c " included. (Agents built before 2026-12-28 cut shell
# commands off at 1024 characters.)
MAX_PAYLOAD = 4000
MAX_SHELL = 2000


def check_payload(payload, shell):
    limit = MAX_SHELL if shell else MAX_PAYLOAD
    if len(payload) > limit:
        raise LabError(f"the command is {len(payload)} bytes; the agent takes at most {limit}"
                       + (" through the shell" if shell else "") + ": use labctl script for long commands")


def guest_text(data, encoding):
    return data.decode(encoding, errors="replace")


def agent_error(name, line):
    """The text of an agent's reply, decoded in the guest's code page."""
    text = line[4:] if line.startswith("ERR ") else line
    try:
        enc = load_machine(name).get("encoding", "cp437")
    except LabError:
        enc = "cp437"
    return text.encode("latin-1").decode(enc, errors="replace")


# ---- commands -------------------------------------------------------------------

def cmd_init(args):
    for d in ("machines", "disks", "share", "out", "run", "backups"):
        os.makedirs(path(d), exist_ok=True)
    import shutil
    for exe in GUEST_TOOLS:
        src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "build", exe)
        if os.path.exists(src):
            os.makedirs(os.path.dirname(path("share", exe)), exist_ok=True)
            shutil.copyfile(src, path("share", exe))
            print(f"Copied {exe} to {path('share')}.")
    print(f"Lab folders are ready in {HOME}.")


def cmd_profiles(args):
    for k, p in PROFILES.items():
        snd = "+".join(p["sound"])
        print(f"{k:7} {p['note']:28} cpu {p['cpu']:9} {p['memory']:5} MB  disk {p['disk']:5} {p['vga']:7} {snd}")


def cmd_new(args):
    if args.profile not in PROFILES:
        raise LabError(f"unknown profile {args.profile} (see labctl profiles)")
    if os.path.exists(machine_file(args.name)):
        raise LabError(f"{args.name} already exists")
    p = PROFILES[args.profile]
    used = set()
    for f in os.listdir(path("machines")) if os.path.isdir(path("machines")) else []:
        if f.endswith(".json"):
            with open(path("machines", f), encoding="utf-8") as h:
                used.add(json.load(h).get("slot"))
    slot = next(i for i in range(1, 100) if i not in used)
    size = args.disk_size or p["disk"]
    if args.engine == "vbox":
        m = dict(name=args.name, profile=args.profile, engine="vbox", slot=slot, cpu="host", memory=args.memory or p["memory"],
                 vga="vboxvga", sound=["ac97"], disk=path("disks", args.name + ".vdi"), share=False,
                 encoding=args.encoding, serial_port=BASE_PORT + 10 * slot + 1, ostype=VBOX_OSTYPE[args.profile])
        units = {"M": 1, "G": 1024}
        vbox_call(vbox.create, m, disk_size_mb=int(float(size[:-1]) * units[size[-1].upper()]))
        save_json(machine_file(args.name), m)
        print(f"Created {args.name} ({p['note']}, VirtualBox): {size} disk {m['disk']}")
        return
    disk = path("disks", args.name + ".qcow2")
    if not os.path.exists(disk):
        os.makedirs(path("disks"), exist_ok=True)
        subprocess.run([qemu_tool("qemu-img"),
                        "create", "-q", "-f", "qcow2", disk, size], check=True)
    m = dict(name=args.name, profile=args.profile, slot=slot, cpu=p["cpu"], memory=args.memory or p["memory"],
             vga=p["vga"], sound=p["sound"], disk=disk, share=True, encoding=args.encoding,
             extra=list(p.get("extra", [])))
    for k in ("smp", "system"):
        if p.get(k):
            m[k] = p[k]
    save_json(machine_file(args.name), m)
    print(f"Created {args.name} ({p['note']}): {size} disk {disk}")


SETUP_TEMPLATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "setup")


def cmd_prepare(args):
    """Writes a machine's unattended-setup files (with the product key) to
    setup\\NAME in the data folder; they go on the setup floppy."""
    m = load_machine(args.name)
    out = path("setup", args.name)
    if args.clean:
        import shutil
        shutil.rmtree(out, ignore_errors=True)
        print(f"Removed {out}.")
        return
    src = os.path.join(SETUP_TEMPLATES, PROFILES[m["profile"]].get("setup", m["profile"]))
    if not os.path.isdir(src):
        raise LabError(f"no setup files for the {m['profile']} profile yet")
    templates = {}
    for f in os.listdir(src):
        with open(os.path.join(src, f), "rb") as h:
            templates[f] = h.read()
    needs_key = any(b"{PRODUCT_KEY}" in data for data in templates.values())
    if needs_key and not args.key:
        raise LabError("--key is needed")
    os.makedirs(out, exist_ok=True)
    values = {"{PRODUCT_KEY}": args.key or "", "{COMPUTER_NAME}": (args.computer_name or NAME_PREFIX + args.name).upper()[:15],
              "{WORKGROUP}": WORKGROUP}
    for f, data in templates.items():
        for k, v in values.items():
            data = data.replace(k.encode(), v.encode("latin-1"))
        with open(os.path.join(out, f), "wb") as h:
            h.write(data)
    import shutil
    for exe in ("labagent.exe", "labclick.exe", "labset.exe"):
        shutil.copyfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "build", exe), os.path.join(out, exe))
    print(f"Setup files are in {out}" + (" (they contain the product key: remove them with --clean after setup)." if needs_key else "."))


def qemu_img(*args):
    exe = qemu_tool("qemu-img")
    subprocess.run([exe, *args], check=True)


def backup_file(name):
    return path("backups", name + ".qcow2")


def cmd_backup(args):
    """Writes a compressed copy of a stopped machine's disk to
    backups\\NAME.qcow2 (one per machine: it replaces the previous one),
    with the machine's definition next to it."""
    m = load_machine(args.name)
    if run_state(args.name):
        raise LabError(f"stop {args.name} first")
    out = backup_file(args.name)
    os.makedirs(path("backups"), exist_ok=True)
    tmp = out + ".tmp"
    if is_vbox(m) and vbox.snapshots(path, args.name) - {vbox.CLEAN, vbox.READY}:
        raise LabError(f"{args.name} has snapshots labctl didn't make")
    print(f"Compressing {m['disk']}...")
    qemu_img("convert", "-c", "-p", "-O", "qcow2", m["disk"], tmp)
    for f in os.listdir(path("machines")):              # clones backed by the old backup
        if f.endswith(".json"):
            with open(path("machines", f), encoding="utf-8") as h:
                if json.load(h).get("backing") == out and os.path.exists(out):
                    os.remove(tmp)
                    raise LabError(f"machine {f[:-5]} is based on the current backup; "
                                   f"remove it or flatten it (labctl flatten) first")
    os.replace(tmp, out)
    save_json(path("backups", args.name + ".json"), dict(m, backed_up=time.strftime("%Y-%m-%d %H:%M")))
    print(f"Backed up to {out} ({os.path.getsize(out) / 1048576:.0f} MB; the disk is "
          f"{os.path.getsize(m['disk']) / 1048576:.0f} MB).")


def cmd_restore(args):
    """Replaces a stopped machine's disk with its backup."""
    m = load_machine(args.name)
    if run_state(args.name):
        raise LabError(f"stop {args.name} first")
    src = backup_file(args.source or args.name)
    if not os.path.exists(src):
        raise LabError(f"no backup at {src}")
    print(f"Restoring {m['disk']} from {src}...")
    if is_vbox(m):
        vbox_call(vbox.drop_snapshots, args.name)
        vbox_call(vbox.manage, "storageattach", args.name, "--storagectl", "IDE", "--port", "0", "--device", "0",
                  "--medium", "none")
        vbox.close_disk(path, m["disk"])
        qemu_img("convert", "-p", "-O", "vdi", src, m["disk"] + ".tmp.vdi")
        os.replace(m["disk"] + ".tmp.vdi", m["disk"])
        vbox_call(vbox.manage, "storageattach", args.name, "--storagectl", "IDE", "--port", "0", "--device", "0",
                  "--type", "hdd", "--medium", m["disk"])
    else:
        qemu_img("convert", "-p", "-O", "qcow2", src, m["disk"] + ".tmp")
        os.replace(m["disk"] + ".tmp", m["disk"])
    m.pop("backing", None)
    save_json(machine_file(args.name), m)
    print("Restored.")


def cmd_clone(args):
    """Creates a new machine from a backup. Its disk only stores what
    differs from the backup, so it takes little space; the backup must stay."""
    src = backup_file(args.source)
    if not os.path.exists(src):
        raise LabError(f"no backup named {args.source} (labctl backup {args.source})")
    if os.path.exists(machine_file(args.name)):
        raise LabError(f"{args.name} already exists")
    with open(path("backups", args.source + ".json"), encoding="utf-8") as h:
        m = json.load(h)
    m.pop("backed_up", None)
    used = set()
    for f in os.listdir(path("machines")):
        if f.endswith(".json"):
            with open(path("machines", f), encoding="utf-8") as h:
                used.add(json.load(h).get("slot"))
    slot = next(i for i in range(1, 100) if i not in used)
    if args.engine == "vbox":
        # A full copy: VirtualBox can't build on a QEMU backup.
        m.update(name=args.name, engine="vbox", slot=slot, cpu="host", vga="vboxvga", sound=["ac97"], share=False,
                 disk=path("disks", args.name + ".vdi"), serial_port=BASE_PORT + 10 * slot + 1,
                 ostype=VBOX_OSTYPE.get(m["profile"], "Other"),
                 qemu_img=qemu_tool("qemu-img"))
        m.pop("backing", None)
        m.pop("extra", None)
        vbox_call(vbox.create, m, from_image=src)
        m.pop("qemu_img")
        save_json(machine_file(args.name), m)
        print(f"Created {args.name} (VirtualBox) from {src}: {m['disk']}")
        return
    disk = path("disks", args.name + ".qcow2")
    qemu_img("create", "-q", "-f", "qcow2", "-b", src, "-F", "qcow2", disk)
    m.update(name=args.name, slot=slot, disk=disk, backing=src)
    if m.pop("engine", None) == "vbox":           # a VirtualBox backup: QEMU's hardware from the profile
        p = PROFILES[m["profile"]]
        m.update(cpu=p["cpu"], vga=p["vga"], sound=p["sound"], share=True, extra=list(p.get("extra", [])))
        for k in ("smp", "system"):
            if p.get(k):
                m[k] = p[k]
        for k in ("serial_port", "ostype", "vbox_audio"):
            m.pop(k, None)
    save_json(machine_file(args.name), m)
    print(f"Created {args.name} from {src} (its disk starts empty and grows with changes).")


def cmd_flatten(args):
    """Makes a cloned machine's disk standalone (no longer needs the backup)."""
    m = load_machine(args.name)
    if run_state(args.name):
        raise LabError(f"stop {args.name} first")
    if is_vbox(m) or not m.get("backing"):
        print(f"{args.name} is already standalone.")
        return
    qemu_img("convert", "-p", "-O", "qcow2", m["disk"], m["disk"] + ".tmp")
    os.replace(m["disk"] + ".tmp", m["disk"])
    m.pop("backing")
    save_json(machine_file(args.name), m)
    print(f"{args.name} no longer depends on its backup.")


def cmd_delete(args):
    """Deletes a stopped machine and its disk (not its backup)."""
    m = load_machine(args.name)
    if run_state(args.name):
        raise LabError(f"stop {args.name} first")
    if is_vbox(m):
        vbox.unregister(path, args.name)
        vbox.close_disk(path, m["disk"])
    for f in (m["disk"], machine_file(args.name), path("run", args.name + ".log")):
        try:
            os.remove(f)
        except FileNotFoundError:
            pass
    print(f"Deleted {args.name}." + (" Its backup stays." if os.path.exists(backup_file(args.name)) else ""))


def cmd_list(args):
    if not os.path.isdir(path("machines")):
        print("No machines yet (labctl init, then labctl new).")
        return
    for f in sorted(os.listdir(path("machines"))):
        if not f.endswith(".json"):
            continue
        name = f[:-5]
        m = load_machine(name)
        st = run_state(name)
        state = "stopped"
        if st:
            state = "running" + (" (changes kept)" if st.get("keep") else " (throwaway)")
        print(f"{name:12} {m['profile']:7} {m.get('engine', 'qemu'):6} {state}")


def start_vbox(args, m):
    if args.record:
        raise LabError("sound recording needs a QEMU machine")
    if args.ready and (args.floppy or args.install or args.keep):
        raise LabError("--ready can't be combined with --floppy, --install or --keep")
    os.makedirs(path("run"), exist_ok=True)
    floppy = None
    if args.floppy:
        floppy = os.path.abspath(args.floppy)
        if os.path.isdir(floppy):          # a folder: made into a floppy image for this session
            img = path("run", m["name"] + "-floppy.img")
            vbox_call(vbox.close_floppy, img)
            try:
                vbox.make_floppy(floppy, img)
            except vbox.VBoxError as e:
                raise LabError(str(e))
            floppy = img
    log = open(path("run", m["name"] + ".log"), "w")
    proc = vbox_call(vbox.start, m, keep=args.keep, ready=args.ready, floppy=floppy,
                     install=bool(args.install and args.cd and args.keep),
                     cd=os.path.abspath(args.cd) if args.cd else None, show=args.show, log=log)
    bridge = start_bridge(m)
    time.sleep(2)
    if proc.poll() is not None:
        log.close()
        stop_bridge({"bridge": bridge.pid})
        with open(path("run", m["name"] + ".log"), encoding="utf-8", errors="replace") as f:
            raise LabError("VirtualBox did not start:\n" + f.read().strip())
    save_json(path("run", m["name"] + ".json"),
              dict(engine="vbox", pid=proc.pid, serial=m["serial_port"], bridge=bridge.pid,
                   keep=args.keep, started=time.time(),
                   ready=args.ready, cd=os.path.abspath(args.cd) if args.cd else None))
    mode = "changes are kept" if args.keep else "throwaway: changes are discarded when it stops"
    print(f"Started {m['name']} (VirtualBox, {mode}{', resumed from its ready state' if args.ready else ''}).")
    if args.ready:
        if args.cd:                        # drives can only change once the resumed machine runs
            time.sleep(1)
            vbox_call(vbox.set_cd, m["name"], os.path.abspath(args.cd))
        sync_clock(m["name"])


def background_python():
    """The Python to run a background script with, and the process flags, so
    that no console window opens. pythonw.exe comes from the real installation:
    sys.executable can be a launcher (such as uv's), which starts python.exe
    and with it a console."""
    if os.name != "nt":
        return sys.executable, 0
    dirs = [sys.base_prefix, sys.prefix, os.path.dirname(sys.executable)]
    if sys.prefix != sys.base_prefix:       # a virtual environment: stay in it
        dirs.insert(0, os.path.dirname(sys.executable))
    for d in dirs:
        w = os.path.join(d, "pythonw.exe")
        if os.path.exists(w):
            return w, subprocess.DETACHED_PROCESS
    return sys.executable, subprocess.CREATE_NO_WINDOW      # a hidden console, which its children share


def start_bridge(m):
    """Starts serialbridge for a VirtualBox machine: it holds the machine's COM1
    pipe for the whole run and serves the agent on 127.0.0.1 (see serialbridge.py)."""
    here = os.path.dirname(os.path.abspath(__file__))
    exe, flags = background_python()
    flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return subprocess.Popen([exe, "-I", os.path.join(here, "serialbridge.py"), vbox.pipe_name(m["name"]),
                             str(m["serial_port"])], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)


def stop_bridge(st):
    """serialbridge ends by itself when its machine stops; this makes sure."""
    pid = (st or {}).get("bridge")
    if pid and pid_alive(pid):
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))   # /T: a python shim starts the real interpreter


def sync_clock(name):
    """A resumed machine's clock is still at the time it was saved."""
    deadline = time.time() + 30
    while time.time() < deadline and not ping(name, 2):
        time.sleep(1)
    t = time.localtime()
    cmd = f"date {t.tm_mon:02d}-{t.tm_mday:02d}-{t.tm_year} & time {t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d}".encode()
    try:
        a = agent(name)
        try:
            a.send(f"SHELL 10000 {len(cmd)}", cmd)
            while not a.line().startswith(("EXIT", "TIMEOUT", "ERR")):
                pass
        finally:
            a.close()
    except (OSError, LabError):
        print("LabCtl: couldn't set the guest's clock", file=sys.stderr)


def power_off_vbox(name, m):
    """Powers a VirtualBox machine off and discards the session's changes."""
    st = run_state(name)
    vbox.power(path, name, "poweroff")
    deadline = time.time() + 30
    while st and time.time() < deadline and pid_alive(st["pid"]):
        time.sleep(1)
    stop_bridge(st)
    try:
        os.remove(path("run", name + ".json"))
    except FileNotFoundError:
        pass
    vbox.after_stop(path, m, False)


def cmd_savestate(args):
    """Boots a stopped VirtualBox machine and saves it running (booted,
    agent answering) as its ready state: start --ready resumes it in seconds."""
    m = load_machine(args.name)
    if not is_vbox(m):
        raise LabError("saved ready states are for VirtualBox machines")
    if run_state(args.name):
        raise LabError(f"stop {args.name} first")
    args.keep = args.ready = args.show = args.install = False
    args.record = args.floppy = args.cd = None
    for attempt in range(1, args.tries + 1):
        start_vbox(args, m)
        saved = False
        try:
            r = None
            deadline = time.time() + args.timeout
            while time.time() < deadline and not r:
                time.sleep(2)
                r = ping(args.name, 3)
            if r:
                time.sleep(args.settle)                # let startup programs finish
                print("Saving the running machine...")
                vbox_call(vbox.save_ready, args.name)
                saved = True
        finally:
            power_off_vbox(args.name, m)
        if saved:
            break
        # XP sometimes freezes early in boot under VirtualBox; another boot works.
        print(f"LabCtl: the agent in {args.name} did not answer within {args.timeout} s "
              f"(try {attempt} of {args.tries})", file=sys.stderr)
    else:
        raise LabError(f"{args.name} did not finish booting in {args.tries} tries")
    print(f"Saved. labctl start {args.name} --ready resumes it.")


def cmd_start(args):
    m = load_machine(args.name)
    if run_state(args.name):
        raise LabError(f"{args.name} is already running")
    if is_vbox(m):
        return start_vbox(args, m)
    if args.ready:
        raise LabError("--ready is for VirtualBox machines (labctl savestate)")
    qmp_port = BASE_PORT + 10 * m["slot"]
    serial_port = qmp_port + 1
    exe = qemu_tool("qemu-system-" + m.get("system", "i386") + ("w" if args.show and os.name == "nt" else ""))
    chs = PROFILES[m["profile"]].get("chs")
    q = [exe, "-name", m["name"], "-machine", "pc", "-cpu", m["cpu"], "-m", str(m["memory"]),
         "-rtc", "base=localtime", "-nic", "none", "-vga", m["vga"],
         # Throwaway unless --keep: changes go to a temporary overlay (only on
         # this disk: QEMU's global -snapshot refuses read-only drives).
         "-drive", f"file={qopt(m['disk'])},if=none,id=hd0,format=qcow2" + ("" if args.keep else ",snapshot=on"),
         "-device", "ide-hd,drive=hd0,bus=ide.0,unit=0" + (f",bios-chs-trans={chs}" if chs else ""),
         "-audiodev", (f"wav,id=snd,path={qopt(os.path.abspath(args.record))}" if args.record else
                       f"{'dsound' if args.show and os.name == 'nt' else 'none'},id=snd"),
         "-qmp", f"tcp:127.0.0.1:{qmp_port},server=on,wait=off",
         "-serial", f"tcp:127.0.0.1:{serial_port},server=on,wait=off",
         "-display", "sdl" if args.show else "none",
         # VNC on this computer only, so the screen can be watched at any
         # time (labctl view) without disturbing the machine. It carries the
         # sound too, for viewers that ask for it.
         "-vnc", f"127.0.0.1:{m['slot']},audiodev=snd"]
    if m.get("smp"):
        q += ["-smp", str(m["smp"])]
    installing = bool(args.cd and args.keep and args.install)
    for card in m["sound"]:
        q += ["-device", f"{card},audiodev=snd"]
    # Not while installing: Windows 2000 setup gives the share's partition C:
    # and installs on E:.
    if m.get("share", True) and not args.no_share and not args.install:
        # IDE disks can't be read-only, so the guest may write to the share,
        # but writes go to a temporary overlay: the host folder never changes.
        q += ["-drive", f"file=fat:{qopt(path('share'))},if=ide,index=1,format=raw,snapshot=on"]
    # Media are used where they are, read-only.
    cd = os.path.abspath(args.cd) if args.cd else ""
    q += ["-drive", f"id=cd0,if=ide,index=2,media=cdrom,readonly=on" + (f",file={qopt(cd)}" if cd else "")]
    if args.floppy:
        fd = os.path.abspath(args.floppy)
        if os.path.isdir(fd):        # a folder shown as a floppy (setup files)
            q += ["-drive", f"id=fd0,if=floppy,index=0,format=raw,file=fat:floppy:{qopt(fd)},snapshot=on"]
        else:
            q += ["-drive", f"id=fd0,if=floppy,index=0,format=raw,file={qopt(fd)}" + ("" if args.floppy_write else ",readonly=on")]
    else:
        q += ["-drive", "id=fd0,if=floppy,index=0"]     # empty, for `labctl media --floppy`
    boot = {"disk": "c", "cd": "d", "floppy": "a"}[args.boot or ("cd" if args.cd and args.keep and args.install else "disk")]
    once = installing and boot == "d" and PROFILES.get(m["profile"], {}).get("boot_once")
    q += ["-boot", "order=c,once=d" if once else f"order={boot}"]
    if installing:
        q += PROFILES.get(m["profile"], {}).get("install_extra", [])
    q += m.get("extra", [])

    os.makedirs(path("run"), exist_ok=True)
    log = open(path("run", m["name"] + ".log"), "w")
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | (0 if args.show else subprocess.CREATE_NO_WINDOW)
    proc = subprocess.Popen(q, stdout=log, stderr=subprocess.STDOUT, creationflags=flags, close_fds=True)
    time.sleep(1.5)
    if proc.poll() is not None:
        log.close()
        with open(path("run", m["name"] + ".log"), encoding="utf-8", errors="replace") as f:
            raise LabError("QEMU did not start:\n" + f.read().strip())
    save_json(path("run", m["name"] + ".json"),
              dict(pid=proc.pid, qmp=qmp_port, serial=serial_port, vnc=5900 + m["slot"], keep=args.keep, started=time.time(), command=q))
    mode = "changes are kept" if args.keep else "throwaway: changes are discarded when it stops"
    print(f"Started {m['name']} ({mode}).")


def cmd_wait(args):
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        running(args.name)
        r = ping(args.name)
        if r:
            print(r)
            return 0
        time.sleep(2)
    raise LabError(f"the agent in {args.name} did not answer within {args.timeout} s")


def cmd_ping(args):
    r = ping(args.name, args.timeout)
    if not r:
        raise LabError(f"no answer from the agent in {args.name}")
    print(r)


def cmd_run(args, shell=True):
    m = load_machine(args.name)
    payload = args.command.encode(m.get("encoding", "mbcs" if os.name == "nt" else "latin-1"), errors="replace")
    check_payload(payload, shell)
    # No time limit: wait as long as the command runs (a silent command sends
    # nothing until it ends, and giving up early leaves its reply to the next
    # connection).
    if not args.timeout and not ping(args.name, 30):     # waiting without a limit needs an agent that answers
        raise LabError(f"the agent in {args.name} does not answer (labctl wait {args.name})")
    a = agent(args.name, timeout=args.timeout + 30 if args.timeout else None)
    try:
        a.send(f"{'SHELL' if shell else 'RUN'} {int((args.timeout or 0) * 1000)} {len(payload)}", payload)
        out = sys.stdout.buffer
        while True:
            line = a.line()
            if line.startswith("OUT "):
                data = a.data(int(line[4:]))
                out.write(guest_text(data, m.get("encoding", "cp437")).encode(sys.stdout.encoding or "utf-8", errors="replace"))
                out.flush()
            elif line.startswith("EXIT "):
                return exit_code(line)
            elif line == "TIMEOUT":
                raise LabError("the command timed out and was stopped")
            elif line.startswith("ERR "):
                raise LabError(agent_error(args.name, line))
    finally:
        a.close()


def cmd_script(args):
    """Copies a batch file into the guest and runs it: avoids quoting
    problems when commands contain quotes (Windows PowerShell mangles them
    on their way to labctl)."""
    with open(args.file, "rb") as f:
        data = f.read().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    remote = r"C:\labscript.bat"
    a = agent(args.name, timeout=60)
    try:
        r = agent_put(a, data, remote)
        if r != "OK":
            raise LabError(agent_error(args.name, r))
    finally:
        a.close()
    args.command = remote
    try:
        return cmd_run(args)
    finally:
        a = agent(args.name)
        try:
            cmd = f"del {remote}".encode()
            a.send(f"SHELL 10000 {len(cmd)}", cmd)
            while not a.line().startswith(("EXIT", "TIMEOUT", "ERR")):
                pass
        except (OSError, LabError):
            pass
        finally:
            a.close()


def cmd_exec(args):
    return cmd_run(args, shell=False)


def cmd_launch(args):
    a = agent(args.name)
    try:
        payload = args.command.encode(load_machine(args.name).get("encoding", "mbcs" if os.name == "nt" else "latin-1"),
                                      errors="replace")
        check_payload(payload, False)
        a.send(f"START {len(payload)}", payload)
        r = a.line()
        if not r.startswith("OK"):
            raise LabError(agent_error(args.name, r))
        print(f"Started, process {r[3:]}.")
    finally:
        a.close()


def cmd_put(args):
    with open(args.local, "rb") as f:
        data = f.read()
    a = agent(args.name, timeout=120)
    try:
        r = put_file(a, load_machine(args.name), data, args.remote)
        if r != "OK":
            raise LabError(agent_error(args.name, r))
        print(f"Copied {len(data)} bytes to {args.remote}.")
    finally:
        a.close()


def agent_shell_quiet(a, m, command):
    """Runs a command through the guest's shell on an open connection,
    discarding its output. Returns the exit code."""
    payload = command.encode(m.get("encoding", "mbcs" if os.name == "nt" else "latin-1"), errors="replace")
    check_payload(payload, True)
    a.settimeout(None)
    a.send(f"SHELL 0 {len(payload)}", payload)
    while True:
        line = a.line()
        if line.startswith("OUT "):
            a.data(int(line[4:]))
        elif line.startswith("EXIT "):
            return exit_code(line)
        else:
            raise LabError(f"unexpected answer: {line}")


def cmd_putdir(args):
    """Copies a folder tree into the guest over one connection: makes the
    folders first (a few mkdir commands), then sends the files."""
    import fnmatch
    m = load_machine(args.name)
    local = os.path.abspath(args.local)
    if not os.path.isdir(local):
        raise LabError(f"{args.local} is not a folder")
    remote = args.remote.rstrip("\\")
    excludes = args.exclude or []

    def skipped(rel):
        parts = rel.replace("\\", "/").split("/")
        return any(fnmatch.fnmatch(p, x) for x in excludes for p in parts)

    dirs, files = [remote], []
    for root, subdirs, names in os.walk(local):
        rel_root = os.path.relpath(root, local)
        subdirs[:] = sorted(d for d in subdirs if not skipped(os.path.join(rel_root, d)))
        for d in subdirs:
            dirs.append(remote + "\\" + os.path.normpath(os.path.join(rel_root, d)).replace("/", "\\"))
        for n in sorted(names):
            rel = os.path.normpath(os.path.join(rel_root, n))
            if not skipped(rel):
                files.append((os.path.join(local, rel), remote + "\\" + rel.replace("/", "\\")))
    a = agent(args.name, timeout=120)
    try:
        # Make the folders in batches, within the shell's line limit (MAX_SHELL).
        batch = []
        for d in dirs + [None]:
            cmd = " & ".join(f'mkdir "{x}" 2>nul' for x in batch)
            if d is None or len(cmd) + len(d) > 800:
                if batch:
                    agent_shell_quiet(a, m, cmd)
                batch = []
            if d is not None:
                batch.append(d)
        total = 0
        for src, dst in files:
            with open(src, "rb") as f:
                data = f.read()
            r = put_file(a, m, data, dst)
            if r != "OK":
                raise LabError(f"{dst}: " + agent_error(args.name, r))
            total += len(data)
        print(f"Copied {len(files)} files ({total} bytes) in {len(dirs)} folders to {remote}.")
    finally:
        a.close()


def cmd_get(args):
    a = agent(args.name, timeout=120)
    try:
        a.send(f"GET {args.remote}")
        r = a.line()
        if not r.startswith("DATA "):
            raise LabError(agent_error(args.name, r))
        data = a.data(int(r[5:]))
        local = args.local or os.path.basename(args.remote.replace("\\", "/"))
        with open(local, "wb") as f:
            f.write(data)
        print(f"Copied {len(data)} bytes to {os.path.abspath(local)}.")
    finally:
        a.close()


def cmd_view(args):
    """Opens labviewer (a view-only window with a tab for each machine; an open
    one gets the new tabs), or with --vnc, an installed VNC viewer (which can
    also send keys and clicks). labviewer also works on a stopped machine: it
    shows it once it starts."""
    machines = [load_machine(n) for n in args.names]
    m, args.name = machines[0], args.names[0]
    if (args.rdp or args.vnc) and len(machines) > 1:
        raise LabError("--vnc and --rdp open one machine at a time")
    if args.rdp:
        st = running(args.name)
        if st.get("engine") != "vbox":
            raise LabError("--rdp is for VirtualBox machines (QEMU machines: --vnc)")
        port = vbox.rdp_port(m)
        mstsc = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "mstsc.exe")
        # A fixed size: with Guest Additions the guest's screen follows the window.
        subprocess.Popen([mstsc, f"/v:127.0.0.1:{port}", "/w:1024", "/h:768"], close_fds=True)
        print(f"Opened Remote Desktop Connection on {args.name} (127.0.0.1:{port}); it can send keys and clicks.")
        return
    if args.vnc:
        st = running(args.name)
        if st.get("engine") == "vbox":
            raise LabError("VirtualBox machines have no VNC server here; use --rdp, or labctl view")
        candidates = [r"C:\Program Files\RealVNC\vncviewer.exe",
                      r"C:\Program Files\RealVNC\VNC Viewer\vncviewer.exe",
                      r"C:\Program Files\TigerVNC\vncviewer.exe",
                      r"C:\Program Files\TightVNC\tvnviewer.exe"]
        viewer = next((c for c in candidates if os.path.exists(c)), None)
        if not st.get("vnc"):
            raise LabError(f"{args.name} was started without VNC; use labctl view {args.name}")
        target = f"127.0.0.1:{st['vnc']}"
        if not viewer:
            raise LabError(f"no VNC viewer found; connect one to {target}")
        subprocess.Popen([viewer, target], close_fds=True)
        print(f"Opened a VNC viewer on {target}.")
        return
    here = os.path.dirname(os.path.abspath(__file__))
    py, flags = background_python()
    subprocess.Popen([py, "-I", os.path.join(here, "labviewer.py"), *args.names, "--interval", str(args.interval),
                      "--zoom", str(args.zoom)] + (["--new-window"] if args.new_window else []),
                     close_fds=True, creationflags=flags)
    for name in args.names:
        st = run_state(name)
        if st and st.get("engine") == "vbox":
            how = "live over RDP" if vbox.info(path, name).get("vrde") == "on" else "screenshots"
        else:
            how = ("live over VNC" if st.get("vnc") else "screenshots") if st else "it shows the machine once it starts"
        print(f"Opened LabViewer on {name} ({how}).")


def cmd_screen(args):
    file = os.path.abspath(args.file or path("out", f"{args.name}-{time.strftime('%Y%m%d-%H%M%S')}.png"))
    screenshot(args.name, file)
    print(file)


def screenshot(name, file):
    """Saves the machine's screen as a PNG (QEMU or VirtualBox)."""
    st = running(name)
    if st.get("engine") == "vbox":
        vbox_call(vbox.screenshot, name, file)
        return
    q = qmp(name)
    try:
        q.cmd("screendump", filename=file, format="png")
    finally:
        q.close()


# send-key names for characters typed with "type"
_KEYS = {" ": "spc", "\n": "ret", "\t": "tab", "-": "minus", "=": "equal", "[": "bracket_left",
         "]": "bracket_right", ";": "semicolon", "'": "apostrophe", "`": "grave_accent",
         "\\": "backslash", ",": "comma", ".": "dot", "/": "slash"}
_SHIFTED = {"!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8", "(": "9",
            ")": "0", "_": "-", "+": "=", "{": "[", "}": "]", ":": ";", '"': "'", "~": "`",
            "|": "\\", "<": ",", ">": ".", "?": "/"}


def _keys_for(ch):
    shift = False
    if ch in _SHIFTED:
        ch, shift = _SHIFTED[ch], True
    elif ch.isalpha() and ch.isupper():
        ch, shift = ch.lower(), True
    if ch.isalnum() and ch.isascii():
        key = ch
    elif ch in _KEYS:
        key = _KEYS[ch]
    else:
        raise LabError(f"cannot type {ch!r}")
    return (["shift"] if shift else []) + [key]


def send_keys(q, keys, hold=100):
    q.cmd("send-key", keys=[{"type": "qcode", "data": k} for k in keys], **{"hold-time": hold})


def cmd_click(args):
    """Clicks at a screen position inside the guest (labclick, which the
    setup script puts in the guest's Windows folder)."""
    cmd = f"labclick {args.x} {args.y} {args.how}".encode()
    a = agent(args.name)
    try:
        a.send(f"SHELL 15000 {len(cmd)}", cmd)
        while True:
            line = a.line()
            if line.startswith("OUT "):
                a.data(int(line[4:]))
            elif line.startswith("EXIT "):
                code = exit_code(line)
                if code:
                    raise LabError(f"labclick failed (exit {code}); is labclick.exe in the guest's Windows folder?")
                return
            elif line == "TIMEOUT":
                raise LabError("labclick timed out")
            elif line.startswith("ERR "):
                raise LabError(agent_error(args.name, line))
    finally:
        a.close()


def cmd_key(args):
    if running(args.name).get("engine") == "vbox":
        for combo in args.keys:
            vbox_call(vbox.send_keys, args.name, combo.split("-"))
            time.sleep(args.delay)
        return
    q = qmp(args.name)
    try:
        for combo in args.keys:
            send_keys(q, combo.split("-"))
            time.sleep(args.delay)
    finally:
        q.close()


def cmd_type(args):
    if running(args.name).get("engine") == "vbox":
        vbox_call(vbox.type_text, args.name, args.text.replace("\\n", "\n"))
        return
    q = qmp(args.name)
    try:
        for ch in args.text.replace("\\n", "\n"):
            send_keys(q, _keys_for(ch), 50)
            time.sleep(args.delay)
    finally:
        q.close()


def cmd_record(args):
    if running(args.name).get("engine") == "vbox":
        raise LabError("sound recording needs a QEMU machine (labctl start NAME --record FILE.wav)")
    q = qmp(args.name)
    try:
        if args.action == "start":
            file = os.path.abspath(args.file or path("out", f"{args.name}-{time.strftime('%Y%m%d-%H%M%S')}.wav"))
            # wavcapture is deprecated in QEMU 10.2 and later (it still works);
            # start --record is the lasting way to record a whole session.
            quoted = '"' + file.replace("\\", "\\\\").replace('"', '\\"') + '"'
            r = q.hmp(f"wavcapture {quoted} snd 44100 16 2")
            problems = [l for l in (r or "").splitlines() if l.strip() and "deprecated" not in l]
            if problems:
                raise LabError("\n".join(problems))
            print(file)
        else:
            r = q.hmp("info capture")
            for line in (r or "").splitlines():
                if line.startswith("["):
                    q.hmp(f"stopcapture {line[1:line.index(']')]}")
            print("Recording stopped.")
    finally:
        q.close()


def cmd_media(args):
    if running(args.name).get("engine") == "vbox":
        if args.floppy:
            raise LabError("floppies need a QEMU machine")
        vbox_call(vbox.set_cd, args.name, None if args.eject else os.path.abspath(args.cd))
        print("Ejected." if args.eject else f"Inserted {os.path.abspath(args.cd)}.")
        return
    q = qmp(args.name)
    try:
        dev = "fd0" if args.floppy else "cd0"
        if args.eject:
            q.cmd("eject", device=dev, force=True)
            print("Ejected.")
        else:
            file = os.path.abspath(args.floppy or args.cd)
            if args.floppy and os.path.isdir(file):     # a folder: made into a floppy image
                img = path("run", args.name + "-floppy.img")
                vbox_call(lambda _, src: vbox.make_floppy(src, img), file)
                file = img
            q.cmd("blockdev-change-medium", device=dev, filename=file, format="raw", **{"read-only-mode": "read-only"})
            print(f"Inserted {file}.")
    finally:
        q.close()


def disk_writes(name):
    """How many writes and flushes the guest's hard disk has had (None: unknown)."""
    try:
        q = qmp(name)
        try:
            for d in q.cmd("query-blockstats"):
                if d.get("device") == "hd0":
                    return d["stats"]["wr_operations"], d["stats"]["flush_operations"]
        finally:
            q.close()
    except (OSError, LabError):
        pass
    return None


def cmd_stop(args):
    st = running(args.name)
    if not args.force:
        if ping(args.name, 3):
            a = agent(args.name)
            try:
                a.send("SHUTDOWN")
                a.line()
            except (OSError, LabError):
                pass
            finally:
                a.close()
        elif st.get("engine") == "vbox":
            vbox.power(path, args.name, "acpipowerbutton")
        else:
            q = qmp(args.name)
            try:
                q.cmd("system_powerdown")
            finally:
                q.close()
        deadline = time.time() + args.timeout
        stays_on = st.get("engine") != "vbox" and PROFILES[load_machine(args.name)["profile"]].get("stays_on")
        writes, quiet = None, time.time()
        while time.time() < deadline and pid_alive(st["pid"]):
            time.sleep(2)
            if stays_on:                    # "It is now safe to turn off your computer."
                now = disk_writes(args.name)
                if now is None or now != writes:
                    writes, quiet = now, time.time()
                elif time.time() - quiet > 15 and not ping(args.name, 2):
                    break
    if pid_alive(st["pid"]) and st.get("engine") == "vbox":
        vbox.power(path, args.name, "poweroff")
        for _ in range(30):
            if not pid_alive(st["pid"]):
                break
            time.sleep(0.5)
    elif pid_alive(st["pid"]):
        try:
            q = qmp(args.name)
            q.cmd("quit")
            q.close()
        except (OSError, LabError):
            pass
        # QEMU writes what it still holds of the disk before it ends: killing
        # it too early loses the guest's last changes.
        deadline = time.time() + 60
        while time.time() < deadline and pid_alive(st["pid"]):
            time.sleep(0.2)
    if pid_alive(st["pid"]):
        print(f"LabCtl: {args.name} didn't quit and was killed; its last disk changes may be lost", file=sys.stderr)
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(st["pid"]), "/F"], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.kill(st["pid"], 9)
    stop_bridge(st)
    try:
        os.remove(path("run", args.name + ".json"))
    except FileNotFoundError:
        pass
    if st.get("engine") == "vbox":
        vbox_call(vbox.after_stop, load_machine(args.name), st.get("keep"))
    print(f"Stopped {args.name}.")


def cmd_status(args):
    m = load_machine(args.name)
    st = run_state(args.name)
    print(json.dumps(m, indent=2))
    if st:
        print(f"running ({st.get('engine', 'qemu')}), process {st['pid']}, control port {st.get('qmp', '-')}, serial port {st['serial']}, "
              f"{'changes kept' if st.get('keep') else 'throwaway'}")
        r = ping(args.name, 2)
        print(f"agent: {r or 'not answering'}")
    else:
        print("stopped")


# ---- main ---------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(prog="labctl", description=BANNER, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", metavar="COMMAND")

    def add(name, fn, help_text):
        p = sub.add_parser(name, help=help_text, description=help_text)
        p.set_defaults(fn=fn)
        return p

    add("init", cmd_init, "create the lab folders and put labagent.exe in the share")
    add("profiles", cmd_profiles, "list the machine profiles")
    p = add("new", cmd_new, "create a machine and its disk")
    p.add_argument("name"); p.add_argument("profile")
    p.add_argument("--disk-size"); p.add_argument("--memory", type=int)
    p.add_argument("--encoding", default="cp437", help="the guest's code page for text (cp437, cp932, ...)")
    p.add_argument("--engine", choices=["qemu", "vbox"], default="qemu", help="emulator (vbox: VirtualBox, faster)")
    p = add("prepare", cmd_prepare, "write a machine's unattended-setup files (setup floppy)")
    p.add_argument("name"); p.add_argument("--key", help="product key"); p.add_argument("--computer-name")
    p.add_argument("--clean", action="store_true", help="remove the setup files")
    add("list", cmd_list, "list the machines")
    p = add("backup", cmd_backup, "save a compressed copy of a stopped machine's disk (replaces the last one)"); p.add_argument("name")
    p = add("restore", cmd_restore, "put a machine's disk back from its backup"); p.add_argument("name")
    p.add_argument("--from", dest="source", help="another machine's backup")
    p = add("clone", cmd_clone, "create a machine from a backup (stores only the differences)")
    p.add_argument("source", help="the backup (machine name)"); p.add_argument("name")
    p.add_argument("--engine", choices=["qemu", "vbox"], default="qemu",
                   help="vbox: a VirtualBox machine (a full copy of the backup)")
    p = add("flatten", cmd_flatten, "make a cloned machine independent of its backup"); p.add_argument("name")
    p = add("delete", cmd_delete, "delete a stopped machine and its disk (its backup stays)"); p.add_argument("name")
    p = add("status", cmd_status, "show a machine's settings and state"); p.add_argument("name")
    p = add("start", cmd_start, "start a machine (throwaway unless --keep)")
    p.add_argument("name")
    p.add_argument("--keep", action="store_true", help="write changes to the disk (setup and installs)")
    p.add_argument("--cd", help="CD image, used in place, read-only")
    p.add_argument("--floppy", help="floppy image (used in place, read-only), or a folder to show as a floppy")
    p.add_argument("--no-share", action="store_true", help="don't attach the share (while installing a system)")
    p.add_argument("--floppy-write", action="store_true", help="let the guest write to the floppy image")
    p.add_argument("--boot", choices=["disk", "cd", "floppy"])
    p.add_argument("--install", action="store_true", help="with --keep and --cd: boot from the CD")
    p.add_argument("--show", action="store_true", help="open a window (and play sound on the host)")
    p.add_argument("--record", metavar="WAV", help="record all of the session's sound to this file")
    p.add_argument("--ready", action="store_true", help="VirtualBox: resume the saved ready state (seconds, no boot)")
    p = add("savestate", cmd_savestate, "VirtualBox: boot a machine and save it running, for start --ready")
    p.add_argument("name"); p.add_argument("--timeout", type=int, default=120, help="seconds per boot")
    p.add_argument("--tries", type=int, default=3, help="boots to try (XP sometimes freezes early in boot)")
    p.add_argument("--settle", type=int, default=20, help="seconds to wait after the agent answers")
    p.add_argument("--no-share", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--boot", help=argparse.SUPPRESS)
    p = add("wait", cmd_wait, "wait until the guest agent answers"); p.add_argument("name")
    p.add_argument("--timeout", type=int, default=600)
    p = add("ping", cmd_ping, "check the guest agent"); p.add_argument("name"); p.add_argument("--timeout", type=int, default=5)
    for nm, fn, h in (("run", cmd_run, "run a command through the guest's shell and show its output"),
                      ("exec", cmd_exec, "run a program directly (no shell) and show its output")):
        p = add(nm, fn, h); p.add_argument("name"); p.add_argument("command")
        p.add_argument("--timeout", type=float, help="seconds before it is stopped")
    p = add("script", cmd_script, "copy a batch file into the guest and run it")
    p.add_argument("name"); p.add_argument("file"); p.add_argument("--timeout", type=float)
    p = add("launch", cmd_launch, "start a program in the guest without waiting"); p.add_argument("name"); p.add_argument("command")
    p = add("put", cmd_put, "copy a file into the guest"); p.add_argument("name"); p.add_argument("local"); p.add_argument("remote")
    p = add("putdir", cmd_putdir, "copy a folder tree into the guest"); p.add_argument("name"); p.add_argument("local"); p.add_argument("remote")
    p.add_argument("--exclude", action="append", metavar="PATTERN", help="skip files and folders whose name matches (repeatable)")
    p = add("get", cmd_get, "copy a file out of the guest"); p.add_argument("name"); p.add_argument("remote"); p.add_argument("local", nargs="?")
    p = add("view", cmd_view, "watch machines' screens in a window with tabs (view only until you allow input)")
    p.add_argument("names", nargs="+", metavar="name"); p.add_argument("--interval", type=float, default=1, help="seconds between screenshots without VNC")
    p.add_argument("--zoom", type=float, choices=[0.5, 1.0], default=1.0, help="start at 0.5x or 1x")
    p.add_argument("--new-window", action="store_true", help="open another window instead of adding tabs to the open one")
    p.add_argument("--vnc", action="store_true", help="open an installed VNC viewer instead (it can send input)")
    p.add_argument("--rdp", action="store_true", help="VirtualBox: open Remote Desktop Connection instead (it can send input)")
    p = add("screen", cmd_screen, "save a screenshot (PNG)"); p.add_argument("name"); p.add_argument("file", nargs="?")
    p = add("click", cmd_click, "click the mouse at a screen position (as in a screenshot)")
    p.add_argument("name"); p.add_argument("x", type=int); p.add_argument("y", type=int)
    p.add_argument("how", nargs="?", default="left", choices=["left", "right", "double", "move"])
    p = add("key", cmd_key, "press keys, e.g. ctrl-alt-delete ret alt-f4"); p.add_argument("name"); p.add_argument("keys", nargs="+")
    p.add_argument("--delay", type=float, default=0.3)
    p = add("type", cmd_type, "type text (\\n for Enter)"); p.add_argument("name"); p.add_argument("text")
    p.add_argument("--delay", type=float, default=0.05)
    p = add("record", cmd_record, "record the guest's sound to a WAV file"); p.add_argument("name")
    p.add_argument("action", choices=["start", "stop"]); p.add_argument("file", nargs="?")
    p = add("media", cmd_media, "change or eject a CD or floppy image"); p.add_argument("name")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--cd"); g.add_argument("--floppy"); g.add_argument("--eject", action="store_true")
    p = add("stop", cmd_stop, "shut a machine down (throwaway changes are discarded)"); p.add_argument("name")
    p.add_argument("--force", action="store_true", help="turn it off at once"); p.add_argument("--timeout", type=int, default=120)

    args = ap.parse_args(argv)
    if not args.command:
        ap.print_help()
        return 0
    try:
        r = args.fn(args)
        return r if isinstance(r, int) else 0
    except LabError as e:
        print(f"LabCtl: {e}", file=sys.stderr)
        return 1
    except ConnectionRefusedError:
        print("LabCtl: cannot connect to the machine (is it still starting?)", file=sys.stderr)
        return 1
    except socket.timeout:
        print("LabCtl: no answer from the machine (timed out)", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
