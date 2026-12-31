# -*- coding: utf-8 -*-
"""
「股债收益差」按钮 / 面板 / 后端（AppEquityBond）契约护栏
=====================================================================
需求原文：在股票页面的 ETF份额 按钮前，增加「股债收益差」按钮；点击后显示
股债收益差曲线，计算公式 = 沪深300指数 PE(TTM) 倒数 − 中国 10 年期国债收益率；
计算周期 = 沪深300 上市以来（2005-04 起）；取数周期定案 = 月频（月末最后交易日，
依据见 AppEquityBond 模块 docstring：中证官网日频 PE 2011-06 才开始、覆盖不到
上市以来；乐咕乐股月度 PE-TTM 2005-04 起 261 个月 + 月频分位更稳健）。

分层护栏（全部零网络）：
  静态层：
    ① 按钮位置（成长/价值 → 股债收益差 → ETF份额 → PE/PB BAND）/ 文案 /
       内联事件 / 面板骨架 / 标题（上市以来月频）/ CSS
    ② 前端组件区块 + 取数接口 + 关闭守卫 + 与其余五块浮层互斥 +
       点击面板外关闭 + syncDataBtnState 唯一写入点
    ③ 后端：乐咕乐股月度 PE-TTM（akshare stock_index_pe_lg）+ 东方财富
       10 年期国债收益率 / 路由 / Orch re-export / 上市起点常量 / 月频口径
    ④ phase6 window API 内联桥登记 + phase3 路由基线快照 + run_all 注册
  后端真行为（mock 数据源，零网络）：
    ⑤ 数据源解析：乐咕月度表列 / 日期归一 / PE<=0 与非法行跳过 / 空表 /
       缺列 / 截断 / 异常 → DataFetchError；东财分页（ps=500、SOLAR_DATE
       倒序、翻到起点即停）/ 字段 EMM00166466 / 空值与非法行跳过 / 异常信封
    ⑥ 收益差与统计：月末日期为主表对齐（同日取收益率；缺值回溯 <=7 天；
       超窗剔除）、100/PE − 收益率、current/percentile/median/p5/p20/p80/p95/
       min/max 及日期、below_low_pct/above_high_pct、thresholds、两个构成项
       current_pe/current_yield/current_earnings_yield、window{monthly}、symbols
    ⑦ 无共同有效日期 → DataFetchError；上市起点常量；TTL 缓存
  前端真渲染（node 抽真函数 + canvas/DOM 桩）：
    ⑧ 统计栏 / 两条分位参考线 / 图例 / 日期轴 / 含负值的纵轴 / 当前点标注 /
       口径注（月频文案）/ 脏字段不上屏 / 空态 / 缺字段降级
    ⑨ 按钮灰化与开关行为（灰化守卫、互斥关闭其余五块、打开取数、再次点击关闭、
       关闭作废在途响应、可用性判据）

运行：python Test/test_equity_bond_panel.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
from datetime import date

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
    core = read(os.path.join(REPO_ROOT, "App", "AppEquityBond.py"))
    guards = read(os.path.join(TEST_DIR, "test_phase6_guards.py"))
    snap = read(os.path.join(TEST_DIR, "snapshots", "phase3_routes.json"))
    run_all = read(os.path.join(TEST_DIR, "run_all.py"))

    i_margin = html.find('id="btn-margin"')
    i_gv = html.find('id="btn-growth-value"')
    i_eb = html.find('id="btn-equity-bond"')
    i_etf = html.find('id="btn-etf-share"')
    i_pepb = html.find('id="btn-pepb"')
    check(i_margin >= 0 and i_gv > i_margin and i_eb > i_gv and i_eb < i_etf < i_pepb,
          "① 股债收益差按钮紧邻 ETF份额之前（成长/价值→股债收益差→ETF份额→PE/PB BAND）",
          f"margin={i_margin} gv={i_gv} eb={i_eb} etf={i_etf} pepb={i_pepb}")
    check('onclick="toggleEquityBondPanel()"' in html
          and ">股债收益差</button>" in html,
          "① 按钮文案与内联事件", html[i_eb:i_eb + 200] if i_eb >= 0 else "")
    need_ids = ("equity-bond-panel", "equity-bond-chart", "equity-bond-sub",
                "equity-bond-note", "equity-bond-empty", "equity-bond-stats",
                "equity-bond-current", "equity-bond-percentile",
                "equity-bond-pe", "equity-bond-yield")
    check(all(f'id="{k}"' in html for k in need_ids),
          "① 面板骨架：canvas + 四格统计 + 口径注 + 空态 + 副标题齐全",
          str([k for k in need_ids if f'id="{k}"' not in html]))
    check('onclick="closeEquityBondPanel()"' in html,
          "① 面板关闭键绑定 closeEquityBondPanel()")
    check('id="equity-bond-sub"' in html
          and "沪深300 PE(TTM)倒数 − 10年国债 · 上市以来月频" in html,
          "① 标题栏副标题（沪深300 PE(TTM)倒数 − 10年国债 · 上市以来月频）")
    check("#equity-bond-chart" in css and ".eb-sub" in css
          and ".eb-panel" in css,
          "① CSS：画布 300px + 副标题 / 面板容器样式")

    check("[COMPONENT] EquityBondPanel" in js, "② 组件区块 EquityBondPanel 在位")
    for fn in ("fmtEbPct", "fmtEbNum", "fmtEbThreshold", "fmtEbAxisDate",
               "updateEquityBondSub", "loadEquityBondData",
               "renderEquityBondChart"):
        check(f"function {fn}(" in js, f"② 函数 {fn} 在位")
    check('fetch("/api/equity-bond/read")' in js,
          "② 取数走 /api/equity-bond/read")
    toggle = _extract_win_fn(js, "toggleEquityBondPanel") or ""
    check("btn.disabled" in toggle
          and all(w in toggle for w in ("closeAmoPanel()", "closeMarginPanel()",
                                        "closePepbPanel()", "closeEtfSharePanel()",
                                        "closeGrowthValuePanel()",
                                        "updateEquityBondSub(\"\")",
                                        "loadEquityBondData()")),
          "② toggleEquityBondPanel：灰化守卫 + 打开时关掉其余五块浮层 + 取数")
    close_fn = _extract_win_fn(js, "closeEquityBondPanel") or ""
    check("classList.remove" in close_fn and "_ebReqSeq" in close_fn,
          "② closeEquityBondPanel：隐藏面板 + 在途响应作废")
    for win, name in (("toggleAmoPanel", "Amo"), ("toggleMarginPanel", "Margin"),
                      ("togglePepbPanel", "Pepb"), ("toggleEtfSharePanel", "EtfShare"),
                      ("toggleGrowthValuePanel", "GrowthValue")):
        body = _extract_win_fn(js, win) or ""
        check("closeEquityBondPanel" in body,
              f"② 打开 {name} 面板时同时关闭股债收益差（互斥）")
    sync_fn = _extract_fn(js, "syncDataBtnState") or ""
    check(sync_fn.count('"btn-equity-bond"') == 1
          and "closeEquityBondPanel" in sync_fn,
          "② syncDataBtnState 是 btn-equity-bond 的唯一写入点且灰化即关面板")
    check('addEventListener("mousedown"' in js
          and '"equity-bond-panel"' in js
          and '"btn-equity-bond"' in js,
          "② 点击面板外 / 按钮外区域自动关闭")
    render_fn = _extract_fn(js, "renderEquityBondChart") or ""
    check(all(f in render_fn for f in ("stats.median", "stats.min_date",
                                       "stats.max_date", "stats.current_pe",
                                       "stats.current_yield")),
          "② 口径注 / 统计栏取响应数据（median / min_date / max_date / 两构成项）")
    check("2016-12" not in render_fn and "2007-10-31" not in render_fn
          and "2014-05-30" not in render_fn,
          "② 渲染不含写死的历史日期 / 数值")

    check('@router.get("/api/equity-bond/read")' in api
          and "orch.call_equity_bond" in api
          and "async def api_equity_bond_read" in api
          and "run_in_threadpool(orch.call_equity_bond)" in api,
          "③ REST 路由 /api/equity-bond/read → orch.call_equity_bond")
    check("from App.AppEquityBond import call_equity_bond" in orch
          and '"call_equity_bond"' in orch,
          "③ AppOrch re-export call_equity_bond")
    check("stock_index_pe_lg" in core and '"沪深300"' in core
          and '"滚动市盈率"' in core
          and '_LISTING_DATE = "2005-04-08"' in core
          and "datacenter.eastmoney.com/api/data/get" in core
          and "RPTA_WEB_TREASURYYIELD" in core
          and "EMM00166466" in core
          and '"frequency": "monthly"' in core,
          "③ 数据源与口径：乐咕乐股月度 PE-TTM（2005-04 上市以来）+ 东财 10Y 国债"
          "（EMM00166466）+ 月频")
    check("近10年" not in core and "近10年" not in js,
          "③ 口径已切为「上市以来月频」，不再残留「近10年」文案")
    check("腿" not in core and "腿" not in render_fn,
          "③ 不含已废弃中文术语「腿」（p26 术语护栏）")
    check("BadRequestError" not in core and "DataFetchError" in core,
          "③ 异常走 DataFetchError（无参数可非法，不需要 BadRequestError）")
    check('"toggleEquityBondPanel"' in guards
          and '"closeEquityBondPanel"' in guards,
          "④ phase6 window API 内联桥已登记两个函数")
    check("/api/equity-bond/read" in snap,
          "④ 路由基线快照（phase3_routes.json）已登记新路由")
    check("equity_bond_panel_guard" in run_all
          and "test_equity_bond_panel.py" in run_all,
          "④ run_all.py 已注册 equity_bond_panel_guard 组件")


# ── 后端真行为（mock 数据源，零网络）──────────────────────────────────

def _fake_resp(payload, status=200):
    def raise_for_status():
        if status >= 400:
            raise RuntimeError(f"HTTP {status}")
    return types.SimpleNamespace(status_code=status, raise_for_status=raise_for_status,
                                 json=lambda: payload)


def _fake_requests(get_fn):
    return types.SimpleNamespace(get=get_fn)


class _FakeDF:
    """最小 DataFrame 替身：只需 len / columns / to_dict('records')。"""

    def __init__(self, records):
        self._records = records
        self.columns = list(records[0].keys()) if records else []

    def __len__(self):
        return len(self._records)

    def to_dict(self, orient="records"):
        return [dict(r) for r in self._records]


def _fake_ak(records=None, df=None, raises=None, calls=None):
    def stock_index_pe_lg(symbol=None):
        if calls is not None:
            calls.append(symbol)
        if raises is not None:
            raise raises
        return df if df is not None else _FakeDF(records or [])
    return types.SimpleNamespace(stock_index_pe_lg=stock_index_pe_lg)


def test_backend_sources():
    import App.AppEquityBond as E
    from App.AppErrors import DataFetchError

    orig_req, orig_ak = E._requests_mod, E._akshare_mod
    try:
        # 乐咕乐股月度表：滚动市盈率列（TTM）+ 日期归一 + 非法行跳过
        calls = []
        recs = [
            {"日期": "2005-04-29", "指数": 932.4, "静态市盈率": 14.48,
             "等权滚动市盈率": 31.53, "滚动市盈率": 13.99},
            {"日期": "2005-05-31", "滚动市盈率": 12.58},
            {"日期": "bad", "滚动市盈率": 10.0},          # 非法日期
            {"日期": "2005-06-30", "滚动市盈率": None},   # 缺 PE
            {"日期": "2005-07-29", "滚动市盈率": -3.0},   # 负 PE 跳过
            {"日期": "2005-08-31", "滚动市盈率": 0},      # 0 PE 跳过
            {"日期": "2005-09-30", "滚动市盈率": 15.2},
            {"日期": date(2005, 10, 31), "滚动市盈率": 14.0},  # date 对象
        ]
        E._akshare_mod = lambda: _fake_ak(records=recs, calls=calls)
        pe = E._fetch_index_pe_monthly()
        check(pe == {"2005-04-29": 13.99, "2005-05-31": 12.58,
                     "2005-09-30": 15.2, "2005-10-31": 14.0},
              "⑤ 乐咕月度表：取「滚动市盈率」列、日期归一、非法 / PE<=0 跳过", str(pe))
        check(calls == ["沪深300"], "⑤ 乐咕请求参数 symbol=沪深300", str(calls))

        # 错误路径：空表 / None / 缺列 / 全非法 / 截断 / 异常
        bad_ak = [
            ("空表", _fake_ak(records=[])),
            ("None 表", _fake_ak(df=None)),
            ("缺列", _fake_ak(records=[{"日期": "2005-04-29"}])),
            ("全非法/PE<=0", _fake_ak(records=[
                {"日期": "bad", "滚动市盈率": 10.0},
                {"日期": "2005-04-29", "滚动市盈率": 0},
                {"日期": "2005-05-31", "滚动市盈率": -1.0}])),
            ("截断覆盖", _fake_ak(records=[
                {"日期": "2006-01-31", "滚动市盈率": 15.0}])),
            ("接口异常", _fake_ak(raises=RuntimeError("legu down"))),
        ]
        for tag, ak_obj in bad_ak:
            E._akshare_mod = lambda _a=ak_obj: _a
            raised = None
            try:
                E._fetch_index_pe_monthly()
            except DataFetchError as exc:
                raised = exc
            check(raised is not None, f"⑤ 乐咕异常路径（{tag}）→ DataFetchError")

        # 东财：多页倒序，翻到跨过起点即停（第 1 页满 500 条才继续翻）
        page_calls = []
        full_page = ([{"SOLAR_DATE": "2026-12-30 00:00:00", "EMM00166466": 1.5589},
                      {"SOLAR_DATE": "2026-12-29 00:00:00", "EMM00166466": None},
                      {"SOLAR_DATE": "bad", "EMM00166466": 1.5}]
                     + [{"SOLAR_DATE": "2026-12-30 00:00:00",
                         "EMM00166466": 1.5589}] * 497)

        def get_pages(url, params=None, headers=None, timeout=None):
            page_calls.append(dict(params))
            if params.get("p") == "1":
                return _fake_resp({"result": {"pages": 3, "data": full_page}})
            if params.get("p") == "2":
                return _fake_resp({"result": {"pages": 3, "data": [
                    {"SOLAR_DATE": "2026-12-28 00:00:00", "EMM00166466": 1.5456},
                    {"SOLAR_DATE": "2016-12-30 00:00:00", "EMM00166466": 3.0},
                    {"SOLAR_DATE": "2016-12-29 00:00:00", "EMM00166466": 3.1}]}})
            raise AssertionError("跨过起点后仍继续翻页")

        E._requests_mod = lambda: _fake_requests(get_pages)
        yld = E._fetch_bond_yield_10y("2016-12-15", "2026-12-31")
        check(yld == {"2026-12-30": 1.5589, "2026-12-28": 1.5456,
                      "2016-12-30": 3.0, "2016-12-29": 3.1},
              "⑤ 东财：10Y 列解析、空值 / 非法日期跳过、窗口外剔除", str(yld))
        check(len(page_calls) == 2
              and all(c.get("token") == "894050c76af8597a853f5b408b759f5d"
                      and c.get("ps") == "500" and c.get("sr") == "-1"
                      and c.get("st") == "SOLAR_DATE"
                      and c.get("type") == "RPTA_WEB_TREASURYYIELD"
                      for c in page_calls)
              and [c.get("p") for c in page_calls] == ["1", "2"],
              "⑤ 东财请求参数：ps=500 / 倒序 / 翻到跨过起点即停（不拉第 3 页）",
              str(page_calls))

        # 东财错误路径
        bad_yld = [
            ("非 dict", lambda p: _fake_resp(["x"])),
            ("缺 result", lambda p: _fake_resp({"success": False, "message": "err"})),
            ("缺 data", lambda p: _fake_resp({"result": {"pages": 1}})),
            ("空页", lambda p: _fake_resp({"result": {"pages": 0, "data": []}})),
            ("无有效值", lambda p: _fake_resp({"result": {"pages": 1, "data": [
                {"SOLAR_DATE": "2026-12-30", "EMM00166466": None}]}})),
            ("无有效日期", lambda p: _fake_resp({"result": {"pages": 1, "data": [
                {"SOLAR_DATE": "bad", "EMM00166466": 1.5}]}})),
            ("截断覆盖", lambda p: _fake_resp({"result": {"pages": 1, "data": [
                {"SOLAR_DATE": "2026-12-30", "EMM00166466": 1.5}]}})),
        ]
        for tag, maker in bad_yld:
            def get_bad(url, params=None, headers=None, timeout=None, _m=maker):
                return _fake_resp(_m(params))
            E._requests_mod = lambda: _fake_requests(get_bad)
            raised = None
            try:
                E._fetch_bond_yield_10y("2016-12-15", "2026-12-31")
            except DataFetchError as exc:
                raised = exc
            check(raised is not None, f"⑤ 东财异常路径（{tag}）→ DataFetchError")

        def get_boom(*a, **k):
            raise ConnectionError("net down")
        E._requests_mod = lambda: _fake_requests(get_boom)
        raised = None
        try:
            E._fetch_bond_yield_10y("2016-12-15", "2026-12-31")
        except DataFetchError as exc:
            raised = exc
        check(raised is not None and "net down" in str(raised),
              "⑤ 东财网络异常 → DataFetchError（带原因）")
    finally:
        E._requests_mod, E._akshare_mod = orig_req, orig_ak


def test_backend_stats():
    import App.AppEquityBond as E
    from App.AppErrors import DataFetchError

    orig_pe, orig_yld = E._fetch_index_pe_monthly, E._fetch_bond_yield_10y
    orig_req, orig_ak = E._requests_mod, E._akshare_mod
    try:
        E.clear_cache()
        # 月末 PE(TTM) 主表（2006-02-28 的国债缺值且回溯 >7 天 → 应被剔除）
        pe = {
            "2005-04-29": 10.0,
            "2005-05-31": 20.0,
            "2005-06-30": 10.0,
            "2005-07-29": 12.5,
            "2005-08-31": 25.0,
            "2005-09-30": 8.0,
            "2005-10-31": 10.0,
            "2005-11-30": 16.0,
            "2005-12-30": 20.0,
            "2006-01-31": 12.0,
            "2006-02-28": 99.0,
        }
        yld = {
            "2005-04-29": 3.0,      # 100/10 - 3.0 = 7.0
            "2005-05-31": 2.0,      # 100/20 - 2.0 = 3.0
            "2005-06-30": 4.0,      # 6.0
            "2005-07-28": 2.5,      # 07-29 缺 → 回溯 1 天 → 100/12.5 - 2.5 = 5.5
            "2005-08-31": 1.5,      # 2.5
            "2005-09-30": 1.0,      # 11.5
            "2005-10-31": 1.5,      # 8.5
            "2005-11-30": 1.0,      # 5.25
            "2005-12-30": 0.5,      # 4.5
            "2006-01-31": 1.0,      # 7.33
            "2006-01-20": 1.0,      # 距 2006-02-28 39 天 > 7 → 该月剔除
        }
        seen = []
        E._fetch_index_pe_monthly = lambda: (seen.append(("pe",)) or dict(pe))
        E._fetch_bond_yield_10y = lambda s, e: (
            seen.append(("yld", s, e)) or dict(yld))
        r = E.call_equity_bond()
        check(len(seen) == 2 and seen[0] == ("pe",)
              and seen[1][0] == "yld" and seen[1][1] == "2005-04-08"
              and seen[1][2] == date.today().isoformat(),
              "⑥ 取数：PE 月表一次 + 国债收益率从上市日起一次", str(seen))
        want_dates = ["2005/04/29", "2005/05/31", "2005/06/30", "2005/07/29",
                      "2005/08/31", "2005/09/30", "2005/10/31", "2005/11/30",
                      "2005/12/30", "2006/01/31"]
        check(r["dates"] == want_dates,
              "⑥ 以月末 PE 为主表对齐：缺值回溯 1 天生效、超 7 天剔除该月、输出斜杠日期",
              str(r["dates"]))
        check(r["erp"] == [7.0, 3.0, 6.0, 5.5, 2.5, 11.5, 8.5, 5.25, 4.5, 7.33],
              "⑥ 收益差 = 100/PE(TTM) − 收益率（%，2 位小数）", str(r["erp"]))
        s = r["stats"]
        check(s["n"] == 10 and s["current"] == 7.33
              and s["current_date"] == "2006/01/31",
              "⑥ 统计：样本数 / 当前收益差与日期", str(s))
        check(s["min"] == 2.5 and s["min_date"] == "2005/08/31"
              and s["max"] == 11.5 and s["max_date"] == "2005/09/30",
              "⑥ 统计：最低 / 最高收益差及日期", str(s))
        check(s["percentile"] == 80.0 and s["median"] == 5.75
              and s["p5"] == 2.5 and s["p20"] == 4.5
              and s["p80"] == 8.5 and s["p95"] == 11.5,
              "⑥ 统计：当前分位 / 中位 / p5·p20·p80·p95", str(s))
        check(r["thresholds"] == {"low": 4.5, "high": 8.5}
              and s["below_low_pct"] == 30.0 and s["above_high_pct"] == 20.0,
              "⑥ 参考线 = 样本 p20 / p80，两侧占比按回传阈值统计",
              f"{r['thresholds']} {s['below_low_pct']} {s['above_high_pct']}")
        check(s["current_pe"] == 12.0 and s["current_yield"] == 1.0
              and s["current_earnings_yield"] == 8.33,
              "⑥ 两端构成回传：current_pe / current_yield / current_earnings_yield",
              str({k: s[k] for k in ("current_pe", "current_yield",
                                     "current_earnings_yield")}))
        check(r["window"] == {"frequency": "monthly", "start": "2005/04/29",
                              "end": "2006/01/31"}
              and r["symbols"]["index"] == {"code": "000300", "name": "沪深300"}
              and r["symbols"]["bond"]["code"] == "CGB10Y",
              "⑥ window（月频）/ symbols 标的口径回传",
              f"{r['window']} {r['symbols']}")

        # 缓存：同一窗口第二次调用不再取数
        r2 = E.call_equity_bond()
        check(r2 is r and len(seen) == 2,
              "⑦ 同窗口 TTL 缓存命中（第二次调用不再取数）", str(len(seen)))
        E.clear_cache()
        E.call_equity_bond()
        check(len(seen) == 4, "⑦ clear_cache 后重新取数", str(len(seen)))

        # 无共同有效日期 → DataFetchError（先清缓存，避免命中上一条同窗口结果）
        E.clear_cache()
        E._fetch_index_pe_monthly = lambda: {"2005-04-29": 10.0}
        E._fetch_bond_yield_10y = lambda s, e: {"2005-05-31": 3.0}
        raised = None
        try:
            E.call_equity_bond()
        except DataFetchError as exc:
            raised = exc
        check(raised is not None and "无共同有效日期" in str(raised),
              "⑦ 无共同有效日期 → DataFetchError")

        # 上市起点常量 / 日期工具
        check(E._LISTING_DATE == "2005-04-08"
              and E._days_between("2005-07-28", "2005-07-29") == 1
              and E._add_days("2005-04-08", 60) == "2005-06-07",
              "⑦ 上市起点 2005-04-08 / 回溯天数与覆盖缓冲换算")
    finally:
        E._requests_mod, E._akshare_mod = orig_req, orig_ak
        E._fetch_index_pe_monthly, E._fetch_bond_yield_10y = orig_pe, orig_yld
        E.clear_cache()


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
  if (id === "equity-bond-chart") {
    return {id: id, width: 660, height: 300,
            getContext: function(){ return REC.ctx; }};
  }
  return {id: id, textContent: "", style: {display: ""}, title: ""};
}
var els = {};
["equity-bond-chart", "equity-bond-empty", "equity-bond-note",
 "equity-bond-current", "equity-bond-percentile", "equity-bond-pe",
 "equity-bond-yield", "equity-bond-sub", "equity-bond-percentile-label",
 "equity-bond-current-label"].forEach(function(id){ els[id] = mkEl(id); });
var document = { getElementById: function(id){ return els[id] || null; } };
%FUNCS%
renderEquityBondChart(%DATA%);
console.log(JSON.stringify({
  current: els["equity-bond-current"].textContent,
  percentile: els["equity-bond-percentile"].textContent,
  pe: els["equity-bond-pe"].textContent,
  yld: els["equity-bond-yield"].textContent,
  note: els["equity-bond-note"].textContent,
  noteDisplay: els["equity-bond-note"].style.display,
  empty: els["equity-bond-empty"].textContent,
  emptyDisplay: els["equity-bond-empty"].style.display,
  sub: els["equity-bond-sub"].textContent,
  pctTitle: els["equity-bond-percentile-label"].title,
  curTitle: els["equity-bond-current-label"].title,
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
    tmpdir = tempfile.mkdtemp(prefix="equity_bond_panel_")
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


RENDER_FUNCS = ("fmtEbPct", "fmtEbNum", "fmtEbThreshold", "fmtEbAxisDate",
                "updateEquityBondSub", "renderEquityBondChart")


def test_real_render():
    data = {
        "dates": ["2005/04/29", "2007/10/31", "2014/05/30",
                  "2018/12/28", "2026/12/30"],
        "erp": [3.08, -2.4, 8.4, 6.68, 6.23],
        "stats": {"current": 6.23, "current_date": "2026/12/30",
                  "percentile": 75.5, "median": 5.15,
                  "p5": -0.33, "p20": 2.79, "p80": 6.48, "p95": 7.39,
                  "min": -2.4, "min_date": "2007/10/31",
                  "max": 8.4, "max_date": "2014/05/30",
                  "below_low_pct": 20.3, "above_high_pct": 20.7,
                  "current_pe": 12.84, "current_yield": 1.56,
                  "current_earnings_yield": 7.79, "n": 261},
        "thresholds": {"low": 2.79, "high": 6.48},
        "symbols": {"index": {"code": "000300", "name": "沪深300"},
                    "bond": {"code": "CGB10Y", "name": "中国10年期国债收益率"}},
        "window": {"frequency": "monthly", "start": "2005/04/29",
                   "end": "2026/12/30"},
        # 其它模块 / 旧口径脏字段：一个都不许上屏
        "balances": [999999], "RZYE": 777777, "pe_ratio": 888888,
        "legacy_threshold": 0.1234,
    }
    out, err = _run_node(RENDER_HARNESS, RENDER_FUNCS, data)
    if err:
        check(False, "⑧ node 真渲染 harness 执行失败", err)
        return
    check(out["current"] == "6.23%" and out["percentile"] == "75.5%"
          and out["pe"] == "12.84" and out["yld"] == "1.56%",
          "⑧ 统计栏：当前收益差 / 历史分位 / 沪深300 PE(TTM) / 10年国债",
          f"{out['current']} {out['percentile']} {out['pe']} {out['yld']}")
    check(out["sub"] == "沪深300 PE(TTM)倒数 − 10年国债 · 上市以来月频（2005-04 至今）"
          and out["pctTitle"] == "当前收益差在 2005-04 至今上市以来月度样本中的分位"
          and out["curTitle"] == "当前收益差（2026-12-30 收盘口径）",
          "⑧ 副标题 / 悬停按响应日期起点与当前日期更新",
          f"{out['sub']} | {out['pctTitle']} | {out['curTitle']}")
    texts = out["texts"]
    joined = " ".join(texts)
    check("2.79% p20 低位线（股相对债贵）" in texts
          and "6.48% p80 高位线（股相对债便宜）" in texts
          and out["dashes"] >= 4,
          "⑧ 两条历史分位参考线（p20 低位 / p80 高位，虚线）带文字标注",
          str([t for t in texts if "线" in t]))
    check("股债收益差（沪深300 PE(TTM)倒数 − 10年国债）" in texts
          and "2.79 / 6.48 分位参考线（p20 / p80）" in texts,
          "⑧ 图例：收益差曲线 + 分位参考线")
    date_labels = [t for t in texts if re.match(r"^\d{2}-\d{2}-\d{2}$", t)]
    check(date_labels == ["05-04-29", "07-10-31", "14-05-30",
                          "18-12-28", "26-12-30"],
          "⑧ 日期轴按 %Y/%m/%d → YY-MM-DD 上屏", str(date_labels))
    check("-4%" in texts and "10%" in texts and "收益差 %" in texts
          and "-2%" in texts,
          "⑧ 纵轴覆盖 -4%~10%（含负收益差与两条参考线）并标注「收益差 %」",
          str([t for t in texts if t.endswith("%")]))
    cur_label = "当前 6.23%（75.5% 分位）"
    placed_cur = [r for r in out["placed"] if r[0] == cur_label]
    check(cur_label in texts and len(placed_cur) == 1
          and placed_cur[0][3] == "right",
          "⑧ 当前点标注在最右端左侧（右对齐，不被画布裁掉）",
          str(placed_cur))
    check("历史口径（2005-04 至今，月频）：中位 5.15%，区间 -2.40%（2007-10-31）"
          " ~ 8.40%（2014-05-30）" in out["note"]
          and "2.79% 以下占 20.3%、6.48% 以上占 20.7%" in out["note"]
          and "不是机械买卖信号" in out["note"]
          and "盈利下修时仍可继续走高" in out["note"]
          and out["noteDisplay"] == "block",
          "⑧ 口径注：月频文案 + 中位 / 极值区间 / 两侧占比 / 非机械信号提示",
          out["note"])
    check(out["strokes"] >= 10 and out["fills"] >= 5
          and out["arcs"] == 4 and out["cleared"],
          "⑧ 画布画出网格 / 曲线面积 / 参考线 / 极值点 / 当前点 / 图例",
          f"strokes={out['strokes']} fills={out['fills']} arcs={out['arcs']}")
    check(all(w not in joined and w not in out["note"]
              for w in ("999999", "888888", "777777", "0.1234",
                        "legacy_threshold", "balances", "RZYE", "pe_ratio")),
          "⑧ 脏字段一个都不上屏", joined[:160])

    # 空态
    out2, err2 = _run_node(RENDER_HARNESS, RENDER_FUNCS,
                           {"dates": [], "erp": [], "stats": {},
                            "thresholds": {}})
    if err2:
        check(False, "⑧ 空态 harness 执行失败", err2)
        return
    check(out2["empty"] == "暂无股债收益差数据"
          and out2["emptyDisplay"] == "block" and out2["strokes"] == 0
          and out2["current"] == "--" and out2["percentile"] == "--"
          and out2["pe"] == "--" and out2["yld"] == "--"
          and out2["noteDisplay"] == "none"
          and out2["sub"] == "沪深300 PE(TTM)倒数 − 10年国债 · 上市以来月频",
          "⑧ 空序列 → 空态文案、统计为 --、不画曲线、口径注隐藏", str(out2))

    # 统计缺失但不崩（防脏响应）：缺两端成分与极值 → 显示 -- / 口径注隐藏
    out3, err3 = _run_node(RENDER_HARNESS, RENDER_FUNCS,
                           {"dates": ["2005/04/29", "2005/05/31"],
                            "erp": [5.0, 5.1],
                            "stats": {"current": 5.1, "percentile": 99.0},
                            "thresholds": {"low": 2.79, "high": 6.48}})
    if err3:
        check(False, "⑧ 缺失统计 harness 执行失败", err3)
        return
    check(out3["pe"] == "--" and out3["yld"] == "--"
          and out3["noteDisplay"] == "none"
          and out3["current"] == "5.10%" and out3["percentile"] == "99%",
          "⑧ 统计缺字段 → 两端成分显示 --、口径注隐藏、其余照常渲染", str(out3))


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
var subEl = {textContent: ""};
var els = {
  "btn-equity-bond": {disabled: false, style: {}},
  "equity-bond-panel": panel,
  "equity-bond-sub": subEl
};
var document = {
  getElementById: function(id){ return els[id] || null; },
  addEventListener: function(){}
};
var _ebReqSeq = 0;
function closeAmoPanel(){ calls.push("amo"); }
function closeMarginPanel(){ calls.push("margin"); }
function closePepbPanel(){ calls.push("pepb"); }
function closeEtfSharePanel(){ calls.push("etf"); }
function closeGrowthValuePanel(){ calls.push("gv"); }
function loadEquityBondData(){ calls.push("load"); }
%FUNCS%
var out = {};
els["btn-equity-bond"].disabled = true;
window.toggleEquityBondPanel();
out.disabledBlock = {show: panel.show, calls: calls.slice()};

els["btn-equity-bond"].disabled = false;
calls = []; panel.show = false;
window.toggleEquityBondPanel();
out.opened = {show: panel.show, calls: calls.slice(), sub: subEl.textContent};

calls = [];
window.toggleEquityBondPanel();
out.toggledOff = {show: panel.show, calls: calls.slice()};

panel.show = true;
var seqBefore = _ebReqSeq;
window.closeEquityBondPanel();
out.closed = {show: panel.show, seqBefore: seqBefore, seq: _ebReqSeq};

updateEquityBondSub("2005-04");
out.subUpdated = subEl.textContent;
console.log(JSON.stringify(out));
"""


