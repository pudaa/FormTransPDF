<#
.SYNOPSIS
  一键：重新编译 FormTransPDF（Nuitka）+ 打包安装包（NSIS）+ 校验。

.DESCRIPTION
  为什么需要这个脚本：
  之前出过事故——只做了 NSIS 打包、没重新跑 Nuitka，安装包里装的是三个月前的
  旧程序（FormTransPDF.exe 时间戳 8/25，源码是 11/30），导致新功能全都没有。
  本脚本在打包前强制校验"编译产物时间戳晚于所有源码"，不通过就中止。

  预计耗时：40-70 分钟（Nuitka 全量分析约 15-25 分钟 + C 编译约 25-45 分钟）。

  用法（PowerShell 7）：
    pwsh -File D:\Codes\FormTransPDF\installer\rebuild_and_package.ps1

  可选参数：
    -Jobs 6         Nuitka 并行度（默认 6；内存不足报错时改 4 或 2）
    -Full           启用 LTO（更小更快，但明显更慢；默认关闭以便快速出包）

  性能提示：
    装 ccache 后重复编译会快很多（首次仍慢，之后 C 编译几乎全命中）：
        conda install -c conda-forge ccache -y
#>
param(
    [int]$Jobs = 6,
    [switch]$Full
)

$ErrorActionPreference = "Stop"
$Root = "D:\Codes\FormTransPDF"
Set-Location $Root

function Write-Step($msg) { Write-Host "`n=== $msg ===" -ForegroundColor Cyan }
function Write-Ok($msg)   { Write-Host "  [OK] $msg" -ForegroundColor Green }
function Write-Fail($msg) { Write-Host "  [FAIL] $msg" -ForegroundColor Red }

# ── 1. 环境 ────────────────────────────────────────────────
Write-Step "1/5 配置 Python 环境"
$env:PATH = "D:\DevVmEnv\Anaconda_envs\envs\formtranspdf;D:\DevVmEnv\Anaconda_envs\envs\formtranspdf\Library\bin;D:\DevVmEnv\Anaconda_envs\envs\formtranspdf\Scripts;" + $env:PATH
$env:PYTHONUNBUFFERED = "1"
$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py -or $py -notlike "*formtranspdf*") {
    Write-Fail "当前 python 不是项目环境：$py"
    exit 1
}
Write-Ok "python: $py"
& python -c "import nuitka" 2>$null
if ($LASTEXITCODE -ne 0) { Write-Fail "当前环境没有 Nuitka"; exit 1 }
Write-Ok "Nuitka 可用"

# ── 2. 记录源码最新修改时间 ────────────────────────────────
Write-Step "2/5 记录源码基线时间"
$latestSrc = Get-ChildItem -Path "$Root\src" -Recurse -Filter "*.py" |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
Write-Ok "最新源码: $($latestSrc.Name) @ $($latestSrc.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss'))"

