"""An RDP picture inside a tkinter window (Windows only).

Hosts Windows' own Remote Desktop control (mstscax.dll, the engine of
mstsc) in a child window through ATL's AtlAxWin, and drives it through
IDispatch with ctypes, so nothing beyond the standard library is needed.
The control's window is disabled at first, so no keys or clicks reach it;
allow_input() enables it.

Used for VirtualBox machines, whose built-in remote display speaks RDP.
"""

import ctypes
import struct
from ctypes import wintypes

_ole32 = ctypes.WinDLL("ole32")
_oleaut32 = ctypes.WinDLL("oleaut32")
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32")
_user32.GetDC.restype = wintypes.HDC
_user32.GetDC.argtypes = [wintypes.HWND]
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
_gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                             ctypes.c_char_p, wintypes.UINT]
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_atl = None

HRESULT = ctypes.c_long
WS_CHILD, WS_VISIBLE = 0x40000000, 0x10000000
VT_I4, VT_BSTR, VT_DISPATCH, VT_BOOL = 3, 8, 9, 11
DISPATCH_METHOD, DISPATCH_PROPERTYGET, DISPATCH_PROPERTYPUT = 1, 2, 4
DISPID_PROPERTYPUT = -3
PROGID = "MsTscAx.MsTscAx.11"           # the Remote Desktop control, version 11 interface set


class GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16), ("d3", ctypes.c_uint16), ("d4", ctypes.c_ubyte * 8)]


def _guid(s):
    g = GUID()
    _ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
    return g


IID_IDispatch = _guid("{00020400-0000-0000-C000-000000000046}")
IID_NULL = GUID()


class _VUnion(ctypes.Union):
    _fields_ = [("lVal", ctypes.c_long), ("boolVal", ctypes.c_short), ("ptr", ctypes.c_void_p),
                ("pad", ctypes.c_void_p * 2)]


class VARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("u", _VUnion)]


class DISPPARAMS(ctypes.Structure):
    _fields_ = [("rgvarg", ctypes.POINTER(VARIANT)), ("rgdispidNamedArgs", ctypes.POINTER(ctypes.c_long)),
                ("cArgs", ctypes.c_uint), ("cNamedArgs", ctypes.c_uint)]


class EXCEPINFO(ctypes.Structure):
    _fields_ = [("wCode", ctypes.c_ushort), ("wReserved", ctypes.c_ushort), ("bstrSource", ctypes.c_void_p),
                ("bstrDescription", ctypes.c_void_p), ("bstrHelpFile", ctypes.c_void_p),
                ("dwHelpContext", ctypes.c_ulong), ("pvReserved", ctypes.c_void_p),
                ("pfnDeferredFillIn", ctypes.c_void_p), ("scode", HRESULT)]


_oleaut32.SysAllocString.restype = ctypes.c_void_p
_oleaut32.SysAllocString.argtypes = [ctypes.c_wchar_p]
_oleaut32.VariantClear.argtypes = [ctypes.POINTER(VARIANT)]
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]


def _vcall(obj, index, restype, *argtypes):
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])


class Dispatch:
    """Late-bound calls on an IDispatch pointer."""

    def __init__(self, ptr):
        self.ptr = ptr

    def _id(self, name):
        names = (ctypes.c_wchar_p * 1)(name)
        dispid = ctypes.c_long()
        hr = _vcall(self.ptr, 5, HRESULT, ctypes.POINTER(GUID), ctypes.c_void_p, ctypes.c_uint, ctypes.c_ulong,
                    ctypes.POINTER(ctypes.c_long))(self.ptr, ctypes.byref(IID_NULL), names, 1, 0x400, ctypes.byref(dispid))
        if hr < 0:
            raise OSError(f"RDP control has no {name} (0x{hr & 0xFFFFFFFF:08X})")
        return dispid.value

    def _invoke(self, name, flags, args=(), named=None):
        params = DISPPARAMS()
        argv = (VARIANT * max(1, len(args)))()
        for i, v in enumerate(reversed(args)):     # IDispatch takes arguments last first
            if isinstance(v, bool):
                argv[i].vt, argv[i].u.boolVal = VT_BOOL, -1 if v else 0
            elif isinstance(v, int):
                argv[i].vt, argv[i].u.lVal = VT_I4, v
            else:
                argv[i].vt, argv[i].u.ptr = VT_BSTR, _oleaut32.SysAllocString(str(v))
        params.rgvarg, params.cArgs = argv, len(args)
        if named is not None:
            nid = ctypes.c_long(named)
            params.rgdispidNamedArgs, params.cNamedArgs = ctypes.pointer(nid), 1
        result, exc, err = VARIANT(), EXCEPINFO(), ctypes.c_uint()
        hr = _vcall(self.ptr, 6, HRESULT, ctypes.c_long, ctypes.POINTER(GUID), ctypes.c_ulong, ctypes.c_ushort,
                    ctypes.POINTER(DISPPARAMS), ctypes.POINTER(VARIANT), ctypes.POINTER(EXCEPINFO),
                    ctypes.POINTER(ctypes.c_uint))(self.ptr, self._id(name), ctypes.byref(IID_NULL), 0x400, flags,
                                                   ctypes.byref(params), ctypes.byref(result), ctypes.byref(exc),
                                                   ctypes.byref(err))
        for i in range(len(args)):
            _oleaut32.VariantClear(ctypes.byref(argv[i]))
        if hr < 0:
            raise OSError(f"RDP control: {name} failed (0x{hr & 0xFFFFFFFF:08X})")
        return result

    def put(self, name, value):
        self._invoke(name, DISPATCH_PROPERTYPUT, (value,), named=DISPID_PROPERTYPUT)

    def get(self, name):
        v = self._invoke(name, DISPATCH_PROPERTYGET)
        if v.vt == VT_DISPATCH:
            return Dispatch(v.u.ptr)
        if v.vt == VT_BOOL:
            return v.u.boolVal != 0
        return v.u.lVal

    def call(self, name, *args):
        self._invoke(name, DISPATCH_METHOD, args)