def test_toggle_behavior():
    node = shutil.which("node")
    if not node:
        check(False, "⑨ node 不在位")
        return
    src = read(APP_JS)
    bodies = []
    for name in ("updateEquityBondSub",):
        body = _extract_fn(src, name)
        if body is None:
            check(False, f"⑨ 抽不到真函数 {name}")
            return
        bodies.append(body)
    for name in ("toggleEquityBondPanel", "closeEquityBondPanel"):
        body = _extract_win_fn(src, name)
        if body is None:
            check(False, f"⑨ 抽不到 window.{name}")
            return
        bodies.append(body)
    code = TOGGLE_HARNESS.replace("%FUNCS%", "\n".join(bodies))
    tmpdir = tempfile.mkdtemp(prefix="equity_bond_toggle_")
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
          and out["opened"]["calls"] == ["amo", "margin", "pepb", "etf", "gv", "load"]
          and out["opened"]["sub"] == "沪深300 PE(TTM)倒数 − 10年国债 · 上市以来月频",
          "⑨ 打开：先关掉其余五块浮层再显示并取数，副标题回到默认",
          str(out["opened"]))
    check(out["toggledOff"]["show"] is False
          and out["toggledOff"]["calls"] == [],
          "⑨ 再次点击：仅关闭面板、不重复取数", str(out["toggledOff"]))
    check(out["closed"]["show"] is False
          and out["closed"]["seq"] == out["closed"]["seqBefore"] + 1,
          "⑨ closeEquityBondPanel：隐藏面板并递增请求序号作废在途响应",
          str(out["closed"]))
    check(out["subUpdated"] == "沪深300 PE(TTM)倒数 − 10年国债 · 上市以来月频（2005-04 至今）",
          "⑨ updateEquityBondSub：副标题按起点月份更新", out["subUpdated"])


