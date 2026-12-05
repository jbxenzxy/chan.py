# -*- coding: utf-8 -*-
"""
PE/PB Band（App/AppPEPB.py）行为护栏
=====================================================================
覆盖 call_pepb 的核心行为（数据源 = eltdx 7615 F10 估值序列
PE-TTM/PB-MRQ 日频 + 7709 日线不复权收盘）：

  ① 日期归一：服务端 YYYYMMDD → 内部 YYYY-MM-DD → 对外斜杠 %Y/%m/%d
  ② 带线倍数：Wind PE-Band 口径（E=区间最低、C=区间中位数、五档等距、A=2C−E，
     顶线不等于历史最高估值）；
     常数序列合并为 5 个同值档位（防除零）
  ③ 对齐与剔除：估值日无对应收盘价 → 丢并计数；估值 ≤ 0（亏损期）→ 丢并计数
  ④ 隐含分母：denom = close / value（PE→EPS(TTM) / PB→BPS(MRQ)）
  ⑤ 统计量：min/max/median/pct/days/start_date/end_date/dropped/current_*
  ⑥ 缓存：同 (market, code, kind, window) 第二次命中不再取数；
     clear_cache() 之后重新取数
  ⑦ 拒绝路径：指数（SSOT = AppUtils.is_index）/ 非 A 股市场 / 非法 kind /
     非法 window / 非 6 位代码，全部抛 DataFetchError 且**先判市场再判长度**
     （港股 5 位代码不该被报成「代码格式非法」）
  ⑧ 口径钉（源码级，防日后被人「顺手改口径」）：
     kind→indicator 映射 {"pe":"0","pb":"1"}；标签含 PE(TTM)/PB(MRQ)；
     默认窗口 10Y 且白名单恰为 1Y/3Y/5Y/10Y；
     价格取数处必须显式 adjust=None（不复权）；
     模块 docstring 必须声明「TTM，不是盈利预测」
  ⑨ 前端契约：按钮 id / 面板 id / PE-PB 两个 tab / 5Y-10Y 两个窗口 tab /
     三个 window 函数（togglePepbPanel / switchPepbKind / switchPepbWindow）；
     按钮 DOM 位置在「股票扫描」**之前**（2026-12-05 用户口径）；
     切换签文案为 PE(TTM) / PB(MRQ) 而非常识性的 PE / PB；
     默认窗口 10Y，且请求参数与缓存键都必须带上 window
  ⑩ 路由注册：/api/pepb/read 存在于 FrontAPI router
  ⑪ 无落盘：模块源码不含任何 open(...,"w"/"a") 写文件调用
  ⑫ canvas 真渲染（node 抽真函数跑）：6 条曲线 + 左轴 5 档**价格刻度** +
     统计栏 + 口径注按 PE/PB 分叉（PB 的图注不得出现 TTM）+
     剔除提示独占 .pepb-drop 红色元素（dropped=0 时必须收起）+ 空态零绘制
  ⑬ 倍率标签避让：带线末端几乎重合时 5 个 ×标签仍两两分开 ≥11px 且不出绘图区

测试数据全部由内存打桩提供（不联网、不写任何生产数据文件）：
  交易日 = 2024-01-02 / 01-03 / 01-04(亏损) / 01-05 / 01-08 / 01-09(无收盘)
  估值(PE) = 20 / 25 / -8 / 30 / 40 / 50
  收盘     = 100 / 100 / 100 / 120 / 200 / (缺失)
  ⇒ 保留 4 天：01-02(20,100,denom=5) 01-03(25,100,4) 01-05(30,120,4) 01-08(40,200,5)
  ⇒ dropped = 2（01-04 亏损 + 01-09 无价）
  ⇒ min=20 max=40 median=(25+30)/2=27.5 pct=100% mults=[20,25,30,35,40]

运行：python Test/test_pepb_band.py
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TEST_DIR)
sys.path.insert(0, REPO_ROOT)

from App import AppPEPB
from App.AppErrors import DataFetchError

SLASH_DATE_RE = re.compile(r"^\d{4}/\d{2}/\d{2}$")

_FAILURES = []


def _check(cond, msg):
    if not cond:
        _FAILURES.append(msg)
        print(f"[FAIL] {msg}")
    return cond


# ── 打桩数据 ──────────────────────────────────────────────────────────
_VAL_SERIES = [
    ("2024-01-02", 20.0),
    ("2024-01-03", 25.0),
    ("2024-01-04", -8.0),    # 亏损期：PE 负 → 必须剔除
    ("2024-01-05", 30.0),
    ("2024-01-08", 40.0),
    ("2024-01-09", 50.0),    # 估值有、收盘无 → 必须剔除
]
_CLOSE_MAP = {
    "2024-01-02": 100.0,
    "2024-01-03": 100.0,
    "2024-01-04": 100.0,
    "2024-01-05": 120.0,
    "2024-01-08": 200.0,
}

_FETCH_CALLS = []


def _install_stubs():
    """把取数两个入口替换成内存数据；返回还原函数。"""
    orig_series = AppPEPB._fetch_valuation_series
    orig_close = AppPEPB._fetch_close_map

    def fake_series(code6, indicator, window):
        _FETCH_CALLS.append((code6, indicator, window))
        return list(_VAL_SERIES)

    def fake_close(symbol):
        return dict(_CLOSE_MAP)

    AppPEPB._fetch_valuation_series = fake_series
    AppPEPB._fetch_close_map = fake_close

    def restore():
        AppPEPB._fetch_valuation_series = orig_series
        AppPEPB._fetch_close_map = orig_close

    return restore


# ── ① 日期归一 ────────────────────────────────────────────────────────
def test_norm_date():
    _check(AppPEPB._norm_date("20261205") == "2026-12-05", "① YYYYMMDD 未归一为连字符")
    _check(AppPEPB._norm_date("2026-12-05") == "2026-12-05", "① 连字符格式被破坏")
    _check(AppPEPB._norm_date("2026/12/05 00:00:00") == "2026-12-05",
           "① 带时刻的斜杠日期未归一")
    _check(AppPEPB._norm_date("") == "", "① 空值未原样返回")
    print("[PASS] ① 日期归一")


# ── ② 带线倍数 ────────────────────────────────────────────────────────
def test_band_mults():
    # Wind 口径：E = 区间最低(20)、C = 区间中位数(27.5)、step = (C-E)/2 = 3.75
    m = AppPEPB._band_mults([20.0, 25.0, 30.0, 40.0])
    _check(m == [20.0, 23.75, 27.5, 31.25, 35.0], f"② Wind 分档结果不对: {m}")
    _check(m[4] == 2 * m[2] - m[0],
           f"② 顶线应等于 2C−E（不是区间最高值 40）: A={m[4]}")
    gaps = [round(m[i + 1] - m[i], 6) for i in range(4)]
    _check(len(set(gaps)) == 1, f"② 五档未等距: {gaps}")
    # A=max 的旧口径会让顶线恰好等于区间最高值 —— 钉死这个差别，防止回退
    _check(m[4] != 40.0, "② 顶线又变回极值等距（A=max）了")
    flat = AppPEPB._band_mults([7.0, 7.0])
    _check(flat == [7.0] * AppPEPB._BAND_COUNT,
           "② 常数序列未合并为同值档位（除零风险）")
    _check(len(flat) == 5, "② 档位数不是 5")
    print("[PASS] ② 带线倍数")


# ── ③④⑤ 对齐 / 剔除 / 分母 / 统计 ────────────────────────────────────
def test_payload_alignment_and_denom():
    restore = _install_stubs()
    AppPEPB.clear_cache()
    try:
        data = AppPEPB.call_pepb("sh", "600519", "pe", "10Y")
    finally:
        restore()

    _check(data["dates"] == ["2024/01/02", "2024/01/03", "2024/01/05", "2024/01/08"],
           f"③ 对齐/剔除后日期不对: {data['dates']}")
    _check(all(SLASH_DATE_RE.match(d) for d in data["dates"]),
           "③ 输出日期不是斜杠 %Y/%m/%d 契约")
    _check(data["close"] == [100.0, 100.0, 120.0, 200.0],
           f"③ 收盘序列不对: {data['close']}")
    _check(data["value"] == [20.0, 25.0, 30.0, 40.0],
           f"③④ 估值序列不对: {data['value']}")
    _check(data["denom"] == [5.0, 4.0, 4.0, 5.0],
           f"④ 隐含分母不是 close/value: {data['denom']}")
    # 同一份样本经完整链路算出的档位：E=20、C=中位数 27.5、A=2C−E=35
    _check(data["mults"] == [20.0, 23.75, 27.5, 31.25, 35.0],
           f"② 倍数档位不对: {data['mults']}")

    s = data["stats"]
    _check(s["days"] == 4, f"⑤ days 不对: {s['days']}")
    _check(s["dropped"] == 2, f"③ 剔除计数应为 2（亏损 + 无价）: {s['dropped']}")
    _check(s["min"] == 20.0 and s["max"] == 40.0, f"⑤ min/max 不对: {s['min']}/{s['max']}")
    _check(s["median"] == 27.5, f"⑤ 中位数不对: {s['median']}")
    _check(s["pct"] == 100.0, f"⑤ 水位应为 100%（当前=区间最高）: {s['pct']}")
    _check(s["current_value"] == 40.0, f"⑤ 当前值不对: {s['current_value']}")
    _check(s["current_close"] == 200.0, f"⑤ 当前收盘不对: {s['current_close']}")
    _check(s["current_denom"] == 5.0, f"⑤ 当前隐含分母不对: {s['current_denom']}")
    _check(s["start_date"] == "2024/01/02" and s["end_date"] == "2024/01/08",
           f"⑤ 起止日期不对: {s['start_date']}~{s['end_date']}")
    _check(data["indicator"] == "PE(TTM)", f"⑧ 指标标签应为 PE(TTM): {data['indicator']}")
    _check(data["window"] == "10Y", f"⑧ 窗口应回显 10Y: {data['window']}")
    print("[PASS] ③④⑤ 对齐/剔除/隐含分母/统计")


# ── ⑥ 缓存 ────────────────────────────────────────────────────────────
def test_cache_hits_and_clear():
    _FETCH_CALLS.clear()
    restore = _install_stubs()
    AppPEPB.clear_cache()
    try:
        AppPEPB.call_pepb("sh", "600519", "pe", "10Y")
        AppPEPB.call_pepb("sh", "600519", "pe", "10Y")
        _check(len(_FETCH_CALLS) == 1,
               f"⑥ 同键第二次应命中缓存，实际取数 {len(_FETCH_CALLS)} 次")
        # PB 是另一套序列 → 必须另取一次
        AppPEPB.call_pepb("sh", "600519", "pb", "10Y")
        _check(len(_FETCH_CALLS) == 2,
               f"⑥ PE/PB 是两套序列，PB 不应命中 PE 的缓存（{len(_FETCH_CALLS)} 次）")
        AppPEPB.clear_cache()
        AppPEPB.call_pepb("sh", "600519", "pe", "10Y")
        _check(len(_FETCH_CALLS) == 3, "⑥ clear_cache 后应重新取数")
    finally:
        restore()
    print("[PASS] ⑥ 缓存")


# ── ⑦ 拒绝路径 ────────────────────────────────────────────────────────
def test_reject_paths():
    cases = [
        (("sh", "000688", "pe", "10Y"), "指数必须拒绝"),
        (("hk", "00700", "pe", "10Y"), "非 A 股市场必须拒绝"),
        (("sh", "600519", "xxx", "10Y"), "非法 kind 必须拒绝"),
        (("sh", "600519", "pe", "20Y"), "非法 window 必须拒绝"),
        (("sh", "60051", "pe", "10Y"), "非 6 位代码必须拒绝"),
        (("sh", "", "pe", "10Y"), "空代码必须拒绝"),
    ]
    for args, label in cases:
        try:
            AppPEPB.call_pepb(*args)
        except DataFetchError:
            continue
        except Exception as exc:  # noqa: BLE001
            _check(False, f"⑦ {label}：抛了 {type(exc).__name__} 而非 DataFetchError")
            continue
        _check(False, f"⑦ {label}：没有抛错")

    # 港股先判市场、再判长度：报错必须是「市场」而非「代码格式」
    try:
        AppPEPB.call_pepb("hk", "00700", "pe", "10Y")
    except DataFetchError as exc:
        _check("市场" in str(exc), f"⑦ 港股报错应指向市场而非代码格式: {exc}")
    print("[PASS] ⑦ 拒绝路径")


# ── ⑧ 口径钉（源码级）────────────────────────────────────────────────
def test_caliber_pins():
    _check(AppPEPB._KIND_TO_INDICATOR == {"pe": "0", "pb": "1"},
           f"⑧ kind→indicator 映射变了: {AppPEPB._KIND_TO_INDICATOR}")
    _check(AppPEPB._KIND_LABEL.get("pe") == "PE(TTM)",
           "⑧ PE 标签不是 PE(TTM)（口径声明丢失）")
    _check(AppPEPB._KIND_LABEL.get("pb") == "PB(MRQ)",
           "⑧ PB 标签不是 PB(MRQ)")
    _check(AppPEPB._WINDOW == "10Y", f"⑧ 默认窗口不是 10Y: {AppPEPB._WINDOW}")
    _check(AppPEPB._WINDOWS == ("1Y", "3Y", "5Y", "10Y"),
           f"⑧ 窗口白名单变了: {AppPEPB._WINDOWS}")

    src_path = os.path.join(REPO_ROOT, "App", "AppPEPB.py")
    with io.open(src_path, encoding="utf-8") as f:
        src = f.read()
    doc = AppPEPB.__doc__ or ""
    _check("TTM" in doc and "盈利预测" in doc,
           "⑧ 模块 docstring 必须声明口径（TTM / 非盈利预测）")
    _check("adjust=None" in src,
           "⑧ 价格取数处必须显式 adjust=None（不复权）—— 改复权会让带线在每个除权点错位")
    _check("stock_pepb_percentile" in src,
           "⑧ 估值序列必须走 stock_pepb_percentile（ReqId 200124）")
    _check("_PAGE_SIZE" in src and "TotalNum" in src,
           "⑧ 分页拉全的判据（_PAGE_SIZE / TotalNum）缺失")
    print("[PASS] ⑧ 口径钉")


# ── ⑨ 前端契约 ────────────────────────────────────────────────────────
def test_frontend_contract():
    html_path = os.path.join(REPO_ROOT, "Frontend", "app.html")
    js_path = os.path.join(REPO_ROOT, "Frontend", "app.js")
    css_path = os.path.join(REPO_ROOT, "Frontend", "app.css")
    with io.open(html_path, encoding="utf-8") as f:
        html = f.read()
    with io.open(js_path, encoding="utf-8") as f:
        js = f.read()
    with io.open(css_path, encoding="utf-8") as f:
        css = f.read()

    for token in ('id="btn-pepb"', 'id="pepb-panel"', 'id="pepb-tab-pe"',
                  'id="pepb-tab-pb"', 'id="pepb-win-5y"', 'id="pepb-win-10y"',
                  'id="pepb-chart"', 'id="pepb-empty"',
                  'id="pepb-note"', 'id="pepb-note-main"', 'id="pepb-note-drop"'):
        _check(token in html, f"⑨ app.html 缺少 {token}")

    # 窗口切换签：5Y / 10Y 两个，默认 10Y（active 必须在 10Y 上）
    _check(">5Y<" in html and ">10Y<" in html,
           "⑨ 窗口切换签文案应为 5Y / 10Y")
    _check('class="pepb-tab active" id="pepb-win-10y"' in html,
           "⑨ 默认窗口必须是 10Y（10Y 签应带 active，5Y 不带）")
    _check('class="pepb-tab active" id="pepb-win-5y"' not in html,
           "⑨ 5Y 签不应是默认态")

    # 位置：窗口签必须在标题**之后**、PE/PB 签**之前**（用户口径：放左上角标题右边，
    # 而 PE(TTM)/PB(MRQ) 仍在面板右端）。写成 DOM 顺序断言，改回去会立刻判红。
    i_title = html.find('id="pepb-title"')
    i_win = html.find('id="pepb-win-5y"')
    i_kind = html.find('id="pepb-tab-pe"')
    _check(0 <= i_title < i_win < i_kind,
           f"⑨ 5Y/10Y 应紧跟标题、排在 PE/PB 之前（title={i_title} win={i_win} kind={i_kind}）")
    _check(".pepb-window-switch { margin-left: 8px" in css,
           "⑨ 窗口签须紧贴标题（margin-left 8px），不能再用 auto 顶到右边")

    # 按钮必须排在「股票扫描」**之前**（2026-12-05 用户第二次改口，原先在扫描之后）
    i_scan = html.find('id="btn-scan"')
    i_pepb = html.find('id="btn-pepb"')
    _check(0 <= i_pepb < i_scan, "⑨ PE/PB BAND 按钮不在「股票扫描」之前")

    # 右上角切换签直接写口径。改回干巴巴的 "PE"/"PB"，PE(TTM) 与 PB(MRQ) 的
    # 分母口径差异就在 UI 上消失了 —— 用户明确要求写全。
    _check(">PE(TTM)<" in html and ">PB(MRQ)<" in html,
           "⑨ 切换签文案应为 PE(TTM) / PB(MRQ)，不是 PE / PB")

    for token in ("window.togglePepbPanel", "window.closePepbPanel",
                  "window.switchPepbKind", "window.switchPepbWindow",
                  "renderPepbChart",
                  "av.pepb", "/api/pepb/read"):
        _check(token in js, f"⑨ app.js 缺少 {token}")

    # 窗口参数必须真的发出去，且缓存键要带 window —— 否则 5Y 的结果会被当成
    # 10Y 复用（两套区间 min~max 不同，画出来是错的通道）。
    _check('var _pepbWindow = "10Y"' in js, "⑨ 前端默认窗口应为 10Y")
    _check('"&window=" + encodeURIComponent(_pepbWindow)' in js,
           "⑨ 请求窗口必须用 _pepbWindow 拼参，不能写死 10Y")
    _check('_pepbKind + "|" + _pepbWindow' in js,
           "⑨ 缓存键必须含 window（symbol|kind|window）")

    _check("meta.is_index" in js,
           "⑨ 灰化判据必须走 meta.is_index（页面级 SSOT），不得自建正则")
    _check("_PEPB_BAND_COLORS" in js, "⑨ 带线配色表缺失")
    print("[PASS] ⑨ 前端契约")


# ── ⑩ 路由注册 ────────────────────────────────────────────────────────
def test_route_registered():
    try:
        from fastapi.routing import APIRoute
        import FrontAPI
    except Exception as exc:  # noqa: BLE001 —— 环境不全时只记一条，不阻断
        _check(False, f"⑩ 无法 import FrontAPI: {exc}")
        return
    found = set()

    def walk(routes):
        for r in routes:
            if isinstance(r, APIRoute):
                for m in (r.methods or set()):
                    found.add((m, r.path))
            elif type(r).__name__ == "_IncludedRouter":
                walk(r.original_router.routes)

    walk(FrontAPI.app.routes)
    _check(("GET", "/api/pepb/read") in found,
           "⑩ /api/pepb/read 未注册到 app（路由缺失）")
    print("[PASS] ⑩ 路由注册")


# ── ⑪ 无落盘 ──────────────────────────────────────────────────────────
def test_no_persistence():
    src_path = os.path.join(REPO_ROOT, "App", "AppPEPB.py")
    with io.open(src_path, encoding="utf-8") as f:
        src = f.read()
    suspicious = [ln.strip() for ln in src.splitlines()
                  if ("open(" in ln or ".write(" in ln or "json.dump" in ln)
                  and not ln.strip().startswith("#")]
    _check(not suspicious,
           f"⑪ AppPEPB 不应写任何文件（缓存只在内存）: {suspicious[:3]}")
    print("[PASS] ⑪ 无落盘")


# ── ⑫ canvas 真渲染（node harness，喂真数据跑真函数）─────────────────
_PEPB_RENDER_HARNESS = r"""
var calls = {beginPath: 0, stroke: 0, fill: 0, arc: 0, moveTo: 0, lineTo: 0, texts: [], xy: []};
var els = {};
function mkEl(id) {
    els[id] = {textContent: "", style: {}, _id: id};
    return els[id];
}
["pepb-current", "pepb-min", "pepb-max", "pepb-pct", "pepb-l-current",
 "pepb-note", "pepb-note-main", "pepb-note-drop", "pepb-empty"].forEach(mkEl);
