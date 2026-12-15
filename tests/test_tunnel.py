"""
CloudflareTunnel 单元测试。
使用 mock 模拟 subprocess 和文件系统，不依赖真实 cloudflared 二进制。
"""

import os
import subprocess
import threading
import time
from unittest.mock import MagicMock, patch, PropertyMock

import pytest

from phonemic.tunnel.base import TunnelProvider
from phonemic.tunnel.cloudflare import CloudflareTunnel, _URL_PATTERN


class TestUrlPattern:
    """测试 URL 正则解析。"""

    def test_matches_trycloudflare_url(self):
        line = '2026-08-23T07:25:46Z INF |  https://sectors-istanbul-refinance-princeton.trycloudflare.com'
        match = _URL_PATTERN.search(line)
        assert match is not None
        assert match.group() == 'https://sectors-istanbul-refinance-princeton.trycloudflare.com'

    def test_no_match_plain_text(self):
        assert _URL_PATTERN.search("hello world") is None

    def test_no_match_other_domain(self):
        assert _URL_PATTERN.search("https://example.com") is None

    def test_matches_in_multiline_output(self):
        output = (
            "INF Thank you for trying Cloudflare Tunnel.\n"
            "INF Requesting new quick Tunnel on trycloudflare.com...\n"
            'INF |  https://my-random-url-here.trycloudflare.com  |\n'
            "INF Version 2026.8.2\n"
        )
        for line in output.splitlines():
            match = _URL_PATTERN.search(line)
            if match:
                assert match.group() == 'https://my-random-url-here.trycloudflare.com'
                return
        pytest.fail("URL not found in output")


class TestBinaryDetection:
    """测试 cloudflared 二进制查找逻辑。"""

    def test_explicit_binary_path_exists(self, tmp_path):
        fake_bin = tmp_path / "cloudflared.exe"
        fake_bin.write_text("fake")
        tunnel = CloudflareTunnel(binary_path=str(fake_bin))
        assert tunnel.is_available() is True

    def test_explicit_binary_path_not_found(self):
        tunnel = CloudflareTunnel(binary_path="/nonexistent/cloudflared.exe")
        assert tunnel.is_available() is False

    @patch("shutil.which", return_value=None)
    @patch("phonemic.tunnel.cloudflare.get_bin_dir")
    def test_binary_not_installed(self, mock_bin_dir, mock_which):
        mock_bin_dir.return_value = type(p := MagicMock())() if False else MagicMock()
        mock_bin_dir.return_value.__truediv__ = MagicMock(return_value=MagicMock())
        mock_bin_dir.return_value.__truediv__.return_value.is_file.return_value = False
        tunnel = CloudflareTunnel()
        assert tunnel.is_available() is False

    @patch("shutil.which", return_value="/usr/local/bin/cloudflared")
    def test_binary_in_path(self, mock_which):
        tunnel = CloudflareTunnel()
        assert tunnel.is_available() is True


class TestTunnelLifecycle:
    """测试隧道启停生命周期。"""

    @pytest.fixture
    def fake_process(self):
        """模拟 Popen 对象。"""
        proc = MagicMock()
        proc.poll.return_value = None
        proc.stdout = iter([])
        proc.stderr = None
        return proc

    @patch("phonemic.tunnel.cloudflare.subprocess.Popen")
    @patch.object(CloudflareTunnel, "_find_binary", return_value="/fake/cloudflared")
    def test_start_creates_process(self, mock_binary, mock_popen, fake_process):
        mock_popen.return_value = fake_process
        tunnel = CloudflareTunnel()
        tunnel.start(12000)

        mock_popen.assert_called_once()
        cmd = mock_popen.call_args[0][0]
        assert "tunnel" in cmd
        assert "--url" in cmd
        assert "http://127.0.0.1:12000" in cmd
        assert "--no-autoupdate" in cmd
        assert tunnel.is_running() is True

    @patch("phonemic.tunnel.cloudflare.subprocess.Popen")
    @patch.object(CloudflareTunnel, "_find_binary", return_value="/fake/cloudflared")
    def test_stop_terminates_process(self, mock_binary, mock_popen, fake_process):
        mock_popen.return_value = fake_process
        tunnel = CloudflareTunnel()
        tunnel.start(12000)
        tunnel.stop()

        fake_process.terminate.assert_called_once()
        assert tunnel.is_running() is False

    @patch.object(CloudflareTunnel, "_find_binary", return_value=None)
    def test_start_without_binary_calls_error(self, mock_binary):
        tunnel = CloudflareTunnel()
        error_cb = MagicMock()
        tunnel.set_callbacks(on_error=error_cb)
        tunnel.start(12000)

        error_cb.assert_called_once()
        assert "not found" in error_cb.call_args[0][0].lower()


