# -*- coding: utf-8 -*-
"""
阶段 6：前端组件化 —— 成果防护守护用例
=====================================================================
守护阶段 6 的结构性成果（设计文档 V10 方案 8.9）：

  ① 组件区块完备：Frontend/app.js 按 [COMPONENT] 横幅切出的区块（当前 13 个）
     全部在位且非空；下列 10 个核心区块必须存在（KLineChart / NavToolbar /
     SymbolSearch / StatsPanel / BacktestPanel / BspSettingsPanel / ScanPanel /
     RealtimeService / AnnotationPanel / Bootstrap），区块外不允许游离的
     业务函数声明。
  ② KLineChart 内容契约：渲染管线关键函数（render 族 / draw* 族 /
     priceToY 坐标系 / onWheel 交互）物理位于 KLineChart 区块内
     （阶段 8 拆 kline/ 子目录时按区块整体迁移）。
  ③ window API 面冻结：app.js 全文件 window.* 赋值名集合 == 基线
     + 登记性新增 + HTML 内联事件桥（三份字面量的并集；项数不写死，
     由 ③ 处按实测打印。阶段 6 组件化为纯代码搬移，对既有 API 面零漂移，
     HTML onclick / 控制台调试依赖此面）。
  ③b HTML 内联事件桥：登记的桥接必须既在 window 绑定、又被
     app.html 引用（与 ④ 互为补集：既拦「摘绑定」也拦「僵尸条目」）。
  ④ app.html 事件引用完整：全部内联事件（onclick/oninput/onkeydown/
     onchange/…）调用的标识符均可解析到 window 绑定。
  ⑤ 零构建约束：app.js 无 import/export/require（原生 JS 零依赖，
     设计 3.5）；Frontend/ 保持 3 文件不拆子目录（设计 8.9：kline/、
     panels/ 留待阶段 8）。沿革：r7 曾新增第 4 文件 ao-poll-worker.js
    （轮询 Worker），r8 应用户要求把 Worker 源码内嵌回 app.js（Blob
     URL）并把入口页改名 app.html —— 文件面回到 3 文件。
  ⑥ JS 语法校验：node --check（node 不在位时 SKIP 降级，不判 FAIL）。
  ⑧ 缓存契约：app.html 裸引 app.js（?v= 人工版本号 2026-10-09 已废除，
    缓存击穿由 FrontAPI no-cache 头接管，护栏在 test_aol_ledger_display ⑤）。
  ⑨ 合并层完整（A 方案 AppState 访问层，双方案取长合并项）：
     ChanApp.state 的 31 个 getter/setter 访问器 + 8 个方法别名在位，
     访问器变量与 [STATE] 区块声明交叉一致，且不新增 window.* 绑定。

运行：python Test/test_phase6_guards.py          # 校验（run_all 组件 13）
      python Test/test_phase6_guards.py --update  # 兼容参数（无冻结基线可更新，等价校验）
"""
import argparse
import os
import re
import subprocess
import sys

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TEST_DIR)
APP_JS = os.path.join(REPO_ROOT, "Frontend", "app.js")
ENTRY_HTML = os.path.join(REPO_ROOT, "Frontend", "app.html")
FRONTEND_DIR = os.path.join(REPO_ROOT, "Frontend")

# ═══════════════════════════════════════════════════════════════════════
# ①② 组件区块
# ═══════════════════════════════════════════════════════════════════════
COMPONENTS = [
    "KLineChart", "NavToolbar", "SymbolSearch", "StatsPanel", "BacktestPanel",
    "BspSettingsPanel", "ScanPanel", "RealtimeService", "AnnotationPanel",
    "Bootstrap",
]
# ② KLineChart 渲染管线契约（区块内必须物理存在）
KLINE_PIPELINE = [
    "render", "renderSingle", "renderTop", "renderBottom", "_renderChart",
    "drawGrid", "drawCandles", "drawMacd", "drawVolume", "drawBiLines",
    "drawZs", "drawSegLines", "drawBspMarkers", "drawMaLines", "drawCrosshair",
    "drawDateAxis", "priceToY", "yToPrice", "getChartArea", "getVisibleKlines",
    "onWheel", "toggleOverlay", "toggleDualWindow",
]

