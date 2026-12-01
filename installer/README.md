# FormTransPDF 安装包与发布流程

## 一、构建安装包

前置条件：
```powershell
pip install nuitka
winget install NSIS.NSIS        # 已装可跳过
```

**还需要 llama-server 二进制（不在版本库里）**：

`_probe/llama-bin/` 已被 `.gitignore` 排除（连同模型约 1.3 GB）。新克隆仓库后必须自行准备，否则安装包里没有内置翻译引擎：

1. 到 https://github.com/ggml-org/llama.cpp/releases 下载 Windows 发行包
   （有 NVIDIA 显卡选 `llama-b####-bin-win-cuda-x64.zip`，否则选 `...-win-cpu-x64.zip`）
2. 解压到 `D:\Codes\FormTransPDF\_probe\llama-bin\`
3. 确认 `_probe\llama-bin\llama-server.exe` 存在

模型文件不用手动准备——应用首次翻译时自动下载（或复用本地 Ollama 的同名 blob）。

一键构建：
```powershell
.\installer\build_installer.ps1
```

产出：`installer/output/FormTransPDF-setup.exe`

脚本会自动：从 `src/__init__.py` 读版本号 → Nuitka 编译 standalone → 生成带版本号的 NSIS 脚本（UTF-8 BOM）→ LZMA 压缩打包。

如果已有 `build-nuitka/main.dist/`（只是想重打安装包）：
```powershell
.\installer\build_installer.ps1 -SkipNuitka
```

> 注意：LZMA 压缩约 1.6 GB 数据，需要 10-15 分钟。

## 二、安装后的目录结构

- 程序：默认 `$LOCALAPPDATA\FormTransPDF\`，也可装到任意目录（如 `D:\Program Files\FormTransPDF`）。覆盖安装时 NSIS 会记住原位置，自动指向它。安装器用了 `RequestExecutionLevel highest`，装到 Program Files 会弹 UAC（正常）。
- **覆盖安装前请先退出 FormTransPDF**：安装器会检测程序是否运行并提示（exe/dll 被占用时覆盖会失败），静默安装 `/S` 不检测，由调用方保证。
- 内置引擎：`$LOCALAPPDATA\FormTransPDF\llama-bin\`（llama-server.exe + DLL）
- 模型：`%USERPROFILE%\FormTransPDF\models\`（首次翻译时下载，或复用 Ollama 已有 blob）
- 译文输出：`%USERPROFILE%\FormTransPDF\output\`
- 配置：QSettings（注册表 HKCU）

卸载只删程序目录，保留模型与译文。

## 三、发布到 GitHub Release

1. 更新 `src/__init__.py` 的 `__version__`
2. 构建安装包（见上）
3. 打 tag 并推送：
   ```bash
   git tag v1.2.0
   git push origin v1.2.0
   ```
4. 在 GitHub Release 页面（https://github.com/pudaa/FormTransPDF/releases/new）选这个 tag，
   上传 `installer/output/FormTransPDF-setup.exe`，**文件名保持 `FormTransPDF-setup.exe`**
   （更新器按这个名字找资产；也兼容旧名 `FormTransPDF_nuitka.exe`）
5. 发布说明里写清更新内容

## 四、更新器行为

- 设置面板「检查更新」按钮：后台请求 GitHub API，有新版本就提示"到 GitHub Releases 下载"
- **不会自动下载/安装**（用户可控）
- API 失败时自动兜底 Atom feed
- 资产下载走分段并行（实测比单连接快 15 倍），带 SHA256 校验
- 国内下载慢时，可在 `src/core/updater.py` 配 `MIRROR_PREFIX`（如 `https://gh-proxy.com/`）

## 五、验证清单

- [ ] `build_installer.ps1` 产出 setup.exe
- [ ] 双击安装 → 从开始菜单启动 → 载入 PDF → 用「内置引擎」翻译一段
- [ ] 关闭应用 → 确认 llama-server 进程退出（任务管理器）
- [ ] 卸载 → 确认 `$LOCALAPPDATA\FormTransPDF\` 删除、模型/译文保留
- [ ] 「检查更新」能发现 v1.1.1（当前版本 1.1.0 时）
