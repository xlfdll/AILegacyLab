# AI Legacy Lab

Tools that let Claude build and test software on legacy systems (old Windows
and DOS) in virtual machines, under its own control. Each machine runs in
QEMU (software emulation: slow, but records sound and emulates old sound
cards) or VirtualBox (VT-x: many times faster, with saved running states).

- **LabCtl** (`labctl`, on the host): creates, starts and stops machines, runs commands in
  them, copies files, takes screenshots, presses keys and records sound.
- **LabAgent** (`labagent.exe`, in the guest): runs inside each machine and
  does what LabCtl asks, over the guest's COM1. The guest needs no network.

The code lives here; the machines and everything they use live in the lab's
data folder, which `AILAB_HOME` names (here `D:\Lab` as an example):

```
D:\Lab\
  machines\   one NAME.json per machine (its settings)
  disks\      one NAME.qcow2 (QEMU) or NAME.vdi (VirtualBox) per machine
  vbox\       VirtualBox's settings for the lab (VBOX_USER_HOME), and its
              machines' settings, logs and snapshots in vbox\machines\NAME
  backups\    compressed disk copies (labctl backup)
  share\      shown to every guest as a disk (labagent.exe is copied here)
  out\        screenshots and recordings
  run\        state and logs of running machines
```

Install media are used where they are, read-only: `labctl` never copies them.

**Roles:** VirtualBox machines are for development (compilers and SDKs are
installed in them, and builds run there: they're fast and resume in seconds).
QEMU machines are for testing (plain period hardware, emulated sound cards
and sound recording). Nothing is installed on the host.

VirtualBox runs with its own settings folder inside the data folder, so the
lab's machines never appear in, or change, your own VirtualBox setup.

## Requirements

- QEMU (tested with 11.2): set `AILAB_QEMU` to its folder, or put it on the
  `PATH`. QEMU runs with
  TCG only: no Hyper-V/WHPX.
- VirtualBox (tested with 7.2.24), for VirtualBox machines; `AILAB_VBOX` sets
  its folder. It uses VT-x directly (no Hyper-V).
- Python 3.8 or later (standard library only). `labctl.cmd` uses the virtual
  environment in the data folder's `venv` folder if there is one (made with
  `uv venv %AILAB_HOME%\venv`), otherwise the `python` on the `PATH`.
  Background scripts (LabViewer, SerialBridge) run with `pythonw`, without a
  console window.
- To build LabAgent: Visual C++ (x86); for its DOS version, 16-bit Visual C++
  1.52.
- `AILAB_HOME`: the data folder. Required; `labctl init` creates its
  subfolders.
- `AILAB_NAME_PREFIX` and `AILAB_WORKGROUP` (optional): new guests are named
  with this prefix and the machine's name, in this workgroup (defaults:
  `LAB-` and `WORKGROUP`).

Put these settings in a file named `.env` in the project folder (copy
`.env.example`; git ignores `.env`). Environment variables with the same names
win over the file.

## LabCtl

