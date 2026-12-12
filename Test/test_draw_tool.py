# -*- coding: utf-8 -*-
"""画线工具护栏（同花顺式：线段 / 水平线，2026-11-18）。

钉住两类回归面：
  ① 结构与接线（静态）：按钮在「股票扫描」之后（统计之前）、工具条 DOM/样式存在、render 流
     调用绘制、mousedown/move/up 分流、Del 键删除、click 守卫。
  ② 算法与手势（node 抽真实源码执行，桩只覆盖 DOM/坐标壳）：
     · 坐标换算 drawGlobalIdxToX / drawXToGlobalIdx 互为逆运算；
     · 几何同源：drawGlobalIdxToX 与生产 globalIdxToX 逐值相等
       （只验互逆是不够的——两份副本同时写错照样互逆）；
     · 点到线段距离、命中测试（线段/水平线/未命中/按 symbol|freq 分图隔离）；
     · 水平线单击生成、线段 Down→Move→Up 落定、短草稿丢弃；
     · 选中整体拖动（两端同增量 / 水平线改价）；删除与按图清空；
     · 数据坐标锚定：视口 globalStart 变化后同一 gx 仍指同一批 K 线；
     · 日期锚定：换数据窗口（下标整体平移）后线仍贴住同一批 K 线；
     · 手势边界：主绘图区外不接管（不吞底部 chip）、跨图残留选中不误删、
       拖动被取消时回滚不落盘、点空白立刻重绘。
  ③ 工具条停靠（2026-11-23 用户口径）：默认贴绘图区右上角（不再顶端居中）、
     右偏移与窗口宽度无关、**真拖**（位移 ≥ 阈值）后位置归用户 —— 单击手柄
     不算拖、不能把自动停靠关掉、也不能改写停靠写下的定位；倒计时（流逝时间）
     在画时让到它左边并与之同一行（不钻到它下面、也不压它）；
     双窗重建 #chart-container 后工具条节点必须归位。
  ④ 单发范式（2026-12-07 用户口径）：画完一条自动回选择模式 —— 落定后点空白
     只取消选中（红→橙）不再画新线，想再画须重选工具；误触短草稿不切模式。
  ⑤ Shift 多选（2026-12-07）：Shift+点击逐条入组/出组（无选中时升为主选中），
     删除/Del 一次删整个选中集；拖动整组一起移动，取消整组回滚。
     Ctrl 不参与多选 —— 原生「Ctrl+点击=区间选择 / Ctrl+拖动=测量框」全保留。
  ⑥ 文字标注上工具条（2026-12-10 用户口径）：倾斜线后的「A」= 原右键「添加标注」
     （点 A 再点 K 线 → 弹输入框，落定即回选择模式）；标注与画线共用同一套选中
     范式（单击选中转红框 / Shift 多选 / 「删除」与 Del 一次删整组）；双击标注改
     文字。右键菜单只剩「取消选点 / 翻转视图 / 止盈止损 / 复盘」。
     ⑦ 清空收口（2026-12-10 用户口径）：不单独设「清空标注」——原「清空」一次清掉
     本页所有水平线 / 倾斜线 / 文字标注（原右键「删除全部」的 delete_all 搬进核心），
     有内容才弹确认；两条 title 按用户原文钉住。**标注的落盘结构与后端 action 集合一个都没动** ——
     「股票扫描 → 标注扫描」读的还是同一份标注库（S32 把这层钉住）。

     ⑧ 标注可移动（2026-12-11 用户口径）：选中的标注按下即起手拖动（换锚定 K 线 +
     平移画布 y，竖向夹在绘图区内），整组同增量；落定走 action=update 一次原子改写
     （旧身份 date+text → 新身份，不再「先删后加」）；单击（无位移）不写后端；
     取消（移出画布 / 切模式 / 关工具条）位置与选中键一起回滚。标注走自己的
      _annDrag 通道，与画线的 _drawDrag 互不干扰。

      ⑨ 标注两条异步链的失败面（2026-12-12 复审收口）：
      · 回读失败不许无条件清空 —— 拖动 / 改字刚落定就断网时，清空会让画面上的标注
        整片消失（后端其实还在）；但换了标的 / 周期后旧图的标注又不能留着冒充，
        所以按「失败的 key 是否等于上次成功回读的 key」二分：同 key 保留、换 key
        清空并重绘。（B67）
      · 改文字被后端拒绝（ok=false，如旧身份已被别处删 / 参数缺失）必须提示原因
        并回读对齐，不许静默 return —— 用户点了确定、界面毫无变化是最难自查的失败。（B68/B69）

抽取手法与 test_measure_gesture.py 同型：注释感知花括号配平抽真实函数，
零网络、零浏览器、秒级。
跑法：python Test/test_draw_tool.py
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
# 需求⑧「位置落盘走一次原子改写」的后端证据（缺 App/ 时该两条自动跳过）
APP_CHART = os.path.join(REPO_ROOT, "App", "AppChart.py")
APP_DATA = os.path.join(REPO_ROOT, "App", "AppData.py")
# 需求⑶「标注扫描仍可用」的骨架层证据：标注增删改与扫描两个路由都在后端原样存在
FRONTAPI = os.path.join(REPO_ROOT, "FrontAPI.py")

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


def seg(src, a, b):
    """从 a 切到 b 的源码片段；任一锚点缺失返回空串。

    刻意不用 str.index：锚点被删/被改写时它抛 ValueError，而 static_checks()
    外层只 catch AssertionError ⇒ 整段静态断言 traceback、后面一条都不跑。
    返回空串则表现为「那一条断言为红」，失败清单能指出到底断在哪。
    """
    i = src.find(a)
    if i < 0:
        return ""
    j = src.find(b, i)
    if j < 0:
        return ""
    return src[i:j]


def fn_src(src, name):
    m = re.search(r"^[ \t]*function\s+%s\s*\(" % re.escape(name), src, re.M)
    if not m:
        raise AssertionError("未找到 function %s" % name)
    b = src.index("{", m.end())
    return src[m.start():_to_matching_brace(src, b)]


def find_node():
    cand = [os.environ.get("NODE_EXE"), shutil.which("node")]
    for c in cand:
        if c and os.path.isfile(c):
            return c
    return None


def run_node(src, tag):
    node = find_node()
    if not node:
        rec(tag, "node 可用", False, "未找到 node")
        return None
    tmp = tempfile.mkdtemp(prefix="draw_tool_")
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


# ══════════════════ 静态结构断言 ══════════════════
js = read(APP_JS)
html = read(APP_HTML)
css = read(APP_CSS)


def static_checks():
    btn = 'id="btn-draw"'
    scan = 'id="btn-scan"'
    stats = 'id="btn-stats"'
    rec("S1", "画线按钮在「股票扫描」之后、「统计」之前（2026-11-23 用户口径）",
        all(x in html for x in (btn, scan, stats))
        and html.index(scan) < html.index(btn) < html.index(stats))
    rec("S2", "工具条 DOM 含三种模式 + 删除/清空，且不再有「退出」",
        all(x in html for x in ("draw-toolbar", "draw-tool-select", "draw-tool-segment",
                                "draw-tool-horizontal", "draw-tool-delete",
                                "draw-tool-clear"))
        # 2026-12-10 用户口径：顶部「画线」是开/关同一颗，工具条上不再留「退出」
        and "draw-tool-close" not in html and ">退出</button>" not in html)
    rec("S3", "工具条样式存在（含选中态）",
        all(x in css for x in (".draw-toolbar", ".draw-tool.active", "#btn-draw.active")))
    rec("S4", "render 流调用 drawDrawings 且只画主图",
        "drawDrawings(area, priceRange, barStep, subPixelOffset);" in js and
        "if (data !== dualSubData) drawDrawings" in js)
    rec("S5", "mousedown/move/up 三处均分流画线手势",
        all(x in js for x in ("if (_drawMode && _drawHandleDown(e))",
                              "if (_drawMode && _drawHandleMove(e))",
                              "if (_drawMode && _drawHandleUp(e))")))
    rec("S6", "Del/Backspace 删除选中且排除输入框",
        "e.key !== 'Delete' && e.key !== 'Backspace'" in js and
        "t.tagName === 'INPUT'" in js and "deleteSelectedDraw(); e.preventDefault();" in js)
    rec("S7", "画线手势 click 守卫吞掉尾巴 click",
        "if (_drawClickGuardArmed) { _drawClickGuardArmed = false; return; }" in js)
    rec("S8", "导出工具条入口供内联 onclick 调用（含「清空」的确认层）",
        all(x in js for x in ("window.toggleDrawToolbar", "window.setDrawMode",
                              "window.deleteSelectedDraw", "window.clearAllDraws",
                              "window.clearAllDrawsConfirm")))
    rec("S9", "画布事件注册齐全（down/move/up/leave）",
        all(x in js for x in ('canvas.addEventListener("mousedown", onMouseDown)',
                              'canvas.addEventListener("mousemove", onMouseMove)',
                              'canvas.addEventListener("mouseup", onMouseUp)',
                              'canvas.addEventListener("mouseleave", onMouseLeave)')))

    rec("S10", "工具条标题兼拖拽手柄（id + move 光标 + 防选中）",
        'id="draw-toolbar-handle"' in html and
        '.draw-toolbar-label' in css and 'cursor: move' in css and
        'user-select: none' in css and
        '_drawBindToolbarDrag' in js)
    rec("S11", "选择按钮为十字准星 SVG 图标（保留 id/onclick/aria-label）",
        'id="draw-tool-select"' in html and 'draw-tool-icon' in html and
        'draw-tool-icon svg' in css and 'aria-label="选择"' in html and
        'setDrawMode(\'select\')' in html and
        '<path d="M11 2h2v9h9v2h-9v9h-2v-9H2v-2h9V2z"' in html)

    rec("S12", "画线持久化：localStorage 键 + 5 处落盘钩子 + 启动恢复",
        "const DRAW_STORAGE_KEY = 'chan_draw_lines'" in js and
        "localStorage.setItem(DRAW_STORAGE_KEY" in js and
        js.count("_drawPersist();") >= 5 and
        "_drawRestore();   // 恢复上次重启前的画线" in js and
        js.index("function _drawRestore") > js.index("function _drawSerialize"))
    # 「显示设置」抽屉的图层复选框也写「线段」（2026-11-20 从顶栏 btn-seg 搬来），故 S14 必须限定在工具条片段内检查
    _bar_html = html[html.index('id="draw-toolbar"'):html.index('id="range-slider"')]
    # 本段片段：否定断言只对本段生效（别处用虚线不该让画线的断言变红）
    _draw_fn = fn_src(js, "drawDrawings")
    rec("S15", "倾斜线草稿为红色实线（拉动中与选中态一致）",
        "ctx.strokeStyle = '#ff5252'; ctx.lineWidth = 2; ctx.setLineDash([]);" in js and
        "// 绘制中的草稿线（红色实线，与选中态一致）" in js and
        "setLineDash([5, 4])" not in _draw_fn)
    rec("S16", "草稿线只有倾斜线一种（无 horizontal 死分支）",
        "_drawDraft && _drawDraft.key === _drawCurrentKey()" in _draw_fn and
        "d.type === 'horizontal'" not in _draw_fn)

    # 2026-12-10 用户口径：线型按钮由文字改成通达信画图同形的图标（细线 + 两端方块）。
    # 口径随之从「文案在」翻成「图标在 + 文案撤净」—— 只加不减的话，
    # 「图标与文字并存」这种半改形态会全绿。
    _h_ico = seg(_bar_html, 'id="draw-tool-horizontal"', "</button>")
    _s_ico = seg(_bar_html, 'id="draw-tool-segment"', "</button>")
    # 按钮内容必须只剩一枚 <svg>：切掉开标签后判首尾 + 无中文字符。
    # 只钉 '>水平线</button>' 这种原文形态抓不到「图标 + 文字并存」的半改（文字后面
    # 还可能带换行/空格），实测变异能全绿 —— 故改用「内容形态」判据。
    _h_in = _h_ico.split(">", 1)[1] if ">" in _h_ico else ""
    _s_in = _s_ico.split(">", 1)[1] if ">" in _s_ico else ""
    rec("S14", "工具条顺序：水平线在倾斜线左；两者为通达信同形图标（细线 + 两端方块）",
        _bar_html.index('id="draw-tool-horizontal"') < _bar_html.index('id="draw-tool-segment"') and
        _bar_html.count('class="draw-tool draw-tool-icon draw-tool-ico"') == 2 and
        _h_ico.count("<line") == 1 and _h_ico.count("<rect") == 2 and
        _s_ico.count("<line") == 1 and _s_ico.count("<rect") == 2 and
        'aria-label="水平线"' in _h_ico and 'aria-label="倾斜线"' in _s_ico and
        _h_in.strip().startswith("<svg") and _h_in.strip().endswith("</svg>") and
        _s_in.strip().startswith("<svg") and _s_in.strip().endswith("</svg>") and
        re.search(r"[\u4e00-\u9fff]", _h_in) is None and
        re.search(r"[\u4e00-\u9fff]", _s_in) is None and
        'title="倾斜线：按住拖动画斜线，画完自动回到选择"' in _bar_html and
        '.draw-tool-ico svg line' in css and 'stroke-width: 1.6' in css and
        '.draw-tool-ico.active svg line' in css and
        '>线段</button>' not in _bar_html)
    # 2026-12-10 用户口径：一排按钮的方框长宽要一致。判据落在 CSS 收口规则上 ——
    # 静态测试不渲染，所以钉「定死宽高 + 清内边距 + flex 居中」这三件事同时存在，
    # 少任何一条，各变体自己的 padding 就会重新把盒子撑成不同大小。
    rec("S35", "工具条按钮统一 30×30 方格（长宽一致、内边距清零、图标同 18px）",
        ".draw-toolbar .draw-tool {" in css and
        "width: 30px; height: 30px; padding: 0;" in css and
        "display: inline-flex; align-items: center; justify-content: center;" in css and
        ".draw-toolbar .draw-tool svg { width: 18px; height: 18px; }" in css)
    rec("S13", "持久化健壮性：反序列化脏数据校验 + id 续号",
        all(x in js for x in ("function _drawDeserialize", "catch(e) { return []; }",
                              "if (!Array.isArray(arr)) return [];",
                              "function _drawNextIdFrom", "return m + 1;")))

    # ── 工具条停靠（2026-11-23：右上角 + 避开「流逝时间」）──
    # 片段限定：app.css 里别处也有 left:50%（居中遮罩），全局搜会把那条误算进来
    _dock_css = css[css.index(".draw-toolbar {"):css.index(".draw-toolbar-label {")]
    _dock_fn = fn_src(js, "_drawToolbarDock")
    _dock_sync = fn_src(js, "_drawSyncToolbar")
    _dock_cd = fn_src(js, "drawCountdownBar")
    _bind_fn = fn_src(js, "_drawBindToolbarDrag")
    _arm_fn = fn_src(js, "_drawToolbarDragArmed")
    rec("S17", "工具条默认停靠右上角（顶端居中定位零残留）",
        "right: 6px" in _dock_css and
        "left: 50%" not in _dock_css and "translateX(-50%)" not in _dock_css)
    rec("S18", "停靠接线：打开前就位 + 倒计时两分支都回写 + 拖拽改 left 必须清 right",
        "_drawToolbarDock();" in _dock_sync and
        _dock_cd.count("_drawToolbarDock(area)") == 2 and
        _dock_fn.count("bar.style.right") == 2 and
        'bar.style.right = "auto";' in js and
        "_drawToolbarDragged = true;" in js)
    rec("S19", "拖过后不再自动停靠；避让只认上一帧真盒子（_countdownBounds）",
        "if (!bar || _drawToolbarDragged) return;" in _dock_fn and
        "hostW - cd.x + DRAW_TOOLBAR_DOCK_GAP" in _dock_fn and
        "cd.h - barH" in _dock_fn and
        "_calcCountdownState" not in _dock_fn)
    rec("S20", "双窗重建 #chart-container 后画线工具条归位（innerHTML='' 不丢节点）",
        js.count("innerHTML = ''") == 2 and
        'const keepDrawBar = document.getElementById("draw-toolbar");' in js and
        js.count("if (keepDrawBar) container.appendChild(keepDrawBar);") == 1 and
        js.count("if (keepDrawBar) container2.appendChild(keepDrawBar);") == 1)
    # 2026-11-23 评审⑴：单击手柄（按下即抬起）曾经在 mousedown 就置 _drawToolbarDragged，
    # 于是「点一下标题」= 自动停靠永久关闭直到刷新。落地必须推迟到越过阈值那一帧。
    _drag_down = _bind_fn[_bind_fn.index('addEventListener("mousedown"'):
                           _bind_fn.index('addEventListener("mousemove"')]
    _drag_move = _bind_fn[_bind_fn.index('addEventListener("mousemove"'):]
    rec("S21", "拖拽起手：mousedown 只记起手点，越过阈值才写样式/置「位置归用户」",
        "_drawToolbarDragged = true;" not in _drag_down and
        "bar.style" not in _drag_down and
        "_drawToolbarDragged = true;" in _drag_move and
        "_drawToolbarDragArmed(d, e.clientX, e.clientY)" in _drag_move and
        "DRAW_TOOLBAR_DRAG_MIN" in _arm_fn and
        "d.live = true;" in _drag_move)

    # ── 2026-12-07 画线交互两批：单发范式 + Ctrl 多选批量删除 ──
    _down_fn = fn_src(js, "_drawHandleDown")
    _up_fn = fn_src(js, "_drawHandleUp")
    _move_fn = fn_src(js, "_drawHandleMove")
    _cancel_fn = fn_src(js, "_drawCancelGesture")
    _del_fn = fn_src(js, "deleteSelectedDraw")
    rec("S22", "单发范式：水平线/倾斜线落定即回选择模式并同步工具条",
        "_drawMode = 'select';" in _down_fn and "_drawSyncToolbar();" in _down_fn and
        "_drawMode = 'select';" in _up_fn and "_drawSyncToolbar();" in _up_fn)
    rec("S23", "Shift 多选：toggle 语义 + 无主选中时升主选中 + 不启动拖动",
        "let _drawSelMulti = [];" in js and
        "if (hit && e.shiftKey) {" in _down_fn and
        "_drawSelMulti.pop() || null" in _down_fn and
        "else _drawSelected = hit;" in _down_fn and
        _down_fn.index("if (hit && e.shiftKey)") < _down_fn.index("_drawDrag = {"))
    rec("S24", "批量删除：主选中+多选一起删；点空白清整个选中集",
        "[_drawSelected].concat(_drawSelMulti)" in _del_fn and
        "_drawSelMulti = []; render();" in _down_fn)
    rec("S25", "多选拖动：items 全量快照 + 循环移动 + 落锚/取消整组生效",
        "items: items" in _down_fn and
        "for (let k = 0; k < d.items.length; k++)" in _move_fn and
        "for (let k = 0; k < items.length; k++) _drawReanchor(items[k].ln);" in _up_fn and
        "for (let k = 0; k < d.items.length; k++)" in _cancel_fn)

    # ── 2026-12-10 用户口径：标注四项从右键菜单搬进画线工具条 ──
    _bar2 = html[html.index('id="draw-toolbar"'):html.index('id="range-slider"')]
    _ctx_fn = fn_src(js, "onContextMenu")
    _ann_sel_seg = seg(_down_fn, "const annKey = _annKeyOf(annHit);",
                       "if (_drawMode === 'horizontal')")
    _dbl_seg = seg(js, 'canvas.addEventListener("dblclick"',
                   "// 2. 计算当前可见K线和参数")
    _a_pos = _bar2.find('id="draw-tool-annotation"')
    rec("S26", "标注工具 A：位于倾斜线之后/删除之前，字形样式不套图标规则",
        _a_pos > _bar2.find('id="draw-tool-segment"') and
        _a_pos < _bar2.find('id="draw-tool-delete"') and
        _a_pos > 0 and
        "setDrawMode('annotation')" in html and
        'aria-label="添加标注"' in html and '>A</button>' in _bar2 and
        # 2026-12-10 用户原文（鼠标悬停提示）
        'title="标注：点K线添加文字标注"' in _bar2 and
        '.draw-tool-a {' in css and 'draw-tool-icon draw-tool-a' not in html)
    rec("S27", "右键菜单撤净标注四项（节点与 onContextMenu 引用同去，视图类仍在）",
        all(x not in html for x in ('annotation-menu-add', 'annotation-menu-del-all',
                                    'annotation-menu-delete-one', 'annotation-menu-edit-one',
                                    'id="annotation-menu-divider"')) and
        all(x not in _ctx_fn for x in ('menuDeleteOne', 'menuEditOne', 'menuAdd', 'menuDelAll')) and
        'menuDivider.' not in _ctx_fn and
        'annotation-menu-tpsl' in html and 'annotation-menu-replay' in html)
    rec("S28", "「删除」同时覆盖画线与标注（一次删整个选中集）",
        "[_drawSelected].concat(_drawSelMulti)" in _del_fn and
        "_annPruneSelection()" in _del_fn and
        "_deleteAnnotations(annKeys)" in _del_fn and
        "deleteSelectedDraw(); e.preventDefault();" in js)
    # ── 2026-12-10 用户口径 ⑵⑶：「清空」收口画线+标注，两条 title 换成原文 ──
    _clear_fn = seg(js, "function clearAllDraws()", "window.clearAllDraws = clearAllDraws;")
    _clear_ui = seg(js, "function clearAllDrawsConfirm()",
                    "window.clearAllDrawsConfirm = clearAllDrawsConfirm;")
    _del_all_fn = seg(js, "function _deleteAllAnnotations()", "// 标注对话框键盘事件")
    rec("S33", "「清空」= 本页画线+标注一次清；无独立「清空标注」；两条 title 为原文",
        _clear_fn != "" and _clear_ui != "" and _del_all_fn != "" and
        "_deleteAllAnnotations();" in _clear_fn and
        "return l.key !== key;" in _clear_fn and
        "if (!hasLines && !hasAnn) return;" in _clear_ui and
        "clearAllDraws();" in _clear_ui and
        'action: "delete_all"' in _del_all_fn and
        "if (!annotations || !annotations.length) return;" in _del_all_fn and
        'id="draw-tool-clear-ann"' not in _bar2 and
        "annotationDeleteAllGlobal" not in _bar2 and
        # 只钉「绑定本身」下线：注释里留档旧函数名是有意义的考古线索，不该被判红
        "window.annotationDeleteAllGlobal =" not in js and
        'id="draw-tool-clear" onclick="clearAllDrawsConfirm()" '
        'title="清空当前页面所有画线/标注"' in _bar2 and
        'title="标注：点K线添加文字标注"' in _bar2)
    rec("S29", "标注选中范式与画线同款：键身份 + Shift toggle + 主选中退位 + 走自己的拖动通道",
        "let _annSelKey = null;" in js and "let _annSelMulti = [];" in js and
        "_annSelKey = _annSelMulti.pop() || null" in _down_fn and
        "else if (_annSelKey) _annSelMulti.push(annKey);" in _down_fn and
        "else _annSelKey = annKey;" in _down_fn and
        "_drawDrag = {" not in _ann_sel_seg and
        "_annDrag = _annDragBegin(pos, g);" in _ann_sel_seg and
        "function _annPruneSelection" in js and "_annIsSelected(_annKeyOf(ann))" in js)
    _ann_mode_pos = _down_fn.find("if (_drawMode === 'annotation')")
    rec("S30", "A 模式落点：排在命中判定之前；按 K 线日期落点；落定回选择并开弹窗",
        _ann_mode_pos >= 0 and
        _ann_mode_pos < _down_fn.find("const hit = drawHitTest(") and
        "_klineDateAt(pos.x, g.area, g.barStep, g.subPixelOffset)" in _down_fn and
        "window.annotationAdd();" in _down_fn and
        'annotation: "draw-tool-annotation"' in js)
    rec("S31", "双击标注改文字：只在工具条开着时接管，且在「手选进入段」之前",
        "1.5 工具条开着且双击落在标注框上" in _dbl_seg and
        "if (_drawMode) {" in _dbl_seg and
        "_annHitTest(clickX, clickY, _drawGeom)" in _dbl_seg and
        "window.annotationEditAnnotation();" in _dbl_seg)
    _hit_seg = seg(_down_fn, "if (hit) {", "const selLines = ")
    _shift_seg = seg(_down_fn, "if (hit && e.shiftKey) {", "if (hit) {")
    rec("S34", "评审 P3-1：普通点击命中画线一律清标注选中集；Shift 分支不动",
        _hit_seg != "" and _shift_seg != "" and
        "_annSelKey = null; _annSelMulti = [];" in _hit_seg and
        _hit_seg.index("_annSelKey = null;") < _hit_seg.index("if (hit !== _drawSelected") and
        "_annSelKey" not in _shift_seg and
        # Shift 分支必须仍在 hit 分支之前（顺序反了就会把组合删除能力吃掉）
        _down_fn.index("if (hit && e.shiftKey) {") < _down_fn.index("if (hit) {"))

    _ann_shift_seg = seg(_ann_sel_seg, "if (e.shiftKey) {", "} else {")
    rec("S36", "标注可拖动（⑧）：按下即起手 + 独立通道 + 落定走 update 一次原子改写",
        "let _annDrag = null;" in js and
        all(("function " + fn) in js for fn in ("_annVisualY", "_annDateIdx", "_annRebindSel",
                                                "_annDragBegin", "_annDragMove", "_annCommitMoves")) and
        # 按下：焦点转到标注组（画线选中集让位），随后起手拖动
        "_drawSelected = null; _drawSelMulti = [];" in _ann_sel_seg and
        # Shift 分支只 toggle，绝不起拖动（与画线同一语义）
        _ann_shift_seg != "" and "_annDrag" not in _ann_shift_seg and
        # 移动通道优先于画线通道；落定按「位移是否真的改了身份/位置」决定是否发请求
        "if (_annDrag) return _annDragMove(pos);" in _move_fn and
        "if (_annDrag) {" in _up_fn and "_annCommitMoves(moved)" in _up_fn and
        "it.ann.y_offset !== it.yRaw0" in _up_fn and
        # 取消回滚：位置 + 选中键（键由 date 拼成，不跟着回滚就是悬空键）
        "const a = _annDrag;" in _cancel_fn and
        "a.items[k].ann.date = a.items[k].date0;" in _cancel_fn and
        "_annRebindSel(a.items, a.primaryKey0);" in _cancel_fn and
        # 落盘：一条 update 带新身份，不新增 delete/add 两步
        'action: "update"' in js and "new_date: it.ann.date" in js)
    _bc_ok, _bc_note = True, ""
    if os.path.exists(APP_CHART) and os.path.exists(APP_DATA):
        _chart_src, _data_src = read(APP_CHART), read(APP_DATA)
        _bc_ok = ('new_date = body.get("new_date") or date_str' in _chart_src and
                  "app_data.update_annotation(" in _chart_src and
                  "def update_annotation(" in _data_src and
                  "anns[src][\"date\"] = new_date" in _data_src and
                  "with self._user_store_lock:" in _data_src)
    else:
        _bc_note = "（无 App/：后端两项跳过）"
    rec("S37", "落盘单点：update 带 new_date → AppData.update_annotation 单锁一次改写"
        + _bc_note, _bc_ok)

    try:
        _order_src = fn_src(js, "_annMoveOrder")
        _commit_src = fn_src(js, "_annCommitMoves")
    except AssertionError:
        _order_src = _commit_src = ""
    rec("S38", "整组平移的提交顺序：按位移方向先腾空落点 + 逐条串行（并行会间歇丢条）",
        # 排序函数存在，且被落盘入口消费（局部名 posts 在别处也有，故按函数体判）
        "_annMoveOrder(items).reduce(" in _commit_src and
        "Promise.all(" not in _commit_src and
        "list.sort(function(a, b) {" in _order_src and
        "if (!dir) return list;" in _order_src and
        "a.date0 < b.date0 ? dir" in _order_src)

    # S39：改文字路径（改名撞车）与拖动路径必须同口径 —— 后端把两条并成一条（有损）
    # 时，前端要读 merged 给提示、并回读后端真值。原先只 filter+push 自拼状态：
    # 画面出现两条同名标注（后端 1 条），且没有任何提示。
    try:
        _upd_src = fn_src(js, "updateAnnotationOnServer")
    except AssertionError:
        _upd_src = ""
    rec("S39", "改文字路径接 merged 提示 + 回读后端（不再 filter+push 自拼状态）",
        _upd_src != "" and
        "data.merged" in _upd_src and
        "loadAnnotations()" in _upd_src and
        "annotations.push(" not in _upd_src and
        "annotations = annotations.filter(" not in _upd_src)

    # S40：清空标注（delete_all）失败面。成功分支之外必须先提示再回读 —— 否则本地点过
    # 「确定」却看着标注没动，本地与后端静默分叉（回读失败会保留本地后，这条更可达）。
    try:
        _delall_src = fn_src(js, "_deleteAllAnnotations")
    except AssertionError:
        _delall_src = ""
    rec("S40", "清空标注 ok=false：提示 + 回读对齐（不再只在成功分支做事）",
        _delall_src != "" and
        "showAlert(" in _delall_src and
        "loadAnnotations()" in _delall_src)

    # 后端三项只在仓库树内必验（交付包只带改动的 Frontend/ + Test/，不含 FrontAPI.py）
    _api_ok, _api_note = True, ""
    if os.path.exists(FRONTAPI):
        _api_src = read(FRONTAPI)
        _api_ok = all(x in _api_src for x in ('/api/stocks/{code}/save/annotation',
                                             '/api/stocks/{code}/read/annotation',
                                             '/api/stocks/scan/annotation'))
    else:
        _api_note = "（无 FrontAPI.py：后端三项跳过）"
    rec("S32", "标注链路零改动（需求⑶）：同一套 action + 同一读/写/扫描入口 + 同一 y_offset"
        + _api_note,
        all(x in js for x in ('action: "add"', 'action: "update"', 'action: "delete"',
                              'action: "delete_all"')) and
        '"/read/annotation?freq="' in js and '"/save/annotation"' in js and
        '"/api/stocks/scan/annotation"' in js and
        "y_offset: yOffset || 0" in js and _api_ok)


# ══════════════════ node 行为断言 ══════════════════
FNS = ["_drawCurrentKey", "_drawVisibleLines", "buildGlobalDateMap", "globalIdxToX",
       "_drawPruneSelection", "_drawDateMap", "_drawAnchorGx", "_drawMaterialize",
       "_drawReanchor", "drawGlobalIdxToX", "drawXToGlobalIdx",
       "drawPointSegDist", "drawHitTest", "drawDrawings", "_drawMousePos",
       "_drawHandleDown", "_drawHandleMove", "_drawHandleUp", "_drawCancelGesture",
       "deleteSelectedDraw", "clearAllDraws", "clearAllDrawsConfirm",
       "_drawToolbarPos", "_drawToolbarDock",
       "_drawBindToolbarDrag", "_drawToolbarDragArmed",
       "getAnnotationLayout", "_annKeyOf", "_annByKey", "_annIsSelected",
       "_annPruneSelection", "_annHitTest", "_annVisualY", "_annDateIdx",
       "_annRebindSel", "_annDragBegin", "_annDragMove", "_annMoveOrder", "_klineDateAt",
       "_drawSerialize", "_drawDeserialize", "_drawNextIdFrom", "priceToY", "yToPrice",
       # 标注落盘/回读两条异步链（fetch 用同步 thenable 桩，见 PREAMBLE）
       "loadAnnotations", "updateAnnotationOnServer", "saveAnnotationToServer"]

PREAMBLE = r"""
let _drawLines=[], _drawMode=null, _drawSelected=null, _drawSelMulti=[], _drawDraft=null, _drawDrag=null;
let _annDrag=null;   // 标注拖动通道（与画线的 _drawDrag 互不干扰）
// 标注侧状态（真实声明在 app.js 的 [STATE] 区，这里只补桩让抽出的函数跑得起来）
let annotations=[], _annSelKey=null, _annSelMulti=[], _annotationClickTarget=null;
let _annLoadedKey=null;   // 上次成功回读的 "symbol|freq"（loadAnnotations 失败分支的依据）
let _annotationTargetDate='', _annotationTargetY=0, _annotationTargetX=0;
let viewOffset=0, viewCount=5;
let _drawGeom=null, _drawClickGuardArmed=false, _drawNextId=1, _drawDateMapCache=null;
const DRAW_HIT_PX=6, DRAW_MIN_PX=4;
let chartData=null, currentFreq='5m', _logScale=false, _isMirrorMode=false;
const renderCalls=[]; function render(){ renderCalls.push(1); }
// _drawSyncToolbar 桩：真函数走 DOM（桩 DOM 只有 draw-toolbar，btn-draw 等全 null），
// 行为断言只关心「画完一条确实同步过工具条」，调用记录足够；接线由静态 S8/S18 覆盖。
const _syncCalls=[]; function _drawSyncToolbar(){ _syncCalls.push(_drawMode); }
// 持久化写入桩：抽取的真实函数（_drawHandleDown/Up、deleteSelectedDraw、
// clearAllDraws）会调 _drawPersist；落盘行为由静态 S12 钩子断言覆盖，这里只吞调用。
const persistCalls=[]; function _drawPersist(){ persistCalls.push(1); }
const canvas={ getBoundingClientRect(){ return {left:0,top:0}; } };
const _stroke=[];
const ctx={ save(){},restore(){},beginPath(){},rect(){},clip(){},setLineDash(){},
  moveTo(x,y){ this._m=[x,y]; }, lineTo(x,y){ _stroke.push([this._m[0],this._m[1],x,y]); },
  stroke(){}, arc(){}, fill(){}, fillStyle:'',strokeStyle:'',lineWidth:1,
  // getAnnotationLayout 用到的两个画布能力（宽度 = 字数×7，几何可手算）
  measureText(t){ return { width:String(t).length*7 }; },
  fillText(){}, strokeRect(){}, set font(v){}, get font(){ return ''; },
  textAlign:'', textBaseline:'', shadowColor:'', shadowBlur:0 };
