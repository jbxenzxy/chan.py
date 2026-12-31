# -*- coding: utf-8 -*-
"""
「盘中量能」按钮与面板的契约护栏（静态层 + 真函数层 + 后端行为层）
=====================================================================
需求原文：在「市场量能」按钮**前面**增加一个「预测量能」按钮；该按钮在
任何页面（股票 / 期货）、任何周期都可点；点击后在页面**左下角**弹出面板，
面板版式照「开盘红」App 的「沪深京预测量能」截图 1:1 复刻（蓝色标签条 /
绿色缩量 / 0 轴蓝线 + 「昨日|总量能」图例 / 绿色 y 轴刻度 / 底部注释）。
v2（2026-11-26）：按钮改名「盘中量能」，「市场量能」改名「盘后量能」，
   顶栏顺序改为「盘中量能 → 盘后量能 → 两融余额」。**面板内文字不动**：
   标题「市场量能」、「今日｜预测量能 NNNN亿」、底部注释仍是截图原文。
v3（2026-11-26，评审 P2）：`pre`/`closed` 在本地 09:15~15:05 窗口内改走 60s
   慢轮询（`energyIdlePollMs`），修「盘前打开面板、开盘后不自愈」；拉数失败按
   2s/4s/8s 退避重试 3 次（`energyRetryDelay`）。⑨ 断言口径随之改写。

静态层（零浏览器、零网络）：
  ① 按钮顺序：btn-amo-pred（盘中量能）在 btn-amo（盘后量能）之前，
     btn-margin（两融余额）在 btn-amo 之后；文案「盘中量能」
  ② 恒可用：按钮标签内无 disabled；syncDataBtnState() 函数体里不出现
     btn-amo-pred（它不进「仅股票日K」那条灰化判据）
  ③ 面板骨架：en-panel / energy-date / energy-actual / energy-pred /
     energy-chart / energy-note 齐全，注释文案逐字一致
  ④ 左下角定位：.en-panel 同时写 left 与 bottom
  ⑤ 浅色版式：面板底色为白、缩量色 #0aa53c、增量色 #e33b3b
  ⑥ 接口链路：FrontAPI /api/energy/read + AppOrch.call_energy +
     AppEnergy 不在模块级 import DataAPI（分层方向不破）

真函数层（node 抽 app.js 原函数 + canvas/DOM 桩，喂真数值）：
  ⑦ 标题三行文案逐字：11-26 / 沪深京｜实际量能 8018亿（整数亿） /
     今日｜预测量能 13140亿(-5.65%,缩量787亿)
  ⑧ 放量态转红：+4.10% / 增量572亿，且面板加 .en-up
  ⑧b 末端指示点：位置钉在曲线末点（与 yOf/xOf 同算）、首屏加 .flash，
     放量态 y 轴镜像后红点仍在绘图区内
  ⑧c 红点只跟数据走：同数据重复渲染不闪（连 .flash 都清掉）、数据变了才闪，
     且位置随末点移动
  ⑨ 轮询节奏：trading→3000ms / break→30000ms / pre、closed 在本地 09:15~15:05
     窗口内→60000ms、窗口外→不排（含 15:04 / 15:06 边界）；
     失败退避 energyRetryDelay：0 / 2s / 4s / 8s / 放弃

后端行为层（合成数据，无网络）：
  ⑩ r(t) 表：等速放量下 r[k] = (k+1)/240，单调递增且末根为 1
  ⑪ 预测反推：P = C / r，第 k 根与第 k+1 根的比值符合 r 的比值
  ⑫ 缓存过期：收盘后「样本末日 < 今天」判 stale，盘中不判 stale；
     周末/假日 15:00 后当天只重建一次（built_at 兜底，防每请求重拉全量分钟线）
  ⑬ 会话状态：非当日一律 closed
  ⑭ 基准只认 live 的「上一交易日总量」：r 表样本末日在不在当日都不影响基准，
     收盘前后同基准同 pct；prev_total 缺失 ⇒ 直接报错（不许退回表里的旧数）
  ⑮ 非交易日基准：周日/法定假日打开，「昨日」= 展示日的前一交易日（不是周六、
     不是假日当天），且假日盘前/盘后同基准同 pct
  ⑯ 当日永不进 r 表样本：收盘后 15:00:13 那次重建拿到的 15:00 那根只有收盘竞价
     的零头（2026-11-26 实测 0.08 亿 vs 回填后 156.67 亿），根数与「末格有量」
     都挡不住它，只能靠「d < today」这条日历条件（v1 漏了，当日被少记 1.2%）
  ⑰ 盘前：只有服务端那根占位 bar（amount=0）时 bars_done=0 / points=[] /
     pct=0 / delta=0，不吐 -100%；前端那行改「盘前｜昨日总量能 NNNN亿」
  ⑱ 形状异常日剔除：11:30 累计占比偏离中位数超过 max(4×MAD, 8pp) 的整日剔除
     （2026-11-27 午后爆量，10:40 同刻占比 0.3229，以最高权重入表会把
     r(10:40) 拖低 3%）；形状一致的样本不动、偏差 5pp 的不误杀、
     剔除后不足 5 天整批保留（5 天样本走入口保护 / kept=4 保底 / kept=5 仍剔除）
  ⑲ r 表口径是「先算每日占比，再加权平均」，不是「按成交额合并后加权」：
     4 个 24 亿的小日 + 1 个 252 亿的末日，两种口径差 1.26pp（0.494556 vs
     0.481980）；两种加权只在各日总量相等时才等价
  ⑳ 异常日判据用 **11:30** 累计占比，不是更早的切片：早盘无量（10:20 占 0.04%）、
     11:30 正常（47.8%）的日子照样入表 —— 2026-11-11 的真实形态（10:20 沪 0.3609
     为近 20 日第 3 低，11:30 合并 0.5538 正常，未被剔除）。
     构造里另放一天「开盘 10 分钟爆量、11:30 回到正常」：11:30 判据下也只偏 2.2pp；
     判据一旦切成 [:10] / [:50]，它偏 25.5 / 15.4pp 必被整日剔除 ⇒ samples 7→6。
     这一条是**变异自证**的前提：只放早盘无量的日子会让断言恒真（短切片下中位同步
     下降，偏差反而只有 4.1pp，够不到 8pp 下限）

共享行情连接（2026-12-25，防「7709 response timed out during response」）：
 ㉑ 全进程单个 TdxClient（旧 thread-local 每个新线程都要重翻 ~38 页 0x044d 代码表
     加载价格精度）；传输异常丢弃重建一次；重试仍失败时把第二只 client 也丢弃
     （实测超时后的 client 下次直接 ConnectionClosedError「runtime command channel
     is closed」）并收敛成 DataFetchError（502 结构化 JSON）；非传输异常不重试不丢连接
 ㉒ 隔 N 天后打开：r 表样本末日落后「最近完整交易日」（盘中由 live 的
     day/prev_day 推出）→ 强制重建一次补齐；probed_for 记录已针对哪个 ref
     重建过，源延迟时同一 ref 不反复拉全量分钟线；ref 推进后允许再试

运行：python Test/test_energy_panel.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import datetime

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


def _extract_fn(src, name, indent=8):
    """按函数声明起点 + 花括号配平抽出完整函数体（含 var 前缀外的函数整体）。"""
    m = re.search(r"^\s{%d}function\s+%s\s*\(" % (indent, re.escape(name)), src, re.M)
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
                return src[m.start(): i + 1]
    return None


# ═══════════════════════════════════════════════════════════════════════
# ① ~ ⑥ 静态层
# ═══════════════════════════════════════════════════════════════════════
def test_static(failures_ignored=None):
    html = read(APP_HTML)
    js = read(APP_JS)
    css = read(APP_CSS)

    print("[①] 按钮顺序与文案")
    i_pred = html.find('id="btn-amo-pred"')
    i_amo = html.find('id="btn-amo"')
    i_margin = html.find('id="btn-margin"')
    check(i_pred > 0, "app.html 存在 #btn-amo-pred")
    check(0 < i_pred < i_amo, "「盘中量能」排在「盘后量能」之前",
          f"(pred@{i_pred} amo@{i_amo})")
    check(0 < i_amo < i_margin, "「两融余额」排在「盘后量能」之后",
          f"(amo@{i_amo} margin@{i_margin})")
    m = re.search(r'<button[^>]*id="btn-amo-pred"[^>]*>(.*?)</button>', html, re.S)
    check(bool(m) and m.group(1).strip() == "盘中量能", "按钮文案为「盘中量能」",
          "" if not m else f"实测 {m.group(1)!r}")
    check(bool(m) and 'title="盘中量能（沪深京，盘中实时）"' in m.group(0),
          "title 写清口径「盘中量能（沪深京，盘中实时）」",
          "" if not m else m.group(0)[:120])
    check(bool(m) and "onclick=\"toggleEnergyPanel()\"" in m.group(0),
          "按钮内联事件为 toggleEnergyPanel()")

    print("[②] 恒可用（不进灰化名单）")
    tag = m.group(0) if m else ""
    check("disabled" not in tag, "按钮标签内没有 disabled 属性")
    body = _extract_fn(js, "syncDataBtnState") or ""
    check(body != "", "抽出 syncDataBtnState 函数体")
    check("btn-amo-pred" not in body,
          "syncDataBtnState 不碰 #btn-amo-pred（期货页/任意周期都不灰化）")
    body_av = _extract_fn(js, "dataBtnAvailability") or ""
    check(body_av != "" and "btn-amo-pred" not in body_av,
          "dataBtnAvailability 不参与本按钮判据")

    print("[③] 面板骨架与注释文案")
    for dom in ('id="energy-panel"', 'id="energy-date"', 'id="energy-actual"',
                'id="energy-pred"', 'id="energy-chart"', 'class="en-note"',
                'class="en-chart-wrap"', 'id="energy-dot"'):
        check(dom in html, f"面板 DOM 含 {dom}")
    note = "注：红色曲线代表当日预测量能增量，绿色代表缩量"
    check(note in html, "底部注释逐字一致", "" if note in html else "缺失/不一致")
    check("沪深京｜实际量能" in html, "实际量能行文案「沪深京｜实际量能」")

    print("[④] 左下角定位 + ⑤ 浅色版式")
    m_panel = re.search(r"\.en-panel\s*\{(.*?)\}", css, re.S)
    block = m_panel.group(1) if m_panel else ""
    check("position: fixed" in block, ".en-panel 为 fixed 浮层")
    check("left:" in block and "bottom:" in block, ".en-panel 同时写 left/bottom（左下角）")
    check("right:" not in block, ".en-panel 不写 right（避免与市场量能重叠在图右下）")
    check("background: #ffffff" in block, ".en-panel 底色为白（照截图，不跟站内深色主题）")
    check("#0aa53c" in css, "缩量色 #0aa53c 已定义")
    check("#e33b3b" in css and ".en-panel.en-up" in css, "放量态 .en-up 用红色 #e33b3b")

    print("[⑤b] 末端刷新指示点：平时不可见，只在 .flash 时闪一次")
    m_dot = re.search(r"\.en-dot\s*\{(.*?)\}", css, re.S)
    dot_block = m_dot.group(1) if m_dot else ""
    check("position: absolute" in dot_block, ".en-dot 绝对定位在画布覆盖层上",
          "" if m_dot else "未找到 .en-dot 规则")
    check("pointer-events: none" in dot_block, ".en-dot 不吃鼠标事件（面板外点关闭照常）")
    check("background" not in dot_block,
          ".en-dot 容器自身不画底色（旧的常驻柔光已去掉，静止时彻底看不见）", dot_block)
    check(".en-dot.show" in css, ".en-dot 默认不显示、加 .show 才显示（未出图时不留孤儿点）")
    # 关键：两个伪元素基础态必须 opacity 0 —— 不加 .flash 时红点在视觉上不存在
    m_base = re.search(r"\.en-dot::before, \.en-dot::after\s*\{(.*?)\}", css, re.S)
    check(m_base is not None and "opacity: 0" in m_base.group(1),
          "::before/::after 基础 opacity 为 0（不闪 = 看不见）",
          "" if m_base else "未找到 .en-dot::before, .en-dot::after 规则")
    check(".en-dot.pulse" not in css,
          "旧的「常驻点 + 光圈脉冲」机制已删（现在整点只在闪的瞬间存在）")
    check(".en-dot.flash::before" in css and "animation: en-dot-core" in css,
          "加 .flash 才播实心点动画")
    check(".en-dot.flash::after" in css and "animation: en-dot-pulse" in css,
          "加 .flash 才播外圈扩散动画")
    check("@keyframes en-dot-core" in css and "@keyframes en-dot-pulse" in css,
          "两层关键帧都定义了")
    m_core = re.search(r"@keyframes en-dot-core\s*\{(.*?)\}\s*\}", css, re.S)
    core = (m_core.group(1) if m_core else "").replace("\r\n", " ").replace("\n", " ")
    check("100% { opacity: 0" in core,
          "实心点末帧 opacity 0（900ms 后回到不可见，不留常驻点）", core.strip())
    check("scale(2.2)" in css, "外圈由 1 倍扩到 2.2 倍")
    check("#f5222d" in css, "红点用 #f5222d（与趋势色 #e33b3b 分开：它只表示「刚刷新」）")
    check("circle closest-side" in css, "渐变半径取 closest-side（否则默认 farthest-corner "
          "会把外圈 taper 甩到元素框外，被 clip 切出一道硬边）")
    check("width: 16px; height: 16px" in css and "width: 5px; height: 5px" in css,
          "外圈 16px / 实心点 5px（截图 1080px=360dp@3x 量出后按 plotW 比例放大）")
    check(".en-panel.en-up .en-dot::before" in css and "box-shadow: 0 0 0 1.5px #fff" in css,
          "放量态实心点补白描边（曲线本身是红的，不描边会糊在一起）")

    print("[⑥] 接口链路 / 分层方向")
    api = read(os.path.join(REPO_ROOT, "FrontAPI.py"))
    check('@router.get("/api/energy/read")' in api, "FrontAPI 注册 /api/energy/read")
    check("orch.call_energy" in api, "路由经 orch.call_energy（不直连功能域）")
    orch = read(os.path.join(REPO_ROOT, "App", "AppOrch.py"))
    check("from App.AppEnergy import call_energy" in orch, "AppOrch 引入 call_energy")
    check('"call_energy"' in orch, "AppOrch __all__ 登记 call_energy")
    energy = read(os.path.join(REPO_ROOT, "App", "AppEnergy.py"))
    check("import DataAPI" not in energy and "from DataAPI" not in energy,
          "AppEnergy 不 import DataAPI（分层方向不破）")
    check(re.search(r"^from eltdx import", energy, re.M) is None,
          "eltdx 为函数内惰性 import（缺包不影响 App 启动）")


# ═══════════════════════════════════════════════════════════════════════
# ⑦ ~ ⑨ 真函数层（node）
# ═══════════════════════════════════════════════════════════════════════
_HARNESS = r"""
var _energyTimer = null;
var _energySig = null;        // 与 app.js 同名：renderEnergyPanel 读写它判「有没有新数据」
var EN_SHRINK = "#0aa53c", EN_UP = "#e33b3b";
__FUNCS__

