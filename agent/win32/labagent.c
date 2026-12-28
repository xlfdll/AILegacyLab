/*
 * labagent - the AILegacyLab guest agent for 32-bit Windows: Windows NT 3.1
 * and later, and Windows 95 and later.
 *
 * It runs inside a lab VM and does what labctl on the host asks, over a
 * serial port (COM1 by default), so the guest needs no network. Built
 * without the C runtime, with ANSI Win32 functions only, so the same file
 * runs on every version.
 *
 *   labagent [COMn]          serve on the port (default COM1)
 *   labagent /install [COMn] copy itself to the Windows directory and start
 *                            with every logon (HKLM ...\Run)
 *   labagent /uninstall      remove that
 *
 * Protocol: the host sends a header line ending in "\n", followed by the
 * stated number of payload bytes, if any. Replies are header lines, some
 * followed by data. Lines are ASCII; payloads are raw bytes.
 *
 *   PING                       -> OK labagent <major>.<minor> <platform> <build>
 *   RUN <ms> <n>\n<cmd>        run a program, wait; <ms> 0 = no limit
 *   SHELL <ms> <n>\n<cmd>      the same through %COMSPEC% /c
 *                              -> OUT <n>\n<bytes> ... then EXIT <code>,
 *                                 TIMEOUT or ERR <text>
 *                              On a timeout the program and everything it
 *                              started are ended (a job object, Windows 2000
 *                              and later; older systems end the program only).
 *   START <n>\n<cmd>           start a program, don't wait -> OK <pid>
 *   PUT <n> <path>\n<bytes>    write a file -> OK | ERR <text>
 *   GET <path>                 read a file -> DATA <n>\n<bytes> | ERR <text>
 *   SHUTDOWN [reboot]          shut Windows down -> OK
 *   QUIT                       stop the agent -> OK
 *
 * While it serves, a tray icon (Windows 95 and NT 4.0 and later) shows its
 * state: green when idle, amber while a command runs, named in the tooltip.
 */

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>

#define BANNER "LabAgent - Run Commands for the AI Legacy Lab Inside a Guest\r\n" \
               "Version 1.0\r\n" \
               "(C) 2026 Xlfdll Workstation\r\n"
#define RUN_KEY   "Software\\Microsoft\\Windows\\CurrentVersion\\Run"
#define CHUNK     4096

#pragma function(memset, memcpy)
void *memset(void *d, int c, size_t n) { unsigned char *p = (unsigned char *)d; while (n--) *p++ = (unsigned char)c; return d; }
void *memcpy(void *d, const void *s, size_t n) { unsigned char *p = (unsigned char *)d; const unsigned char *q = (const unsigned char *)s; while (n--) *p++ = *q++; return d; }

static HANDLE g_port = INVALID_HANDLE_VALUE;
static char   g_buf[CHUNK];
static int    g_win9x;      /* Windows 95/98/Me */
static int    g_old_nt;     /* Windows NT 3.x: no Run key, win.ini instead */

/* ---- the serial port ------------------------------------------------------ */

static int port_open(const char *name)
{
    char path[40];          /* "\\.\" and a port name of up to 31 characters */
    DCB dcb;
    COMMTIMEOUTS to;
    wsprintfA(path, "\\\\.\\%s", name);
    g_port = CreateFileA(path, GENERIC_READ | GENERIC_WRITE, 0, NULL, OPEN_EXISTING, 0, NULL);
    if (g_port == INVALID_HANDLE_VALUE) return 0;
    memset(&dcb, 0, sizeof(dcb));
    dcb.DCBlength = sizeof(dcb);
    if (GetCommState(g_port, &dcb)) {
        dcb.BaudRate = 115200;
        dcb.ByteSize = 8;
        dcb.Parity = NOPARITY;
        dcb.StopBits = ONESTOPBIT;
        dcb.fBinary = TRUE;
        dcb.fParity = FALSE;
        dcb.fOutxCtsFlow = FALSE;
        dcb.fOutxDsrFlow = FALSE;
        dcb.fDtrControl = DTR_CONTROL_ENABLE;
        dcb.fRtsControl = RTS_CONTROL_ENABLE;
        dcb.fOutX = dcb.fInX = FALSE;
        dcb.fNull = FALSE;
        dcb.fAbortOnError = FALSE;
        SetCommState(g_port, &dcb);    /* fails harmlessly on a pipe (testing) */
    }
    SetupComm(g_port, 16384, 16384);
    /* Reads return after 50 ms without data, so payload reads can time out. */
    memset(&to, 0, sizeof(to));
    to.ReadIntervalTimeout = 50;
    to.ReadTotalTimeoutConstant = 50;
    to.WriteTotalTimeoutConstant = 10000;
    SetCommTimeouts(g_port, &to);
    return 1;
}