const AREA={x:0,y:0,w:800,h:400}, PR={min:3000,max:4000};
function G(globalStart,subPx){ return {area:AREA,priceRange:PR,barStep:80,subPixelOffset:(subPx||0),globalStart:globalStart||0}; }
function mkChart(sym,klines){ return {meta:{symbol:sym||'IF2606',freq:'5m'},klines:klines||[]}; }
// 造 klines：日期锚点只关心 date（下标 = 数组下标，换窗口时整体平移）
function mkDates(from,n){ const a=[];
  for(let i=0;i<n;i++){ a.push({date:'d'+String(from+i).padStart(3,'0')}); } return a; }
function reset(){ _drawLines=[]; _drawMode='segment'; _drawSelected=null; _drawSelMulti=[]; _drawDraft=null;
  _drawDrag=null; _annDrag=null; _drawGeom=G(0); _drawClickGuardArmed=false; _drawNextId=1;
  _drawDateMapCache=null; persistCalls.length=0;
  annotations=[]; _annSelKey=null; _annSelMulti=[]; _annotationClickTarget=null;
  _annotationTargetDate=''; _annotationTargetY=0; viewOffset=0;
  annAddCalls.length=0; annEditCalls.length=0; annDeleted.length=0; annMoves.length=0;
  _clearAnnCalls=0; confirmCalls.length=0; _confirmAnswer=true;
  _annLoadedKey=null; alerts.length=0; fetchCalls.length=0; _fetchPlan.length=0;
  chartData=mkChart(); currentFreq='5m'; renderCalls.length=0; _stroke.length=0; _syncCalls.length=0; }
