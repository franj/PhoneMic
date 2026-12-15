"""Cloudflare 隧道「最多尝试次数」的取值约束（单一真相源）。

次数**含首次尝试**，用尽才弹失败框并回退局域网。配置读入（SettingsManager）、
运行时入口（TunnelManager）与设置页控件（QSpinBox 范围）都从这里取，免得三处
各写一个 5 / 1 / 20 再互相抄一遍。
"""

#: 默认 5 次：Cloudflare 近期对无账号 quick tunnel 限流明显加剧，只试一两次
#: 常常正好卡在限流窗口里。
DEFAULT_MAX_ATTEMPTS: int = 5
MIN_MAX_ATTEMPTS: int = 1
MAX_MAX_ATTEMPTS: int = 20


def clamp_max_attempts(value) -> int:
    """把用户给出的次数夹到合法范围；非整数（含 bool）回落默认值。

    脏值不能直接进运行时：0 次等于失败立刻回退、999 次等于卡住一两个小时，
    ``True`` 虽是 ``int`` 子类但代表「开关」而非次数，必须当非法值处理。
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_MAX_ATTEMPTS
    return max(MIN_MAX_ATTEMPTS, min(MAX_MAX_ATTEMPTS, value))
