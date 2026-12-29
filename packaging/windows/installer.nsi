; Windows 安装程序。装在当前用户自己的文件夹里，不用管理员权限。由 build.sh 调用。
Unicode true
!include MUI2.nsh
!include LogicLib.nsh
!include FileFunc.nsh
!define HOME "$LOCALAPPDATA\Programs\CangjieVoice"      ; 位置固定，不让用户改：清理时不会清到别处
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\CangjieVoice"

Name "CangjieVoice"
OutFile "${OUT}"
InstallDir "${HOME}"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ManifestDPIAware true      ; 屏幕放大到 125%、150% 时字不发虚
BrandingText "CangjieVoice ${VERSION}"

!define MUI_ICON "${SRC}\icon.ico"
!define MUI_UNICON "${SRC}\icon.ico"
!define MUI_CUSTOMFUNCTION_GUIINIT InFront
!define MUI_WELCOMEPAGE_TEXT "$(Welcome)"
!define MUI_FINISHPAGE_RUN "$INSTDIR\CangjieVoice.exe"
!define MUI_FINISHPAGE_TITLE "$(DoneTitle)"
!define MUI_FINISHPAGE_TEXT "$(DoneText)"
!define MUI_FINISHPAGE_RUN_TEXT "$(RunNow)"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
!insertmacro MUI_LANGUAGE "SimpChinese"
LangString Welcome ${LANG_SIMPCHINESE} "用说话操作电脑。$\r$\n$\r$\n点“安装”就行，不用选什么，大约半分钟。只装给你自己用，不要管理员密码。$\r$\n$\r$\n第一次打开要联网，会下载约 270 MB 的语音模型，听和说都在这台电脑上完成。$\r$\n$\r$\n如果 CangjieVoice 正开着，会先把它关掉，设置都还在。"
LangString Welcome ${LANG_ENGLISH} "Control your computer by talking to it.$\r$\n$\r$\nJust click Install. There is nothing to choose, and it takes about half a minute. It is installed only for you, so no administrator password is needed.$\r$\n$\r$\nThe first launch needs the internet: it downloads about 270 MB of speech models, so that listening and speaking happen on this computer.$\r$\n$\r$\nIf CangjieVoice is running, it is closed first. Your settings stay."
LangString DoneTitle ${LANG_SIMPCHINESE} "装好了"
LangString DoneTitle ${LANG_ENGLISH} "CangjieVoice is installed"
LangString DoneText ${LANG_SIMPCHINESE} "点“完成”，过几秒会出来一个窗口，一步一步带你弄好。$\r$\n$\r$\n以后从桌面或开始菜单打开它。"
LangString DoneText ${LANG_ENGLISH} "Click Finish. After a few seconds a window opens and takes you through the rest step by step.$\r$\n$\r$\nLater, open it from the desktop or the Start menu."
LangString RunNow ${LANG_SIMPCHINESE} "现在就打开"
LangString RunNow ${LANG_ENGLISH} "Open it now"
LangString GetView ${LANG_SIMPCHINESE} "这台电脑少一个微软的组件（WebView2），正在装，要联网，大约一分钟…"
LangString GetView ${LANG_ENGLISH} "Installing a Microsoft component this computer lacks (WebView2). This needs the internet and takes about a minute..."
LangString Failed ${LANG_SIMPCHINESE} "没有装上：可能磁盘满了，或者有程序占着旧文件。原来的版本还在，可以重启电脑后再装一次。"
LangString Failed ${LANG_ENGLISH} "Installation failed: the disk may be full, or another program is using the old files. The previous version is still there. Restart the computer and try again."
LangString Wipe ${LANG_SIMPCHINESE} "程序已经卸载。$\r$\n$\r$\n设置、密钥、对话记录、登记过的声音和下载的语音模型，也一起删掉吗？删了找不回来。$\r$\n$\r$\n以后还想用，就点“否”，留着。"
LangString Wipe ${LANG_ENGLISH} "The program was removed.$\r$\n$\r$\nAlso delete its settings, API key, conversation history, enrolled voices and downloaded speech models? They cannot be recovered.$\r$\n$\r$\nIf you may use it again, choose No to keep them."

!macro Close
  ; 只关自己：不能带 /T，用语音打开的窗口也算它的子进程，会跟着没掉
  nsExec::Exec 'taskkill /F /IM CangjieVoice.exe'
  Pop $0
  ; 安装程序是 32 位的，它叫起来的 PowerShell 也是，用 Get-Process 看不见 64 位程序在哪儿，所以问系统（CIM）
  nsExec::Exec /TIMEOUT=30000 `powershell -NoProfile -NonInteractive -InputFormat None -Command "Get-CimInstance Win32_Process | Where-Object { $$_.Name -eq 'python.exe' -and $$_.ExecutablePath -and $$_.ExecutablePath.StartsWith('$INSTDIR\', 'OrdinalIgnoreCase') } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force }"`
  Pop $0
  Sleep 800
