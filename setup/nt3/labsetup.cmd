@echo off
rem First logon after setup of Windows NT 3.51 (AILegacyLab), run by hand from
rem the setup floppy (File, Run, A:\labsetup): automatic logon, the computer
rem name and workgroup (from the next start on), and LabAgent. NT 3.x starts
rem programs at logon from win.ini, which labset and labagent write.

copy A:\labclick.exe %SystemRoot%\labclick.exe
copy A:\labset.exe %SystemRoot%\labset.exe
%SystemRoot%\labset.exe name {COMPUTER_NAME}
%SystemRoot%\labset.exe workgroup {WORKGROUP}
%SystemRoot%\labset.exe autologon Administrator

A:\labagent.exe /install COM1
start %SystemRoot%\labagent.exe COM1
