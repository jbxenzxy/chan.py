# -*- coding: utf-8 -*-
"""
「ETF份额」按钮 / 面板 / 后端（AppETFShare）契约护栏
=====================================================================
需求原文：在页面右上角「两融余额」按钮后增加「ETF份额」按钮，点击后按
Wind「沪深300ETF 区间基金流通份额变动趋势」截图样式显示内容（窗口是滚动
近 5 年 → 面板副标题写「近5年ETF流通份额变动趋势」）；数据源优先
akshare（上交所每日披露 ETF 基金份额），复刻五年日频曲线。
追加需求：把 510330（华夏）、510310（易方达）、159919（嘉实）也统计进来
（四只沪深300ETF = 国资托底常买的一组）。上交所三只共用同一份每日披露
（一次请求回填三只）；159919 在深交所，走深交所「基金规模」历史接口分窗回补。
再追加：标题栏改为「近5年ETF流通份额：300 500 1000 创业板 科创50」单选
（原生 radio，同扫描周期样式），选中指数后正文页签列出该指数下的 ETF：
300→510300/510330/510310/159919；500→510500/512500/159922；
1000→512100/560010/159845/159629；创业板→159915/159952；科创50→588000/588080。
分组清单 SSOT = app.js 的 ETF_SHARE_GROUPS。

分层护栏（全部零网络）：
  静态层：
    ① 按钮位置 / 文案 / 内联事件 / 面板骨架 / 标题栏指数单选与分组清单 / CSS
    ② 前端组件区块 + 取数接口（带 code）+ 四面板互斥 + 页签/指数切换 + 视口重取钩子
    ③ 后端：akshare fund_etf_scale_sse + 深交所 scsj_fund_jjgm / 路由 / re-export
    ④ phase6 window API 面登记（toggle/close/switch 三个内联事件桥）
  后端真行为（AppETFShare，mock 拉取函数 + 临时目录缓存）：
    ⑤ 后台回补：building/progress → 补齐后 dates/shares/stats 口径正确，
       且上交所一次请求同时回填 510300/510330/510310
    ⑥ 缓存落盘 + 二次调用零重复请求（老日期不再打网络）
    ⑦ 近 7 天 no_data 120s 内不重查；超时后自动重查（当日披露补齐路径）
    ⑧ 全失败路径：不进 no_data、series 为空时抛 DataFetchError + 冷却不重打
    ⑨ 参数校验：非法代码 / 非沪深 ETF 代码 / years 越界 → BadRequestError
    ⑩ akshare 返回解析：命中 / 未命中 / 空表 / KeyError 空 result / 网络异常
    ⑪ 缓存配置、滚动窗口口径、交易所判定
    ⑮ 多基金：v1 缓存迁移、上交所三只共享请求、深交所 159919 分窗/分页/刷新/失败
    ⑰ 深交所空窗策略：业务信封校验（metadata.recordcount / data）、空窗只在
       纯周末 / 上市前区间才记 covered、空响应走失败重试并在补齐后恢复
    ⑳ T 日当天写入 no_data 的缺口自愈：超过 7 天仍重查一次且只补该日；
       之后写入的（已确认无披露）不重查；重查仍空则刷新时间戳封存（不空转）
  前端真渲染（node 抽真函数 + canvas/DOM 桩）：
    ⑫ 统计栏 + 左右「百万份」刻度 + 日期轴 + 图例 + 脏字段不上屏
    ⑬ 空态 / 回补中态 / 状态行进度文案
    ⑭ 按钮可用性：syncDataBtnState 唯一写入点 + 股票日K 可用 / 期货与非日K 灰化
    ⑱ 面板轮询节奏：building 2s / pending 6s / 已齐 60s 慢轮询（当日延迟披露自动补进）
    ⑲ 指数 / ETF 选择持久化（localStorage etf_share_index / etf_share_code）：
       切换即写、下次打开恢复、脏值或跨组脏代码回落默认

运行：python Test/test_etf_share_panel.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
from datetime import date, datetime, timedelta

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
    core = read(os.path.join(REPO_ROOT, "App", "AppETFShare.py"))
    guards = read(os.path.join(TEST_DIR, "test_phase6_guards.py"))
    snap = read(os.path.join(TEST_DIR, "snapshots", "phase3_routes.json"))

    i_margin = html.find('id="btn-margin"')
    i_etf = html.find('id="btn-etf-share"')
    i_pepb = html.find('id="btn-pepb"')
    check(i_margin >= 0 and i_etf > i_margin and i_etf < i_pepb,
          "① ETF份额按钮在「两融余额」之后（盘中量能→盘后量能→两融余额→ETF份额→PE/PB BAND）",
          f"margin={i_margin} etf={i_etf} pepb={i_pepb}")
    check('onclick="toggleEtfSharePanel()"' in html
          and ">ETF份额</button>" in html,
          "① 按钮文案与内联事件", html[i_etf:i_etf + 220])
    check('id="etf-share-panel"' in html and 'id="etf-share-chart"' in html
          and all(f'id="etf-share-{k}"' in html
                  for k in ("peak", "current", "shrink", "empty", "status", "stats")),
          "① 面板骨架：canvas + 三格统计 + 空态 + 进度行齐全")
    check('id="etf-share-name"' not in html and "etf-share-name" not in js
          and ".etf-name" not in css and "etf-name" not in html,
          "① 红字基金名已移除（正文只留 ETF 页签，展示代码 + 管理人）")
    check('onclick="closeEtfSharePanel()"' in html,
          "① 面板关闭键绑定 closeEtfSharePanel()")
    check('<span class="etf-sub">近5年ETF流通份额：</span>' in html
          and 'id="etf-share-indices"' in html and 'id="etf-share-tabs"' in html,
          "① 标题栏为「近5年ETF流通份额：」+ 指数单选容器 + ETF 页签容器")
    # 前端标的分组 SSOT（app.js ETF_SHARE_GROUPS）：五个指数单选与各自 ETF 清单
    g_start = js.find("var ETF_SHARE_GROUPS = [")
    g_end = js.find("];", g_start) if g_start >= 0 else -1
    groups_src = js[g_start:g_end + 2] if g_start >= 0 and g_end > 0 else ""
    want_groups = [
        ("300", "300", ("510300", "510330", "510310", "159919")),
        ("500", "500", ("510500", "512500", "159922")),
        ("1000", "1000", ("512100", "560010", "159845", "159629")),
        ("cyb", "创业板", ("159915", "159952")),
        ("kc50", "科创50", ("588000", "588080")),
    ]
    got_groups = []
    for key, label, _codes in want_groups:
        m = re.search(r'key:\s*"' + re.escape(key) + r'"\s*,\s*label:\s*"'
                      + re.escape(label) + r'"(.*?)\]\s*\}', groups_src, re.S)
        if not m:
            got_groups.append((key, label, None))
            continue
        got_groups.append((key, label, tuple(re.findall(r'code:\s*"(\d{6})"',
                                                        m.group(1)))))
    check(got_groups == want_groups,
          "① ETF_SHARE_GROUPS：五个指数单选（300/500/1000/创业板/科创50）"
          "及各自 ETF 清单（4/3/4/2/2 只）",
          str(got_groups))
    check('name="etf-share-index"' in js and "function switchEtfShareIndex(" in js
          and "function renderEtfShareNav(" in js
          and "function renderEtfShareTabs(" in js
          and 'idxEl.addEventListener("change"' in js
          and 'tabsEl.addEventListener("click"' in js,
          "① 指数单选用原生 radio（name=etf-share-index，同扫描周期样式），"
          "交互走容器事件委托（不带内联 onchange/onclick）")
    check(".etf-tabs" in css and ".etf-tab.active" in css,
          "① CSS：页签行样式 + 选中态")
    check(".etf-panel" in css and "#etf-share-chart" in css
          and ".etf-panel .etf-name" not in css,
          "① CSS：白底 ETF 面板 + 300px 画布，无红字基金名")
    check(".etf-indices" in css and ".etf-radio" in css
          and '.etf-radio input[type="radio"]' in css
          and ".etf-navrow" in css,
          "① CSS：标题栏指数单选（accent 红色）+ 页签行")

    check("[COMPONENT] EtfSharePanel" in js, "② 组件区块 EtfSharePanel 在位")
    for fn in ("loadEtfShareData", "renderEtfShareChart", "fmtEtfYi",
               "fmtEtfMillions", "fmtEtfAxisDate"):
        check(f"function {fn}(" in js, f"② 函数 {fn} 在位")
    check('fetch("/api/etf-share/read?code="' in js
          and "encodeURIComponent(reqCode)" in js
          and "reqCode !== _etfShareCode" in js,
          "② 取数走 /api/etf-share/read?code=<当前基金>，切基金后丢弃旧响应")
    switch_fn = _extract_fn(js, "switchEtfShareFund") or ""
    check("_etfShareCode" in switch_fn
          and "renderEtfShareTabs()" in switch_fn
          and "saveEtfShareSelection()" in switch_fn
          and "loadEtfShareData()" in switch_fn,
          "② switchEtfShareFund：切当前基金 + 重绘页签高亮 + 落 localStorage + 面板开着时重取")
    switch_idx = _extract_fn(js, "switchEtfShareIndex") or ""
    check("etfShareGroupByKey" in switch_idx
          and "_etfShareCode = g.funds[0].code" in switch_idx
          and "saveEtfShareSelection()" in switch_idx
          and "renderEtfShareNav()" in switch_idx
          and "loadEtfShareData()" in switch_idx,
          "② switchEtfShareIndex：切指数默认选该组第一只 + 落 localStorage + "
          "重建单选/页签 + 面板开着时重取")
    bind_fn = _extract_fn(js, "bindEtfShareNav") or ""
    check("etf-share-index" in bind_fn and "data-code" in bind_fn
          and "_etfShareNavBound" in bind_fn,
          "② bindEtfShareNav：radio change → switchEtfShareIndex；页签 click → switchEtfShareFund")
    check("window.switchEtfShareFund" not in js
          and "window.switchEtfShareIndex" not in js,
          "② 切指数/切基金不挂 window（不依赖 html 内联桥）")
    toggle = _extract_win_fn(js, "toggleEtfSharePanel") or ""
    check("btn.disabled" in toggle and "renderEtfShareNav()" in toggle,
          "② toggleEtfSharePanel 带灰化守卫，打开时先渲染指数单选与 ETF 页签")
    check("function saveEtfShareSelection(" in js
          and "function restoreEtfShareSelection(" in js
          and 'ETF_SHARE_STORE_INDEX = "etf_share_index"' in js
          and 'ETF_SHARE_STORE_CODE = "etf_share_code"' in js
          and "restoreEtfShareSelection()" in toggle
          and toggle.find("restoreEtfShareSelection()")
              < toggle.find("renderEtfShareNav()")
              < toggle.find("loadEtfShareData()"),
          "② 选择持久化：开关函数在位，打开面板时先恢复上次选择再渲染再取数")
    check(all(w in toggle for w in ("closeAmoPanel()", "closeMarginPanel()",
                                    "closePepbPanel()", "loadEtfShareData()")),
          "② 打开 ETF份额时关掉其余三块浮层（四者互斥）")
    close_fn = _extract_win_fn(js, "closeEtfSharePanel") or ""
    check("clearTimeout" in close_fn and "classList.remove" in close_fn,
          "② 关闭面板即停轮询并隐藏")
    for win, name in (("toggleAmoPanel", "Amo"), ("toggleMarginPanel", "Margin"),
                      ("togglePepbPanel", "Pepb")):
        body = _extract_win_fn(js, win) or ""
        check("closeEtfSharePanel" in body,
              f"② 打开 {name} 面板时同时关闭 ETF份额（互斥）")
    refresh = _extract_fn(js, "refreshOpenDataPanels") or ""
    check('"etf-share-panel"' in refresh and "loadEtfShareData()" in refresh,
          "② 切图后按需重取打开着的 ETF份额面板")
    sync_fn = _extract_fn(js, "syncDataBtnState") or ""
    check(sync_fn.count('"btn-etf-share"') == 1,
          "② syncDataBtnState 是 btn-etf-share 的唯一写入点（恰 1 次）")
    check("closeEtfSharePanel" in sync_fn,
          "② 按钮变灰时面板立即关闭")
    avail_fn = _extract_fn(js, "dataBtnAvailability") or ""
    check(avail_fn != "" and "symbol" not in avail_fn,
          "② 可用性判据仍不认标的（个股 / 指数 / ETF 一视同仁）")

    check('@router.get("/api/etf-share/read")' in api
          and "orch.call_etf_share" in api
          and "async def api_etf_share_read" in api,
          "③ REST 路由 /api/etf-share/read → orch.call_etf_share")
    check("from App.AppETFShare import call_etf_share" in orch
          and '"call_etf_share"' in orch,
          "③ AppOrch re-export call_etf_share")
    check("fund_etf_scale_sse" in core and "_fetch_sse_day" in core,
          "③ 上交所数据源走上交所每日披露（akshare fund_etf_scale_sse，单次回填全部上交所基金）")
    check("scsj_fund_jjgm" in core and "www.szse.cn" in core
          and "_fetch_sz_window" in core,
          "③ 深交所数据源走深交所基金规模历史接口（159919 分窗回补）")
    check("os.replace" in core and "_CACHE_VERSION" in core,
          "③ 日频缓存版本号 + 原子落盘")
    check("/api/etf-share/read" in snap,
          "③ 路由基线快照（phase3_routes.json）已登记新路由")
    check('"toggleEtfSharePanel"' in guards and '"closeEtfSharePanel"' in guards
          and '"switchEtfShareFund"' not in guards.split("WINDOW_INLINE_BRIDGES")[-1][:3000],
          "④ phase6 window API 面只登记 html 内联桥（开/关）；切指数/切基金走事件委托")


# ── 后端真行为（零网络：mock _fetch_one + 临时目录缓存）───────────────

_ORIG_FETCH_ONE = None
_ORIG_FETCH_SSE_DAY = None
_ORIG_FETCH_SZ_WINDOW = None


def _fresh_backend(cache_path):
    from App import AppETFShare as E
    global _ORIG_FETCH_ONE, _ORIG_FETCH_SSE_DAY, _ORIG_FETCH_SZ_WINDOW
    if _ORIG_FETCH_ONE is None:
        _ORIG_FETCH_ONE = E._fetch_one
    if _ORIG_FETCH_SSE_DAY is None:
        _ORIG_FETCH_SSE_DAY = E._fetch_sse_day
    if _ORIG_FETCH_SZ_WINDOW is None:
        _ORIG_FETCH_SZ_WINDOW = E._fetch_sz_window
    E._CACHE = None
    E._fetch_one = _ORIG_FETCH_ONE
    E._fetch_sse_day = _ORIG_FETCH_SSE_DAY
    E._fetch_sz_window = _ORIG_FETCH_SZ_WINDOW
    E._STATE["sh"] = E._new_state()
    E._STATE["sz"] = E._new_state()
    E._cache_file = lambda: cache_path
    return E


def _wait_idle(E, timeout=10.0, ex=None):
    t0 = time.time()
    while time.time() - t0 < timeout:
        with E._LOCK:
            if ex is None:
                if not E._STATE["sh"]["building"] and not E._STATE["sz"]["building"]:
                    return True
            elif not E._STATE[ex]["building"]:
                return True
        time.sleep(0.01)
    return False


def test_backend_build_and_cache():
    from App.AppErrors import DataFetchError  # noqa: F401 —— 确认依赖可导入
    tmpdir = tempfile.mkdtemp(prefix="etf_share_")
    cache_path = os.path.join(tmpdir, "etf_share_cache.json")
    try:
        E = _fresh_backend(cache_path)
        today = date.today()
        weekdays = E._weekdays(E._shift_years(today, 5).isoformat(), today.isoformat())
        holiday = today - timedelta(days=60)
        while holiday.weekday() >= 5:
            holiday -= timedelta(days=1)
        holiday_iso = holiday.isoformat()
        expected_iso = [d for d in weekdays if d != holiday_iso]
        # 防万一：60 天前必在窗口内
        check(holiday_iso in weekdays, "⑤ 样例节假日落在 5 年窗口内", holiday_iso)

        gate = threading.Event()
        calls = []

        def fake_day(ymd, codes):
            calls.append(ymd)
            gate.wait(10)
            if ymd == holiday_iso:
                return ymd, {}
            val = 100.0 + (date.fromisoformat(ymd).toordinal() % 500) / 10.0
            return ymd, {c: (round(val, 4), "沪深300ETF") for c in codes}

        E._fetch_sse_day = fake_day
        first = E.call_etf_share("510300", 5)
        check(first["building"] is True
              and first["progress"]["total"] == len(weekdays),
              "⑤ 首次调用立即返回 building=True 且给出回补总数",
              str(first["progress"]))
        check(first["dates"] == [] and first["shares"] == []
              and first["pending"] == 0,
              "⑤ 回补未开始时返回空序列（不阻塞请求）")
        gate.set()
        check(_wait_idle(E), "⑤ 后台回补在超时内结束")

        second = E.call_etf_share("510300", 5)
        check(second["building"] is False and second["pending"] == 0
              and second["progress"]["done"] == len(weekdays)
              and second["progress"]["total"] == len(weekdays),
              "⑤ 补齐后 building=False / pending=0 / progress 完成",
              str(second["progress"]))
        want_dates = [d.replace("-", "/") for d in expected_iso]
        check(second["dates"] == want_dates,
              "⑤ dates 为斜杠格式、升序、仅含披露日（节假日除外）",
              f"got={len(second['dates'])} want={len(want_dates)}")
        check(len(second["shares"]) == len(want_dates)
              and all(abs(s - round(s, 2)) < 1e-9 for s in second["shares"]),
              "⑤ shares 与 dates 等长且保留 2 位小数（亿份）")
        shares = second["shares"]
        stats = second["stats"]
        peak_i = max(range(len(shares)), key=lambda i: shares[i])
        check(stats["peak"] == shares[peak_i]
              and stats["peak_date"] == want_dates[peak_i]
              and stats["current"] == shares[-1]
              and stats["current_date"] == want_dates[-1]
              and stats["peak_ratio"] == round(shares[-1] / shares[peak_i] * 100.0, 2),
              "⑤ stats 峰值/当前/缩至峰值 与序列同源同口径", str(stats))
        check(second["name"] == "华泰柏瑞" and second["code"] == "510300",
              "⑤ 返回展示名（基金管理人）与代码")
        check(len(second["dates"]) == len(expected_iso)
              and len(calls) == len(weekdays),
              "⑤ 每个工作日恰好请求一次（含被判定无披露的节假日）",
              f"calls={len(calls)} weekdays={len(weekdays)}")

        # ⑥ 缓存落盘 + 二次调用零重复请求
        check(os.path.exists(cache_path), "⑥ 日频缓存文件已落盘")
        with open(cache_path, encoding="utf-8") as f:
            cached = json.load(f)
        check(cached.get("version") == 2
              and set(cached["funds"]["510300"]["series"]) == set(expected_iso)
              and set(cached["funds"]["510300"]["no_data"]) == {holiday_iso},
              "⑥ 缓存内容：series=披露日 / no_data=无披露日（版本号 2）")
        check(set(cached["funds"]) >= {"510300", "510330", "510310"}
              and set(cached["funds"]["510330"]["series"]) == set(expected_iso)
              and set(cached["funds"]["510310"]["series"]) == set(expected_iso),
              "⑥ 上交所一次请求同时回填 510300/510330/510310（同一份每日披露）",
              str(sorted(cached["funds"].keys())))
        n_calls = len(calls)
        third = E.call_etf_share("510300", 5)
        check(len(calls) == n_calls,
              "⑥ 二次调用不再请求任何老日期（零网络）", f"delta={len(calls) - n_calls}")
        check(third["dates"] == want_dates and third["building"] is False,
              "⑥ 二次调用直接命中缓存返回同一序列")
        r330 = E.call_etf_share("510330", 5)
        check(r330["building"] is False and len(calls) == n_calls
              and r330["dates"] == want_dates and r330["code"] == "510330",
              "⑥ 同属上交所的 510330 直接命中上一步共享回填的缓存（零新增请求）",
              f"delta={len(calls) - n_calls} dates={len(r330['dates'])}")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_recent_recheck():
    tmpdir = tempfile.mkdtemp(prefix="etf_share_")
    cache_path = os.path.join(tmpdir, "etf_share_cache.json")
    try:
        E = _fresh_backend(cache_path)
        calls = []

        def fake_none(ymd, codes):
            calls.append(ymd)
            return ymd, {}

        E._fetch_sse_day = fake_none
        r1 = E.call_etf_share("510300", 1)
        check(r1["building"] is True and r1["progress"]["total"] > 0,
              "⑦ 首次调用进入后台回补（全无披露场景）", str(r1["progress"]))
        check(_wait_idle(E), "⑦ 回补结束")
        n1 = len(calls)
        r2 = E.call_etf_share("510300", 1)
        check(r2["building"] is False and len(calls) == n1,
              "⑦ 近 7 天 no_data 在 120s 内不重查", f"delta={len(calls) - n1}")
        check(r2["dates"] == [] and r2["shares"] == [] and r2["pending"] == 0,
              "⑦ 全无数据且未到重查时间：空序列 + pending=0（不空转）",
              str(r2["pending"]))
        check("暂无 ETF 份额数据" not in json.dumps(r2, ensure_ascii=False),
              "⑦ 后端只给结构化字段（空态文案由前端渲染）")

        with E._LOCK:
            fund = E._CACHE["funds"]["510300"]
            recent = max(fund["no_data"])
            fund["no_data"][recent] = "2020-01-01 00:00:00"
        r3 = E.call_etf_share("510300", 1)
        check(r3["building"] is True and r3["progress"]["total"] == 1,
              "⑦ 超过 120s 的近期 no_data 触发自动重查（仅该日）",
              str(r3["progress"]))
        check(_wait_idle(E), "⑦ 重查结束")
        check(len(calls) == n1 + 1 and calls[-1] == recent,
              "⑦ 只重查了那一日", f"calls_delta={len(calls) - n1} last={calls[-1]}")
        with E._LOCK:
            ts = E._CACHE["funds"]["510300"]["no_data"][recent]
        check(ts[:10] == date.today().isoformat(),
              "⑦ 重查后时间戳刷新（重新进入 120s 静默期）", ts)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_same_day_written_gap_recheck():
    """⑳ T 日当天写入的 no_data 超过 7 天仍重查一次（缺口自愈）。

    背景：上交所份额 23:00 才更新当日数据，T 日白天查到的空会被写成 no_data；
    若之后超过 7 天才再打开面板，原逻辑把这类日期当节假日封存，留下永久缺口。
    修法：写入日期 == 该日期（ts[:10] == ymd）的 no_data 超过 7 天仍再重查一次；
    重查后时间戳刷新为当天，若仍为空即封存，不再重查。
    """
    tmpdir = tempfile.mkdtemp(prefix="etf_share_")
    cache_path = os.path.join(tmpdir, "etf_share_cache.json")
    try:
        E = _fresh_backend(cache_path)
        today = date.today()
        start_iso = E._shift_years(today, 1).isoformat()
        end_iso = today.isoformat()
        weekdays = E._weekdays(start_iso, end_iso)
        old_days = [d for d in weekdays
                    if (today - date.fromisoformat(d)).days > 8]
        gap_iso = old_days[-1]          # 8 天前（已超出 7 天窗口）的当天写入缺口
        confirmed = old_days[0]         # 更早的、之后写入的确认无披露日

        # ⑳a 纯函数判定
        check(E._needs_prefetch(gap_iso, {gap_iso: gap_iso + " 10:00:00"}, end_iso) is True,
              "⑳ 超过 7 天的「当天写入」no_data → 仍需重查（缺口自愈）")
        check(E._needs_prefetch(confirmed,
                                {confirmed: today.isoformat() + " 09:00:00"},
                                end_iso) is False,
              "⑳ 超过 7 天的「之后写入」no_data → 不再重查（确认无披露）")
        now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        check(E._needs_prefetch(end_iso, {end_iso: now_ts}, end_iso) is False,
              "⑳ 当日 no_data 在 120s 冷却内不重查（原行为不变）")

        # ⑳b 端到端：只补缺口日，不扫其它历史 no_data
        calls = []

        def fake_gap(ymd, codes):
            calls.append(ymd)
            if ymd == gap_iso:
                return ymd, {"510300": (700.0, "华泰柏瑞")}
            return ymd, {}

        E._fetch_sse_day = fake_gap
        series = {d: 500.0 for d in weekdays if d not in (gap_iso, confirmed)}
        with E._LOCK:
            fund = E._fund_locked("510300")
            fund["series"] = dict(series)
            fund["no_data"] = {
                gap_iso: gap_iso + " 10:00:00",                 # T 日写入
                confirmed: today.isoformat() + " 09:00:00",     # 之后写入
            }
        r = E.call_etf_share("510300", 1)
        check(r["building"] is True and r["progress"]["total"] == 1,
              "⑳ 缺口日触发后台回补，且只补这 1 日（不扫历史的已确认 no_data）",
              str(r["progress"]))
        check(_wait_idle(E), "⑳ 回补结束")
        check(calls == [gap_iso],
              "⑳ 网络请求只有缺口日 1 次", str(calls))
        with E._LOCK:
            fund = E._fund_locked("510300")
            got = fund["series"].get(gap_iso)
            left = fund["no_data"].get(gap_iso)
            confirmed_kept = confirmed in fund["no_data"]
        check(got == 700.0 and left is None,
              "⑳ 缺口日补上：进入 series、移出 no_data", f"got={got} left={left}")
        check(confirmed_kept, "⑳ 确认无披露日未被误删（仍在 no_data）")
        r2 = E.call_etf_share("510300", 1)
        check(r2["building"] is False and len(calls) == 1,
              "⑳ 补齐后再次调用零新增请求", f"calls={calls}")
        gfmt = gap_iso.replace("-", "/")
        gi = r2["dates"].index(gfmt) if gfmt in r2["dates"] else -1
        check(gi >= 0 and r2["shares"][gi] == 700.0,
              "⑳ 对外返回已含补上的缺口日及其份额", str(r2["stats"]))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    # ⑳c 重查仍为空（T 日恰为节假日）→ 刷新时间戳后封存，不再重查
    tmpdir = tempfile.mkdtemp(prefix="etf_share_")
    cache_path = os.path.join(tmpdir, "etf_share_cache.json")
    try:
        E = _fresh_backend(cache_path)
        today = date.today()
        start_iso = E._shift_years(today, 1).isoformat()
        end_iso = today.isoformat()
        weekdays = E._weekdays(start_iso, end_iso)
        hol_iso = [d for d in weekdays
                   if (today - date.fromisoformat(d)).days > 8][-1]
        calls = []

        def fake_empty(ymd, codes):
            calls.append(ymd)
            return ymd, {}

        E._fetch_sse_day = fake_empty
        with E._LOCK:
            fund = E._fund_locked("510300")
            fund["series"] = {d: 500.0 for d in weekdays if d != hol_iso}
            fund["no_data"] = {hol_iso: hol_iso + " 10:00:00"}
        r = E.call_etf_share("510300", 1)
        check(r["building"] is True and r["progress"]["total"] == 1,
              "⑳ 当天写入但实为节假日的 no_data 也重查一次", str(r["progress"]))
        check(_wait_idle(E), "⑳ 回补结束")
        with E._LOCK:
            ts = E._fund_locked("510300")["no_data"].get(hol_iso, "")
        check(ts[:10] == end_iso,
              "⑳ 重查仍空：时间戳刷新为当天（日期 > ymd）", ts)
        r2 = E.call_etf_share("510300", 1)
        check(r2["building"] is False and len(calls) == 1 and r2["pending"] == 0,
              "⑳ 刷新后不再进入重查分支（封存，无空转）",
              f"calls={calls} pending={r2['pending']}")
        check(E._needs_prefetch(hol_iso,
                                {hol_iso: ts}, end_iso) is False,
              "⑳ 封存后纯函数判定为不再重查")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_failure_path():
    from App.AppErrors import DataFetchError
    tmpdir = tempfile.mkdtemp(prefix="etf_share_")
    cache_path = os.path.join(tmpdir, "etf_share_cache.json")
    try:
        E = _fresh_backend(cache_path)
        calls = []

        def boom(ymd, codes):
            calls.append(ymd)
            raise DataFetchError("模拟上游失败")

        E._fetch_sse_day = boom
        r1 = E.call_etf_share("510300", 1)
        check(r1["building"] is True, "⑧ 首次调用仍进入后台回补")
        check(_wait_idle(E), "⑧ 回补结束（全部失败）")
        n_calls = len(calls)
        raised = None
        try:
            E.call_etf_share("510300", 1)
        except DataFetchError as exc:
            raised = str(exc)
        check(raised is not None and "模拟上游失败" in raised,
              "⑧ 全失败且无缓存 → 抛 DataFetchError（透传上游原因）", str(raised))
        check(len(calls) == n_calls,
              "⑧ 冷却期内不重复打上游", f"delta={len(calls) - n_calls}")
        with open(cache_path, encoding="utf-8") as f:
            cached = json.load(f)
        fund = cached["funds"]["510300"]
        check(fund["series"] == {} and fund["no_data"] == {},
              "⑧ 失败日期不写入 series / no_data（下次仍会重试）", str(fund)[:120])
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_bad_args():
    from App.AppErrors import BadRequestError
    tmpdir = tempfile.mkdtemp(prefix="etf_share_")
    cache_path = os.path.join(tmpdir, "etf_share_cache.json")
    try:
        E = _fresh_backend(cache_path)
        orig_day = E._fetch_sse_day
        orig_sz = E._fetch_sz_window

        def no_fetch(ymd, codes):
            raise AssertionError("不应发起请求")

        def no_sz(code, ws, we):
            raise AssertionError("不应发起请求")

        E._fetch_sse_day = no_fetch
        E._fetch_sz_window = no_sz
        cases = [("600000", 5, "非 ETF 代码（6 开头）"), ("51030", 5, "非 6 位"),
                 ("abcdef", 5, "非数字"), ("510300", 0, "years=0"),
                 ("510300", 11, "years=11")]
        for code, years, tag in cases:
            raised = None
            try:
                E.call_etf_share(code, years)
            except BadRequestError as exc:
                raised = str(exc)
            check(raised is not None, f"⑨ 参数校验：{tag} → BadRequestError", str(raised))
    finally:
        if "E" in locals():
            E._fetch_sse_day = orig_day
            E._fetch_sz_window = orig_sz
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_fetch_one_parsing():
    import pandas as pd
    from App.AppErrors import DataFetchError
    from App import AppETFShare as E

    orig = sys.modules.get("akshare")
    fake = types.ModuleType("akshare")
    sys.modules["akshare"] = fake
    try:
        seen_dates = []

        def fake_sse(date):
            seen_dates.append(date)
            return pd.DataFrame({
                "基金代码": ["510300", "510500"],
                "基金简称": ["300ETF", "500ETF"],
                "基金份额": [88829587700.0, 1.0e9],
            })

        fake.fund_etf_scale_sse = fake_sse
        got = E._fetch_one("510300", "2025-12-31")
        check(seen_dates == ["20251231"],
              "⑩ akshare 入参为紧凑格式 YYYYMMDD（ISO 日期必须转换，否则 STAT_DATE 非法返回空表）",
              str(seen_dates))
        check(got[0] == "2025-12-31" and abs(got[1] - 888.2959) < 1e-4
              and got[2] == "华泰柏瑞",
              "⑩ 命中：份→亿份换算（8882958.77 万份 → 888.2959 亿份）+ 展示名（管理人）",
              str(got))
        check(E._fetch_one("510999", "20251231")[1] is None,
              "⑩ 未命中该基金 → None（记 no_data）")

        # 代码列被 pandas 读成 float（列里混入 NaN 时常见）："510300.0" 也要归一命中
        def fake_sse_float(date):
            return pd.DataFrame({
                "基金代码": [510300.0, float("nan")],
                "基金简称": ["300ETF", "未知"],
                "基金份额": [88829587700.0, 1.0e9],
            })

        fake.fund_etf_scale_sse = fake_sse_float
        gf = E._fetch_one("510300", "20251231")
        check(gf[1] is not None and abs(gf[1] - 888.2959) < 1e-4,
              "⑩ 代码列 float 形态（510300.0）→ 归一化后仍命中（不因 .0 整日漏记）",
              str(gf))
        fake.fund_etf_scale_sse = fake_sse

        fake.fund_etf_scale_sse = lambda date: pd.DataFrame()
        check(E._fetch_one("510300", "20251231")[1] is None,
              "⑩ 空表 → None")

        def raise_key(date):
            raise KeyError("None of [Index(['序号', '基金代码'], dtype='str')] "
                           "are in the [columns]")
        fake.fund_etf_scale_sse = raise_key
        check(E._fetch_one("510300", "20251231")[1] is None,
              "⑩ 非交易日 KeyError(are in the [columns]) → 无披露而非失败")

        def raise_key2(date):
            raise KeyError("bogus")
        fake.fund_etf_scale_sse = raise_key2
        raised = None
        try:
            E._fetch_one("510300", "20251231")
        except DataFetchError as exc:
            raised = str(exc)
        check(raised is not None, "⑩ 其它 KeyError → DataFetchError", str(raised))

        def raise_net(date):
            raise RuntimeError("connection reset")
        fake.fund_etf_scale_sse = raise_net
        raised = None
        try:
            E._fetch_one("510300", "20251231")
        except DataFetchError as exc:
            raised = str(exc)
        check(raised is not None and "connection reset" in raised,
              "⑩ 网络异常 → DataFetchError", str(raised))
    finally:
        if orig is not None:
            sys.modules["akshare"] = orig
        else:
            sys.modules.pop("akshare", None)

    # 依赖缺失：akshare 不可导入 → DataFetchError
    orig = sys.modules.get("akshare")
    sys.modules["akshare"] = None
    try:
        raised = None
        try:
            E._fetch_one("510300", "20251231")
        except DataFetchError as exc:
            raised = str(exc)
        check(raised is not None, "⑩ akshare 缺失 → DataFetchError", str(raised))
    finally:
        if orig is not None:
            sys.modules["akshare"] = orig
        else:
            sys.modules.pop("akshare", None)


def test_cache_config():
    from App.AppConfig import app_config
    check(app_config.etf_share_cache_file
          == os.path.join(app_config.app_data_dir, "etf_share_cache.json"),
          "⑪ 缓存路径单一来源：AppConfig.etf_share_cache_file",
          app_config.etf_share_cache_file)
    from App import AppETFShare as E
    check(E._shift_years(date(2024, 2, 29), 4) == date(2020, 2, 29)
          and E._shift_years(date(2024, 2, 29), 5) == date(2019, 2, 28),
          "⑪ 五年窗口日期回退：闰日 → 2 月 28 日")
    esrc = read(os.path.join(REPO_ROOT, "App", "AppETFShare.py"))
    check("today = date.today()" in esrc
          and "start_iso = _shift_years(today, years).isoformat()" in esrc
          and "end_iso = today.isoformat()" in esrc,
          "⑪ 窗口为滚动近 N 年（终点=今天、起点=今天往前推 N 年），"
          "与副标题「近5年ETF流通份额变动趋势」一致")
    check(E._exchange_of("510300") == "sh" and E._exchange_of("159919") == "sz"
          and E._exchange_of("600000") is None,
          "⑪ 交易所判定：5 开头=上交所，1 开头=深交所，其它不支持")
    check(E._norm_code("510300.0") == "510300"
          and E._norm_code(" 159919 ") == "159919"
          and E._norm_code(510300) == "510300"
          and E._norm_code(None) == "000000",
          "⑪ _norm_code：去空白 / 去 float 尾巴 / 左补 6 位（两所解析共用）")
    check(tuple(E._SSE_CODES) == ("510300", "510330", "510310", "510500",
                                  "512500", "512100", "560010", "588000",
                                  "588080")
          and E._FUND_NAMES.get("159919") == "嘉实"
          and E._FUND_NAMES.get("510330") == "华夏"
          and E._FUND_NAMES.get("159915") == "易方达"
          and E._FUND_NAMES.get("159952") == "广发"
          and E._FUND_NAMES.get("588000") == "华夏"
          and len(E._FUND_NAMES) == 15,
          "⑪ API 展示名为基金管理人（华泰柏瑞/华夏/易方达/嘉实/南方/广发/富国，"
          "面板不展示红字、只留页签）"
          "⑪ 五组 15 只 ETF 登记表（上交所 9 只 + 深交所 6 只）",
          str(E._FUND_NAMES))


def test_cache_v1_migration():
    """v1 缓存（单基金、无 covered）升级读入：510300 序列与 no_data 不丢。"""
    tmpdir = tempfile.mkdtemp(prefix="etf_share_")
    cache_path = os.path.join(tmpdir, "etf_share_cache.json")
    try:
        v1 = {"version": 1, "funds": {"510300": {
            "name": "沪深300ETF",
            "series": {"2026-12-17": 607.22, "2026-12-16": 612.5},
            "no_data": {"2026-12-14": "2026-12-14 10:00:00"},
        }}}
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(v1, f)
        E = _fresh_backend(cache_path)
        with E._LOCK:
            fund = E._fund_locked("510300")
            ok = (fund["series"] == {"2026-12-17": 607.22, "2026-12-16": 612.5}
                  and fund["no_data"] == {"2026-12-14": "2026-12-14 10:00:00"}
                  and fund["covered"] == [] and fund["last_refresh_ts"] == 0.0
                  and E._CACHE["version"] == 2)
        check(ok, "⑮ v1 缓存迁移：510300 序列/no_data 保留，covered 默认空，版本升 2",
              str(fund)[:160])
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_szse_and_multifund():
    """深交所 159919：窗口解析/翻页、分窗回补、covered 幂等、尾部刷新、失败路径。"""
    from App.AppErrors import DataFetchError
    from App import AppETFShare as E

    # A. 解析 + 翻页（mock 网络层 _sz_request）
    pages = {
        "1": {"metadata": {"pagecount": "2", "recordcount": "3"},
              "data": [
                  {"size_date": "2026-06-18", "fund_code": "159919",
                   "security_short_name": "沪深300ETF嘉实",
                   "current_size": "2,133,831.66"},
                  {"size_date": "2026-06-17", "fund_code": "510300",
                   "security_short_name": "别的基金", "current_size": "999"},
              ]},
        "2": {"metadata": {"pagecount": "2", "recordcount": "3"},
              "data": [
                  {"size_date": "2026-06-16", "fund_code": "159919",
                   "security_short_name": "沪深300ETF嘉实",
                   "current_size": "2,100,000.00"},
              ]},
    }
    seen_params = []
    orig_req = E._sz_request

    def fake_req(params):
        seen_params.append(dict(params))
        return pages[params["PAGENO"]]

    E._sz_request = fake_req
    try:
        rows = E._fetch_sz_window("159919", "2026-06-01", "2026-06-30")
    finally:
        E._sz_request = orig_req
    check(rows == [("2026-06-16", 210.0, "嘉实"),
                   ("2026-06-18", 213.3832, "嘉实")],
          "⑮ 深交所窗口解析：万份→亿份、升序、过滤非本基金、按 pagecount 翻页",
          str(rows))
    check(len(seen_params) == 2
          and all(p["CATALOGID"] == "scsj_fund_jjgm" and p["jjlb"] == "ETF"
                  and p["txtDm"] == "159919" and p["txtStart"] == "2026-06-01"
                  and p["txtEnd"] == "2026-06-30" for p in seen_params)
          and [p["PAGENO"] for p in seen_params] == ["1", "2"],
          "⑮ 深交所请求参数：CATALOGID=scsj_fund_jjgm / jjlb=ETF / txtDm / 区间 / PAGENO",
          str(seen_params))

    # A2. HTTPS 通道被对端断开（本机到 szse.cn:443 的 TLS 重协商重置）→ 自动降级 HTTP
    import requests as _rq
    seen_urls = []

    class _Resp:
        def __init__(self, payload):
            self._p = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._p

    def fake_get(url, params=None, headers=None, timeout=None):
        seen_urls.append((url, (headers or {}).get("Referer", "")))
        if url.startswith("https://"):
            raise _rq.exceptions.ConnectionError(
                "Remote end closed connection without response")
        return _Resp([{"metadata": {"pagecount": "1", "recordcount": "1"},
                       "data": [{"size_date": "2026-12-17", "fund_code": "159919",
                                 "security_short_name": "沪深300ETF嘉实",
                                 "current_size": "2,133,831.66"}]}])

    orig_get = _rq.get
    _rq.get = fake_get
    try:
        table = E._sz_request({"SHOWTYPE": "JSON", "CATALOGID": "scsj_fund_jjgm"})
        ok_fb, err_fb = bool(table.get("data")), None
    except Exception as exc:
        ok_fb, err_fb = False, str(exc)
    finally:
        _rq.get = orig_get
    schemes = [u.split("://", 1)[0] for u, _ in seen_urls]
    ref_ok = all(r.startswith(s + "://")
                 for (u, r), s in zip(seen_urls, ("https", "http")))
    check(ok_fb and schemes == ["https", "http"] and ref_ok
          and E._SZ_URL.startswith("https://")
          and E._SZ_URL_HTTP.startswith("http://"),
          "⑮ HTTPS 被断开时自动降级 HTTP 重试（Referer 随协议切换）",
          f"seen={seen_urls} err={err_fb}")

    # 两条通道都失败 → DataFetchError 同时带两侧原因（供状态行展示）
    seen_urls.clear()

    def dead_get(url, params=None, headers=None, timeout=None):
        seen_urls.append((url, (headers or {}).get("Referer", "")))
        raise _rq.exceptions.ConnectionError(
            "Remote end closed connection without response")

    _rq.get = dead_get
    try:
        dead_err = None
        try:
            E._sz_request({"SHOWTYPE": "JSON"})
        except DataFetchError as exc:
            dead_err = str(exc)
    finally:
        _rq.get = orig_get
    check(dead_err is not None and "https 通道" in dead_err
          and "http 通道" in dead_err
          and len(seen_urls) == 2,
          "⑮ 两条通道都失败 → DataFetchError 带通道各自原因", str(dead_err))

    # B. 分窗回补 + covered 幂等 + 尾部刷新（mock _fetch_sz_window）
    tmpdir = tempfile.mkdtemp(prefix="etf_share_sz_")
    cache_path = os.path.join(tmpdir, "etf_share_cache.json")
    try:
        E2 = _fresh_backend(cache_path)
        today = date.today()
        start = E2._shift_years(today, 1).isoformat()
        end = today.isoformat()
        calls = []

        def fake_sz(code, ws, we):
            calls.append((code, ws, we))
            out = []
            for d in E2._weekdays(ws, we):
                if d == end:      # 模拟今天尚未披露
                    continue
                out.append((d, round(200.0 + date.fromisoformat(d).toordinal() % 100 + 0.5, 4),
                            "141592"))
            return out

        E2._fetch_sz_window = fake_sz
        r1 = E2.call_etf_share("159919", 1)
        check(r1["building"] is True and r1["progress"]["total"] >= 2
              and r1["code"] == "159919",
              "⑮ 深交所首次调用进入后台分窗回补（不阻塞请求）", str(r1["progress"]))
        check(_wait_idle(E2, ex="sz"), "⑮ 深交所回补结束")
        spans = [(date.fromisoformat(we) - date.fromisoformat(ws)).days + 1
                 for _, ws, we in calls]
        check(all(s <= E2._SZ_WINDOW_DAYS for s in spans)
              and spans[0] == E2._SZ_WINDOW_DAYS,
              "⑮ 深交所按 ≤180 天切窗（单次跨度上限约 6 个月）", str(spans))

        exp = sorted({d for _, ws, we in calls
                      for d in E2._weekdays(ws, we) if d != end})
        n_calls = len(calls)
        r2 = E2.call_etf_share("159919", 1)
        check(r2["building"] is False and r2["pending"] == 0
              and r2["dates"] == [d.replace("-", "/") for d in exp]
              and r2["code"] == "159919" and r2["name"] == "嘉实",
              "⑮ 深交所回补完成：dates 升序全量、pending=0、展示名走登记表（管理人）",
              f"dates={len(r2['dates'])}/{len(exp)} name={r2['name']}")
        check(len(calls) == n_calls,
              "⑮ 回补后二次调用零请求（covered 覆盖整窗，刷新未到期）",
              f"delta={len(calls) - n_calls}")
        with E2._LOCK:
            fund = E2._CACHE["funds"]["159919"]
            covered = [list(x) for x in fund["covered"]]
            refresh_ok = float(fund["last_refresh_ts"]) > 0
        check(covered == [[start, end]] and refresh_ok,
              "⑮ covered 合并为整段 [start, end]，尾部刷新时间戳已记", str(covered))

        with E2._LOCK:
            E2._CACHE["funds"]["159919"]["last_refresh_ts"] = 0.0
        r3 = E2.call_etf_share("159919", 1)
        check(r3["building"] is True and r3["progress"]["total"] == 1
              and _wait_idle(E2, ex="sz"),
              "⑮ 尾部刷新到期：只补 1 个近端窗口", str(r3["progress"]))
        ws, we = calls[-1][1], calls[-1][2]
        span = (date.fromisoformat(we) - date.fromisoformat(ws)).days + 1
        check(span == E2._SZ_REFRESH_DAYS and we == end,
              "⑮ 尾部刷新窗口 = 近 14 天", f"{ws}~{we} span={span}")
        r4 = E2.call_etf_share("159919", 1)
        check(r4["building"] is False and len(calls) == n_calls + 1,
              "⑮ 刷新完成后立即再查不再请求", f"delta={len(calls) - n_calls}")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    # C. 全失败路径：不写 covered / series、透传 DataFetchError、冷却不重打
    tmpdir2 = tempfile.mkdtemp(prefix="etf_share_sz_")
    try:
        E3 = _fresh_backend(os.path.join(tmpdir2, "etf_share_cache.json"))
        boom_calls = []

        def boom_sz(code, ws, we):
            boom_calls.append((ws, we))
            raise DataFetchError("模拟深交所失败")

        E3._fetch_sz_window = boom_sz
        r = E3.call_etf_share("159919", 1)
        check(r["building"] is True, "⑮ 深交所失败首调仍进入后台回补")
        check(_wait_idle(E3, ex="sz"), "⑮ 深交所失败回补结束")
        n_boom = len(boom_calls)
        raised = None
        try:
            E3.call_etf_share("159919", 1)
        except DataFetchError as exc:
            raised = str(exc)
        check(raised is not None and "模拟深交所失败" in raised,
              "⑮ 深交所全失败且无缓存 → DataFetchError（透传原因）", str(raised))
        check(len(boom_calls) == n_boom, "⑮ 深交所冷却期内不重打")
        with E3._LOCK:
            fund = E3._CACHE["funds"]["159919"]
            ok = (fund["covered"] == [] and fund["series"] == {}
                  and fund["last_refresh_ts"] == 0.0)
        check(ok, "⑮ 深交所失败窗口不写入 covered / series（下次仍会重试）",
              str(fund)[:120])
    finally:
        shutil.rmtree(tmpdir2, ignore_errors=True)

    # D. 部分窗失败（网络抖动 / 对端断开）：缺口留 pending、原因走 last_error；
    #    冷却后下一轮只补失败窗，补齐即恢复 pending=0 / last_error=None。
    tmpdir3 = tempfile.mkdtemp(prefix="etf_share_sz_")
    try:
        E4 = _fresh_backend(os.path.join(tmpdir3, "etf_share_cache.json"))
        today = date.today()
        start = E4._shift_years(today, 1).isoformat()
        end = today.isoformat()
        plan = E4._sz_plan_windows(start, end, {"covered": [], "last_refresh_ts": 0.0},
                                   time.time())
        bad_ws, bad_we = ((plan[1][0], plan[1][1]) if len(plan) > 1
                          else (plan[0][0], plan[0][1]))
        win_calls = []
        fail = {"left": 1}

        def half_sz(code, ws, we):
            win_calls.append((ws, we))
            if ws == bad_ws and fail["left"] > 0:
                fail["left"] -= 1
                raise DataFetchError(
                    "深交所 ETF 份额请求失败（https 通道 ConnectionError: "
                    "Remote end closed connection without response）")
            return [(d, 250.0, "沪深300ETF嘉实") for d in E4._weekdays(ws, we)]

        E4._fetch_sz_window = half_sz
        E4.call_etf_share("159919", 1)
        check(_wait_idle(E4, ex="sz"), "⑮ 部分失败：后台回补结束")
        with E4._LOCK:
            cov = [list(x) for x in E4._CACHE["funds"]["159919"]["covered"]]
        unc = E4._uncovered_ranges(start, end, cov)
        miss_days = sum(len(E4._weekdays(s, e)) for s, e in unc)
        r = E4.call_etf_share("159919", 1)
        check(r["building"] is False and r["pending"] == miss_days
              and r["pending"] > 0 and len(r["dates"]) > 0
              and isinstance(r.get("last_error"), str)
              and "Remote end closed connection" in r["last_error"],
              "⑮ 部分窗失败：pending=缺口工作日数、last_error 透出原因、已有数据照常返回",
              f"pending={r['pending']}(want {miss_days}) "
              f"err={str(r.get('last_error'))[:80]}")
        with E4._LOCK:
            E4._STATE["sz"]["last_fail_ts"] = 0.0
        n_before = len(win_calls)
        r2 = E4.call_etf_share("159919", 1)
        check(r2["building"] is True and _wait_idle(E4, ex="sz"),
              "⑮ 冷却后自动重试缺口窗")
        retried = win_calls[n_before:]
        in_gap = all(any(u0 <= ws and we <= u1 for u0, u1 in unc)
                     for ws, we in retried)
        r3 = E4.call_etf_share("159919", 1)
        check(len(retried) >= 1 and in_gap
              and r3["pending"] == 0 and r3["last_error"] is None,
              "⑮ 重试只重打未覆盖区间；补齐后 pending=0、last_error=None",
              f"retried={retried} unc={unc} pending={r3['pending']} "
              f"err={r3['last_error']}")
    finally:
        shutil.rmtree(tmpdir3, ignore_errors=True)


def test_sz_empty_window_policy():
    """⑰ 深交所空窗（recordcount=0）策略：业务信封 + 上市前/纯周末才记 covered。"""
    import requests as _rq
    from App.AppErrors import DataFetchError
    from App import AppETFShare as E

    class _Resp:
        def __init__(self, payload):
            self._p = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._p

    orig_get = _rq.get
    try:
        # A. 业务信封缺字段（限流 / 抖动的「合法 JSON 空壳」）→ 判通道异常，不当空窗
        shells = [
            ("缺 recordcount", [{"metadata": {"pagecount": "1"}, "data": []}]),
            ("缺 data 列表", [{"metadata": {"pagecount": "0", "recordcount": "0"}}]),
            ("recordcount 非数", [{"metadata": {"pagecount": "1", "recordcount": "x"},
                                   "data": []}]),
        ]
        for tag, payload in shells:
            _rq.get = lambda url, params=None, headers=None, timeout=None, p=payload: _Resp(p)
            err = None
            try:
                E._sz_request({"SHOWTYPE": "JSON", "CATALOGID": "scsj_fund_jjgm"})
            except DataFetchError as exc:
                err = str(exc)
            check(err is not None and "结构异常" in err
                  and "https 通道" in err and "http 通道" in err,
                  f"⑰ 深交所业务信封校验：{tag} → 判通道异常（不当空窗 / 不写 covered）",
                  str(err)[:140])
        # 合法空信封（recordcount=0 + data=[]）仍放行
        _rq.get = lambda url, params=None, headers=None, timeout=None: _Resp(
            [{"metadata": {"pagecount": "0", "recordcount": "0"}, "data": []}])
        kept = E._sz_request({"SHOWTYPE": "JSON"})
        check(kept.get("metadata", {}).get("recordcount") == "0"
              and kept.get("data") == [],
              "⑰ 深交所业务信封校验：合法空信封（recordcount=0 + data=[]）放行")
    finally:
        _rq.get = orig_get

    # B. recordcount>0 却解析不出本基金任何一行 → DataFetchError（不返回空窗）
    if _ORIG_FETCH_SZ_WINDOW is not None:
        E._fetch_sz_window = _ORIG_FETCH_SZ_WINDOW   # 前组用例可能留下 mock
    orig_req = E._sz_request
    E._sz_request = lambda params: {
        "metadata": {"pagecount": "1", "recordcount": "2"},
        "data": [{"size_date": "2026-06-18", "fund_code": "510300",
                  "security_short_name": "别的基金", "current_size": "999"}]}
    raised = None
    try:
        E._fetch_sz_window("159919", "2026-06-01", "2026-06-30")
    except DataFetchError as exc:
        raised = str(exc)
    finally:
        E._sz_request = orig_req
    check(raised is not None and "recordcount=2" in raised and "解析 0 行" in raised,
          "⑰ recordcount>0 但解析 0 行 → DataFetchError（不返回空窗）", str(raised))

    # C. 空窗合法性判据（纯函数）：纯周末 / 上市前才算合法空
    check(E._sz_empty_window_legit({"series": {}}, "2026-12-12", "2026-12-13") is True
          and E._sz_empty_window_legit({"series": {"2026-01-05": 1.0}},
                                       "2026-12-05", "2026-12-06") is True
          and E._sz_empty_window_legit({"series": {"2026-07-01": 1.0}},
                                       "2026-01-05", "2026-06-30") is True
          and E._sz_empty_window_legit({"series": {}}, "2026-12-14", "2026-12-18") is False
          and E._sz_empty_window_legit({"series": {"2026-01-05": 1.0}},
                                       "2026-01-01", "2026-06-30") is False,
          "⑰ 空窗合法性：纯周末 / 整体早于首个数据日（上市前）→ 合法；"
          "基金已有更早数据 → 不合法")

    # D. 回补路径：中段窗空响应 → 不写 covered、pending>0、原因落 last_error；
    #    冷却后重试补齐 → pending=0、last_error=None
    tmpdir = tempfile.mkdtemp(prefix="etf_share_sz_empty_")
    try:
        E2 = _fresh_backend(os.path.join(tmpdir, "etf_share_cache.json"))
        today = date.today()
        start = E2._shift_years(today, 1).isoformat()
        end = today.isoformat()
        # 预置一条更早的数据（模拟基金早已上市）：空窗不能按「上市前」蒙混过关
        with E2._LOCK:
            E2._fund_locked("159919")["series"][start] = 100.0
        plan = E2._sz_plan_windows(start, end, {"covered": [], "last_refresh_ts": 0.0},
                                   time.time())
        check(len(plan) >= 3, "⑰ 1 年窗口切成多窗（用于构造中段空窗场景）", str(plan))
        hole = plan[1]
        calls = []
        hole_on = {"on": True}

        def hole_sz(code, ws, we):
            calls.append((ws, we))
            if ws == hole[0] and we == hole[1] and hole_on["on"]:
                return []       # 上游 recordcount=0 的空窗
            return [(d, 250.0, "嘉实") for d in E2._weekdays(ws, we)]

        E2._fetch_sz_window = hole_sz
        E2.call_etf_share("159919", 1)
        check(_wait_idle(E2, ex="sz"), "⑰ 空窗回补结束")
        with E2._LOCK:
            cov = [list(x) for x in E2._CACHE["funds"]["159919"]["covered"]]
        unc = E2._uncovered_ranges(start, end, cov)
        hole_unc = any(s <= hole[0] <= e for s, e in unc)
        miss_days = sum(len(E2._weekdays(s, e)) for s, e in unc)
        r = E2.call_etf_share("159919", 1)
        check(r["building"] is False and hole_unc and r["pending"] == miss_days
              and r["pending"] > 0
              and isinstance(r.get("last_error"), str)
              and "0 条记录" in r["last_error"]
              and len(r["dates"]) > 0,
              "⑰ 中段窗空响应：不写 covered（缺口留 pending）+ last_error 透出「0 条记录」，"
              "其余窗数据照常返回",
              f"cov={cov} pend={r['pending']}(want {miss_days}) "
              f"err={str(r.get('last_error'))[:90]}")
        with E2._LOCK:
            E2._STATE["sz"]["last_fail_ts"] = 0.0
        hole_on["on"] = False   # 重试时上游给出正常记录
        n0 = len(calls)
        r2 = E2.call_etf_share("159919", 1)
        check(r2["building"] is True and _wait_idle(E2, ex="sz"),
              "⑰ 冷却后自动重试空窗")
        retried = calls[n0:]
        r3 = E2.call_etf_share("159919", 1)
        check(len(retried) >= 1
              and all(any(u0 <= ws and we <= u1 for u0, u1 in unc)
                      for ws, we in retried)
              and r3["pending"] == 0 and r3["last_error"] is None,
              "⑰ 重试只重打未覆盖空窗；补齐后 pending=0、last_error=None",
              f"retried={retried[:3]} pending={r3['pending']} err={r3['last_error']}")

        # E. 上市前空窗（窗口整体早于基金首个数据日）→ 记 covered（合法空）
        tmpdir2 = tempfile.mkdtemp(prefix="etf_share_sz_pre_")
        try:
            E3 = _fresh_backend(os.path.join(tmpdir2, "etf_share_cache.json"))
            first_iso = (today + timedelta(days=400)).isoformat()
            with E3._LOCK:
                E3._fund_locked("159920")["series"][first_iso] = 100.0
            E3._fetch_sz_window = lambda code, ws, we: []
            r4 = E3.call_etf_share("159920", 1)
            check(r4["building"] is True and _wait_idle(E3, ex="sz"),
                  "⑰ 上市前区间回补结束")
            r5 = E3.call_etf_share("159920", 1)
            check(r5["building"] is False and r5["pending"] == 0
                  and r5["last_error"] is None,
                  "⑰ 上市前空窗（窗尾 < 首个数据日）→ 记 covered，pending=0 不再重试",
                  f"pending={r5['pending']} err={r5['last_error']}")
        finally:
            shutil.rmtree(tmpdir2, ignore_errors=True)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ── 前端真渲染（node）───────────────────────────────────────────────

RENDER_HARNESS = r"""
var rec = {texts: [], placed: [], fills: 0, strokes: 0, arcs: 0, rects: 0};
var ctx = {
    clearRect: function(){}, fillRect: function(){rec.rects++;}, beginPath: function(){},
    moveTo: function(){}, lineTo: function(){}, closePath: function(){},
    arc: function(){rec.arcs++;}, stroke: function(){rec.strokes++;},
    fill: function(){rec.fills++;}, setLineDash: function(){},
    createLinearGradient: function(){return {addColorStop: function(){}};},
    measureText: function(t){ return {width: String(t).length * 7}; },
    fillText: function(t, x, y){ rec.texts.push(String(t));
        rec.placed.push([String(t), Math.round(x * 100) / 100,
                         Math.round(y * 100) / 100, String(this.textAlign || "")]); }
};
function mk(id){
    return { id: id, textContent: "", style: {}, width: 660, height: 300,
        classList: { _s: {},
            add: function(k){ this._s[k] = true; },
            remove: function(k){ delete this._s[k]; },
            toggle: function(k, f){ if (f === undefined) f = !this._s[k];
                if (f) this._s[k] = true; else delete this._s[k]; },
            contains: function(k){ return !!this._s[k]; } },
        getContext: function(){ return ctx; } };
}
var ids = ["etf-share-chart", "etf-share-empty",
           "etf-share-status", "etf-share-current", "etf-share-peak",
           "etf-share-shrink"];