// ── 可控本地时钟：energyIdlePollMs() 按 HH:MM 判窗口，必须能钉住「现在几点」──
var _clockHM = 10 * 60;                  // 默认 10:00（慢轮询窗口内）
Date = function () {
  return {
    getHours: function () { return Math.floor(_clockHM / 60); },
    getMinutes: function () { return _clockHM % 60; }
  };
};

// ── DOM / canvas 桩：只记录被写入的文案与 class，不渲染像素 ──
var _els = {};
var _ctxCalls = [];
function _ctx() {
  var noop = function () {};
  return {
    setTransform: noop, clearRect: noop, beginPath: noop, moveTo: noop,
    lineTo: noop, stroke: noop, fill: noop, fillRect: noop, save: noop,
    restore: noop, setLineDash: noop, closePath: noop,
    measureText: function () { return { width: 96 }; },
    fillText: function (t) { _ctxCalls.push(String(t)); },
    set font(v) {}, set fillStyle(v) {}, set strokeStyle(v) {},
    set lineWidth(v) {}, set textAlign(v) {}, set textBaseline(v) {},
    set lineJoin(v) {}
  };
}
function _el(id) {
  if (!_els[id]) {
    var cls = [];
    _els[id] = {
      id: id, textContent: "", style: {},
      clientWidth: 428,
      classList: {
        add: function (c) { if (cls.indexOf(c) < 0) cls.push(c); },
        remove: function (c) { var i = cls.indexOf(c); if (i >= 0) cls.splice(i, 1); },
        toggle: function (c, on) { on ? this.add(c) : this.remove(c); },
        contains: function (c) { return cls.indexOf(c) >= 0; },
        _list: cls
      },
      getContext: function () { return _ctx(); }
    };
  }
  return _els[id];
}
var document = { getElementById: function (id) { return _el(id); } };
var window = { devicePixelRatio: 1 };