const ev=(x,y,btn)=>({clientX:x,clientY:y,button:btn===undefined?0:btn,preventDefault(){}});
const res=[];
function check(no,actual,expected){
  res.push({no:no, ok:JSON.stringify(actual)===JSON.stringify(expected),
            got:actual===undefined?null:actual, want:expected===undefined?null:expected});
}
function near(a,b,eps){ return Math.abs(a-b)<=(eps||1e-6); }
function arrNear(a,b,eps){ return a.length===b.length && a.every((v,i)=>near(v,b[i],eps)); }
// ── 工具条停靠桩：style 用 Proxy 记写入次数（验「只在变化时写」）、
//    容器宽可变（验「右偏移与窗口宽无关」）。DRAW_TOOLBAR_DOCK_* 由抽取脚本
//    从 app.js 正则取真值注入，这里不写死，避免两份默认值各说各话。
let _dockWrites = 0;
const _dockStyle = new Proxy({}, {
  set(t, k, v) { _dockWrites++; t[k] = v; return true; },
  get(t, k) { return t[k]; }
});
const _dockHost = { clientWidth: 1500 };
// 拖拽起手要量 bar 的视觉矩形（B43 用 _barRect 摆一个「已停靠在右上角」的位置）
const _barRect = { left: 900, top: 6, w: 216, h: 33 };
// offsetHeight 给真机工具条高度（真机 ~33px）；隐藏态量到 0 的分支由 B39f 单独覆盖
const _dockBar = { style: _dockStyle, parentNode: _dockHost, offsetHeight: 33,
  getBoundingClientRect() { return { left: _barRect.left, top: _barRect.top,
                                     width: _barRect.w, height: _barRect.h }; } };