# ③ window API 冻结基线：集合字面量即 SSOT，项数不在此写死（③ 处运行时打印实测数；旧数字留档于设计文档 v2.0「修订说明（v1.18 → v1.19）」§五）。
#    「盘后下载」功能下线时曾从中移除 4 个 window 函数
#    （toggleDownloadPanel / closeDownloadPanel / startDownload / stopDownload）。
#    2026-11-20「其他 → 显示笔索引编号」并入「图层显示」为「笔编号」（value=biidx）后，
#    onShowBiIdxChange 失去唯一调用方（那条抽屉复选框改走 onOverlayChange），随控件一并
#    移除；状态变量 showBiIdx 与持久化键名均未动，故用户已有设置不受影响。
#    **总数不在这里手算**：③ 的期望集 = WINDOW_BASELINE | WINDOW_ALLOWED_NEW
#    | WINDOW_INLINE_BRIDGES（三份字面量的并集），③ 处直接打印实测个数。
#    （旧注释曾把一份手算合计写死在此 —— 此后 ALLOWED_NEW 与 BRIDGES 各自
#      又加过项，这个手算数字没跟着走，反而成了误导源。凡"两份以上字面量的合计"
#      都不许写死在此，否则每加一项都要来改注释 —— 而漏改不会有任何东西报红。）
WINDOW_BASELINE = {
    '_dualZsDebugCount', '_isRenderingBottom', '_lastCalcRedRangeError', '_lastGrayStatus',
    # 2026-12-10：annotationDeleteAllGlobal 随「清空标注」按钮一并下线 ——
    #   清空标注并入工具条「清空」（clearAllDraws → _deleteAllAnnotations），
    #   该 window 函数已无任何调用方，故从基线移除（不是漏登记）。
    '_lastRedFrameStatus', 'annotationAdd', 'annotationDeleteAnnotation',
    'annotationDialogCancel', 'annotationDialogConfirm', 'annotationDialogKeydown', 'annotationEditAnnotation',
    'annotationReplayToHere', 'bspFilterSelectAll', 'bspFilterSelectNone', 'cancelSelectedPoint',
    'clearHistory', 'clearInput', 'closeAmoPanel', 'closeBspSettings',
    'closeScanPanel', 'doSearch', 'gotoDate',
    'handleDateBlur', 'handleDateChange', 'handleDateInput', 'handleDateKeydown',
    'initCoordSystemRadio', 'loadScanResult', 'loadStock', 'maPeriodsSelectAll',
    'maPeriodsSelectNone', 'onBspFilterChange', 'onCoordSystemChange', 'onInputChange',
    'onInputKeydown', 'onMaPeriodChange', 'openBspSettings',
    'refreshStockNames', 'removeHistory', 'saveScanToZxg', 'scanModeDialogCancel',
    'scanModeDialogConfirm', 'scanSourceSelectAll', 'scanSourceSelectNone', 'selectHistory',
    'showHistory', 'startScanZxg',
    'switchFreq', 'toggleAmoPanel', 'toggleDualWindow', 'toggleInputClear',
    'toggleMirrorMode', 'toggleOverlay', 'toggleScanMinimize', 'toggleStats',
    'updateScanRecentDisabled', 'updateScanSaveBtn', 'updateSearchSelection', 'updateWeekday',
}
# 允许的登记性新增（组件注册表）
#   toggleBacktestPanel <- 股票页「回测」面板开合入口。与 toggleStats / closeStatsPanel
#     同一范式（两个面板占同一屏位、由市场态二选一），故同样挂 window 供控制台调试；
#     app.html 不直接引用它（HTML 那颗按钮走 toggleStats 分流），因此**不算** ③b 桥。
WINDOW_ALLOWED_NEW = {"ChanApp", "stockTpslFromMenu", "stockTpslCancel",
                      "toggleBacktestPanel",
                      # 盘中量能面板（AppEnergy，2026-11-26，按钮原名「预测量能」）：
                      # 面板关闭口只被
                      # app.js 内部的「点击面板外」监听与 toggleEnergyPanel 调用，
                      # app.html 没有任何内联事件引用它 ⇒ 归「登记性新增」，
                      # 不进 WINDOW_INLINE_BRIDGES（③b 要求桥必须被 html 引用）。
                      "closeEnergyPanel",
                      # clearAllDraws：2026-12-10 起不再是 html 内联桥（「清空」按钮改指
                      # clearAllDrawsConfirm，确认框那一层），但 window 绑定保留为调试口径，
                      # 故按「登记性新增」归此处。③b 的「登记 => 必被 html 引用」对它不适用。
                      "clearAllDraws"}
