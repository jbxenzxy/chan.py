# -*- coding: utf-8 -*-
"""
「股债收益差」按钮 / 面板 / 后端（AppEquityBond）契约护栏
=====================================================================
口径（用户拍板：eltdx 取不到 PE-TTM ⇒ PE 必须用中证官方的 PE-TTM，不用动态 PE）：
  公式 = 沪深300指数滚动市盈率（PE-TTM）倒数 − 中国 10 年期国债收益率；
  窗口 = 2012-09 起（中证官网 PE-TTM 连续覆盖起点，2012-09-04 起无缺口）；
  取数周期 = 月频（月末最后交易日）；数据源：
    - 沪深300 PE-TTM：中证指数公司官网 perf/index-perf 的 peg 字段
      （滚动市盈率，2011-06 首次有值但 2012-09 前断续）
    - 10Y 国债：eltdx MacExClient.macro_kline("5_CNTY", period=MONTHLY)

分层护栏（全部零网络）：
  静态层：
    ① 按钮位置（成长/价值 → 股债收益差 → ETF份额 → PE/PB BAND）/ 文案 /
       内联事件 / 面板骨架 / 标题（PE(TTM) · 2012-09 起月频）/ CSS
    ② 前端组件区块 + 取数接口 + 关闭守卫 + 与其余五块浮层互斥 +
       点击面板外关闭 + syncDataBtnState 唯一写入点
    ③ 后端：中证官网 PE-TTM（perf/index-perf · peg）+ eltdx 国债
       （macro_kline 5_CNTY）/ 窗口常量 2012-09-01 / 月频口径 / 不再用
       eltdx 动态 PE（qh_index_valuation） / 旧数据源已清除 / 路由 / Orch re-export
    ④ phase6 window API 内联桥登记 + phase3 路由基线快照 + run_all 注册
  后端真行为（mock requests + eltdx，零网络）：
    ⑤ 数据源解析：中证官网响应信封 / peg 缺失与非法行跳过 / 日期归一 /
       窗口外跳过 / HTTP 非 200 / 非 JSON / 结构异常 / 无有效行 / 截断 /
       异常 → DataFetchError；宏观 5_CNTY 月度 bar 取 close / 非法跳过 /
       空数据 / 截断 / 异常
    ⑥ 收益差与统计：日频 PE 聚合成月（每个月最后交易日）、按自然月 YYYY-MM
       与国债对齐（缺月剔除）、100/PE − 收益率、current/percentile/median/
       p5·p20·p80·p95/min·max 及日期、below_low_pct/above_high_pct、
       thresholds、current_pe/current_yield/current_earnings_yield、
       window{monthly}、symbols
    ⑦ 无共同有效月份 → DataFetchError；窗口常量；TTL 缓存
  前端真渲染（node 抽真函数 + canvas/DOM 桩）：
    ⑧ 统计栏 / 方向状态（偏便宜·买入 / 偏贵·卖出 / 中性）/ 两条分位参考线 /
       区域配色（红多绿空）/ 图例 / 日期轴 / 纵轴 / 当前点标注避让 /
       口径注（月频 + 数据源说明）/ 脏字段不上屏 / 空态 / 缺字段降级
    ⑨ 按钮灰化与开关行为（灰化守卫、互斥关闭其余五块、打开取数、再次点击关闭、
       关闭作废在途响应、可用性判据）
    ⑩ 取数失败路径（node 真执行 loadEquityBondData 的 catch 分支）：统计栏四格 /
       方向状态 / 当前标题清回占位 + 隐藏并清空口径注 + 报错空态；在途响应已
       作废时失败回调不改 DOM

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
from datetime import date, datetime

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
          and ">股债收益差</button>" in html
          and 'title="股债收益差（沪深300 PE(TTM)倒数 − 10年国债 · 2012-09 起月频）"' in html,
          "① 按钮文案 / 内联事件 / title 写口径与窗口",
          html[i_eb:i_eb + 220] if i_eb >= 0 else "")
    need_ids = ("equity-bond-panel", "equity-bond-chart", "equity-bond-sub",
                "equity-bond-note", "equity-bond-empty", "equity-bond-stats",
                "equity-bond-current", "equity-bond-percentile",
                "equity-bond-pe", "equity-bond-yield",
                "equity-bond-direction", "equity-bond-state")
    check(all(f'id="{k}"' in html for k in need_ids),
          "① 面板骨架：canvas + 四格统计 + 方向条 / 状态 + 口径注 + 空态 + 副标题齐全",
          str([k for k in need_ids if f'id="{k}"' not in html]))
    check("越高＝股票相对债券越便宜（买入）；越低＝股票相对债券越贵（卖出）" in html
          and 'id="equity-bond-state"' in html,
          "① 方向条写明「越高＝便宜（买入）/ 越低＝贵（卖出）」，并挂当前状态位")
    check('onclick="closeEquityBondPanel()"' in html,
          "① 面板关闭键绑定 closeEquityBondPanel()")
    check('id="equity-bond-sub"' in html
          and "沪深300 PE(TTM)倒数 − 10年国债 · 月频" in html,
          "① 标题栏副标题（沪深300 PE(TTM)倒数 − 10年国债 · 月频）")
    check("沪深300 PE(TTM)" in html and "5_CNTY" in html
          and "perf/index-perf" in html
          and "PE(动态)" not in html and "动态市盈率" not in html,
          "① 统计栏标签与 tooltip 按 PE-TTM（中证官网）+ eltdx 国债实际口径标注，"
          "不再出现动态 PE")
    check("#equity-bond-chart" in css and ".eb-sub" in css
          and ".eb-panel" in css,
          "① CSS：画布 300px + 副标题 / 面板容器样式")
    check(".eb-direction" in css and ".eb-state.cheap" in css
          and ".eb-state.rich" in css
          and "#c62828" in css and "#1b7f4b" in css,
          "① CSS：方向条 + 状态配色（偏便宜·买入暖红 / 偏贵·卖出冷绿）")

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
    check("2015-05-29" not in render_fn and "2013-06-28" not in render_fn
          and "2012-09" not in render_fn,
          "② 渲染不含写死的历史日期 / 数值")
    check("PE(动态)" not in js and "PE(动态)" not in html
          and "动态市盈率" not in js and "动态市盈率" not in html
          and "上市以来月频" not in js and "上市以来月频" not in html,
          "② 前端不再残留「PE(动态) · 动态市盈率 / 上市以来月频」旧口径文案")

    check('@router.get("/api/equity-bond/read")' in api
          and "orch.call_equity_bond" in api
          and "async def api_equity_bond_read" in api
          and "run_in_threadpool(orch.call_equity_bond)" in api
          and "perf/index-perf" in api and "peg" in api
          and "5_CNTY" in api and "eltdx" in api,
          "③ REST 路由 /api/equity-bond/read → orch.call_equity_bond（docstring 新口径）")
    check("from App.AppEquityBond import call_equity_bond" in orch
          and '"call_equity_bond"' in orch,
          "③ AppOrch re-export call_equity_bond")
    core_code = core.split('"""', 2)[-1]
    check("perf/index-perf" in core_code and '"peg"' in core_code
          and "macro_kline" in core and '"5_CNTY"' in core
          and "Period.MONTHLY" in core
          and '_WINDOW_START = "2012-09-01"' in core_code
          and '"frequency": "monthly"' in core,
          "③ 数据源与口径：中证官网 perf/index-perf（peg = PE-TTM）+ eltdx "
          "macro_kline(5_CNTY) + 2012-09 起月频")
    check("qh_index_valuation" not in core_code and "T005" not in core_code
          and "F10Client" not in core_code and '"_PE_SECTION"' not in core_code,
          "③ 不再用 eltdx 指数估值的动态 PE（qh_index_valuation / T005 已从代码移除）")
    check("stock_index_pe_lg" not in core_code and "akshare" not in core_code
          and "datacenter.eastmoney.com" not in core_code
          and "RPTA_WEB_TREASURYYIELD" not in core_code,
          "③ 乐咕 akshare PE / 东财国债 旧数据源不再使用")
    check("近10年" not in core and "近10年" not in js,
          "③ 不残留「近10年」旧窗口文案")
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


