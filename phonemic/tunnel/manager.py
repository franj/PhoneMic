"""
隧道管理器。
编排 CloudflareTunnel、服务端重启，处理自动回退。
"""

import logging
import threading
from typing import Callable, Optional, Sequence, Tuple

from phonemic.server.api import get_secret_path, restart_server
from phonemic.tunnel.attempts import DEFAULT_MAX_ATTEMPTS, clamp_max_attempts
from phonemic.tunnel.cloudflare import CloudflareTunnel
from phonemic.tunnel.keepalive import TunnelKeepalive
from phonemic.tunnel.mode import TunnelMode

logger = logging.getLogger(__name__)

#: cloudflared 没拿到域名就退出后的重试**节奏**（秒）。上限不再是它——试几次由
#: ``DEFAULT_MAX_ATTEMPTS`` / 用户设置 ``tunnel_max_attempts`` 决定；这里只描述
#: 间隔：第 1 次重试等 3 秒、第 2 次等 8 秒，再往后沿用最后一个间隔（8 秒）。
DEFAULT_RETRY_DELAYS: Tuple[float, ...] = (3.0, 8.0)

#: 被 Cloudflare 限流（429 / error code 1015）时的重试间隔（秒）。
#:
#: 429 的窗口实测是**秒级**——现场日志里首发撞限流、隔几秒再试就通了（时间戳
#: 相差 ~5s），所以固定 5 秒重试即可；重试次数跟着 ``max_attempts`` 走。
DEFAULT_RATE_LIMIT_DELAY: float = 5.0

#: 启动失败时最多尝试几次（**含首次**），用尽才弹失败框并回退局域网。
#:
#: 默认值与取值范围定义在 ``phonemic.tunnel.attempts``（配置层、设置页共用那份），
#: 这里从该模块导入；用户设置键为 ``tunnel_max_attempts``，1 表示不重试。


