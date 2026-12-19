# -*- coding: utf-8 -*-
"""日分隔（日内周期交易日界线）—— 行为护栏（源码抽取 + node 真执行）

需求（2026-12-19 用户拍板）：
  · 日内周期（30m/15m/5m/1m/15s）在交易日边界画 1 条 1px 竖线；
  · 期货夜盘归下一交易日 → 用会话规则（不维护交易日历）；
  · 只画竖线：日期签不做、隔日底纹不做、不用灰色矩形（与中枢矩形冲突）。

断言（全部真执行 Frontend/app.js 抽出的源码，不做子串恒绿断言）：
  ① 股票/指数：午休 11:30→13:05 不断，15:00 收盘→次日开盘 断；
  ② 期货夜盘：日盘收盘→夜盘开盘（21:00）断；夜盘结束→次日 09:00 不断；
  ③ 跨零点夜盘：0 点不断、夜盘结束→09:00 不断，下一日盘收盘→夜盘开盘断；
  ④ 无夜盘期货（15:00→次日 09:30）断；跨周末（周五 15:00→周一 09:35）断；
  ⑤ 30m 图每日 8 根一条日界：股票/指数（结束时刻口径：10:00…15:00）与期指
     （开始时刻口径：09:30…14:30）都只在下一交易日首根出线（同日 14:00→14:30、
     14:30→15:00 不得误判）；
  ⑥ 收盘窗端点：前根 14:00 算收盘段、18:00 不算；间隔 ≤ 周期（同交易日连续 bar）不算；
  ⑦ 日K/周K、单根/空/坏日期 → 空数组；
  ⑦b 周期表 DAY_SEP_FREQ_SPAN_MIN 的键集合与 app.js 真实 INTRADAY_FREQS_JS 完全一致
     （两者都从源码抽取，不桩常量；新增日内周期漏补跨度会被抓，不静默跳过）；
  ⑧ drawDayBoundaries 真实实现：边界索引处画竖线（x=槽位左沿、贯穿主图→副图槽底、
     1px 实线、固定色 rgba(255,255,255,0.14)、无虚线）；不画填充矩形/文字（无日期签/底纹）；
     非日内周期零绘制；
  ⑨ 判别力自证：阈值改回 ≥ 周期（复现 30m 多画线 bug：股票多 2 条、期指多 1 条）/
     去掉阈值 / 去掉收盘窗 → 对应断言必须转红；
  ⑩ 接入顺序：_renderChart 中 drawGrid < drawDayBoundaries < 副图指标 < drawCandles（最底层）。

node 不在位 → 打 `[SKIPPED]` 哨兵 + exit 0（与 test_countdown_display.py 同约定）。

运行：python Test/test_day_boundary.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TEST_DIR)
APP_JS = os.path.join(REPO_ROOT, "Frontend", "app.js")

ANCHOR_PARSE = "function _parseKlineDateTime("
ANCHOR_CALC = "function calcDayBoundaryStarts("
ANCHOR_DRAW = "function drawDayBoundaries("


def _read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def _check(failures, label, got, want):
    ok = (got == want)
    print(("  ok  " if ok else "  FAIL ") + label
          + ("" if ok else " -> got {!r}, want {!r}".format(got, want)))
    if not ok:
        failures.append(label)
    return ok


def _extract(js, anchor):
    """按锚点定位代码块，返回从锚点到花括号配平处为止的源码片段。"""
    start = js.find(anchor)
    if start < 0:
        return ""
    i = js.find("{", start)
    if i < 0:
        return ""
    depth = 0
    while i < len(js):
        c = js[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return js[start:i + 1]
        i += 1
    return ""


def _extract_consts(js):
    """抽出日分隔的 4 个常量行 + 真实的 INTRADAY_FREQS_JS（逐字来自 app.js，不在测试里重抄数值）。"""
    out = []
    for name in ("INTRADAY_FREQS_JS", "DAY_SEP_FREQ_SPAN_MIN", "DAY_CLOSE_TOD_FROM", "DAY_CLOSE_TOD_TO", "DAY_SEP_COLOR"):
        m = re.search(r"^[ \t]*const " + name + r" = [^\r\n;]+;", js, re.M)
        if not m:
            return ""
        out.append(m.group(0).strip())
    return "\n".join(out)


def _node_run(js_source, timeout=120):
    node = shutil.which("node")
    if not node:
        return None, "node 不可用"
    fd, path = tempfile.mkstemp(prefix="day_boundary_guard_", suffix=".js")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(js_source)
        p = subprocess.run([node, path], capture_output=True, timeout=timeout)
        out = p.stdout.decode("utf-8", "replace")
        err = p.stderr.decode("utf-8", "replace")
        if p.returncode != 0:
            return False, out + "\n" + err
        return True, out
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


HARNESS = r"""
@@CONSTS@@
@@PARSE@@
@@CALC@@
@@DRAW@@

