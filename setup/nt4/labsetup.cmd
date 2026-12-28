@echo off
rem First logon after setup of Windows NT 4.0 (AILegacyLab), run by hand from
rem the setup floppy (A:\labsetup): settle the system for automated testing,
rem set the computer name and workgroup (from the next start on) and install labagent.

regedit /s A:\labsetup.reg
copy A:\labauto.reg %SystemRoot%\labauto.reg

rem labclick: clicks for dialogs the keyboard can't reach (labctl click).
copy A:\labclick.exe %SystemRoot%\labclick.exe
rem labset: display mode, sound volume, computer name and workgroup.
copy A:\labset.exe %SystemRoot%\labset.exe
%SystemRoot%\labset.exe name {COMPUTER_NAME}
%SystemRoot%\labset.exe workgroup {WORKGROUP}

rem labagent: starts with every logon, on COM1; start it now for the host.
A:\labagent.exe /install COM1
start %SystemRoot%\labagent.exe COM1