```
labctl init                         create the data folders, copy the guest tools to the share
labctl profiles                     list the machine profiles
labctl new NAME PROFILE [--engine vbox] [--disk-size SIZE] [--memory MB] [--encoding CODEPAGE]
                                    create a machine and its disk
labctl prepare NAME [--key KEY]     write unattended-setup files (setup\NAME, for the setup floppy;
                                    the key only if the system's files need one)
labctl prepare NAME --clean         remove them (they contain the key)
labctl backup NAME                  compressed copy of a stopped machine's disk (backups\NAME.qcow2)
labctl restore NAME [--from OTHER]  put the disk back from a backup
labctl clone BACKUP NAME [--engine vbox]  new machine from a backup (QEMU: stores only the differences)
labctl flatten NAME | delete NAME   make a clone standalone | delete a machine (not its backup)
labctl script NAME FILE.bat [--timeout S]   copy a batch file into the guest and run it
labctl list | status NAME
labctl start NAME [--keep] [--cd ISO] [--floppy IMG] [--floppy-write] [--no-share]
                  [--boot disk|cd|floppy] [--install] [--show] [--record WAV] [--ready]
labctl savestate NAME [--timeout S] [--tries N] [--settle S]
                                    VirtualBox: boot and save it running, for start --ready
labctl wait NAME [--timeout S]      wait until LabAgent answers
labctl ping NAME [--timeout S]      ask LabAgent once
labctl run NAME "COMMAND" [--timeout S]   run through the guest's shell, show output, return its exit code
                                    (no --timeout: no limit; commands up to 990 bytes, longer: script)
labctl exec NAME "PROGRAM ARGS" [--timeout S]   the same without the shell (up to 4000 bytes)
labctl launch NAME "PROGRAM"        start a program, don't wait (GUI programs)
labctl put NAME LOCAL REMOTE | get NAME REMOTE [LOCAL]
labctl putdir NAME LOCALDIR REMOTEDIR [--exclude PATTERN ...]   copy a folder tree in
labctl view NAME [NAME ...] [--new-window]   watch the screens in a window with tabs (view only until you allow input)
labctl view NAME --vnc | --rdp
                                    open an interactive viewer (--vnc: QEMU, --rdp: VirtualBox)
labctl screen NAME [FILE.png]
labctl click NAME X Y [left|right|double|move]   click at a screenshot position (labclick in the guest)
labctl key NAME ctrl-alt-delete ret ...
labctl type NAME "text\n"
labctl record NAME start [FILE.wav] | stop
labctl media NAME --cd ISO | --floppy IMG | --eject
labctl stop NAME [--force] [--timeout S]
```

Machines start **throwaway**: changes go to a temporary overlay and are
discarded when the machine stops, so every test begins from the same state.
`--keep` writes to the disk, for installing systems and setting them up.

On VirtualBox, throwaway sessions use a snapshot (`lab-clean`) that `stop`
restores. `labctl savestate NAME` boots the machine, waits for LabAgent and
saves the running machine as `lab-ready`; `start NAME --ready` resumes it in
seconds and sets the guest's clock. Machines made before COM1 moved to a pipe
are switched over when they start; their ready state needs `labctl savestate`
again. A `--keep` session drops both snapshots,
since the disk they describe changes. VirtualBox machines don't record sound
(use a QEMU machine for that); a folder given to `--floppy` is made into a
floppy image for the session.

### Ports

Everything the lab opens listens on 127.0.0.1 only: QEMU's control and serial
ports and VNC, VirtualBox's RDP server. VirtualBox serves the guest's COM1 on
a named pipe, and `serialbridge` (started with the machine) relays it to a
127.0.0.1 port, because VirtualBox's own TCP mode listens on every network
interface; see [docs/vm-issues.md](docs/vm-issues.md). The agent has no
password, so nothing else should reach it.

### Watching the screen

`labctl view NAME` opens **LabViewer** (also on a stopped machine: it picks
the machine up whenever it starts, and turns its status bar red and grays the
picture out when it stops), a small window that shows the machine's screen and
follows its size. At first it sends no input, so it can stay open while
setups and tests run.

Each machine has a tab, with a dot that is green while the machine runs, red
when it has stopped and yellow while LabViewer connects. `labctl view` adds its
machines to the LabViewer that is already open (`--new-window` opens another),
and the + button lists the rest. Ctrl+Tab and Ctrl+Shift+Tab switch tabs;
Ctrl+W, a tab's x or a middle click closes one. Only the tab in front is
refreshed. Later `labctl view` commands reach the open window through a
127.0.0.1 port, noted in `run\labviewer.port`.

The speaker button (or Ctrl+M) plays the sound of the machine in front; it is
off at first, and green while on. QEMU sends the sound over VNC; VirtualBox
plays it on the host, and the button switches its output (`audioout`).