var ctx = {
    clearRect: function() {},
    beginPath: function() { calls.beginPath++; },
    moveTo: function() { calls.moveTo++; },
    lineTo: function() { calls.lineTo++; },
    stroke: function() { calls.stroke++; },
    fill: function() { calls.fill++; },
    arc: function() { calls.arc++; },
    fillText: function(t, x, y) { calls.texts.push(String(t)); calls.xy.push([String(t), Math.round(x), Math.round(y)]); },
    createLinearGradient: function() { return {addColorStop: function() {}}; }
};
var canvasEl = mkEl("pepb-chart");
canvasEl.width = 640; canvasEl.height = 300;
canvasEl.getContext = function() { return ctx; };
var document = {getElementById: function(id) { return els[id] || null; }};
function fmtAxisDate(d) { return (d && d.length >= 10) ? d.slice(2) : d; }
var _PEPB_BAND_COLORS = ["#e94560", "#e8a33d", "#8892b0", "#4a9eff", "#64ffda"];
var _pepbWindow = "10Y";   // renderPepbChart 会把它写进口径注
%FUNCS%
var DATA = %DATA%;
renderPepbChart(DATA);
console.log(JSON.stringify({
    calls: calls,
    stats: {
        current: els["pepb-current"].textContent,
        min: els["pepb-min"].textContent,
        max: els["pepb-max"].textContent,
        pct: els["pepb-pct"].textContent
    },
    // 口径注拆成两段：正文（灰）+ 剔除提示（红）。这里拼起来供文本断言，
    // 同时把两段各自单独暴露，才能验证「剔除项确实被拆到了独立元素」。
    note: els["pepb-note-main"].textContent + els["pepb-note-drop"].textContent,
    noteMain: els["pepb-note-main"].textContent,
    noteDrop: els["pepb-note-drop"].textContent,
    noteDropDisplay: els["pepb-note-drop"].style.display,
    emptyDisplay: els["pepb-empty"].style.display,
    texts: calls.texts,
    xy: calls.xy
}));
"""


def _extract_fn(src, name):
    """按函数声明起点 + 花括号配平抽出完整函数体（保留原缩进层级）。"""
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


def _find_node():
    for cand in ("node", "node.exe"):
        path = shutil.which(cand)
        if path:
            return path
    return None


def _run_render(data):
    """把 renderPepbChart 真函数体抽出来跑 node，返回 (result, error)。"""
    node = _find_node()
    if not node:
        return None, "SKIP: 无 node"
    js_path = os.path.join(REPO_ROOT, "Frontend", "app.js")
    with io.open(js_path, encoding="utf-8", newline="") as f:
        src = f.read().replace("\r\n", "\n")
    body = _extract_fn(src, "renderPepbChart")
    if body is None:
        return None, "抽不到 renderPepbChart"
    # 空态分支会调 pepbShowEmpty（同区块内的辅助函数）—— 一并抽出来，
    # 否则空数据用例会在 harness 里抛 ReferenceError。
    show_empty = _extract_fn(src, "pepbShowEmpty")
    if show_empty is None:
        return None, "抽不到 pepbShowEmpty"
    code = (_PEPB_RENDER_HARNESS
            .replace("%FUNCS%", show_empty + "\n" + body)
            .replace("%DATA%", json.dumps(data, ensure_ascii=False)))
    tmpdir = tempfile.mkdtemp(prefix="pepb_render_")
    jf = os.path.join(tmpdir, "harness.js")
    try:
        with io.open(jf, "w", encoding="utf-8") as f:
            f.write(code)
        proc = subprocess.run([node, jf], capture_output=True, text=True,
                              timeout=60)
        if proc.returncode != 0:
            return None, (proc.stderr or proc.stdout)[:300]
        return json.loads(proc.stdout.strip().splitlines()[-1]), None
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


_SAMPLE_RENDER = {
    "kind": "pe", "indicator": "PE(TTM)", "window": "10Y",
    "dates": ["2024/01/02", "2024/01/03", "2024/01/05", "2024/01/08"],
    "close": [100.0, 100.0, 120.0, 200.0],
    "value": [20.0, 25.0, 30.0, 40.0],
    "denom": [5.0, 4.0, 4.0, 5.0],
    "mults": [20.0, 25.0, 30.0, 35.0, 40.0],
    "stats": {"current_value": 40.0, "current_close": 200.0, "current_denom": 5.0,
              "min": 20.0, "max": 40.0, "median": 27.5, "pct": 100.0, "days": 4,
              "start_date": "2024/01/02", "end_date": "2024/01/08", "dropped": 2},
}


def test_real_render():
    """⑫ 真渲染：6 条曲线（5 带 + 价格）+ 统计栏 + 口径注 + 空态不抛错。"""
    res, err = _run_render(_SAMPLE_RENDER)
    if res is None:
        if err and err.startswith("SKIP"):
            print(f"[SKIP] ⑫ canvas 真渲染（{err}）")
            return
        _check(False, f"⑫ 渲染失败: {err}")
        return

    calls = res["calls"]
    # 网格 5 条 → beginPath 5 次；带线 5 条 + 价格 1 条 → 6 条路径 + 末点圆 1 次
    _check(calls["stroke"] == 11,
           f"⑫ stroke 次数应为 11（网格5+带线5+价格1），实际 {calls['stroke']}")
    _check(calls["beginPath"] == 12,
           f"⑫ beginPath 次数应为 12（网格5+带线5+价格1+末点1），实际 {calls['beginPath']}")
    _check(calls["arc"] == 1, f"⑫ 末点标记应画 1 个，实际 {calls['arc']}")
    # 5 个倍率标签 + 价格值 + 3 个日期。
    # 绘制顺序按「y 升序」推挤避让（见 _LAB_GAP），因此画布上自上而下就是
    # 高倍数 → 低倍数，与屏幕阅读方向一致：labels[0] 是最大倍数。
    labels = [t for t in res["texts"] if t.startswith("×")]
    _check(len(labels) == 5, f"⑫ 倍率标签应为 5 个，实际 {labels}")
    _check(labels[0] == "×40.00" and labels[-1] == "×20.00",
           f"⑫ 倍率标签应按 y 从高到低排列（×40.00 … ×20.00）: {labels}")
    _check(labels == ["×40.00", "×35.00", "×30.00", "×25.00", "×20.00"],
           f"⑫ 倍率标签集合不对: {labels}")
    _check("200.00" in res["texts"], f"⑫ 末点价格未标注: {res['texts']}")

    st = res["stats"]
    _check(st["current"] == "40.00", f"⑫ 当前值未上屏: {st['current']}")
    _check(st["min"] == "20.00" and st["max"] == "40.00",
           f"⑫ 区间上下沿未上屏: {st['min']}/{st['max']}")
    _check(st["pct"] == "100%", f"⑫ 历史水位未上屏: {st['pct']}")

    note = res["note"]
    _check("TTM" in note and "不复权" in note,
           f"⑫ 口径注必须写明 TTM 与不复权: {note[:80]}")
    _check("EPS(TTM)" in note, f"⑫ PE 的隐含分母标签应为 EPS(TTM): {note[:80]}")
    _check("剔除亏损/无价 2 天" in note, f"⑫ 剔除留痕未上图注: {note[:120]}")

    # 剔除提示必须单独成一个元素（红色），不能混在灰色正文里 ——
    # 它是「图上为什么有个洞」的唯一解释，埋在灰字里会被跳过。
    _check("剔除" not in res["noteMain"],
           "⑫ 剔除提示不应留在灰色正文段: " + res["noteMain"][:120])
    _check(res["noteDrop"].startswith(" · 剔除亏损/无价"),
           f"⑫ 剔除提示应独占 .pepb-drop: {res['noteDrop']!r}")
    _check(res["noteDropDisplay"] == "",
           "⑫ 有剔除天数时红字段必须可见（display 应为空串/非 none）")

    # 没有剔除天数时红字段必须收起，否则面板底部会挂一个空的红色占位
    nodrop = dict(_SAMPLE_RENDER)
    nodrop["stats"] = dict(_SAMPLE_RENDER["stats"])
    nodrop["stats"]["dropped"] = 0
    res_nd, err_nd = _run_render(nodrop)
    if res_nd is None:
        _check(False, f"⑫ dropped=0 渲染失败: {err_nd}")
    else:
        _check(res_nd["noteDropDisplay"] == "none" and res_nd["noteDrop"] == "",
               f"⑫ 无剔除时红字段应隐藏: display={res_nd['noteDropDisplay']!r}")

    # 纵坐标：5 档价格刻度（Wind.NET / 东财 Choice 的 PE-Band、PB-Band 左轴都挂价格）
    # 样例 yMax = max(close 200, 带线 40×5) * 1.06 = 207.2，yMin = 80*0.94 = 72.8，
    # 五等分后逐档下移 33.6。刻度必须是纯数字串（日期是 24/01/02 这种带斜杠的）。
    ticks = [t for t in res["texts"] if re.match(r"^\d+(\.\d+)?$", t)]
    _check(ticks[:5] == ["207.2", "173.6", "140.0", "106.4", "72.8"],
           f"⑫ 纵轴刻度应为 5 档价格（自上而下）: {ticks[:5]}")
    _check(len(ticks) == 6 and ticks[5] == "200.00",
           f"⑫ 纵轴刻度之外只应多出末点价格标签: {ticks[5:]}")
    _check(res["emptyDisplay"] == "none", "⑫ 有数据时空态应隐藏")

    # 口径注必须按 PE / PB 分叉：TTM 是流量（滚动 12 个月净利润）、MRQ 是时点存量
    # （最新报告期净资产）。一句话套两个指标就会写出「PB(MRQ)（= TTM）」这种自相
    # 矛盾的图注 —— 2026-12-05 用户指出的正是这一句。
    pb = dict(_SAMPLE_RENDER)
    pb["kind"] = "pb"
    pb["indicator"] = "PB(MRQ)"
    res_pb, err_pb = _run_render(pb)
    if res_pb is None:
        _check(False, f"⑫ PB 口径渲染失败: {err_pb}")
    else:
        pb_note = res_pb["note"]
        _check("PB(MRQ)" in pb_note, f"⑫ PB 图注指标名应为 PB(MRQ): {pb_note[:80]}")
        _check("MRQ" in pb_note and "TTM" not in pb_note,
               "⑫ PB 图注不得出现 TTM（TTM=流量、MRQ=存量，混写即笔误）: "
               + pb_note[:120])
        _check("BPS(MRQ)" in pb_note,
               f"⑫ PB 的隐含分母标签应为 BPS(MRQ): {pb_note[:120]}")

    # 空数据 → 走空态分支，不抛错
    empty = dict(_SAMPLE_RENDER)
    empty["dates"] = []
    empty["close"] = []
    empty["denom"] = []
    empty["mults"] = []
    res2, err2 = _run_render(empty)
    if res2 is None:
        _check(False, f"⑫ 空数据渲染失败: {err2}")
    else:
        _check(res2["emptyDisplay"] == "block", "⑫ 空数据应显示空态提示")
        _check(res2["calls"]["stroke"] == 0, "⑫ 空数据不应再画任何线")
    print("[PASS] ⑫ canvas 真渲染")


# ── ⑬ 倍率标签避让 ────────────────────────────────────────────────────
def test_label_avoidance():
    """右端 5 个 ×倍率标签：带线末端极度接近时必须被推开，不能糊成一团。

    构造一个「末端几乎重合」的场景：价格从 1000 一路跌到 10，PE 从 10 升到 100，
    隐含分母 100 → 0.1，于是五条带线末端只有 2/2.5/3/3.5/4 —— 而 y 轴上限被历史
    价格 4000 撑到 4000+，5 个标签原始 y 只差 0.13px。不加避让就会叠成一坨
    （601127 实测末端只差 10px，就是这样糊掉的）。
    """
    n = 20
    closes = [1000.0 - i * (990.0 / (n - 1)) for i in range(n)]
    pes = [10.0 + i * (90.0 / (n - 1)) for i in range(n)]
    denoms = [c / p for c, p in zip(closes, pes)]
    data = {
        "kind": "pe", "indicator": "PE(TTM)", "window": "10Y",
        "dates": ["2024/01/%02d" % (i + 1) for i in range(n)],
        "close": closes, "value": pes, "denom": denoms,
        "mults": [20.0, 25.0, 30.0, 35.0, 40.0],
        "stats": {"current_value": pes[-1], "current_close": closes[-1],
                  "current_denom": denoms[-1], "min": 10.0, "max": 100.0,
                  "median": 55.0, "pct": 100.0, "days": n,
                  "start_date": "2024/01/01", "end_date": "2024/01/20",
                  "dropped": 0},
    }
    res, err = _run_render(data)
    if res is None:
        if err and err.startswith("SKIP"):
            print(f"[SKIP] ⑬ 倍率标签避让（{err}）")
            return
        _check(False, f"⑬ 渲染失败: {err}")
        return
    labs = [p for p in res["xy"] if p[0].startswith("×")]
    _check(len(labs) == 5, f"⑬ 倍率标签应为 5 个: {labs}")
    ys = sorted(p[2] for p in labs)
    gaps = [ys[i + 1] - ys[i] for i in range(len(ys) - 1)]
    _check(all(g >= 11 for g in gaps),
           f"⑬ 倍率标签必须两两分开 ≥11px（实测间距 {gaps}：避让逻辑被删了？）")
    # 避让也不能把标签推出绘图区。_lab.y 的合法区间是 [padT+8, padT+plotH-2]
    # = [20, 272]（padT=12、plotH=262），而 fillText 传的是 _lab.y + 3 作为文字
    # 基线 → 绘制坐标落在 [23, 275]。
    _check(ys[0] >= 23 and ys[-1] <= 275,
           f"⑬ 倍率标签越出绘图区: {ys[0]} ~ {ys[-1]}")
    print(f"[PASS] ⑬ 倍率标签避让（末端间距 {gaps}）")


def main():
    print("===== PE/PB Band 行为护栏（eltdx 估值序列口径）=====")
    for fn in (test_norm_date, test_band_mults,
               test_payload_alignment_and_denom, test_cache_hits_and_clear,
               test_reject_paths, test_caliber_pins,
               test_frontend_contract, test_route_registered,
               test_no_persistence, test_real_render, test_label_avoidance):
        fn()
    print(f"===== 合计 {len(_FAILURES)} 项失败 =====")
    if _FAILURES:
        for f in _FAILURES:
            print("  - " + f)
        sys.exit(1)
    print("===== 全部通过 =====")
    sys.exit(0)


if __name__ == "__main__":
    main()
