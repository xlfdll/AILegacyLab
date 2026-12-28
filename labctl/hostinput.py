"""Captures this computer's keyboard and mouse for a guest (Windows only).

While a Capture runs, low-level hooks take every key and mouse event, hand
them to the given functions and keep them from Windows, so Alt+Tab or the
Windows key go to the guest too. The host key, Right Ctrl, ends it. It also
ends when another window comes to the front.

Used by labviewer for QEMU machines; Python standard library only (ctypes).
"""

import ctypes
import threading
from ctypes import wintypes

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32")

LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
WH_KEYBOARD_LL, WH_MOUSE_LL, WM_QUIT = 13, 14, 0x12
VK_PAUSE, VK_DELETE, VK_NUMPAD0, VK_DECIMAL, VK_NUMLOCK, VK_RCONTROL = 0x13, 0x2E, 0x60, 0x6E, 0x90, 0xA3
LEFT, MIDDLE, RIGHT, WHEEL_UP, WHEEL_DOWN = 1, 2, 4, 8, 16      # VNC's button bits
BUTTONS = {0x201: (LEFT, True), 0x202: (LEFT, False), 0x204: (RIGHT, True), 0x205: (RIGHT, False),
           0x207: (MIDDLE, True), 0x208: (MIDDLE, False)}
WM_MOUSEMOVE, WM_MOUSEWHEEL = 0x200, 0x20A
CTRL_ALT_DEL = (0x1D, 0x38, 0xD3)


class KeyEvent(ctypes.Structure):
    _fields_ = [("vk", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class MouseEvent(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


_user32.SetWindowsHookExW.restype = wintypes.HHOOK
_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
_user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
_user32.CallNextHookEx.restype = LRESULT
_user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetAncestor.restype = wintypes.HWND
_user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
_user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE
_kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]


def in_front(hwnd):
    """Whether the window (or the one it's in) is the active one."""
    return _user32.GetForegroundWindow() == _user32.GetAncestor(hwnd, 2)        # GA_ROOT


def key_number(vk, scan, extended):
    """The PC key number: the set 1 scan code, +0x80 for E0 keys."""
    if vk == VK_NUMLOCK:
        return 0x45
    if vk == VK_PAUSE:
        return 0xC6
    if scan == 0x36:                    # Windows flags the right Shift as extended; it isn't
        return scan
    return scan | 0x80 if extended else scan


def keypad_symbol(vk):
    """The X key symbol of a keypad digit, by which QEMU matches the guest's
    Num Lock to this computer's; 0 for other keys."""
    if VK_NUMPAD0 <= vk <= VK_NUMPAD0 + 9:
        return 0xFFB0 + vk - VK_NUMPAD0
    return 0xFFAE if vk == VK_DECIMAL else 0


class Capture:
    """on_key(number, symbol, down) and on_mouse(dx, dy, buttons) are called
    from the capture's own thread; they may raise OSError to end it."""

    def __init__(self, hwnd, on_key, on_mouse):
        self.hwnd, self.on_key, self.on_mouse = hwnd, on_key, on_mouse
        self.keys, self.buttons = {}, 0         # what the guest thinks is held down
        self.host_down = self.host_used = False
        self.active = True
        self.thread_id = 0
        self.ready = threading.Event()
        threading.Thread(target=self.run, daemon=True).start()
        self.ready.wait(2)

    def run(self):
        try:                                    # the same coordinates in the hook and GetCursorPos
            _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        except AttributeError:
            pass                                # before Windows 10 1607
        self.thread_id = _kernel32.GetCurrentThreadId()
        procs = HOOKPROC(self.key_hook), HOOKPROC(self.mouse_hook)
        module = _kernel32.GetModuleHandleW(None)
        hooks = [_user32.SetWindowsHookExW(WH_KEYBOARD_LL, procs[0], module, 0),
                 _user32.SetWindowsHookExW(WH_MOUSE_LL, procs[1], module, 0)]
        if not all(hooks):
            self.active = False
        self.ready.set()
        msg = wintypes.MSG()
        while self.active and _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass
        self.active = False
        for h in hooks:
            if h:
                _user32.UnhookWindowsHookEx(h)
        self.let_go()

    def stop(self):
        self.active = False
        _user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)

    def let_go(self):
        """Releases whatever is still held down in the guest."""
        try:
            for number in list(self.keys):
                self.on_key(number, 0, False)
            if self.buttons:
                self.on_mouse(0, 0, 0)
        except OSError:
            pass
        self.keys, self.buttons = {}, 0

    def key_hook(self, code, wparam, lparam):
        if code == 0 and self.active:
            e = ctypes.cast(lparam, ctypes.POINTER(KeyEvent))[0]
            if self.key(e.vk, e.scan, bool(e.flags & 1), not e.flags & 0x80):
                return 1
        return _user32.CallNextHookEx(None, code, wparam, lparam)

    def mouse_hook(self, code, wparam, lparam):
        if code == 0 and self.active:
            e = ctypes.cast(lparam, ctypes.POINTER(MouseEvent))[0]
            dx = dy = 0
            if wparam == WM_MOUSEMOVE:          # the pointer stays put, so this is the movement
                at = wintypes.POINT()
                _user32.GetCursorPos(ctypes.byref(at))
                dx, dy = e.pt.x - at.x, e.pt.y - at.y
            if self.mouse(wparam, dx, dy, ctypes.c_short(e.data >> 16).value):
                return 1
        return _user32.CallNextHookEx(None, code, wparam, lparam)

    def key(self, vk, scan, extended, down):
        """Handles a key. True if it was the guest's (Windows doesn't get it)."""
        if not in_front(self.hwnd):
            self.stop()
            return False
        if vk == VK_RCONTROL:
            if down:
                if not self.host_down:
                    self.host_down, self.host_used = True, False
                return True
            if not self.host_down:
                return False                    # pressed before the capture
            self.host_down = False
            if not self.host_used:
                self.stop()
            return True
        if scan > 0xFF:
            return True                         # the Ctrl that Windows makes up for AltGr
        number = key_number(vk, scan, extended)
        if not down and number not in self.keys and not self.host_down:
            return False                        # pressed before the capture: Windows needs the release
        try:
            if self.host_down and down:
                self.host_used = True
                if vk == VK_DELETE:
                    for k in CTRL_ALT_DEL:
                        self.on_key(k, 0, True)
                    for k in reversed(CTRL_ALT_DEL):
                        self.on_key(k, 0, False)
            elif down:
                self.keys[number] = True
                self.on_key(number, keypad_symbol(vk), True)
            elif self.keys.pop(number, None):
                self.on_key(number, 0, False)
        except OSError:
            self.stop()
        return True

    def mouse(self, message, dx, dy, wheel):
        """Handles a mouse message. True if it was the guest's."""
        if not in_front(self.hwnd):
            self.stop()
            return False
        try:
            if message in BUTTONS:
                bit, down = BUTTONS[message]
                if not down and not self.buttons & bit:
                    return False                # pressed before the capture
                self.buttons = self.buttons | bit if down else self.buttons & ~bit
                self.on_mouse(0, 0, self.buttons)
            elif message == WM_MOUSEWHEEL:
                self.on_mouse(0, 0, self.buttons | (WHEEL_UP if wheel > 0 else WHEEL_DOWN))
                self.on_mouse(0, 0, self.buttons)
            elif message == WM_MOUSEMOVE and (dx or dy):
                self.on_mouse(dx, dy, self.buttons)
        except OSError:
            self.stop()
        return True