class RdpView:
    """A Remote Desktop picture in the window `parent` (an HWND)."""

    def __init__(self, parent, width, height):
        global _atl
        _ole32.OleInitialize(None)
        if _atl is None:
            _atl = ctypes.WinDLL("atl")
            _atl.AtlAxWinInit()
        self.hwnd = _user32.CreateWindowExW(0, "AtlAxWin", PROGID, WS_CHILD | WS_VISIBLE, 0, 0, width, height,
                                            parent, None, None, None)
        if not self.hwnd:
            raise OSError(f"can't create the Remote Desktop control ({ctypes.get_last_error()})")
        unk = ctypes.c_void_p()
        if _atl.AtlAxGetControl(wintypes.HWND(self.hwnd), ctypes.byref(unk)) < 0 or not unk:
            raise OSError("the Remote Desktop control did not load")
        disp = ctypes.c_void_p()
        hr = _vcall(unk, 0, HRESULT, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(
            unk, ctypes.byref(IID_IDispatch), ctypes.byref(disp))
        _vcall(unk, 2, ctypes.c_ulong)(unk)
        if hr < 0:
            raise OSError("the Remote Desktop control has no IDispatch")
        self.rdp = Dispatch(disp)
        _user32.EnableWindow(wintypes.HWND(self.hwnd), False)     # view only: no keys or clicks reach it

    def allow_input(self, on):
        _user32.EnableWindow(wintypes.HWND(self.hwnd), on)

    def connect(self, host, port, width, height):
        r = self.rdp
        r.put("Server", host)
        r.put("DesktopWidth", width)
        r.put("DesktopHeight", height)
        r.put("ColorDepth", 32)
        adv = r.get("AdvancedSettings2")
        adv.put("RDPPort", port)
        adv.put("SmartSizing", True)                # scales to the window (labviewer's 0.5x zoom)
        for name, value in (("DisplayConnectionBar", False), ("AuthenticationLevel", 0), ("EnableCredSspSupport", True),
                            ("RedirectDrives", False), ("RedirectPrinters", False), ("RedirectClipboard", False),
                            ("AudioRedirectionMode", 2), ("GrabFocusOnConnect", False)):
            if self._has(adv, name):
                adv.put(name, value)
        if self._has(r, "SecuredSettings2"):
            secured = r.get("SecuredSettings2")
            if self._has(secured, "KeyboardHookMode"):
                secured.put("KeyboardHookMode", 1)      # Alt+Tab and the Windows key: to the guest, while it has the focus
        r.call("Connect")

    @staticmethod
    def _has(obj, name):
        try:
            obj._id(name)
            return True
        except OSError:
            return False

    def connected(self):
        """0 not connected, 1 connected, 2 connecting."""
        try:
            return self.rdp.get("Connected")
        except OSError:
            return 0

    def grab(self):
        """The picture now, as (width, height, BGRX bytes), or None."""
        hwnd, r = wintypes.HWND(self.hwnd), wintypes.RECT()
        _user32.GetClientRect(hwnd, ctypes.byref(r))
        w, h = r.right, r.bottom
        if w <= 0 or h <= 0:
            return None
        screen = _user32.GetDC(None)
        dc = _gdi32.CreateCompatibleDC(screen)
        bmp = _gdi32.CreateCompatibleBitmap(screen, w, h)
        old = _gdi32.SelectObject(dc, bmp)
        data = ctypes.create_string_buffer(w * h * 4)
        ok = _user32.PrintWindow(hwnd, dc, 2)               # 2: PW_RENDERFULLCONTENT, also when covered
        _gdi32.SelectObject(dc, old)
        info = struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        ok = ok and _gdi32.GetDIBits(dc, bmp, 0, h, data, info, 0) == h
        _gdi32.DeleteObject(bmp)
        _gdi32.DeleteDC(dc)
        _user32.ReleaseDC(None, screen)
        return (w, h, data.raw) if ok else None

    def resize(self, width, height):
        _user32.MoveWindow(wintypes.HWND(self.hwnd), 0, 0, width, height, True)

    def close(self):
        try:
            if self.connected():
                self.rdp.call("Disconnect")
        except OSError:
            pass
        _user32.DestroyWindow(wintypes.HWND(self.hwnd))
