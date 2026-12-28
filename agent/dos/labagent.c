/*
 * labagent - the AILegacyLab guest agent for MS-DOS (5.0 and later).
 *
 * It does what labctl on the host asks, over COM1, with the protocol of the
 * Windows agent (agent/win32/labagent.c). DOS runs one program at a time, so
 * this is an ordinary program, started at the end of AUTOEXEC.BAT, that waits
 * for commands; Esc ends it and gives the prompt back.
 *
 * What is different here:
 *   - A command can't be interrupted: its time limit is ignored, and nothing
 *     answers until it ends.
 *   - Commands are 115 characters at most. Programs (.COM, .EXE) are started
 *     directly and return their exit code; everything else goes through
 *     COMMAND.COM, which doesn't pass exit codes on: 0.
 *   - START answers first and then runs the program on the screen; the agent
 *     is back when it ends (for example Windows: labctl launch NAME win).
 *   - Error output is captured too. Standard input is NUL.
 *
 * Build (16-bit Visual C++ 1.52): build.bat
 */

#include <conio.h>
#include <direct.h>
#include <dos.h>
#include <errno.h>
#include <fcntl.h>
#include <io.h>
#include <malloc.h>
#include <process.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys\types.h>
#include <sys\stat.h>

#define BANNER "LabAgent - Run Commands for the AI Legacy Lab Inside a Guest\n" \
               "Version 1.0\n" \
               "(C) 2026 Xlfdll Workstation\n"
#define PORT    0x3F8       /* COM1, polled: the emulated port holds back what isn't read yet */
#define CHUNK   4096        /* labctl sends files in chunks of this size, each acknowledged */
#define MAX_CMD 115         /* what fits in a DOS command line after "/F /C " */
#define OUTFILE "C:\\LABOUT.$$$"

static char buf[CHUNK];

/* ---- the serial port ---- */

static void port_open(void)
{
    outp(PORT + 1, 0);              /* no interrupts */
    outp(PORT + 3, 0x80);
    outp(PORT, 1);                  /* 115200 */
    outp(PORT + 1, 0);
    outp(PORT + 3, 3);              /* 8N1 */
    outp(PORT + 2, 7);              /* FIFO on, emptied */
    outp(PORT + 4, 3);              /* DTR, RTS */
}

static void put_byte(int c)
{
    while (!(inp(PORT + 5) & 0x20))
        ;
    outp(PORT, c);
}

static void put_bytes(const char *p, unsigned n)
{
    while (n--)
        put_byte(*p++);
}

static void reply(const char *s)
{
    put_bytes(s, strlen(s));
    put_byte('\n');
}

/* Waits for a byte; -1 when Esc is pressed and may_quit is set. */
static int get_byte(int may_quit)
{
    unsigned spins = 0;
    while (!(inp(PORT + 5) & 1)) {
        if (++spins < 20000)
            continue;
        spins = 20000;              /* idle: sleep until the next interrupt */
        if (may_quit && _kbhit() && _getch() == 27)
            return -1;
        _asm sti
        _asm hlt
    }
    return inp(PORT) & 0xFF;
}

static void get_bytes(char *p, unsigned n)
{
    while (n--)
        *p++ = (char)get_byte(0);
}

static void skip_bytes(unsigned long n)
{
    while (n--)
        get_byte(0);
}

/* ---- commands ---- */

static void __far on_hard_error(unsigned deverr, unsigned errcode, unsigned __far *devhdr)
{
    _hardresume(_HARDERR_FAIL);     /* no "Abort, Retry, Fail?" */
}

static const char *internal[] = {
    "break", "call", "cd", "chdir", "cls", "copy", "ctty", "date", "del", "dir", "echo", "erase", "exit", "for",
    "goto", "if", "lh", "loadhigh", "md", "mkdir", "path", "pause", "prompt", "rd", "rem", "ren", "rename",
    "rmdir", "set", "shift", "time", "truename", "type", "ver", "verify", "vol", NULL
};

/* Finds the program a command names, as COMMAND.COM would. Returns its
 * arguments, or NULL if the command needs COMMAND.COM. */