var els = {};
ids.forEach(function(i){ els[i] = mk(i); });
var document = { getElementById: function(id){ return els[id] || null; } };
%FUNCS%
var DATA = %DATA%;
renderEtfShareChart(DATA);
var out = {
    current: els["etf-share-current"].textContent,
    peak: els["etf-share-peak"].textContent,
    shrink: els["etf-share-shrink"].textContent,
    empty: els["etf-share-empty"].textContent,
    emptyDisplay: els["etf-share-empty"].style.display,
    status: els["etf-share-status"].textContent,
    statusDisplay: els["etf-share-status"].style.display,
    texts: rec.texts.slice(), placed: rec.placed.slice(),
    strokes: rec.strokes, fills: rec.fills,
    arcs: rec.arcs, rects: rec.rects
};
var EMPTY = {code: "510300", name: DATA.name, dates: [], shares: [],
             stats: {}, building: false, progress: {done: 0, total: 0}, pending: 0};
rec.texts = []; rec.strokes = 0; rec.fills = 0; rec.arcs = 0; rec.rects = 0;
els["etf-share-empty"].style.display = "none";
els["etf-share-status"].style.display = "none";
renderEtfShareChart(EMPTY);
out.empty2 = els["etf-share-empty"].textContent;
out.empty2Display = els["etf-share-empty"].style.display;
out.empty2Strokes = rec.strokes;
var BUILDING0 = {code: "510300", name: "华泰柏瑞", dates: [], shares: [],
                 stats: {peak: null, current: null, peak_ratio: null},
                 building: true, progress: {done: 12, total: 1215}, pending: 0};
