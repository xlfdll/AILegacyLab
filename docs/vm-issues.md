# Systems in Virtual Machines: Known Problems

Problems that particular guest systems have in QEMU or VirtualBox, what they
look like, and how the lab works around them. Problems of the lab's own tools
(LabCtl, LabAgent) are in the README's Status section.

When a new problem turns up, add it here under its system and engine: what it
looks like, the cause if known, the fix, and what was tried without effect.

## Any system

### QEMU: ES1370 sound card

QEMU's ES1370 is reported to crash Windows 2000 and XP guests
([QEMU issue 2243](https://gitlab.com/qemu-project/qemu/-/issues/2243)). On a
Windows 2000 guest it filled QEMU's log with `Invalid audio settings:
frequency=705600`; on XP its driver installs but the card never gets an
interrupt. No profile uses it.

### QEMU: floating-point results differ from real CPUs

- What it looks like: a program that should give byte-identical output on
  every machine gives a different, but consistent, result in QEMU. Seen with
  XDMIDI's ECW synth (VC++ 2008 x87 code, double-precision mixing stored as
  float): Windows 2000 and Windows XP in QEMU agree with each other, while
  the same exe on the host and in VirtualBox (which runs on the real CPU)
  agree with the SSE2 build.
- Cause: QEMU (TCG) emulates the x87 floating-point unit in software, and its
  results for ordinary arithmetic don't always match real hardware bit for
  bit (most likely the precision control Windows sets isn't applied the same
  way). Not the guest system: two systems gave the same output.
- What to do: compare bit-exact output only from a VirtualBox machine (real
  CPU) or the host. In QEMU, check that output is plausible, not identical.
  Integer-only code (XDMIDI's FM synth) was identical everywhere.
  So was SSE2 code: the x64 build's ECW render on `xp64` matches the host's.

### VirtualBox: the serial port (LabAgent's connection)

- Its TCP server mode (`--uart-mode1 tcpserver PORT`) listens on every network
  interface (`0.0.0.0`), with no way to choose the address: anyone on the
  network could reach the agent. The lab uses its pipe mode instead
  (`--uart-mode1 server \\.\pipe\ailab-NAME`).
- Its pipe server takes a new client after the previous one closes, but not
  if a client gave up while the guest wasn't reading COM1 yet (a `wait` during
  boot): its read times out, it disconnects, and from then on every open fails
  with "pipe busy" (error 231) for the rest of the run. So `serialbridge`
  opens the pipe once when the machine starts and holds it, relaying to
  LabCtl on 127.0.0.1, and drops data the guest doesn't take within 2 s.

### VirtualBox: sound over RDP is distorted

VirtualBox's RDP server sends the guest's sound at double pitch with gaps (a
440 Hz tone arrives as bursts of 880 Hz), whatever quality the client asks
for. LabViewer therefore leaves the sound out of RDP: the machine plays on the
host (`--audio-driver was`), and LabViewer's button switches that on and off
(`controlvm NAME audioout on|off`). Measured that way: 440.00 Hz, no gaps.

### VirtualBox: a ready state can be saved damaged

Seen once on `xpvb`: after `start --ready`, programs failed at random (Visual
C++ "INTERNAL COMPILER ERROR") and Windows crashed (stop 0x0A), in both of two
sessions. The same work after a normal start was fine. The cause isn't known;
`labctl savestate xpvb` again cured it (6 of 6 builds in two sessions). If a
machine misbehaves after `--ready`, try a normal start before looking further.

### QEMU to VirtualBox

XP installed under QEMU doesn't boot in VirtualBox (it stops after its
drivers load), so VirtualBox machines get their own install. Windows NT 4.0
can be cloned: see its section.

## Windows 98

### QEMU: installing

- The CD (and its boot floppy) shows "Boot from Hard Disk / CD-ROM" and picks
  the hard disk after a few seconds. With an empty disk that is a black screen
  with a cursor: the PC runs the empty boot sector. Answer `2` in time.
- The second menu's "Start computer with CD-ROM support" gives a prompt;
  "Start Windows 98 Setup" goes straight to setup, without the unattended file.
- Setup partitions and formats an empty disk itself (choose large disk
  support for FAT32). When it then asks to press Enter for the routine check,
  quit with Esc and start again to the prompt.
- Unattended: put in the floppy from `labctl prepare` (`labctl media NAME
  --floppy FOLDER`), copy it to `C:\LABSETUP`, put the boot floppy back and run
  `D:\WIN98\SETUP.EXE C:\LABSETUP\MSBATCH.INF /is /im /ie /nf`.
- The unattended file doesn't suppress three pages after the first restart:
  User Information (Enter), License Agreement (Alt+A, Enter) and Product Key,
  already filled in (Enter). Then Finish.
- "Updating System Settings" can stand still for minutes: it is working as
  long as `info blockstats` shows the disk being written.
- At the first logon, press Enter with an empty password: Windows doesn't ask
  again.
- Setup finds the SB16 and the Cirrus display by itself.
- To replace LabAgent, `put` it as `C:\WINDOWS\labagent.new` and a
  `C:\WINDOWS\wininit.ini` with `[rename]` and
  `C:\WINDOWS\labagent.exe=C:\WINDOWS\labagent.new`, then restart.

### Shell commands (any engine)

Commands go through COMMAND.COM: about 90 characters at most (LabAgent refuses
longer ones), no `&`, no error output, output only when the command has ended.
A 32-bit console program's output is safest through a file: `run NAME
"program > C:\out.txt"`, then `type` it.

## MS-DOS 6.22 and Windows 3.11

### QEMU: installing

- Install with `--install` (or `--no-share`): with an empty hard disk, DOS
  gives C: to the share disk, so FORMAT and the files go there and are lost
  when the machine stops. The machine then says "not a bootable disk".
- FDISK writes the partition table only when it is left (Esc to the end), not
  when it says the partition is created.
- The Upgrade edition's setup wants a DOS on the hard disk. Start from disk 1
  (F5 skips its setup), run `FDISK`, restart, `FORMAT C: /S`, start from C: and
  run `A:SETUP /G` (`/G`: no uninstall disk).
- Setup doesn't install the mouse driver: `EXPAND A:\MOUSE.CO_
  C:\DOS\MOUSE.COM` (disk 2).
- An empty drive makes COMMAND.COM ask "Abort, Retry, Fail?" where nobody sees
  it; LabAgent runs it with `/F` (always Fail).
- `setup/dos/` has the CONFIG.SYS and AUTOEXEC.BAT used here. They need
  `OAKCDROM.SYS` (CD-ROM driver) from the Windows 98 boot floppy in `C:\DOS`.
  They must have DOS line endings. AUTOEXEC.BAT also starts
  `C:\LABAGENT.EXE` (in the share, `D:\DOS`).
- Windows 3.11 setup looks for programs on the empty CD drive too: Cancel
  "Cannot read from drive E" each time.

### QEMU: Windows 3.11 sound

Control Panel, Drivers, Add, "Creative Labs Sound Blaster 1.5" works with the
SB16. Its port and interrupt buttons start empty and the keyboard can't reach
them. Accepting it like that gives "A configuration or hardware problem has
occurred" at every start. Add this to `C:\WINDOWS\SYSTEM.INI` (the section has
this name for the 2.0 driver file too):

    [sndblst.drv]
    port=220
    int=5

## Windows NT 3.51

### QEMU: installing

- The CD doesn't boot. Make the three setup floppies in DOS or another
  Windows with `WINNT /OX` (in `I386`), and start with `--boot floppy
  --install`. DOS can't format QEMU's floppies: use ready-made FAT images.
- **After setup: "A disk read error occurred".** QEMU guesses the disk's BIOS
  geometry at every start, and guesses differently once the disk has a
  partition (seen with a 1 GB disk). The profile fixes it to LBA (`chs`, QEMU's
  `bios-chs-trans=lba`); `none`, `large` and `rechs` don't start.
- After the first logon (user Administrator; the box starts empty), put in the
  floppy from `labctl prepare` and run `A:\labsetup.cmd` with File, Run.
  Eject it before restarting: the PC would try to start from it.
- `win.ini`'s `run=` and `load=` lines, which start programs at logon, take
  every word for a program: no arguments. `labset autologon` therefore writes
  a script, `labauto.cmd`.
- Drive letters: C:, the share as D:, the CD as E:. Setup dialogs suggest
  `D:\i386`: change it.
- Shutting down ends at "It is now safe to turn off your computer".

### QEMU: display

NT 3.51's Cirrus driver doesn't know the GD5446 of `-vga cirrus` ("At least one
service or driver failed": `cirrus`). QEMU's ISA card, `-vga none -device
isa-cirrus-vga`, is an older GD5430 and works: add "Cirrus Compatible Graphics
Adapter" in Control Panel, Display, Change Display Type. The profile uses it.
Up to 1024x768 in 16-bit color. Programs can't change the mode (no
`ChangeDisplaySettings` before NT 4.0): use Control Panel and its Test button.

### QEMU: sound (SB16)

Control Panel, Drivers, Add, "Creative Labs Sound Blaster 1.X, Pro, 16". With
the card on IRQ 7, as on NT 4.0 (IRQ 5 wasn't tried), it is found by itself.
Set "MPU401 I/O Address" to Disable: QEMU's card has none.

## Windows NT 4.0

### QEMU: installing

Setup from the CD (Workstation with SP1) runs without problems on the `nt4`
profile, on NTFS, with one CPU. It isn't unattended yet; the boot loader does
read a `winnt.sif`, which hasn't been tried. Notes:

- The CD boots without asking for a key, so setup would start over after its
  first restart: with `--install`, the profile boots from the CD only once
  (`boot_once`).
- On the CD key page the cursor doesn't move to the second box by itself:
  press Tab.
- Without a network the wizard still asks: choose "Do not connect this
  computer to a network at this time".
- The display page wants its Test button pressed before OK.
- After the first logon, run `A:\labsetup.cmd` from a floppy made of the
  files `labctl prepare` writes (names must be 8.3). It also sets the
  computer name, which counts from the next start.
- Service packs: SP6a takes `-u -n -z` (unattended, no uninstall files, no
  restart), the Security Rollup Package `-m -n -z`. Restart after SP6a.
- NT 4.0 doesn't turn the PC off: it ends at "It is now safe to turn off your
  computer", and `stop` quits QEMU when the disk has been quiet for a while.

### QEMU: sound (SB16) needs IRQ 7

NT doesn't detect the card: add "Creative Labs Sound Blaster 1.X, Pro, 16" in
Control Panel, Multimedia, Devices (source: `I386` on the CD, then replace
`sndblst.dll` and `sndblst.sys` with SP6a's).

- With the card on its usual IRQ 5 the driver says "The Interrupt is in use by
  another part of the system", though nothing uses it. NT installs its MPS
  (APIC) HAL, and QEMU's BIOS most likely keeps IRQs 5, 9, 10 and 11 for PCI in
  the table that HAL reads. IRQ 7 works: the profile has `sb16,irq=7`, and the
  driver must be set to 7 as well (choosing 7 with the card still on 5 gives
  "The sound card cannot be found with this Interrupt").
- QEMU's SB16 has no MPU-401 port: set "MPU401 I/O Address" to Disable.

### VirtualBox: a clone of the QEMU machine works

`labctl clone nt4 NAME --engine vbox` boots (unlike XP). Notes:

- The first start can stop at the logon picture, without the logon box:
  restart it once (`stop --force`, `start --keep`).
- "At least one service or driver failed" is the QEMU cards' drivers: set
  `Start` to 4 for the services `sndblst` and `cirrus`.
- The Cirrus display mode is invalid on VirtualBox's card, so Windows opens
  Display Properties at every logon. Install the display driver (below), or
  `labset display 800 600 4` ends that with the VGA driver (16 colors).
- Give the clone its own computer name.
- LabViewer's input over RDP: the guest's PS/2 mouse gets movements, so NT's
  mouse acceleration makes its pointer drift from yours. Fixed in `nt4vb` with
  `MouseSpeed`, `MouseThreshold1` and `MouseThreshold2` = `"0"` in
  `HKCU\Control Panel\Mouse`. If the pointers still differ, push the
  pointer into a corner of the picture. (XP with the Guest Additions gets
  positions and needs nothing.)

### VirtualBox: startup freezes with the 16550A serial chip

- **Looks like:** now and then NT 4.0 stops while starting or logging on: a
  plain desktop with an hourglass, or the logon picture. The agent doesn't
  answer; keys can move it along for a moment.
- **Cause:** NT's serial driver is stuck in its COM1 interrupt handler.
  `VBoxManage debugvm NAME info apic` shows the port's vector in service (ISR)
  and `info ioapic` its pin (4) requested again, while `getregisters eip edx`
  shows reads of 3F8-3FA over and over. It happens with VirtualBox's default
  UART, the 16550A (with FIFO), while LabAgent's port is a named pipe. Why the
  FIFO model does this isn't known.
- **Fix:** the older 16450 (no FIFO): `modifyvm NAME --uart-type1 16450`.
  LabCtl sets it at every start. 16550A: froze on the 4th restart in one run
  and the 1st in another; 16450: 15 of 15 fine.
- **No cost found:** 1 MB copied in 9 s on `xpvb` (114 KB/s). A real 16450
  loses characters at high speeds; the emulated one waits for the guest.
- Not the cause: the display driver (it froze without it too).
- A ready state keeps the chip it was saved with: `labctl savestate` again.

### VirtualBox: display driver

NT 4.0 has no driver for VirtualBox's card and falls back to its VGA driver
(800x600 in 16 colors at most). The Guest Additions disc has one
(`VBoxVideoEarlyNT.inf` in `VBoxWindowsAdditions-x86.exe`, which 7-Zip opens).
Installed without its setup program:

- Copy `VBoxVideo.sys` to `system32\drivers` and `VBoxDisp.dll` to `system32`.
- Create the service `VBoxVideo` (`Type` 1, `Start` 1, `ErrorControl` 0,
  `Group` `Video`, `ImagePath` `System32\drivers\VBoxVideo.sys`) with a key
  `Device0`: `InstalledDisplayDrivers` (REG_MULTI_SZ) `VBoxDisp`,
  `VgaCompatible` 0.
- Put the mode in `HKLM\SYSTEM\CurrentControlSet\Hardware Profiles\Current\
  System\CurrentControlSet\Services\VBoxVideo\Device0`:
  `DefaultSettings.XResolution`, `.YResolution`, `.BitsPerPel`, `.VRefresh`.
- Restart. In `nt4vb` with the 16450 serial chip: 15 of 15 restarts fine.

The logon is faster then, and can come before the serial driver, which NT
starts as an automatic service: older LabAgents stop with "cannot open the
serial port". LabAgent now waits up to a minute for the port.

### Any engine: `exit N` in commands

NT 4.0's `cmd.exe` ignores the number: `labctl run NAME "exit 3"` returns 0.
Exit codes of programs come through.

### Any engine: `xcopy` needs an input

`xcopy` copies nothing and says nothing when it has no standard input. LabAgent
gives commands an empty one (`NUL`) since 2026-12-28.

## Windows 2000

### QEMU: installing

Windows 2000's setup has three problems in QEMU. labctl handles all three for
the `w2k` profile (`labctl start NAME --keep --install --cd ISO --floppy
setup\NAME`), so a new machine needs nothing extra:

- **Setup restarts itself at "Installing Components".** The graphical part of
  setup crashes (no blue screen: its window disappears, the desktop goes plain
  teal, and the machine reboots) and starts again from "Installing Devices",
  forever. `C:\WINNT\comsetup.log` always ends at the Distributed Transaction
  Coordinator (DTC): `Registering C:\WINNT\system32\msdtctm.dll`. It's a race in
  setup, known from VirtualBox and UTM (QEMU) as well:
  [UTM discussion 6967](https://github.com/utmapp/UTM/discussions/6967). The
  fix is **2 CPUs** (`-smp 2`), and it has to be there from text-mode setup
  on, because that's where Windows picks its single- or multi-processor
  kernel. Tried here without effect: `-win2k-hack` alone, a Pentium II CPU, no
  sound card, the guest clock set to 2005, and no `[Display]` section in the
  answer file. The `w2k` profile has `smp=2`.
- **The share disk takes C:.** Setup gives drive letters to existing partitions
  first, so with the share attached as the second disk Windows goes to E:.
  labctl leaves the share out during `--install` (for every profile).
- **The disk-full bug.** QEMU's IDE is too fast for Windows 2000's setup;
  `-win2k-hack` (QEMU's own workaround, slower disk transfers) is added during
  `--install` only.

Other things found on the way:

- Windows 2000 doesn't switch QEMU's PC off: shutting down ends at "It is now
  safe to turn off your computer". `labctl stop` quits QEMU when the disk has
  been quiet for a while, which is safe at that point.

- Windows 2000 has no `reg`, `sc`, `shutdown` or `powercfg`, so
  `setup/w2k/labsetup.cmd` imports `labsetup.reg` with `regedit /s` and starts
  labagent; the host shuts the machine down through the agent.
- While a reinstall is on its way, `-no-reboot` (in the machine's `extra`)
  makes QEMU stop at the crash instead of rebooting, so the crashed pass's
  logs stay on the disk: `setuplog.txt`, `setupact.log`, `comsetup.log` and
  `ocgen.log` in `C:\WINNT`. 7-Zip on the host reads them straight from the
  stopped machine's `.qcow2` (`7z e disk.qcow2 WINNT/comsetup.log`). Every
  graphical pass starts these logs over.

### QEMU: sound (SB16)

- What it looks like: no sound device after setup. Every `wave`/`midi` entry
  under `Drivers32` is empty, and programs can't open audio.
- Cause: QEMU's SB16 is an ISA card without Plug and Play, so Windows 2000
  doesn't find it on its own.
- Fix: Add/Remove Hardware (`rundll32 shell32.dll,Control_RunDLL hdwwiz.cpl`)
  > Add/Troubleshoot a device > Add a new device > No, I want to select the
  hardware from a list > Sound, video and game controllers > Creative
  Technology Ltd. > Sound Blaster 16 or AWE32 or compatible (WDM). The driver's
  default resources (port 220, IRQ 5, DMA 1 and 5) match QEMU's card, its files
  are already on the disk (no CD needed), and no restart is needed. Afterwards
  `Drivers32` has `wave`/`midi`/`mixer` = `wdmaud.drv`, and a volume icon
  appears in the tray.
- Checked by recording (`labctl start w2k --record FILE.wav`): a 440 Hz test
  tone and a WAV rendered on the host, played with `sndrec32 /play /close`,
  come out clean (residual against the original about -60 to -77 dB) at about
  half the original level (the driver's default mixer levels).
- Programs that synthesize sound live can be too slow under TCG, and then
  their output breaks up into many short gaps, which sounds distorted. For
  example XDMIDI's Nuked OPL3 FM played at half speed with about 970 gaps of
  ~10 ms in 37 s; its DOSBox emulator, about 4 times lighter, kept up (10
  short gaps). To
  tell the two apart, play a WAV rendered on the host: if that is clean, the
  sound path is fine and the guest's CPU is the limit.
- Not used: ES1370 (see "QEMU: ES1370 sound card"). AC97 not tried on
  Windows 2000.
- QEMU's WAV recorder writes only while the guest plays, and a forced `stop`
  leaves the header's sizes at 0: the samples are intact (44.1 kHz, 16-bit,
  stereo after the 44-byte header).

### Any engine: automatic logon turns itself off (NT 4.0 too)

- What it looks like: a machine that logged on by itself before stops at the
  logon box on a later boot, so labagent never starts and `labctl wait` times
  out. In the registry, `Winlogon\AutoAdminLogon` is back to `0`.
- Cause: Windows 2000 takes the blank `DefaultPassword` for a missing one and
  turns AutoAdminLogon off after each automatic logon (there was no
  `AutoLogonCount`). So the first boot after setup logs on, the next doesn't.
- Fix: `setup/w2k` puts `labautologon.reg` in the Windows folder and a Run
  entry that imports it at every logon, setting AutoAdminLogon back to `1`.
  Machines installed before 2026-12-27 got it by hand.
- Also seen on that boot: the Getting Started window and the "Click on the
  Start Button" balloon. Their switches are
  `HKCU\...\CurrentVersion\Explorer\Tips\Show=0` and the Explorer policy
  `NoStartBanner=1`, now in `labsetup.reg`.
- Watch for: a `labctl` command left waiting on the machine's serial port
  (a stuck background command) also makes `wait` fail, because QEMU's serial
  port takes one connection at a time. Look at the screen before suspecting
  the agent.

## Windows XP

### QEMU: sound cards

| System | Card | Driver | Notes |
|---|---|---|---|
| Windows XP | AC97 | XP's own (`wdma_int.inf`, `ac97intc.sys`) | Works. Realtek's AC'97 driver 5.10 (6300) crashes on QEMU's codec (bug check 0x1000007E in ALCXWDM.SYS): don't install it. XP doesn't detect `sb16`; with `es1370`, XP's driver installs but the card never gets an interrupt. |

### Windows XP x64: what differs from 32-bit XP

- QEMU needs its x86_64 program and a 64-bit CPU (the `xp64` profile:
  `Opteron_G1`). The same answer file and first-logon script work. Setup took
  about 20 minutes under TCG, with 1 CPU and no workarounds.
- Its disc has no Cirrus display driver, so the profile uses QEMU's standard
  VGA; Windows' own VGA driver runs it at 1024x768 in 32-bit color. AC97
  sound works with Windows' own driver, installed by setup.
- labagent is a 32-bit program there, so `labctl run` gives a 32-bit
  `cmd.exe`: `C:\WINDOWS\system32` shows the 32-bit files (`SysWOW64`),
  `reg` shows the 32-bit view of the registry, and `PROCESSOR_ARCHITECTURE`
  is `x86` (`PROCESSOR_ARCHITEW6432` is `AMD64`). 64-bit programs elsewhere
  on the disk run normally.

### VirtualBox: boot freezes

About one boot in eight froze early, right after the Guest Additions video
driver loaded. Not seen since LabCtl uses the 16450 serial chip (see
"startup freezes with the 16550A serial chip" under Windows NT 4.0): 45 of 45
restarts were fine. If it comes back: `labctl savestate` retries by itself;
after `start` without `--ready`, a `wait` that times out means stop and start
again.
