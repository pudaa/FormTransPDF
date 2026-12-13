# 系统托盘实现方案

> 日期：2026-12-13 ｜ 参考实现：鲸坞 = D:/PersonApps/dsh-launcher
> 配套：docs/PRODUCT_DIRECTION.md 的 Phase 2.5

## 0. 结论

托盘本身不难（一百行左右），难的是四件事：「关窗 ≠ 退出」的生命周期、qasync 退出时的任务收尾、无边框窗口从托盘唤回时的焦点、QMenu 在 Win11 的样式坑。鲸坞把这四条都踩过一遍，可以直接抄结论。

## 1. 鲸坞的实现（可抄的部分）

实现不在 dsh_gui_qt.py（那里只剩启动流程），而在 dsh_ui/shell/tray.py（TrayMixin，267 行）；build/_orig_entry.py:1956-2086 是拆分前的同一份代码，可对照。构建入口是 dsh_gui_qt.py:379 的 MainWindow.__init__ 里的 self._build_tray()。

| 维度 | 做法 |
|---|---|
| 图标 | QSystemTrayIcon(self.windowIcon(), self)，复用 app.ico（多分辨率 ICO，系统按 DPI 自取）。切主题时同步 setWindowIcon / app.setWindowIcon / tray.setIcon 三处，并用 _icon_dark_bg 去重——重设图标会让任务栏闪一下 |
| 菜单 | 自定义 Menu 子类并存 self._menu，供切主题时重套；aboutToShow 时刷新状态项并清阴影 |
| 点击 | 只认 DoubleClick 显示主窗口；单击无动作（刻意避免误触） |
| 关窗 | closeEvent 里 event.ignore() + self.hide()，首次弹一次「已最小化到托盘」气泡 |
| 事件循环 | app.setQuitOnLastWindowClosed(False)（dsh_gui_qt.py:597） |
| 退出 | 唯一路径 _quit()：停服务 → _join_workers(4000) → self.tray.hide() → QApplication.quit()；tray.hide() 必须在 quit 之前，否则图标残留 |
| 单实例 | QLocalSocket 连不上才 QLocalServer.listen；removeServer 必须在 listen 之前；newConnection 时唤起已有窗口 |

## 2. 必须避开的坑

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 关窗后进程残留、托盘图标消失 | 别处触发了 Qt「最后一个窗口关闭即退出」，那条路径不经过退出流程 | setQuitOnLastWindowClosed(False)，退出只走一个入口 |
| 2 | 托盘菜单右下角有 3~6px 硬边 | QWindows11Style 给 QMenu 装了 QGraphicsDropShadowEffect（blur 3 / offset 3），画在窗口内部被边缘裁掉 | strip_shadow()：setStyleSheet 之后清一次 + aboutToShow 再清 + showEvent 兜底。NoDropShadowWindowHint 对 QMenu 无效，必须整组 setWindowFlags，且只在缺标志时写（重复设置会重建窗口，菜单开着时切主题会把它关掉） |
| 3 | 菜单不跟主题、暗色看不清 | QMenu 是独立弹窗，不吃窗口样式表 | 主题切换后重新套用；背景/文字/选中态显式给色 |
| 4 | 托盘图标模糊 | 用了固定 px 的 pixmap | 托盘用 .ico 多分辨率，不要用 svg_pixmap() |
| 5 | 打包后图标静默失效 | Nuitka 不带资源目录，QIcon 拿到空对象且 isNull() 静默回落 | 打包带 --include-data-dir，且路径探测要覆盖解包目录 / exe 同级 / 源码目录三处 |
| 6 | 点退出程序直接消失、日志没刷出 | 线程还活着时解释器退出会让 Qt abort，丢掉未刷出的缓冲 | 退出前逐个 wait() |
| 7 | Ctrl+C 或崩溃后留孤儿进程 | 绕过了退出流程 | 崩溃和中断也走同一个退出入口 |
| 8 | 自更新重启后新旧实例打架 | QLocalServer.close() 之后新进程连不上 | removeServer 放在 spawn 之前 |
| 9 | 「显示主窗口」把人送到空白页 | 菜单项没跟内容状态走 | 菜单文字随状态改（空闲 / 翻译中 62%） |
| 10 | 放了永远点不动的菜单项 | 没条件可用时仍挂上 | setEnabled(False) 且文字写明原因 |
| 11 | 快捷键失效 | QShortcut 被 Python GC 回收，连带删掉 C++ 对象 | 存 self._xxx 引用；快捷键挂主窗口，不挂菜单 |
| 12 | 通知气泡不可靠 | 屏幕角落、几秒即消、可能被专注助手拦掉 | 气泡只用于自动事件（翻译完成/失败）；手动操作结果必须落在应用内 |
## 3. FormTransPDF 的接线改造（4 处）

