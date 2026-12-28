@echo off
rem First start after setup of Windows 98 (AILegacyLab), run by msbatch.inf
rem from C:\LABSETUP: settle the system for automated testing and install
rem labagent.
copy C:\LABSETUP\labclick.exe %windir%\labclick.exe
copy C:\LABSETUP\labset.exe %windir%\labset.exe
regedit /s C:\LABSETUP\labsetup.reg
rem labsetup.reg starts it with every logon (labagent /install would show a
rem message box and stop setup).
copy C:\LABSETUP\labagent.exe %windir%\labagent.exe
start %windir%\labagent.exe COM1
rem The batch file with the product key isn't needed any more.
del C:\LABSETUP\msbatch.inf
