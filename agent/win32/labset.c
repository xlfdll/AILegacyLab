/*
 * labset - changes guest settings that otherwise take a dialog: the display
 * mode and the sound volume. Run it through labagent (which runs in the
 * logged-on desktop). Built without the C runtime, like labagent.
 *
 *   labset display WIDTH HEIGHT [BITS]   set and save the display mode
 *   labset volume PERCENT                set the speaker (master), wave and
 *                                        synth volumes of every mixer
 *
 * Exit code: 0 done, 1 failed, 2 usage.
 */
#include <windows.h>
#include <mmsystem.h>

#define BANNER "labset - Change Display and Sound Settings Inside a Guest\r\nVersion 1.0\r\n(C) 2026 Xlfdll Workstation\r\n"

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
    zero(&dm, sizeof(dm));
    dm.dmSize = sizeof(dm);
    dm.dmPelsWidth = (DWORD)w;
    dm.dmPelsHeight = (DWORD)h;
    dm.dmFields = DM_PELSWIDTH | DM_PELSHEIGHT;
    if (bits) {
        dm.dmBitsPerPel = (DWORD)bits;
        dm.dmFields |= DM_BITSPERPEL;
    }
    r = ChangeDisplaySettingsA(&dm, CDS_TEST);
    if (r == DISP_CHANGE_SUCCESSFUL)
        r = ChangeDisplaySettingsA(&dm, CDS_UPDATEREGISTRY);
    if (r != DISP_CHANGE_SUCCESSFUL && r != DISP_CHANGE_RESTART) {
        wsprintfA(msg, "labset: the display driver refused the mode (%ld)\r\n", r);
        out(msg);
        return 1;
    }
    if (r == DISP_CHANGE_RESTART)
        out("labset: saved; Windows applies it after a restart\r\n");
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
        out("labset: no mixer volume control found\r\n");
        return 1;
    }
    wsprintfA(msg, "labset: %d volume controls set\r\n", changed);
    out(msg);
    return 0;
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

usage:
    out(BANNER "\r\nUsage: labset display WIDTH HEIGHT [BITS]\r\n       labset volume PERCENT\r\n");
    return 2;
}

void start(void)
{
    ExitProcess((UINT)run());
}