# ── 后端真行为（mock requests + eltdx，零网络）────────────────────────

class _FakeHttpResp:
    def __init__(self, status_code=200, payload=None, raises=None):
        self.status_code = status_code
        self._payload = payload
        self._raises = raises

    def json(self):
        if self._raises is not None:
            raise self._raises
        return self._payload


class _FakeRequests:
    def __init__(self, resp=None, raises=None, calls=None):
        self.resp = resp if resp is not None else _FakeHttpResp(payload={"data": []})
        self.raises = raises
        self.calls = calls if calls is not None else []

    def get(self, url=None, params=None, headers=None, timeout=None):
        self.calls.append((url, params, headers, timeout))
        if self.raises is not None:
            raise self.raises
        return self.resp


class _FakeBar:
    def __init__(self, dt=None, close=None):
        self.datetime = dt
        self.close = close


class _FakeMacClient:
    def __init__(self, bars=None, raises=None, calls=None):
        self.bars = bars
        self.raises = raises
        self.calls = calls if calls is not None else []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def macro_kline(self, code=None, period=None, count=None):
        self.calls.append((code, period, count))
        if self.raises is not None:
            raise self.raises
        return self.bars


def _fake_eltdx(mac_client=None):
    return types.SimpleNamespace(
        MacExClient=(lambda: mac_client) if mac_client is not None else (lambda: _FakeMacClient()),
        mac=types.SimpleNamespace(Period=types.SimpleNamespace(MONTHLY="MONTHLY")),
    )