function K(list) { return list.map(function (d) { return { date: d }; }); }
const OUT = {};
// 周期表键集合 vs 真实 INTRADAY_FREQS_JS（两者均从 app.js 抽取）
OUT.freqKeys = Object.keys(DAY_SEP_FREQ_SPAN_MIN).sort();
OUT.intradayKeys = INTRADAY_FREQS_JS.slice().sort();

// ① 股票 5m：午休不断，收盘→次日开盘断
OUT.stock = calcDayBoundaryStarts(K([
  "2025/06/03 11:25", "2025/06/03 11:30", "2025/06/03 13:05", "2025/06/03 13:10",
  "2025/06/03 15:00", "2025/06/04 09:35", "2025/06/04 09:40"
]), "5m");

// ② 期货夜盘（样本 futures_15s.json 的实测时刻）：收盘→21:00 断；夜盘→次日 09:00 不断
OUT.futNight = calcDayBoundaryStarts(K([
  "2024-06-03 14:59:45", "2024-06-03 21:00:00", "2024-06-03 22:59:45",
  "2024-06-04 09:00:00", "2024-06-04 14:59:45", "2024-06-04 21:00:00"
]), "15s");

// ③ 跨零点夜盘（21:00→02:30）：0 点不断、02:30→09:00 不断、次日收盘→21:00 断
OUT.futMidnight = calcDayBoundaryStarts(K([
  "2025-01-02 14:59:45", "2025-01-02 21:00:00", "2025-01-02 23:59:45",
  "2025-01-03 00:00:00", "2025-01-03 02:29:45", "2025-01-03 09:00:00",
  "2025-01-03 14:59:45", "2025-01-03 21:00:00"
]), "15s");

// ④ 无夜盘期货（股指 15:00→次日 09:30）与跨周末股票
OUT.futDayOnly = calcDayBoundaryStarts(K([
  "2025-06-03 15:00:00", "2025-06-04 09:30:00"
]), "30m");
OUT.weekend = calcDayBoundaryStarts(K([
  "2025-06-06 15:00", "2025-06-09 09:35"
]), "5m");

// ⑤ 30m 图每日 8 根一条日界（时间戳口径取自仓库样本）
//    股票/指数：结束时刻（stock_60m.json 实测 10:30/11:30/14:00/15:00 → 30m 为 .../14:00/14:30/15:00）
OUT.stock30m = calcDayBoundaryStarts(K([
  "2025/06/03 10:00", "2025/06/03 10:30", "2025/06/03 11:00", "2025/06/03 11:30",
  "2025/06/03 13:30", "2025/06/03 14:00", "2025/06/03 14:30", "2025/06/03 15:00",
  "2025/06/04 10:00", "2025/06/04 10:30", "2025/06/04 11:00", "2025/06/04 11:30",
  "2025/06/04 13:30", "2025/06/04 14:00", "2025/06/04 14:30", "2025/06/04 15:00"
]), "30m");
//    期指：开始时刻（futures_15s.json 首根 09:00:00 → 30m 为 09:30…14:30）
OUT.futIdx30m = calcDayBoundaryStarts(K([
  "2025-06-03 09:30:00", "2025-06-03 10:00:00", "2025-06-03 10:30:00", "2025-06-03 11:00:00",
  "2025-06-03 13:00:00", "2025-06-03 13:30:00", "2025-06-03 14:00:00", "2025-06-03 14:30:00",
  "2025-06-04 09:30:00", "2025-06-04 10:00:00", "2025-06-04 10:30:00", "2025-06-04 11:00:00",
  "2025-06-04 13:00:00", "2025-06-04 13:30:00", "2025-06-04 14:00:00", "2025-06-04 14:30:00"
]), "30m");
//    含夜盘期货 30m（开始时刻）：15:00 收盘→21:00 夜盘断，23:00→次日 09:00 不断
OUT.futNight30m = calcDayBoundaryStarts(K([
  "2025-06-03 14:30:00", "2025-06-03 21:00:00", "2025-06-03 22:30:00",
  "2025-06-04 09:00:00", "2025-06-04 14:30:00", "2025-06-04 21:00:00"
]), "30m");