// ── DOM 桩（B43 用真源码驱动「单击 / 真拖」两条路径，不重写一遍判定逻辑）──
const _handleEl = { _h: [], addEventListener(k, f) { this._h.push(f); } };
const _chartContainer = { clientWidth: 1200, clientHeight: 700,
  getBoundingClientRect() { return { left: 0, top: 0 }; } };
const _docHandlers = {};
const document = {
  getElementById(id) {
    if (id === "draw-toolbar") return _dockBar;
    if (id === "draw-toolbar-handle") return _handleEl;
    if (id === "chart-container") return _chartContainer;
    return null;
  },
  addEventListener(k, f) { (_docHandlers[k] = _docHandlers[k] || []).push(f); }
};
const _winHandlers = {};
const window = { addEventListener(k, f) { (_winHandlers[k] = _winHandlers[k] || []).push(f); } };
// 标注弹窗 / 后端批量删：真实实现走 DOM 与 fetch，这里只记调用（接线由 S30/S31/S28 静态覆盖）
const annAddCalls=[], annEditCalls=[], annDeleted=[];
window.annotationAdd = function(){ annAddCalls.push(_annotationTargetDate + '@' + _annotationTargetY); };
window.annotationEditAnnotation = function(){
  annEditCalls.push(_annotationClickTarget ? (_annotationClickTarget.date + '|' + _annotationClickTarget.text) : null);
};
function _deleteAnnotations(keys){ annDeleted.push(keys.slice()); }
// 标注位置落盘：真实现走 fetch + 回读后端真值，行为段只记「谁被提交了」
//（请求体与 action/new_date 由静态 S36/S37 覆盖）
const annMoves=[];
function _annCommitMoves(items){
  annMoves.push(items.map(function(it){ return [_annKeyOf(it.ann), it.ann.date, it.ann.y_offset]; }));
}
// 清空标注（服务端 delete_all）：真实现走 fetch，这里只记调用 —— 请求体与
// 「annotations 空集不发请求」由静态 S32/S33 覆盖，行为段只验「清空确实连标注一起收」
let _clearAnnCalls=0;
function _deleteAllAnnotations(){ _clearAnnCalls++; }
// 「清空」确认框桩：返回同步 thenable（真 showConfirm 返回 Promise）——
// clearAllDrawsConfirm 的回调因此同步执行，行为断言不必等微任务。
const confirmCalls=[]; let _confirmAnswer=true;
function showConfirm(msg){ confirmCalls.push(msg); return { then(cb){ cb(_confirmAnswer); } }; }
// 提示框桩：标注保存 / 回读的失败与合并提示都落这里，行为段按条数+文案断言
const alerts=[]; function showAlert(msg){ alerts.push(String(msg)); }
// fetch 桩：同步 thenable（与 showConfirm 同法）—— 场景是同步脚本，不引入 async。
// _mkThenable 复刻 Promise 的两条语义：onFulfilled 的返回值若仍是 thenable 就继续
// 交给下一个 then（`fetch().then(r=>r.json()).then(cb)` 靠这条才能到 cb）；
// 失败沿链向后传递，只在 catch 处消费。
// _fetchPlan 为按序消费的计划表，每项 {kind:'ok'|'reject', body}：
//   ok     ⇒ resp.json() 的 then 同步拿到 body
//   reject ⇒ 整条链跳过 then，错误直接落到 .catch（模拟断网 / 非 JSON）
const fetchCalls=[]; let _fetchPlan=[];
function _mkThenable(value, fail){
  return {
    then(onFul){
      if (fail) return _mkThenable(null, fail);
      let r;
      try { r = onFul ? onFul(value) : value; } catch (e) { return _mkThenable(null, e); }
      return (r && typeof r.then === 'function') ? r : _mkThenable(r, null);
    },
    catch(onErr){ if (fail && onErr) onErr(fail); return _mkThenable(null, null); }
  };
}
function fetch(url, opts){
  fetchCalls.push({url:String(url), opts:opts||null});
  const plan = _fetchPlan.length ? _fetchPlan.shift() : {kind:'ok', body:{annotations:[]}};
  if (plan.kind === 'reject') return _mkThenable(null, new Error('fetch 桩：网络失败'));
  return _mkThenable({ json: function(){ return _mkThenable(plan.body, null); } }, null);
}
// 可视 K 线（真机口径见 getVisibleKlines：slice(start, start+viewCount+2)）
function getVisibleKlines(){
  if (!chartData || !chartData.klines) return [];
  const total = chartData.klines.length;
  let start = Math.max(0, Math.floor(viewOffset));
  if (total > 0 && start >= total) start = Math.max(0, total - viewCount);
  return chartData.klines.slice(start, start + viewCount + 2);
}
let _drawToolbarDragged = false;
let _drawToolbarDrag = null;
let _countdownBounds = null;
// 绘图区宽度跟着容器宽走（真机：w = clientWidth − PADDING.left/right − rightGap(55)）；
// 写死 1413 会让「右偏移与窗口宽无关」那条断言假红/假绿
function getChartArea() { return { x: 10, y: 20, w: _dockHost.clientWidth - 87, h: 700 }; }
"""

SCENARIOS = r"""
// ── B1 坐标换算互为逆运算 ──
reset();
let g=G(0), gxList=[0,2.5,7,19.75];
let round=gxList.map(gx=>drawXToGlobalIdx(drawGlobalIdxToX(gx,g),g));
check('B1',arrNear(round,gxList),true);
// 视口右移（globalStart=5）后换算仍自洽
g=G(5); round=gxList.map(gx=>drawXToGlobalIdx(drawGlobalIdxToX(gx,g),g));
check('B1b',arrNear(round,gxList),true);
// 非零 subPixelOffset：钉住逆运算里的 + 号（符号写反必红）
g=G(3,17.5); round=gxList.map(gx=>drawXToGlobalIdx(drawGlobalIdxToX(gx,g),g));
check('B1c',arrNear(round,gxList),true);

// ── B2 点到线段距离 ──
check('B2a',near(drawPointSegDist(10,5,0,0,20,0),5),true);
check('B2b',near(drawPointSegDist(-3,0,0,0,20,0),3),true);
check('B2c',near(drawPointSegDist(10,0,5,5,5,5),Math.sqrt(50)),true);

// ── B3 命中测试：水平线 / 线段 / 未命中 / 分图隔离 ──
reset();
_drawLines.push({id:1,key:'IF2606|5m',type:'horizontal',py:3500}); // y=200
check('B3a',!!drawHitTest(400,200,G(0)),true);
check('B3b',drawHitTest(400,260,G(0)),null);
_drawLines.push({id:2,key:'IF2606|5m',type:'segment',gx0:2,py0:3500,gx1:6,py1:3600});
// gx2→x200,y200 ; gx6→x520,y160 ; 中点≈(360,180)
check('B3c',(drawHitTest(360,180,G(0))||{}).id,2);
// 换图（当前 key 不匹配）→ 任何线都不命中
chartData=mkChart('rb'); currentFreq='d';
check('B3d',drawHitTest(400,200,G(0)),null);
chartData=mkChart('IF2606'); currentFreq='5m';

// ── B4 水平线单击生成 ──
reset(); _drawMode='horizontal';
let ok= _drawHandleDown(ev(400,200));
check('B4a',ok,true);
check('B4b',_drawLines.length,1);
check('B4c',_drawLines[0].type,'horizontal');
check('B4d',near(_drawLines[0].py,3500,1e-6),true);
check('B4e',_drawClickGuardArmed,true);

// ── B5 线段 Down→Move→Up 落定 ──
reset(); _drawMode='segment';
_drawHandleDown(ev(200,200));       // gx=2,py=3500
_drawHandleMove(ev(520,160));       // gx=6,py=3600
check('B5a',!!_drawDraft,true);
_drawHandleUp(ev(520,160));
check('B5b',_drawLines.length,1);
let seg=_drawLines[0];
check('B5c',seg.type,'segment');
check('B5d',near(seg.gx0,2,1e-6)&&near(seg.gx1,6,1e-6),true);
check('B5e',near(seg.py0,3500,1e-4)&&near(seg.py1,3600,1e-4),true);

// ── B6 短草稿丢弃 ──
reset(); _drawMode='segment';
_drawHandleDown(ev(200,200));
_drawHandleMove(ev(201,200));       // 1px < DRAW_MIN_PX
_drawHandleUp(ev(201,200));
check('B6',_drawLines.length,0);

