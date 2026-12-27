# Systems in Virtual Machines: Known Problems

Problems that particular guest systems have in QEMU or VirtualBox, what they
look like, and how the lab works around them. Problems of the lab's own tools
(labctl, labagent) are in the README's Status section.

When a new problem turns up, add it here under its system and engine: what it
looks like, the cause if known, the fix, and what was tried without effect.

## Any system

### QEMU: ES1370 sound card

QEMU's ES1370 is reported to crash Windows 2000 and XP guests
([QEMU issue 2243](https://gitlab.com/qemu-project/qemu/-/issues/2243)). On a
Windows 2000 guest it filled QEMU's log with `Invalid audio settings:
frequency=705600`; on XP its driver installs but the card never gets an
interrupt. No profile uses it.

### VirtualBox: the serial port (labagent's connection)

- Its TCP server mode (`--uart-mode1 tcpserver PORT`) listens on every network
  interface (`0.0.0.0`), with no way to choose the address: anyone on the
  network could reach the agent. The lab uses its pipe mode instead
  (`--uart-mode1 server \\.\pipe\ailab-NAME`).
- Its pipe server takes a new client after the previous one closes, but not
  if a client gave up while the guest wasn't reading COM1 yet (a `wait` during
  boot): its read times out, it disconnects, and from then on every open fails
  with "pipe busy" (error 231) for the rest of the run. So `serialbridge`
  opens the pipe once when the machine starts and holds it, relaying to
  labctl on 127.0.0.1, and drops data the guest doesn't take within 2 s.

### QEMU to VirtualBox

XP installed under QEMU doesn't boot in VirtualBox (it stops after its
drivers load), so VirtualBox machines get their own install.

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
  safe to turn off your computer". `labctl stop` waits out its timeout (120 s)
  and then quits QEMU, which is safe at that point.

- Windows 2000 has no `reg`, `sc`, `shutdown` or `powercfg`, so
  `setup/w2k/labsetup.cmd` imports `labsetup.reg` with `regedit /s` and starts
  labagent; the host shuts the machine down through the agent.
- While a reinstall is on its way, `-no-reboot` (in the machine's `extra`)
  makes QEMU stop at the crash instead of rebooting, so the crashed pass's
  logs stay on the disk: `setuplog.txt`, `setupact.log`, `comsetup.log` and
  `ocgen.log` in `C:\WINNT`. 7-Zip on the host reads them straight from the
  stopped machine's `.qcow2` (`7z e disk.qcow2 WINNT/comsetup.log`). Every
  graphical pass starts these logs over.

## Windows XP

### QEMU: sound cards

| System | Card | Driver | Notes |
|---|---|---|---|
| Windows XP | AC97 | XP's own (`wdma_int.inf`, `ac97intc.sys`) | Works. Realtek's AC'97 driver 5.10 (6300) crashes on QEMU's codec (bug check 0x1000007E in ALCXWDM.SYS): don't install it. XP doesn't detect `sb16`; with `es1370`, XP's driver installs but the card never gets an interrupt. |

### VirtualBox: boot freezes

About one boot in eight freezes early, right after the Guest Additions video
driver loads. `labctl savestate` retries by itself; after `start` without
`--ready`, a `wait` that times out means: stop and start again.
