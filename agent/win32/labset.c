/*
 * labset - changes guest settings that otherwise take a dialog: the display
 * mode, the sound volume, the computer name, the workgroup and automatic logon.
 * Run it through LabAgent (which runs in the logged-on desktop). Built without
 * the C runtime, like LabAgent.
 *
 *   labset display WIDTH HEIGHT [BITS]   set and save the display mode
 *   labset volume PERCENT                set the speaker (master), wave and
 *                                        synth volumes of every mixer
 *   labset name NAME                     set the computer name (after a restart)
 *   labset workgroup NAME                set the workgroup (after a restart)
 *   labset autologon USER                Windows NT: log USER on automatically
 *                                        (blank password), at every start
 *   labset info                          show the name and workgroup, as saved
 *
 * Exit code: 0 done, 1 failed, 2 usage.
 */
#include <windows.h>
#include <mmsystem.h>

#define BANNER "LabSet - Change Display, Sound, Name and Logon Settings Inside a Guest\r\nVersion 1.0\r\n(C) 2026 Xlfdll Workstation\r\n"

static void out(const char *s)
{
    DWORD n;
    WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), s, (DWORD)lstrlenA(s), &n, NULL);
}

/* No C runtime: the compiler still emits memset for zeroing loops. */
#pragma function(memset)
void *memset(void *d, int c, size_t n) { unsigned char *p = (unsigned char *)d; while (n--) *p++ = (unsigned char)c; return d; }

static void zero(void *p, int n)
{
    memset(p, 0, (size_t)n);
}

/* Returns the next space-separated word of the command line. */
static const char *next_word(const char *p, char *word, int size)
{
    int n = 0, quoted = 0;
    while (*p == ' ' || *p == '\t')
        p++;
    while (*p && (quoted || (*p != ' ' && *p != '\t'))) {
        if (*p == '"')
            quoted = !quoted;
        else if (n < size - 1)
            word[n++] = *p;
        p++;
    }
    word[n] = 0;
    return p;
}

static int parse_int(const char *s, int *v)
{
    int n = 0;
    if (!*s)
        return 0;
    for (; *s; s++) {
        if (*s < '0' || *s > '9' || n > 100000)
            return 0;
        n = n * 10 + (*s - '0');
    }
    *v = n;
    return 1;
}

static int set_display(int w, int h, int bits)
{
    DEVMODEA dm;
    LONG r;
    char msg[96];
    /* Looked up, so that LabSet also starts where it doesn't exist. */
    typedef LONG (WINAPI *ChangeFn)(DEVMODEA *, DWORD);
    ChangeFn change = (ChangeFn)GetProcAddress(GetModuleHandleA("user32.dll"), "ChangeDisplaySettingsA");
    if (!change) {
        out("LabSet: this Windows changes the display mode only in Control Panel\r\n");
        return 1;
    }
    zero(&dm, sizeof(dm));
    dm.dmSize = sizeof(dm);
    dm.dmPelsWidth = (DWORD)w;
    dm.dmPelsHeight = (DWORD)h;
    dm.dmFields = DM_PELSWIDTH | DM_PELSHEIGHT;
    if (bits) {
        dm.dmBitsPerPel = (DWORD)bits;
        dm.dmFields |= DM_BITSPERPEL;
    }
    r = change(&dm, CDS_TEST);
    if (r == DISP_CHANGE_SUCCESSFUL)
        r = change(&dm, CDS_UPDATEREGISTRY);
    if (r != DISP_CHANGE_SUCCESSFUL && r != DISP_CHANGE_RESTART) {
        wsprintfA(msg, "LabSet: the display driver refused the mode (%ld)\r\n", r);
        out(msg);
        return 1;
    }
    if (r == DISP_CHANGE_RESTART)
        out("LabSet: saved; Windows applies it after a restart\r\n");
    return 0;
}

