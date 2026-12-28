"""VirtualBox engine for labctl.

The lab runs VirtualBox with its own settings folder (VBOX_USER_HOME =
HOME\\vbox), so the lab's machines never show up in, or change, the user's
own VirtualBox setup; everything stays under HOME:

    vbox\\                VirtualBox's settings for the lab (VirtualBox.xml)
    vbox\\machines\\NAME\\  the machine's settings, logs and snapshots
    disks\\NAME.vdi       its disk

Throwaway sessions use a snapshot, "lab-clean", taken while the machine is
off: stopping restores it. "lab-ready" is a snapshot of the running machine
(booted, agent answering), so a session can resume in seconds instead of
booting. Both are dropped when a session keeps its changes, since the disk
they describe has changed.
"""

import os
import subprocess
import time

VBOX_DIR = os.environ.get("AILAB_VBOX", r"C:\Program Files\Oracle\VirtualBox")
CLEAN = "lab-clean"
READY = "lab-ready"


class VBoxError(Exception):
    pass


def make_floppy(src_dir, out):
    """Writes a 1.44 MB FAT12 floppy image holding the files of src_dir
    (8.3 names, no subfolders): VirtualBox can't show a folder as a floppy."""
    import struct
    files = []
    for f in sorted(os.listdir(src_dir)):
        full = os.path.join(src_dir, f)
        if os.path.isfile(full):
            base, _, ext = f.upper().rpartition(".") if "." in f else (f.upper(), "", "")
            if not base or len(base) > 8 or len(ext) > 3:
                raise VBoxError(f"{f}: floppy file names must be 8.3")
            with open(full, "rb") as h:
                files.append((base.ljust(8).encode("ascii") + ext.ljust(3).encode("ascii"), h.read()))
    img = bytearray(1474560)
    boot = struct.pack("<3s8sHBHBHHBHHHLL", b"\xEB\x3C\x90", b"MSWIN4.1", 512, 1, 1, 2, 224, 2880, 0xF0, 9, 18, 2, 0, 0)
    img[0:len(boot)] = boot
    img[36:62] = struct.pack("<BBBL11s8s", 0, 0, 0x29, 0x4C414221, b"LABSETUP   ", b"FAT12   ")
    img[510:512] = b"\x55\xAA"
    fat = [0xFF0, 0xFFF] + [0] * 3070
    root = 512 * 19                     # after the boot sector and two 9-sector FATs
    data = 512 * 33                     # after 14 root directory sectors
    cluster = 2
    for i, (name, content) in enumerate(files):
        n = max(1, (len(content) + 511) // 512)
        if cluster + n > 2849:
            raise VBoxError("the files don't fit on a floppy")
        first = cluster if content else 0
        for c in range(cluster, cluster + n):
            fat[c] = c + 1 if c < cluster + n - 1 else 0xFFF
        off = data + (cluster - 2) * 512
        img[off:off + len(content)] = content
        img[root + 32 * i:root + 32 * i + 32] = struct.pack("<11sB10sHHHL", name, 0x20, b"", 0, 0x21, first, len(content))
        cluster += n
    packed = bytearray()
    for j in range(0, len(fat), 2):
        a, b = fat[j], fat[j + 1]
        packed += bytes([a & 0xFF, (a >> 8) | ((b & 0xF) << 4), b >> 4])
    for k in (0, 1):
        img[512 * (1 + 9 * k):512 * (1 + 9 * k) + len(packed)] = packed
    with open(out, "wb") as h:
        h.write(img)


def _home(lab_path):
    return lab_path("vbox")


def env(lab_path):
    e = dict(os.environ)
    e["VBOX_USER_HOME"] = _home(lab_path)
    return e


def manage(lab_path, *args, check=True):
    """Runs VBoxManage (no console window) and returns its output."""
    os.makedirs(_home(lab_path), exist_ok=True)
    r = subprocess.run([os.path.join(VBOX_DIR, "VBoxManage.exe"), *args], capture_output=True, text=True,
                       env=env(lab_path), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if check and r.returncode != 0:
        raise VBoxError((r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout).strip() else
                        f"VBoxManage {args[0]} failed")
    return r.stdout


def info(lab_path, name):
    """showvminfo --machinereadable as a dict (empty if the machine is unknown)."""
    out = manage(lab_path, "showvminfo", name, "--machinereadable", check=False)
    d = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k.strip('"')] = v.strip('"')
    return d


def snapshots(lab_path, name):
    out = manage(lab_path, "snapshot", name, "list", "--machinereadable", check=False)
    return {line.split("=", 1)[1].strip('"') for line in out.splitlines() if line.startswith("SnapshotName")}


def pipe_name(name):
    """The named pipe the guest's COM1 (labagent) is served on. Not VirtualBox's
    TCP server mode: that listens on every network interface."""
    return r"\\.\pipe\ailab-" + name


def create(lab_path, m, disk_size_mb=None, from_image=None):
    """Registers a VirtualBox machine for lab machine m. Its disk is
    m["disk"] (a .vdi): created empty, or converted from another image."""
    name = m["name"]
    vm_dir = lab_path("vbox", "machines")
    manage(lab_path, "createvm", "--name", name, "--basefolder", vm_dir, "--ostype", m.get("ostype", "WindowsXP"),
           "--register")
    manage(lab_path, "modifyvm", name, "--memory", str(m["memory"]), "--cpus", "1", "--chipset", "piix3",
           "--ioapic", "on", "--acpi", "on", "--pae", "off", "--paravirt-provider", "none", "--rtc-use-utc", "off",
           "--graphicscontroller", "vboxvga", "--vram", "16", "--mouse", "ps2", "--keyboard", "ps2",
           "--firmware", "bios", "--boot1", "disk", "--boot2", "dvd", "--boot3", "none", "--boot4", "none",
           "--nic1", "none", "--usb-ohci", "off", "--usb-ehci", "off", "--usb-xhci", "off",
           "--audio-enabled", "on", "--audio-driver", "was", "--audio-controller", m.get("vbox_audio", "ac97"),
           "--audio-out", "off", "--audio-in", "off",
           "--uart1", "0x3F8", "4", "--uart-mode1", "server", pipe_name(name), "--uart-type1", UART,
           *rdp_settings(m))
    # PIIX3 IDE, as in QEMU's pc machine: a disk moved over from QEMU boots unchanged.
    manage(lab_path, "storagectl", name, "--name", "IDE", "--add", "ide", "--controller", "PIIX3")
    manage(lab_path, "storagectl", name, "--name", "Floppy", "--add", "floppy")
    if from_image:
        subprocess.run([m["qemu_img"], "convert", "-p", "-O", "vdi", from_image, m["disk"]], check=True)
    elif not os.path.exists(m["disk"]):
        manage(lab_path, "createmedium", "disk", "--filename", m["disk"], "--size", str(disk_size_mb), "--format", "VDI")
    manage(lab_path, "storageattach", name, "--storagectl", "IDE", "--port", "0", "--device", "0",
           "--type", "hdd", "--medium", m["disk"])
    manage(lab_path, "storageattach", name, "--storagectl", "IDE", "--port", "1", "--device", "0",
           "--type", "dvddrive", "--medium", "emptydrive")


RDP_BASE = 3400


def rdp_port(m):
    return RDP_BASE + m["slot"]


def rdp_settings(m):
    """VirtualBox's RDP server for labctl view --rdp: on 127.0.0.1 only, no
    password (nothing outside this computer can reach it)."""
    return ["--vrde", "on", "--vrde-address", "127.0.0.1", "--vrde-port", str(rdp_port(m)),
            "--vrde-auth-type", "null", "--vrde-multi-con", "on"]


def unregister(lab_path, name):
    """Removes the machine from VirtualBox and deletes its settings and
    snapshots (not its base disk)."""
    if not info(lab_path, name):
        return
    for s in sorted(snapshots(lab_path, name), key=lambda s: s != READY):
        manage(lab_path, "snapshot", name, "delete", s, check=False)
    manage(lab_path, "storageattach", name, "--storagectl", "IDE", "--port", "0", "--device", "0",
           "--medium", "none", check=False)
    manage(lab_path, "unregistervm", name, "--delete", check=False)


def close_disk(lab_path, disk):
    manage(lab_path, "closemedium", "disk", disk, check=False)


def close_floppy(lab_path, img):
    """Forgets a floppy image VirtualBox registered, so it can be rewritten."""
    if os.path.exists(img):
        manage(lab_path, "closemedium", "floppy", img, check=False)


def eject_all(lab_path, name):
    """Empties the CD and floppy drives of a stopped machine."""
    manage(lab_path, "storageattach", name, "--storagectl", "IDE", "--port", "1", "--device", "0",
           "--type", "dvddrive", "--medium", "emptydrive", "--forceunmount", check=False)
    manage(lab_path, "storageattach", name, "--storagectl", "Floppy", "--port", "0", "--device", "0",
           "--type", "fdd", "--medium", "emptydrive", "--forceunmount", check=False)


def drop_snapshots(lab_path, name):
    for s in (READY, CLEAN):
        if s in snapshots(lab_path, name):
            manage(lab_path, "snapshot", name, "delete", s)


# VirtualBox's default 16550A sometimes leaves NT's serial driver stuck in its
# interrupt handler while Windows starts (docs/vm-issues.md); the 16450 doesn't.
UART = "16450"


def set_sound(lab_path, name, on):
    """Lets the running machine play on the host's sound device, or silences it."""
    manage(lab_path, "controlvm", name, "audioout", "on" if on else "off", check=False)


def start(lab_path, m, keep=False, ready=False, cd=None, show=False, log=None, floppy=None, install=False):
    """Starts the machine (VBoxHeadless, or a window with show) and returns
    the process. Throwaway unless keep; ready resumes the saved running state."""
    name = m["name"]
    snaps = snapshots(lab_path, name)
    if keep:
        drop_snapshots(lab_path, name)          # changes go to the base disk
    else:
        if CLEAN not in snaps:
            manage(lab_path, "snapshot", name, "take", CLEAN, "--description", "LabCtl: state throwaway sessions return to")
        target = READY if ready else CLEAN
        if ready and READY not in snaps:
            raise VBoxError(f"{name} has no saved ready state (labctl savestate {name})")
        manage(lab_path, "snapshot", name, "restore", target)
    if not (ready and not keep):
        # A restored running state can't have its drives or settings changed until it runs.
        manage(lab_path, "storageattach", name, "--storagectl", "IDE", "--port", "1", "--device", "0",
               "--type", "dvddrive", "--medium", cd or "emptydrive", "--forceunmount")
        manage(lab_path, "storageattach", name, "--storagectl", "Floppy", "--port", "0", "--device", "0",
               "--type", "fdd", "--medium", floppy or "emptydrive", check=False)
        manage(lab_path, "modifyvm", name, "--boot1", "dvd" if install else "disk", "--boot2", "disk" if install else "dvd")
        manage(lab_path, "modifyvm", name, "--audio-driver", "was",
               "--audio-out", "on" if show else "off", check=False)
        # Machines made before the pipe: switch COM1 over (a ready state keeps the
        # mode it was saved with, so run labctl savestate again after this).
        manage(lab_path, "modifyvm", name, "--uart-mode1", "server", pipe_name(name), "--uart-type1", UART)
    exe = os.path.join(VBOX_DIR, "VirtualBoxVM.exe" if show else "VBoxHeadless.exe")
    args = [exe, "--startvm", name] if show else [exe, "--startvm", name, "--vrde", "config"]
    flags = 0 if show else getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(args, env=env(lab_path), stdout=log, stderr=subprocess.STDOUT,
                            creationflags=flags | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0), close_fds=True)