# 版本号（单一来源：src/__init__.py），编译与打包共用
$version = (Select-String -Path "$Root\src\__init__.py" -Pattern '__version__\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
Write-Ok "版本号: $version"

# ── 3. Nuitka 编译 ─────────────────────────────────────────
Write-Step "3/5 Nuitka 编译（40-70 分钟，可去喝杯咖啡）"
$nuitkaArgs = @(
    "--standalone"
    "--enable-plugin=pyside6"
    "--enable-plugin=multiprocessing"
    "--windows-icon-from-ico=src/resources/icons/app.ico"
    "--assume-yes-for-downloads"
    "--product-version=$version"
    "--file-version=$version"
    "--product-name=FormTransPDF"
    # 注意：Start-Process -ArgumentList 传数组时只做空格拼接、不会自动加引号。
    # 任何含空格的参数值必须自己用内嵌双引号包住，否则会被 Nuitka 当成多个
    # 位置参数，报 "specify only one positional argument"。
    '--file-description="FormTransPDF - PDF 论文翻译"'
    "--company-name=FormTransPDF"
    "--include-data-dir=src/resources=resources"
    "--follow-import-to=src"
    "--follow-import-to=pdf2zh_next"
    "--follow-import-to=babeldoc"
    "--follow-import-to=bitstring"
    "--follow-import-to=tiktoken"
    "--follow-import-to=tiktoken_ext"
    "--follow-import-to=hyperscan"
    "--follow-import-to=qasync"
    "--include-module=pdf2zh_next.translator.translator_impl.anythingllm"
    "--include-module=pdf2zh_next.translator.translator_impl.azure"
    "--include-module=pdf2zh_next.translator.translator_impl.azureopenai"
    "--include-module=pdf2zh_next.translator.translator_impl.bing"
    "--include-module=pdf2zh_next.translator.translator_impl.claudecode"
    "--include-module=pdf2zh_next.translator.translator_impl.clitranslator"
    "--include-module=pdf2zh_next.translator.translator_impl.deepl"
    "--include-module=pdf2zh_next.translator.translator_impl.dify"
    "--include-module=pdf2zh_next.translator.translator_impl.google"
    "--include-module=pdf2zh_next.translator.translator_impl.ollama"
    "--include-module=pdf2zh_next.translator.translator_impl.openai"
    "--include-module=pdf2zh_next.translator.translator_impl.qwenmt"
    "--include-module=pdf2zh_next.translator.translator_impl.siliconflow"
    "--include-module=pdf2zh_next.translator.translator_impl.siliconflowfree"
    "--include-module=pdf2zh_next.translator.translator_impl.tencentmechinetranslation"
    "--include-module=pdf2zh_next.translator.translator_impl.xinference"
    "--include-package=pymupdf"
    "--noinclude-custom-mode=pymupdf:bytecode"
    "--no-deployment-flag=excluded-module-usage"
    "--nofollow-import-to=PyQt6"
    "--nofollow-import-to=PySide6.QtQml"
    "--nofollow-import-to=PySide6.QtQuick"
    "--nofollow-import-to=PySide6.QtQuickWidgets"
    "--nofollow-import-to=PySide6.QtCharts"
    "--nofollow-import-to=PySide6.QtDataVisualization"
    "--nofollow-import-to=PySide6.QtSensors"
    "--nofollow-import-to=PySide6.QtMultimedia"
    "--nofollow-import-to=PySide6.QtMultimediaWidgets"
    "--nofollow-import-to=PySide6.QtWebEngineCore"
    "--nofollow-import-to=PySide6.QtWebEngineWidgets"
    "--nofollow-import-to=PySide6.QtWebChannel"
    "--nofollow-import-to=PySide6.QtPositioning"
    "--nofollow-import-to=PySide6.QtRemoteObjects"
    "--nofollow-import-to=PySide6.QtSerialPort"
    "--nofollow-import-to=PySide6.QtSerialBus"
    "--nofollow-import-to=PySide6.QtTextToSpeech"
    "--nofollow-import-to=PySide6.QtAxContainer"
    "--nofollow-import-to=PySide6.QtConcurrent"
    "--nofollow-import-to=PySide6.QtStateMachine"
    "--nofollow-import-to=PySide6.Qt3DCore"
    "--nofollow-import-to=PySide6.Qt3DRender"
    "--nofollow-import-to=PySide6.Qt3DInput"
    "--nofollow-import-to=PySide6.Qt3DAnimation"
    "--nofollow-import-to=PySide6.Qt3DExtras"
    "--nofollow-import-to=PySide6.QtBluetooth"
    "--nofollow-import-to=PySide6.QtNfc"
    "--nofollow-import-to=PySide6.QtHelp"
    "--nofollow-import-to=PySide6.QtSql"
    "--nofollow-import-to=PySide6.QtTest"
    "--nofollow-import-to=PySide6.QtDesigner"
    "--nofollow-import-to=PySide6.QtUiTools"
    "--nofollow-import-to=PySide6.QtXml"
    "--nofollow-import-to=PySide6.QtDBus"
    "--nofollow-import-to=PySide6.scripts"
    "--nofollow-import-to=setuptools"
    "--nofollow-import-to=distutils"
    "--nofollow-import-to=pip"
    "--nofollow-import-to=wheel"
    "--nofollow-import-to=pkg_resources"
    "--no-prefer-source-code"
    "--output-dir=build-nuitka"
    "--output-filename=FormTransPDF.exe"
    "--jobs=$Jobs"
    # 不再加 --low-memory：它是给嵌入式设备用的，会把并行压到 1 路，
    # 8295 个 C 文件串行编译要花 35 分钟以上。16GB 内存足够 6 路并行。
    "--windows-console-mode=disable"
    $(if ($Full) { "--lto=yes" } else { "--lto=no" })
    "src/main.py"
)

# 关键：不要用 PowerShell 管道接 Nuitka 的输出（"| Tee-Object | Select-String"）。
# 管道反压会让 Nuitka 卡在写 stdout 上，表现为"CPU 很低、长时间无进展"的假死。
# 用 Start-Process 的文件重定向（句柄级，无管道）。
$outLog = "$Root\build-nuitka\nuitka-stdout.log"
$errLog = "$Root\build-nuitka\nuitka-stderr.log"
Remove-Item $outLog, $errLog -ErrorAction SilentlyContinue

$sw = [System.Diagnostics.Stopwatch]::StartNew()
$proc = Start-Process -FilePath $py `
    -ArgumentList (@("-m", "nuitka") + $nuitkaArgs) `
    -NoNewWindow -PassThru `
    -RedirectStandardOutput $outLog `
    -RedirectStandardError $errLog
Write-Host "  编译进程已启动 (PID $($proc.Id))"
Write-Host "  想看进度，另开一个窗口运行：" -ForegroundColor DarkGray
Write-Host "    Get-Content `"$errLog`" -Tail 15 -Wait" -ForegroundColor DarkGray
$proc.WaitForExit()
$exit = $proc.ExitCode
$sw.Stop()
Write-Host "`n  --- 编译日志最后 10 行 ---" -ForegroundColor DarkGray
Get-Content $errLog -Tail 10 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "  $_" -ForegroundColor DarkGray }

