"""toyjob 用的小算式（测试 collect_sources 能顺着相对 import 找到它）。"""


def ema(values, alpha):
    out, cur = [], None
    for v in values:
        cur = v if cur is None else alpha * v + (1 - alpha) * cur
        out.append(cur)
    return out