/* Sets the volume control of one mixer line, if it has one. */
static int set_line_volume(HMIXEROBJ mix, DWORD line_id, int percent)
{
    MIXERLINECONTROLSA lc;
    MIXERCONTROLA ctl;
    MIXERCONTROLDETAILS d;
    MIXERCONTROLDETAILS_UNSIGNED v;
    zero(&lc, sizeof(lc));
    zero(&ctl, sizeof(ctl));
    lc.cbStruct = sizeof(lc);
    lc.dwLineID = line_id;
    lc.dwControlType = MIXERCONTROL_CONTROLTYPE_VOLUME;
    lc.cControls = 1;
    lc.cbmxctrl = sizeof(ctl);
    lc.pamxctrl = &ctl;
    if (mixerGetLineControlsA(mix, &lc, MIXER_GETLINECONTROLSF_ONEBYTYPE) != MMSYSERR_NOERROR)
        return 0;
    v.dwValue = ctl.Bounds.dwMinimum + (DWORD)(((ctl.Bounds.dwMaximum - ctl.Bounds.dwMinimum) / 100) * (DWORD)percent);
    if (percent == 100)
        v.dwValue = ctl.Bounds.dwMaximum;
    zero(&d, sizeof(d));
    d.cbStruct = sizeof(d);
    d.dwControlID = ctl.dwControlID;
    d.cChannels = 1;    /* one value for every channel */
    d.cbDetails = sizeof(v);
    d.paDetails = &v;
    return mixerSetControlDetails(mix, &d, MIXER_SETCONTROLDETAILSF_VALUE) == MMSYSERR_NOERROR;
}

static int set_volume(int percent)
{
    UINT dev, count = mixerGetNumDevs();
    int changed = 0;
    char msg[64];
    for (dev = 0; dev < count; dev++) {
        HMIXEROBJ mix = (HMIXEROBJ)(UINT_PTR)dev;
        MIXERLINEA dst;
        DWORD src;
        zero(&dst, sizeof(dst));
        dst.cbStruct = sizeof(dst);
        dst.dwComponentType = MIXERLINE_COMPONENTTYPE_DST_SPEAKERS;
        if (mixerGetLineInfoA(mix, &dst, MIXER_OBJECTF_MIXER | MIXER_GETLINEINFOF_COMPONENTTYPE) != MMSYSERR_NOERROR)
            continue;
        changed += set_line_volume((HMIXEROBJ)(UINT_PTR)dev, dst.dwLineID, percent);
        for (src = 0; src < dst.cConnections; src++) {
            MIXERLINEA line;
            zero(&line, sizeof(line));
            line.cbStruct = sizeof(line);
            line.dwDestination = dst.dwDestination;
            line.dwSource = src;
            if (mixerGetLineInfoA(mix, &line, MIXER_OBJECTF_MIXER | MIXER_GETLINEINFOF_SOURCE) != MMSYSERR_NOERROR)
                continue;
            if (line.dwComponentType == MIXERLINE_COMPONENTTYPE_SRC_WAVEOUT ||
                line.dwComponentType == MIXERLINE_COMPONENTTYPE_SRC_SYNTHESIZER)
                changed += set_line_volume(mix, line.dwLineID, percent);
        }
    }
    if (!changed) {
        out("LabSet: no mixer volume control found\r\n");
        return 1;
    }
    wsprintfA(msg, "LabSet: %d volume controls set\r\n", changed);
    out(msg);
    return 0;
}

/* ---- computer name and workgroup ---- */

/* Windows 9x keeps the network names in the registry (the key exists once
 * networking is installed); the NT family has the workgroup in the LSA. */
static const char net9x[] = "SYSTEM\\CurrentControlSet\\Services\\VxD\\VNETSUP";

static int is_win9x(void)
{
#pragma warning(suppress: 4996)    /* GetVersion: "deprecated", but exists everywhere */
    return (GetVersion() & 0x80000000) != 0;
}

static int net9x_value(const char *value, char *read, DWORD size, const char *write)
{
    HKEY key;
    DWORD type;
    LONG r;
    if (RegOpenKeyExA(HKEY_LOCAL_MACHINE, net9x, 0, KEY_ALL_ACCESS, &key) != ERROR_SUCCESS)
        return 0;
    if (write)
        r = RegSetValueExA(key, value, 0, REG_SZ, (const BYTE *)write, (DWORD)lstrlenA(write) + 1);
    else {
        zero(read, (int)size);
        size--;
        r = RegQueryValueExA(key, value, NULL, &type, (BYTE *)read, &size);
    }
    RegCloseKey(key);
    return r == ERROR_SUCCESS;
}