// ⑥ 端点：前根 14:00 算收盘段、18:00 不算；间隔 ≤ 周期（同交易日连续 bar）不算
OUT.todFrom = calcDayBoundaryStarts(K(["2025/06/03 14:00", "2025/06/03 21:00"]), "30m");
OUT.todTo = calcDayBoundaryStarts(K(["2025/06/03 18:00", "2025/06/03 21:00"]), "30m");
OUT.gapShort = calcDayBoundaryStarts(K(["2025/06/03 14:58", "2025/06/03 14:59"]), "1m");
OUT.gapZero = calcDayBoundaryStarts(K(["2025/06/03 14:55", "2025/06/03 15:00"]), "5m");

// ⑦ 非日内 / 空 / 单根 / 无时间部分
OUT.daily = calcDayBoundaryStarts(K(["2025/06/03", "2025/06/04"]), "d");
OUT.weekly = calcDayBoundaryStarts(K(["2025/06/03 15:00", "2025/06/04 09:35"]), "w");
OUT.empty = calcDayBoundaryStarts([], "5m");
OUT.one = calcDayBoundaryStarts(K(["2025/06/03 15:00"]), "5m");
OUT.badDate = calcDayBoundaryStarts(K(["2025/06/03 15:00", "not-a-date"]), "5m");
OUT.nullArg = calcDayBoundaryStarts(null, "5m");

// ⑧ drawDayBoundaries 真实实现（假 ctx 记录调用）
function makeCtx() {
  const rec = { strokes: [], rects: 0, texts: 0, dashes: [], saves: 0, restores: 0 };
  const c = {
    strokeStyle: "", lineWidth: 0, _path: [], _dash: [], _rec: rec,
    save() { rec.saves++; },
    restore() { rec.restores++; },
    setLineDash(a) { this._dash = a.slice(); rec.dashes.push(a.slice()); },
    beginPath() { this._path = []; },
    moveTo(x, y) { this._path.push([x, y]); },
    lineTo(x, y) { this._path.push([x, y]); },
    stroke() { rec.strokes.push({ x: this._path[0], y: this._path[1], style: this.strokeStyle, lw: this.lineWidth, dash: this._dash.slice() }); },
    fillRect() { rec.rects++; },
    strokeRect() { rec.rects++; },
    fillText() { rec.texts++; }
  };
  return c;
}
function getBottomAreaBottomY() { return 220; }
var ctx = makeCtx();
var AREA = { x: 100, y: 20, w: 300, h: 100 };
var BARS = K([
  "2025/06/03 14:35", "2025/06/03 14:40", "2025/06/03 14:45", "2025/06/03 14:50",
  "2025/06/03 14:55", "2025/06/03 15:00",
  "2025/06/04 09:35", "2025/06/04 09:40", "2025/06/04 09:45", "2025/06/04 09:50"
]);
drawDayBoundaries(BARS, AREA, 30, 0, "5m");
OUT.draw = ctx._rec;
// 非日内周期：零绘制
ctx = makeCtx();
drawDayBoundaries(BARS, AREA, 30, 0, "d");
OUT.drawDaily = ctx._rec;
// 小数亚像素偏移：x = floor(100 + 30*6 - 12.5) + 0.5 = 267.5
ctx = makeCtx();
drawDayBoundaries(BARS, AREA, 30, 12.5, "5m");
OUT.drawFrac = ctx._rec;

