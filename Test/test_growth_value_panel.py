# -*- coding: utf-8 -*-
"""
「成长/价值」按钮 / 面板 / 后端（AppGrowthValue）契约护栏
=====================================================================
需求原文：在股票页面的 ETF份额 按钮前，增加「成长/价值」按钮，实现比值曲线
（实施方案：创业板指 399006 ÷ 中证红利 000922 日收盘比值，样本起点
2010-06-01 创业板指发布日；0.3 / 0.7 两条历史极值参考线约 p5 / p99，
只作极端强弱参考、非机械买卖信号 —— 与 2026-12-23 复核结论一致）。

分层护栏（全部零网络）：
  静态层：
    ① 按钮位置（两融余额 → 成长/价值 → ETF份额 → PE/PB BAND）/ 文案 /
       内联事件 / 面板骨架 / 标题 / CSS
    ② 前端组件区块 + 取数接口 + 关闭守卫 + 与其他四块浮层互斥 +
       点击面板外关闭 + syncDataBtnState 唯一写入点
    ③ 后端：新浪创业板指日线 + 中证官网中证红利行情 / 路由 / Orch re-export
    ④ phase6 window API 内联桥登记 + phase3 路由基线快照
  后端真行为（mock 数据源，零网络）：
    ⑤ 数据源解析：新浪数组 / 中证信封 code==200 / 非法行跳过 / 缺失与
       截断覆盖（最早晚于起点）/ 异常 → DataFetchError
    ⑥ 比值与统计：共同交易日交集、current/percentile/median/p5/p95/p99/
       min/max 及日期、below_low_pct/above_high_pct、thresholds、symbols
    ⑦ 无共同交易日 → DataFetchError；时间窗过滤（起点之前剔除）
  前端真渲染（node 抽真函数 + canvas/DOM 桩）：
    ⑧ 统计栏 / 两条阈值参考线 / 图例 / 日期轴 / 当前点标注 / 口径注 /
       脏字段不上屏 / 空态
    ⑨ 按钮灰化与开关行为（灰化守卫、互斥关闭、打开取数、再次点击关闭）

运行：python Test/test_growth_value_panel.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TEST_DIR)
sys.path.insert(0, REPO_ROOT)
FRONTEND = os.path.join(REPO_ROOT, "Frontend")
APP_JS = os.path.join(FRONTEND, "app.js")
APP_HTML = os.path.join(FRONTEND, "app.html")
APP_CSS = os.path.join(FRONTEND, "app.css")

_FAILURES = []


def check(cond, desc, extra=""):
    if cond:
        print(f"  [OK] {desc}")
    else:
        print(f"  [FAIL] {desc} {extra}")
        _FAILURES.append(desc)


def read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read().replace("\r\n", "\n")


def _extract_fn(src, name):
    m = re.search(r"^\s{8}function\s+" + re.escape(name) + r"\s*\(", src, re.M)
    if not m:
        return None
    brace = src.find("{", m.end())
    if brace < 0:
        return None
    depth = 0
    for i in range(brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():i + 1]
    return None


def _extract_win_fn(src, name):
    m = re.search(r"^\s*window\." + re.escape(name)
                  + r"\s*=\s*function\s*\(", src, re.M)
    if not m:
        return None
    brace = src.find("{", m.end())
    if brace < 0:
        return None
    depth = 0
    for i in range(brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():i + 1]
    return None


# ── 静态层 ────────────────────────────────────────────────────────────

def test_static():
    html = read(APP_HTML)
    css = read(APP_CSS)
    js = read(APP_JS)
    api = read(os.path.join(REPO_ROOT, "FrontAPI.py"))
    orch = read(os.path.join(REPO_ROOT, "App", "AppOrch.py"))
    core = read(os.path.join(REPO_ROOT, "App", "AppGrowthValue.py"))
    guards = read(os.path.join(TEST_DIR, "test_phase6_guards.py"))
    snap = read(os.path.join(TEST_DIR, "snapshots", "phase3_routes.json"))

    i_margin = html.find('id="btn-margin"')
    i_gv = html.find('id="btn-growth-value"')
    i_etf = html.find('id="btn-etf-share"')
    i_pepb = html.find('id="btn-pepb"')
    check(i_margin >= 0 and i_gv > i_margin and i_gv < i_etf < i_pepb,
          "① 成长/价值按钮紧邻 ETF份额之前（两融余额→成长/价值→ETF份额→PE/PB BAND）",
          f"margin={i_margin} gv={i_gv} etf={i_etf} pepb={i_pepb}")
    check('onclick="toggleGrowthValuePanel()"' in html
          and ">成长/价值</button>" in html,
          "① 按钮文案与内联事件", html[i_gv:i_gv + 200])
    check('id="growth-value-panel"' in html
          and 'id="growth-value-chart"' in html
          and all(f'id="growth-value-{k}"' in html
                  for k in ("current", "percentile", "median", "range",
                            "note", "empty", "stats")),
          "① 面板骨架：canvas + 四格统计 + 口径注 + 空态齐全")
    check('onclick="closeGrowthValuePanel()"' in html,
          "① 面板关闭键绑定 closeGrowthValuePanel()")
    check('id="growth-value-indices"' in html
          and 'id="growth-value-sub"' in html
          and "÷ 中证红利（日收盘比值 · 2010-06 至今）" in html,
          "① 标题栏成长端单选容器 + 副标题（÷ 中证红利 · 默认 2010-06 至今）")
    check("#growth-value-chart" in css and ".gv-note" in css
          and ".gv-sub" in css and ".gv-panel .etf-indices" in css,
          "① CSS：画布 300px + 口径注 / 副标题 / 单选区间距样式")

    check("[COMPONENT] GrowthValuePanel" in js, "② 组件区块 GrowthValuePanel 在位")
    for fn in ("fmtGvRatio", "fmtGvThreshold", "fmtGvAxisDate",
               "loadGrowthValueData", "renderGrowthValueChart",
               "gvTargetByKey", "saveGrowthValueTarget", "restoreGrowthValueTarget",
               "bindGrowthValueNav", "renderGrowthValueNav", "updateGrowthValueSub",
               "switchGrowthValueTarget"):
        check(f"function {fn}(" in js, f"② 函数 {fn} 在位")
    check("var GV_TARGETS =" in js and '"cyb"' in js and '"kc50"' in js
          and 'var GV_STORE_TARGET = "growth_value_target"' in js
          and "创业板指" in js and "科创50" in js,
          "② 成长端单选清单 GV_TARGETS（创业板指 / 科创50）+ 持久化键")
    check("/api/growth-value/read?target=" in js
          and "encodeURIComponent(_gvTarget)" in js,
          "② 取数走 /api/growth-value/read?target=<cyb|kc50>")
    toggle = _extract_win_fn(js, "toggleGrowthValuePanel") or ""
    check("btn.disabled" in toggle
          and all(w in toggle for w in ("closeAmoPanel()", "closeMarginPanel()",
                                        "closePepbPanel()", "closeEtfSharePanel()",
                                        "restoreGrowthValueTarget()",
                                        "renderGrowthValueNav()",
                                        "loadGrowthValueData()")),
          "② toggleGrowthValuePanel：灰化守卫 + 打开时关掉其余四块浮层 + 恢复口径 + 取数")
    close_fn = _extract_win_fn(js, "closeGrowthValuePanel") or ""
    check("classList.remove" in close_fn and "_gvReqSeq" in close_fn,
          "② closeGrowthValuePanel：隐藏面板 + 在途响应作废")
    for win, name in (("toggleAmoPanel", "Amo"), ("toggleMarginPanel", "Margin"),
                      ("togglePepbPanel", "Pepb"),
                      ("toggleEtfSharePanel", "EtfShare")):
        body = _extract_win_fn(js, win) or ""
        check("closeGrowthValuePanel" in body,
              f"② 打开 {name} 面板时同时关闭成长/价值（互斥）")
    sync_fn = _extract_fn(js, "syncDataBtnState") or ""
    check(sync_fn.count('"btn-growth-value"') == 1
          and "closeGrowthValuePanel" in sync_fn,
          "② syncDataBtnState 是 btn-growth-value 的唯一写入点且灰化即关面板")
    check('addEventListener("mousedown"' in js
          and '"growth-value-panel"' in js
          and '"btn-growth-value"' in js,
          "② 点击面板外 / 按钮外区域自动关闭")
    # 口径注实证叙事必须由响应 stats 生成（评审 P3-1 回归护栏）：不写死历史日期/数值
    render_fn = _extract_fn(js, "renderGrowthValueChart") or ""
    check("2010–2012 多次提前触发" not in js
          and "2014-02 曾到 0.69" not in js
          and "2024-01 首次触及后" not in js
          and "才见顶" not in js,
          "② 口径注不含写死的历史叙事（旧硬编码文案已移除）", render_fn[-400:])
    check(all(f in render_fn for f in ("stats.low_first_date",
                                       "stats.high_first_date",
                                       "stats.min_date", "stats.max_date")),
          "② 口径注实证取响应数据：low_first_date / high_first_date / min_date / max_date")
    check('"low_first_date"' in core and '"high_first_date"' in core,
          "③ 后端 stats 回传阈值首次触及日 low_first_date / high_first_date")

    check('@router.get("/api/growth-value/read")' in api
          and "orch.call_growth_value" in api
          and "async def api_growth_value_read" in api
          and 'target: str = Query("cyb")' in api
          and "run_in_threadpool(orch.call_growth_value, target)" in api,
          "③ REST 路由 /api/growth-value/read?target= → orch.call_growth_value")
    check("from App.AppGrowthValue import call_growth_value" in orch
          and '"call_growth_value"' in orch,
          "③ AppOrch re-export call_growth_value")
    check("getKLineData" in core and "sz399006" in core
          and "csindex-home/perf/index-perf" in core
          and '"000922"' in core and '"000688"' in core
          and '"2020-07-23"' in core,
          "③ 数据源：新浪（创业板指）+ 中证官网（科创50 / 中证红利）")
    check("_LOW_THRESHOLD = 0.3" in core
          and "_HIGH_THRESHOLD = 0.7" in core
          and "_KQ_LOW = 0.05" in core and "_KQ_HIGH = 0.99" in core
          and '"thresholds": (_LOW_THRESHOLD, _HIGH_THRESHOLD)' in core
          and '"thresholds": None' in core,
          "③ 参考线口径：创业板指固定 0.3/0.7；科创50 全样本 p5/p99 动态")
    check("BadRequestError" in core and "_resolve_target" in core,
          "③ 非法 target → BadRequestError（_resolve_target 校验）")
    check('"toggleGrowthValuePanel"' in guards
          and '"closeGrowthValuePanel"' in guards,
          "④ phase6 window API 内联桥已登记两个函数")
    check("/api/growth-value/read" in snap,
          "④ 路由基线快照（phase3_routes.json）已登记新路由")


# ── 后端真行为（mock 数据源，零网络）──────────────────────────────────

def _fake_resp(payload, status=200):
    def raise_for_status():
        if status >= 400:
            raise RuntimeError(f"HTTP {status}")
    return types.SimpleNamespace(status_code=status, raise_for_status=raise_for_status,
                                 json=lambda: payload)


def _fake_requests(get_fn):
    return types.SimpleNamespace(get=get_fn)


def test_backend_sources():
    import App.AppGrowthValue as G
    from App.AppErrors import DataFetchError

    orig_req = G._requests_mod
    try:
        # 新浪：正常数组 + 非法行跳过 + 起点过滤
        calls = []

        def get_ok(url, params=None, headers=None, timeout=None):
            calls.append((url, params))
            if "sina" in url:
                return _fake_resp([
                    {"day": "2010-05-31", "close": "900.0"},
                    {"day": "2010-06-01", "close": "973.233"},
                    {"day": "bad", "close": "1"},
                    {"day": "2010-06-02", "close": "nan"},
                    {"day": "2010-06-03", "close": "997.12"},
                ])
            return _fake_resp({"code": "200", "data": [
                {"tradeDate": "20100531", "close": 2700.0},
                {"tradeDate": "20100601", "close": 2728.6},
                {"tradeDate": "20100602", "close": 2730.0},
                {"tradeDate": "20100604", "close": 2750.0},
            ]})

        G._requests_mod = lambda: _fake_requests(get_ok)
        g = G._fetch_growth_closes("2010-06-01")
        check(g == {"2010-06-01": 973.233, "2010-06-03": 997.12},
              "⑤ 新浪日线：数组解析、跳过非法行、过滤起点之前", str(g))
        v = G._fetch_value_closes("2010-06-01")
        check(v == {"2010-06-01": 2728.6, "2010-06-02": 2730.0,
                    "2010-06-04": 2750.0},
              "⑤ 中证官网：tradeDate 8 位归一 + 信封 code=200 + 过滤", str(v))
        check(calls and calls[0][0] == G._SINA_URL
              and calls[0][1].get("symbol") == "sz399006"
              and calls[0][1].get("datalen") == str(G._SINA_DATALEN),
              "⑤ 新浪请求参数：symbol=sz399006 / datalen 留足历史", str(calls[0]))
        check(calls[1][0] == G._CSINDEX_URL
              and calls[1][1].get("indexCode") == "000922"
              and calls[1][1].get("startDate") == "20100601",
              "⑤ 中证请求参数：indexCode=000922 / startDate=YYYYMMDD", str(calls[1]))

        # 科创50：中证官网 000688，起点 2020-07-23
        kc_calls = []

        def get_kc(url, params=None, headers=None, timeout=None):
            kc_calls.append((url, params))
            return _fake_resp({"code": "200", "data": [
                {"tradeDate": "20200722", "close": 1400.0},
                {"tradeDate": "20200723", "close": 1494.14},
                {"tradeDate": "20200724", "close": 1389.31},
            ]})

        G._requests_mod = lambda: _fake_requests(get_kc)
        kc = G._fetch_kc50_closes("2020-07-23")
        check(kc == {"2020-07-23": 1494.14, "2020-07-24": 1389.31},
              "⑤ 科创50：中证官网 code=000688 解析 + 起点过滤", str(kc))
        check(bool(kc_calls) and kc_calls[0][0] == G._CSINDEX_URL
              and kc_calls[0][1].get("indexCode") == "000688"
              and kc_calls[0][1].get("startDate") == "20200723",
              "⑤ 科创50 请求参数：indexCode=000688 / startDate=20200723",
              str(kc_calls[0] if kc_calls else None))

        # 新浪返回非数组 / 截断（最早晚于起点）/ 空数据 → DataFetchError
        for tag, payload, key in (
                ("非数组", {"data": []}, "sina"),
                ("无有效行", [{"day": "bad", "close": "1"}], "sina"),
                ("截断覆盖",
                 [{"day": "2010-06-02", "close": "990"}], "sina"),
                ("中证错误信",
                 {"code": "500", "msg": "err", "data": []}, "csindex"),
                ("中证缺data",
                 {"code": "200"}, "csindex"),
                ("中证空data",
                 {"code": "200", "data": []}, "csindex")):
            def get_bad(url, params=None, headers=None, timeout=None, _p=payload):
                return _fake_resp(_p)
            G._requests_mod = lambda: _fake_requests(get_bad)
            raised = None
            try:
                if key == "sina":
                    G._fetch_growth_closes("2010-06-01")
                else:
                    G._fetch_value_closes("2010-06-01")
            except DataFetchError as exc:
                raised = exc
            check(raised is not None, f"⑤ 异常路径（{tag}）→ DataFetchError")

        # 网络异常 → DataFetchError
        def get_boom(*a, **k):
            raise ConnectionError("net down")
        G._requests_mod = lambda: _fake_requests(get_boom)
        raised = None
        try:
            G._fetch_growth_closes("2010-06-01")
        except DataFetchError as exc:
            raised = exc
        check(raised is not None and "net down" in str(raised),
              "⑤ 网络异常 → DataFetchError（带原因）")
    finally:
        G._requests_mod = orig_req


def test_backend_ratio_stats():
    import App.AppGrowthValue as G
    from App.AppErrors import DataFetchError

    orig_g, orig_v = G._fetch_growth_closes, G._fetch_value_closes
    try:
        growth = {"2010-06-01": 100.0, "2012-01-19": 50.0,
                  "2015-06-03": 300.0, "2021-02-10": 200.0,
                  "2026-06-30": 320.0, "2026-12-22": 80.0,
                  "2026-12-21": 90.0}   # 仅成长侧有
        value = {"2010-06-01": 200.0, "2012-01-19": 200.0,
                 "2015-06-03": 500.0, "2021-02-10": 250.0,
                 "2026-06-30": 400.0, "2026-12-22": 200.0,
                 "2026-12-20": 210.0}  # 仅价值侧有
        G._fetch_growth_closes = lambda start=G._START_DATE: dict(growth)
        G._fetch_value_closes = lambda start=G._START_DATE: dict(value)
        r = G.call_growth_value()
        check(r["dates"] == ["2010/06/01", "2012/01/19", "2015/06/03",
                             "2021/02/10", "2026/06/30", "2026/12/22"],
              "⑥ 取共同交易日交集（单侧日期剔除）、输出斜杠日期", str(r["dates"]))
        check(r["ratio"] == [0.5, 0.25, 0.6, 0.8, 0.8, 0.4],
              "⑥ 比值 = 创业板指收盘 / 中证红利收盘（4 位小数）", str(r["ratio"]))
        s = r["stats"]
        check(s["n"] == 6 and s["current"] == 0.4
              and s["current_date"] == "2026/12/22",
              "⑥ 统计：样本数 / 当前比值与日期", str(s))
        check(s["min"] == 0.25 and s["min_date"] == "2012/01/19"
              and s["max"] == 0.8 and s["max_date"] == "2021/02/10",
              "⑥ 统计：最低 / 最高比值及日期", str(s))
        check(s["percentile"] == 33.3 and s["median"] == 0.55,
              "⑥ 统计：当前分位（≤当前的天数占比）/ 中位", str(s))
        check(r["target"] == "cyb"
              and r["thresholds"] == {"low": 0.3, "high": 0.7}
              and r["symbols"]["growth"] == {"code": "399006", "name": "创业板指"}
              and r["symbols"]["value"] == {"code": "000922", "name": "中证红利"},
              "⑥ 阈值与成分指数标的口径回传（target=cyb）",
              f"{r.get('target')} {r['thresholds']}")

        # 阈值两侧占比：仅 0.25 落在 ≤0.3（1/6）；0.8/0.8 共 2/6 ≥0.7
        check(s["below_low_pct"] == 16.7 and s["above_high_pct"] == 33.3,
              "⑥ 阈值两侧交易日占比（≤0.3 / ≥0.7）", str(s))
        # 阈值首次触及日：首个 ≤0.3 = 2012/01/19（0.25）；首个 ≥0.7 = 2021/02/10（0.8）
        check(s["low_first_date"] == "2012/01/19"
              and s["high_first_date"] == "2021/02/10",
              "⑥ 阈值首次触及日（≤low / ≥high 首个交易日，供口径注生成）",
              str(s))

        # 无共同交易日 → DataFetchError
        G._fetch_growth_closes = lambda start=G._START_DATE: {"2010-06-01": 1.0}
        G._fetch_value_closes = lambda start=G._START_DATE: {"2010-06-02": 1.0}
        raised = None
        try:
            G.call_growth_value()
        except DataFetchError as exc:
            raised = exc
        check(raised is not None and "共同交易日" in str(raised),
              "⑦ 无共同交易日 → DataFetchError")
    finally:
        G._fetch_growth_closes, G._fetch_value_closes = orig_g, orig_v


def test_backend_kc50_stats():
    import App.AppGrowthValue as G
    from App.AppErrors import BadRequestError

    orig_k, orig_v = G._fetch_kc50_closes, G._fetch_value_closes
    try:
        dates = ["2020-07-23", "2021-07-29", "2022-04-14", "2023-04-07",
                 "2024-01-30", "2024-04-19", "2025-10-09", "2026-06-30",
                 "2026-12-21", "2026-12-22"]
        ratios = [0.13, 0.15, 0.18, 0.22, 0.26, 0.30, 0.34, 0.38, 0.42, 0.44]
        kc = {d: float(round(r * 1000)) for d, r in zip(dates, ratios)}
        value = {d: 1000.0 for d in dates}
        seen = []
        G._fetch_kc50_closes = lambda start=G._KC50_START_DATE: (
            seen.append(start) or dict(kc))
        G._fetch_value_closes = lambda start=G._START_DATE: dict(value)
        r = G.call_growth_value("kc50")
        check(seen == ["2020-07-23"],
              "⑥ kc50：成长端取数起点 = 2020-07-23（发布日）", str(seen))
        check(r["target"] == "kc50"
              and r["dates"] == [d.replace("-", "/") for d in dates]
              and r["ratio"] == ratios,
              "⑥ kc50：target / 斜杠日期 / 比值 = 科创50 ÷ 中证红利（4 位）",
              str(r["dates"][:2]) + str(r["ratio"]))
        s = r["stats"]
        check(s["n"] == 10 and s["current"] == 0.44
              and s["percentile"] == 100.0 and s["median"] == 0.28
              and s["min"] == 0.13 and s["max"] == 0.44,
              "⑥ kc50：统计 current / 分位 / 中位 / 极值", str(s))
        check(r["thresholds"] == {"low": 0.13, "high": 0.44}
              and s["p5"] == 0.13 and s["p99"] == 0.44,
              "⑥ kc50：参考线 = 全样本 p5 / p99（动态，非 0.3/0.7）",
              str(r["thresholds"]))
        check(s["below_low_pct"] == 10.0 and s["above_high_pct"] == 10.0,
              "⑥ kc50：阈值两侧占比按回传 thresholds 统计", str(s))
        # 阈值首次触及日按动态 p5/p99 口径计算：首个 ≤0.13 = 2020/07/23（0.13）；
        # 首个 ≥0.44 = 2026/12/22（0.44）
        check(s["low_first_date"] == "2020/07/23"
              and s["high_first_date"] == "2026/12/22",
              "⑥ kc50：阈值首次触及日随动态阈值计算", str(s))
        check(r["symbols"]["growth"] == {"code": "000688", "name": "科创50"}
              and r["symbols"]["value"] == {"code": "000922", "name": "中证红利"},
              "⑥ kc50：成分指数代码与名称回传", str(r["symbols"]))

        raised = None
        try:
            G.call_growth_value("hs300")
        except BadRequestError as exc:
            raised = exc
        check(raised is not None and "hs300" in str(raised),
              "⑦ 非法 target → BadRequestError", str(raised))
    finally:
        G._fetch_kc50_closes, G._fetch_value_closes = orig_k, orig_v


# ── 前端真渲染（node 抽真函数 + DOM/canvas 桩）─────────────────────────

RENDER_HARNESS = r"""
function mkRec(){
  var rec = {texts: [], placed: [], strokes: 0, fills: 0, arcs: 0,
             fillRects: 0, dashes: 0, cleared: false};
  var ctx = {
    fillStyle: "", strokeStyle: "", lineWidth: 1, font: "", textAlign: "left",
    clearRect: function(){ rec.cleared = true; },
    fillRect: function(){ rec.fillRects += 1; },
    beginPath: function(){}, closePath: function(){},
    moveTo: function(){}, lineTo: function(){},
    stroke: function(){ rec.strokes += 1; },
    fill: function(){ rec.fills += 1; },
    arc: function(){ rec.arcs += 1; },
    setLineDash: function(a){ if (a && a.length) rec.dashes += 1; },
    createLinearGradient: function(){ return {addColorStop: function(){}}; },
    measureText: function(t){ return {width: String(t).length * 6}; },
    fillText: function(t, x, y){
      rec.texts.push(String(t));
      rec.placed.push([String(t), x, y, ctx.textAlign]);
    }
  };
  rec.ctx = ctx;
  return rec;
}
var REC = mkRec();
function mkEl(id){
  if (id === "growth-value-chart") {
    return {id: id, width: 660, height: 300,
            getContext: function(){ return REC.ctx; }};
  }
  return {id: id, textContent: "", style: {display: ""}, title: ""};
}
var els = {};
["growth-value-chart", "growth-value-empty", "growth-value-note",
 "growth-value-current", "growth-value-percentile", "growth-value-median",
 "growth-value-range", "growth-value-sub",
 "growth-value-percentile-label"].forEach(function(id){ els[id] = mkEl(id); });