The keyboard button (or Ctrl+I) allows input to the machine in front; it is
off at first, for each machine, and yellow while on. Both buttons are dimmed
when they can't do anything: the machine is stopped, or has no sound here.

- QEMU machines: click the picture to capture the keyboard and mouse. Every
  key goes to the guest, Alt+Tab and the Windows key too. Right Ctrl lets go
  (as does another window coming to the front); Right Ctrl+Del sends
  Ctrl+Alt+Del.
- VirtualBox machines: the picture takes input like a Remote Desktop window;
  Ctrl+Alt+End sends Ctrl+Alt+Del. The mouse isn't captured.

VirtualBox machines are shown live over VirtualBox's
RDP server (127.0.0.1, port 3400 plus the machine's slot, no password):
LabViewer hosts Windows' own Remote Desktop control (mstscax.dll, through
ATL) with its window disabled, so no keys or clicks reach the guest. It asks
for the guest's current screen size, because with Guest Additions the
guest's screen follows the client's. Without RDP it falls back to a
VirtualBox screenshot every second. `labctl view NAME --rdp` opens Remote
Desktop Connection instead, which can send keys and clicks. Every QEMU machine has a VNC server on 127.0.0.1 (port 5900
plus the machine's slot number); LabViewer watches it live. Machines started
before VNC was added get a screenshot every second instead. `labctl view
NAME --vnc` opens an installed VNC viewer (RealVNC, TigerVNC or TightVNC)
instead; that one can also send keys and clicks.

The share is attached the same way: the guest can write to it, but the host
folder never changes. To get files out, use `labctl get`.

### Profiles

A profile is the hardware a machine is created with (`labctl new NAME
PROFILE`); the machine is the VM itself, with its own name and disk. Several
machines can share a profile: `xp` (QEMU) and `xpvb` (VirtualBox) are both made
from the `xp` profile.

| Profile | Systems | CPU | Memory | Disk | Video | Sound |
|---|---|---|---|---|---|---|
| `dos` | MS-DOS, Windows 3.x | 486 | 32 MB | 512 MB | VGA | SB16, AdLib |
| `win9x` | Windows 95, 98, Me | Pentium | 128 MB | 2 GB | Cirrus | SB16, AdLib |
| `nt3` | Windows NT 3.1, 3.5, 3.51 | 486 | 64 MB | 1 GB | Cirrus (ISA) | SB16 (IRQ 7) |
| `nt4` | Windows NT 4.0 | Pentium | 128 MB | 2 GB | Cirrus | SB16 (IRQ 7) |
| `w2k` | Windows 2000 | 2 × Pentium III | 256 MB | 8 GB | Cirrus | SB16 |
| `xp` | Windows XP, Server 2003 | Pentium III | 512 MB | 10 GB | Cirrus | AC97 |
| `xp64` | Windows XP x64, Server 2003 x64 | Opteron (64-bit) | 512 MB | 10 GB | VGA | AC97 |
| `win7` | Windows Vista, 7 (32-bit) | Core Duo | 1 GB | 20 GB | VGA | AC97 |

Every QEMU machine also has: an IDE disk, the share as a second IDE disk (left
out while installing a system), a CD
drive, COM1 (LabAgent) and no network. The sound cards are ones the systems
have drivers for out of the box.

Problems of particular systems in QEMU or VirtualBox, and how the profiles and
setup files work around them, are in [docs/vm-issues.md](docs/vm-issues.md).

## LabAgent

The Windows version is built without the C runtime, with ANSI Win32 functions
only, so one file runs on Windows NT 3.1 and later and on Windows 95 and later.

```
labagent [COMn]            serve on the port (default COM1)
labagent /install [COMn]   copy to the Windows directory, start with every logon
labagent /uninstall
```

`/install` uses the `Run` key, or `win.ini`'s `run=` line on Windows NT 3.x.
The guest has to log on automatically for the agent to start by itself; on
Windows NT, `labset autologon Administrator` sets that up (blank password).

The DOS version (`agent/dos`) is an ordinary program that AUTOEXEC.BAT starts
last; Esc ends it. It runs one command at a time, of 115 characters at most,
and can't stop one that takes too long. Programs return their exit code;
commands that need COMMAND.COM (built-in ones, batch files, `|`, `<`, `>`)
always return 0. `labctl launch NAME win` starts Windows 3.x, and the agent
answers again when Windows ends.

The protocol is described at the top of `agent/win32/labagent.c`.

## Building and testing

```
agent\win32\build.cmd                  (x86 Visual C++ prompt) -> build\labagent.exe
python -I tests\agent_pipe_test.py <full path of build\labagent.exe>
agent\dos\build.bat                    (in a guest with Visual C++ 1.52) -> labagent.exe, kept in build\dos
```

The test runs the agent on the host, serving a named pipe instead of a COM
port, and checks every command.

## Status

- LabAgent: all commands pass the test on Windows 11, and it runs on Windows
  NT 3.51, 4.0, 98, 2000, XP and XP x64; its DOS version on MS-DOS 6.22. Shell commands can be up to 2000 characters
  (`cmd.exe` on Windows NT 4.0 and 2000 takes 2047); use `labctl script` for
  longer ones.
- `put` and `putdir` send files over 1 MB in 1 MB pieces and join them in the
  guest with `copy /b`: one 8 MB file sent whole once broke the connection
  for good (the agent stopped answering; `stop --force` was the way out).
- LabAgent shows a tray icon (Windows 95 and NT 4.0 and later): green when
  idle, amber while a command runs, with the command in its tooltip.
- LabAgent's latest build (waits for a late serial port, gives commands an
  empty input) is in every Windows machine, deployed 2026-12-28. To update a running guest's agent: `put` the new exe next to the old one as
  `labagent.new`, `launch` a batch that retries `copy /y labagent.new
  labagent.exe` until it succeeds and then starts it, and send the agent
  `QUIT` (the copy succeeds once the old agent has exited; Windows 2000 has
  no `taskkill`).