typedef struct { USHORT Length, MaximumLength; WCHAR *Buffer; } USTR;
typedef struct { ULONG Length; HANDLE Root; void *Name; ULONG Attributes; void *Sd, *Qos; } OBJATTR;
typedef struct { USTR Name; PSID Sid; } PRIMARY_DOMAIN;
#define PRIMARY_DOMAIN_CLASS 3
#define LSA_VIEW 0x00000001
#define LSA_TRUST_ADMIN 0x00000008

typedef LONG (WINAPI *LsaOpenFn)(void *, OBJATTR *, ACCESS_MASK, HANDLE *);
typedef LONG (WINAPI *LsaQueryFn)(HANDLE, int, void **);
typedef LONG (WINAPI *LsaSetFn)(HANDLE, int, void *);
typedef LONG (WINAPI *LsaFreeFn)(void *);
typedef LONG (WINAPI *LsaCloseFn)(HANDLE);

static FARPROC advapi(const char *name)
{
    return GetProcAddress(GetModuleHandleA("advapi32.dll"), name);
}

static HANDLE open_lsa(ACCESS_MASK access)
{
    LsaOpenFn fn = (LsaOpenFn)advapi("LsaOpenPolicy");
    OBJATTR oa;
    HANDLE h = NULL;
    zero(&oa, sizeof(oa));
    oa.Length = sizeof(oa);
    if (!fn || fn(NULL, &oa, access, &h) < 0)
        return NULL;
    return h;
}

/* Reads the workgroup (or domain) name; returns 0 on failure. *is_domain
 * tells whether the machine is a member of a domain. */
static int get_workgroup(char *name, int size, int *is_domain)
{
    LsaQueryFn query = (LsaQueryFn)advapi("LsaQueryInformationPolicy");
    LsaFreeFn release = (LsaFreeFn)advapi("LsaFreeMemory");
    LsaCloseFn done = (LsaCloseFn)advapi("LsaClose");
    PRIMARY_DOMAIN *d = NULL;
    HANDLE h;
    int n = 0;
    if (is_win9x())
        return net9x_value("Workgroup", name, (DWORD)size, NULL);
    h = open_lsa(LSA_VIEW);
    if (!h)
        return 0;
    if (query(h, PRIMARY_DOMAIN_CLASS, (void **)&d) >= 0 && d) {
        if (d->Name.Length)
            n = WideCharToMultiByte(CP_ACP, 0, d->Name.Buffer, d->Name.Length / 2, name, size - 1, NULL, NULL);
        name[n] = 0;
        *is_domain = d->Sid != NULL;
        release(d);
        n = 1;
    }
    done(h);
    return n;
}

static int set_workgroup(const char *name)
{
    LsaSetFn set = (LsaSetFn)advapi("LsaSetInformationPolicy");
    LsaCloseFn done = (LsaCloseFn)advapi("LsaClose");
    PRIMARY_DOMAIN d;
    WCHAR w[32];
    char old[64], msg[96];
    int n, member = 0;
    LONG r;
    HANDLE h;
    if (is_win9x()) {
        if (net9x_value("Workgroup", NULL, 0, name))
            return 0;
        out("LabSet: networking isn't installed, so there is no workgroup\r\n");
        return 1;
    }
    if (get_workgroup(old, sizeof(old), &member) && member) {
        out("LabSet: this machine is in a domain; not changed\r\n");
        return 1;
    }
    h = open_lsa(LSA_VIEW | LSA_TRUST_ADMIN);
    if (!h || !set) {
        out("LabSet: can't open the security policy\r\n");
        return 1;
    }
    n = MultiByteToWideChar(CP_ACP, 0, name, -1, w, 32);
    d.Name.Buffer = w;
    d.Name.Length = (USHORT)((n - 1) * 2);
    d.Name.MaximumLength = (USHORT)(n * 2);
    d.Sid = NULL;                                   /* no domain SID: a workgroup */
    r = set(h, PRIMARY_DOMAIN_CLASS, &d);
    done(h);
    if (r < 0) {
        wsprintfA(msg, "LabSet: the workgroup was refused (0x%08lX)\r\n", r);
        out(msg);
        return 1;
    }
    return 0;
}

/* Automatic logon names the computer as the logon domain: keep it matching. */
static void rename_logon_domain(HKEY key, const char *value, const char *old, const char *name)
{
    char data[64];
    DWORD type, size = sizeof(data) - 1;
    zero(data, sizeof(data));
    if (RegQueryValueExA(key, value, NULL, &type, (BYTE *)data, &size) == ERROR_SUCCESS && type == REG_SZ &&
        !lstrcmpiA(data, old))
        RegSetValueExA(key, value, 0, REG_SZ, (const BYTE *)name, (DWORD)lstrlenA(name) + 1);
}