// ── B7 选中整体拖动 ──
reset();
_drawLines.push({id:1,key:'IF2606|5m',type:'segment',gx0:2,py0:3500,gx1:6,py1:3600});
_drawMode='select';
_drawHandleDown(ev(360,180));        // 命中线段中点
check('B7a',!!_drawDrag,true);
_drawHandleMove(ev(440,180));        // x+80 => gx+1
_drawHandleUp(ev(440,180));
let moved=_drawLines[0];
check('B7b',near(moved.gx0,3,1e-6)&&near(moved.gx1,7,1e-6),true);
check('B7c',near(moved.py0,3500,1e-4)&&near(moved.py1,3600,1e-4),true);
// 水平线拖动只改价
reset(); _drawLines.push({id:2,key:'IF2606|5m',type:'horizontal',py:3500});
_drawMode='select'; _drawHandleDown(ev(400,200));
_drawHandleMove(ev(400,160));        // y-40 => 价 +100
_drawHandleUp(ev(400,160));
check('B7d',near(_drawLines[0].py,3600,1e-2),true);

// ── B8 删除 / 按图清空 ──
reset();
_drawLines.push({id:1,key:'IF2606|5m',type:'horizontal',py:3500});
_drawLines.push({id:2,key:'rb|d',type:'horizontal',py:3400});
_drawSelected=_drawLines[0];
deleteSelectedDraw();
check('B8a',_drawLines.length,1);
check('B8b',_drawLines[0].key,'rb|d');
clearAllDraws(); // 清当前图 IF2606|5m —— 已无该图线，rb|d 应保留
check('B8c',_drawLines.length,1);
check('B8d',_drawLines[0].key,'rb|d');

// ── B9 数据坐标锚定：视口右移后同一 gx 仍指同一 K 线 ──
reset();
let g0=G(0), g5=G(5);
let gxAnchor=10;
let x0=drawGlobalIdxToX(gxAnchor,g0);   // 视口起点0时屏幕X
// 视口右移5根后，同一 globalIdx 的屏幕X应左移 5*barStep=400
check('B9a',near(drawGlobalIdxToX(gxAnchor,g5),x0-400,1e-6),true);
check('B9b',near(drawXToGlobalIdx(x0,g0),gxAnchor,1e-6),true);

// ── B10 绘制真的产出线段（非空断言，防静默空壳）──
reset();
_drawLines.push({id:1,key:'IF2606|5m',type:'segment',gx0:2,py0:3500,gx1:6,py1:3600});
drawDrawings(AREA,PR,80,0);
check('B10',_stroke.length>=1,true);

// ── B11 select 点空白交回默认手势 ──
reset(); _drawMode='select';
check('B11',_drawHandleDown(ev(10,380)),false);

// ── B12 拖动/绘制武装 click 守卫 ──
reset(); _drawMode='horizontal'; _drawClickGuardArmed=false;
_drawHandleDown(ev(400,200));
check('B12',_drawClickGuardArmed,true);

// ── B13-B18 工具条拖拽纯几何（含右/下边界钳制）──
// 容器 800x400，工具条 200x30 ⇒ 可移动范围 x∈[0,600] y∈[0,370]
check('B13',JSON.stringify(_drawToolbarPos(100,50,110,60,210,160,800,400,200,30)),
      JSON.stringify({x:200,y:150}));
check('B14',JSON.stringify(_drawToolbarPos(100,50,110,60,0,0,800,400,200,30)),
      JSON.stringify({x:0,y:0}));                // 左上越界（nx=-10,ny=-10）钳到 0
check('B15',JSON.stringify(_drawToolbarPos(100,50,110,60,2000,2000,800,400,200,30)),
      JSON.stringify({x:600,y:370}));             // 右下越界钳到 cw-bw / ch-bh
check('B16',_drawToolbarPos(100,50,110,60,110,60,800,400,200,30).x,100); // 原地不动
check('B17',_drawToolbarPos(100,50,110,60,610,360,800,400,200,30).x,600);
check('B18',_drawToolbarPos(100,50,110,60,610,360,800,400,200,30).y,350); // y未触底不钳

// ── B19-B27 画线持久化：序列化 / 脏数据 / id 续号 ──
const two=[{id:1,key:'IF2606|5m',type:'horizontal',py:3500},
           {id:3,key:'IF2606|5m',type:'segment',gx0:2,py0:3,gx1:6,py1:9}];
check('B19',_drawSerialize(two),JSON.stringify(two));          // 往返稳定
check('B20',JSON.stringify(_drawDeserialize(JSON.stringify(two))),JSON.stringify(two));
check('B21',_drawDeserialize('not-json').length,0);            // 坏 JSON 不崩
check('B22',_drawDeserialize('{}').length,0);                  // 非数组不崩
check('B23',_drawDeserialize('null').length,0);                // null 不崩
check('B24',_drawDeserialize('').length,0);                    // 空串
const dirty=JSON.stringify([null, 42, {key:'x'}, {key:'k',type:'horizontal',py:'abc'},
  {key:'k',type:'horizontal',py:1}, {key:'k',type:'segment',gx0:1,py0:2,gx1:3,py1:4},
  {key:'k',type:'bogus',py:5},
  // 未知 type + 完整数值：数值校验兜不住它，type 白名单是唯一防线（去掉必红）
  {key:'k',type:'bogus',gx0:1,py0:2,gx1:3,py1:4},
  // null 会被 Number() 转成 0，num() 的 null 拦截是唯一防线（去掉必红）
  {key:'k',type:'horizontal',py:null},
  // 非 number（false/''/[]）同理：类型守卫是唯一防线（去掉必红）
  {key:'k',type:'horizontal',py:false}]);
check('B25',_drawDeserialize(dirty).length,2);                // 只留 2 条合法线
check('B26',_drawNextIdFrom(_drawDeserialize(JSON.stringify(two))),4); // 续号 max(1,3)+1
check('B27',_drawNextIdFrom([]),1);                           // 空则 1

// ── B28 跨图残留选中不得误删（切标的/周期后 Del 只作废选中）──
reset();
_drawLines.push({id:1,key:'IF2606|5m',type:'horizontal',py:3500});
_drawSelected=_drawLines[0];
chartData=mkChart('rb'); currentFreq='d';      // 切图：选中仍指向上一张图
deleteSelectedDraw();
check('B28a',_drawLines.length,1);             // 看不见的线没被删
check('B28b',_drawSelected,null);              // 选中已作废
chartData=mkChart('IF2606'); currentFreq='5m'; _drawMode='select';
check('B28c',_drawHandleDown(ev(400,200)),true);  // 回原图仍点得中（线还在原位）
check('B28d',_drawLines.length,1);

// ── B29 日期锚点：换数据窗口（下标整体平移）后线跟着 K 线走 ──
reset();
chartData=mkChart('IF2606',mkDates(0,200));    // d000..d199
_drawGeom=G(100);                              // 视口从 d100 起 ⇒ 屏内可见 d100..
_drawMode='segment';
_drawHandleDown(ev(200,200));                  // gx=102
_drawHandleMove(ev(520,160));                  // gx=106
_drawHandleUp(ev(520,160));
let segD=_drawLines[0];
check('B29a',segD.gx0,102);
check('B29b',segD.t0,'d102');
check('B29c',segD.t1,'d106');
// 重取数：只剩最后 100 根（d100..d199），d102 的下标由 102 变成 2
chartData=mkChart('IF2606',mkDates(100,100));
check('B29d',_drawAnchorGx(segD,0),2);
check('B29e',_drawAnchorGx(segD,1),6);
check('B29f',drawGlobalIdxToX(_drawAnchorGx(segD,0),G(0)),200);  // 画在 2 号 K 线上
// 该日期已不在窗口内 ⇒ 退回落线时的下标（不丢线、不崩）
chartData=mkChart('IF2606',mkDates(0,100));
check('B29g',_drawAnchorGx(segD,0),102);
// 空 klines（早期/加载中）⇒ 同样退回下标
chartData=mkChart('IF2606');
check('B29h',_drawAnchorGx(segD,1),106);

// ── B30 手势只在主绘图区内接管（底部 chip / 右轴不被吞）──
reset(); _drawMode='horizontal';
check('B30a',_drawHandleDown(ev(400,420)),false);   // 主图下沿之外（底部指标带）
check('B30b',_drawLines.length,0);                  // 不再生成看不见的线
check('B30c',_drawClickGuardArmed,false);           // 没武装守卫 ⇒ chip 的 click 不被吞
_drawMode='segment';
check('B30d',_drawHandleDown(ev(850,200)),false);   // 右轴之外
check('B30e',_drawDraft,null);

// ── B31 几何同源：drawGlobalIdxToX 与生产 globalIdxToX 逐值相等 ──
let geoBad=0, geoCases=0;
[0,1,5,37,500].forEach(gs=>[0,0.5,17.5,79.9].forEach(sp=>[8,24.37,80].forEach(bs=>{
  const gg={area:{x:13,y:0,w:800,h:400},priceRange:PR,barStep:bs,
            subPixelOffset:sp,globalStart:gs};
  [0,2.5,7,19.75,gs+3].forEach(gx=>{
    geoCases++;
    if(!near(drawGlobalIdxToX(gx,gg), globalIdxToX(gx,gs,13,bs,sp), 1e-12)) geoBad++;
  });
})));
check('B31',[geoCases,geoBad],[300,0]);

// ── B37 极性钉死：subPixelOffset 在 X 公式里是「减」──
//    B31 验的是委托关系（恒等式），把正向 drawGlobalIdxToX 与逆向
//    drawXToGlobalIdx 的 subPixelOffset 符号「成对对调」后，两边仍自洽：
//    B1 互逆组绿、B31 绿、整棵树 97 项全绿 —— 全图（K 线+画线）一起平移，
//    相对关系不变，所以画线工具本身没坏，但公式极性没人守。
//    这里用绝对像素值把极性钉住，让这类"两侧同时翻"的自洽变异无法蒙混。
check('B37a', near(globalIdxToX(3, 0, 100, 80, 1.5), 378.5, 1e-9), true);
check('B37b', near(drawGlobalIdxToX(3, {area:{x:100,y:0,w:800,h:400}, priceRange:PR,
        barStep:80, subPixelOffset:1.5, globalStart:0}), 378.5, 1e-9), true);
check('B37c', near(globalIdxToX(103, 100, 13, 24.37, 79.9), 18.395, 1e-9), true);

// ── B32 拖动中被取消（移出画布）⇒ 回滚到按下时快照且不落盘 ──
reset();
_drawLines.push({id:1,key:'IF2606|5m',type:'segment',gx0:2,py0:3500,gx1:6,py1:3600});
_drawMode='select';
_drawHandleDown(ev(360,180));
_drawHandleMove(ev(440,180));       // 就地改成 gx 3..7
_drawCancelGesture();
let back=_drawLines[0];
check('B32a',near(back.gx0,2,1e-6)&&near(back.gx1,6,1e-6),true);
check('B32b',near(back.py0,3500,1e-4)&&near(back.py1,3600,1e-4),true);
check('B32c',persistCalls.length,0);   // 取消 = 本次拖动作废，不落盘
check('B32d',_drawDrag,null);

// ── B33 select 点空白：清选中并立刻重绘（不留残影）──
reset();
_drawLines.push({id:1,key:'IF2606|5m',type:'segment',gx0:2,py0:3500,gx1:6,py1:3600});
_drawMode='select'; _drawSelected=_drawLines[0]; renderCalls.length=0;
check('B33a',_drawHandleDown(ev(10,380)),false);
check('B33b',_drawSelected,null);
check('B33c',renderCalls.length,1);

// ── B34 水平线只锚价格（与窗口无关，不挂日期）──
reset(); chartData=mkChart('IF2606',mkDates(0,50));
_drawMode='horizontal'; _drawHandleDown(ev(400,200));
check('B34a',_drawLines[0].t0===undefined,true);
check('B34b',near(_drawLines[0].py,3500,1e-6),true);

// ── B35 拖动定稿后重写日期锚点（否则换窗口会跳回原位）──
reset(); chartData=mkChart('IF2606',mkDates(0,50));
_drawLines.push({id:1,key:'IF2606|5m',type:'segment',gx0:2,py0:3500,gx1:6,py1:3600,
                 t0:'d002',t1:'d006'});