var document = { getElementById: function(id){ return els[id] || null; } };
%FUNCS%
renderGrowthValueChart(%DATA%);
console.log(JSON.stringify({
  current: els["growth-value-current"].textContent,
  percentile: els["growth-value-percentile"].textContent,
  median: els["growth-value-median"].textContent,
  range: els["growth-value-range"].textContent,
  note: els["growth-value-note"].textContent,
  noteDisplay: els["growth-value-note"].style.display,
  empty: els["growth-value-empty"].textContent,
  emptyDisplay: els["growth-value-empty"].style.display,
  sub: els["growth-value-sub"].textContent,
  pctTitle: els["growth-value-percentile-label"].title,
  texts: REC.texts, placed: REC.placed, strokes: REC.strokes,
  fills: REC.fills, arcs: REC.arcs, dashes: REC.dashes, cleared: REC.cleared
}));
"""


def _run_node(harness, funcs, payload):
    node = shutil.which("node")
    if not node:
        return None, "node 不在位（真渲染层必须实跑，不降级 SKIP）"
    src = read(APP_JS)
    bodies = []
    for name in funcs:
        body = _extract_fn(src, name)
        if body is None:
            return None, f"抽不到真函数 {name}"
        bodies.append(body)
    code = (harness.replace("%FUNCS%", "\n".join(bodies))
            .replace("%DATA%", json.dumps(payload, ensure_ascii=False)))
    tmpdir = tempfile.mkdtemp(prefix="growth_value_panel_")
    jf = os.path.join(tmpdir, "harness.js")
    try:
        with open(jf, "w", encoding="utf-8") as f:
            f.write(code)
        proc = subprocess.run([node, jf], capture_output=True, text=True,
                              timeout=60)
        if proc.returncode != 0:
            return None, (proc.stderr or proc.stdout)[:400]
        return json.loads(proc.stdout.strip().splitlines()[-1]), None
    except Exception as exc:
        return None, str(exc)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_real_render():
    data = {
        "target": "cyb",
        "dates": ["2010/06/01", "2012/01/19", "2015/06/03",
                  "2026/06/30", "2026/12/22"],
        "ratio": [0.3566, 0.2525, 0.60, 0.8647, 0.4106],
        "stats": {"current": 0.4106, "current_date": "2026/12/22",
                  "percentile": 44.5, "median": 0.4417,
                  "p5": 0.2967, "p95": 0.6498, "p99": 0.7181,
                  "min": 0.2525, "min_date": "2012/01/19",
                  "max": 0.8647, "max_date": "2026/06/30",
                  "below_low_pct": 5.6, "above_high_pct": 1.4,
                  "low_first_date": "2010/10/15",
                  "high_first_date": "2021/01/21", "n": 4022},
        "thresholds": {"low": 0.3, "high": 0.7},
        "symbols": {"growth": {"code": "399006", "name": "创业板指"},
                    "value": {"code": "000922", "name": "中证红利"}},
        # 其它模块 / 旧口径脏字段：一个都不许上屏
        "balances": [999999], "RZYE": 777777, "amounts": [888888],
        "legacy_threshold": 0.1234,
    }
    out, err = _run_node(RENDER_HARNESS,
                         ("fmtGvRatio", "fmtGvThreshold", "fmtGvAxisDate",
                          "updateGrowthValueSub", "renderGrowthValueChart"), data)
    if err:
        check(False, "⑧ node 真渲染 harness 执行失败", err)
        return
    check(out["current"] == "0.4106" and out["percentile"] == "44.5%"
          and out["median"] == "0.4417"
          and out["range"] == "0.2525 ~ 0.8647",
          "⑧ 统计栏：当前比值 / 历史分位 / 区间中位 / 历史区间",
          f"{out['current']} {out['percentile']} {out['median']} {out['range']}")
    check(out["sub"] == "÷ 中证红利（日收盘比值 · 2010-06 至今）"
          and out["pctTitle"] == "当前比值在 2010-06 至今全样本中的分位",
          "⑧ 副标题与分位悬停按响应日期起点更新（cyb 2010-06）",
          f"{out['sub']} | {out['pctTitle']}")
    texts = out["texts"]
    joined = " ".join(texts)
    check("0.3 低位参考（≈p5）" in texts
          and "0.7 高位参考（≈p99）" in texts
          and out["dashes"] >= 4,
          "⑧ 两条历史极值参考线（0.3 / 0.7，虚线）带文字标注",
          str([t for t in texts if "参考" in t]))
    check("0.30" not in [t for t in texts if "参考" in t]
          and "0.70" not in [t for t in texts if "参考" in t],
          "⑧ 阈值文案用短格式（0.3 / 0.7，非 0.30 / 0.70）")
    check("创业板指/中证红利" in texts
          and "0.3 / 0.7 历史极值参考线" in texts,
          "⑧ 图例：比值曲线 + 历史极值参考线")
    date_labels = [t for t in texts if re.match(r"^\d{2}-\d{2}-\d{2}$", t)]
    check(date_labels == ["10-06-01", "12-01-19", "15-06-03",
                          "26-06-30", "26-12-22"],
          "⑧ 日期轴按 %Y/%m/%d → YY-MM-DD 上屏", str(date_labels))
    check("0.20" in texts and "0.90" in texts and "比值" in texts,
          "⑧ 纵轴覆盖 0.2~0.9（含两条阈值线）并标注「比值」",
          str([t for t in texts if re.match(r"^0\.\d\d$", t)]))
    cur_label = "当前 0.4106（44.5% 分位）"
    placed_cur = [r for r in out["placed"] if r[0] == cur_label]
    check(cur_label in texts and len(placed_cur) == 1
          and placed_cur[0][3] == "right",
          "⑧ 当前点标注在最右端左侧（右对齐，不被画布裁掉）",
          str(placed_cur))
    check("历史口径：0.3 以下占 5.6%、0.7 以上占 1.4%" in out["note"]
          and "不是机械买卖信号" in out["note"]
          and "0.3 首次出现于 2010-10-15，其后最低 0.2525（2012-01-19）" in out["note"]
          and "0.7 首次出现于 2021-01-21，其后最高 0.8647（2026-06-30）" in out["note"]
          and out["noteDisplay"] == "block",
          "⑧ 口径注：阈值两侧占比 + 由 stats 生成的「首次触及日 → 其后极值」实证",
          out["note"])
    check(out["strokes"] >= 10 and out["fills"] >= 5
          and out["arcs"] == 4 and out["cleared"],
          "⑧ 画布画出网格 / 曲线面积 / 阈值线 / 极值点 / 当前点 / 图例",
          f"strokes={out['strokes']} fills={out['fills']} arcs={out['arcs']}")
    check(all(w not in joined and w not in out["note"]
              for w in ("999999", "888888", "777777", "0.1234",
                        "legacy_threshold", "balances", "RZYE")),
          "⑧ 脏字段一个都不上屏", joined[:160])

    # kc50 口径：标题 / 图例 / 参考线 / 口径注全部按 target + 响应 thresholds 动态出
    kc_data = {
        "target": "kc50",
        "dates": ["2020/07/23", "2024/04/19", "2025/10/09",
                  "2026/06/30", "2026/12/22"],
        "ratio": [0.3320, 0.1279, 0.2797, 0.4396, 0.2301],
        "stats": {"current": 0.2301, "current_date": "2026/12/22",
                  "percentile": 56.5, "median": 0.2163,
                  "p5": 0.1369, "p95": 0.3193, "p99": 0.3627,
                  "min": 0.1279, "min_date": "2024/04/19",
                  "max": 0.4396, "max_date": "2026/06/30",
                  "below_low_pct": 4.8, "above_high_pct": 1.0,
                  "low_first_date": "2024/01/30",
                  "high_first_date": "2026/06/22", "n": 1557},
        "thresholds": {"low": 0.1369, "high": 0.3627},
        "symbols": {"growth": {"code": "000688", "name": "科创50"},
                    "value": {"code": "000922", "name": "中证红利"}},
    }
    out_k, err_k = _run_node(RENDER_HARNESS,
                             ("fmtGvRatio", "fmtGvThreshold", "fmtGvAxisDate",
                              "updateGrowthValueSub", "renderGrowthValueChart"),
                             kc_data)
    if err_k:
        check(False, "⑧ kc50 真渲染 harness 执行失败", err_k)
        return
    ktexts = out_k["texts"]
    kjoined = " ".join(ktexts)
    check(out_k["current"] == "0.2301" and out_k["percentile"] == "56.5%"
          and out_k["median"] == "0.2163"
          and out_k["range"] == "0.1279 ~ 0.4396",
          "⑧ kc50：统计栏按新口径响应渲染",
          f"{out_k['current']} {out_k['percentile']} {out_k['median']} {out_k['range']}")
    check(out_k["sub"] == "÷ 中证红利（日收盘比值 · 2020-07 至今）"
          and out_k["pctTitle"] == "当前比值在 2020-07 至今全样本中的分位",
          "⑧ kc50：副标题与分位悬停更新为 2020-07 至今",
          f"{out_k['sub']} | {out_k['pctTitle']}")
    check("0.1369 低位参考（≈p5）" in ktexts
          and "0.3627 高位参考（≈p99）" in ktexts
          and "0.3 低位参考" not in kjoined
          and "0.7 高位参考" not in kjoined,
          "⑧ kc50：参考线随响应 thresholds（0.1369 / 0.3627），不沿用 0.3 / 0.7",
          str([t for t in ktexts if "参考" in t]))
    check("科创50/中证红利" in ktexts
          and "0.1369 / 0.3627 历史极值参考线" in ktexts,
          "⑧ kc50：图例 = 成长端名称 + 当前口径阈值",
          str([t for t in ktexts if "参考线" in t or "红利" in t]))
    check("历史口径：0.1369 以下占 4.8%、0.3627 以上占 1.0%" in out_k["note"]
          and "0.1369 首次出现于 2024-01-30，其后最低 0.1279（2024-04-19）" in out_k["note"]
          and "0.3627 首次出现于 2026-06-22，其后最高 0.4396（2026-06-30）" in out_k["note"]
          and out_k["noteDisplay"] == "block",
          "⑧ kc50：口径注阈值两侧占比 + 按动态阈值生成的实证（非写死文案）",
          out_k["note"])
    check("当前 0.2301（56.5% 分位）" in ktexts
          and out_k["arcs"] == 4 and out_k["strokes"] >= 10
          and out_k["fills"] >= 5 and out_k["cleared"],
          "⑧ kc50：当前点标注 / 画布元素齐全", str(out_k["arcs"]))

    # 空态
    out2, err2 = _run_node(RENDER_HARNESS,
                           ("fmtGvRatio", "fmtGvThreshold", "fmtGvAxisDate",
                            "updateGrowthValueSub",
                            "renderGrowthValueChart"),
                           {"dates": [], "ratio": [],
                            "stats": {}, "thresholds": {"low": 0.3, "high": 0.7}})
    if err2:
        check(False, "⑧ 空态 harness 执行失败", err2)
        return
    check(out2["empty"] == "暂无成长/价值比值数据"
          and out2["emptyDisplay"] == "block" and out2["strokes"] == 0
          and out2["current"] == "--" and out2["percentile"] == "--"
          and out2["noteDisplay"] == "none",
          "⑧ 空序列 → 空态文案、统计为 --、不画曲线、口径注隐藏", str(out2))

    # 统计缺失但不崩（防脏响应）
    out3, err3 = _run_node(RENDER_HARNESS,
                           ("fmtGvRatio", "fmtGvThreshold", "fmtGvAxisDate",
                            "updateGrowthValueSub",
                            "renderGrowthValueChart"),
                           {"dates": ["2020/01/02", "2020/01/03"],
                            "ratio": [0.45, 0.46],
                            "stats": {"current": 0.46, "percentile": 99.0},
                            "thresholds": {"low": 0.3, "high": 0.7}})
    if err3:
        check(False, "⑧ 缺失统计 harness 执行失败", err3)
        return
    check(out3["range"] == "--" and out3["median"] == "--"
          and out3["noteDisplay"] == "none",
          "⑧ 统计缺字段 → 区间/中位显示 --、口径注隐藏", str(out3))

    # 占比在、但缺首次触及日（旧响应 / 脏数据）：口径注只保留占比句，不留悬挂冒号
    out4, err4 = _run_node(RENDER_HARNESS,
                           ("fmtGvRatio", "fmtGvThreshold", "fmtGvAxisDate",
                            "updateGrowthValueSub",
                            "renderGrowthValueChart"),
                           {"dates": ["2020/01/02", "2020/01/03"],
                            "ratio": [0.45, 0.46],
                            "stats": {"current": 0.46, "percentile": 99.0,
                                      "below_low_pct": 0.0,
                                      "above_high_pct": 0.0},
                            "thresholds": {"low": 0.3, "high": 0.7}})
    if err4:
        check(False, "⑧ 缺首次触及日 harness 执行失败", err4)
        return
    check(out4["note"] == "历史口径：0.3 以下占 0.0%、0.7 以上占 0.0%；"
          "两条线只作极端强弱参考，不是机械买卖信号。"
          and out4["noteDisplay"] == "block",
          "⑧ 缺 low_first_date/high_first_date → 口径注退化无悬挂冒号",
          out4["note"])


TOGGLE_HARNESS = r"""
var window = globalThis;
var calls = [];
function mkClassList(owner){
  return {
    contains: function(c){ return owner.show; },
    add: function(){ owner.show = true; },
    remove: function(){ owner.show = false; }
  };
}
var panel = {show: false, contains: function(){ return false; }};
panel.classList = mkClassList(panel);
var navEl = {innerHTML: "", addEventListener: function(){}};
var subEl = {textContent: ""};
var els = {
  "btn-growth-value": {disabled: false, style: {}},
  "growth-value-panel": panel,
  "growth-value-indices": navEl,
  "growth-value-sub": subEl
};
var document = {
  getElementById: function(id){ return els[id] || null; },
  addEventListener: function(){}
};
var _gvReqSeq = 0;
var _store = {};
var localStorage = {
  getItem: function(k){ return Object.prototype.hasOwnProperty.call(_store, k) ? _store[k] : null; },
  setItem: function(k, v){ _store[k] = String(v); }
};
var GV_TARGETS = [
  { key: "cyb", label: "创业板指", title: "t" },
  { key: "kc50", label: "科创50", title: "t" }
];
var _gvTarget = "cyb";
var _gvNavBound = false;
var GV_STORE_TARGET = "growth_value_target";
function closeAmoPanel(){ calls.push("amo"); }
function closeMarginPanel(){ calls.push("margin"); }
function closePepbPanel(){ calls.push("pepb"); }
function closeEtfSharePanel(){ calls.push("etf"); }
function loadGrowthValueData(){ calls.push("load"); }
%FUNCS%
var out = {};
els["btn-growth-value"].disabled = true;
window.toggleGrowthValuePanel();
out.disabledBlock = {show: panel.show, calls: calls.slice()};

