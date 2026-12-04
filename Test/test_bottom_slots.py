# -*- coding: utf-8 -*-
"""底部指标区「单窗双槽位 + RSI」改造的护栏（2026-10-09）。

对应设计 `Docs/底部指标区改造设计_单窗双槽位.md` §4.3 的四条建议护栏：

  ① 槽位几何不变式（node 抽**真实源码**执行）
     · n = 1（双窗）时 getBottomSlotLabelArea(0) / getBottomSlotPlotArea(0) 与改造前
       getMacdTextArea() / getVolArea() 的公式**逐像素相同** ⇒ 双窗零回归
     · n = 2（单窗）时 label0 ∪ plot0 ∪ label1 ∪ plot1 恰好铺满底部区，无重叠无空隙
     · 每槽绘图窗高度 slotH(n) = netH×VOL_RATIO − MACD_TEXT_HEIGHT，**与 n 无关**
     · 底部区下沿恒 ≡ L.top + netH（与改造前 volArea 下沿同值）
  ② RSI 数值对齐（两份**后端**实现逐点比对）
     · App/AppUtils.calculate_rsi(period) ≡ Math/RSI.RSI(period)，含「前 period−1 根
       用简单平均」这个非标准播种口径
     · 边界：首根恒 50；down == 0 → 100/0；全平 → 末根 0；样本 < period
     · 预览 bar 继承：_inherit_metrics_for_preview_bar 把 rsi 一并继承
     · SSE 侧 _apply_rsi_full 定义 1 处、两条快照路径都调用
  ③ chip 命中与双击分派（源码契约）
     · getBottomSlotChipRect(i) / hitBottomSlotChip(x, y) 是纯函数且被 click 消费
     · 双击底带统一走 handleBottomAreaDblClick：vol 槽绘图窗内切显示模式，
       其余位置仍只做命中拦截（不落到底下的「双击空白 → 恢复全视图」）
     · 双击不切槽位（无 _showVolume = !_showVolume）；chip 按 BOTTOM_ORDER 循环
     · P2：存储值在当前图不可用时，chip 仍按 3 项循环，但只写会话态显示覆盖，
       _bottomSlots / _subBottomSlots 深比较不变、saveOverlaySettings 0 次（node 抽真函数跑）
     · 单击处理器用 click.detail > 1 忽略双击的第二次点击（不得连切两位）
  ④ 翻转视图一致性（node 抽 rsiToY 真执行 + 源码反锚点）
     · rsiToY(v) 翻转前后之和 ≡ 2×area.y + area.h —— 对**任意**值域成立（不再只对 [0,100]）
     · 值域**中点**是翻转不动点且恰在绘图窗正中；值域关于 50 对称时 80 / 20 互换
     · drawRsi / drawRsiAxis 的所有 y 都走 rsiToY(v)，**禁**硬编码相对比例
       （area.h * 0.2 / * 0.8 / * 0.5 之类）
     · drawRsiAxis 档位 = 与参考线同源的语义档位 80 / 50 / 20（非 MACD 的零线 "0"）
     · RSI 分支不做颜色对调（只翻 Y 位置、不改颜色）
  ⑤ RSI 观感契约（颜色 / 参考线 / chip / 标签行分割线 / 点虚线）
     · 曲线色 ≡ MACD 白线色（COLORS.rsi == COLORS.dif）；白 = 20~80 中间段，
       超买 / 超卖两段的取值见 ⑩；标签数值用 COLORS.dif
     · 三条参考线 = [50, 80, 20]，统一「细点虚线」[1, 3]（不再各自 setLineDash）
     · chip 短名 'RSI'（标签行仍带参数 RSI(12):，与 MACD 槽「chip=MACD / 标签带参数」同构）
     · 槽 1..n-1 的标签行上沿补分割线（槽 0 那条已由主图末条网格线给出，不叠画两遍）
  ⑥ RSI 值域自适应（node 真执行 getRsiRange + 源码锚点）
     · 值域 = 可见窗口 rsi 的 min/max ± 5%（随放大/滚动而变，不再固定 [0,100]）
     · 空窗 / 无 rsi 字段 / 全缺值 → 回落 [0,100]；整窗恒等 → 不塌陷；缺值点被跳过
     · 量化证明：窗口收窄到波动极小的区间，占屏比从 span/100 升到 span/(span×1.1)
  ⑦ RSI 周期同源（源码正则 + 真导入）
     · 五处必须同值：`Math/RSI.py` 默认 period / `ChanConfig.rsi_cycle` 默认 /
       `App/AppUtils.RSI_CYCLE` / `Backtest/Runner` 覆盖值 / 前端标签 `RSI(12)`
     · 核心旧默认 14 与展示侧 12 不一致（不报错、只出错值）⇒ 统一为 12 并钉死
  ⑧ 核心 `klu.rsi` ≡ 展示侧 `calculate_rsi`（真实数据夹具跑一趟 CChan）
     · 输入同源：`tdx_data_context(records)` 注入的那批 == 展示侧 `closes` 那批
     · 输出同值：`klu.rsi` 与 `calculate_rsi(closes)` 逐点差 < 1e-9
  ⑨ RSI 增量 `RsiStream` ≡ 全量 `calculate_rsi`（**逐位 ==**，不是容差内）
     · 随机 300 组 × 4 个周期 + 边界（首根 / 全平 / 单调 / 样本<period / 切换点）
     · tick 用法：n−1 处快照 `copy().feed(末根)` ≡ 全量末根，且快照不被污染
     · 源码反锚点：SSE tick 路径不再有 `calculate_rsi(closes)` 全量调用
  ⑩ RSI 折线分段着色（node 真执行 rsiColorOf / rsiSegmentCuts / drawRsi + 桩 ctx）
     · 取色映射：≥ 超买阈值（80）→ MACD 红柱色、≤ 超卖阈值（20）→ MACD 绿柱色、其余 → 白
     · 变色点 = 与阈值线的交点（线性插值）；擦线（端点恰好压在阈值上）不产生零长段
     · 端到端（真跑 drawRsi 记 stroke）：红段每点 ≥ 80 / 绿段每点 ≤ 20 / 白段居中，
       且各段首尾逐点重合（无断口 / 无重叠）
     · 翻转视图颜色序列逐段不变、y 逐点镜像；缺值处断笔不连桥
     · 源码反锚点：两个阈值由 RSI_REF_VALUES 派生、三档取色全走 COLORS 引用
     · 值级位置规则：两个柱色的字面量值全文件各只出现一次（就是 COLORS 里的定义）
       —— 函数级扫描看不见「值被复制到函数外」，值级计数能看见

零网络、零浏览器、秒级。跑法：python Test/test_bottom_slots.py
"""
import ast
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TEST_DIR)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

APP_JS = os.path.join(REPO_ROOT, "Frontend", "app.js")
APPSSE_PY = os.path.join(REPO_ROOT, "App", "AppSSE.py")

VOL_RATIO = 0.2
MACD_TEXT_HEIGHT = 14

_passed = 0
_failed = []


def rec(no, title, ok, detail=""):
    global _passed
    if ok:
        _passed += 1
        print("[PASS] %s %s" % (no, title))
        if detail:
            print("        " + detail)
    else:
        _failed.append("%s %s | %s" % (no, title, detail))
        print("[FAIL] %s %s" % (no, title) + (" | " + detail if detail else ""))


def read(path):
    with io.open(path, encoding="utf-8", newline="") as f:
        return f.read().replace("\r\n", "\n")