| 位置 | 改动 |
|---|---|
| src/app.py 的 run() | 在创建 QEventLoop 之前 setQuitOnLastWindowClosed(False) |
| 新增 src/ui/tray.py | TrayController：托盘图标 + 菜单 + 通知 + 进度文案（不放业务逻辑） |
| windows/main_window.py:207 的 closeEvent | 改为「隐藏而非清理」；隐藏时不要调 local_engine.shutdown()——否则「收到托盘省心」会变成「显存一直占着」 |
| 新增 really_quit() | tray.hide() → 引擎 shutdown() → viewer.shutdown() → 真关窗 |

无边框窗口的焦点补丁（鲸坞用原生标题栏，这步不能照抄）：

```python
def show_main(self):
    self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
    self.showNormal()
    self.raise_()
    self.activateWindow()
    QTimer.singleShot(0, self.activateWindow)   # 无边框窗口下补一次才稳
```

qasync 差异（鲸坞是纯 QThread、零 asyncio）：

- 托盘回调在 Qt 主线程且有 running loop，可以安全 create_task；
- 但退出前必须 cancel + gather 所有 task，否则 loop.run_forever() 收尾时任务未完成，等价于鲸坞的 Qt abort 丢日志；
- 鲸坞的 _join_workers() 不适用。

## 4. 顺带解决单实例

没有单实例时，加了托盘的直接后果是：用户再点一次 exe 就起第二份进程，两个托盘图标、两个引擎。

```
启动 → QLocalSocket.connectToServer(id)
  连上 → 发 show → 退出（唤起已有窗口）
  连不上 → QLocalServer.removeServer(id) → listen(id) → newConnection 时唤起
```

## 5. 菜单项设计（只放 4 项）

| 项 | 行为 |
|---|---|
| 显示主窗口 | show_main()，双击托盘图标等效 |
| 状态：翻译中 62% / 空闲 / 已完成 3 篇 | setEnabled(False)，只作状态展示 |
| 设置… | 打开设置窗口 |
| 退出 | really_quit() |

不要把翻译配置、主题、检查更新塞进托盘菜单——那是设置窗口的活。托盘只解决两件事：窗口收起来之后怎么回来、怎么看进度。

## 6. 验收清单

- [ ] 关窗后进程存活、托盘图标在、双击可回
- [ ] 托盘「退出」后无残留进程、无残留 llama-server、日志完整刷出
- [ ] 125% / 150% 系统缩放下图标不糊
- [ ] 菜单在亮/暗主题下都可读，右下方无硬边
- [ ] 翻译中关窗 → 托盘继续跑 → 完成弹通知 → 点击进阅读器
- [ ] 第二次启动 exe 不再起第二个进程
- [ ] Explorer 重启（杀 explorer.exe 再起）后托盘图标能恢复——鲸坞没做这件，我们用 TaskbarCreated 消息或定时自检兜底

## 7. 与鲸坞的差异

| 项 | 鲸坞 | FormTransPDF |
|---|---|---|
| PySide6 | >=6.11.3,<6.12 | >=6.5（本机 6.11.1 实测）——QWindows11Style 阴影坑是 6.10/6.11 + Win11 的现象，strip_shadow 幂等无害，但要在本机版本上实拍确认 |
| 事件循环 | 无 asyncio | qasync：退出要额外 cancel/gather |
| 主窗口 | 原生标题栏 | 无边框，需焦点补丁 |
| 关闭语义 | 关窗=收托盘 | 相同，但要额外保证「隐藏不释放引擎」 |