class TunnelManager:
    """
    隧道模式编排器。
    管理模式切换、隧道启停、服务端重启和自动回退。

    线程模型（改动前这里是两个竞态 + 一次死锁的来源，写清楚以免回退）：

    - ``_lock``：**只保护状态字段**（模式、代次、是否拿到过域名）。持锁期间不
      调用任何会阻塞或会回调的东西，尤其不调 ``tunnel.stop()``——它要 join
      监控线程，而监控线程会进来读状态。
    - ``_op_lock``：串行化整轮模式切换（重启服务端 + 起停隧道）。可能阻塞很久，
      但监控线程**从不**取它，所以 join 时不会互锁。
    - 代次 ``_attempt``：每次切换/重启自增。隧道回调一律带着自己出发时的代次
      回来，代次不匹配即丢弃——否则「用户已经切回局域网了，上一条隧道的迟到
      回调又把他拽去回退」这类幽灵动作会互相打架。
    """

    def __init__(
        self,
        port: int,
        bridge,
        lan_ip: str = "127.0.0.1",
        retry_delays: Sequence[float] = DEFAULT_RETRY_DELAYS,
        rate_limit_delay: float = DEFAULT_RATE_LIMIT_DELAY,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ):
        self._port = port
        self._bridge = bridge
        self._lan_ip = lan_ip
        self._tunnel = CloudflareTunnel()
        self._keepalive = TunnelKeepalive(on_state_change=self._on_keepalive_state)
        self._mode = TunnelMode.LAN
        self._on_url: Optional[Callable[[str], None]] = None
        self._on_error: Optional[Callable[[str], None]] = None
        self._on_mode_changed: Optional[Callable[[TunnelMode], None]] = None
        self._on_reachability: Optional[Callable[[bool], None]] = None
        self._url_obtained = False

        self._lock = threading.RLock()
        self._op_lock = threading.RLock()
        self._attempt = 0
        # 切换请求序号：每次 switch_mode 自增，后发请求取代先前尚未完成的切换。
        # 没有它时，CF 切换线程还没进 _op_lock、manager 仍停在 LAN，用户点回 LAN
        # 会被「模式相同」直接吞掉，随后 CF 线程照样把隧道拉起来。
        self._switch_seq = 0
        # 最近一次请求的目标模式；非 None 表示这轮切换还在进行中。
        # 它与 _mode 分开：_mode 是「当前已生效模式」，_pending_mode 是「用户想要
        # 去的地方」，后者没落定前，同一目标也不能当成空操作。
        self._pending_mode: Optional[TunnelMode] = None
        self._launch_count = 0
        self._attempt_cancel = threading.Event()
        self._retry_delays = tuple(retry_delays)
        self._rate_limit_delay = max(0.0, float(rate_limit_delay))
        self._max_attempts = clamp_max_attempts(max_attempts)

    @property
    def max_attempts(self) -> int:
        return self._max_attempts

    def set_max_attempts(self, value) -> None:
        """更新「最多尝试次数」（设置改动实时生效，无需重启）。"""
        with self._lock:
            self._max_attempts = clamp_max_attempts(value)

    @property
    def mode(self) -> TunnelMode:
        return self._mode

    def set_callbacks(
        self,
        on_url: Optional[Callable[[str], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        on_mode_changed: Optional[Callable[[TunnelMode], None]] = None,
        on_reachability: Optional[Callable[[bool], None]] = None,
    ) -> None:
        self._on_url = on_url
        self._on_error = on_error
        self._on_mode_changed = on_mode_changed
        self._on_reachability = on_reachability

    def switch_mode(self, mode: TunnelMode) -> bool:
        """
        切换到指定模式。
        在后台线程执行，避免阻塞 UI 线程。
        返回 True 表示切换已启动，False 表示模式相同无需切换。

        切换期间再次调用会**取代**尚未完成的切换（序号递增、旧代次作废）：
        最典型的场景是切 Cloudflare 过程中用户点回局域网——旧 CF 线程发现序号
        过期后自行退出，不会在局域网切完之后再把隧道拉起来。
        """
        with self._lock:
            if mode == self._mode and self._pending_mode is None:
                return True
            self._pending_mode = mode
            self._switch_seq += 1
            seq = self._switch_seq
            # 立刻作废旧尝试（重试线程看到取消信号即退出）；随后接管的目标线程
            # 会重新 begin_attempt。
            self._invalidate_attempt()

        def _run():
            try:
                if mode == TunnelMode.CLOUDFLARE:
                    self._switch_to_cloudflare(seq)
                else:
                    self._switch_to_lan(seq)
            except Exception as e:
                logger.exception(f"Mode switch error: {e}")
                if self._on_error:
                    self._on_error(str(e))

        threading.Thread(target=_run, daemon=True).start()
        return True

    def _is_switch_current(self, seq: Optional[int]) -> bool:
        """``seq`` 是否仍是最新一次切换请求（None = 内部调用，不受序号约束）。"""
        if seq is None:
            return True
        with self._lock:
            return seq == self._switch_seq

    def _clear_pending_mode(self, seq: Optional[int]) -> None:
        """本轮切换落定后清掉待处理目标；只清自己那一轮，别把新请求抹掉。"""
        with self._lock:
            if seq is None or seq == self._switch_seq:
                self._pending_mode = None

    def restart_service(self) -> None:
        """重启当前模式的服务（网络菜单「重启服务」）。

        与 switch_mode 的区别：模式不变也能执行。CF 模式下这替用户省掉了
        「先切到局域网、再切回 Cloudflare」那套操作——`switch_mode` 对「已是当前
        模式」直接返回，所以在 CF 状态下反复点 Cloudflare 是空操作，换不来新域名。

        **两种模式都作废旧身份**：重启会换新的密钥对与 secret 路径，手机端需要重新
        配对——扫码认证重新扫二维码，手动审批则在电脑上再点一次「允许」（手机端
        检测到旧身份失效后会自动发起）。LAN 模式同样如此——「重启服务」是用户明确
        发起的操作，语义就是「一切重来」，与 CF 保持一致。
        """

        def _run():
            try:
                self._restart_current()
            except Exception as e:
                logger.exception(f"Service restart error: {e}")
                if self._on_error:
                    self._on_error(str(e))

        threading.Thread(target=_run, daemon=True).start()

    def _restart_current(self) -> None:
        """按当前模式重启一次服务（在后台线程中执行）。"""
        with self._op_lock:
            # 先把旧隧道和保活收干净：CloudflareTunnel.start() 见到进程还活着会直接
            # 返回（"Tunnel already running"），不先 stop 就拿不到新域名。
            self._keepalive.stop()
            self._tunnel.stop()
            if self._mode == TunnelMode.CLOUDFLARE:
                self._switch_to_cloudflare()
            else:
                with self._lock:
                    self._invalidate_attempt()
                restart_server(self._lan_ip, self._port, self._bridge)
                # 借 mode_changed 通道发布「身份已更新」：上层据此重建 SecureChannel
                # （新 secret 路径 + 新密钥对 → 新二维码）并恢复菜单可用状态。
                # CF 分支不重复发——_switch_to_cloudflare 内部已经发过一次，
                # 两条路走同一个出口，避免各写一份重建逻辑。
                if self._on_mode_changed:
                    self._on_mode_changed(self._mode)

    # ---- Cloudflare 模式 ----

    def _switch_to_cloudflare(self, seq: Optional[int] = None) -> bool:
        """切换到 Cloudflare 模式。

        ``seq`` 非 None 时是 switch_mode 发起的一轮可取消切换：每一步都复核序号，
        被更晚的请求（典型是用户点回局域网）取代就立刻收手，既不启动 cloudflared，
        也不发送过期的 mode_changed。
        """
        with self._op_lock:
            if not self._is_switch_current(seq):
                logger.info("Skipping Cloudflare switch: superseded (seq=%s)", seq)
                return False

            if not self._tunnel.is_available():
                from phonemic.utils.i18n import I18n
                msg = I18n.instance().tr("tunnel.binary_not_found")
                logger.error(msg)
                self._fallback_to_lan(msg)
                return False

            with self._lock:
                if seq is not None and seq != self._switch_seq:
                    logger.info("Skipping Cloudflare switch: superseded (seq=%s)", seq)
                    return False
                self._mode = TunnelMode.CLOUDFLARE
                attempt, cancel = self._begin_attempt()

            restart_server("127.0.0.1", self._port, self._bridge)
            # 重启服务端要花一两秒，这期间用户可能已经点回局域网：此时本次切换
            # 作废，不能再发 CF 的 mode_changed，更不能去拉 cloudflared。
            if not self._is_switch_current(seq):
                logger.info(
                    "Cloudflare switch superseded during server restart (seq=%s)", seq
                )
                return False
            if self._on_mode_changed:
                self._on_mode_changed(TunnelMode.CLOUDFLARE)
            self._launch_tunnel(attempt, cancel)
            self._clear_pending_mode(seq)
            return True

    def _begin_attempt(self) -> Tuple[int, threading.Event]:
        """开一代新的隧道尝试，返回 (代次, 该代次的取消信号)。调用方需持 ``_lock``。

        上一代次的取消信号在这里被置位：还挂在 ``Event.wait`` 上的重试线程会
        立刻醒来并发现代次对不上，于是自行退出——用户切走了就不该再有隧道被
        偷偷拉起来。
        """
        self._attempt_cancel.set()
        self._attempt += 1
        self._launch_count = 0
        self._url_obtained = False
        self._attempt_cancel = threading.Event()
        return self._attempt, self._attempt_cancel

    def _invalidate_attempt(self) -> None:
        """作废当前代次（不再重试、丢弃迟到回调）。调用方需持 ``_lock``。"""
        self._attempt_cancel.set()
        self._attempt += 1
        self._launch_count = 0
        self._url_obtained = False

    def _launch_tunnel(self, attempt: int, cancel: threading.Event) -> None:
        """起一次 cloudflared（同一代次内可重复调用，即重试）。"""
        self._tunnel.set_callbacks(
            on_url=lambda url: self._on_tunnel_url(attempt, url),
            on_error=lambda err: self._on_tunnel_error(attempt, err),
            on_stopped=lambda: self._on_tunnel_stopped(attempt, cancel),
        )
        with self._lock:
            if attempt != self._attempt:
                logger.info(
                    "Skipping tunnel launch: attempt %s 已被 %s 取代",
                    attempt, self._attempt,
                )
                return
            self._launch_count += 1
            launch_no = self._launch_count
            self._url_obtained = False

        if launch_no > 1:
            logger.info(f"Restarting cloudflared (attempt={attempt}, #{launch_no})")

        # 起进程与模式切换必须串行。代次校验在 ``_lock`` 内做完、``start()`` 在锁
        # 外，中间这段空档足够用户切回局域网：``_switch_to_lan`` 早已 ``stop()``
        # 完毕，而这个刚拉起来的 cloudflared 再没人管——白占一个 quick tunnel
        # 配额，让下一次切换更容易撞 429。``_op_lock`` 是 RLock，
        # ``_switch_to_cloudflare`` 持锁进来时可重入。
        with self._op_lock:
            try:
                self._tunnel.start(self._port)
            except Exception as e:
                logger.exception(f"Failed to launch cloudflared: {e}")
                self._retry_or_fallback(attempt, cancel)
                return

            # 还有一条锁管不到的路：``stop()``（退出流程）只取 ``_lock``、不取
            # ``_op_lock``，能在上面这段里作废代次。再确认一次，代次过期就把刚起
            # 来的进程收掉——回调本来就有代次保护，这里单纯是不留孤儿进程。
            with self._lock:
                stale = attempt != self._attempt
            if stale:
                logger.warning(
                    "Tunnel launched after attempt %s was invalidated, stopping it",
                    attempt,
                )
                try:
                    self._tunnel.stop()
                except Exception as e:
                    logger.warning(f"Error stopping orphan cloudflared: {e}")

    def _on_tunnel_url(self, attempt: int, url: str) -> None:
        with self._lock:
            if attempt != self._attempt:
                logger.info(
                    "Ignoring tunnel URL from stale attempt %s (current %s)",
                    attempt, self._attempt,
                )
                return
            self._url_obtained = True
        # 公网地址一到手就启动保活：快隧道在无人访问时 20 分钟以上会被
        # Cloudflare 回收（域名随之失效），必须有真实 HTTP 流量持续打进来
        self._keepalive.start(url, get_secret_path())
        if self._on_url:
            self._on_url(url)

    def _on_tunnel_error(self, attempt: int, error: str) -> None:
        with self._lock:
            if attempt != self._attempt:
                return
        logger.error(f"Tunnel error: {error}")
        if self._on_error:
            self._on_error(error)

    def _on_tunnel_stopped(self, attempt: int, cancel: threading.Event) -> None:
        """cloudflared 进程没了（由独立线程回调，不是监控线程）。

        两条分支语义不同，必须分开：
        - **拿到过域名**：隧道跑到一半死了（CF 回收、网络断、进程被杀）。此时
          自动回退是错的——用户手机上的二维码还指着旧域名，突然把服务端搬回
          局域网只会让「隧道挂了」变成「整个连接没了」。只报错，把决定权留给
          用户（「重启服务」）。
        - **从没拿到域名**：启动就失败。先判断是否值得重试，重试次数用尽或撞上
          限流才回退。
        """
        with self._lock:
            if attempt != self._attempt:
                logger.info(
                    "Ignoring stale tunnel-stop event (attempt %s, current %s)",
                    attempt, self._attempt,
                )
                return
            obtained = self._url_obtained

        # 隧道进程已结束，保活失去意义（继续探测只会不断失败并刷无效告警）
        self._keepalive.stop()

        if obtained:
            logger.warning("cloudflared stopped unexpectedly (URL had been obtained)")
            from phonemic.utils.i18n import I18n
            # 带上尾部若干行：隧道「跑到一半死掉」的原因（Unauthorized: Tunnel
            # not found / connection error ...）只在 cloudflared 的 stderr 里，
            # 只报「进程意外退出」等于什么都没说。
            msg = self._format_failure(I18n.instance().tr("tunnel.crashed"))
            if self._on_error:
                self._on_error(msg)
            return

        self._retry_or_fallback(attempt, cancel)

    def _format_failure(self, head: str) -> str:
        """「一句结论 + 空行 + cloudflared 最后若干行」——弹窗的唯一形状。

        行数由 ``CloudflareTunnel.failure_tail`` 决定（8 行），完整 40 行仍进日志。
        没有输出时补一句「没有任何输出」：空白弹窗会让人以为是界面坏了。
        """
        from phonemic.utils.i18n import I18n
        tail = self._tunnel.failure_tail() or I18n.instance().tr("tunnel.no_output")
        return f"{head}\n\n{tail}"

    def _retry_or_fallback(self, attempt: int, cancel: threading.Event) -> None:
        """启动失败后的收口：还有尝试额度就重试，用尽才回退到局域网。

        ``_launch_count`` 是本代次已启动次数（含刚失败那次）。总尝试次数取自
        ``_max_attempts``（用户设置 ``tunnel_max_attempts``，默认 5，含首次）；
        达到上限才弹失败框。限流与普通失败的**节奏**不同，但额度共用同一份。
        """
        detail = self._tunnel.failure_detail()
        rate_limited = self._tunnel.is_rate_limited()
        with self._lock:
            if attempt != self._attempt:
                return
            launches = self._launch_count
            max_attempts = self._max_attempts

        if launches < max_attempts:
            delay = self._retry_delay_for(launches - 1, rate_limited)
            if delay is not None:
                retry_no = launches                # 即将进行的是第几次重试
                total_retries = max_attempts - 1
                if rate_limited:
                    logger.warning(
                        "cloudflared 被 Cloudflare 限流（%s），%g 秒后重试（第 %d/%d 次）",
                        detail or "无输出", delay, retry_no, total_retries,
                    )
                else:
                    logger.warning(
                        "cloudflared 未拿到域名（%s），%g 秒后重试（第 %d/%d 次）",
                        detail or "无输出", delay, retry_no, total_retries,
                    )
                self._schedule_retry(attempt, cancel, delay)
                return

        from phonemic.utils.i18n import I18n
        i18n = I18n.instance()
        head = i18n.tr("tunnel.rate_limited" if rate_limited else "tunnel.start_failed")
        logger.error(
            "Tunnel start failed (attempt=%s, launches=%d, rate_limited=%s): %s",
            attempt, launches, rate_limited, detail or "<no output>",
        )
        self._fallback_to_lan(self._format_failure(head))

    def _retry_delay_for(self, retry_index: int, rate_limited: bool) -> Optional[float]:
        """第 ``retry_index`` 次重试（从 0 数）该等几秒；不该重试返回 None。

        限流固定等 ``_rate_limit_delay``；普通失败走 ``_retry_delays`` 递增曲线，
        超出元组长度后沿用最后一个间隔。普通曲线为空元组表示「普通失败不重试」
        （用例靠它只验证限流那套节奏）。
        """
        if rate_limited:
            return self._rate_limit_delay
        if not self._retry_delays:
            return None
        return self._retry_delays[min(retry_index, len(self._retry_delays) - 1)]

    def _schedule_retry(
        self, attempt: int, cancel: threading.Event, delay: float
    ) -> None:
        """等 ``delay`` 秒后在同一代次内重起 cloudflared（服务端不重启）。"""

        def _run() -> None:
            if cancel.wait(delay):
                logger.info("Tunnel retry cancelled (mode switched)")
                return
            with self._lock:
                if attempt != self._attempt:
                    return
            self._launch_tunnel(attempt, cancel)

        threading.Thread(target=_run, name="tunnel-retry", daemon=True).start()

    # ---- 局域网模式 ----

    def _switch_to_lan(self, seq: Optional[int] = None) -> bool:
        """切换到局域网模式。返回服务端是否成功搬回局域网。

        ``seq`` 非 None 时先复核是否仍是最新请求；被更新的切换取代则直接让路。
        无论是否带 seq，都会作废隧道尝试并杀掉 cloudflared（用户中途取消时这是
        「立即停止切换」的落点）。

        **这里每一句都不能抛**：它既是用户手动切换的落点，也是自动回退的落点。
        早先 ``tunnel.stop()`` 抛 ``RuntimeError: cannot join current thread``
        时，restart_server 与 mode_changed 都没执行 ⇒ 服务端留在 127.0.0.1（手机
        连不上）、界面停在「切换中…」。所以停隧道单独兜住异常，剩下的步骤照走。

        重启服务端同理：端口没及时释放时它会 bind 失败，异常一样会把
        ``mode_changed`` 和错误上报挤掉，症状与上面完全相同。失败只记在返回值里，
        由调用方并进弹窗——**先让界面可用，再讲哪一步没成**。
        """
        with self._op_lock:
            with self._lock:
                if seq is not None and seq != self._switch_seq:
                    logger.info("Skipping LAN switch: superseded (seq=%s)", seq)
                    return True
                self._invalidate_attempt()
                self._mode = TunnelMode.LAN
                self._pending_mode = None

            self._keepalive.stop()
            try:
                self._tunnel.stop()
            except Exception as e:
                # 停不掉也要继续：服务端必须搬回局域网，否则手机彻底连不上
                logger.warning(f"Error stopping tunnel while switching to LAN: {e}")

            restart_ok = True
            try:
                restart_server(self._lan_ip, self._port, self._bridge)
            except Exception as e:
                restart_ok = False
                logger.exception(
                    f"Failed to restart server on {self._lan_ip}:{self._port}: {e}"
                )

            if self._on_mode_changed:
                self._on_mode_changed(TunnelMode.LAN)
            return restart_ok

    def _fallback_to_lan(self, reason: str = "") -> None:
        """自动回退到局域网模式，并把原因告诉用户。

        顺序是「先切模式、后报错」：``_switch_to_lan`` 末尾会发 mode_changed，
        界面据此解除「切换中」并恢复菜单；之后再弹错误框，用户面对的是一个可用
        的界面，而不是一个卡住的转圈。
        """
        logger.warning(f"Falling back to LAN mode{': ' + reason if reason else ''}")
        restart_ok = True
        try:
            restart_ok = self._switch_to_lan()
        except Exception as e:
            # 最后一道保险：上面已经逐句兜住，仍不许异常吃掉错误上报——界面收不到
            # 信号就会永远停在「切换中…」，而这正是本轮要根除的那个症状。
            restart_ok = False
            logger.exception(f"Unexpected error while switching to LAN: {e}")

        if not restart_ok:
            from phonemic.utils.i18n import I18n
            note = I18n.instance().tr("tunnel.lan_restart_failed", port=self._port)
            reason = f"{reason}\n\n{note}" if reason else note
        if reason and self._on_error:
            self._on_error(reason)

    # ---- 回调转发 ----

    def _on_keepalive_state(self, reachable: bool) -> None:
        """保活探测到公网入口可达性翻转（从保活线程回调，仅翻转时触发一次）。"""
        logger.info(f"Tunnel reachability changed: reachable={reachable}")
        if self._on_reachability:
            self._on_reachability(reachable)

    def stop(self) -> None:
        """停止隧道和清理。"""
        with self._lock:
            self._invalidate_attempt()   # 退出时不该还有重试线程在等着拉起隧道
        self._keepalive.stop()
        self._tunnel.stop()
