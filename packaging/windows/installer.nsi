; Windows 安装程序。装在当前用户自己的文件夹里，不用管理员权限。由 build.sh 调用。
Unicode true
!include MUI2.nsh
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\CangjieVoice"

Name "CangjieVoice"
OutFile "${OUT}"
InstallDir "$LOCALAPPDATA\Programs\CangjieVoice"
RequestExecutionLevel user
SetCompressor /SOLID lzma
BrandingText "CangjieVoice ${VERSION}"

!define MUI_ICON "${SRC}\icon.ico"
!define MUI_UNICON "${SRC}\icon.ico"
!define MUI_WELCOMEPAGE_TEXT "$(Welcome)"
!define MUI_FINISHPAGE_RUN "$INSTDIR\CangjieVoice.exe"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
!insertmacro MUI_LANGUAGE "SimpChinese"
LangString Welcome ${LANG_SIMPCHINESE} "用说话操作电脑。$\r$\n$\r$\n装好后第一次打开，会自动下载语音模型（约 270 MB），并打开一个网页，请你接一个模型。$\r$\n$\r$\n如果 CangjieVoice 正开着，安装时会先把它关掉。"
LangString Welcome ${LANG_ENGLISH} "Control your computer by talking to it.$\r$\n$\r$\nThe first launch downloads the speech models (about 270 MB) and opens a web page where you connect an AI model.$\r$\n$\r$\nIf CangjieVoice is running, it will be closed first."
LangString Kept ${LANG_SIMPCHINESE} "程序已卸载。设置在 %APPDATA%\AgentVoice，语音模型和对话记录在 %LOCALAPPDATA%\AgentVoice，都还留着；不要了可以自己删掉。"
LangString Kept ${LANG_ENGLISH} "The program was removed. Settings in %APPDATA%\AgentVoice, and speech models and history in %LOCALAPPDATA%\AgentVoice, were kept. Delete them yourself if you no longer need them."

!macro Close
  nsExec::Exec 'taskkill /F /T /IM CangjieVoice.exe'
  Pop $0
  Sleep 800
!macroend

Section
  !insertmacro Close
  ; 只清自己装过的这两个文件夹。安装位置是固定的，不让用户改，不会清到别处
  RMDir /r "$LOCALAPPDATA\Programs\CangjieVoice\app"
  RMDir /r "$LOCALAPPDATA\Programs\CangjieVoice\python"
  SetOutPath "$INSTDIR"
  File /r "${SRC}\*"
  WriteUninstaller "$INSTDIR\uninstall.exe"
  CreateShortcut "$SMPROGRAMS\CangjieVoice.lnk" "$INSTDIR\CangjieVoice.exe"
  CreateShortcut "$DESKTOP\CangjieVoice.lnk" "$INSTDIR\CangjieVoice.exe"
  WriteRegStr HKCU "${KEY}" "DisplayName" "CangjieVoice"
  WriteRegStr HKCU "${KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\icon.ico"
  WriteRegStr HKCU "${KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${KEY}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegDWORD HKCU "${KEY}" "EstimatedSize" ${KB}
  WriteRegDWORD HKCU "${KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${KEY}" "NoRepair" 1
SectionEnd

Section Uninstall
  !insertmacro Close
  RMDir /r "$LOCALAPPDATA\Programs\CangjieVoice\app"
  RMDir /r "$LOCALAPPDATA\Programs\CangjieVoice\python"
  Delete "$INSTDIR\CangjieVoice.exe"
  Delete "$INSTDIR\icon.ico"
  Delete "$INSTDIR\uninstall.exe"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\CangjieVoice.lnk"
  Delete "$DESKTOP\CangjieVoice.lnk"
  DeleteRegKey HKCU "${KEY}"
  MessageBox MB_OK "$(Kept)" /SD IDOK
SectionEnd