els["btn-growth-value"].disabled = false;
calls = []; panel.show = false;
window.toggleGrowthValuePanel();
out.opened = {show: panel.show, calls: calls.slice(), target: _gvTarget,
              html: navEl.innerHTML, sub: subEl.textContent};

calls = [];
switchGrowthValueTarget("kc50");
out.switched = {target: _gvTarget, calls: calls.slice(),
                store: _store[GV_STORE_TARGET], html: navEl.innerHTML};
switchGrowthValueTarget("bogus");
out.bogus = {target: _gvTarget, store: _store[GV_STORE_TARGET]};

calls = [];
window.toggleGrowthValuePanel();
out.toggledOff = {show: panel.show, calls: calls.slice()};

_gvTarget = "cyb";
_store = {growth_value_target: "kc50"};
calls = [];
window.toggleGrowthValuePanel();
out.restored = {show: panel.show, target: _gvTarget, calls: calls.slice(),
                html: navEl.innerHTML, sub: subEl.textContent};
updateGrowthValueSub("2020-07");
out.subUpdated = subEl.textContent;

panel.show = true;
var seqBefore = _gvReqSeq;
window.closeGrowthValuePanel();
out.closed = {show: panel.show, seqBefore: seqBefore, seq: _gvReqSeq};
console.log(JSON.stringify(out));
"""


def test_toggle_behavior():
    node = shutil.which("node")
    if not node:
        check(False, "⑨ node 不在位")
        return
    src = read(APP_JS)
    bodies = []
    for name in ("gvTargetByKey", "saveGrowthValueTarget", "restoreGrowthValueTarget",
                 "bindGrowthValueNav", "renderGrowthValueNav", "updateGrowthValueSub",
                 "switchGrowthValueTarget"):
        body = _extract_fn(src, name)
        if body is None:
            check(False, f"⑨ 抽不到真函数 {name}")
            return
        bodies.append(body)
    for name in ("toggleGrowthValuePanel", "closeGrowthValuePanel"):
        body = _extract_win_fn(src, name)
        if body is None:
            check(False, f"⑨ 抽不到 window.{name}")
            return
        bodies.append(body)
    code = TOGGLE_HARNESS.replace("%FUNCS%", "\n".join(bodies))
    tmpdir = tempfile.mkdtemp(prefix="growth_value_toggle_")
    jf = os.path.join(tmpdir, "toggle.js")
    try:
        with open(jf, "w", encoding="utf-8") as f:
            f.write(code)
        proc = subprocess.run([node, jf], capture_output=True, text=True,
                              timeout=60)
        if proc.returncode != 0:
            check(False, "⑨ node 开关 harness 执行失败",
                  (proc.stderr or proc.stdout)[:400])
            return
        out = json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    check(out["disabledBlock"]["show"] is False
          and out["disabledBlock"]["calls"] == [],
          "⑨ 按钮灰化时点击不打开、不取数、不抢闭别的面板",
          str(out["disabledBlock"]))
    check(out["opened"]["show"] is True
          and out["opened"]["calls"] == ["amo", "margin", "pepb", "etf", "load"],
          "⑨ 打开：先关掉其余四块浮层再显示并取数", str(out["opened"]))
    check(out["opened"]["target"] == "cyb"
          and 'name="growth-value-target" value="cyb" checked' in out["opened"]["html"]
          and 'name="growth-value-target" value="kc50"' in out["opened"]["html"]
          and "创业板指" in out["opened"]["html"]
          and "科创50" in out["opened"]["html"],
          "⑨ 打开：默认渲染创业板指 / 科创50 单选且默认选中 cyb",
          out["opened"]["html"][:200])
    check(out["switched"]["target"] == "kc50"
          and out["switched"]["calls"] == ["load"]
          and out["switched"]["store"] == "kc50"
          and 'value="kc50" checked' in out["switched"]["html"]
          and 'value="cyb" checked' not in out["switched"]["html"],
          "⑨ 切到 kc50：重渲染单选 + 写 localStorage + 面板开着重取数",
          str({k: out["switched"][k] for k in ("target", "calls", "store")}))
    check(out["bogus"]["target"] == "kc50" and out["bogus"]["store"] == "kc50",
          "⑨ 非法 target 忽略（不切换 / 不写脏值）", str(out["bogus"]))
    check(out["toggledOff"]["show"] is False
          and out["toggledOff"]["calls"] == [],
          "⑨ 再次点击：仅关闭面板、不重复取数", str(out["toggledOff"]))
    check(out["restored"]["show"] is True
          and out["restored"]["target"] == "kc50"
          and out["restored"]["calls"] == ["amo", "margin", "pepb", "etf", "load"]
          and 'value="kc50" checked' in out["restored"]["html"],
          "⑨ 重新打开：从 localStorage 恢复上次口径 kc50 并按其取数",
          str({k: out["restored"][k] for k in ("target", "calls")}))
    check(out["subUpdated"] == "÷ 中证红利（日收盘比值 · 2020-07 至今）",
          "⑨ updateGrowthValueSub：副标题按起点月份更新", out["subUpdated"])
    check(out["closed"]["show"] is False
          and out["closed"]["seq"] == out["closed"]["seqBefore"] + 1,
          "⑨ closeGrowthValuePanel：隐藏面板并递增请求序号作废在途响应",
          str(out["closed"]))


AVAIL_HARNESS = r"""
var SC = %SCENARIOS%;
function mkBtn(id){ return {id: id, disabled: false, title: "", style: {}}; }
var els = {
  "btn-scan": mkBtn("btn-scan"), "btn-amo": mkBtn("btn-amo"),
  "btn-margin": mkBtn("btn-margin"), "btn-growth-value": mkBtn("btn-growth-value"),
  "btn-etf-share": mkBtn("btn-etf-share"), "btn-pepb": mkBtn("btn-pepb")
};
var document = { getElementById: function(id){ return els[id] || null; } };
var chartData = null, currentFreq = null, _scanRunning = false;
var closedGrowth = 0, closedEtf = 0;
function closeAmoPanel(){}
function closeMarginPanel(){}
function closePepbPanel(){}
function closeEtfSharePanel(){ closedEtf++; }
function closeGrowthValuePanel(){ closedGrowth++; }
%FUNCS%
var out = [];
SC.forEach(function(s){
  chartData = s.chartData; currentFreq = s.freq; _scanRunning = false;
  els["btn-growth-value"].disabled = false;
  els["btn-growth-value"].title = "";
  els["btn-growth-value"].style.display = "";
  closedGrowth = 0; closedEtf = 0;
  syncDataBtnState(s.futures);
  out.push({tag: s.tag, disabled: els["btn-growth-value"].disabled,
            title: els["btn-growth-value"].title,
            display: els["btn-growth-value"].style.display,
            closedGrowth: closedGrowth, closedEtf: closedEtf});
});
console.log(JSON.stringify(out));
"""


def test_availability():
    node = shutil.which("node")
    if not node:
        check(False, "⑨ 可用性 node 不在位")
        return
    scenarios = [
        {"tag": "stock_d", "freq": "d", "futures": False,
         "chartData": {"meta": {"symbol": "sh600519"}}},
        {"tag": "etf_d", "freq": "d", "futures": False,
         "chartData": {"meta": {"symbol": "sh510300"}}},
        {"tag": "stock_30m", "freq": "30m", "futures": False,
         "chartData": {"meta": {"symbol": "sh600519"}}},
        {"tag": "fut_1m", "freq": "1m", "futures": True,
         "chartData": {"meta": {"symbol": "IF2312", "market": "futures"}}},
        {"tag": "no_chart", "freq": "d", "futures": False, "chartData": None},
    ]
    src = read(APP_JS)
    bodies = []
    for name in ("dataBtnAvailability", "syncDataBtnState"):
        body = _extract_fn(src, name)
        if body is None:
            check(False, f"⑨ 抽不到真函数 {name}")
            return
        bodies.append(body)
    code = (AVAIL_HARNESS.replace("%FUNCS%", "\n".join(bodies))
            .replace("%SCENARIOS%", json.dumps(scenarios, ensure_ascii=False)))
    tmpdir = tempfile.mkdtemp(prefix="growth_value_avail_")
    jf = os.path.join(tmpdir, "avail.js")
    try:
        with open(jf, "w", encoding="utf-8") as f:
            f.write(code)
        proc = subprocess.run([node, jf], capture_output=True, text=True,
                              timeout=60)
        if proc.returncode != 0:
            check(False, "⑨ node 可用性 harness 执行失败",
                  (proc.stderr or proc.stdout)[:400])
            return
        rows = {r["tag"]: r for r in json.loads(
            proc.stdout.strip().splitlines()[-1])}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    for tag in ("stock_d", "etf_d"):
        r = rows[tag]
        check(r["disabled"] is False
              and r["title"] == "成长/价值（创业板指/科创50 ÷ 中证红利 比值）"
              and r["display"] == "" and r["closedGrowth"] == 0,
              f"⑨ {tag}：股票日K 可用（个股 / ETF 一视同仁）、title 写口径",
              str(r))
    for tag in ("stock_30m", "fut_1m", "no_chart"):
        r = rows[tag]
        want_disp = "none" if tag == "fut_1m" else ""
        check(r["disabled"] is True
              and r["title"] == "成长/价值（仅股票日K可用）"
              and r["closedGrowth"] == 1
              and r["display"] == want_disp,
              f"⑨ {tag}：灰化 + title 写原因 + 已开面板被关闭；"
              f"仅期货页隐藏（display={want_disp!r}）", str(r))


def main():
    print("===== 成长/价值 比值面板 / 后端契约护栏 =====")
    test_static()
    test_backend_sources()
    test_backend_ratio_stats()
    test_backend_kc50_stats()
    test_real_render()
    test_toggle_behavior()
    test_availability()
    print(f"===== 合计 {len(_FAILURES)} 项失败 =====")
    if _FAILURES:
        for f in _FAILURES:
            print("  - " + f)
        sys.exit(1)
    print("===== 全部通过 =====")
    sys.exit(0)


if __name__ == "__main__":
    main()