def after_stop(lab_path, m, keep):
    """Puts the disk back after a throwaway session."""
    for _ in range(20):                         # the session lock goes a moment after the process
        if info(lab_path, m["name"]).get("SessionState", "Unlocked") == "Unlocked":
            break
        time.sleep(0.5)
    if not keep and CLEAN in snapshots(lab_path, m["name"]):
        manage(lab_path, "snapshot", m["name"], "restore", CLEAN)
    if keep:                                    # no install media left in later snapshots
        eject_all(lab_path, m["name"])


def save_ready(lab_path, name):
    """Snapshots the running machine (memory included) as the ready state."""
    if READY in snapshots(lab_path, name):
        manage(lab_path, "snapshot", name, "delete", READY)
    manage(lab_path, "snapshot", name, "take", READY, "--live",
           "--description", "LabCtl: booted, agent answering")


def power(lab_path, name, how):
    """how: acpipowerbutton or poweroff."""
    manage(lab_path, "controlvm", name, how, check=False)


def screenshot(lab_path, name, file):
    manage(lab_path, "controlvm", name, "screenshotpng", file)


def set_cd(lab_path, name, file):
    manage(lab_path, "storageattach", name, "--storagectl", "IDE", "--port", "1", "--device", "0",
           "--type", "dvddrive", "--medium", file or "emptydrive", "--forceunmount")