rec.texts = []; els["etf-share-empty"].style.display = "none";
renderEtfShareChart(BUILDING0);
out.building0 = els["etf-share-empty"].textContent;
out.building0Status = els["etf-share-status"].textContent;
var BUILDING1 = Object.assign({}, DATA, {building: true,
                 progress: {done: 600, total: 1215}, pending: 0});
rec.texts = []; rec.strokes = 0;
renderEtfShareChart(BUILDING1);
out.building1Status = els["etf-share-status"].textContent;
out.building1Strokes = rec.strokes;
// 有缺口待重试：状态行带 pending 数 + 最近失败原因（过长截断）
var PENDING = Object.assign({}, DATA, {building: false, pending: 385,
    last_error: "深交所 ETF 份额请求失败（https 通道 ConnectionError: HTTPSConnectionPool(host='www.szse.cn', port=443): Max retries exceeded with url /api/report/ShowReport/data (Remote end closed connection without response)）"});
renderEtfShareChart(PENDING);
out.pendingStatus = els["etf-share-status"].textContent;
out.pendingDisplay = els["etf-share-status"].style.display;
var PENDING_NOERR = Object.assign({}, PENDING, {last_error: null});
renderEtfShareChart(PENDING_NOERR);
out.pendingNoErr = els["etf-share-status"].textContent;
// 峰值落在最后一点：标签应翻到点左侧（右对齐），避免被画布右边界裁掉
rec.texts = []; rec.placed = []; rec.arcs = 0;
var DATA2 = Object.assign({}, DATA, {shares: DATA.shares.slice()});
DATA2.shares[DATA2.shares.length - 1] = 1500.0;
renderEtfShareChart(DATA2);
out.peak2Texts = rec.texts.slice();
out.peak2Placed = rec.placed.filter(function(r){ return String(r[0]).indexOf("峰值") === 0; });
out.peak2Arcs = rec.arcs;
console.log(JSON.stringify(out));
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
    tmpdir = tempfile.mkdtemp(prefix="etf_share_panel_")
    jf = os.path.join(tmpdir, "harness.js")
    try:
        with open(jf, "w", encoding="utf-8") as f:
            f.write(code)
        proc = subprocess.run([node, jf], capture_output=True, text=True,
                              timeout=60)
        if proc.returncode != 0:
            return None, (proc.stderr or proc.stdout)[:300]
        return json.loads(proc.stdout.strip().splitlines()[-1]), None
    except Exception as exc:
        return None, str(exc)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_real_render():
    dates = ["2021/12/20", "2022/06/24", "2022/12/21", "2023/06/27",
             "2023/12/22", "2024/06/28", "2024/12/26", "2025/07/02",
             "2025/12/29", "2026/12/17"]
    shares = [105.33, 200.5, 180.0, 300.25, 450.8, 700.4, 888.3,
              850.0, 750.6, 607.22]
    ratio = round(607.22 / 888.3 * 100.0, 2)
    dirty = {
        "code": "510300", "name": "华泰柏瑞",
        "dates": dates, "shares": shares,
        "stats": {"peak": 888.3, "peak_date": "2024/12/26",
                  "current": 607.22, "current_date": "2026/12/17",
                  "peak_ratio": ratio},
        "building": False, "progress": {"done": 0, "total": 0}, "pending": 0,
        "balances": [999999], "RZYE": 777777,
        "amounts": [888888], "financing_balance": 666666,
    }
    out, err = _run_node(RENDER_HARNESS,
                         ("fmtEtfYi", "fmtEtfMillions", "fmtEtfAxisDate",
                          "renderEtfShareChart"),
                         dirty)
    if err:
        check(False, "⑫ node 真渲染 harness 执行失败", err)
        return
    check(out["peak"] == "888.30 亿份" and out["current"] == "607.22 亿份",
          "⑫ 峰值/当前份额按亿份显示", f"{out['peak']} / {out['current']}")
    check(out["shrink"] == f"{ratio}%", "⑫ 缩至峰值占比与 stats 同源", out["shrink"])
    texts = out["texts"]
    check(texts.count("百万份") == 2,
          "⑫ 左右纵轴均标注「百万份」（Wind 同款）", str(texts[:10]))
    check("100,000" in texts and texts.count("0") >= 2
          and "20,000" in texts and "80,000" in texts,
          "⑫ 纵轴刻度从 0 起、千分位、约 5 格（888.3 亿份 → 顶格 100,000 百万份）",
          str(texts))
    date_labels = [t for t in texts if re.match(r"^\d{2}-\d{2}-\d{2}$", t)]
    check(len(date_labels) == 8 and date_labels[0] == "21-12-20"
          and date_labels[-1] == "26-12-17" and "22-06-24" in date_labels,
          "⑫ 日期轴 8 个等距标签、YY-MM-DD 格式",
          str(date_labels))
    check("流通份额" in texts, "⑫ 图例「流通份额」在位")
    check(out["strokes"] >= 1 and out["fills"] >= 1 and out["arcs"] == 2,
          "⑫ 画布画出面积 + 折线 + 图例圆点 + 峰值圆点",
          f"strokes={out['strokes']} fills={out['fills']} arcs={out['arcs']}")
    # 峰值标记：与两融余额同款（圆点 + 「峰值 <值>」文字），点位在峰值日期上；
    # 峰值在中段时文字在点右侧（左对齐）；落在最右点时翻到左侧（右对齐）不裁字。
    peak_label = "峰值 888.30 亿份"
    placed_peak = [r for r in out["placed"] if r[0] == peak_label]
    check(peak_label in texts and len(placed_peak) == 1
          and placed_peak[0][3] == "left"
          and 420 <= placed_peak[0][1] <= 440
          and 44 <= placed_peak[0][2] <= 54,
          "⑫ 峰值标在图中：峰值日期处画圆点 + 「峰值 888.30 亿份」文字（点右侧）",
          str(placed_peak))
    placed2 = out["peak2Placed"]
    check(len(placed2) == 1 and placed2[0][0] == "峰值 1500.00 亿份"
          and placed2[0][3] == "right"
          and 580 <= placed2[0][1] <= 595 and placed2[0][1] < 598
          and out["peak2Arcs"] == 2,
          "⑫ 峰值在序列最右端：文字翻到点左侧（右对齐），不被画布裁掉",
          str(placed2))
    joined = " ".join([out["peak"], out["current"], out["shrink"],
                       out["empty"], out["status"]] + texts)
    check(all(w not in joined for w in ("999999", "888888", "777777",
                                        "666666", "balances", "RZYE",
                                        "amounts", "financing_balance",
                                        "华泰柏瑞")),
          "⑫ 脏字段（其它面板数据）与展示名一个都不上屏", joined[:160])
    check(out["empty2"] == "暂无 ETF 份额数据"
          and out["empty2Display"] == "block" and out["empty2Strokes"] == 0,
          "⑬ 空序列 → 空态文案且不画曲线", str(out["empty2"]))
    check("正在回补近 5 年日频流通份额" in out["building0"]
          and "12 / 1215" in out["building0"]
          and "12 / 1215" in out["building0Status"]
          and "回补历史日频份额" in out["building0Status"],
          "⑬ 回补中（无数据）：空态与状态行均显示回补进度",
          f"{out['building0']} | {out['building0Status']}")
    check("600 / 1215" in out["building1Status"]
          and out["building1Strokes"] >= 1,
          "⑬ 回补中（已有部分数据）：曲线照画 + 状态行显示进度",
          out["building1Status"])
    check(out["pendingStatus"].startswith("仍有 385 个工作日未补齐，稍后自动重试")
          and "（最近失败：" in out["pendingStatus"]
          and "ConnectionError" in out["pendingStatus"]
          and "…）" in out["pendingStatus"]
          and out["pendingDisplay"] == "block",
          "⑬ 缺口待重试：状态行显示缺口数 + 最近失败原因（超长截断）",
          out["pendingStatus"])
    check(out["pendingNoErr"] == "仍有 385 个工作日未补齐，稍后自动重试",
          "⑬ 无 last_error 时状态行回退为纯缺口文案", out["pendingNoErr"])


