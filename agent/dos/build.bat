@echo off
rem Builds the DOS agent with Visual C++ 1.52 (on nt4vb: call C:\VC152\vc152env.bat
rem first). Run it in this folder; the result is LABAGENT.EXE. The link step is
rem separate because CL can't start LINK in Windows NT's DOS emulation.
cl /nologo /c /AS /Os /G2 /W3 labagent.c
link /NOLOGO /STACK:4096 labagent.obj,labagent.exe,nul,,nul;