- Known limits: a command that times out is ended with everything it started
  only on Windows 2000 and later (job objects); on older systems only the
  program itself (`cmd.exe`) ends. Commands and guest paths use one code page
  per machine (`new --encoding`, the OEM code page by default), while Windows
  reads commands and paths in the ANSI code page: keep them to ASCII.
- Guest shell commands: `%errorlevel%` in a one-line `run` is read before the
  line runs, so `& echo %errorlevel%` always shows the old value. Use
  `& if errorlevel 1 (echo FAILED) else (echo ok)`. A program that pops up an
  error box (for example running an x64 exe on 32-bit XP) blocks `run` until
  the box is closed: take a screenshot, then `key NAME ret`.
- LabCtl: start, stop, screenshots, keys, typing and recording work (sound
  recording checked on `xp` and `w2k`).
- `stop` on systems that can't switch the PC off (`stays_on` in the profile:
  Windows NT 3.x, 4.0 and 2000 on QEMU) quits QEMU once the agent is gone and
  the disk has been quiet for 15 seconds.
- LabViewer: live VNC mode, RDP and screenshot mode checked; its sound button
  checked on `xpvb` (silent when off, playing when on).
- MS-DOS 6.22 with Windows 3.11 (QEMU, `dos`, for testing): installed by hand
  (see [docs/vm-issues.md](docs/vm-issues.md)). CD-ROM (E:), mouse and SB16
  (A220 I5 D1 H5) set up, 613 KB free for programs; type `win` for Windows.
  Windows' startup sound recorded, agent checked, backed up. The agent leaves
  520 KB for programs; Esc gives the DOS prompt with all of it. While Windows
  runs, use `key`, `type` and `screen`. Exit Windows before `stop`. `stop`
  writes the disk cache and switches the PC off (APM).
- Windows 98 Second Edition (QEMU, `win98`, for testing): installed mostly
  unattended (see [docs/vm-issues.md](docs/vm-issues.md)), agent checked,
  logs on by itself, 800x600 in 16-bit color, SB16 sound recorded, backed up.
