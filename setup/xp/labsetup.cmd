@echo off
rem First logon after unattended setup (AILegacyLab): settle the system for
rem automated testing, install labagent, then shut down. The finished disk
rem is the machine's clean state.

rem Log on automatically as Administrator (no password), every time.
reg add "HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon" /v AutoAdminLogon /t REG_SZ /d 1 /f
reg add "HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon" /v DefaultUserName /t REG_SZ /d Administrator /f
reg add "HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon" /v DefaultPassword /t REG_SZ /d "" /f
reg delete "HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon" /v AutoLogonCount /f

rem Nothing that interrupts tests or grows the disk.
sc config wuauserv start= disabled
reg add "HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\SystemRestore" /v DisableSR /t REG_DWORD /d 1 /f
sc config srservice start= disabled
reg add "HKLM\SOFTWARE\Microsoft\PCHealth\ErrorReporting" /v DoReport /t REG_DWORD /d 0 /f
reg add "HKLM\SOFTWARE\Microsoft\Security Center" /v FirstRunDisabled /t REG_DWORD /d 1 /f
reg add "HKLM\SOFTWARE\Microsoft\Security Center" /v AntiVirusDisableNotify /t REG_DWORD /d 1 /f
reg add "HKLM\SOFTWARE\Microsoft\Security Center" /v FirewallDisableNotify /t REG_DWORD /d 1 /f
reg add "HKLM\SOFTWARE\Microsoft\Security Center" /v UpdatesDisableNotify /t REG_DWORD /d 1 /f
sc config wscsvc start= disabled
reg add "HKCU\Control Panel\Desktop" /v ScreenSaveActive /t REG_SZ /d 0 /f
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Applets\Tour" /v RunCount /t REG_DWORD /d 0 /f
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\Desktop\CleanupWiz" /v NoRun /t REG_DWORD /d 1 /f
powercfg /hibernate off
powercfg /change "Always On" /monitor-timeout-ac 0 /standby-timeout-ac 0
powercfg /setactive "Always On"

rem No balloon tips (they cover screenshots and dialogs).
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced" /v EnableBalloonTips /t REG_DWORD /d 0 /f
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced" /v StartButtonBalloonTip /t REG_DWORD /d 2 /f

rem labclick: clicks for dialogs the keyboard can't reach (labctl click).
copy /y A:\labclick.exe %SystemRoot%\labclick.exe
rem labset: display mode and sound volume.
copy /y A:\labset.exe %SystemRoot%\labset.exe

rem labagent: starts with every logon, on COM1.
A:\labagent.exe /install COM1

rem Done: shut down, so the host knows setup is finished.
shutdown -s -f -t 5