def test_backend_sources():
    import App.AppEquityBond as E
    from App.AppErrors import DataFetchError

    orig_req, orig_eltdx = E._requests_mod, E._eltdx_mod
    try:
        # ── 数据源 1：中证官网 perf/index-perf（peg = 滚动市盈率 PE-TTM）
        calls = []
        fake = _FakeRequests(calls=calls, resp=_FakeHttpResp(payload={
            "code": "200", "success": True, "data": [
                {"tradeDate": "20120904", "close": 2210.0, "peg": 10.0},
                {"tradeDate": "2012-09-28", "close": 2293.0, "peg": 10.47},
                {"tradeDate": "20121031", "peg": 10.23},        # 紧凑日期
                {"tradeDate": "bad", "peg": 9.0},               # 非法日期
                {"tradeDate": "20121130", "peg": None},         # 缺 PE-TTM
                {"tradeDate": "20121231", "peg": -1.0},         # 负 PE
                {"tradeDate": "20130104", "peg": 0},            # 0 PE
                {"tradeDate": "20120801", "peg": 8.0},          # 窗口外
                "not-a-dict",                                   # 非 dict 跳过
            ]}))
        E._requests_mod = lambda: fake
        pe = E._fetch_index_pe_daily("2012-09-01", "2013-12-31")
        check(pe == {"2012-09-04": 10.0, "2012-09-28": 10.47,
                     "2012-10-31": 10.23},
              "⑤ 中证官网：取 peg（PE-TTM）、日期归一、缺值 / 非正 / 窗口外 / "
              "非 dict 跳过", str(pe))
        url, params, headers, timeout = calls[0]
        check(url == E._PE_URL and "perf/index-perf" in url
              and params == {"indexCode": "000300", "startDate": "20120901",
                             "endDate": "20131231"}
              and "www.csindex.com.cn" in (headers or {}).get("Referer", "")
              and timeout == E._PE_TIMEOUT_SEC,
              "⑤ 中证官网请求参数：indexCode=000300 / YYYYMMDD 区间 / Referer / 超时",
              str(calls[0]))

        # 中证官网错误路径
        good_row = [{"tradeDate": "2012-09-04", "peg": 10.0}]
        bad_req = [
            ("HTTP 非 200", _FakeRequests(
                resp=_FakeHttpResp(status_code=500, payload={"data": good_row}))),
            ("非 JSON", _FakeRequests(
                resp=_FakeHttpResp(payload={}, raises=ValueError("not json")))),
            ("payload 非 dict", _FakeRequests(
                resp=_FakeHttpResp(payload=[1, 2, 3]))),
            ("data 非列表", _FakeRequests(
                resp=_FakeHttpResp(payload={"code": "200", "data": {}}))),
            ("空 data", _FakeRequests(
                resp=_FakeHttpResp(payload={"code": "200", "data": []}))),
            ("全无效行", _FakeRequests(resp=_FakeHttpResp(
                payload={"data": [{"tradeDate": "bad", "peg": 9.0},
                                  {"tradeDate": "20120904", "peg": None}]}))),
            ("覆盖不足", _FakeRequests(resp=_FakeHttpResp(
                payload={"data": [{"tradeDate": "2012-12-03", "peg": 10.0}]}))),
            ("请求异常", _FakeRequests(raises=RuntimeError("csindex down"))),
        ]
        for tag, fake_bad in bad_req:
            E._requests_mod = lambda _f=fake_bad: _f
            raised = None
            try:
                E._fetch_index_pe_daily("2012-09-01", "2013-12-31")
            except DataFetchError as exc:
                raised = exc
            check(raised is not None, f"⑤ 中证官网异常路径（{tag}）→ DataFetchError",
                  str(raised))

        # 覆盖不足的具体原因
        E._requests_mod = lambda: _FakeRequests(resp=_FakeHttpResp(
            payload={"data": [{"tradeDate": "2012-12-03", "peg": 10.0}]}))
        raised = None
        try:
            E._fetch_index_pe_daily("2012-09-01", "2012-12-31")
        except DataFetchError as exc:
            raised = exc
        check(raised is not None and "未覆盖窗口起点" in str(raised),
              "⑤ 中证官网最早有效日晚于窗口起点+60 天 → DataFetchError（带原因）",
              str(raised))

        # requests 依赖缺失 → DataFetchError
        def boom_req():
            raise DataFetchError("股债收益差数据源依赖缺失（requests）: no module")
        E._requests_mod = boom_req
        raised = None
        try:
            E._fetch_index_pe_daily("2012-09-01", "2012-12-31")
        except DataFetchError as exc:
            raised = exc
        check(raised is not None and "requests" in str(raised),
              "⑤ requests 依赖缺失 → DataFetchError")

        # ── 数据源 2：MacExClient.macro_kline（5_CNTY 月度）
        mcalls = []
        bars = [
            _FakeBar(datetime(2012, 9, 28), 3.45),
            _FakeBar(datetime(2012, 10, 31), 3.5),
            _FakeBar(datetime(2012, 11, 30), None),       # 缺值
            _FakeBar(datetime(2012, 12, 31), float("nan")),  # 非有限
            _FakeBar(datetime(2013, 1, 31), "bad"),       # 非数值
            _FakeBar(None, 3.0),                          # 缺时间
            _FakeBar("2013-06-30", 3.0),                  # 非 datetime
            _FakeBar(datetime(2016, 12, 30), 3.0),
            _FakeBar(datetime(2017, 1, 31), 3.2),         # 晚于 end_iso 月份
        ]
        mac = _FakeMacClient(bars=bars, calls=mcalls)
        E._eltdx_mod = lambda: _fake_eltdx(mac_client=mac)
        y = E._fetch_bond_yield_monthly("2016-12-31")
        check(y == {"2012-09": 3.45, "2012-10": 3.5, "2016-12": 3.0},
              "⑤ 宏观 5_CNTY：取月度 bar 的 close、非法 / 非有限 / 越界月跳过", str(y))
        check(mcalls == [("5_CNTY", "MONTHLY", 800)],
              "⑤ 宏观请求参数：code=5_CNTY / period=MONTHLY / count=800", str(mcalls))

        bad_mac = [
            ("空列表", _FakeMacClient(bars=[])),
            ("None bars", _FakeMacClient(bars=None)),
            ("全非法", _FakeMacClient(bars=[_FakeBar(None, 1.0), _FakeBar(datetime(2014, 1, 31), None)])),
            ("覆盖不足", _FakeMacClient(bars=[_FakeBar(datetime(2015, 1, 30), 3.0)])),
            ("接口异常", _FakeMacClient(raises=RuntimeError("macro down"))),
        ]
        for tag, mac_bad in bad_mac:
            E._eltdx_mod = lambda _m=mac_bad: _fake_eltdx(mac_client=_m)
            raised = None
            try:
                E._fetch_bond_yield_monthly("2016-12-31")
            except DataFetchError as exc:
                raised = exc
            check(raised is not None, f"⑤ 宏观异常路径（{tag}）→ DataFetchError")

        # eltdx 依赖缺失 / 客户端构造异常 → DataFetchError
        def boom():
            raise DataFetchError("股债收益差数据源依赖缺失（eltdx）: no module")
        E._eltdx_mod = boom
        raised = None
        try:
            E._fetch_bond_yield_monthly("2016-12-31")
        except DataFetchError as exc:
            raised = exc
        check(raised is not None and "eltdx" in str(raised),
              "⑤ eltdx 依赖缺失 → DataFetchError")
    finally:
        E._requests_mod, E._eltdx_mod = orig_req, orig_eltdx