- Windows NT 3.51 Workstation (QEMU, `nt351`, for testing): installed by hand
  (see [docs/vm-issues.md](docs/vm-issues.md)), no service pack, agent checked,
  automatic logon, 800x600 in 16-bit color, SB16 sound (test tone recorded
  clean), backed up. Its display mode changes only in Control Panel.
- Windows NT 4.0 Workstation SP6a (QEMU, `nt4`, for testing): installed by
  hand (about 10 minutes of setup; see [docs/vm-issues.md](docs/vm-issues.md)),
  SP6a with high encryption and the Security Rollup Package (Q299444), agent
  checked, automatic logon, 800x600 in 16-bit color, SB16 sound (test tone
  recorded clean), backed up.
- Windows NT 4.0 Workstation SP6a (VirtualBox, `nt4vb`, for development): a
  clone of `nt4`, with 1024x768 (the display driver from the Guest
  Additions), no sound, Internet Explorer 4.01 SP1 (Visual C++ 6.0 requires
  it), ready state saved, backed up.
- `nt4vb` toolchain: Visual C++ 6.0 Professional with Visual Studio 6.0 SP6
  (compiler 12.00.8804, x86), in `C:\Program Files\Microsoft Visual Studio`.
  Set up a prompt with `call "C:\Program Files\Microsoft Visual
  Studio\VC98\Bin\VCVARS32.BAT"`. Checked with an STL console program and an
  MFC program. No MSDN Library, no Processor Pack (SP6 removes it; it
  officially needs SP5).
- `nt4vb` toolchain, 16-bit: Visual C++ 1.52c (compiler 8.00c) in `C:\VC152`,
  copied from the disc's installed tree (`BIN`, `INCLUDE`, `LIB`, `MFC`,
  `SOURCE`, `REDIST`), so nothing in Windows changed. Set up a prompt with
  `call C:\VC152\vc152env.bat`. Compile with `cl /c` and run `link`
  separately: `cl` can't start it in NT's DOS emulation. A DOS program and a
  Windows 3.1 program built with it ran on `dos`; Visual C++ 6.0 still builds.
- Windows XP (QEMU, `xp`): installed unattended, agent checked, sound working, backed up.
- Windows XP Professional x64 SP2 (QEMU, `xp64`, for testing 64-bit
  programs): installed unattended (about 20 minutes), agent checked, 1024x768,
  AC97 sound, backed up. `labctl run` commands are 32-bit there: see
  [docs/vm-issues.md](docs/vm-issues.md).
- Windows 2000 Professional SP4 (QEMU, `w2k`, for testing): installed
  unattended with 2 CPUs (see [docs/vm-issues.md](docs/vm-issues.md)), agent
  checked, backed up. Automatic logon fixed to survive reboots (2026-12-27).
  Display 1024x768, 16-bit color, and full volume (both set with `labset`). Sound: QEMU's SB16 with Windows 2000's
  own "Sound Blaster 16 or AWE32 or compatible (WDM)" driver, added by hand
  (see [docs/vm-issues.md](docs/vm-issues.md)); playback checked by recording
  (`start --record`).
