# -*- coding: utf-8 -*-
"""顶栏日历去箭头 + 期货页隐藏五颗不可用按钮（2026-12-20）。

需求：
  ⑴ 日历框左右的 ◀ / ▶ 箭头已停用，删除；删后日历框与右侧按钮排列整齐、
     按钮间距一致（间距统一由 .header-right 的 gap 提供，高度统一 25px）。
  ⑵ 期货页只保留三颗可用按钮（盘中量能 / 画线 / 统计）；五颗灰化按钮
     （盘后量能 / 两融余额 / ETF份额 / PE/PB BAND / 股票扫描）在期货页
     不显示（display:none），不占顶栏宽度；股票页仍保留灰化态。

静态层：箭头节点 / JS 引用 / CSS 规则全删；.goto-date 不留自设 gap；
        日历框与 .header-right > .btn 统一 25px、输入框外层 flex（无基线缝）。
行为层：node 抽 dataBtnAvailability + syncDataBtnState 真函数执行，
        覆盖股票日K / 股票非日K / 港股指数 / 期货 / 扫描中切期货 /
        回股票恢复 / 无图表 / 无参调用（isFuturesMode 路径）。

跑法：python Test/test_topbar_calendar_futures_hide.py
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
APP_JS = os.path.join(REPO_ROOT, "Frontend", "app.js")
APP_HTML = os.path.join(REPO_ROOT, "Frontend", "app.html")
APP_CSS = os.path.join(REPO_ROOT, "Frontend", "app.css")

_passed = 0
_failed = []


def rec(no, title, ok, detail=""):
    global _passed
    if ok:
        _passed += 1
        print("[PASS] %s %s" % (no, title))
    else:
        _failed.append("%s %s | %s" % (no, title, detail))
        print("[FAIL] %s %s" % (no, title) + (" | " + detail if detail else ""))


def read(path):
    with io.open(path, "r", encoding="utf-8") as f:
        return f.read()


def strip_html_comments(src):
    return re.sub(r"<!--.*?-->", "", src, flags=re.S)


def strip_css_comments(src):
    return re.sub(r"/\*.*?\*/", "", src, flags=re.S)


def strip_js_comments(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for ln in src.split("\n"):
        cut, q, i = -1, None, 0
        while i < len(ln):
            c = ln[i]
            if q:
                if c == "\\":
                    i += 2
                    continue
                if c == q:
                    q = None
            elif c in "\"'`":
                q = c
            elif c == "/" and i + 1 < len(ln) and ln[i + 1] == "/":
                cut = i
                break
            i += 1
        out.append(ln if cut < 0 else ln[:cut])
    return "\n".join(out)


def _to_matching_brace(src, b):
    i, n, depth = b + 1, len(src), 1
    while i < n:
        c = src[i]
        if c in "\"'`":
            q = c
            i += 1
            while i < n and src[i] != q:
                if src[i] == "\\":
                    i += 1
                i += 1
            i += 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i + 1)
            i = n if j < 0 else j + 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise AssertionError("花括号不配对")


def fn_src(src, name):
    m = re.search(r"^[ \t]*function\s+%s\s*\(" % re.escape(name), src, re.M)
    if not m:
        raise AssertionError("未找到 %s" % name)
    b = src.index("{", m.end())
    return src[m.start():_to_matching_brace(src, b)]


def find_node():
    for c in (os.environ.get("NODE_EXE"), shutil.which("node")):
        if c and os.path.isfile(c):
            return c
    return None


def run_node(src, tag):
    node = find_node()
    if not node:
        rec(tag, "node 可用", False, "未找到 node")
        return None
    tmp = tempfile.mkdtemp(prefix="topbar_compact_")
    p = os.path.join(tmp, "drv.js")
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(src)
    try:
        r = subprocess.run([node, p], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if r.returncode != 0:
        rec(tag, "node 执行成功", False, (r.stderr or "").strip()[:600])
        return None
    try:
        return json.loads(r.stdout)
    except Exception:
        rec(tag, "node 输出 JSON", False, r.stdout[:600])
        return None


html = read(APP_HTML)
js = read(APP_JS)
css = read(APP_CSS)
html_code = strip_html_comments(html)
js_code = strip_js_comments(js)
css_code = strip_css_comments(css)

# ══════════════════ ① 静态：日历框去箭头与对齐 ══════════════════
rec("S1-1", "app.html 已无 date-arrow 节点",
    "date-arrow" not in html_code,
    "残留 %d 处" % html_code.count("date-arrow"))
rec("S1-2", "app.js 已无 date-arrow / 步进提示引用（代码面）",
    "date-arrow" not in js_code,
    "残留 %d 处" % js_code.count("date-arrow"))
rec("S1-3", "app.css 已无 .date-arrow 样式规则",
    "date-arrow" not in css_code and "◀" not in html_code and "▶" not in html_code,
    "CSS 或箭头字符仍在")

_gd = html_code[html_code.index('<div class="goto-date">'):]
_gd = _gd[:_gd.index("</div>") + len("</div>")]
_gd_classes = set(re.findall(r'class="([^"]+)"', _gd))
rec("S1-4", ".goto-date 内只留 date-input-wrap 子节点（无箭头/多余兄弟节点）",
    _gd_classes == {"goto-date", "date-input-wrap", "date-weekday"}
    and _gd.count("<span") == 2
    and 'id="goto-date-input"' in _gd,
    _gd[:300])

_m_gd_rule = re.search(r"\.goto-date\s*\{([^}]*)\}", css_code, re.S)
_gd_rule = _m_gd_rule.group(1) if _m_gd_rule else ""
rec("S1-5", ".goto-date 不自设 gap / margin / padding（间距只由 .header-right 提供）",
    bool(_m_gd_rule)
    and not re.search(r"\b(gap|margin|padding)\s*:", _gd_rule),
    _gd_rule.strip())
_m_hr_rule = re.search(r"\.header-right\s*\{([^}]*)\}", css_code, re.S)
rec("S1-6", ".header-right 以统一 gap 排布（日历框与按钮同间距）",
    bool(_m_hr_rule) and re.search(r"\bgap\s*:\s*12px", _m_hr_rule.group(1)) is not None,
    (_m_hr_rule.group(1).strip() if _m_hr_rule else "缺 .header-right 规则"))

_m_inp_rule = re.search(r"\.goto-date\s+input\s*\{([^}]*)\}", css_code, re.S)
_m_btn_rule = re.search(r"\.header-right\s*>\s*\.btn\s*\{([^}]*)\}", css_code, re.S)
_m_wrap_rule = re.search(r"\.goto-date\s+\.date-input-wrap\s*\{([^}]*)\}", css_code, re.S)
rec("S1-7", "日历框与顶栏按钮统一 25px 高，输入框外层 flex（无行盒基线缝）",
    bool(_m_inp_rule) and "height: 25px" in _m_inp_rule.group(1)
    and bool(_m_btn_rule) and "height: 25px" in _m_btn_rule.group(1)
    and bool(_m_wrap_rule) and "display: flex" in _m_wrap_rule.group(1),
    "input=%r btn=%r wrap=%r" % (
        _m_inp_rule.group(1).strip() if _m_inp_rule else None,
        _m_btn_rule.group(1).strip() if _m_btn_rule else None,
        _m_wrap_rule.group(1).strip() if _m_wrap_rule else None))

# ══════════════════ ② 行为：期货页隐藏五颗按钮 ══════════════════
DRV = r"""
var IDS = ["btn-scan", "btn-amo", "btn-margin", "btn-etf-share", "btn-pepb",
           "btn-amo-pred", "btn-draw", "btn-stats"];
