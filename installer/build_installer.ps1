<#
.SYNOPSIS
构建 FormTransPDF Windows 安装包（NSIS）。

.DESCRIPTION
前置条件：
1. 已装 Nuitka（pip install nuitka）与 NSIS（winget install NSIS.NSIS）
2. 已跑过 build_nuitka.ps1 生成 build-nuitka/main.dist/

流程：
1. 从 src/__init__.py 读版本号
2. 生成带版本号的 NSIS 脚本（UTF-8 BOM，NSIS 3.13 靠 BOM 识别编码）
3. 调 makensis 编译 → installer/output/FormTransPDF-setup.exe

用法：
    .\installer\build_installer.ps1
    .\installer\build_installer.ps1 -SkipNuitka   # 已有 main.dist 时跳过重复构建
#>
param(
    [switch]$SkipNuitka
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot

# 版本号（单一来源）
$versionMatch = Select-String -Path "src/__init__.py" -Pattern '__version__\s*=\s*"([^"]+)"'
if (-not $versionMatch) { throw "无法从 src/__init__.py 读取版本号" }
$version = $versionMatch.Matches[0].Groups[1].Value
Write-Host "版本: $version" -ForegroundColor Cyan

# 1. Nuitka 构建（如需要）
if (-not $SkipNuitka) {
    Write-Host "=== Nuitka 构建 standalone ===" -ForegroundColor Yellow
    & ".\build_nuitka.ps1"
    if ($LASTEXITCODE -ne 0) { throw "Nuitka 构建失败" }
}

$dist = "build-nuitka/main.dist"
if (-not (Test-Path "$dist/FormTransPDF.exe")) {
    throw "找不到 $dist/FormTransPDF.exe，请先运行 build_nuitka.ps1"
}

# 2. 生成带版本号的 NSIS 脚本（UTF-8 BOM）
$srcNsi = Join-Path $PSScriptRoot "FormTransPDF.nsi"
$bomNsi = Join-Path $PSScriptRoot "FormTransPDF-build.nsi"
$content = Get-Content $srcNsi -Raw -Encoding UTF8
$content = $content -replace '!define APP_VERSION "1\.1\.0"', "!define APP_VERSION `"$version`""
[System.IO.File]::WriteAllText($bomNsi, $content, (New-Object System.Text.UTF8Encoding $true))
Write-Host "已生成 NSIS 脚本: $bomNsi" -ForegroundColor DarkGray

# 3. 编译
$makensis = $null
foreach ($p in @(
    "${env:ProgramFiles(x86)}\NSIS\Bin\makensis.exe",
    "$env:ProgramFiles\NSIS\Bin\makensis.exe"
)) {
    if (Test-Path $p) { $makensis = $p; break }
}
if (-not $makensis) { throw "找不到 makensis.exe，请先安装 NSIS" }

$outputDir = Join-Path $PSScriptRoot "output"
New-Item -ItemType Directory -Force -Path $outputDir | Out-Null
Write-Host "=== NSIS 编译安装包（LZMA 压缩 1.6GB 数据，约需 10-15 分钟）===" -ForegroundColor Yellow
& $makensis $bomNsi
if ($LASTEXITCODE -ne 0) { throw "NSIS 编译失败" }

$setup = Join-Path $outputDir "FormTransPDF-setup.exe"
$size = [math]::Round((Get-Item $setup).Length / 1MB, 1)
Write-Host "安装包已生成: $setup ($size MB)" -ForegroundColor Green
Write-Host "发布到 GitHub Release 时请附带此文件，名字保持 FormTransPDF-setup.exe" -ForegroundColor DarkGray
