/*
 * labclick - moves the mouse inside a guest and clicks, for dialogs and
 * balloons that the keyboard can't reach. Run it through labagent (which
 * runs in the logged-on desktop). Built without the C runtime, like labagent.
 *
 *   labclick X Y [left|right|double|move]
 *
 * X and Y are screen pixels, as in a labctl screenshot.
 * Exit code: 0 done, 1 failed, 2 usage.
 */
#include <windows.h>

#define BANNER "LabClick - Click the Mouse Inside a Guest\r\nVersion 1.0\r\n(C) 2026 Xlfdll Workstation\r\n"

static void out(const char *s)
{
    DWORD n;
    WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), s, (DWORD)lstrlenA(s), &n, NULL);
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

static void press(DWORD down, DWORD up)
{
    mouse_event(down, 0, 0, 0, 0);
    Sleep(50);
    mouse_event(up, 0, 0, 0, 0);
}

static int run(void)
{
    char word[64], how[16];
    const char *p = GetCommandLineA();
    int x, y;

    p = next_word(p, word, sizeof(word));           /* the program name */
    p = next_word(p, word, sizeof(word));
    if (!parse_int(word, &x))
        goto usage;
    p = next_word(p, word, sizeof(word));
    if (!parse_int(word, &y))
        goto usage;
    next_word(p, how, sizeof(how));

    if (!SetCursorPos(x, y)) {
        out("LabClick: can't move the mouse (no interactive desktop?)\r\n");
        return 1;
    }
    Sleep(100);
    if (!how[0] || !lstrcmpiA(how, "left"))
        press(MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP);
    else if (!lstrcmpiA(how, "right"))
        press(MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP);
    else if (!lstrcmpiA(how, "double")) {
        press(MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP);
        Sleep(80);
        press(MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP);
    } else if (lstrcmpiA(how, "move"))
        goto usage;
    return 0;

usage:
    out(BANNER "\r\nUsage: labclick X Y [left|right|double|move]\r\n");
    return 2;
}

void start(void)
{
    ExitProcess((UINT)run());
}