AVAIL_HARNESS = r"""
var SC = %SCENARIOS%;
function mkBtn(id){ return {id: id, disabled: false, title: "", style: {}}; }
var els = {
    "btn-scan": mkBtn("btn-scan"), "btn-amo": mkBtn("btn-amo"),
    "btn-margin": mkBtn("btn-margin"), "btn-etf-share": mkBtn("btn-etf-share")
};
var document = { getElementById: function(id){ return els[id] || null; } };
var chartData = null, currentFreq = null, _scanRunning = false;
var closedEtf = 0;
function closeAmoPanel(){}
function closeMarginPanel(){}
function closeEtfSharePanel(){ closedEtf++; }
%FUNCS%
var out = [];
SC.forEach(function(s){
    chartData = s.chartData; currentFreq = s.freq; _scanRunning = false;
    els["btn-etf-share"].disabled = false;
    els["btn-etf-share"].title = "";
    els["btn-etf-share"].style.display = "";
    closedEtf = 0;
    syncDataBtnState(s.futures);
    out.push({tag: s.tag, disabled: els["btn-etf-share"].disabled,
              title: els["btn-etf-share"].title, closedEtf: closedEtf,
              display: els["btn-etf-share"].style.display});
});
console.log(JSON.stringify(out));
"""


def test_availability():
    def cd(sym, market=None):
        meta = {"symbol": sym}
        if market:
            meta["market"] = market
        return {"meta": meta, "klines": [{"date": "2026-12-18"}]}

    scenarios = [
        {"tag": "stock_d", "freq": "d", "futures": False,
         "chartData": cd("sh600519")},
        {"tag": "etf_d", "freq": "d", "futures": False,
         "chartData": cd("sh510300")},
        {"tag": "stock_30m", "freq": "30m", "futures": False,
         "chartData": cd("sh600519")},
        {"tag": "fut_1m", "freq": "1m", "futures": True,
         "chartData": cd("IF2312", "futures")},
        {"tag": "no_chart", "freq": "d", "futures": False, "chartData": None},
    ]
    # payload 走 SCENARIOS 占位（不能用 _run_node 的 %DATA% 替换）
    node = shutil.which("node")
    if not node:
        check(False, "⑭ node 不在位")
        return
    src = read(APP_JS)
    bodies = []
    for name in ("dataBtnAvailability", "syncDataBtnState"):
        body = _extract_fn(src, name)
        if body is None:
            check(False, f"⑭ 抽不到真函数 {name}")
            return
        bodies.append(body)
    code = (AVAIL_HARNESS.replace("%FUNCS%", "\n".join(bodies))
            .replace("%SCENARIOS%", json.dumps(scenarios, ensure_ascii=False)))
    tmpdir = tempfile.mkdtemp(prefix="etf_share_avail_")
    jf = os.path.join(tmpdir, "avail.js")
    try:
        with open(jf, "w", encoding="utf-8") as f:
            f.write(code)
        proc = subprocess.run([node, jf], capture_output=True, text=True,
                              timeout=60)
        if proc.returncode != 0:
            check(False, "⑭ node 可用性 harness 执行失败",
                  (proc.stderr or proc.stdout)[:300])
            return
        rows = {r["tag"]: r for r in json.loads(proc.stdout.strip().splitlines()[-1])}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    for tag in ("stock_d", "etf_d"):
        r = rows[tag]
        check(r["disabled"] is False
              and "ETF份额（宽基ETF 近5年日频流通份额）" == r["title"]
              and r["closedEtf"] == 0 and r["display"] == "",
              f"⑭ {tag}：股票日K 可用（指数 / ETF 一视同仁）、title 写口径、可见",
              str(r))
    for tag in ("stock_30m", "fut_1m", "no_chart"):
        r = rows[tag]
        want_disp = "none" if tag == "fut_1m" else ""
        check(r["disabled"] is True
              and r["title"] == "ETF份额（仅股票日K可用）"
              and r["closedEtf"] == 1 and r["display"] == want_disp,
              f"⑭ {tag}：灰化 + title 写原因 + 已开面板被关闭；"
              f"仅期货页隐藏（display={want_disp!r}）",
              str(r))