!macroend

; 点过“仍要运行”以后，系统不让新窗口抢到前面：它会藏在铺满的浏览器后面，看着像没反应。先放到最上层，再放开（不一直压着别的窗口）
Function InFront
  System::Call 'user32::SetWindowPos(p $HWNDPARENT, p -1, i 0, i 0, i 0, i 0, i 0x43)'
  System::Call 'user32::SetWindowPos(p $HWNDPARENT, p -2, i 0, i 0, i 0, i 0, i 0x43)'
  BringToFront
FunctionEnd

; 窗口靠微软的 WebView2 画。Windows 11 自带，有的 Windows 10 没有：用微软自己的安装程序补上。没装成也不拦着，软件打开时会再说一次
Function WebView
  !define VIEW "Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
  ReadRegStr $4 HKLM "SOFTWARE\${VIEW}" "pv"      ; 32 位程序读到的就是微软说的那个位置（WOW6432Node）
  ${If} $4 == ""
  ${OrIf} $4 == "0.0.0.0"
    ReadRegStr $4 HKCU "Software\${VIEW}" "pv"
  ${EndIf}
  ${If} $4 == ""
  ${OrIf} $4 == "0.0.0.0"
    DetailPrint "$(GetView)"
    ExecWait '"$INSTDIR\WebView2Setup.exe" /silent /install' $4
  ${EndIf}
  Delete "$INSTDIR\WebView2Setup.exe"
FunctionEnd

; 软件自己更新时带着 /RELAUNCH 来：换好了（或者没换成）都把它再打开
Function Relaunch
  ${GetParameters} $2
  ClearErrors
  ${GetOptions} $2 "/RELAUNCH" $3
  ${IfNot} ${Errors}
    SetOutPath "$INSTDIR"
    Exec '"$INSTDIR\CangjieVoice.exe"'
  ${EndIf}
FunctionEnd

Section
  !insertmacro Close
  ; 旧的先挪开，新的放好了才删；还有程序占着就等一等，最多 15 秒
  RMDir /r "${HOME}\python.old"
  RMDir /r "${HOME}\app.old"
  ${For} $1 1 30
    ${If} ${FileExists} "${HOME}\python\*.*"
      Rename "${HOME}\python" "${HOME}\python.old"
    ${EndIf}
    ${If} ${FileExists} "${HOME}\app\*.*"
      Rename "${HOME}\app" "${HOME}\app.old"
    ${EndIf}
    ${IfNot} ${FileExists} "${HOME}\python\*.*"
    ${AndIfNot} ${FileExists} "${HOME}\app\*.*"
      ${Break}
    ${EndIf}
    Sleep 500
  ${Next}
  ${If} ${FileExists} "${HOME}\python\*.*"
  ${OrIf} ${FileExists} "${HOME}\app\*.*"
    Goto back
  ${EndIf}
  ClearErrors
  SetOutPath "$INSTDIR"
  File /r "${SRC}\*"
  ${If} ${Errors}
    RMDir /r "${HOME}\python"
    RMDir /r "${HOME}\app"
    Goto back
  ${EndIf}
  RMDir /r "${HOME}\python.old"
  RMDir /r "${HOME}\app.old"
  Goto done
back:
  Rename "${HOME}\python.old" "${HOME}\python"
  Rename "${HOME}\app.old" "${HOME}\app"
  Call Relaunch
  MessageBox MB_OK|MB_ICONSTOP "$(Failed)" /SD IDOK
  SetErrorLevel 2
  Quit
done:
  Call WebView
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
  Call Relaunch
SectionEnd

Section Uninstall
  !insertmacro Close
  RMDir /r "${HOME}\app"
  RMDir /r "${HOME}\python"
  Delete "$INSTDIR\CangjieVoice.exe"
  Delete "$INSTDIR\icon.ico"
  Delete "$INSTDIR\uninstall.exe"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\CangjieVoice.lnk"
  Delete "$DESKTOP\CangjieVoice.lnk"
  DeleteRegKey HKCU "${KEY}"
  ; 静默卸载、没看清就按回车：都是留着
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "$(Wipe)" /SD IDNO IDNO keep
  RMDir /r "$LOCALAPPDATA\AgentVoice"
  RMDir /r "$APPDATA\AgentVoice"
  RMDir /r "$LOCALAPPDATA\local.agentvoice.desktop"
keep:
SectionEnd