var _timerDelays = [];
var setTimeout = function (fn, ms) { _timerDelays.push(ms); return _timerDelays.length; };
var clearTimeout = function () {};

function runCase(data) {
  _ctxCalls = [];          // 逐例重置，否则上一例的刻度会串到下一例
  renderEnergyPanel(data);
  var dot = _el("energy-dot");
  return {
    date: _el("energy-date").textContent,
    actual: _el("energy-actual").textContent,
    pred: _el("energy-pred").textContent,
    up: _el("energy-panel").classList.contains("en-up"),
    pre: _el("energy-panel").classList.contains("en-pre"),
    ctxText: _ctxCalls.slice(),
    dotLeft: dot.style.left,
    dotTop: dot.style.top,
    dotShown: dot.classList.contains("show"),
    dotFlash: dot.classList.contains("flash")
  };
}

var base = {
  date: "11-26", status: "trading",
  actual: 8017.8, predict: 13140, yesterday: 13928.3,
  pct: -5.65, delta: -787, shrink: true, bars_done: 120,
  points: [[1, -7.73], [2, -9.85], [120, -5.65]],
  marks: [{ k: 0, label: "09:30" }, { k: 120, label: "11:30" }, { k: 240, label: "15:00" }]
};
var shrinkCase = runCase(base);
var upCase = runCase(Object.assign({}, base, {
  predict: 14500, pct: 4.1, delta: 572, shrink: false,
  points: [[1, 1.5], [120, 4.1]]
}));
// 用户口径：实际量能只留整数亿（13261.46 → 13261），不显示两位小数
var intCase = runCase(Object.assign({}, base, { actual: 13261.46, points: [[1, -7.49], [240, -4.79]] }));
// 盘前（2026-11-27 09:20 实测形态）：只报基准，不报 0 亿 / -100%
var preCase = runCase(Object.assign({}, base, {
  date: "11-27", status: "pre", actual: 0, predict: 0, yesterday: 13261.46,
  pct: 0, delta: 0, shrink: false, bars_done: 0, points: []
}));

// 轮询节奏：3s / 30s / 慢轮询窗口（本地 09:15~15:05）内 60s / 窗口外不排
_clockHM = 10 * 60;
scheduleEnergyPoll("trading");
scheduleEnergyPoll("break");
scheduleEnergyPoll("pre");
scheduleEnergyPoll("closed");
_clockHM = 8 * 60;                    // 08:00 盘前早段 → 不排
scheduleEnergyPoll("closed");
_clockHM = 15 * 60 + 4;               // 15:04 窗口右边界内 → 60s
scheduleEnergyPoll("closed");
_clockHM = 15 * 60 + 6;               // 15:06 窗口外 → 不排
scheduleEnergyPoll("closed");

// ── 指纹语义：同一份数据重复渲染不闪，数据变了才闪 ──
function _snapDot() {
  var d = _el("energy-dot");
  return { flash: d.classList.contains("flash"), left: d.style.left, top: d.style.top };
}
function _copy(d) { return Object.assign({}, d); }
var moved = Object.assign({}, base, {
  actual: 8100.25, pct: -5.42, delta: -760,
  points: [[1, -7.73], [2, -9.85], [122, -5.42]]
});

_energySig = null;                       // 复位成「还没画过」
renderEnergyPanel(_copy(base));
var g1 = _snapDot().flash;               // 首屏 → 闪
var g1x = _snapDot().left;
renderEnergyPanel(_copy(base));
var g2 = _snapDot().flash;               // 同数据 → 不闪，且残影被清掉
renderEnergyPanel(moved);
var g3 = _snapDot().flash;               // 换数据 → 又闪
var g3x = _snapDot().left;
renderEnergyPanel(_copy(moved));
var g4 = _snapDot().flash;               // 再同数据 → 不闪

