Unicode true
RequestExecutionLevel user
Name "Kiwi"
OutFile "../release/Kiwi-Setup-0.1.0.exe"
Icon "kiwi.ico"
InstallDir "$LOCALAPPDATA\Programs\Kiwi"
SetCompressor /SOLID lzma
Page instfiles
UninstPage uninstConfirm
UninstPage instfiles
Section
 SetShellVarContext current
 SetOutPath "$INSTDIR"
 File /r "/tmp/dist/*"
 CreateShortcut "$SMPROGRAMS\Kiwi.lnk" "$INSTDIR\Kiwi.exe"
 CreateShortcut "$DESKTOP\Kiwi.lnk" "$INSTDIR\Kiwi.exe"
 WriteUninstaller "$INSTDIR\Uninstall.exe"
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Kiwi" "DisplayName" "Kiwi"
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Kiwi" "DisplayVersion" "0.1.0"
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Kiwi" "UninstallString" '"$INSTDIR\Uninstall.exe"'
SectionEnd
Section "Uninstall"
 SetShellVarContext current
 Delete "$SMPROGRAMS\Kiwi.lnk"
 Delete "$DESKTOP\Kiwi.lnk"
 Delete "$INSTDIR\Kiwi.exe"
 RMDir /r "$INSTDIR\runtime"
 Delete "$INSTDIR\Uninstall.exe"
 RMDir "$INSTDIR"
 DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Kiwi"
SectionEnd