_drawMode='select';
_drawHandleDown(ev(360,180));
_drawHandleMove(ev(440,180));       // +1 根
_drawHandleUp(ev(440,180));
check('B35a',_drawLines[0].t0,'d003');
check('B35b',_drawLines[0].t1,'d007');

// ── B36 拖动起点用「解析后的下标」：存着旧 gx、日期有效时也不许跳 ──
reset(); chartData=mkChart('IF2606',mkDates(100,100));   // d100..d199
_drawLines.push({id:1,key:'IF2606|5m',type:'segment',gx0:102,py0:3500,gx1:106,py1:3600,
                 t0:'d102',t1:'d106'});
_drawMode='select';
check('B36a',_drawHandleDown(ev(360,180)),true);   // 按解析后的位置(2..6)命中的
check('B36b',_drawDrag&&_drawDrag.ln.gx0,2);        // 按下即兑现成当前下标
_drawHandleUp(ev(360,180));
check('B36c',_drawLines[0].t0,'d102');              // 原位不动 ⇒ 锚点不变

// ── B38-B42 工具条停靠（右上角 + 避开流逝时间）──
function resetDock() { _dockWrites = 0; _drawToolbarDragged = false; _countdownBounds = null;
  delete _dockStyle.right; delete _dockStyle.top; delete _dockStyle.left; }
// B38 无倒计时：贴右上角，右沿对齐绘图区右沿（1500-(10+1413)=77）
resetDock(); _drawToolbarDock();
check('B38a', _dockStyle.right, '77px');
check('B38b', _dockStyle.top, DRAW_TOOLBAR_DOCK_TOP + 'px');
check('B38c', _dockStyle.left, 'auto');
check('B38d', _dockWrites, 3);
// B39 流逝时间在画：让到它**左边**、跟它**同一行**（用户口径：左工具、右流逝时间）
_dockWrites = 0;
_countdownBounds = { x: 1350, y: 26, w: 33, h: 18 };
_drawToolbarDock();
check('B39a', _dockStyle.right, (1500 - 1350 + DRAW_TOOLBAR_DOCK_GAP) + 'px');
check('B39b', 1500 - parseInt(_dockStyle.right, 10) <= 1350, true);   // 右沿停在倒计时左沿之外
check('B39c', parseInt(_dockStyle.top, 10) < 26 + 18, true);          // 没掉到流逝时间下面
check('B39d', Math.abs((parseInt(_dockStyle.top, 10) + 33 / 2) - (26 + 18 / 2)) <= 1, true);
check('B39e', _dockWrites, 2);                                        // right + top 各写一次
// B39f 隐藏态量不到高度（offsetHeight = 0）⇒ 退回贴顶，不抛（下次显示再对齐）
resetDock(); _dockBar.offsetHeight = 0;
_countdownBounds = { x: 1350, y: 26, w: 33, h: 18 };
_drawToolbarDock();
check('B39f', _dockStyle.top, DRAW_TOOLBAR_DOCK_TOP + 'px');
_dockBar.offsetHeight = 33;
// B40 手动拖过 ⇒ 位置归用户，dock 一个字都不写
_dockStyle.top = '200px'; _dockStyle.right = 'auto'; _dockWrites = 0;
_drawToolbarDragged = true;
_drawToolbarDock();
check('B40a', [_dockStyle.top, _dockStyle.right], ['200px', 'auto']);
check('B40b', _dockWrites, 0);
// B41 倒计时消失 ⇒ 回贴顶；同状态重复调用不重复写（幂等）
resetDock(); _drawToolbarDock();
check('B41a', _dockStyle.top, DRAW_TOOLBAR_DOCK_TOP + 'px');
check('B41b', _dockWrites, 3);
_dockWrites = 0; _drawToolbarDock();
check('B41c', _dockWrites, 0);
// B42 右偏移与窗口宽度无关（resize 后无需重算停靠）
_dockHost.clientWidth = 1000; resetDock(); _drawToolbarDock();
check('B42', _dockStyle.right, '77px');
_dockHost.clientWidth = 1500;

// ── B43 拖拽起手语义：单击不关自动停靠、真拖才接管（2026-11-23 评审⑴）──
// 驱动 app.js 真源码：mousedown 只记起手点，位移越过 DRAW_TOOLBAR_DRAG_MIN 的那一帧
// 才写样式 + 置 _drawToolbarDragged ⇒「点一下标题」不会把停靠永久关掉。
_drawBindToolbarDrag();
const _fireDoc = function(k, e) { (_docHandlers[k] || []).forEach(function(f) { f(e); }); };
const _pressHandle = function(x, y) {
  _handleEl._h.forEach(function(f) {
    f({ clientX: x, clientY: y, preventDefault: function() {}, stopPropagation: function() {} });
  });
};
const _mv = function(x, y) { return { clientX: x, clientY: y }; };
const _resetDragState = function() {
  for (const k in _dockStyle) delete _dockStyle[k];
  _dockWrites = 0; _drawToolbarDragged = false; _drawToolbarDrag = null;
};
_resetDragState();
_pressHandle(900, 20);                        // 按下手柄（bar 视觉左上角 900,6）
check('B43a', _drawToolbarDragged, false);    // 按下 ≠ 拖过
check('B43b', _dockWrites, 0);                // 且没改写停靠写下的 right/top
check('B43c', !!_drawToolbarDrag, true);      // 只记了起手点
_fireDoc('mousemove', _mv(902, 21));          // 阈值内抖动（2px）
check('B43d', _drawToolbarDragged, false);
check('B43e', _dockWrites, 0);
_fireDoc('mousemove', _mv(906, 20));          // 越过阈值（6px）⇒ 这一刻才接管
check('B43f', _drawToolbarDragged, true);
check('B43g', _dockStyle.right, 'auto');      // right 必须清掉（left+right 并存会拉成整行宽）
check('B43h', _dockStyle.left, '906px');
check('B43i', _dockStyle.top, '6px');
_fireDoc('mouseup', _mv(906, 20));
check('B43j', _drawToolbarDrag, null);        // 松手复位：不按键移动鼠标不再拖
// 纯单击（按下 → 抬起，中间无 mousemove）必须一个样式都不改，停靠照旧有效
_resetDragState();
_pressHandle(900, 20);
_fireDoc('mouseup', _mv(900, 20));
check('B43k', _drawToolbarDragged, false);
check('B43l', _dockWrites, 0);

// ── B44 单发范式：画完一条自动回选择模式（2026-12-07 用户口径⑶）──
// 画线是「单发」的：落定即回 select ⇒ 点空白只取消选中（红→橙），不再连环画新线；
// 想再画必须重新点工具条按钮。点回线上仍可选中/拖动。
reset(); _drawMode='horizontal';
_drawHandleDown(ev(400,200));
check('B44a',_drawMode,'select');
check('B44b',_syncCalls.length>=1,true);
check('B44c',_drawLines.length,1);
check('B44d',_drawSelected.id,1);
_drawClickGuardArmed=false;
check('B44e',_drawHandleDown(ev(300,300)),false);   // 点空白：交回平移、取消选中
check('B44f',_drawSelected,null);
check('B44g',_drawLines.length,1);                  // 没有画出第二条
check('B44h',_drawHandleDown(ev(400,200)),true);    // 点回线上仍可选中/拖动
check('B44i',_drawSelected.id,1);

// ── B45 单发范式：倾斜线落定即回选择；短草稿丢弃不切模式 ──
reset(); _drawMode='segment';
_drawHandleDown(ev(200,200));
_drawHandleMove(ev(520,160));
_drawHandleUp(ev(520,160));
check('B45a',_drawMode,'select');
check('B45b',_drawLines.length,1);
check('B45c',_drawHandleDown(ev(10,380)),false);
check('B45d',_drawLines.length,1);
reset(); _drawMode='segment';
_drawHandleDown(ev(200,200));
_drawHandleMove(ev(201,200));
_drawHandleUp(ev(201,200));
check('B45e',_drawLines.length,0);
check('B45f',_drawMode,'segment');                  // 误触可原地重画

// ── B46 Shift 多选开关 + 批量删除 ──
const evs=(x,y)=>({clientX:x,clientY:y,button:0,shiftKey:true,preventDefault(){}});
const _press=(x,y)=>{ _drawHandleDown(ev(x,y)); _drawHandleUp(ev(x,y)); };
const _pressS=(x,y)=>{ _drawHandleDown(evs(x,y)); _drawHandleUp(evs(x,y)); };
reset();
_drawLines.push({id:1,key:'IF2606|5m',type:'horizontal',py:3500});
_drawLines.push({id:2,key:'IF2606|5m',type:'horizontal',py:3300});
_drawLines.push({id:3,key:'IF2606|5m',type:'horizontal',py:3100});
_drawMode='select';
_press(400,200);                                    // 单选 A(id1)
check('B46a',[_drawSelected.id,_drawSelMulti.length],[1,0]);
_pressS(400,280);                                   // Shift+点击 B(id2) → 入组
check('B46b',_drawSelMulti.map(l=>l.id),[2]);
_pressS(400,360);                                   // Shift+点击 C(id3) → 入组
check('B46c',_drawSelMulti.map(l=>l.id),[2,3]);
_pressS(400,280);                                   // 再点 B → 出组
check('B46d',_drawSelMulti.map(l=>l.id),[3]);
deleteSelectedDraw();
check('B46e',_drawLines.map(l=>l.id),[2]);          // 主选中 A + 组内 C 一起删
check('B46f',[_drawSelected,_drawSelMulti.length],[null,0]);

// ── B47 Shift 点击：无主选中时升为主选中；再点取消；不启动拖动 ──
reset();
_drawLines.push({id:1,key:'IF2606|5m',type:'segment',gx0:2,py0:3500,gx1:6,py1:3600});
_drawMode='select';
check('B47a',_drawHandleDown(evs(360,180)),true);
check('B47b',_drawDrag,null);
check('B47c',_drawSelected.id,1);
check('B47d',_drawHandleDown(evs(360,180)),true);
check('B47e',[_drawSelected,_drawSelMulti.length],[null,0]);

// ── B48 多选集整体拖动：起拖快照含全部选中，移动/落盘/回滚整组生效 ──
reset();
_drawLines.push({id:1,key:'IF2606|5m',type:'segment',gx0:2,py0:3500,gx1:6,py1:3600});
_drawLines.push({id:2,key:'IF2606|5m',type:'segment',gx0:2,py0:3300,gx1:6,py1:3400});
_drawMode='select';
_press(360,180);                                    // 选线1（中点 y=200）
_pressS(360,260);                                   // Shift 选线2（中点 y≈260）
check('B48a',[_drawSelected.id,_drawSelMulti.map(l=>l.id)],[1,[2]]);
check('B48b',_drawHandleDown(ev(360,180)),true);    // 按线1起拖：整组快照
check('B48c',_drawDrag.items.length,2);
_drawHandleMove(ev(440,180));                       // x+80 ⇒ gx+1，y 不变
_drawHandleUp(ev(440,180));
check('B48d',[_drawLines[0].gx0,_drawLines[0].gx1],[3,7]);
check('B48e',[_drawLines[1].gx0,_drawLines[1].gx1],[3,7]);
check('B48f',_drawLines[1].py1,3400);
check('B48g',persistCalls.length,2);                // 单选落定1笔 + 整组拖动1笔
_drawLines.push({id:3,key:'IF2606|5m',type:'horizontal',py:3100});   // y=360
_press(400,360);                                    // 点未选中的线3 = 单选语义：清多选
check('B48h',[_drawSelected.id,_drawSelMulti.length],[3,0]);
_press(10,380);                                     // 点空白：整个选中集清空
check('B48i',[_drawSelected,_drawSelMulti.length],[null,0]);
// 拖动被取消 ⇒ 整组回滚、不落盘
reset();
_drawLines.push({id:1,key:'IF2606|5m',type:'segment',gx0:2,py0:3500,gx1:6,py1:3600});
_drawLines.push({id:2,key:'IF2606|5m',type:'segment',gx0:2,py0:3300,gx1:6,py1:3400});
_drawMode='select';
_press(360,180);
_pressS(360,260);
_drawHandleDown(ev(360,180));
_drawHandleMove(ev(440,180));
_drawCancelGesture();
check('B48j',_drawLines[0].gx0,2);
check('B48k',_drawLines[1].gx0,2);
check('B48l',persistCalls.length,1);                // 只有前面单选落定那一笔