static const char *find_program(const char *cmd, char *program)
{
    static const char *ext[] = { ".COM", ".EXE", ".BAT", NULL };
    char name[_MAX_PATH], dir[_MAX_PATH];
    const char *args, *path = getenv("PATH"), *dot;
    int i, n, first = 1, has_dir;

    if (strpbrk(cmd, "|<>%"))
        return NULL;
    n = strcspn(cmd, " \t/");
    if (!n || n > 64)
        return NULL;
    memcpy(name, cmd, n);
    name[n] = 0;
    args = cmd + n;
    for (i = 0; internal[i]; i++)
        if (!_stricmp(name, internal[i]))
            return NULL;
    has_dir = strpbrk(name, ":\\") != NULL;
    dot = strrchr(name, '\\');
    dot = strchr(dot ? dot : name, '.');
    for (;;) {
        dir[0] = 0;
        if (!first) {                               /* the next folder of PATH */
            if (has_dir || !path || !*path)
                return NULL;
            n = strcspn(path, ";");
            if (n > 0 && n < 65) {
                memcpy(dir, path, n);
                dir[n] = 0;
                if (dir[n - 1] != '\\')
                    strcat(dir, "\\");
            }
            path += n;
            if (*path)
                path++;
        }
        first = 0;
        strcat(dir, name);
        for (i = 0; ext[i]; i++) {
            strcpy(program, dir);
            if (!dot)
                strcat(program, ext[i]);
            else if (_stricmp(dot, ext[i]))
                continue;
            if (!_access(program, 0))
                return i == 2 ? NULL : args;
        }
    }
}

static int run_program(const char *cmd)
{
    char program[_MAX_PATH], line[MAX_CMD + 12];
    const char *args = find_program(cmd, program);
    const char *shell = getenv("COMSPEC");
    if (args)
        return _spawnl(_P_WAIT, program, program, args, NULL);
    /* /F: errors such as an empty drive fail instead of asking (unseen). */
    sprintf(line, "/F /C %s", cmd);
    return _spawnl(_P_WAIT, shell ? shell : "C:\\COMMAND.COM", "COMMAND", line, NULL) == -1 ? -1 : 0;
}

static void send_file(int f, const char *header, unsigned long size)
{
    char line[32];
    unsigned n;
    if (header) {
        sprintf(line, "%s %lu", header, size);
        reply(line);
    }
    while ((n = _read(f, buf, CHUNK)) != 0 && n != (unsigned)-1) {
        if (!header) {
            sprintf(line, "OUT %u", n);
            reply(line);
        }
        put_bytes(buf, n);
        if (header)
            size -= n;
    }
    while (header && size--)            /* a read error: keep to the promised size */
        put_byte(0);
}

/* Runs a command; with capture, its output goes to the host. The current
 * drive and folder are kept. */
static void run(const char *cmd, int capture)
{
    char dir[_MAX_PATH], line[48];
    int out = -1, nul = -1, old0, old1, old2, code, error;

    _getcwd(dir, sizeof(dir));
    if (capture) {
        out = _open(OUTFILE, _O_CREAT | _O_TRUNC | _O_RDWR | _O_BINARY, _S_IREAD | _S_IWRITE);
        nul = _open("NUL", _O_RDONLY);
        if (out == -1 || nul == -1) {
            if (out != -1)
                _close(out);
            reply("ERR cannot create the output file");
            return;
        }
        fflush(stdout);
        old0 = _dup(0);
        old1 = _dup(1);
        old2 = _dup(2);
        _dup2(nul, 0);
        _dup2(out, 1);
        _dup2(out, 2);
        _close(nul);
        _close(out);
    }
    code = run_program(cmd);
    error = errno;
    if (capture) {
        _dup2(old0, 0);
        _dup2(old1, 1);
        _dup2(old2, 2);
        _close(old0);
        _close(old1);
        _close(old2);
    }
    if (dir[0] && dir[1] == ':') {
        _chdrive((dir[0] & 0xDF) - 'A' + 1);
        _chdir(dir);
    }
    port_open();                        /* the program may have used the port */
    if (!capture)
        return;
    out = _open(OUTFILE, _O_RDONLY | _O_BINARY);
    if (out != -1) {
        send_file(out, NULL, 0);
        _close(out);
        _unlink(OUTFILE);
    }
    if (code == -1 && error)
        sprintf(line, "ERR cannot start the program (error %d)", error);
    else
        sprintf(line, "EXIT %d", code & 0xFF);
    reply(line);
}

