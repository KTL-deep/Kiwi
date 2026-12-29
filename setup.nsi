!ifndef BUILD_DIST_PATTERN
 !error "Pass -DBUILD_DIST_PATTERN=<verified payload wildcard>"
!endif
!ifndef RELEASE_DIR
 !error "Pass -DRELEASE_DIR=<output folder>"
!endif
!ifndef KIWI_VERSION
 !error "Pass -DKIWI_VERSION=<version>"
!endif
Unicode true
RequestExecutionLevel user
Name "Kiwi"
OutFile "${RELEASE_DIR}/Kiwi-Setup-${KIWI_VERSION}.exe"
Icon "kiwi.ico"
InstallDir "$LOCALAPPDATA\Programs\Kiwi"
SetCompressor /SOLID lzma
Page instfiles
UninstPage uninstConfirm
UninstPage instfiles
Section
 SetShellVarContext current
 SetOutPath "$INSTDIR"
 File /r "${BUILD_DIST_PATTERN}"
 CreateShortcut "$SMPROGRAMS\Kiwi.lnk" "$INSTDIR\Kiwi.exe"
 CreateShortcut "$DESKTOP\Kiwi.lnk" "$INSTDIR\Kiwi.exe"
 WriteUninstaller "$INSTDIR\Uninstall.exe"
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Kiwi" "DisplayName" "Kiwi"
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Kiwi" "DisplayVersion" "${KIWI_VERSION}"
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