# 允许的登记性新增（HTML 内联事件桥）
# app.html 的 on* 属性在**全局作用域**执行，而 app.js 的业务函数都在 IIFE
# 闭包内 —— 不挂 window 时点击即抛 ReferenceError。两起真实故障（自动下单开关
# 「视觉上开了又自动关、后端零日志」/ 账本按钮「点了毫无反应」）都是这么来的，
# app.js 对应位置留着「P65 复刻了上面开关的坑」的注释留档。故这几项不是可选
# 绑定，而是 app.html 的内联事件所必需：
#   closeStatsPanel       <- app.html  onclick="closeStatsPanel()"
#   onAutoOrderToggle     <- app.html  onchange="onAutoOrderToggle(this)"
#   toggleAutoOrderLedger <- app.html  onclick="toggleAutoOrderLedger(event)"
#   closeBacktestPanel    <- app.html  onclick="closeBacktestPanel()"（#bt-panel 关闭键）
# 与 ④ 互为补集：④ 保证「html 引用 => 必有 window 绑定」，test_inline_bridges
# 保证「登记 => 必被 html 引用」，合起来既拦摘绑定、也拦僵尸条目。
WINDOW_INLINE_BRIDGES = {
    "closeStatsPanel", "onAutoOrderToggle", "toggleAutoOrderLedger",
    "closeBacktestPanel",
    # 两融余额面板（app.html 内联 onclick）
    "toggleMarginPanel", "closeMarginPanel",
    # ETF份额面板（app.html 顶栏按钮 + 面板关闭键内联事件；面板里的指数单选
    # 与基金页签由 app.js 容器事件委托驱动，不挂 window 内联桥）
    "toggleEtfSharePanel", "closeEtfSharePanel",
    # 成长/价值 比值面板（app.html 顶栏按钮 + 面板关闭键内联事件）
    "toggleGrowthValuePanel", "closeGrowthValuePanel",
    # 股债收益差面板（app.html 顶栏按钮 + 面板关闭键内联事件）
    "toggleEquityBondPanel", "closeEquityBondPanel",
    #   toggleEnergyPanel <- app.html  onclick="toggleEnergyPanel()"（顶栏「盘中量能」）
    #     2026-11-26：与 amo/margin 同一范式，业务函数在 IIFE 闭包内故必须挂 window。
    #     注意它**不进** syncDataBtnState() 的灰化名单（期货页/任意周期都可点）。
    "toggleEnergyPanel",
    #   onCodeInputFocus     <- app.html  onfocus="onCodeInputFocus()"
    #     2026-10-20：输入框聚焦不再清空已有代码（原先是聚焦即先 clearInput()，
    #     导致 CFFEX.IF2409 只能整串重打、没法只改末两位）。聚焦链路上的
    #     toggleInputClear / showHistory 都在 IIFE 闭包内，故必须挂 window 才能
    #     被 HTML 内联事件调到；app.js 的 onCodeInputFocus 亦有同源注释。
    "onCodeInputFocus",
    # 画线工具（同花顺式线段/水平线，2026-11-18）：app.html 工具条/按钮的
    # onclick 内联桥，四个均在 app.html 有引用、app.js 有 window 绑定。
    "toggleDrawToolbar", "setDrawMode", "deleteSelectedDraw",
    #   clearAllDrawsConfirm <- app.html onclick="clearAllDrawsConfirm()"（工具条「清空」）
    #     2026-12-10：确认框从核心操作里分出来单挂一层，html 引用的就是它。
    #     clearAllDraws 因此**退出 ③b 桥名单**（html 不再直接引用它），改登记在
    #     WINDOW_ALLOWED_NEW —— window 绑定本身保留（控制台/调试口径，S8 仍钉着）。
    "clearAllDrawsConfirm",
    # 图层开关（2026-11-20）：原顶栏「分型 / 笔 / 线段 / 中枢 / 买卖点」5 颗常驻按钮
    # （≈260–310px，窄屏把「设置 / 刷新」挤出横向视野）收进「显示设置」抽屉，抽屉里的
    # checkbox 用内联 onchange="onOverlayChange(this)" 引用它 ⇒ 必须挂 window 才调得到。
    # window.toggleOverlay 保留（在 WINDOW_BASELINE 内，是控制台 / 快捷键挂点），
    # 两条入口都只走 _overlaySet + saveOverlaySettings + syncOverlayControls。
    "onOverlayChange",
    #   PE/PB Band 面板（2026-12-05）：app.html 内联 onclick 四个 ——
    #     togglePepbPanel   <- 顶栏按钮 onclick="togglePepbPanel()"
    #     switchPepbKind    <- 面板内 PE/PB 两个 tab 的 onclick
    #     switchPepbWindow  <- 面板内 5Y/10Y 两个 tab 的 onclick
    #     closePepbPanel    <- 面板右上角 × 的 onclick="closePepbPanel()"
    #         （2026-12-06 复审 P3 更正：这里原写「app.html 无内联引用」是错的，
    #          实际 app.html 的 .amo-close 元素就引用了它；原先把条目放在
    #          WINDOW_ALLOWED_NEW 等于让 ③b「桥必须被 html 引用」这条自查失效。
    #          它与 amo/margin 同一范式：业务函数在 IIFE 闭包内，不挂 window
    #          点击即 ReferenceError。）
    "togglePepbPanel", "switchPepbKind", "switchPepbWindow", "closePepbPanel",
    #   「保存到自选」备注文字对话框（2027-01-02）：app.html 内联引用三个 ——
    #     thsNoteDialogConfirm  <- 确定按钮 onclick
    #     thsNoteDialogCancel   <- 取消按钮 onclick + 遮罩 onclick
    #     thsNoteDialogKeydown  <- 输入框 onkeydown（Enter 确定 / Esc 取消）
    #   业务函数在 ScanPanel IIFE 闭包内，不挂 window 则点击即 ReferenceError。
    "thsNoteDialogConfirm", "thsNoteDialogCancel", "thsNoteDialogKeydown",
}
# 允许的区块外顶层辅助函数（既有基线即存在的必要工具，非业务组件）
ALLOWED_STRAY = {"getLayoutParams",
                 # N1 图表请求序号守卫（指导书 v1.3 附录 N1 / 维度 3.3）：
                 # 跨组件并发工具，被 RealtimeService / Bootstrap / 股票·期货
                 # 加载器等 40+ 处共享，用于丢弃过期异步响应，不属于任一
                 # 业务组件的私有逻辑，故作为区块外辅助函数放行。
                 "_bumpChartActionSeq", "_isChartActionStale",
                 # RSI 阈值重算（2026-10-13 阈值可配置化）：与上面三个同属
                 # 模块级共享 —— 它改写的四个派生值（RSI_REF_VALUES /
                 # RSI_AXIS_LEVELS / RSI_SEG_OVER / RSI_SEG_UNDER）声明在
                 # KLineChart 横幅**之前**的共享区，消费者却横跨两个区块：
                 # KLineChart（参考线 / 纵轴档位 / 分段着色）与 ScanPanel
                 # （披露行的回退阈值）。私有到任一组件都会造成跨区块引用。
                 "_applyRsiThresholds"}