console.log(JSON.stringify(OUT));
"""


def _collect(failures):
    js = _read(APP_JS)
    got = {
        "consts": _extract_consts(js),
        "parse": _extract(js, ANCHOR_PARSE),
        "calc": _extract(js, ANCHOR_CALC),
        "draw": _extract(js, ANCHOR_DRAW),
    }
    for k in ("consts", "parse", "calc", "draw"):
        _check(failures, "[0] 抽取可定位: " + k, bool(got[k]), True)
    return got


def _run(src, calc_src=None):
    harness = (HARNESS
               .replace("@@CONSTS@@", src["consts"])
               .replace("@@PARSE@@", src["parse"])
               .replace("@@CALC@@", calc_src if calc_src is not None else src["calc"])
               .replace("@@DRAW@@", src["draw"]))
    ok, out = _node_run(harness)
    if ok is None:
        return None, out
    if not ok:
        return False, out
    return json.loads(out.strip().splitlines()[-1]), ""


def test_boundary_calc(src, failures):
    res, err = _run(src)
    if res is None:
        print("[SKIPPED] 日分隔判定真执行：node 不在位（{}）".format(err))
        print("[SKIPPED] 这不是通过，也不代表已覆盖——只是本机缺依赖。")
        return None
    if res is False:
        failures.append("[1] node 执行失败")
        print("[FAIL] node 执行失败:\n" + err[:1200])
        return None

    print("-- 边界判定（真实 calcDayBoundaryStarts）--")
    _check(failures, "[0b] 周期表键集合 == 真实 INTRADAY_FREQS_JS（新增周期漏补跨度会转红，不再静默跳过）",
           res["freqKeys"], res["intradayKeys"])
    _check(failures, "[1] 股票午休不断、收盘→次日开盘断", res["stock"], [5])
    _check(failures, "[2] 期货夜盘：收盘→21:00 断；夜盘→09:00 不断", res["futNight"], [1, 5])
    _check(failures, "[3] 跨零点夜盘：0 点不断、02:30→09:00 不断", res["futMidnight"], [1, 7])
    _check(failures, "[4a] 无夜盘期货：收盘→次日开盘断", res["futDayOnly"], [1])
    _check(failures, "[4b] 跨周末：周五收盘→周一开盘断", res["weekend"], [1])
    _check(failures, "[5a] 30m 股票/指数（结束时刻口径）：每日 8 根一条线，仅 index 8 断",
           res["stock30m"], [8])
    _check(failures, "[5b] 30m 期指（开始时刻口径）：每日 8 根一条线，仅 index 8 断",
           res["futIdx30m"], [8])
    _check(failures, "[5c] 30m 含夜盘期货：15:00→21:00 断，23:00→次日 09:00 不断",
           res["futNight30m"], [1, 5])
    _check(failures, "[6a] 收盘窗起点 14:00 计入", res["todFrom"], [1])
    _check(failures, "[6b] 收盘窗终点 18:00 不计入", res["todTo"], [])
    _check(failures, "[6c] 间隔 1 分钟（=1m 周期）不算", res["gapShort"], [])
    _check(failures, "[6d] 间隔 5 分钟（=5m 周期）不算", res["gapZero"], [])
    _check(failures, "[7a] 日K / 周K 恒空",
           (res["daily"], res["weekly"]), ([], []))
    _check(failures, "[7b] 空 / 单根 / 坏日期 / null 恒空",
           (res["empty"], res["one"], res["badDate"], res["nullArg"]), ([], [], [], []))

    print("-- 绘制行为（真实 drawDayBoundaries + 假 ctx）--")
    d = res["draw"]
    _check(failures, "[8a] 仅 1 条竖线（边界在 index 6）", len(d["strokes"]), 1)
    if d["strokes"]:
        s = d["strokes"][0]
        _check(failures, "[8b] 竖线 x = 槽位左沿 280.5", (s["x"], s["y"]), ([280.5, 20], [280.5, 220]))
        _check(failures, "[8c] 1px 实线 + 固定色", (s["style"], s["lw"], s["dash"]),
               ("rgba(255,255,255,0.14)", 1, []))
    _check(failures, "[8d] 不画任何矩形 / 文字（无灰块、无日期签、无底纹）",
           (d["rects"], d["texts"]), (0, 0))
    _check(failures, "[8e] save/restore 成对", (d["saves"], d["restores"]), (1, 1))
    _check(failures, "[8f] 绘制期间 setLineDash 只用空数组（实线）",
           [x for x in d["dashes"] if x], [])
    fd = res["drawDaily"]
    _check(failures, "[8g] 日K：零绘制", (len(fd["strokes"]), fd["rects"], fd["texts"]), (0, 0, 0))
    fr = res["drawFrac"]
    _check(failures, "[8h] 亚像素偏移 12.5 → x = 267.5",
           [s["x"] for s in fr["strokes"]], [[267.5, 20]])
    return res


def test_discriminating_power(src, failures, real):
    """判别力自证：关键条件各变异一次，对应断言必须转红。"""
    if real is None:
        return
    print("-- 判别力自证 --")
    cond_anchor = "gapMin > freqSpan"
    if cond_anchor not in src["calc"]:
        failures.append("[9] 未找到间隔条件锚点")
        print("[FAIL] 未找到间隔条件锚点，无法做变异自证")
        return

    # 变异 A：阈值改回「≥ 周期」→ 复现 30m 画错（股票多 2 条、期指多 1 条，两种错法不一致）
    mut_ge = src["calc"].replace(cond_anchor, "gapMin >= freqSpan", 1)
    res_ge, err_ge = _run(src, mut_ge)
    if res_ge is None or res_ge is False:
        failures.append("[9] 阈值>=变异版执行失败")
        print("[FAIL] 变异版执行失败:\n" + str(err_ge)[:800])
        return
    _check(failures, "[9a] 复现原 bug：30m 股票/指数 每天多判 2 条（d1: 6,7；d2: 14,15）",
           res_ge["stock30m"], [6, 7, 8, 14, 15])
    _check(failures, "[9b] 复现原 bug：30m 期指每天只多判 1 条（d1: 7；d2: 15），与股票错法不同",
           res_ge["futIdx30m"], [7, 8, 15])
    _check(failures, "[9c] 正常版 30m 期指/股票均为 [8]（对照：非恒红）",
           (real["stock30m"], real["futIdx30m"]), ([8], [8]))

    # 变异 B：去掉间隔阈值 → 同交易日连续 bar 被误判
    mut_gap = src["calc"].replace(cond_anchor, "gapMin > -1", 1)
    res_gap, err_gap = _run(src, mut_gap)
    if res_gap is None or res_gap is False:
        failures.append("[9] 间隔阈值变异版执行失败")
        print("[FAIL] 变异版执行失败:\n" + str(err_gap)[:800])
        return
    _check(failures, "[9d] 去掉阈值：同日 14:55→15:00、14:58→14:59 被误判为日界",
           (res_gap["gapZero"], res_gap["gapShort"]), ([1], [1]))
    _check(failures, "[9e] 去掉阈值：原有用例不受影响（午休仍不断）", res_gap["stock"], [5])

    # 变异 C：去掉收盘窗 → 夜盘结束→次日 09:00 被误判
    win_anchor = "&& prev.tod >= DAY_CLOSE_TOD_FROM && prev.tod < DAY_CLOSE_TOD_TO"
    if win_anchor not in src["calc"]:
        failures.append("[9] 未找到收盘窗锚点")
        print("[FAIL] 未找到收盘窗锚点，无法做变异自证")
        return
    mutant2 = src["calc"].replace(win_anchor, "", 1)
    res2, err2 = _run(src, mutant2)
    if res2 is None or res2 is False:
        failures.append("[9] 收盘窗变异版执行失败")
        print("[FAIL] 变异版执行失败:\n" + str(err2)[:800])
        return
    _check(failures, "[9f] 去掉收盘窗：夜盘→次日 09:00 被误判为日界（03 进数组）",
           3 in res2["futNight"], True)
    _check(failures, "[9g] 去掉收盘窗：跨零点夜盘 09:00 被误判（05 进数组）；0 点间隔仅 15s 不误判",
           (3 in res2["futMidnight"], 5 in res2["futMidnight"]), (False, True))


def test_wiring(failures):
    """接入点：_renderChart 里必须在 drawGrid 之后、drawCandles 之前调用（= 最底层、数据全压其上）。"""
    print("-- 渲染接入顺序（_renderChart）--")
    js = _read(APP_JS)
    a_grid = js.find("drawGrid(area, priceRange);")
    a_day = js.find("drawDayBoundaries(klinesToDraw, area, barStep, subPixelOffset, freq);")
    a_candle = js.find("drawCandles(klinesToDraw, area, priceRange, barStep, barWidth, subPixelOffset);")
    a_slot = js.find("BOTTOM_INDICATORS[_slotAt(si)].draw(slotAreas[si], slotRanges[si], bottomCtx);")
    _check(failures, "[10a] drawGrid / drawDayBoundaries / drawCandles 三处接入点均唯一",
           (js.count("drawGrid(area, priceRange);"),
            js.count("drawDayBoundaries(klinesToDraw, area, barStep, subPixelOffset, freq);"),
            js.count("drawCandles(klinesToDraw, area, priceRange, barStep, barWidth, subPixelOffset);")),
           (1, 1, 1))
    _check(failures, "[10b] 顺序：drawGrid < drawDayBoundaries < 副图指标 < drawCandles",
           0 <= a_grid < a_day < a_slot < a_candle, True)
    _check(failures, "[10c] 几何与蜡烛同源：边界 x 用 barStep/subPixelOffset（与 drawCandles 同公式）",
           "const rawX = area.x + barStep * starts[k] - subPixelOffset;" in js, True)


def main():
    print("===== 日分隔（交易日界线）：源码抽取 + node 真执行 =====")
    failures = []
    src = _collect(failures)
    if not all(src.values()):
        print("\n===== 结果: 失败 {} 项（抽取锚点不可定位）=====".format(len(failures)))
        for x in failures:
            print(" -", x)
        return False
    real = test_boundary_calc(src, failures)
    print()
    test_wiring(failures)
    print()
    test_discriminating_power(src, failures, real)
    print()
    if failures:
        print("===== 结果: 失败 {} 项 =====".format(len(failures)))
        for x in failures:
            print(" -", x)
        return False
    print("===== 结果: 全部通过 =====")
    return True


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