AVAIL_HARNESS = r"""
var SC = %SCENARIOS%;
function mkBtn(id){ return {id: id, disabled: false, title: "", style: {}}; }
var els = {
  "btn-scan": mkBtn("btn-scan"), "btn-amo": mkBtn("btn-amo"),
  "btn-margin": mkBtn("btn-margin"), "btn-growth-value": mkBtn("btn-growth-value"),
  "btn-equity-bond": mkBtn("btn-equity-bond"),
  "btn-etf-share": mkBtn("btn-etf-share"), "btn-pepb": mkBtn("btn-pepb")
};
var document = { getElementById: function(id){ return els[id] || null; } };
var chartData = null, currentFreq = null, _scanRunning = false;
var closedEquity = 0;
function closeAmoPanel(){}
function closeMarginPanel(){}
function closePepbPanel(){}
function closeEtfSharePanel(){}
function closeGrowthValuePanel(){}
function closeEquityBondPanel(){ closedEquity++; }
%FUNCS%
var out = [];
SC.forEach(function(s){
  chartData = s.chartData; currentFreq = s.freq; _scanRunning = false;
  els["btn-equity-bond"].disabled = false;
  els["btn-equity-bond"].title = "";
  els["btn-equity-bond"].style.display = "";
  closedEquity = 0;
  syncDataBtnState(s.futures);
  out.push({tag: s.tag, disabled: els["btn-equity-bond"].disabled,
            title: els["btn-equity-bond"].title,
            display: els["btn-equity-bond"].style.display,
            closedEquity: closedEquity});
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
    tmpdir = tempfile.mkdtemp(prefix="equity_bond_avail_")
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
              and r["title"] == "股债收益差（沪深300 PE(TTM)倒数 − 10年国债 · 上市以来月频）"
              and r["display"] == "" and r["closedEquity"] == 0,
              f"⑨ {tag}：股票日K 可用（个股 / ETF 一视同仁）、title 写口径",
              str(r))
    for tag in ("stock_30m", "fut_1m", "no_chart"):
        r = rows[tag]
        want_disp = "none" if tag == "fut_1m" else ""
        check(r["disabled"] is True
              and r["title"] == "股债收益差（仅股票日K可用）"
              and r["closedEquity"] == 1
              and r["display"] == want_disp,
              f"⑨ {tag}：灰化 + title 写原因 + 已开面板被关闭；"
              f"仅期货页隐藏（display={want_disp!r}）", str(r))


def main():
    print("===== 股债收益差面板 / 后端契约护栏 =====")
    test_static()
    test_backend_sources()
    test_backend_stats()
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