class TestUrlParsing:
    """测试从 cloudflared 输出解析 URL。"""

    @patch("phonemic.tunnel.cloudflare.subprocess.Popen")
    @patch.object(CloudflareTunnel, "_find_binary", return_value="/fake/cloudflared")
    def test_url_callback_fired(self, mock_binary, mock_popen):
        output_lines = iter([
            "INF Starting cloudflared\n",
            "INF |  https://test-tunnel-url.trycloudflare.com  |\n",
            "INF Registered tunnel connection\n",
            "",
        ])
        proc = MagicMock()
        proc.poll.return_value = None
        proc.stdout = output_lines

        mock_popen.return_value = proc
        tunnel = CloudflareTunnel()
        url_cb = MagicMock()
        tunnel.set_callbacks(on_url=url_cb)
        tunnel.start(12000)
        tunnel._monitor_thread.join(timeout=2.0)

        url_cb.assert_called_once_with("https://test-tunnel-url.trycloudflare.com")

    @patch("phonemic.tunnel.cloudflare.subprocess.Popen")
    @patch.object(CloudflareTunnel, "_find_binary", return_value="/fake/cloudflared")
    def test_no_url_in_output(self, mock_binary, mock_popen):
        output_lines = iter([
            "INF Starting cloudflared\n",
            "ERR some error\n",
            "",
        ])
        proc = MagicMock()
        proc.poll.return_value = 1
        proc.stdout = output_lines

        mock_popen.return_value = proc
        tunnel = CloudflareTunnel()
        url_cb = MagicMock()
        tunnel.set_callbacks(on_url=url_cb)
        tunnel.start(12000)
        tunnel._monitor_thread.join(timeout=2.0)

        url_cb.assert_not_called()
        assert tunnel.get_url() is None