if ($exit -ne 0) {
    Write-Fail "Nuitka 编译失败 (exit $exit)。若提示内存不足，把 -Jobs 改为 2 重跑。"
    exit $exit
}
Write-Ok "编译完成，耗时 $([math]::Round($sw.Elapsed.TotalMinutes,1)) 分钟"

# ── 4. 关键校验：产物必须是新的 ────────────────────────────
Write-Step "4/5 校验编译产物时间戳（防止打空壳）"
$exe = "$Root\build-nuitka\main.dist\FormTransPDF.exe"
if (-not (Test-Path $exe)) { Write-Fail "找不到 $exe"; exit 1 }
$exeTime = (Get-Item $exe).LastWriteTime
Write-Host "  产物时间: $($exeTime.ToString('yyyy-MM-dd HH:mm:ss'))"
Write-Host "  源码时间: $($latestSrc.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss'))"
if ($exeTime -lt $latestSrc.LastWriteTime) {
    Write-Fail "编译产物比源码旧！说明没有真正重新编译，打包会得到旧程序。已中止。"
    exit 1
}
Write-Ok "产物晚于源码，确认是新编译"

# ── 5. NSIS 打包 ───────────────────────────────────────────
Write-Step "5/5 打包安装包（LZMA 压缩约 10 分钟）"
$makensis = "C:\Program Files (x86)\NSIS\Bin\makensis.exe"
if (-not (Test-Path $makensis)) { Write-Fail "未找到 makensis，请先 winget install NSIS.NSIS"; exit 1 }

$content = Get-Content "$Root\installer\FormTransPDF.nsi" -Raw -Encoding UTF8
# 把 NSIS 脚本里的默认版本号替换成本次实际版本（$version 已在第 2 步读取）
$content = $content -replace '!define APP_VERSION "[\d.]+"', "!define APP_VERSION `"$version`""
$bomNsi = "$Root\installer\FormTransPDF-bom.nsi"
[System.IO.File]::WriteAllText($bomNsi, $content, (New-Object System.Text.UTF8Encoding $true))

& $makensis $bomNsi | Select-Object -Last 6

$setup = "$Root\installer\output\FormTransPDF-setup.exe"
if (-not (Test-Path $setup)) { Write-Fail "安装包未生成"; exit 1 }
$setupTime = (Get-Item $setup).LastWriteTime
if ($setupTime -lt $latestSrc.LastWriteTime) {
    Write-Fail "安装包时间早于源码，异常。"
    exit 1
}

$hash = (Get-FileHash $setup -Algorithm SHA256).Hash
$size = [math]::Round((Get-Item $setup).Length / 1MB, 1)
Write-Host ""
Write-Host "================ 完成 ================" -ForegroundColor Green
Write-Host "安装包: $setup"
Write-Host "版本:   $version"
Write-Host "大小:   $size MB"
Write-Host "SHA256: $hash"
Write-Host "时间:   $($setupTime.ToString('yyyy-MM-dd HH:mm:ss'))"
Write-Host ""
Write-Host "安装前请先退出 FormTransPDF，再运行上面的 setup.exe 覆盖安装。" -ForegroundColor Yellow