/* The name saved for the next start (GetComputerName gives the current one). */
static int saved_name(char *name, DWORD size)
{
    HKEY key;
    DWORD type;
    LONG r;
    zero(name, (int)size);
    size--;
    if (RegOpenKeyExA(HKEY_LOCAL_MACHINE, "SYSTEM\\CurrentControlSet\\Control\\ComputerName\\ComputerName", 0,
                      KEY_READ, &key) != ERROR_SUCCESS)
        return 0;
    r = RegQueryValueExA(key, "ComputerName", NULL, &type, (BYTE *)name, &size);
    RegCloseKey(key);
    return r == ERROR_SUCCESS;
}

static int set_name(const char *name)
{
    typedef BOOL (WINAPI *SetNameExFn)(int, LPCSTR);
    static const char winlogon[] = "SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon";
    static const char tcpip[] = "SYSTEM\\CurrentControlSet\\Services\\Tcpip\\Parameters";
    SetNameExFn set_ex = (SetNameExFn)GetProcAddress(GetModuleHandleA("kernel32.dll"), "SetComputerNameExA");
    char old[64], msg[96];
    HKEY key;
    BOOL ok;
    if (!saved_name(old, sizeof(old)))
        old[0] = 0;
    ok = set_ex ? set_ex(5 /* ComputerNamePhysicalDnsHostname */, name) : SetComputerNameA(name);
    if (!ok) {
        wsprintfA(msg, "LabSet: the name was refused (error %lu)\r\n", GetLastError());
        out(msg);
        return 1;
    }
    if (is_win9x()) {
        net9x_value("ComputerName", NULL, 0, name);
        return 0;
    }
    if (!set_ex && RegOpenKeyExA(HKEY_LOCAL_MACHINE, tcpip, 0, KEY_ALL_ACCESS, &key) == ERROR_SUCCESS) {
        RegSetValueExA(key, "Hostname", 0, REG_SZ, (const BYTE *)name, (DWORD)lstrlenA(name) + 1);
        RegCloseKey(key);
    }
    /* 0x100 (KEY_WOW64_64KEY): on 64-bit Windows, the real key, not the 32-bit programs' copy */
    if (old[0] && (RegOpenKeyExA(HKEY_LOCAL_MACHINE, winlogon, 0, KEY_READ | KEY_WRITE | 0x100, &key) == ERROR_SUCCESS ||
                   RegOpenKeyExA(HKEY_LOCAL_MACHINE, winlogon, 0, KEY_READ | KEY_WRITE, &key) == ERROR_SUCCESS)) {
        rename_logon_domain(key, "DefaultDomainName", old, name);
        rename_logon_domain(key, "AltDefaultDomainName", old, name);
        RegCloseKey(key);
    }
    return 0;
}

/* Windows NT takes a blank password for none and turns automatic logon off
 * after each one, so this also runs again at every logon: from win.ini's
 * load= line on NT 3.x, from the Run key on later versions. */
