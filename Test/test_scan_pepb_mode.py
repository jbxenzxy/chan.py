# -*- coding: utf-8 -*-
"""「PE-Band」扫描模式（scan mode = "pepb"）护栏
====================================================================
需求（2026-12-06，用户指定）：
  ⑴ 扫描模式在「买/卖点」**之前**新增「PE-Band」；
  ⑵ 扫描来源可选 自选股 / 成分股 / 全A股（板块指数2/3 是行业指数，灰掉）；
  ⑶ 扫描周期与「最近N根」**都灰化**（本模式不吃 K 线周期，也不吃 N）；
  ⑷ 命中判据：个股 PE-Band 图（默认 10Y）里，**最新股价（白线最新值）≤ D 线最新值**，
     D 线 = 五档带线里**倒数第二低**那条（E = 最低、C = 区间中位数）；
  ⑸ 结果按**当前 PE 降序**排列。

判据的等价变形（本功能成立的前提，必须钉死）：
  同一交易日上 ``D线价格 = mults[1] × (收盘 / PE)``，而 ``收盘 = PE × (收盘 / PE)``
  ⇒ ``收盘 ≤ D线价格`` **⟺** ``PE ≤ mults[1]``。所以扫描只需 PE 一侧的数，
  与「白线压在 D 线下方」是同一个判定，不是近似（②d 用面板 payload 逐票验证）。

六段守护
--------------------------------------------------------------------
  ① 后端 worker 层（打桩 `pepb_scan_levels`，跑真 `scanner.scan_one`）：
     命中行字段 / 未命中 / 不参评（skipped + reason）/ 港股 / 取数异常，
     以及**两条模式级护栏**：`analyze_stock` 一次都不许调（本模式不建 K 线）、
     `freq` 与 `recent` 传什么都只按 10Y 日频判（周期控件已灰）。
  ② 判据与档位（打桩取数，跑真 `AppPEPB.pepb_scan_levels`）：
     D = mults[1]（不是 mults[3]、也不是 median）、边界含「≤」、亏损期 /
     数据过旧 / 历史不足三类不参评、与面板 `call_pepb` 的 mults **逐位相等**、
     与面板 payload 的「收盘 vs D线价格」判定**同解**。
  ③ 前端真函数（node 抽 app.js 真代码）：当前 PE 降序 / 列文案 `PE …`+`D …` /
     `↓x.x%` 标签 / 年限标签只在不足 10 年时出现 / **不出 120 日均线列** /
     汇总行与口径行 / 空态。
  ④ 接线与 DOM：选项位置（fx_d 之后、bsp 之前）、标题「PE-Band · 10Y」、
     `updateScanRecentDisabled` 同时灰「最近N根」与「扫描周期」并灰掉板块指数来源、
     持久化白名单、后端分流点在 `analyze_stock` **之前**、CSS 两个新列存在。
  ⑤ v5 加固：`F10Client(base_url=…)` IPv4 直连（TTL 缓存 + DNS 失败回退不缓存）、
     传输层异常（TransportError/TimeoutError）收敛为 `DataFetchError` 且真 bug
     原样穿透、熔断「暂停 120s」提示经 `.mute` 独占标记跨进程只打一行。
  ⑥ v6 加固：估值网关走**长连接**（每线程一条 `HTTPConnection`）。报文与
     `F10Client.stock_pepb_percentile` 逐字节一致、一票 3 页 = 1 次建连、
     陈旧连接静默换新、timeout **不**静默重连（交页级重试）、HTTP 5xx 归可重试、
     闲置超阈值换连接、两线程各一条、取数入口不再自建 F10Client。

样本：合成 10Y 序列（min=20 / 中位数=27.5 ⇒ 五档 20/23.75/27.5/31.25/35）。
跑法：`python Test/test_scan_pepb_mode.py`（退出码 0/1 即判决）
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from App import AppPEPB                                  # noqa: E402
from App import AppScan as _sc                           # noqa: E402
from App import AppUtils                                 # noqa: E402
from App.AppErrors import DataFetchError                 # noqa: E402

APPJS = os.path.join(ROOT, "Frontend", "app.js")
APPHTML = os.path.join(ROOT, "Frontend", "app.html")
APPCSS = os.path.join(ROOT, "Frontend", "app.css")
APPSCAN = os.path.join(ROOT, "App", "AppScan.py")
APP_PEPB = os.path.join(ROOT, "App", "AppPEPB.py")

_OK = []


def check(name, cond, detail=""):
    _OK.append(bool(cond))
    print(("  [PASS] " if cond else "  [FAIL] ") + name +
          ("" if cond else "  —— " + str(detail)[:300]))
    return cond


def _extract_fn(src, fn_name, indent="        "):
    """按花括号配平抽一个函数（兼容单行 / 多行）。"""
    m = re.search(re.escape(indent) + r"function " + fn_name + r"\(", src)
    assert m, "抽取失败: " + fn_name
    i = src.index("{", m.end())
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[src.rfind("\n", 0, m.start()) + 1:j + 1]
    raise AssertionError("花括号不配平: " + fn_name)


def _extract_window_fn(src, name, indent="        "):
    """抽 `window.<name> = function(...) {...}`（花括号配平）。"""
    m = re.search(re.escape(indent) + r"window\." + re.escape(name) + r"\s*=\s*function\s*\(", src)
    assert m, "抽取失败: window." + name
    i = src.index("{", m.end())
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[src.rfind("\n", 0, m.start()) + 1:j + 1]
    raise AssertionError("花括号不配平: window." + name)


def _extract_def(src, name, indent="    "):
    """按缩进切一个 Python 函数/方法体（到下一个**同缩进** def 或文件尾）。

    `_extract_fn` 只认 JS 的 `function` 关键字，Python 侧是 `def`；方法体缩进
    4 空格、模块级函数 0 空格，两者都要能抽（④o / ④p 各用一种）。
    """
    pat = r"(?m)^" + re.escape(indent) + r"(?:async\s+)?def\s+" + re.escape(name) + r"\("
    m = re.search(pat, src)
    assert m, "抽取失败: " + name
    nxt = re.search(r"(?m)^" + re.escape(indent) + r"(?:async\s+)?def\s+\w+\(", src[m.end():])
    return src[m.start():m.end() + nxt.start()] if nxt else src[m.start():]


# ══════════════════════════════════════════════════════════════════════
# ① 后端 worker 层：命中 / 未命中 / 不参评 / 异常
# ══════════════════════════════════════════════════════════════════════
def _lv(**over):
    """一份「算得出且命中」的判定结果（形状即 pepb_scan_levels 的返回）。"""
    base = {
        "ok": True, "eligible": True, "hit": True, "at_e": False,
        "current_pe": 23.02, "d_pe": 24.4978, "e_pe": 17.6616, "c_pe": 31.3341,
        "mults": [17.6616, 24.4978, 31.3341, 38.1704, 45.0066],
        "pe_min": 17.6616, "pe_median": 31.3341,
        "pct_below_d": 6.03, "pct_to_e": 23.28, "days": 2428, "dropped": 0,
        "start_date": "2016/12/06", "end_date": "2026/12/04",
        "years": 9.99, "window": "10Y",
    }
    base.update(over)
    return base


def _run_pepb(code="600519", prefix="1", freq="d", recent="1"):
    """跑真 scan_one(mode="pepb")，只把判定函数换成桩；返回 (row, 收到的参数)。"""
    calls = []
    orig = AppPEPB.pepb_scan_levels

    def fake(market, cd, window="10Y"):
        calls.append((market, cd, window))
        return dict(_LV_CURRENT[0])

    AppPEPB.pepb_scan_levels = fake
    try:
        row = _sc.scanner.scan_one(code, freq=freq, prefix=prefix, recent=recent,
                                   source="zxg", mode="pepb")
    finally:
        AppPEPB.pepb_scan_levels = orig
    return row, calls


_LV_CURRENT = [_lv()]


def _reset_gate():
    """清「进程内计数 + 跨进程账本 + 读缓存」三处熔断状态（用例间隔离）。

    熔断账本是共享文件，前一个用例写入的慢失败会让后一个用例一开局就处于
    熔断态 —— 不清就是假失败，而清了才测得出被测行为本身。
    """
    _sc._GATE_FAILS.update({"streak": 0, "tripped_at": 0.0})
    _sc._GATE_SHARED_CACHE.update({"at": 0.0, "n": 0})
    AppPEPB._F10_BASE_V4.update(at=0.0, url=None)  # v5：IPv4 直连缓存一并隔离
    try:
        open(_sc._gate_shared_path(), "w").close()
        if os.path.exists(_sc._gate_mute_path()):
            os.unlink(_sc._gate_mute_path())
    except OSError:
        pass


def part1():
    print("══ ① 后端 worker 层：行形状与两条模式级护栏 ══")

    # ── 命中行 ──
    _LV_CURRENT[0] = _lv()
    analyzed = []
    orig_analyze = _sc._m.analyze_stock

    def _no_analyze(qualified_code, **kw):
        analyzed.append(qualified_code)
        return {"error": "PE-Band 模式不该调 analyze_stock"}

    _sc._m.analyze_stock = _no_analyze
    try:
        row, calls = _run_pepb()
    finally:
        _sc._m.analyze_stock = orig_analyze

    check("①a 命中行：is_pepb 为真且带市场前缀（sh600519）",
          row.get("is_pepb") is True and row.get("code") == "sh600519", row)
    check("①b 命中行带齐展示字段（当前PE / D线 / E / C / 到E跌幅 / 压线布尔 / 窗口 / 年限 / 起止）",
          row.get("current_pe") == 23.02 and row.get("d_pe") == 24.4978
          and row.get("e_pe") == 17.6616 and row.get("c_pe") == 31.3341
          and row.get("pct_to_e") == 23.28 and row.get("at_e") is False
          and row.get("pe_window") == "10Y"
          and row.get("pe_years") == 9.99 and row.get("pe_start") == "2016/12/06"
          and row.get("pe_end") == "2026/12/04", row)
    check("①b2 展示行**不带** pct_below_d（分母是 D，与到 E 线的跌幅不是同一个量，"
          "2026-12-06 起只留在判定函数的返回里作统计）",
          "pct_below_d" not in row, sorted(row))
    check("①c 命中行 freq 恒为 d（本模式是日频估值，不吃扫描周期）",
          row.get("freq") == "d", row.get("freq"))
    check("①d 命中行**不带** 120 日均线字段（本模式不加载 K 线，不冒充那列）",
          "ma120_val" not in row and "below_ma120" not in row, sorted(row))
    check("①e 收口仍补 float_mc（跨模式展示列由 scan_one 统一补）",
          "float_mc" in row, sorted(row))
    check("①f 判定函数收到的窗口恒为 10Y（默认窗口，不是页面周期）",
          calls == [("sh", "600519", "10Y")], calls)

    # ── 两条模式级护栏 ──
    check("①g **一次都不调 analyze_stock**（PE-Band 是唯一不建 K 线的模式）",
          analyzed == [], analyzed)
    _LV_CURRENT[0] = _lv()
    row_5m, calls_5m = _run_pepb(freq="5m", recent="99")
    check("①h 周期/最近N根传 5m & 99 也不改判据（窗口仍 10Y、结果与日频逐字相同）",
          calls_5m == [("sh", "600519", "10Y")] and row_5m == row,
          (calls_5m, row_5m == row))

    # ── 未命中 ──
    _LV_CURRENT[0] = _lv(hit=False)
    row2, _ = _run_pepb("000001", prefix="0")
    check("①i 未命中：只回 code + is_pepb=False（与连涨/RSI 同款，不进结果列表）",
          row2.get("is_pepb") is False and row2.get("code") == "sz000001"
          and "error" not in row2 and not row2.get("skipped"), row2)

    # ── 不参评（亏损期 / 数据过旧 / 历史不足）──
    for reason in ("亏损期（最新 PE -67.4743 ≤ 0）", "数据过旧（最后一条 2019/06/28）",
                   "历史不足（120 个交易日 < 250）"):
        _LV_CURRENT[0] = {"ok": True, "eligible": False, "hit": False, "reason": reason}
        r, _ = _run_pepb()
        check("①j 不参评「%s」→ skipped=True + 原因为后端原话（计入面板「跳过」）"
              % reason.split("（")[0],
              r.get("skipped") is True and r.get("reason") == reason
              and r.get("is_pepb") is False and "error" not in r, r)

    # ── 非个股（指数 / ETF / 可转债）：跳过，且**不**写跳过明细 ──
    _LV_CURRENT[0] = {"ok": True, "eligible": False, "hit": False,
                      "non_stock": True, "reason": "非个股（指数 / 基金 / 债券）"}
    sess = _sc.new_scan_session()[1]
    try:
        _sc.clear_scan_skip(sess.token)
        r_ns, _ = _run_pepb("880008", prefix="1")
        skips_ns = _sc.scan_skip_snapshot(sess.token)
    finally:
        _sc.drop_scan_session(sess.token)
    check("①j2 非个股（指数 / ETF）→ skipped=True 且**不是** error 行"
          "（用户口径：直接跳过，不写「取数失败」）",
          r_ns.get("skipped") is True and r_ns.get("is_pepb") is False
          and "error" not in r_ns and "非个股" in (r_ns.get("reason") or ""), r_ns)
    check("①j3 非个股**不进**跳过明细（全 A 股里指数/ETF 上千只，逐条会把真异常淹掉）",
          skips_ns == [], skips_ns)

    # ── 881 行业指数（板块指数2/3）：源码前缀 "1" 映射到 sh，按正常命中行出结果 ──
    _LV_CURRENT[0] = _lv()
    row_hy, calls_hy = _run_pepb("881388", prefix="1")
    check("①j4 881 行业指数 → 市场 sh、判定函数收到 ('sh','881388','10Y')、"
          "命中行 code=sh881388 且不是跳过",
          calls_hy == [("sh", "881388", "10Y")]
          and row_hy.get("code") == "sh881388"
          and row_hy.get("is_pepb") is True and not row_hy.get("skipped")
          and "non_stock" not in row_hy, (calls_hy, row_hy))

    # ── 港股 / 期货代码：按不参评处理，不走估值链 ──
    _LV_CURRENT[0] = _lv()
    row_hk, calls_hk = _run_pepb("00700", prefix="hk")
    check("①k 港股 → 不参评（reason 含 HK），且**不**调估值判定（不可能是错误行）",
          row_hk.get("skipped") is True and "HK" in (row_hk.get("reason") or "")
          and calls_hk == [] and "error" not in row_hk, (row_hk, calls_hk))

    # ── 取数异常：既有 error 行 + 进跳过明细 ──
    orig = AppPEPB.pepb_scan_levels
    sess = _sc.new_scan_session()[1]
    try:
        def boom(market, cd, window="10Y"):
            raise DataFetchError("模拟取数失败")
        AppPEPB.pepb_scan_levels = boom
        _sc.clear_scan_skip(sess.token)
        row_err = _sc.scanner.scan_one("600519", prefix="1", mode="pepb")
        skips = _sc.scan_skip_snapshot(sess.token)
    finally:
        AppPEPB.pepb_scan_levels = orig
        _sc.drop_scan_session(sess.token)
    check("①l 取数异常 → error 行（status=error 由 worker 判，计入跳过）",
          "error" in row_err and "PE-Band" in row_err["error"], row_err)
    check("①m 取数异常同时进本次扫描的跳过明细（不是静默少一只）",
          any("600519" in s and "PE-Band" in s for s in skips), skips)

    # ── 熔断：网关连挂时可继续一条一条等 12s，全 A 股会拖成几小时 ──
    #    worker 是长驻进程，模块级计数不能永久关死 ⇒ 按时间窗自愈（见 AppScan）。
    _reset_gate()
    orig_lv2 = AppPEPB.pepb_scan_levels
    orig_slow = _sc._SCAN_GATE_SLOW_SEC
    _sc._SCAN_GATE_SLOW_SEC = 0.0      # 桩是瞬时抛异常，这里把它当作「慢失败」看
    gate_calls = []

    def _boom(market, cd, window="10Y"):
        gate_calls.append((market, cd))
        raise DataFetchError("TQLEX request failed for HQServ.hq_nlp_gpsj: timed out")

    try:
        AppPEPB.pepb_scan_levels = _boom
        err_rows = [_sc.scanner.scan_one("000002", prefix="0", mode="pepb")
                    for _ in range(_sc._SCAN_GATE_FAIL_LIMIT)]
        n_before = len(gate_calls)
        r_gate = _sc.scanner.scan_one("000063", prefix="0", mode="pepb")
        n_during = len(gate_calls)
    finally:
        AppPEPB.pepb_scan_levels = orig_lv2
        _sc._SCAN_GATE_SLOW_SEC = orig_slow
    check("①n 连续 %d 只取数超时后，第 %d 只**不再打网关**（不再逐只等 12s）"
          % (_sc._SCAN_GATE_FAIL_LIMIT, _sc._SCAN_GATE_FAIL_LIMIT + 1),
          n_before == _sc._SCAN_GATE_FAIL_LIMIT and n_during == n_before,
          (n_before, n_during))
    check("①n2 熔断期那只是 skipped（计入跳过）+ reason 说明「网关连续失败」，"
          "不是 error 行（否则前端跳过明细会刷满 5000 条）",
          r_gate.get("skipped") is True and "error" not in r_gate
          and "网关" in (r_gate.get("reason") or ""), r_gate)
    check("①n3 熔断前的 %d 只仍是 error 行（真失败要留痕，不能被熔断吞掉）"
          % _sc._SCAN_GATE_FAIL_LIMIT,
          all("error" in r for r in err_rows), [list(r) for r in err_rows])

    # 快失败（502，0.2s 就返回）**不该**计入熔断：它不浪费时间，下一只可能就通
    _reset_gate()
    for _ in range(_sc._SCAN_GATE_FAIL_LIMIT * 3):
        _sc._gate_note_fail(False)
    check("①n3b 快失败（< %gs）连续多次也不熔断 —— 只有「慢失败」才算网关不可用"
          % _sc._SCAN_GATE_SLOW_SEC,
          _sc._GATE_FAILS["streak"] == 0 and _sc._gate_tripped() is False,
          _sc._GATE_FAILS.copy())

    # 自愈：窗口过期后重新试探（worker 长驻，不能永久关死）
    #   注意窗口过期要把**账本记录**也拨到窗口外 —— 共享账本按时间窗过期，
    #   只把进程内 `tripped_at` 拨老、账本里还留着刚才 3 条新记录的话，
    #   下一句 `_gate_tripped()` 依旧为真（这正是跨进程语义，不是 bug）。
    _reset_gate()
    for _ in range(_sc._SCAN_GATE_FAIL_LIMIT):
        _sc._gate_shared_add(time.time())
    _sc._GATE_FAILS.update({"streak": _sc._SCAN_GATE_FAIL_LIMIT,
                            "tripped_at": time.time(), "logged": True})
    check("①n4 熔断窗口内 `_gate_tripped()` 为真（按时间窗，不按调用次数）",
          _sc._gate_tripped() is True, _sc._GATE_FAILS.copy())

    _reset_gate()
    stale = time.time() - _sc._GATE_HOLD_SEC - 1
    for _ in range(_sc._SCAN_GATE_FAIL_LIMIT):
        _sc._gate_shared_add(stale)
    _sc._GATE_FAILS.update({"streak": _sc._SCAN_GATE_FAIL_LIMIT,
                            "tripped_at": stale, "logged": True})
    check("①n5 熔断 %d 秒后自动解除（进程内计数与账本记录都过期）"
          % int(_sc._GATE_HOLD_SEC),
          _sc._gate_tripped() is False, _sc._GATE_FAILS.copy())

    _sc._gate_note_ok()
    check("①n6 一次成功即清零**进程内**计数（偶发 502 不算熔断）",
          _sc._GATE_FAILS["streak"] == 0 and _sc._gate_tripped() is False,
          _sc._GATE_FAILS.copy())

    # ── 跨 worker 累计：10 个进程各挂 1 只时，进程内计数永远到不了阈值 ──
    #    2026-12-06 真实日志：601318/601328/601336/601377/601238/601390/601398/
    #    601600/601601 连续 9 行 12.5s **一条都没熔断** —— 9 只票摊给 10 个 worker，
    #    每进程 streak=1 < 3。共享账本就是为了这种「小票池 + 多 worker」场景。
    _reset_gate()
    for _ in range(_sc._SCAN_GATE_FAIL_LIMIT):
        _sc._gate_shared_add(time.time())
    _sc._GATE_FAILS["streak"] = 0      # 本进程只挂过 0~1 只，远不到阈值
    _sc._GATE_SHARED_CACHE["at"] = 0.0
    check("①n7 跨 worker 累计达阈值即熔断（进程内 streak=0 也能拦住 —— 否则"
          "「9 只连续超时无一熔断」会原样复现）",
          _sc._gate_tripped() is True, _sc._GATE_FAILS.copy())
    _sc._gate_note_ok()
    still_tripped = _sc._gate_tripped()
    check("①n8 账本按**时间窗**过期，不因单次成功清零（别的 worker 还在挂，"
          "一次成功证明不了网关恢复）",
          still_tripped is True, _sc._GATE_FAILS.copy())

    # 账本不可写时降级为进程内计数，绝不抛（只读目录 / 权限异常 / 磁盘满）
    _reset_gate()
    old_path = _sc._gate_shared_path()
    try:
        os.environ[_sc._GATE_SHARED_ENV] = os.path.join(tempfile.gettempdir(),
                                                        "no_such_dir_pepb", "g.log")
        _sc._GATE_SHARED_CACHE["at"] = 0.0
        _sc._gate_note_fail(True)                    # 不应抛
        degraded = _sc._GATE_FAILS["streak"] == 1
        hard = _sc._gate_shared_recent() == 0        # 读不到按 0，绝不误熔断
    finally:
        os.environ[_sc._GATE_SHARED_ENV] = old_path
        _reset_gate()
    check("①n9 账本不可写时降级为进程内计数、不抛异常；读不到按 0 处理"
          "（不能因文件问题误熔断整轮扫描）",
          degraded is True and hard is True, ("streak", _sc._GATE_FAILS["streak"]))


# ══════════════════════════════════════════════════════════════════════
# ② 判据与档位（真 pepb_scan_levels / 真 call_pepb，打桩取数）
# ══════════════════════════════════════════════════════════════════════
def _series(current_pe, n_days=301, end=None):
    """合成 10Y 序列：100×20 / 100×27.5 / 100×35 + 末点 current_pe。

    ⇒ min=20、中位数=27.5（末点加进来不改中位数：300 个值里三个价位各 100 个，
      再补一个落在 20~35 之间的值时，第 151 个（0-based 150）仍是 27.5）。
    ⇒ 五档 = [20, 23.75, 27.5, 31.25, 35]，D 线 = 23.75。
    """
    end = end or (date.today() - timedelta(days=2))
    # 长度必须**恰好** n_days：历史不足那一条（②i）断言的是 reason 里的条数，
    # 少一条就会写成「199 个交易日」，跟门槛比对的样本对不上。
    vals = ([20.0, 27.5, 35.0] * (n_days // 3 + 1))[:n_days]
    vals[-1] = current_pe
    start = end - timedelta(days=len(vals) - 1)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(len(vals))]
    return list(zip(dates, vals)), dict(zip(dates, [v * 5 for v in vals]))


def _neg_then_pos_series(n_neg=150, n_pos=300, current_pe=21.0, end=None):
    """前 ``n_neg`` 条亏损（PE < 0）+ 后 ``n_pos`` 条盈利的合成序列。

    用来钉「``years`` 只算正 PE 那段、不是上市年限」：真实世界对应寒武纪那种
    连亏多年后才转盈的新股（原始 1548 条里 1138 条 PE ≤ 0）。亏损日**有收盘**，
    所以它们走的是「非正值剔除」而不是「无收盘剔除」—— 这正是 ``neg_days``
    要单独计数的原因。
    """
    end = end or (date.today() - timedelta(days=2))
    pos = ([20.0, 27.5, 35.0] * (n_pos // 3 + 1))[:n_pos]
    pos[-1] = current_pe
    vals = [-50.0] * n_neg + pos
    start = end - timedelta(days=len(vals) - 1)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(len(vals))]
    # 收盘按 |PE| × 5 造，保证每个交易日都有正收盘（亏损日也一样）
    return list(zip(dates, vals)), dict(zip(dates, [abs(v) * 5 for v in vals]))


def _install(series, close_map):
    orig_s = AppPEPB._fetch_valuation_series
    orig_c = AppPEPB._fetch_close_map
    AppPEPB._fetch_valuation_series = lambda code6, indicator, window: list(series)
    AppPEPB._fetch_close_map = lambda symbol: dict(close_map)

    def restore():
        AppPEPB._fetch_valuation_series = orig_s
        AppPEPB._fetch_close_map = orig_c
    return restore


def part2():
    print("══ ② 判据与档位：D 线 = 倒数第二低档，边界含「≤」══")

    # ── 档位与 D 线的定义 ──
    s, cm = _series(23.75)
    restore = _install(s, cm)
    AppPEPB.clear_cache()
    try:
        lv = AppPEPB.pepb_scan_levels("sh", "600519", "10Y")
    finally:
        restore()
    check("②a 五档 = [20, 23.75, 27.5, 31.25, 35]（E=区间最低、C=中位数、等距）",
          lv["mults"] == [20.0, 23.75, 27.5, 31.25, 35.0], lv["mults"])
    check("②b D 线取 mults[1]（倒数第二低 = 23.75），不是中位数 27.5、也不是 mults[3]",
          lv["d_pe"] == 23.75 and lv["d_pe"] != lv["c_pe"] and lv["d_pe"] != lv["mults"][3],
          (lv["d_pe"], lv["c_pe"], lv["mults"][3]))
    check("②c 恰好压线（PE == D）算命中（判据是「≤」不是「<」）",
          lv["hit"] is True and lv["pct_below_d"] == 0.0, lv)
    # 跌幅口径：D=23.75、五档 [20, 23.75, 27.5, 31.25, 35] ⇒ E=20，
    # (23.75-20)/23.75 = 15.79%。分母是**当前 PE**，不是 D、也不是 E。
    check("②c2 pct_to_e = (当前PE − E)/当前PE（分母是 PE，与股价到 E 线的跌幅同解）",
          lv["e_pe"] == 20.0 and lv["pct_to_e"] == round((23.75 - 20.0) / 23.75 * 100, 2)
          and abs(lv["pct_to_e"] - 15.79) < 0.01, (lv["e_pe"], lv["pct_to_e"]))
    check("②c3 恰好压线时 pct_to_e 仍以 E 为参照，不退化成 pct_below_d",
          lv["pct_to_e"] != lv["pct_below_d"], (lv["pct_to_e"], lv["pct_below_d"]))

    # ── 与面板 payload 的同解性（判据等价的核心）──
    s2, cm2 = _series(23.75)
    restore = _install(s2, cm2)
    AppPEPB.clear_cache()
    try:
        pl = AppPEPB.call_pepb("sh", "600519", "pe", "10Y")
        lv2 = AppPEPB.pepb_scan_levels("sh", "600519", "10Y")
    finally:
        restore()

    check("②d 扫描档位与面板档位**逐位相等**（同一份序列、同一个分档函数）",
          lv2["mults"] == pl["mults"], (lv2["mults"], pl["mults"]))
    d_price = lv2["d_pe"] * pl["stats"]["current_denom"]
    check("②e 「收盘 ≤ D线价格」与扫描 hit 同解（同一交易日按 denom 换算）",
          (pl["stats"]["current_close"] <= d_price) is lv2["hit"],
          (pl["stats"]["current_close"], d_price, lv2["hit"]))
    check("②f 扫描的 current_pe 就是面板的 current_value（不是另取一条）",
          abs(lv2["current_pe"] - pl["stats"]["current_value"]) < 0.005,
          (lv2["current_pe"], pl["stats"]["current_value"]))

    # ── 边界两侧（23.75 命中 / 23.7501 不命中）──
    for cur, want in ((23.75, True), (23.7501, False), (20.0, True), (35.0, False)):
        s3, cm3 = _series(cur)
        restore = _install(s3, cm3)
        try:
            lv3 = AppPEPB.pepb_scan_levels("sh", "600519", "10Y")
        finally:
            restore()
        check("②g 当前 PE=%.4f ⇒ hit=%s（D=23.75 的边界两侧）" % (cur, want),
              lv3["hit"] is want, lv3.get("pct_below_d"))
        check("②g2 PE=%.4f ⇒ pct_to_e 手算一致且**恒 ≥ 0**（E = 区间最低 ⇒ 跌破不可达），"
              "`at_e` 恰在 PE 与 E 相等时为真"
              % cur,
              lv3["pct_to_e"] == round((cur - lv3["e_pe"]) / cur * 100, 2)
              and lv3["pct_to_e"] >= 0
              and bool(lv3["at_e"]) == (cur <= lv3["e_pe"]),
              (cur, lv3["e_pe"], lv3["pct_to_e"], lv3.get("at_e")))

    # ── 三类不参评 ──
    s4, cm4 = _series(-8.0)
    restore = _install(s4, cm4)
    try:
        lv4 = AppPEPB.pepb_scan_levels("sh", "600519", "10Y")
    finally:
        restore()
    check("②h 亏损期（最新一条 PE ≤ 0）⇒ eligible=False，reason 带原始 PE",
          lv4["eligible"] is False and "亏损期" in lv4["reason"] and "-8" in lv4["reason"],
          lv4)

    s5, cm5 = _series(23.0, n_days=200)
    restore = _install(s5, cm5)
    try:
        lv5 = AppPEPB.pepb_scan_levels("sh", "600519", "10Y")
    finally:
        restore()
    check("②i 历史不足（%d 个交易日 < 250）⇒ 不参评，reason 带条数与门槛" % 200,
          lv5["eligible"] is False and "历史不足" in lv5["reason"]
          and "200" in lv5["reason"] and "250" in lv5["reason"], lv5)

    s6, cm6 = _series(23.0, end=date.today() - timedelta(days=400))
    restore = _install(s6, cm6)
    try:
        lv6 = AppPEPB.pepb_scan_levels("sh", "600519", "10Y")
    finally:
        restore()
    check("②j 数据过旧（末条在 400 天前）⇒ 不参评（停牌/退市票不许报「触底」）",
          lv6["eligible"] is False and "数据过旧" in lv6["reason"], lv6)

    # ── 参数与族群拒绝（零网络：都在取数之前）──
    for args, why in ((("hk", "00700"), "港股"), (("sh", "60051"), "长度"),
                      (("sh", "abcdef"), "长度")):
        try:
            AppPEPB.pepb_scan_levels(*args)
            ok = False
        except DataFetchError:
            ok = True
        check("②k 拒绝 %s（%s）—— 抛 DataFetchError，不静默返回" % (args, why), ok)

    # ── 非个股：**不参评**而不是报错（指数 / ETF / 可转债）──
    #    用户口径：指数、ETF 直接跳过，日志只写「非个股」，不写「取数失败」。
    #    这里全是零网络（判定排在取数之前），所以可以放心逐只跑。
    for args, why in ((("sh", "880008"), "通达信板块指数"),
                      (("sh", "000300"), "沪深300指数"),
                      (("sh", "520500"), "沪市 ETF"),
                      (("sz", "159915"), "深市 ETF"),
                      (("sz", "123456"), "深市可转债")):
        r = AppPEPB.pepb_scan_levels(*args)
        check("②k2 非个股 %s（%s）⇒ eligible=False + non_stock=True，不抛异常" % (args, why),
              r.get("ok") is True and r.get("eligible") is False
              and r.get("non_stock") is True and r.get("hit") is False, r)

    check("②k3 个股不被误判成非个股（误判 = 静默漏扫，比多扫一只 ETF 严重）",
          all(AppUtils.is_stock(m, c) for m, c in
              (("sh", "600519"), ("sh", "688981"), ("sh", "900901"),
               ("sz", "000001"), ("sz", "300750"), ("bj", "830799")))
          and not any(AppUtils.is_stock(m, c) for m, c in
                      (("sh", "880008"), ("sh", "520500"), ("sh", "019547"),
                       ("sz", "159915"), ("bj", "899050"))),
          "个股与非个股判定见 AppUtils.is_stock")

    # ── 未映射申万的 881（F1<0.70，如 881130 酿酒）：走通达信 F10 行业 PE 链，
    #    不按非个股跳过；映射到申万的 881 走申万链，门槛见 test_pepb_band ⑭c ──
    orig_hy = AppPEPB._fetch_tdxhy_pe_series
    orig_close_hy = AppPEPB._fetch_close_map

    def _run_hy(series, close_map):
        AppPEPB._fetch_tdxhy_pe_series = lambda code6, window: list(series)
        AppPEPB._fetch_close_map = lambda symbol: dict(close_map)
        try:
            return AppPEPB.pepb_scan_levels("sh", "881130", "10Y")
        finally:
            AppPEPB._fetch_tdxhy_pe_series = orig_hy
            AppPEPB._fetch_close_map = orig_close_hy

    s_hy, cm_hy = _series(23.75, n_days=122)
    lv_hy = _run_hy(s_hy, cm_hy)
    check("②k4 881 行业指数不按非个股跳过：走 _tdxhy_series、与个股同一个分档函数"
          "（122 点、D=mults[1]=23.75、PE==D 命中）",
          lv_hy.get("ok") is True and lv_hy.get("eligible") is True
          and "non_stock" not in lv_hy and lv_hy.get("hit") is True
          and lv_hy.get("days") == 122 and lv_hy.get("d_pe") == 23.75
          and lv_hy.get("mults") == [20.0, 23.75, 27.5, 31.25, 35.0], lv_hy)
    check("②k4b 881 的 years 按真实日期算、正 PE 样本跨度（约 4 个月，不是虚报 10 年）",
          lv_hy.get("years", 99) < 1.0
          and lv_hy.get("end_date") == date.fromisoformat(s_hy[-1][0]).strftime("%Y/%m/%d"),
          (lv_hy.get("years"), lv_hy.get("end_date")))

    s_hy_short, cm_hy_short = _series(23.0, n_days=59)
    lv_hy_short = _run_hy(s_hy_short, cm_hy_short)
    check("②k5 881 有效点数 < 60（下端门槛）⇒ 历史不足不参评，reason 带条数与门槛",
          lv_hy_short.get("eligible") is False
          and "历史不足" in lv_hy_short.get("reason", "")
          and "59" in lv_hy_short.get("reason", "")
          and "60" in lv_hy_short.get("reason", ""), lv_hy_short)
    s_hy_60, cm_hy_60 = _series(23.0, n_days=60)
    lv_hy_60 = _run_hy(s_hy_60, cm_hy_60)
    check("②k5b 881 恰好 60 点 ⇒ 可参评（门槛是 ≥ 60，不是 > 60）",
          lv_hy_60.get("eligible") is True, lv_hy_60)

    check("②l 不参评的三个阈值都是模块常量（单一来源，且有注释说明来由）",
          isinstance(AppPEPB._SCAN_STALE_DAYS, int) and AppPEPB._SCAN_STALE_DAYS > 0
          and isinstance(AppPEPB._SCAN_MIN_DAYS, int) and AppPEPB._SCAN_MIN_DAYS >= 120
          and isinstance(AppPEPB._SCAN_INDEX_MIN_DAYS, int)
          and 0 < AppPEPB._SCAN_INDEX_MIN_DAYS < AppPEPB._SCAN_MIN_DAYS,
          (AppPEPB._SCAN_STALE_DAYS, AppPEPB._SCAN_MIN_DAYS,
           AppPEPB._SCAN_INDEX_MIN_DAYS))

    # ── 网关超时：单票最坏耗时 = 地址数 × 超时（IPv4-first 逐地址各给一次）──
    #    实测 DNS 给 1 个 IPv6 + 1 个 IPv4、IPv6 恒不可达 ⇒ 15s 超时 = 单票 30s。
    check("②m F10 超时 ≤ 8s（实测正常翻 3 页 1.2~2.6s；15s 在双地址下等于单票 30s）",
          AppPEPB._F10_TIMEOUT_SEC <= 8.0, AppPEPB._F10_TIMEOUT_SEC)

    # ── 年限口径：years 是「正 PE 样本」跨度，不是上市年限 ──
    #    真实案例：寒武纪 2020-07 上市，原始 1548 条里 1138 条 PE ≤ 0（连亏），
    #    正 PE 只剩 410 条 / 1.68 年。这里的桩把「先亏后盈」显式造出来，钉死
    #    「years 只算正值那一段」+「raw_days/neg_days 如实回报」。
    s_neg, cm_neg = _neg_then_pos_series(n_neg=150, n_pos=300)
    restore = _install(s_neg, cm_neg)
    AppPEPB.clear_cache()
    try:
        lv_neg = AppPEPB.pepb_scan_levels("sh", "600519", "10Y")
    finally:
        restore()
    first_pos_date = next(d for d, v in s_neg if v > 0)
    check("②m2 years 只算**正 PE 那段**（450 条里 150 条亏损 ⇒ 300 条 / 0.8 年），"
          "且 raw_days=450 / neg_days=150 如实回报",
          lv_neg.get("eligible") is True
          and lv_neg["raw_days"] == 450 and lv_neg["neg_days"] == 150
          and lv_neg["days"] == 300 and lv_neg["years"] < 1.0
          and lv_neg["start_date"] == first_pos_date.replace("-", "/"),
          (lv_neg.get("raw_days"), lv_neg.get("neg_days"), lv_neg.get("days"),
           lv_neg.get("years"), lv_neg.get("start_date"), first_pos_date))
    check("②m3 无亏损期的票 neg_days=0 且 years 覆盖全长（不虚报差额）",
          lv["neg_days"] == 0 and lv["raw_days"] == lv["days"] == 301,
          (lv.get("neg_days"), lv.get("raw_days"), lv.get("days")))
    check("②m2 日线超时同样 ≤ 8s（7709 与 F10 是两条独立连接，任一拖慢都会拖住单票）",
          AppPEPB._BARS_TIMEOUT_SEC <= 8.0, AppPEPB._BARS_TIMEOUT_SEC)

    # ── 页级重试 + 熔断门槛的不等式（2026-12-06 故障的直接护栏）──
    # 门槛 ≥ 单地址超时 ⇒「恰好等满一个 timeout」的失败永远进不了慢失败计数 ⇒
    # 熔断恒不触发。真实事故：59 只 × 4.0x s 全丢、账本一条都没写、日志里没有
    # 那一行「暂停 PE-Band 判定」。这条不等式一破，闸门就只是装饰。
    check("②n0 熔断慢失败门槛 %.2fs 必须**小于**单地址超时 %.1fs（否则熔断永不触发）"
          % (_sc._SCAN_GATE_SLOW_SEC, AppPEPB._F10_TIMEOUT_SEC),
          _sc._SCAN_GATE_SLOW_SEC < AppPEPB._F10_TIMEOUT_SEC,
          (_sc._SCAN_GATE_SLOW_SEC, AppPEPB._F10_TIMEOUT_SEC))

    # 页级重试的行为（不是只看常量）：第 1 次抛传输层异常、第 2 次成功 ⇒ 照样取到
    class TransportError(Exception):            # 只借类名，与 eltdx 同名即命中
        pass

    class _FakeClient:
        def __init__(self, fail_times, exc=None):
            self.fail_times, self.calls = fail_times, 0
            self.exc = exc or TransportError("TQLEX request failed for HQServ.hq_nlp_gpsj: timed out")

        def stock_pepb_percentile(self, *a, **kw):
            self.calls += 1
            if self.calls <= self.fail_times:
                raise self.exc
            return "RESP"

    fc = _FakeClient(1)
    got = AppPEPB._fetch_valuation_page(fc, "600519", "0", "10Y", 1)
    check("②n1 页级重试：第 1 次被丢、第 2 次取到 ⇒ 返回结果（整票不再判死）",
          got == "RESP" and fc.calls == 2, (got, fc.calls))

    fc2 = _FakeClient(99)
    raised = False
    try:
        AppPEPB._fetch_valuation_page(fc2, "600519", "0", "10Y", 1)
    except TransportError:
        raised = True
    check("②n2 连续失败 ⇒ 只尝试 1+%d 次就抛（不无限重试、不把单票拖成 30s）"
          % AppPEPB._VALUATION_RETRIES,
          raised and fc2.calls == 1 + AppPEPB._VALUATION_RETRIES, fc2.calls)

    fc3 = _FakeClient(99, exc=ValueError("参数错"))
    raised = False
    try:
        AppPEPB._fetch_valuation_page(fc3, "600519", "0", "10Y", 1)
    except ValueError:
        raised = True
    check("②n3 非传输层异常（参数/坏数据）**不重试**，一次就抛（别把真 bug 盖成网关抖动）",
          raised and fc3.calls == 1, fc3.calls)


# ══════════════════════════════════════════════════════════════════════
# ③ 前端真函数（node）
# ══════════════════════════════════════════════════════════════════════
_ROWS = [
    {"code": "sh600519", "name": "贵州茅台", "float_mc": 21000.0, "is_pepb": True,
     "current_pe": 23.02, "d_pe": 24.4978, "e_pe": 17.6616,
     "pct_to_e": 23.28, "at_e": False, "pe_years": 9.99,
     "pe_days": 2428, "pe_window": "10Y", "pe_end": "2026/12/04"},
    {"code": "sz300750", "name": "宁德时代", "float_mc": 12000.0, "is_pepb": True,
     "current_pe": 10.82, "d_pe": 23.3745, "e_pe": 8.0,
     "pct_to_e": 26.06, "at_e": False, "pe_years": 8.47,
     "pe_days": 2060, "pe_window": "10Y", "pe_end": "2026/12/04"},
    {"code": "sh600036", "name": "招商银行", "float_mc": 9000.0, "is_pepb": True,
     "current_pe": 6.96, "d_pe": 6.3882, "e_pe": 8.5,
     "pct_to_e": -22.13, "at_e": False, "pe_years": 9.99,
     "pe_days": 2421, "pe_window": "10Y", "pe_end": "2026/12/04"},
]


def part3():
    print("══ ③ 前端真函数（node 抽段；node 不在位则 SKIP）══")
    node = shutil.which("node")
    if not node:
        check("node 不在位，前端契约层 SKIP", True)
        return

    appjs = io.open(APPJS, encoding="utf-8").read()
    prelude = (
        "var window = globalThis;\n"
        "var _scanFreq = '30m';\n"
        "var _scanRecentDays = 3;\n"
        "var _scanSources = ['zxg', 'all_a'];\n"
        "function chkBox(code, checked) { return '<chk:' + code + '>'; }\n"
        "function statsEsc(x) { return String(x == null ? '' : x); }\n"
        "function updateScanSaveBtn() {}\n"
        "function _scanSourceLabel() { return '自选股、全A股'; }\n"
        "var DOM = { 'scan-body': { innerHTML: '' } };\n"
        "var document = { getElementById: function (id) { return DOM[id] || null; },"
        " querySelector: function () { return null; } };\n"
        "var out = [];\n"
    )
    fns = ("_pepbNum", "_pepbYearsTitle", "buildPepbGapTagHtml",
           "buildPepbYearsTagHtml", "_renderPepbRows",
           "_pepbCaliberHtml", "renderPepbScanResults", "_fmtFloatMc", "buildFloatMcHtml",
           "_scanRowHtml", "_scanSummaryLine", "buildMa120Html", "_scanMarketSummaryHtml",
           "_scanPanelHtml", "_paintScanFinal")
    rows_json = json.dumps(_ROWS, ensure_ascii=False)
    driver = (
        "var arr = " + rows_json + ".slice();\n"
        # 标签必须在**排序之前**算：`_renderPepbRows` 就地按当前 PE 降序重排 arr，
        #   排完 arr[1] 已经是宁德时代（↓53.7%），不再是被测的那只招商银行。
        #   这里按 code 取行，既不依赖入参顺序，也不依赖排序后的下标。
        "var byCode = function (c) {\n"
        "    for (var i = 0; i < arr.length; i++) { if (arr[i].code === c) { return arr[i]; } }\n"
        "    return {};\n"
        "};\n"
        "out.push('TAG0=' + JSON.stringify(buildPepbGapTagHtml(byCode('sh600519'))));\n"
        "out.push('TAG1=' + JSON.stringify(buildPepbGapTagHtml(byCode('sh600036'))));\n"
        "out.push('TAG2=' + JSON.stringify(buildPepbGapTagHtml(byCode('sz300750'))));\n"
        # 压线（真实可达的最极端）：当前 PE 就是窗口最低，pct_to_e = 0.0。
        #   TAG3 带后端布尔 at_e（唯一事实源），TAG4 故意不带 —— 走 gap === 0 的退路。
        "out.push('TAG3=' + JSON.stringify(buildPepbGapTagHtml("
        "{current_pe: 20.29, pct_to_e: 0, at_e: true})));\n"
        "out.push('TAG4=' + JSON.stringify(buildPepbGapTagHtml("
        "{current_pe: 20.29, pct_to_e: 0})));\n"
        "var html = _renderPepbRows(arr);\n"
        "out.push('ORDER=' + JSON.stringify(arr.map(function (r) { return r.code; })));\n"
        "out.push('YR0=' + JSON.stringify(buildPepbYearsTagHtml({pe_years: 9.99})));\n"
        "out.push('YR1=' + JSON.stringify(buildPepbYearsTagHtml("
        "{pe_years: 8.47, pe_start: '2018/06/11', pe_end: '2026/12/04',"
        " pe_days: 2060, pe_raw_days: 2060, pe_neg_days: 0})));\n"
        "out.push('YR2=' + JSON.stringify(buildPepbYearsTagHtml({pe_years: null})));\n"
        # 亏损过的新股：原始 1548 条里 1138 条 PE ≤ 0，正 PE 只剩 1.68 年
        "out.push('YR3=' + JSON.stringify(buildPepbYearsTagHtml("
        "{pe_years: 1.68, pe_start: '2025/03/31', pe_end: '2026/12/04',"
        " pe_days: 410, pe_raw_days: 1548, pe_neg_days: 1138})));\n"
        "out.push('TAGSFIXED=' + (html.indexOf('scan-col-tags-fixed') >= 0));\n"
        "out.push('NUM=' + JSON.stringify([_pepbNum(23.02), _pepbNum(null), _pepbNum(6.4, 1)]));\n"
        "out.push('HASMA=' + (html.indexOf('scan-col-ma') >= 0));\n"
        "out.push('COLORDER=' + (html.indexOf('D 24.50') >= 0"
        " && html.indexOf('PE 23.02') >= 0"
        " && html.indexOf('D 24.50') < html.indexOf('PE 23.02')));\n"
        "out.push('HASPE=' + (html.indexOf('PE 23.02') >= 0));\n"
        "out.push('HASD=' + (html.indexOf('D 24.50') >= 0));\n"
        "out.push('CHK=' + (html.indexOf('<chk:sh600519>') >= 0));\n"
        "out.push('CAL=' + JSON.stringify(_pepbCaliberHtml([])));\n"
        "DOM['scan-body'].innerHTML = '';\n"
        "renderPepbScanResults(" + rows_json + ", 100, 7, false);\n"
        "out.push('FIN=' + JSON.stringify(DOM['scan-body'].innerHTML));\n"
        "DOM['scan-body'].innerHTML = '';\n"
        "renderPepbScanResults([], 100, 100, false);\n"
        "out.push('EMPTY=' + JSON.stringify(DOM['scan-body'].innerHTML));\n"
        "var arr2 = [];\n"
        "out.push('EMPTYROWS=' + JSON.stringify(_renderPepbRows(arr2)));\n"
        "console.log(out.join('\\n'));\n"
    )
    harness = (prelude + "\n".join(_extract_fn(appjs, n) for n in fns) + "\n" + driver)

    jf = tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8")
    jf.write(harness)
    jf.close()
    try:
        proc = subprocess.run([node, jf.name], capture_output=True, text=True,
                              encoding="utf-8", timeout=60)
    finally:
        os.unlink(jf.name)
    if proc.returncode != 0:
        check("③ node 执行成功", False, (proc.stderr or proc.stdout)[:500])
        return

    kv = {}
    for ln in proc.stdout.splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            kv[k] = json.loads(v)

    check("③a 排序 = 当前 PE **降序**（23.02 → 10.82 → 6.96）",
          kv["ORDER"] == ["sh600519", "sz300750", "sh600036"], kv["ORDER"])
    check("③b 跌幅标签 = 到 E 线剩余空间（读 pct_to_e，不是 pct_below_d）："
          "命中行 ↓23.3% + 下行青 + tooltip 写明 E 线",
          "↓23.3%" in kv["TAG0"] and "scan-tag-down" in kv["TAG0"]
          and "E 线" in kv["TAG0"], kv["TAG0"])
    check("③c 取整边界兜底：pct_to_e<0（E 是同一序列最小值，正常取数**不可达**）"
          "仍如实写「已破E」，不出负数或 ↑",
          "已破E" in kv["TAG1"] and "↑" not in kv["TAG1"]
          and "-" not in kv["TAG1"].split(">")[-2], kv["TAG1"])
    check("③c4 当前 PE 恰在 E 线上（pct_to_e=0）⇒ 写「已到E」而**不是**「已破E」；"
          "带 at_e 与不带（退路 gap===0）两种入口都必须对 —— 国货航 sz001391 的"
          "误标就出在这里（其实当前 PE 20.2889 就是 1.93 年最低）",
          "已到E" in kv["TAG3"] and "已破E" not in kv["TAG3"]
          and "已到E" in kv["TAG4"] and "已破E" not in kv["TAG4"],
          (kv["TAG3"], kv["TAG4"]))
    check("③c2 深水位的 ↓ 标签照样是下行青（26.1% 不因数值大而换色）",
          "↓26.1%" in kv["TAG2"] and "scan-tag-down" in kv["TAG2"], kv["TAG2"])
    check("③c3 第 4/5 列互换：同一行里 `D 24.50` 必须出现在 `PE 23.02` 之前",
          kv["COLORDER"] is True, kv.get("COLORDER"))
    check("③d 年限标签**恒出一格**（满窗口写「10年」/ 不足写「PE x.x年」/ 缺值 `--`）"
          "—— 恒定列数才能消除「有的行 7 列、有的行 6 列」",
          "10年" in kv["YR0"] and "PE 8.5年" in kv["YR1"] and "--" in kv["YR2"],
          (kv["YR0"], kv["YR1"], kv["YR2"]))
    check("③d3 短样本年限标签带 **PE 前缀**（裸写「1.7年」会被读成上市年限 —— "
          "寒武纪 2020 上市被质疑过一次），满窗口则不带前缀",
          "PE 1.7年" in kv["YR3"] and "10年" in kv["YR0"]
          and "PE 10年" not in kv["YR0"], (kv["YR3"], kv["YR0"]))
    check("③d4 年限标签的 tooltip 摊开差额：原始条数 / 亏损期条数 / 区间起点都在，"
          "且明说「不是数据缺失」",
          "1548" in kv["YR3"] and "1138" in kv["YR3"] and "2025/03/31" in kv["YR3"]
          and "亏损期" in kv["YR3"] and "不是数据缺失" in kv["YR3"], kv["YR3"])
    check("③d5 无亏损期的票 tooltip 不给「N 条为亏损期」的假差额（neg_days=0）",
          "2060 条中" not in kv["YR1"] and "亏损期" in kv["YR1"], kv["YR1"])
    check("③d2 标签列带定宽类 `scan-col-tags-fixed`（列边界逐行对齐的前提）",
          kv["TAGSFIXED"] is True, kv["TAGSFIXED"])
    check("③e 数值格式：两位小数，缺值出 --（不写 0）",
          kv["NUM"] == ["23.02", "--", "6.4"], kv["NUM"])
    check("③f 行里**不出** 120 日均线列（ma120:false 生效）", kv["HASMA"] is False, kv["HASMA"])
    check("③g 行里有 `PE 23.02` 与 `D 24.50`（两列都带前缀，面板无表头行）",
          kv["HASPE"] is True and kv["HASD"] is True, (kv["HASPE"], kv["HASD"]))
    check("③h 命中行默认勾选（每行都满足判据）", kv["CHK"] is True, kv["CHK"])
    check("③i 口径行写明判据、三类不参评，以及**年限 = 正 PE 样本**（不是上市年限）",
          "最新 PE ≤ D 线" in kv["CAL"] and "亏损期" in kv["CAL"]
          and "250" in kv["CAL"] and "正 PE 样本" in kv["CAL"]
          and "到 E 线" in kv["CAL"]
          and "非上市年限" in kv["CAL"], kv["CAL"])
    check("③i2 口径行**不再**复述窗口与档位定义（用户裁定：窗口标题已有、"
          "E/C 定义不该挤占判据位置）",
          "10Y 窗口" not in kv["CAL"] and "E=区间最低" not in kv["CAL"]
          and "C=区间中位数" not in kv["CAL"], kv["CAL"])
    check("③j 终态汇总：`PE 低于 D 线 N 只` + 市场分布 + 口径行都在",
          "PE 低于 D 线" in kv["FIN"] and "3</span> 只" in kv["FIN"]
          and "最新 PE ≤ D 线" in kv["FIN"] and "上海" in kv["FIN"], kv["FIN"][:400])
    check("③k 空结果态：给出空文案 + 口径行（口径不该只在有票时才出现）",
          "未发现 PE 低于 D 线的标的" in kv["EMPTY"]
          and "最新 PE ≤ D 线" in kv["EMPTY"], kv["EMPTY"][:300])
    check("③l 空列表渲染出空串（不写半截行）", kv["EMPTYROWS"] == "", kv["EMPTYROWS"])


# ══════════════════════════════════════════════════════════════════════
# ④ 接线与 DOM
# ══════════════════════════════════════════════════════════════════════
def part4():
    print("══ ④ 接线与 DOM ══")
    appjs = io.open(APPJS, encoding="utf-8").read()
    html = io.open(APPHTML, encoding="utf-8").read()
    css = io.open(APPCSS, encoding="utf-8").read()
    scan_src = io.open(APPSCAN, encoding="utf-8").read()
    pepb_src = io.open(APP_PEPB, encoding="utf-8").read()

    # ── app.html：选项位置（用户口径「买/卖点之前」）──
    check("④a app.html 有 PE-Band 选项（radio name=scan-mode value=pepb）",
          bool(re.search(r'name="scan-mode"\s+value="pepb"', html)), "选项缺失")
    i_fx = html.index('name="scan-mode" value="fx_d"')
    i_pepb = html.index('name="scan-mode" value="pepb"')
    i_bsp = html.index('name="scan-mode" value="bsp"')
    check("④b PE-Band 落在「底分型」之后、「买/卖点」之前（DOM 顺序即落位顺序）",
          i_fx < i_pepb < i_bsp, (i_fx, i_pepb, i_bsp))
    check("④c 选项带 onchange=updateScanRecentDisabled()（勾选即灰化周期/最近N根）",
          bool(re.search(r'value="pepb"[^>]*onchange="updateScanRecentDisabled\(\)"', html)),
          "onchange 缺失")

    # ── updateScanRecentDisabled：两处灰化 + 来源灰化 ──
    fn = _extract_fn(appjs, "updateScanRecentDisabled")
    check("④d `updateScanRecentDisabled` 识别 pepb 模式", "isPepb" in fn, fn[:200])
    check("④e pepb ⇒ 「最近N根」置灰（与标注/均线/底分型/回测同一分支）",
          re.search(r"isAnn \|\| isMa \|\| isFxD \|\| isBacktest \|\| isPepb", fn) is not None,
          "未并入置灰条件")
    check("④f pepb ⇒ 「扫描周期」也置灰（isAnn || isPepb 同一分支）",
          re.search(r"if \(isAnn \|\| isPepb\)", fn) is not None, "周期未置灰")
    check("④g pepb **不再**灰化/取消勾选「板块指数2/3」（881 行业指数已有通达信 F10 "
          "行业 PE 链，PE-Band 扫描与面板都可用）",
          "tdxhy2" not in fn and "tdxhy3" not in fn
          and "cb.checked = false" not in fn
          and "cb.disabled = true" not in fn, "来源仍被灰化")
    check("④g2 pepb 模式下「概念板块」（tdxgn）取消勾选并置灰禁选（880xxx 无估值链，"
          "用户 2026-12-30 拍板）",
          "tdxgn" in fn and "conceptSrc.checked = false" in fn
          and "conceptSrc.disabled = true" in fn, "概念板块未禁用")

    # ── 标题 / 持久化 / 分流 ──
    check("④h `_SCAN_TITLE` 收录 pepb 且 window:false（不带「最新 N 根」）",
          re.search(r'pepb:\s*\{\s*name: "PE-Band",\s*window: false', appjs) is not None,
          "标题表未收录")
    title_fn = _extract_fn(appjs, "updateScanTitle")
    check("④i 标题对 pepb 单独分叉为 `PE-Band · 10Y`（不写「日K · PE-Band」）",
          '_scanMode === "pepb"' in title_fn and "PE-Band · 10Y" in title_fn,
          title_fn[:260])
    check("④j 持久化白名单收录 pepb（下次打开对话框仍是上次的模式）",
          'savedMode === "pepb"' in appjs, "白名单未收录")
    check("④k runScan 有 pepb 分支（mode / classify / 渲染 / 口径 / 空文案齐备）",
          re.search(r'if \(_scanMode === "pepb"\) \{', appjs) is not None
          and 'mode: "pepb"' in appjs
          and "classify: function(data) { return !!data.is_pepb; }" in appjs
          and "renderRows: _renderPepbRows" in appjs
          and "caliber: _pepbCaliberHtml" in appjs, "分支不全")
    check("④l 提交体：pepb 模式固定发 freq=d（候选目录按 lday 枚举）",
          re.search(r"var freq = \(_scanMode === \"pepb\"\) \? \"d\" : _scanFreq;", appjs)
          is not None, "未固定 d")

    # ── 后端分流点必须在 analyze_stock **之前** ──
    i_branch = scan_src.index('if mode == "pepb":')
    i_analyze = scan_src.index("result = _m.analyze_stock(")
    check("④m 后端 pepb 分流在 `analyze_stock` **之前**（本模式不建 K 线）",
          i_branch < i_analyze, (i_branch, i_analyze))
    check("④n 分流后只调 `_scan_one_pepb`（不复制判定逻辑到 AppScan）",
          "_scan_one_pepb(market, code)" in scan_src, "分流调用缺失")
    check("④o AppScan 不自己算五档/中位数（判据单一事实源在 AppPEPB）",
          "median" not in _extract_def(scan_src, "_scan_one_pepb", "    "),
          "扫描侧疑似自己算了档位")
    check("④p AppPEPB 的扫描判定复用面板的 `_stock_series`（同一条对齐口径）",
          "_stock_series(" in _extract_def(pepb_src, "pepb_scan_levels", "")
          and "_band_mults(values)" in _extract_def(pepb_src, "pepb_scan_levels", ""),
          "未复用面板链路")

    # ── CSS：数值列左对齐 + 标签列定宽（列边界对齐的两条前提）──
    pe_css = css[css.index(".scan-col-pe {"):css.index(".scan-col-pe {") + 320]
    dpe_css = css[css.index(".scan-col-dpe {"):css.index(".scan-col-dpe {") + 320]
    check("④q `.scan-col-pe` / `.scan-col-dpe` 两列**左对齐** + tabular-nums"
          "（右对齐时位数不同 ⇒ 行首 `PE ` 前缀各占一位，逐行犬牙交错）",
          "text-align: left" in pe_css and "text-align: left" in dpe_css
          and "text-align: right" not in pe_css and "text-align: right" not in dpe_css
          and "tabular-nums" in pe_css and "tabular-nums" in dpe_css, (pe_css, dpe_css))
    fix_css = css[css.index(".scan-col-tags-fixed {"):][:320]
    check("④q2 `.scan-col-tags-fixed` 定宽 104px + 左对齐，且定义在 `.scan-col-tags` **之后**"
          "（同优先级 `!important`，写在前面会被父类的 flex:0 1 auto 覆盖）",
          "flex: 0 0 104px" in fix_css and "min-width: 104px" in fix_css
          and "max-width: 104px" in fix_css
          and "text-align: left" in fix_css
          and "justify-content: flex-start" in fix_css
          and css.index(".scan-col-tags-fixed {") > css.index(".scan-col-tags {"),
          "定宽规则缺失或被父类覆盖")
    check("④q3 定宽 = 104 而不是旧的 96：年限标签加 `PE ` 前缀后实测 53px，"
          "96 装不下 `↓100.0%`(48) + gap 2 + 53",
          "96px" not in fix_css, fix_css)

    # ── 非个股的日志文案（用户点名的控制台输出）──
    ns_body = _extract_def(scan_src, "_scan_one_pepb", "    ")
    check("④s 非个股日志 = 「[耗时-扫描-PE-Band] {code} 非个股，"
          "PE-Band 扫描只针对个股」，且**不带**耗时/「取数失败」",
          '[耗时-扫描-PE-Band] {code} 非个股，' in ns_body
          and 'PE-Band 扫描只针对个股")' in ns_body,
          ns_body[ns_body.index("非个股") - 40:ns_body.index("非个股") + 80]
          if "非个股" in ns_body else "文案缺失")

    # ── 跌幅口径的唯一事实源：后端算、前端只渲染 ──
    gap_body = _extract_fn(appjs, "buildPepbGapTagHtml")
    check("④t 前端跌幅标签读 `pct_to_e`，不读 `pct_below_d`，也不自己算 (PE−E)/PE",
          "r.pct_to_e" in gap_body and "pct_below_d" not in gap_body
          and "current_pe -" not in gap_body and "e_pe" not in gap_body, gap_body)
    check("④t2 `pepb_scan_levels` 用当前 PE 作分母产出 pct_to_e（不是 D / E 作分母）",
          '"pct_to_e": round((current_pe - mults[0]) / current_pe * 100.0, 2)'
          in pepb_src, "pct_to_e 缺失或口径被改")
    scan_body = _extract_def(scan_src, "_scan_one_pepb", "    ")
    check("④t3 worker 层把 pct_to_e 透传到结果行（前端才拿得到）",
          '"pct_to_e": lv["pct_to_e"]' in scan_body, "未透传")
    cols_body = _extract_fn(appjs, "_renderPepbRows")
    check("④t4 `_renderPepbRows` 的列序是 D 在前、PE 在后",
          cols_body.index("scan-col-dpe") < cols_body.index("scan-col-pe"),
          cols_body[cols_body.index("cols:"):cols_body.index("cols:") + 260])

    # ── 前端不重算档位 ──
    for f in ("_renderPepbRows", "buildPepbGapTagHtml"):
        b = _extract_fn(appjs, f)
        check("④r `%s` 不自己算档位（不出现 median / 2 * / (C-E) 之类）" % f,
              "median" not in b, b[:200])




    # ── ④v 模式切换行为：进入/退出 pepb 不得改动「板块指数2/3」的勾选与禁用态 ──
    #   881xxx 行业指数已有通达信 F10 行业 PE 链（AppPEPB._tdxhy_series），
    #   PE-Band 扫描来源照常可用；节点 harness 真执行 `updateScanRecentDisabled`。
    node = shutil.which("node")
    if node:
        stub = (
            "var window = globalThis;\n"
            "var MODE = {v: 'lianzhang'};\n"
            "var cb2 = {value: 'tdxhy2', checked: true, disabled: false,"
            " closest: function () { return null; }, style: {}};\n"
            "var cb3 = {value: 'tdxhy3', checked: false, disabled: false,"
            " closest: function () { return null; }, style: {}};\n"
            "var conceptLabel = {style: {}};\n"
            "var cbGn = {value: 'tdxgn', checked: true, disabled: false,"
            " _pepbWasChecked: undefined,"
            " closest: function () { return conceptLabel; }, style: {}};\n"
            "var document = {\n"
            "  getElementById: function () { return {style: {}, disabled: false, value: '3'}; },\n"
            "  querySelector: function (sel) {\n"
            "    if (sel.indexOf('scan-mode') >= 0) return {value: MODE.v};\n"
            "    if (sel.indexOf('tdxhy2') >= 0) return cb2;\n"
            "    if (sel.indexOf('tdxhy3') >= 0) return cb3;\n"
            "    if (sel.indexOf('tdxgn') >= 0) return cbGn;\n"
            "    return null;\n"
            "  },\n"
            "  querySelectorAll: function (sel) {\n"
            "    return (sel.indexOf('scan-source') >= 0) ? [cb2, cb3, cbGn] : [];\n"
            "  }\n"
            "};\n"
            "var out = [];\n"
        )
        driver = (
            "var snap = function () { return [cb2.checked, cb2.disabled, cb3.checked, cb3.disabled,"
            " cbGn.checked, cbGn.disabled]; };\n"
            "var s0 = snap();\n"
            "MODE.v = 'pepb'; updateScanRecentDisabled();\n"
            "var s1 = snap();\n"
            "var lb1 = conceptLabel.style.opacity;\n"
            "MODE.v = 'lianzhang'; updateScanRecentDisabled();\n"
            "var s2 = snap();\n"
            "var lb2 = conceptLabel.style.opacity;\n"
            "out.push('V=' + JSON.stringify([s0, s1, s2]));\n"
            "out.push('L=' + JSON.stringify([lb1, lb2]));\n"
            "cb2.checked = false; cb3.checked = false; cbGn.checked = false; cbGn.disabled = true;\n"
            "scanSourceSelectAll();\n"
            "out.push('SEL=' + JSON.stringify([cb2.checked, cb3.checked, cbGn.checked]));\n"
            "console.log(out.join('\\n'));\n"
        )
        harness = (stub + _extract_fn(appjs, "updateScanRecentDisabled") + "\n"
                   + _extract_window_fn(appjs, "scanSourceSelectAll") + "\n" + driver)
        jf = tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8")
        jf.write(harness)
        jf.close()
        try:
            proc = subprocess.run([node, jf.name], capture_output=True, text=True,
                                  encoding="utf-8", timeout=60)
        finally:
            os.unlink(jf.name)
        kv = {}
        if proc.returncode == 0:
            for ln in proc.stdout.splitlines():
                if "=" in ln:
                    k, v = ln.split("=", 1)
                    kv[k] = json.loads(v)
        else:
            kv["_err"] = proc.stderr
        check("④v1 进入 pepb：板块指数2/3 的勾选与禁用态保持不变（不再取消勾选/灰化）；"
              "概念板块取消勾选并禁选、退出 pepb 后恢复原勾选；退出 pepb 其余不变",
              kv.get("V") == [[True, False, False, False, True, False],
                              [True, False, False, False, False, True],
                              [True, False, False, False, True, False]],
              kv.get("V") or kv.get("_err"))
        check("④v2 概念板块标签灰化随模式切换（pepb 0.35 / 退出 1）",
              kv.get("L") == ["0.35", "1"], kv.get("L") or kv.get("_err"))
        check("④v3 「全选」跳过被禁选的来源（不会把 PE-Band 下禁用的概念板块重新勾上）",
              kv.get("SEL") == [True, True, False], kv.get("SEL") or kv.get("_err"))
    else:
        check("node 不在位，④v 模式切换行为层 SKIP", True)

# ⑤ v5：IPv4 直连 + 传输异常收敛 + 熔断提示跨进程去噪
def part5():
    import socket as _socket

    print("══ ⑤ v5：IPv4 直连 / 异常收敛 / 熔断去噪 ══")
    pepb_src = io.open(APP_PEPB, encoding="utf-8").read()
    scan_src = io.open(APPSCAN, encoding="utf-8").read()

    # ── IPv4 直连 base_url ──
    # v6 起这条 IPv4 字面量不再经 `F10Client(base_url=…)` 传，而是给长连接当
    # host（见 `_KeepAliveValuation._pin`）—— 契约没变：仍是「用 eltdx 解析出的
    # 默认地址、在调用侧换成 IPv4 字面量、不改第三方包」。
    check("⑤1 IPv4 直连地址仍由 `_f10_base_url_v4()` 提供，长连接据此定 host"
          "（不动第三方包）",
          "self._pin(_f10_base_url_v4())" in pepb_src
          and "self._host = parts.hostname" in pepb_src, "base_url 未接")
    check("⑤2 `_f10_base_url_v4` 的默认值 SSOT 仍是 eltdx（不硬编码域名/IP）",
          "from eltdx.f10.client import DEFAULT_TQLEX_BASE_URL" in pepb_src,
          "SSOT 断链")

    calls = []

    def _fake_gai(host, port, family=0, type_=0):
        calls.append((host, port, family))
        return [(2, 1, 6, "", ("198.51.100.7", port))]

    orig_gai = _socket.getaddrinfo
    _socket.getaddrinfo = _fake_gai
    try:
        AppPEPB._F10_BASE_V4.update(at=0.0, url=None)
        url1 = AppPEPB._f10_base_url_v4()
        url2 = AppPEPB._f10_base_url_v4()
        check("⑤3 解析成功 → IPv4 字面量 + 保留 path，TTL 内走缓存（第二次不解析）",
              url1 == "http://198.51.100.7:7615/TQLEX" and url2 == url1
              and len(calls) == 1, (url1, url2, len(calls)))
        AppPEPB._F10_BASE_V4.update(at=0.0, url=None)
        AppPEPB._f10_base_url_v4()
        check("⑤4 缓存过期（at 归零）后重新解析",
              len(calls) == 2, len(calls))
    finally:
        _socket.getaddrinfo = orig_gai

    def _gai_boom(host, port, family=0, type_=0):
        raise OSError("dns down")

    orig_gai = _socket.getaddrinfo
    _socket.getaddrinfo = _gai_boom
    try:
        AppPEPB._F10_BASE_V4.update(at=0.0, url=None)
        url = AppPEPB._f10_base_url_v4()
        check("⑤5 DNS 失败 → 回退 eltdx 默认域名且**不缓存失败**（下一票立即重试）",
              url == "http://static.tdx.com.cn:7615/TQLEX"
              and AppPEPB._F10_BASE_V4["url"] is None, url)
    finally:
        _socket.getaddrinfo = orig_gai
        AppPEPB._F10_BASE_V4.update(at=0.0, url=None)

    # ── 传输异常收敛 ──
    class TransportError(Exception):
        """模拟 eltdx.exceptions.TransportError（按类名命中，不 import eltdx）。"""

    orig_val = AppPEPB._fetch_valuation_series
    orig_close = AppPEPB._fetch_close_map
    try:
        def _boom_transport(*a, **k):
            raise TransportError("TQLEX request failed: timed out")

        AppPEPB._fetch_valuation_series = _boom_transport
        try:
            AppPEPB._stock_series("600519", "sh600519", "pe", "10Y")
            got = None
        except DataFetchError as exc:
            got = exc
        except Exception as exc:  # noqa: BLE001
            got = exc
        check("⑤6 类名 TransportError → `DataFetchError`（502 结构化 JSON，不糊 traceback）",
              isinstance(got, DataFetchError) and "估值网关" in str(got)
              and got.__cause__ is not None, got)

        AppPEPB._fetch_valuation_series = lambda *a, **k: [("2026-12-04", 10.0)]

        def _boom_close(symbol):
            raise TimeoutError("connect timed out")

        AppPEPB._fetch_close_map = _boom_close
        try:
            AppPEPB._stock_series("600519", "sh600519", "pe", "10Y")
            got2 = None
        except DataFetchError as exc:
            got2 = exc
        except Exception as exc:  # noqa: BLE001
            got2 = exc
        check("⑤7 `TimeoutError`（OSError 族，7709 行情侧同样命中）→ `DataFetchError`",
              isinstance(got2, DataFetchError) and "行情网关" in str(got2), got2)

        def _boom_bug(*a, **k):
            raise ValueError("boom 真 bug")

        AppPEPB._fetch_valuation_series = _boom_bug
        AppPEPB._fetch_close_map = orig_close
        got3 = None
        try:
            AppPEPB._stock_series("600519", "sh600519", "pe", "10Y")
        except DataFetchError as exc:  # noqa: BLE001
            got3 = exc
        except ValueError as exc:  # noqa: BLE001
            got3 = exc
        check("⑤8 真 bug（ValueError）**原样穿透**，不被盖成「网关问题」",
              isinstance(got3, ValueError) and not isinstance(got3, DataFetchError),
              got3)

        def _boom_domain(*a, **k):
            raise DataFetchError("估值序列为空（600519，10Y）")

        AppPEPB._fetch_valuation_series = _boom_domain
        got4 = None
        try:
            AppPEPB._stock_series("600519", "sh600519", "pe", "10Y")
        except Exception as exc:  # noqa: BLE001
            got4 = exc
        check("⑤9 业务性 `DataFetchError` 原样保留，**不二次包装**",
              isinstance(got4, DataFetchError) and "估值序列为空" in str(got4)
              and "网关" not in str(got4), got4)
    finally:
        AppPEPB._fetch_valuation_series = orig_val
        AppPEPB._fetch_close_map = orig_close

    # ── 熔断提示跨进程去噪 ──
    nf = _extract_def(scan_src, "_gate_note_fail", "")
    check("⑤10 `_gate_note_fail` 的「已打过」判定走跨进程 `_gate_log_pause_once`"
          "（进程内 logged 字段已删）",
          "_gate_log_pause_once()" in nf and "logged" not in nf, nf[:200])

    mute = _sc._gate_mute_path()
    try:
        os.unlink(mute)
    except OSError:
        pass
    r1 = _sc._gate_log_pause_once()
    r2 = _sc._gate_log_pause_once()
    check("⑤11 独占标记：第一次 True、第二次 False（跨进程只打一行）",
          r1 is True and r2 is False, (r1, r2))
    stale = time.time() - (_sc._GATE_HOLD_SEC + 5)
    os.utime(mute, (stale, stale))
    r3 = _sc._gate_log_pause_once()
    check("⑤12 标记过期（≥ `_GATE_HOLD_SEC`）→ 先删再建，下一轮故障仍能提示",
          r3 is True, r3)

    class _FakeLog:
        def __init__(self):
            self.infos = []

        def info(self, msg, *a, **k):
            self.infos.append(str(msg))

        def debug(self, *a, **k):
            pass

        def warning(self, *a, **k):
            pass

    fake = _FakeLog()
    orig_log = _sc.log
    _sc.log = fake
    try:
        _reset_gate()
        for _ in range(3):
            _sc._gate_shared_add(time.time())
        for _ in range(5):
            _sc._gate_note_fail(True)
        n_pause = sum(1 for m in fake.infos if "暂停" in m)
        check("⑤13 `_gate_note_fail` ×5（账本已 ≥3）→「暂停 120s」只打 1 行"
              "（v4 实测 10 个 worker 各打一条）",
              n_pause == 1, fake.infos)
    finally:
        _sc.log = orig_log
        try:
            os.unlink(_sc._gate_mute_path())
        except OSError:
            pass
        _reset_gate()



    # ── ⑤x 类名即契约：本模块按**类名**识别 eltdx 异常（判定处不 import，照顾
    #   测试桩），所以「类名仍是这几个字面量」必须由门禁守住 —— 库升级改名/移除
    #   会让页级重试与 502 收敛**同时静默失效**（TransportError 不再命中重试白名单、
    #   _as_fetch_error 不再收敛 → 直接 500 且无声）。此处真 import 校验类名。
    from eltdx.exceptions import ProtocolError, TransportError as _TdxTransportError
    check("⑤x eltdx 的 TransportError / ProtocolError 类名仍是判定所依赖的字面量"
          "（改名 ⇒ 页级重试与 502 收敛同时静默失效）",
          _TdxTransportError.__name__ == "TransportError"
          and ProtocolError.__name__ == "ProtocolError",
          (_TdxTransportError.__name__, ProtocolError.__name__))

# ══════════════════════════════════════════════════════════════════════
# ⑥ v6 加固：估值网关走**长连接**（每线程一条），替掉「每请求新建 opener」
# ══════════════════════════════════════════════════════════════════════
# 为什么钉这一组：上游 0.083% 的偶发丢 SYN 消不掉，能消掉的是**乘法** ——
# 每票 3 页 × 5000 票 ≈ 15000 次建连，把 0.083% 放大成「每轮必有 4~8 只票判死」。
# 下面 ⑥a 钉「换传输不换报文」，⑥b/⑥f/⑥h 钉「连接数」，⑥c/⑥d/⑥i 钉
# 「哪些失败该静默重发、哪些必须交给页级重试」—— 后者错了会把网关抖动藏起来。
_OK_BODY = json.dumps({
    "ResultSets": [
        {"ResultSetKey": "t0", "ColName": ["N001", "N002"],
         "Content": [["20261204", "20.29"]]},
        {"ResultSetKey": "t1", "ColName": ["TotalNum"], "Content": [[1]]},
    ],
    "ErrorCode": 0,
}, ensure_ascii=False).encode("utf-8")


class _FakeResp:
    def __init__(self, body, status=200, will_close=False):
        self._body, self.status, self.will_close = body, status, will_close

    def read(self):
        return self._body


def _reset_tls():
    """丢掉当前线程的长连接（用例间隔离：上一个用例的连接与 host 不许带进来）。"""
    try:
        del AppPEPB._TLS.valuation
    except AttributeError:
        pass


def _install_fake_conn(fail=None, status=200):
    """换掉 `AppPEPB.HTTPConnection` 与 base_url 解析，返回 (状态, 还原函数)。

    ``fail`` 是**按请求顺序**弹出的异常脚本（``None`` 表示该次正常）—— 用顺序
    而不是「每次连接一个脚本」，因为「陈旧连接」说的正是**复用的那条**上第一次
    请求失败，第二次重发成功。
    """
    state = {"conns": [], "fail": list(fail or [])}

    class FakeConn:
        def __init__(self, host, port, timeout=None):
            self.host, self.port, self.timeout = host, port, timeout
            self.reqs = []
            self.closed = False
            state["conns"].append(self)

        def request(self, method, path, body=None, headers=None):
            self.reqs.append({"method": method, "path": path,
                              "body": body, "headers": headers})
            if state["fail"]:
                exc = state["fail"].pop(0)
                if exc is not None:
                    raise exc

        def getresponse(self):
            return _FakeResp(_OK_BODY, status=status)

        def close(self):
            self.closed = True

    orig_conn, orig_url = AppPEPB.HTTPConnection, AppPEPB._f10_base_url_v4
    AppPEPB.HTTPConnection = FakeConn
    AppPEPB._f10_base_url_v4 = lambda: "http://127.0.0.1:7615/TQLEX"

    def restore():
        AppPEPB.HTTPConnection, AppPEPB._f10_base_url_v4 = orig_conn, orig_url
        _reset_tls()

    _reset_tls()
    return state, restore


def _three_pages(tr, code="600519"):
    """一票 3 页（真实扫描的形状）。"""
    for page in (1, 2, 3):
        tr.stock_pepb_percentile(code, indicator="0", window="10Y",
                                 period="0", page=page, page_size=1000)


def part6():
    print("══ ⑥ v6 加固：估值网关长连接（每票 3 页 = 1 条 TCP）══")

    # ── ⑥a 报文与 eltdx 逐字节一致（换传输不换协议）──
    from eltdx import F10Client

    class _Boom(Exception):
        pass

    lib_seen = []
    orig_post = F10Client._post

    def _fake_post(self, entry, body):
        lib_seen.append((entry, body))
        raise _Boom

    F10Client._post = _fake_post
    try:
        for code in ("600519", "001391"):
            try:
                F10Client().stock_pepb_percentile(
                    code, indicator="0", window="10Y", period="0",
                    page=2, page_size=1000)
            except _Boom:
                pass
    finally:
        F10Client._post = orig_post

    ours = []
    state, restore = _install_fake_conn()
    try:
        tr = AppPEPB._KeepAliveValuation()
        tr._send = lambda body: (ours.append(body), b'{"ResultSets": []}')[1]
        for code in ("600519", "001391"):
            tr.stock_pepb_percentile(code, indicator="0", window="10Y",
                                     period="0", page=2, page_size=1000)
    finally:
        restore()

    lib_bodies = [json.dumps(e[1], ensure_ascii=False, separators=(",", ":"))
                  for e in lib_seen]
    check("⑥a 报文与 `F10Client.stock_pepb_percentile` 逐字节一致"
          "（含 Entry 与 sh/sz 的 setcode）",
          len(lib_seen) == 2 and len(ours) == 2
          and all(e[0] == AppPEPB._F10_ENTRY for e in lib_seen)
          and [b.decode("utf-8") for b in ours] == lib_bodies,
          (lib_seen, [b.decode("utf-8")[:120] for b in ours]))

    # ── ⑥b 一票 3 页只建 1 条连接 ──
    state, restore = _install_fake_conn()
    try:
        tr = AppPEPB._KeepAliveValuation()
        _three_pages(tr)
        conns, reqs = list(state["conns"]), state["conns"][0].reqs
    finally:
        restore()
    check("⑥b 一票 3 页 = **1 次建连**（旧实现 3 次），且请求落在同一条连接上",
          len(conns) == 1 and len(reqs) == 3
          and all(r["method"] == "POST" for r in reqs), (len(conns), len(reqs)))
    check("⑥c 请求行与头与库内一致（Entry 在 query、JSON + 同一个 UA）",
          reqs[0]["path"] == "/TQLEX?Entry=HQServ.hq_nlp_gpsj"
          and reqs[0]["headers"] == AppPEPB._F10_HEADERS
          and json.loads(reqs[0]["body"].decode("utf-8"))[0]["Page"] == 1,
          (reqs[0]["path"], reqs[0]["headers"]))

    # ── ⑥d 复用连接被服务端回收 → 静默换一条重发，**不进**页级重试 ──
    from http.client import RemoteDisconnected

    state, restore = _install_fake_conn()
    try:
        tr = AppPEPB._KeepAliveValuation()
        _three_pages(tr)                    # 先把连接用热：下一次请求才是「复用」
        state["fail"] = [RemoteDisconnected(
            "Remote end closed connection without response")]
        resp = tr.stock_pepb_percentile("600519", indicator="0", window="10Y",
                                        period="0", page=1, page_size=1000)
        n_conns = len(state["conns"])
    finally:
        restore()
    check("⑥d 陈旧连接（服务端已回收）→ 换一条重发一次即成功"
          "（多建 1 条连接、不惊动页级重试、不写「重试 1 次」日志）",
          n_conns == 2 and resp.ok and resp.tables and resp.tables[0].rows,
          (n_conns, resp.ok))

    # ── ⑥e 真丢包（timeout）**不**静默重连：交给页级重试去退避记日志 ──
    state, restore = _install_fake_conn()
    try:
        tr = AppPEPB._KeepAliveValuation()
        _three_pages(tr)                    # 同为「复用中的连接」，排除「新连接」这一差别
        state["fail"] = [TimeoutError("timed out")]
        exc = None
        try:
            tr.stock_pepb_percentile("600519", indicator="0", window="10Y",
                                     period="0", page=1, page_size=1000)
        except Exception as e:      # noqa: BLE001 —— 被测的就是这个异常
            exc = e
        n_conns = len(state["conns"])
    finally:
        restore()
    check("⑥e 复用连接上 timeout 也不静默重连（建连总数仍是 1）且抛 TransportError"
          " —— 否则单票最坏耗时翻倍、还把「重试过」藏起来",
          n_conns == 1 and type(exc).__name__ == "TransportError"
          and AppPEPB._is_retryable_transport(exc)
          and "timed out" in str(exc),
          (n_conns, type(exc).__name__, str(exc)))

    # ── ⑥f HTTP 5xx 归到可重试的 TransportError（不是不可重试的 ProtocolError）──
    state, restore = _install_fake_conn(status=503)
    try:
        tr = AppPEPB._KeepAliveValuation()
        exc = None
        try:
            tr.stock_pepb_percentile("600519", indicator="0", window="10Y",
                                     period="0", page=1, page_size=1000)
        except Exception as e:      # noqa: BLE001
            exc = e
    finally:
        restore()
    check("⑥f HTTP 503 → TransportError（可重试），不是 ProtocolError（不可重试）",
          type(exc).__name__ == "TransportError"
          and AppPEPB._is_retryable_transport(exc) and "503" in str(exc),
          (type(exc).__name__, str(exc)))

    # ── ⑥g 闲置超过阈值 → 主动换连接（不赌服务端还没回收）──
    state, restore = _install_fake_conn()
    try:
        tr = AppPEPB._KeepAliveValuation()
        _three_pages(tr)
        tr._at -= AppPEPB._F10_KEEPALIVE_IDLE_SEC + 1.0     # 假装闲置了一阵
        _three_pages(tr)
        n_conns = len(state["conns"])
    finally:
        restore()
    check("⑥g 闲置 > `_F10_KEEPALIVE_IDLE_SEC`（%.0fs）主动换连接"
          % AppPEPB._F10_KEEPALIVE_IDLE_SEC,
          n_conns == 2, n_conns)

    # ── ⑥h 两个线程各一条（`HTTPConnection` 非线程安全）──
    state, restore = _install_fake_conn()
    try:
        def _work():
            for _ in range(2):
                _three_pages(AppPEPB._valuation_client())
        threads = [threading.Thread(target=_work) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        n_conns = len(state["conns"])
        per_thread_reqs = [len(c.reqs) for c in state["conns"]]
    finally:
        restore()
    check("⑥h 两个线程各自一条连接（不共用非线程安全的 HTTPConnection）",
          n_conns == 2 and sorted(per_thread_reqs) == [6, 6],
          (n_conns, per_thread_reqs))

    # ── ⑥i 源码护栏：取数入口不再自建 `F10Client` ──
    with io.open(APP_PEPB, encoding="utf-8") as fh:
        src = fh.read()
    body_src = _extract_def(src, "_fetch_valuation_series", indent="")
    check("⑥i `_fetch_valuation_series` 走 `_valuation_client()`，不再自建 F10Client"
          "（自建 ⇒ 每请求一条新连接，本组就白改了）",
          "_valuation_client()" in body_src and "F10Client(" not in body_src,
          body_src[:200])


def main():
    print("=" * 68)
    print("「PE-Band」扫描模式（scan mode = pepb）护栏")
    print("=" * 68)
    # 熔断账本是**跨进程共享文件**：不隔离的话测试会往 App/ 下写 pepb_gate.log，
    # 而且上一个用例的失败记录会让下一个用例一开局就处于熔断态（假失败/假通过）。
    gate_fd, gate_path = tempfile.mkstemp(prefix="pepb_gate_", suffix=".log")
    os.close(gate_fd)
    old_gate_env = os.environ.get(_sc._GATE_SHARED_ENV)
    os.environ[_sc._GATE_SHARED_ENV] = gate_path
    try:
        part1()
        part2()
        part3()
        part4()
        part5()
        part6()
    finally:
        if old_gate_env is None:
            os.environ.pop(_sc._GATE_SHARED_ENV, None)
        else:
            os.environ[_sc._GATE_SHARED_ENV] = old_gate_env
        try:
            os.unlink(gate_path)
        except OSError:
            pass
    print("-" * 68)
    total, passed = len(_OK), sum(_OK)
    print("合计 %d 项，通过 %d，失败 %d" % (total, passed, total - passed))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