// ── B49 「A」标注模式：单击落点（按 K 线日期 + 点的高度），落定即回选择 ──
// 几何：AREA 800x400，barStep 80 ⇒ x=400 → idx 5；可见 K 线 = slice(0, viewCount+2)=7 根
const K1='d001\u0001A1', K3='d003\u0001A3', K5='d005\u0001A5';
function mkAnn(date,text,y){ return {date:date, text:text, y_offset:y}; }
reset(); chartData=mkChart('IF2606', mkDates(1,8));
_drawMode='annotation';
check('B49a',_drawHandleDown(ev(400,200)),true);
check('B49b',_annotationTargetDate,'d006');
check('B49c',_annotationTargetY,200);
check('B49d',_drawMode,'select');            // 单发范式（与水平线/倾斜线一致）
check('B49e',annAddCalls.length,1);
check('B49f',_drawLines.length,0);           // 没有顺带画出一条线

// ── B50 越界下标不落点，且不切模式（可原地重点） ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));
_drawMode='annotation';
check('B50a',_drawHandleDown(ev(700,200)),true);   // idx=8 ≥ 可见 7 根
check('B50b',annAddCalls.length,0);
check('B50c',_drawMode,'annotation');

// ── B51 A 模式不判命中：点在已有标注框上照样落新标注（不是选中它） ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));
annotations=[mkAnn('d002','支撑',200)];
_drawMode='annotation';
check('B51a',_drawHandleDown(ev(120,190)),true);
check('B51b',annAddCalls.length,1);
check('B51c',_annSelKey,null);                // 没把已有标注选上

// ── B52 标注命中测试 + 单击单选（不启动拖动） ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));
annotations=[mkAnn('d002','支撑',200)];       // 盒 x∈[107,133] y∈[178,200]
check('B52a',_annHitTest(120,190,G(0))!==null,true);
check('B52b',_annHitTest(300,190,G(0)),null);
check('B52c',_drawHandleDown(ev(120,190)),true);
check('B52d',_annSelKey,'d002\u0001支撑');
check('B52e',_drawDrag,null);                 // 标注不参与拖动
check('B52f',[_drawSelected,_drawSelMulti.length],[null,0]);

// ── B53 Shift 多选标注 + 「删除」一次删整组（画线侧零影响） ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));
annotations=[mkAnn('d001','A1',200), mkAnn('d003','A3',280), mkAnn('d005','A5',200)];
_drawMode='select';
_press(40,190);                                // idx0 x=40 → A1
check('B53a',_annSelKey,K1);
_pressS(200,270);                              // idx2 x=200 → A3 入组
check('B53b',_annSelMulti,[K3]);
_pressS(360,190);                              // idx4 x=360 → A5 入组
check('B53c',_annSelMulti,[K3,K5]);
deleteSelectedDraw();
check('B53d',annDeleted.length,1);
check('B53e',annDeleted[0],[K1,K3,K5]);
check('B53f',[_drawSelected,_drawSelMulti.length],[null,0]);
check('B53g',_drawLines.length,0);

// ── B54 残留键作废：标注回读后不在了 ⇒ 选中集清空，且不误删 ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));
annotations=[mkAnn('d001','A1',200)];
_drawMode='select';
_press(40,190);
check('B54a',_annSelKey,K1);
annotations=[];                                // 模拟 loadAnnotations() 回读为空
check('B54b',_annPruneSelection(),[]);
check('B54c',_annSelKey,null);
deleteSelectedDraw();
check('B54d',annDeleted.length,0);

// ── B55 单选语义互斥 + 点空白清标注选中 ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));
annotations=[mkAnn('d001','A1',200)];
_drawLines.push({id:1,key:'IF2606|5m',type:'horizontal',py:3200});   // y=320
_drawMode='select';
_press(40,190);                                // 选中标注
check('B55a',_annSelKey,K1);
_press(400,320);                               // 点中画线 ⇒ 标注选中集让位
check('B55b',_annSelKey,null);
check('B55c',_drawSelected.id,1);
_press(40,190);                                // 再选标注 ⇒ 画线让位
check('B55d',[_annSelKey,_drawSelected],[K1,null]);
_press(760,190);                               // 点空白 ⇒ 两个选中集都清
check('B55e',[_annSelKey,_annSelMulti.length],[null,0]);
check('B55f',_drawLines.length,1);

// ── B56 「清空」一次清掉本页画线与标注，其他图不动、没删到线不写盘 ──
reset();
_drawLines.push({id:1,key:'IF2606|5m',type:'horizontal',py:3500});
_drawLines.push({id:2,key:'IF2606|5m',type:'segment',gx0:2,py0:3500,gx1:6,py1:3600});
_drawLines.push({id:3,key:'rb|d',type:'horizontal',py:3400});
annotations=[{date:'d001',text:'支撑',y_offset:0}];
_drawSelected=_drawLines[0]; _drawSelMulti=[_drawLines[1]];
_clearAnnCalls=0; persistCalls.length=0;
clearAllDraws();
check('B56a',_drawLines.length,1);            // 只剩别的图（rb|d）
check('B56b',_drawLines[0].key,'rb|d');
check('B56c',[_drawSelected,_drawSelMulti.length],[null,0]);
check('B56d',_clearAnnCalls,1);               // 标注侧被叫到（水平线+倾斜线同一次收口）
check('B56e',persistCalls.length,1);          // 真删到线 ⇒ 写盘一次

// ── B56f 当前图无画线时清空不写盘（避免空写盘）──
reset();
_drawLines.push({id:9,key:'rb|d',type:'horizontal',py:3400});
persistCalls.length=0;
clearAllDraws();
check('B56f',[_drawLines.length,persistCalls.length],[1,0]);

// ── B57 确认口径：空图不弹框；有画线才弹；取消 = 什么都不动 ──
reset();
confirmCalls.length=0; _clearAnnCalls=0;
clearAllDrawsConfirm();                       // 空图（无线无标注）
check('B57a',[confirmCalls.length,_clearAnnCalls],[0,0]);
_drawLines.push({id:1,key:'IF2606|5m',type:'horizontal',py:3500});
_confirmAnswer=false;                         // 用户点「取消」
clearAllDrawsConfirm();
check('B57b',confirmCalls.length,1);
check('B57c',_drawLines.length,1);            // 取消 ⇒ 线还在
check('B57d',_clearAnnCalls,0);
check('B57e',confirmCalls[0].indexOf('画线与文字标注')>=0,true);   // 文案点明两类图元
_confirmAnswer=true;                          // 用户点「确定」
clearAllDrawsConfirm();
check('B57f',_drawLines.length,0);
check('B57g',_clearAnnCalls,1);

// ── B58 只有标注、没有画线时也必须能清（否则标注就删不掉了）──
reset();
annotations=[{date:'d001',text:'压力',y_offset:0}];
confirmCalls.length=0; _clearAnnCalls=0;
clearAllDrawsConfirm();
check('B58a',confirmCalls.length,1);
check('B58b',_clearAnnCalls,1);

// ── B59 评审 P3-1：点「已在选中集里」的画线，标注选中集也必须让位 ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));
_drawMode='select';
_drawLines.push({id:1,key:'IF2606|5m',type:'horizontal',py:3500});   // y=200
_drawLines.push({id:2,key:'IF2606|5m',type:'horizontal',py:3400});   // y=240
annotations=[mkAnn('d001','A1',200)];        // 同一 y 上还有标注（z 序：画线优先命中）
_drawSelected=_drawLines[0]; _drawSelMulti=[_drawLines[1]];
_annSelKey=_annKeyOf(annotations[0]);
// 直接驱动 down（_press 是 down+up，up 会把 _drawDrag 收掉，验不出「进了拖动」）
const _b59ret = _drawHandleDown(ev(400,200));   // 普通点击「已在集里」的线 ⇒ 准备整组拖动
check('B59a',_annSelKey,null);               // 标注红框必须熄掉（改前是 K1）
check('B59b',_annSelMulti.length,0);
check('B59c',_drawSelMulti.length,1);        // 画线整组保留：拖动仍带两条
check('B59d',_drawSelected.id,1);
check('B59e',[_b59ret,!!_drawDrag],[true,true]);   // 手势确实落到拖动上（没被别处吃掉）
_drawCancelGesture();                        // 收掉手势，别把拖动状态漏给后面的用例

// ── B59f Shift+点击画线：标注集不动，「画线+标注一起删」的组合能力保留 ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));
_drawMode='select';
_drawLines.push({id:1,key:'IF2606|5m',type:'horizontal',py:3500});
annotations=[mkAnn('d002','A2',240)];
const _kB59=_annKeyOf(annotations[0]);
_annSelKey=_kB59;
_pressS(400,200);                            // Shift+点击画线 = 加入画线多选
check('B59f',_annSelKey,_kB59);
check('B59g',_drawSelected.id,1);


// ── B60 标注拖动起手：单击（无位移）不写后端、画线选中集让位 ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));   // 可见 7 根，barStep 80 ⇒ x=40+80i
annotations=[mkAnn('d002','支撑',200)];               // 盒 x∈[107,133] y∈[178,200]
_drawMode='select';
check('B60a',_drawHandleDown(ev(120,190)),true);
check('B60b',!!_annDrag,true);
check('B60c',_annSelKey,'d002\u0001支撑');
_drawHandleUp(ev(120,190));
check('B60d',_annDrag,null);
check('B60e',annMoves.length,0);                     // 没位移 ⇒ 一个字都不写后端
check('B60f',[_drawSelected,_drawSelMulti.length],[null,0]);
check('B60g',[annotations[0].date,annotations[0].y_offset],['d002',200]);

// ── B61 横向 = 换锚定 K 线（按整根吸附），y 同时平移；选中键跟着新身份走 ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));
annotations=[mkAnn('d002','支撑',200)];
_drawMode='select';
_drawHandleDown(ev(120,190));
_drawHandleMove(ev(280,220));                        // x+160 = 2 格、y+30
check('B61a',annotations[0].date,'d004');
check('B61b',annotations[0].y_offset,230);
check('B61c',_annSelKey,'d004\u0001支撑');           // 红框不能因为键变了就熄
_drawHandleUp(ev(280,220));
check('B61d',annMoves.length,1);
check('B61e',annMoves[0][0][0],'d004\u0001支撑');
check('B61f',annMoves[0][0][2],230);

// ── B62 半格吸附到最近一根；y 竖向夹在绘图区内（拖出去就再也点不中） ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));
annotations=[mkAnn('d002','支撑',200)];
_drawMode='select';
_drawHandleDown(ev(120,190));
_drawHandleMove(ev(160,190));                        // 半格 ⇒ round(.5)=1 格
check('B62a',annotations[0].date,'d003');
_drawHandleMove(ev(120,900));                        // 拖到画布外
check('B62b',annotations[0].y_offset,AREA.y+AREA.h-14);
_drawHandleMove(ev(120,-500));
check('B62c',annotations[0].y_offset,AREA.y+22);     // 上边界留**框高**：'支撑'=1 行 ⇒ 16+3*2=22，框顶恰贴 AREA.y
_drawCancelGesture();

