<div align="left">
  <img src="LOGO.png" alt="PhoneMic Logo" width="200"/>
</div>

<a id="chinese"></a>

# PhoneMic — 让手机成为电脑的语音输入终端

**中文** ｜ [English ↓](#english)

---

## 这是什么

电脑没有麦克风、或者自带麦克风不好用时，PhoneMic 让手机来顶上：手机扫码连上电脑，用手机上任意输入法（豆包、讯飞、搜狗等）语音输入，文字实时送到电脑当前光标处。不用装 App，手机浏览器直接打开。

**说明书：** [简体中文](USER_GUIDE.md) ｜ [繁體中文（香港）](USER_GUIDE_zh_HK.md) ｜ [繁體中文（台灣）](USER_GUIDE_zh_TW.md) ｜ [English](USER_GUIDE_en_US.md)

## 功能一览

- **扫码即用** — 手机相机扫一下，浏览器打开页面就能用（[连接手机](USER_GUIDE.md#22-连接手机)）
- **实时预览** — 电脑悬浮窗同步显示你正在说的内容，不抢焦点（[悬浮窗](USER_GUIDE.md#23-悬浮窗)）
- **自动上屏** — 语音识别结束自动送到光标处，也可切手动发送
- **三种上屏方式** — 剪贴板 / 模拟键盘 / 模拟键盘（实时），终端、SSH、vim 里也能上屏（[上屏方式](USER_GUIDE.md#25-文字上屏方式)）
- **语音命令** — 说「确定」就按回车，还能触发按键、输入文本、运行外部程序（[语音命令](USER_GUIDE.md#4-语音命令扩展功能)）
- **词典纠正** — 维护一张「错 → 对」替换表，上屏前自动改（[词典纠正](USER_GUIDE.md#5-词典纠正扩展功能)）
- **手机遥控电脑** — 触控板、鼠标摇杆、常用快捷键一键触发（[控制面板](USER_GUIDE.md#38-控制面板遥控电脑)）
- **文件 / 图片传输** — 文件存到电脑下载目录，图片直接写入剪贴板
- **端到端加密** — 密钥只在手机和电脑两端，0.6.1 起所有模式一律加密（[加密与认证](USER_GUIDE.md#27-加密与认证)）
- **互联网访问** — Cloudflare 隧道模式，手机和电脑不在同一网络也能用（[隧道模式](USER_GUIDE.md#26-互联网访问cloudflare-隧道模式)）

## Ubuntu 桌面版

在包含 `install-ubuntu.sh` 的源码目录中运行以下命令。请先安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)，并将源码放在准备长期保留的目录。脚本用 uv 管理 Python 3.13 和依赖，只为当前用户添加应用菜单入口。

```bash
sudo apt install build-essential libxcb-cursor0 libxkbcommon-x11-0 xwayland
./install-ubuntu.sh
```

在应用菜单搜索 **PhoneMic**，也可以在源码目录执行 `.venv/bin/app`。选择手机所在的局域网，扫码并核对配对码。手机输入法负责语音识别，电脑收到的是文字。

- **Wayland** 下，手机连接后会向桌面申请键盘和鼠标控制权限。允许后再将光标放到目标输入框。拒绝或撤销权限时，请手动粘贴。重新连接手机可重新申请。默认通过 XWayland 处理后台剪贴板，纯 Wayland 环境可能限制后台复制。
- **X11** 下使用 XTest，无需额外启动输入服务。缺少系统托盘时，关闭主窗口会退出程序。
- 在 **上屏方式** 里选择普通粘贴（Ctrl+V）、终端粘贴（Ctrl+Shift+V）或仅复制。最新文字会留在剪贴板。识别中使用悬浮预览，Windows 的逐字模拟输入和实时改写在 Ubuntu 上不可用。
- 偏好设置中的登录自启动默认关闭。卸载时先关闭自启动并退出，再删除 `~/.local/share/applications/phonemic.desktop`。若设置了 `XDG_DATA_HOME`，请使用安装脚本输出的路径。个人配置默认保存在 `~/.local/share/PhoneMic/config/`。

## Windows 快速开始

1. 从 [GitHub Releases](https://github.com/franj/PhoneMic/releases) 或 [Gitee Releases](https://gitee.com/franj/PhoneMic/releases) 下载安装包并安装。提供标准版（`PhoneMic_Setup_...exe`）和内嵌版（`PhoneMic_Setup_bundled_...exe`，自带 cloudflared）。
2. 启动 PhoneMic；检测到多个 IP 时，选手机所在网络的那个。
3. 手机扫描主界面二维码，页面显示「已连接」即可开始说话。
4. 输入框为空时点右下角的加号可展开控制面板，其余功能在手机页面上自行探索。

## Windows 从源码运行

需要 [uv](https://docs.astral.sh/uv/getting-started/installation/)：

```bash
git clone https://github.com/franj/PhoneMic.git   # 镜像：https://gitee.com/franj/PhoneMic.git
cd PhoneMic
uv venv --python 3.13.14
uv sync --no-dev
uvw run app
```

`uvw` 是 uv 自带的窗口版（与 `uv.exe` 同目录），启动时不弹控制台窗口。

- 桌面快捷方式（可选）：`powershell -ExecutionPolicy Bypass -File .\make_windows_lnk.ps1`
- 调试模式（排查问题时用）：`uv run app --debug`，或设环境变量 `PHONEMIC_DEBUG=1`
- 源码运行要用隧道模式，需自行安装 [cloudflared](https://github.com/cloudflare/cloudflared/releases)

## 许可证

本项目采用 **Apache 2.0** 许可证，详见 [LICENSE](LICENSE)。第三方依赖与许可声明见 [NOTICE.txt](NOTICE.txt)（英文版 [NOTICE_en.txt](NOTICE_en.txt)）；按 LGPL 要求，可替换 PySide6 的动态库并获取 Qt 完整源码。

## 贡献与联系

欢迎 Issue 和 Pull Request，代码请符合 PEP8 并尽量附带测试。

- 项目主页：[GitHub](https://github.com/franj/PhoneMic) ｜ [Gitee](https://gitee.com/franj/PhoneMic)
- 问题反馈：[GitHub Issues](https://github.com/franj/PhoneMic/issues) ｜ [Gitee Issues](https://gitee.com/franj/PhoneMic/issues)

© 2026 PhoneMic 开发者

---

<a id="english"></a>

## English

[↑ 回到中文](#chinese)

### What this is

No microphone on your PC, or a poor built-in one? PhoneMic lets your phone do the talking. Scan a QR code, use any voice input method on your phone (Doubao, iFlytek, Sogou, Gboard…), and the recognized text lands at your PC cursor in real time. No app to install — it runs in the phone's browser.

**User guide:** [English](USER_GUIDE_en_US.md) ｜ [简体中文](USER_GUIDE.md) ｜ [繁體中文（香港）](USER_GUIDE_zh_HK.md) ｜ [繁體中文（台灣）](USER_GUIDE_zh_TW.md)

### Features at a glance

- **Scan and go** — point your phone camera at the QR code, the page opens in the browser ([connecting](USER_GUIDE_en_US.md#22-connecting-your-phone))
- **Live preview** — a floating overlay on the PC shows what you're saying without stealing focus ([overlay](USER_GUIDE_en_US.md#23-the-floating-overlay))
- **Auto-send** — text goes to the cursor as soon as recognition finishes; manual mode available
- **Three input methods** — clipboard / simulated keystrokes / simulated keystrokes (live), so it also works in terminals, SSH clients and vim ([how text gets in](USER_GUIDE_en_US.md#25-how-text-gets-into-the-target-app))
- **Voice commands** — say "comfirm" to press Enter; commands can send keys, type text or launch programs ([voice commands](USER_GUIDE_en_US.md#4-voice-commands-optional))
- **Dictionary corrections** — keep a wrong → right replacement table applied before text lands ([dictionary](USER_GUIDE_en_US.md#5-dictionary-corrections-optional))
- **Remote control** — touchpad, mouse joystick and one-tap shortcuts on your phone ([control panel](USER_GUIDE_en_US.md#38-control-panel-remote-control))
- **File and image transfer** — files land in the PC Downloads folder, images go straight to the clipboard
- **End-to-end encrypted** — keys exist only on the phone and the PC; always on since 0.6.1 ([encryption](USER_GUIDE_en_US.md#27-encryption-and-authentication))
- **Works over the internet** — Cloudflare tunnel mode when phone and PC aren't on the same network ([tunnel mode](USER_GUIDE_en_US.md#26-internet-access-cloudflare-tunnel-mode))

### Ubuntu desktop

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands from the source directory containing `install-ubuntu.sh`. Keep the directory in place. The launcher uses its Python 3.13 virtual environment.

```bash
sudo apt install build-essential libxcb-cursor0 libxkbcommon-x11-0 xwayland
./install-ubuntu.sh
```

Open **PhoneMic** from the applications menu or run `.venv/bin/app`. Select the LAN shared with your phone, scan the QR code and confirm the pairing code.

- Wayland requests keyboard and pointer permission through the [Remote Desktop portal](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.RemoteDesktop.html) after pairing. Focus the target after granting access. If access is denied or revoked, paste manually. Reconnect to request access again. PhoneMic prefers XWayland for background clipboard access. Native Wayland may restrict copying in the background.
- X11 uses XTest. On desktops without a tray, closing the main window exits the app.
- Under **Text Insertion**, select Paste (Ctrl+V), Terminal (Ctrl+Shift+V) or Copy only. The last text stays on the clipboard. Ubuntu uses the floating preview. Simulated typing and live editing are Windows-only.
- Login autostart is opt-in. To remove the launcher, disable autostart, quit and remove the desktop file printed by the installer.

### Windows quick start

1. Download and run an installer from [GitHub Releases](https://github.com/franj/PhoneMic/releases) or [Gitee Releases](https://gitee.com/franj/PhoneMic/releases). Two builds: standard (`PhoneMic_Setup_...exe`) and bundled (`PhoneMic_Setup_bundled_...exe`, ships cloudflared).
2. Launch PhoneMic. If several IPs are detected, pick the one on your phone's network.
3. Scan the QR code on the main window. When the phone shows "已连接" (connected), start talking.
4. When the input box is empty, tap the **+** button at the bottom right to open the control panel; everything else is discoverable on the phone page.

### Running from source on Windows

Requires [uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
git clone https://github.com/franj/PhoneMic.git   # mirror: https://gitee.com/franj/PhoneMic.git
cd PhoneMic
uv venv --python 3.13.14
uv sync --no-dev
uvw run app
```

`uvw` ships with uv (next to `uv.exe`); it starts the app without opening a console window.

- Optional desktop shortcut: `powershell -ExecutionPolicy Bypass -File .\make_windows_lnk.ps1`
- Debug mode (for troubleshooting only): `uv run app --debug`, or set `PHONEMIC_DEBUG=1`
- Tunnel mode from source needs [cloudflared](https://github.com/cloudflare/cloudflared/releases) installed separately

### License

Licensed under **Apache 2.0**, see [LICENSE](LICENSE). Third-party notices: [NOTICE_en.txt](NOTICE_en.txt) (Chinese: [NOTICE.txt](NOTICE.txt)). Per LGPL, you may replace the PySide6 libraries and obtain the full Qt source.

### Contributing and contact

Issues and pull requests are welcome. Please follow PEP8 and add tests where you can.

- Project: [GitHub](https://github.com/franj/PhoneMic) ｜ [Gitee](https://gitee.com/franj/PhoneMic)
- Issues: [GitHub Issues](https://github.com/franj/PhoneMic/issues) ｜ [Gitee Issues](https://gitee.com/franj/PhoneMic/issues)

© 2026 PhoneMic developers
