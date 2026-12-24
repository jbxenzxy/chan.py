# -*- coding: utf-8 -*-
"""
PE/PB Band（App/AppPEPB.py）行为护栏
=====================================================================
覆盖 call_pepb 的核心行为（A 股个股 = eltdx 7615 F10 估值序列 PE-TTM/PB-MRQ
日频 + 7709 日线不复权收盘；港股个股 = F10 港股 band 入口一次取全的日频序列；
指数 = 中证指数公司 perf 接口的官方滚动 PE + 点位）：

  ① 日期归一：服务端 YYYYMMDD → 内部 YYYY-MM-DD → 对外斜杠 %Y/%m/%d
  ② 带线倍数：Wind PE-Band 口径（E=区间最低、C=区间中位数、五档等距、A=2C−E，
     顶线不等于历史最高估值）；
     常数序列合并为 5 个同值档位（防除零）
  ③ 对齐与剔除：估值日无对应收盘价 → 丢并计数；估值 ≤ 0（亏损期）→ 丢并计数
  ④ 隐含分母：denom = close / value（PE→EPS(TTM) / PB→BPS(MRQ)）
  ⑤ 统计量：min/max/median/pct/days/start_date/end_date/dropped/current_*
  ⑥ 缓存：同 (market, code, kind, window) 第二次命中不再取数；
     clear_cache() 之后重新取数
  ⑦ 拒绝路径（**全部零网络**，都在取数之前判）：
     深证系/国证系指数（sz399001）、通达信板块指数（sh880301）、指数要 PB、
     港股指数 / 非法 kind / 非法 window / 非 6 位代码 / 超长港股代码，
     全部抛 DataFetchError 且**先判市场再判长度**（港股 5 位代码不该被报成
     「代码格式非法」）
  ⑧ 口径钉（源码级，防日后被人「顺手改口径」）：
     kind→indicator 映射 {"pe":"0","pb":"1"}；标签含 PE(TTM)/PB(MRQ)；
     默认窗口 10Y 且白名单恰为 1Y/3Y/5Y/10Y；
     价格取数处必须显式 adjust=None（不复权）；
     模块 docstring 必须声明「TTM，不是盈利预测」
  ⑨ 前端契约：按钮 id / 面板 id / PE-PB 两个 tab / 5Y-10Y 两个窗口 tab /
     三个 window 函数（togglePepbPanel / switchPepbKind / switchPepbWindow）；
     按钮 DOM 位置在「股票扫描」**之前**（2026-12-05 用户口径）；
     切换签文案为 PE(TTM) / PB(MRQ) 而非常识性的 PE / PB；
     默认窗口 10Y，且请求参数与缓存键都必须带上 window；
     会话缓存（_pepbCache）必须带 ts 且按 300s 过期（2026-12-06 复审 P2-2），
     且前端 `_PEB_CACHE_TTL`(ms) 必须等于后端 `_CACHE_TTL_SEC`(s) × 1000 ——
     两侧各写一个数、只改一边会静默错位，判据直接对齐两个文件；
     数据不足窗口时图注必须照实写「请求 X / 实际 N.NN 年 / 按全部显示」
  ⑩ 路由注册：/api/pepb/read 存在于 FrontAPI router
  ⑪ 无落盘：模块源码不含任何 open(...,"w"/"a") 写文件调用
  ⑫ canvas 真渲染（node 抽真函数跑）：6 条曲线 + 左轴 5 档**价格刻度** +
     统计栏 + 口径注按 PE/PB 分叉（PB 的图注不得出现 TTM）+
     剔除提示独占 .pepb-drop 红色元素（dropped=0 时必须收起）+ 空态零绘制
  ⑬ 倍率标签避让：带线末端几乎重合时 5 个 ×标签仍两两分开 ≥11px 且不出绘图区
  ⑭ 指数链路（打桩 HTTP，不联网）：中证官方点和 PE 同源解析、peg 缺失/基点
     占位行剔除并计数、denom = 点位/PE、is_index / source / pb_available、
     coverage.truncated、回调参数（6 位代码 + YYYYMMDD 区间）
  ⑮ 数据不足窗口（用户口径：按全部显示）：个股与指数共用同一套 coverage —
     短序列 truncated=True 且 actual_years 照实算；满窗口时为 False
  ⑯ 港股链路（**打桩取数，不联网**）：代码补零到 5 位、服务端降序翻成升序、
     亏损期剔除、indicator/pb_label 走港股口径（PB(年报) 而非 MRQ）、
     source=tdxhk / pb_available=True、整段亏损给「画不出估值带」、传输层
     异常收敛成 DataFetchError、网关地址 SSOT 来自 eltdx（不写死域名）

测试数据全部由内存打桩提供（不联网、不写任何生产数据文件）：
  交易日 = 2024-01-02 / 01-03 / 01-04(亏损) / 01-05 / 01-08 / 01-09(无收盘)
  估值(PE) = 20 / 25 / -8 / 30 / 40 / 50
  收盘     = 100 / 100 / 100 / 120 / 200 / (缺失)
  ⇒ 保留 4 天：01-02(20,100,denom=5) 01-03(25,100,4) 01-05(30,120,4) 01-08(40,200,5)
  ⇒ dropped = 2（01-04 亏损 + 01-09 无价）
  ⇒ min=20 max=40 median=(25+30)/2=27.5 pct=100% mults=[20, 23.75, 27.5, 31.25, 35]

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
    # 指数量级的三道拒绝都在**取数之前**（族级判定 + kind 判定），所以下面的
    # 用例零网络开销：离线 / 无 requests 环境也必须报得准。
    cases = [
        (("sz", "399001", "pe", "10Y"), "深证成指（深证系）无源必须拒绝"),
        (("sz", "399006", "pe", "10Y"), "创业板指（国证系）无源必须拒绝"),
        (("sh", "880301", "pe", "10Y"), "通达信板块指数无源必须拒绝"),
        (("sh", "881130", "pb", "10Y"), "未映射申万的 881 行业指数要 PB 必须拒绝（F10 只有当日快照）"),
        (("sh", "000300", "pb", "10Y"), "指数要 PB 必须拒绝（官方无 PB 日频）"),
        (("bj", "899050", "pb", "10Y"), "北证50 要 PB 必须拒绝"),
        (("hk", "HSI", "pe", "10Y"), "港股指数必须拒绝（无估值源）"),
        (("hk", "123456", "pe", "10Y"), "超长港股代码必须拒绝"),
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

    # 港股有链之后，「先判市场再判长度」的落点变成指数与超长代码两类：
    # 港股指数要指向「指数没有日频估值源」，而不是笼统的「市场不支持」
    try:
        AppPEPB.call_pepb("hk", "HSI", "pe", "10Y")
    except DataFetchError as exc:
        _check("指数" in str(exc) and "估值源" in str(exc),
               f"⑦ 港股指数报错应指向「没有估值源」: {exc}")

    # 拒绝文案必须说清「为什么不行」，不能只给「取数失败」—— 三种原因三种话
    for args, needle in ((("sz", "399001", "pe", "10Y"), "深证系"),
                         (("sh", "880301", "pe", "10Y"), "板块"),
                         (("sh", "000300", "pb", "10Y"), "PB")):
        try:
            AppPEPB.call_pepb(*args)
        except DataFetchError as exc:
            _check(needle in str(exc), f"⑦ {args} 的拒绝文案没提到「{needle}」: {exc}")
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
    # 而 PE(TTM)/PB(MRQ) 仍在面板右端）；**10Y 在左、5Y 在右**（默认窗口排第一，
    # 2026-12-05 用户第二次调序）。写成 DOM 顺序断言，改回去会立刻判红。
    i_title = html.find('id="pepb-title"')
    i_win10 = html.find('id="pepb-win-10y"')
    i_win5 = html.find('id="pepb-win-5y"')
    i_kind = html.find('id="pepb-tab-pe"')
    _check(0 <= i_title < i_win10 < i_win5 < i_kind,
           f"⑨ 窗口签应紧跟标题、10Y 在 5Y 之前、整体排在 PE/PB 之前"
           f"（title={i_title} 10Y={i_win10} 5Y={i_win5} kind={i_kind}）")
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
    # 「默认 10Y 且真的拼进请求」由下面的接线探针从**实发 URL** 验（P3-A/C）：
    # 裸子串 `'var _pepbWindow = "10Y"' in js` 一改等价写法就假红，也看不见实参。
    _check(re.search(r'var\s+key\s*=\s*symbol\s*\+\s*"\s*\|\s*"\s*\+\s*_pepbKind'
                     r'\s*\+\s*"\s*\|\s*"\s*\+\s*_pepbWindow', js) is not None,
           "⑨ 缓存键必须含 window（symbol|kind|window），允许空白写法差异")
    _check("_PEPB_BAND_COLORS" in js, "⑨ 带线配色表缺失")
    for token in ("_pepbKindEnabled", "setPepbPbEnabled", "pepbApplyKind"):
        _check(token in js, f"⑨ 指数 PB 置灰链路缺少 {token}")
    _check('data.source === "tdxhy"' in js and "通达信 F10 行业估值" in js
           and "通达信行业指数点位" in js,
           "⑨ 881 行业指数（source=tdxhy）图注分支缺失")
    _check(".pepb-tab:disabled" in css,
           "⑨ 灰化签需要 CSS 规则（disabled 要看得出来不可点）")

    # 港股（v1.7）：个股放开、**指数仍灰**；口径标签走后端 pb_label —— 港股是个股
    # PB(年报)、A 股是 PB(MRQ)，前端写死任何一个字面量都会在两个市场之间串味。
    # 判据用**行为断言**（抽真函数体交 node 执行），不用裸子串：等价改写会假红、
    # 注释里出现同名串会假绿（P3-③）。pb_label 的契约由 ⑯ 的 pbTab 行为断言覆盖。
    av, av_err = _run_availability()
    if av is None:
        if av_err and av_err.startswith("SKIP"):
            print(f"[SKIP] ⑨ 按钮可用性矩阵（{av_err}）")
        else:
            _check(False, f"⑨ 可用性矩阵执行失败: {av_err}")
    else:
        _check(av["a_stock"] is True and av["a_index"] is True
               and av["ds_index"] is True,
               f"⑨ A 股个股 / A 股指数 / 中证扩展指数都应可用: {av}")
        _check(av["hk_stock"] is True,
               f"⑨ 港股个股必须放开（v1.7）: {av}")
        _check(av["hk_index"] is False,
               f"⑨ 港股指数必须灰化（恒生系没有日频估值源）: {av}")
        _check(av["futures"] is False and av["no_chart"] is False,
               f"⑨ 期货页 / 无图表必须灰化: {av}")
        _check(av["weekly"] is True,
               f"⑨ PE/PB Band 不要求日K（固定窗口估值序列）: {av}")

    # 接线级：market 必须真的从 loadPepbData 传到 PB 签（复审 P3-A）。
    # ⑯ 那种「直接调 setPepbPbEnabled(ok, market)」的 harness 看不见实参 ——
    # 把调用点的 `, market` 删掉时它仍然全绿；这里跑真 loadPepbData，桩 fetch
    # 不 settle，断言「请求发出前」签上的口径，以及实发 URL（顺带钉默认窗口）。
    wr, wr_err = _run_wiring()
    if wr is None:
        if wr_err and wr_err.startswith("SKIP"):
            print(f"[SKIP] ⑨ 接线探针（{wr_err}）")
        else:
            _check(False, f"⑨ 接线探针执行失败: {wr_err}")
    else:
        hk_pre, sh_pre = wr["hk_stock"], wr["a_stock"]
        _check(hk_pre["text"] == "PB(年报)",
               "⑨ 港股个股请求发出前：签文本必须是 PB(年报)（market 实参漏传会退回 MRQ）: "
               f"{hk_pre}")
        _check("年报" in hk_pre["title"] and "MRQ" not in hk_pre["title"],
               f"⑨ 港股个股请求发出前：title 必须写年报、不得残留 MRQ: {hk_pre['title']!r}")
        _check(sh_pre["text"] == "PB(MRQ)" and "最新报告期净资产" in sh_pre["title"],
               f"⑨ A 股个股请求发出前：签与 title 应保持 MRQ 口径: {sh_pre}")
        _check(hk_pre["url"] == "/api/pepb/read?market=hk&code=00700&kind=pe&window=10Y",
               f"⑨ 港股请求 URL 不对（默认窗口须为 10Y、代码须去掉市场前缀）: {hk_pre['url']!r}")
        _check(sh_pre["url"] == "/api/pepb/read?market=sh&code=600519&kind=pe&window=10Y",
               f"⑨ A 股请求 URL 不对: {sh_pre['url']!r}")
        _check(wr["hk_index"]["disabled"] is True
               and "不可用" in wr["hk_index"]["title"],
               f"⑨ 港股指数：PB 签必须置灰并写不可用原因: {wr['hk_index']}")
        _check(wr["futures"]["empty"].startswith("期货不适用"),
               f"⑨ 期货页：loadPepbData 必须早退给「期货不适用」: {wr['futures']}")
        # 取数失败（走 .catch → pepbShowEmpty）后签上口径不许被冲掉/改写
        _check(wr["fail_hk"]["text"] == "PB(年报)"
               and "年报" in wr["fail_hk"]["title"],
               f"⑨ 港股取数失败后：签与 title 仍须是年报口径（空态不覆盖 PB 签）: "
               f"{wr['fail_hk']}")
        _check(wr["fail_sh"]["text"] == "PB(MRQ)"
               and "最新报告期净资产" in wr["fail_sh"]["title"],
               f"⑨ A 股取数失败后：签与 title 仍须是 MRQ 口径: {wr['fail_sh']}")
        # 港股个股 → 港股指数：灰签上不许残留 PB(年报)
        _check(wr["hk_then_index"]["text"] == "PB(MRQ)"
               and wr["hk_then_index"]["disabled"] is True,
               "⑨ 港股个股切到港股指数后：灰签文本必须复位（不许残留 PB(年报)）: "
               f"{wr['hk_then_index']}")

    # 会话缓存必须带时间戳并按 300s 过期（2026-12-06 复审 P2-2）：原先只按条数
    # 上限整表清、没有 TTL ⇒ 不刷新 SPA 就永远渲染会话里那一份旧序列，后端也没有
    # 能穿透它的强刷口（原 ?nocache=1 于同日删除：前端从未接线，清了也看不见）。
    _check("_PEB_CACHE_TTL" in js, "⑨ 前端会话缓存缺少 TTL 常量（会一直显示旧序列）")
    # 读写两端用锚定正则：空格/换行等价改写不该假红，但「忘了带 ts」必须红
    _check(re.search(r"Date\.now\(\)\s*-\s*cached\.ts\s*\)\s*<\s*_PEB_CACHE_TTL", js)
           is not None,
           "⑨ 读会话缓存时必须按 (Date.now() - cached.ts) 判过期")
    _check(re.search(r"_pepbCache\s*\[\s*key\s*\]\s*=\s*\{\s*ts\s*:\s*Date\.now\(\)", js)
           is not None,
           "⑨ 写入会话缓存时必须连 ts 一起写（只存返回体会让 TTL 判据失效）")
    # 数值分隔符容错：JS 的 300_000 / Python 的 300_000.0 都是合法写法，
    # (\d+) 只会截到 300 —— 判据不报「写法非法」而是报「TTL 不对齐」，
    # 排查方向直接跑偏。两端都允许下划线，取值前统一剥掉。
    ttl_m = re.search(r"var\s+_PEB_CACHE_TTL\s*=\s*(\d[\d_]*)\s*;", js)
    pb_src = io.open(os.path.join(REPO_ROOT, "App", "AppPEPB.py"), encoding="utf-8").read()
    srv_m = re.search(r"_CACHE_TTL_SEC\s*=\s*([\d_.]+)", pb_src)
    # 解析失败 ≠ 数值不对齐：用 _check 的返回值做守卫。常量换写法（科学
    # 计数法、类型注解、改名）都会让 re.search 落空，若与对齐判据混在一条
    # 或并行报出，错误会指向「TTL 不一致」，把人引到错的文件里去。
    if _check(ttl_m is not None and srv_m is not None,
              "⑨ 没解析到 TTL 常量——前端需 `var _PEB_CACHE_TTL = <数字>;`，"
              "后端需 `_CACHE_TTL_SEC = <数字>`"):
        _check(int(ttl_m.group(1).replace("_", ""))
               == float(srv_m.group(1).replace("_", "")) * 1000,
               "⑨ 前端会话缓存 TTL 必须与后端 _CACHE_TTL_SEC 对齐（ms = s × 1000）")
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
    # `json.dump(` 才算落盘：`json.dumps(` 是内存序列化（v6 的长连接要把请求体
    # 编成 bytes，量词用 substring 会把它误判成写文件）。
    suspicious = [ln.strip() for ln in src.splitlines()
                  if ("open(" in ln or ".write(" in ln
                      or re.search(r"json\.dump\(", ln))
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
 "pepb-note", "pepb-note-main", "pepb-note-drop", "pepb-empty",
 "pepb-tab-pb"].forEach(mkEl);
// PB 切换签在 HTML 里自带「PB(MRQ)」文案 —— 后端没下发 pb_label 时不许被改写，
// 所以这里先按上线初值种好，才能验证「有下发才改、置灰态不改 title」。
els["pepb-tab-pb"].textContent = "PB(MRQ)";
els["pepb-tab-pb"].title = "PB-Band（置灰态原始 title）";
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
// setPepbPbEnabled 会写这个开关；harness 只需要它存在
var _pepbKindEnabled = {pe: true, pb: true};
%FUNCS%
var DATA = %DATA%;
// ①「取数前 / 取数失败」态：loadPepbData 在发请求前先调 setPepbPbEnabled。
//    先按 HTML 初值复位，再调一次，记下 render 之前签长什么样 —— 港股失败态
//    若停在这里的 MRQ 口径就是错的（P3-① 的可达路径）。
els["pepb-tab-pb"].textContent = "PB(MRQ)";
els["pepb-tab-pb"].title = "PB-Band（PB-MRQ：分母为最新报告期净资产）";
setPepbPbEnabled(DATA.__disablePbTab !== true, DATA.__market || "");
var pre = {text: els["pepb-tab-pb"].textContent, title: els["pepb-tab-pb"].title};
// ② 复位成 harness 基线，再跑 render（置灰态由 __disablePbTab 模拟）
els["pepb-tab-pb"].textContent = "PB(MRQ)";
els["pepb-tab-pb"].title = "PB-Band（置灰态原始 title）";
els["pepb-tab-pb"].disabled = (DATA.__disablePbTab === true);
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
    pbTab: {text: els["pepb-tab-pb"].textContent, title: els["pepb-tab-pb"].title},
    // 「请求发出前 / 取数失败」态的签（renderPepbChart 未执行时的样子）
    pbTabPre: pre,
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
    # 同区块内的辅助函数一并抽出来，否则 harness 里会抛 ReferenceError：
    #   · pepbShowEmpty —— 空数据分支会调；
    #   · pepbPbDenom / setPepbPbEnabled —— PB 签口径与可用性，P3-① 要单独验；
    funcs = []
    for name in ("pepbPbDenom", "setPepbPbEnabled", "pepbShowEmpty"):
        fn = _extract_fn(src, name)
        if fn is None:
            return None, "抽不到 " + name
        funcs.append(fn)
    funcs.append(body)
    code = (_PEPB_RENDER_HARNESS
            .replace("%FUNCS%", "\n".join(funcs))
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


# ── 按钮可用性矩阵（抽 dataBtnAvailability 真函数体执行）─────────────────
# 原先 ⑨ 用 `'market === "hk" && isIndex' in js` 这类裸子串断言，功能没坏也会红
# （改成先算 hkNoSource 再引用就假红）、注释里写同样字符串又会假绿（P3-③）。
# 这里按 §4.3 的手法直接跑真函数，矩阵覆盖「谁该亮 / 谁该灰」。
_AVAIL_HARNESS = r"""
var currentFreq = "d";
var chartData = null;
function isFuturesMode() { return false; }
%FN%
function probe(market, isIndex, futures, hasChart, freq) {
    // hasChart 缺省 = true（只有显式传 false 才模拟「没打开图表」）
    chartData = (hasChart === false)
        ? null
        : {meta: {market: market, is_index: isIndex, symbol: market + "000001"}};
    currentFreq = freq || "d";
    return dataBtnAvailability(futures).pepb;
}
console.log(JSON.stringify({
    a_stock: probe("sh", false, false),
    a_index: probe("sh", true, false),
    ds_index: probe("ds", true, false),
    hk_stock: probe("hk", false, false),
    hk_index: probe("hk", true, false),
    futures: probe("futures", false, true),
    no_chart: probe("", false, false, false),
    weekly: probe("sh", false, false, true, "w")
}));
"""


def _run_availability():
    """抽 `dataBtnAvailability` 真函数体跑 node → (矩阵 dict, error)。"""
    node = _find_node()
    if not node:
        return None, "SKIP: 无 node"
    js_path = os.path.join(REPO_ROOT, "Frontend", "app.js")
    with io.open(js_path, encoding="utf-8", newline="") as f:
        src = f.read().replace("\r\n", "\n")
    fn = _extract_fn(src, "dataBtnAvailability")
    if fn is None:
        return None, "抽不到 dataBtnAvailability"
    tmpdir = tempfile.mkdtemp(prefix="pepb_avail_")
    jf = os.path.join(tmpdir, "harness.js")
    try:
        with io.open(jf, "w", encoding="utf-8") as f:
            f.write(_AVAIL_HARNESS.replace("%FN%", fn))
        proc = subprocess.run([node, jf], capture_output=True, text=True,
                              timeout=60)
        if proc.returncode != 0:
            return None, (proc.stderr or proc.stdout)[:300]
        return json.loads(proc.stdout.strip().splitlines()[-1]), None
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ── 接线级探针：loadPepbData → setPepbPbEnabled 的实参有没有接上 ──────────
# ⑯ 的 harness 是**直接调** `setPepbPbEnabled(ok, market)`，测的是「函数内部口径
# 对不对」；把 `loadPepbData` 里的 `, market` 删掉，那种断言仍然全绿（复审 m5：
# rc=0 / 0 失败）。这里抽 `loadPepbData` 真函数体跑 node，桩 `fetch` 只记录 URL、
# 不 settle，断言的是「请求发出前签上写的是哪个口径」——参数没接上就会红。
_PEPB_WIRING_HARNESS = r"""
var els = {};
function mkEl(id) {
    els[id] = {textContent: "", title: "", style: {}, disabled: false, _id: id};
    return els[id];
}
["pepb-tab-pe", "pepb-tab-pb", "pepb-title", "pepb-l-current", "pepb-empty",
 "pepb-chart", "pepb-current", "pepb-min", "pepb-max", "pepb-pct",
 "pepb-note-main", "pepb-note-drop"].forEach(mkEl);
