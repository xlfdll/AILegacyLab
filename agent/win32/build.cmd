@echo off
rem Builds labagent.exe, labdrv.exe, labclick.exe and labset.exe (x86, no C runtime) with Visual C++.
rem Run from a "x86 Native Tools" (vcvars32) command prompt:
rem     build.cmd [OUTPUT_DIR]          (default ..\..\build)
setlocal
set HERE=%~dp0
set ROOT=%HERE%..\..
set OUT=%~1
if "%OUT%"=="" set OUT=%ROOT%\build
if not exist "%OUT%\obj" mkdir "%OUT%\obj"

cl /nologo /c /O1 /Oi- /GS- /arch:IA32 /Zl /W4 /DNDEBUG "%HERE%labagent.c" /Fo"%OUT%\obj\\" || exit /b 1
link /nologo /NODEFAULTLIB /ENTRY:start /SUBSYSTEM:WINDOWS,5.01 /DYNAMICBASE:NO /NXCOMPAT:NO /SAFESEH:NO /MANIFEST:NO /DEBUG:NONE ^
    /OUT:"%OUT%\labagent.exe" "%OUT%\obj\labagent.obj" kernel32.lib user32.lib advapi32.lib || exit /b 1

cl /nologo /c /O1 /Oi- /GS- /arch:IA32 /Zl /W4 /DNDEBUG "%HERE%labdrv.c" /Fo"%OUT%\obj\\" || exit /b 1
link /nologo /NODEFAULTLIB /ENTRY:start /SUBSYSTEM:CONSOLE,5.01 /DYNAMICBASE:NO /NXCOMPAT:NO /SAFESEH:NO /MANIFEST:NO /DEBUG:NONE ^
    /OUT:"%OUT%\labdrv.exe" "%OUT%\obj\labdrv.obj" kernel32.lib user32.lib || exit /b 1

cl /nologo /c /O1 /Oi- /GS- /arch:IA32 /Zl /W4 /DNDEBUG "%HERE%labclick.c" /Fo"%OUT%\obj\\" || exit /b 1
link /nologo /NODEFAULTLIB /ENTRY:start /SUBSYSTEM:CONSOLE,5.01 /DYNAMICBASE:NO /NXCOMPAT:NO /SAFESEH:NO /MANIFEST:NO /DEBUG:NONE ^
    /OUT:"%OUT%\labclick.exe" "%OUT%\obj\labclick.obj" kernel32.lib user32.lib || exit /b 1

cl /nologo /c /O1 /Oi- /GS- /arch:IA32 /Zl /W4 /DNDEBUG "%HERE%labset.c" /Fo"%OUT%\obj\\" || exit /b 1
link /nologo /NODEFAULTLIB /ENTRY:start /SUBSYSTEM:CONSOLE,5.01 /DYNAMICBASE:NO /NXCOMPAT:NO /SAFESEH:NO /MANIFEST:NO /DEBUG:NONE ^
    /OUT:"%OUT%\labset.exe" "%OUT%\obj\labset.obj" kernel32.lib user32.lib advapi32.lib winmm.lib || exit /b 1

cl /nologo /O2 /W4 /D_CRT_SECURE_NO_WARNINGS "%ROOT%\tools\setpever.c" /Fo"%OUT%\obj\\" /Fe"%OUT%\obj\setpever.exe" >nul || exit /b 1
"%OUT%\obj\setpever.exe" "%OUT%\labagent.exe" 3 10 || exit /b 1
"%OUT%\obj\setpever.exe" "%OUT%\labdrv.exe" 3 10 || exit /b 1
"%OUT%\obj\setpever.exe" "%OUT%\labclick.exe" 3 10 || exit /b 1
"%OUT%\obj\setpever.exe" "%OUT%\labset.exe" 3 10 || exit /b 1
endlocal