- Windows XP (VirtualBox, `xpvb`, for development): installed unattended
  (about 6 minutes), Guest Additions 7.2.24 installed (1024x768, 32-bit
  color; XP's own display check accepted with LabClick), balloon tips off,
  ready state saved, backed up. Its early boot freezes are gone with the
  16450 serial chip: see [docs/vm-issues.md](docs/vm-issues.md).
- `xpvb` toolchain: Visual C++ 2008 SP1 compilers (15.00.30729.01; x86, and
  x64 cross) in `C:\VC9`, with the Windows SDK 7.0 (headers, libraries,
  `rc`, `mt`) in `C:\Program Files\Microsoft SDKs\Windows\v7.0`. Set up a
  prompt with `call C:\VC9\vc9env.bat` (x86) or `call C:\VC9\vc9env.bat
  x64`. x86 programs it builds run on Windows 2000 and later. Installed from
  the SDK 7.0 DVD (`GRMSDK_EN_DVD.iso`) without its setup program, which
  needs .NET: the SDK's MSIs (`WinSDK`, `WinSDKBuild`, `WinSDKWin32Tools`)
  with `msiexec /i ... /qn`, the compilers (`vc_stdx86`, `vc_stdamd64`)
  unpacked with `msiexec /a ... TARGETDIR=C:\VC9` (their normal install fails
  without .NET 2.0 and rolls back). The tools need the VC 2008 runtime, which
  is not installed in the system: each tool folder (`VC\bin`,
  `VC\bin\x86_amd64`, `Common7\IDE`) has a private `Microsoft.VC90.CRT`
  folder with the DLLs and a plain manifest (XP rejects the system-store
  manifest's `asmv2:hash` elements in a private assembly). No IDE, no
  `vcbuild`, no .NET; the unpacked package's unused extras (64-bit-hosted
  and IA-64 tools, runtime copies, MSI copies) were deleted. Don't `find` in big MSI logs in a guest:
  XP's `find` crashes on them and its error box blocks the agent.

## Files

| File | |
|---|---|
| `labctl.cmd`, `labctl/labctl.py` | The host tool. |
| `labctl/vbox.py` | The VirtualBox engine (VBoxManage, snapshots, keys, floppy images). |
| `labctl/serialbridge.py` | Relays a VirtualBox machine's COM1 (a named pipe) to LabCtl on 127.0.0.1, for the whole run. |
| `labctl/labviewer.py` | The screen viewer (tkinter). |
| `labctl/hostsound.py` | Plays a QEMU machine's sound on the host for LabViewer (waveOut, ctypes). |
| `labctl/hostinput.py` | LabViewer's keyboard and mouse capture for QEMU machines (low-level hooks, ctypes). |
| `labctl/rdpview.py` | LabViewer's RDP picture: Windows' Remote Desktop control, hosted with ATL and driven through IDispatch (ctypes). |
| `agent/win32/labclick.c` | Guest tool: moves the mouse and clicks (`labctl click`), for dialogs the keyboard can't reach. XP setup puts it in the Windows folder. |
| `agent/win32/labdrv.c` | Guest tool: installs a driver (.inf) for a device without the wizard (Windows 2000 and later). |
| `agent/win32/labset.c` | Guest tool: sets the display mode (`labset display 1024 768 16`), the sound volume (`labset volume 100`), the computer name (`labset name NAME`, which keeps automatic logon working), the workgroup (`labset workgroup NAME`) and automatic logon (`labset autologon USER`) without dialogs; `labset info` shows the name and workgroup. Run it with `labctl run`. |
| `setup/xp/` | Unattended setup of Windows XP, 32-bit and x64: answer file and first-logon script. |
| `setup/dos/` | CONFIG.SYS and AUTOEXEC.BAT for MS-DOS 6.22. |
| `setup/win9x/` | Unattended setup of Windows 98: `msbatch.inf`, first-start script and registry settings. |
| `setup/nt3/` | Windows NT 3.51: first-logon script (setup itself is done by hand). |
| `setup/nt4/` | Windows NT 4.0: first-logon script and registry settings (setup itself is done by hand). |
| `setup/w2k/` | Unattended setup of Windows 2000: answer file, first-logon script, its registry settings, and `labautologon.reg` (imported at every logon). |
| `docs/vm-issues.md` | Problems of particular systems in QEMU and VirtualBox, and their workarounds. |
| `agent/win32/labagent.c`, `build.cmd` | The guest agent for Windows. |
| `agent/dos/labagent.c`, `build.bat` | The guest agent for DOS. |
| `tools/setpever.c` | Marks built files as needing Windows NT 3.10 (as in ECWToolkit). |
| `tests/agent_pipe_test.py` | Tests the agent on the host. |