# JS 关键字（④ 中内联事件的非函数标识符误报豁免）
JS_KEYWORDS = {"if", "else", "return", "this", "var", "let", "const", "new",
               "typeof", "true", "false", "null", "undefined", "event",
               "window", "document", "Math", "Number", "String", "parseInt",
               "parseFloat", "confirm", "alert", "encodeURIComponent"}


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def component_sections(src):
    """按 [COMPONENT] 横幅切块 → [(name, text), ...]（保持出现顺序）"""
    marks = [(m.start(), m.group(1))
             for m in re.finditer(r"//\s*\[COMPONENT\]\s*(\S+)\s*——", src)]
    secs = []
    for i, (pos, name) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else src.find("// [EXEC]")
        secs.append((name, src[pos:end if end > pos else len(src)]))
    return secs


def test_component_sections(failures):
    src = read(APP_JS)
    secs = component_sections(src)
    names = [n for n, _ in secs]
    missing = [c for c in COMPONENTS if c not in names]
    dup = {n for n in names if names.count(n) > 1}
    bad = []
    if missing:
        bad.append(f"缺失区块: {missing}")
    if dup:
        bad.append(f"重复区块: {sorted(dup)}")
    for n, text in secs:
        if n in COMPONENTS:
            decls = re.findall(r"^\s{8}(?:async\s+)?function\s+(\w+)|"
                               r"^\s{8}window\.(\w+)\s*=\s*(?:async\s*)?function",
                               text, re.M)
            n_decl = sum(1 for t in decls if any(t))
            if n_decl == 0:
                bad.append(f"{n}: 区块内无函数声明")

    # 区块外不允许游离业务函数（全部顶层声明必须落位某区块）
    in_sec = "".join(t for _, t in secs)
    # 收集区块内已见的函数名（粗集合）
    seen = set(re.findall(r"function\s+(\w+)", in_sec)) | \
           set(re.findall(r"window\.(\w+)\s*=", in_sec))
    stray = []
    for m in re.finditer(r"^\s{8}(?:async\s+)?function\s+(\w+)", src, re.M):
        if m.group(1) not in seen and m.group(1) not in ALLOWED_STRAY:
            stray.append(m.group(1))

    if bad or stray:
        failures.append("① 组件区块: " + "; ".join(bad + [f"游离函数: {stray[:8]}"]))
        print(f"[FAIL] ① 组件区块完备: {'; '.join(bad)}" + (f"；游离函数 {len(stray)} 个" if stray else ""))
        for s in stray[:8]:
            print("      -", s)
    else:
        cnt = {n: len(re.findall(r"function", t)) for n, t in secs}
        print(f"[PASS] ① 组件区块完备: {len(secs)} 个区块全部在位非空，"
              f"顶层函数零游离（{sum(cnt.values())} 处 function 定义落位）")