static void port_write(const void *data, DWORD n)
{
    const char *p = (const char *)data;
    while (n) {
        DWORD done = 0;
        if (!WriteFile(g_port, p, n, &done, NULL) || !done) return;
        p += done;
        n -= done;
    }
}

static void send_line(const char *fmt, ...)
{
    char line[1028];        /* wvsprintfA writes at most 1024 characters, then '\n' */
    va_list ap;
    int n;
    va_start(ap, fmt);
    n = wvsprintfA(line, fmt, ap);
    va_end(ap);
    line[n++] = '\n';
    port_write(line, (DWORD)n);
}

/* Reads exactly n bytes; gives up after 10 s without data. */
static int port_read(void *data, DWORD n)
{
    char *p = (char *)data;
    DWORD idle = 0;
    while (n) {
        DWORD got = 0;
        if (!ReadFile(g_port, p, n, &got, NULL)) return 0;
        if (!got) {
            if ((idle += 50) >= 10000) return 0;
            continue;
        }
        idle = 0;
        p += got;
        n -= got;
    }
    return 1;
}

/* Reads a header line (without the newline). Waits as long as needed. */
static int read_line(char *line, int max)
{
    int n = 0;
    for (;;) {
        char c;
        DWORD got = 0;
        if (!ReadFile(g_port, &c, 1, &got, NULL)) return -1;
        if (!got) continue;
        if (c == '\n') break;
        if (c == '\r') continue;
        if (n < max - 1) line[n++] = c;
    }
    line[n] = 0;
    return n;
}

/* ---- parsing ---------------------------------------------------------------- */

static const char *next_word(const char *s, char *word, int max)
{
    int n = 0;
    while (*s == ' ') s++;
    while (*s && *s != ' ') { if (n < max - 1) word[n++] = *s; s++; }
    word[n] = 0;
    while (*s == ' ') s++;
    return s;
}

static DWORD to_num(const char *s)
{
    DWORD v = 0;
    while (*s >= '0' && *s <= '9') v = v * 10 + (DWORD)(*s++ - '0');
    return v;
}

static void send_error(const char *what)
{
    char msg[300];
    DWORD code = GetLastError(), n;
    n = FormatMessageA(FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS, NULL, code, 0, msg, sizeof(msg), NULL);
    while (n && (msg[n - 1] == '\r' || msg[n - 1] == '\n' || msg[n - 1] == ' ')) msg[--n] = 0;
    if (!n) wsprintfA(msg, "error %lu", code);
    send_line("ERR %.300s: %s", what, msg);
}

/* Reads and drops the payload of a refused command, so its bytes aren't
   taken for command lines. */
static void skip_payload(DWORD n)
{
    while (n) {
        DWORD k = n < CHUNK ? n : CHUNK;
        if (!port_read(g_buf, k)) return;
        n -= k;
    }
}

/* Reads a payload of n bytes into a new buffer, terminated with a zero. */
static char *read_payload(DWORD n)
{
    char *p = (char *)HeapAlloc(GetProcessHeap(), 0, n + 1);
    if (!p) return NULL;
    if (!port_read(p, n)) { HeapFree(GetProcessHeap(), 0, p); return NULL; }
    p[n] = 0;
    return p;
}

/* ---- the tray icon ------------------------------------------------------------- */

/* The icon has its own thread and window: a busy or stuck Explorer holds up
 * that thread only, never the serial port. */