class TestCrashDetection:
    """测试进程崩溃检测。"""

    def _wait(self, predicate, timeout=2.0):
        """等一个条件成立（停止回调现在跑在独立线程上，不再是监控线程）。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()

    @patch("phonemic.tunnel.cloudflare.subprocess.Popen")
    @patch.object(CloudflareTunnel, "_find_binary", return_value="/fake/cloudflared")
    def test_on_stopped_callback_on_crash(self, mock_binary, mock_popen):
        proc = MagicMock()
        proc.poll.return_value = 1
        proc.stdout = iter(["",])

        mock_popen.return_value = proc
        tunnel = CloudflareTunnel()
        stopped = threading.Event()
        tunnel.set_callbacks(on_stopped=stopped.set)
        tunnel.start(12000)
        tunnel._monitor_thread.join(timeout=2.0)

        assert stopped.wait(2.0) is True

    @patch("phonemic.tunnel.cloudflare.subprocess.Popen")
    @patch.object(CloudflareTunnel, "_find_binary", return_value="/fake/cloudflared")
    def test_on_stopped_not_called_on_manual_stop(self, mock_binary, mock_popen):
        block = threading.Event()

        def blocking_lines():
            while not block.is_set():
                yield "\n"
            return

        proc = MagicMock()
        proc.poll.return_value = 0
        proc.stdout = blocking_lines()
        # 假进程的 stdout 是个"永不结束"的生成器，只有 terminate 才会让它收尾。
        # 让 terminate 顺手放行这个生成器，stop() 里的 join 就能立刻满足；
        # 顺带钉住顺序：stop() 必须先置 _stopped 再 terminate，否则监控线程在
        # finally 里看到的是"没被手动停"，会误报 on_stopped（本用例正是拦这个）。
        # 旧写法把 block.set() 放在 stop() 之后 ⇒ join 必然等满 3s，白赔三秒。
        proc.terminate.side_effect = lambda: block.set()

        mock_popen.return_value = proc
        tunnel = CloudflareTunnel()
        stopped_cb = MagicMock()
        tunnel.set_callbacks(on_stopped=stopped_cb)
        tunnel.start(12000)
        tunnel.stop()
        tunnel._monitor_thread.join(timeout=2.0)

        # 回调是异步派发的，给它一个明确的窗口再断言"没被调用"
        assert self._wait(lambda: stopped_cb.called, timeout=0.3) is False


class TestDiagnostics:
    """失败原因必须留得下来（否则「为什么起不来」永远是日志里的黑洞）。"""

    def test_failure_tail_keeps_the_tail_in_order(self):
        """取的是**最后** N 行、顺序不变、时间戳压成 HH:MM:SS。

        N 由用例自己给（``failure_tail(5)``），不抄默认值：调 ``_TAIL_LINES`` 时
        这条不该跟着红。它要拦的是 ``[-8:]`` 误写成 ``[:8]`` 那种——弹窗有内容，
        但全是启动横幅，看着正常其实全错。
        """
        tunnel = CloudflareTunnel()
        for minute in range(12):
            tunnel._record(f"2026-12-14T14:45:{minute:02d}Z INF line {minute}")

        lines = tunnel.failure_tail(5).splitlines()

        assert len(lines) == 5
        assert lines[0] == "14:45:07 INF line 7"     # 最后 5 行：7..11
        assert lines[-1] == "14:45:11 INF line 11"

    def test_default_tail_stays_a_handful(self):
        """默认值只钉「别把缓冲全倒出来」，不钉具体 8 行。

        要的是弹窗不用滚动：8 行、10 行都算对，改成 40 才算错。断言等值会把
        调参成本转嫁给测试（改一次得改两处），而上界只在那条真回归上开口。
        """
        tunnel = CloudflareTunnel()
        for minute in range(50):          # 超过缓冲长度，确认取的是尾部
            tunnel._record(f"2026-12-14T14:45:{minute % 60:02d}Z INF line {minute}")

        count = len(tunnel.failure_tail().splitlines())

        assert 0 < count <= 12

    def test_failure_tail_empty_without_output(self):
        assert CloudflareTunnel().failure_tail() == ""

    def test_failure_tail_truncates_long_line(self):
        """cloudflared 偶尔打超长行；弹窗宽度不能被它撑爆。"""
        tunnel = CloudflareTunnel()
        tunnel._record("ERR " + "x" * 2000)

        assert len(tunnel.failure_tail().splitlines()[0]) <= 300

    @pytest.mark.parametrize(
        "lines, needle",
        [
            pytest.param(
                ["ERR failed to request quick Tunnel: 429 Too Many Requests"],
                "429",
                id="plain-429",
            ),
            pytest.param(
                [
                    "2026-12-14T14:45:39Z ERR Error unmarshaling QuickTunnel response: "
                    "error code: 1015",
                    'error="invalid character \'e\' looking for beginning of value" '
                    'status_code="429 Too Many Requests"',
                ],
                "1015",
                id="real-1015",
            ),
            pytest.param(
                [
                    "2026-12-15T03:50:36Z INF Requesting new quick Tunnel on trycloudflare.com...",
                    "quick tunnel provisioning failed with status 429",
                ],
                "status 429",
                id="real-2026.12",
            ),
        ],
    )
    def test_rate_limit_detection(self, lines, needle):
        """限流的几种长相都要认：直白的 429、现场那条「看着像解析 bug」的 1015，
        以及 2026.12.0 起改成的无 ERR 前缀短句。

        1015 尤其重要：``Error unmarshaling`` / ``invalid character`` 会让人以为
        是程序自己的 bug，真因在末端的 ``status_code="429"`` 与 ``error code:
        1015``。新版短句则没有 ``ERR`` 标记，靠 ``429`` 本身命中。
        """
        tunnel = CloudflareTunnel()
        for line in lines:
            tunnel._record(line)

        assert tunnel.is_rate_limited() is True
        assert needle in tunnel.failure_detail()

    def test_success_line_is_not_rate_limited(self):
        """别把「能连上」误判成限流——否则正常隧道也会被拖进限流那道节奏。"""
        tunnel = CloudflareTunnel()
        tunnel._record("INF |  https://ok.trycloudflare.com  |")

        assert tunnel.is_rate_limited() is False


class TestStopFromMonitorThread:
    """回归：停止回调驱动的回退会调 stop()，而 stop() 要 join 监控线程。

    改前监控线程就地回调上层 ⇒ 上层 stop() ⇒ ``join(current_thread)`` 抛
    ``RuntimeError: cannot join current thread``，回退被切成两半（服务端留在
    127.0.0.1、界面卡在「切换中…」）。
    """

    @patch("phonemic.tunnel.cloudflare.subprocess.Popen")
    @patch.object(CloudflareTunnel, "_find_binary", return_value="/fake/cloudflared")
    def test_stop_inside_stopped_callback_does_not_raise(self, mock_binary, mock_popen):
        proc = MagicMock()
        proc.poll.return_value = 1
        proc.stdout = iter(["ERR boom\n"])
        mock_popen.return_value = proc

        tunnel = CloudflareTunnel()
        errors = []
        done = threading.Event()

        def on_stopped():
            try:
                tunnel.stop()          # 回退路径的真实动作
            except Exception as e:     # noqa: BLE001 - 这里正是要断言"不抛"
                errors.append(e)
            finally:
                done.set()

        tunnel.set_callbacks(on_stopped=on_stopped)
        tunnel.start(12000)
        tunnel._monitor_thread.join(timeout=2.0)

        assert done.wait(2.0) is True      # 回调确实跑了（不是"没跑所以没抛"）
        assert errors == []

