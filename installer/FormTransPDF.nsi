; FormTransPDF NSIS 安装包脚本
;
; 前置：先跑 .\build_nuitka.ps1 生成 build-nuitka/main.dist/
; 然后：makensis installer/FormTransPDF.nsi
; 输出：installer/output/FormTransPDF-setup.exe
;
; 设计要点：
; - 安装到 "$LOCALAPPDATA\FormTransPDF"（每用户安装，无需管理员权限），
;   避免 Program Files 的 UAC 写入问题；模型/配置也在用户目录。
; - llama-bin/ 随包分发（内置翻译引擎的推理二进制），放在安装目录下。
; - 卸载时保留用户数据（output/ 译文、models/ 模型），只删程序文件。
; - 支持静默安装 /S（供更新器调起）。

!include "MUI2.nsh"
!include "FileFunc.nsh"

; ── 版本（由构建脚本传入，默认 1.1.0）─────────────────────
!ifndef APP_VERSION
  !define APP_VERSION "1.2.0"
!endif

!define APP_NAME "FormTransPDF"
!define APP_PUBLISHER "pudaa"
!define APP_EXE "FormTransPDF.exe"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\FormTransPDF"

Name "${APP_NAME} ${APP_VERSION}"
OutFile "output\FormTransPDF-setup.exe"
; 默认装到用户目录（免 UAC）；老大实际装到 D:\Program Files\FormTransPDF，
; 由 InstallDirRegKey 记住位置，覆盖安装时自动指向原目录。
InstallDir "$LOCALAPPDATA\${APP_NAME}"
InstallDirRegKey HKCU "${UNINST_KEY}" "InstallLocation"
; highest：装到 Program Files 需要写权限；装到用户目录时 NSIS 仍正常工作。
RequestExecutionLevel highest
SetCompressor /SOLID lzma         ; 1.67GB 数据 → 约 320MB

; ── 界面 ──────────────────────────────────────────────────
!define MUI_ABORTWARNING
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

; ── 安装 ──────────────────────────────────────────────────
Section "主程序" SecMain
  SectionIn RO
  SetOutPath "$INSTDIR"

  ; Nuitka standalone 完整目录（770MB）
  File /r "..\build-nuitka\main.dist\*.*"

  ; 内置翻译引擎二进制（llama.cpp CUDA 包解压后的目录）
  ; 若目录不存在可注释掉此行——应用会提示用户设置 FORMTRANS_LLAMA_SERVER
  !if /fileexists "..\_probe\llama-bin\llama-server.exe"
    SetOutPath "$INSTDIR\llama-bin"
    File /r "..\_probe\llama-bin\*.*"
  !endif

  SetOutPath "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP_NAME} ${APP_VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "${APP_PUBLISHER}"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
  WriteUninstaller "$INSTDIR\uninstall.exe"

  ; 桌面快捷方式
  CreateShortcut "$DESKTOP\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}" "" "$INSTDIR\${APP_EXE}" 0
  ; 开始菜单
  CreateDirectory "$SMPROGRAMS\${APP_NAME}"
  CreateShortcut "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}" "" "$INSTDIR\${APP_EXE}" 0
  CreateShortcut "$SMPROGRAMS\${APP_NAME}\卸载.lnk" "$INSTDIR\uninstall.exe"
SectionEnd

; ── 卸载 ──────────────────────────────────────────────────
Section "Uninstall"
  Delete "$INSTDIR\uninstall.exe"
  RMDir /r "$INSTDIR\llama-bin"
  RMDir /r "$INSTDIR"

  ; 应用数据（翻译历史 + 内置引擎模型）在 %LOCALAPPDATA%\FormTransPDF，
  ; 与安装目录分离。卸载时询问是否一并删除——模型约 1-2 GB，
  ; 有些用户希望保留以便重装后直接用。
  IfSilent un_delete_data
  MessageBox MB_YESNO|MB_ICONQUESTION \
    "是否同时删除翻译历史与已下载的模型（约 1-2 GB）？$\r$\n$\r$\n选择「否」将保留这些数据，下次安装可直接使用。" \
    IDYES un_delete_data IDNO un_keep_data

  un_delete_data:
    ; 新版数据目录（%LOCALAPPDATA%）
    RMDir /r "$LOCALAPPDATA\${APP_NAME}"
    ; 旧版数据目录（%USERPROFILE%，1.1.0 及更早）
    RMDir /r "$PROFILE\${APP_NAME}"
    Goto un_data_done
  un_keep_data:
  un_data_done:

  Delete "$DESKTOP\${APP_NAME}.lnk"
  RMDir /r "$SMPROGRAMS\${APP_NAME}"
  DeleteRegKey HKCU "${UNINST_KEY}"
SectionEnd

; ── 静默安装支持 ──────────────────────────────────────────
Function .onInit
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/S" $1
  IfErrors +2 0
    SetSilent silent

  ; 覆盖安装提醒：exe/dll 被占用时会"装完还是旧版"，这个坑很难查。
  ; 不用 FindWindow/tasklist 检测（标题会变、插件未必装），
  ; 直接在安装开始时统一提醒，用户点确定即可，静默安装跳过。
  IfSilent 0 +3
    Goto done_check
  MessageBox MB_OK|MB_ICONINFORMATION \
    "安装前请确保 ${APP_NAME} 已退出。$\r$\n若程序正在运行，文件可能无法覆盖。"
  done_check:
FunctionEnd