NAV_HARNESS = r"""
var els = {};
function mkEl(id){
    return { id: id, innerHTML: "", textContent: "", style: {},
        addEventListener: function(){},
        classList: { _s: { show: true },
            contains: function(k){ return !!this._s[k]; },
            add: function(k){ this._s[k] = true; },
            remove: function(k){ delete this._s[k]; },
            toggle: function(k, f){ if (f === undefined) f = !this._s[k];
                if (f) this._s[k] = true; else delete this._s[k]; } } };
}
["etf-share-indices", "etf-share-tabs", "etf-share-panel"].forEach(function(id){
    els[id] = mkEl(id);
});
var document = {
    getElementById: function(id){ return els[id] || null; },
    querySelectorAll: function(){ return []; }
};
var _etfShareNavBound = false;
var loads = [];
function loadEtfShareData(){ loads.push(_etfShareIndex + ":" + _etfShareCode); }
%GROUPS%
%FUNCS%
function snap(){
    return { idx: _etfShareIndex, code: _etfShareCode,
             indicesHtml: els["etf-share-indices"].innerHTML,
             tabsHtml: els["etf-share-tabs"].innerHTML };
}
var out = {};
renderEtfShareNav();
out["default"] = snap();
["500", "1000", "kc50", "cyb", "300"].forEach(function(k){
    switchEtfShareIndex(k);
    out["s_" + k] = snap();
});
switchEtfShareFund("159919");
out.f159919 = snap();
switchEtfShareIndex("cyb");
switchEtfShareFund("159952");
out.cyb159952 = snap();
out.loads = loads.slice();
console.log(JSON.stringify(out));
"""


