"""
Cloudflare Tunnel 隧道管理器。
通过 subprocess 运行 cloudflared 二进制文件，解析输出获取公网 URL。
"""

import logging
import os
import re
import shutil
import subprocess
import threading
from collections import deque
from typing import List, Optional, Callable

from phonemic.tunnel.base import TunnelProvider
from phonemic.utils.paths import get_bin_dir, get_app_root

logger = logging.getLogger(__name__)

_URL_PATTERN = re.compile(r'https://[\w-]+\.trycloudflare\.com')

#: 保留多少行 cloudflared 输出用于诊断。
#:
#: 原先这些行（除含 URL 的那一行）全被丢弃，于是「隧道起不来」在日志里只剩
#: 一行 `cloudflared exited (code=None)`——真正的原因（429 限流、握手失败、
#: DNS 挂了）全都随管道一起消失，用户看到的只有一句「启动失败」。留一个环形
#: 缓冲，失败时整段打进日志并挑一条给界面。
_OUTPUT_TAIL_LINES = 40

#: 单条诊断行的长度上限：cloudflared 偶尔会打超长行，弹窗和日志都不该被它撑爆。
_MAX_DETAIL_CHARS = 300

#: 失败时**给界面看**的行数（全量 40 行仍然进日志）。
#:
#: 定在 8 是量出来的，不是拍的：一次 quick tunnel 失败的有效信息是「申请域名 →
#: 报错 → 状态码」三行加两行上下文（429 现场就是这样），precheck 失败最长也就
#: 六七行；再多只会让弹窗长到要滚动，反而看不清哪一行是结论。
_TAIL_LINES = 8

#: cloudflared 每行都带 ISO 时间戳前缀。8 行并排时日期部分纯属噪声，压成
#: ``14:45:39``：保留先后顺序，又不至于让每行都以 ``2026-12-14T`` 开头。
_TS_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}T(\d{2}:\d{2}:\d{2})Z\s*")

#: cloudflared 明确表示「被限流」的输出特征。
#:
#: trycloudflare 对同一出口 IP 的建隧道频率有配给：短时间反复切换模式 / 反复
#: 重启服务就会撞上。实测原文形如::
#:
#:     ERR Error unmarshaling QuickTunnel response: error code: 1015
#:     error="..." status_code="429 Too Many Requests"
#:
#: （``1015`` 是 Cloudflare 的限流错误码。）这种失败**值得等一会儿再试**，但
#: 间隔必须比普通失败长，见 ``manager.DEFAULT_RATE_LIMIT_DELAYS``。
_RATE_LIMIT_HINTS = ("429", "too many requests", "error code: 1015")