static void put_file(unsigned long size, const char *path)
{
    int f = _open(path, _O_CREAT | _O_TRUNC | _O_WRONLY | _O_BINARY, _S_IREAD | _S_IWRITE);
    do {
        unsigned n = size > CHUNK ? CHUNK : (unsigned)size;
        get_bytes(buf, n);
        size -= n;
        if (f == -1 || (n && _write(f, buf, n) != (int)n)) {
            if (f != -1)
                _close(f);
            reply(f == -1 ? "ERR cannot create the file" : "ERR cannot write the file (disk full?)");
            return;
        }
        if (size)
            reply("ACK");
    } while (size);
    reply(_close(f) ? "ERR cannot close the file" : "OK");
}

static void get_file(const char *path)
{
    int f = _open(path, _O_RDONLY | _O_BINARY);
    if (f == -1) {
        reply("ERR cannot open the file");
        return;
    }
    send_file(f, "DATA", (unsigned long)_filelength(f));
    _close(f);
}

/* Writes SMARTDRV's cache and DOS's buffers to the disk. */
static void flush_disks(void)
{
    union _REGS r;
    r.x.ax = 0x4A10;                    /* SMARTDRV: commit the cache */
    r.x.bx = 1;
    _int86(0x2F, &r, &r);
    r.h.ah = 0x0D;                      /* DOS: disk reset */
    _intdos(&r, &r);
}

static void shut_down(int reboot)
{
    flush_disks();
    reply("OK");
    if (reboot) {
        *(unsigned __far *)0x00400072L = 0x1234;    /* no memory test */
        outp(0x64, 0xFE);                           /* the keyboard controller resets the PC */
    } else {
        _asm {                          ; APM: power off
            mov ax, 5301h
            xor bx, bx
            int 15h
            mov ax, 530Eh
            xor bx, bx
            mov cx, 102h
            int 15h
            mov ax, 5307h
            mov bx, 1
            mov cx, 3
            int 15h
        }
    }
    printf("\nIt is now safe to turn off your computer.\n");
    for (;;)
        _asm hlt
}

static void ready(void)
{
    printf("LabAgent is waiting for commands on COM1. Press Esc for the DOS prompt.\n");
}

int main(int argc, char **argv)
{
    static char line[300], cmd[MAX_CMD + 1];
    char *word, *rest;
    unsigned long n;
    int c, len;

    if (argc > 1) {
        printf(BANNER "\nUsage: labagent     Serve on COM1 until Esc is pressed.\n");
        return 2;
    }
    signal(SIGINT, SIG_IGN);
    _harderr(on_hard_error);
    port_open();
    ready();
    for (;;) {
        for (len = 0; (c = get_byte(len == 0)) != '\n'; ) {
            if (c == -1)
                return 0;
            if (c != '\r' && len < sizeof(line) - 1)
                line[len++] = (char)c;
        }
        line[len] = 0;
        word = strtok(line, " ");
        if (!word)
            continue;
        rest = strtok(NULL, "");
        if (!rest)
            rest = "";
        if (!strcmp(word, "PING")) {
            sprintf(cmd, "OK LabAgent 1.0 DOS %d.%02d", _osmajor, _osminor);
            reply(cmd);
        } else if (!strcmp(word, "RUN") || !strcmp(word, "SHELL") || !strcmp(word, "START")) {
            if (word[1] != 'T') {                       /* the time limit: not possible here */
                rest = strchr(rest, ' ');
                if (!rest)
                    rest = "";
            }
            n = strtoul(rest, NULL, 10);
            if (!n || n > MAX_CMD) {
                skip_bytes(n);
                reply(n ? "ERR DOS takes commands of up to 115 characters" : "ERR bad command");
                continue;
            }
            get_bytes(cmd, (unsigned)n);
            cmd[n] = 0;
            if (word[1] == 'T') {
                reply("OK 1");
                run(cmd, 0);
                ready();
            } else {
                printf("> %s\n", cmd);
                run(cmd, 1);
            }
        } else if (!strcmp(word, "PUT")) {
            n = strtoul(rest, &rest, 10);
            while (*rest == ' ')
                rest++;
            put_file(n, rest);
        } else if (!strcmp(word, "GET"))
            get_file(rest);
        else if (!strcmp(word, "SHUTDOWN"))
            shut_down(!strcmp(rest, "reboot"));
        else if (!strcmp(word, "QUIT")) {
            reply("OK");
            return 0;
        } else
            reply("ERR unknown command");
    }
}