els["pepb-chart"].getContext = function() { return {clearRect: function() {}}; };
var document = {getElementById: function(id) { return els[id] || null; }};
var chartData = null;
var _pepbKind = "pe";
var _pepbWindow = "10Y";      // 默认窗口，同时用来验「10Y 真的发出去」
var _pepbCache = {};
var _PEB_CACHE_TTL = 300000;
var _PEB_CACHE_MAX = 12;
var _pepbKindEnabled = {pe: true, pb: true};
var _lastUrl = null;
var _fetchMode = "pending";
// pending：请求发出但永不 settle（加载中/失败态停留点）；fail：同步 reject
// （走 .catch → pepbShowEmpty，用来验空态不覆盖 PB 签）
function fetch(url) {
    _lastUrl = url;
    if (_fetchMode === "fail") {
        var p = {then: function() { return p; },
                 catch: function(cb) { cb(new Error("boom")); return p; }};
        return p;
    }
    return new Promise(function() {});
}
%FUNCS%
function resetUi() {
    els["pepb-tab-pb"].textContent = "PB(MRQ)";        // HTML 初值
    els["pepb-tab-pb"].title = "PB-Band（PB-MRQ：分母为最新报告期净资产）";
    els["pepb-tab-pb"].disabled = false;
    els["pepb-empty"].textContent = "";
}
function run(meta, kind, mode) {
    resetUi();
    _lastUrl = null;
    _pepbKind = kind || "pe";
    _fetchMode = mode || "pending";
    chartData = {meta: meta};
    loadPepbData();
    return {
        text: els["pepb-tab-pb"].textContent,
        title: els["pepb-tab-pb"].title,
        disabled: els["pepb-tab-pb"].disabled,
        url: _lastUrl,
        empty: els["pepb-empty"].textContent
    };
}
console.log(JSON.stringify({
    hk_stock: run({market: "hk", symbol: "hk00700", is_index: false}),
    a_stock: run({market: "sh", symbol: "sh600519", is_index: false}),
    hk_index: run({market: "hk", symbol: "hkHSI", is_index: true}),
    futures: run({market: "futures", symbol: "futuresRB0", is_index: false}),
    fail_hk: run({market: "hk", symbol: "hk00700", is_index: false}, "pb", "fail"),
    fail_sh: run({market: "sh", symbol: "sh600519", is_index: false}, "pb", "fail"),
    // 序列：港股个股（签已写成 PB(年报)）→ 不刷新页面切港股指数。
    // 置灰分支若不复位签文本，灰签上会残留 PB(年报)（复审 P3-B）。
    hk_then_index: (function() {
        run({market: "hk", symbol: "hk00700", is_index: false});
        chartData = {meta: {market: "hk", symbol: "hkHSI", is_index: true}};
        loadPepbData();
        return {
            text: els["pepb-tab-pb"].textContent,
            title: els["pepb-tab-pb"].title,
            disabled: els["pepb-tab-pb"].disabled
        };
    })()
}));
"""


def _run_wiring():
    """抽 `loadPepbData` 真函数体跑 node → (场景 dict, error)。"""
    node = _find_node()
    if not node:
        return None, "SKIP: 无 node"
    js_path = os.path.join(REPO_ROOT, "Frontend", "app.js")
    with io.open(js_path, encoding="utf-8", newline="") as f:
        src = f.read().replace("\r\n", "\n")
    funcs = []
    for name in ("pepbPbDenom", "setPepbPbEnabled", "pepbShowEmpty",
                 "pepbApplyKind", "loadPepbData"):
        fn = _extract_fn(src, name)
        if fn is None:
            return None, "抽不到 " + name
        funcs.append(fn)
    tmpdir = tempfile.mkdtemp(prefix="pepb_wiring_")
    jf = os.path.join(tmpdir, "harness.js")
    try:
        with io.open(jf, "w", encoding="utf-8") as f:
            f.write(_PEPB_WIRING_HARNESS.replace("%FUNCS%", "\n".join(funcs)))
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

    # 指数口径必须与个股图注分叉：价格是官方点位、没有报告期台阶、剔除措辞是
    # 「无估值」而不是「亏损/无价」（指数不会亏损）—— 同一句话套两种标的就错了。
    idxd = dict(_SAMPLE_RENDER)
    idxd["is_index"] = True
    idxd["source"] = "csindex"
    idxd["pb_available"] = False
    idxd["stats"] = dict(_SAMPLE_RENDER["stats"])
    idxd["stats"]["dropped_reason"] = "无估值"
    res_idx, err_idx = _run_render(idxd)
    if res_idx is None:
        _check(False, f"⑫ 指数口径渲染失败: {err_idx}")
    else:
        idx_note = res_idx["note"]
        _check("官方点位" in idx_note,
               f"⑫ 指数图注价格口径应为官方点位: {idx_note[:120]}")
        _check("台阶" not in idx_note,
               f"⑫ 指数图注不得写「台阶」（指数分母连续微变，无报告期台阶）: {idx_note[:140]}")
        _check("中证指数公司" in idx_note,
               f"⑫ 指数图注应标明 PE 来源: {idx_note[:140]}")
        _check("剔除无估值 2 天" in idx_note,
               f"⑫ 指数剔除措辞应为「无估值」: {res_idx['noteDrop']!r}")

    # 数据不足窗口：图注必须写「请求 10Y / 实际 N.NN 年 / 按全部显示」，
    # 否则用户会以为图上就是满 10 年（次新股、科创50、北证50 都是这种情形）。
    tr = dict(_SAMPLE_RENDER)
    tr["coverage"] = {"requested": "10Y", "requested_years": 10,
                      "requested_start": "2016/12/04", "actual_start": "2020/07/16",
                      "actual_years": 6.38, "truncated": True}
    res_tr, err_tr = _run_render(tr)
    if res_tr is None:
        _check(False, f"⑫ 截短图注渲染失败: {err_tr}")
    else:
        tr_note = res_tr["noteMain"]
        _check("请求 10Y" in tr_note and "2020/07/16" in tr_note
               and "6.38" in tr_note and "按全部显示" in tr_note,
               f"⑫ 截短图注未按实情写（请求/实际起点/年数/按全部显示）: {tr_note[:160]}")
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


# ── ⑭ 指数链路（打桩 HTTP，不联网）────────────────────────────────────
_INDEX_ROWS = [
    # 年轻指数会在 startDate 位置插一行基点占位（close=1000、peg=null）
    {"tradeDate": "20161205", "close": 1000.0, "peg": None},
    # 官方 PE 首日：真实数据
    {"tradeDate": "20200102", "close": 1000.0, "peg": 25.0},
    {"tradeDate": "20200103", "close": 1100.0, "peg": 22.0},
    {"tradeDate": "20200106", "close": 900.0, "peg": 0},      # peg=0 → 剔除
    {"tradeDate": "20200107", "close": 1200.0, "peg": 40.0},
]


def test_index_chain():
    """⑭ 中证指数：同源同日解析 + 剔除 + denom + 能力字段 + 请求参数。"""
    # ① 族群判定（纯逻辑，SSOT 在本函数里）
    for market, code in (("sh", "000300"), ("sh", "000001"), ("ds", "932000"),
                         ("bj", "899050")):
        src, why = AppPEPB._index_pe_source(market, code)
        _check(src == "csindex" and why is None,
               f"⑭ {market}{code} 应判为有官方 PE 源: {(src, why)}")
    for market, code in (("sz", "399001"), ("sz", "399317"), ("sh", "880301")):
        src, why = AppPEPB._index_pe_source(market, code)
        _check(src is None and why, f"⑭ {market}{code} 应判为无源: {(src, why)}")
    # 881xxx（板块指数2/3 的行业指数）两条链：映射到申万行业指数的走 sw
    # （PE/PB 都有，最长 10 年），未映射 / F1 < 0.70 的走通达信 F10 行业 PE 链
    src, why = AppPEPB._index_pe_source("sh", "881388")
    _check(src == "sw" and why is None,
           f"⑭ sh881388（映射到申万 857831 股份制银行Ⅲ）应判为 sw 源: {(src, why)}")
    src, why = AppPEPB._index_pe_source("sh", "881130")
    _check(src == "tdxhy" and why is None,
           f"⑭ sh881130（酿酒 F1≈0.69 < 0.70，未映射）应判为 tdxhy 源: {(src, why)}")

    # ② 全链路（打桩 HTTP）
    calls = []
    orig = AppPEPB._index_http_get

    def fake_get(params):
        calls.append(dict(params))
        return {"code": "200", "success": True,
                "data": [dict(r) for r in _INDEX_ROWS]}

    AppPEPB._index_http_get = fake_get
    AppPEPB.clear_cache()
    try:
        d = AppPEPB.call_pepb("sh", "000300", "pe", "10Y")
    finally:
        AppPEPB._index_http_get = orig
        AppPEPB.clear_cache()

    _check(len(calls) == 1, f"⑭ 指数应只发一次请求，实际 {len(calls)} 次")
    q = calls[0] if calls else {}
    _check(q.get("indexCode") == "000300", f"⑭ 请求应带 6 位 indexCode: {q}")
    for key in ("startDate", "endDate"):
        v = str(q.get(key, ""))
        _check(len(v) == 8 and v.isdigit(), f"⑭ {key} 应为 YYYYMMDD: {v!r}")
    if str(q.get("startDate", "")).isdigit() and str(q.get("endDate", "")).isdigit():
        _check(int(q["endDate"]) > int(q["startDate"]), f"⑭ 区间方向反了: {q}")

    _check(d["dates"] == ["2020/01/02", "2020/01/03", "2020/01/07"],
           f"⑭ 基点点位/无 peg 行应被剔除: {d['dates']}")
    _check(d["close"] == [1000.0, 1100.0, 1200.0], f"⑭ 点位序列不对: {d['close']}")
    _check(d["value"] == [25.0, 22.0, 40.0], f"⑭ 官方 PE 序列不对: {d['value']}")
    _check(d["denom"] == [40.0, 50.0, 30.0],
           f"⑭ 指数隐含分母应为 点位/PE: {d['denom']}")
    # 三档样本 [22,25,40]：E=22、C=中位 25、step=1.5
    _check(d["mults"] == [22.0, 23.5, 25.0, 26.5, 28.0],
           f"⑭ 指数分档不对: {d['mults']}")
    _check(d["is_index"] is True and d["source"] == "csindex",
           f"⑭ 标的类型/取数链标注不对: {d['is_index']}/{d['source']}")
    _check(d["pb_available"] is False, "⑭ 指数必须标注 pb_available=False")
    s = d["stats"]
    _check(s["dropped"] == 2 and s["dropped_reason"] == "无估值",
           f"⑭ 剔除计数/措辞不对: {s['dropped']}/{s['dropped_reason']}")
    _check(d["coverage"]["truncated"] is True,
           f"⑭ 只有 3 天数据却判成满 10Y: {d['coverage']}")
    print("[PASS] ⑭ 指数链路")


# ── ⑭b 通达信 881 行业指数链路（打桩 F10/日线，不联网）──────────────
_TDXHY_ROWS = [
    {"T001": "881130", "T002": "酿酒", "T003": "2026-06-29", "T004": 10.0},
    {"T001": "881130", "T002": "酿酒", "T003": "2026-06-30", "T004": -2.0},  # 行业亏损 → 剔除
    {"T001": "881130", "T002": "酿酒", "T003": "2026-07-01", "T004": 12.0},
    {"T001": "881130", "T002": "酿酒", "T003": "2026-07-02", "T004": 14.0},
    {"T001": "881130", "T002": "酿酒", "T003": "2026-07-03", "T004": 16.0},  # 无点位 → 剔除
]
_TDXHY_CLOSE = {
    "2026-06-29": 100.0,
    "2026-06-30": 100.0,
    "2026-07-01": 120.0,
    "2026-07-02": 140.0,
}


def test_tdxhy_chain():
    """⑭b sh881xxx（板块指数2/3）：F10 行业 PE + 日线点位对齐、剔除、口径字段。"""
    calls = []

    class _RS:
        def __init__(self, rows):
            self.rows = tuple(dict(r) for r in rows)

    class _Resp:
        def __init__(self, rows, err=0):
            self.error_code = err
            self.result_sets = (_RS([]), _RS(rows))

    class _Client:
        def params(self, entry, *params):
            calls.append((entry, params))
            return _Resp(_TDXHY_ROWS)

    class _ErrClient:
        def params(self, entry, *params):
            return _Resp([], err=5)

    orig_client = AppPEPB._tdxhy_client
    orig_close = AppPEPB._fetch_close_map
    AppPEPB._tdxhy_client = lambda: _Client()
    AppPEPB._fetch_close_map = lambda symbol: dict(_TDXHY_CLOSE)
    AppPEPB.clear_cache()
    try:
        d = AppPEPB.call_pepb("sh", "881130", "pe", "10Y")
    finally:
        AppPEPB._tdxhy_client = orig_client
        AppPEPB._fetch_close_map = orig_close
        AppPEPB.clear_cache()

    _check(calls == [("CWServ.skef10_hy_hydw_gzsppm", ("01", "881130", "o"))],
           f"⑭b F10 行业估值请求参数不对: {calls}")
    _check(d["dates"] == ["2026/06/29", "2026/07/01", "2026/07/02"],
           f"⑭b 亏损期/无点位应被剔除: {d['dates']}")
    _check(d["close"] == [100.0, 120.0, 140.0],
           f"⑭b 指数点位序列不对: {d['close']}")
    _check(d["value"] == [10.0, 12.0, 14.0],
           f"⑭b 行业 PE 序列不对: {d['value']}")
    _check(d["denom"] == [10.0, 10.0, 10.0],
           f"⑭b 隐含分母应为 点位/PE: {d['denom']}")
    _check(d["mults"] == [10.0, 11.0, 12.0, 13.0, 14.0],
           f"⑭b 行业指数分档不对: {d['mults']}")
    _check(d["is_index"] is True and d["source"] == "tdxhy",
           f"⑭b 标的类型/取数链标注不对: {d['is_index']}/{d['source']}")
    _check(d["pb_available"] is False, "⑭b 881 行业指数必须标注 pb_available=False")
    _check(d["indicator"] == "PE(TTM)", f"⑭b 指标标签应为 PE(TTM): {d['indicator']}")
    s = d["stats"]
    _check(s["dropped"] == 2 and s["dropped_reason"] == "亏损/无估值",
           f"⑭b 剔除计数/措辞不对: {s['dropped']}/{s['dropped_reason']}")
    _check(d["coverage"]["truncated"] is True,
           f"⑭b 半年数据却判成满 10Y: {d['coverage']}")
    _check(0 < d["coverage"]["actual_years"] < 0.1,
           f"⑭b actual_years 算错: {d['coverage']}")

    # 网关 ErrorCode != 0 → 领域异常（不裸抛）
    AppPEPB._tdxhy_client = lambda: _ErrClient()
    AppPEPB.clear_cache()
    try:
        try:
            AppPEPB.call_pepb("sh", "881130", "pe", "10Y")
        except DataFetchError as exc:
            _check("行业估值网关拒绝" in str(exc) and "ErrorCode=5" in str(exc),
                   f"⑭b 网关拒绝文案不对: {exc}")
        else:
            _check(False, "⑭b 网关 ErrorCode != 0 时没有抛错")
    finally:
        AppPEPB._tdxhy_client = orig_client
        AppPEPB.clear_cache()

    # 源码级：入口/前缀常量单一来源
    src = io.open(os.path.join(REPO_ROOT, "App", "AppPEPB.py"), encoding="utf-8").read()
    _check("_TDXHY_ENTRY" in src and "CWServ.skef10_hy_hydw_gzsppm" in src
           and "_tdxhy_client" in src, "⑭b 通达信行业链接线缺失")
    print("[PASS] ⑭b 通达信 881 行业指数链路")


# ── ⑭c 881 → 申万行业指数链路（打桩 HTTP/日线，不联网）──────────────────
_SW_ROWS = [
    # 服务端按日期降序给，_fetch_sw_series 必须翻成升序
    {"swindexcode": "801951", "swindexname": "煤炭开采", "bargaindate": "2026-07-03T08:00:00+08:00", "pe": "16.0", "pb": "1.8"},
    {"swindexcode": "801951", "swindexname": "煤炭开采", "bargaindate": "2026-07-02T08:00:00+08:00", "pe": "14.0", "pb": "1.6"},
    {"swindexcode": "801951", "swindexname": "煤炭开采", "bargaindate": "2026-07-01T08:00:00+08:00", "pe": "-2.0", "pb": "1.5"},  # 亏损期 → 剔除
    {"swindexcode": "801951", "swindexname": "煤炭开采", "bargaindate": "2026-06-30T08:00:00+08:00", "pe": "10.0", "pb": None},   # PB 缺失
    {"swindexcode": "801951", "swindexname": "Imp_计算机", "bargaindate": "2016-12-28T08:00:00+08:00", "pe": "40.0", "pb": "5.0"},  # 旧版异行业 → 剔除
    {"swindexcode": "801951", "swindexname": "煤炭开采", "bargaindate": "2026-06-29T08:00:00+08:00", "pe": "12.0", "pb": "1.4"},   # 无点位 → 剔除
]
_SW_CLOSE = {
    "2026-06-30": 100.0,
    "2026-07-01": 120.0,
    "2026-07-02": 140.0,
    "2026-07-03": 160.0,
}


def test_sw_chain():
    """⑭c 881→申万行业指数：降序翻升序 / Imp_ 行剔除 / PE PB 双指标 / 口径字段。"""
    calls = []

    def fake_http(params):
        calls.append(dict(params))
        return {"code": "200", "data": {"count": len(_SW_ROWS),
                                        "results": [dict(r) for r in _SW_ROWS]}}

    orig_http = AppPEPB._sw_http_get
    orig_close = AppPEPB._fetch_close_map
    AppPEPB._sw_http_get = fake_http
    AppPEPB._fetch_close_map = lambda symbol: dict(_SW_CLOSE)
    AppPEPB.clear_cache()
    try:
        pe = AppPEPB.call_pepb("sh", "881002", "pe", "10Y")
        pb = AppPEPB.call_pepb("sh", "881002", "pb", "10Y")
    finally:
        AppPEPB._sw_http_get = orig_http
        AppPEPB._fetch_close_map = orig_close
        AppPEPB.clear_cache()

    _check(len(calls) == 2 and calls[0].get("swindexcode") == "801951"
           and calls[0].get("index_type") == "二级行业" and calls[0].get("type") == "DAY"
           and calls[0].get("page_size") == str(AppPEPB._SW_PAGE_SIZE),
           f"⑭c 申万请求参数不对: {calls[:1]}")
    _check(len(calls[0].get("start_date", "")) == 10
           and calls[0].get("start_date", "") < calls[0].get("end_date", ""),
           f"⑭c 日期区间应为 YYYY-MM-DD 且 start<end: {calls[0]}")

    _check(pe["dates"] == ["2026/06/30", "2026/07/02", "2026/07/03"],
           f"⑭c 降序未翻正 / 剔除不对（Imp_ 行、亏损、无点位）: {pe['dates']}")
    _check(pe["close"] == [100.0, 140.0, 160.0], f"⑭c 881 点位不对: {pe['close']}")
    _check(pe["value"] == [10.0, 14.0, 16.0], f"⑭c 申万 PE 序列不对: {pe['value']}")
    _check(pe["denom"] == [10.0, 10.0, 10.0], f"⑭c 隐含分母应为 点位/PE: {pe['denom']}")
    _check(pe["mults"] == [10.0, 12.0, 14.0, 16.0, 18.0], f"⑭c PE 分档不对: {pe['mults']}")
    _check(pe["is_index"] is True and pe["source"] == "sw",
           f"⑭c 标的类型/取数链标注不对: {pe['is_index']}/{pe['source']}")
    _check(pe["pb_available"] is True, "⑭c 881→申万链必须标注 pb_available=True")
    _check(pe["indicator"] == "PE(TTM)" and pe["pb_label"] == "PB(LF)",
           f"⑭c 口径标签不对: {pe['indicator']}/{pe['pb_label']}")
    s = pe["stats"]
    _check(s["dropped"] == 2 and s["dropped_reason"] == "亏损/无估值",
           f"⑭c PE 剔除计数/措辞不对: {s['dropped']}/{s['dropped_reason']}")
    _check(pe["coverage"]["truncated"] is True, f"⑭c 3 天数据却判成满 10Y: {pe['coverage']}")

    _check(pb["dates"] == ["2026/07/01", "2026/07/02", "2026/07/03"],
           f"⑭c PB 缺失行应剔除: {pb['dates']}")
    _check(pb["value"] == [1.5, 1.6, 1.8], f"⑭c 申万 PB 序列不对: {pb['value']}")
    _check(pb["indicator"] == "PB(LF)" and pb["kind"] == "pb", "⑭c PB 口径标签不对")
    _check(pb["denom"] == [80.0, 87.5, 88.888889],
           f"⑭c PB 隐含分母应为 点位/PB: {pb['denom']}")

    # 接口 code != 200 → 领域异常（不裸抛）
    AppPEPB._sw_http_get = lambda params: {"code": "500", "message": "boom"}
    AppPEPB.clear_cache()
    try:
        try:
            AppPEPB.call_pepb("sh", "881002", "pe", "10Y")
        except DataFetchError as exc:
            _check("申万行业指数接口拒绝" in str(exc) and "boom" in str(exc),
                   f"⑭c 接口拒绝文案不对: {exc}")
        else:
            _check(False, "⑭c 接口 code!=200 时没有抛错")
    finally:
        AppPEPB._sw_http_get = orig_http
        AppPEPB.clear_cache()

    # 映射表本体：只收 F1 ≥ 0.70，881002 → 801951，881130 不在表里
    m = AppPEPB._load_sw_map()
    _check(len(m) == 329, f"⑭c 映射表应加载 329 条（F1≥0.70）: {len(m)}")
    _check(m.get("881002", {}).get("sw_code") == "801951"
           and m["881002"]["level"] == 2, f"⑭c 881002 映射不对: {m.get('881002')}")
    _check("881130" not in m, "⑭c 881130（F1<0.70）不应进映射表")
    _check("881388" in m and m["881388"]["level"] == 3,
           f"⑭c 881388 应映射到申万三级: {m.get('881388')}")

    # 数据文件必须能入库：`.gitignore` 的 `App/*.json` 宽规则会把它一并挡下，
    # 必须有排在该宽规则之后的取反行（否则干净克隆缺文件、申万链整体退化）。
    gi_lines = io.open(os.path.join(REPO_ROOT, ".gitignore"),
                       encoding="utf-8").read().splitlines()
    wide = [i for i, s in enumerate(gi_lines) if s.strip() == "App/*.json"]
    neg = [i for i, s in enumerate(gi_lines)
           if s.strip() == "!App/tdxhy_sw_map.json"]
    _check(bool(wide) and bool(neg) and neg[-1] > wide[-1],
           f"⑭c .gitignore 缺 !App/tdxhy_sw_map.json 或排位在 App/*.json 之前: "
           f"wide={wide}, neg={neg}")

    # 扫描门槛：881→申万链用 _SCAN_MIN_DAYS(250)，未映射 881 仍用 60
    from datetime import date as _date, timedelta as _td
    end = _date.today()
    dates100 = [(end - _td(days=99 - i)).isoformat() for i in range(100)]
    values100 = [10.0 + (i % 7) for i in range(100)]
    closes100 = [100.0] * 100
    denoms100 = [round(c / v, 6) for c, v in zip(closes100, values100)]
    fake_series = (dates100, closes100, values100, denoms100, 0,
                   (dates100[-1], values100[-1]), {"raw": 100, "no_close": 0, "non_pos": 0})
    orig_sw_series = AppPEPB._sw_series
    orig_tdxhy_series = AppPEPB._tdxhy_series
    AppPEPB._sw_series = lambda code, kind, window: fake_series
    AppPEPB._tdxhy_series = lambda code, window: fake_series
    try:
        lv_sw = AppPEPB.pepb_scan_levels("sh", "881002", "10Y")
        lv_hy = AppPEPB.pepb_scan_levels("sh", "881130", "10Y")
    finally:
        AppPEPB._sw_series = orig_sw_series
        AppPEPB._tdxhy_series = orig_tdxhy_series
    _check(lv_sw.get("eligible") is False and "250" in lv_sw.get("reason", ""),
           f"⑭c 881→申万链扫描门槛应为 250 天: {lv_sw}")
    _check(lv_hy.get("eligible") is True,
           f"⑭c 未映射 881 扫描门槛应为 60 天（100 点可参评）: {lv_hy}")
    print("[PASS] ⑭c 881→申万行业指数链路")


# ── ⑮ 数据不足窗口（个股与指数同一口径）──────────────────────────────
def test_coverage_truncation():
    """⑮ 请求窗口只是上限：短数据按全部显示，coverage 照实标注。"""
    # ① 个股：打桩序列只有 4 天，请求 10Y → truncated
    restore = _install_stubs()
    AppPEPB.clear_cache()
    try:
        d = AppPEPB.call_pepb("sh", "600519", "pe", "10Y")
    finally:
        restore()
        AppPEPB.clear_cache()
    cov = d["coverage"]
    _check(cov["requested"] == "10Y" and cov["requested_years"] == 10,
           f"⑮ 请求窗口没回显: {cov}")
    _check(cov["truncated"] is True, f"⑮ 4 天数据却判成满 10Y: {cov}")
    _check(cov["actual_start"] == "2024/01/02",
           f"⑮ actual_start 不对: {cov['actual_start']}")
    _check(0 < cov["actual_years"] < 0.1, f"⑮ actual_years 算错: {cov['actual_years']}")

    # ② 指数：打桩一段刚好 10 年的序列 → 不截短
    orig = AppPEPB._index_http_get
    long_rows = [
        {"tradeDate": "20161205", "close": 3000.0, "peg": 12.0},
        {"tradeDate": "20261204", "close": 4000.0, "peg": 13.0},
    ]
    AppPEPB._index_http_get = lambda params: {"data": [dict(r) for r in long_rows]}
    AppPEPB.clear_cache()
    try:
        d2 = AppPEPB.call_pepb("sh", "000300", "pe", "10Y")
    finally:
        AppPEPB._index_http_get = orig
        AppPEPB.clear_cache()
    cov2 = d2["coverage"]
    _check(cov2["truncated"] is False,
           f"⑮ 满 10 年序列被误判成截短: {cov2}")
    _check(9.9 < cov2["actual_years"] < 10.1,
           f"⑮ 满窗口 actual_years 应约 10: {cov2['actual_years']}")
    print("[PASS] ⑮ 数据不足窗口")


# ── ⑯ 港股链路（打桩取数，不联网）────────────────────────────────────
# 样本特意与 A 股那组同值：差别只剩「01-09 有收盘、只剔 01-04 的亏损」。
# 取数层的「服务端降序 → 内部升序」在 _HK_WIRE_ROWS 那一组单独钉。
_HK_ROWS = [
    ("2024-01-02", 100.0, 20.0),
    ("2024-01-03", 100.0, 25.0),
    ("2024-01-04", 100.0, -8.0),     # 亏损期：剔除
    ("2024-01-05", 120.0, 30.0),
    ("2024-01-08", 200.0, 40.0),
    ("2024-01-09", 200.0, 40.0),
]

# 线上原样（**降序**，首行最新）：喂给假 F10Client，验证 `_fetch_hk_series`
# 自己翻成升序，而不是靠调用方兜底。
_HK_WIRE_ROWS = [
    {"N001": "2024-01-09", "N002": 200.0, "N009": 40.0},
    {"N001": "2024-01-04", "N002": 100.0, "N009": -8.0},
    {"N001": "2024-01-02", "N002": 100.0, "N009": 20.0},
]


def _install_hk_stub(rows=None, exc=None):
    """把港股取数换成内存数据；返回 (还原函数, 调用记录)。"""
    orig = AppPEPB._fetch_hk_series
    calls = []

    def fake(code5, kind, window):
        calls.append((code5, kind, window))
        if exc is not None:
            raise exc
        return list(_HK_ROWS if rows is None else rows)

    AppPEPB._fetch_hk_series = fake

    def restore():
        AppPEPB._fetch_hk_series = orig

    return restore, calls


def test_hk_chain():
    """⑯ 港股：补零 / 升序 / 剔除 / 口径标签 / 缓存键归一。"""
    _check(AppPEPB._HK_TAB == {"pe": "PE", "pb": "PB"},
           f"⑯ 港股 tab 参数不是线上枚举 PE/PB: {AppPEPB._HK_TAB}")
    _check(AppPEPB._HK_PERIOD == "D",
           f"⑯ 港股周期参数必须是 D（写成 0 会静默退化成只有末行）: {AppPEPB._HK_PERIOD}")
    _check(AppPEPB._HK_KIND_LABEL.get("pb") == "PB(年报)",
           f"⑯ 港股 PB 口径标签应为 PB(年报)（分母是年报净资产，不是 MRQ）: "
           f"{AppPEPB._HK_KIND_LABEL}")

    # ⓪ 取数层：服务端按日期**降序**给，必须自己翻成升序；参数按线上枚举传。
    #    这一层不能用 `_fetch_hk_series` 的打桩来测（那正是被测对象）。
    seen = {}

    class _RS:
        def __init__(self, rows):
            self.rows = tuple(dict(r) for r in rows)

    class _Resp:
        def __init__(self, code=0, rows=None):
            self.error_code = code
            self.result_sets = (_RS(rows),) if rows is not None else ()

    class _Client:
        def __init__(self, resp):
            self._resp = resp

        def hk_pepb_band(self, code, *, sjfw="", tab_value="", hqzq=""):
            seen.update(code=code, sjfw=sjfw, tab_value=tab_value, hqzq=hqzq)
            return self._resp

    orig_client = AppPEPB._hk_client
    try:
        AppPEPB._hk_client = lambda: _Client(_Resp(rows=_HK_WIRE_ROWS))
        rows = AppPEPB._fetch_hk_series("00700", "pe", "5Y")
        _check([r[0] for r in rows] == ["2024-01-02", "2024-01-04", "2024-01-09"],
               f"⑯ 取数层未把降序响应翻成升序: {rows}")
        _check(seen == {"code": "00700", "sjfw": "5Y", "tab_value": "PE", "hqzq": "D"},
               f"⑯ 港股参数没按线上枚举传（hqzq 写错会静默只回末行）: {seen}")

        # 服务端 ErrorCode != 0（代码不存在 → -1005）必须收敛成领域异常
        AppPEPB._hk_client = lambda: _Client(_Resp(code=-1005))
        try:
            AppPEPB._fetch_hk_series("00000", "pe", "10Y")
        except DataFetchError as exc:
            _check("-1005" in str(exc),
                   f"⑯ 网关 ErrorCode 未进文案（排查时会误判成没这只票）: {exc}")
        else:
            _check(False, "⑯ ErrorCode=-1005 时没有抛错")

        # 旧版依赖（没有 hk_pepb_band）→ 可读的「升级 eltdx」，不是 AttributeError
        class _OldClient:
            pass

        AppPEPB._hk_client = lambda: _OldClient()
        try:
            AppPEPB._fetch_hk_series("00700", "pe", "10Y")
        except DataFetchError as exc:
            _check("eltdx" in str(exc), f"⑯ 缺接口的报错应指向升级 eltdx: {exc}")
        else:
            _check(False, "⑯ 旧版客户端没有 hk_pepb_band 却没抛错")
    finally:
        AppPEPB._hk_client = orig_client

    restore, calls = _install_hk_stub()
    AppPEPB.clear_cache()
    try:
        # ① 4 位写法必须补到 5 位再取数（9926 / 00926 是同一只票）
        d = AppPEPB.call_pepb("hk", "700", "pe", "10Y")
        _check(calls and calls[0][0] == "00700",
               f"⑯ 港股代码未补零到 5 位: {calls}")
        _check(d["symbol"] == "hk00700" and d["market"] == "hk",
               f"⑯ 对外代码未归一: {d['symbol']}")
        _check(d["source"] == "tdxhk", f"⑯ source 应为 tdxhk: {d['source']}")
        _check(d["is_index"] is False and d["pb_available"] is True,
               "⑯ 港股个股必须是 is_index=False / pb_available=True")
        _check(d["indicator"] == "PE(TTM)", f"⑯ 港股 PE 标签不对: {d['indicator']}")
        _check(d["pb_label"] == "PB(年报)",
               f"⑯ 港股 pb_label 应为 PB(年报): {d['pb_label']}")

        # ② 升序 + 亏损期剔除后与 A 股同解
        _check(d["dates"] == ["2024/01/02", "2024/01/03", "2024/01/05",
                              "2024/01/08", "2024/01/09"],
               f"⑯ 升序 / 剔除不对: {d['dates']}")
        _check(d["close"] == [100.0, 100.0, 120.0, 200.0, 200.0],
               f"⑯ 收盘序列不对: {d['close']}")
        _check(d["value"] == [20.0, 25.0, 30.0, 40.0, 40.0],
               f"⑯ 估值序列不对: {d['value']}")
        _check(d["denom"] == [5.0, 4.0, 4.0, 5.0, 5.0],
               f"⑯ 隐含分母不是 close/value: {d['denom']}")
        _check(d["stats"]["dropped"] == 1 and d["stats"]["dropped_reason"] == "亏损期",
               f"⑯ 港股只该剔「亏损期」一天: {d['stats']['dropped']}/"
               f"{d['stats']['dropped_reason']}")

        # ③ 缓存键按补零后的代码算：700 与 00700 是同一只票，只取一次数
        AppPEPB.call_pepb("hk", "00700", "pe", "10Y")
        _check(len(calls) == 1,
               f"⑯ 700 与 00700 应命中同一条缓存（实际取数 {len(calls)} 次）")

        # ④ PB 走另一套序列与另一套标签
        d_pb = AppPEPB.call_pepb("hk", "00700", "pb", "10Y")
        _check(d_pb["indicator"] == "PB(年报)",
               f"⑯ 港股 PB 的 indicator 应为 PB(年报): {d_pb['indicator']}")
        _check(len(calls) == 2, "⑯ PB 是另一套序列，不该命中 PE 的缓存")
    finally:
        restore()
        AppPEPB.clear_cache()

    # ⑤ 整段亏损：报「画不出估值带」，而不是「没有序列 / 取数失败」
    restore, _calls = _install_hk_stub(
        rows=[("2024-01-02", 100.0, -8.0), ("2024-01-03", 100.0, -9.0)])
    AppPEPB.clear_cache()
    try:
        AppPEPB.call_pepb("hk", "09926", "pe", "1Y")
    except DataFetchError as exc:
        _check("亏损" in str(exc) and "画不出" in str(exc),
               f"⑯ 整段亏损的报错文案不对: {exc}")
    else:
        _check(False, "⑯ 整段亏损时没有抛错")
    finally:
        restore()
        AppPEPB.clear_cache()

    # ⑥ 传输层异常收敛为 DataFetchError（不许穿透成 500）
    class TransportError(Exception):
        """模拟 eltdx.exceptions.TransportError（按类名命中）。"""

    restore, _calls = _install_hk_stub(exc=TransportError("boom"))
    AppPEPB.clear_cache()
    try:
        AppPEPB.call_pepb("hk", "00700", "pe", "10Y")
    except DataFetchError as exc:
        _check("港股估值网关" in str(exc),
               f"⑯ 传输层异常未收敛成「港股估值网关」: {exc}")
    else:
        _check(False, "⑯ 传输层异常没有抛错")
    finally:
        restore()
        AppPEPB.clear_cache()

    # ⑦ 源码级：入口名 / 网关 SSOT 来自 eltdx，不硬编码域名
    src = io.open(os.path.join(REPO_ROOT, "App", "AppPEPB.py"), encoding="utf-8").read()
    _check("hk_pepb_band" in src, "⑯ 港股序列必须走 eltdx 的 hk_pepb_band 入口")
    _check("DEFAULT_MG_HK_BASE_URL" in src,
           "⑯ 港股网关地址的 SSOT 必须是 eltdx（不硬编码域名/IP）")
    _check("page2.tdx.com.cn" not in src,
           "⑯ 不许把 page2 域名写死在 AppPEPB（换网关时会两边不同步）")

    # ⑧ 前端口径横向钉：同一份序列只改 source / pb_label，图注与切换签必须整体换口径。
    #    港股 PB 的分母是**年报**净资产，若沿用 A 股的 MRQ 文案，图上会出现
    #    「PB(年报)（分母 = 最新报告期净资产 MRQ）」这种自相矛盾的图注。
    hk = dict(_SAMPLE_RENDER)
    hk["kind"] = "pb"
    hk["indicator"] = "PB(年报)"
    hk["pb_label"] = "PB(年报)"
    hk["source"] = "tdxhk"
    # loadPepbData 取 meta.market 传给 setPepbPbEnabled —— 失败态也靠它定口径
    hk["__market"] = "hk"
    res_hk, err_hk = _run_render(hk)
    if res_hk is None:
        if err_hk and err_hk.startswith("SKIP"):
            print(f"[SKIP] ⑯ 港股口径渲染（{err_hk}）")
        else:
            _check(False, f"⑯ 港股口径渲染失败: {err_hk}")
    else:
        hk_note = res_hk["note"]
        _check("PB(年报)" in hk_note,
               f"⑯ 港股 PB 图注指标名应为 PB(年报): {hk_note[:100]}")
        _check("BPS(年报)" in hk_note,
               f"⑯ 港股 PB 的隐含分母标签应为 BPS(年报): {hk_note[:140]}")
        _check("港股不复权收盘" in hk_note,
               f"⑯ 港股图注价格口径应为「港股不复权收盘」: {hk_note[:140]}")
        _check("MRQ" not in hk_note,
               "⑯ 港股图注不得出现 MRQ（分母是年报净资产）: " + hk_note[:160])
        _check("TTM" not in hk_note,
               "⑯ 港股 PB 图注不得出现 TTM（TTM=流量）: " + hk_note[:160])
        _check(res_hk["pbTab"]["text"] == "PB(年报)",
               f"⑯ PB 切换签文案应跟随后端 pb_label: {res_hk['pbTab']}")
        _check("PB(年报)" in res_hk["pbTab"]["title"],
               f"⑯ PB 切换签 title 应写明口径: {res_hk['pbTab']['title']!r}")
        # 跨 ref 评审 P3-①：loadPepbData 在**发请求之前**就调 setPepbPbEnabled，
        # 取数失败时 renderPepbChart 根本不执行 —— 失败态的签必须已经是港股口径，
        # 否则用户悬停看到「PB-MRQ / 分母为最新报告期净资产」，与港股年报口径矛盾。
        _check(res_hk["pbTabPre"]["text"] == "PB(年报)",
               "⑯ 港股取数前/失败态：PB 签文本就必须是 PB(年报): "
               f"{res_hk['pbTabPre']}")
        _check("年报" in res_hk["pbTabPre"]["title"]
               and "MRQ" not in res_hk["pbTabPre"]["title"],
               "⑯ 港股取数前/失败态：title 必须写年报、不得残留 MRQ: "
               f"{res_hk['pbTabPre']['title']!r}")
        # 跨 ref 评审 P3-②：分母说明要具体到「最新年报净资产」，不能泛化成
        # 「见底部图注」—— 那是拿 A 股原来更具体的一句换来的退步。
        _check("最新年报净资产" in res_hk["pbTab"]["title"],
               "⑯ 港股成功态 title 应写明分母 = 最新年报净资产: "
               f"{res_hk['pbTab']['title']!r}")

        # 同一样本去掉 pb_label（A 股 / 指数旧 payload）→ 切换签不许被改写
        ashare = dict(hk)
        ashare.pop("pb_label")
        ashare["source"] = "tdx"
        res_as, err_as = _run_render(ashare)
        if res_as is None:
            _check(False, f"⑯ A 股口径渲染失败: {err_as}")
        else:
            _check(res_as["pbTab"]["text"] == "PB(MRQ)",
                   "⑯ 后端未下发 pb_label 时不许改写切换签（文案 SSOT 在后端）: "
                   f"{res_as['pbTab']}")

        # A 股成功态：分母说明必须保留「最新报告期净资产」（P3-② 的反向断言）——
        # 旧实现把它泛化成「分母与台阶见底部图注」，信息量是净下降的。
        a_ok = dict(_SAMPLE_RENDER)
        a_ok["kind"] = "pb"
        a_ok["indicator"] = "PB(MRQ)"
        a_ok["pb_label"] = "PB(MRQ)"
        a_ok["source"] = "tdx"
        a_ok["__market"] = "sh"
        res_aok, err_aok = _run_render(a_ok)
        if res_aok is None:
            _check(False, f"⑯ A 股成功态渲染失败: {err_aok}")
        else:
            _check("最新报告期净资产" in res_aok["pbTab"]["title"],
                   "⑯ A 股成功态 title 不许把分母说明泛化掉: "
                   f"{res_aok['pbTab']['title']!r}")
            _check(res_aok["pbTabPre"]["text"] == "PB(MRQ)"
                   and "最新报告期净资产" in res_aok["pbTabPre"]["title"],
                   "⑯ A 股取数前态：签文本与 title 都应保持 MRQ 口径: "
                   f"{res_aok['pbTabPre']}")

        # 置灰态（港股指数）的 title 是「为什么不能用」，即便带 pb_label 也不许覆盖
        off = dict(hk)
        off["is_index"] = True
        off["__disablePbTab"] = True
        res_off, err_off = _run_render(off)
        if res_off is None:
            _check(False, f"⑯ 置灰态渲染失败: {err_off}")
        else:
            _check(res_off["pbTab"]["title"] == "PB-Band（置灰态原始 title）",
                   "⑯ 置灰态切换签的 title 不能被口径说明覆盖: "
                   f"{res_off['pbTab']['title']!r}")
    print("[PASS] ⑯ 港股链路")


# ── ⑰ 港股字段缺失 / 旧版依赖 ─────────────────────────────────────────
def _wire_client(rows):
    """把一组 wire 行包成假 F10Client（只提供 hk_pepb_band）。"""
    class _RS:
        def __init__(self, rws):
            self.rows = tuple(dict(r) for r in rws)

    class _Resp:
        error_code = 0

        def __init__(self, rws):
            self.result_sets = (_RS(rws),)

    class _Client:
        def hk_pepb_band(self, code, *, sjfw="", tab_value="", hqzq=""):
            return _Resp(rows)

    return _Client()


def test_hk_missing_fields():
    """⑰ 缺字段必须进剔除账（不许静默丢行）+ 旧版 eltdx 一律收敛成「升级」。"""
    orig = AppPEPB._hk_client

    # ① N009 为 null 的行：既要留在 raw 里（不静默丢），又必须计进 dropped；
    #    能用的行照常出图，措辞不能说成「全是亏损」。
    rows = [
        {"N001": "2024-01-09", "N002": 200.0, "N009": None},   # 估值缺失
        {"N001": "2024-01-08", "N002": 200.0, "N009": 40.0},
        {"N001": "2024-01-05", "N002": 120.0, "N009": 30.0},
        {"N001": "2024-01-04", "N002": 100.0, "N009": -8.0},   # 亏损期
        {"N001": "2024-01-03", "N002": 100.0, "N009": "25.0"},  # 字符串数值照收
    ]
    AppPEPB._hk_client = lambda: _wire_client(rows)
    AppPEPB.clear_cache()
    try:
        d = AppPEPB.call_pepb("hk", "00700", "pe", "10Y")
        raw = AppPEPB._fetch_hk_series("00700", "pe", "10Y")
        series = AppPEPB._hk_series("00700", "pe", "10Y")
    finally:
        AppPEPB._hk_client = orig
        AppPEPB.clear_cache()

    _check(len(raw) == 5,
           f"⑰ 解析层把有日期的行丢了（连日期都没有才允许丢）: {len(raw)}")
    _check(d["dates"] == ["2024/01/03", "2024/01/05", "2024/01/08"],
           f"⑰ 缺估值/亏损行应被剔除、其余照出: {d['dates']}")
    _check(d["value"] == [25.0, 30.0, 40.0], f"⑰ 估值序列不对: {d['value']}")
    _check(d["stats"]["dropped"] == 2,
           f"⑰ N009 为 null 的行没进剔除账（图注会少算一天）: {d['stats']['dropped']}")
    _check(d["stats"]["dropped_reason"] == "亏损/无价",
           "⑰ 有缺字段行时措辞不许说成全是亏损: "
           f"{d['stats']['dropped_reason']}")
    drop = series[-1]
    _check(drop == {"raw": 5, "no_close": 0, "non_pos": 2, "missing": 1},
           f"⑰ drop_info 口径不对（missing 要单独记）: {drop}")

    # ② N002（收盘）为 null：归「无价」那格，同样要计数
    rows2 = [
        {"N001": "2024-01-02", "N002": None, "N009": 20.0},
        {"N001": "2024-01-03", "N002": 100.0, "N009": 20.0},
    ]
    AppPEPB._hk_client = lambda: _wire_client(rows2)
    AppPEPB.clear_cache()
    try:
        d2 = AppPEPB.call_pepb("hk", "00700", "pe", "1Y")
    finally:
        AppPEPB._hk_client = orig
        AppPEPB.clear_cache()
    _check(d2["dates"] == ["2024/01/03"] and d2["stats"]["dropped"] == 1,
           f"⑰ 缺收盘的行没进剔除账: {d2['dates']}/{d2['stats']['dropped']}")
    _check(d2["stats"]["dropped_reason"] == "亏损/无价",
           f"⑰ 缺收盘时措辞不对: {d2['stats']['dropped_reason']}")

    # ③ 整段 N009 为 null：文案必须说「没有可用估值」，不能说成「全部亏损」
    AppPEPB._hk_client = lambda: _wire_client(
        [{"N001": "2024-01-02", "N002": 100.0, "N009": None}])
    AppPEPB.clear_cache()
    try:
        AppPEPB.call_pepb("hk", "00700", "pe", "1Y")
    except DataFetchError as exc:
        msg = str(exc)
        _check("全部没有可用估值" in msg and "画不出估值带" in msg,
               f"⑰ 整段缺估值的文案没区分「亏」与「没数据」: {msg}")
        _check("亏损期" not in msg,
               f"⑰ 整段缺估值不许说成亏损期: {msg}")
    else:
        _check(False, "⑰ 整段缺估值时没有抛错")
    finally:
        AppPEPB._hk_client = orig
        AppPEPB.clear_cache()

    # ④ 旧版 eltdx：缺网关常量（ImportError）/ 构造参数（TypeError）都要说「升级」
    for exc_type in (ImportError, TypeError):
        def _raise(_t=exc_type):
            raise _t("mock: no hk support")

        AppPEPB._hk_client = _raise
        AppPEPB.clear_cache()
        try:
            AppPEPB.call_pepb("hk", "00700", "pe", "1Y")
        except DataFetchError as exc:
            _check("升级 eltdx" in str(exc),
                   f"⑰ {exc_type.__name__} 没收敛成「升级 eltdx」的文案: {exc}")
        else:
            _check(False, f"⑰ _hk_client 抛 {exc_type.__name__} 时没有抛错")
        finally:
            AppPEPB._hk_client = orig
            AppPEPB.clear_cache()

    # ⑤ 回归：全负 N009（无缺失）仍判「全部处于亏损期」
    AppPEPB._hk_client = lambda: _wire_client([
        {"N001": "2024-01-02", "N002": 100.0, "N009": -8.0},
        {"N001": "2024-01-03", "N002": 100.0, "N009": -9.0}])
    AppPEPB.clear_cache()
    try:
        AppPEPB.call_pepb("hk", "09926", "pe", "1Y")
    except DataFetchError as exc:
        _check("全部处于亏损期" in str(exc),
               f"⑰ 纯亏损样本被改口径了: {exc}")
    else:
        _check(False, "⑰ 纯亏损样本没有抛错")
    finally:
        AppPEPB._hk_client = orig
        AppPEPB.clear_cache()
    print("[PASS] ⑰ 港股字段缺失 / 旧版依赖")


def main():
    print("===== PE/PB Band 行为护栏（eltdx 估值序列口径）=====")
    for fn in (test_norm_date, test_band_mults,
               test_payload_alignment_and_denom, test_cache_hits_and_clear,
               test_reject_paths, test_caliber_pins,
               test_frontend_contract, test_route_registered,
               test_no_persistence, test_real_render, test_label_avoidance,
               test_index_chain, test_tdxhy_chain, test_sw_chain,
               test_coverage_truncation,
               test_hk_chain, test_hk_missing_fields):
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