class CloudflareTunnel(TunnelProvider):
    """
    Cloudflare 快速隧道管理器。

    通过 'cloudflared tunnel --url' 命令创建临时隧道，
    解析输出获取 *.trycloudflare.com 公网 URL。
    """

    def __init__(self, binary_path: Optional[str] = None):
        """
        Args:
            binary_path: cloudflared 可执行文件路径。
                         若为 None，则自动检测（PATH 或 bin 目录）。
        """
        self._binary_path = binary_path
        self._process: Optional[subprocess.Popen] = None
        self._url: Optional[str] = None
        self._lock = threading.Lock()
        self._monitor_thread: Optional[threading.Thread] = None
        self._on_url: Optional[Callable[[str], None]] = None
        self._on_error: Optional[Callable[[str], None]] = None
        self._on_stopped: Optional[Callable[[], None]] = None
        self._stopped = False
        # 最近一次启动的输出（诊断用）。跨次保留不清空会更难读，start() 里清。
        self._output: deque = deque(maxlen=_OUTPUT_TAIL_LINES)

    @property
    def name(self) -> str:
        return "Cloudflare"

    def set_callbacks(
        self,
        on_url: Optional[Callable[[str], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        on_stopped: Optional[Callable[[], None]] = None,
    ) -> None:
        """设置事件回调。"""
        self._on_url = on_url
        self._on_error = on_error
        self._on_stopped = on_stopped

    def _find_binary(self) -> Optional[str]:
        """查找 cloudflared 二进制文件路径。"""
        if self._binary_path:
            return self._binary_path if os.path.isfile(self._binary_path) else None

        exe_name = "cloudflared.exe" if os.name == "nt" else "cloudflared"

        # 1. 应用目录下的 bin（打包内置）
        app_bin = get_app_root() / "bin" / exe_name
        if app_bin.is_file():
            return str(app_bin)

        # 2. bin 目录（用户手动安装到 LOCALAPPDATA）
        local_bin = get_bin_dir() / exe_name
        if local_bin.is_file():
            return str(local_bin)

        # 3. PATH
        found = shutil.which("cloudflared")
        if found:
            return found

        return None

    def is_available(self) -> bool:
        """cloudflared 二进制是否已安装。"""
        return self._find_binary() is not None

    def is_running(self) -> bool:
        """隧道进程是否正在运行。"""
        with self._lock:
            if self._process is None:
                return False
            return self._process.poll() is None

    def get_url(self) -> Optional[str]:
        """获取当前隧道公网 URL。"""
        with self._lock:
            return self._url

    # ---- 诊断（失败时回答「为什么」的唯一线索） ----

    def recent_output(self) -> List[str]:
        """最近一次启动的 cloudflared 输出（尾部若干行）。"""
        with self._lock:
            return list(self._output)

    def failure_detail(self) -> str:
        """最近一次失败的原因，供日志与界面展示。

        优先取最后一条带 ``ERR`` 的行（cloudflared 的失败都写在那里），没有就
        退化成最后一行输出。截断到单行长度上限：超长行会把弹窗和日志都撑爆。
        """
        lines = self.recent_output()
        errs = [line for line in lines if " ERR " in line]
        pick = errs[-1] if errs else (lines[-1] if lines else "")
        return pick[:_MAX_DETAIL_CHARS]

    def failure_tail(self, max_lines: int = _TAIL_LINES) -> str:
        """最后若干行输出，拼成可直接放进弹窗的多行文本。

        与 ``failure_detail`` 的分工：那个取「一句话结论」给日志和重试判断，这个
        给用户看**上下文**——只看一行 ``ERR ...`` 常常不知道前面发生了什么（是
        申请域名就被拒，还是连上了之后握手失败）。空行早已在 ``_record`` 时滤掉，
        这里不重复处理。
        """
        lines = self.recent_output()
        if not lines:
            return ""
        keep = lines[-max(1, int(max_lines)):]
        return "\n".join(
            _TS_PREFIX.sub(r"\1 ", line)[:_MAX_DETAIL_CHARS] for line in keep
        )

    def is_rate_limited(self) -> bool:
        """最近一次失败是否由 Cloudflare 限流引起（429 / Too Many Requests）。"""
        blob = " ".join(self.recent_output()).lower()
        return any(hint in blob for hint in _RATE_LIMIT_HINTS)

    def _record(self, line: str) -> None:
        """记一行输出（只进环形缓冲，不落盘）。"""
        with self._lock:
            self._output.append(line)

    def start(self, port: int) -> None:
        """
        启动 cloudflared 隧道，转发到本地指定端口。

        Args:
            port: 本地服务端口
        """
        binary = self._find_binary()
        if binary is None:
            msg = "cloudflared not found. Install it or place in bin directory."
            logger.error(msg)
            if self._on_error:
                self._on_error(msg)
            return

        with self._lock:
            if self._process is not None and self._process.poll() is None:
                logger.warning("Tunnel already running.")
                return
            self._stopped = False
            self._url = None
            self._output.clear()

        cmd = [
            binary,
            "tunnel",
            "--url", f"http://127.0.0.1:{port}",
            "--no-autoupdate",
        ]
        logger.info(f"Starting cloudflared: {' '.join(cmd)}")

        self._process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )

        self._monitor_thread = threading.Thread(
            target=self._monitor, daemon=True
        )
        self._monitor_thread.start()

    def _monitor(self) -> None:
        """监控 cloudflared 进程输出，解析 URL。

        **「进程没了」这个事件必须甩给独立线程**（见 ``_notify_stopped``）；
        而 ``on_url`` / ``on_error`` 仍就地回调——上层对它们的处理只碰自己的
        状态位、不 join 任何线程，本线程短暂阻塞无妨，也保住了事件顺序。

        ``proc`` 取到局部变量：``stop()`` 会把 ``self._process`` 置 None，边读边
        查会撞 AttributeError。
        """
        proc = self._process
        url_found = False
        try:
            assert proc is not None
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                self._record(line)

                if not url_found:
                    match = _URL_PATTERN.search(line)
                    if match:
                        url = match.group()
                        with self._lock:
                            self._url = url
                        url_found = True
                        logger.info(f"Tunnel URL: {url}")
                        if self._on_url:
                            self._on_url(url)

                # 检测错误日志
                if " ERR " in line and "Unable to reach the origin" in line:
                    logger.warning(f"cloudflared origin error: {line}")
                    if self._on_error:
                        self._on_error(line)

        except Exception as e:
            logger.exception(f"Monitor thread error: {e}")
        finally:
            # 进程结束
            ret = proc.poll() if proc is not None else None
            with self._lock:
                self._url = None
            if url_found:
                logger.info(f"cloudflared exited (code={ret})")
            else:
                # 这里必须把输出打出来：否则「没拿到域名就退出」在日志里是一个
                # 没有任何原因的黑洞（本次 429 限流就是这样被藏了一整天）。
                tail = "\n".join(self.recent_output()) or "<no output>"
                logger.error(
                    f"cloudflared exited without a URL (code={ret}), "
                    f"recent output:\n{tail}"
                )
            if not self._stopped:
                self._notify_stopped()

    def _notify_stopped(self) -> None:
        """把「进程没了」交给一个独立线程处理，而不是就地回调。

        就地回调会死：上层收到通知后要做的事是「停隧道 → 重启服务」，而停隧道
        要给本线程 join —— 线程 join 自己直接抛 ``RuntimeError: cannot join
        current thread``。那个异常从回调里一路冒出去，把回退动作切成两半：服务端
        还留在 127.0.0.1（手机连不上）、模式还标着 Cloudflare、界面永远停在
        「切换中…」。换到独立线程后，监控线程立即退出，上层 join 立刻返回。

        顺带解决第二个隐患：上层回退要重启服务端（秒级），原先它是在监控线程里
        跑的，期间管道没人读，cloudflared 的退出码与收尾输出都会被拖住。
        """
        cb = self._on_stopped
        if cb is None:
            return
        threading.Thread(
            target=cb, name="tunnel-stopped", daemon=True
        ).start()

    def stop(self) -> None:
        """停止 cloudflared 进程。"""
        with self._lock:
            self._stopped = True

        if self._process is not None:
            try:
                self._process.terminate()
                self._process.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=2.0)
            except Exception as e:
                logger.warning(f"Error stopping cloudflared: {e}")
            finally:
                self._process = None

        monitor = self._monitor_thread
        # 不能 join 自己：stop() 可能正被监控线程的停止回调驱动的回退流程调用
        # （虽然现在回调已挪到独立线程，这里仍留一道保险，代价是一个判断）。
        if (
            monitor is not None
            and monitor.is_alive()
            and monitor is not threading.current_thread()
        ):
            monitor.join(timeout=3.0)

        with self._lock:
            self._url = None

