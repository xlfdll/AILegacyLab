/*
 * labdrv - installs a driver (.inf) for a Plug and Play device inside a
 * guest, without the Found New Hardware wizard: the same call Device
 * Manager's "Update Driver" makes (UpdateDriverForPlugAndPlayDevices).
 * Windows 2000 and later. Built without the C runtime, like labagent.
 *
 *   labdrv HARDWARE_ID FILE.INF
 *
 * Exit code: 0 installed, 3 installed and a restart is needed, 1 failed.
 */
#include <windows.h>

#define BANNER "labdrv - Install Drivers for Devices Inside a Guest\r\nVersion 1.0\r\n(C) 2026 Xlfdll Workstation\r\n"

typedef BOOL (WINAPI *update_fn)(HWND, LPCSTR, LPCSTR, DWORD, PBOOL);

static void out(const char *fmt, ...)
{
    char buf[1024];
    DWORD n;
    va_list ap;
    va_start(ap, fmt);
    n = (DWORD)wvsprintfA(buf, fmt, ap);
    va_end(ap);
    WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), buf, n, &n, NULL);
}

static void say_error(const char *what, DWORD code)
{
    char msg[512];
    if (!FormatMessageA(FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS, NULL, code, 0, msg, sizeof(msg), NULL))
        wsprintfA(msg, "error 0x%08lX\r\n", code);
    out("labdrv: %s: %s", what, msg);
}

/* Splits the command line into at most 3 words (quotes allowed). */
static int split(char *s, char **argv, int max)
{
    int n = 0;
    while (*s && n < max) {
        while (*s == ' ' || *s == '\t') s++;
        if (!*s) break;
        if (*s == '"') {
            argv[n++] = ++s;
            while (*s && *s != '"') s++;
        } else {
            argv[n++] = s;
            while (*s && *s != ' ' && *s != '\t') s++;
        }
        if (*s) *s++ = 0;
    }
    return n;
}

void start(void)
{
    char *argv[3], full[MAX_PATH], *file;
    int argc = split(GetCommandLineA(), argv, 3);
    HMODULE m;
    update_fn update;
    BOOL reboot = FALSE;

    if (argc != 3) {
        out(BANNER "\r\nusage: labdrv HARDWARE_ID FILE.INF\r\n"
            "  installs the driver in FILE.INF for the device with this hardware ID,\r\n"
            "  for example: labdrv \"PCI\\VEN_8086&DEV_2415\" E:\\driver\\alcxau.inf\r\n");
        ExitProcess(argc == 1 ? 0 : 2);
    }
    if (!GetFullPathNameA(argv[2], MAX_PATH, full, &file)) {
        say_error(argv[2], GetLastError());
        ExitProcess(1);
    }
    m = LoadLibraryA("newdev.dll");
    update = m ? (update_fn)GetProcAddress(m, "UpdateDriverForPlugAndPlayDevicesA") : NULL;
    if (!update) {
        out("labdrv: this Windows has no UpdateDriverForPlugAndPlayDevices (it needs Windows 2000 or later)\r\n");
        ExitProcess(1);
    }
    out("Installing %s for %s...\r\n", full, argv[1]);
    if (!update(NULL, argv[1], full, 1 /* INSTALLFLAG_FORCE */, &reboot)) {
        DWORD e = GetLastError();
        if (e == 0xE000020B)    /* ERROR_NO_SUCH_DEVINST */
            out("labdrv: no device with hardware ID %s is present\r\n", argv[1]);
        else
            say_error("install", e);
        ExitProcess(1);
    }
    out(reboot ? "Installed; restart Windows to finish.\r\n" : "Installed.\r\n");
    ExitProcess(reboot ? 3 : 0);
}