#define WM_TRAY_STATE (WM_APP + 1)      /* wParam: 1 busy, 0 idle, 2 remove and quit */

typedef BOOL (WINAPI *notifyicon_fn)(DWORD, NOTIFYICONDATAA *);
static notifyicon_fn g_notify;
static HWND  g_tray;
static HICON g_icons[2];                /* idle, busy */
static int   g_tray_busy, g_tray_shown;
static UINT  g_taskbar_created;
static char  g_tip[64];                 /* the running command */

/* A 16x16 monitor; '#' is the screen, in the state's color. */
static const char *const g_art[16] = {
    "................", "................", ".kkkkkkkkkkkkkk.", ".kggggggggggggk.",
    ".kg##########gk.", ".kg##########gk.", ".kg##########gk.", ".kg##########gk.",
    ".kg##########gk.", ".kg##########gk.", ".kggggggggggggk.", ".kkkkkkkkkkkkkk.",
    "......kggk......", "....kkkkkkkk....", "................", "................" };

static HICON make_icon(DWORD color)
{
    /* An icon resource in memory: header, 16 colors, image, mask. */
    struct { BITMAPINFOHEADER h; DWORD pal[16]; BYTE image[16][8]; BYTE mask[16][4]; } ico;
    int x, y;
    memset(&ico, 0, sizeof(ico));
    ico.h.biSize = sizeof(ico.h);
    ico.h.biWidth = 16;
    ico.h.biHeight = 32;                /* image and mask */
    ico.h.biPlanes = 1;
    ico.h.biBitCount = 4;
    ico.pal[2] = 0xC0C0C0;
    ico.pal[3] = color;
    for (y = 0; y < 16; y++)
        for (x = 0; x < 16; x++) {
            char c = g_art[15 - y][x];  /* bottom-up */
            BYTE v = (BYTE)(c == 'g' ? 2 : c == '#' ? 3 : 0);
            ico.image[y][x / 2] |= (BYTE)(x & 1 ? v : v << 4);
            if (c == '.') ico.mask[y][x / 8] |= (BYTE)(0x80 >> (x & 7));
        }
    return CreateIconFromResource((BYTE *)&ico, sizeof(ico), TRUE, 0x00030000);
}

static void tray_update(DWORD what)
{
    NOTIFYICONDATAA d;
    memset(&d, 0, sizeof(d));
    d.cbSize = NOTIFYICONDATAA_V1_SIZE; /* the size Windows 95 and NT 4.0 know */
    d.hWnd = g_tray;
    d.uID = 1;
    d.uFlags = NIF_ICON | NIF_TIP;
    d.hIcon = g_icons[g_tray_busy];
    lstrcpyA(d.szTip, "LabAgent: ");
    lstrcpynA(d.szTip + 10, g_tray_busy ? g_tip : "Ready", 64 - 10);
    if (what == NIM_DELETE) { g_notify(NIM_DELETE, &d); return; }
    if (g_tray_shown && g_notify(NIM_MODIFY, &d)) return;
    g_tray_shown = g_notify(NIM_ADD, &d);
    /* Early in a logon there is no taskbar yet: try again later. */
    if (!g_tray_shown) SetTimer(g_tray, 1, 3000, NULL);
}

static LRESULT CALLBACK tray_proc(HWND w, UINT msg, WPARAM wp, LPARAM lp)
{
    if (msg == WM_TRAY_STATE) {
        if (wp == 2) { tray_update(NIM_DELETE); PostQuitMessage(0); }
        else { g_tray_busy = (int)wp; tray_update(NIM_MODIFY); }
        return 0;
    }
    if (msg == WM_TIMER) { KillTimer(w, 1); tray_update(NIM_MODIFY); return 0; }
    /* Explorer (re)started. */
    if (g_taskbar_created && msg == g_taskbar_created) { g_tray_shown = 0; tray_update(NIM_ADD); return 0; }
    return DefWindowProcA(w, msg, wp, lp);
}

