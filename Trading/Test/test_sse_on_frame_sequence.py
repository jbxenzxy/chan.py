# -*- coding: utf-8 -*-
"""
SSE 帧 → 事件 时序守护（SseSource._on_frame）
================================================
被测对象：`Trading/Source/SSE.py::SseSource._on_frame` —— 「一帧 SSE JSON 快照
→ bar / signal 事件」的唯一入口（`events()` 在循环里逐帧调用它）。

为什么要单独钉这一层：
    App 侧的边界假 K 线修复（预览根对齐数据源、按 `_preview` 标记剥离）只保证
    **送上线的快照里没有假根**；引擎侧到底把哪一根 bar 当成「已确认」、边界帧
    上会不会把假根漏给引擎、信号新鲜度判据在边界帧算出的距离是多少，全在
    `_on_frame` 里。改动前后这一层没有任何用例（全仓 `_on_frame` 仅命中实现自身）。

本测试喂的都是**剥离后的干净帧序列**（klines 元素不带 `_preview`），锁定五条：

  ① confirmed 模式延迟一根：第 N 帧的 bar 要等第 N+1 帧到达才 yield，
     且 yield 的是**上一帧的末根**（不是本帧的）
  ② 边界帧不产假根：壁钟已过 10:15、但快照末根仍是 10:14 ⇒ 永不 yield 10:15
  ③ 新鲜度过滤按根数：边界帧最新根 10:14 时，归属 10:13 的 bsp（距离 1 根 =
     容差边界）放行，归属 10:12 的 bsp（距离 2 根）丢弃
     —— P2-1 回测要覆盖的正是这一档：修复后边界帧的最新根不再被假根顶到下一
     分钟，距离 1 根的信号由「距离 2、丢弃」变成「距离 1、放行」
  ④ 帧内幂等：同一 bsp 连发两帧只 yield 一次（`_frame_keys` 集合去重）
  ⑤ bar_mode=last：不做延迟，每帧立即 yield 本帧末根

跑法：python Trading/Test/test_sse_on_frame_sequence.py
"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))


def _locate_tg_root() -> str:
    d = _HERE
    for _ in range(5):
        if os.path.basename(d) == "Trading" and os.path.isfile(os.path.join(d, "__init__.py")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return ""


_TG_ROOT = os.environ.get("TRADER_GATEWAY_HOME", "") or _locate_tg_root()
if not _TG_ROOT:
    print("✗ 找不到 Trading 包。")
    raise SystemExit(2)
_REPO_ROOT = os.path.dirname(_TG_ROOT)
sys.path.insert(0, _REPO_ROOT)

from Trading.Source.SSE import SseSource  # noqa: E402


_PASS = 0
_FAIL = 0


def check(name, got, expected):
    global _PASS, _FAIL
    ok = got == expected
    print(("✓" if ok else "✗") + " " + name + ("  -> {}".format(got) if not ok else ""))
    if ok:
        _PASS += 1
    else:
        _FAIL += 1


# ── 固定时间轴：5m 周期，10:12 起，每根 +300000ms ──────────────────────
BAR_MS = 5 * 60 * 1000
T0 = 1796000000000          # 任意固定基准（不依赖当前时钟）
IDX_1012, IDX_1013, IDX_1014, IDX_1015 = 0, 1, 2, 3


def _ts(i):
    return T0 + i * BAR_MS


def _date(i):
    # 只求可读且逐根唯一，不做真实日历换算（判据全走 timestamp）
    return "2026-12-03 10:{:02d}:00".format(12 + i)


def _k(i, vol=0, close=4000.5):
    """一根干净 K 线（不带 _preview —— 剥离后的形态）。"""
    return {"date": _date(i), "timestamp": _ts(i),
            "open": 4000.0, "high": 4001.0, "low": 3999.0,
            "close": close, "vol": vol}


def _bsp(i, btype="1", is_buy=True):
    return {"date": _date(i), "timestamp": _ts(i), "type": btype,
            "is_buy": is_buy, "price": 4000.0, "high": 4001.0, "low": 3999.0,
            "fractal_low": 3999.0, "fractal_high": 4001.0}


def _src(**params):
    p = {"freq": "5m"}
    p.update(params)
    return SseSource(p, None)


def _bars(events):
    return [ev[1].timestamp for ev in events if ev[0] == "bar"]


def _signals(events):
    return [ev[1].key for ev in events if ev[0] == "signal"]


# ── ① + ② 延迟一根 / 边界帧不产假根 ──────────────────────────────────
def test_confirmed_delay_and_no_boundary_bar():
    src = _src()
    got = []

    # 帧1：末根 10:13（首帧只登记，不 yield）
    got += list(src._on_frame({"klines": [_k(IDX_1012, 300), _k(IDX_1013, 412)]}))
    check("① 首帧不产 bar", _bars(got), [])

    # 帧2：末根变 10:14 ⇒ 顶出 10:13
    got += list(src._on_frame({"klines": [_k(IDX_1012, 300), _k(IDX_1013, 412),
                                          _k(IDX_1014, 518)]}))
    check("① 帧2 顶出上一帧末根 10:13", _bars(got), [_ts(IDX_1013)])

    # 帧3：同 ts 价格更新，不 yield
    got += list(src._on_frame({"klines": [_k(IDX_1012, 300), _k(IDX_1013, 412),
                                          _k(IDX_1014, 520)]}))
    check("① 同根刷新不产 bar", _bars(got), [_ts(IDX_1013)])

    # 帧4：末根变 10:15 ⇒ 顶出 10:14（此时 10:14 已是真实确认值 vol=520）
    got += list(src._on_frame({"klines": [_k(IDX_1012, 300), _k(IDX_1013, 412),
                                          _k(IDX_1014, 520), _k(IDX_1015, 2305)]}))
    check("① 帧4 顶出 10:14", _bars(got), [_ts(IDX_1013), _ts(IDX_1014)])

    # 帧5：壁钟已过 10:15 之后又来一帧，末根仍是 10:15（未闭合）⇒ 不 yield 10:15
    got += list(src._on_frame({"klines": [_k(IDX_1012, 300), _k(IDX_1013, 412),
                                          _k(IDX_1014, 520), _k(IDX_1015, 2305),
                                          _k(IDX_1015, 2310)]}))
    check("① 未闭合根不提前 yield（帧5）", _bars(got), [_ts(IDX_1013), _ts(IDX_1014)])
    check("② 全程不出现 10:15 的 bar（边界假根）",
          _ts(IDX_1015) in _bars(got), False)

    # 帧6：末根再进一格 ⇒ 这时才顶出 10:15
    got += list(src._on_frame({"klines": [_k(IDX_1012, 300), _k(IDX_1013, 412),
                                          _k(IDX_1014, 520), _k(IDX_1015, 2310),
                                          _k(4, 900)]}))
    check("② 下一帧才顶出 10:15（且是确认值）",
          _bars(got)[-1], _ts(IDX_1015))
    check("② 顶出后 10:15 的 vol 是确认值 2310", got[-1][1].vol, 2310)


# ── ③ 新鲜度过滤：边界帧上距离 1 根放行、距离 2 根丢弃 ────────────────
def test_signal_freshness_on_boundary_frame():
    src = _src()
    # 只喂一帧：最新根 = 10:14（修复后的边界帧形态 —— 没有假根把 latest 顶到 10:15）
    evs = list(src._on_frame({
        "klines": [_k(IDX_1012, 300), _k(IDX_1013, 412), _k(IDX_1014, 518)],
        "bsps": [_bsp(IDX_1012), _bsp(IDX_1013)],
    }))
    keys = _signals(evs)
    check("③ 边界帧最新根 = 10:14", int(src._last_ts), _ts(IDX_1014))
    check("③ 归属 10:13（距离 1 根）放行", _bsp(IDX_1013)["date"] + "|1|B" in keys, True)
    check("③ 归属 10:12（距离 2 根）丢弃", _bsp(IDX_1012)["date"] + "|1|B" in keys, False)
    check("③ 只 yield 一条 signal", len(keys), 1)

    # 对照：若 latest 被顶到 10:15（旧版假根形态），距离 1 根的 10:14 才放行
    src2 = _src()
    evs2 = list(src2._on_frame({
        "klines": [_k(IDX_1012, 300), _k(IDX_1013, 412), _k(IDX_1014, 518),
                   _k(IDX_1015, 0)],
        "bsps": [_bsp(IDX_1013)],
    }))
    check("③ 对照：latest 顶到 10:15 时，10:13（距离 2 根）被丢弃",
          _signals(evs2), [])


# ── ④ 帧内幂等 ────────────────────────────────────────────────────────
def test_signal_idempotent_within_frame():
    src = _src()
    payload = {"klines": [_k(IDX_1012, 300), _k(IDX_1013, 412)],
               "bsps": [_bsp(IDX_1013)]}
    first = _signals(list(src._on_frame(payload)))
    second = _signals(list(src._on_frame(payload)))
    check("④ 首帧 yield 一条", len(first), 1)
    check("④ 同帧内容重复投递不再 yield", second, [])


# ── ⑤ bar_mode=last 立即交付 ─────────────────────────────────────────
def test_bar_mode_last():
    src = _src(bar_mode="last")
    evs = list(src._on_frame({"klines": [_k(IDX_1012, 300), _k(IDX_1013, 412)]}))
    check("⑤ last 模式首帧即 yield 末根", _bars(evs), [_ts(IDX_1013)])
    evs2 = list(src._on_frame({"klines": [_k(IDX_1012, 300), _k(IDX_1013, 415)]}))
    check("⑤ last 模式同根刷新也 yield", _bars(evs2), [_ts(IDX_1013)])


def main():
    print("=" * 60)
    print("SseSource._on_frame 时序守护（无预览根帧序列）")
    print("=" * 60)
    test_confirmed_delay_and_no_boundary_bar()
    print()
    test_signal_freshness_on_boundary_frame()
    print()
    test_signal_idempotent_within_frame()
    print()
    test_bar_mode_last()

    print("\n" + "=" * 60)
    print("结果: {} 通过 / {} 失败".format(_PASS, _FAIL))
    print("=" * 60)
    sys.exit(1 if _FAIL else 0)


if __name__ == "__main__":
    main()