# ---- keys -------------------------------------------------------------------------

# PC set-1 make codes for QEMU key names (the names labctl key already uses).
_SCAN = {"esc": 0x01, "minus": 0x0C, "equal": 0x0D, "backspace": 0x0E, "tab": 0x0F,
         "bracket_left": 0x1A, "bracket_right": 0x1B, "ret": 0x1C, "ctrl": 0x1D, "semicolon": 0x27,
         "apostrophe": 0x28, "grave_accent": 0x29, "shift": 0x2A, "backslash": 0x2B, "comma": 0x33,
         "dot": 0x34, "slash": 0x35, "shift_r": 0x36, "asterisk": 0x37, "alt": 0x38, "spc": 0x39,
         "caps_lock": 0x3A, "num_lock": 0x45, "scroll_lock": 0x46,
         "home": 0xE047, "up": 0xE048, "pgup": 0xE049, "left": 0xE04B, "right": 0xE04D, "end": 0xE04F,
         "down": 0xE050, "pgdn": 0xE051, "insert": 0xE052, "delete": 0xE053, "meta_l": 0xE05B,
         "ctrl_r": 0xE01D, "alt_r": 0xE038, "kp_enter": 0xE01C}
_SCAN.update({c: code for c, code in zip("1234567890", range(0x02, 0x0C))})
_SCAN.update({c: code for c, code in zip("qwertyuiop", range(0x10, 0x1A))})
_SCAN.update({c: code for c, code in zip("asdfghjkl", range(0x1E, 0x27))})
_SCAN.update({c: code for c, code in zip("zxcvbnm", range(0x2C, 0x33))})
_SCAN.update({f"f{i}": 0x3A + i for i in range(1, 11)})
_SCAN.update({"f11": 0x57, "f12": 0x58})


def _codes(code, release):
    if code > 0xFF:
        return [0xE0, (code & 0xFF) | (0x80 if release else 0)]
    return [code | (0x80 if release else 0)]


def send_keys(lab_path, name, keys):
    """Presses a combination (QEMU key names), then releases it."""
    try:
        codes = [_SCAN[k] for k in keys]
    except KeyError as e:
        raise VBoxError(f"unknown key {e.args[0]}")
    seq = [b for c in codes for b in _codes(c, False)] + [b for c in reversed(codes) for b in _codes(c, True)]
    manage(lab_path, "controlvm", name, "keyboardputscancode", *[f"{b:02x}" for b in seq])


def type_text(lab_path, name, text):
    manage(lab_path, "controlvm", name, "keyboardputstring", text)