function mkBtn(id) {
    return {id: id, disabled: false, title: "", style: {},
            contains: function(){ return false; }};
}
var els = {};
IDS.forEach(function(id){ els[id] = mkBtn(id); });
var document = {getElementById: function(id){ return els[id] || null; }};
var window = {};
var chartData = null, currentFreq = null, _scanRunning = false;
function isFuturesMode() {
    return !!(chartData && chartData.meta && chartData.meta.market === "futures");
}
function closeAmoPanel(){}
function closeMarginPanel(){}
function closeEtfSharePanel(){}
function closePepbPanel(){}
/*__FUNCS__*/
function snap() {
    var o = {};
    IDS.forEach(function(id){
        o[id] = {disabled: els[id].disabled, title: els[id].title,
                 display: els[id].style.display};
    });
    return o;
}
function run(tag, opt) {
    chartData = opt.chartData;
    currentFreq = opt.freq;
    _scanRunning = !!opt.scanRunning;
    IDS.forEach(function(id){
        els[id].disabled = false; els[id].title = ""; els[id].style.display = "";
    });
    if (opt.noArg) syncDataBtnState();
    else syncDataBtnState(opt.futures);
    return {tag: tag, btns: snap()};
}
var meta = function(sym, market, isIndex){
    return {symbol: sym, market: market, is_index: !!isIndex};
};
var stock = {meta: meta("sh600519", "sh", false), klines: []};
var hkIndex = {meta: meta("hkHSI", "hk", true), klines: []};
var fut = {meta: meta("KQ.m@CFFEX.IF", "futures", false), klines: []};
var rows = [];
rows.push(run("stock_d", {futures: false, freq: "d", chartData: stock}));
rows.push(run("stock_30m", {futures: false, freq: "30m", chartData: stock}));
rows.push(run("stock_hk_index_d", {futures: false, freq: "d", chartData: hkIndex}));
rows.push(run("fut_1m", {futures: true, freq: "1m", chartData: fut}));
rows.push(run("fut_1m_scanning", {futures: true, freq: "1m", chartData: fut, scanRunning: true}));
rows.push(run("stock_d_again", {futures: false, freq: "d", chartData: stock}));
rows.push(run("no_chart_stock", {futures: false, freq: "d", chartData: null}));
rows.push(run("fut_no_arg", {noArg: true, freq: "1m", chartData: fut}));
console.log(JSON.stringify(rows));
"""


def behavior_checks():
    parts = []
    for n in ("dataBtnAvailability", "syncDataBtnState"):
        try:
            parts.append(fn_src(js, n))
        except AssertionError as e:
            rec("B0", "抽到全部 2 个真实函数", False, str(e))
            return
    drv = DRV.replace("/*__FUNCS__*/", "\n".join(parts))
    rows = run_node(drv, "B0")
    if rows is None:
        return
    by = {r["tag"]: r["btns"] for r in rows}
    rec("B0-1", "8 个场景都跑到", len(by) == 8, str(list(by)))

    FIVE = ("btn-scan", "btn-amo", "btn-margin", "btn-etf-share", "btn-pepb")
    KEEP = ("btn-amo-pred", "btn-draw", "btn-stats")

    def disps(tag):
        return {k: by[tag][k]["display"] for k in FIVE}

    # 股票页：五颗全部保留（该灰的仍灰，只是不隐藏）
    for tag in ("stock_d", "stock_30m", "stock_hk_index_d", "no_chart_stock", "stock_d_again"):
        got = disps(tag)
        rec("B1-%s" % tag, "%s：五颗按钮仍显示（股票页不改可见性）" % tag,
            all(v == "" for v in got.values()), str(got))

    # 期货页：正常态五颗全部隐藏
    for tag in ("fut_1m", "fut_no_arg"):
        got = disps(tag)
        rec("B2-%s" % tag, "%s：五颗按钮全部 display:none" % tag,
            all(v == "none" for v in got.values()), str(got))
        rec("B2-%s-disabled" % tag, "%s：五颗按钮同时置灰（disabled=true）" % tag,
            all(by[tag][k]["disabled"] is True for k in FIVE),
            str({k: by[tag][k]["disabled"] for k in FIVE}))
        rec("B2-%s-keep" % tag, "%s：三颗可用按钮未被触碰（仍显示且可点）" % tag,
            all(by[tag][k]["display"] == "" and by[tag][k]["disabled"] is False
                for k in KEEP),
            str({k: by[tag][k] for k in KEEP}))

    # 扫描中切期货：扫描按钮是唯一中断入口 → 仍显示可点；其余四颗隐藏
    sc = by["fut_1m_scanning"]
    rec("B3-1", "扫描中切期货：扫描按钮保留可见且可点（中断入口）",
        sc["btn-scan"]["display"] == "" and sc["btn-scan"]["disabled"] is False
        and "点击中断" in sc["btn-scan"]["title"],
        str(sc["btn-scan"]))
    got_other = {k: sc[k]["display"] for k in FIVE if k != "btn-scan"}
    rec("B3-2", "扫描中切期货：其余四颗按钮仍隐藏",
        all(v == "none" for v in got_other.values()), str(got_other))

    # 股票页灰化态仍保留显示（只有期货页隐藏）
    rec("B4-1", "股票非日K：面板三颗灰化但可见",
        by["stock_30m"]["btn-amo"]["disabled"] is True
        and by["stock_30m"]["btn-amo"]["display"] == ""
        and by["stock_30m"]["btn-margin"]["display"] == ""
        and by["stock_30m"]["btn-etf-share"]["display"] == "",
        str({k: by["stock_30m"][k] for k in ("btn-amo", "btn-margin", "btn-etf-share")}))
    rec("B4-2", "港股指数：PE/PB BAND 灰化但可见（股票页不隐藏）",
        by["stock_hk_index_d"]["btn-pepb"]["disabled"] is True
        and by["stock_hk_index_d"]["btn-pepb"]["display"] == "",
        str(by["stock_hk_index_d"]["btn-pepb"]))

    # 期货 → 股票：display 恢复
    rec("B5-1", "期货页切回股票页：五颗按钮 display 恢复为空（重新显示）",
        all(v == "" for v in disps("stock_d_again").values()),
        str(disps("stock_d_again")))


behavior_checks()

print("\n" + "=" * 60)
print("合计 %d 项，通过 %d，失败 %d" % (_passed + len(_failed), _passed, len(_failed)))
if _failed:
    print("\n失败明细：")
    for f in _failed:
        print("  - " + f)
sys.exit(1 if _failed else 0)