static DWORD WINAPI tray_thread(void *ready)
{
    WNDCLASSA c;
    MSG m;
    memset(&c, 0, sizeof(c));
    c.lpfnWndProc = tray_proc;
    c.hInstance = GetModuleHandleA(NULL);
    c.lpszClassName = "labagent";
    RegisterClassA(&c);
    g_taskbar_created = RegisterWindowMessageA("TaskbarCreated");
    g_icons[0] = make_icon(0x00C000);
    g_icons[1] = make_icon(0xFFB000);
    g_tray = CreateWindowA("labagent", "LabAgent", WS_POPUP, 0, 0, 0, 0, NULL, NULL, c.hInstance, NULL);
    SetEvent((HANDLE)ready);
    if (!g_tray) return 1;
    tray_update(NIM_ADD);
    while (GetMessageA(&m, NULL, 0, 0) > 0) DispatchMessageA(&m);
    return 0;
}

static HANDLE tray_start(void)
{
    HMODULE shell;
    HANDLE ready, thread;
    DWORD id;
    if (g_old_nt || !(shell = LoadLibraryA("shell32.dll"))) return NULL;
    if (!(g_notify = (notifyicon_fn)(void *)GetProcAddress(shell, "Shell_NotifyIconA"))) return NULL;
    if (!(ready = CreateEventA(NULL, TRUE, FALSE, NULL))) return NULL;
    thread = CreateThread(NULL, 0, tray_thread, ready, 0, &id);
    if (thread) WaitForSingleObject(ready, 5000);
    return thread;                      /* the event stays open: the thread may still set it */
}

/* The command that runs now, or NULL when it's done. */
static void tray_state(const char *cmd)
{
    if (cmd) lstrcpynA(g_tip, cmd, sizeof(g_tip));
    if (g_tray) PostMessageA(g_tray, WM_TRAY_STATE, cmd != NULL, 0);
}

static void tray_stop(HANDLE thread)
{
    if (!thread) return;
    if (g_tray) PostMessageA(g_tray, WM_TRAY_STATE, 2, 0);
    WaitForSingleObject(thread, 2000);
}

/* ---- commands ----------------------------------------------------------------- */

static void cmd_ping(void)
{
    /* GetVersionExA is missing on Windows NT 3.1: look it up. */
    typedef BOOL (WINAPI *getversionex_fn)(OSVERSIONINFOA *);
    getversionex_fn gvx = (getversionex_fn)(void *)GetProcAddress(GetModuleHandleA("kernel32.dll"), "GetVersionExA");
    OSVERSIONINFOA v;
    memset(&v, 0, sizeof(v));
    v.dwOSVersionInfoSize = sizeof(v);
    if (gvx && gvx(&v)) {
        const char *platform = v.dwPlatformId == VER_PLATFORM_WIN32_NT ? "NT" :
                               v.dwPlatformId == VER_PLATFORM_WIN32_WINDOWS ? "9x" : "Win32s";
        send_line("OK LabAgent 1.0 %s %lu.%lu.%lu", platform, v.dwMajorVersion, v.dwMinorVersion, v.dwBuildNumber & 0xFFFF);
    } else {
#pragma warning(suppress: 4996)
        DWORD ver = GetVersion();
        send_line("OK LabAgent 1.0 %s %lu.%lu.%lu", (ver & 0x80000000) ? "9x" : "NT", ver & 0xFF, (ver >> 8) & 0xFF, (ver >> 16) & 0x7FFF);
    }
}

/* Runs a command with its output going to a temporary file, and streams the
 * file to the host while it runs. */
typedef HANDLE (WINAPI *CreateJobObjectA_t)(LPSECURITY_ATTRIBUTES, LPCSTR);
typedef BOOL (WINAPI *AssignProcessToJobObject_t)(HANDLE, HANDLE);
typedef BOOL (WINAPI *TerminateJobObject_t)(HANDLE, UINT);

/* A job object for a new process, so a timeout can end it with everything it
 * started. Job objects came with Windows 2000: on older systems, NULL. */
static HANDLE job_create(void)
{
    HMODULE k = GetModuleHandleA("kernel32.dll");
    CreateJobObjectA_t create = k ? (CreateJobObjectA_t)GetProcAddress(k, "CreateJobObjectA") : NULL;
    return create ? create(NULL, NULL) : NULL;
}