var out = {
  shrinkCase: shrinkCase, upCase: upCase, intActual: intCase.actual,
  preCase: preCase,
  sig: [g1, g2, g3, g4],
  sigLeft: [g1x, g3x],
  delays: _timerDelays,
  retry: [energyRetryDelay(0), energyRetryDelay(1), energyRetryDelay(2),
          energyRetryDelay(3), energyRetryDelay(4)],
  pctFmt: [fmtEnergyPct(-5.65), fmtEnergyPct(3.2), fmtEnergyPct(0)],
  hasEnterPoll: typeof scheduleEnergyPoll === "function"
};
console.log("__RESULT__" + JSON.stringify(out));
"""


def test_real_render():
    print("[⑦] 真渲染层（node 抽 app.js 原函数）")
    node = shutil.which("node")
    if not node:
        check(False, "node 不可用，跳过真渲染层")
        return
    src = read(APP_JS)
    funcs = []
    for name in ("fmtEnergyPct", "stopEnergyPolling", "energySig", "renderEnergyPanel",
                 "renderEnergyChart", "flashEnergyDot", "scheduleEnergyPoll",
                 "energyIdlePollMs", "energyRetryDelay"):
        fn = _extract_fn(src, name)
        if fn is None:
            check(False, f"未能从 app.js 抽出 {name}()")
            return
        funcs.append(fn)
    harness = _HARNESS.replace("__FUNCS__", "\n".join(funcs))

    tmp = tempfile.mkdtemp(prefix="energy_panel_")
    path = os.path.join(tmp, "harness.js")
    with open(path, "w", encoding="utf-8") as f:
        f.write(harness)
    proc = subprocess.run([node, path], capture_output=True, text=True,
                          encoding="utf-8", errors="ignore", timeout=60)
    stdout = proc.stdout or ""
    if "__RESULT__" not in stdout:
        check(False, "node 执行渲染桩失败", (proc.stderr or stdout)[-400:])
        return
    import json as _json
    out = _json.loads(stdout.split("__RESULT__", 1)[1].strip())

    sc = out["shrinkCase"]
    check(sc["date"] == "11-26", "标题日期 = 11-26", f"实测 {sc['date']!r}")
    check(sc["actual"] == "8018", "实际量能取整 = 8018（8017.80 → 整数亿，不带小数）",
          f"实测 {sc['actual']!r}")
    check(out["intActual"] == "13261", "实际量能只留整数部分：13261.46 → 13261",
          f"实测 {out['intActual']!r}")
    want = "今日｜预测量能 13140亿(-5.65%,缩量787亿)"
    check(sc["pred"] == want, "缩量文案逐字一致", f"实测 {sc['pred']!r}")
    check(sc["up"] is False, "缩量态不加 .en-up")

    up = out["upCase"]
    want_up = "今日｜预测量能 14500亿(+4.10%,增量572亿)"
    check(up["pred"] == want_up, "放量文案逐字一致", f"实测 {up['pred']!r}")
    check(up["up"] is True, "放量态加 .en-up（色块与文字转红）")

    print("[⑦b] 盘前文案：只报基准，不报 0 亿 / -100%")
    pc = out["preCase"]
    check(pc["actual"] == "--", "盘前实际量能显示 --（不写 0 亿）",
          f"实测 {pc['actual']!r}")
    check(pc["pred"] == "盘前｜昨日总量能 13261亿", "盘前文案逐字一致",
          f"实测 {pc['pred']!r}")
    check(pc["up"] is False and pc["pre"] is True,
          "盘前走中性灰：不加 .en-up、加 .en-pre", f"实测 up={pc['up']} pre={pc['pre']}")

    print("[⑧] 画布绘制内容")
    texts = " ".join(sc["ctxText"])
    check("昨日|总量能 13928亿" in texts, "画出「昨日|总量能」图例")
    check("09:30" in texts and "11:30" in texts and "15:00" in texts,
          "画出横轴三个刻度")
    check(any(t.endswith("%") for t in sc["ctxText"]), "画出 y 轴百分比刻度")

    print("[⑧b] 末端指示点：位置钉在曲线最后一点，新数据才加 .flash")
    def _px(s):
        try:
            return float(str(s).replace("px", ""))
        except ValueError:
            return None
    lx, ly = _px(sc["dotLeft"]), _px(sc["dotTop"])
    check(sc["dotShown"] is True, "渲染后给 .en-dot 加 .show")
    check(sc["dotFlash"] is True, "首屏渲染加 .flash（触发一次亮起→扩散→淡出）")
    # k=120 → padL(68) + 120/240 * plotW(350) = 243（与曲线同 xOf，不是随便估的）
    check(lx is not None and abs(lx - 243) < 0.01, "红点 x = 68 + 120/240×350 = 243px",
          f"实测 {sc['dotLeft']!r}")
    # cssH = round(428*0.54) = 231；绘图区 14 ~ 14+187，末点 -5.65 / minV -9.85 → 约 121px
    check(ly is not None and 14 < ly < 201, "红点 y 落在绘图区内（不在 0 轴也不在底部）",
          f"实测 {sc['dotTop']!r}")
    check(abs(ly - (14 + (-5.65 / -9.85) * 187)) < 0.5, "红点 y 与末点同用 yOf(v)",
          f"实测 {ly}，应为 {14 + (-5.65 / -9.85) * 187:.2f}")
    # 放量态也钉在同一点（红点不随趋势色改变位置）
    up_lx = _px(out["upCase"]["dotLeft"])
    up_ly = _px(out["upCase"]["dotTop"])
    check(up_lx is not None and abs(up_lx - (68 + 120 / 240 * 350)) < 0.01,
          "放量态红点同样钉在末点 x", f"实测 {out['upCase']['dotLeft']!r}")
    # 放量态 y 轴要镜像（0 贴底、向上到峰值）；旧映射只按最小值算，
    # 正的百分比会映射到 y<0 直接被画出画布外 —— 用红点 y 兜住这条回归
    check(up_ly is not None and 14 <= up_ly <= 201,
          "放量态红点 y 落在绘图区内（y 轴已镜像，不再画到画布外）",
          f"实测 {out['upCase']['dotTop']!r}")
    up_ticks = [t for t in out["upCase"]["ctxText"] if t.endswith("%")]
    check(bool(up_ticks) and all(not t.startswith("-") for t in up_ticks),
          "放量态 y 轴刻度为正（镜像后刻度符号跟着翻）", f"实测 {up_ticks}")

    print("[⑧c] 红点只跟「数据有没有变」走")
    sig = out["sig"]
    check(sig == [True, False, True, False],
          "首屏闪 → 同数据不闪 → 换数据再闪 → 再同数据不闪",
          f"实测 {sig}")
    check(out["sigLeft"][0] != out["sigLeft"][1],
          "数据变了红点跟着末点移动（不是钉死在旧位置）",
          f"实测 {out['sigLeft']}")

    print("[⑨] 轮询节奏")
    check(out["pctFmt"] == ["-5.65", "+3.20", "+0.00"], "涨跌幅格式带符号两位小数",
          f"实测 {out['pctFmt']}")
    delays = out["delays"]
    check(delays == [3000, 30000, 60000, 60000, 60000],
          "trading→3s / break→30s / pre·closed 窗口内→60s / 窗口外不排",
          f"实测 {delays}")
    check(out["retry"] == [0, 2000, 4000, 8000, 0],
          "失败退避 2s/4s/8s，第 4 次失败不再重试", f"实测 {out['retry']}")
    # 退避函数测了还不够：得确认它真的接在 loadEnergyData 的失败分支上
    body = _extract_fn(src, "loadEnergyData") or ""
    check("energyRetryDelay(_energyFail + 1)" in body
          and "_energyFail += 1" in body and "_energyFail = 0" in body,
          "loadEnergyData 已接线：成功清零 / 失败按次数退避", f"函数体 {len(body)} 字符")


# ═══════════════════════════════════════════════════════════════════════
# ⑩ ~ ⑬ 后端行为层（合成数据，无网络）
# ═══════════════════════════════════════════════════════════════════════
def test_energy_behavior():
    from App import AppEnergy as E

    print("[⑩] r(t) 表：等速放量下的解析解")
    flat = {f"2026-01-{d:02d}": [1.0] * 240 for d in range(2, 9)}
    orig = E._fetch_minute_days
    E._fetch_minute_days = lambda client, code: flat
    try:
        table = E._build_ratio(None)
    finally:
        E._fetch_minute_days = orig

    bars = table["bars"]
    check(len(bars) == 240, "r 表 240 格", f"实测 {len(bars)}")
    check(abs(bars[0] - 1 / 240) < 2e-8, "r[0] = 1/240（首分钟占比）",
          f"实测 {bars[0]:.6f}")
    check(abs(bars[119] - 120 / 240) < 2e-8, "r[119] = 120/240（11:30 累计一半）",
          f"实测 {bars[119]:.6f}")
    check(abs(bars[239] - 1.0) < 2e-8, "r[239] = 1（收盘）")
    check(all(bars[i] <= bars[i + 1] + 1e-12 for i in range(239)), "r 逐格单调不减")
    check(table["samples"] == 7, "样本天数 = 合成 7 天", f"实测 {table['samples']}")

    print("[⑪] 预测反推 P = C / r")
    table2 = {"bars": [0.1, 0.2, 0.4, 1.0], "samples": 4}
    p1 = E._predict(table2["bars"], 10.0, 1)
    p2 = E._predict(table2["bars"], 20.0, 2)
    check(abs(p1 - 100.0) < 1e-9 and abs(p2 - 100.0) < 1e-9,
          "累计额翻倍 + r 翻倍 → 预测不变", f"实测 {p1}, {p2}")
    check(E._predict(table2["bars"], 10.0, 0) is None, "k=0 返回 None（未开盘）")
    check(E._predict(table2["bars"], 10.0, 99) is None, "k 越界返回 None")

    print("[⑫] 缓存过期判据")
    cache = {"trade_date": "2026-01-05", "bars": [0.1] * 240}
    orig_close = E._now_after_close
    try:
        E._now_after_close = lambda: True
        stale = E._is_stale(cache)
        check(isinstance(stale, bool), "_is_stale 返回布尔")
        # 收盘后：样本末日早于今天 → 该重建
        old = {"trade_date": "2000-01-01", "bars": [0.1] * 240}
        check(E._is_stale(old) is True, "收盘后样本末日落后 → 判过期")
        today = datetime.now().strftime("%Y-%m-%d")
        fresh = {"trade_date": today, "bars": [0.1] * 240}
        check(E._is_stale(fresh) is False, "收盘后样本末日=今天 → 不过期")
        # 周末 / 法定假日：样本末日推不动，重建也白重建 ⇒ 今天收盘后建过一次就别再拉
        tried = {"trade_date": "2000-01-01", "bars": [0.1] * 240,
                 "built_at": today + " 16:00:00"}
        check(E._is_stale(tried) is False,
              "周末/假日 15:00 后：今天已建过表 → 不再判过期（否则每个请求都重拉全量分钟线）")
        premade = {"trade_date": "2000-01-01", "bars": [0.1] * 240,
                   "built_at": today + " 09:00:00"}
        check(E._is_stale(premade) is True,
              "盘前冷启动建过表：收盘后仍要重建一次（把昨日收进样本）")
        E._now_after_close = lambda: False
        mid = {"trade_date": "2000-01-01", "bars": [0.1] * 240}
        check(E._is_stale(mid) is False, "盘中不因交易日推进而重建（当日未收盘）")
    finally:
        E._now_after_close = orig_close

    print("[⑬] 会话状态")
    check(E._session_status("2000-01-01") == "closed", "非当日 → closed")
    check(E._session_status("2000-01-01") in ("closed", "pre", "trading", "break"),
          "状态取值在四个枚举内")

    print("[⑭] 基准只认 live 的「上一交易日总量」：与 r 表样本末日无关")
    n = E._BARS_PER_DAY
    today = E.datetime.now().strftime("%Y-%m-%d")
    bars = [min(1.0, (k + 1) / n) for k in range(n)]
    tot_today, tot_prev = 13261.46e8, 13928.30e8
    cum = [tot_today * (k + 1) / n for k in range(n)]

    def _ratio_of(trade_date):
        return {"version": E._CACHE_VERSION, "trade_date": trade_date,
                "bars": bars, "samples": 20, "built_at": ""}

    def _live_of(day, cum_, prev_total, prev_day="2026-01-04"):
        return {"day": day, "cum": cum_, "snap": 0.0,
                "prev_day": prev_day, "prev_total": prev_total}

    orig_ratio, orig_live = E._get_ratio, E._live

    def _run(ratio, live):
        E._get_ratio = lambda *a, **k: ratio
        E._live = lambda: live
        try:
            return E.call_energy()
        finally:
            E._get_ratio, E._live = orig_ratio, orig_live

    # 三种表状态（盘中样本末日=昨天 / 收盘后=今天 / 表落后一天）基准必须同一个数
    mid = _run(_ratio_of("2026-01-05"), _live_of(today, cum[:n // 2], tot_prev))
    closed = _run(_ratio_of(today), _live_of(today, cum, tot_prev))
    lagged = _run(_ratio_of("2026-01-04"), _live_of(today, cum, tot_prev))

    check(abs(mid["yesterday"] - 13928.3) < 0.01,
          "盘中「昨日」= live.prev_total 13928.30 亿", f"实测 {mid['yesterday']}")
    check(abs(closed["yesterday"] - 13928.3) < 0.01,
          "收盘后「昨日」仍是 13928.30 亿（不是今天自己的 13261.46）",
          f"实测 {closed['yesterday']}")
    check(abs(lagged["yesterday"] - 13928.3) < 0.01,
          "r 表样本末日落后一天也不影响基准（不再读表里的日总量）",
          f"实测 {lagged['yesterday']}")
    check(closed["shrink"] is True, "收盘后仍判缩量（不会误判成放量、整条曲线转红）",
          f"实测 shrink={closed['shrink']} pct={closed['pct']}")
    check(closed["pct"] == mid["pct"],
          "收盘前后 pct 同基准（曲线不会在收盘瞬间整体抬到 0% 附近）",
          f"盘中 {mid['pct']} / 收盘 {closed['pct']}")
    check(closed["points"][-1][1] == closed["pct"],
          "曲线末点 = 面板 pct（两者用同一条基准）",
          f"末点 {closed['points'][-1]} / pct {closed['pct']}")

    # 基准取不到时不许退回表里的旧数（那正是 13105 的来路），必须显式报错
    E._get_ratio = lambda *a, **k: _ratio_of("2026-01-05")
    E._live = lambda: _live_of(today, cum, 0.0)
    try:
        E.call_energy()
        raised = False
    except Exception:                       # noqa: BLE001 —— 只关心有没有抛
        raised = True
    finally:
        E._get_ratio, E._live = orig_ratio, orig_live
    check(raised, "prev_total 缺失 ⇒ DataFetchError（不静默退回 r 表旧值）")

    print("[⑮] 非交易日：「昨日」= 展示日的前一交易日，不是周六/假日当天")

    class _FakeDT:
        """假时钟：只替 datetime.now()，其余行为照旧"""
        now_value = None

        @classmethod
        def now(cls):
            return cls.now_value

    orig_dt = E.datetime

    def _run_at(when, ratio, day, cum_, prev_total):
        _FakeDT.now_value = when
        E.datetime = _FakeDT
        return _run(ratio, _live_of(day, cum_, prev_total))

    tot_tue, tot_mon = 13000e8, 11000e8
    cum_tue = [tot_tue * (k + 1) / n for k in range(n)]
    try:
        # 周日 11-29 打开：最近交易日是周五 11-27，昨日必须是周四 11-26
        sun = _run_at(datetime(2026, 11, 29, 11, 0),
                      _ratio_of("2026-11-27"), "2026-11-27", cum, tot_prev)
        # 同一天，但 r 表还是周五收盘前建的（样本末日=周四）
        sun2 = _run_at(datetime(2026, 11, 29, 11, 0),
                       _ratio_of("2026-11-26"), "2026-11-27", cum, tot_prev)
        # 周中法定假日（周三 11-25 休市，最近交易日是周二 11-24）
        hol_am = _run_at(datetime(2026, 11, 25, 10, 0),
                         _ratio_of("2026-11-24"), "2026-11-24", cum_tue, tot_mon)
        hol_pm = _run_at(datetime(2026, 11, 25, 16, 0),
                         _ratio_of("2026-11-24"), "2026-11-24", cum_tue, tot_mon)
    finally:
        E.datetime = orig_dt

    check(abs(sun["yesterday"] - 13928.3) < 0.01,
          "周日打开「昨日」= 周四 13928.30 亿（周五的前一交易日，绝不是周六）",
          f"实测 {sun['yesterday']}")
    check(sun["trade_date"] == "2026-11-27",
          "周日面板日期 = 最近交易日 11-27（不是周日自己）", f"实测 {sun['trade_date']}")
    check(sun["yesterday"] != sun["actual"],
          "「昨日」不等于展示日自己（否则 pct 塌成 0、整条曲线贴 0 轴）",
          f"昨日 {sun['yesterday']} / 实际 {sun['actual']}")
    check(abs(sun2["yesterday"] - 13928.3) < 0.01,
          "r 表还停在周四时，周日仍取 13928.30（改由 live.prev_total 提供）",
          f"实测 {sun2['yesterday']}")
    check(abs(hol_am["yesterday"] - 11000.0) < 0.01,
          "法定假日打开「昨日」= 周一 11000 亿（不是假日当天）",
          f"实测 {hol_am['yesterday']}")
    check(hol_am["yesterday"] == hol_pm["yesterday"] and hol_am["pct"] == hol_pm["pct"],
          "假日 10:00 与 16:00 同基准同 pct（不会在 15:00 那一刻跳变）",
          f"{hol_am['yesterday']}/{hol_am['pct']} vs {hol_pm['yesterday']}/{hol_pm['pct']}")
    check(sun["status"] == "closed" and hol_am["status"] == "closed",
          "非交易日 status=closed（前端只走 60s 兜底轮询）")

    print("[⑯] 当日永不进 r 表样本（15:00:13 那根只有收盘竞价的零头）")
    today_key = today
    synth = {f"2026-01-{d:02d}": [1.0] * 240 for d in range(2, 9)}
    # 当日：240 根齐全，末根只有 0.01（2026-11-26 15:00:13 的真实形态：
    # 0.08 亿 vs 回填后 156.67 亿）——「根数够 / 末格有量」两条都挡不住它
    synth[today_key] = [1.0] * 239 + [0.01]
    orig_days = E._fetch_minute_days
    E._fetch_minute_days = lambda client, code: synth
    try:
        table = E._build_ratio(None)
    finally:
        E._fetch_minute_days = orig_days
    check(table["trade_date"] == "2026-01-08",
          "样本末日 = 昨日 2026-01-08（当日 1.00 亿那根没被当成完整日）",
          f"实测 {table['trade_date']}")
    # 当日若混进样本，r 表末段会被拉高：末根 0.01 那天的「末根占比」= 1.0 但
    # 分母只有 238.01，权重最大 ⇒ r[238] 明显 > 1.0 的邻值。这里只用样本末日断言。
    check(table["samples"] == 7, "样本 7 天（当日被剔掉）", f"实测 {table['samples']}")

    print("[⑰] 盘前：只有服务端那根占位 bar 时不吐 -100%")
    pre = _run(_ratio_of("2026-01-05"), _live_of(today, [0.0], tot_prev))
    check(pre["bars_done"] == 0, "bars_done = 0（占位 bar 不算已走完）",
          f"实测 {pre['bars_done']}")
    check(pre["points"] == [], "曲线为空（不画一点 -100%）", f"实测 {pre['points']}")
    check(pre["predict"] == 0 and pre["pct"] == 0.0 and pre["delta"] == 0,
          "预测 0 / pct 0.00 / 增量 0（不是 -100%）",
          f"实测 predict={pre['predict']} pct={pre['pct']} delta={pre['delta']}")
    check(abs(pre["yesterday"] - 13928.3) < 0.01,
          "盘前照样报准昨日总量能 13928.30 亿", f"实测 {pre['yesterday']}")
    check(pre["shrink"] is False, "盘前不判缩量/放量（前端走中性灰）",
          f"实测 shrink={pre['shrink']}")

    print("[⑱] r 表剔除形状异常日（指数调仓 / 午后爆量）")

    def _build(synth):
        orig_fetch = E._fetch_minute_days
        E._fetch_minute_days = lambda client, code: synth
        try:
            return E._build_ratio(None)
        finally:
            E._fetch_minute_days = orig_fetch

    # ① 全同样的 7 天：MAD=0，绝对下限也挡得住 ⇒ 一个都不剔（解析解护栏）
    t = _build({f"2026-01-{d:02d}": [1.0] * 240 for d in range(2, 9)})
    check(t["samples"] == 7 and abs(t["bars"][119] - 0.5) < 1e-9,
          "形状一致的样本不剔除（MAD=0 时不下手）",
          f"实测 samples={t['samples']} r[119]={t['bars'][119]:.6f}")

    # ② 8 天，末日把 80% 的量堆在下午（2026-11-27 的形态）：整日剔除
    synth = {f"2026-02-{d:02d}": [1.0] * 240 for d in range(2, 10)}
    synth["2026-02-09"] = [0.5] * 120 + [2.0] * 120
    t = _build(synth)
    check(t["samples"] == 7, "异常日整日剔除（8 → 7 天）",
          f"实测 samples={t['samples']}")
    check(t["trade_date"] == "2026-02-08",
          "样本末日退回上一个正常日（异常日不得当样本末日）",
          f"实测 {t['trade_date']}")
    check(abs(t["bars"][119] - 0.5) < 1e-9,
          "r(11:30) 不被异常日拖低（不剔除会掉到 0.4625）",
          f"实测 {t['bars'][119]:.6f}")
    check(abs(t["bars"][239] - 1.0) < 1e-9, "剔除后末根仍为 1（收盘预测不偏）",
          f"实测 {t['bars'][239]:.6f}")

    # ③ 偏差 5 个百分点 < 8pp 绝对下限：正常日不误杀
    synth = {f"2026-03-{d:02d}": [1.0] * 240 for d in range(2, 8)}
    synth["2026-03-07"] = [0.45] * 120 + [0.55] * 120
    t = _build(synth)
    check(t["samples"] == 6, "只差 5 个百分点的日子保留（不误杀）",
          f"实测 samples={t['samples']}")

    # ④ 5 天样本：走入口保护（`len(hist) <= 5` 直接返回），判据根本不参与
    synth = {f"2026-04-{d:02d}": [1.0] * 240 for d in range(2, 7)}
    synth["2026-04-06"] = [0.2] * 120 + [2.0] * 120
    t = _build(synth)
    check(t["samples"] == 5, "5 天样本走入口保护（不够判断，原样入表）",
          f"实测 samples={t['samples']}")

    # ⑤ 剔除后不足 5 天：整批保留（宁带一个异常日，也不拿 4 天建表）
    #    6 天里 2 天异常 ⇒ kept=4，这才是「保底」分支真正被触达的构造
    synth = {f"2026-04-{d:02d}": [1.0] * 240 for d in range(2, 8)}
    for d in ("2026-04-06", "2026-04-07"):
        synth[d] = [0.2] * 120 + [2.0] * 120
    t = _build(synth)
    check(t["samples"] == 6 and t["trade_date"] == "2026-04-07",
          "剔除后只剩 4 天 ⇒ 整批保留 6 天（不拿 4 天建表）",
          f"实测 samples={t['samples']} trade_date={t['trade_date']}")
    check(abs(t["bars"][119] - 0.34435796) < 1e-6,
          "整批保留时异常日仍在样本里（r(11:30)=0.3444，不是干净的 0.5）",
          f"实测 {t['bars'][119]:.8f}")

    # ⑥ 边界：剔除后恰好 5 天（7 天含 2 异常日 ⇒ kept=5）⇒ 剔除生效
    synth = {f"2026-05-{d:02d}": [1.0] * 240 for d in range(2, 9)}
    for d in ("2026-05-07", "2026-05-08"):
        synth[d] = [0.2] * 120 + [2.0] * 120
    t = _build(synth)
    check(t["samples"] == 5 and t["trade_date"] == "2026-05-06",
          "剔除后剩 5 天 ⇒ 剔除生效（保底线是 4 天才回退，5 天照剔）",
          f"实测 samples={t['samples']} trade_date={t['trade_date']}")

    print("[⑲] r 表口径：各日占比加权，不是成交额合并")
    # 构造：4 天每天 0.1×240（全日 24 亿），末日 1.0×120 + 1.1×120（全日 252 亿）。
    # 末日 11:30 占比 0.47619，偏离中位 0.5 只有 2.4pp < 8pp ⇒ 不被剔除。
    # 两种口径在这里分得开：占比加权 0.494556、成交额合并 0.481980（差 1.26pp）。
    synth = {f"2026-01-{d:02d}": [0.1] * 240 for d in range(2, 6)}
    synth["2026-01-06"] = [1.0] * 120 + [1.1] * 120
    t = _build(synth)
    check(t["samples"] == 5, "5 天全部入表（末日偏差 2.4pp 不触发剔除）",
          f"实测 samples={t['samples']}")
    check(abs(t["bars"][119] - 0.49455620) < 1e-6,
          "r(11:30)=0.494556：先算每日占比再加权（_build_ratio 的真实口径）",
          f"实测 {t['bars'][119]:.8f}")
    check(abs(t["bars"][119] - 0.481980) > 0.01,
          "不等于成交额合并口径 0.481980（按日总量加权会把大额日放大 10 倍）",
          f"实测 {t['bars'][119]:.8f}")

    print("[⑳] 异常日判据用 11:30 占比，不是更早的切片")
    # 三天形状：5 天均匀（11:30 占比恒 0.5）、1 天开盘 10 分钟爆量、1 天早盘无量
    # （2026-11-11 的真实形态：10:20 沪 0.3609 为近 20 日第 3 低，11:30 合并 0.5538
    #  正常 ⇒ 未被剔除）。11:30 判据下两天各只偏 2.2pp < 8pp ⇒ 全保留；
    # 判据切成 [:10] / [:50] 后爆量日偏 25.5 / 15.4pp ⇒ 必被剔除，samples 7→6。
    # 只放「早盘无量」那一天是不够的：短切片下所有日子的占比同步下降，中位一起
    # 降到 0.042，偏差只剩 4.1pp，够不到 8pp 绝对下限 ⇒ 断言恒真（无效护栏）。
    synth = {f"2026-02-{d:02d}": [1.0] * 240 for d in (2, 3, 4, 5, 7)}
    synth["2026-02-06"] = [9.0] * 10 + [0.5] * 110 + [1.32] * 120   # 开盘爆量
    synth["2026-02-08"] = [0.01] * 10 + [1.0] * 230                 # 早盘无量
    t = _build(synth)
    check(t["samples"] == 7 and t["trade_date"] == "2026-02-08",
          "爆量日与无水日都该入表（判据只看 11:30，samples 7 不掉）",
          f"实测 samples={t['samples']} trade_date={t['trade_date']}")
    check(abs(t["bars"][119] - 0.49290368) < 1e-6,
          "r(11:30)=0.492904：爆量日 0.4779、无水日 0.4785，各只偏 2.2pp 都入表",
          f"实测 {t['bars'][119]:.8f}")


# ═══════════════════════════════════════════════════════════════════════
def test_ratio_ref_rebuild():
    """㉒ 隔 N 天后打开：r 表样本末日落后「最近完整交易日」→ 强制重建一次。"""
    from App import AppEnergy as E

    orig = (E._RATIO_CACHE, E._load_ratio_disk, E._save_ratio_disk,
            E._build_ratio, E._call, E.datetime)
    saved = []
    try:
        class _FakeDT:
            @classmethod
            def now(cls):
                return datetime(2026, 12, 31, 10, 30)

        E.datetime = _FakeDT

        # ① ref 推导：盘中/盘前/盘后（day==今天）→ 上一交易日；周末等（day<今天）→ day
        check(E._ratio_ref("2026-12-31", "2026-12-30") == "2026-12-30",
              "㉒ ref：盘中（day==今天）取上一交易日")
        check(E._ratio_ref("2026-12-30", "2026-12-29") == "2026-12-30",
              "㉒ ref：非交易日（day<今天）取最近交易日")
        check(E._ratio_ref("2026-12-31", "") == "",
              "㉒ ref：prev_day 缺失 → 空串（不额外强建）")

        old = {"version": E._CACHE_VERSION, "trade_date": "2026-11-20",
               "bars": [0.1] * 240, "samples": 20,
               "built_at": "2026-11-20 15:30:00"}

        # ② 隔 N 天后盘中：磁盘表停在 11-20，ref=12-30 → 重建补齐
        builds = []

        def fake_build(client):
            builds.append(1)
            return {"version": E._CACHE_VERSION, "trade_date": "2026-12-30",
                    "bars": [0.2] * 240, "samples": 20,
                    "built_at": "2026-12-31 10:30:00"}

        E._RATIO_CACHE = None
        E._load_ratio_disk = lambda: dict(old)
        E._save_ratio_disk = lambda d: saved.append(dict(d))
        E._build_ratio = fake_build
        E._call = lambda fn: fn(None)

        d1 = E._get_ratio("2026-12-30")
        check(len(builds) == 1 and d1["trade_date"] == "2026-12-30",
              "㉒ 盘中隔 N 天打开：样本末日落后最近完整交易日 → 重建补齐",
              f"builds={len(builds)} td={d1.get('trade_date')}")
        check(d1.get("probed_for") == "2026-12-30"
              and saved and saved[-1].get("probed_for") == "2026-12-30",
              "㉒ probed_for 随表落盘（记录已针对哪个 ref 重建）",
              str(saved[-1:])[:140])
        d2 = E._get_ratio("2026-12-30")
        check(len(builds) == 1 and d2 is d1,
              "㉒ 同一 ref 再次请求：命中内存表、零新增重建",
              f"builds={len(builds)}")
        d3 = E._get_ratio("2026-12-29")
        check(len(builds) == 1 and d3 is d1,
              "㉒ ref 不晚于样本末日：不重建", f"builds={len(builds)}")

        # ③ 数据源延迟：重建后仍落后 ref → 同一 ref 不反复拉全量
        builds.clear()
        E._RATIO_CACHE = None
        E._load_ratio_disk = lambda: dict(old)

        def fake_lag(client):
            builds.append(1)
            return {"version": E._CACHE_VERSION, "trade_date": "2026-11-20",
                    "bars": [0.2] * 240, "samples": 20,
                    "built_at": "2026-12-31 10:30:00"}

        E._build_ratio = fake_lag
        d4 = E._get_ratio("2026-12-30")
        d5 = E._get_ratio("2026-12-30")
        check(len(builds) == 1 and d4 is d5,
              "㉒ 源延迟（重建后仍落后 ref）：同一 ref 不反复重建",
              f"builds={len(builds)} td={d4['trade_date']}")
        d6 = E._get_ratio("2026-12-31")
        check(len(builds) == 2,
              "㉒ ref 推进到下一交易日 → 允许再试一次",
              f"builds={len(builds)} td={d6['trade_date']}")
    finally:
        (E._RATIO_CACHE, E._load_ratio_disk, E._save_ratio_disk,
         E._build_ratio, E._call, E.datetime) = orig


def test_shared_client_connection():
    """[㉑] 共享行情连接 / 失败重建 / 错误收敛（2026-12-25）"""
    from App import AppEnergy as E

    print("[㉑] 共享行情连接：全进程单 client、失败丢弃重建、错误收敛成 DataFetchError")

    class ResponseTimeoutError(Exception):
        """与 eltdx.exceptions.ResponseTimeoutError 同名（按类名识别，不依赖 eltdx）"""

    class ConnectionClosedError(ResponseTimeoutError):
        pass

    class FakeClient:
        def __init__(self, tag):
            self.tag = tag
            self.closed = False
            self.close_raises = False

        def close(self):
            if self.close_raises:
                raise ResponseTimeoutError("7709 response timed out during connect")
            self.closed = True

    orig_new, orig_client = E._new_client, E._CLIENT
    made = []

    def _install():
        """每个子用例复位：新的假 client 工厂 + 空连接池"""
        del made[:]
        E._CLIENT = None
        def _fake_new():
            c = FakeClient(len(made) + 1)
            made.append(c)
            return c
        E._new_client = _fake_new

    try:
        # ① 连续调用复用同一个 client（不再是 thread-local 每线程一个）
        _install()
        seen = []
        E._call(lambda c: seen.append(c.tag))
        E._call(lambda c: seen.append(c.tag))
        check(len(made) == 1 and seen == [1, 1],
              "连续两次 _call 复用同一 client（单例）",
              f"made={len(made)} seen={seen}")

        # ② 多线程并发：6 线程同时进只会创建 1 个 client，且都跑通
        _install()
        barrier = threading.Barrier(6)
        tags = []

        def _worker():
            barrier.wait()
            tags.append(E._call(lambda c: c.tag))

        threads = [threading.Thread(target=_worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        check(len(made) == 1 and tags == [1] * 6,
              "6 线程并发只建 1 个 client（串行复用，不各翻一遍代码表）",
              f"made={len(made)} tags={tags}")

        # ③ 传输异常 → 丢弃坏 client、重建一次成功
        _install()
        calls = []

        def _flaky(c):
            calls.append(c.tag)
            if c.tag == 1:
                raise ResponseTimeoutError("7709 response timed out during response")
            return "ok"

        r = E._call(_flaky)
        check(r == "ok" and calls == [1, 2] and made[0].closed and E._CLIENT is made[1],
              "传输异常 ⇒ 弃旧建新重试成功（旧 client 已 close）",
              f"r={r} calls={calls} closed={made[0].closed} "
              f"cur={E._CLIENT and E._CLIENT.tag}")

        # ④ 子类名异常也按 MRO 命中（ConnectionClosedError 是 ResponseTimeoutError 子类）
        _install()
        calls = []

        def _closed(c):
            calls.append(c.tag)
            if c.tag == 1:
                raise ConnectionClosedError("7709 runtime command channel is closed")
            return "ok2"

        r = E._call(_closed)
        check(r == "ok2" and calls == [1, 2],
              "MRO 类名命中：ConnectionClosedError 也触发重建重试",
              f"r={r} calls={calls}")

        # ⑤ 两次都失败 → DataFetchError（502），第二只 client 也被丢弃（不留毒 client）
        _install()
        calls = []

        def _always_down(c):
            calls.append(c.tag)
            raise ResponseTimeoutError("7709 response timed out during connect")

        err = None
        try:
            E._call(_always_down)
        except Exception as exc:      # 宽捕获：类型不对也要落到 check 出 [FAIL]
            err = exc
        check(isinstance(err, E.DataFetchError) and "重建重试后仍失败" in str(err)
              and "timed out during connect" in str(err),
              "两次都失败 ⇒ 收敛成 DataFetchError（带原始原因）",
              f"err={err!r}")
        check(len(made) == 2 and calls == [1, 2] and all(c.closed for c in made)
              and E._CLIENT is None,
              "重试失败的 client 不留守：两只都 close、_CLIENT 置 None",
              f"made={len(made)} calls={calls} closed={[c.closed for c in made]} "
              f"cur={E._CLIENT}")
        # 下一个请求应当拿到全新的 client（不是上一只已失效的）
        r = E._call(lambda c: c.tag)
        check(r == 3 and len(made) == 3,
              "下一次请求新建第 3 只 client（不复用失效的第 2 只）",
              f"r={r} made={len(made)}")

        # ⑤b 重试分支抛非传输异常（真 bug）：不丢刚建的新 client，原样上抛
        _install()
        calls = []

        def _flaky_then_bug(c):
            calls.append(c.tag)
            if c.tag == 1:
                raise ResponseTimeoutError("7709 response timed out during response")
            raise ValueError("bug on fresh client")

        raised = None
        try:
            E._call(_flaky_then_bug)
        except Exception as exc:
            raised = exc
        check(type(raised) is ValueError and calls == [1, 2] and len(made) == 2
              and made[0].closed and not made[1].closed
              and E._CLIENT is made[1],
              "重试分支非传输异常：新 client 不丢、ValueError 原样上抛",
              f"raised={raised!r} calls={calls} made={len(made)} "
              f"closed={[c.closed for c in made]} "
              f"cur={E._CLIENT and E._CLIENT.tag}")

        # ⑥ 失效 client 的 close() 再抛超时被吞掉，不挡重建
        _install()
        closer = E._new_client()
        closer.close_raises = True
        E._CLIENT = closer
        calls = []

        def _flaky2(c):
            calls.append(c.tag)
            if c.tag == 1:
                raise ResponseTimeoutError("x")
            return "ok3"

        r = E._call(_flaky2)
        check(r == "ok3" and calls == [1, 2],
              "失效 client 的 close() 再抛超时不影响重建",
              f"r={r} calls={calls}")

        # ⑦ 非传输异常（真 bug）不重试、不丢连接，原样上抛
        _install()
        calls = []

        def _bug(c):
            calls.append(c.tag)
            raise ValueError("bug")

        raised = None
        try:
            E._call(_bug)
        except Exception as exc:      # 宽捕获：被包成别的异常也要落到 check
            raised = exc
        check(type(raised) is ValueError and calls == [1] and len(made) == 1
              and E._CLIENT is made[0] and not made[0].closed,
              "非传输异常不重试不丢连接（ValueError 原样上抛）",
              f"raised={raised!r} calls={calls} made={len(made)} "
              f"cur={E._CLIENT and E._CLIENT.tag}")

        # ⑧ 数据源领域异常不重试、原样穿透（不包成「连接不可用」）
        _install()
        calls = []

        def _empty(c):
            calls.append(c.tag)
            raise E.DataFetchError("eltdx 未返回分钟线: sh000001")

        raised = None
        try:
            E._call(_empty)
        except Exception as exc:
            raised = exc
        check(type(raised) is E.DataFetchError and "未返回分钟线" in str(raised)
              and calls == [1],
              "DataFetchError 不重试、原样穿透（不误包成连接故障）",
              f"raised={raised!r} calls={calls}")

        # ⑨ 静态契约：不再用 thread-local、共享 client 有 Lock、eltdx 仍惰性 import
        src = read(os.path.join(REPO_ROOT, "App", "AppEnergy.py"))
        check("threading.local" not in src and "_LOCAL" not in src,
              "AppEnergy 不再使用 thread-local client")
        check("_CLIENT_LOCK = threading.Lock()" in src
              and "with _CLIENT_LOCK:" in src,
              "共享 client 由模块级 _CLIENT_LOCK 串行化")
        check(re.search(r"^from eltdx import", src, re.M) is None,
              "eltdx 仍是函数内惰性 import（缺包不影响 App 启动）")
    finally:
        E._new_client = orig_new
        E._CLIENT = orig_client


# ═══════════════════════════════════════════════════════════════════════
def main():
    print("===== 盘中量能面板契约护栏 =====")
    test_static()
    test_real_render()
    test_energy_behavior()
    test_ratio_ref_rebuild()
    test_shared_client_connection()
    print(f"===== 合计 {len(_FAILURES)} 项失败 =====")
    if _FAILURES:
        for f in _FAILURES:
            print("  - " + f)
        sys.exit(1)
    print("===== 全部通过 =====")
    sys.exit(0)


if __name__ == "__main__":
    main()
