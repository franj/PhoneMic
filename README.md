<div align="left">
  <img src="LOGO.png" alt="PhoneMic Logo" width="200"/>
</div>

<a id="chinese"></a>

# PhoneMic — 让手机成为电脑的语音输入终端

**中文** ｜ [English ↓](#english)

---

## 这是什么

电脑没有麦克风，或者自带的不够好用？让手机来顶上：扫码连接，用手机上任意输入法（豆包、讯飞、搜狗等）语音输入，文字实时送到电脑光标处。无需装 App，浏览器打开即用。

**说明书：** [简体中文](USER_GUIDE.md) ｜ [繁體中文（香港）](USER_GUIDE_zh_HK.md) ｜ [繁體中文（台灣）](USER_GUIDE_zh_TW.md) ｜ [English](USER_GUIDE_en_US.md)

## 功能一览

- **扫码即用** — 手机相机扫一下，浏览器直接打开（[连接手机](USER_GUIDE.md#22-连接手机)）
- **实时预览** — 电脑悬浮窗同步显示正在说的内容，不抢焦点（[悬浮窗](USER_GUIDE.md#23-悬浮窗)）
- **自动上屏** — 识别结束自动发送，也可手动发送
- **三种上屏方式** — 剪贴板 / 模拟键盘 / 模拟键盘（实时），终端、SSH、vim 也能用（[上屏方式](USER_GUIDE.md#25-文字上屏方式)）
- **语音命令** — 说「确定」就按回车，还支持按键、输入文本、运行程序（[语音命令](USER_GUIDE.md#4-语音命令扩展功能)）
- **词典纠正** — 维护「错 → 对」替换表，上屏前自动纠正（[词典纠正](USER_GUIDE.md#5-词典纠正扩展功能)）
- **遥控电脑** — 触控板、鼠标摇杆、常用快捷键（[控制面板](USER_GUIDE.md#38-控制面板遥控电脑)）
- **文件 / 图片传输** — 文件存到电脑下载目录，图片直接进剪贴板
- **端到端加密** — 密钥只在两端，0.6.1 起所有模式一律加密（[加密与认证](USER_GUIDE.md#27-加密与认证)）
- **互联网访问** — Cloudflare 隧道模式，手机和电脑不在同一网络也能用（[隧道模式](USER_GUIDE.md#26-互联网访问cloudflare-隧道模式)）

## Windows 快速开始

1. 从 [GitHub Releases](https://github.com/franj/PhoneMic/releases) 或 [Gitee Releases](https://gitee.com/franj/PhoneMic/releases) 下载安装包。标准版（`PhoneMic_Setup_...exe`）；内嵌版（`PhoneMic_Setup_bundled_...exe`）自带 cloudflared。
2. 启动 PhoneMic，多个 IP 时选手机所在网络的那个。
3. 手机扫码（首次人工认证需在电脑上点「允许」）；顶部状态条消失、输入框可输入即可说话。
4. 输入框为空时点右下角加号可展开控制面板，其余功能在手机上自行探索。

## Windows 从源码运行

先装 [uv](https://docs.astral.sh/uv/getting-started/installation/)（已装可跳过），PowerShell 里执行其一：

```powershell
# 官方安装脚本
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
# 或 winget
winget install --id=astral-sh.uv -e
```

装完重开终端，然后：

```bash
git clone https://github.com/franj/PhoneMic.git   # 镜像：https://gitee.com/franj/PhoneMic.git
cd PhoneMic
uv venv --python 3.13.14
uv sync --no-dev
uvw run app
```

`uvw` 是 uv 自带的窗口版（与 `uv.exe` 同目录），启动时不弹控制台。

- 桌面快捷方式（可选）：`powershell -ExecutionPolicy Bypass -File .\make_windows_lnk.ps1`
- 调试模式：`uv run app --debug`，或设 `PHONEMIC_DEBUG=1`
- 隧道模式需自行安装 [cloudflared](https://github.com/cloudflare/cloudflared/releases)

## Ubuntu 桌面版

请先安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)，并在源码目录中运行（该目录需长期保留）：

```bash
sudo apt install build-essential libxcb-cursor0 libxkbcommon-x11-0 xwayland
./install-ubuntu.sh
```

在应用菜单搜索 **PhoneMic**，或执行 `.venv/bin/app`。选择手机所在局域网，扫码并核对配对码。

- **Wayland** 下首次连接时请求键盘和鼠标权限，授权后整个程序运行期间只需一次（断线重连不再弹窗），再把光标放到目标输入框；退出程序、拒绝或撤销权限时，下次连接会重新申请，也可先手动粘贴。
- **X11** 下使用 XTest，无需额外服务；无系统托盘时关闭主窗口即退出。
- **上屏方式** 选普通粘贴（Ctrl+V）、终端粘贴（Ctrl+Shift+V）或仅复制。逐字模拟输入和实时改写仅 Windows 支持。
- 登录自启动默认关闭。卸载时先关闭自启动并退出，再删除 `~/.local/share/applications/phonemic.desktop`（设了 `XDG_DATA_HOME` 用安装脚本输出的路径）。配置默认在 `~/.local/share/PhoneMic/config/`。

## 许可证

**Apache 2.0**，详见 [LICENSE](LICENSE)。第三方依赖与许可声明见 [NOTICE.txt](NOTICE.txt)（英文版 [NOTICE_en.txt](NOTICE_en.txt)）；按 LGPL 要求，可替换 PySide6 动态库并获取 Qt 完整源码。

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

No microphone on your PC, or a poor built-in one? Let your phone do the talking. Scan a QR code, use any voice input method on your phone (Doubao, iFlytek, Sogou, Gboard…), and text lands at your PC cursor in real time. No app to install — it runs in the phone browser.

**User guide:** [English](USER_GUIDE_en_US.md) ｜ [简体中文](USER_GUIDE.md) ｜ [繁體中文（香港）](USER_GUIDE_zh_HK.md) ｜ [繁體中文（台灣）](USER_GUIDE_zh_TW.md)

### Features at a glance

- **Scan and go** — point your phone camera at the QR code, the page opens in the browser ([connecting](USER_GUIDE_en_US.md#22-connecting-your-phone))
- **Live preview** — a floating overlay on the PC shows what you're saying without stealing focus ([overlay](USER_GUIDE_en_US.md#23-the-floating-overlay))
- **Auto-send** — text goes to the cursor when recognition finishes; manual mode available
- **Three input methods** — clipboard / simulated keystrokes / simulated keystrokes (live); works in terminals, SSH clients and vim ([how text gets in](USER_GUIDE_en_US.md#25-how-text-gets-into-the-target-app))
- **Voice commands** — say "confirm" to press Enter; also send keys, type text or launch programs ([voice commands](USER_GUIDE_en_US.md#4-voice-commands-optional))
- **Dictionary corrections** — a wrong → right table applied before text lands ([dictionary](USER_GUIDE_en_US.md#5-dictionary-corrections-optional))
- **Remote control** — touchpad, mouse joystick and one-tap shortcuts ([control panel](USER_GUIDE_en_US.md#38-control-panel-remote-control))
- **File and image transfer** — files land in Downloads, images go to the clipboard
- **End-to-end encryption** — keys exist only on the phone and the PC; always on since 0.6.1 ([encryption](USER_GUIDE_en_US.md#27-encryption-and-authentication))
- **Works over the internet** — Cloudflare tunnel mode when phone and PC aren't on the same network ([tunnel mode](USER_GUIDE_en_US.md#26-internet-access-cloudflare-tunnel-mode))

### Windows quick start

1. Download an installer from [GitHub Releases](https://github.com/franj/PhoneMic/releases) or [Gitee Releases](https://gitee.com/franj/PhoneMic/releases): standard (`PhoneMic_Setup_...exe`) or bundled (`PhoneMic_Setup_bundled_...exe`, ships cloudflared).
2. Launch PhoneMic; if several IPs appear, pick the one on your phone's network.
3. Scan the QR code (first manual-approval connection: click "Allow" on the PC); once the top status bar disappears and you can type in the input box, start talking.
4. With an empty input box, tap **+** at the bottom right to open the control panel; the rest is discoverable on the phone page.

### Running from source on Windows

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) first if you don't have it (PowerShell, either one):

```powershell
# official installer
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
# or winget
winget install --id=astral-sh.uv -e
```

Reopen your terminal, then:

```bash
git clone https://github.com/franj/PhoneMic.git   # mirror: https://gitee.com/franj/PhoneMic.git
cd PhoneMic
uv venv --python 3.13.14
uv sync --no-dev
uvw run app
```

`uvw` ships with uv (next to `uv.exe`) and starts without a console window.

- Optional desktop shortcut: `powershell -ExecutionPolicy Bypass -File .\make_windows_lnk.ps1`
- Debug mode: `uv run app --debug`, or set `PHONEMIC_DEBUG=1`
- Tunnel mode needs [cloudflared](https://github.com/cloudflare/cloudflared/releases) installed separately

### Ubuntu desktop

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run from the source directory containing `install-ubuntu.sh` (keep it in place):

```bash
sudo apt install build-essential libxcb-cursor0 libxkbcommon-x11-0 xwayland
./install-ubuntu.sh
```

Open **PhoneMic** from the applications menu or run `.venv/bin/app`. Pick the phone's LAN, scan the QR code and confirm the pairing code.

- **Wayland**: keyboard and pointer permission is requested on the first connection and kept for the rest of the app run, so reconnects do not prompt again; focus the target after granting. Quitting the app, denying or revoking drops it, and the next connection asks again (manual paste stays available).
- **X11**: uses XTest with no extra service. Without a tray, closing the main window exits the app.
- **Text Insertion**: choose Paste (Ctrl+V), Terminal (Ctrl+Shift+V) or Copy only. Simulated typing and live editing are Windows-only.
- Login autostart is opt-in. To uninstall, disable autostart, quit, then remove `~/.local/share/applications/phonemic.desktop` (use the path printed by the installer if `XDG_DATA_HOME` is set). Config lives in `~/.local/share/PhoneMic/config/`.

### License

**Apache 2.0**, see [LICENSE](LICENSE). Third-party notices: [NOTICE_en.txt](NOTICE_en.txt) (Chinese: [NOTICE.txt](NOTICE.txt)). Per LGPL, you may replace PySide6 libraries and obtain the full Qt source.

### Contributing and contact

Issues and pull requests are welcome. Follow PEP8 and add tests where you can.

- Project: [GitHub](https://github.com/franj/PhoneMic) ｜ [Gitee](https://gitee.com/franj/PhoneMic)
- Issues: [GitHub Issues](https://github.com/franj/PhoneMic/issues) ｜ [Gitee Issues](https://gitee.com/franj/PhoneMic/issues)

© 2026 PhoneMic developers