// ── B63 取消（移出画布 / 切模式 / 关工具条）：位置与选中键整组回滚，不落盘 ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));
annotations=[mkAnn('d002','支撑',200)];
_drawMode='select';
_drawHandleDown(ev(120,190));
_drawHandleMove(ev(280,220));
_drawCancelGesture();
check('B63a',annotations[0].date,'d002');
check('B63b',annotations[0].y_offset,200);
check('B63c',_annSelKey,'d002\u0001支撑');
check('B63d',annMoves.length,0);

// ── B64 Shift 多选整组同增量；主选中仍是按下前那条；落定一批提交 ──
reset(); chartData=mkChart('IF2606', mkDates(1,8));
annotations=[mkAnn('d001','A1',200), mkAnn('d003','A3',280)];
_drawMode='select';
_press(40,190);                                      // 选 A1（x=40）
_pressS(200,270);                                    // Shift 选 A3
check('B64a',[_annSelKey,_annSelMulti.length],[K1,1]);
_drawHandleDown(ev(200,270));                        // 按组内 A3 起拖 ⇒ 整组快照
check('B64b',_annDrag.items.length,2);
_drawHandleMove(ev(280,300));                        // x+80=1 格、y+30
_drawHandleUp(ev(280,300));
check('B64c',annotations.map(a=>a.date),['d002','d004']);
check('B64d',annotations.map(a=>a.y_offset),[230,310]);
check('B64e',_annSelKey,'d002\u0001A1');             // 主选中不因「按的是组内另一条」而换人
check('B64f',[annMoves.length,annMoves[0].length],[1,2]);

// ── B65 整组平移的提交顺序：右移从右往左、左移从左往右（先腾空落点） ──
//     后端对「同 date 同 text」按 add 口径去重合并：A 的落点若正是 B 的原点，
//     先提交 A 就会被合并删掉。排序函数是唯一防线，逐方向钉死。
const _mo=function(pairs){
  return _annMoveOrder(pairs.map(function(p){ return {ann:{date:p[1]},date0:p[0]}; }))
    .map(function(it){ return it.date0; });
};
check('B65a',_mo([['d001','d003'],['d003','d005'],['d005','d007']]),['d005','d003','d001']);
check('B65b',_mo([['d005','d003'],['d007','d005']]),['d005','d007']);
check('B65c',_mo([['d002','d002'],['d004','d004']]),['d002','d004']);   // 纯竖向：身份没变
check('B65d',_mo([['d001','d002'],['d002','d003']]),['d002','d001']);   // 错位一格：先腾空 d002
check('B65e',_annMoveOrder([]).length,0);
const _moOne=[{ann:{date:'d009'},date0:'d009'}];
check('B65f',_annMoveOrder(_moOne).length,1);
const _moIn=[{ann:{date:'d003'},date0:'d001'},{ann:{date:'d005'},date0:'d003'}];
_annMoveOrder(_moIn);
check('B65g',_moIn.map(function(it){ return it.date0; }),['d001','d003']);  // 不得就地改调用方数组

// ── B66 多选整组**越界**拖动：夹的是整组位移，组内相对间距不被吃掉 ──
//     逐条夹（`min(n-1, idx0+dIdx)`）时两条会一起压到最后一根 ⇒ 同 date 同 text，
//     后端按 add 口径去重合并 ⇒ 整组静默剩一条。B62 只覆盖单条越界，这条补多选。
reset(); chartData=mkChart('IF2606', mkDates(1,8));   // 可见 d001..d007
annotations=[mkAnn('d005','支撑',200), mkAnn('d006','支撑',240)];
_drawMode='select';
_press(360,190);                                     // 选 d005（x = 40+80*4）
_pressS(440,230);                                    // Shift 选 d006（x = 40+80*5，同为「支撑」）
_drawHandleDown(ev(440,230));
_drawHandleMove(ev(1440,230));                       // 右拖 1000px = 12.5 格，远超右边界
check('B66a',annotations.map(a=>a.date),['d006','d007']);   // 整组右移 1 格后顶到边界
check('B66b',[annotations[0].y_offset,annotations[1].y_offset],[200,240]);  // 纯横向：y 不动
_drawHandleUp(ev(1440,230));
check('B66c',annMoves.length,1);
check('B66d',annMoves[0].map(m=>m[1]).slice().sort(),['d006','d007']);  // 落点与起点一一对应（提交顺序由 B65 单测覆盖：桩不吃 _annMoveOrder）
check('B66e',new Set(annMoves[0].map(m=>m[1])).size,2);     // 两个落点不同 ⇒ 不触发去重合并
// 左边界镜像：组内最左那条到 0 即整组停住，左移不得把组压成一堆
reset(); chartData=mkChart('IF2606', mkDates(1,8));
annotations=[mkAnn('d002','压力',200), mkAnn('d003','压力',240)];
_drawMode='select';
_press(120,190);                                     // d002 框 x=107..133 / y=178..200
_pressS(200,230);                                    // d003 框 x=187..213 / y=218..240
_drawHandleDown(ev(120,190));
_drawHandleMove(ev(-880,190));                       // 左拖 1000px = 12.5 格，远超左边界
check('B66f',annotations.map(a=>a.date),['d001','d002']);
check('B66g',annotations.map(a=>a.y_offset),[200,240]);
_drawHandleUp(ev(-880,190));
check('B66h',annMoves[annMoves.length-1].map(m=>m[1]),['d001','d002']);  // 左移升序提交

// ── B67 标注回读失败：同 key 保留本地、换 key 清空并重绘（都不许无声清空） ──
//     原实现 `.catch(function(){ annotations = []; })`：拖动 / 改字刚落定就断网时，
//     画面上标注整片消失（后端其实还在），且不重绘 ⇒ 旧像素还留在画布上。
reset(); chartData=mkChart('IF2606'); currentFreq='5m';
_fetchPlan=[{kind:'ok', body:{annotations:[{date:'d001',text:'A',y_offset:0}]}}];
loadAnnotations();
check('B67a',annotations.length,1);
check('B67b',_annLoadedKey,'IF2606|5m');
_fetchPlan=[{kind:'reject'}];
loadAnnotations();
check('B67c',annotations.length,1);          // 同 key 失败 ⇒ 保留（后端真值，别抹掉）
currentFreq='d'; renderCalls.length=0;
_fetchPlan=[{kind:'reject'}];
loadAnnotations();
check('B67d',annotations.length,0);          // 换周期失败 ⇒ 清空（旧图标注不能冒充新图）
check('B67e',renderCalls.length,1);          // 且必须重绘

// ── B68 改文字被后端拒绝（ok=false）：提示 + 回读对齐，不许静默 return ──
reset(); chartData=mkChart('IF2606'); currentFreq='5m';
annotations=[{date:'d001',text:'A',y_offset:200}];
_fetchPlan=[{kind:'ok', body:{ok:false, error:'缺少date/old_text/text参数'}},
            {kind:'ok', body:{annotations:[]}}];
updateAnnotationOnServer('d001','A','',0);
check('B68a',alerts.length,1);
check('B68b',/未保存成功/.test(alerts[0]||''),true);
check('B68c',/缺少date\/old_text\/text参数/.test(alerts[0]||''),true);  // 后端原因要带出来
check('B68d',fetchCalls.length,2);                                     // 第二次是回读
check('B68e',fetchCalls.length > 1 && fetchCalls[1].url.indexOf('read/annotation')>=0,true);
check('B68f',annotations.length,0);                                    // 本地对齐到后端真值

// ── B69 改文字成功（merged）：合并提示 + 回读，本地不再自拼状态 ──
reset(); chartData=mkChart('IF2606'); currentFreq='5m';
annotations=[{date:'d001',text:'A',y_offset:200}];
_fetchPlan=[{kind:'ok', body:{ok:true, merged:true}},
            {kind:'ok', body:{annotations:[{date:'d001',text:'B',y_offset:260}]}}];
updateAnnotationOnServer('d001','A','B',0);
check('B69a',alerts.length,1);
check('B69b',/合并/.test(alerts[0]||''),true);
check('B69c',annotations.length===1 && annotations[0].text==='B'
             && annotations[0].y_offset===260,true);

// ── B70 新增标注被后端拒（duplicate / 参数缺失）：两种都要提示，不许静默 ──
//     后端 add 分支恒返 {ok, duplicate}：duplicate=true 表示同 date 同 text 已存在、
//     本次没落盘（y_offset 也不会更新）。原实现 `if (data.ok) {…}` 无 else ⇒
//     弹框关掉后「什么都没多出来」，且没有任何解释。
reset(); chartData=mkChart('IF2606'); currentFreq='5m'; annotations=[];
_fetchPlan=[{kind:'ok', body:{ok:false, duplicate:true}}];
saveAnnotationToServer('d001','支撑',200);
check('B70a',alerts.length,1);
check('B70b',/已有相同文字的标注/.test(alerts[0]||''),true);
check('B70c',annotations.length,0);                     // 不许落「本地已添加」的假象
alerts.length=0;
_fetchPlan=[{kind:'ok', body:{error:'缺少date或text参数'}}];
saveAnnotationToServer('d001','',200);
check('B70d',alerts.length,1);
check('B70e',/未保存成功/.test(alerts[0]||''),true);
check('B70f',/缺少date或text参数/.test(alerts[0]||''),true);
check('B70g',fetchCalls.length,3);                      // 1 次 duplicate 落盘 + 1 次 400 落盘 + 1 次回读

console.log(JSON.stringify(res));
"""


def behavior_checks():
    try:
        parts = [PREAMBLE]
        # 停靠常量取 app.js 真值（测试不另写一份默认值，避免两边各说各话）
        consts = re.findall(r"^\s*const (DRAW_TOOLBAR_\w+) = (\d+);", js, re.M)
        need = ("DRAW_TOOLBAR_DOCK_TOP", "DRAW_TOOLBAR_DOCK_GAP", "DRAW_TOOLBAR_DRAG_MIN")
        if not set(need) <= set(k for k, _ in consts):
            rec("B0b", "抽取工具条常量", False, repr(consts))
            return
        parts.append("".join("const %s = %s;\n" % (k, v) for k, v in consts))
        for name in FNS:
            parts.append(fn_src(js, name) + "\n")
        parts.append(SCENARIOS)
        src = "\n".join(parts)
    except AssertionError as e:
        rec("B0", "抽取画线真实函数", False, str(e))
        return
    data = run_node(src, "B0")
    if data is None:
        return
    for item in data:
        rec(item["no"], "行为 %s" % item["no"], item["ok"],
            "got=%s want=%s" % (json.dumps(item["got"]), json.dumps(item["want"])))


try:
    static_checks()
except AssertionError as e:
    # 抽取锚点缺失（典型场景：拿旧树跑新护栏）=== 记一条红、照常出合计与失败清单。
    # 直接抛栈会把「失败清单」一起吞掉，只剩一个 traceback，看不出断在哪一条。
    rec("S0", "静态断言段跑完（抽取锚点齐全）", False, str(e))
try:
    behavior_checks()
except AssertionError as e:
    rec("B0z", "行为断言段跑完（抽取锚点齐全）", False, str(e))

print("\n合计 %d 项，通过 %d，失败 %d" % (_passed + len(_failed), _passed, len(_failed)))
if _failed:
    print("失败清单：")
    for f in _failed:
        print("  - " + f)
    sys.exit(1)