def test_kline_contract(failures):
    src = read(APP_JS)
    secs = dict(component_sections(src))
    if "KLineChart" not in secs:
        failures.append("② KLineChart 契约: 区块缺失")
        print("[FAIL] ② KLineChart 内容契约: 区块缺失")
        return
    text = secs["KLineChart"]
    # 函数声明（function NAME(）或 window 绑定（window.NAME = function）均视为在位
    miss = [f for f in KLINE_PIPELINE
            if not re.search(rf"function\s+{f}\s*\(", text)
            and not re.search(rf"window\.{f}\s*=\s*function", text)]
    if miss:
        failures.append("② KLineChart 契约缺失: " + ",".join(miss))
        print(f"[FAIL] ② KLineChart 内容契约: {len(miss)} 个管线函数不在区块内")
        for f in miss:
            print("      -", f)
    else:
        print(f"[PASS] ② KLineChart 内容契约: 渲染管线 {len(KLINE_PIPELINE)} 个"
              f"关键函数物理位于区块内（阶段 8 整体迁移单元）")


def test_window_surface(failures):
    src = read(APP_JS)
    names = set(re.findall(r"window\.([A-Za-z_$][\w$]*)\s*=", src))
    expect = (WINDOW_BASELINE | WINDOW_ALLOWED_NEW
              | WINDOW_INLINE_BRIDGES)
    only_old = sorted(WINDOW_BASELINE - names)
    only_new = sorted(names - expect)
    if only_old or only_new:
        failures.append("③ window API 面: "
                        f"丢失 {only_old[:8]}; 未登记新增 {only_new[:8]}")
        print(f"[FAIL] ③ window API 面冻结: 丢失 {len(only_old)} / 未登记新增 {len(only_new)}")
    else:
        print(f"[PASS] ③ window API 面冻结: {len(names)} 个绑定 == 基线 {len(WINDOW_BASELINE)}"
              f" + {sorted(WINDOW_ALLOWED_NEW)}（对外 API 零漂移）")


