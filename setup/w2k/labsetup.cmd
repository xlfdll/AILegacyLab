@echo off
rem First logon after unattended setup of Windows 2000 (AILegacyLab): settle
rem the system for automated testing and install labagent. Windows 2000 has no
rem shutdown command, so the host waits for the agent and shuts down through it
rem (labctl wait, then labctl stop). The finished disk is the clean state.

regedit /s A:\labsetup.reg
copy /y A:\labautologon.reg %SystemRoot%\labautologon.reg

rem labclick: clicks for dialogs the keyboard can't reach (labctl click).
copy /y A:\labclick.exe %SystemRoot%\labclick.exe
rem labset: display mode and sound volume.
copy /y A:\labset.exe %SystemRoot%\labset.exe

rem labagent: starts with every logon, on COM1; start it now for the host.
A:\labagent.exe /install COM1
start %SystemRoot%\labagent.exe COM1