static int job_assign(HANDLE job, HANDLE process)
{
    AssignProcessToJobObject_t assign = (AssignProcessToJobObject_t)GetProcAddress(GetModuleHandleA("kernel32.dll"), "AssignProcessToJobObject");
    return job && assign && assign(job, process);
}

static void job_terminate(HANDLE job)
{
    TerminateJobObject_t term = (TerminateJobObject_t)GetProcAddress(GetModuleHandleA("kernel32.dll"), "TerminateJobObject");
    if (term) term(job, 1);
}

static void cmd_run(DWORD timeout, char *cmdline, int shell)
{
    char temp_dir[MAX_PATH], temp[MAX_PATH], *full = NULL;
    HANDLE job = NULL;
    int in_job = 0;
    HANDLE in = INVALID_HANDLE_VALUE;
    SECURITY_ATTRIBUTES sa;
    STARTUPINFOA si;
    PROCESS_INFORMATION pi;
    HANDLE out = INVALID_HANDLE_VALUE, rd = INVALID_HANDLE_VALUE;
    DWORD waited = 0, code = 0, r;
    int done = 0, timed_out = 0, dos_shell = shell && g_win9x;

    GetTempPathA(MAX_PATH, temp_dir);
    if (!GetTempFileNameA(temp_dir, "lab", 0, temp)) { send_error("temporary file"); return; }
    if (shell) {
        char comspec[MAX_PATH];
        if (!GetEnvironmentVariableA("COMSPEC", comspec, MAX_PATH)) lstrcpyA(comspec, g_win9x ? "command.com" : "cmd.exe");
        /* Built with lstrcat: wsprintf stops at 1024 characters. */
        full = (char *)HeapAlloc(GetProcessHeap(), 0, lstrlenA(comspec) + lstrlenA(cmdline) + lstrlenA(temp) + 16);
        if (!full) { send_line("ERR out of memory"); DeleteFileA(temp); return; }
        lstrcpyA(full, comspec);
        lstrcatA(full, " /c ");
        lstrcatA(full, cmdline);
        /* COMMAND.COM on Windows 9x is a DOS program and ignores the handles
         * passed to it: redirect its output to the file in the command. It
         * drops what goes beyond a DOS command line without a word. */
        if (dos_shell) {
            lstrcatA(full, " > ");
            lstrcatA(full, temp);
            if (lstrlenA(full) - lstrlenA(comspec) > 126) {
                send_line("ERR command too long for COMMAND.COM (about 90 characters): use a batch file");
                HeapFree(GetProcessHeap(), 0, full);
                DeleteFileA(temp);
                return;
            }
        }
        cmdline = full;
    }
    sa.nLength = sizeof(sa);
    sa.lpSecurityDescriptor = NULL;
    sa.bInheritHandle = TRUE;
    /* COMMAND.COM can't create a file that is open here: its output is read
     * when it has ended. */
    if (!dos_shell) {
        out = CreateFileA(temp, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
        rd = CreateFileA(temp, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    }
    if (!dos_shell && (out == INVALID_HANDLE_VALUE || rd == INVALID_HANDLE_VALUE)) {
        send_error("temporary file");
        if (out != INVALID_HANDLE_VALUE) CloseHandle(out);
        if (rd != INVALID_HANDLE_VALUE) CloseHandle(rd);
        DeleteFileA(temp);
        if (full) HeapFree(GetProcessHeap(), 0, full);
        return;
    }
    memset(&si, 0, sizeof(si));
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESHOWWINDOW;
    si.wShowWindow = SW_HIDE;
    if (!dos_shell) {
        si.dwFlags |= STARTF_USESTDHANDLES;
        /* An empty input: with no handle at all, xcopy quits silently and
         * cmd's <NUL fails. */
        in = CreateFileA("NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING, 0, NULL);
        si.hStdInput = in != INVALID_HANDLE_VALUE ? in : NULL;
        si.hStdOutput = out;
        si.hStdError = out;
    }
    job = job_create();
    if (!CreateProcessA(NULL, cmdline, NULL, NULL, TRUE, job ? CREATE_SUSPENDED : 0, NULL, NULL, &si, &pi)) {
        send_error("cannot start");
        if (in != INVALID_HANDLE_VALUE) CloseHandle(in);
        if (out != INVALID_HANDLE_VALUE) CloseHandle(out);
        if (rd != INVALID_HANDLE_VALUE) CloseHandle(rd);
        DeleteFileA(temp);
        if (job) CloseHandle(job);
        if (full) HeapFree(GetProcessHeap(), 0, full);
        return;
    }
    if (full) HeapFree(GetProcessHeap(), 0, full);
    if (job) {
        /* Started suspended, so it can't start anything before it is in the
         * job. Programs it starts join the job too. */
        in_job = job_assign(job, pi.hProcess);
        ResumeThread(pi.hThread);
    }
    if (in != INVALID_HANDLE_VALUE) CloseHandle(in);      /* the child has its own copies */
    if (out != INVALID_HANDLE_VALUE) CloseHandle(out);
    while (!done) {
        r = WaitForSingleObject(pi.hProcess, 200);
        if (r == WAIT_OBJECT_0) done = 1;
        else if (timeout && (waited += 200) >= timeout) {
            if (in_job) job_terminate(job);
            else TerminateProcess(pi.hProcess, 1);
            WaitForSingleObject(pi.hProcess, 2000);
            timed_out = done = 1;
        }
        if (done && dos_shell)
            rd = CreateFileA(temp, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
        while (rd != INVALID_HANDLE_VALUE) {    /* send what was written so far */
            DWORD got = 0;
            if (!ReadFile(rd, g_buf, CHUNK, &got, NULL) || !got) break;
            send_line("OUT %lu", got);
            port_write(g_buf, got);
        }
    }
    GetExitCodeProcess(pi.hProcess, &code);
    if (job) CloseHandle(job);    /* without a kill-on-close limit: programs left running keep running */
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    if (rd != INVALID_HANDLE_VALUE) CloseHandle(rd);
    DeleteFileA(temp);
    if (timed_out) send_line("TIMEOUT");
    else send_line("EXIT %lu", code);
}

static void cmd_start(char *cmdline)
{
    STARTUPINFOA si;
    PROCESS_INFORMATION pi;
    memset(&si, 0, sizeof(si));
    si.cb = sizeof(si);
    if (!CreateProcessA(NULL, cmdline, NULL, NULL, FALSE, 0, NULL, NULL, &si, &pi)) { send_error("cannot start"); return; }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    send_line("OK %lu", pi.dwProcessId);
}

static void cmd_put(DWORD n, const char *path)
{
    HANDLE f = CreateFileA(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    DWORD left = n, err = 0;
    while (left) {    /* always consume the payload, even if the file failed */
        DWORD part = left < CHUNK ? left : CHUNK, done;
        if (!port_read(g_buf, part)) { send_line("ERR payload timed out"); if (f != INVALID_HANDLE_VALUE) CloseHandle(f); return; }
        if (f != INVALID_HANDLE_VALUE && !err && (!WriteFile(f, g_buf, part, &done, NULL) || done != part)) err = GetLastError();
        left -= part;
        /* The sender waits for this before the next chunk: serial ports
           (QEMU's included) have no flow control, so sending more than the
           port's buffer at once loses bytes. */
        if (left) send_line("ACK");
    }
    if (f == INVALID_HANDLE_VALUE) { send_error(path); return; }
    CloseHandle(f);
    if (err) { SetLastError(err); send_error(path); return; }
    send_line("OK");
}

static void cmd_get(const char *path)
{
    HANDLE f = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    DWORD size, left;
    if (f == INVALID_HANDLE_VALUE) { send_error(path); return; }
    size = GetFileSize(f, NULL);
    if (size == 0xFFFFFFFF) { send_error(path); CloseHandle(f); return; }
    send_line("DATA %lu", size);
    for (left = size; left;) {
        DWORD part = left < CHUNK ? left : CHUNK, got = 0;
        if (!ReadFile(f, g_buf, part, &got, NULL) || got != part) memset(g_buf + got, 0, part - got);    /* keep the count */
        port_write(g_buf, part);
        left -= part;
    }
    CloseHandle(f);
}

static void cmd_shutdown(int reboot)
{
    HANDLE token;
    /* Windows NT needs the shutdown privilege; on Windows 9x these calls fail
     * harmlessly. */
    if (OpenProcessToken(GetCurrentProcess(), TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, &token)) {
        TOKEN_PRIVILEGES tp;
        if (LookupPrivilegeValueA(NULL, "SeShutdownPrivilege", &tp.Privileges[0].Luid)) {
            tp.PrivilegeCount = 1;
            tp.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED;
            AdjustTokenPrivileges(token, FALSE, &tp, 0, NULL, NULL);
        }
        CloseHandle(token);
    }
    send_line("OK");
    ExitWindowsEx((reboot ? EWX_REBOOT : EWX_SHUTDOWN) | EWX_FORCE, 0);
}

static void serve(void)
{
    char line[600], word[16];
    for (;;) {
        const char *rest;
        int n = read_line(line, sizeof(line));
        if (n < 0) return;
        if (n == 0) continue;
        rest = next_word(line, word, sizeof(word));
        if (!lstrcmpA(word, "PING")) cmd_ping();
        else if (!lstrcmpA(word, "RUN") || !lstrcmpA(word, "SHELL")) {
            char num[16];
            DWORD timeout, len;
            char *cmd;
            rest = next_word(rest, num, sizeof(num));
            timeout = to_num(num);
            len = to_num(rest);
            if (!len || len > 4000 || !(cmd = read_payload(len))) { skip_payload(len); send_line("ERR bad command"); continue; }
            tray_state(cmd);
            cmd_run(timeout, cmd, word[0] == 'S');
            tray_state(NULL);
            HeapFree(GetProcessHeap(), 0, cmd);
        } else if (!lstrcmpA(word, "START")) {
            DWORD len = to_num(rest);
            char *cmd;
            if (!len || len > 4000 || !(cmd = read_payload(len))) { skip_payload(len); send_line("ERR bad command"); continue; }
            cmd_start(cmd);
            HeapFree(GetProcessHeap(), 0, cmd);
        } else if (!lstrcmpA(word, "PUT")) {
            char num[16];
            rest = next_word(rest, num, sizeof(num));
            cmd_put(to_num(num), rest);
        } else if (!lstrcmpA(word, "GET")) cmd_get(rest);
        else if (!lstrcmpA(word, "SHUTDOWN")) cmd_shutdown(!lstrcmpA(rest, "reboot"));
        else if (!lstrcmpA(word, "QUIT")) { send_line("OK"); return; }
        else send_line("ERR unknown command %s", word);
    }
}

/* ---- install ------------------------------------------------------------------ */

static void say(const char *s)
{
    HANDLE h = GetStdHandle(STD_OUTPUT_HANDLE);
    DWORD done;
    if (h && h != INVALID_HANDLE_VALUE) WriteFile(h, s, (DWORD)lstrlenA(s), &done, NULL);
    else MessageBoxA(NULL, s, "LabAgent", MB_OK);
}

static int install(const char *port, int remove)
{
    char self[MAX_PATH], dest[MAX_PATH], value[MAX_PATH + 40];   /* "\"dest\" port" */
    HKEY k;
    GetWindowsDirectoryA(dest, MAX_PATH);
    lstrcatA(dest, "\\labagent.exe");
    if (g_old_nt) {
        /* Windows NT 3.x starts programs from win.ini's run= line. */
        if (remove) {
            WriteProfileStringA("windows", "run", "");
            if (!DeleteFileA(dest)) MoveFileExA(dest, NULL, MOVEFILE_DELAY_UNTIL_REBOOT);
            say("LabAgent removed.\r\n");
            return 0;
        }
        GetModuleFileNameA(NULL, self, MAX_PATH);
        if (lstrcmpiA(self, dest) != 0 && !CopyFileA(self, dest, FALSE)) { say("LabAgent: cannot copy to the Windows directory\r\n"); return 1; }
        /* Every word on that line is a program of its own: no arguments. */
        if (lstrcmpiA(port, "COM1")) { say("LabAgent: only COM1 can be used on Windows NT 3.x\r\n"); return 1; }
        lstrcpyA(value, dest);
        WriteProfileStringA("windows", "run", value);
        say("LabAgent installed: it starts with every logon (win.ini run=).\r\n");
        return 0;
    }
    if (RegCreateKeyExA(HKEY_LOCAL_MACHINE, RUN_KEY, 0, NULL, 0, KEY_WRITE, NULL, &k, NULL) != ERROR_SUCCESS) {
        say("LabAgent: cannot open the Run key (administrator needed?)\r\n");
        return 1;
    }
    if (remove) {
        RegDeleteValueA(k, "labagent");
        RegCloseKey(k);
        if (!DeleteFileA(dest)) MoveFileExA(dest, NULL, MOVEFILE_DELAY_UNTIL_REBOOT);    /* not on Windows 9x */
        say("LabAgent removed.\r\n");
        return 0;
    }
    GetModuleFileNameA(NULL, self, MAX_PATH);
    if (lstrcmpiA(self, dest) != 0 && !CopyFileA(self, dest, FALSE)) {
        RegCloseKey(k);
        say("LabAgent: cannot copy to the Windows directory\r\n");
        return 1;
    }
    wsprintfA(value, "\"%s\" %s", dest, port);
    RegSetValueExA(k, "labagent", 0, REG_SZ, (const BYTE *)value, (DWORD)lstrlenA(value) + 1);
    RegCloseKey(k);
    say("LabAgent installed: it starts with every logon.\r\n");
    return 0;
}

/* ---- entry --------------------------------------------------------------------- */

void __cdecl start(void)
{
    char *cmd = GetCommandLineA(), arg1[32], arg2[32];
    HANDLE tray;
    const char *rest;
    int tries, opened;
    char dir[MAX_PATH];
    /* Skip the program name, quoted or not. */
    if (*cmd == '"') { cmd++; while (*cmd && *cmd != '"') cmd++; if (*cmd) cmd++; }
    else while (*cmd && *cmd != ' ') cmd++;
    {
#pragma warning(suppress: 4996)    /* GetVersion: GetVersionEx is missing on NT 3.1 */
        DWORD v = GetVersion();
        g_win9x = (v & 0x80000000) != 0 && (v & 0xFF) >= 4;
        g_old_nt = !(v & 0x80000000) && (v & 0xFF) < 4;
    }
    rest = next_word(cmd, arg1, sizeof(arg1));
    next_word(rest, arg2, sizeof(arg2));

    if (!lstrcmpiA(arg1, "/install")) ExitProcess((UINT)install(arg2[0] ? arg2 : "COM1", 0));
    if (!lstrcmpiA(arg1, "/uninstall")) ExitProcess((UINT)install("", 1));
    if (!lstrcmpiA(arg1, "/?") || !lstrcmpiA(arg1, "-h")) {
        say(BANNER "\r\nusage: labagent [COMn] | /install [COMn] | /uninstall\r\n");
        ExitProcess(0);
    }
    /* Windows NT starts its serial driver as an automatic service, which may
     * be after the logon that starts this program: wait for the port. */
    /* Off the setup floppy, which gets ejected, and no "no disk" boxes that
     * wait for a click (programs it starts inherit both). */
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX);
    if (GetWindowsDirectoryA(dir, sizeof(dir)) >= 3) {
        dir[3] = 0;
        SetCurrentDirectoryA(dir);
    }
    for (tries = 0; !(opened = port_open(arg1[0] ? arg1 : "COM1")) && tries < 60; tries++) Sleep(1000);
    if (!opened) {
        say("LabAgent: cannot open the serial port\r\n");
        ExitProcess(1);
    }
    tray = tray_start();
    serve();
    tray_stop(tray);
    CloseHandle(g_port);
    ExitProcess(0);
}
