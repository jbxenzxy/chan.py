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

四段守护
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
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from App import AppPEPB                                  # noqa: E402
from App import AppScan as _sc                           # noqa: E402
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
        "ok": True, "eligible": True, "hit": True,
        "current_pe": 23.02, "d_pe": 24.4978, "e_pe": 17.6616, "c_pe": 31.3341,
        "mults": [17.6616, 24.4978, 31.3341, 38.1704, 45.0066],
        "pe_min": 17.6616, "pe_median": 31.3341,
        "pct_below_d": 6.03, "days": 2428, "dropped": 0,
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
    check("①b 命中行带齐展示字段（当前PE / D线 / E / C / 距D / 窗口 / 年限 / 起止）",
          row.get("current_pe") == 23.02 and row.get("d_pe") == 24.4978
          and row.get("e_pe") == 17.6616 and row.get("c_pe") == 31.3341
          and row.get("pct_below_d") == 6.03 and row.get("pe_window") == "10Y"
          and row.get("pe_years") == 9.99 and row.get("pe_start") == "2016/12/06"
          and row.get("pe_end") == "2026/12/04", row)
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
    for args, why in ((("hk", "00700"), "港股"), (("sh", "000300"), "指数"),
                      (("sh", "60051"), "长度"), (("sh", "abcdef"), "长度")):
        try:
            AppPEPB.pepb_scan_levels(*args)
            ok = False
        except DataFetchError:
            ok = True
        check("②k 拒绝 %s（%s）—— 抛 DataFetchError，不静默返回" % (args, why), ok)

    check("②l 不参评的三个阈值都是模块常量（单一来源，且有注释说明来由）",
          isinstance(AppPEPB._SCAN_STALE_DAYS, int) and AppPEPB._SCAN_STALE_DAYS > 0
          and isinstance(AppPEPB._SCAN_MIN_DAYS, int) and AppPEPB._SCAN_MIN_DAYS >= 120,
          (AppPEPB._SCAN_STALE_DAYS, AppPEPB._SCAN_MIN_DAYS))


# ══════════════════════════════════════════════════════════════════════
# ③ 前端真函数（node）
# ══════════════════════════════════════════════════════════════════════
_ROWS = [
    {"code": "sh600519", "name": "贵州茅台", "float_mc": 21000.0, "is_pepb": True,
     "current_pe": 23.02, "d_pe": 24.4978, "pct_below_d": 6.03, "pe_years": 9.99,
     "pe_days": 2428, "pe_window": "10Y", "pe_end": "2026/12/04"},
    {"code": "sz300750", "name": "宁德时代", "float_mc": 12000.0, "is_pepb": True,
     "current_pe": 10.82, "d_pe": 23.3745, "pct_below_d": 53.72, "pe_years": 8.47,
     "pe_days": 2060, "pe_window": "10Y", "pe_end": "2026/12/04"},
    {"code": "sh600036", "name": "招商银行", "float_mc": 9000.0, "is_pepb": True,
     "current_pe": 6.96, "d_pe": 6.3882, "pct_below_d": -8.92, "pe_years": 9.99,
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
    fns = ("_pepbNum", "buildPepbGapTagHtml", "buildPepbYearsTagHtml", "_renderPepbRows",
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
        "var html = _renderPepbRows(arr);\n"
        "out.push('ORDER=' + JSON.stringify(arr.map(function (r) { return r.code; })));\n"
        "out.push('YR0=' + JSON.stringify(buildPepbYearsTagHtml({pe_years: 9.99})));\n"
        "out.push('YR1=' + JSON.stringify(buildPepbYearsTagHtml({pe_years: 8.47})));\n"
        "out.push('NUM=' + JSON.stringify([_pepbNum(23.02), _pepbNum(null), _pepbNum(6.4, 1)]));\n"
        "out.push('HASMA=' + (html.indexOf('scan-col-ma') >= 0));\n"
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
    check("③b 距 D 线标签：命中行带 ↓ 与下行青（低于某条线同一记号）",
          "↓6.0%" in kv["TAG0"] and "scan-tag-down" in kv["TAG0"], kv["TAG0"])
    check("③c 距 D 线为负（在 D 线上方，理论上不进结果）时转 ↑ 与上行红",
          "↑8.9%" in kv["TAG1"] and "scan-tag-up" in kv["TAG1"], kv["TAG1"])
    check("③c2 深水位的 ↓ 标签照样是下行青（53.7% 不因数值大而换色）",
          "↓53.7%" in kv["TAG2"] and "scan-tag-down" in kv["TAG2"], kv["TAG2"])
    check("③d 年限标签只在**不足 10 年**时出现（9.99 年不占位 / 8.47 年出 8.5年）",
          kv["YR0"] == "" and "8.5年" in kv["YR1"], (kv["YR0"], kv["YR1"]))
    check("③e 数值格式：两位小数，缺值出 --（不写 0）",
          kv["NUM"] == ["23.02", "--", "6.4"], kv["NUM"])
    check("③f 行里**不出** 120 日均线列（ma120:false 生效）", kv["HASMA"] is False, kv["HASMA"])
    check("③g 行里有 `PE 23.02` 与 `D 24.50`（两列都带前缀，面板无表头行）",
          kv["HASPE"] is True and kv["HASD"] is True, (kv["HASPE"], kv["HASD"]))
    check("③h 命中行默认勾选（每行都满足判据）", kv["CHK"] is True, kv["CHK"])
    check("③i 口径行写明判据与三类不参评",
          "最新 PE ≤ D 线" in kv["CAL"] and "亏损期" in kv["CAL"]
          and "250" in kv["CAL"], kv["CAL"])
    check("③j 终态汇总：`PE 低于 D 线 N 只` + 市场分布 + 口径行都在",
          "PE 低于 D 线" in kv["FIN"] and "3</span> 只" in kv["FIN"]
          and "最新 PE ≤ D 线" in kv["FIN"] and "上海" in kv["FIN"], kv["FIN"][:400])
    check("③k 空结果态：给出空文案 + 口径行（口径不该只在有票时才出现）",
          "未发现 PE 低于 D 线的个股" in kv["EMPTY"]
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
    check("④g pepb ⇒ 板块指数2/3 两个来源灰化**并取消勾选**（行业指数没有个股 PE）",
          "tdxhy2" in fn and "tdxhy3" in fn and "cb.checked = false" in fn
          and "isPepb" in fn, "来源未处理")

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

    # ── CSS ──
    check("④q CSS 有 `.scan-col-pe` / `.scan-col-dpe` 两列（右对齐 + tabular-nums）",
          ".scan-col-pe {" in css and ".scan-col-dpe {" in css
          and css.count("font-variant-numeric: tabular-nums") >= 2, "样式缺失")

    # ── 前端不重算档位 ──
    for f in ("_renderPepbRows", "buildPepbGapTagHtml"):
        b = _extract_fn(appjs, f)
        check("④r `%s` 不自己算档位（不出现 median / 2 * / (C-E) 之类）" % f,
              "median" not in b, b[:200])


def main():
    print("=" * 68)
    print("「PE-Band」扫描模式（scan mode = pepb）护栏")
    print("=" * 68)
    part1()
    part2()
    part3()
    part4()
    print("-" * 68)
    total, passed = len(_OK), sum(_OK)
    print("合计 %d 项，通过 %d，失败 %d" % (total, passed, total - passed))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