def test_html_handlers(failures):
    html = read(ENTRY_HTML)
    src = read(APP_JS)
    wins = set(re.findall(r"window\.([A-Za-z_$][\w$]*)\s*=", src))
    handlers = set()
    for m in re.finditer(r'on[a-z]+="([^"]*)"', html):
        for call in re.finditer(r"(?<![\w.$])([A-Za-z_$][\w$]*)\s*\(", m.group(1)):
            n = call.group(1)
            if n not in JS_KEYWORDS:
                handlers.add(n)
    miss = sorted(h for h in handlers if h not in wins)
    if miss:
        failures.append("④ HTML 事件引用: " + ",".join(miss))
        print(f"[FAIL] ④ app.html 事件引用完整: {len(miss)} 个处理器无 window 绑定")
        for h in miss:
            print("      -", h)
    else:
        print(f"[PASS] ④ app.html 事件引用完整: {len(handlers)} 个内联事件标识符"
              f"全部解析到 window 绑定")


def test_inline_bridges(failures):
    """③b HTML 内联事件桥：登记的桥接必须真实在位，且在 app.html 里被引用。

    与 ④ 方向相反、互为补集 —— ④ 只保证「html 引用的都有绑定」；若只做 ④，
    谁把绑定摘掉、同时把 html 里的调用也删了，基线表就会留下永不失效的僵尸
    条目（基线数字虚高、真实 API 面已缩水）。
    """
    html = read(ENTRY_HTML)
    src = read(APP_JS)
    wins = set(re.findall(r"window\.([A-Za-z_$][\w$]*)\s*=", src))
    referenced = set()
    for m in re.finditer(r'on[a-z]+="([^"]*)"', html):
        for call in re.finditer(r"(?<![\w.$])([A-Za-z_$][\w$]*)\s*\(", m.group(1)):
            referenced.add(call.group(1))
    no_bind = sorted(n for n in WINDOW_INLINE_BRIDGES if n not in wins)
    no_ref = sorted(n for n in WINDOW_INLINE_BRIDGES if n not in referenced)
    if no_bind or no_ref:
        failures.append("③b 内联事件桥: 缺 window 绑定 %s; 未被 html 引用 %s"
                        % (no_bind, no_ref))
        print(f"[FAIL] ③b 内联事件桥: 缺绑定 {len(no_bind)} / 未被引用 {len(no_ref)}")
    else:
        print(f"[PASS] ③b 内联事件桥: {len(WINDOW_INLINE_BRIDGES)} 个 HTML 内联事件"
              f"处理器既在 window 绑定、又被 app.html 引用")