def test_nav_render():
    """⑯ 标题栏指数单选 + ETF 页签渲染（node 抽真函数实跑）：五组清单与切换。"""
    node = shutil.which("node")
    if not node:
        check(False, "⑯ node 不在位")
        return
    src = read(APP_JS)
    g_start = src.find("var ETF_SHARE_GROUPS = [")
    g_end = src.find("];", g_start) if g_start >= 0 else -1
    if g_start < 0 or g_end < 0:
        check(False, "⑯ 找不到 ETF_SHARE_GROUPS")
        return
    groups_src = src[g_start:g_end + 2]
    vars_src = []
    for name in ("_etfShareIndex", "_etfShareCode"):
        m = re.search(r"^\s*var\s+" + name + r"\s*=\s*\"[^\"]+\";", src, re.M)
        if not m:
            check(False, f"⑯ 找不到变量 {name}")
            return
        vars_src.append(m.group(0).strip())
    bodies = []
    for name in ("etfShareGroupByKey", "etfShareGroupOfFund",
                 "saveEtfShareSelection", "restoreEtfShareSelection",
                 "renderEtfShareNav", "renderEtfShareTabs", "bindEtfShareNav"):
        body = _extract_fn(src, name)
        if body is None:
            check(False, f"⑯ 抽不到真函数 {name}")
            return
        bodies.append(body)
    for name in ("switchEtfShareIndex", "switchEtfShareFund"):
        body = _extract_fn(src, name)
        if body is None:
            check(False, f"⑯ 抽不到真函数 {name}")
            return
        bodies.append(body)
    code = (NAV_HARNESS
            .replace("%GROUPS%", groups_src + "\n" + "\n".join(vars_src))
            .replace("%FUNCS%", "\n".join(bodies)))
    tmpdir = tempfile.mkdtemp(prefix="etf_share_nav_")
    jf = os.path.join(tmpdir, "nav.js")
    try:
        with open(jf, "w", encoding="utf-8") as f:
            f.write(code)
        proc = subprocess.run([node, jf], capture_output=True, text=True,
                              timeout=60)
        if proc.returncode != 0:
            check(False, "⑯ node nav harness 执行失败",
                  (proc.stderr or proc.stdout)[:300])
            return
        out = json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    d = out["default"]
    onclick_str = "onclick"
    want_labels = ["300", "500", "1000", "创业板", "科创50"]
    radios = re.findall(r'<input[^>]*type="radio"[^>]*>', d["indicesHtml"])
    vals = [re.search(r'value="([^"]+)"', r).group(1) for r in radios]
    labels = re.findall(r"<span>([^<]+)</span>", d["indicesHtml"])
    checked = [r for r in radios if " checked" in r]
    check(len(radios) == 5 and vals == ["300", "500", "1000", "cyb", "kc50"]
          and labels == want_labels
          and all('name="etf-share-index"' in r for r in radios)
          and all("onchange" not in r and onclick_str not in r for r in radios)
          and len(checked) == 1 and 'value="300"' in checked[0],
          "⑯ 标题栏指数单选：5 个原生 radio（300/500/1000/创业板/科创50），"
          "默认选中 300，无内联 onchange",
          f"{vals} {labels} checked={checked}")

    def tab_codes(html):
        return re.findall(r'data-code="(\d{6})"', html)

    check(d["idx"] == "300" and d["code"] == "510300"
          and tab_codes(d["tabsHtml"]) == ["510300", "510330", "510310", "159919"]
          and d["tabsHtml"].count(" active") == 1
          and re.search(r'class="etf-tab active"\s+data-code="510300"', d["tabsHtml"])
          and "onclick" not in d["tabsHtml"],
          "⑯ 默认 300：页签为沪深300 四只 ETF，510300 高亮，无内联 onclick",
          d["tabsHtml"][:200])

    want = {
        "s_500": ("500", "510500", ["510500", "512500", "159922"]),
        "s_1000": ("1000", "512100", ["512100", "560010", "159845", "159629"]),
        "s_cyb": ("cyb", "159915", ["159915", "159952"]),
        "s_kc50": ("kc50", "588000", ["588000", "588080"]),
    }
    for key, (idx, code, codes) in want.items():
        s = out[key]
        ck = [r for r in re.findall(r'<input[^>]*type="radio"[^>]*>',
                                    s["indicesHtml"]) if " checked" in r]
        ok = (s["idx"] == idx and s["code"] == code
              and tab_codes(s["tabsHtml"]) == codes
              and len(ck) == 1 and f'value="{idx}"' in ck[0]
              and s["tabsHtml"].count(" active") == 1
              and f'data-code="{code}"' in s["tabsHtml"])
        check(ok, f"⑯ 选 {idx}：默认选中 {code}，页签={codes}，单选高亮切到 {idx}",
              f"idx={s['idx']} code={s['code']} tabs={tab_codes(s['tabsHtml'])}")
    check(out["s_300"]["code"] == "510300"
          and tab_codes(out["s_300"]["tabsHtml"])
          == ["510300", "510330", "510310", "159919"],
          "⑯ 切回 300 恢复四只页签与默认 510300")
    f = out["f159919"]
    check(f["code"] == "159919"
          and re.search(r'class="etf-tab active"\s+data-code="159919"', f["tabsHtml"])
          and not re.search(r'class="etf-tab active"\s+data-code="510300"',
                            f["tabsHtml"]),
          "⑯ 同组切基金（300 → 159919）：仅高亮切到 159919", f["tabsHtml"][:220])
    f2 = out["cyb159952"]
    check(f2["idx"] == "cyb" and f2["code"] == "159952"
          and re.search(r'class="etf-tab active"\s+data-code="159952"', f2["tabsHtml"])
          and not re.search(r'class="etf-tab active"\s+data-code="159915"',
                            f2["tabsHtml"]),
          "⑯ 创业板新增 159952：选 cyb 后同组切基金到 159952，仅高亮切到 159952",
          f2["tabsHtml"][:220])
    check(out["loads"] == ["500:510500", "1000:512100", "kc50:588000",
                           "cyb:159915", "300:510300", "300:159919",
                           "cyb:159915", "cyb:159952"],
          "⑯ 每次切指数/切基金都带当前 code 重取（面板开着时）", str(out["loads"]))