# ══════════════════════════════════════════════════════════════════
# JS 源码抽取（花括号配对；跳过字符串 / 模板串 / 注释）
# ══════════════════════════════════════════════════════════════════
def _to_matching_brace(src, i):
    """i 指向 '{'，返回配对 '}' 之后的下标。"""
    depth, n = 0, len(src)
    while i < n:
        c = src[i]
        if c in "\"'`":
            q, i = c, i + 1
            while i < n:
                if src[i] == "\\":
                    i += 2
                    continue
                if src[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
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
        raise AssertionError("未找到 function %s" % name)
    b = src.index("{", m.end())
    return src[m.start():_to_matching_brace(src, b)]


def const_line(src, pat):
    m = re.search(pat, src, re.M)
    if not m:
        raise AssertionError("未匹配常量: %s" % pat)
    return m.group(0)


def strip_comments(src):
    """剥掉 JS 的 // 与 /* */ 注释（保留字符串字面量内容）。"""
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c in "\"'`":
            q = c
            out.append(c)
            i += 1
            while i < n:
                out.append(src[i])
                if src[i] == "\\":
                    if i + 1 < n:
                        out.append(src[i + 1])
                        i += 2
                        continue
                if src[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def find_node():
    cand = [os.environ.get("NODE_EXE"), shutil.which("node")]
    for c in cand:
        if c and os.path.isfile(c):
            return c
    return None


def run_node(src, tag):
    node = find_node()
    if not node:
        rec(tag, "node 可用（离线执行真实代码段）", False, "未找到 node")
        return None
    tmp = tempfile.mkdtemp(prefix="bottom_slots_")
    p = os.path.join(tmp, "drv.js")
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(src)
    try:
        r = subprocess.run([node, p], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if r.returncode != 0:
        rec(tag, "node 执行成功", False, (r.stderr or "").strip()[:400])
        return None
    return json.loads(r.stdout)


# ══════════════════════════════════════════════════════════════════
# ① 槽位几何不变式
# ══════════════════════════════════════════════════════════════════
GEO_TAIL = r"""
function measure(dual) {
  isDualWindow = dual;
  const n = SLOT_COUNT();
  const L = getLayoutParams();
  const netH = canvas.clientHeight - L.top - L.bottom - L.gap;
  const chartH = netH * (1 - L.volRatio);
  const labels = [], plots = [];
  for (let i = 0; i < n; i++) {
    labels.push(getBottomSlotLabelArea(i));
    plots.push(getBottomSlotPlotArea(i));
  }
  return { n: n, L: L, netH: netH, chartH: chartH,
           total: netH * L.volRatio, labels: labels, plots: plots,
           bottomBottomY: getBottomAreaBottomY() };
}
// 单窗几何下的 netH（与 measure(false) 一致）及按 volRatioFor 推出的每槽高。
// 注意双窗走 DUAL_LAYOUT（volRatio 0.30），**不**经 volRatioFor ⇒ 「与槽数无关」
// 只在同一窗口几何（单窗 PADDING/GAP）下成立，双窗另由零回归两条断言钉住。
function slotHFor(n, netH) {
  return (netH * volRatioFor(n) - n * MACD_TEXT_HEIGHT - (n - 1) * SLOT_GAP) / n;
}
const netH_single = canvas.clientHeight - PADDING.top - PADDING.bottom - GAP;
const out = { single: measure(false), dual: measure(true),
              volRatioFor1: volRatioFor(1), volRatioFor2: volRatioFor(2),
              netHSingle: netH_single,
              slotH1: slotHFor(1, netH_single), slotH2: slotHFor(2, netH_single) };
process.stdout.write(JSON.stringify(out));
"""


def _geo_driver(js, W, H):
    return "\n".join([
        const_line(js, r"const PADDING = \{[^}]*\};"),
        const_line(js, r"const VOL_RATIO = [^\n]*"),
        const_line(js, r"const MACD_TEXT_HEIGHT = \d+;"),
        const_line(js, r"const SLOT_GAP = \d+;"),
        const_line(js, r"const DUAL_LAYOUT = \{[^}]*\};"),
        const_line(js, r"const SLOT_COUNT = \(\) => \(isDualWindow \? 1 : 2\);"),
        "let isDualWindow = false;",
        "let canvas = { clientWidth: %d, clientHeight: %d };" % (W, H),
        fn_src(js, "volRatioFor"),
        fn_src(js, "getLayoutParams"),
        fn_src(js, "_bottomSlotMetrics"),
        fn_src(js, "getBottomSlotLabelArea"),
        fn_src(js, "getBottomSlotPlotArea"),
        fn_src(js, "getBottomAreaBottomY"),
        GEO_TAIL,
    ])


def test_geometry():
    print("\n① 槽位几何不变式（node 抽真实源码执行）")
    js = read(APP_JS)
    d = run_node(_geo_driver(js, 1600, 820), "①")
    if d is None:
        return
    s, du = d["single"], d["dual"]

    rec("①", "槽数：单窗 2 槽 / 双窗 1 槽", s["n"] == 2 and du["n"] == 1,
        "单窗 n=%s 双窗 n=%s" % (s["n"], du["n"]))
    rec("①", "volRatioFor(n) = VOL_RATIO × n（n=1 时恒等于 VOL_RATIO）",
        abs(d["volRatioFor1"] - VOL_RATIO) < 1e-12
        and abs(d["volRatioFor2"] - VOL_RATIO * 2) < 1e-12,
        "for(1)=%s for(2)=%s" % (d["volRatioFor1"], d["volRatioFor2"]))
    rec("①", "双窗 volRatio 仍走 DUAL_LAYOUT（0.30，未被 volRatioFor 顶替）",
        abs(du["L"]["volRatio"] - 0.30) < 1e-12, str(du["L"]["volRatio"]))
    rec("①", "单窗 volRatio = volRatioFor(SLOT_COUNT()) = 0.40",
        abs(s["L"]["volRatio"] - VOL_RATIO * 2) < 1e-12, str(s["L"]["volRatio"]))

    # n = 1 与改造前公式逐像素等价（改造前：getMacdTextArea / getVolArea）
    old_label = {"y": du["L"]["top"] + du["chartH"], "h": MACD_TEXT_HEIGHT}
    old_plot = {"y": old_label["y"] + MACD_TEXT_HEIGHT,
                "h": du["netH"] * du["L"]["volRatio"] - MACD_TEXT_HEIGHT}
    rec("①", "n=1 标签行 ≡ 改造前 getMacdTextArea()（双窗零回归）",
        abs(du["labels"][0]["y"] - old_label["y"]) < 1e-9
        and abs(du["labels"][0]["h"] - old_label["h"]) < 1e-9,
        "got y=%.4f h=%.4f / old y=%.4f h=%.4f" % (
            du["labels"][0]["y"], du["labels"][0]["h"], old_label["y"], old_label["h"]))
    rec("①", "n=1 绘图窗 ≡ 改造前 getVolArea()（双窗零回归）",
        abs(du["plots"][0]["y"] - old_plot["y"]) < 1e-9
        and abs(du["plots"][0]["h"] - old_plot["h"]) < 1e-9,
        "got y=%.4f h=%.4f / old y=%.4f h=%.4f" % (
            du["plots"][0]["y"], du["plots"][0]["h"], old_plot["y"], old_plot["h"]))

    # slotH 与槽数无关（设计不变式；只在**同一窗口几何**下成立 —— 双窗走
    # DUAL_LAYOUT 的 0.30，不经 volRatioFor，已由上面两条零回归断言另行钉住）
    expect_h = s["netH"] * VOL_RATIO - MACD_TEXT_HEIGHT
    rec("①", "单窗每槽绘图窗 ≡ netH×VOL_RATIO − MACD_TEXT_HEIGHT（实测量，非公式）",
        abs(s["plots"][0]["h"] - expect_h) < 1e-9,
        "实测=%.4f 期望=%.4f" % (s["plots"][0]["h"], expect_h))
    rec("①", "同一窗口几何下 slotH(1) == slotH(2)（volRatioFor = n × VOL_RATIO 的唯一解）",
        abs(d["slotH1"] - d["slotH2"]) < 1e-9
        and abs(d["slotH2"] - s["plots"][0]["h"]) < 1e-9,
        "slotH(1)=%.4f slotH(2)=%.4f 实测n=2=%.4f" % (
            d["slotH1"], d["slotH2"], s["plots"][0]["h"]))

    # 四段恰好铺满
    segs = [(s["labels"][0]["y"], s["labels"][0]["h"]),
            (s["plots"][0]["y"], s["plots"][0]["h"]),
            (s["labels"][1]["y"], s["labels"][1]["h"]),
            (s["plots"][1]["y"], s["plots"][1]["h"])]
    ok = abs(segs[0][0] - (s["L"]["top"] + s["chartH"])) < 1e-9
    for k in range(3):
        ok = ok and abs((segs[k][0] + segs[k][1]) - segs[k + 1][0]) < 1e-9
    ok = ok and abs((segs[3][0] + segs[3][1]) - s["bottomBottomY"]) < 1e-9
    rec("①", "n=2 四段（label0/plot0/label1/plot1）恰好铺满底部区：无重叠、无空隙", ok,
        str([(round(a, 2), round(b, 2)) for a, b in segs]))

    rec("①", "底部区下沿 getBottomAreaBottomY() ≡ L.top + netH（与改造前 volArea 下沿同值）",
        abs(s["bottomBottomY"] - (s["L"]["top"] + s["netH"])) < 1e-9
        and abs(du["bottomBottomY"] - (du["L"]["top"] + du["netH"])) < 1e-9,
        "单窗=%.4f 双窗=%.4f" % (s["bottomBottomY"], du["bottomBottomY"]))


# ══════════════════════════════════════════════════════════════════
# ② RSI 数值对齐（两份后端实现）
# ══════════════════════════════════════════════════════════════════
def _cases():
    rnd = random.Random(20261009)
    px, walk = 100.0, []
    for _ in range(300):
        px = max(1.0, px + rnd.uniform(-2, 2))
        walk.append(px)
    return [
        ("空", []),
        ("单根", [10.0]),
        ("两根", [10.0, 11.0]),
        ("样本 < period", [10.0, 11.0, 12.0, 11.0, 12.0, 13.0, 12.0, 13.0]),
        ("全平", [5.0] * 40),
        ("全跌", [100.0 - i for i in range(60)]),
        ("单调上涨", [float(i) for i in range(1, 80)]),
        ("随机游走 300 根", walk),
    ]


def _preview_producers(source):
    """AST：找出「字典里 `_preview` 键 = 真值」的全部构造点，返回 [(行号, 函数名)]。

    文本计数（`source.count("'_preview': True")`）撑不住三种正常改法：
      · 常量间接 —— 写成 `_PREVIEW_FLAG = True` 再 `'_preview': _PREVIEW_FLAG`（数量变 0 ⇒ 误报）；
      · 引号风格（`"_preview": True`）、冒号后空格、换行排布；
      · 末尾多打一个不相干的字符串字面量。
    这里先做一层**模块级常量折叠**，再按字典字面量的键值判 —— 写法怎么变都不影响结论，
    而「真有人手写第二份预览 bar」一定被数出来。
    """
    tree = ast.parse(source)
    consts = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            try:
                consts[node.targets[0].id] = ast.literal_eval(node.value)
            except (ValueError, SyntaxError, TypeError):
                continue

    def is_true(node):
        if isinstance(node, ast.Constant):
            return node.value is True
        if isinstance(node, ast.Name):
            return consts.get(node.id) is True
        return False

    hits = []

    def walk(node, fn_name):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                walk(child, child.name)
                continue
            if isinstance(child, ast.Dict):
                for k, v in zip(child.keys, child.values):
                    if isinstance(k, ast.Constant) and k.value == "_preview" and is_true(v):
                        hits.append((child.lineno, fn_name))
            walk(child, fn_name)

    walk(tree, "<module>")
    return hits


def test_rsi_numeric():
    print("\n② RSI 数值对齐：App/AppUtils.calculate_rsi ≡ Math/RSI.RSI（逐点）")
    from App.AppUtils import calculate_rsi, _inherit_metrics_for_preview_bar
    from Math.RSI import RSI

    def ref(seq, period):
        r = RSI(period=period)
        return [r.add(c) for c in seq]

    cases = _cases()
    worst, bad = 0.0, []
    for name, seq in cases:
        for period in (12, 14, 6):
            got = calculate_rsi(list(seq), period)
            want = ref(list(seq), period)
            if len(got) != len(want):
                bad.append("%s/p%d 长度 %d vs %d" % (name, period, len(got), len(want)))
                continue
            for a, b in zip(got, want):
                if abs(a - b) > worst:
                    worst = abs(a - b)
                    if worst > 1e-12:
                        bad.append("%s/p%d 最大偏差 %.3e" % (name, period, worst))
    rec("②", "%d 组序列 × 3 个 period（12/14/6）逐点 ≡ 核心 Math/RSI.RSI" % len(cases),
        not bad and worst < 1e-12, "最大偏差 %.3e %s" % (worst, bad[:3]))

    flat = calculate_rsi([5.0] * 40)
    rec("②", "全平序列：首根 50.0、末根 0.0（down == 0 且 up == 0）",
        flat[0] == 50.0 and flat[-1] == 0.0, "首=%s 末=%s" % (flat[0], flat[-1]))
    up = calculate_rsi([float(i) for i in range(1, 40)])
    rec("②", "单调上涨：首根 50.0、末根 100.0（down == 0 且 up > 0）",
        up[0] == 50.0 and up[-1] == 100.0, "首=%s 末=%s" % (up[0], up[-1]))
    dn = calculate_rsi([100.0 - i for i in range(40)])
    rec("②", "单调下跌：首根 50.0、末根 0.0", dn[0] == 50.0 and dn[-1] == 0.0,
        "首=%s 末=%s" % (dn[0], dn[-1]))
    short = calculate_rsi([10.0, 11.0, 12.0])
    rec("②", "样本 < period：仍逐根有值、首根恒 50.0（非标准播种口径）",
        len(short) == 3 and short[0] == 50.0, str(short))
    rec("②", "默认 period = 12（设计定稿；不是核心 RSI 的 14）",
        calculate_rsi.__defaults__ == (12,), str(calculate_rsi.__defaults__))

    # klines_list[-1] 就是预览 bar（假数据），继承源是 [-2]
    kl = [{"dif": 2.0, "dea": 1.0, "macd": 2.0, "rsi": 42.25},
          {"dif": 9.9, "dea": 9.9, "macd": 9.9, "rsi": 9.9}]
    _inherit_metrics_for_preview_bar(kl)
    rec("②", "预览 bar 继承：末根 k.rsi ≡ 前一根的 rsi（与 dif/dea/macd 同口径）",
        kl[-1] == {"dif": 2.0, "dea": 1.0, "macd": 2.0, "rsi": 42.25}, str(kl[-1]))
    kl1 = [{"rsi": 7.0}]
    _inherit_metrics_for_preview_bar(kl1)
    rec("②", "预览 bar 继承：len < 2 时直接返回（不抛、不改）",
        kl1 == [{"rsi": 7.0}], str(kl1))

    sse = read(APPSSE_PY)
    rec("②", "AppSSE：_apply_rsi_full 只定义 1 处，且两条快照路径都调用",
        sse.count("def _apply_rsi_full(") == 1
        and sse.count("_apply_rsi_full(klines_out)") == 2,
        "def=%d call=%d" % (sse.count("def _apply_rsi_full("),
                            sse.count("_apply_rsi_full(klines_out)")))
    # 预览 bar 字典**单点生产**：init 三条路径（单窗 1 + 双窗 2）与实时路径都走
    # `_sync_forming_bar` ⇒ `_preview: True` 只允许 1 处。多一处即说明有人又手写了
    # 副本（历史上 init 手写副本漏改标记 ⇒ 剥离判据整体失效，见 P1-1）。
    # 2026-12-03 起计数棘轮 5 → 4 → **1**，同时补一条语义断言（不再只数出现次数）。
    # 2026-12-04：文本计数换 **AST** 判定 —— 文本计数改成 `_PREVIEW_FLAG = True` 再引用、
    #   或引号/空格/换行一调就误报为 0；顺带**钉死生产者**：唯一那处必须在
    #   `_sync_forming_bar` 体内，而不只是「全仓恰好 1 处」。
    _prods = _preview_producers(sse)
    rec("②", "AppSSE：预览 bar 字典单点生产（`_preview`=True 恰 1 处，且在生产函数体内）",
        len(_prods) == 1 and _prods[0][1] == "_sync_forming_bar", str(_prods))
    from App.AppSSE import _sync_forming_bar
    from datetime import datetime as _dt
    _ns = int(_dt(2026, 12, 3, 11, 28).timestamp() * 1e9)
    _ex = [{"date": "2026/12/03 11:28", "timestamp": _ns // 1000000,
            "open": 100.0, "high": 100.5, "low": 99.9, "close": 100.2,
            "vol": 300, "amount": 0, "dif": 1.0, "dea": 0.5, "macd": 1.0, "rsi": 55.0}]
    _sync_forming_bar(_ex, {"datetime": _ns + 60 * 10 ** 9, "open": 100.2,
                            "high": 100.6, "low": 100.1, "close": 100.5},
                      "%Y/%m/%d %H:%M")
    _pb = _ex[-1]
    rec("②", "预览 bar 字段齐备：dif/dea/macd/rsi 继承前一根、vol=0、带 _preview",
        _pb.get("_preview") is True and _pb.get("vol") == 0
        and (_pb.get("dif"), _pb.get("dea"), _pb.get("macd"), _pb.get("rsi"))
        == (1.0, 0.5, 1.0, 55.0),
        str({k: _pb.get(k) for k in ("_preview", "vol", "dif", "dea", "macd", "rsi")}))


# ══════════════════════════════════════════════════════════════════
# ══════════════════════════════════════════════════════════════════
# ③ P2 行为探针（node 抽 app.js 真函数体，只桩可用性开关 / 落盘 / 重绘）
# ══════════════════════════════════════════════════════════════════
SLOT_FALLBACK_PROBE_JS = r"""
var BOTTOM_ORDER = ['vol', 'macd', 'rsi', 'margin'];
var BOTTOM_INDICATORS = {vol:{}, macd:{}, rsi:{}, margin:{}};
var _bottomSlots = ['margin', 'rsi'];
var _subBottomSlots = ['margin'];
var _slotFallbackOverrides = {};
var chartData = {klines: []};
var dualSubData = null;
var saved = 0;
var available = true;
var _marginRetryCount = 0;
var _marginRetryTimer = null;
var window = {_isRenderingBottom: false};
function marginIndicatorAvailable() { return available; }
function saveOverlaySettings() { saved += 1; }
function _ensureMarginSeries() {}
function render() {}
function renderBottom() {}
%FUNCS%
function snapshot() {
    return {slots: _bottomSlots.slice(), sub: _subBottomSlots.slice(),
            shown: _slotAt(0), saved: saved};
}
var out = {};
// 场景 1：指数日K（margin 可用）→ 正常写配置 + 落盘
available = true;
cycleBottomSlot(0);
out.available = snapshot();
// 场景 2：个股图（margin 不可用）→ 只改显示，配置不变、不落盘
_bottomSlots = ['margin', 'rsi'];
_slotFallbackOverrides = {};
saved = 0;
available = false;
out.disabledBefore = snapshot();
cycleBottomSlot(0);
out.disabled1 = snapshot();
// 场景 3：连点 3 次 → 仍是 3 项循环，配置始终不变
var seq = [];
for (var i = 0; i < 3; i++) { cycleBottomSlot(0); seq.push(_slotAt(0)); }
out.seq = seq;
out.disabled4 = snapshot();
// 场景 4：切回指数日K → 存储值自动恢复，覆盖失效
available = true;
out.restored = snapshot();
// 场景 5：双窗下窗独立（key = 'sub:0'），不碰上窗配置
available = false;
dualSubData = {klines: []};
chartData = dualSubData;
_subBottomSlots = ['margin'];
_slotFallbackOverrides = {};
saved = 0;
cycleBottomSlot(0);
out.sub = snapshot();
console.log(JSON.stringify(out));
"""


def _run_slot_fallback_probe(js):
    """P2：不可用图上点 chip 不污染配置，且显示值仍按 3 项循环。"""
    node = shutil.which("node")
    if not node:
        rec("③", "P2 node 真跑可用", False, "node 不在位")
        return
    names = ["_bottomIndicatorEnabled", "_bottomSlotList", "_slotOverrideKey",
             "_slotAt", "_setSlotAt", "cycleBottomSlot"]
    bodies = []
    for n in names:
        b = fn_src(js, n)
        if b is None:
            rec("③", "P2 抽到真函数 " + n, False, "fn_src 返回 None")
            return
        bodies.append(b)
    code = SLOT_FALLBACK_PROBE_JS.replace("%FUNCS%", "\n".join(bodies))
    tmp = tempfile.mkdtemp(prefix="slot_fallback_")
    try:
        jf = os.path.join(tmp, "probe.js")
        with open(jf, "w", encoding="utf-8") as f:
            f.write(code)
        proc = subprocess.run([node, jf], capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            rec("③", "P2 node 真跑成功", False, "rc=%d %s" % (proc.returncode, proc.stderr[-300:]))
            return
        d = json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception as e:
        rec("③", "P2 node 真跑成功", False, repr(e))
        return
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    rec("③", "P2 可用图：chip 仍写配置并落盘（正常路径零回归）",
        d["available"]["slots"] == ["vol", "rsi"] and d["available"]["saved"] == 1,
        str(d["available"]))
    rec("③", "P2 不可用图：点 chip 后 _bottomSlots 深比较不变、saveOverlaySettings 0 次",
        d["disabled1"]["slots"] == ["margin", "rsi"] and d["disabled1"]["saved"] == 0,
        str(d["disabled1"]))
    rec("③", "P2 不可用图：chip 仍有响应（显示值 macd → rsi，不是早退无反应）",
        d["disabledBefore"]["shown"] == "macd" and d["disabled1"]["shown"] == "rsi",
        "%s → %s" % (d["disabledBefore"]["shown"], d["disabled1"]["shown"]))
    rec("③", "P2 不可用图：连点 3 次仍是原来的 3 项循环 vol→macd→rsi，配置始终不变",
        d["seq"] == ["vol", "macd", "rsi"]
        and d["disabled4"]["slots"] == ["margin", "rsi"]
        and d["disabled4"]["saved"] == 0,
        "seq=%s slots=%s saved=%s" % (d["seq"], d["disabled4"]["slots"], d["disabled4"]["saved"]))
    rec("③", "P2 切回指数日K：会话态覆盖自动失效，两融余额槽原样恢复",
        d["restored"]["shown"] == "margin" and d["restored"]["slots"] == ["margin", "rsi"],
        str(d["restored"]))
    rec("③", "P2 双窗下窗：独立覆盖，_subBottomSlots 与 _bottomSlots 都不被污染",
        d["sub"]["sub"] == ["margin"] and d["sub"]["slots"] == ["margin", "rsi"]
        and d["sub"]["saved"] == 0 and d["sub"]["shown"] == "rsi",
        str(d["sub"]))

# ③ chip 命中与双击拦截（源码契约）
# ══════════════════════════════════════════════════════════════════
def test_chip_and_dblclick():
    print("\n③ chip 命中与双击拦截（源码契约）")
    js = read(APP_JS)

    rec("③", "chip 命中测试抽成了纯函数（便于护栏与真渲染按坐标点）",
        "function getBottomSlotChipRect(i) {" in js
        and "function hitBottomSlotChip(x, y) {" in js,
        "chipRect=%d hit=%d" % (js.count("function getBottomSlotChipRect"),
                                js.count("function hitBottomSlotChip")))
    chip = fn_src(js, "getBottomSlotChipRect")
    rec("③", "getBottomSlotChipRect 只依赖几何与文本宽度（不读鼠标 / 不读点击状态）",
        "mouse" not in chip.lower() and "click" not in chip.lower() and "_slotAt(i)" in chip,
        chip.splitlines()[0].strip())

    cyc = fn_src(js, "cycleBottomSlot")
    rec("③", "cycleBottomSlot 按 BOTTOM_ORDER 循环并跳过不可用指标",
        "BOTTOM_ORDER.indexOf(_slotAt(i)) + 1" in cyc
        and "BOTTOM_ORDER.length" in cyc and "saveOverlaySettings()" in cyc
        and "_bottomIndicatorEnabled(next)" in cyc, "")
    rec("③", "BOTTOM_ORDER 恰为 ['vol','macd','rsi','margin']",
        "const BOTTOM_ORDER = ['vol', 'macd', 'rsi', 'margin'];" in js, "")

    # ── P2：显示回落值与持久化配置解耦（静态契约 + node 真跑） ──
    rec("③", "不可用时只写会话态覆盖：cycleBottomSlot 用 canPersist 分流落盘",
        "const canPersist = _bottomIndicatorEnabled(stored);" in cyc
        and "_slotFallbackOverrides[_slotOverrideKey(i)] = next;" in cyc
        and "if (canPersist) {" in cyc, "")
    rec("③", "_slotAt 只读会话态覆盖、不写配置（回落值不再回写）",
        "_slotFallbackOverrides[_slotOverrideKey(i)]" in fn_src(js, "_slotAt")
        and "_setSlotAt" not in fn_src(js, "_slotAt"), "")
    _run_slot_fallback_probe(js)

    rec("③", "双击不切槽位：无 _showVolume / _subShowVolume 的翻转赋值",
        "_showVolume = !_showVolume" not in js
        and "_subShowVolume = !_subShowVolume" not in js
        and "_showVolume" not in js and "_subShowVolume" not in js, "")
    rec("③", "双击底带统一走 handleBottomAreaDblClick 分派（单窗 + 双窗下窗各一处）",
        js.count("const bottomTop = getBottomSlotLabelArea(0).y;") == 1
        and js.count("const bottomBottom = getBottomAreaBottomY();") == 1
        and js.count("if (handleBottomAreaDblClick(clickX, clickY, area)) return;") == 2,
        "bottomTop=%d bottomBottom=%d dbl=%d" % (
            js.count("const bottomTop = getBottomSlotLabelArea(0).y;"),
            js.count("const bottomBottom = getBottomAreaBottomY();"),
            js.count("if (handleBottomAreaDblClick(clickX, clickY, area)) return;")))
    rec("③", "分派函数只认 vol 槽绘图窗（chip / 标签行 / 其它指标槽都不切）",
        "function handleBottomAreaDblClick(clickX, clickY, area) {" in js
        and "getBottomSlotPlotArea(i)" in fn_src(js, "handleBottomAreaDblClick")
        and "_slotAt(i) !== 'vol'" in fn_src(js, "handleBottomAreaDblClick")
        and "hitBottomSlotChip" not in fn_src(js, "handleBottomAreaDblClick"),
        "")

    # dblclick 处理器里不得再出现切槽位调用（v4 的显示模式切换走共用分派函数）
    bad_dbl = []
    for m in re.finditer(r'\.addEventListener\("dblclick", function\(e\) \{', js):
        b = js.index("{", m.end() - 1)
        body = strip_comments(js[m.start():_to_matching_brace(js, b)])
        if "cycleBottomSlot" in body or "_setSlotAt" in body or "_bottomSlots" in body:
            bad_dbl.append(js.count("\n", 0, m.start()) + 1)
    rec("③", "两块 dblclick 处理器都不再切换槽位", not bad_dbl, str(bad_dbl))

    rec("③", "chip 单击处理器用 click.detail > 1 忽略双击的第二次点击（不连切两位）",
        js.count("if (e.detail > 1) return;") == 2, str(js.count("if (e.detail > 1) return;")))
    rec("③", "chip 单击只经 canvas / subCanvas 的 click 订阅（各 1 处）",
        js.count('canvas.addEventListener("click", function(e) {') == 1
        and js.count('subCanvas.addEventListener("click", function(e) {') == 1, "")

    # 旧几何函数名不得回潮（定义级）
    rec("③", "旧几何函数 getVolArea / getMacdTextArea 的定义已移除",
        "function getVolArea(" not in js and "function getMacdTextArea(" not in js, "")


# ══════════════════════════════════════════════════════════════════
# ④ 翻转视图一致性
# ══════════════════════════════════════════════════════════════════
RSI_Y_DRIVER = r"""
let _isMirrorMode = false;
%s
const area = { x: 10, y: 100, w: 500, h: 200 };
// 三组值域：两组关于 50 对称（0~100 / 20~80）、一组窄值域且不对称（52~56）。
// 镜像不变式必须对**任意**值域成立——值域已改为随可见窗口自适应，不再是固定 [0,100]。
const cases = [
  { key: '0|100',  min: 0,  max: 100, vals: [0, 20, 50, 80, 100] },
  { key: '20|80',  min: 20, max: 80,  vals: [20, 35, 50, 65, 80] },
  { key: '52|56',  min: 52, max: 56,  vals: [52, 53, 54, 55, 56] },
];
const out = { normal: {}, mirror: {}, mid: {},
              midPoint: area.y + area.h / 2,
              symSumExpect: 2 * area.y + area.h };
cases.forEach(rc => {
  const range = { min: rc.min, max: rc.max };
  out.mid[rc.key] = (rc.min + rc.max) / 2;
  _isMirrorMode = false;
  rc.vals.forEach(v => { out.normal[rc.key + '|' + v] = rsiToY(v, area, range); });
  _isMirrorMode = true;
  rc.vals.forEach(v => { out.mirror[rc.key + '|' + v] = rsiToY(v, area, range); });
});
process.stdout.write(JSON.stringify(out));
"""



def test_mirror():
    print("\n④ 翻转视图一致性（node 抽 rsiToY 真执行 + 源码反锚点）")
    js = read(APP_JS)
    drv = RSI_Y_DRIVER % "\n".join([fn_src(js, "rsiToY")])
    d = run_node(drv, "④")
    if d is None:
        return

    keys = sorted(d["normal"].keys())
    sym = all(abs(d["normal"][k] + d["mirror"][k] - d["symSumExpect"]) < 1e-9
              for k in keys)
    rec("④", "镜像不变式：rsiToY(v) 翻转前后之和 ≡ 2×area.y + area.h"
        "（对 3 组值域共 %d 个组合成立，不再只对固定 [0,100]）" % len(keys), sym,
        "expect=%.1f worst=%.3e" % (d["symSumExpect"],
        max(abs(d["normal"][k] + d["mirror"][k] - d["symSumExpect"]) for k in keys)))

    midok, middetail = True, []
    for key, mid in sorted(d["mid"].items()):
        n = d["normal"][key + "|" + str(mid)]
        m = d["mirror"][key + "|" + str(mid)]
        middetail.append("%s->%.3f" % (key, n))
        if abs(n - d["midPoint"]) > 1e-9 or abs(m - d["midPoint"]) > 1e-9:
            midok = False
    rec("④", "值域中点是翻转不动点，且恰在绘图窗正中（对任意值域成立，不只是对称值域）",
        midok, "mid=%.1f got=%s" % (d["midPoint"], middetail))

    swap = all(abs(d["mirror"]["20|80|" + str(a)] - d["normal"]["20|80|" + str(b)]) < 1e-9
               for a, b in ((80, 20), (65, 35)))
    rec("④", "值域关于 50 对称时，80 / 20（及 65 / 35）在翻转下互换", swap,
        "m80=%.3f n20=%.3f | m65=%.3f n35=%.3f" % (d["mirror"]["20|80|80"],
        d["normal"]["20|80|20"], d["mirror"]["20|80|65"], d["normal"]["20|80|35"]))

    narrow = d["normal"]["52|56|54"]
    rec("④", "窄值域（52~56，跨度为固定 [0,100] 的 1/25）下镜像与不动点同样成立",
        abs(narrow - d["midPoint"]) < 1e-9, "rsiToY(54)=%.3f mid=%.3f" % (narrow, d["midPoint"]))

    # ── 源码反锚点：三条水平线必须同源、不得硬编码比例、不得沿用 zeroY ──
    draw = fn_src(js, "drawRsi")
    axis = fn_src(js, "drawRsiAxis")
    ratio_hits = re.findall(r"area\.h\s*\*\s*0?\.\d+", draw + axis)
    rec("④", "drawRsi / drawRsiAxis 里无 area.h * 0.2 / * 0.8 / * 0.5 之类硬编码比例",
        not ratio_hits, str(ratio_hits))

    loop = re.search(r"RSI_REF_VALUES\.forEach\(v => \{(.*?)\n            \}\);",
                     draw, re.S)
    rec("④", "三条参考线画在同一个 forEach(RSI_REF_VALUES) 里，且每条的 y 都走 rsiToY(v)",
        bool(loop) and "rsiToY(v, area, range)" in loop.group(1)
        and "moveTo(area.x, y)" in loop.group(1)
        and "[70, 30]" not in draw,
        "loop=%s rsiToY=%d" % (bool(loop), draw.count("rsiToY(")))
    _ft_all = axis.count("ctx.fillText(")
    _ft_y = len(re.findall(r"ctx\.fillText\([^;]*?rsiToY\(", axis, re.S))
    rec("④", "每一档刻度的 y 都走 rsiToY（%d/%d 次；翻转只改 Y 方向，无需单独换位分支）"
        % (_ft_y, _ft_all),
        _ft_all >= 1 and _ft_y == _ft_all and "zeroY" not in axis, "")
    rec("④", "纵轴档位 = 参考线同一组语义档位，且由 RSI_REF_VALUES 派生（无第二遍字面量）",
        bool(re.search(r"let RSI_AXIS_LEVELS = RSI_REF_VALUES\.slice\(\)\.sort\(", js))
        and "[80, 50, 20]" not in js and "[80,50,20]" not in js, "")
    rec("④", "只印落在值域内的档位（与参考线的「出界不画」同一口径）",
        "v >= range.min && v <= range.max" in axis, "")
    rec("④", "一档都不在窗内时退化为值域上下沿（纵轴不留白；也无写死的 \"0\" / \"100\"）",
        "range.max.toFixed(2)" in axis and "range.min.toFixed(2)" in axis
        and '"0"' not in axis and '"100"' not in axis, "")
    rec("④", "RSI 分支不写涨跌色字面量 / COLORS.up|down（两档色只从 COLORS.macdUp/macdDown 取）",
        all(k not in draw + axis for k in ("#FF3C3C", "#00F0F0", "COLORS.up", "COLORS.down")), "")
    rec("④", "翻转对调只发生在 rsiColorOf **一处**（drawRsi 里不许再翻一次，两处会互相抵消），"
              "三档色仍由它一处给出",
        "rsiColorOf(" in draw and "_isMirrorMode" not in draw
        and "_isMirrorMode" in fn_src(js, "rsiColorOf")
        and all(k in fn_src(js, "rsiColorOf")
                for k in ("COLORS.macdUp", "COLORS.macdDown", "COLORS.rsi")), "")


# ══════════════════════════════════════════════════════════════════
# ⑤ 观感契约 + ⑥ 值域自适应
# ══════════════════════════════════════════════════════════════════
RSI_RANGE_DRIVER = r"""
%s
%s
function _win(n, amp) {
  return Array.from({ length: n }, (_, i) => ({ rsi: 50 + amp * Math.sin(i / 15) }));
}
const full = _win(300, 30);
const wA = full.slice(0, 40);      // 正弦上升段
const wB = full.slice(40, 80);     // 正弦下降段
const peak = full.slice(22, 28);   // 正弦峰顶附近 6 根：真实波动不到 1 点（旧口径下就是直线）
const out = {
  empty:    getRsiRange([]),
  noField:  getRsiRange([{ close: 1 }, { close: 2 }]),
  allNull:  getRsiRange([{ rsi: null }, { rsi: undefined }]),
  flat:     getRsiRange([50, 50, 50, 50].map(v => ({ rsi: v }))),
  trend:    getRsiRange([40, 45, 50, 55, 60].map(v => ({ rsi: v }))),
  withNull: getRsiRange([{ rsi: null }, { rsi: 30 }, { rsi: 70 }]),
  winA:     getRsiRange(wA),
  winB:     getRsiRange(wB),
  peak:     getRsiRange(peak),
  // ⑷ 边界窗口：RSI 的自然定义域是 [0,100]，留白不得把刻度推到域外
  userCase: getRsiRange([{ rsi: 0 }, { rsi: 95.229 }]),   // 上证指数日K 实测那对（0 与 95.229）
  topEdge:  getRsiRange([{ rsi: 60 }, { rsi: 100 }]),
  botEdge:  getRsiRange([{ rsi: 40 }, { rsi: 0 }]),
  bothEdge: getRsiRange([{ rsi: 0 }, { rsi: 100 }]),
};
// 夹回之前的旧口径（同一窗口），用来钉住用户报的那两个数字从哪来
const _span = 95.229 - 0;
out.userCaseOld = { min: 0 - _span * 0.05, max: 95.229 + _span * 0.05 };
out.peakSpan = Math.max.apply(null, peak.map(k => k.rsi))
             - Math.min.apply(null, peak.map(k => k.rsi));
out.peakFillOld = out.peakSpan / 100;                        // 旧口径：固定 [0,100] 的占屏比
out.peakFillNew = out.peakSpan / (out.peak.max - out.peak.min);   // 新口径：自适应值域
process.stdout.write(JSON.stringify(out));
"""


def test_rsi_style_and_range():
    print("\n⑤ RSI 观感契约（颜色 / 参考线 / chip / 分割线 / 点虚线）")
    js = read(APP_JS)

    # ① 曲线色 = MACD 白线色；标签数值同色
    dif = re.search(r"\bdif:\s*\"([^\"]+)\"", js)
    rsi = re.search(r"\brsi:\s*\"([^\"]+)\"", js)
    rec("①", "RSI 曲线色 ≡ MACD 白线色（COLORS.rsi 与 COLORS.dif 取同一色值；白 = 20~80 中间段）",
        bool(dif and rsi and dif.group(1).upper() == rsi.group(1).upper()),
        "dif=%s rsi=%s" % (dif.group(1) if dif else None, rsi.group(1) if rsi else None))
    lbl = fn_src(js, "drawRsiSlotLabel")
    rec("①", "标签数值用 MACD DIF 的白（COLORS.dif），不再用 COLORS.rsi",
        "ctx.fillStyle = COLORS.dif;" in lbl and "COLORS.rsi" not in lbl, "")

    # ② 参考线 50 / 80 / 20
    # 阈值可配置化后：前端不再写死运行数组 —— 取 [中轴, 默认超买, 默认超卖] 三元组；
    #   默认兜底与后端 RSI_REF_VALUES 同值（跨语言同值由 test_scan_rsi_mode 另钉）。
    _mo = re.search(r"const RSI_DEFAULT_OVER = (\d+);", js)
    _mu = re.search(r"const RSI_DEFAULT_UNDER = (\d+);", js)
    _mr = re.search(r"let RSI_REF_VALUES = \[(\d+), RSI_DEFAULT_OVER, RSI_DEFAULT_UNDER\];", js)
    got = ([int(_mr.group(1)), int(_mo.group(1)), int(_mu.group(1))]
           if (_mo and _mu and _mr) else [])
    rec("②", "参考线默认取值 = [50, 80, 20]（中轴 + 超买 80 + 超卖 20，与通达信常见 RSI 副图一致）",
        got == [50, 80, 20], str(got))
    draw = strip_comments(fn_src(js, "drawRsi"))
    rec("②", "旧的 30 / 70 两线硬编码已清零，三条线统一从 RSI_REF_VALUES 取",
        "[70, 30]" not in draw and "[30, 70]" not in draw and "RSI_REF_VALUES" in draw, "")

    # ⑤ 三条线统一「细点虚线」
    m = re.search(r"const RSI_REF_DASH = \[([^\]]*)\];", js)
    dv = [int(x) for x in m.group(1).split(",")] if m else []
    rec("⑤", "三条线统一「细点虚线」：1px 点 + 3px 空隙（RSI_REF_DASH = [1, 3]）",
        dv == [1, 3], str(dv))
    rec("⑤", "参考线与中轴共用同一条线型（不再各自 setLineDash；旧 [4, 4] 已清零）",
        draw.count("setLineDash(RSI_REF_DASH)") == 1 and "[4, 4]" not in draw
        and "const midY" not in draw,
        "dash=%d midY=%s" % (draw.count("setLineDash(RSI_REF_DASH)"),
                             "const midY" in draw))
    rec("⑤", "50 中轴也走虚线（三条线全部点虚线，只靠明度区分：中轴 0.2 / 超买超卖 0.15）",
        "rgba(255,255,255,0.2)" in draw and "rgba(255,255,255,0.15)" in draw, "")
    rec("⑥", "参考线越界不画（值域自适应后 20 / 80 可能整体落在窗外）",
        "if (v < range.min || v > range.max) return;" in draw, "")

    # ③ chip 短名
    rec("③", "chip 短名为 RSI（去掉参数），标签行仍带参数 RSI(12):（与 MACD「chip=MACD /"
        " 标签=MACD(12,26,9)」同构）",
        "tabLabel: () => 'RSI'," in js and "tabLabel: () => 'RSI(12)'" not in js
        and 'ctx.fillText("RSI(12):"' in lbl, "")

    # ④ 槽标签行上沿分割线
    div = fn_src(js, "drawBottomSlotDivider")
    rec("④", "新增 drawBottomSlotDivider(i)：画在 getBottomSlotLabelArea(i).y，颜色同网格线",
        "getBottomSlotLabelArea(i)" in div and "COLORS.grid" in div
        and ".y" in div, div.replace("\n", " ")[:120])
    mloop = re.search(r"for \(let si = 1; si < slotCount; si\+\+\) \{[^}]*"
                      r"drawBottomSlotDivider\(si\);", js)
    rec("④", "只为 i ≥ 1 的槽补分割线（槽 0 那条已由主图末条网格线给出，避免叠画变亮）",
        bool(mloop) and js.count("drawBottomSlotDivider(si)") == 1,
        "calls=%d" % js.count("drawBottomSlotDivider(si)"))
    rec("④", "分割线在 _renderChart 的槽位绘制段内（底部区单独重绘时也走同一条路径）",
        bool(re.search(r"drawBottomSlotDivider\(si\);.*?drawBottomSlotLabel\(si, bottomCtx\);",
                       js, re.S)), "")

    print("\n⑦ 标签行排版（chip 靠右 / 无边框 / 与正文同字号同字重同基线）")
    chip_fn = strip_comments(fn_src(js, "getBottomSlotChipRect"))
    rec("⑦", "chip 靠标签行**右端**：x 由 label.x + label.w 反推（不再钉在最左）",
        bool(re.search(r"x:\s*label\.x \+ label\.w - \d+(\.\d+)? - \(tw \+ CHIP_PAD_X \* 2\)",
                       chip_fn))
        and "x: label.x + 2" not in chip_fn,
        chip_fn.splitlines()[-1].strip())
    chip_draw = strip_comments(fn_src(js, "drawBottomSlotChip"))
    rec("⑦", "chip 形态 = 文字 + 底色，**无边框**（fillRect 在，strokeRect / strokeStyle 不在）",
        "fillRect(chip.x" in chip_draw and "strokeRect" not in chip_draw
        and "strokeStyle" not in chip_draw, "")
    row = strip_comments(fn_src(js, "drawBottomSlotLabel"))
    _tx = re.search(r"c\.textX = (\w+)\.x \+ (\d+);", row)
    # ⚠ 只断言「字符串里有这句话」是不够的：P27 曾写成 c.textX = label.x + 4，
    #   而该函数的局部名是 textArea ⇒ 静态断言全绿、真渲染 ReferenceError 整图崩掉。
    #   故这里连「引用的标识符在函数内声明过」一起钉住。
    rec("⑦", "标签行正文自**左端**起画，且引用的局部几何变量确实在函数内声明过",
        bool(_tx) and ("const %s = " % _tx.group(1)) in row
        and "chip.x + chip.w" not in js,
        (_tx.group(0) if _tx else "未匹配") + " | 声明=%s" % (
            ("const %s = " % _tx.group(1)) in row if _tx else None))
    fns = {n: strip_comments(fn_src(js, n)) for n in
           ("drawBottomSlotChip", "drawVolSlotLabel", "drawMacdSlotLabel", "drawRsiSlotLabel")}
    fonts = set()
    for _src in fns.values():
        fonts.update(re.findall(r'ctx\.font = "([^"]+)"', _src))
    rec("⑦", "chip 与三个指标的正文共用同一字体串（11px monospace，且都不含 bold）",
        fonts == {"11px monospace"} and all("bold" not in v for v in fns.values()),
        str(sorted(fonts)))
    _mth = int(re.search(r"const MACD_TEXT_HEIGHT = (\d+);", js).group(1))
    _chiph = re.search(r"const CHIP_H = (.+?);", js).group(1).strip()
    _cy = int(re.search(r"y: label\.y \+ (\d+),", chip_fn).group(1))
    _ch = int(re.search(r"h: CHIP_H - (\d+),", chip_fn).group(1))
    _cb = int(re.search(r"chip\.y \+ chip\.h - (\d+)\)", fns["drawBottomSlotChip"]).group(1))
    _the = [re.search(r"const lineY = textArea\.y \+ (\d+);", fns[n]).group(1)
            for n in ("drawVolSlotLabel", "drawMacdSlotLabel", "drawRsiSlotLabel")]
    _base = _cy + (_mth - _ch) - _cb
    rec("⑦", "chip 文字与标签行正文**基线同值**（%d ≡ %s）：不是靠调视力凑的"
        % (_base, _the[0]),
        _chiph == "MACD_TEXT_HEIGHT" and len(set(_the)) == 1 and _base == int(_the[0]),
        "chip=%d 正文=%s（三个指标必须同值）" % (_base, _the))
    vol_fn = strip_comments(fn_src(js, "drawVolSlotLabel"))
    rec("⑦", "类MACD 不再在右上角重复画「成交额 / 成交量」（chip 已标识品种口径）",
        "textAlign = \"right\"" not in vol_fn
        and "textArea.x + textArea.w - 4" not in js
        and "isFuturesMode() ? '成交量' : '成交额'" in js, "")

    print("\n⑥ RSI 值域自适应（node 真执行 getRsiRange）")
    drv = RSI_RANGE_DRIVER % (fn_src(js, "rsiOf"), fn_src(js, "getRsiRange"))   # 两个 %s ⇒ 必须给元组
    d = run_node(drv, "⑥")
    if d is None:
        return

    rec("⑥", "空窗口 / 无 rsi 字段 / 全为缺值 → 回落 {min:0,max:100}（不塌陷、不 NaN）",
        d["empty"] == {"min": 0, "max": 100}
        and d["noField"] == {"min": 0, "max": 100}
        and d["allNull"] == {"min": 0, "max": 100},
        "empty=%s noField=%s allNull=%s" % (d["empty"], d["noField"], d["allNull"]))
    rec("⑥", "值域 = 可见窗口 rsi 的 min / max 各留 5% 余量（与 getPriceRange 同口径）",
        abs(d["trend"]["min"] - 39.0) < 1e-9 and abs(d["trend"]["max"] - 61.0) < 1e-9,
        str(d["trend"]))
    rec("⑥", "缺值点被跳过，不参与 min / max",
        abs(d["withNull"]["min"] - 28.0) < 1e-9 and abs(d["withNull"]["max"] - 72.0) < 1e-9,
        str(d["withNull"]))
    rec("⑥", "整窗恒等（含恒 50 的平线）→ 窗口不塌陷（span > 0 且含该值）",
        d["flat"]["max"] - d["flat"]["min"] > 0
        and d["flat"]["min"] <= 50 <= d["flat"]["max"], str(d["flat"]))
    rec("⑥", "值域随可见窗口 **变化**（缩放 / 滚动即变；固定 [0,100] 时两者恒等）",
        d["winA"] != d["winB"]
        and (d["winA"]["max"] - d["winA"]["min"]) < 100
        and (d["winB"]["max"] - d["winB"]["min"]) < 100,
        "A=%s B=%s" % (d["winA"], d["winB"]))
    rec("⑥", "放大到波动极小的区间：RSI 占屏比由 %.1f%% 升到 %.1f%%（不再被压成直线）"
        % (d["peakFillOld"] * 100, d["peakFillNew"] * 100),
        d["peakFillNew"] > 0.85 and d["peakFillNew"] > 50 * d["peakFillOld"],
        "该窗真实波动 %.3f 点：旧占屏 %.4f / 新占屏 %.4f（%.0f×）"
        % (d["peakSpan"], d["peakFillOld"], d["peakFillNew"],
           d["peakFillNew"] / max(d["peakFillOld"], 1e-12)))
    # ★ ⑷ 夹回 [0,100]：用户实测（上证指数日K）纵轴印出 99.99 / −4.76 —— 负值来自
    #   留白（min − 0.05Δ），不是 RSI 本身。把同一窗口的旧/新口径都钉住。
    _old_lo = "%.2f" % d["userCaseOld"]["min"]
    _old_hi = "%.2f" % d["userCaseOld"]["max"]
    rec("④", "用户报的两个数确系留白所致：同一窗口旧口径印 %s / %s，夹回后下沿为 0.00"
        % (_old_hi, _old_lo),
        _old_lo == "-4.76" and _old_hi == "99.99"
        and abs(d["userCase"]["min"]) < 1e-12
        and abs(d["userCase"]["max"] - 99.99045) < 1e-6,
        "旧=[%s, %s] 新=%s" % (_old_lo, _old_hi, d["userCase"]))
    rec("④", "值域夹回指标定义域 [0,100]：下沿不出现负值、上沿不超过 100",
        d["topEdge"]["max"] == 100 and d["botEdge"]["min"] == 0
        and d["bothEdge"] == {"min": 0, "max": 100},
        "topEdge=%s botEdge=%s bothEdge=%s"
        % (d["topEdge"], d["botEdge"], d["bothEdge"]))
    _wins = ["empty", "noField", "allNull", "flat", "trend", "withNull",
             "winA", "winB", "peak", "userCase", "topEdge", "botEdge", "bothEdge"]
    rec("④", "任意窗口都不变量：0 ≤ min < max ≤ 100（有界量 + 不塌陷）",
        all(0 <= d[w]["min"] < d[w]["max"] <= 100 for w in _wins),
        str({w: (d[w]["min"], d[w]["max"]) for w in _wins}))


def test_rsi_cycle_ssot():
    """RSI 周期**单一来源**：五处必须同值，改一处漏其余立刻红。

    起因（2026-10-10）：核心 `Math/RSI.py` 的 `period` 默认与 `ChanConfig.rsi_cycle`
    的默认都是 **14**，而展示侧（App 层 `calculate_rsi` / 前端 `RSI(12)` 文案）是
    **12** —— 裸 `CChanConfig()` 会算出 14 日 RSI，图表画的却是 12 日。这种不一致
    不报错、只出错值，且要同时翻五个文件才看得出来，所以钉成护栏。
    """
    print("\n⑦ RSI 周期同源：核心默认 / ChanConfig 默认 / AppUtils 常量 / 回测覆盖 / 前端文案")
    from App.AppUtils import RSI_CYCLE

    m1 = re.search(r"def\s+__init__\(\s*self\s*,\s*period\s*:\s*int\s*=\s*(\d+)\s*\)",
                   read(os.path.join(REPO_ROOT, "Math", "RSI.py")))
    m2 = re.search(r'self\.rsi_cycle\s*=\s*conf\.get\(\s*"rsi_cycle"\s*,\s*(\d+)\s*\)',
                   read(os.path.join(REPO_ROOT, "ChanConfig.py")))
    m3 = re.search(r'"rsi_cycle"\s*:\s*(\d+)',
                   read(os.path.join(REPO_ROOT, "Backtest", "Runner.py")))
    m4 = re.search(r'"RSI\((\d+)\)', read(APP_JS))     # 实为 "RSI(12):"，末尾带冒号

    got = {
        "Math/RSI.py 默认 period": int(m1.group(1)) if m1 else None,
        "ChanConfig rsi_cycle 默认": int(m2.group(1)) if m2 else None,
        "App/AppUtils.RSI_CYCLE": RSI_CYCLE,
        "Backtest/Runner 覆盖值": int(m3.group(1)) if m3 else None,
        "前端标签文案 RSI(n)": int(m4.group(1)) if m4 else None,
    }
    rec("⑦", "五处都取到了值（任一处源码形态变了 ⇒ 正则落空 ⇒ 立刻红，不会静默降级）",
        all(v is not None for v in got.values()), str(got))
    vals = set(v for v in got.values() if v is not None)
    rec("⑦", "RSI 周期五处同源（当前取值 %s）" % sorted(vals), len(vals) == 1, str(got))
    rec("⑦", "周期 = 12（与前端 `RSI(12)` 同口径，不是核心的旧默认 14）", vals == {12}, str(got))


def test_core_rsi_same_source():
    """核心 `klu.rsi`（`Math/RSI.py` 逐根 add）≡ 展示侧 `calculate_rsi`：**输入同源 + 逐点同值**。

    评审 P3-6 留下的尾巴是「核心 klu.rsi 目前零消费，将来启用笔级 RSI 背驰时需再核
    两端输入序列是否同源」。这条把"将来再核"变成"现在核完 + 钉死"：
      · 输入：核心走 `tdx_data_context(records)` 注入，展示侧 `closes` 也取自同一批
        records ⇒ close 序列必须**逐项相等**（任一侧换成过滤前的 full_records 就红）
      · 输出：`Math/RSI.RSI(rsi_cycle)` 逐根 add ≡ `calculate_rsi(closes)` 逐点同值
    启用 `macd_algo="rsi"` 时 `Bi.Cal_Rsi` 读的就是这份 `klu.rsi` —— 它必须和图表
    上画的那条线是同一个数，否则"图上看着超买、算法却判超卖"。
    """
    print("\n⑧ 核心 klu.rsi ≡ 展示侧 calculate_rsi（真实数据夹具：输入同源 + 逐点同值）")
    fix = os.path.join(REPO_ROOT, "Test", "fixtures", "stock_day.json")
    if not os.path.isfile(fix):
        rec("⑧", "真实数据夹具存在", False, fix)
        return
    from Test.gen_fixtures import load_records
    from App.AppUtils import calculate_rsi, _make_chan_config
    from Common.CEnum import KL_TYPE, AUTYPE
    import Chan
    import DataAPI.TdxAPI as TdxAPI

    records = load_records(fix)
    closes = [r["close"] for r in records]
    disp = calculate_rsi(closes)

    cfg = _make_chan_config()
    cfg.kl_data_check = False
    with TdxAPI.tdx_data_context(records):
        chan = Chan.CChan(code="sz002190", begin_time=None, end_time=None,
                          data_src="custom:TdxAPI.CTdxAPI", lv_list=[KL_TYPE.K_DAY],
                          config=cfg, autype=AUTYPE.NONE, market_type="stock")
        for _ in chan.step_load():
            pass
    klus = [klu for merged in chan[0].lst for klu in merged.lst]  # 合并K线 → 原始K线单元

    rec("⑧", "输入同源：records 与 KLine_Unit 根数相等（%d vs %d）"
        % (len(records), len(klus)), len(records) == len(klus))
    n = min(len(records), len(klus))
    rec("⑧", "输入同源：close 序列逐项相等（%d 根）" % n,
        all(abs(float(closes[i]) - float(klus[i].close)) < 1e-9 for i in range(n)))
    core = [getattr(k, "rsi", None) for k in klus]
    rec("⑧", "核心已挂值（`cal_rsi=True` 生效，无 None）—— 否则下面比不了",
        core and all(v is not None for v in core))
    if not (core and all(v is not None for v in core)):
        return
    md = max(abs(float(core[i]) - disp[i]) for i in range(n))
    rec("⑧", "输出同值：逐点最大绝对差 < 1e-9（实测 %.3g）" % md, md < 1e-9)


def test_rsi_incremental():
    """RSI 增量状态机 `RsiStream` ≡ 全量 `calculate_rsi`（**逐位相等**，不是容差内）。

    起因：`_apply_rsi_full` 早前注释称「RSI 状态含逐根全长序列，增量不值」—— 按代码
    事实那是误判（递推只依赖 4 个标量）。现在 tick 路径每帧只续算末根（O(1)），
    正确性全靠这条护栏：任何一处递推式改错、或播种期 / Wilder 期的分支切错，
    逐位 `==` 立刻红。
    """
    print("\n⑨ RSI 增量 ≡ 全量（逐位 ==，含播种期 / Wilder 期切换点）")
    import random
    from App.AppUtils import RsiStream, calculate_rsi, calculate_rsi_stream, RSI_CYCLE

    rnd = random.Random(20261010)
    cases = [[round(rnd.uniform(1, 100), 2) for _ in range(rnd.randint(1, 60))]
             for _ in range(300)]
    cases += [
        [5.0], [5.0, 5.0], [5.0] * 40,                 # 首根 / 两根 / 全平
        [float(i) for i in range(1, 40)],              # 单调涨
        [float(40 - i) for i in range(1, 40)],         # 单调跌
        [1.0, 2.0], [10.0, 10.0, 10.0, 11.0],          # 样本 < period
        [3.0] * 11 + [4.0], [3.0] * 12 + [4.0], [3.0] * 13 + [4.0],   # 播种→Wilder 切换点
    ]
    bad = []
    for cs in cases:
        for p in (2, 5, 12, 26):
            a = calculate_rsi(cs, p)
            b = calculate_rsi_stream(cs, p)
            if len(a) != len(b) or any(x != y for x, y in zip(a, b)):   # 逐位 ==
                bad.append((p, cs[:6], a[:4], b[:4]))
    rec("⑨", "增量 ≡ 全量：%d 组序列 × 4 个周期，逐位 ==" % len(cases), not bad, str(bad[:2]))

    # tick 的实际用法：从「n-1 处」的快照复制后喂末根，且快照不被污染
    bad2 = []
    for cs in cases:
        s = RsiStream(RSI_CYCLE)
        for c in cs[:-1]:
            s.feed(c)
        snap = s.copy()
        want = calculate_rsi(cs, RSI_CYCLE)[-1]
        got = snap.copy().feed(cs[-1])
        if got != want:
            bad2.append((cs[:6], want, got))
        if snap.copy().feed(cs[-1]) != snap.copy().feed(cs[-1]):
            bad2.append(("快照被污染", cs[:6]))
    rec("⑨", "tick 用法：n−1 处快照续算末根 ≡ 全量末根，且快照不被后续污染",
        not bad2, str(bad2[:2]))

    # 源码反锚点：tick 路径确已切到增量（不再每帧 calculate_rsi(closes)）
    src = read(APPSSE_PY)
    # tick 两条路径都走增量；`calculate_rsi(` 只剩 _apply_rsi_full 那一处（快照路径本
    # 来就是整窗重建，省不掉一次 O(n)）—— 多一处就说明有人又写回了全量。
    rec("⑨", "SSE tick 路径已切增量：`calculate_rsi(` 只剩 `_apply_rsi_full` 一处",
        src.count("RsiStream") >= 3 and src.count("calculate_rsi(") == 1,
        "RsiStream 出现 %d 次 / `calculate_rsi(` 出现 %d 次"
        % (src.count("RsiStream"), src.count("calculate_rsi(")))


# ══════════════════════════════════════════════════════════════════
# ⑩ RSI 折线分段着色
# ══════════════════════════════════════════════════════════════════
SEG_STUB = r"""
// 桩 ctx：只记录每次 stroke 的颜色 / 线型 / 点序列（drawRsi 用到的绘图 API 就这几个）
function makeCtx() {
  return {
    lineWidth: 1, strokeStyle: "", fillStyle: "", _dash: [], _path: [], strokes: [],
    setLineDash(a) { this._dash = a.slice(); },
    beginPath() { this._path = []; },
    moveTo(x, y) { this._path.push([x, y]); },
    lineTo(x, y) { this._path.push([x, y]); },
    stroke() {
      this.strokes.push({ color: this.strokeStyle, dash: this._dash.slice(),
                          pts: this._path.slice() });
    },
  };
}
const AREA = { x: 0, y: 100, w: 400, h: 200 };
const RANGE = { min: 0, max: 100 };
const STEP = 10;
function ks(vals) { return vals.map(v => ({ rsi: v })); }
// y → 值（rsiToY 的逆）：把桩里记到的像素点还原成 RSI 值，用来判「这一段落在哪个区」
function yToV(y) {
  return _isMirrorMode ? RANGE.min + (y - AREA.y) / AREA.h * (RANGE.max - RANGE.min)
                       : RANGE.min + (AREA.y + AREA.h - y) / AREA.h * (RANGE.max - RANGE.min);
}
function segStrokes(klines, mirror) {
  _isMirrorMode = mirror;
  ctx.strokes = [];
  drawRsi(klines, AREA, RANGE, STEP, 0);
  return ctx.strokes
    .filter(s => s.color === COLORS.rsi || s.color === COLORS.macdUp
              || s.color === COLORS.macdDown)
    .map(s => ({ color: s.color, dash: s.dash,
                 pts: s.pts.map(p => ({ x: p[0], y: p[1], v: yToV(p[1]) })) }));
}
"""

SEG_TAIL = r"""
const SERIES = [50, 95, 50, 5, 50];     // 白 → 红 → 白 → 绿 → 白
// 取色只看值 + 视角：mirror=false 走正常口径，mirror=true 走翻转口径
function colOf(v, mirror) {
  _isMirrorMode = !!mirror; const c = rsiColorOf(v); _isMirrorMode = false; return c;
}
const VALS = [0, 20, 19.999999999, 20.000000001, 50, 79.999999999, 80, 80.000000001, 100];
const out = {
  colorsConst: { up: COLORS.macdUp, down: COLORS.macdDown, white: COLORS.rsi },
  colors: VALS.map(v => ({ v: v, c: colOf(v, false) })),
  colorsMir: VALS.map(v => ({ v: v, c: colOf(v, true) })),
  cuts: {
    plateau:  rsiSegmentCuts(90, 90),      // 等值：无断点
    inside:   rsiSegmentCuts(60, 70),      // 段内不跨阈值
    upCross:  rsiSegmentCuts(50, 90),      // 上行跨超买线：t = 0.75
    dnCross:  rsiSegmentCuts(90, 50),      // 下行跨超买线：t = 0.25
    both:     rsiSegmentCuts(90, 10),      // 同时跨两条：0.125 / 0.875
    onEdgeLo: rsiSegmentCuts(80, 70),      // 端点恰压在阈值上：不算断点
    onEdgeHi: rsiSegmentCuts(70, 80),
  },
  e2e: segStrokes(ks(SERIES), false),
  mir: segStrokes(ks(SERIES), true),
  gap: segStrokes([{ rsi: 90 }, { rsi: 95 }, { rsi: null }, { rsi: 5 }, { rsi: 3 }], false),
  noField: segStrokes([{ close: 1 }, { close: 2 }], false),
  refDash: (function () {
    _isMirrorMode = false; ctx.strokes = [];
    drawRsi(ks(SERIES), AREA, RANGE, STEP, 0);
    return ctx.strokes.filter(s => s.dash.length).map(s => s.dash.join(","));
  })(),
  step: STEP,
};
process.stdout.write(JSON.stringify(out));
"""


def _seg_driver(js):
    return "\n".join([
        const_line(js, r"const RSI_DEFAULT_OVER = [^\n]*"),
        const_line(js, r"const RSI_DEFAULT_UNDER = [^\n]*"),
        const_line(js, r"let _rsiOverUser = [^\n]*"),
        const_line(js, r"let _rsiUnderUser = [^\n]*"),
        const_line(js, r"let RSI_REF_VALUES = [^\n]*"),
        const_line(js, r"const RSI_REF_DASH = \[[^\]]*\];"),
        const_line(js, r"let RSI_SEG_OVER = [^\n]*"),
        const_line(js, r"let RSI_SEG_UNDER = [^\n]*"),
        const_line(js, r"const COLORS = \{[^}]*\};"),
        "let _isMirrorMode = false;",
        fn_src(js, "rsiOf"),
        fn_src(js, "rsiToY"),
        fn_src(js, "rsiColorOf"),
        fn_src(js, "rsiSegmentCuts"),
        fn_src(js, "drawRsi"),
        SEG_STUB,
        "const ctx = makeCtx();",
        SEG_TAIL,
    ])


def test_rsi_segment_colors():
    print("\n⑩ RSI 折线分段着色（node 真执行 rsiColorOf / rsiSegmentCuts / drawRsi）")
    js = read(APP_JS)

    # ⚠ 以下「源码反锚点」全是**静态**检查（只读 js 源码，不依赖 node），
    #   必须放在 run_node **之前**：否则 node 一失败就 return，整段被跳过。
    #   而「把色值复制到函数外」恰恰是会让 node 驱动器报 ReferenceError 的那类
    #   改动 —— 静态反锚点被跳过时，漏掉的正是最该抓的那一改。
    #   （2026-10-12 变异实测：端到端硬编码在旧结构下只被 ④ 组抓住。）
    # ⑥ 源码反锚点：阈值同源、抽色全走 COLORS 引用、值级位置规则（值不可复制）
    m1 = re.search(r"let RSI_SEG_OVER = ([^;]+);", js)
    m2 = re.search(r"let RSI_SEG_UNDER = ([^;]+);", js)
    rec("⑩", "两个阈值由 RSI_REF_VALUES 派生（超买 / 超卖参考线本身，不写第二遍 80 / 20）",
        bool(m1 and m2 and "RSI_REF_VALUES" in m1.group(1)
             and "RSI_REF_VALUES" in m2.group(1)),
        "%s | %s" % (m1.group(1).strip() if m1 else None,
                     m2.group(1).strip() if m2 else None))
    colsrc = fn_src(js, "rsiColorOf")
    rec("⑩", "三档取色全走 COLORS 引用、无颜色字面量（#rrggbb / rgba(...)）",
        "#" not in colsrc and "rgba(" not in colsrc, colsrc.replace("\n", " ")[:110])
    # ⚠ 上面那条是**函数级**扫描：把值复制到函数外（模块级 const / 别的函数）就看不见。
    #   补一条**值级**规则：两个柱色的字面量值，全文件各只允许出现 1 次 —— 且那一次
    #   必须是 COLORS 里的定义本身。值只要被复制到第二处，出现次数就 > 1，必红。
    #   （COLORS.rsi / COLORS.dif = #FFFFFF 与 MA_COLORS[5] 共用同一色值，天生存多份，
    #     不能套「出现一次」；白线由 ⑤ 组的 dif ≡ rsi 断言守护。）
    _cm = re.search(r"const COLORS = \{[^}]*\};", js)
    _dupes = []
    for _k in ("macdUp", "macdDown"):
        _vm = re.search(r"\b%s:\s*\"([^\"]+)\"" % _k, js)
        if not _vm:
            _dupes.append((_k, "缺定义", 0))
            continue
        _val = _vm.group(1)
        _cnt = js.count(_val)
        _first = js.index(_val)
        if _cnt != 1 or not (_cm and _cm.start() <= _first < _cm.end()):
            _dupes.append((_k, _val, _cnt))
    rec("⑩", "值级位置规则：两个柱色的字面量值全文件各只出现一次（= COLORS 里的定义），"
             "值被复制到函数外也算硬编码",
        not _dupes, "越界/重复=%s" % _dupes)
    seg = strip_comments(fn_src(js, "rsiSegmentCuts"))
    rec("⑩", "drawRsi / rsiSegmentCuts 里不出现 80 / 20 字面量（阈值只从 RSI_SEG_* 取）",
        not re.search(r"\b(80|20)\b", strip_comments(fn_src(js, "drawRsi")) + seg), "")

    d = run_node(_seg_driver(js), "⑩")
    if d is None:
        return
    up = d["colorsConst"]["up"]
    dn = d["colorsConst"]["down"]
    wh = d["colorsConst"]["white"]

    # ① 取色映射（真执行 rsiColorOf 打表）
    col = d["colors"]
    got = [row["c"] for row in col]
    rec("⑩", "取值映射：v ≥ 80 → MACD 红柱色、v ≤ 20 → MACD 绿柱色、20 < v < 80 → 白",
        got == [dn, dn, dn, wh, wh, wh, up, up, up],
        "打表 %s" % [(row["v"], row["c"]) for row in col])
    mu = re.search(r'\bmacdUp:\s*"([^"]+)"', js)
    md = re.search(r'\bmacdDown:\s*"([^"]+)"', js)
    mw = re.search(r'\brsi:\s*"([^"]+)"', js)
    rec("⑩", "返回的正是 COLORS 里那三个值（不是复制出来的第二份字面量）",
        bool(mu and md and mw and up == mu.group(1) and dn == md.group(1)
             and wh == mw.group(1)),
        "up=%s down=%s white=%s" % (up, dn, wh))

    # ② 变色点 = 与阈值线的交点
    cuts = d["cuts"]
    rec("⑩", "变色点是**交点**不是整段归色：50→90 一处（t=0.75）、90→10 两处（0.125 / 0.875）",
        [round(t, 6) for t in cuts["upCross"]] == [0.75]
        and [round(t, 6) for t in cuts["both"]] == [0.125, 0.875], str(cuts))
    rec("⑩", "下行同解（90→50 的 t=0.25）；不跨阈值与「擦线」（80→70 / 70→80）都不切",
        [round(t, 6) for t in cuts["dnCross"]] == [0.25]
        and cuts["plateau"] == [] and cuts["inside"] == []
        and cuts["onEdgeLo"] == [] and cuts["onEdgeHi"] == [], str(cuts))

    # ③ 端到端：桩 ctx 真跑 drawRsi
    e2e = d["e2e"]
    seq = [s["color"] for s in e2e]
    rec("⑩", "端到端颜色序列（50→95→50→5→50）= 白 / 红 / 白 / 绿 / 白",
        seq == [wh, up, wh, dn, wh], str(seq))
    red = [p["v"] for s in e2e if s["color"] == up for p in s["pts"]]
    grn = [p["v"] for s in e2e if s["color"] == dn for p in s["pts"]]
    wht = [p["v"] for s in e2e if s["color"] == wh for p in s["pts"]]
    rec("⑩", "红段每点 v ≥ 80、绿段每点 v ≤ 20（变色点恰好压在阈值线上）",
        bool(red) and min(red) >= 80 - 1e-9 and bool(grn) and max(grn) <= 20 + 1e-9,
        "red_min=%.9f grn_max=%.9f" % (min(red), max(grn)))
    rec("⑩", "白段每点 20 ≤ v ≤ 80（白段不侵占超买 / 超卖区）",
        bool(wht) and min(wht) >= 20 - 1e-9 and max(wht) <= 80 + 1e-9,
        "white=[%.9f, %.9f]" % (min(wht), max(wht)))
    joints = [(a["pts"][-1], b["pts"][0]) for a, b in zip(e2e, e2e[1:])]
    badj = [j for j in joints
            if abs(j[0]["x"] - j[1]["x"]) > 1e-9 or abs(j[0]["y"] - j[1]["y"]) > 1e-9]
    x0, xN = e2e[0]["pts"][0]["x"], e2e[-1]["pts"][-1]["x"]
    rec("⑩", "分段无断口 / 无重叠：各段交接逐点重合，整体覆盖 4 段 × 10px 的 x 跨度",
        not badj and abs((xN - x0) - 4 * d["step"]) < 1e-9
        and abs(x0 - d["step"] / 2.0) < 1e-9,
        "坏接头=%d x=[%.1f, %.1f]" % (len(badj), x0, xN))

    # ④ 翻转：落点镜像 + 取色对调（用户 2026-10-20 定：颜色要跟着翻）
    mir = d["mir"]
    swap = {up: dn, dn: up, wh: wh}
    rec("⑩", "翻转视图颜色逐段对调（超买→MACD 绿、超卖→MACD 红、中轴白不变）",
        [s["color"] for s in mir] == [swap[c] for c in seq],
        str([s["color"] for s in mir]))
    mir_col = d["colorsMir"]
    rec("⑩", "翻转视图取色打表：v ≥ 80 → MACD 绿、v ≤ 20 → MACD 红、20 < v < 80 → 白",
        [r["c"] for r in mir_col] == [up, up, up, wh, wh, wh, dn, dn, dn],
        "打表 %s" % [(r["v"], r["c"]) for r in mir_col])
    sums = sorted(set(round(a["y"] + b["y"], 9)
                      for sa, sb in zip(e2e, mir) for a, b in zip(sa["pts"], sb["pts"])))
    rec("⑩", "翻转视图 y 逐点镜像（y + y' ≡ 2×area.y + area.h = 400），点数一一对应",
        len(mir) == len(e2e)
        and [len(s["pts"]) for s in mir] == [len(s["pts"]) for s in e2e]
        and sums == [400.0], "sums=%s 段数=%d/%d" % (sums, len(mir), len(e2e)))

    # ⑤ 缺值断笔 + 参考线线型
    gap = d["gap"]
    rec("⑩", "缺值处断笔不连桥（红段 / 绿段各成一段，x 正好跳过缺值那一根）",
        len(gap) == 2 and gap[0]["color"] == up and gap[1]["color"] == dn
        and abs((gap[1]["pts"][0]["x"] - gap[0]["pts"][-1]["x"]) - 2 * d["step"]) < 1e-9,
        str([(s["color"], s["pts"][0]["x"], s["pts"][-1]["x"]) for s in gap]))
    rec("⑩", "整窗无 rsi 字段 ⇒ 一段都不画（不把缺值连成直线）",
        d["noField"] == [], str(d["noField"]))
    rec("⑩", "三条参考线仍是细点虚线（分段着色没把线型带跑）",
        d["refDash"] == ["1,3"] * 3, str(d["refDash"]))


# ══════════════════════════════════════════════════════════════════
def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    print("=" * 64)
    print("底部指标区「单窗双槽位 + RSI」改造护栏")
    print("=" * 64)
    test_geometry()
    test_rsi_numeric()
    test_chip_and_dblclick()
    test_mirror()
    test_rsi_style_and_range()
    test_rsi_cycle_ssot()
    test_core_rsi_same_source()
    test_rsi_incremental()
    test_rsi_segment_colors()
    print("-" * 64)
    if _failed:
        for f in _failed:
            print("[FAIL] " + f)
        print("===== 失败 =====（%d 项）" % len(_failed))
        return 1
    print("===== 全部通过（%d 项）=====" % _passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