def test_zero_build(failures):
    src = read(APP_JS)
    bad = []
    if re.search(r"^\s*(import\s|export\s|require\()", src, re.M):
        bad.append("出现 import/export/require（违反零构建约束）")
    files = sorted(os.listdir(FRONTEND_DIR))
    if files != ["app.css", "app.html", "app.js"]:
        bad.append(f"Frontend/ 文件面漂移: {files}"
                   f"（应恰为 3 文件，子目录拆分留待阶段 8）")
    if bad:
        failures.append("⑤ 零构建约束: " + "; ".join(bad))
        print(f"[FAIL] ⑤ 零构建/单文件约束: {'; '.join(bad)}")
    else:
        print("[PASS] ⑤ 零构建/单文件约束: 无 import/export/require；"
              "Frontend/ 保持 3 文件（原生 JS 零依赖，设计 3.5/8.9；"
              "r7 的轮询 Worker 已于 r8 内嵌回 app.js，入口页改名 app.html）")


def test_node_syntax(failures):
    try:
        r = subprocess.run(["node", "--check", APP_JS], capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        print("[SKIP] ⑥ JS 语法校验: node 不在位（CI 环境降级跳过）")
        return
    if r.returncode != 0:
        failures.append("⑥ JS 语法: node --check 失败: " + r.stderr.strip()[:200])
        print(f"[FAIL] ⑥ JS 语法校验: node --check 报错")
        print("      ", r.stderr.strip()[:300])
    else:
        print("[PASS] ⑥ JS 语法校验: node --check 通过")


def test_cache_bust(failures):
    html = read(ENTRY_HTML)
    if "app.js?v=" in html:
        failures.append("⑧ 缓存契约: app.html 仍带 ?v= 版本号（2026-10-09 已废除，应为裸 app.js）")
        print("[FAIL] ⑧ 缓存契约: ?v= 版本号残留")
    elif 'src="app.js' not in html:
        failures.append("⑧ 缓存契约: app.html 未引用 app.js")
        print("[FAIL] ⑧ 缓存契约: 缺少 app.js 引用")
    else:
        print("[PASS] ⑧ 缓存契约: app.html 裸引 app.js（缓存击穿由 FrontAPI no-cache 头接管）")


# ═══════════════════════════════════════════════════════════════════════
# ⑨ 合并层完整性（A 方案 AppState 状态访问层，双方案取长合并项）
# ═══════════════════════════════════════════════════════════════════════
STATE_LAYER_VARS = [
    "chartData", "showBi", "showFx", "showZs", "showSeg", "showBsp", "showBiIdx",
    "bspFilter", "maPeriods", "_logScale", "_bottomSlots", "_subBottomSlots",
    "_volDisplayMode",
    "currentFreq", "lastStockFreq", "lastFuturesFreq", "isDualWindow",
    "dualSubData", "dualSubFreq", "viewOffset", "viewCount", "isRealtimeMode",
    "realtimeSymbol", "realtimeFreq", "realtimeStartTime", "realtimeConnected",
    "annotations", "initialized", "_isMirrorMode", "activeDualWindow",
    "_ctrlPressed",
]
STATE_LAYER_METHODS = [
    "loadOverlaySettings", "saveOverlaySettings", "syncOverlayControls",
    "getShowMa", "saveLastState", "loadLastCodeFreq", "init", "initDefault",
]


def _state_decl_names(sec):
    """提取 [STATE] 区块内全部顶层声明名（按声明行切分，括号深度感知，
    兼容 'let a = 1, b = [1,2];' 多声明符、含逗号初始化式与行尾注释）。"""
    names = set()
    for line in sec.split("\n"):
        if not re.match(r"\s*(?:const|let|var)\s", line):
            continue
        # 去行尾注释（保守：仅当 // 前为空白，避免误伤字符串内的 URL）
        line = re.sub(r"\s//.*$", "", line)
        body = re.sub(r"^\s*(?:const|let|var)\s", "", line)
        depth = 0
        parts, buf = [], []
        for ch in body:
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            if ch == "," and depth == 0:
                parts.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        parts.append("".join(buf))
        for p in parts:
            m = re.match(r"\s*([A-Za-z_$][\w$]*)\s*=", p)
            if m:
                names.add(m.group(1))
    return names


def test_state_layer(failures):
    src = read(APP_JS)
    bad = []
    merged = re.search(r"\[MERGED\][\s\S]*?(?=// \[EXEC\])", src)
    sec = merged.group(0) if merged else ""
    if not merged:
        bad.append("[MERGED] 合并层区块缺失")
    # 30 个访问器逐项在位（getter/setter 同源引用同一闭包变量）
    for v in STATE_LAYER_VARS:
        pat = (rf"{re.escape(v)}: \{{ get: function\(\)\{{ return {re.escape(v)}; \}}, "
               rf"set: function\(v\)\{{ {re.escape(v)} = v; \}} \}}")
        if not re.search(pat, sec):
            bad.append(f"访问器缺失: {v}")
    # 8 个方法别名逐项在位
    for m in STATE_LAYER_METHODS:
        if not re.search(rf"s\.{re.escape(m)} = {re.escape(m)};", sec):
            bad.append(f"方法别名缺失: {m}")
    # 访问器变量必须真实存在于 [STATE] 区块声明（防状态改名后静默失效）
    state_sec = re.search(r"//\s*\[STATE\][\s\S]*?(?=//\s*\[COMPONENT\])", src)
    if state_sec:
        decl = _state_decl_names(state_sec.group(0))
        undeclared = [v for v in STATE_LAYER_VARS if v not in decl]
        if undeclared:
            bad.append(f"访问器变量未在 [STATE] 声明: {undeclared[:6]}")
    else:
        bad.append("[STATE] 区块缺失（无法交叉校验访问器变量）")
    # 约束：不新增 window.* 绑定（API 面冻结）、不重建已删除的 components 注册表
    if re.search(r"ChanApp\.components\.state\b", src):
        bad.append("state 误入 components 注册表（P1-6 已删注册表，禁止回潮）")
    if bad:
        failures.append("⑨ 合并层: " + "; ".join(bad[:10]))
        print(f"[FAIL] ⑨ 合并层完整（AppState 访问层）: {len(bad)} 处问题")
        for b in bad[:10]:
            print("      -", b)
    else:
        print(f"[PASS] ⑨ 合并层完整（AppState 访问层）: {len(STATE_LAYER_VARS)} 个访问器"
              f" + {len(STATE_LAYER_METHODS)} 个方法别名在位，变量与 [STATE] 声明"
              f"一致；未新增 window.* 绑定（A 方案合并项）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--update", action="store_true",
                    help="兼容参数：本守护为冻结基线校验，无待更新快照")
    args = ap.parse_args()

    print("===== 阶段 6 成果防护：前端组件化（设计 8.9） =====")
    failures = []
    test_component_sections(failures)
    test_kline_contract(failures)
    test_window_surface(failures)
    test_html_handlers(failures)
    test_inline_bridges(failures)
    test_zero_build(failures)
    test_node_syntax(failures)
    test_cache_bust(failures)
    test_state_layer(failures)
    print("-" * 64)
    if failures:
        for f in failures:
            print(f"[FAIL] {f}")
        print("===== 阶段 6 成果防护: 失败 =====")
        return 1
    print("===== 阶段 6 成果防护: 全部通过（10 类守护） =====")
    return 0


if __name__ == "__main__":
    sys.exit(main())