NAV_PERSIST_HARNESS = r"""
var store = {};
var LS_THROW = false;
var localStorage = {
    getItem: function(k){ if (LS_THROW) throw new Error("denied");
        return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem: function(k, v){ if (LS_THROW) throw new Error("denied");
        store[k] = String(v); },
    removeItem: function(k){ delete store[k]; }
};
var els = {};
function mkEl(id){
    return { id: id, innerHTML: "", textContent: "", style: {},
        addEventListener: function(){},
        classList: { _s: { show: true },
            contains: function(k){ return !!this._s[k]; },
            add: function(k){ this._s[k] = true; },
            remove: function(k){ delete this._s[k]; } } };
}
["etf-share-indices", "etf-share-tabs", "etf-share-panel"].forEach(function(id){
    els[id] = mkEl(id);
});
var document = {
    getElementById: function(id){ return els[id] || null; },
    querySelectorAll: function(){ return []; }
};
var _etfShareNavBound = false;
var loads = [];
function loadEtfShareData(){ loads.push(_etfShareIndex + ":" + _etfShareCode); }
%GROUPS%
%FUNCS%
function snap(){
    return { idx: _etfShareIndex, code: _etfShareCode,
             indicesHtml: els["etf-share-indices"].innerHTML,
             tabsHtml: els["etf-share-tabs"].innerHTML,
             ls: JSON.parse(JSON.stringify(store)), loads: loads.slice() };
}
var out = {};
function fresh(){ _etfShareIndex = "300"; _etfShareCode = "510300";
    loads.length = 0; store = {}; LS_THROW = false; }

fresh();
restoreEtfShareSelection();
renderEtfShareNav();
out.empty = snap();

fresh();
store = { etf_share_index: "cyb", etf_share_code: "159952" };
restoreEtfShareSelection();
renderEtfShareNav();
out.restoreCyb = snap();

fresh();
store = { etf_share_index: "kc50", etf_share_code: "159915" };
restoreEtfShareSelection();
renderEtfShareNav();
out.crossGroup = snap();

fresh();
store = { etf_share_index: "bogus", etf_share_code: "588000" };
restoreEtfShareSelection();
renderEtfShareNav();
out.badIndex = snap();

fresh();
restoreEtfShareSelection();
switchEtfShareIndex("1000");
out.saveIdx = snap();
switchEtfShareFund("159629");
out.saveFund = snap();
switchEtfShareIndex("cyb");
out.saveSwitch = snap();

fresh();
store = { etf_share_index: "cyb", etf_share_code: "159952" };
restoreEtfShareSelection();
LS_THROW = true;
var threw = false;
try {
    switchEtfShareIndex("500");
    switchEtfShareFund("512500");
} catch (e) { threw = true; }
out.lsThrow = { threw: threw, idx: _etfShareIndex, code: _etfShareCode };

console.log(JSON.stringify(out));
"""