def test_backend_stats():
    import App.AppEquityBond as E
    from App.AppErrors import DataFetchError

    orig_pe, orig_yld = E._fetch_index_pe_daily, E._fetch_bond_yield_monthly
    orig_eltdx = E._eltdx_mod
    try:
        E.clear_cache()
        # 日频 PE（每月多天，只有最后交易日的值生效）→ 月频 10 个月 + 1 个
        # 国债缺值的月份（2014-11 应被剔除）
        pe_daily = {
            "2014-01-02": 99.0, "2014-01-15": 88.0, "2014-01-31": 10.0,
            "2014-02-10": 77.0, "2014-02-28": 20.0,
            "2014-03-31": 10.0,
            "2014-04-30": 12.5,
            "2014-05-30": 25.0,
            "2014-06-30": 8.0,
            "2014-07-30": 66.0, "2014-07-31": 10.0,
            "2014-08-29": 16.0,
            "2014-09-30": 20.0,
            "2014-10-31": 12.0,
            "2014-11-28": 99.0,
        }
        yld_month = {
            "2014-01": 3.0,     # 100/10 - 3.0 = 7.0
            "2014-02": 2.0,     # 3.0
            "2014-03": 4.0,     # 6.0
            "2014-04": 2.5,     # 5.5
            "2014-05": 1.5,     # 2.5
            "2014-06": 1.0,     # 11.5
            "2014-07": 1.5,     # 8.5
            "2014-08": 1.0,     # 5.25
            "2014-09": 0.5,     # 4.5
            "2014-10": 1.0,     # 7.33
            "2014-12": 0.9,     # 多出的月份忽略
        }
        seen = []
        E._fetch_index_pe_daily = lambda s, e: (
            seen.append(("pe", s, e)) or dict(pe_daily))
        E._fetch_bond_yield_monthly = lambda e: (
            seen.append(("yld", e)) or dict(yld_month))
        r = E.call_equity_bond()
        check(len(seen) == 2 and seen[0] == ("pe", "2012-09-01", date.today().isoformat())
              and seen[1] == ("yld", date.today().isoformat()),
              "⑥ 取数：PE 日频一次（窗口起点 2012-09-01）+ 国债月度一次", str(seen))
        want_dates = ["2014/01/31", "2014/02/28", "2014/03/31", "2014/04/30",
                      "2014/05/30", "2014/06/30", "2014/07/31", "2014/08/29",
                      "2014/09/30", "2014/10/31"]
        check(r["dates"] == want_dates,
              "⑥ 日频 PE 取每月最后交易日、按自然月对齐、国债缺月剔除、输出斜杠日期",
              str(r["dates"]))
        check(r["erp"] == [7.0, 3.0, 6.0, 5.5, 2.5, 11.5, 8.5, 5.25, 4.5, 7.33],
              "⑥ 收益差 = 100/PE − 收益率（%，2 位小数）", str(r["erp"]))
        s = r["stats"]
        check(s["n"] == 10 and s["current"] == 7.33
              and s["current_date"] == "2014/10/31",
              "⑥ 统计：样本数 / 当前收益差与日期", str(s))
        check(s["min"] == 2.5 and s["min_date"] == "2014/05/30"
              and s["max"] == 11.5 and s["max_date"] == "2014/06/30",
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
        check(r["window"] == {"frequency": "monthly", "start": "2014/01/31",
                              "end": "2014/10/31"}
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

        # 无共同有效月份 → DataFetchError（先清缓存）
        E.clear_cache()
        E._fetch_index_pe_daily = lambda s, e: {"2014-01-31": 10.0}
        E._fetch_bond_yield_monthly = lambda e: {"2014-02": 3.0}
        raised = None
        try:
            E.call_equity_bond()
        except DataFetchError as exc:
            raised = exc
        check(raised is not None and "无共同有效月份" in str(raised),
              "⑦ 无共同有效月份 → DataFetchError")

        # 窗口常量 / 月聚合 / 对齐 / 日期工具
        mp = E._monthly_pe({"2014-01-02": 1.0, "2014-01-31": 2.0,
                            "2014-02-28": 3.0})
        check(E._WINDOW_START == "2012-09-01"
              and E._add_days("2012-09-01", 60) == "2012-10-31"
              and mp == {"2014-01": ("2014-01-31", 2.0),
                         "2014-02": ("2014-02-28", 3.0)}
              and E._align_monthly(mp, {"2014-01": 4.0, "2014-03": 5.0})
              == {"2014-01-31": (2.0, 4.0)},
              "⑦ 窗口起点 2012-09-01 / 日频聚月取最后交易日 / 按自然月对齐",
              f"{mp} {E._align_monthly(mp, {'2014-01': 4.0, '2014-03': 5.0})}")
    finally:
        E._eltdx_mod = orig_eltdx
        E._fetch_index_pe_daily, E._fetch_bond_yield_monthly = orig_pe, orig_yld
        E.clear_cache()


# ── 前端真渲染（node 抽真函数 + DOM/canvas 桩）─────────────────────────

RENDER_HARNESS = r"""
function mkRec(){
  var rec = {texts: [], placed: [], strokes: 0, fills: 0, arcs: 0,
             fillRects: 0, fillStyles: [], dashes: 0, cleared: false};
  var ctx = {
    fillStyle: "", strokeStyle: "", lineWidth: 1, font: "", textAlign: "left",
    clearRect: function(){ rec.cleared = true; },
    fillRect: function(){ rec.fillRects += 1; rec.fillStyles.push(ctx.fillStyle); },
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
 "equity-bond-current-label", "equity-bond-direction",
 "equity-bond-state"].forEach(function(id){ els[id] = mkEl(id); });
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
  state: els["equity-bond-state"].textContent,
  stateClass: els["equity-bond-state"].className,
  texts: REC.texts, placed: REC.placed, strokes: REC.strokes,
  fills: REC.fills, arcs: REC.arcs, dashes: REC.dashes, cleared: REC.cleared,
  fillStyles: REC.fillStyles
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
        "dates": ["2012/09/28", "2015/05/29", "2018/12/28",
                  "2021/11/30", "2026/12/30"],
        "erp": [6.09, 1.85, 4.55, 6.2, 5.99],
        "stats": {"current": 5.99, "current_date": "2026/12/30",
                  "percentile": 75.6, "median": 5.17,
                  "p5": 2.71, "p20": 3.79, "p80": 6.12, "p95": 6.74,
                  "min": 1.85, "min_date": "2015/05/29",
                  "max": 7.49, "max_date": "2013/06/28",
                  "below_low_pct": 19.8, "above_high_pct": 20.3,
                  "current_pe": 13.24, "current_yield": 1.56,
                  "current_earnings_yield": 7.55, "n": 172},
        "thresholds": {"low": 3.79, "high": 6.12},
        "symbols": {"index": {"code": "000300", "name": "沪深300"},
                    "bond": {"code": "CGB10Y", "name": "中国10年期国债收益率"}},
        "window": {"frequency": "monthly", "start": "2012/09/28",
                   "end": "2026/12/30"},
        # 其它模块 / 旧口径脏字段：一个都不许上屏
        "balances": [999999], "RZYE": 777777, "pe_ratio": 888888,
        "legacy_threshold": 0.1234,
    }
    out, err = _run_node(RENDER_HARNESS, RENDER_FUNCS, data)
    if err:
        check(False, "⑧ node 真渲染 harness 执行失败", err)
        return
    check(out["current"] == "5.99%" and out["percentile"] == "75.6%"
          and out["pe"] == "13.24" and out["yld"] == "1.56%",
          "⑧ 统计栏：当前收益差 / 历史分位 / 沪深300 PE(TTM) / 10年国债",
          f"{out['current']} {out['percentile']} {out['pe']} {out['yld']}")
    check(out["sub"] == "沪深300 PE(TTM)倒数 − 10年国债 · 月频（2012-09 至今）"
          and out["pctTitle"] == "当前收益差在 2012-09 至今月度样本中的分位"
          and out["curTitle"] == "当前收益差（2026-12-30 收盘口径）",
          "⑧ 副标题 / 悬停按响应日期起点与当前日期更新",
          f"{out['sub']} | {out['pctTitle']} | {out['curTitle']}")
    texts = out["texts"]
    joined = " ".join(texts)
    check("3.79% p20 低位线（股相对债贵 · 卖出）" in texts
          and "6.12% p80 高位线（股相对债便宜 · 买入）" in texts
          and out["dashes"] >= 4,
          "⑧ 两条历史分位参考线（p20 低位·卖出 / p80 高位·买入，虚线）带文字标注",
          str([t for t in texts if "线" in t]))
    check("rgba(224, 32, 32, 0.06)" in out["fillStyles"]
          and "rgba(27, 127, 75, 0.07)" in out["fillStyles"],
          "⑧ 区域底色按本土红多绿空：高位便宜区淡红 / 低位偏贵区淡绿",
          str(out["fillStyles"]))
    check(out["state"] == "当前 75.6% 分位 · 中性区间"
          and out["stateClass"] == "eb-state",
          "⑧ 方向状态：75.6% 分位落在 p20~p80 → 中性区间（灰）",
          f"{out['state']} | {out['stateClass']}")
    check("股债收益差" in texts
          and not any(t.startswith("股债收益差（") for t in texts)
          and "3.79 / 6.12 分位参考线（p20 / p80）" in texts,
          "⑧ 图例：收益差曲线只写「股债收益差」（括号口径不复述）+ 分位参考线")
    date_labels = [t for t in texts if re.match(r"^\d{2}-\d{2}-\d{2}$", t)]
    check(date_labels == ["12-09-28", "15-05-29", "18-12-28",
                          "21-11-30", "26-12-30"],
          "⑧ 日期轴按 %Y/%m/%d → YY-MM-DD 上屏", str(date_labels))
    check("2%" in texts and "7%" in texts and "收益差 %" in texts,
          "⑧ 纵轴刻度覆盖 2%~7% 并标注「收益差 %」",
          str([t for t in texts if t.endswith("%")]))
    cur_label = "当前 5.99%（75.6% 分位）"
    placed_cur = [r for r in out["placed"] if r[0] == cur_label]
    check(cur_label in texts and len(placed_cur) == 1
          and placed_cur[0][3] == "right",
          "⑧ 当前点标注在最右端左侧（右对齐，不被画布裁掉）",
          str(placed_cur))

    # 重影护栏：当前值 5.99 紧贴 p80 6.12 时，红字不能叠在橙字上（必须换位避让）
    def _eb_box(rec):
        w = len(rec[0]) * 6  # 与 harness 的 measureText（每字符 6px）一致
        x1 = rec[1] - w if rec[3] == "right" else rec[1]
        return (x1, x1 + w, rec[2] - 12, rec[2] + 3)

    def _eb_hit(a, b):
        return a[0] < b[1] and a[1] > b[0] and a[2] < b[3] and a[3] > b[2]

    p80_recs = [r for r in out["placed"] if r[0].startswith("6.12% p80")]
    p20_recs = [r for r in out["placed"] if r[0].startswith("3.79% p20")]
    cur_box = _eb_box(placed_cur[0]) if placed_cur else None
    check(len(p80_recs) == 1 and len(p20_recs) == 1 and cur_box is not None
          and not _eb_hit(cur_box, _eb_box(p80_recs[0]))
          and not _eb_hit(cur_box, _eb_box(p20_recs[0]))
          and cur_box[2] >= 2 and cur_box[3] <= 26 + 228 + 2,
          "⑧ 当前点红字避让 p80 / p20 橙字（不重叠，仍留在绘图区内）",
          f"cur={placed_cur} p80={p80_recs} p20={p20_recs}")
    check("历史口径（2012-09 至今，月频）：中位 5.17%，区间 1.85%（2015-05-29）"
          " ~ 7.49%（2013-06-28）；3.79% 以下占 19.8%、6.12% 以上占 20.3%。"
          "数据源：沪深300 PE-TTM 取中证指数公司官网滚动市盈率"
          "（peg 字段，每月最后交易日），10 年国债取 eltdx 宏观指标 5_CNTY "
          "月度收盘。" in out["note"]
          and "不是机械买卖信号" in out["note"]
          and "盈利下修时仍可继续走高" in out["note"]
          and out["noteDisplay"] == "block",
          "⑧ 口径注：月频文案 + 中位 / 极值区间 / 两侧占比 / 数据源说明 / "
          "非机械信号提示", out["note"])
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
          and out2["sub"] == "沪深300 PE(TTM)倒数 − 10年国债 · 月频"
          and out2["state"] == "当前分位 --"
          and out2["stateClass"] == "eb-state",
          "⑧ 空序列 → 空态文案、统计为 --、状态占位、不画曲线、口径注隐藏", str(out2))

    # 统计缺失但不崩（防脏响应）：缺两端成分与极值 → 显示 -- / 口径注隐藏
    out3, err3 = _run_node(RENDER_HARNESS, RENDER_FUNCS,
                           {"dates": ["2014/01/31", "2014/02/28"],
                            "erp": [5.0, 5.1],
                            "stats": {"current": 5.1, "percentile": 99.0},
                            "thresholds": {"low": 4.2, "high": 6.05}})
    if err3:
        check(False, "⑧ 缺失统计 harness 执行失败", err3)
        return
    check(out3["pe"] == "--" and out3["yld"] == "--"
          and out3["noteDisplay"] == "none"
          and out3["current"] == "5.10%" and out3["percentile"] == "99%"
          and out3["state"] == "当前 99% 分位 · 偏便宜（买入）"
          and out3["stateClass"] == "eb-state cheap",
          "⑧ 统计缺字段 → 两端成分显示 --、口径注隐藏、其余照常渲染；"
          "99% 分位 → 状态「偏便宜（买入）」暖红", str(out3))

    # 当前值紧贴 p20 低位线：红字应换到点下方避让，不能压在 p20 橙字上
    out4, err4 = _run_node(RENDER_HARNESS, RENDER_FUNCS,
                           {"dates": ["2012/09/28", "2016/01/29", "2026/12/30"],
                            "erp": [5.0, 5.0, 3.85],
                            "stats": {"current": 3.85, "current_date": "2026/12/30",
                                      "percentile": 12.0},
                            "thresholds": {"low": 3.79, "high": 6.12}})
    if err4:
        check(False, "⑧ 贴线避让 harness 执行失败", err4)
        return
    cur4 = [r for r in out4["placed"] if r[0] == "当前 3.85%（12% 分位）"]
    low4 = [r for r in out4["placed"] if r[0].startswith("3.79% p20")]
    check(len(cur4) == 1 and len(low4) == 1
          and not _eb_hit(_eb_box(cur4[0]), _eb_box(low4[0]))
          and cur4[0][2] > low4[0][2],
          "⑧ 当前值贴近 p20 时红字自动下移避让橙字（不重叠）",
          f"cur={cur4} p20={low4}")
    check(out4["state"] == "当前 12% 分位 · 偏贵（卖出）"
          and out4["stateClass"] == "eb-state rich",
          "⑧ 12% 分位 → 状态「偏贵（卖出）」冷绿", f"{out4['state']} | {out4['stateClass']}")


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

updateEquityBondSub("2012-09");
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
          and out["opened"]["sub"] == "沪深300 PE(TTM)倒数 − 10年国债 · 月频",
          "⑨ 打开：先关掉其余五块浮层再显示并取数，副标题回到默认",
          str(out["opened"]))
    check(out["toggledOff"]["show"] is False
          and out["toggledOff"]["calls"] == [],
          "⑨ 再次点击：仅关闭面板、不重复取数", str(out["toggledOff"]))
    check(out["closed"]["show"] is False
          and out["closed"]["seq"] == out["closed"]["seqBefore"] + 1,
          "⑨ closeEquityBondPanel：隐藏面板并递增请求序号作废在途响应",
          str(out["closed"]))
    check(out["subUpdated"] == "沪深300 PE(TTM)倒数 − 10年国债 · 月频（2012-09 至今）",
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
              and r["title"] == "股债收益差（沪深300 PE(TTM)倒数 − 10年国债 · 2012-09 起月频）"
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


FAIL_HARNESS = r"""
var _ebReqSeq = 0;
function mkEl(id){
  return {id: id, textContent: "旧值", style: {display: ""}, title: "旧标题",
          className: ""};
}
var els = {};
["equity-bond-chart", "equity-bond-empty", "equity-bond-note",
 "equity-bond-current", "equity-bond-percentile", "equity-bond-pe",
 "equity-bond-yield", "equity-bond-state",
 "equity-bond-current-label"].forEach(function(id){ els[id] = mkEl(id); });
els["equity-bond-chart"].width = 660;
els["equity-bond-chart"].height = 300;
var cleared = 0;
els["equity-bond-chart"].getContext = function(){
  return {clearRect: function(){ cleared += 1; }};
};
var document = { getElementById: function(id){ return els[id] || null; } };
var failMsg = "上游超时";
function fetch(url){
  return Promise.resolve({ ok: false, json: function(){
    return Promise.resolve({error: failMsg});
  }});
}
%FUNCS%
function snap(tag){
  return {tag: tag,
          current: els["equity-bond-current"].textContent,
          percentile: els["equity-bond-percentile"].textContent,
          pe: els["equity-bond-pe"].textContent,
          yld: els["equity-bond-yield"].textContent,
          state: els["equity-bond-state"].textContent,
          stateClass: els["equity-bond-state"].className,
          curTitle: els["equity-bond-current-label"].title,
          empty: els["equity-bond-empty"].textContent,
          emptyDisplay: els["equity-bond-empty"].style.display,
          note: els["equity-bond-note"].textContent,
          noteDisplay: els["equity-bond-note"].style.display,
          cleared: cleared};
}
function resetAll(){
  ["equity-bond-current", "equity-bond-percentile", "equity-bond-pe",
   "equity-bond-yield"].forEach(function(id){ els[id].textContent = "旧值"; });
  els["equity-bond-state"].textContent = "当前 90% 分位 · 偏便宜（买入）";
  els["equity-bond-state"].className = "eb-state cheap";
  els["equity-bond-current-label"].title = "当前收益差（2026-12-30 收盘口径）";
  els["equity-bond-empty"].textContent = "";
  els["equity-bond-empty"].style.display = "";
  els["equity-bond-note"].textContent = "旧口径注";
  els["equity-bond-note"].style.display = "block";
  cleared = 0;
}
var out = {};
resetAll();
loadEquityBondData();
setTimeout(function(){
  out.failed = snap("failed");
  resetAll();
  loadEquityBondData();
  _ebReqSeq += 1;
  setTimeout(function(){
    out.stale = snap("stale");
    console.log(JSON.stringify(out));
  }, 30);
}, 30);
"""


def test_failure_path():
    node = shutil.which("node")
    if not node:
        check(False, "⑩ node 不在位")
        return
    src = read(APP_JS)
    body = _extract_fn(src, "loadEquityBondData")
    if body is None:
        check(False, "⑩ 抽不到真函数 loadEquityBondData")
        return
    code = FAIL_HARNESS.replace("%FUNCS%", body)
    tmpdir = tempfile.mkdtemp(prefix="equity_bond_fail_")
    jf = os.path.join(tmpdir, "failure.js")
    try:
        with open(jf, "w", encoding="utf-8") as f:
            f.write(code)
        proc = subprocess.run([node, jf], capture_output=True, text=True,
                              timeout=60)
        if proc.returncode != 0:
            check(False, "⑩ node 失败路径 harness 执行失败",
                  (proc.stderr or proc.stdout)[:400])
            return
        out = json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    f = out["failed"]
    check(f["current"] == "--" and f["percentile"] == "--"
          and f["pe"] == "--" and f["yld"] == "--",
          "⑩ 取数失败：统计栏四格清回占位 --（不残留上一轮旧值）", str(f))
    check(f["state"] == "当前分位 --" and f["stateClass"] == "eb-state"
          and f["curTitle"] == "",
          "⑩ 取数失败：方向状态回到占位中性、当前标题复位", str(f))
    check(f["empty"] == "加载失败: 上游超时" and f["emptyDisplay"] == "block"
          and f["note"] == "" and f["noteDisplay"] == "none"
          and f["cleared"] == 1,
          "⑩ 取数失败：显示报错空态、隐藏并清空口径注、清画布", str(f))
    st = out["stale"]
    check(st["current"] == "旧值" and st["percentile"] == "旧值"
          and st["state"] == "当前 90% 分位 · 偏便宜（买入）"
          and st["stateClass"] == "eb-state cheap"
          and st["curTitle"] == "当前收益差（2026-12-30 收盘口径）"
          and st["empty"] == "" and st["emptyDisplay"] == ""
          and st["note"] == "旧口径注" and st["noteDisplay"] == "block"
          and st["cleared"] == 0,
          "⑩ 在途失败响应已作废（关闭/新请求后）：不改统计栏 / 状态 / 空态 / 画布",
          str(st))


def main():
    print("===== 股债收益差面板 / 后端契约护栏 =====")
    test_static()
    test_backend_sources()
    test_backend_stats()
    test_real_render()
    test_failure_path()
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