static int set_autologon(const char *user)
{
    HKEY key;
    char name[64], self[MAX_PATH], line[MAX_PATH + 48];
    LONG r;
#pragma warning(suppress: 4996)
    int old_nt = LOBYTE(LOWORD(GetVersion())) < 4;
    if (is_win9x()) {
        out("LabSet: autologon is for Windows NT\r\n");
        return 1;
    }
    if (RegOpenKeyExA(HKEY_LOCAL_MACHINE, "SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon", 0,
                      KEY_READ | KEY_WRITE, &key) != ERROR_SUCCESS) {
        out("LabSet: can't open the Winlogon key (administrator needed?)\r\n");
        return 1;
    }
    r = RegSetValueExA(key, "AutoAdminLogon", 0, REG_SZ, (const BYTE *)"1", 2);
    r |= RegSetValueExA(key, "DefaultUserName", 0, REG_SZ, (const BYTE *)user, (DWORD)lstrlenA(user) + 1);
    r |= RegSetValueExA(key, "DefaultPassword", 0, REG_SZ, (const BYTE *)"", 1);
    if (saved_name(name, sizeof(name)))
        r |= RegSetValueExA(key, "DefaultDomainName", 0, REG_SZ, (const BYTE *)name, (DWORD)lstrlenA(name) + 1);
    RegCloseKey(key);
    GetModuleFileNameA(NULL, self, MAX_PATH);
    wsprintfA(line, "%s autologon %s", self, user);
    if (old_nt) {
        /* Every word on the load= line is a program of its own, so the
         * command goes into a script. */
        char script[MAX_PATH];
        DWORD n;
        HANDLE f;
        GetWindowsDirectoryA(script, MAX_PATH);
        lstrcatA(script, "\\labauto.cmd");
        f = CreateFileA(script, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
        if (f == INVALID_HANDLE_VALUE)
            r = 1;
        else {
            r |= !WriteFile(f, "@", 1, &n, NULL);
            r |= !WriteFile(f, line, (DWORD)lstrlenA(line), &n, NULL);
            r |= !WriteFile(f, "\r\n", 2, &n, NULL);
            CloseHandle(f);
        }
        r |= !WriteProfileStringA("windows", "load", script);
    }
    else if (RegCreateKeyExA(HKEY_LOCAL_MACHINE, "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run", 0, NULL, 0,
                             KEY_WRITE, NULL, &key, NULL) == ERROR_SUCCESS) {
        r |= RegSetValueExA(key, "labautologon", 0, REG_SZ, (const BYTE *)line, (DWORD)lstrlenA(line) + 1);
        RegCloseKey(key);
    } else
        r = 1;
    if (r)
        out("LabSet: couldn't save all settings\r\n");
    return r != 0;
}

static int show_info(void)
{
    char name[64], group[64], msg[192];
    int member = 0;
    if (!saved_name(name, sizeof(name)))
        lstrcpyA(name, "?");
    if (!get_workgroup(group, sizeof(group), &member))
        lstrcpyA(group, "?");
    wsprintfA(msg, "Computer name: %s\r\n%s: %s\r\n", name, member ? "Domain" : "Workgroup", group);
    out(msg);
    return 0;
}

/* Letters, digits and hyphens, 1 to 15 characters. */
static int valid_name(const char *s)
{
    int n = lstrlenA(s);
    if (n < 1 || n > 15)
        return 0;
    for (; *s; s++)
        if (!(*s >= 'A' && *s <= 'Z') && !(*s >= 'a' && *s <= 'z') && !(*s >= '0' && *s <= '9') && *s != '-')
            return 0;
    return 1;
}

static int run(void)
{
    char word[64];
    const char *p = GetCommandLineA();
    int a, b, c = 0;

    p = next_word(p, word, sizeof(word));           /* the program name */
    p = next_word(p, word, sizeof(word));
    if (!lstrcmpiA(word, "display")) {
        p = next_word(p, word, sizeof(word));
        if (!parse_int(word, &a))
            goto usage;
        p = next_word(p, word, sizeof(word));
        if (!parse_int(word, &b))
            goto usage;
        next_word(p, word, sizeof(word));
        if (word[0] && !parse_int(word, &c))
            goto usage;
        return set_display(a, b, c);
    }
    if (!lstrcmpiA(word, "volume")) {
        next_word(p, word, sizeof(word));
        if (!parse_int(word, &a) || a > 100)
            goto usage;
        return set_volume(a);
    }
    if (!lstrcmpiA(word, "name") || !lstrcmpiA(word, "workgroup")) {
        a = !lstrcmpiA(word, "name");
        next_word(p, word, sizeof(word));
        if (!valid_name(word))
            goto usage;
        CharUpperA(word);
        return a ? set_name(word) : set_workgroup(word);
    }
    if (!lstrcmpiA(word, "autologon")) {
        next_word(p, word, sizeof(word));
        if (!word[0])
            goto usage;
        return set_autologon(word);
    }
    if (!lstrcmpiA(word, "info"))
        return show_info();

usage:
    out(BANNER "\r\nUsage: labset display WIDTH HEIGHT [BITS]\r\n       labset volume PERCENT\r\n"
        "       labset name NAME\r\n       labset workgroup NAME\r\n       labset autologon USER\r\n       labset info\r\n"
        "NAME: letters, digits and hyphens, at most 15. Restart to apply it.\r\n");
    return 2;
}

void start(void)
{
    ExitProcess((UINT)run());
}