def test_nav_persist():
    """⑲ 指数 / ETF 选择持久化（node 抽真函数实跑）：写 localStorage、下次打开恢复。"""
    node = shutil.which("node")
    if not node:
        check(False, "⑲ node 不在位")
        return
    src = read(APP_JS)
    g_start = src.find("var ETF_SHARE_GROUPS = [")
    g_end = src.find("];", g_start) if g_start >= 0 else -1
    if g_start < 0 or g_end < 0:
        check(False, "⑲ 找不到 ETF_SHARE_GROUPS")
        return
    parts = [src[g_start:g_end + 2]]
    for name in ("_etfShareIndex", "_etfShareCode"):
        m = re.search(r"^\s*var\s+" + name + r"\s*=\s*\"[^\"]+\";", src, re.M)
        if not m:
            check(False, f"⑲ 找不到变量 {name}")
            return
        parts.append(m.group(0).strip())
    for name in ("ETF_SHARE_STORE_INDEX", "ETF_SHARE_STORE_CODE"):
        m = re.search(r"^\s*var\s+" + name + r"\s*=\s*\"[^\"]+\";", src, re.M)
        if not m:
            check(False, f"⑲ 找不到变量 {name}")
            return
        parts.append(m.group(0).strip())
    for name in ("etfShareGroupByKey", "etfShareGroupOfFund",
                 "saveEtfShareSelection", "restoreEtfShareSelection",
                 "renderEtfShareNav", "renderEtfShareTabs", "bindEtfShareNav",
                 "switchEtfShareIndex", "switchEtfShareFund"):
        body = _extract_fn(src, name)
        if body is None:
            check(False, f"⑲ 抽不到真函数 {name}")
            return
        parts.append(body)
    code = (NAV_PERSIST_HARNESS
            .replace("%GROUPS%", "\n".join(parts[:5]))
            .replace("%FUNCS%", "\n".join(parts[5:])))
    tmpdir = tempfile.mkdtemp(prefix="etf_share_persist_")
    jf = os.path.join(tmpdir, "persist.js")
    try:
        with open(jf, "w", encoding="utf-8") as f:
            f.write(code)
        proc = subprocess.run([node, jf], capture_output=True, text=True,
                              timeout=60)
        if proc.returncode != 0:
            check(False, "⑲ node persist harness 执行失败",
                  (proc.stderr or proc.stdout)[:300])
            return
        out = json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    def checked_vals(html):
        rs = re.findall(r'<input[^>]*type="radio"[^>]*>', html)
        ck = [r for r in rs if " checked" in r]
        return [re.search(r'value="([^"]+)"', r).group(1) for r in ck]

    e = out["empty"]
    check(e["idx"] == "300" and e["code"] == "510300"
          and checked_vals(e["indicesHtml"]) == ["300"]
          and re.search(r'class="etf-tab active"\s+data-code="510300"', e["tabsHtml"]),
          "⑲ 无持久化记录：保持默认 300 → 510300，不写脏值", str(e["ls"]))

    r = out["restoreCyb"]
    check(r["idx"] == "cyb" and r["code"] == "159952"
          and checked_vals(r["indicesHtml"]) == ["cyb"]
          and re.search(r'class="etf-tab active"\s+data-code="159952"', r["tabsHtml"])
          and not re.search(r'class="etf-tab active"\s+data-code="159915"',
                            r["tabsHtml"]),
          "⑲ 恢复上次选择（创业板 → 159952）：单选高亮 cyb、159952 页签高亮",
          f"{r['idx']}:{r['code']} {checked_vals(r['indicesHtml'])}")

    c = out["crossGroup"]
    check(c["idx"] == "kc50" and c["code"] == "588000"
          and checked_vals(c["indicesHtml"]) == ["kc50"]
          and re.search(r'class="etf-tab active"\s+data-code="588000"', c["tabsHtml"]),
          "⑲ 指数与代码跨组不一致（kc50 + 159915）：回落到该组第一只 588000",
          f"{c['idx']}:{c['code']}")

    b = out["badIndex"]
    check(b["idx"] == "300" and b["code"] == "510300"
          and checked_vals(b["indicesHtml"]) == ["300"],
          "⑲ 已下线的分组键（bogus）：回落默认 300 → 510300",
          f"{b['idx']}:{b['code']}")

    si = out["saveIdx"]
    check(si["idx"] == "1000" and si["code"] == "512100"
          and si["ls"].get("etf_share_index") == "1000"
          and si["ls"].get("etf_share_code") == "512100",
          "⑲ 切指数即写 localStorage（1000 → 512100）", str(si["ls"]))
    sf = out["saveFund"]
    check(sf["ls"].get("etf_share_index") == "1000"
          and sf["ls"].get("etf_share_code") == "159629",
          "⑲ 同组切基金即写 localStorage（code=159629，指数仍 1000）", str(sf["ls"]))
    sw = out["saveSwitch"]
    check(sw["ls"].get("etf_share_index") == "cyb"
          and sw["ls"].get("etf_share_code") == "159915"
          and sw["loads"][-1] == "cyb:159915",
          "⑲ 跨组切基金同时写指数与代码，并按新 code 重取", str(sw["ls"]))

    t = out["lsThrow"]
    check(t["threw"] is False and t["idx"] == "500" and t["code"] == "512500",
          "⑲ localStorage 抛错（隐私模式/被禁）：切换照常生效，不中断", str(t))


POLL_HARNESS = r"""
var realST = setTimeout;
var timers = [];
setTimeout = function(fn, ms){ timers.push(ms); return timers.length; };
var els = {};
function mkPanel(show){
    return { classList: { contains: function(k){ return k === "show" ? show : false; },
                          add: function(){}, remove: function(){} },
             style: {} };
}
function mkSimple(){ return { style: {}, textContent: "" }; }
els["etf-share-panel"] = mkPanel(true);
["etf-share-empty", "etf-share-status", "etf-share-chart"].forEach(function(id){
    els[id] = mkSimple();
});
els["etf-share-chart"].getContext = function(){ return { clearRect: function(){} }; };
var document = { getElementById: function(id){ return els[id] || null; } };
var _etfShareCode = "510300";
var _etfShareTimer = null;
var rendered = [];
function renderEtfShareChart(d){ rendered.push(d); }
var RESP = null, FETCH_THROW = false;
function fetch(url){
    if (FETCH_THROW) return Promise.reject(new Error("net down"));
    return Promise.resolve({ ok: true, json: function(){ return Promise.resolve(RESP); } });
}
%FUNC%
var CASES = %CASES%;
(async function(){
    var out = [];
    for (var i = 0; i < CASES.length; i++) {
        var c = CASES[i];
        timers.length = 0; rendered.length = 0; FETCH_THROW = !!c.err;
        RESP = c.resp;
        els["etf-share-panel"].classList.contains = function(k){
            return k === "show" ? c.show !== false : false; };
        _etfShareCode = c.code || "510300";
        loadEtfShareData();
        if (c.flip) _etfShareCode = "510330";   // 响应回来前已切到别的基金
        await new Promise(function(r){ realST(r, 25); });
        out.push({ tag: c.tag, timers: timers.slice(), rendered: rendered.length,
                   empty: els["etf-share-empty"].textContent });
    }
    console.log(JSON.stringify(out));
})();
"""


def test_poll_schedule():
    """⑱ 面板轮询节奏（node 抽真函数实跑）：回补 2s / 待重试 6s / 已齐 60s 慢轮询。"""
    node = shutil.which("node")
    if not node:
        check(False, "⑱ node 不在位")
        return
    js = read(APP_JS)
    body = _extract_fn(js, "loadEtfShareData")
    if body is None:
        check(False, "⑱ 抽不到真函数 loadEtfShareData")
        return
    base = {"dates": [], "shares": [], "stats": {}, "progress": {"done": 0, "total": 0}}
    cases = [
        {"tag": "building", "resp": dict(base, building=True, pending=0,
                                        progress={"done": 3, "total": 10})},
        {"tag": "pending", "resp": dict(base, building=False, pending=4,
                                       last_error="boom")},
        {"tag": "idle", "resp": dict(base, building=False, pending=0)},
        {"tag": "hidden", "show": False,
         "resp": dict(base, building=True, pending=0)},
        {"tag": "stale", "flip": True,
         "resp": dict(base, building=False, pending=0)},
        {"tag": "error", "err": True, "resp": None},
    ]
    code = (POLL_HARNESS.replace("%FUNC%", body)
            .replace("%CASES%", json.dumps(cases, ensure_ascii=False)))
    tmpdir = tempfile.mkdtemp(prefix="etf_share_poll_")
    jf = os.path.join(tmpdir, "poll.js")
    try:
        with open(jf, "w", encoding="utf-8") as f:
            f.write(code)
        proc = subprocess.run([node, jf], capture_output=True, text=True,
                              timeout=60)
        if proc.returncode != 0:
            check(False, "⑱ node poll harness 执行失败",
                  (proc.stderr or proc.stdout)[:300])
            return
        rows = {r["tag"]: r for r in json.loads(proc.stdout.strip().splitlines()[-1])}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    # hidden：面板被隐藏时仍做一次绘制（既有行为，保证重开后曲线是新的）但不排下一次
    want = {"building": ([2000], 1), "pending": ([6000], 1),
            "idle": ([60000], 1), "hidden": ([], 1),
            "stale": ([], 0), "error": ([], 0)}
    for tag, (ms, n_render) in want.items():
        r = rows[tag]
        check(r["timers"] == ms and r["rendered"] == n_render,
              f"⑱ 轮询节奏 {tag}：下次定时={ms}、绘制次数={n_render}",
              str(r))
    check("加载失败: net down" in rows["error"]["empty"],
          "⑱ 取数失败仍走错误态（空态文案给出原因）", rows["error"]["empty"])


def main():
    print("===== ETF份额面板 / 后端契约护栏 =====")
    test_static()
    test_backend_build_and_cache()
    test_recent_recheck()
    test_same_day_written_gap_recheck()
    test_failure_path()
    test_bad_args()
    test_fetch_one_parsing()
    test_cache_config()
    test_cache_v1_migration()
    test_szse_and_multifund()
    test_sz_empty_window_policy()
    test_real_render()
    test_availability()
    test_nav_render()
    test_nav_persist()
    test_poll_schedule()
    print(f"===== 合计 {len(_FAILURES)} 项失败 =====")
    if _FAILURES:
        for f in _FAILURES:
            print("  - " + f)
        sys.exit(1)
    print("===== 全部通过 =====")
    sys.exit(0)


if __name__ == "__main__":
    main()
