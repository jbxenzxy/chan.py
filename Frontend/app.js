    (function() {
        "use strict";

        const ChanApp = {
            version: "6.0",
            phase: 6
        };

// ══════════════════════════════════════════════════════════════════
        // [STATE] SharedState —— 组件共享状态（声明顺序与原文件一致，
        // 保证初始化语义零漂移；各状态按主要使用方就近注释归属）
// ══════════════════════════════════════════════════════════════════

        let chartData = null, canvas, ctx;

        // ══════════════════════════════════════════════════════════════════
        // [N1 修复] 图表请求序号守卫 —— 防"后到响应覆盖先到"的图表闪回
        // （指导书 v1.3 附录 N1 / 维度 3.3：竞态在前端共享变量，后端加锁无效）
        // 机制：每次用户发起会改图表的操作（查询/切代码/切周期/复盘跳转/
        // 重置/开关双窗/恢复加载）序号 +1；请求发出前捕获序号，响应回来时
        // 若序号已过期（期间用户又发了新操作）则丢弃该响应——不写 chartData、
        // 不渲染、不更新 UI。对后端缓存命中路径同样生效：响应即时返回时
        // 序号不会过期，只有确实被更新的操作抢先才丢弃。
        // ══════════════════════════════════════════════════════════════════
        let _chartActionSeq = 0;
        function _bumpChartActionSeq() { _chartActionSeq += 1; return _chartActionSeq; }
        function _isChartActionStale(seq) { return seq !== _chartActionSeq; }

        let showBi = true, showFx = false, showZs = true, showSeg = false, showBsp = true, showBiIdx = false;

        // BSP买卖点类型过滤：默认全部显示（0,1,2,3 对应 bs_type 配置）
        let bspFilter = { '0': true, '1': true, '2': true, '3': true };

        // 均线周期：选中的周期集合，默认空（不显示均线）
        const MA_PERIODS = [5, 13, 21, 34, 55, 89, 144, 233];

        const MA_COLORS = { 5:'#FFFFFF', 13:'#FCBF49', 21:'#F77F00', 34:'#90BE6D', 55:'#22D3EE', 89:'#3B82F6', 144:'#A8A8A8', 233:'#8822DD' };

        let maPeriods = {};  // {5: true, 13: true, ...}

        let _logScale = false; // 坐标系模式：false=普通坐标系+等差网格, true=对数坐标系+等比网格

        // 底部指标区槽位（单窗 2 槽 / 双窗 1 槽）；元素为 BOTTOM_INDICATORS 的 id。
        // 用数组而不是单个数：数组天然就是"多槽位"的输入，槽数只决定取前几个 ——
        // 单窗配好的 ['macd','rsi']，切双窗时只渲染第 0 个，切回单窗自动恢复第 2 槽。
        // 槽位次序固定：[0] 在上、[1] 在下（不做拖拽调序）。两槽允许选同一指标（不做互斥判断）。
        let _bottomSlots = ['macd', 'rsi'];   // 上窗 / 单窗

        let _subBottomSlots = ['macd'];       // 双窗口下窗（独立，不与上窗联动）

        // 会话态显示覆盖：某槽存储值在当前图表不可用（个股图上的两融余额）时，
        // chip 点出来的显示值只存在这里，不写回 _bottomSlots / _subBottomSlots，
        // 也不落盘。key = 'main'|'sub' + 槽序；存储值可用时覆盖被遮蔽、不参与显示，
        // 覆盖值保留到页面刷新（切回个股图会重新生效），切回上证指数日K 原配置原样恢复。
        let _slotFallbackOverrides = {};

        // 成交额/量的显示模式：'bar'=柱状图（默认，与既有行为一致）；
        // 'macd'=类MACD（把成交额/量代入传统 MACD(12,26,9)，替代收盘价）。
        // 由「成交额/量」槽绘图窗内的双击切换；只作用于「选中了 vol 的那个槽」，
        // 与同屏其他槽（macd / rsi / 两融余额）无关（两融余额本身就是类MACD）。
        // 写入点 setVolDisplayMode / 双击分派 handleBottomAreaDblClick 在 KLineChart 区块内。
        let _volDisplayMode = 'bar';

        // 频率→秒数映射（后端单一事实源 /api/health 下发，本地常量仅作离线兜底）
        let FREQ_SEC_MAP_JS = { 'w': 604800, 'd': 86400, '30m': 1800, '15m': 900, '5m': 300, '1m': 60, '15s': 15 };

        // 前端视口默认显示的K线根数（所有周期相同）——后端经 /api/health 下发
        // （config.view_count，见 App/AppConfig.py 的 VIEW_COUNT），此默认值仅作离线兜底。
        // P2 对齐：与后端 app_config.view_count 默认 233 保持一致（原 377 与后端不同源）。
        let VIEW_COUNT = 233;

        const PADDING = { top: 20, right: 22, bottom: 36, left: 10 };

        const VOL_RATIO = 0.2, GAP = 12;

        const MACD_TEXT_HEIGHT = 14;

        // ══ 底部指标区槽位（单窗 2 槽 / 双窗 1 槽）══════════════════════════
        // 候选指标注册表：每个指标五个钩子，渲染层按 id 分派、不再写 if/else 链。
        //   range(klines)         → 值域 {min, max}
        //   draw(area, range, c)  → 绘制（c = 渲染上下文，见 _renderChart 的 bottomCtx）
        //   axis(area, range)     → 纵轴刻度
        //   label(textArea, c)    → 标签行正文（chip 由渲染层统一画）
        //   cursorText(y, area, range) → 光标横线读数：横线 y 反算为该槽指标数值文本
        //       （右侧白框用；与 K 线区价格读数共用 _overlayData.rightPrice 通道，
        //        格式与各指标纵轴刻度同源）
        // 加一个指标 = 加一条记录 + 各钩子函数，几何与分派都不用再动。
        // chip（标签行**最右**那个可点的指标名）用短名：成交额 / 成交量 ——
        // 数值区前缀仍走既有 getVolLabel()（含 "(手)"），不动它的既有口径。
        const BOTTOM_INDICATORS = {
            vol: {
                id: 'vol',
                tabLabel: () => (isFuturesMode() ? '成交量' : '成交额'),
                range: (klines) => (_volDisplayMode === 'macd' ? getVolumeMacdRange(klines) : getVolumeRange(klines)),
                draw: (area, range, c) => {
                    if (_volDisplayMode === 'macd') {
                        drawVolumeMacd(c.klines, area, range, c.barStep, c.macdBarWidth, c.subPixelOffset);
                    } else {
                        drawVolume(c.klines, area, range, c.barStep, c.barWidth, c.subPixelOffset);
                    }
                },
                axis: (area, range) => {
                    if (_volDisplayMode === 'macd') drawVolMacdAxis(area, range);
                    else drawVolumeAxis(area, range);
                },
                label: (textArea, c) => drawVolSlotLabel(textArea, c),
                // 光标读数：柱状模式与 drawVolume 的 y(v) 互逆（柱子恒从底部长起、
                //   不随翻转视图翻方向）；类MACD 与 drawMacd 的 macdToY 互逆。
                //   格式化分别与对应纵轴同源（formatVolume / formatVolMacdVal）。
                cursorText: (y, area, range) => {
                    if (_volDisplayMode === 'macd') return formatVolMacdVal(_bottomValueAtY(y, area, range));
                    return formatVolume(range.min + (area.y + area.h - y) / area.h * (range.max - range.min));
                },
            },
            macd: {
                id: 'macd',
                tabLabel: () => 'MACD',
                range: (klines) => getMacdRange(klines),
                draw: (area, range, c) => drawMacd(c.klines, area, range, c.barStep, c.macdBarWidth, c.subPixelOffset),
                axis: (area, range) => drawMacdAxis(area, range),
                label: (textArea, c) => drawMacdSlotLabel(textArea, c),
                // 光标读数：与 drawMacd 的 macdToY 互逆；格式与纵轴刻度（toFixed(2)）同源。
                cursorText: (y, area, range) => _bottomValueAtY(y, area, range).toFixed(2),
            },
            rsi: {
                id: 'rsi',
                tabLabel: () => 'RSI',   // chip 用短名（参数写在标签行里，与 MACD 槽同构）
                range: (klines) => getRsiRange(klines),
                draw: (area, range, c) => drawRsi(c.klines, area, range, c.barStep, c.subPixelOffset),
                axis: (area, range) => drawRsiAxis(area, range),
                label: (textArea, c) => drawRsiSlotLabel(textArea, c),
                // 光标读数：与 rsiToY 互逆；数值形式与纵轴刻度一致（两位小数）。
                cursorText: (y, area, range) => _bottomValueAtY(y, area, range).toFixed(2),
            },
            margin: {
                id: 'margin',
                // chip 短名即指标名；正文与价格 MACD 同构，由标签行左端给出。
                tabLabel: () => '两融余额',
                range: (klines) => getMarginMacdRange(klines),
                // 画法完全复用 drawMacd（红绿柱 / 白橙线 / 零线 / 金叉箭头 / 翻转视图），
                // 只换取值来源；与成交额/量类MACD 用同一个注入口，不写第二套画法。
                draw: (area, range, c) => drawMarginMacd(c.klines, area, range,
                                                        c.barStep, c.macdBarWidth, c.subPixelOffset),
                axis: (area, range) => drawMarginMacdAxis(area, range),
                label: (textArea, c) => drawMarginSlotLabel(textArea, c),
                // 光标读数：_bottomValueAtY 已处理翻转视图，单位随两融余额（亿元）。
                cursorText: (y, area, range) => formatMarginMacdVal(_bottomValueAtY(y, area, range)),
            },
        };

        const BOTTOM_ORDER = ['vol', 'macd', 'rsi', 'margin'];   // chip 点击的循环顺序（margin 仅指数日K可用）

        // 槽数随窗口模式：单窗 2 槽、双窗 1 槽（双窗每窗高度已砍半，放不下第 2 槽）。
        const SLOT_COUNT = () => (isDualWindow ? 1 : 2);

        const SLOT_GAP = 0;                            // 槽间像素（0 = 靠 14px 标签行做视觉分隔）

        const CHIP_PAD_X = 6;                          // chip 内左右留白
        const CHIP_H = MACD_TEXT_HEIGHT;               // chip 高度（与标签行同高）
        // RSI 超买 / 超卖阈值的**出厂默认兜底**（用户可在设置抽屉覆盖，见 _rsiOverUser）。
        //   后端 AppUtils.RSI_REF_VALUES 是默认值的权威源，本处兜底与之同值 ——
        //   跨语言同值由 Test/test_scan_rsi_mode.py 钉住（两份同值不视为副本）。
        const RSI_DEFAULT_OVER = 80;
        const RSI_DEFAULT_UNDER = 20;
        // 用户显式配置（localStorage 持久化；null = 该侧未配置 ⇒ 用默认）。
        //   成对校验（0 < 超卖 < 超买 < 100）后写入；随扫描请求传给后端（仅 rsi 模式）。
        let _rsiOverUser = null;
        let _rsiUnderUser = null;
        const RSI_REF_DASH = [1, 3];                   // 三条线统一「细点虚线」：1px 点 + 3px 空隙
        // RSI 参考线：中轴 50 + 超买 / 超卖两条（顺序固定 [中轴, 超买, 超卖]）。
        // ⚠ 参考线 / 纵轴档位 / 分段着色阈值三件派生值由 _applyRsiThresholds()
        //   统一重算 —— 阈值可配后**禁止**在别处二次求值。
        let RSI_REF_VALUES = [50, RSI_DEFAULT_OVER, RSI_DEFAULT_UNDER];
        // RSI 纵轴刻度档位 = 参考线同一组值，只按上→下排序（单一来源，不再写第二遍字面量）。
        //   刻度与参考线因此天然同位：标签画在哪一档，那条虚线就在哪一行。
        let RSI_AXIS_LEVELS = RSI_REF_VALUES.slice().sort((a, b) => b - a);
        // RSI 折线**分段着色**的两个阈值 = 参考线里那一对**阈值线**（同一份 RSI_REF_VALUES
        //   派生，不写第二遍 80 / 20）：≥ 上沿用 MACD 红柱色、≤ 下沿用 MACD 绿柱色、其余白。
        //   ⚠ 取 max / min 只许在**阈值对** `RSI_REF_VALUES.slice(1)`（即 [中轴, 超买, 超卖]
        //   的后两位）上进行 —— 对整个三元组取会把**常量中轴 50** 算进来：
        //   用户把超买配到 50 以下（如 45）时上沿会被顶在 50，与后端按 45 判的扫
        //   描结果两边分叉（反之超卖配到 50 以上同理）。阈值对由 _rsiPairOk / scan_one
        //   保证「超买 > 超卖」。取色只认**值** + 翻转对调（见 rsiColorOf），不读阈值以外的东西。
        let RSI_SEG_OVER = Math.max.apply(null, RSI_REF_VALUES.slice(1));
        let RSI_SEG_UNDER = Math.min.apply(null, RSI_REF_VALUES.slice(1));
        // 阈值配置生效：重算上列三件派生值（调用点 = 启动载入 + 抽屉保存，勿增第三处）
        function _applyRsiThresholds() {
            RSI_REF_VALUES = [50,
                (_rsiOverUser === null) ? RSI_DEFAULT_OVER : _rsiOverUser,
                (_rsiUnderUser === null) ? RSI_DEFAULT_UNDER : _rsiUnderUser];
            // 档位排序后去重：阈值被配到与中轴同值（如超买=50）时档位不印两遍
            RSI_AXIS_LEVELS = RSI_REF_VALUES.slice().sort((a, b) => b - a)
                .filter((v, i, arr) => arr.indexOf(v) === i);
            RSI_SEG_OVER = Math.max.apply(null, RSI_REF_VALUES.slice(1));
            RSI_SEG_UNDER = Math.min.apply(null, RSI_REF_VALUES.slice(1));
        }

        // 双窗口模式逐窗布局参数（fix#1+#2）：
        // 双窗时每个 canvas 高度被砍半，若沿用单窗的 PADDING/GAP 绝对值与 0.2 占比，
        // 固定开销占比放大、MACD 带被严重压扁，波峰波谷难以分辨。
        // 因此双窗时：压缩冗余上下留白与间隔、并把指标区(MACD)占比从 0.2 提到 0.3。
        // 单窗完整沿用原始 PADDING/GAP/VOL_RATIO，避免回归。
        const DUAL_LAYOUT = { top: 10, bottom: 30, gap: 4, volRatio: 0.30 };

        function getLayoutParams() {
            return isDualWindow
                ? DUAL_LAYOUT
                : { top: PADDING.top, bottom: PADDING.bottom, gap: GAP, volRatio: volRatioFor(SLOT_COUNT()) };
        }

        let viewOffset = 0, viewCount = VIEW_COUNT;

        let isDragging = false, dragStartX = 0, dragStartOffset = 0;

        let mouseX = -1, mouseY = -1;

        let _currentClipText = "";

        let _mouseDownX = 0, _mouseDownY = 0;

        // ══ 区间测量（Ctrl + 左键拖拽，天狼50 同款）══════════════════════
        //   _measureRect 拖拽中存「窗口内小数索引 + 价格」（跟手），松手时折算成
        //   「日期 + 相对 K 线中心偏移」（跟 K 线）：期货实时刷新每帧都整份替换
        //   chartData 且视图会跟着最新价右移，只有日期锚点在刷新 / 平移 / 缩放后
        //   仍指同一批 K 线。价差与耗时都是**数据事实**，不该随视口漂移。
        //   null = 无；dragging=true = 拖拽中（虚线框，随鼠标实时变）；
        //   dragging=false = 已松手（框留在图上，实线）。
        let _measureRect = null;
        //   Ctrl 按下那一刻**不建框**，只记待定起点：位移过 MEASURE_MIN_DRAG 才升级
        //   为拖框。否则「Ctrl+点击 = 区间选择起点」会被这个手势抢走（既有功能）。
        let _measurePending = null;
        //   换算基准「像素 ↔ (索引, 价格)」必须与本次渲染逐项一致（barStep 取决于
        //   effectiveCount、subPixelOffset 取决于小数视口）⇒ 渲染侧登记真值、
        //   事件侧只读，绝不另算一遍（否则缩放后框与读数会各自漂移）。
        let _measureGeom = null;
        //   拖框松手后浏览器仍会补发一次 click（落点可能在底部 chip 上）⇒ 吞掉一次，
        //   否则「拉个框」会顺手把底部指标切掉。判据用**一次性 flag**（armed）不用时间窗：
        //   任何真实点击都带自己的 mousedown（先清 flag）；只有拖框尾巴那次 click 与
        //   置位它的 mouseup 同属一对按下/抬起、中间无新 mousedown ⇒ 恰好只吞那一次。
        let _measureClickGuardArmed = false;
        const MEASURE_MIN_DRAG = 4;   // 升级为拖框的最小位移（px），与点击阈同量级

        // ══ 画线工具（同花顺式：线段 / 水平线）═════════════════════
        //   每条线锚定到「数据坐标」：线段存两个 (全局K线索引, 价格) 端点 + 两个
        //   日期锚点 t0/t1（选点/复盘会整批重取数、下标平移，只有日期不变），
        //   水平线只存价格（横向贯穿绘图区，与窗口无关）。渲染时用与 K 线同一套
        //   几何（globalIdxToX / priceToY）转屏幕坐标 ⇒ 平移 / 缩放后仍贴住同一批
        //   K 线与价位。按 symbol|freq 分图存放，切标的 / 周期互不串线。
        let _drawLines = [];          // [{id,key,type,gx0,py0,gx1,py1,t0,t1} | {id,key,type,py}]
        let _drawMode = null;         // null=工具条关闭 | select | segment | horizontal
        let _drawSelected = null;     // 选中的线对象（引用，只在当前图有效）
        let _drawSelMulti = [];       // Shift 多选的其余线（与 _drawSelected 合起来 = 全部选中）
        let _drawDraft = null;        // 绘制中的草稿线（只有倾斜线会建草稿）
        let _drawDrag = null;         // 拖动中的 {ln, g, startGx, startPy, orig}
        let _annDrag = null;          // 拖动中的标注 {items, primaryKey0, klines, g, startX, startY}
        let _drawGeom = null;         // 渲染登记的换算真值（含 globalStart）
        let _drawClickGuardArmed = false;  // 吞掉画线手势尾巴那次 click（不切底部 chip）
        let _drawNextId = 1;
        const DRAW_STORAGE_KEY = 'chan_draw_lines';  // 画线持久化（localStorage，跨重启）
        let _drawToolbarDrag = null;   // 工具条拖拽 { sx, sy, mx, my, w, h, live }（屏幕坐标 + 是否已越过阈值）
        let _drawDateMapCache = null;  // 日期→下标映射缓存 { arr, len, tail, map }
        const DRAW_HIT_PX = 6;        // 命中容差（px）
        const DRAW_MIN_PX = 4;        // 线段短于此像素按误触丢弃

        // 区间选择状态机: IDLE(空闲) | SELECTED_A(已选起点)
        let _rangeSelect = { mode: 'IDLE', startIdx: null, startFreq: null, startSymbol: null };

        let _currentGlobalIdx = -1;

        let _overlayData = null;

        let initialized = false;

        let currentFreq = 'd';       // 当前周期: d=日K, 30m=30分钟

        let lastStockFreq = 'd';     // 股票上下文上次使用的周期（同类切换继承）

        // 2026-10-02：默认由 '5m' 改为 '1m'（产品行为变更，此前无单独评审记录）—— 期货页默认周期。
        let lastFuturesFreq = '1m';  // 期货上下文上次使用的周期（同类切换继承）；默认 1m

        // 双窗口状态
        let isDualWindow = false;

        let dualSubData = null;

        let dualSubFreq = '';

        let dualSubViewOffset = 0, dualSubViewCount = VIEW_COUNT;

        let dualSubMouseX = -1, dualSubMouseY = -1;

        let mainCanvas, mainCtx, subCanvas, subCtx;

        // 翻转视图模式：将上涨行情反转为下跌、下跌反转为上涨（缠论做空视角）
        let _isMirrorMode = false;

        // 股票「止盈止损」图上推演（v1.5 §4）：激活标志 + 后端推演计划
        let _tpslActive = false;
        let _tpslPlan = null;

        // 取消选点菜单项是否可用（有选点且非双窗口；股票复盘态已放开——改L，R保持复盘点）
        let _restartEnabled = false;

        // K线倒计时进度条（快期3风格：右上角红色进度条+剩余时间）
        let _countdownTimer = null;

        let dualSubIsDragging = false, dualSubDragStartX = 0, dualSubDragStartOffset = 0;

        let dualSubMouseDownX = 0, dualSubMouseDownY = 0; // 底部窗口点击坐标

        let _subCurrentGlobalIdx = -1; // 底部窗口当前鼠标指向的全局索引

        let _subClipText = ""; // 底部窗口当前K线信息文本

        let dualHighlightRange = null; // {startIdx, endIdx} 下面窗口高亮范围（灰框）

        let dualRedRange = null;     // {beforeStart, beforeEnd, afterStart, afterEnd} 下面窗口红框范围

        let dualOffscreenState = false; // 状态A：当前鼠标指向的K线对应区间在下面窗口视口外

        let dualNewZsData = null;       // 双窗口新模式：红框内笔计算的新中枢数据 {zs: [...], zs_stars: [...]}

        let dualShowNewZs = false;      // 双窗口新模式：是否绘制新中枢（替代原线段/中枢/买卖点）

        let dualNewZsLeftDate = "";     // 双窗口新模式：上次请求的红框左边界日期（用于去重）

        let dualNewZsRightDate = "";    // 双窗口新模式：上次请求的红框右边界日期（用于去重）

        let dualNewZsFailedKey = "";    // 双窗口新模式：失败请求去重，避免同一红框反复请求

        let activeDualWindow = 'main';   // 当前激活的窗口：'top' 或 'bottom'，控制底部滚动条作用于哪个窗口

        let _ctrlPressed = false;         // Ctrl键是否按下（用于红框计算优化）

        // 文字标注状态
        let annotations = [];          // 当前标注列表: [{date, text, y_offset}]
        // 最近一次**成功**回读标注的 "symbol|freq"：回读失败时靠它决定「保留本地」
        // 还是「清空重绘」（同 key 保留、换 key 清空）。见 loadAnnotations 的 catch。
        let _annLoadedKey = null;

        let _annotationTargetDate = ""; // 右键点击的K线日期

        let _annotationTargetY = 0;     // 右键点击的Y坐标（图表内相对坐标，用于标注定位）

        let _annotationTargetX = 0;     // 右键点击的X坐标（用于菜单定位）

        let _annotationClickTarget = null; // 点中/双击命中的标注对象 {date, text, y_offset}，null表示未命中
        // 标注选中态（2026-12-10 用户口径⑵：与画线共用「主选中 + Shift 多选」范式，
        // 复用工具条「删除」/ Del）。存**稳定键**不存对象引用 —— loadAnnotations()
        // 每次都整体替换 annotations（全是新对象），引用会悬空，键不会；
        // 键 = date+"\u0001"+text，正是后端 action=delete 的匹配口径。
        let _annSelKey = null;         // 主选中标注的键
        let _annSelMulti = [];         // Shift 多选的其余键

        let _annotationEditOldText = "";   // 编辑模式下被修改的旧文字

        let _annotationDialogMode = "add"; // "add" 或 "edit"

        // ===== 日期输入框：按周期切换 date / datetime-local =====
        const INTRADAY_FREQS_JS = ["30m", "15m", "5m", "1m", "15s"];

        // 实时模式（期货/期指 SSE 推送）
        let isRealtimeMode = false;       // 是否处于实时模式

        let realtimeSymbol = null;        // 实时模式下当前品种代码

        let realtimeFreq = null;          // 实时模式下当前周期

        let realtimeStartTime = null;     // 实时模式下选点起始时间

        let realtimeEndTime = null;       // 复盘软断开边界（end_time）
        // 复盘挂起（2026-10-09 用户反馈）：点下复盘 → SSE init 落地之前，chartData 还是
        // **上一份（实时）数据**，末根仍覆盖「现在」⇒ 按数据算出来的倒计时会继续把剩余
        // 秒数走完才消失（实测「还剩 15 秒时选复盘，倒计时照样走到 0 才不见」）。
        // 置 true 期间 `_calcCountdownState` 直接给 null ⇒ **点下复盘即消失**。
        // 复位路径（三条，缺一条就会永久隐藏）：数据落地（两个 init 处理器）、
        // disconnectRealtime（含 init 报错分支）、SSE onerror。
        let replayPending = false;

        let realtimeEventSource = null;   // SSE EventSource 对象

        let realtimeConnected = false;    // SSE 是否已连接

        const COLORS = {
            bg: "#1a1a2e", grid: "rgba(255,255,255,0.04)", text: "#8892b0", textLight: "#a8b2d1",
            up: "#FF3C3C", down: "#00F0F0", bi: "#FFD700",
            crosshair: "rgba(255,255,255,0.3)",
            macdUp: "rgba(255,60,60,0.6)", macdDown: "rgba(0,240,240,0.6)", // 原值: macdUp="rgba(255,68,68,0.6)", macdDown="rgba(0,221,0,0.6)"
            dif: "#FFFFFF", dea: "#F77F00", // 原值: dea="#FFD700"
            rsi: "#FFFFFF", // RSI 折线——与 MACD 白线（COLORS.dif）同色；守卫用例钉住两者相等
        };

        // ===== K线倒计时进度条（快期3风格） =====
        let _countdownBounds = null; // 上窗/单窗倒计时区域边界，用于增量更新

        let _subCountdownBounds = null; // 下窗倒计时区域边界，用于增量更新

        // ============================================================
        // 股票买卖点扫描（逐只扫描，实时进度，可中断）
        // ============================================================
        let _scanRunning = false;

        let _scanAborted = false;

        let _scanTaskId = null; // 当前批量扫描 task_id（中止时立即经 /api/stocks/scan/{task_id}/cancel 传播）

        let _scanMode = "ann"; // "ann" = 标注扫描, "ma" = 均线分类扫描, "fangliang" = 放量扫描, "lianzhang" = 连涨扫描, "rsi" = RSI 超买超卖扫描, "fx_d" = 底分型扫描, "pepb" = PE-Band 触底扫描, "bsp" = 买卖点扫描, "backtest" = 回测扫描

        let _scanRecentDays = 1; // 最近N根K线，默认1

        let _scanSources = ["zxg"]; // 多选：["zxg", "page_index", "tdxhy2", "tdxhy3", "tdxgn"]

        let _scanFreq = "d"; // 扫描周期，默认日K

        // 流通市值过滤下限（亿）。null = 未配置：请求不带该参数，阈值由后端
        // app_config.SCAN_MIN_FLOAT_MC 兜底（单一事实源在后端，前端不再写死默认值）；
        // 0 = 不过滤。用户在设置抽屉显式设置后存 localStorage 并随请求传入。
        let _scanMinFloatMc = null;
        // /api/health 下发的后端默认值（SCAN_MIN_FLOAT_MC），仅作输入框 placeholder 与「未配置」语义，
        // 不覆盖用户显式设置值。
        let _scanMinFloatMcServer = null;

        // 放量扫描的比较窗口根数：SSOT 在后端 app_config.SCAN_FANGLIANG_WINDOW_BARS
        // （App/AppScan.py 的 fangliang 分支据此取前窗峰值）。前端**只在口径披露
        // 文案里引用它**，绝不参与判定；经 /api/health 的 config 下发（同
        // _scanMinFloatMcServer 的手法）。null = 尚未拉到 ⇒ 文案回落中性的
        // 「前述比较窗口」，不编造 120 —— 写死数字等于在前端复制一份口径。
        let _scanFangliangWindowBars = null;

        let _dateKeyArrow = false, _dateKeyEnter = false, _dateManualTyping = false;
        // 「切换到建议合约」后要直接落在哪一天 {symbol, endTime}：loadStock 据此
        // **以该日为右端加载**（方式C：L = 该日往前 N 根），而不是先方式A 冷启动。
        // 放闭包变量而非 window 全局 —— window API 面是冻结契约（phase6 ③ 守护）。
        let _pendingFuturesReplay = null;

        let _dateInputTriggered = false;   // input 已触发 gotoDate，change 跳过

        let _dateFocusOriginal = "";       // onfocus 保存的原始值，用于 blur 恢复

        let _datePickerInteracted = false; // datetime-local picker 中用户有过交互，blur 时不恢复原始值

        let _datePickerInputCount = 0;     // datetime-local picker 打开后真实交互次数

        // 「取消复盘」意图：与日历「今天」走**同一条** wantLive 路径（都是重连不带 end_time），
        // 但语义不同 —— 要的是「退出复盘、看该合约最新一根」，不是「今天的行情」。
        // 已交割合约（如 CFFEX.IF2410）上两者必须分开：前者静默回到该合约末根是对的，
        // 后者必须报 A″（今天无该合约行情 + 切换到当前主力），否则图表被静默挪到两年前。
        let _cancelReplayIntent = false;

        // (期货复盘边界 _futuresRealtimeBorderDate 已随左右箭头删除：复盘统一由 gotoDate/SSE 承载)

        const HISTORY_KEY = "chan_stock_history";

        const MAX_HISTORY = 20;

        // 固定快捷入口：常驻历史列表顶部，不参与保存/删除/清除
        // 前 7 项为五大核心指数+创业板+科创50；后 4 项为 CFFEX 四大期指主连（排序按用户要求）
        const FIXED_INDICES = [
            {code: "sh000001", name: "上证指数"},
            {code: "sz399001", name: "深证成指"},
            {code: "sh000300", name: "沪深300"},
            {code: "sh000905", name: "中证500"},
            {code: "sh000852", name: "中证1000"},
            {code: "sz399006", name: "创业板指"},
            {code: "sh000688", name: "科创50"},
            {code: "KQ.m@CFFEX.IF", name: "沪深300主连"},
            {code: "KQ.m@CFFEX.IH", name: "上证50主连"},
            {code: "KQ.m@CFFEX.IC", name: "中证500主连"},
            {code: "KQ.m@CFFEX.IM", name: "中证1000主连"},
        ];

        const FIXED_CODES = new Set(FIXED_INDICES.map(x => normalizeCode(x.code)));

        let searchTimer = null;

        let searchResults = [];

        let selectedIndex = -1;

// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] KLineChart —— K线图表组件（渲染引擎 / 坐标系 / 交互 / 倒计时）

        // 成交额/量显示模式的唯一写入点：赋值 → 落盘 → 重绘一次做完。
        // 抽屉单选项已移除，当前入口只有 vol 槽绘图窗双击；保留这个收敛点，
        // 避免以后加第二个入口时把这三行复制一遍。
        function setVolDisplayMode(mode) {
            const next = (mode === 'macd') ? 'macd' : 'bar';
            if (next === _volDisplayMode) return;
            _volDisplayMode = next;
            saveOverlaySettings();
            render();
        }

        function toggleVolDisplayMode() {
            setVolDisplayMode(_volDisplayMode === 'macd' ? 'bar' : 'macd');
        }

// ══════════════════════════════════════════════════════════════════

        // 股票双窗：下窗视口对齐上窗视口「首末K线时间范围」：
        //   - _parseViewDate：日期型(仅日期)按当日 00:00(左)/23:59:59(右) 归一，日内按原时刻；
        //   - alignDualSubViewport：把下窗视口 [dualSubViewOffset, +dualSubViewCount]
        //     重算为上窗当前视口时间范围内对应下窗K线；下窗数据不足则降为「全量加载与显示」；
        //   - key 守卫：仅上窗视口(viewOffset/viewCount)或下窗数据变化时重算，
        //     避免悬停/常规重绘把下窗独立缩放/平移打回。
        let _alignedSubRef = null, _alignedSubTs = null, _lastAlignKey = '';
        function _parseViewDate(ds, forEnd) {
            const d = ds.length === 10
                ? new Date(ds.replace(/\//g, "-") + (forEnd ? "T23:59:59.999" : "T00:00:00.000"))
                : new Date(ds.replace(/\//g, "-").replace(" ", "T"));
            return d.getTime();
        }
        function alignDualSubViewport() {
            if (!isDualWindow || !dualSubData || !dualSubData.klines
                || !chartData || !chartData.klines) return;
            // 期货双窗不参与对齐（保持独立视口）
            if (chartData.meta && chartData.meta.market === 'futures') return;
            const sK = dualSubData.klines, mK = chartData.klines;
            if (!mK.length || !sK.length) return;
            if (dualSubData !== _alignedSubRef) {
                _alignedSubRef = dualSubData;
                _alignedSubTs = sK.map(k => _parseViewDate(k.date, false));
                _lastAlignKey = ''; // 新数据必须先重算一次
            }
            const key = viewOffset + ':' + viewCount;
            if (key === _lastAlignKey) return;
            _lastAlignKey = key;
            let firstIdx = Math.max(0, Math.floor(viewOffset));
            let lastIdx = firstIdx + Math.floor(viewCount) - 1;
            if (lastIdx >= mK.length) lastIdx = mK.length - 1;
            if (firstIdx > lastIdx) return;
            const startD = _parseViewDate(mK[firstIdx].date, false);
            const endD = _parseViewDate(mK[lastIdx].date, true);
            const ts = _alignedSubTs;
            let lo = 0, hi = ts.length;
            while (lo < hi) { const mid = (lo + hi) >> 1; if (ts[mid] < startD) lo = mid + 1; else hi = mid; }
            const sFirst = (lo < ts.length) ? lo : -1;
            lo = 0; hi = ts.length;
            while (lo < hi) { const mid = (lo + hi) >> 1; if (ts[mid] <= endD) lo = mid + 1; else hi = mid; }
            const sLast = lo - 1;
            if (sFirst < 0 || sLast < 0 || sFirst > sLast) {
                dualSubViewOffset = 0;
                dualSubViewCount = sK.length; // 下窗无法对齐上窗范围 -> 降为全量
                return;
            }
            dualSubViewOffset = sFirst;
            dualSubViewCount = sLast - sFirst + 1;
        }

        // 从 localStorage 恢复叠加层开关状态
        function loadOverlaySettings() {
            try {
                const raw = localStorage.getItem('chan_overlay_settings');
                if (!raw) return;
                const s = JSON.parse(raw);
                if (typeof s.showBi === 'boolean') showBi = s.showBi;
                if (typeof s.showFx === 'boolean') showFx = s.showFx;
                if (typeof s.showZs === 'boolean') showZs = s.showZs;
                if (typeof s.showSeg === 'boolean') showSeg = s.showSeg;
                if (typeof s.showBsp === 'boolean') showBsp = s.showBsp;
                if (typeof s.showBiIdx === 'boolean') showBiIdx = s.showBiIdx;
                // 槽位：新键优先；旧键（布尔 showVolume / showSubVolume）保留迁移 ——
                // 第 1 槽沿用旧选择（false → 'macd'、true → 'vol'），第 2 槽补 'rsi'，
                // 使升级后"原来在看的那个指标还在原位"，同时直接获得同屏 RSI 的能力。
                if (Array.isArray(s.bottomSlots)) {
                    const validSlots = s.bottomSlots.filter(id => BOTTOM_INDICATORS[id]).slice(0, 2);
                    if (validSlots.length) _bottomSlots = validSlots;
                } else if (typeof s.showVolume === 'boolean') {
                    _bottomSlots = [s.showVolume ? 'vol' : 'macd', 'rsi'];
                }
                if (Array.isArray(s.subBottomSlots)) {
                    const validSub = s.subBottomSlots.filter(id => BOTTOM_INDICATORS[id]).slice(0, 2);
                    if (validSub.length) _subBottomSlots = validSub;
                } else if (typeof s.showSubVolume === 'boolean') {
                    _subBottomSlots = [s.showSubVolume ? 'vol' : 'macd'];
                }
                if (s.volDisplayMode === 'bar' || s.volDisplayMode === 'macd') _volDisplayMode = s.volDisplayMode;
                if (s.bspFilter && typeof s.bspFilter === 'object') {
                    for (var k in s.bspFilter) { bspFilter[k] = s.bspFilter[k]; }
                }
                if (s.maPeriods && typeof s.maPeriods === 'object') {
                    for (var p in s.maPeriods) { maPeriods[p] = s.maPeriods[p]; }
                }
                if (typeof s.logScale === 'boolean') _logScale = s.logScale;
            } catch(e) {}
        }

        // 保存叠加层开关状态到 localStorage
        function saveOverlaySettings() {
            try {
                const s = {
                    showBi: showBi, showFx: showFx,
                    showZs: showZs, showSeg: showSeg, showBsp: showBsp, showBiIdx: showBiIdx,
                    bottomSlots: _bottomSlots,
                    subBottomSlots: _subBottomSlots,
                    volDisplayMode: _volDisplayMode,
                    bspFilter: bspFilter,
                    maPeriods: maPeriods,
                    logScale: _logScale
                };
                localStorage.setItem('chan_overlay_settings', JSON.stringify(s));
            } catch(e) {}
        }

        function getShowMa() { return Object.keys(maPeriods).some(function(p){ return maPeriods[p]; }); }

        // 图层键 → 状态变量（唯一映射表：抽屉复选框的 value 与 toggleOverlay(type)
        // 共用同一组键；未知 type 返回 null / false，调用方据此判"这条入口不存在"，
        // 不静默改状态）。
        //   fx → showFx   bi → showBi   seg → showSeg   zs → showZs   bsp → showBsp
        //   biidx → showBiIdx —— 笔编号不是独立图层，而是「笔」的子开关（只画笔的序号）。
        //   2026-11-20 从「其他 → 显示笔索引编号」并入「图层显示」，为的是共用同一个
        //   回填点与同一个写入点；它的 value 与持久化键名因此不同名，映射只此一处。
        function _overlayGet(type) {
            if (type === "fx") return showFx;
            if (type === "bi") return showBi;
            if (type === "biidx") return showBiIdx;
            if (type === "seg") return showSeg;
            if (type === "zs") return showZs;
            if (type === "bsp") return showBsp;
            return null;
        }
        function _overlaySet(type, on) {
            if (type === "fx") showFx = !!on;
            else if (type === "bi") showBi = !!on;
            else if (type === "biidx") showBiIdx = !!on;
            else if (type === "seg") showSeg = !!on;
            else if (type === "zs") showZs = !!on;
            else if (type === "bsp") showBsp = !!on;
            else return false;
            return true;
        }

        // 按当前状态回填「显示设置」抽屉里的图层复选框。
        // 2026-11-20：这 5 个开关原先是顶栏常驻按钮（≈260–310px，窄屏把「设置/刷新」
        // 挤出横向视野），搬进抽屉后同步目标从 .active 变成 checkbox，函数随之改名
        // （旧名 applyOverlayButtonStates，已无按钮可同步，留旧名会误导后来者）。
        // 同日「其他 → 显示笔索引编号」也搬进这一格（笔编号 / biidx），因此它是抽屉里
        // 6 个复选框的唯一回填点 —— 别在 openBspSettings 里再给某一个开特判。
        function syncOverlayControls() {
            var cbs = document.querySelectorAll('#bsp-filter-dialog input[name="overlay-layer"]');
            for (var i = 0; i < cbs.length; i++) {
                cbs[i].checked = !!_overlayGet(cbs[i].value);
            }
        }

        // 辅助函数：30分钟K线显示时间
        function getKlineEndTime(dateStr, showSeconds) {
            const parts = dateStr.split(/[-\/\s:]/);
            const yy = parts[0].slice(2);
            const mm = parts[1];
            const dd = parts[2];
            const hh = parts[3];
            const min = parts[4];
            const ss = parts[5];
            if (showSeconds && ss !== undefined) {
                return `${yy}/${mm}/${dd} ${hh}:${min}:${ss}`;
            }
            return `${yy}/${mm}/${dd} ${hh}:${min}`;
        }

        // 双窗口：上面周期 -> 下面周期映射（默认配对）
        function getDualSubFreq(mainFreq) {
            // 股票周期映射
            if (mainFreq === 'w') return 'd';
            if (mainFreq === 'd') return '30m';
            if (mainFreq === '30m') return '5m';
            if (mainFreq === '15m') return '5m';
            // 期货周期映射（股票5m无对应，期货5m→1m）
            if (mainFreq === '5m') return '1m';
            if (mainFreq === '1m') return '15s';
            return null; // 5m(股票)/15s(期货)无对应
        }

        // 股票双窗口配对空间（配对放宽至 9 对，与后端 _STOCKS_DUAL_PAIRS 同口径）
        // 上窗周期 → 可选下窗周期集合；getDualSubFreq 返回其中的默认配对
        const STOCKS_DUAL_PAIRS_JS = {
            'w':   ['d', '30m', '15m', '5m'],
            'd':   ['30m', '15m', '5m'],
            '30m': ['15m', '5m'],
            '15m': ['5m'],
            // 5m 为股票最小周期，无下窗可选（与期货 15s 同语义）
        };

        // 校验股票双窗配对（P2：上窗须严格大于下窗且在配对空间内）
        function isValidStockDualPair(mainFreq, subFreq) {
            const subs = STOCKS_DUAL_PAIRS_JS[mainFreq];
            return !!(subs && subFreq && subs.indexOf(subFreq) >= 0);
        }

        // 期货双窗口配对空间（与后端 AppSSE._FUTURES_DUAL_PAIRS 同表、同口径）
        // 内容等价于「严格更小即可」的全部组合——显式登记是为了配对校验与可选集提示，
        // 不收紧任何现有组合。**改这张表必须同步后端 _FUTURES_DUAL_PAIRS。**
        const FUTURES_DUAL_PAIRS_JS = {
            '30m': ['15m', '5m', '1m', '15s'],
            '15m': ['5m', '1m', '15s'],
            '5m':  ['1m', '15s'],
            '1m':  ['15s'],
            // 15s 为期货最小周期，无下窗可选（与股票 5m 同语义）
        };

        // 校验期货双窗配对（与 isValidStockDualPair 同实现，只是表不同）
        function isValidFuturesDualPair(mainFreq, subFreq) {
            const subs = FUTURES_DUAL_PAIRS_JS[mainFreq];
            return !!(subs && subFreq && subs.indexOf(subFreq) >= 0);
        }

        // 双窗口：获取上面窗口某根K线对应的灰框边界（子级别K线时间字符串）
        // 通用方案：利用相邻K线时间，不依赖周期长度假设
        //   期货：K线时间=开始时间。左边界=当前时间X，右边界=(下一根时间Y - bottom_sec)
        //   股票：K线时间=结束时间。左边界=(上一根时间Y + bottom_sec)，右边界=当前时间X
        //         日期型K线（如d/w）无时分秒，解析时视为当日结束时刻(23:59:59)
        // 返回 {start: string|null, end: string|null}，null 表示边界在数据范围外
        function getMainKlineTimeRange(kline, idx, klines, isFutures, subFreq) {
            const subSec = FREQ_SEC_MAP_JS[subFreq];
            if (!subSec) return null;
            const dateLen = kline.date.length;  // 19=含秒, 16=含分, 10=仅日期
            function fmt(d) {
                const y = d.getFullYear();
                const mo = String(d.getMonth() + 1).padStart(2, '0');
                const da = String(d.getDate()).padStart(2, '0');
                if (dateLen >= 19) {
                    const h = String(d.getHours()).padStart(2, '0');
                    const mi = String(d.getMinutes()).padStart(2, '0');
                    const s = String(d.getSeconds()).padStart(2, '0');
                    return `${y}/${mo}/${da} ${h}:${mi}:${s}`;
                } else if (dateLen >= 16) {
                    const h = String(d.getHours()).padStart(2, '0');
                    const mi = String(d.getMinutes()).padStart(2, '0');
                    return `${y}/${mo}/${da} ${h}:${mi}`;
                }
                return `${y}/${mo}/${da}`;
            }
            function parse(ds) {
                // 日期型K线（仅日期）→ 视为当日结束时刻 23:59:59.999
                if (ds.length === 10) return new Date(ds.replace(/\//g, "-") + "T23:59:59");
                return new Date(ds.replace(/\//g, "-").replace(" ", "T"));
            }
            if (isFutures) {
                // 期货：左边界 = 当前K线时间X（精确匹配）
                const start = kline.date;
                // 右边界 = (下一根K线时间Y - sub_sec) 记为Z
                let end = null;
                if (idx + 1 < klines.length) {
                    const nextD = parse(klines[idx + 1].date);
                    const endD = new Date(nextD.getTime() - subSec * 1000);
                    end = fmt(endD);
                }
                return { start, end };
            } else {
                // 股票：左边界 = (上一根K线时间Y + sub_sec) 记为Z
                let start = null;
                if (idx > 0) {
                    const prevD = parse(klines[idx - 1].date);
                    const startD = new Date(prevD.getTime() + subSec * 1000);
                    start = fmt(startD);
                }
                // 右边界 = 当前K线时间X（精确匹配）
                const end = kline.date;
                return { start, end };
            }
        }

        // 双窗口：根据上面窗口鼠标位置计算下面窗口高亮范围
        function calcGrayRange(topMouseX) {
            if (!isDualWindow || !dualSubData || !chartData) return null;
            const area = getChartArea();
            const klines = getVisibleKlines();
            if (!klines.length) return null;
            const effectiveCount = klines.length < viewCount ? klines.length : viewCount;
            const barStep = area.w / effectiveCount;
            const subPixelOffset = (viewOffset - Math.floor(viewOffset)) * barStep;
            const idx = Math.floor((topMouseX - area.x + subPixelOffset) / barStep);
            if (idx < 0 || idx >= klines.length) return null;
            const mainKline = klines[idx];
            const subKlines = dualSubData.klines;
            let startIdx = -1, endIdx = -1;
            // 优先使用 sub_kl_times（后端多级别CChan返回的子级别K线时间列表）
            if (mainKline.sub_kl_times && mainKline.sub_kl_times.length > 0) {
                const subTimes = mainKline.sub_kl_times;
                const firstTime = subTimes[0];
                const lastTime = subTimes[subTimes.length - 1];
                for (let i = 0; i < subKlines.length; i++) {
                    const bk = subKlines[i];
                    if (bk.date >= firstTime && startIdx === -1) startIdx = i;
                    if (bk.date <= lastTime) endIdx = i;
                }
            } else {
                // 通用方案：利用相邻K线时间精确计算灰框边界
                const isFutures = chartData && chartData.meta && chartData.meta.market === 'futures';
                const timeRange = getMainKlineTimeRange(mainKline, idx, klines, isFutures, dualSubFreq);
                if (!timeRange) return null;
                // 左边界：用 >= 匹配（字符串比较对 ISO 日期天然正确）
                if (timeRange.start) {
                    for (let i = 0; i < subKlines.length; i++) {
                        if (subKlines[i].date >= timeRange.start) { startIdx = i; break; }
                    }
                }
                // 右边界：用前缀匹配（兼容 d→30m 等跨格式场景），回退 <=
                if (timeRange.end) {
                    const endLen = timeRange.end.length;
                    for (let i = subKlines.length - 1; i >= 0; i--) {
                        if (subKlines[i].date.slice(0, endLen) === timeRange.end) { endIdx = i; break; }
                    }
                    if (endIdx === -1) {
                        for (let i = 0; i < subKlines.length; i++) {
                            if (subKlines[i].date <= timeRange.end) endIdx = i;
                        }
                    }
                }
                // 边界在数据范围外：用首/尾替代
                if (timeRange.start === null && startIdx === -1) startIdx = 0;
                if (timeRange.end === null && endIdx === -1) endIdx = subKlines.length - 1;
            }
            // 下面窗口数据中没有匹配的K线（上面K线日期超出了下面数据范围）
            if (startIdx === -1) {
                // 用上面K线日期与下面数据首尾日期比较来判断方向
                const topDate = new Date(mainKline.date.replace(/\//g, "-").replace(" ", "T"));
                const subFirstDate = new Date(subKlines[0].date.replace(/\//g, "-").replace(" ", "T"));
                const subLastDate = new Date(subKlines[subKlines.length - 1].date.replace(/\//g, "-").replace(" ", "T"));
                if (topDate < subFirstDate) {
                    return { startIdx: -1, endIdx: -1, isVisible: false, isLeft: true, isRight: false };
                } else if (topDate > subLastDate) {
                    return { startIdx: -1, endIdx: -1, isVisible: false, isLeft: false, isRight: true };
                }
                return null;
            }
            // 判断高亮范围是否在下面窗口当前视口内
            const subGlobalStart = Math.max(0, Math.floor(dualSubViewOffset));
            const subGlobalEnd = subGlobalStart + dualSubViewCount;
            const isVisible = (startIdx < subGlobalEnd && endIdx >= subGlobalStart);
            const isLeft = endIdx < subGlobalStart;   // 整个区间在视口左边
            const isRight = startIdx >= subGlobalEnd;
            let redRange = null;
            if (_ctrlPressed) {
                try {
                    redRange = calcRedRange(mainKline, subKlines, startIdx, endIdx);
                } catch (e) {
                    console.error("[红框] calcRedRange异常:", e);
                    window._lastCalcRedRangeError = String(e);
                }
            }
            return { startIdx, endIdx, isVisible, isLeft, isRight, redRange };
        }

        // 双窗口红框：鼠标指向上面K线所属笔的外沿区间（分型左肩→右肩）
        // 注意：使用 chartData.bis（复数），JSON 字段名是 "bis"
        function calcRedRange(mainKline, subKlines, grayStart, grayEnd) {
            if (!chartData || !chartData.bis || !chartData.bis.length) {
                window._lastRedFrameStatus = { state: "SKIP", reason: "chartData或bis为空" };
                updateRedFrameDebug();
                return null;
            }
            const d = mainKline.date;
            let bi = null;
            // 找到mainKline所属的笔（交界处归属右边）
            for (let i = 0; i < chartData.bis.length; i++) {
                const b = chartData.bis[i];
            if (d >= b.sdt && d < b.edt) { bi = b; break; }
            }
            if (!bi) {
                for (let i = chartData.bis.length - 1; i >= 0; i--) {
            if (d === chartData.bis[i].edt) { bi = chartData.bis[i]; break; }
                }
            }
            if (!bi) {
                window._lastRedFrameStatus = { state: "SKIP", reason: "未找到所属笔", topDate: d, biCount: chartData.bis.length };
                updateRedFrameDebug();
                return null;
            }
            const aDt = bi.fx_a_sub_dt || bi.fx_a_raw_dt, bDt = bi.fx_b_sub_dt || bi.fx_b_raw_dt;
            if (!aDt || !bDt) {
                window._lastRedFrameStatus = { state: "SKIP", reason: "fx_a或fx_b为空", sdt: bi.sdt, edt: bi.edt };
                updateRedFrameDebug();
                return null;
            }
            // fx_a_sub_dt / fx_b_sub_dt 是后端从分型原始K线对应的次级别序列边界直接算出的
            // 双窗口下直接就是次级别K线时间，>= / <= 精确匹配即可
            const aLen = aDt.length, bLen = bDt.length;
            let aIdx = -1, bIdx = -1;
            const subFirstDate = subKlines[0].date.slice(0, aLen);
            const subLastDate = subKlines[subKlines.length - 1].date.slice(0, bLen);
            for (let i = 0; i < subKlines.length; i++) {
                const bk = subKlines[i];
                // A: 红框左边界（次级别第一根）
                if (aIdx === -1 && bk.date.slice(0, aLen) >= aDt) aIdx = i;
                // B: 红框右边界（次级别最后一根）
                if (bk.date.slice(0, bLen) <= bDt) bIdx = i;
            }
            // 参照灰框处理：笔区间完全在底部数据范围之外 → 不显示红框，返回null
            if (aIdx === -1 && bIdx === -1) {
                if (aDt > subLastDate) {
                    window._lastRedFrameStatus = { state: "SKIP", reason: "笔区间在底部数据右侧", aDt: aDt, bottomLast: subLastDate };
                } else if (bDt < subFirstDate) {
                    window._lastRedFrameStatus = { state: "SKIP", reason: "笔区间在底部数据左侧", bDt: bDt, bottomFirst: subFirstDate };
                } else {
                    window._lastRedFrameStatus = { state: "SKIP", reason: "笔区间无匹配", aDt: aDt, bDt: bDt };
                }
                updateRedFrameDebug();
                return null;
            }
            // 部分重叠：aIdx 或 bIdx 为 -1 时，截断到可见范围
            if (aIdx === -1) aIdx = 0;
            if (bIdx === -1) bIdx = subKlines.length - 1;
            if (aIdx > bIdx) {
                window._lastRedFrameStatus = { state: "SKIP", reason: "aIdx>bIdx", aIdx: aIdx, bIdx: bIdx };
                updateRedFrameDebug();
                return null;
            }
            // 红框时间：使用下方K线时间（精确到分钟），确保30m/5m图表显示完整时间
            const leftDate = subKlines[aIdx].date;
            const rightDate = subKlines[bIdx].date;
            // before: 笔区间在灰框之前的部分 [aIdx, grayStart-1]
            const beforeStart = aIdx, beforeEnd = Math.min(grayStart - 1, bIdx);
            // after: 笔区间在灰框之后的部分 [grayEnd+1, bIdx]
            const afterStart = grayEnd + 1, afterEnd = bIdx;
            const result = {
                beforeStart, beforeEnd,
                afterStart, afterEnd,
                hasBefore: (beforeEnd >= beforeStart),
                hasAfter: (afterEnd >= afterStart),
                leftDate: leftDate,    // 红框左边沿K线时间（下方窗口，精确到分钟）
                rightDate: rightDate,  // 红框右边沿K线时间
                aIdx: aIdx,            // 红框整体左边界（下方窗口全局索引）
                bIdx: bIdx,            // 红框整体右边界（下方窗口全局索引）
            };
            window._lastRedFrameStatus = { state: "OK", reason: "calcRedRange成功", before: result.hasBefore, after: result.hasAfter, aIdx: aIdx, bIdx: bIdx, grayStart: grayStart, grayEnd: grayEnd, leftDate: result.leftDate, rightDate: result.rightDate };
            updateRedFrameDebug();
            return result;
        }

        function initCanvas() {
            const container = document.getElementById("chart-container");
            canvas = document.createElement("canvas");
            container.appendChild(canvas); ctx = canvas.getContext("2d");
            mainCanvas = canvas; mainCtx = ctx;
            resizeCanvas();
            // 立即用背景色填充 canvas，防止加载期间透出浏览器默认白底
            const w = canvas.clientWidth, h = canvas.clientHeight;
            const dpr = window.devicePixelRatio || 1;
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.fillStyle = COLORS.bg;
            ctx.fillRect(0, 0, w, h);
            window.addEventListener("resize", () => { resizeCanvas(); render(); });
            // 上面窗口事件
            canvas.addEventListener("wheel", onWheel, { passive: false });
            canvas.addEventListener("mousedown", onMouseDown);
            canvas.addEventListener("mousemove", onMouseMove);
            canvas.addEventListener("mouseup", onMouseUp);
            canvas.addEventListener("mouseleave", onMouseLeave);
            canvas.addEventListener("contextmenu", onContextMenu);
            // 底部指标区槽位 chip：单击沿 BOTTOM_ORDER 切换该槽的指标
            canvas.addEventListener("click", function(e) {
                if (!chartData) return;
                // 拖框松手后浏览器会补发一次 click（落点可能压在 chip 上）⇒ 吞一次
                // （一次性 flag：消费即复位，不影响下一个真实点击）
                if (_measureClickGuardArmed) { _measureClickGuardArmed = false; return; }
                if (_drawClickGuardArmed) { _drawClickGuardArmed = false; return; }
                // 双击的第二次点击（click.detail > 1）不重复切换 —— 浏览器必然先发
                // 两次 click 才发 dblclick；不看 detail 会让双击 chip 连切两位。
                if (e.detail > 1) return;
                const rect = canvas.getBoundingClientRect();
                const slot = hitBottomSlotChip(e.clientX - rect.left, e.clientY - rect.top);
                if (slot >= 0) cycleBottomSlot(slot);
            });
            canvas.addEventListener("dblclick", function(e) {
                if (!chartData) return;
                const rect = canvas.getBoundingClientRect();
                const clickX = e.clientX - rect.left;
                const clickY = e.clientY - rect.top;
                const area = getChartArea();
                // 0. 底部指标区：vol 槽绘图窗内双击切显示模式；其余位置仍只做命中拦截。
                //    单窗与双窗下窗共用 handleBottomAreaDblClick，几何各自同源；
                //    这一层拦截不能删，否则双击会落到底下的恢复全视图逻辑。
                //    但这一层拦截必须留着 —— 否则会落到底下的"双击空白处 → 恢复全视图"。
                if (handleBottomAreaDblClick(clickX, clickY, area)) return;
                // 1. 只在K线主图区域内有效（下沿用 >= ：主图下沿恰好等于底带上沿，
                //    交给上面那段处理，不让它去参与K线命中测试）
                if (clickX < area.x || clickX > area.x + area.w ||
                    clickY < area.y || clickY >= area.y + area.h) {
                    return;
                }
                // 1.5 工具条开着且双击落在标注框上 ⇒ 改文字
                //     （原右键「修改标注」的唯一替代入口：标注的增删已上工具条，
                //      改字留在这个自然手势上。只在工具条开着时接管，免得顶掉下面的
                //      「双击分型 K 线 = 手选进入段」与「双击空白 = 恢复全视图」）
                if (_drawMode) {
                    const annHitDbl = _drawGeom ? _annHitTest(clickX, clickY, _drawGeom) : null;
                    if (annHitDbl) {
                        _annSelKey = _annKeyOf(annHitDbl);
                        _annSelMulti = [];
                        _annotationClickTarget = annHitDbl;
                        window.annotationEditAnnotation();
                        return;
                    }
                }
                // 2. 计算当前可见K线和参数
                const klines = getVisibleKlines();
                if (!klines.length) return;
                const priceRange = getPriceRange(klines);
                const effectiveCount = klines.length < viewCount ? klines.length : viewCount;
                const barStep = area.w / effectiveCount;
                const barWidth = Math.max(1, barStep * 0.7);
                const subPixelOffset = (viewOffset - Math.floor(viewOffset)) * barStep;
                // 3. 检查是否落在任何K线的[high,low]矩形内，同时检查是否是笔交汇点（分型）
                let clickedOnKline = false;
                let clickedBiIdx = -1;
                for (let i = 0; i < klines.length; i++) {
                    const k = klines[i];
                    const x = area.x + barStep * i + barStep / 2 - subPixelOffset;
                    const highY = priceToY(k.high, area, priceRange);
                    const lowY = priceToY(k.low, area, priceRange);
                    const halfW = barWidth / 2;
                    if (clickX >= x - halfW && clickX <= x + halfW &&
                        clickY >= highY && clickY <= lowY) {
                        clickedOnKline = true;
                        // 通过笔数据判断交汇点：双击K线日期 == 某笔edt == 下一笔sdt
                        const globalStart = Math.max(0, Math.floor(viewOffset));
                        const globalIdx = globalStart + i;
                        const kline = chartData.klines[globalIdx];
                        if (kline) {
                            let dateStr = kline.date;
                            for (let j = 0; j < chartData.bis.length - 1; j++) {
                                if (chartData.bis[j].edt === dateStr && chartData.bis[j + 1].sdt === dateStr) {
                                    clickedBiIdx = j + 1;
                                    break;
                                }
                            }
                        }
                        break;
                    }
                }
                // 复盘态选点：四场景全放开（股票/期货 × 单窗/双窗，一致原则）——
                // 选点=改焦点窗 L，R 保持复盘点（请求带 end_date）
                // 双窗选点规则（股票/期货一致）：上下窗各自可选点，按各自周期列
                // 存 CSV；选点 = 改焦点窗 L，另一窗 L 不受牵动（各自冻结）。
                // 上窗选点 → 后端保存T → 重连双窗SSE带 start_time=T（下窗 L 取
                // CSV(sub 列)，不跟随上窗）
                // 4. 如果双击落在分型K线上且找到对应笔，手选进入段
                if (clickedBiIdx >= 0) {
                    // 焦点窗跟随双击所在窗（与下窗分支对称）：上窗选点即以
                    // 上窗为焦点，供「取消选点」按焦点窗清列——焦点与选点不
                    // 同源时会清错列（选了下窗列却清上窗列）。
                    if (isDualWindow) { activeDualWindow = 'main'; updateActiveWindowClass(); }
                    // 引擎运行中拦截：选点写 CSV，影响引擎下次重连的行情窗口（四类拦截之一）
                    if (autoOrderRunning && isFuturesMode()) {
                        showAlert('交易引擎运行中，请先关闭，再选点');
                        return;
                    }
                    const code = chartData.meta.symbol;
                    const freq = currentFreq;
                    const isFutures = chartData.meta.market === 'futures';
                    document.getElementById("loading").classList.remove("hidden");
                    document.querySelector(".loading-text").textContent = "正在手选进入段...";
                    // 股票双窗选点：上窗选点带双窗上下文，
                    // 后端销毁双窗两键缓存并按双窗路径重建（响应含 data.sub）
                    const dualQuery = (isDualWindow && !isFutures)
                        ? "&dual=1&main_freq=" + currentFreq + "&sub_freq=" + dualSubFreq : "";
                    // 复盘态选点（四场景全放开）：带当前复盘点，后端重建 [选点, 复盘点]（改L不改R）
                    const _replayEndMain = (chartData.meta && chartData.meta.is_replay && chartData.klines && chartData.klines.length > 0)
                        ? inputDateToApi(klineDateToInput(chartData.klines[chartData.klines.length - 1].date, freq), freq)
                        : null;
                    const replayEndQuery = _replayEndMain ? "&end_date=" + encodeURIComponent(_replayEndMain) : "";
                    // 视图左边界 L（期货专用）：定位窗口必须与前端**当前视图**同源。
                    // 选点 = 改 L，前端发来的 bi_idx 属于当前视图的笔列表，后端必须
                    // 在同一个窗口（同一个 L）上取 bi_list[bi_idx]。L 只能由前端提供：
                    // 它是冻结值（方案 §2.1「改 R 不改 L」）——冷启动 = 方式C 的实时
                    // 窗口 L、复盘原样带过来、选点后 = 新选点 T；后端自己推导在
                    // 「复盘态且该周期无选点」时必然落到另一个窗口（从复盘点往前 N 根）。
                    const _viewStart = (isFutures && chartData.klines && chartData.klines.length > 0)
                        ? "&start_time=" + encodeURIComponent(inputDateToApi(klineDateToInput(chartData.klines[0].date, freq), freq))
                        : "";
                    const apiPath = isFutures
                        ? "/api/futures/" + encodeURIComponent(code) + "/select/point?freq=" + freq + "&bi_idx=" + clickedBiIdx + replayEndQuery + _viewStart
                : "/api/stocks/" + encodeURIComponent(code) + "/select/point?freq=" + freq + "&bi_idx=" + clickedBiIdx + replayEndQuery + dualQuery;
                    const _seq = _bumpChartActionSeq(); // [N1] 捕获本次操作序号
                    fetch(apiPath, { method: "POST" })
                        .then(resp => {
                            if (!resp.ok) return resp.json().then(e => { throw new Error(e.error || "手选失败"); });
                            return resp.json();
                        })
                        .then(data => {
                            if (_isChartActionStale(_seq)) return; // [N1] 丢弃过期响应
                            // 检查后端返回的错误
                            if (data.error) {
                                throw new Error(data.error);
                            }
                            // 期货：断开旧SSE，从选点时间重新连接
                            if (isFutures) {
                                const savedDate = data.meta && data.meta.saved_selection_date;
                                // 双窗模式：上窗选点已保存 → 重连双窗SSE带 start_time=T，
                                // 下窗由后端自动对齐 [T, 最新]（下窗对齐上窗语义），
                                // 初始快照（含上下窗）由 SSE init 事件统一推送，
                                // 不在此处用单窗响应覆盖 chartData/dualSubData
                            if (isDualWindow && dualSubFreq) {
                                document.querySelector(".loading-text").textContent = "正在加载双窗口数据...";
                                // 四期：重连不带 start——后端从 CSV 恢复两窗选点（单双窗同构）；
                                // 复盘态必须带 end（R 保持复盘点）：漏传会让上窗从复盘态
                                // 掉回实时态（下窗 :3260 / 取消选点 :3627 均已带 end）。
                                connectRealtimeDual(code, freq, dualSubFreq, _replayEndMain);
                                return;
                            }
                                chartData = data;
                                adjustViewForSavedPoint();
                                document.getElementById("stock-name").textContent = chartData.meta.name;
                                document.getElementById("stock-code").textContent = chartData.meta.symbol;
                                document.title = "缠论分析 - " + chartData.meta.name;
                                if (chartData.klines.length > 0) {
                                    const lastDate = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
                                    document.getElementById("goto-date-input").value = lastDate;
                                }
                                updateWeekday();
                                document.getElementById("loading").classList.add("hidden");
                                document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                                updateRestartBtn();
                                updateDualBtn();
                                resizeCanvas();
                                render();
                                generateStats();
                                loadAnnotations();
                                // 重连SSE，带上选点时间（savedDate 已在上方取自 data.meta）；
                                // 复盘态选点：同时带复盘点，保持 [选点, 复盘点] 复盘窗口
                                const replayEnd2 = (chartData.meta && chartData.meta.is_replay && chartData.klines && chartData.klines.length > 0)
                                    ? inputDateToApi(klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq), currentFreq)
                                    : null;
                                connectRealtimeInit(code, freq, savedDate, replayEnd2);
                                return;
                            }
                            // data 现在是完整的 chartData JSON（CChanB 从T重新计算的结果）
                            // 全文替换 chartData
                            chartData = data;
                            // 根据数据中的 freq 自动识别周期
                            if (chartData.meta.freq === "5分钟") {
                                currentFreq = "5m";
                            } else if (chartData.meta.freq === "30分钟") {
                                currentFreq = "30m";
                            } else if (chartData.meta.freq === "15分钟") {
                                currentFreq = "15m";
                            } else if (chartData.meta.freq === "周线") {
                                currentFreq = "w";
                            } else {
                                currentFreq = "d";
                            }
                            updateDateInputType();
                            // 同步按钮状态
                            document.getElementById("btn-d").classList.toggle("active", currentFreq === "d");
                            document.getElementById("btn-w").classList.toggle("active", currentFreq === "w");
                            document.getElementById("btn-30m").classList.toggle("active", currentFreq === "30m");
                            document.getElementById("btn-15m").classList.toggle("active", currentFreq === "15m");
                            document.getElementById("btn-5m").classList.toggle("active", currentFreq === "5m");
                            // 重置视图：选点后klines只含选点之后的K线，直接全部显示
                            adjustViewForSavedPoint();
                            // 双窗：同步下窗数据与视图。四期语义——下窗 L 不受上窗
                            // 选点牵动（后端按 CSV(sub 列)/方式A 自算），本次响应里的
                            // 下窗即其自身窗口，前端全量显示（视口无 VIEW_COUNT 限制：
                            // 后端加载多少根就显示多少根，与上窗
                            // adjustViewForSavedPoint 规则一致）。
                            // A/C 操作的下窗仍走 VIEW_COUNT 视口，见别处。
                            if (isDualWindow && data.sub) {
                                dualSubData = data.sub;
                                dualSubViewCount = dualSubData.klines.length;
                                dualSubViewOffset = 0;
                                updateFreqButtonStates(false);
                            }
                            // 更新DOM
                            document.getElementById("stock-name").textContent = chartData.meta.name;
                            document.getElementById("stock-code").textContent = chartData.meta.symbol;
                            document.title = "缠论分析 - " + chartData.meta.name;
                            const lastDate = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
                            document.getElementById("goto-date-input").value = lastDate;
                            updateWeekday();
                            document.getElementById("loading").classList.add("hidden");
                            document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                            updateRestartBtn();
                            updateDualBtn();
                            resizeCanvas();
                            render();
                            generateStats();
                            loadAnnotations();
                        })
                        .catch(err => {
                            if (_isChartActionStale(_seq)) return; // [N1] 过期请求的失败不得弹窗打断新状态
                            document.getElementById("loading").classList.add("hidden");
                            document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                            setTimeout(() => {
                                showAlert(err.message);
                            }, 50);
                        });
                    return;
                }
                // 5. 如果双击落在K线上但不是分型，无效
                if (clickedOnKline) {
                    return;
                }
                // 6. 双击空白处
                if (isDualWindow && dualOffscreenState && dualHighlightRange && dualSubData) {
                    // 状态A：让下面窗口平移到对应区间
                    const hr = dualHighlightRange;
                    if (hr.startIdx >= 0 && hr.endIdx >= 0) {
                        const centerIdx = (hr.startIdx + hr.endIdx) / 2;
                        const totalKlines = dualSubData.klines.length;
                        let newOffset = Math.round(centerIdx - dualSubViewCount / 2);
                        // 左边不够：左对齐
                        if (newOffset < 0) newOffset = 0;
                        // 右边不够：右对齐（最后一根K线贴右边缘）
                        const maxOffset = Math.max(0, totalKlines - dualSubViewCount);
                        if (newOffset > maxOffset) newOffset = maxOffset;
                        dualSubViewOffset = newOffset;
                        // 重新计算高亮范围（区间已移入视口，应该变为isVisible=true）
                        dualHighlightRange = calcGrayRange(mouseX);
                        dualRedRange = dualHighlightRange ? dualHighlightRange.redRange : null;
                        dualOffscreenState = dualHighlightRange && !dualHighlightRange.isVisible;
                        renderBottom();
                    } else {
                        // startIdx === -1（下面窗口无对应K线数据）
                        showToast("请加载更多K线...");
                    }
                    return;
                }
                // 7. 默认：恢复全视图
                viewCount = VIEW_COUNT;
                viewOffset = Math.max(0, chartData.klines.length - viewCount);
                const lastDate = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
                document.getElementById("goto-date-input").value = lastDate;
                updateWeekday();
                render();
            });
        }

        function resizeCanvas() {
            const container = document.getElementById("chart-container");
            const dpr = window.devicePixelRatio || 1;
            if (isDualWindow) {
                // 双窗口模式：分别调整两个canvas
                const w = container.clientWidth;
                const hTop = container.clientHeight / 2;
                const hBottom = container.clientHeight / 2;
                if (mainCanvas) {
                    mainCanvas.width = w * dpr; mainCanvas.height = hTop * dpr;
                    mainCanvas.style.width = w + "px"; mainCanvas.style.height = hTop + "px";
                    mainCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
                    mainCtx.fillStyle = COLORS.bg; mainCtx.fillRect(0, 0, w, hTop);
                }
                if (subCanvas) {
                    subCanvas.width = w * dpr; subCanvas.height = hBottom * dpr;
                    subCanvas.style.width = w + "px"; subCanvas.style.height = hBottom + "px";
                    subCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
                    subCtx.fillStyle = COLORS.bg; subCtx.fillRect(0, 0, w, hBottom);
                }
            } else {
                // 单窗口模式
                const w = container.clientWidth, h = container.clientHeight;
                canvas.width = w * dpr; canvas.height = h * dpr;
                canvas.style.width = w + "px"; canvas.style.height = h + "px";
                ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
                ctx.fillStyle = COLORS.bg; ctx.fillRect(0, 0, w, h);
            }
        }

        function getChartArea() {
            const w = canvas.clientWidth, h = canvas.clientHeight;
            const L = getLayoutParams();
            const netH = h - L.top - L.bottom - L.gap;
            const chartH = netH * (1 - L.volRatio);
            const totalW = w - PADDING.left - PADDING.right;
            const rightGap = 55;
            return { x: PADDING.left, y: L.top, w: totalW - rightGap, h: chartH };
        }

        // ══ 底部指标区槽位几何（单窗 2 槽 / 双窗 1 槽）══════════════════════
        // 硬不变式：slotH(n) = netH × VOL_RATIO − MACD_TEXT_HEIGHT，**与槽数 n 无关**
        //   ⇒ 单窗双槽的每个槽，与改造前的单窗单槽逐像素相同（H=820 时 136.4px）；
        //   ⇒ n = 1 时两个几何函数与改造前的 getVolArea() / getMacdTextArea() 逐像素等价
        //      —— 这就是"双窗零回归"的来源。
        // n = 2 时 label(0) ∪ plot(0) ∪ label(1) ∪ plot(1) 恰好铺满
        //   [L.top + chartH, L.top + chartH + total]，无重叠无空隙。
        function _bottomSlotMetrics() {
            const L = getLayoutParams();
            const netH = canvas.clientHeight - L.top - L.bottom - L.gap;
            const chartH = netH * (1 - L.volRatio);
            const total = netH * L.volRatio;          // 底部区总高（volRatioFor 已按槽数翻倍）
            const n = SLOT_COUNT();
            return { L: L, netH: netH, chartH: chartH, total: total, n: n,
                     slotH: (total - n * MACD_TEXT_HEIGHT - (n - 1) * SLOT_GAP) / n };
        }

        function getBottomSlotLabelArea(i) {       // 第 i 槽的标签行
            const m = _bottomSlotMetrics();
            const totalW = canvas.clientWidth - PADDING.left - PADDING.right;
            const rightGap = 55;
            return { x: PADDING.left,
                     y: m.L.top + m.chartH + i * (MACD_TEXT_HEIGHT + m.slotH + SLOT_GAP),
                     w: totalW - rightGap, h: MACD_TEXT_HEIGHT };
        }

        function getBottomSlotPlotArea(i) {        // 第 i 槽的绘图窗
            const label = getBottomSlotLabelArea(i);
            const m = _bottomSlotMetrics();
            return { x: label.x, y: label.y + MACD_TEXT_HEIGHT, w: label.w, h: m.slotH };
        }

        // 整个底部区的下沿（十字光标竖线 / 日期轴的定位基准）。
        // ≡ L.top + chartH + total，与改造前的 volArea.y + volArea.h 同值。
        function getBottomAreaBottomY() {
            const m = _bottomSlotMetrics();
            return m.L.top + m.netH;
        }

        // 第 i 槽标签行上沿的分割线。槽 0 的标签行上沿与主图下沿**重合**（同一条
        // y = L.top + chartH），那条线已由 drawGrid 的最后一条网格线给出；所以只对
        // i > 0 画，免得同一条线被叠画两遍而比其它槽亮一倍。
        function drawBottomSlotDivider(i) {
            const label = getBottomSlotLabelArea(i);
            ctx.strokeStyle = COLORS.grid; ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(label.x, label.y);
            ctx.lineTo(label.x + label.w, label.y);
            ctx.stroke();
        }

        // 底部区占比**按槽数翻倍**：底部区总高 = 槽数 × 现在的底部区。
        // 取 n × VOL_RATIO 是唯一能让"每槽绘图窗 = netH×VOL_RATIO − MACD_TEXT_HEIGHT"
        //   与 n 无关的式子 ⇒ 每槽与今天单窗单槽逐像素相同；n = 1 时恒等于 VOL_RATIO。
        // 别写成"更大的常数"（0.30 / 0.36 / 0.40 硬编码都算）：那会让每槽高度随窗口模式
        //   与槽数漂移，就没法再用"与现单槽逐像素相同"来验收了。
        function volRatioFor(slotCount) { return VOL_RATIO * slotCount; }

        // 当前渲染目标用的槽位数组：双窗下窗用 _subBottomSlots，其余（单窗 / 双窗上窗）
        // 用 _bottomSlots。_renderChart 会在渲染下窗时把 chartData 换成 dualSubData。
        // 底部槽位里的「两融余额」类MACD：仍只在上证指数日K页可选（本次未触碰）。
        // 别与右上角「两融余额」按钮混为一谈 —— 按钮背后的面板只吃「视口日期区间」的
        // 全市场聚合序列，不认标的；但**按钮可用性**按 2026-11-21 口径收口在
        // syncDataBtnState()（期货页灰化、股票页仅日K可用），与下面这个判据无关。
        // 槽位是逐 bar 对齐到当前 K 线的叠加指标，判据保持原样（含 symbol 判据）。
        // 不要把按钮的可用性挂回 amoIsAvailable()。
        function marginIndicatorAvailable() {
            return amoIsAvailable();
        }

        // chip 循环里跳过当前图表不可用的指标；其余三个指标恒可用。
        function _bottomIndicatorEnabled(id) {
            return id !== 'margin' || marginIndicatorAvailable();
        }

        function _bottomSlotList() {
            return (chartData && chartData === dualSubData) ? _subBottomSlots : _bottomSlots;
        }

        // 会话态覆盖的键：单窗/双窗上窗 与 双窗下窗 各存一份，互不串味。
        function _slotOverrideKey(i) {
            return ((chartData && chartData === dualSubData) ? 'sub:' : 'main:') + i;
        }

        // 第 i 槽当前选中的指标 id；越界 / 数组被清空时回落到 'macd'，
        // 避免"标签行空了、指标窗没内容"的空状态（槽数本身由窗口模式决定，不随内容变）。
        function _slotAt(i) {
            const list = _bottomSlotList();
            const id = (list && BOTTOM_INDICATORS[list[i]]) ? list[i] : 'macd';
            // 槽位里存着 margin 但当前图表不可用时，本槽回落 MACD（配置不改写，
            // 切回指数日K 自动恢复），不出现「选了指标却空白」的空状态。
            if (_bottomIndicatorEnabled(id)) return id;
            // 存储值不可用：优先用本会话 chip 点出来的显示值，其次回落 MACD。
            // 两者都只影响显示，不改写共享配置，也不落盘。
            const ov = _slotFallbackOverrides[_slotOverrideKey(i)];
            return (ov && BOTTOM_INDICATORS[ov] && _bottomIndicatorEnabled(ov)) ? ov : 'macd';
        }

        function _setSlotAt(i, id) {
            const list = _bottomSlotList();
            if (!list || list[i] === undefined || !BOTTOM_INDICATORS[id]) return;
            list[i] = id;
        }

        // 当前渲染的槽里是否有某个指标（vol 槽的类MACD 只在此时才算，柱状图模式零开销）
        function _hasBottomSlot(id) {
            const n = SLOT_COUNT();
            for (let i = 0; i < n; i++) { if (_slotAt(i) === id) return true; }
            return false;
        }

        // chip 点击：该槽在 BOTTOM_ORDER 内往后跳一位（macd → rsi → vol → macd）
        function cycleBottomSlot(i) {
            const list = _bottomSlotList();
            const stored = (list && BOTTOM_INDICATORS[list[i]]) ? list[i] : 'macd';
            // 存储值在当前图表不可用（如个股图上的 margin）：显示值仍按 3 项循环，
            // 但只写会话态覆盖，绝不把回落值写回共享配置、也不落盘。
            const canPersist = _bottomIndicatorEnabled(stored);
            let next = BOTTOM_ORDER[(BOTTOM_ORDER.indexOf(_slotAt(i)) + 1) % BOTTOM_ORDER.length];
            // 两融余额仅指数日K可用：不可用时顺延一项，其它图表上 chip 仍是原来的 3 项循环
            if (!_bottomIndicatorEnabled(next)) {
                next = BOTTOM_ORDER[(BOTTOM_ORDER.indexOf(next) + 1) % BOTTOM_ORDER.length];
            }
            if (canPersist) {
                _setSlotAt(i, next);
                saveOverlaySettings();
            } else {
                _slotFallbackOverrides[_slotOverrideKey(i)] = next;
            }
            // 重新选到两融余额 = 手动重试入口：退避计数已耗尽时也能再取一次。
            if (next === 'margin' && _marginRetryCount > 0) {
                _marginRetryCount = 0;
                if (_marginRetryTimer) { clearTimeout(_marginRetryTimer); _marginRetryTimer = null; }
            }
            _ensureMarginSeries();
            if (window._isRenderingBottom) renderBottom(); else render();
        }

        // 第 i 槽 chip 的矩形（标签行**最右**）。只依赖几何与文本宽度，不读鼠标状态。
        // 靠右放：chip 上写的就是该槽的指标短名（成交额 / 成交量 / MACD / RSI），
        // 正好替代改造前在正文右侧又画一遍的「成交额 / 成交量」文字。
        function getBottomSlotChipRect(i) {
            const label = getBottomSlotLabelArea(i);
            const name = BOTTOM_INDICATORS[_slotAt(i)].tabLabel();
            ctx.save();
            ctx.font = "11px monospace";
            const tw = ctx.measureText(name).width;
            ctx.restore();
            return { x: label.x + label.w - 2 - (tw + CHIP_PAD_X * 2), y: label.y + 1,
                     w: tw + CHIP_PAD_X * 2, h: CHIP_H - 2, text: name };
        }

        // chip 命中测试（返回槽号，未命中 -1）。命中区就是该槽标签行**右端**的 chip
        // 矩形本身（见 getBottomSlotChipRect），不触碰 K 线区单击语义（选点走双击）。
        function hitBottomSlotChip(x, y) {
            const n = SLOT_COUNT();
            for (let i = 0; i < n; i++) {
                const r = getBottomSlotChipRect(i);
                if (x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h) return i;
            }
            return -1;
        }

        // 底部指标区双击：只认「成交额/量」槽的**绘图窗**，在柱状图 ⇄ 类MACD 间切换。
        // 标签行 / chip 不在命中区（chip 单击是循环指标，归 click handler 管）；
        // 其它指标槽与标签行仍按原语义拦截，不落到底下的「双击空白 → 恢复全视图」。
        // 返回 true = 落在底部区且本层已处理，调用方直接 return。
        function handleBottomAreaDblClick(clickX, clickY, area) {
            const bottomTop = getBottomSlotLabelArea(0).y;
            const bottomBottom = getBottomAreaBottomY();
            if (clickX < area.x || clickX > area.x + area.w ||
                clickY < bottomTop || clickY > bottomBottom) return false;
            const n = SLOT_COUNT();
            for (let i = 0; i < n; i++) {
                if (_slotAt(i) !== 'vol') continue;
                const p = getBottomSlotPlotArea(i);
                if (clickX >= p.x && clickX <= p.x + p.w &&
                    clickY >= p.y && clickY <= p.y + p.h) {
                    toggleVolDisplayMode();
                    break;
                }
            }
            return true;
        }

        function getVisibleKlines() {
            if (!chartData) return [];
            const total = chartData.klines.length;
            let start = Math.max(0, Math.floor(viewOffset));
            // 安全网：视口偏移越界（数据少于偏移，常见于多窗共享全局 viewOffset 后切到较短序列）
            // 会令切片为空 → 整图上窗/下窗静默空白。越界时回退到末尾，保证切片非空。
            if (total > 0 && start >= total) {
                start = Math.max(0, total - viewCount);
            }
            const end = Math.min(total, start + viewCount + 2);
            const result = chartData.klines.slice(start, end);
            // 周K：返回全部K线，确保铺满整个画布
            if (currentFreq === 'w' && result.length < viewCount) {
                return result;
            }
            return result;
        }

        function getPriceRange(klines) {
            if (!klines.length) return { min: 0, max: 100 };
            let min = Infinity, max = -Infinity;
            klines.forEach(k => { if (k.low < min) min = k.low; if (k.high > max) max = k.high; });
            // 对数坐标系（翻转视图不改变价格范围，镜像与非镜像共用同一逻辑）：
            //   全正 → log空间计算margin；存在非正价（前复权）→ 回退线性，避免log(<=0)无定义
            if (_logScale) {
                if (min <= 0) {
                    const margin = (max - min) * 0.05;
                    return { min: min - margin, max: max + margin };
                }
                const logMin = Math.log(min);
                const logMax = Math.log(max);
                const logMargin = (logMax - logMin) * 0.05;
                return { min: Math.exp(logMin - logMargin), max: Math.exp(logMax + logMargin) };
            }
            const margin = (max - min) * 0.05;
            return { min: min - margin, max: max + margin };
        }

        function getMacdRange(klines) {
            if (!klines.length) return { min: -1, max: 1 };
            let min = Infinity, max = -Infinity;
            klines.forEach(k => {
                if (k.macd < min) min = k.macd;
                if (k.macd > max) max = k.macd;
                if (k.dif < min) min = k.dif;
                if (k.dif > max) max = k.dif;
                if (k.dea < min) min = k.dea;
                if (k.dea > max) max = k.dea;
            });
            // 全为0时兜底，避免下游 drawMacd/drawMacdAxis 除以零
            if (min === 0 && max === 0) return { min: -1, max: 1 };
            const margin = Math.max(Math.abs(max), Math.abs(min)) * 0.1;
            return { min: min - margin, max: max + margin };
        }

        // 期货显示成交量(vol)，股票显示成交额(amount)——天勤K线无成交额字段，故期货改用成交量
        function isFuturesMode() {
            return !!(chartData && chartData.meta && chartData.meta.market === 'futures');
        }

        // 取底部柱状指标值：期货=成交量(vol)，股票=成交额(amount)
        function getVolMetric(k) {
            if (!k) return 0;
            return isFuturesMode() ? (k.vol || 0) : (k.amount || 0);
        }

        // 底部指标标签：期货"成交量(手)"，股票"成交额"
        function getVolLabel() {
            return isFuturesMode() ? "成交量(手)" : "成交额";
        }

        function getVolumeRange(klines) {
            if (!klines.length) return { min: 0, max: 1 };
            let max = 0;
            klines.forEach(k => { const v = getVolMetric(k); if (v > max) max = v; });
            // 全为0时兜底，避免底部柱状区域空白
            if (max === 0) return { min: 0, max: 1 };
            return { min: 0, max: max * 1.05 };
        }

        // ══ 成交额/量 的类MACD（只在前端算，不动后端 SSE 快照）══════════════
        // 需求：底部指标区的「成交额/量」除柱状图外，可切换为「类MACD」——
        // 借用传统 MACD(12,26,9) 算法，把收盘价换成成交额（股票）/成交量（期货），
        // 算出黄白线（DIF/DEA）与红绿柱（BAR）。
        // 为什么放在前端算：后端只下发「价格 MACD」的 dif/dea/macd，那条链路围着
        // AppSSE 的增量 EMA 状态机与「预览bar继承」口径转；把成交额/量也塞进去，
        // 改的是实时流热路径。类MACD 只是一种显示模式，前端算波及面最小，
        // 且实时刷新天然跟随每次 render（无需重连 SSE、无需落盘）。
        // 算法逐字对齐后端 App/AppUtils.py 的 ema() / calculate_macd()：
        //   ema 以首个样本为种子（不做 SMA 预热），k = 2/(N+1)；
        //   样本不足 26 根时全 0（与后端同规则）。
        // 后端把结果 round 到 4 位小数后再下发；本模式不走那条链路，保留全精度，
        // 显示端再按成交额/量的单位格式化（见 formatVolMacdVal）。
        // >>> VOL_MACD_CORE（Test/test_vol_macd_mode.py 按此标记抽取本段到 node 做数值对齐）
        const VOL_MACD_PARAMS = { fast: 12, slow: 26, signal: 9 };

        const ZERO_MACD_VALS = { dif: 0, dea: 0, macd: 0 };

        function _volMacdEma(values, period) {
            const k = 2.0 / (period + 1);
            const out = new Array(values.length);
            for (let i = 0; i < values.length; i++) {
                out[i] = (i === 0) ? values[i] : values[i] * k + out[i - 1] * (1 - k);
            }
            return out;
        }

        // 纯数值序列 → MACD(12,26,9)：成交额/量类MACD 与两融余额类MACD **共用**，
        // 全仓只此一份 EMA 实现。样本不足 slow(26) 根时整窗置 0，与后端
        // AppUtils.calculate_macd 的 MACD_MIN_BARS 门槛同口径。
        function calcMacdVals(values) {
            const out = new Array(values.length);
            if (values.length < VOL_MACD_PARAMS.slow) {
                for (let i = 0; i < values.length; i++) out[i] = ZERO_MACD_VALS;
                return out;
            }
            const emaFast = _volMacdEma(values, VOL_MACD_PARAMS.fast);
            const emaSlow = _volMacdEma(values, VOL_MACD_PARAMS.slow);
            const dif = new Array(values.length);
            for (let i = 0; i < values.length; i++) dif[i] = emaFast[i] - emaSlow[i];
            const dea = _volMacdEma(dif, VOL_MACD_PARAMS.signal);
            for (let i = 0; i < values.length; i++) {
                out[i] = { dif: dif[i], dea: dea[i], macd: 2 * (dif[i] - dea[i]) };
            }
            return out;
        }

        // 成交额/量 类MACD —— 返回 Map<K线对象, {dif, dea, macd}>
        // 尾部占位K线（未形成的预览bar：后端 `_sync_forming_bar` 打 `_preview: true`，
        // 成交量/成交额恒为 0，只有 OHLC 被填入）**不参与 EMA**：0 会把 EMA 一路拉向 0，
        // 末根出现假的深坑；与后端 _inherit_metrics_for_preview_bar 同口径，末根继承
        // 前一根已算出的结果。
        // 判据**只用后端标记**，不再用「量/额 <= 0」猜：
        //   · 真实成交量为 0 的**确认**根（冷门合约整分钟无成交）会被旧判据误当成预览根，
        //     EMA 白少一根，越积越偏；
        //   · 两套判据并存时「后端忘打标记」在前端侧完全无感，标记退化成装饰。
        // 代价：标记一旦漏打，末根那个 0 会立刻在图上砸出深坑（可观测的失效，优于静默偏移）。
        // 注意：复盘/历史区间（SSE 的 start 参数）末根本来就是已确认根、不带标记 ⇒ 全量参与。
        function calcVolMacdMap(klines, isFutures) {
            const out = new Map();
            if (!klines || !klines.length) return out;
            const metricOf = isFutures
                ? function(k) { return k.vol || 0; }
                : function(k) { return k.amount || 0; };
            let realN = klines.length;
            while (realN > 0 && klines[realN - 1] && klines[realN - 1]._preview === true) realN--;
            if (realN < VOL_MACD_PARAMS.slow) {
                for (let i = 0; i < klines.length; i++) out.set(klines[i], ZERO_MACD_VALS);
                return out;
            }
            const vals = [];
            for (let i = 0; i < realN; i++) vals.push(metricOf(klines[i]));
            const macdVals = calcMacdVals(vals);
            let last = ZERO_MACD_VALS;
            for (let i = 0; i < realN; i++) {
                last = macdVals[i];
                out.set(klines[i], last);
            }
            for (let i = realN; i < klines.length; i++) out.set(klines[i], last);
            return out;
        }
        // <<< VOL_MACD_CORE

        // 最近一次渲染算出的成交额/量类MACD：键=K线对象（视口切片与全序列共享同一批
        // 对象），绘制 / 标签 / 纵轴三处都从这里取值，保证同源、不会各算各的。
        let _volMacdMap = null;
        // ══ 两融余额 类MACD（复用成交额/量那一套 MACD 核心与绘制）══════════════
        // 口径：样本序列 = 全 A 股两融余额的「交易日序列」（每天一个值，单位亿元），
        // 代入 MACD(12,26,9)，与成交额/量类MACD 共用 calcMacdVals（全仓只一份 EMA）。
        // 不按K线逐根取样：分钟K 会把同一天余额重复计入 EMA，指标会失真。
        // 数据来自 /api/margin/read（AppMargin → eltdx F10 全历史），只在
        // 「某槽选中 margin 且当前是指数日K」时取一次，之后所有视口共用内存缓存；
        // 不新增 REST 路由、不改后端、不动 SSE 实时链路。
        const _MARGIN_FULL_START = "1990/01/01";
        const _MARGIN_FULL_END = "2099/12/31";
        let _marginMacdByDate = null;   // {'YYYY-MM-DD': {dif, dea, macd}}，null = 未取
        let _marginMacdMap = null;      // Map<K线对象, {dif, dea, macd}>
        let _marginFetching = false;
        let _marginLoadError = "";
        // 失败重试：不用空对象当「已尝试」标记，改计数上限 + 指数退避。
        // 上限按请求总次数计：首发 1 + 重试 2，生效间隔 2s / 4s；
        // 耗尽后不再排空转定时器。重新切到两融余额槽会重置计数，作为手动重试入口。
        const _MARGIN_MAX_RETRIES = 3;
        const _MARGIN_RETRY_BASE_MS = 2000;
        let _marginRetryCount = 0;
        let _marginRetryTimer = null;

        // REST 载荷 → 按交易日算好的 MACD 查表（日期统一为连字符，与 K 线
        // k.date.slice(0,10) 对齐）。同一天重复行只保留最后一条；坏值只丢该行。
        function buildMarginMacdByDate(data) {
            const byDate = {};
            const dates = (data && data.dates) || [];
            const balances = (data && data.balances) || [];
            const pairs = [];
            const n = Math.min(dates.length, balances.length);
            for (let i = 0; i < n; i++) {
                const d = String(dates[i] || "").replace(/\//g, "-").slice(0, 10);
                const v = Number(balances[i]);
                if (d.length === 10 && isFinite(v) && v > 0) pairs.push([d, v]);
            }
            if (!pairs.length) return byDate;
            pairs.sort(function(a, b) { return a[0] < b[0] ? -1 : (a[0] > b[0] ? 1 : 0); });
            const uniqD = [], vals = [];
            pairs.forEach(function(p) {
                if (uniqD.length && uniqD[uniqD.length - 1] === p[0]) {
                    vals[vals.length - 1] = p[1];
                } else { uniqD.push(p[0]); vals.push(p[1]); }
            });
            const macdVals = calcMacdVals(vals);
            for (let i = 0; i < uniqD.length; i++) byDate[uniqD[i]] = macdVals[i];
            return byDate;
        }

        // 交易日序列 → 每根K线：按日期取「不大于该日的最近一个交易日」的值
        // （当日两融 T+1 披露、非交易日都走这条继承，与预览bar 继承同口径）；
        // 数据开始前的K线给零值，不参与纵轴放大。
        function calcMarginMacdMap(klines, byDate) {
            const out = new Map();
            if (!klines || !klines.length || !byDate) return out;
            const days = Object.keys(byDate).sort();
            let j = 0, last = ZERO_MACD_VALS;
            for (let i = 0; i < klines.length; i++) {
                const k = klines[i];
                const d = String(k.date || "").slice(0, 10).replace(/\//g, "-");
                while (j < days.length && days[j] <= d) { last = byDate[days[j]]; j++; }
                out.set(k, j > 0 ? last : ZERO_MACD_VALS);
            }
            return out;
        }

        function marginMacdOf(k) {
            return (_marginMacdMap && _marginMacdMap.get(k)) || ZERO_MACD_VALS;
        }

        function getMarginMacdRange(klines) {
            if (!klines.length) return { min: -1, max: 1 };
            let min = Infinity, max = -Infinity;
            klines.forEach(k => {
                const v = marginMacdOf(k);
                if (v.macd < min) min = v.macd;
                if (v.macd > max) max = v.macd;
                if (v.dif < min) min = v.dif;
                if (v.dif > max) max = v.dif;
                if (v.dea < min) min = v.dea;
                if (v.dea > max) max = v.dea;
            });
            if (min === 0 && max === 0) return { min: -1, max: 1 };
            const margin = Math.max(Math.abs(max), Math.abs(min)) * 0.1;
            return { min: min - margin, max: max + margin };
        }

        // 单位跟随两融余额（亿元）；MACD 差值通常几十~几百亿，过万亿再缩位。
        function formatMarginMacdVal(v) {
            if (!isFinite(v)) return "-";
            const a = Math.abs(v);
            const s = a >= 10000 ? (a / 10000).toFixed(2) + "万亿" : a.toFixed(2) + "亿";
            return (v < 0 ? "-" : "") + s;
        }

        // 全历史一次取足（eltdx 本就单次返回全历史），EMA 从序列起点预热，
        // 当前视口内不会出现「前 26 根种子未收敛」的伪值。成功只取一次；
        // 失败保留 null 并安排退避重试（最多 3 次请求，间隔 2s / 4s），不再把空对象当已尝试标记。
        function _ensureMarginSeries() {
            if (!_hasBottomSlot('margin') || !marginIndicatorAvailable()) return;
            if (_marginMacdByDate || _marginFetching || _marginRetryTimer) return;
            if (_marginRetryCount >= _MARGIN_MAX_RETRIES) return;
            _marginFetching = true;
            fetch("/api/margin/read?start_date=" + encodeURIComponent(_MARGIN_FULL_START)
                + "&end_date=" + encodeURIComponent(_MARGIN_FULL_END))
                .then(function(resp) {
                    if (!resp.ok) throw new Error("HTTP " + resp.status);
                    return resp.json();
                })
                .then(function(data) {
                    _marginMacdByDate = buildMarginMacdByDate(data);
                    _marginLoadError = "";
                    _marginRetryCount = 0;
                    if (_marginRetryTimer) { clearTimeout(_marginRetryTimer); _marginRetryTimer = null; }
                    render();
                })
                .catch(function(err) {
                    _marginLoadError = "两融余额数据加载失败";
                    _marginMacdByDate = null;   // 不冒充「已取到」，交给退避重试
                    // 计数先自增：上限按「请求总次数」计（首发 1 + 重试 2），
                    // 耗尽后不再排空转定时器（旧写法第 3 次失败仍排 8s 档，会被首部守卫挡回）。
                    _marginRetryCount += 1;
                    if (_marginRetryCount < _MARGIN_MAX_RETRIES) {
                        const delay = _MARGIN_RETRY_BASE_MS * Math.pow(2, _marginRetryCount - 1);
                        _marginRetryTimer = setTimeout(function() {
                            _marginRetryTimer = null;
                            _ensureMarginSeries();
                        }, delay);
                    }
                    render();
                })
                .finally(function() { _marginFetching = false; });
        }

        // 取某根K线的成交额/量类MACD值；未算（非本显示模式）时按 0 处理
        function volMacdOf(k) {
            return (_volMacdMap && _volMacdMap.get(k)) || ZERO_MACD_VALS;
        }

        // 成交额/量 类MACD 的纵轴取值范围（口径与 getMacdRange 一致：
        // dif/dea/macd 三者同域，全 0 时兜底 ±1 避免除以零）
        function getVolumeMacdRange(klines) {
            if (!klines.length) return { min: -1, max: 1 };
            let min = Infinity, max = -Infinity;
            klines.forEach(k => {
                const v = volMacdOf(k);
                if (v.macd < min) min = v.macd;
                if (v.macd > max) max = v.macd;
                if (v.dif < min) min = v.dif;
                if (v.dif > max) max = v.dif;
                if (v.dea < min) min = v.dea;
                if (v.dea > max) max = v.dea;
            });
            if (min === 0 && max === 0) return { min: -1, max: 1 };
            const margin = Math.max(Math.abs(max), Math.abs(min)) * 0.1;
            return { min: min - margin, max: max + margin };
        }

        // _mirrorChartData 已废弃：翻转视图改为纯视图变换（priceToY 翻转Y轴），
        // 不再对数据取负，前复权负价原样保留显示。颜色/MACD/方向翻转由各 draw 函数显式处理。

        // 价格显示：原样输出（含负号），翻转模式下不取绝对值
        function _fmtPrice(p) {
            return p.toFixed(2);
        }

        function priceToY(price, area, priceRange) {
            // 翻转视图：仅翻转Y轴方向，价格原值参与计算（含前复权负价）。
            // 对数模式要求 priceRange.min>0（由 getPriceRange 保证：有非正价时回退线性）。
            if (_logScale && priceRange.min > 0) {
                const logMin = Math.log(priceRange.min);
                const logMax = Math.log(priceRange.max);
                const logPrice = Math.log(price);
                const ratio = (logPrice - logMin) / (logMax - logMin);
                return _isMirrorMode ? area.y + ratio * area.h : area.y + area.h - ratio * area.h;
            }
            const ratio = (price - priceRange.min) / (priceRange.max - priceRange.min);
            return _isMirrorMode ? area.y + ratio * area.h : area.y + area.h - ratio * area.h;
        }

        function yToPrice(y, area, priceRange) {
            if (_logScale && priceRange.min > 0) {
                const logMin = Math.log(priceRange.min);
                const logMax = Math.log(priceRange.max);
                const ratio = _isMirrorMode ? (y - area.y) / area.h : (area.y + area.h - y) / area.h;
                return Math.exp(logMin + ratio * (logMax - logMin));
            }
            const ratio = _isMirrorMode ? (y - area.y) / area.h : (area.y + area.h - y) / area.h;
            return priceRange.min + ratio * (priceRange.max - priceRange.min);
        }

        /**
         * 构建全局日期→全局索引映射（chartData.klines 级别）。
         * 所有需要通过日期查找K线索引的 draw 函数统一使用此映射，
         * 避免因视口滚动导致局部 klines 子数组中找不到日期而丢失绘制。
         */
        function buildGlobalDateMap() {
            const dateToGlobalIdx = {};
            chartData.klines.forEach((k, i) => { dateToGlobalIdx[k.date] = i; });
            return { dateToGlobalIdx };
        }

        /**
         * 通过日期查找全局索引。
         * @param {string} date - 日期字符串
         * @param {object} map - buildGlobalDateMap() 的返回值
         * @returns {number|undefined} 全局索引
         */
        function dateToGlobalIdx(date, map) {
            const result = map.dateToGlobalIdx[date];
            if (result === undefined && window._dualZsDebugCount === undefined) {
                window._dualZsDebugCount = 0;
            }
            if (result === undefined && window._dualZsDebugCount < 3) {
                console.log("[dateToGlobalIdx] 未匹配日期: '" + date + "', 可用日期样本: " + Object.keys(map.dateToGlobalIdx).slice(0, 3).join(", "));
                window._dualZsDebugCount++;
            }
            return result;
        }

        /**
         * 将全局索引转换为画布上的 X 坐标。
         * @param {number} globalIdx - 在 chartData.klines 中的全局索引
         * @param {number} globalStart - 当前视口起始的全局索引
         * @param {number} areaX - 图表区域左边界
         * @param {number} barStep - 每根K线的像素步长
         * @param {number} subPixelOffset - 亚像素偏移
         * @returns {number} 画布 X 坐标
         */
        function globalIdxToX(globalIdx, globalStart, areaX, barStep, subPixelOffset) {
            const localIdx = globalIdx - globalStart;
            return areaX + barStep * localIdx + barStep / 2 - subPixelOffset;
        }

        function render() {
            if (!chartData) return;
            _ensureMarginSeries();   // 两融余额类MACD：首次切到该槽时取一次全历史
            // 顶栏「统计」按钮：股票态文案改成「回测」+ 双窗态禁用（§4.1 / §4.4）。
            // 放这里而不是各加载回调里：市场态随标的/周期/复盘切换而变，散在多个
            // 调用点必漏；render() 是这些路径的公共下游。内部有文案缓存，改动为零。
            syncStatsButtonLabel();
            if (isDualWindow) {
                alignDualSubViewport(); // 双窗：下窗视口对齐上窗当前视口时间范围
                renderTop(); // renderTop内部会调用updateDualHighlight -> renderBottom
            } else {
                renderSingle();
            }
        }

        function renderSingle() {
            if (!chartData || !ctx) return;
            canvas = mainCanvas; ctx = mainCtx;
            _renderChart(chartData, currentFreq, viewOffset, viewCount, mouseX, mouseY, null, null);
        }

        function renderTop() {
            if (!chartData || !mainCtx) return;
            canvas = mainCanvas; ctx = mainCtx;
            updateActiveWindowClass();
            _renderChart(chartData, currentFreq, viewOffset, viewCount, mouseX, mouseY, null, null);
            // 上面窗口渲染完后，计算下面窗口高亮并重绘下面窗口
            // 注意：_renderChart 内部会临时覆盖全局变量然后恢复，
            // 所以这里全局变量已恢复为上面窗口的值，calcGrayRange 可以正确使用
            updateDualHighlight();
        }

        function renderBottom() {
            if (!dualSubData || !subCtx) return;
            updateDualNewZs();  // 双窗口新模式：检查红框完整性，决定是否请求新中枢
            updateActiveWindowClass();
            const _savedCanvas = canvas, _savedCtx = ctx;
            canvas = subCanvas; ctx = subCtx;
            window._isRenderingBottom = true;  // 标记：下面窗口渲染中，drawCrosshair 不更新 OHLC
            _renderChart(dualSubData, dualSubFreq, dualSubViewOffset, dualSubViewCount, dualSubMouseX, dualSubMouseY, dualHighlightRange, dualRedRange);
            window._isRenderingBottom = false;
            canvas = _savedCanvas; ctx = _savedCtx;
        }

        function _renderChart(data, freq, vOffset, vCount, mX, mY, highlightRange, redRange) {
            if (!data || !ctx) return;
            // 翻转视图：纯视图变换（Y轴方向翻转），不修改数据。
            // 负价（前复权）原样保留；K线/成交量/MACD/中枢/买卖点的颜色与方向翻转
            // 由各 draw 函数依据 _isMirrorMode 显式处理。
            // 临时覆盖全局变量供绘制函数使用
            const _savedViewOffset = viewOffset, _savedViewCount = viewCount;
            const _savedMouseX = mouseX, _savedMouseY = mouseY;
            const _savedCurrentFreq = currentFreq;
            const _savedChartData = chartData;
            const _savedBottomSlots = _bottomSlots;
            viewOffset = vOffset; viewCount = vCount;
            mouseX = mX; mouseY = mY;
            currentFreq = freq;
            chartData = data;
            // 双窗口模式：下窗使用独立的槽位数组，不与上窗联动
            if (data === dualSubData) _bottomSlots = _subBottomSlots;
            const w = canvas.clientWidth, h = canvas.clientHeight;
            ctx.fillStyle = COLORS.bg; ctx.fillRect(0, 0, w, h);
            const klines = getVisibleKlines();
            if (!klines.length) {
                viewOffset = _savedViewOffset; viewCount = _savedViewCount;
                mouseX = _savedMouseX; mouseY = _savedMouseY;
                currentFreq = _savedCurrentFreq;
                chartData = _savedChartData;
                _bottomSlots = _savedBottomSlots;
                return;
            }
            const area = getChartArea();
            const priceRange = getPriceRange(klines);
            // 成交额/量 类MACD：只在「某个槽选中了 vol 且显示模式为 macd」时计算
            // （全序列参与 EMA 预热），结果按K线对象索引，供绘制 / 标签 / 纵轴同源取值。
            // 必须先于下面的槽位值域循环赋值：vol.range() 在 macd 模式下会读 _volMacdMap。
            _volMacdMap = (_hasBottomSlot('vol') && _volDisplayMode === 'macd')
                ? calcVolMacdMap(data.klines, !!(data.meta && data.meta.market === 'futures'))
                : null;
            // 两融余额类MACD：与 _volMacdMap 同构，按全序列日期对齐，
            // 绘制 / 标签 / 纵轴 / 光标读数四处同源取值。
            _marginMacdMap = (_hasBottomSlot('margin') && _marginMacdByDate)
                ? calcMarginMacdMap(data.klines, _marginMacdByDate)
                : null;
            // 槽位：按槽数取绘图窗与值域。值域一律走各指标的 range() 钩子
            // （rsi 固定 [0,100]、vol 与 macd 从数据推），渲染层不再 per-指标 分支。
            const slotCount = SLOT_COUNT();
            const slotAreas = [], slotRanges = [];
            for (let si = 0; si < slotCount; si++) {
                slotAreas.push(getBottomSlotPlotArea(si));
                slotRanges.push(BOTTOM_INDICATORS[_slotAt(si)].range(klines));
            }
            const effectiveCount = klines.length < viewCount ? klines.length : viewCount;
            const barWidth = Math.max(1, (area.w / effectiveCount) * 0.7);
            const barStep = area.w / effectiveCount;
            const MACD_BAR_WIDTH = Math.max(3, barStep * 0.5);  // MACD红绿柱宽度随K线间距缩放（原固定2px）
            const subPixelOffset = (viewOffset - Math.floor(viewOffset)) * barStep;
            // 区间测量的换算基准：鼠标事件要立刻做「像素 ↔ (索引, 价格)」换算，
            // 口径必须与本次渲染逐项相同 ⇒ 渲染侧登记真值、事件侧只读。
            // 下窗（双窗副图）不登记：测量只属于主图手势。
            if (!window._isRenderingBottom) {
                _measureGeom = { area: area, priceRange: priceRange,
                                 barStep: barStep, subPixelOffset: subPixelOffset };
            }
            // 画线换算基准：与测量同源、额外带全局视口起点（索引锚定需要）。
            // 下窗（双窗副图）不登记：画线只属于主图手势。
            if (!window._isRenderingBottom) {
                _drawGeom = { area: area, priceRange: priceRange,
                              barStep: barStep, subPixelOffset: subPixelOffset,
                              globalStart: Math.max(0, Math.floor(vOffset)) };
            }
            // 双窗口红框：笔外沿区间（分型左肩→右肩，跳过中间灰框部分）
            // 调试：记录到全局状态供侧边调试面板读取（保留 calcRedRange 之前设置的原因）
            var _prevReason = window._lastRedFrameStatus ? window._lastRedFrameStatus.reason : undefined;
            window._lastRedFrameStatus = { redRange: !!redRange, highlightRange: !!highlightRange, isVisible: highlightRange ? highlightRange.isVisible : null };
            if (_prevReason) window._lastRedFrameStatus.reason = _prevReason;
            updateRedFrameDebug();
            if (redRange && highlightRange && highlightRange.isVisible) {
                window._lastRedFrameStatus.state = "DRAW";
                window._lastRedFrameStatus.leftDate = redRange.leftDate || "";
                window._lastRedFrameStatus.rightDate = redRange.rightDate || "";
                const globalStart = Math.max(0, Math.floor(viewOffset));
                const rFill = "rgba(220, 50, 50, 0.12)";  // 与红中枢同色
                if (redRange.hasBefore) {
                    const bx1 = globalIdxToX(redRange.beforeStart, globalStart, area.x, barStep, subPixelOffset) - barStep / 2;
                    const bx2 = globalIdxToX(redRange.beforeEnd, globalStart, area.x, barStep, subPixelOffset) + barStep / 2;
                    ctx.fillStyle = rFill; ctx.fillRect(bx1, area.y, bx2 - bx1, area.h);
                    window._lastRedFrameStatus.beforeDrawn = true;
                    window._lastRedFrameStatus.beforeRect = [bx1.toFixed(0), bx2.toFixed(0)];
                }
                if (redRange.hasAfter) {
                    const ax1 = globalIdxToX(redRange.afterStart, globalStart, area.x, barStep, subPixelOffset) - barStep / 2;
                    const ax2 = globalIdxToX(redRange.afterEnd, globalStart, area.x, barStep, subPixelOffset) + barStep / 2;
                    ctx.fillStyle = rFill; ctx.fillRect(ax1, area.y, ax2 - ax1, area.h);
                    window._lastRedFrameStatus.afterDrawn = true;
                    window._lastRedFrameStatus.afterRect = [ax1.toFixed(0), ax2.toFixed(0)];
                }
                updateRedFrameDebug();
            } else {
                // 保留 calcRedRange 给出的原因（如果有），不覆盖
                if (!window._lastRedFrameStatus || !window._lastRedFrameStatus.reason) {
                    window._lastRedFrameStatus = window._lastRedFrameStatus || {};
                    window._lastRedFrameStatus.reason = "渲染跳过(redRange或visibility)";
                }
                window._lastRedFrameStatus.state = "SKIP";
                window._lastRedFrameStatus.redRange = !!redRange;
                window._lastRedFrameStatus.highlightRange = !!highlightRange;
                window._lastRedFrameStatus.isVisible = highlightRange ? highlightRange.isVisible : null;
                updateRedFrameDebug();
            }
            // 双窗口高亮：在绘制K线之前先画灰色背景
            let offscreenIndicator = null; // {isLeft, isRight} 用于最后画箭头
            let highlightCenterDate = null; // 灰框中间K线的日期
            if (highlightRange && highlightRange.startIdx !== undefined) {
                if (highlightRange.isVisible) {
                    const globalStart = Math.max(0, Math.floor(viewOffset));
                    const hStartX = globalIdxToX(highlightRange.startIdx, globalStart, area.x, barStep, subPixelOffset) - barStep / 2;
                    const hEndX = globalIdxToX(highlightRange.endIdx, globalStart, area.x, barStep, subPixelOffset) + barStep / 2;
                    ctx.fillStyle = "rgba(128, 128, 128, 0.35)";
                    ctx.fillRect(hStartX, area.y, hEndX - hStartX, area.h);
                    // 画灰框中间的白色纵线
                    const centerIdx = Math.round((highlightRange.startIdx + highlightRange.endIdx) / 2);
                    const centerKline = data.klines[centerIdx];
                    if (centerKline) {
                        highlightCenterDate = centerKline.date;
                        const centerX = globalIdxToX(centerIdx, globalStart, area.x, barStep, subPixelOffset);
                        ctx.strokeStyle = "rgba(255, 255, 255, 0.5)";
                        ctx.lineWidth = 1;
                        ctx.setLineDash([4, 3]);
                        ctx.beginPath();
                        ctx.moveTo(centerX, area.y);
                        ctx.lineTo(centerX, area.y + area.h);
                        ctx.stroke();
                        ctx.setLineDash([]);
                    }
                } else if (highlightRange.isLeft || highlightRange.isRight) {
                    offscreenIndicator = { isLeft: highlightRange.isLeft, isRight: highlightRange.isRight };
                }
            }
            drawGrid(area, priceRange);
            const bottomBottomY = getBottomAreaBottomY();
            ctx.strokeStyle = COLORS.grid; ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(area.x + area.w, area.y);
            ctx.lineTo(area.x + area.w, bottomBottomY);
            ctx.stroke();
            ctx.beginPath();
            ctx.moveTo(area.x, area.y);
            ctx.lineTo(area.x, bottomBottomY);
            ctx.stroke();
            const klinesToDraw = klines.slice(0, viewCount);
            // 日分隔：日内周期在交易日边界画 1px 竖线（最底层；d/w 由 calcDayBoundaryStarts 返回空）
            drawDayBoundaries(klinesToDraw, area, barStep, subPixelOffset, freq);
            // 底部指标区绘制顺序：① 各槽画进自己的绘图窗 → ② 槽间分割线 → ③ 标签行（含 chip）。
            // ② 必须在 ① 之后：分割线的 y 同时是**上一槽绘图窗的下沿**，而柱状图的柱体基线
            //   就压在那一行 —— 空心柱用 strokeRect 描边，描边还会往下溢出约半像素。
            //   实测该行 1093 px 中 736 px 是柱体像素；画在 ① 之前会被盖成断续锯齿。
            //   放在最后 ⇒ 分隔线恒横贯全宽，且「标签行上沿有分割线」与上一槽画什么无关。
            // ③ 也放在 ① 之后：标签行的 chip / 文本同样不该被上一槽的半像素溢出盖住。
            // bottomCtx 供各 draw / label 钩子取值，避免它们各自重算一遍。
            const bottomCtx = {
                klines: klinesToDraw, barStep: barStep, subPixelOffset: subPixelOffset,
                barWidth: barWidth, macdBarWidth: MACD_BAR_WIDTH, targetK: null, textX: 0,
            };
            for (let si = 0; si < slotCount; si++) {
                BOTTOM_INDICATORS[_slotAt(si)].draw(slotAreas[si], slotRanges[si], bottomCtx);
            }
            for (let si = 1; si < slotCount; si++) {   // 槽 0 的上沿分割线由主图末条网格线给出
                drawBottomSlotDivider(si);
            }
            for (let si = 0; si < slotCount; si++) {
                drawBottomSlotLabel(si, bottomCtx);
            }
            // 区间选择高亮：绘制起点A的金色标记
            if (_rangeSelect.mode === 'SELECTED_A' && _rangeSelect.startFreq === currentFreq && chartData && _rangeSelect.startSymbol === chartData.meta.symbol) {
                const selIdx = _rangeSelect.startIdx;
                const globalStart = Math.max(0, Math.floor(viewOffset));
                const selX = globalIdxToX(selIdx, globalStart, area.x, barStep, subPixelOffset);
                if (selX >= area.x - barStep && selX <= area.x + area.w + barStep) {
                    const selX1 = selX - barStep / 2;
                    const selX2 = selX + barStep / 2;
                    ctx.fillStyle = "rgba(255, 215, 0, 0.22)";
                    ctx.fillRect(selX1, area.y, selX2 - selX1, area.h);
                    ctx.strokeStyle = "rgba(255, 215, 0, 0.7)";
                    ctx.lineWidth = 1.5;
                    ctx.strokeRect(selX1, area.y, selX2 - selX1, area.h);
                    // 顶部标签
                    const selK = data.klines[selIdx];
                    if (selK) {
                        const label = "A";
                        ctx.font = "bold 11px monospace";
                        ctx.fillStyle = "rgba(0,0,0,0.75)";
                        ctx.fillRect(selX - 8, area.y - 18, 16, 16);
                        ctx.fillStyle = "#FFD700";
                        ctx.textAlign = "center";
                        ctx.fillText(label, selX, area.y - 6);
                    }
                }
            }
            drawCandles(klinesToDraw, area, priceRange, barStep, barWidth, subPixelOffset);
            if (getShowMa()) {
                try { drawMaLines(klinesToDraw, area, priceRange, barStep, subPixelOffset); }
                catch (e) { console.error("[drawMaLines错误]", e); }
            }
            if (showBi) drawBiLines(klinesToDraw, area, priceRange, barStep, subPixelOffset);
            if (showFx) drawFxMarkers(klinesToDraw, area, priceRange, barStep, subPixelOffset);
            // 双窗口新模式：红框出现后立即进入新中枢模式。
            // 请求返回前也先隐藏原中枢/线段/买卖点，避免红框出现后仍显示旧结构。
            const isSubNewZs = (data === dualSubData && dualShowNewZs);
            if (showZs && !isSubNewZs) drawZs(klinesToDraw, area, priceRange, barStep, subPixelOffset);
            if (showSeg && !isSubNewZs) drawSegLines(klinesToDraw, area, priceRange, barStep, subPixelOffset);
            if (showBsp && !isSubNewZs) drawBspMarkers(klinesToDraw, area, priceRange, barStep, subPixelOffset);
            if (isSubNewZs) drawDualNewZs(klinesToDraw, area, priceRange, barStep, subPixelOffset);
            drawWhiteHLine(klinesToDraw, area, priceRange, barStep, subPixelOffset);
            // 保护价线只画主图（dualSubData 是双窗副图；单窗模式它为 null，恒不等 → 恒画）
            if (data !== dualSubData) drawRunSegments(klinesToDraw, area, priceRange, barStep, subPixelOffset);
            // 股票「止盈止损」分段横虚线：只画主图（与保护价线同一约定）
            if (data !== dualSubData) drawTpslLines(klinesToDraw, area, priceRange, barStep, subPixelOffset);
            drawAnnotations(klinesToDraw, area, priceRange, barStep, subPixelOffset);
            drawViewportHighLow(klinesToDraw, area, priceRange, barStep, subPixelOffset);
            _overlayData = null;
            // 画线（同花顺式）：只画主图，位于 K 线/标注之上、十字光标之下。
            if (data !== dualSubData) drawDrawings(area, priceRange, barStep, subPixelOffset);
            drawCrosshair(klinesToDraw, area, priceRange, bottomBottomY, barStep, subPixelOffset,
                slotAreas, slotRanges);
            drawMeasureRect(area, priceRange, barStep, subPixelOffset);
            drawPriceAxis(area, priceRange);
            for (let si = 0; si < slotCount; si++) {
                BOTTOM_INDICATORS[_slotAt(si)].axis(slotAreas[si], slotRanges[si]);
            }
            drawDateAxis(klinesToDraw, barStep, subPixelOffset);
            drawCountdownBar(area);
            _drawOverlayIfNeeded(_overlayData, area);
            // 双窗口：在所有绘制完成后，画视口外指示箭头（确保不被覆盖）
            if (offscreenIndicator) {
                const arrowSize = 10;
                const arrowY = area.y + area.h / 2;
                ctx.fillStyle = "rgba(200, 200, 200, 0.6)";
                ctx.beginPath();
                if (offscreenIndicator.isLeft) {
                    ctx.moveTo(area.x + arrowSize + 4, arrowY - arrowSize);
                    ctx.lineTo(area.x + 4, arrowY);
                    ctx.lineTo(area.x + arrowSize + 4, arrowY + arrowSize);
                } else {
                    ctx.moveTo(area.x + area.w - arrowSize - 4, arrowY - arrowSize);
                    ctx.lineTo(area.x + area.w - 4, arrowY);
                    ctx.lineTo(area.x + area.w - arrowSize - 4, arrowY + arrowSize);
                }
                ctx.closePath();
                ctx.fill();
            }
            // 双窗口高亮：在灰框中间白线下方显示日期标签（同drawCrosshair完整信息）
            if (highlightCenterDate && highlightRange && highlightRange.isVisible) {
                const globalStart = Math.max(0, Math.floor(viewOffset));
                const centerIdx = Math.round((highlightRange.startIdx + highlightRange.endIdx) / 2);
                const centerX = globalIdxToX(centerIdx, globalStart, area.x, barStep, subPixelOffset);
                const centerKline = data.klines[centerIdx];
                if (centerKline) {
                    // 格式化日期
                    let shortDate;
                    if (freq === '15s') {
                        shortDate = getKlineEndTime(highlightCenterDate, true);
                    } else if (freq === '1m' || freq === '30m' || freq === '15m' || freq === '5m') {
                        shortDate = getKlineEndTime(highlightCenterDate);
                    } else if (freq === 'w') {
                        const dateParts = highlightCenterDate.split(/[-\/]/);
                        shortDate = dateParts[0].slice(2) + "/" + dateParts[1] + "/" + dateParts[2];
                    } else {
                        const dateParts = highlightCenterDate.split(/[-\/]/);
                        shortDate = dateParts[0].slice(2) + "/" + dateParts[1] + "/" + dateParts[2];
                    }
                    const d = new Date(highlightCenterDate.replace(/\//g, "-").replace(" ", "T"));
                    const weekDays = ["日", "一", "二", "三", "四", "五", "六"];
                    const weekDay = "周" + weekDays[d.getDay()];
                    // barsToRight: 从centerIdx到最右边可见K线
                    const rightGlobalIdx = globalStart + klines.length - 1;
                    const barsToRight = Math.max(1, rightGlobalIdx - centerIdx + 1);
                    // 涨跌幅: 从centerIdx到最右边可见K线
                    const prevKLine = centerIdx > 0 ? data.klines[centerIdx - 1] : null;
                    const startPrice = prevKLine ? prevKLine.close : centerKline.open;
                    const rightVisibleK = klines[klines.length - 1];
                    const totalChange = rightVisibleK.close - startPrice;
                    const totalChangePct = startPrice !== 0 ? (totalChange / startPrice * 100).toFixed(2) : "0.00";
                    const tcSign = totalChange >= 0 ? "+" : "";
                    // 跌时在括号内追加回本所需涨幅
                    let pctText = `${tcSign}${totalChangePct}%`;
                    if (totalChange < 0) {
                        const absPct = Math.abs(parseFloat(totalChangePct));
                        if (absPct > 0 && absPct < 100) {
                            const recoverPct = (absPct / (100 - absPct) * 100).toFixed(2);
                            pctText += `/+${recoverPct}%`;
                        }
                    }
                    const extraText = ` ${barsToRight}根 ${tcSign}${totalChange.toFixed(2)}(${pctText})`;
                    const dateText = shortDate + " " + weekDay + extraText;
                    ctx.font = "11px monospace";
                    const textW = ctx.measureText(dateText).width;
                    const labelH = 18;
                    const labelPad = 4;
                    let labelX = centerX - textW / 2 - labelPad;
                    if (labelX < area.x) labelX = area.x;
                    if (labelX + textW + labelPad * 2 > area.x + area.w) labelX = area.x + area.w - textW - labelPad * 2;
                    const labelY = area.y + area.h - labelH;
                    ctx.fillStyle = "#dcdcdc";
                    ctx.fillRect(labelX, labelY, textW + labelPad * 2, labelH);
                    ctx.fillStyle = "#333"; ctx.textAlign = "left";
                    if (totalChange < 0) {
                        // 分段绘制：前半部分黑色，回本百分比红色
                        const recoverSuffix = `/+${(Math.abs(parseFloat(totalChangePct)) / (100 - Math.abs(parseFloat(totalChangePct))) * 100).toFixed(2)}%`;
                        const recoverPart = `/${recoverSuffix})`;
                        const splitIdx = dateText.lastIndexOf(recoverPart);
                        if (splitIdx > 0) {
                            ctx.fillText(dateText.substring(0, splitIdx), labelX + labelPad, labelY + 13);
                            const prefixW = ctx.measureText(dateText.substring(0, splitIdx)).width;
                            ctx.fillStyle = "#fd1050";
                            ctx.fillText(dateText.substring(splitIdx), labelX + labelPad + prefixW, labelY + 13);
                        } else {
                            ctx.fillText(dateText, labelX + labelPad, labelY + 13);
                        }
                    } else {
                        ctx.fillText(dateText, labelX + labelPad, labelY + 13);
                    }
                }
            }
            // 恢复全局变量
            viewOffset = _savedViewOffset; viewCount = _savedViewCount;
            mouseX = _savedMouseX; mouseY = _savedMouseY;
            currentFreq = _savedCurrentFreq;
            chartData = _savedChartData;
            _bottomSlots = _savedBottomSlots;
            // 只在主窗口（上面窗口或单窗口）更新统计
            if (data === _savedChartData || !isDualWindow) {
                generateStats();
            }
            // 始终更新slider（双窗口下根据激活窗口显示对应数据范围）
            updateSlider();
        }

        // ============================================================
        // 红框调试面板已暂时禁用（2026-08-26，按需注释而非删除）。
        // 原实现保存在下方 /* ... */ 块内；恢复时解开注释并删除 no-op 占位即可。
        // 注意：红框本身（Ctrl 选中 / 新中枢计算）不受影响，仅面板不显示。
        // ============================================================
        /*
        // 红框调试面板更新（不依赖console.log，即使F12过滤也能在页面上看到）
        function updateRedFrameDebug() {
            var dbg = document.getElementById("redframe-debug");
            if (!dbg || !isDualWindow) return;
            var st = window._lastRedFrameStatus;
            if (!st) return;
            dbg.style.display = "block";
            var stateEl = document.getElementById("rfdb-state");
            var detailEl = document.getElementById("rfdb-detail");
            // 显示灰色框状态
            var gs = window._lastGrayStatus;
            var grayInfo = "";
            if (gs && gs.startIdx !== undefined) {
                grayInfo = " 灰[" + gs.startIdx + "-" + gs.endIdx + (gs.isVisible ? "✓" : "✗") + "]";
            }
            if (st.state === "SKIP") {
                stateEl.textContent = "跳过";
                stateEl.style.color = "#ffa710";
                var extra = "";
                if (window._lastCalcRedRangeError) extra += " ERR:" + window._lastCalcRedRangeError;
                if (st.aDt) extra += " aDt=" + st.aDt;
                if (st.bDt) extra += " bDt=" + st.bDt;
                if (st.bottomFirst) extra += " btm1st=" + st.bottomFirst;
                if (st.bottomLast) extra += " btmLast=" + st.bottomLast;
                detailEl.textContent = (st.reason||"") + grayInfo + extra + " redRange=" + st.redRange + " hl=" + st.highlightRange + " vis=" + st.isVisible;
            } else if (st.state === "DRAW") {
                stateEl.textContent = "已绘制";
                stateEl.style.color = "#4caf50";
                function fmtDate(d) {
                    if (!d) return "?";
                    if (d.length >= 16) return d.slice(5, 16);
                    return d.slice(5, 10);
                }
                detailEl.textContent = "[" + fmtDate(st.leftDate) + ", " + fmtDate(st.rightDate) + "]";
            } else if (st.state === "OK") {
                stateEl.textContent = "计算OK";
                stateEl.style.color = "#2196f3";
                detailEl.textContent = "A/B[" + st.aIdx + "," + st.bIdx + "] 灰[" + st.grayStart + "," + st.grayEnd + "] before=" + st.before + " after=" + st.after + grayInfo;
            } else {
                stateEl.textContent = st.state || "--";
                stateEl.style.color = "#fff";
                detailEl.textContent = "";
            }
        }
        */
        // no-op 占位：保留各处 updateRedFrameDebug() 调用不致报错，面板不再显示
        function updateRedFrameDebug() {}

        // 上面窗口鼠标移动时更新下面窗口高亮并重绘下面窗口
        function updateDualHighlight() {
            if (!isDualWindow || !dualSubData) return;
            if (mouseX >= 0) {
                dualHighlightRange = calcGrayRange(mouseX);
                // 只有按住 Ctrl 键时才计算红框（耗资源操作），否则只显示灰框
                dualRedRange = (_ctrlPressed && dualHighlightRange) ? dualHighlightRange.redRange : null;
                // 更新状态A：区间是否在视口外
                dualOffscreenState = dualHighlightRange && !dualHighlightRange.isVisible;
                // 更新调试面板：显示灰框状态
                if (dualHighlightRange && dualHighlightRange.startIdx !== undefined) {
                    window._lastGrayStatus = {
                        startIdx: dualHighlightRange.startIdx,
                        endIdx: dualHighlightRange.endIdx,
                        isVisible: dualHighlightRange.isVisible,
                        redRange: !!dualRedRange
                    };
                } else {
                    window._lastGrayStatus = { noMatch: true };
                }
            }
            renderBottom();
        }

        // 双窗口新模式：红框出现后，请求用红框内笔计算新中枢
        function updateDualNewZs() {
            if (!isDualWindow || !dualSubData || !dualHighlightRange) {
                if (dualShowNewZs) {
                    dualShowNewZs = false;
                    dualNewZsData = null;
                }
                return;
            }
            const rr = dualHighlightRange.redRange;
            if (!rr) {
                if (dualShowNewZs) {
                    dualShowNewZs = false;
                    dualNewZsData = null;
                }
                return;
            }
            const aIdx = rr.aIdx;
            const bIdx = rr.bIdx;
            if (aIdx === undefined || bIdx === undefined) {
                return;
            }
            // 红框对应的灰框区间不在当前下面窗口视口内时，不切换新中枢
            if (!dualHighlightRange.isVisible) {
                if (dualShowNewZs) {
                    dualShowNewZs = false;
                    dualNewZsData = null;
                }
                return;
            }
            // 红框左右边界时间（子级别K线格式，传给后端由 _red_range_bi_sequence 找笔）
            const subKlines = dualSubData.klines;
            const leftDate = subKlines[aIdx].date;
            const rightDate = subKlines[bIdx].date;
            const requestKey = dualSubFreq + ":" + leftDate + ":" + rightDate;
            if (dualNewZsFailedKey === requestKey) {
                return;
            }
            if (dualShowNewZs && dualNewZsLeftDate === leftDate && dualNewZsRightDate === rightDate) {
                return;
            }
            dualNewZsLeftDate = leftDate;
            dualNewZsRightDate = rightDate;
            dualShowNewZs = true;
            dualNewZsData = null;
            const code = dualSubData.meta.symbol;
            const isReplay = dualSubData.meta && dualSubData.meta.is_replay;
            let url = "/api/stocks/" + encodeURIComponent(code) + "/red-range?freq=" + dualSubFreq + "&left_date=" + encodeURIComponent(leftDate) + "&right_date=" + encodeURIComponent(rightDate);
            if (isReplay) {
                const endDate = document.getElementById("goto-date-input").value;
                url += "&end_date=" + encodeURIComponent(endDate);
            }
            fetch(url)
                .then(resp => resp.json())
                .then(data => {
                    if (data.error) {
                        console.error("[dual_zs] 后端错误:", data.error);
                        if (dualNewZsLeftDate === leftDate && dualNewZsRightDate === rightDate) {
                            dualNewZsFailedKey = requestKey;
                            dualShowNewZs = false;
                            dualNewZsData = null;
                            renderBottom();
                        }
                        return;
                    }
                    if (dualNewZsLeftDate === leftDate && dualNewZsRightDate === rightDate) {
                        dualNewZsFailedKey = "";
                        dualNewZsData = data;
                        dualShowNewZs = true;
                        renderBottom();
                    }
                })
                .catch(err => {
                    console.error("[dual_zs] 请求失败:", err);
                    if (dualNewZsLeftDate === leftDate && dualNewZsRightDate === rightDate) {
                        dualNewZsFailedKey = requestKey;
                        dualShowNewZs = false;
                        dualNewZsData = null;
                        renderBottom();
                    }
                });
        }

        // ══ 日分隔（日内周期）：交易日界线 ══════════════════════════════════
        // 用户口径（2026-12-19 拍板）：
        //   · 期货夜盘归下一交易日 → 采用会话规则，不维护交易日历；
        //   · 只画竖线：日期签不做、隔日底纹不做、不用灰色矩形（与中枢矩形冲突）。
        // 判定口径：
        //   · 前一根时:分在日盘收盘窗 [14:00, 18:00) 内，且与后一根的间隔「严格大于周期本身」
        //     （即后一根不是同一交易日的连续 bar）⇒ 后一根 = 新交易日首根。
        //   · 阈值必须严格大于周期跨度：30m 图同一交易日内相邻间隔恒为 30min。若用 ≥30 判定，
        //     14:00→14:30 会被误判为日界；股票/指数时间戳取结束时刻（…14:00/14:30/15:00）时
        //     14:30→15:00 再中一条，而期指取开始时刻（…14:00/14:30）只中一条
        //     → 30m 图多画线，且个股/指数与期指的错法还不一样。
        //   · 股票 / 指数：15:00 收盘 → 次日开盘 ✓。
        //   · 期货：日盘收盘 → 夜盘开盘（21:00）记新交易日 ✓；夜盘结束 → 次日 09:00 的
        //     跳空不记（夜盘与次日日盘同属一个交易日）；跨零点夜盘（如至 02:30）也不在 0 点切 ✓。
        //   · 午休 11:30 → 13:00/13:30：前根 11:30 不在收盘窗 ⇒ 不误判 ✓。
        const DAY_SEP_FREQ_SPAN_MIN = { "30m": 30, "15m": 15, "5m": 5, "1m": 1, "15s": 0.25 };  // 周期跨度（分钟）：日界间隔必须严格大于它
        const DAY_CLOSE_TOD_FROM = 14 * 60;                     // 日盘收盘窗起（含）：14:00
        const DAY_CLOSE_TOD_TO = 18 * 60;                       // 日盘收盘窗止（不含）：18:00
        const DAY_SEP_COLOR = "rgba(255,255,255,0.14)";         // 比网格 0.04 亮、远暗于 K 线

        // 解析 K 线时间标签 → { ms, tod }：ms 用 UTC 拼接只作差值（不受本地时区影响），
        // tod = 当天分钟数。兼容 "YYYY/MM/DD HH:MM" 与 "YYYY-MM-DD HH:MM:SS" 两种数据源格式。
        function _parseKlineDateTime(dateStr) {
            if (typeof dateStr !== "string") return null;
            const p = dateStr.trim().split(/[-\/\s:]+/);
            if (p.length < 5) return null;
            const y = parseInt(p[0], 10), mo = parseInt(p[1], 10), d = parseInt(p[2], 10);
            const hh = parseInt(p[3], 10), mm = parseInt(p[4], 10);
            const ss = p.length > 5 ? parseInt(p[5], 10) : 0;
            if (!(y > 0) || !(mo >= 1 && mo <= 12) || !(d >= 1 && d <= 31)
                || !(hh >= 0 && hh <= 23) || !(mm >= 0 && mm <= 59) || !(ss >= 0 && ss <= 59)) return null;
            return { ms: Date.UTC(y, mo - 1, d, hh, mm, ss), tod: hh * 60 + mm };
        }

        // 返回「新交易日首根」的局部下标数组（0 基，不含 0；非日内周期恒返回空数组）。
        // 纯函数：只读 klines[i].date 与 freq，不碰 ctx / 全局状态 → 供渲染层与测试共用。
        function calcDayBoundaryStarts(klines, freq) {
            const out = [];
            if (!klines || klines.length < 2) return out;
            if (INTRADAY_FREQS_JS.indexOf(freq) < 0) return out;
            const freqSpan = DAY_SEP_FREQ_SPAN_MIN[freq];
            if (!(freqSpan > 0)) return out;
            let prev = _parseKlineDateTime(klines[0].date);
            for (let i = 1; i < klines.length; i++) {
                const cur = _parseKlineDateTime(klines[i].date);
                if (!prev || !cur) { prev = cur; continue; }
                const gapMin = (cur.ms - prev.ms) / 60000;
                if (gapMin > freqSpan
                    && prev.tod >= DAY_CLOSE_TOD_FROM && prev.tod < DAY_CLOSE_TOD_TO) {
                    out.push(i);
                }
                prev = cur;
            }
            return out;
        }

        // 日界线绘制：在新交易日首根的槽位左沿（两根 K 线空隙中线）画 1px 实线竖线，
        // 纵向从主图顶贯穿到全部副图槽底。
        // 调用点在 drawGrid 之后、所有数据层之前 ⇒ 处于最底层：K 线 / 指标柱 / 中枢的填充与
        // 虚线框 / 笔线 / 买卖点全部压在它上面，不遮挡、不压暗任何数据，也不占价格区间。
        // 不用虚线（中枢边框 dashed[4,3]、十字光标 dashed[4,4] 已占用虚线语法），不用填充矩形。
        function drawDayBoundaries(klines, area, barStep, subPixelOffset, freq) {
            if (!klines || klines.length < 2) return;
            const starts = calcDayBoundaryStarts(klines, freq);
            if (!starts.length) return;
            const y0 = area.y, y1 = getBottomAreaBottomY();
            const rightBound = area.x + area.w;
            ctx.save();
            ctx.strokeStyle = DAY_SEP_COLOR;
            ctx.lineWidth = 1;
            ctx.setLineDash([]);
            for (let k = 0; k < starts.length; k++) {
                const rawX = area.x + barStep * starts[k] - subPixelOffset;
                if (rawX <= area.x || rawX >= rightBound) continue;
                const x = Math.floor(rawX) + 0.5;   // 对齐像素网格：1px 实线不糊边
                ctx.beginPath();
                ctx.moveTo(x, y0);
                ctx.lineTo(x, y1);
                ctx.stroke();
            }
            ctx.restore();
        }

        function drawGrid(area, range) {
            ctx.strokeStyle = COLORS.grid; ctx.lineWidth = 1;
            if (_logScale && range.min > 0) {
                // 等比坐标：网格线按对数均匀分布，视觉上"下密上疏"
                const logMin = Math.log(range.min);
                const logMax = Math.log(range.max);
                for (let i = 0; i <= 5; i++) {
                    const logPrice = logMin + (logMax - logMin) * (i / 5);
                    const price = Math.exp(logPrice);
                    const y = priceToY(price, area, range);
                    ctx.beginPath(); ctx.moveTo(area.x, y); ctx.lineTo(area.x + area.w, y); ctx.stroke();
                }
            } else {
                // 等差坐标：网格线按像素等距分布
                for (let i = 0; i <= 5; i++) {
                    const y = area.y + (area.h / 5) * i;
                    ctx.beginPath(); ctx.moveTo(area.x, y); ctx.lineTo(area.x + area.w, y); ctx.stroke();
                }
            }
        }

        function drawCandles(klines, area, priceRange, barStep, barWidth, subPixelOffset) {
            klines.forEach((k, i) => {
                const x = area.x + barStep * i + barStep / 2 - subPixelOffset;
                const openY = priceToY(k.open, area, priceRange);
                const closeY = priceToY(k.close, area, priceRange);
                const highY = priceToY(k.high, area, priceRange);
                const lowY = priceToY(k.low, area, priceRange);
                // 翻转视图下Y轴反转，highY和lowY视觉位置互换：visTop始终是视觉顶部
                const visTop = _isMirrorMode ? lowY : highY;
                const visBot = _isMirrorMode ? highY : lowY;
                const bodyTop = Math.min(openY, closeY);
                const bodyH = Math.max(1, Math.abs(closeY - openY));

                if (k.close === k.open) {
                    // 收盘价等于开盘价，画十字线（竖线+横线，宽度一致）
                    ctx.fillStyle = "#FFFFFF";
                    ctx.fillRect(x - 0.5, visTop, 1, visBot - visTop);          // 竖线：上影线到下影线
                    ctx.fillRect(x - barWidth / 2, closeY - 0.5, barWidth, 1); // 横线：在收盘价位置，与竖线同宽
                } else {
                    // 翻转视图下颜色与空心/实心样式对调：原阳线(涨)显示为阴线样式，原阴线(跌)显示为阳线样式
                    const drawAsRise = _isMirrorMode ? (k.close < k.open) : (k.close > k.open);
                    if (drawAsRise) {
                        // 阳线样式：空心红
                        ctx.fillStyle = "#FF3C3C";
                        if (visTop < bodyTop) {
                            ctx.fillRect(x - 0.5, visTop, 1, bodyTop - visTop);
                        }
                        if (bodyTop + bodyH < visBot) {
                            ctx.fillRect(x - 0.5, bodyTop + bodyH, 1, visBot - bodyTop - bodyH);
                        }
                        ctx.strokeStyle = "#FF3C3C"; ctx.lineWidth = 1;
                        ctx.strokeRect(x - barWidth / 2, bodyTop, barWidth, bodyH);
                    } else {
                        // 阴线样式：实心青
                        ctx.fillStyle = "#00F0F0";
                        ctx.fillRect(x - 0.5, visTop, 1, visBot - visTop);
                        ctx.fillRect(x - barWidth / 2, bodyTop, barWidth, bodyH);
                        ctx.fillRect(x - 0.5, bodyTop + bodyH, 1, visBot - bodyTop - bodyH);
                    }
                }
            });
        }

        function drawMacd(klines, macdArea, macdRange, barStep, barWidth, subPixelOffset, valOf) {
            // valOf（可选）：返回该K线的 {dif, dea, macd}；缺省用K线自身的价格MACD字段。
            // 传入取值函数即复用同一套画法绘制「成交额/量 类MACD」（见 drawVolumeMacd）——
            // 翻转视图/零线/柱宽等口径天然一致，不会出现两套画法各自漂移。
            const getVals = valOf || function(k) { return k; };
            // 翻转视图：MACD柱绕零线翻转（正柱→零线下方），颜色对调；dif/dea线Y轴翻转
            const range = macdRange.max - macdRange.min;
            const macdToY = (v) => _isMirrorMode
                ? macdArea.y + (v - macdRange.min) / range * macdArea.h
                : macdArea.y + macdArea.h - (v - macdRange.min) / range * macdArea.h;
            // 零线Y坐标：用 macdToY(0) 统一计算，翻转模式下自动翻转（与dif/dea线一致）
            const zeroY = macdToY(0);
            klines.forEach((k, i) => {
                const x = macdArea.x + barStep * i + barStep / 2 - subPixelOffset;
                const v = getVals(k) || ZERO_MACD_VALS;
                const isUp = v.macd >= 0;
                ctx.fillStyle = (_isMirrorMode ? !isUp : isUp) ? COLORS.macdUp : COLORS.macdDown;
                const macdH = Math.abs(v.macd) / range * macdArea.h;
                const y = isUp ? (_isMirrorMode ? zeroY : zeroY - macdH)
                               : (_isMirrorMode ? zeroY - macdH : zeroY);
                ctx.fillRect(x - barWidth / 2, y, barWidth, macdH);
            });
            ctx.strokeStyle = COLORS.dif; ctx.lineWidth = 1;
            ctx.beginPath();
            klines.forEach((k, i) => {
                const x = macdArea.x + barStep * i + barStep / 2 - subPixelOffset;
                const y = macdToY((getVals(k) || ZERO_MACD_VALS).dif);
                if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
            });
            ctx.stroke();
            ctx.strokeStyle = COLORS.dea; ctx.lineWidth = 1;
            ctx.beginPath();
            klines.forEach((k, i) => {
                const x = macdArea.x + barStep * i + barStep / 2 - subPixelOffset;
                const y = macdToY((getVals(k) || ZERO_MACD_VALS).dea);
                if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
            });
            ctx.stroke();
            ctx.strokeStyle = "rgba(255,255,255,0.2)"; ctx.lineWidth = 1;
            ctx.beginPath(); ctx.moveTo(macdArea.x, zeroY); ctx.lineTo(macdArea.x + macdArea.w, zeroY); ctx.stroke();
            // ── 金叉 / 死叉箭头（价格MACD 与 成交额/量 类MACD 各画自己一槽）──
            // 取值一律走 getVals：价格MACD 拿 K 线自身的 dif/dea，类MACD 拿 volMacdOf，
            // 判定与落点都跟着本槽的取值走 —— 成交额/量的交叉留在 vol 槽，不会串到 MACD 槽。
            drawMacdCrossArrows(klines, macdArea, macdToY, barStep, subPixelOffset, getVals);
        }

        // ═══════════════════════════════════════════════════════════════
        // MACD 金叉 / 死叉箭头
        // ═══════════════════════════════════════════════════════════════
        // 判定口径：
        //   金叉 = 本根 dif > dea（等于不算）且 前一根 dif <= dea
        //   死叉 = 本根 dif < dea（等于不算）且 前一根 dif >= dea
        // 用户口径里的「等于不算」落在**本根**的严格不等号上：本根 dif == dea 时
        // 既不是金叉也不是死叉。前一根相等按 CROSS() 惯例并入旧侧（贴着零轴走一串
        // 等值后一旦分开仍记一次交叉；否则横盘贴线段会整段漏信号）。首根无前值不判。
        // 颜色取 COLORS.macdUp / COLORS.macdDown —— 与红/绿柱**同一个常量**，
        // 不另写字面量：改柱色时箭头自动跟随，也不会出现"两套红"。
        // 翻转视图：落点、朝向、颜色**一起翻** —— 与柱 / 线 / 标签行同一套视角口径
        //   （翻转后正柱落到零线下方、红青对调，见 drawMacd）。所以金叉在翻转视图下
        //   画成「绿箭头朝下」、死叉画成「红箭头朝上」；落点仍由调用方的 macdToY 算。
        // 几何：尾巴落在交叉点（dif/dea 均值），箭头朝语义方向生长；尖端越出绘图窗
        // 时整体夹回窗内 —— 宁可尖端离交叉点几像素，也不许画到标签行或相邻槽上。
        const MACD_CROSS_H = 10;   // 箭头总高（尾 → 尖，px）
        const MACD_CROSS_HW = 4;   // 箭头头部半宽（px）
        function drawMacdCrossArrows(klines, area, macdToY, barStep, subPixelOffset, valsOf) {
            const n = klines ? klines.length : 0;
            if (n < 2 || !(area.h > MACD_CROSS_H + 2)) return;
            const at = function (i) {
                const v = (valsOf && valsOf(klines[i])) || ZERO_MACD_VALS;
                const dif = v.dif, dea = v.dea;
                // 只认有限数值：缺字段 / null / NaN 一律不判。
                // （NaN 的比较恒 false，会静默吞掉交叉；null 若走 Number() 会被当成
                //   0 这个**合法值**参与比较 —— 两条都会伪造或漏掉信号。）
                return (typeof dif === 'number' && typeof dea === 'number'
                        && isFinite(dif) && isFinite(dea)) ? { dif: dif, dea: dea } : null;
            };
            const flip = _isMirrorMode;                      // 翻转视图：朝向与颜色一起翻
            const headH = Math.round(MACD_CROSS_H * 0.6);    // 箭头头部高（其余为杆）
            const stemHW = 1;                                // 杆半宽
            const lo = area.y + 1, hi = area.y + area.h - 1; // 可视窗口（留 1px 余量）
            let prev = at(0);
            for (let i = 1; i < n; i++) {
                const cur = at(i);
                if (!prev || !cur) { prev = cur; continue; }   // 缺值/NaN 不判，也不中断后续
                const golden = cur.dif > cur.dea && prev.dif <= prev.dea;
                const death = cur.dif < cur.dea && prev.dif >= prev.dea;
                prev = cur;
                if (!golden && !death) continue;
                // 交叉点高度 = 两根线交点：同根已一上一下，取均值即交点的线性近似。
                let yTail = macdToY((cur.dif + cur.dea) / 2);
                const dir = (golden ? -1 : 1) * (flip ? -1 : 1);  // −1 = 朝上（屏幕），+1 = 朝下；翻转取反
                let yTip = yTail + dir * MACD_CROSS_H;
                if (dir < 0 && yTip < lo) { yTail += lo - yTip; yTip = lo; }
                if (dir > 0 && yTip > hi) { yTail -= yTip - hi; yTip = hi; }
                const x = area.x + barStep * i + barStep / 2 - subPixelOffset;
                const yOf = function (off) { return yTail + dir * off; };  // off: 0 = 尾 … H = 尖
                ctx.fillStyle = (golden !== flip) ? COLORS.macdUp : COLORS.macdDown;
                ctx.beginPath();
                ctx.moveTo(x, yOf(MACD_CROSS_H));
                ctx.lineTo(x - MACD_CROSS_HW, yOf(MACD_CROSS_H - headH));
                ctx.lineTo(x - stemHW, yOf(MACD_CROSS_H - headH));
                ctx.lineTo(x - stemHW, yOf(0));
                ctx.lineTo(x + stemHW, yOf(0));
                ctx.lineTo(x + stemHW, yOf(MACD_CROSS_H - headH));
                ctx.lineTo(x + MACD_CROSS_HW, yOf(MACD_CROSS_H - headH));
                ctx.closePath();
                ctx.fill();
            }
        }

        // 成交额/量 的类MACD绘制：画法完全复用 drawMacd，只换取值来源
        function drawVolumeMacd(klines, volArea, macdRange, barStep, barWidth, subPixelOffset) {
            drawMacd(klines, volArea, macdRange, barStep, barWidth, subPixelOffset, volMacdOf);
        }

        // 两融余额类MACD：画法完全复用 drawMacd（含翻转视图的柱/线/颜色/金叉箭头），
        // 只换取值来源；与成交额/量类MACD 用同一个注入口。
        function drawMarginMacd(klines, marginArea, macdRange, barStep, barWidth, subPixelOffset) {
            drawMacd(klines, marginArea, macdRange, barStep, barWidth, subPixelOffset, marginMacdOf);
        }

        // ══ RSI 槽（RSI(12)）════════════════════════════════════════════════
        // 数据来自后端：App/AppUtils.calculate_rsi → SSE 逐根下发 k.rsi。
        // 前端**零计算** —— 与 MACD 读 k.dif/dea/macd 完全同构；显示处理也照前端
        // MACD 指标那一套（值域 / 绘制 / 纵轴 / 标签 / 翻转），唯一差别是指标定义
        // 本身：单线，且值域随可见窗口自适应（见 getRsiRange）。
        function rsiOf(k) {
            const v = k ? k.rsi : undefined;
            return (typeof v === 'number' && isFinite(v)) ? v : null;
        }

        // RSI 值域**随可见窗口自适应**（与 getMacdRange 同机制：只吃 getVisibleKlines()
        // 那一刀切出来的 klines），不再固定 [0,100]。固定值域会让缩放/滚动对 RSI 曲线
        // 毫无影响 —— 放大后被压成一条直线（通达信副图是「自动」纵轴：按当前显示区间
        // 的最大/最小值铺刻度，缩放时范围跟着变；另有「固定」模式才手填上下边界）。
        // 上下各留 5% 余量（与 getPriceRange 同口径）；整窗无 rsi（全缺值）回落 [0,100]。
        // ★ 留白后必须**夹回 [0,100]**：RSI 是有界量，刻度落在定义域外一定是错的 ——
        //   实测（上证指数日K）窗口里有 RSI = 0 的K线时，下沿被留白算成 −4.76 印在
        //   纵轴上；反向（窗口含 RSI = 100，暖机段给过）上沿会越过 100。
        //   RSI = 0 / 100 不是占位值，是本实现的**暖机口径**产物：见
        //   App/AppUtils.calculate_rsi（前端只读 k.rsi）—— 前 period−1 根的 up/down
        //   走简单平均，这批 diff 一根上涨都没有 ⇒ ups = 0 ⇒ rs = 0 ⇒ RSI = 0.0。
        function getRsiRange(klines) {
            if (!klines || !klines.length) return { min: 0, max: 100 };
            let min = Infinity, max = -Infinity;
            klines.forEach(k => {
                const v = rsiOf(k);
                if (v === null) return;
                if (v < min) min = v;
                if (v > max) max = v;
            });
            if (min === Infinity) return { min: 0, max: 100 };
            let lo, hi;
            if (max - min < 1e-9) {          // 全等（含整窗恒 50）：给个不塌陷的窗口
                const d = Math.max(1, Math.abs(max) * 0.05);
                lo = min - d; hi = max + d;
            } else {
                const margin = (max - min) * 0.05;
                lo = min - margin; hi = max + margin;
            }
            return { min: Math.max(0, lo), max: Math.min(100, hi) };
        }

        // 值 → Y。翻转视图只翻 Y 方向，值原样参与计算（与 drawMacd 的 macdToY 同式）。
        function rsiToY(v, area, range) {
            const span = range.max - range.min;
            return _isMirrorMode
                ? area.y + (v - range.min) / span * area.h
                : area.y + area.h - (v - range.min) / span * area.h;
        }

        // 折线**分段取色**：值 → 颜色。三档色全走 COLORS 引用（不写颜色字面量）——
        //   ≥ 超买阈值 → MACD 红柱色、≤ 超卖阈值 → MACD 绿柱色、其余 → 白（COLORS.rsi）。
        // 翻转视图：超买 / 超卖两档**对调**（与 MACD 柱、K 线、成交量柱同一套口径 ——
        //   翻转后高值画在下方、红青互换），中轴白不变。只在此一处翻，drawRsi 不再翻第二次。
        function rsiColorOf(v) {
            if (v >= RSI_SEG_OVER) return _isMirrorMode ? COLORS.macdDown : COLORS.macdUp;
            if (v <= RSI_SEG_UNDER) return _isMirrorMode ? COLORS.macdUp : COLORS.macdDown;
            return COLORS.rsi;
        }

        // 相邻两点之间的**变色点**：返回 (0, 1) 内的 t（升序），两端 0 / 1 由调用方补。
        //   值沿相邻两点线性 ⇒ 与两条阈值线各解一次交点即可；一段同时跨两条（如 10 → 90）
        //   给两个 t。t 落在 0 / 1 上（端点恰好压在阈值上）不算断点 —— 这类「擦线」不产生
        //   零长段，归色一律交给 rsiColorOf 按**子段中点**判（≥ 归红 / ≤ 归绿只写一次）。
        function rsiSegmentCuts(v0, v1) {
            const dv = v1 - v0;
            if (dv === 0) return [];
            return [RSI_SEG_OVER, RSI_SEG_UNDER]
                .map(th => (th - v0) / dv)
                .filter(t => t > 0 && t < 1)
                .sort((a, b) => a - b);
        }

        // RSI 折线（单线**分段着色**）+ 50 中轴 + 超买 / 超卖两条参考线
        //   （取值 = 当前生效阈值，默认 80 / 20，见 RSI_REF_VALUES / _applyRsiThresholds）。
        // 三条水平线的 y **全部走同一个 rsiToY(v)**，禁止手写 area.h * 0.2 / * 0.8 之类
        // 相对比例 —— MACD 那条 0 轴踩过的坑正是"同一条线用两个式子算"。
        // 值域自适应后参考线可能整体出界（放大到趋势段时两条阈值线都在窗外）：出界那条
        //   直接不画 —— 照画会落到相邻区域上（MACD 的 0 轴就有这个隐患）。
        // 折线按超买 / 超卖**分段着色**（见 rsiColorOf）：≥ 上沿 → MACD 红柱色、≤ 下沿 →
        //   MACD 绿柱色、其余 → 白；变色点取在与阈值线的交点上（rsiSegmentCuts 线性插值），
        //   同色连续的子段合并成一条 path，只在变色处断笔。
        // 翻转视图：三条线与折线整体镜像（超买 ↔ 超卖互换、50 是不动点）；取色随视角
        //   对调（只在 rsiColorOf 一处翻），数值不变。
        function drawRsi(klines, area, range, barStep, subPixelOffset) {
            // 三条线**同一套线型**（细点虚线），只靠明度区分中轴与超买超卖：
            // 50 中轴略亮（0.2），两条阈值线略暗（0.15）。
            ctx.lineWidth = 1;
            ctx.setLineDash(RSI_REF_DASH);
            RSI_REF_VALUES.forEach(v => {
                if (v < range.min || v > range.max) return;   // 出界不画（见函数头说明）
                const y = rsiToY(v, area, range);
                ctx.strokeStyle = (v === 50) ? "rgba(255,255,255,0.2)" : "rgba(255,255,255,0.15)";
                ctx.beginPath(); ctx.moveTo(area.x, y); ctx.lineTo(area.x + area.w, y); ctx.stroke();
            });
            ctx.setLineDash([]);
            // 折线：k.rsi 缺失的点不画（与 k.dif 缺失时 ZERO_MACD_VALS 兜底同思路）。
            // 分段着色：相邻两根之间按 rsiSegmentCuts 切开，逐子段用 rsiColorOf 取色；
            //   **同色连续的子段合并进同一条 path**（保留折线拐点连接），只在变色处断笔。
            //   整段归色不行 —— 一段从 79 拉到 85 的线若整段判色，越过阈值的那半截会跟着
            //   另一半的色走（80 → 10 的长段更明显：整段判红，超卖区那截却没上绿）。
            ctx.lineWidth = 1;
            let prev = null;      // 上一根有值的点 {x, v}
            let run = null;       // 当前同色段 {color, pts: [{x, v}]}
            const flushRun = () => {
                if (!run) return;
                ctx.strokeStyle = run.color;
                ctx.beginPath();
                run.pts.forEach((p, j) => {
                    const y = rsiToY(p.v, area, range);
                    if (j === 0) ctx.moveTo(p.x, y); else ctx.lineTo(p.x, y);
                });
                ctx.stroke();
                run = null;
            };
            klines.forEach((k, i) => {
                const v = rsiOf(k);
                if (v === null) { flushRun(); prev = null; return; }   // 缺值 ⇒ 断笔
                const x = area.x + barStep * i + barStep / 2 - subPixelOffset;
                if (prev === null) { prev = { x: x, v: v }; return; }
                const ts = [0].concat(rsiSegmentCuts(prev.v, v), [1]);
                for (let j = 0; j < ts.length - 1; j++) {
                    const ta = ts[j], tb = ts[j + 1];
                    // 断点处的 x / v 按同一比例线性插值（v 线性 ⇒ y 仍走 rsiToY 同源）
                    const pa = { x: prev.x + (x - prev.x) * ta, v: prev.v + (v - prev.v) * ta };
                    const pb = { x: prev.x + (x - prev.x) * tb, v: prev.v + (v - prev.v) * tb };
                    const col = rsiColorOf((pa.v + pb.v) / 2);    // 归色看子段中点
                    if (!run || run.color !== col) {
                        flushRun();                               // 变色：上一段收口（末点 = pa）
                        run = { color: col, pts: [pa, pb] };
                    } else {
                        run.pts.push(pb);
                    }
                }
                prev = { x: x, v: v };
            });
            flushRun();
            ctx.setLineDash([]);
        }


        function drawVolume(klines, volArea, volRange, barStep, barWidth, subPixelOffset) {
            // 底部柱状图（股票=成交额，期货=成交量）：与K线风格一致
            //   红柱（涨）= 空心，颜色 #FF3C3C，与阳K线一致
            //   绿柱（跌）= 实心，颜色 #00F0F0，与阴K线一致
            klines.forEach((k, i) => {
                const x = volArea.x + barStep * i + barStep / 2 - subPixelOffset;
                // 翻转视图：颜色与空心/实心样式对调（与drawCandles一致）
                const drawAsRise = _isMirrorMode ? (k.close < k.open) : (k.close > k.open);
                const volH = (getVolMetric(k) / volRange.max) * volArea.h;
                // 成交量(额)恒为正值，柱子始终从底部向上生长，翻转视图下不翻转柱方向（仅翻转颜色）
                const y = volArea.y + volArea.h - volH;
                if (drawAsRise) {
                    // 红柱：空心，只画边框
                    ctx.strokeStyle = "#FF3C3C"; ctx.lineWidth = 1;
                    ctx.strokeRect(x - barWidth / 2, y, barWidth, volH);
                } else {
                    // 绿柱：实心
                    ctx.fillStyle = "#00F0F0";
                    ctx.fillRect(x - barWidth / 2, y, barWidth, volH);
                }
            });
        }

        function drawBiLines(klines, area, priceRange, barStep, subPixelOffset) {
            if (!chartData || !chartData.bis.length) return;
            const map = buildGlobalDateMap();
            const globalStart = Math.max(0, Math.floor(viewOffset));
            const globalEnd = globalStart + viewCount;
            const rightBound = area.x + area.w;
            ctx.lineWidth = 1;
            chartData.bis.forEach(bi => {
                let s = dateToGlobalIdx(bi.sdt, map), e = dateToGlobalIdx(bi.edt, map);
                if (s === undefined || e === undefined) return;
                // 笔的两端都必须在视口内才显示（确保成笔条件在当前视口内成立）
                if (s < globalStart || s >= globalEnd || e < globalStart || e >= globalEnd) return;
                let x1 = globalIdxToX(s, globalStart, area.x, barStep, subPixelOffset);
                let x2 = globalIdxToX(e, globalStart, area.x, barStep, subPixelOffset);
                // 裁剪到图表主区域内
                if (x2 < area.x || x1 > rightBound) return;
                x1 = Math.max(area.x, x1);
                x2 = Math.min(rightBound, x2);
                const y1 = priceToY(bi.fx_a_price, area, priceRange);
                const y2 = priceToY(bi.fx_b_price, area, priceRange);
                // 未确定的笔用虚线绘制，确定的笔用实线
                // 原值: 确定笔="#FFFFFF", 未确定笔="rgba(255, 255, 255, 0.4)"
                if (bi.is_sure === false) {
                    ctx.strokeStyle = "rgba(253, 221, 96, 0.4)";
                    ctx.setLineDash([4, 4]);
                } else {
                    ctx.strokeStyle = "#fddd60";
                    ctx.setLineDash([]);
                }
                ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
                // 显示笔索引编号
                if (showBiIdx && bi.idx != null) {
                    ctx.font = "10px monospace"; ctx.textAlign = "center";
                    ctx.fillStyle = "#fddd60";
                    const midX = (x1 + x2) / 2;
                    const midY = (y1 + y2) / 2;
                    // 翻转视图：笔方向视觉反转，标签上下位置随之翻转
                    const labelAbove = _isMirrorMode ? (bi.direction !== "up") : (bi.direction === "up");
                    const labelY = labelAbove ? midY - 6 : midY + 12;
                    ctx.fillText(String(bi.idx), midX, labelY);
                }
            });
            ctx.setLineDash([]);
        }

        // ══ 底部指标区标签行（chip + 正文）══════════════════════════════════
        // chip：标签行最右那个显示当前指标名的小方块，可点击切换（见 cycleBottomSlot）。
        // 形态 = 文字 + 底色，**不画边框**。
        function drawBottomSlotChip(chip) {
            ctx.font = "11px monospace"; ctx.textAlign = "left";
            ctx.fillStyle = "rgba(255,255,255,0.08)";
            ctx.fillRect(chip.x, chip.y, chip.w, chip.h);
            ctx.fillStyle = COLORS.textLight;
            ctx.fillText(chip.text, chip.x + CHIP_PAD_X, chip.y + chip.h - 2);
        }

        // 画第 i 槽的标签行：该指标的正文（自左端起）+ 右端的 chip。
        // hover 命中该标签行 → 取指向的K线；否则末根兜底（与改造前的 drawMacdLabel 同规则）。
        function drawBottomSlotLabel(i, c) {
            const textArea = getBottomSlotLabelArea(i);
            const chip = getBottomSlotChipRect(i);
            drawBottomSlotChip(chip);
            let targetK = null;
            if (mouseX >= textArea.x && mouseX <= textArea.x + textArea.w) {
                const idx = Math.floor((mouseX - textArea.x + c.subPixelOffset) / c.barStep);
                targetK = c.klines[Math.min(idx, c.klines.length - 1)];
            }
            c.targetK = targetK || c.klines[c.klines.length - 1] || null;
            // 正文自标签行左端起（chip 已移到右端，正文不再接在 chip 后面）。
            // 与 chip 的基线同源：正文 = textArea.y + 11，chip = label.y + 1 + (CHIP_H-2) - 2 = 同值。
            c.textX = textArea.x + 4;
            BOTTOM_INDICATORS[_slotAt(i)].label(textArea, c);
        }

        // 成交额/量 槽的标签行：柱状图模式显示数值；类MACD 模式与价格MACD同构
        // （黄白线 + 红绿柱）。品种口径由标签行**右端的 chip**（成交额 / 成交量）标识。
        function drawVolSlotLabel(textArea, c) {
            const targetK = c.targetK;
            if (!targetK) return;
            ctx.font = "11px monospace"; ctx.textAlign = "left";
            const lineY = textArea.y + 11;
            if (_volDisplayMode === 'macd') {
                // 成交额/量 类MACD：正文与价格MACD同构（黄白线 + 红绿柱），
                // 不带「成交额MACD/成交量MACD」前缀，只留 MACD(12,26,9)；
                // 品种口径由标签行右端的 chip 标识（见 getBottomSlotChipRect）。
                // 数值单位随成交额/量。
                const vmacd = volMacdOf(targetK);
                const vlabel = "MACD(12,26,9)";
                ctx.fillStyle = COLORS.textLight;
                ctx.fillText(vlabel, c.textX, lineY);
                let vxPos = c.textX + ctx.measureText(vlabel + " ").width;
                ctx.fillStyle = COLORS.dif;
                ctx.fillText("DIF:" + formatVolMacdVal(vmacd.dif), vxPos, lineY);
                vxPos += ctx.measureText("DIF:" + formatVolMacdVal(vmacd.dif) + " ").width;
                ctx.fillStyle = COLORS.dea;
                ctx.fillText("DEA:" + formatVolMacdVal(vmacd.dea), vxPos, lineY);
                vxPos += ctx.measureText("DEA:" + formatVolMacdVal(vmacd.dea) + " ").width;
                // 翻转视图：BAR颜色对调，与翻转后的类MACD柱一致
                const vBarIsUp = _isMirrorMode ? (vmacd.macd < 0) : (vmacd.macd >= 0);
                ctx.fillStyle = vBarIsUp ? "#FF3C3C" : "#00F0F0";
                ctx.fillText("BAR:" + formatVolMacdVal(vmacd.macd), vxPos, lineY);
                // 品种口径不再在此重复右对齐画一遍：标签行右端的 chip 就是
                // 「成交额 / 成交量」本身（tabLabel()），重复绘制纯属冗余。
            } else {
                // 柱状指标模式：股票显示成交额，期货显示成交量（文字灰色，数字红/绿）
                // 翻转视图：颜色对调，与翻转后的成交量柱一致
                const volIsRise = _isMirrorMode ? (targetK.close < targetK.open) : (targetK.close > targetK.open);
                const volColor = volIsRise ? "#FF3C3C" : "#00F0F0";
                const vLabel = getVolLabel();
                ctx.fillStyle = "#a8b2d1";
                ctx.fillText(vLabel + ":", c.textX, lineY);
                let xPos = c.textX + ctx.measureText(vLabel + ":").width;
                ctx.fillStyle = volColor;
                const val = getVolMetric(targetK);
                const valLabel = isFuturesMode()
                    ? (val >= 10000 ? (val / 10000).toFixed(2) + "万" : Math.round(val).toString())
                    : (val >= 100000000 ? (val / 100000000).toFixed(2) + "亿" :
                       val >= 10000 ? (val / 10000).toFixed(2) + "万" : val.toFixed(2));
                ctx.fillText(valLabel, xPos, lineY);
            }
        }

        // 价格 MACD 槽的标签行：MACD(12,26,9) + DIF/DEA/BAR（BAR 颜色随翻转对调）
        function drawMacdSlotLabel(textArea, c) {
            const targetK = c.targetK;
            if (!targetK) return;
            ctx.font = "11px monospace"; ctx.textAlign = "left";
            const lineY = textArea.y + 11;
            ctx.fillStyle = COLORS.textLight;
            ctx.fillText("MACD(12,26,9)", c.textX, lineY);
            let xPos = c.textX + ctx.measureText("MACD(12,26,9) ").width;
            // 防御：K线数据可能缺少MACD字段（dif/dea/macd），缺失时跳过标签避免 toFixed 崩溃
            if (targetK.dif !== undefined && targetK.dea !== undefined && targetK.macd !== undefined) {
                ctx.fillStyle = COLORS.dif;
                ctx.fillText("DIF:" + targetK.dif.toFixed(2), xPos, lineY);
                xPos += ctx.measureText("DIF:" + targetK.dif.toFixed(2) + " ").width;
                ctx.fillStyle = COLORS.dea;
                ctx.fillText("DEA:" + targetK.dea.toFixed(2), xPos, lineY);
                xPos += ctx.measureText("DEA:" + targetK.dea.toFixed(2) + " ").width;
                // 翻转视图：BAR颜色对调，与翻转后的MACD柱一致
                const barIsUp = _isMirrorMode ? (targetK.macd < 0) : (targetK.macd >= 0);
                ctx.fillStyle = barIsUp ? "#FF3C3C" : "#00F0F0";
                ctx.fillText("BAR:" + targetK.macd.toFixed(2), xPos, lineY);
            } else {
                ctx.fillStyle = "#888";
                ctx.fillText("MACD数据缺失", xPos, lineY);
            }
        }

        // 两融余额槽的标签行：与价格 MACD / 成交额类MACD 同构，单位「亿元」。
        // 品种口径由标签行右端 chip（两融余额）标识，正文不重复写前缀。
        // 翻转视图：BAR 颜色对调，与翻转后的类MACD 柱一致（同 drawVolSlotLabel）。
        function drawMarginSlotLabel(textArea, c) {
            const targetK = c.targetK;
            if (!targetK) return;
            ctx.font = "11px monospace"; ctx.textAlign = "left";
            const lineY = textArea.y + 11;
            ctx.fillStyle = COLORS.textLight;
            ctx.fillText("MACD(12,26,9)", c.textX, lineY);
            const x0 = c.textX + ctx.measureText("MACD(12,26,9) ").width;
            if (!_marginMacdByDate || _marginLoadError) {
                ctx.fillStyle = "#888";
                ctx.fillText(_marginLoadError || "两融余额加载中…", x0, lineY);
                return;
            }
            const v = marginMacdOf(targetK);
            let xPos = x0;
            ctx.fillStyle = COLORS.dif;
            ctx.fillText("DIF:" + formatMarginMacdVal(v.dif), xPos, lineY);
            xPos += ctx.measureText("DIF:" + formatMarginMacdVal(v.dif) + " ").width;
            ctx.fillStyle = COLORS.dea;
            ctx.fillText("DEA:" + formatMarginMacdVal(v.dea), xPos, lineY);
            xPos += ctx.measureText("DEA:" + formatMarginMacdVal(v.dea) + " ").width;
            const barIsUp = _isMirrorMode ? (v.macd < 0) : (v.macd >= 0);
            ctx.fillStyle = barIsUp ? "#FF3C3C" : "#00F0F0";
            ctx.fillText("BAR:" + formatMarginMacdVal(v.macd), xPos, lineY);
        }

        // RSI 槽的标签行：单值。数值用 MACD 的 DIF 白（COLORS.dif）—— 与「RSI 曲线取
        // MACD 白线色」同源；前缀仍是常规标签色（与 MACD 槽「名字浅色 + 数值亮色」同构）。
        // 无 BAR 换色分支 —— 数值含义不随视角变。
        function drawRsiSlotLabel(textArea, c) {
            const targetK = c.targetK;
            if (!targetK) return;
            ctx.font = "11px monospace"; ctx.textAlign = "left";
            const lineY = textArea.y + 11;
            const v = rsiOf(targetK);
            ctx.fillStyle = COLORS.textLight;
            ctx.fillText("RSI(12):", c.textX, lineY);
            ctx.fillStyle = COLORS.dif;
            ctx.fillText(v === null ? "--" : v.toFixed(2),
                         c.textX + ctx.measureText("RSI(12): ").width, lineY);
        }

        function drawFxMarkers(klines, area, priceRange, barStep, subPixelOffset) {
            if (!chartData || !chartData.fxs.length) return;
            const map = buildGlobalDateMap();
            const globalStart = Math.max(0, Math.floor(viewOffset));
            const globalEnd = globalStart + viewCount;
            let fxNum = 0;
            ctx.font = "10px monospace"; ctx.textAlign = "center";
            chartData.fxs.forEach(fx => {
                let idx = dateToGlobalIdx(fx.date, map);
                if (idx === undefined) return;
                if (idx < globalStart || idx >= globalEnd) return;
                fxNum++;
                const x = globalIdxToX(idx, globalStart, area.x, barStep, subPixelOffset);
                const y = priceToY(fx.price, area, priceRange);
                // 翻转视图：顶分型视觉变底分型，颜色与标签位置随之翻转
                const showAsTop = _isMirrorMode ? (fx.mark !== "G") : (fx.mark === "G");
                const color = showAsTop ? COLORS.up : COLORS.down;
                ctx.fillStyle = color;
                ctx.fillText(String(fxNum), x, showAsTop ? y - 4 : y + 10);
            });
        }

        function drawZs(klines, area, priceRange, barStep, subPixelOffset) {
            if (!chartData || !chartData.zs || !chartData.zs.length) return;
            const map = buildGlobalDateMap();
            const globalStart = Math.max(0, Math.floor(viewOffset));
            const globalEnd = globalStart + viewCount;
            const rightBound = area.x + area.w;
            const isReplay = chartData.meta && chartData.meta.is_replay;

            chartData.zs.forEach(zs => {
                let sIdx = dateToGlobalIdx(zs.sdt, map);
                let eIdx = zs.confirm_edt ? dateToGlobalIdx(zs.confirm_edt, map) : undefined;
                if (sIdx === undefined) return;
                if (eIdx === undefined) {
                    // 未确认结束的中枢延伸到当前数据最后一根K线，而不是使用 zs.end/edt 过早收口
                    eIdx = chartData.klines.length - 1;
                }
                // 只绘制与当前视口有交集的中枢
                if (eIdx < globalStart || sIdx >= globalEnd) return;

                // 右边框使用后端给出的“中枢结束事实被确认”的时点；未确认则延伸到最新K线
                let finalEndIdx = eIdx;

                let x1 = globalIdxToX(sIdx, globalStart, area.x, barStep, subPixelOffset);
                let x2 = globalIdxToX(finalEndIdx, globalStart, area.x, barStep, subPixelOffset);
                // 裁剪到图表主区域内
                if (x2 < area.x || x1 > rightBound) return;
                x1 = Math.max(area.x, x1);
                x2 = Math.min(rightBound, x2);
                const y1 = priceToY(zs.zg, area, priceRange);
                const y2 = priceToY(zs.zd, area, priceRange);

                // 翻转视图：向上中枢视觉变向下，颜色随之翻转
                const isUp = _isMirrorMode ? (zs.dir !== "up") : (zs.dir === "up");
                const fillColor = isUp ? "rgba(220, 50, 50, 0.10)" : "rgba(50, 180, 50, 0.10)";
                const strokeColor = isUp ? "rgba(220, 50, 50, 0.6)" : "rgba(50, 180, 50, 0.6)";
                const textColor = isUp ? "rgba(220, 50, 50, 0.8)" : "rgba(50, 180, 50, 0.8)";

                ctx.fillStyle = fillColor;
                ctx.fillRect(x1, y1, x2 - x1, y2 - y1);
                ctx.strokeStyle = strokeColor;
                ctx.lineWidth = 1;
                ctx.setLineDash([4, 3]);
                ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
                ctx.setLineDash([]);

                ctx.font = "10px monospace";
                ctx.fillStyle = textColor;
                ctx.textAlign = "right";
                ctx.fillText(_fmtPrice(zs.zg), x1 - 2, y1 - 2);
                ctx.fillText(_fmtPrice(zs.zd), x1 - 2, y2 + 10);
                // 中枢高度，标在上下沿中间位置
                const zsHeight = zs.zg - zs.zd;
                ctx.fillText(_fmtPrice(zsHeight), x1 - 2, (y1 + y2) / 2 + 3);
            });
        }

        // 画线段（与笔同粗细，区分方向颜色）
        function drawSegLines(klines, area, priceRange, barStep, subPixelOffset) {
            if (!chartData || !chartData.segs || !chartData.segs.length) return;
            const map = buildGlobalDateMap();
            const globalStart = Math.max(0, Math.floor(viewOffset));
            const globalEnd = globalStart + viewCount;
            const rightBound = area.x + area.w;
            ctx.lineWidth = 1; ctx.setLineDash([]);
            chartData.segs.forEach(seg => {
                let s = dateToGlobalIdx(seg.sdt, map), e = dateToGlobalIdx(seg.edt, map);
                if (s === undefined || e === undefined) return;
                // 只绘制与当前视口有交集的线段
                if (e < globalStart || s >= globalEnd) return;
                let x1 = globalIdxToX(s, globalStart, area.x, barStep, subPixelOffset);
                let x2 = globalIdxToX(e, globalStart, area.x, barStep, subPixelOffset);
                // 裁剪到图表主区域内
                if (x2 < area.x || x1 > rightBound) return;
                x1 = Math.max(area.x, x1);
                x2 = Math.min(rightBound, x2);
                const y1 = priceToY(seg.begin_price, area, priceRange);
                const y2 = priceToY(seg.end_price, area, priceRange);
                ctx.strokeStyle = "#ffa710"; // 原值: up="#FF6666", down="#66FF66"
                ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
            });
        }

        // 画买卖点标记（买点▲红色，卖点▼绿色——绿色与MACD绿柱子同色）
        // 标记画在K线外侧：买点在最低价下方，卖点在最高价上方，与分型标号/五角星错开
        function drawBspMarkers(klines, area, priceRange, barStep, subPixelOffset) {
            if (!chartData || !chartData.bsps || !chartData.bsps.length) return;
            const map = buildGlobalDateMap();
            const globalStart = Math.max(0, Math.floor(viewOffset));
            const globalEnd = globalStart + viewCount;
            chartData.bsps.forEach(bsp => {
                let idx = dateToGlobalIdx(bsp.date, map);
                if (idx === undefined) return;
                if (idx < globalStart || idx >= globalEnd) return;
                // 与引擎口径一致：type2str() 可能是逗号串（同位置合并类型），
                // 任一段被勾选就显示 —— 否则这类点会"图上不画"且"单也不下"，
                // 两处同时静默漏掉，用户根本不知道有过这个买卖点。
                // 先判 bspFilter 是否在位：它被外部置空时按"全放行"处理
                //（与引擎"kv 缺失 = 全部放行"同口径），而不是在循环里抛
                // TypeError 把整段买卖点绘制打断（连不过滤的那些点也一起没了）。
                if (bspFilter) {
                    let _bspSegHit = false;
                    String(bsp.type).split(",").forEach(function (seg) {
                        if (bspFilter[seg.trim()]) _bspSegHit = true;
                    });
                    if (!_bspSegHit) return;
                }
                const x = globalIdxToX(idx, globalStart, area.x, barStep, subPixelOffset);
                const isBuy = bsp.is_buy;
                // 用K线外侧价格定位：买点用low，卖点用high（锚点价格不随翻转改变）
                const anchorPrice = isBuy ? bsp.low : bsp.high;
                const y = priceToY(anchorPrice, area, priceRange);
                // 翻转视图：买/卖视觉互换——颜色、符号、上下偏移随之翻转
                const showAsBuy = _isMirrorMode ? !isBuy : isBuy;
                const color = showAsBuy ? COLORS.up : COLORS.down;
                ctx.fillStyle = color;
                ctx.textAlign = "center";
                ctx.textBaseline = "middle";
                ctx.font = "bold 14px monospace";
                // 错开偏移：买点往下放（远离五角星/分型），卖点往上放
                const markerY = showAsBuy ? y + 22 : y - 22;
                ctx.fillText(showAsBuy ? "▲" : "▼", x, markerY);
                // 买卖点类型标签再往外错开一点（与三角形同色，fillStyle已设置）
                ctx.font = "11px sans-serif";
                const labelY = showAsBuy ? markerY + 18 : markerY - 18;
                ctx.fillText(bsp.type, x, labelY);
                ctx.textBaseline = "alphabetic";
            });
        }

        // 双窗口新模式：绘制红框内笔计算的新中枢（替代原中枢/线段/买卖点）
        function drawDualNewZs(klines, area, priceRange, barStep, subPixelOffset) {
            if (!dualNewZsData || !dualNewZsData.zs || !dualNewZsData.zs.length) {
                return;
            }
            const map = buildGlobalDateMap();
            const globalStart = Math.max(0, Math.floor(viewOffset));
            const globalEnd = globalStart + viewCount;
            const rightBound = area.x + area.w;

            dualNewZsData.zs.forEach((zs, zsIdx) => {
                let sIdx = dateToGlobalIdx(zs.sdt, map);
                if (sIdx === undefined) return;
                let eIdx = undefined;
                if (zs.confirm_edt) {
                    // 中枢被确认的笔打破 → 右边界在打破笔的末端
                    eIdx = dateToGlobalIdx(zs.confirm_edt, map);
                }
                if (eIdx === undefined) {
                    // 未被确认打破 → 用 edt（最后重叠笔的末端）
                    eIdx = zs.edt ? dateToGlobalIdx(zs.edt, map) : undefined;
                }
                if (eIdx === undefined) {
                    eIdx = dualSubData.klines.length - 1;
                }
                // 最后一个中枢，未被确认打破 → 延伸到红框右边界
                if (zsIdx === dualNewZsData.zs.length - 1 && !zs.confirm_edt && dualRedRange && dualRedRange.bIdx !== undefined) {
                    if (dualRedRange.bIdx > eIdx) {
                        eIdx = dualRedRange.bIdx;
                    }
                }
                if (eIdx < globalStart || sIdx >= globalEnd) return;
                let finalEndIdx = eIdx;
                let x1 = globalIdxToX(sIdx, globalStart, area.x, barStep, subPixelOffset);
                let x2 = globalIdxToX(finalEndIdx, globalStart, area.x, barStep, subPixelOffset);
                if (x2 < area.x || x1 > rightBound) return;
                x1 = Math.max(area.x, x1);
                x2 = Math.min(rightBound, x2);
                const y1 = priceToY(zs.zg, area, priceRange);
                const y2 = priceToY(zs.zd, area, priceRange);

                const isUp = _isMirrorMode ? (zs.dir !== "up") : (zs.dir === "up");
                // 新中枢使用更醒目的颜色区分
                const fillColor = isUp ? "rgba(220, 50, 50, 0.10)" : "rgba(50, 180, 50, 0.10)";
                const strokeColor = isUp ? "rgba(255, 80, 80, 0.85)" : "rgba(80, 255, 80, 0.85)";
                const textColor = isUp ? "rgba(220, 50, 50, 0.8)" : "rgba(50, 180, 50, 0.8)";

                ctx.fillStyle = fillColor;
                ctx.fillRect(x1, y1, x2 - x1, y2 - y1);
                ctx.strokeStyle = strokeColor;
                ctx.lineWidth = 1;
                ctx.setLineDash([4, 3]);
                ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
                ctx.setLineDash([]);

                ctx.font = "10px monospace";
                ctx.fillStyle = textColor;
                ctx.textAlign = "right";
                ctx.fillText(_fmtPrice(zs.zg), x1 - 2, y1 - 2);
                ctx.fillText(_fmtPrice(zs.zd), x1 - 2, y2 + 10);
                // 中枢高度，标在上下沿中间位置
                const zsHeight = zs.zg - zs.zd;
                ctx.fillText(_fmtPrice(zsHeight), x1 - 2, (y1 + y2) / 2 + 3);
            });
        }

        function drawMaLines(klines, area, priceRange, barStep, subPixelOffset) {
            if (!chartData || klines.length < 2) return;
            const start = Math.max(0, Math.floor(viewOffset));
            const allKlines = chartData.klines;
            const n = allKlines.length;
            // 收集已选中的均线周期（按周期升序，短周期画在上层）
            const periods = [];
            for (var p in maPeriods) {
                if (maPeriods[p]) periods.push(parseInt(p, 10));
            }
            periods.sort(function(a, b) { return a - b; });
            if (periods.length === 0) return;
            ctx.lineWidth = 1;
            for (let pi = 0; pi < periods.length; pi++) {
                const period = periods[pi];
                if (period <= 0 || period > n) continue;
                // 滑动窗口计算该周期均线
                const ma = new Array(n).fill(null);
                let sum = 0;
                for (let i = 0; i < n; i++) {
                    sum += allKlines[i].close;
                    if (i >= period) sum -= allKlines[i - period].close;
                    if (i >= period - 1) ma[i] = sum / period;
                }
                ctx.strokeStyle = MA_COLORS[period] || "#FFFFFF";
                ctx.beginPath();
                let started = false;
                for (let i = 0; i < klines.length; i++) {
                    const globalIdx = start + i;
                    if (globalIdx < n && ma[globalIdx] !== null && !isNaN(ma[globalIdx])) {
                        const x = area.x + barStep * i + barStep / 2 - subPixelOffset;
                        const y = priceToY(ma[globalIdx], area, priceRange);
                        if (!started) { ctx.moveTo(x, y); started = true; }
                        else ctx.lineTo(x, y);
                    }
                }
                ctx.stroke();
            }
        }

        // 画最新笔的白色横虚线（同一时间只有一根）
        function drawWhiteHLine(klines, area, priceRange, barStep, subPixelOffset) {
            if (!chartData || !chartData.white_hline) return;
            const hline = chartData.white_hline;
            const map = buildGlobalDateMap();
            const globalStart = Math.max(0, Math.floor(viewOffset));
            const globalEnd = globalStart + viewCount;
            const rightBound = area.x + area.w;
            // 找到起始日期对应的全局索引
            let startIdx = dateToGlobalIdx(hline.start_date, map);
            if (startIdx === undefined) return;
            // 如果起始点在视口右边之外，不绘制
            if (startIdx >= globalEnd) return;
            // 计算起始X坐标（如果起始点在视口左边之外，则从area.x开始）
            let x1;
            if (startIdx < globalStart) {
                x1 = area.x;
            } else {
                x1 = globalIdxToX(startIdx, globalStart, area.x, barStep, subPixelOffset);
            }
            // 向右延伸到页面最右边
            const x2 = rightBound;
            const y = priceToY(hline.price, area, priceRange);
            // 白色横虚线
            ctx.strokeStyle = "#FFFFFF";
            ctx.lineWidth = 1;
            ctx.setLineDash([4, 3]);
            ctx.beginPath();
            ctx.moveTo(x1, y);
            ctx.lineTo(x2, y);
            ctx.stroke();
            ctx.setLineDash([]);
            // 在右端显示价格标签
            ctx.fillStyle = "#FFFFFF";
            ctx.font = "11px monospace";
            ctx.textAlign = "left";
            ctx.fillText(_fmtPrice(hline.price), x2 + 4, y + 4);
        }

        /**
         * 同花顺风格：在视口内标注最高价和最低价的极值K线
         * - 数值和箭头纯白色 #FFFFFF
         * - 高点：下边沿贴合极值线，数值 ↘；低点：上边沿贴合极值线，数值 ↗
         * - 左侧空间不足时：高点 ↙ 数值，低点 ↖ 数值（数值显示在右侧）
         */
        function drawViewportHighLow(klines, area, priceRange, barStep, subPixelOffset) {
            if (!klines.length) return;

            // 找到视口内最高价和最低价的K线
            let maxHigh = -Infinity, minLow = Infinity;
            let maxHighIdx = -1, minLowIdx = -1;

            for (let i = 0; i < klines.length; i++) {
                const k = klines[i];
                if (k.high > maxHigh) { maxHigh = k.high; maxHighIdx = i; }
                if (k.low < minLow) { minLow = k.low; minLowIdx = i; }
            }

            if (maxHighIdx === -1 || minLowIdx === -1) return;

            const gap = 4; // 数值与箭头间距

            ctx.font = "11px monospace";
            ctx.fillStyle = "#FFFFFF";

            const arrowR = "\u2192"; // →  用于计算箭头宽度（所有箭头等宽）
            const arrowW = ctx.measureText(arrowR).width;

            /**
             * 绘制单个极值标注
             * @param {number} price - 极值价格
             * @param {number} klineIdx - K线在视口内的索引
             * @param {boolean} isHigh - 是否为高点（true=下边沿贴合, false=上边沿贴合）
             */
            function drawOne(price, klineIdx, isHigh) {
                const kx = area.x + barStep * klineIdx + barStep / 2 - subPixelOffset;
                const ky = priceToY(price, area, priceRange);
                const text = _fmtPrice(price);
                const textW = ctx.measureText(text).width;

                const needLeft = textW + gap + arrowW;
                const canLeft = (kx - needLeft) >= area.x;

                const textHeight = 11 * 1.2;  // fontSize * 行高系数
                const a = isHigh ? (canLeft ? "\u2198" : "\u2199") : (canLeft ? "\u2197" : "\u2196");

                ctx.textAlign = "left";

                if (canLeft) {
                    // 数值 ↘(高) / ↗(低)
                    const arrowX = kx - arrowW;
                    const textX = arrowX - gap - textW;
                    // 箭头：保持原位置（高点bottom贴合ky，低点top贴合ky）
                    ctx.textBaseline = isHigh ? "bottom" : "top";
                    ctx.fillText(a, textX + textW + gap, ky);
                    // 数值：中间对齐箭头尾端，高点往上移，低点往下移
                    ctx.textBaseline = "middle";
                    ctx.fillText(text, textX, isHigh ? ky - textHeight / 2 : ky + textHeight / 2);
                } else {
                    // ↙(高) / ↖(低) 数值
                    const arrowX = kx;
                    const textX = arrowX + arrowW + gap;
                    if (textX + textW > area.x + area.w) return;
                    // 箭头：保持原位置
                    ctx.textBaseline = isHigh ? "bottom" : "top";
                    ctx.fillText(a, arrowX, ky);
                    // 数值：中间对齐箭头尾端
                    ctx.textBaseline = "middle";
                    ctx.fillText(text, textX, isHigh ? ky - textHeight / 2 : ky + textHeight / 2);
                }
            }

            // 翻转视图：高低点视觉互换，isHigh随之翻转（箭头方向与文字对齐跟随Y轴翻转）
            drawOne(maxHigh, maxHighIdx, _isMirrorMode ? false : true);   // 高点：下边沿贴合
            drawOne(minLow, minLowIdx, _isMirrorMode ? true : false);    // 低点：上边沿贴合
        }

        function drawCrosshair(klines, area, priceRange, bottomBottomY, barStep, subPixelOffset,
            slotAreas, slotRanges) {
            let idx, k, cx;
            if (mouseX < area.x || mouseX > area.x + area.w) {
                idx = klines.length - 1;
                k = klines[idx];
                if (!k) return;
                cx = area.x + barStep * idx + barStep / 2 - subPixelOffset;
                // K线不足一屏时右对齐
                if (currentFreq === 'w') {
                    cx = area.x + area.w - barStep / 2;
                }
            } else {
                idx = Math.floor((mouseX - area.x + subPixelOffset) / barStep);
                k = klines[Math.min(idx, klines.length - 1)];
                if (!k) return;
                cx = area.x + barStep * idx + barStep / 2 - subPixelOffset;
                const crosshairEndY = bottomBottomY;
                ctx.strokeStyle = COLORS.crosshair; ctx.lineWidth = 1; ctx.setLineDash([4, 4]);
                ctx.beginPath(); ctx.moveTo(cx, area.y); ctx.lineTo(cx, crosshairEndY); ctx.stroke();
                if (mouseY >= area.y && mouseY <= crosshairEndY) {
                    ctx.beginPath(); ctx.moveTo(area.x, mouseY); ctx.lineTo(area.x + area.w, mouseY); ctx.stroke();
                }
                ctx.setLineDash([]);
                if (mouseY >= area.y && mouseY <= area.y + area.h) {
                    const price = yToPrice(mouseY, area, priceRange);
                    _overlayData = _overlayData || {};
                    _overlayData.rightPrice = _fmtPrice(price);
                    _overlayData.rightY = mouseY;
                }
                // 指标区（底部槽位）光标读数：横线落在某槽绘图窗内时，把 y 反算为该槽
                // 当前指标的数值文本，写进 _overlayData —— 与 K 线区价格读数共用同一个
                // 右侧白框通道（_drawOverlayIfNeeded）。值域与指标 id 都与绘制同源
                // （slotRanges[si] / _slotAt(si)），不另算一遍。
                // 前提与横线一致（本 else 分支）：mouseX 出区不显示，与 K 线区一致；
                // 标签行（14px）不属于绘图窗，不显示（无值域可言）。
                if (slotAreas && slotRanges) {
                    for (let si = 0; si < slotAreas.length; si++) {
                        const sa = slotAreas[si];
                        if (mouseY >= sa.y && mouseY <= sa.y + sa.h) {
                            const text = BOTTOM_INDICATORS[_slotAt(si)].cursorText(mouseY, sa, slotRanges[si]);
                            _overlayData = _overlayData || {};
                            _overlayData.rightPrice = text;
                            _overlayData.rightY = mouseY;
                            _overlayData.rightW = _overlayLabelW(text);
                            break;
                        }
                    }
                }
            }

            const globalStart = Math.max(0, Math.floor(viewOffset));
            const globalIdx = globalStart + idx;
            if (!window._isRenderingBottom) {
                _currentGlobalIdx = globalIdx;
            }
            const prevK = globalIdx > 0 ? chartData.klines[globalIdx - 1] : null;
            const prevClose = prevK ? prevK.close : k.open;
            const changeVal = k.close - prevClose;
            const changePct = prevClose !== 0 ? (changeVal / prevClose * 100).toFixed(2) : "0.00";
            const cls = changeVal >= 0 ? "up" : "down";
            const sign = changeVal >= 0 ? "+" : "";

            if (mouseX >= area.x && mouseX <= area.x + area.w) {
                const weekDays = ["日", "一", "二", "三", "四", "五", "六"];
                let shortDate;
                if (currentFreq === '15s') {
                    shortDate = getKlineEndTime(k.date, true);  // 含秒
                } else if (currentFreq === '1m' || currentFreq === '30m' || currentFreq === '15m' || currentFreq === '5m') {
                    shortDate = getKlineEndTime(k.date);
                } else if (currentFreq === 'w') {
                    const dateParts = k.date.split(/[-\/]/);
                    shortDate = dateParts[0].slice(2) + "/" + dateParts[1] + "/" + dateParts[2];
                } else {
                    const dateParts = k.date.split(/[-\/]/);
                    shortDate = dateParts[0].slice(2) + "/" + dateParts[1] + "/" + dateParts[2];
                }
                const d = new Date(k.date.replace(/\//g, "-").replace(" ", "T"));
                const weekDay = "周" + weekDays[d.getDay()];

                const rightVisibleK = klines[klines.length - 1];
                const rightGlobalIdx = globalStart + klines.length - 1;
                const barsToRight = Math.max(1, rightGlobalIdx - globalIdx + 1);
                const prevKLine = globalIdx > 0 ? chartData.klines[globalIdx - 1] : null;
                const startPrice = prevKLine ? prevKLine.close : k.open;
                const totalChange = rightVisibleK.close - startPrice;
                const totalChangePct = startPrice !== 0 ? (totalChange / startPrice * 100).toFixed(2) : "0.00";
                const tcSign = totalChange >= 0 ? "+" : "";

                // 跌时在括号内追加回本所需涨幅
                let pctText = `${tcSign}${totalChangePct}%`;
                if (totalChange < 0) {
                    const absPct = Math.abs(parseFloat(totalChangePct));
                    if (absPct > 0 && absPct < 100) {
                        const recoverPct = (absPct / (100 - absPct) * 100).toFixed(2);
                        pctText += `/+${recoverPct}%`;
                    }
                }
                const extraText = ` ${barsToRight}根 ${tcSign}${totalChange.toFixed(2)}(${pctText})`;
                const dateText = shortDate + " " + weekDay + extraText;

                ctx.font = "11px monospace";
                const textW = ctx.measureText(dateText).width;
                const labelH = 18;
                const labelPad = 4;
                let labelX = cx - textW / 2 - labelPad;
                if (labelX < area.x) labelX = area.x;
                if (labelX + textW + labelPad * 2 > area.x + area.w) labelX = area.x + area.w - textW - labelPad * 2;
                const labelY = area.y + area.h - labelH;
                _overlayData = _overlayData || {};
                _overlayData.bottomText = dateText;
                _overlayData.bottomIsDown = totalChange < 0;
                _overlayData.bottomX = labelX;
                _overlayData.bottomY = labelY;
                _overlayData.bottomW = textW;
                _overlayData.bottomH = labelH;
                _overlayData.bottomPad = labelPad;
            }

            // 双窗口：下面窗口渲染时，仅当鼠标不在下面窗口上（mouseX<0）才跳过 OHLC 更新
            // 避免"鼠标在上面窗口时，下面窗口的最后一根K线数据覆盖上面窗口的 OHLC"
            if (!(window._isRenderingBottom && mouseX < 0)) {
                // 「限售解禁」徽标（**事前**信号）：未解禁 →「解禁: 12-07 39.55% 占流通332%(2天)」，
                // 刚解禁 →「解禁(已): 12-01 3.2%」，占比 ≥10% 红、≥1% 橙。
                // 与下面的减持徽标并列且**互不替代**：减持是「已公告的减持计划窗口」
                // （股东已获准卖），解禁是「限售股转可流通」（股东刚取得卖的权利）。
                // 摩尔线程 688795 于 2026-12-07 解禁 18590.6 万股（占总股本 39.55%），
                // 当时没有任何减持计划 —— 只靠减持徽标会完全看不到这条供给冲击，
                // 用户可能在解禁前买入（2026-12-05 提出）。
                // 顺序：解禁在前、减持在后（用户 2026-12-05 指定）——解禁是「将要发生」，
                // 减持是「已经在窗口内」，先因后果。拼接处在 crosshair-info 末尾。
                let unlockBadge = "";
                // 风险徽标调色板（用户 2026-12-05 反馈「300804 解禁和减持看着都是橙」）：
                // 原 #e74c3c(RGB 231,76,60) 与 #e67e22(RGB 230,126,34) 色相只差 22°、
                // 明度饱和度几乎相同，孤立看 #e74c3c 就是橘红——旁边没有真橙色作参照
                // 时读不出等级。故用「色相 + 明度」双通道拉开：
                //   RISK_RED    #c0392b  深红   hue≈6°  V75%
                //   RISK_ORANGE #f39c12  金黄橙 hue≈37° V95%
                //   RISK_GREY   #95a5a6  中性灰（占比过低，仅提示存在）
                // 两个徽标共用同一套色板与分档口径（解禁按占比、减持按 max_pct）。
                const RISK_RED = "#c0392b", RISK_ORANGE = "#f39c12", RISK_GREY = "#95a5a6";
                const riskColor = (tp, tf) => (tp >= 10 || tf >= 50) ? RISK_RED
                    : ((tp >= 1 || tf >= 10) ? RISK_ORANGE : RISK_GREY);
                const unlock = chartData.meta.restricted_unlock;
                if (unlock && unlock.active && (unlock.events || []).length) {
                    const _lastK = klines[klines.length - 1];
                    const _curYear = (_lastK && _lastK.date) ? String(_lastK.date).slice(0, 4) : "";
                    const evs = unlock.events.slice(0, 2);
                    const _pctTxt = (v) => (v == null) ? "" : " " + (Math.round(v * 100) / 100) + "%";
                    // 占「解禁前流通股本」比：股本口径看不出冲击强度——摩尔线程
                    // 39.55% 的股本占比，对应流通盘 ×4.32（占现有流通 332%）。
                    // 后端 float_pct 缺失（股本结构取不到）时整段省略，不留占位符。
                    const _flowTxt = (v) => {
                        if (v == null) return "";
                        const n = (v >= 10) ? Math.round(v) : (Math.round(v * 10) / 10);
                        return " 占流通" + n + "%";
                    };
                    const _evTxt = (e) => {
                        const y = (e.date_full || "").slice(0, 4);
                        // 跨年事件必须带年份（与减持徽标同一口径），否则「01-20」看不出是哪一年
                        const dstr = (y && _curYear && y !== _curYear) ? e.date_full : e.date;
                        const tail = (e.state !== "ahead") ? ""
                            : "(" + (e.days === 0 ? "今日" : e.days + "天") + ")";
                        return dstr + _pctTxt(e.pct) + _flowTxt(e.float_pct) + tail;
                    };
                    const txt = evs.map(_evTxt).join(",");
                    const first = evs[0] || {};
                    const lbl = (first.state !== "ahead")
                        ? "解禁(已):"
                        : ((first.status || "").indexOf("预估") >= 0 ? "解禁(预):" : "解禁:");
                    const topPct = Math.max.apply(null, evs.map(e => (e.pct == null ? 0 : e.pct)));
                    // 流通口径同样参与分级：股本占比 <10% 但流通盘要被放大 50% 以上，
                    // 冲击强度其实超过一条 10% 的股本解禁，不能只按股本给橙色。
                    const topFlow = Math.max.apply(null, evs.map(e => (e.float_pct == null ? 0 : e.float_pct)));
                    const color = riskColor(topPct, topFlow);
                    // 字重不在这里改（用户 2026-12-05：解禁数字比减持数字粗）。
                    // 整行 crosshair-info 只有一种字重（.crosshair-info 默认 400），
                    // 曾给解禁数值段加 font-weight:bold，同屏 OHLC 与减持都是常规、
                    // 只有这一截是粗体，看着像"数字没对齐"。风险等级已由 RISK_* 色板
                    // 承载，不靠字重二次强调——两个徽标都不写行内 font-weight。
                    unlockBadge = ` &nbsp; <span class="label" style="color:${color}">${lbl}</span> <span class="label" style="color:${color}">${txt}</span>`;
                }
                // 「减持计划」徽标：命中窗口时显示「减持:√ 08-04~11-03」（多窗口取前 2 条）
                // 跨年窗口必须带年份：后端 start/end 只有 MM-DD，一年期窗口会渲染成
                // 「12-20~06-19」这种看着像已过期的倒挂区间（2026-12-02 牧原事故的
                // 「07-21~07-20」即此形态）。同年仍走 MM-DD 紧凑形式，不改变既有观感。
                let reductionBadge = "";
                const reduction = chartData.meta.shareholder_reduction;
                if (reduction && reduction.active) {
                    const _winLabel = (w) => {
                        if (!w || !w.start || !w.end) return null;
                        const y1 = (w.start_full || "").slice(0, 4);
                        const y2 = (w.end_full || "").slice(0, 4);
                        return (y1 && y2 && y1 !== y2)
                            ? w.start_full + "~" + w.end_full
                            : w.start + "~" + w.end;
                    };
                    const ws = (reduction.windows || []).slice(0, 2)
                        .map(_winLabel)
                        .filter(Boolean).join(",");
                    // 减持按体量分档（用户 2026-12-05 定）：此前恒红，于是 002513 蓝丰生化
                    // 0.21% 的减持比 2.61% 的解禁还「重」（解禁只是橙）——两个徽标语义
                    // 打架。分级后两者同尺度：≥1% 红、0.1~1% 橙、<0.1% 灰。
                    // 占比取后端 meta.shareholder_reduction.max_pct（占总股本 %，
                    // 多窗口取最大）；缺失时按中档橙处理——宁可提示，不因缺字段降级。
                    const rPct = (reduction.max_pct == null) ? null : Number(reduction.max_pct);
                    const rColor = (rPct == null)
                        ? RISK_ORANGE
                        : (rPct >= 1 ? RISK_RED : (rPct >= 0.1 ? RISK_ORANGE : RISK_GREY));
                    reductionBadge = ` &nbsp; <span class="label" style="color:${rColor}">减持:</span> <span class="label" style="color:${rColor}">√${ws ? " " + ws : ""}</span>`;
                }
                // 显示真实OHLC（翻转视图不改数值，前复权负价原样显示含负号）
                const dispOpen = k.open;
                const dispHigh = k.high;
                const dispLow = k.low;
                const dispClose = k.close;
                document.getElementById("crosshair-info").innerHTML =
                    `<span class="label">开:</span> <span class="${cls}">${dispOpen.toFixed(2)}</span> &nbsp; ` +
                    `<span class="label">高:</span> <span class="${cls}">${dispHigh.toFixed(2)}</span> &nbsp; ` +
                    `<span class="label">低:</span> <span class="${cls}">${dispLow.toFixed(2)}</span> &nbsp; ` +
                    `<span class="label">收:</span> <span class="${cls}">${dispClose.toFixed(2)}</span> &nbsp; ` +
                    `<span class="label">涨跌:</span> <span class="${cls}">${sign}${changeVal.toFixed(2)}</span> &nbsp; ` +
                    `<span class="label">涨幅:</span> <span class="${cls}">${sign}${changePct}%</span> &nbsp; ` +
                    `<span class="label">复权:</span> <span class="label">${chartData.meta.forward_adjust ? "前复权" : "不复权"}</span>` +
                    (chartData.meta.pe_ttm != null ? ` &nbsp; <span class="label">PE-TTM:</span> <span class="label">${chartData.meta.pe_ttm > 0 ? chartData.meta.pe_ttm.toFixed(2) : "亏损"}</span>` : "") +
                    (chartData.meta.index_belong ? ` &nbsp; <span class="label">归属:</span> <span class="label">${chartData.meta.index_belong}</span>` : "") +
                    unlockBadge +
                    reductionBadge;
            }

            // 均线浮动提示：检测鼠标是否靠近某条均线，若在阈值内则显示tooltip
            const maTooltip = document.getElementById("ma-tooltip");
            if (mouseX >= area.x && mouseX <= area.x + area.w && mouseY >= area.y && mouseY <= area.y + area.h) {
                const maPeriodsKeys = [];
                for (var mp in maPeriods) { if (maPeriods[mp]) maPeriodsKeys.push(parseInt(mp, 10)); }
                maPeriodsKeys.sort(function(a, b) { return a - b; });
                const allN = chartData.klines.length;
                const MA_HOVER_THRESHOLD = 10;
                let bestPeriod = null, bestDist = Infinity;
                for (let pi = 0; pi < maPeriodsKeys.length; pi++) {
                    const p = maPeriodsKeys[pi];
                    if (p <= 0 || p > allN || globalIdx < p - 1) continue;
                    let s = 0;
                    for (let i = globalIdx - p + 1; i <= globalIdx; i++) s += chartData.klines[i].close;
                    const maVal = s / p;
                    const maY = priceToY(maVal, area, priceRange);
                    const d = Math.abs(maY - mouseY);
                    if (d < MA_HOVER_THRESHOLD && d < bestDist) {
                        bestDist = d;
                        bestPeriod = p;
                    }
                }
                if (bestPeriod !== null) {
                    const bestColor = MA_COLORS[bestPeriod] || "#FFFFFF";
                    maTooltip.innerHTML = `MA${bestPeriod}`;
                    const containerRect = document.getElementById("chart-container").getBoundingClientRect();
                    const canvasRect = canvas.getBoundingClientRect();
                    const offX = canvasRect.left - containerRect.left;
                    const offY = canvasRect.top - containerRect.top;
                    let tx = mouseX + offX + 14;
                    let ty = mouseY + offY - 22;
                    maTooltip.style.display = "block";
                    // 防止超出右边界
                    if (tx + maTooltip.offsetWidth > containerRect.width - 4) tx = mouseX + offX - maTooltip.offsetWidth - 14;
                    if (ty < 0) ty = mouseY + offY + 14;
                    maTooltip.style.left = tx + "px";
                    maTooltip.style.top = ty + "px";
                } else {
                    maTooltip.style.display = "none";
                }
            } else {
                maTooltip.style.display = "none";
            }

            const weekDays = ["日", "一", "二", "三", "四", "五", "六"];
            const weekDayStr = "周" + weekDays[new Date(k.date.replace(/\//g, "-").replace(" ", "T")).getDay()];
            // 剪贴板文本：真实OHLC（翻转视图不改数值）
            const clipOpen = k.open;
            const clipHigh = k.high;
            const clipLow = k.low;
            const clipClose = k.close;
            const clipText = `${k.date} ${weekDayStr} 开:${clipOpen.toFixed(2)} 高:${clipHigh.toFixed(2)} 低:${clipLow.toFixed(2)} 收:${clipClose.toFixed(2)}`;
            if (window._isRenderingBottom) {
                // 底部窗口：记录底部窗口的全局索引和剪贴板文本
                _subCurrentGlobalIdx = globalIdx;
                _subClipText = clipText;
            } else {
                // 上面窗口
                _currentGlobalIdx = globalIdx;
                _currentClipText = clipText;
            }
        }

        // ══════════════════════════════════════════════════════════════
        // 区间测量（Ctrl + 左键拖拽）：天狼50 同款矩形框
        //   · 框内三行读数：价差（点） / 幅度% / 耗时
        //   · 价差口径 = **视觉上方点 − 视觉下方点**，恒为正 —— 正好覆盖两种
        //     拖法：「向右下拖，左上角 − 右下角」、「向右上拖，右上角 − 左下角」，
        //     本质都是「上减下」，所以只写一条口径。翻转视图（_isMirrorMode）下
        //     视觉上下与价格高低相反，abs 之后自然成立，不写第二套方向判断。
        //   · 幅度% 基数取**下方点价格**（涨幅口径；前复权负价 / 零价 → "--"）
        //   · 耗时 = 两端所落 K 线的时间差（分钟线得分秒，日线得天）
        // 几何一律由 (idx, price) 反算，与 drawCrosshair 的 cx 同一映射：
        //   x = area.x + barStep·idx + barStep/2 − subPixelOffset
        // 其中 idx 是**窗口内**索引（= 绝对索引 − viewOffset）：拖拽时跟手用它，
        // 落定后一律用日期锚点重算（见 _measureAnchor / drawMeasureRect）。
        //   y = priceToY(price, area, priceRange)
        // ══════════════════════════════════════════════════════════════

        // 测量框的「数据身份」：换标的 / 换周期 / 换市场 ⇒ 旧框作废。
        // 不能拿 chartData 对象引用判失效 —— 期货实时刷新每帧整份替换（全量快照），
        // 那只是同一条行情在生长，拖完不到一秒框就没了。
        function _measureDataKey(d) {
            if (!d || !d.meta) return null;
            return (d.meta.symbol || "") + "|" + (d.meta.freq || "") + "|" + (d.meta.market || "");
        }

        // 日期 → 绝对索引。hint 是上次命中的索引（实时只在尾部追加，命中点不会远走），
        // 未命中再从 hint 向两侧扩。找不到返回 -1：该时刻已不在数据里（不拿旧价挂新图）。
        function _measureFindAbs(arr, date, hint) {
            if (!date || !arr || !arr.length) return -1;
            const at = function (i) { return i >= 0 && i < arr.length && arr[i].date === date; };
            const h = Math.max(0, Math.min(arr.length - 1, Math.floor(hint || 0)));
            if (at(h)) return h;
            for (let d = 1; d < arr.length; d++) {
                if (at(h + d)) return h + d;
                if (at(h - d)) return h - d;
            }
            return -1;
        }

        // 松手落定：窗口内小数索引 → 「绝对索引 + 相对中心偏移」+ 日期。
        // 窗口内索引 = 绝对索引 − viewOffset ⇒ 实时追加（视图贴右整体右移）或手动平移
        // 之后它会指到别的 K 线；日期不会。off0 是起框时的视口（拖拽中视图不动，
        // 但实时刷新可能挪一格，起点的绝对位置要以起框时为基准）。
        function _measureAnchor() {
            const m = _measureRect, arr = chartData && chartData.klines;
            if (!m || !arr || !arr.length) return;
            const gsNow = Math.max(0, Math.floor(viewOffset));
            const gs0 = (m.off0 == null) ? gsNow : m.off0;
            const put = function (ii, gs, kA, kT, kF) {
                let a = Math.floor(gs + ii + 0.5);      // 与 drawMeasureRect 的 gi() 同口径
                a = Math.max(0, Math.min(arr.length - 1, a));
                m[kA] = a;
                m[kT] = arr[a].date;
                m[kF] = (gs + ii) - a;                  // 保留鼠标落点在 K 线内的偏移
            };
            put(m.i0, gs0, "a0", "t0", "f0");
            put(m.i1, gsNow, "a1", "t1", "f1");
        }

        // "YYYY-MM-DD HH:MM[:SS]" / "YYYY/MM/DD" → 毫秒；解析不出返回 null
        // （不编造时间：宁可显示 "--"，也不拿当前时间顶替）
        function _measureDateMs(dateStr) {
            const m = String(dateStr || "").match(
                /(\d{4})[-\/](\d{1,2})[-\/](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?/);
            if (!m) return null;
            return new Date(+m[1], +m[2] - 1, +m[3],
                +(m[4] || 0), +(m[5] || 0), +(m[6] || 0)).getTime();
        }

        // 耗时写法（天狼50 口径「20分37秒」）：<1分→秒；<1时→分秒；<1天→时分；
        // 再往上→天时。整单位不带尾零（不出现「20分0秒」）。
        function _measureSpanText(ms) {
            const s = Math.max(0, Math.round(ms / 1000));
            if (s < 60) return s + "秒";
            const mi = Math.floor(s / 60), rs = s % 60;
            if (mi < 60) return mi + "分" + (rs ? rs + "秒" : "");
            const h = Math.floor(mi / 60), rm = mi % 60;
            if (h < 24) return h + "小时" + (rm ? rm + "分" : "");
            const d = Math.floor(h / 24), rh = h % 24;
            return d + "天" + (rh ? rh + "小时" : "");
        }

        // 像素 → { i: 小数索引, p: 价格 }：夹回绘图区，拖出界也仍是合法读数
        // （夹的是像素，不是索引 —— 反算后 x 恰好还原成夹过的像素）
        function _measurePointAt(mx, my) {
            const g = _measureGeom, a = g.area;
            const cx = Math.max(a.x + 0.5, Math.min(a.x + a.w - 0.5, mx));
            const cy = Math.max(a.y + 0.5, Math.min(a.y + a.h - 0.5, my));
            return {
                i: (cx - a.x + g.subPixelOffset) / g.barStep - 0.5,
                p: yToPrice(cy, a, g.priceRange),
            };
        }

        // 手势入口之一：Ctrl 按下时只登记待定起点（还不建框，见 MEASURE_MIN_DRAG）。
        // 起点必须落在 K 线主图绘图区内 —— 价格轴与底部指标区没有可测的价格。
        function _armMeasure(mx, my) {
            const g = _measureGeom;
            if (!g || !chartData) return false;
            const a = g.area;
            if (mx < a.x || mx > a.x + a.w || my < a.y || my > a.y + a.h) return false;
            _measurePending = { x: mx, y: my };
            return true;
        }

        // 手势入口之二：位移过阈值，正式起框（起点 = 按下点，终点 = 当前点）
        function _startMeasure(mx0, my0, mx1, my1) {
            const p0 = _measurePointAt(mx0, my0);
            const p1 = _measurePointAt(mx1, my1);
            _measureRect = {
                i0: p0.i, p0: p0.p, i1: p1.i, p1: p1.p,
                dragging: true,
                // 数据身份（换标的 / 周期才作废）与起框时的视口，见 _measureAnchor
                key: _measureDataKey(chartData),
                off0: Math.max(0, Math.floor(viewOffset)),
            };
            canvas.style.cursor = "crosshair";
        }

        // 拖拽中：只更新终点（起点不动）
        function _dragMeasure(mx, my) {
            const pt = _measurePointAt(mx, my);
            _measureRect.i1 = pt.i;
            _measureRect.p1 = pt.p;
        }

        function drawMeasureRect(area, priceRange, barStep, subPixelOffset) {
            const m = _measureRect;
            if (!m) return;
            // 只画主图：双窗副图（_isRenderingBottom）不参与测量手势；
            // 数据身份变了（换标的 / 周期 / 市场）也不画 —— 旧价挂在新图上会骗人。
            // 判身份不判对象引用：期货实时刷新每帧都整份替换 chartData。
            if (window._isRenderingBottom) return;
            if (m.key !== _measureDataKey(chartData)) return;

            // 落定后按日期重新定位：实时追加（视图贴右整体右移）、窗口滑动、
            // 手动平移缩放之后，框都还贴在同一批 K 线上；拖拽中仍跟手。
            let i0 = m.i0, i1 = m.i1;
            const arr = chartData && chartData.klines;
            if (!m.dragging && arr && arr.length && m.t0 != null && m.t1 != null) {
                const gs = Math.max(0, Math.floor(viewOffset));
                const a0 = _measureFindAbs(arr, m.t0, m.a0);
                const a1 = _measureFindAbs(arr, m.t1, m.a1);
                if (a0 < 0 || a1 < 0) return;   // 该时刻已不在数据里
                i0 = a0 + (m.f0 || 0) - gs;
                i1 = a1 + (m.f1 || 0) - gs;
            }

            const x0 = area.x + barStep * i0 + barStep / 2 - subPixelOffset;
            const x1 = area.x + barStep * i1 + barStep / 2 - subPixelOffset;
            const y0 = priceToY(m.p0, area, priceRange);
            const y1 = priceToY(m.p1, area, priceRange);
            const L = Math.min(x0, x1), R = Math.max(x0, x1);
            const T = Math.min(y0, y1), B = Math.max(y0, y1);
            if (R - L < 1 || B - T < 1) return;   // 退化成线 = 误触，不画
            // 视图平移到别处后框会整体跑出绘图区 ⇒ 只画与绘图区相交的部分
            // （读数仍按完整两点算：价差是数据事实，不因裁剪而变）
            const vL = Math.max(L, area.x), vR = Math.min(R, area.x + area.w);
            const vT = Math.max(T, area.y), vB = Math.min(B, area.y + area.h);
            if (vR - vL < 1 || vB - vT < 1) return;

            const pTop = yToPrice(T, area, priceRange);
            const pBot = yToPrice(B, area, priceRange);
            const diff = Math.abs(pTop - pBot);
            const pctText = pBot > 0 ? (diff / pBot * 100).toFixed(2) + "%" : "--";

            let spanText = "--";
            if (arr && arr.length) {
                const gs = Math.max(0, Math.floor(viewOffset));
                const gi = (ii) => Math.max(0, Math.min(arr.length - 1, Math.floor(gs + ii + 0.5)));
                const t0 = _measureDateMs(arr[gi(i0)].date);
                const t1 = _measureDateMs(arr[gi(i1)].date);
                if (t0 !== null && t1 !== null) spanText = _measureSpanText(Math.abs(t1 - t0));
            }

            ctx.save();
            // 框：拖拽中虚线（还在拖），松手后实线（结果已定）
            ctx.setLineDash(m.dragging ? [3, 3] : []);
            ctx.lineWidth = 1;
            ctx.strokeStyle = "rgba(255,255,255,0.85)";
            ctx.strokeRect(Math.round(vL) + 0.5, Math.round(vT) + 0.5,
                Math.round(vR - vL), Math.round(vB - vT));
            ctx.setLineDash([]);
            ctx.fillStyle = "rgba(120,170,255,0.10)";
            ctx.fillRect(vL, vT, vR - vL, vB - vT);

            // 三行读数：贴框内左上、竖直居中；放不下就夹回绘图区（读数永不出画布）
            const lines = [
                { t: diff.toFixed(2) + "点", f: "bold 12px monospace", c: COLORS.bi },
                { t: pctText, f: "11px monospace", c: "#dcdcdc" },
                { t: spanText, f: "11px monospace", c: "#dcdcdc" },
            ];
            const lineH = 15, padX = 6, padY = 4;
            let textW = 0;
            for (let i = 0; i < lines.length; i++) {
                ctx.font = lines[i].f;
                textW = Math.max(textW, ctx.measureText(lines[i].t).width);
            }
            const boxW = Math.ceil(textW) + padX * 2;
            const boxH = lines.length * lineH + padY * 2;
            let bx = vL + 4;
            if (bx + boxW > area.x + area.w - 2) bx = vR - boxW - 4;   // 右侧放不下 → 贴右
            bx = Math.max(area.x + 2, Math.min(bx, area.x + area.w - boxW - 2));
            let by = (vT + vB) / 2 - boxH / 2;
            by = Math.max(area.y + 2, Math.min(by, area.y + area.h - boxH - 2));
            ctx.fillStyle = "rgba(0,0,0,0.72)";
            ctx.fillRect(bx, by, boxW, boxH);
            ctx.textAlign = "left";
            ctx.textBaseline = "middle";
            for (let i = 0; i < lines.length; i++) {
                ctx.font = lines[i].f;
                ctx.fillStyle = lines[i].c;
                ctx.fillText(lines[i].t, bx + padX, by + padY + lineH * i + lineH / 2);
            }
            ctx.restore();
        }

        function drawPriceAxis(area, priceRange) {
            ctx.fillStyle = COLORS.text; ctx.font = "11px monospace"; ctx.textBaseline = "alphabetic"; ctx.textAlign = "left";
            if (_logScale && priceRange.min > 0) {
                // 对数坐标系：价格标签按对数均匀分布
                const logMin = Math.log(priceRange.min);
                const logMax = Math.log(priceRange.max);
                for (let i = 0; i <= 5; i++) {
                    const logPrice = logMin + (logMax - logMin) * (1 - i / 5);
                    const price = Math.exp(logPrice);
                    const y = priceToY(price, area, priceRange);
                    ctx.fillText(_fmtPrice(price), area.x + area.w + 6, y + 4);
                }
            } else {
                // 普通坐标系：价格标签按算术均匀分布（Y坐标经priceToY，翻转视图下自动翻转）
                for (let i = 0; i <= 5; i++) {
                    const price = priceRange.min + (priceRange.max - priceRange.min) * (1 - i / 5);
                    const y = priceToY(price, area, priceRange);
                    ctx.fillText(_fmtPrice(price), area.x + area.w + 6, y + 4);
                }
            }
        }

        function drawMacdAxis(macdArea, macdRange) {
            ctx.fillStyle = COLORS.text; ctx.font = "11px monospace"; ctx.textBaseline = "alphabetic"; ctx.textAlign = "left";
            const range = macdRange.max - macdRange.min;
            // 翻转视图：max/min标签位置互换（Y轴翻转），0标签位置也随Y轴翻转
            const zeroY = _isMirrorMode
                ? macdArea.y + (0 - macdRange.min) / range * macdArea.h
                : macdArea.y + macdArea.h * (macdRange.max / range);
            const topVal = _isMirrorMode ? macdRange.min : macdRange.max;
            const botVal = _isMirrorMode ? macdRange.max : macdRange.min;
            ctx.fillText(topVal.toFixed(2), macdArea.x + macdArea.w + 6, macdArea.y + 12);
            ctx.fillText("0", macdArea.x + macdArea.w + 6, zeroY + 4);
            ctx.fillText(botVal.toFixed(2), macdArea.x + macdArea.w + 6, macdArea.y + macdArea.h - 4);
        }

        // 成交额/量 类MACD 的纵轴：数值带符号（DIF/DEA/BAR 可正可负），
        // 单位跟随成交额/量（股票 万/亿，期货 手/万），与柱状模式纵轴同源格式化。
        function drawVolMacdAxis(volArea, macdRange) {
            ctx.fillStyle = COLORS.text; ctx.font = "11px monospace"; ctx.textBaseline = "alphabetic"; ctx.textAlign = "left";
            const range = macdRange.max - macdRange.min;
            const zeroY = _isMirrorMode
                ? volArea.y + (0 - macdRange.min) / range * volArea.h
                : volArea.y + volArea.h * (macdRange.max / range);
            const topVal = _isMirrorMode ? macdRange.min : macdRange.max;
            const botVal = _isMirrorMode ? macdRange.max : macdRange.min;
            ctx.fillText(formatVolMacdVal(topVal), volArea.x + volArea.w + 6, volArea.y + 12);
            ctx.fillText("0", volArea.x + volArea.w + 6, zeroY + 4);
            ctx.fillText(formatVolMacdVal(botVal), volArea.x + volArea.w + 6, volArea.y + volArea.h - 4);
        }

        // 两融余额类MACD 的纵轴：与 drawVolMacdAxis 同构（含翻转视图的
        // top/bot 对调与零线位置），数值单位随两融余额（亿元）。
        function drawMarginMacdAxis(marginArea, macdRange) {
            ctx.fillStyle = COLORS.text; ctx.font = "11px monospace";
            ctx.textBaseline = "alphabetic"; ctx.textAlign = "left";
            const range = macdRange.max - macdRange.min;
            const zeroY = _isMirrorMode
                ? marginArea.y + (0 - macdRange.min) / range * marginArea.h
                : marginArea.y + marginArea.h * (macdRange.max / range);
            const topVal = _isMirrorMode ? macdRange.min : macdRange.max;
            const botVal = _isMirrorMode ? macdRange.max : macdRange.min;
            ctx.fillText(formatMarginMacdVal(topVal), marginArea.x + marginArea.w + 6, marginArea.y + 12);
            ctx.fillText("0", marginArea.x + marginArea.w + 6, zeroY + 4);
            ctx.fillText(formatMarginMacdVal(botVal), marginArea.x + marginArea.w + 6,
                         marginArea.y + marginArea.h - 4);
        }

        function drawVolumeAxis(volArea, volRange) {
            ctx.fillStyle = COLORS.text; ctx.font = "11px monospace"; ctx.textBaseline = "alphabetic"; ctx.textAlign = "left";
            // 成交量(额)恒为正值，轴标签不随翻转视图改变（0在底部、max在顶部）
            const maxLabel = formatVolume(volRange.max);
            ctx.fillText(maxLabel, volArea.x + volArea.w + 6, volArea.y + 12);
            const midLabel = formatVolume(volRange.max / 2);
            ctx.fillText(midLabel, volArea.x + volArea.w + 6, volArea.y + volArea.h / 2 + 4);
            ctx.fillText("0", volArea.x + volArea.w + 6, volArea.y + volArea.h - 4);
        }

        // RSI 纵轴刻度：印**语义档位** RSI_AXIS_LEVELS（默认 超买 80 / 中轴 50 / 超卖 20，
        //   阈值可配后档位随当前生效值走 —— 本函数不写第二遍数字），
        //   与那三条参考线同一组值、同一套 rsiToY ⇒ 每个数字都贴在它自己那条虚线上，
        //   读图时「这条线是多少」不用猜。对标通达信公式管理器「坐标线位置」的档位做法
        //   （通达信默认 自动：按值域铺一串整齐刻度；本实现取语义档位）。
        // 只印落在当前值域内的档位；值域整段挤在两档之间（如 RSI 恒在 24~41）时一档都
        //   不在窗内 ⇒ 退化为值域上下沿（两位小数），纵轴不留白。
        // ⚠ 不能照抄 drawMacdAxis 的三段式：MACD 的 0 是值域**内插的零线**（位置随数据
        //   变），RSI 这里是固定档位。照抄会把中间写成 "0"，且与下沿重合印两遍。
        // 翻转视图无需单独换位分支：位置一律由 rsiToY 决定（镜像只改 Y 方向）。
        function drawRsiAxis(area, range) {
            ctx.fillStyle = COLORS.text; ctx.font = "11px monospace";
            ctx.textBaseline = "alphabetic"; ctx.textAlign = "left";
            const x = area.x + area.w + 6;
            const inRange = RSI_AXIS_LEVELS.filter(v => v >= range.min && v <= range.max);
            const ticks = inRange.length
                ? inRange.map(v => [String(v), v])
                : [[range.max.toFixed(2), range.max], [range.min.toFixed(2), range.min]];
            ticks.forEach(t => ctx.fillText(t[0], x, rsiToY(t[1], area, range) + 4));
        }


        // 成交额/量 类MACD 的数值格式化：带符号，绝对值交给 formatVolume
        // （股票 万/亿、期货 手/万），与柱状模式的纵轴/标签同一套单位口径。
        function formatVolMacdVal(v) {
            if (!isFinite(v)) return "-";
            return (v < 0 ? "-" : "") + formatVolume(Math.abs(v));
        }

        // 格式化底部柱状指标数字（股票成交额：万/亿；期货成交量：手，万级用万）
        function formatVolume(vol) {
            if (isFuturesMode()) {
                if (vol >= 10000) return (vol / 10000).toFixed(2) + "万";
                return Math.round(vol).toString();
            }
            if (vol >= 100000000) return (vol / 100000000).toFixed(2) + "亿";
            if (vol >= 10000) return (vol / 10000).toFixed(2) + "万";
            return vol.toFixed(0);
        }

        function drawDateAxis(klines, barStep, subPixelOffset) {
            ctx.fillStyle = COLORS.text; ctx.font = "11px monospace";
            const area = getChartArea();
            const dateY = getBottomAreaBottomY() + 28;

            // 测量样本日期文本宽度，用于计算最小像素间距
            let sampleDate;
            if (currentFreq === '15s') {
                sampleDate = getKlineEndTime(klines[0].date, true);
            } else if (currentFreq === '1m' || currentFreq === '30m' || currentFreq === '15m' || currentFreq === '5m') {
                sampleDate = getKlineEndTime(klines[0].date);
            } else {
                const dateParts = klines[0].date.split(/[-\/]/);
                sampleDate = dateParts[0].slice(2) + "/" + dateParts[1] + "/" + dateParts[2];
            }
            const textWidth = ctx.measureText(sampleDate).width;
            const gap = 10;  // 标签文本边缘之间的最小像素间距
            const n = klines.length;
            const lastIdx = n - 1;

            // 始终包含首尾标签
            const indices = [0];

            if (n > 1) {
                // 首标签左对齐，尾标签右对齐，中间标签居中
                // 首标签右边缘 = area.x + textWidth
                // 第一个中间标签左边缘 = centerX - textWidth/2，要求 centerX >= area.x + textWidth + gap + textWidth/2
                // 即 centerX >= area.x + 1.5*textWidth + gap
                // centerX = area.x + barStep * idx + barStep/2 - subPixelOffset
                // => idx >= (1.5*textWidth + gap - barStep/2 + subPixelOffset) / barStep
                const firstMiddleIdx = Math.max(1, Math.round((1.5 * textWidth + gap - barStep / 2 + subPixelOffset) / barStep));

                // 尾标签左边缘 = area.x + area.w - textWidth
                // 最后一个中间标签右边缘 = centerX + textWidth/2，要求 centerX <= area.x + area.w - textWidth - gap - textWidth/2
                // => idx <= (area.w - 1.5*textWidth - gap - barStep/2 + subPixelOffset) / barStep
                const lastMiddleIdx = Math.min(lastIdx - 1, Math.round((area.w - 1.5 * textWidth - gap - barStep / 2 + subPixelOffset) / barStep));

                if (firstMiddleIdx <= lastMiddleIdx) {
                    // 中间标签之间的最小K线间隔（保证居中标签不重叠）
                    const minIdxGap = Math.ceil((textWidth + gap) / barStep);
                    const available = lastMiddleIdx - firstMiddleIdx;
                    const k = Math.floor(available / minIdxGap) + 1;  // 中间标签个数
                    if (k >= 1 && k === 1) {
                        // 只有一个中间标签：放在安全区间中点
                        indices.push(Math.round((firstMiddleIdx + lastMiddleIdx) / 2));
                    } else if (k >= 2) {
                        // 多个中间标签：均匀分布
                        const step = available / (k - 1);
                        for (let i = 0; i < k; i++) {
                            indices.push(Math.round(firstMiddleIdx + i * step));
                        }
                    }
                }

                indices.push(lastIdx);
            }

            // 绘制标签
            indices.forEach(i => {
                let shortDate;
                if (currentFreq === '15s') {
                    shortDate = getKlineEndTime(klines[i].date, true);
                } else if (currentFreq === '1m' || currentFreq === '30m' || currentFreq === '15m' || currentFreq === '5m') {
                    shortDate = getKlineEndTime(klines[i].date);
                } else if (currentFreq === 'w') {
                    const dateParts = klines[i].date.split(/[-\/]/);
                    shortDate = dateParts[0].slice(2) + "/" + dateParts[1] + "/" + dateParts[2];
                } else {
                    // 日线
                    const dateParts = klines[i].date.split(/[-\/]/);
                    shortDate = dateParts[0].slice(2) + "/" + dateParts[1] + "/" + dateParts[2];
                }
                if (i === 0) {
                    ctx.textAlign = "left";
                    ctx.fillText(shortDate, area.x, dateY);
                } else if (i === lastIdx) {
                    ctx.textAlign = "right";
                    ctx.fillText(shortDate, area.x + area.w, dateY);
                } else {
                    ctx.textAlign = "center";
                    const x = area.x + barStep * i + barStep / 2 - subPixelOffset;
                    ctx.fillText(shortDate, x, dateY);
                }
            });
        }

        // 底部槽位纵轴反算（y → 值）：与「翻转敏感」的纵轴正变换严格互逆 ——
        //   drawMacd 的 macdToY 与 rsiToY 同一形状（正常 y = y0 + h − t·h、
        //   翻转 y = y0 + t·h，t 为归一化值）。仅 vol 柱状图不适用：柱子恒从
        //   底部长起、不随翻转翻方向（见 drawVolume），由该槽 cursorText 自行反算。
        function _bottomValueAtY(y, area, range) {
            const t = _isMirrorMode ? (y - area.y) / area.h : (area.y + area.h - y) / area.h;
            const tc = Math.max(0, Math.min(1, t));   // 夹回 [0,1]，防浮点越界
            return range.min + tc * (range.max - range.min);
        }

        // 右侧读数白框宽度：按 11px monospace 实测文本宽 + 左右各 4px 留白，
        //   最小 50（= K 线区现行固定宽）。K 线区不传 rightW ⇒ 恒 50，行为不变。
        function _overlayLabelW(text) {
            ctx.save();
            ctx.font = "11px monospace";
            const w = Math.ceil(ctx.measureText(String(text)).width);
            ctx.restore();
            return Math.max(50, w + 8);
        }

        // ===== 白框覆盖层重绘（供倒计时动画帧使用） =====
        function _drawOverlayIfNeeded(overlayData, area) {
            if (!overlayData) return;
            if (overlayData.rightPrice !== undefined) {
                // 宽度：K 线区价格读数不传 rightW ⇒ 恒 50（现状不变）；指标区读数由
                //   采集方按文本实测宽度给 rightW（见 _overlayLabelW），数值不出框。
                const labelW = overlayData.rightW || 50;
                ctx.fillStyle = "#dcdcdc"; ctx.fillRect(area.x + area.w + 2, overlayData.rightY - 10, labelW, 20);
                ctx.fillStyle = "#333"; ctx.font = "11px monospace"; ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";
                ctx.fillText(overlayData.rightPrice, area.x + area.w + 6, overlayData.rightY + 4);
            }
            if (overlayData.bottomText) {
                const d = overlayData;
                ctx.fillStyle = "#dcdcdc";
                ctx.fillRect(d.bottomX, d.bottomY, d.bottomW + d.bottomPad * 2, d.bottomH);
                ctx.fillStyle = "#333"; ctx.font = "11px monospace"; ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";
                if (d.bottomIsDown) {
                    const txt = d.bottomText;
                    const lastParen = txt.lastIndexOf(")");
                    if (lastParen > 0) {
                        const before = txt.substring(0, lastParen);
                        const after = txt.substring(lastParen);
                        const slashIdx = before.lastIndexOf("/+");
                        if (slashIdx > 0) {
                            ctx.fillText(before.substring(0, slashIdx), d.bottomX + d.bottomPad, d.bottomY + 13);
                            const prefixW = ctx.measureText(before.substring(0, slashIdx)).width;
                            ctx.fillStyle = "#fd1050";
                            ctx.fillText(before.substring(slashIdx) + after, d.bottomX + d.bottomPad + prefixW, d.bottomY + 13);
                        } else {
                            ctx.fillText(txt, d.bottomX + d.bottomPad, d.bottomY + 13);
                        }
                    } else {
                        ctx.fillText(txt, d.bottomX + d.bottomPad, d.bottomY + 13);
                    }
                } else {
                    ctx.fillText(d.bottomText, d.bottomX + d.bottomPad, d.bottomY + 13);
                }
            }
        }

        // 「某个时间片起点」在本合约历史里是否真的开过盘。
        // 用途：末根已收盘、行情源还没把下一根送过来时，区分两种沉默 ——
        //   · 这一段时间没有成交（行情源要等该周期第一笔成交才生成新根，实测
        //     DCE.i 1m 的空档 6~8 秒）；
        //   · 已经休市（收盘 / 午休 / 小节休息）。
        // 判据只看历史：该时刻（HH:MM 或 HH:MM:SS）是否作为**某一根的标签**出现过。
        //   节内走表的时刻必然在历史里出现过，所以「节内偶尔没成交」时不会把倒计时收掉。
        // ⚠️ 数据源口径（仓库自带样本 Test/p21_klines_1m.sample.json 实测，1m）：
        //   · K线标签是**起点**口径：09:00 … 14:59 逐分钟一根；
        //   · 但**每个交易节的末尾都多一根、按节末时刻打标**：09:00–11:30 共 151 根、
        //     13:30–15:00 共 91 根（节内分钟数只有 150 / 90），多出来的 11:30 / 15:00 那根
        //     O ≡ 前一根 C 且 vol>0，是真实成交根，不是幻影。
        //   ⇒ 节末边界（11:30 / 15:00 / 10:15 …）**本身也会命中**本函数，于是收盘后那
        //     一个周期（11:30:00–11:31:00、15:00:00–15:01:00）倒计时仍走表，幻影上限
        //     1 个周期。这是数据源打标方式决定的，**修复前同样如此**，不是本函数的缺陷。
        //   不在这里清洗：要排除它得引入交易日历（哪个时刻算是"节末"），而且会把
        //   「节内无成交空档 ≪1 个周期」的修复一起废掉。
        //   本函数只比对「时:分(:秒)」尾缀、不校验日期归属，因此数据源换打标口径时不会
        //   报警 —— 改数据源要连同这里一起改（判据须换成「区间覆盖 now」而非「标签出现过」）。
        // 只倒查最近 3000 根：1m≈50 小时、15s≈12.5 小时，覆盖当日全部时段足够，
        // 又避免在 1 万根序列上每秒做全表比较。
        function _bucketStartTraded(klines, startDt, todLen) {
            const pad2 = (n) => (n < 10 ? '0' + n : String(n));
            let key = pad2(startDt.getHours()) + ':' + pad2(startDt.getMinutes());
            if (todLen > 5) key += ':' + pad2(startDt.getSeconds());
            const from = Math.max(0, klines.length - 3000);
            for (let i = klines.length - 1; i >= from; i--) {
                const d = klines[i] && klines[i].date;
                if (typeof d === 'string' && d.length >= key.length
                    && d.slice(d.length - key.length) === key) return true;
            }
            return false;
        }

        function _calcCountdownState(freq, data) {
            // 返回倒计时计算状态，或 null（不显示）
            // freq/data 缺省时使用全局 currentFreq/chartData（上窗/单窗）
            // 显示判据 = **当前时间片是否在走**，两段：
            //   ① 末根区间覆盖「现在」（末根正在走）→ 显示它；
            //   ② 末根刚收盘、行情源还没送来下一根，但下一根的起点在本合约历史里
            //      确实是开盘时刻 → 按该时间片继续走表（_bucketStartTraded）。
            //      这一格是行情源的成交流决定的，不借它倒计时会在每个整分处断掉、
            //      再出现在更小的读数上（用户 2026-12-03 反馈「00:57 变 00:53」）。
            //   ③ 其余（复盘态末根冻结、休市、陈旧末根）→ 不显示。
            // 不能用 realtimeStartTime（= 是否设了 start）代替「末根是否在走」：
            // 选点是改 L 不改 R（需求⑹），选点态 R 仍是最新、末根就是当前正在走的
            // K线，倒计时应当照常显示；只有复盘态末根冻结在复盘点才不显示。
            freq = freq || currentFreq;
            data = data || chartData;
            if (!isRealtimeMode) return null;
            // 复盘挂起（replayPending）：块注释见声明处 —— 点下复盘到复盘数据落地之间，
            // R 已指向复盘点，倒计时必须立刻消失，而不是拿还在走的旧末根算完剩余秒数。
            if (replayPending) return null;
            const freqSec = FREQ_SEC_MAP_JS[freq];
            if (!freqSec || freqSec >= 86400) return null;
            if (!data || !data.klines || data.klines.length === 0) return null;

            const lastK = data.klines[data.klines.length - 1];
            const dateStr = lastK.date;
            const parts = dateStr.split(/[-\/\s:]/);
            if (parts.length < 5) return null;
            const yy = parseInt(parts[0]), mm = parseInt(parts[1]) - 1, dd = parseInt(parts[2]);
            const hh = parseInt(parts[3]), min = parseInt(parts[4]);
            const ss = parts.length >= 6 ? parseInt(parts[5]) : 0;
            const klineStart = new Date(yy, mm, dd, hh, min, ss);
            let klineEnd = new Date(klineStart.getTime() + freqSec * 1000);
            const now = new Date();
            if (now.getTime() >= klineEnd.getTime()) {
                // 末根已走完。可能只是「这一格还没成交」：行情源要等该周期第一笔
                // 成交才把新根送过来，倒计时若就此收掉，每个整分都要断一次、再出现
                // 在更小的读数上。只在「下一根起点确实是本合约的开盘时刻」时才借这一格。
                if (!_bucketStartTraded(data.klines, klineEnd, parts.length >= 6 ? 8 : 5)) return null;
                klineEnd = new Date(klineEnd.getTime() + freqSec * 1000);
                // 双保险：只借一格。末根已陈旧（落后超过一个周期）⇒ 照旧不显示。
                if (now.getTime() >= klineEnd.getTime()) return null;
            }
            const remaining = Math.max(0, (klineEnd.getTime() - now.getTime()) / 1000);

            const remMin = Math.floor(remaining / 60);
            const remSec = Math.floor(remaining % 60);
            const timeStr = String(remMin).padStart(2, '0') + ':' + String(remSec).padStart(2, '0');
            const ratio = Math.min(1, Math.max(0, remaining / freqSec));
            return { remaining, timeStr, ratio };
        }

        function _drawCountdownImpl(area, state) {
            // 纯绘制，不计算状态（供 render 和动画帧复用）
            const timeStr = state.timeStr;
            const ratio = state.ratio;
            // 确保进度条高度在物理像素层面为整数，杜绝亚像素抗锯齿导致的灰/红色段视觉错位
            const dpr = window.devicePixelRatio || 1;
            const barHeight = Math.round(2 * dpr) / dpr;

            let barX = 0, barY = 0, barWidth = 0;

            // 保存并恢复上下文状态，避免影响后续绘制
            const savedFont = ctx.font;
            const savedTextAlign = ctx.textAlign;
            const savedTextBaseline = ctx.textBaseline;
            const savedFillStyle = ctx.fillStyle;
            try {
                ctx.font = '11px monospace';
                // 所有尺寸取整，避免浮点坐标导致抗锯齿差异
                barWidth = Math.round(ctx.measureText(timeStr).width);
                barX = Math.round(area.x + area.w - barWidth - 6);
                // 倒计时放在K线区域右上角，与底部白框永不重叠
                barY = Math.round(area.y + 6);
                const elapsedW = Math.round(barWidth * (1 - ratio));
                const redW = barWidth - elapsedW;

                // 先画整条灰色底（已流逝），再叠加红色（剩余），
                // 确保两色段共享同一矩形像素区域，杜绝拼接处亚像素错位
                ctx.fillStyle = '#9d9da0';
                ctx.fillRect(barX, barY, barWidth, barHeight);
                if (redW > 0) {
                    ctx.fillStyle = '#dd373a';
                    ctx.fillRect(barX + elapsedW, barY, redW, barHeight);
                }

                // 时间文本
                ctx.textAlign = 'right';
                ctx.textBaseline = 'top';
                ctx.fillStyle = COLORS.text;
                ctx.fillText(timeStr, barX + barWidth, barY + barHeight + 2);
            } finally {
                // 恢复上下文状态（即使绘制抛异常也保证恢复）
                ctx.font = savedFont;
                ctx.textAlign = savedTextAlign;
                ctx.textBaseline = savedTextBaseline;
                ctx.fillStyle = savedFillStyle;
            }

            // 返回边界供调用方存储（上窗/下窗各自独立跟踪）
            return { x: barX, y: barY, w: barWidth, h: barHeight + 2 + 14 };
        }

        function drawCountdownBar(area) {
            const state = _calcCountdownState();
            if (!state) {
                if (canvas === subCanvas) _subCountdownBounds = null;
                else {
                    _countdownBounds = null;
                    _drawToolbarDock(area);   // 倒计时没了 ⇒ 工具条回到贴顶位
                }
                return;
            }
            const bounds = _drawCountdownImpl(area, state);
            if (canvas === subCanvas) _subCountdownBounds = bounds;
            else {
                _countdownBounds = bounds;
                // 只有上窗（mainCanvas）的倒计时才落在「整页右上角」，下窗不参与停靠
                _drawToolbarDock(area);
            }
        }

        function _redrawCountdown() {
            if (!isRealtimeMode) return;
            // 显示判据唯一来源 = _calcCountdownState（末根K线是否正在走）。
            // 末根刚走完的那一秒仍需重绘一次，把上一秒画的进度条擦掉
            // （render 内 drawCountdownBar 见到 null 会把 _countdownBounds
            // 归 null），此后每秒直接返回——复盘态/休市零空转。
            if (!_calcCountdownState() && !_countdownBounds && !_subCountdownBounds) return;
            // 全量重绘：render() 内部的 drawCountdownBar 会用最新时间重绘进度条，
            // 避免增量擦除导致K线被擦除后不恢复（双窗口下窗焦点时上窗不重绘的问题）。
            render();
        }

        function startCountdownTimer() {
            stopCountdownTimer();
            _redrawCountdown(); // 立即绘制一次
            _countdownTimer = setInterval(_redrawCountdown, 1000);
        }

        function stopCountdownTimer() {
            if (_countdownTimer) {
                clearInterval(_countdownTimer);
                _countdownTimer = null;
            }
            _countdownBounds = null;
            _subCountdownBounds = null;
        }

        function onWheel(e) {
            e.preventDefault();
            if (isDualWindow) { activeDualWindow = 'main'; updateActiveWindowClass(); updateSlider(); updateFreqButtonStates(chartData && chartData.meta && chartData.meta.market === 'futures'); }
            const area = getChartArea();
            const klines = chartData.klines;
            const barStep = area.w / viewCount;
            const ratio = Math.max(0, Math.min(1, (mouseX - area.x) / area.w));
            const mouseKIdx = ratio * viewCount;

            const zoomFactor = 1.15;
            const newViewCount = e.deltaY > 0
                ? Math.min(klines.length, Math.ceil(viewCount * zoomFactor))
                : Math.max(3, Math.round(viewCount / zoomFactor));
            if (newViewCount === viewCount) return;

            const maxOffset = klines.length - newViewCount;

            if (mouseKIdx >= viewCount - 1) {
                const rightGlobalIdx = viewOffset + viewCount - 1;
                viewCount = newViewCount;
                viewOffset = Math.max(0, Math.min(maxOffset, rightGlobalIdx - newViewCount + 1));
                if (isDualWindow) { renderTop(); } else { render(); }
                return;
            }

            const anchorGlobalIdx = viewOffset + mouseKIdx;
            let newViewOffset = anchorGlobalIdx - ratio * newViewCount;
            newViewOffset = Math.max(0, newViewOffset);
            if (newViewOffset > maxOffset) newViewOffset = maxOffset;

            viewCount = newViewCount;
            viewOffset = newViewOffset;
            if (isDualWindow) { renderTop(); } else { render(); }
        }

        function onMouseDown(e) {
            _mouseDownX = e.clientX; _mouseDownY = e.clientY;
            // 新手势一律先收掉上一次的测量框（按下即「重新开始」）
            if (_measureRect) { _measureRect = null; render(); }
            _measurePending = null;
            _measureClickGuardArmed = false;   // 真实点击自带 mousedown ⇒ 先解除守卫
            _drawClickGuardArmed = false;      // 同理：真实点击先解除画线守卫
            // 画线模式：优先接管手势（选中拖动 / 画新线），本手势不平移。
            if (_drawMode && _drawHandleDown(e)) { e.preventDefault(); return; }
            // Ctrl+左键 → 待定测量，本手势**不平移**（否则边拉框边滚图）。
            // 只认单窗：双窗口下 Ctrl+拖动 已被「红框求新中枢」占用
            // （_ctrlPressed → dualRedRange），同一手势不能两用。
            if (e.button === 0 && e.ctrlKey && !isDualWindow) {
                const rect = canvas.getBoundingClientRect();
                if (_armMeasure(e.clientX - rect.left, e.clientY - rect.top)) {
                    e.preventDefault();
                    return;
                }
            }
            isDragging = true; dragStartX = e.clientX; dragStartOffset = viewOffset; canvas.style.cursor = "grabbing";
            if (isDualWindow) { activeDualWindow = 'main'; updateActiveWindowClass(); updateSlider(); updateFreqButtonStates(chartData && chartData.meta && chartData.meta.market === 'futures'); }
        }

        function onMouseMove(e) {
            const rect = canvas.getBoundingClientRect();
            mouseX = e.clientX - rect.left; mouseY = e.clientY - rect.top;
            // 画线模式：拖动已画线 / 拉草稿线，全程不平移、不升级测量框。
            if (_drawMode && _drawHandleMove(e)) { render(); return; }
            // 待定测量：位移过阈值才升级成拖框（不到阈值时照常走下面的十字渲染，
            // 且因 mousedown 没置 isDragging，图不会平移 ⇒ 「Ctrl+点击」原样落回区间选择）
            if (_measurePending) {
                if (Math.abs(mouseX - _measurePending.x) >= MEASURE_MIN_DRAG
                    || Math.abs(mouseY - _measurePending.y) >= MEASURE_MIN_DRAG) {
                    _startMeasure(_measurePending.x, _measurePending.y, mouseX, mouseY);
                    _measurePending = null;
                    render();
                    return;
                }
            }
            // 测量拖拽中：只更新终点，全程不平移（矩形随鼠标实时变）
            if (_measureRect && _measureRect.dragging) {
                _dragMeasure(mouseX, mouseY);
                render();
                return;
            }
            if (isDragging) { viewOffset = dragStartOffset - (e.clientX - dragStartX) / (getChartArea().w / viewCount); viewOffset = Math.max(0, Math.min(chartData.klines.length - viewCount, viewOffset)); }
            // 双窗口红框：直接用 MouseEvent.ctrlKey 检测，比 keydown/keyup 跟踪更可靠
            if (isDualWindow) {
                const prevCtrl = _ctrlPressed;
                _ctrlPressed = e.ctrlKey;
                // Ctrl 状态变化时强制重绘（松开Ctrl立即清除红框/新中枢）
                if (_ctrlPressed !== prevCtrl) {
                    if (!_ctrlPressed) {
                        dualRedRange = null;
                        dualShowNewZs = false;
                        dualNewZsData = null;
                    }
                }
                renderTop();
            } else {
                render();
            }
        }

        function onMouseUp(e) {
            // 画线模式：落定草稿 / 结束拖动；吞掉尾巴 click，不复制 K 线。
            if (_drawMode && _drawHandleUp(e)) { e.preventDefault(); return; }
            // 区间测量收尾：松手即定格（框留在图上，同天狼50）；两点几乎重合按误触丢弃
            if (_measureRect && _measureRect.dragging) {
                _measureRect.dragging = false;
                // 拖框尾巴上那次 click 不是「点击」⇒ 武装一次性守卫吞掉它，别去切底部 chip
                _measureClickGuardArmed = true;
                const g = _measureGeom;
                if (!g) {
                    _measureRect = null;
                } else {
                    const a = g.area;
                    const dx = Math.abs(_measureRect.i1 - _measureRect.i0) * g.barStep;
                    const dy = Math.abs(priceToY(_measureRect.p1, a, g.priceRange)
                        - priceToY(_measureRect.p0, a, g.priceRange));
                    if (dx < MEASURE_MIN_DRAG || dy < MEASURE_MIN_DRAG) {
                        _measureRect = null;
                    } else {
                        _measureAnchor();   // 落定即挂日期锚点：实时刷新别再把它冲掉
                    }
                }
                render();
                return;   // 测量手势不落进下面的点击分支
            }
            // Ctrl+单击（从未升级为拖框）：清掉待定态，下面「Ctrl+点击 = 区间选择」照旧
            _measurePending = null;
            isDragging = false; canvas.style.cursor = "crosshair";
            // 只处理左键点击（非拖拽）
            if (e.button !== 0 || Math.abs(e.clientX - _mouseDownX) >= 5 || Math.abs(e.clientY - _mouseDownY) >= 5) return;
            if (_currentGlobalIdx < 0 || !chartData) return;

            // === Ctrl+点击：区间选择模式切换 ===
            if (e.ctrlKey) {
                if (_rangeSelect.mode === 'IDLE') {
                    // 进入选择模式，记录起点A
                    _rangeSelect = {
                        mode: 'SELECTED_A',
                        startIdx: _currentGlobalIdx,
                        startFreq: currentFreq,
                        startSymbol: chartData.meta.symbol
                    };
                    const startDate = chartData.klines[_currentGlobalIdx].date.split(' ')[0];
                    showToast("区间起点: " + startDate + "，点击另一根K线完成选择");
                    render();
                } else {
                    // Ctrl+再次点击：取消选择
                    _rangeSelect = { mode: 'IDLE', startIdx: null, startFreq: null, startSymbol: null };
                    showToast("区间选择已取消");
                    render();
                }
                return;
            }

            // === 普通点击：如果在选择模式中，完成区间选择 ===
            if (_rangeSelect.mode === 'SELECTED_A') {
                // 验证：同一股票、同一周期
                if (_rangeSelect.startFreq !== currentFreq || _rangeSelect.startSymbol !== chartData.meta.symbol) {
                    _rangeSelect = { mode: 'IDLE', startIdx: null, startFreq: null, startSymbol: null };
                    showToast("股票或周期已变更，区间选择已取消");
                    return;
                }
                const a = Math.min(_rangeSelect.startIdx, _currentGlobalIdx);
                const b = Math.max(_rangeSelect.startIdx, _currentGlobalIdx);
                const klines = chartData.klines;
                const weekDays = ["日", "一", "二", "三", "四", "五", "六"];
                const lines = [];
                for (let i = a; i <= b; i++) {
                    const k = klines[i];
                    const prevK = i > 0 ? klines[i - 1] : null;
                    const prevClose = prevK ? prevK.close : k.open;
                    const changeVal = k.close - prevClose;
                    const changePct = prevClose !== 0 ? (changeVal / prevClose * 100).toFixed(2) : "0.00";
                    const sign = changeVal >= 0 ? "+" : "";
                    const wd = "周" + weekDays[new Date(k.date.replace(/\//g, "-").replace(" ", "T")).getDay()];
                    lines.push(`${k.date} ${wd} 开:${k.open.toFixed(2)} 高:${k.high.toFixed(2)} 低:${k.low.toFixed(2)} 收:${k.close.toFixed(2)}`);
                }
                navigator.clipboard.writeText(lines.join("\n")).catch(() => {});
                showToast("已复制 " + (b - a + 1) + " 根K线数据到剪贴板");
                _rangeSelect = { mode: 'IDLE', startIdx: null, startFreq: null, startSymbol: null };
                render();
                return;
            }

            // === 普通模式：复制当前K线信息 ===
            if (_currentClipText) {
                navigator.clipboard.writeText(_currentClipText).catch(() => {});
            }
        }

        function onMouseLeave() {
            // 画线模式：移出画布取消未完成的草稿/拖动（已落定的线保留）。
            _drawCancelGesture();
            isDragging = false;
            // 移出画布：只取消「还在拖」的框（松手可能落在画布外，留着会一直挂着
            // dragging 态）；已落定的框保留 —— 用户常常是拖完把鼠标挪开去看别处。
            if (_measureRect && _measureRect.dragging) _measureRect = null;
            _measurePending = null;
            mouseX = -1; mouseY = -1; canvas.style.cursor = "crosshair"; if (isDualWindow) { dualOffscreenState = false; dualHighlightRange = null; dualRedRange = null; dualNewZsData = null; dualShowNewZs = false; renderTop(); } else { render(); } }

        // ══════════════════════════════════════════════════════════
        // 轻提示（K线交互反馈 / 自动下单告警共用）
        //   · 时长 5s：正文是整句中文（告警最长约 72 字），1s 读不完；
        //     不等它自己淡出也可以 —— 点一下就立刻关。
        //   · 多条堆叠：调用方会一次连发多条（告警在 for 循环里逐条发），
        //     单例 div 会把先发的直接覆盖 → 5 条只看到最后 1 条，等于没提示。
        //   · 限宽换行 / 可选中：样式在 app.css 的 #toast-stack 与 .toast-item。
        // ══════════════════════════════════════════════════════════
        const TOAST_MS = 5000;      // 自动淡出时长
        const TOAST_MAX = 5;        // 同屏上限：再多也只是刷屏，丢掉最早的

        function showToast(msg, ms) {
            let stack = document.getElementById("toast-stack");
            if (!stack) {
                stack = document.createElement("div");
                stack.id = "toast-stack";
                document.body.appendChild(stack);
            }
            while (stack.children.length >= TOAST_MAX) {
                stack.removeChild(stack.firstChild);
            }
            const item = document.createElement("div");
            item.className = "toast-item";
            item.textContent = msg;
            item.title = "点击关闭";
            stack.appendChild(item);
            // 下一帧再置 opacity：新建节点在同一帧里从 0 置 1 不触发 transition，
            // 等于没有淡入（旧实现只有"已存在节点"那条路径才有淡入）。
            requestAnimationFrame(function () { item.style.opacity = "1"; });
            const timer = setTimeout(close, ms || TOAST_MS);
            item.addEventListener("click", close);
            function close() {
                clearTimeout(timer);
                item.style.opacity = "0";
                setTimeout(function () {
                    if (item.parentNode) item.parentNode.removeChild(item);
                }, 320);
            }
        }

        // 更新双窗口激活状态视觉提示
        function updateActiveWindowClass() {
            const mainDiv = document.getElementById("chart-main");
            const subDiv = document.getElementById("chart-sub");
            if (mainDiv) mainDiv.classList.toggle("dual-active", activeDualWindow === 'main');
            if (subDiv) subDiv.classList.toggle("dual-active", activeDualWindow === 'sub');
        }

        // 双窗口切换
        window.toggleDualWindow = function() {
            if (!chartData) return;
            const btn = document.getElementById("btn-dual");
            if (isDualWindow) {
                // 关闭双窗口
                isDualWindow = false;
                _tpslReset();  // S3：关双窗清空止盈止损推演
                activeDualWindow = 'main';
                dualSubData = null;
                dualSubFreq = '';
                dualHighlightRange = null;
                dualRedRange = null;
                dualNewZsData = null;
                dualShowNewZs = false;
                dualNewZsLeftDate = "";
                dualNewZsRightDate = "";
                // 隐藏红框调试面板（该面板已暂时禁用，行内清理保留注释待恢复）
                // const dbg = document.getElementById("redframe-debug");
                // if (dbg) dbg.style.display = "none";
                btn.classList.remove("active");
                const isFuturesClose = chartData && chartData.meta && chartData.meta.market === 'futures';
                updateFreqButtonStates(isFuturesClose);
                // 恢复单canvas布局
                const container = document.getElementById("chart-container");
                const mainDiv = document.getElementById("chart-main");
                const subDiv = document.getElementById("chart-sub");
                if (mainDiv) mainDiv.remove();
                if (subDiv) subDiv.remove();
                canvas = mainCanvas; ctx = mainCtx;
                container.appendChild(canvas);
                resizeCanvas();
                // 期货：关闭双窗口后重连单SSE（后端单窗流从CSV恢复保存的选点）
                if (isFuturesClose) {
                    disconnectRealtime();
                    connectRealtimeInit(chartData.meta.symbol, currentFreq);
                    return;
                }
                // 股票：重新加载单窗口数据。双窗口请求(dual=1)按设计不加载CSV保存的
                // 选点，且双窗上窗选点时间会残留在 chartData.meta.saved_selection_date。
                // 这里重新请求不带 dual 的单窗口冷启动数据，让后端从 CSV 恢复选点
                // （AppEngine 585-590），并借 adjustViewForSavedPoint() 丢弃双窗残留、
                // 按恢复的选点全量显示。
                const code = chartData.meta.symbol;
                const freq = currentFreq;
                document.getElementById("loading").classList.remove("hidden");
                document.querySelector(".loading-text").textContent = "正在恢复单窗口数据...";
                const _seq = _bumpChartActionSeq(); // [N1] 捕获本次操作序号
                fetch("/api/stocks/" + encodeURIComponent(code) + "/analyze?freq=" + freq, { cache: "no-store" })
                    .then(resp => {
                        if (!resp.ok) return resp.json().then(e => { throw new Error(e.error || "查询失败"); });
                        return resp.json();
                    })
                    .then(data => {
                        if (_isChartActionStale(_seq)) return; // [N1] 已被更新的操作抢先，丢弃过期响应
                        if (!data || !data.meta) {
                            throw new Error(data && data.error ? data.error : "API 返回数据缺少 meta 字段");
                        }
                        chartData = data;
                        document.getElementById("stock-name").textContent = chartData.meta.name;
                        document.getElementById("stock-code").textContent = chartData.meta.symbol;
                        document.title = "缠论分析 - " + chartData.meta.name;
                        viewCount = VIEW_COUNT;
                        adjustViewForSavedPoint();
                        viewOffset = Math.max(0, chartData.klines.length - viewCount);
                        if (chartData.klines.length < viewCount) viewOffset = 0;
                        const lastDate = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
                        document.getElementById("goto-date-input").value = lastDate;
                        document.getElementById("loading").classList.add("hidden");
                        document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                        updateFreqButtonStates(false);
                        updateRestartBtn();
                        updateDualBtn();
                        render();
                        generateStats();
                        loadAnnotations();
                        saveLastState();
                    })
                    .catch(err => {
                        if (_isChartActionStale(_seq)) return; // [N1] 过期请求的失败不得覆盖新状态
                        document.getElementById("loading").classList.add("hidden");
                        document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                        console.error("恢复单窗口数据失败:", err);
                        render();
                    });
            } else {
                // 开启双窗口
                const subFreq = getDualSubFreq(currentFreq);
                if (!subFreq) {
                    // 5分周期无对应，提示
                    return;
                }
                isDualWindow = true;
                // 配对放宽：上次下窗周期对当前上窗仍合法则保持，否则默认配对
                dualSubFreq = (dualSubFreq && isValidStockDualPair(currentFreq, dualSubFreq))
                    ? dualSubFreq : subFreq;
                btn.classList.add("active");
                // 创建双窗口布局
                const container = document.getElementById("chart-container");
                // 保存原始canvas引用
                const origCanvas = mainCanvas;
                // 清空前先摘下画线工具条：它也是 #chart-container 的子节点，
                // innerHTML='' 会把节点连同标题拖拽监听一起销毁，重建后必须原样放回。
                const keepDrawBar = document.getElementById("draw-toolbar");
                // 清空容器
                container.innerHTML = '';
                // 创建上面窗口
                const mainDiv = document.createElement("div");
                mainDiv.id = "chart-main";
                mainDiv.appendChild(origCanvas);
                container.appendChild(mainDiv);
                // 创建下面窗口
                const subDiv = document.createElement("div");
                subDiv.id = "chart-sub";
                subCanvas = document.createElement("canvas");
                subCtx = subCanvas.getContext("2d");
                subDiv.appendChild(subCanvas);
                container.appendChild(subDiv);
                // 添加下面窗口事件
                subCanvas.addEventListener("wheel", onSubWheel, { passive: false });
                subCanvas.addEventListener("mousedown", onSubMouseDown);
                subCanvas.addEventListener("mousemove", onSubMouseMove);
                subCanvas.addEventListener("mouseup", onSubMouseUp);
                subCanvas.addEventListener("mouseleave", onSubMouseLeave);
                // 底部指标区槽位 chip：单击切指标（与双击同一套上下文切换）
                subCanvas.addEventListener("click", function(e) {
                    if (!dualSubData) return;
                    // 同单窗：双击的第二次点击不重复切换
                    if (e.detail > 1) return;
                    const rect = subCanvas.getBoundingClientRect();
                    const _scCanvas = canvas, _scCtx = ctx, _scChartData = chartData;
                    canvas = subCanvas; ctx = subCtx; chartData = dualSubData;
                    try {
                        const slot = hitBottomSlotChip(e.clientX - rect.left, e.clientY - rect.top);
                        if (slot >= 0) cycleBottomSlot(slot);
                    } finally {
                        canvas = _scCanvas; ctx = _scCtx; chartData = _scChartData;
                    }
                });
                subCanvas.addEventListener("dblclick", function(e) {
                    if (!dualSubData) return;
                    const rect = subCanvas.getBoundingClientRect();
                    const clickX = e.clientX - rect.left;
                    const clickY = e.clientY - rect.top;
                    // 临时切换全局变量以使用 getChartArea 等函数
                    const _savedCanvas = canvas, _savedCtx = ctx;
                    const _savedViewOffset = viewOffset, _savedViewCount = viewCount;
                    const _savedChartData = chartData, _savedFreq = currentFreq;
                    canvas = subCanvas; ctx = subCtx;
                    viewOffset = dualSubViewOffset; viewCount = dualSubViewCount;
                    chartData = dualSubData; currentFreq = dualSubFreq;
                    try {
                    const area = getChartArea();
                    // 底部指标区：与主画布共用双击分派（vol 槽绘图窗切显示模式），
                    // 其余位置仍只做命中拦截，不落到下窗选点链路。
                    if (handleBottomAreaDblClick(clickX, clickY, area)) return;
                    const klines = getVisibleKlines();
                    if (!klines.length) { return; }
                    const priceRange = getPriceRange(klines);
                    const effectiveCount = klines.length < viewCount ? klines.length : viewCount;
                    const barStep = area.w / effectiveCount;
                    const barWidth = Math.max(1, barStep * 0.7);
                    const subPixelOffset = (viewOffset - Math.floor(viewOffset)) * barStep;
                    // 检查是否落在K线上
                    let clickedOnKline = false;
                    let clickedGlobalIdx = -1;
                    for (let i = 0; i < klines.length; i++) {
                        const k = klines[i];
                        const x = area.x + barStep * i + barStep / 2 - subPixelOffset;
                        const highY = priceToY(k.high, area, priceRange);
                        const lowY = priceToY(k.low, area, priceRange);
                        const halfW = barWidth / 2;
                        if (clickX >= x - halfW && clickX <= x + halfW &&
                            clickY >= highY && clickY <= lowY) {
                            clickedOnKline = true;
                            clickedGlobalIdx = Math.max(0, Math.floor(dualSubViewOffset)) + i;
                            break;
                        }
                    }
                    // 下窗双击选点（三期独立选点）：命中K线 → 笔定位 → 选点请求
                    // （freq=下窗周期，后端按焦点窗落列并双窗重建；响应含 data.sub，
                    //  上窗重载=区间套基于新下窗笔重算，见方案 §4.4）
                    if (clickedOnKline) {
                        // 焦点窗跟随双击所在窗（与上窗分支对称）：下窗双击选点
                        // 即以下窗为焦点，供「取消选点」按焦点窗清列——此前只有
                        // 滚轮/拖拽会置焦点，双击下窗选点后直接取消会清上窗列。
                        activeDualWindow = 'sub';
                        updateActiveWindowClass();
                        // 复盘态选点四场景全放开：下窗选点=改下窗 L，R 保持复盘点
                        // 笔定位：双击K线日期 == 某笔edt == 下一笔sdt（与上窗同款匹配）
                        const subKline = (clickedGlobalIdx >= 0 && chartData.klines && clickedGlobalIdx < chartData.klines.length)
                            ? chartData.klines[clickedGlobalIdx] : null;
                        let subBiIdx = -1;
                        if (subKline && chartData.bis && chartData.bis.length > 1) {
                            const dStr = subKline.date;
                            for (let j = 0; j < chartData.bis.length - 1; j++) {
                                if (chartData.bis[j].edt === dStr && chartData.bis[j + 1].sdt === dStr) {
                                    subBiIdx = j + 1;
                                    break;
                                }
                            }
                        }
                        if (subBiIdx < 0) return;  // 非笔边界K线：无效双击，静默
                        const _subCode = chartData.meta.symbol;
                        const _subFreq = dualSubFreq;
                        // 上窗周期必须取 _savedFreq：本块处于「下窗替换态」
                        // （chartData=dualSubData、currentFreq=下窗周期），取 currentFreq
                        // 会把下窗周期当上窗周期传给后端；后端按 main_freq 重建上窗，
                        // 同周期配对会被 _validate_stock_dual_pair 拒绝 ⇒ 选点必失败
                        const _mainFreq = _savedFreq;
                        const _subIsFutures = chartData.meta.market === 'futures';
                        // 引擎运行中拦截（期货域）：选点写 CSV，影响引擎窗口
                        if (_subIsFutures && autoOrderRunning && isFuturesMode()) {
                            showAlert('交易引擎运行中，请先关闭，再选点');
                            return;
                        }
                        document.getElementById("loading").classList.remove("hidden");
                        document.querySelector(".loading-text").textContent = "正在手选进入段...";
                        const _seq = _bumpChartActionSeq();
                        // 复盘态选点：带当前复盘点（重建窗口 [新选点, 复盘点]，R 不变）
                        const _subReplayEnd = (chartData.meta && chartData.meta.is_replay && chartData.klines && chartData.klines.length > 0)
                            ? "&end_date=" + encodeURIComponent(inputDateToApi(klineDateToInput(chartData.klines[chartData.klines.length - 1].date, _subFreq), _subFreq))
                            : "";
                        // 视图左边界 L（期货专用，与上窗同款）：本块处于下窗替换态
                        // （chartData = dualSubData），首根即下窗视图 L。
                        const _subViewStart = (_subIsFutures && chartData.klines && chartData.klines.length > 0)
                            ? "&start_time=" + encodeURIComponent(inputDateToApi(klineDateToInput(chartData.klines[0].date, _subFreq), _subFreq))
                            : "";
                        const _selectUrl = _subIsFutures
                            ? "/api/futures/" + encodeURIComponent(_subCode) + "/select/point?freq=" + _subFreq + "&bi_idx=" + subBiIdx + _subReplayEnd + _subViewStart
                            : "/api/stocks/" + encodeURIComponent(_subCode) + "/select/point?freq=" + _subFreq
                              + "&bi_idx=" + subBiIdx + _subReplayEnd + "&dual=1&main_freq=" + _mainFreq + "&sub_freq=" + _subFreq;
                        fetch(_selectUrl, { method: "POST" })
                            .then(resp => {
                                if (!resp.ok) return resp.json().then(e => { throw new Error(e.error || "手选失败"); });
                                return resp.json();
                            })
                            .then(data => {
                                if (_isChartActionStale(_seq)) return;
                                if (data.error) throw new Error(data.error);
                                if (_subIsFutures) {
                                    // 期货下窗选点：响应为下窗单窗快照（校验用），
                                    // 双窗数据靠重连拉取（后端 CSV 恢复两窗选点）。
                                    // 注意：本块处于下窗替换态（chartData=dualSubData、
                                    // currentFreq=下窗周期），上窗周期用捕获的 _savedFreq；
                                    // 复盘态重连带 end_time（R 保持复盘点）
                                    const _subReplayEnd2 = (chartData.meta && chartData.meta.is_replay)
                                        ? inputDateToApi(klineDateToInput(chartData.klines[chartData.klines.length - 1].date, _subFreq), _subFreq)
                                        : null;
                                    connectRealtimeDual(_subCode, _savedFreq, dualSubFreq, _subReplayEnd2);
                                    return;
                                }
                                chartData = data;                      // 上窗新数据（区间套基于新下窗重算）
                                if (data.sub) { dualSubData = data.sub; }  // 下窗 = [新选点, 最新]
                                adjustViewForSavedPoint();
                                document.getElementById("stock-name").textContent = chartData.meta.name;
                                document.getElementById("stock-code").textContent = chartData.meta.symbol;
                                document.title = "缠论分析 - " + chartData.meta.name;
                                if (chartData.klines.length > 0) {
                                    document.getElementById("goto-date-input").value = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
                                }
                                updateWeekday();
                                document.getElementById("loading").classList.add("hidden");
                                updateRestartBtn();
                                updateDualBtn();
                                resizeCanvas();
                                render();
                                renderBottom();
                                generateStats();
                                loadAnnotations();
                            })
                            .catch(err => {
                                if (_isChartActionStale(_seq)) return;
                                document.getElementById("loading").classList.add("hidden");
                                showAlert(err.message);
                            });
                        return;
                    }
                    } finally {
                        // 无论正常结束还是提前 return / 异常，全局视口状态必定还原，
                        // 杜绝"漏写 restore 导致上窗 viewOffset/viewCount 被下窗值污染"的脆弱点
                        canvas = _savedCanvas; ctx = _savedCtx;
                        viewOffset = _savedViewOffset; viewCount = _savedViewCount;
                        chartData = _savedChartData; currentFreq = _savedFreq;
                    }
                    // 状态A：让下面窗口平移到对应区间
                    if (dualOffscreenState && dualHighlightRange && dualSubData) {
                        const hr = dualHighlightRange;
                        if (hr.startIdx >= 0 && hr.endIdx >= 0) {
                            const centerIdx = (hr.startIdx + hr.endIdx) / 2;
                            const totalKlines = dualSubData.klines.length;
                            let newOffset = Math.round(centerIdx - dualSubViewCount / 2);
                            if (newOffset < 0) newOffset = 0;
                            const maxOffset = Math.max(0, totalKlines - dualSubViewCount);
                            if (newOffset > maxOffset) newOffset = maxOffset;
                            dualSubViewOffset = newOffset;
                            dualHighlightRange = calcGrayRange(mouseX);
                            dualRedRange = dualHighlightRange ? dualHighlightRange.redRange : null;
                            dualOffscreenState = dualHighlightRange && !dualHighlightRange.isVisible;
                        } else {
                            showToast("请加载更多K线...");
                        }
                        renderBottom();
                        return;
                    }
                    // 默认：恢复下面窗口全视图
                    dualSubViewCount = VIEW_COUNT;
                    dualSubViewOffset = Math.max(0, dualSubData.klines.length - dualSubViewCount);
                    if (dualSubData.klines.length < dualSubViewCount) {
                        dualSubViewOffset = 0;
                    }
                    renderBottom();
                });
                // 恢复crosshair-info和ma-tooltip（container.innerHTML='' 已删除这两个元素）
                const crosshairInfo = document.createElement("div");
                crosshairInfo.className = "crosshair-info";
                crosshairInfo.id = "crosshair-info";
                container.appendChild(crosshairInfo);
                const maTooltip = document.createElement("div");
                maTooltip.className = "ma-tooltip";
                maTooltip.id = "ma-tooltip";
                container.appendChild(maTooltip);
                // 画线工具条同样被 innerHTML='' 删掉过：放回**原节点**（不是重建），
                // 节点身份不变 ⇒ 标题拖拽监听、当前显示态、按钮选中态都还在。
                if (keepDrawBar) container.appendChild(keepDrawBar);
                resizeCanvas();
                const code = chartData.meta.symbol;
                const isFutures = chartData.meta.market === 'futures';
                document.getElementById("loading").classList.remove("hidden");
                document.querySelector(".loading-text").textContent = "正在加载双窗口数据...";

                if (isFutures) {
                    // 期货双窗口：使用 connectRealtimeDual，自带完整的 init/update/error 处理与自动跟随逻辑
                    connectRealtimeDual(code, currentFreq, subFreq);
                } else {
                    // 股票双窗口：HTTP 请求（P2：显式透传下窗周期 dualSubFreq，
                    // 保持开启时校验过的配对，不依赖后端缺省映射）
                    const _seq = _bumpChartActionSeq(); // [N1] 捕获本次操作序号
                    fetch("/api/stocks/" + encodeURIComponent(code) + "/analyze?freq=" + currentFreq
                        + "&dual=1&sub_freq=" + dualSubFreq)
                        .then(resp => {
                            if (!resp.ok) return resp.json().then(e => { throw new Error(e.error || "查询失败"); });
                            return resp.json();
                        })
                        .then(data => {
                            if (_isChartActionStale(_seq)) return; // [N1] 丢弃过期响应
                            if (data.sub) {
                                chartData = data;
                                dualSubData = data.sub;
                                dualSubViewCount = VIEW_COUNT;
                                dualSubViewOffset = Math.max(0, dualSubData.klines.length - dualSubViewCount);
                                if (dualSubData.klines.length < dualSubViewCount) {
                                    dualSubViewOffset = 0;
                                }
                                document.getElementById("loading").classList.add("hidden");
                                document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                                updateFreqButtonStates(false);
                                render();
                            } else {
                                throw new Error("服务端未返回子级别数据");
                            }
                        })
                        .catch(err => {
                            if (_isChartActionStale(_seq)) return; // [N1] 过期请求的失败不得回滚当前状态
                            showAlert("加载下面窗口数据失败: " + err.message);
                            isDualWindow = false;
                            activeDualWindow = 'main';
                            dualSubData = null;
                            dualSubFreq = '';
                            btn.classList.remove("active");
                            updateFreqButtonStates(false);
                            const container2 = document.getElementById("chart-container");
                            container2.innerHTML = '';
                            const ci2 = document.createElement("div");
                            ci2.className = "crosshair-info";
                            ci2.id = "crosshair-info";
                            container2.appendChild(ci2);
                            const mt2 = document.createElement("div");
                            mt2.className = "ma-tooltip";
                            mt2.id = "ma-tooltip";
                            container2.appendChild(mt2);
                            if (keepDrawBar) container2.appendChild(keepDrawBar);
                            container2.appendChild(origCanvas);
                            canvas = mainCanvas; ctx = mainCtx;
                            resizeCanvas();
                            render();
                            document.getElementById("loading").classList.add("hidden");
                            document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                        });
                }
            }
        };

        // 下面窗口的事件处理
        function onSubWheel(e) {
            e.preventDefault();
            if (!dualSubData) return;
            activeDualWindow = 'sub';
            updateActiveWindowClass();
            updateSlider();
            updateFreqButtonStates(chartData && chartData.meta && chartData.meta.market === 'futures');
            const savedCanvas = canvas; const savedCtx = ctx;
            const savedViewOffset = viewOffset; const savedViewCount = viewCount;
            canvas = subCanvas; ctx = subCtx;
            viewOffset = dualSubViewOffset; viewCount = dualSubViewCount;
            try {
                const rect = subCanvas.getBoundingClientRect();
                const bMouseX = e.clientX - rect.left;
                const area = getChartArea();
                const klines = dualSubData.klines;
                const barStep = area.w / viewCount;
                const ratio = Math.max(0, Math.min(1, (bMouseX - area.x) / area.w));
                const mouseKIdx = ratio * viewCount;
                const zoomFactor = 1.15;
                const newViewCount = e.deltaY > 0
                    ? Math.min(klines.length, Math.ceil(viewCount * zoomFactor))
                    : Math.max(3, Math.round(viewCount / zoomFactor));
                if (newViewCount === viewCount) { return; }
                const maxOffset = klines.length - newViewCount;
                if (mouseKIdx >= viewCount - 1) {
                    const rightGlobalIdx = viewOffset + viewCount - 1;
                    dualSubViewCount = newViewCount;
                    dualSubViewOffset = Math.max(0, Math.min(maxOffset, rightGlobalIdx - newViewCount + 1));
                } else {
                    const anchorGlobalIdx = viewOffset + mouseKIdx;
                    let newViewOffset = anchorGlobalIdx - ratio * newViewCount;
                    newViewOffset = Math.max(0, newViewOffset);
                    if (newViewOffset > maxOffset) newViewOffset = maxOffset;
                    dualSubViewCount = newViewCount;
                    dualSubViewOffset = newViewOffset;
                }
            } finally {
                canvas = savedCanvas; ctx = savedCtx; viewOffset = savedViewOffset; viewCount = savedViewCount;
            }
            renderBottom();
        }

        function onSubMouseDown(e) {
            dualSubIsDragging = true;
            dualSubDragStartX = e.clientX;
            dualSubDragStartOffset = dualSubViewOffset;
            dualSubMouseDownX = e.clientX;
            dualSubMouseDownY = e.clientY;
            subCanvas.style.cursor = "grabbing";
            activeDualWindow = 'sub';
            updateActiveWindowClass();
            updateSlider();
            updateFreqButtonStates(chartData && chartData.meta && chartData.meta.market === 'futures');
        }

        function onSubMouseMove(e) {
            const rect = subCanvas.getBoundingClientRect();
            dualSubMouseX = e.clientX - rect.left;
            dualSubMouseY = e.clientY - rect.top;
            if (dualSubIsDragging && dualSubData) {
                const savedCanvas = canvas; const savedCtx = ctx;
                const savedViewOffset = viewOffset; const savedViewCount = viewCount;
                canvas = subCanvas; ctx = subCtx;
                viewOffset = dualSubViewOffset; viewCount = dualSubViewCount;
                try {
                dualSubViewOffset = dualSubDragStartOffset - (e.clientX - dualSubDragStartX) / (getChartArea().w / viewCount);
                dualSubViewOffset = Math.max(0, Math.min(dualSubData.klines.length - dualSubViewCount, dualSubViewOffset));
                } finally {
                    canvas = savedCanvas; ctx = savedCtx; viewOffset = savedViewOffset; viewCount = savedViewCount;
                }
            }
            renderBottom();
        }

        function onSubMouseUp(e) {
            dualSubIsDragging = false;
            subCanvas.style.cursor = "crosshair";
            // 只处理左键点击（非拖拽）
            if (e.button !== 0 || Math.abs(e.clientX - dualSubMouseDownX) >= 5 || Math.abs(e.clientY - dualSubMouseDownY) >= 5) return;
            if (_subCurrentGlobalIdx < 0 || !dualSubData) return;

            // === Ctrl+点击：区间选择模式切换（底部窗口）===
            if (e.ctrlKey) {
                if (_rangeSelect.mode === 'IDLE') {
                    _rangeSelect = {
                        mode: 'SELECTED_A',
                        startIdx: _subCurrentGlobalIdx,
                        startFreq: dualSubFreq,
                        startSymbol: dualSubData.meta.symbol
                    };
                    const startDate = dualSubData.klines[_subCurrentGlobalIdx].date.split(' ')[0];
                    showToast("区间起点: " + startDate + "，点击另一根K线完成选择");
                    renderBottom();
                } else {
                    _rangeSelect = { mode: 'IDLE', startIdx: null, startFreq: null, startSymbol: null };
                    showToast("区间选择已取消");
                    renderBottom();
                }
                return;
            }

            // === 普通点击：如果在选择模式中，完成区间选择（底部窗口）===
            if (_rangeSelect.mode === 'SELECTED_A') {
                // 验证：同一股票、同一周期
                if (_rangeSelect.startFreq !== dualSubFreq || _rangeSelect.startSymbol !== dualSubData.meta.symbol) {
                    _rangeSelect = { mode: 'IDLE', startIdx: null, startFreq: null, startSymbol: null };
                    showToast("股票或周期已变更，区间选择已取消");
                    return;
                }
                const a = Math.min(_rangeSelect.startIdx, _subCurrentGlobalIdx);
                const b = Math.max(_rangeSelect.startIdx, _subCurrentGlobalIdx);
                const klines = dualSubData.klines;
                const weekDays = ["日", "一", "二", "三", "四", "五", "六"];
                const lines = [];
                for (let i = a; i <= b; i++) {
                    const k = klines[i];
                    const prevK = i > 0 ? klines[i - 1] : null;
                    const prevClose = prevK ? prevK.close : k.open;
                    const changeVal = k.close - prevClose;
                    const changePct = prevClose !== 0 ? (changeVal / prevClose * 100).toFixed(2) : "0.00";
                    const sign = changeVal >= 0 ? "+" : "";
                    const wd = "周" + weekDays[new Date(k.date.replace(/\//g, "-").replace(" ", "T")).getDay()];
                    lines.push(`${k.date} ${wd} 开:${k.open.toFixed(2)} 高:${k.high.toFixed(2)} 低:${k.low.toFixed(2)} 收:${k.close.toFixed(2)}`);
                }
                navigator.clipboard.writeText(lines.join("\n")).catch(() => {});
                showToast("已复制 " + (b - a + 1) + " 根K线数据到剪贴板");
                _rangeSelect = { mode: 'IDLE', startIdx: null, startFreq: null, startSymbol: null };
                renderBottom();
                return;
            }

            // === 普通模式：复制当前K线信息 ===
            if (_subClipText) {
                navigator.clipboard.writeText(_subClipText).catch(() => {});
            }
        }

        function onSubMouseLeave() {
            dualSubIsDragging = false;
            dualSubMouseX = -1; dualSubMouseY = -1;
            subCanvas.style.cursor = "crosshair";
            renderBottom();
        }

        // 图层开关的 window 入口（控制台调试 / 往后加 Alt+数字 快捷键的挂点）。
        // 2026-11-20 起顶栏不再有这 5 颗按钮，UI 侧入口是「显示设置」抽屉的
        // onOverlayChange；两条入口都只走 _overlaySet + saveOverlaySettings +
        // syncOverlayControls 这三步，状态仍是单源，不存在第二个写入口。
        window.toggleOverlay = function(type) {
            if (!_overlaySet(type, !_overlayGet(type))) return;
            saveOverlaySettings();
            syncOverlayControls();
            render();
        };

        // 即时生效：抽屉里的图层复选框变化（6 个复选框共用，含笔编号）
        window.onOverlayChange = function(cb) {
            _overlaySet(cb.value, cb.checked);
            saveOverlaySettings();
            syncOverlayControls();
            render();
        };

        // ════════════════════════════════════════════════════════════
        // 画线工具（同花顺式）核心 —— 坐标换算 / 绘制 / 命中 / 手势
        // ════════════════════════════════════════════════════════════
        // ── 持久化（localStorage，同 chan_overlay_settings 范式）──
        // 存全量画线（每条自带 key=symbol|freq，按图隔离在读取端生效）。
        // 序列化/反序列化拆成纯函数，node 单测可直接喂脏数据验健壮性。
        function _drawSerialize(lines) {
            return JSON.stringify(lines || []);
        }
        function _drawDeserialize(raw) {
            if (!raw) return [];
            let arr;
            try { arr = JSON.parse(raw); } catch(e) { return []; }
            if (!Array.isArray(arr)) return [];
            const out = [];
            for (const l of arr) {
                if (!l || typeof l !== 'object') continue;
                if (typeof l.key !== 'string' || (l.type !== 'horizontal' && l.type !== 'segment')) continue;
                const id = Number(l.id);
                const item = { id: isFinite(id) ? id : 0, key: l.key, type: l.type };
                // 非 number 一律拒：false / '' / [] / '0x10' 都会被 Number() 悄悄转成数字 ⇒ 落成 0 价假线
                const num = function(v) { if (typeof v !== 'number' || !isFinite(v)) return null; return v; };
                if (l.type === 'horizontal') {
                    item.py = num(l.py);
                    if (item.py === null) continue;
                } else {
                    item.gx0 = num(l.gx0); item.py0 = num(l.py0);
                    item.gx1 = num(l.gx1); item.py1 = num(l.py1);
                    if (item.gx0 === null || item.py0 === null ||
                        item.gx1 === null || item.py1 === null) continue;
                    // 日期锚点（可选）：早期记录没有 t0/t1 ⇒ 只按 gx 走，
                    // 不清已有 localStorage（旧数据照常可用，只是不抗换窗口）。
                    if (typeof l.t0 === 'string' && l.t0) item.t0 = l.t0;
                    if (typeof l.t1 === 'string' && l.t1) item.t1 = l.t1;
                }
                out.push(item);
            }
            return out;
        }
        // 下次 id 从现存最大 id+1 起，避免恢复后新线与旧线 id 撞车
        function _drawNextIdFrom(lines) {
            let m = 0;
            for (const l of lines) { if (l.id > m) m = l.id; }
            return m + 1;
        }
        // 整数组全量覆盖写：同一 origin 双开两个标签页时「最后写赢」
        // （不做合并/版本号，画线是单人口径的低频数据，冲突代价可接受）。
        function _drawPersist() {
            try { localStorage.setItem(DRAW_STORAGE_KEY, _drawSerialize(_drawLines)); }
            catch(e) {}
        }
        function _drawRestore() {
            try {
                const lines = _drawDeserialize(localStorage.getItem(DRAW_STORAGE_KEY));
                _drawLines = lines;
                _drawNextId = _drawNextIdFrom(lines);
            } catch(e) { _drawLines = []; }
        }
        function _drawCurrentKey() {
            if (!chartData || !chartData.meta) return '';
            return String(chartData.meta.symbol) + '|' + String(currentFreq);
        }

        function _drawVisibleLines() {
            const key = _drawCurrentKey();
            return _drawLines.filter(function(l) { return l.key === key; });
        }

        // 选中态只在「当前图」有意义：切标的/换周期后残留的旧引用必须作废，
        // 否则 Del / 删除按钮会删掉画面上根本看不见的另一张图的线（无任何反馈）。
        function _drawPruneSelection() {
            const key = _drawCurrentKey();
            if (_drawSelected && (_drawSelected.key !== key ||
                _drawLines.indexOf(_drawSelected) < 0)) _drawSelected = null;
            // Shift 多选同样只对当前图有效：残留引用一并作废（不删看不见的线）
            if (_drawSelMulti.length) {
                _drawSelMulti = _drawSelMulti.filter(function(l) {
                    return l !== _drawSelected && l.key === key &&
                           _drawLines.indexOf(l) >= 0;
                });
            }
            return _drawSelected;
        }

        // ── 日期锚点（换数据窗口的下标平移）──
        // 线的数据坐标是 klines 的**数组下标**，但「双击 K 线选点 / 复盘」会带
        // end_date+start_time 整批重取数 ⇒ 同一个下标指向另一根 K 线，已画的线会
        // 整批平移。日期才是跨窗口稳定的锚（与 _measureAnchor 的 t0/t1 同口径）。
        // 映射按「数组引用 + 长度 + 末根日期」缓存：换窗口这三项至少变一个。
        function _drawDateMap() {
            const arr = chartData && chartData.klines;
            if (!arr || !arr.length) return null;
            const tail = arr[arr.length - 1].date;
            const c = _drawDateMapCache;
            if (c && c.arr === arr && c.len === arr.length && c.tail === tail) return c.map;
            const map = buildGlobalDateMap();
            _drawDateMapCache = { arr: arr, len: arr.length, tail: tail, map: map };
            return map;
        }

        // 线的端点在「当前窗口」的下标：有日期锚点且能在当前 klines 里找到就用它，
        // 否则退回落线时记下的 gx（旧记录没锚点 / 该 K 线已不在窗口内）。
        function _drawAnchorGx(ln, which) {
            const gx = (which === 1) ? ln.gx1 : ln.gx0;
            const dt = (which === 1) ? ln.t1 : ln.t0;
            if (dt) {
                const map = _drawDateMap();
                const idx = map ? map.dateToGlobalIdx[dt] : undefined;
                if (typeof idx === 'number' && isFinite(idx)) return idx;
            }
            return gx;
        }

        // 把日期锚点兑现成当前窗口下标：拖动必须基于「看得见的位置」，
        // 否则拖的是旧下标、画的是新位置，一动就跳。
        function _drawMaterialize(ln) {
            if (ln && ln.type === 'segment') {
                ln.gx0 = _drawAnchorGx(ln, 0);
                ln.gx1 = _drawAnchorGx(ln, 1);
            }
            return ln;
        }

        // 位置定稿后按新下标重写日期锚点（拖动/新建都会改 gx，锚点必须跟着走）
        function _drawReanchor(ln) {
            const arr = chartData && chartData.klines;
            if (!ln || ln.type !== 'segment' || !arr || !arr.length) return ln;
            const pick = function(gx) {
                const i = Math.max(0, Math.min(arr.length - 1, Math.round(gx)));
                return (arr[i] && typeof arr[i].date === 'string' && arr[i].date) ? arr[i].date : null;
            };
            const t0 = pick(ln.gx0), t1 = pick(ln.gx1);
            if (t0) ln.t0 = t0; else delete ln.t0;
            if (t1) ln.t1 = t1; else delete ln.t1;
            return ln;
        }

        // 全局索引 → 屏幕 X：**单一事实源**是 globalIdxToX（K 线 / 十字光标 / 红框
        // 都走它）。此处只做委托 —— 公式不再有第二份副本，结构上不可能再漂。
        function drawGlobalIdxToX(gIdx, g) {
            return globalIdxToX(gIdx, g.globalStart, g.area.x, g.barStep, g.subPixelOffset);
        }

        // 屏幕 X → 全局索引（drawGlobalIdxToX 的逆运算）
        function drawXToGlobalIdx(px, g) {
            return (px - g.area.x - g.barStep / 2 + g.subPixelOffset) / g.barStep + g.globalStart;
        }

        // 点到线段距离（命中测试用）
        function drawPointSegDist(px, py, x0, y0, x1, y1) {
            const dx = x1 - x0, dy = y1 - y0;
            if (dx === 0 && dy === 0) return Math.sqrt((px - x0) * (px - x0) + (py - y0) * (py - y0));
            const t = Math.max(0, Math.min(1, ((px - x0) * dx + (py - y0) * dy) / (dx * dx + dy * dy)));
            return Math.sqrt((px - (x0 + t * dx)) * (px - (x0 + t * dx)) +
                             (py - (y0 + t * dy)) * (py - (y0 + t * dy)));
        }

        // 命中测试：倒序遍历（后画的在上），只认当前图；返回线对象或 null。
        function drawHitTest(px, py, g) {
            const lines = _drawVisibleLines();
            for (let i = lines.length - 1; i >= 0; i--) {
                const ln = lines[i];
                if (ln.type === 'horizontal') {
                    const y = priceToY(ln.py, g.area, g.priceRange);
                    if (Math.abs(py - y) <= DRAW_HIT_PX &&
                        px >= g.area.x && px <= g.area.x + g.area.w) return ln;
                } else {
                    // 命中按「当前窗口解析出的下标」算，与绘制同源（换窗口后仍能点中）
                    const x0 = drawGlobalIdxToX(_drawAnchorGx(ln, 0), g), y0 = priceToY(ln.py0, g.area, g.priceRange);
                    const x1 = drawGlobalIdxToX(_drawAnchorGx(ln, 1), g), y1 = priceToY(ln.py1, g.area, g.priceRange);
                    if (drawPointSegDist(px, py, x0, y0, x1, y1) <= DRAW_HIT_PX) return ln;
                }
            }
            return null;
        }

        // ── 标注的选择态 / 命中测试（2026-12-10：标注并入画线工具条的选中集）──
        // 身份 =（日期, 文字）：标注没有 id，后端 action=delete 的匹配口径就是这两个
        // 字段（AppData.add_annotation 也按它去重），故键用这两个字段拼，与后端同源。
        function _annKeyOf(ann) {
            return String(ann.date) + '\u0001' + String(ann.text);
        }

        // 键 → 当前标注对象；已删 / 换了标的或周期 ⇒ null
        function _annByKey(key) {
            if (!key) return null;
            for (let i = 0; i < annotations.length; i++) {
                if (_annKeyOf(annotations[i]) === key) return annotations[i];
            }
            return null;
        }

        function _annIsSelected(key) {
            return !!key && (key === _annSelKey || _annSelMulti.indexOf(key) >= 0);
        }

        // 选中态只对「当前这一批标注」有效 —— 与 _drawPruneSelection 同款：残留键
        // 一律作废（否则 Del 会删掉画面上根本看不见的一条标注，且没有任何反馈）。
        // 返回仍然有效的键列表（主选中在前），调用方按它删。
        function _annPruneSelection() {
            if (_annSelKey && !_annByKey(_annSelKey)) _annSelKey = null;
            if (_annSelMulti.length) {
                _annSelMulti = _annSelMulti.filter(function(k) {
                    return k !== _annSelKey && !!_annByKey(k);
                });
            }
            // 不变式：多选非空 ⇒ 主选中非空（Del / 删除只按主选中是否为空早退）
            if (!_annSelKey && _annSelMulti.length) _annSelKey = _annSelMulti.pop();
            return _annSelKey ? [_annSelKey].concat(_annSelMulti) : [];
        }

        // 标注的视觉 y（画布坐标）：有 y_offset 就用它，否则贴该 K 线 high 上方 8px。
        // 绘制 / 命中 / 拖动起手三处必须同源 —— 任一处另写一份，就会出现
        // 「看得见却点不中」或者「一按下去就跳一行」。
        function _annVisualY(ann, k, area, priceRange) {
            return ann.y_offset || (priceToY(k.high, area, priceRange) - 8);
        }

        // 标注方框命中测试：几何与绘制同源（getAnnotationLayout），倒序遍历
        //（后加的在上，与 drawHitTest 同口径）。
        function _annHitTest(px, py, g) {
            if (!g || !annotations.length) return null;
            const klines = getVisibleKlines();
            if (!klines.length) return null;
            const area = g.area, dateToIdx = {};
            for (let i = 0; i < klines.length; i++) dateToIdx[klines[i].date] = i;
            for (let i = annotations.length - 1; i >= 0; i--) {
                const ann = annotations[i];
                const idx = dateToIdx[ann.date];
                if (idx === undefined) continue;
                const annX = area.x + g.barStep * idx + g.barStep / 2 - g.subPixelOffset;
                const annY = _annVisualY(ann, klines[idx], area, g.priceRange);
                const layout = getAnnotationLayout(ann, annX, annY, area);
                if (px >= layout.boxX && px <= layout.boxX + layout.boxW &&
                    py >= layout.boxY && py <= layout.boxY + layout.boxH) return ann;
            }
            return null;
        }

        // ── 标注拖动（2026-12-11 用户口径：选中的标注要能像水平线/倾斜线那样移动）──
        // 标注的坐标只有两个：(date, y_offset)。x 不落在半根 K 线上（创建时就是
        // 「挂到某根 K 线」），所以拖动 = 换锚定 K 线 + 平移画布 y，落点仍交给
        // getAnnotationLayout 那一份几何解释。落盘走 action=update 的一次原子改写
        // （旧身份 date+text → 新身份）；不许「先 delete 再 add」——中间那一帧标注
        // 在文件里是缺的，add 失败就彻底丢了一条。
        function _annDateIdx(klines, date) {
            for (let i = 0; i < klines.length; i++) {
                if (klines[i].date === date) return i;
            }
            return -1;
        }

        // 拖动会改 (date,text) 这个**身份** ⇒ 选中键必须在同一处重写：键由 date 拼成，
        // 不改就是「第一帧红框就熄」（_annPruneSelection 认定旧键悬空）。
        // 主选中仍是按下前那一条，其余按键进多选 —— 与画线整组拖动同一语义。
        function _annRebindSel(items, primaryKey0) {
            if (!items.length) { _annSelKey = null; _annSelMulti = []; return; }
            let pi = 0;
            for (let i = 0; i < items.length; i++) {
                if (items[i].key0 === primaryKey0) { pi = i; break; }
            }
            const keys = items.map(function(it) { return _annKeyOf(it.ann); });
            _annSelKey = keys[pi];
            _annSelMulti = keys.filter(function(k, i) { return i !== pi; });
        }

        // 起手快照：只记视觉位置（y0），**不**把 y_offset 就地兑现 —— 单击（无位移）
        // 不该改标注的存储语义（有 y_offset 与「跟 K 线 high 走」是两种语义）。
        function _annDragBegin(pos, g) {
            const klines = getVisibleKlines();
            if (!klines.length || !_annSelKey) return null;
            const keys = [_annSelKey].concat(_annSelMulti);
            const items = [];
            for (let i = 0; i < keys.length; i++) {
                const ann = _annByKey(keys[i]);
                if (!ann) continue;
                const idx = _annDateIdx(klines, ann.date);
                if (idx < 0) continue;   // 锚定 K 线不在当前窗口 ⇒ 画不出来，也不可拖
                items.push({ ann: ann, key0: keys[i], date0: ann.date,
                             yRaw0: ann.y_offset,
                             y0: _annVisualY(ann, klines[idx], g.area, g.priceRange),
                             idx0: idx });
            }
            if (!items.length) return null;
            return { items: items, primaryKey0: _annSelKey, klines: klines,
                     g: { area: g.area, priceRange: g.priceRange, barStep: g.barStep,
                          subPixelOffset: g.subPixelOffset, globalStart: g.globalStart },
                     startX: pos.x, startY: pos.y };
        }

        function _annDragMove(pos) {
            const d = _annDrag;
            if (!d) return false;
            const n = d.klines.length;
            // 位移按**整组**夹：先取组内最左/最右那条，算出「任一条都不会出窗口」的
            // 可用位移区间，再夹实际位移。逐条夹（原实现 `Math.min(n-1, it.idx0+dIdx)`）
            // 会让多条越过同一边界时一起压到同一根 K 线、组内相对间距被吃掉，而后端
            // 对「同 date 同 text」按 add 口径去重合并 ⇒ 整组静默剩一条（P2-1）。
            let lo0 = d.items[0].idx0, hi0 = d.items[0].idx0;
            for (let i = 1; i < d.items.length; i++) {
                if (d.items[i].idx0 < lo0) lo0 = d.items[i].idx0;
                if (d.items[i].idx0 > hi0) hi0 = d.items[i].idx0;
            }
            const want = Math.round((pos.x - d.startX) / d.g.barStep);
            const dIdx = Math.max(-lo0, Math.min(n - 1 - hi0, want));
            const dY = pos.y - d.startY;
            const area = d.g.area;
            const maxY = area.y + area.h - 14;   // 下边界留一行字高（框底对齐锚点）
            for (let i = 0; i < d.items.length; i++) {
                const it = d.items[i];
                it.ann.date = d.klines[it.idx0 + dIdx].date;
                // 上边界要留**框高**：框体画在锚点上方（boxY = y - boxH），只留 area.y
                // 会让框顶溢出到价格轴/表头。框高与绘制同源（getAnnotationLayout），
                // 随文字行数变化，故按条现算而不是写死数字。
                const minY = area.y + getAnnotationLayout(it.ann, 0, 0, area).boxH;
                it.ann.y_offset = Math.max(minY, Math.min(maxY, it.y0 + dY));
            }
            _annRebindSel(d.items, d.primaryKey0);
            return true;
        }

        // 整组同增量的提交顺序：右移从右往左、左移从左往右（先腾空落点）。
        // 起因：后端 update 对「同 date 同 text」按 add 口径去重合并 —— A 的落点可能
        // 正是 B 的原点（A→B 的位、B→C 的位），先提交 A 就会命中「新身份已存在」把 A
        // 自己删掉、B 再挪走 ⇒ 两条标注静默剩一条（实测与提交顺序强相关，见
        // Test/test_user_store_rmw.py ⑥）。先腾空落点即消除；date 同频同格式，字典序即时间序。
        function _annMoveOrder(items) {
            const list = items.slice();
            if (list.length < 2) return list;
            let dir = 0;
            for (let i = 0; i < list.length; i++) {   // 取第一条真换了 K 线的判方向
                if (list[i].ann.date !== list[i].date0) {
                    dir = list[i].ann.date > list[i].date0 ? 1 : -1;
                    break;
                }
            }
            if (!dir) return list;                    // 纯竖向平移：身份没变，顺序无所谓
            list.sort(function(a, b) {
                return a.date0 < b.date0 ? dir : (a.date0 > b.date0 ? -dir : 0);
            });
            return list;
        }

        // 落盘：逐条 action=update（换锚定 K 线 + 平移 y 都在这条请求里）。
        // **串行**：顺序是正确性的一部分（见 _annMoveOrder）—— 并行时到达顺序由线程
        // 调度决定，同文字整组平移就会间歇丢条。全部结束后回读后端真值；失败只汇总报一次。
        function _annCommitMoves(items) {
            if (!chartData || !chartData.meta || !items || !items.length) return;
            const code = chartData.meta.symbol;
            const freq = currentFreq;
            let bad = 0, merged = 0;
            const chain = _annMoveOrder(items).reduce(function(prev, it) {
                return prev.then(function() {
                    return fetch("/api/stocks/" + encodeURIComponent(code) + "/save/annotation", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                            action: "update",
                            code: code,
                            freq: freq,
                            date: it.date0,
                            old_text: it.ann.text,
                            text: it.ann.text,
                            new_date: it.ann.date,
                            y_offset: it.ann.y_offset || 0
                        })
                    })
                    .then(function(resp) { return resp.json(); })
                    .catch(function() { return { ok: false }; })
                    .then(function(r) {
                        if (!r || !r.ok) bad++;
                        else if (r.merged) merged++;   // 落点上已有同文字那条 ⇒ 本次被合并掉
                    });
                });
            }, Promise.resolve());
            chain.then(function() {
                loadAnnotations();   // 回读后端真值（与改字 / 删除同一口径）
                if (bad) showAlert("有 " + bad + " 条标注位置未保存成功。\n当前周期: " + freq);
                // 合并是**有损**的（两条变一条）：不提示的话用户只看到「标注自己没了」
                else if (merged) showAlert("有 " + merged + " 条标注的落点上已存在同文字标注，已合并为一条。\n当前周期: " + freq);
            });
        }

        // 屏幕 X → 该处 K 线日期：右键菜单与工具条「A」共用这一份口径
        //（原先两处各算一遍 barStep / idx，改一处漏一处就成了「标注挂错 K 线」）。
        function _klineDateAt(px, area, barStep, subPixelOffset) {
            if (!area || !barStep) return null;
            const klines = getVisibleKlines();
            if (!klines.length) return null;
            const idx = Math.floor((px - area.x + subPixelOffset) / barStep);
            if (idx < 0 || idx >= klines.length) return null;
            const k = klines[idx];
            return (k && k.date) ? k.date : null;
        }

        // 绘制全部画线（在 _renderChart 内调用，裁剪到主绘图区）
        function drawDrawings(area, priceRange, barStep, subPixelOffset) {
            if (!_drawGeom) return;
            const g = _drawGeom;
            ctx.save();
            ctx.beginPath();
            ctx.rect(area.x, area.y, area.w, area.h);
            ctx.clip();
            _drawPruneSelection();   // 换图后残留的旧选中先作废，别把红框留给看不见的线
            const lines = _drawVisibleLines();
            for (let i = 0; i < lines.length; i++) {
                const ln = lines[i];
                const sel = (_drawSelected === ln) || (_drawSelMulti.indexOf(ln) >= 0);
                ctx.strokeStyle = sel ? '#ff5252' : '#ffd54f';
                ctx.lineWidth = sel ? 2 : 1.4;
                ctx.setLineDash([]);
                if (ln.type === 'horizontal') {
                    const y = priceToY(ln.py, area, priceRange);
                    ctx.beginPath();
                    ctx.moveTo(area.x, y);
                    ctx.lineTo(area.x + area.w, y);
                    ctx.stroke();
                    if (sel) {
                        ctx.beginPath(); ctx.arc(area.x + area.w / 2, y, 3, 0, Math.PI * 2);
                        ctx.fillStyle = '#ff5252'; ctx.fill();
                    }
                } else {
                    const x0 = drawGlobalIdxToX(_drawAnchorGx(ln, 0), g), y0 = priceToY(ln.py0, area, priceRange);
                    const x1 = drawGlobalIdxToX(_drawAnchorGx(ln, 1), g), y1 = priceToY(ln.py1, area, priceRange);
                    ctx.beginPath();
                    ctx.moveTo(x0, y0);
                    ctx.lineTo(x1, y1);
                    ctx.stroke();
                    if (sel) {
                        ctx.fillStyle = '#ff5252';
                        ctx.beginPath(); ctx.arc(x0, y0, 3, 0, Math.PI * 2); ctx.fill();
                        ctx.beginPath(); ctx.arc(x1, y1, 3, 0, Math.PI * 2); ctx.fill();
                    }
                }
            }
            // 绘制中的草稿线（红色实线，与选中态一致）。
            // 草稿只有倾斜线一种（_drawDraft 仅在 segment 分支创建），水平线是单击即落定。
            if (_drawDraft && _drawDraft.key === _drawCurrentKey()) {
                const d = _drawDraft;
                ctx.strokeStyle = '#ff5252'; ctx.lineWidth = 2; ctx.setLineDash([]);
                ctx.beginPath();
                ctx.moveTo(drawGlobalIdxToX(d.gx0, g), priceToY(d.py0, area, priceRange));
                ctx.lineTo(drawGlobalIdxToX(d.gx1, g), priceToY(d.py1, area, priceRange));
                ctx.stroke(); ctx.setLineDash([]);
            }
            ctx.restore();
        }

        function _drawMousePos(e) {
            const rect = canvas.getBoundingClientRect();
            return { x: e.clientX - rect.left, y: e.clientY - rect.top };
        }

        function _drawHandleDown(e) {
            if (e.button !== 0 || !_drawGeom || !chartData) return false;
            const pos = _drawMousePos(e);
            const g = _drawGeom;
            // 只在主绘图区内接管手势：底部指标 chip / 右轴 / 画布外一律交回默认行为
            // （否则水平线会在区外生成一条看不见的线并落盘，还把尾巴 click 吞掉）
            if (pos.x < g.area.x || pos.x > g.area.x + g.area.w ||
                pos.y < g.area.y || pos.y > g.area.y + g.area.h) return false;
            // 「A」标注模式必须在命中判定**之前**：选它就是来放标注的，点到已有的
            // 画线/标注也照放（同花顺文字工具同语义）。放到后面会被「点中即选中」
            // 抢先吃掉，用户只能躲着已有图元点，手感是错的。
            if (_drawMode === 'annotation') {
                // 文字标注（原右键「添加标注」搬家，用户口径⑴）：点哪根 K 线就挂哪根，
                // 与右键版同一坐标口径（_annotationTargetDate = 该 K 线日期、
                // _annotationTargetY = 点的 y）⇒ 落盘结构、后端校验、
                // 「股票扫描 → 标注扫描」读的那份标注库全都不用动。
                const annDate = _klineDateAt(pos.x, g.area, g.barStep, g.subPixelOffset);
                if (annDate) {
                    _annotationTargetDate = annDate;
                    _annotationTargetY = pos.y;
                    _annotationClickTarget = null;
                    _drawMode = 'select';      // 单发范式：与水平线/倾斜线一致
                    _drawSyncToolbar();
                    render();
                    window.annotationAdd();    // 打开「添加文字标注」弹窗
                }
                return true;                   // 本手势归标注工具，不起画线也不平移
            }
            const hit = drawHitTest(pos.x, pos.y, g);
            if (hit && e.shiftKey) {
                // Shift+点击：多选开关（再点一次取消），纯选择手势 —— 不启动拖动。
                // Ctrl 不参与多选：原生「点击=区间选择 / 拖动=测量框」语义全保留。
                // 不变式：_drawSelMulti 非空 ⇒ _drawSelected 非空（Del 键只看主选中）。
                if (hit === _drawSelected) {
                    // 主选中退位：多选里最后一条升为主选中（组空则整体取消）
                    _drawSelected = _drawSelMulti.pop() || null;
                } else {
                    const i = _drawSelMulti.indexOf(hit);
                    if (i >= 0) _drawSelMulti.splice(i, 1);
                    else if (_drawSelected) _drawSelMulti.push(hit);
                    else _drawSelected = hit;   // 无主选中时 Ctrl+点击 = 升为主选中
                }
                _drawClickGuardArmed = true;
                render();
                return true;
            }
            if (hit) {
                // 普通点击命中画线（**无论它是否已在选中集里**）= 交互焦点转到画线这组
                // ⇒ 标注选中集一律让位（2026-12-10 评审 P3-1）。漏掉「已在集里」这一支
                // 时，「点已在集里的线准备整组拖动」会留下标注红框 —— 看着像标注也会跟着
                // 拖，而拖动只带画线（下面的 items 只装 selLines）。让位与否不该取决于
                // 点到的是哪一条线，那种不一致用户没法预期。
                // Shift+点击不在此列：它走上面的多选分支，「画线 + 标注一起删」的组合保留。
                _annSelKey = null; _annSelMulti = [];
                // 选中并准备整体移动：记录按下时的数据坐标与原线快照。
                // 命中的线不在选中集里 ⇒ 单选语义（清掉 Shift 多选）；已在集里
                // （含整组再按）⇒ 保留整组，拖动带着全部选中一起走。
                // 先把日期锚点兑现成当前下标 ⇒ 拖动基准 = 看得见的位置。
                if (hit !== _drawSelected && _drawSelMulti.indexOf(hit) < 0) {
                    _drawSelected = hit;
                    _drawSelMulti = [];
                }
                const selLines = [_drawSelected].concat(_drawSelMulti);
                const items = selLines.map(function(ln) {
                    _drawMaterialize(ln);
                    return { ln: ln, orig: (ln.type === 'horizontal')
                        ? { py: ln.py }
                        : { gx0: ln.gx0, py0: ln.py0, gx1: ln.gx1, py1: ln.py1,
                            t0: ln.t0, t1: ln.t1 } };
                });
                _drawDrag = {
                    ln: hit,
                    items: items,
                    g: { area: g.area, priceRange: g.priceRange, barStep: g.barStep,
                         subPixelOffset: g.subPixelOffset, globalStart: g.globalStart },
                    startGx: drawXToGlobalIdx(pos.x, g),
                    startPy: yToPrice(pos.y, g.area, g.priceRange)
                };
                _drawClickGuardArmed = true;
                render();
                return true;
            }
            // 标注进同一套选择范式（2026-12-10 用户口径⑵）。z 序是「画线在上、
            // 标注在下」（_renderChart 先 drawAnnotations 再 drawDrawings），命中
            // 优先级照 z 序走 ⇒ 只有没点到画线时才判标注。
            if (!hit) {
                const annHit = _annHitTest(pos.x, pos.y, g);
                if (annHit) {
                    const annKey = _annKeyOf(annHit);
                    if (e.shiftKey) {
                        // Shift+点击：入组/出组 toggle，语义与画线一字不差
                        //（再点一次取消；无主选中时升为主选中；均不启动拖动）
                        if (annKey === _annSelKey) {
                            _annSelKey = _annSelMulti.pop() || null;
                        } else {
                            const ai = _annSelMulti.indexOf(annKey);
                            if (ai >= 0) _annSelMulti.splice(ai, 1);
                            else if (_annSelKey) _annSelMulti.push(annKey);
                            else _annSelKey = annKey;
                        }
                    } else {
                        // 点标注 = 交互焦点转到标注这一组：画线选中集一律让位（与
                        // 「点画线清标注集」对称）。已在组里（含 Shift 组内的一员）
                        // 就整组保留 —— 按下即整组拖动，手感同画线。
                        _drawSelected = null; _drawSelMulti = [];
                        if (!_annIsSelected(annKey)) {
                            _annSelKey = annKey; _annSelMulti = [];
                        }
                        _annDrag = _annDragBegin(pos, g);   // 位移到落点才写盘
                    }
                    // 双击改文字用（原右键「修改标注」）；拖动只改位置，不动文字
                    _annotationClickTarget = annHit;
                    _drawClickGuardArmed = true;
                    render();
                    return true;
                }
            }
            if (_drawMode === 'horizontal') {
                // 水平线：单击生成（同花顺范式）。
                // 单发范式（2026-12-07 用户口径⑶）：落定即回选择模式 —— 之后点
                // 空白只取消选中（红→橙），不再连环画新线；再画须重选工具条按钮。
                const py = yToPrice(pos.y, g.area, g.priceRange);
                const ln = { id: _drawNextId++, key: _drawCurrentKey(), type: 'horizontal', py: py };
                _drawLines.push(ln);
                _drawPersist();
                _drawSelected = ln;
                _drawSelMulti = [];
                _drawMode = 'select';
                _drawSyncToolbar();
                _drawClickGuardArmed = true;
                render();
                return true;
            }
            if (_drawMode === 'segment') {
                // 线段：按住定起点，拖动定终点
                const gx = drawXToGlobalIdx(pos.x, g);
                const py = yToPrice(pos.y, g.area, g.priceRange);
                _drawDraft = { key: _drawCurrentKey(), type: 'segment',
                               gx0: gx, py0: py, gx1: gx, py1: py };
                _drawClickGuardArmed = true;
                render();
                return true;
            }
            // select 模式点空白：取消选中（红→橙）并立刻重绘（否则红框会留在
            // 画布上直到下一次渲染），然后交回默认手势（平移 / Ctrl 区间选择 /
            // Ctrl 测量 / 双窗红框）—— Ctrl 原生语义全部保留，不做任何消费。
            const hadAnnSel = !!(_annSelKey || _annSelMulti.length);
            _annSelKey = null; _annSelMulti = [];
            if (_drawSelected || _drawSelMulti.length || hadAnnSel) {
                _drawSelected = null; _drawSelMulti = []; render();
            }
            return false;
        }

        function _drawHandleMove(e) {
            if (!_annDrag && !_drawDrag && !_drawDraft) return false;
            const pos = _drawMousePos(e);
            if (_annDrag) return _annDragMove(pos);
            if (_drawDrag) {
                const d = _drawDrag, g = d.g;
                const dGx = drawXToGlobalIdx(pos.x, g) - d.startGx;
                const dPy = yToPrice(pos.y, g.area, g.priceRange) - d.startPy;
                // Shift 多选 ⇒ 整个选中集一起移动（items 为按下时的全量快照）
                for (let k = 0; k < d.items.length; k++) {
                    const ln = d.items[k].ln, o = d.items[k].orig;
                    if (ln.type === 'horizontal') {
                        ln.py = o.py + dPy;
                    } else {
                        ln.gx0 = o.gx0 + dGx; ln.gx1 = o.gx1 + dGx;
                        ln.py0 = o.py0 + dPy; ln.py1 = o.py1 + dPy;
                    }
                }
                return true;
            }
            // 草稿线：更新终点
            const g = _drawGeom;
            _drawDraft.gx1 = drawXToGlobalIdx(pos.x, g);
            _drawDraft.py1 = yToPrice(pos.y, g.area, g.priceRange);
            return true;
        }

        function _drawHandleUp(e) {
            if (!_annDrag && !_drawDrag && !_drawDraft) return false;
            _drawClickGuardArmed = true;
            if (_annDrag) {
                // 标注落定：位置没变（纯点击 / 拖回原处）就不发请求 —— 单击选中标注
                // 不该在后端写一笔。变了则整组改写（旧身份 date+text → 新身份）。
                const d = _annDrag;
                _annDrag = null;
                const moved = [];
                for (let k = 0; k < d.items.length; k++) {
                    const it = d.items[k];
                    if (it.ann.date !== it.date0 || it.ann.y_offset !== it.yRaw0) moved.push(it);
                }
                render();
                if (moved.length) _annCommitMoves(moved);
                return true;
            }
            if (_drawDrag) {
                // 拖动就地改了 gx ⇒ 按落定位置重写日期锚点，再落盘（否则下次换窗口
                // 会按旧日期跳回按下前的位置）。持久化与锚点一起更新，不留半截状态。
                // Shift 多选 ⇒ 整组一起落锚。
                const items = _drawDrag.items;
                _drawDrag = null;
                for (let k = 0; k < items.length; k++) _drawReanchor(items[k].ln);
                _drawPersist();
                render();
                return true;
            }
            const d = _drawDraft;
            _drawDraft = null;
            const g = _drawGeom;
            if (d && g) {
                const x0 = drawGlobalIdxToX(d.gx0, g), y0 = priceToY(d.py0, g.area, g.priceRange);
                const x1 = drawGlobalIdxToX(d.gx1, g), y1 = priceToY(d.py1, g.area, g.priceRange);
                if (Math.sqrt((x1 - x0) * (x1 - x0) + (y1 - y0) * (y1 - y0)) >= DRAW_MIN_PX) {
                    const ln = { id: _drawNextId++, key: d.key, type: 'segment',
                                 gx0: d.gx0, py0: d.py0, gx1: d.gx1, py1: d.py1 };
                    _drawReanchor(ln);   // 新线同时挂日期锚点，抗选点/复盘换窗口
                    _drawLines.push(ln);
                    _drawPersist();
                    _drawSelected = ln;
                    _drawSelMulti = [];
                    _drawMode = 'select';   // 单发范式（同水平线）：落定即回选择模式
                    _drawSyncToolbar();
                }
            }
            render();
            return true;
        }

        // 取消手势（移出画布 / 切模式 / 退出工具条）：拖动中的线整体回滚到按下时
        // 的快照 —— _drawHandleMove 是**就地**改写线对象，不回滚就会出现「会话内
        // 看着移了、重启回到原位」这种半截状态；回滚即本次拖动作废，故不落盘。
        function _drawCancelGesture() {
            // 标注拖动先回滚：就地改写了 (date, y_offset)，不回滚就是「会话内看着
            // 移了、重启回原位」；选中键由 date 拼成，必须跟着身份一起回滚。
            const a = _annDrag;
            if (a) {
                let selBefore = false;
                for (let k = 0; k < a.items.length; k++) {
                    if (_annIsSelected(_annKeyOf(a.items[k].ann))) { selBefore = true; break; }
                }
                for (let k = 0; k < a.items.length; k++) {
                    a.items[k].ann.date = a.items[k].date0;
                    a.items[k].ann.y_offset = a.items[k].yRaw0;
                }
                _annDrag = null;
                // 退出工具条会先清选中集再取消手势 ⇒ 这时别把红框点回来
                if (selBefore) _annRebindSel(a.items, a.primaryKey0);
            }
            const d = _drawDrag;
            if (d && d.items) {
                // Shift 多选 ⇒ 逐条回滚到按下时的快照（移动是整组的，回滚也是）
                for (let k = 0; k < d.items.length; k++) {
                    const ln = d.items[k].ln, o = d.items[k].orig;
                    if (ln.type === 'horizontal') {
                        ln.py = o.py;
                    } else {
                        ln.gx0 = o.gx0; ln.py0 = o.py0; ln.gx1 = o.gx1; ln.py1 = o.py1;
                        if (o.t0) ln.t0 = o.t0; else delete ln.t0;
                        if (o.t1) ln.t1 = o.t1; else delete ln.t1;
                    }
                }
            }
            _drawDraft = null;
            _drawDrag = null;
        }

        // ── 工具条停靠（2026-11-23 用户口径：从「K 线顶端居中」挪到右上角）──
        // 默认右沿对齐绘图区右沿（容器宽 − getChartArea() 的右侧留白），好处两条：
        //   · 不飞出可视区，也不压右侧价格轴（刻度 + 最新价标签都在那 55+22px 里）；
        //   · 该偏移只由 PADDING.right 与 rightGap 决定，**与窗口宽度无关**
        //     ⇒ 窗口 resize 后无需重算停靠。
        const DRAW_TOOLBAR_DOCK_TOP = 6;    // 没有倒计时时的上沿（与 CSS 兜底一致）
        const DRAW_TOOLBAR_DOCK_GAP = 4;    // 与「流逝时间」盒子之间的呼吸位
        // 位移 ≥ 3px 才算「拖」：单击手柄（按下即抬起）不该关掉自动停靠 ——
        // 那是拖拽的副作用，不是点击的语义（2026-11-23 评审⑴）。
        const DRAW_TOOLBAR_DRAG_MIN = 3;
        let _drawToolbarDragged = false;    // 用户**真拖**过 ⇒ 停靠让位，位置归用户
        // 实时周期（期货 30m/15m/5m/1m/15s、股票分钟级）的绘图区**右上角画着「流逝时间」**：
        // 灰底 + 红色剩余 + MM:SS 文本，全是 canvas 内容 —— DOM 元素只会盖住它，
        // 反过来盖不住。所以这里不跟它抢位置，而是**让到它左边、跟它同一行**
        // （2026-11-23 用户口径：左边画线工具、右边流逝时间，不要钻到它下面）：
        // 右沿 = 倒计时盒左沿 − GAP，竖向按两者中线对齐。
        // 盒子尺寸只取**上一帧真画出来的** _countdownBounds，不另算一套
        // （倒计时盒以后改高改矮，两边也不会脱节）。
        function _drawToolbarDock(area) {
            const bar = document.getElementById("draw-toolbar");
            if (!bar || _drawToolbarDragged) return;   // 拖过 ⇒ 位置归用户，不再自动停靠
            const host = bar.parentNode;
            const a = area || getChartArea();
            const hostW = (host && host.clientWidth) || (a.x + a.w);
            let right = Math.round(hostW - (a.x + a.w));   // 默认：贴绘图区右沿
            let top = DRAW_TOOLBAR_DOCK_TOP;               // 默认：贴顶
            const cd = _countdownBounds;
            if (cd) {
                right = Math.round(hostW - cd.x + DRAW_TOOLBAR_DOCK_GAP);
                // 竖向对齐要用工具条真实高度；隐藏时 offsetHeight = 0 ⇒ 退回贴顶，
                // 等 _drawSyncToolbar 先显示再停靠时再对齐（同帧不会绘制，不闪）。
                const barH = bar.offsetHeight;
                if (barH) top = Math.round(cd.y + (cd.h - barH) / 2);
            }
            const rightPx = right + "px", topPx = top + "px";
            // 只在变化时写：render / 每秒倒计时都会调进来，无谓赋值会平白触发重排
            if (bar.style.right !== rightPx) bar.style.right = rightPx;
            if (bar.style.top !== topPx) bar.style.top = topPx;
            if (bar.style.left !== "auto") bar.style.left = "auto";
        }

        function _drawSyncToolbar() {
            const open = !!_drawMode;
            const bar = document.getElementById("draw-toolbar");
            if (bar) {
                bar.style.display = open ? "flex" : "none";
                // 先显示再停靠：避让「流逝时间」要按工具条真实高度对齐中线，
                // 隐藏时量不到高度。JS 里不落帧 ⇒ 不会先闪在旧位置。
                _drawToolbarDock();
            }
            const btn = document.getElementById("btn-draw");
            if (btn) btn.classList.toggle("active", open);
            const ids = { select: "draw-tool-select", segment: "draw-tool-segment",
                          horizontal: "draw-tool-horizontal",
                          annotation: "draw-tool-annotation" };
            for (const m in ids) {
                const el = document.getElementById(ids[m]);
                if (el) el.classList.toggle("active", _drawMode === m);
            }
        }

        window.toggleDrawToolbar = function() {
            if (_drawMode) {
                _drawMode = null;
                _drawSelected = null;
                _drawSelMulti = [];
                _annSelKey = null; _annSelMulti = [];   // 退出工具条：标注选中集一并作废
                _drawCancelGesture();
            } else {
                _drawMode = 'select';
            }
            _drawSyncToolbar();
            render();
        };

        // 工具条只在 _drawMode 非空时可见 ⇒ 进来时必然是画线态，
        // 无需再「顺手置 select」（那一句会被下一行立刻覆盖，是死代码）。
        window.setDrawMode = function(mode) {
            _drawMode = mode;
            _drawCancelGesture();
            _drawSelMulti = [];   // 换工具 = 离开选择语境，Shift 多选集作废
            _annSelKey = null; _annSelMulti = [];   // 标注选中集同理
            _drawSyncToolbar();
            render();
        };

        // 删除选中集：画线 + 标注（2026-12-10 用户口径⑵ —— 标注与水平线/倾斜线
        // 同一个删除范式：主选中 + Shift 多选，一次删整组；Del 键同源）。
        function deleteSelectedDraw() {
            // 跨图残留选中：切标的/换周期后主选中/Shift 多选可能仍指向别的图
            // ⇒ 先统一作废，绝不删画面外那条看不见的线（删了也没有任何反馈）
            _drawPruneSelection();
            const victims = _drawSelected ? [_drawSelected].concat(_drawSelMulti) : [];
            // 标注同理：键还在、对象已不在（已删 / 换图 / 换周期）就不算选中
            const annKeys = _annPruneSelection();
            if (!victims.length && !annKeys.length) return;
            let removed = 0;
            for (let i = 0; i < victims.length; i++) {
                const idx = _drawLines.indexOf(victims[i]);
                if (idx >= 0) { _drawLines.splice(idx, 1); removed++; }
            }
            _drawSelected = null;
            _drawSelMulti = [];
            _annSelKey = null;
            _annSelMulti = [];
            if (removed) _drawPersist();
            if (annKeys.length) _deleteAnnotations(annKeys);   // 标注走后端删除
            render();
        }
        window.deleteSelectedDraw = deleteSelectedDraw;

        // 清空当前页面（code+freq）全部图元：水平线 / 倾斜线 / 文字标注一次清完。
        //   2026-12-10 用户口径：「清空」是唯一入口，不再单独设「清空标注」——
        //   画线是本页自有图元、标注在服务端（delete_all 一次请求），两者同一颗按钮收口。
        //   本函数只做操作、不弹框：确认框在 UI 层 clearAllDrawsConfirm（行为测试直测本函数）。
        function clearAllDraws() {
            const key = _drawCurrentKey();
            const before = _drawLines.length;
            _drawLines = _drawLines.filter(function(l) { return l.key !== key; });
            if (_drawLines.length !== before) _drawPersist();   // 没删到线就不写盘
            _drawSelected = null;
            _drawSelMulti = [];
            _drawCancelGesture();
            _deleteAllAnnotations();    // 标注侧：空集时内部直接返回，不发请求
            render();
        }
        window.clearAllDraws = clearAllDraws;

        // 「清空」按钮的 UI 层：有东西才弹确认（空图点了不弹、不闪），确认后调核心。
        //   文案点明「画线与标注」—— 一颗按钮管两类图元，别让人以为只清线。
        function clearAllDrawsConfirm() {
            const key = _drawCurrentKey();
            const hasLines = _drawLines.some(function(l) { return l.key === key; });
            const hasAnn = !!(annotations && annotations.length);
            if (!hasLines && !hasAnn) return;
            showConfirm("确定清空当前页面全部画线与文字标注吗？此操作不可撤销。")
            .then(function(ok) { if (ok) clearAllDraws(); });
        }
        window.clearAllDrawsConfirm = clearAllDrawsConfirm;

        // ── 工具条拖拽（同花顺式：按住左端「画线」标题移动整条工具条）──
        // 纯几何：给定按下点/当前点/起始 left/top，算钳制后的新 left/top。
        // 容器右下边界留 0 内边距，保证工具条不被拖出可视区。
        function _drawToolbarPos(sx, sy, mx, my, cx, cy, cw, ch, bw, bh) {
            const nx = sx + (cx - mx), ny = sy + (cy - my);
            return {
                x: Math.max(0, Math.min(nx, Math.max(0, cw - bw))),
                y: Math.max(0, Math.min(ny, Math.max(0, ch - bh)))
            };
        }
        // 起手后要不要把「位置归用户」兑现：只看位移是否越过阈值。
        // 纯判定、无副作用，便于护栏直测「单击 vs 真拖」这条分界。
        function _drawToolbarDragArmed(d, cx, cy) {
            return !!d && !d.live &&
                (Math.abs(cx - d.mx) >= DRAW_TOOLBAR_DRAG_MIN ||
                 Math.abs(cy - d.my) >= DRAW_TOOLBAR_DRAG_MIN);
        }
        // 事件绑定放在独立函数里（定义后立即调用）：不触碰 canvas 的 onMouseDown/Move/Up/Leave，
        // 这样 measure_gesture Tests 抽取那四个函数时无需新增符号桩；
        // 写成具名函数而非 IIFE，是为了护栏能抽取它、用 DOM 桩直测两种起手路径。
        function _drawBindToolbarDrag() {
            const bar = document.getElementById("draw-toolbar");
            const handle = document.getElementById("draw-toolbar-handle");
            const container = document.getElementById("chart-container");
            if (!bar || !handle || !container) return;
            handle.addEventListener("mousedown", function(e) {
                e.preventDefault(); e.stopPropagation();
                const br = bar.getBoundingClientRect();
                const cr = container.getBoundingClientRect();
                // 这里只记起手点：**不写样式、不置 _drawToolbarDragged**。
                // 单击手柄（按下即抬起）不等于「拖过」，不该把自动停靠永久关掉；
                // 真拖起来的那一帧才固化成 left/top 并清 right（见下面 mousemove）。
                _drawToolbarDrag = { sx: br.left - cr.left, sy: br.top - cr.top,
                                     mx: e.clientX, my: e.clientY,
                                     w: br.width, h: br.height, live: false };
            });
            document.addEventListener("mousemove", function(e) {
                const d = _drawToolbarDrag;
                if (!d) return;
                if (!d.live) {
                    if (!_drawToolbarDragArmed(d, e.clientX, e.clientY)) return;  // 阈值内抖动不接管
                    d.live = true;
                    _drawToolbarDragged = true;     // 位置自此归用户，_drawToolbarDock 不再插手
                    // 停靠态是 right 定位 ⇒ 固化成 left/top 之后必须清掉 right：
                    // abs 元素 width:auto 时 left+right 同时生效会被拉成整行宽。
                    // 固化的意义不变：把按下那一刻的视觉位置原样接管，拖动不跳。
                    bar.style.left = d.sx + "px";
                    bar.style.top = d.sy + "px";
                    bar.style.right = "auto";
                }
                const p = _drawToolbarPos(d.sx, d.sy, d.mx, d.my, e.clientX, e.clientY,
                                          container.clientWidth, container.clientHeight,
                                          d.w, d.h);
                bar.style.left = p.x + "px";
                bar.style.top = p.y + "px";
            });
            // 松手必须复位：只监听 document.mouseup 时，在窗口外松手 / 切走标签页
            // 就再也收不到 ⇒ _drawToolbarDrag 一直挂着，之后不按键移动鼠标也在拖。
            const endDrag = function() { _drawToolbarDrag = null; };
            document.addEventListener("mouseup", endDrag);
            window.addEventListener("blur", endDrag);
            document.addEventListener("mouseleave", endDrag);
        }
        _drawBindToolbarDrag();


        // 辅助：根据chartData中的saved_selection_date恢复「取消选点」菜单项状态
        // （复盘态已放开：meta 恒回显 CSV 真值，复盘态选点后菜单点亮；
        //   取消 = 改L回方式A左边界，R保持复盘点——请求带 end_date。
        //   三期双窗：meta 双字段（上窗 saved_selection_date / 下窗
        //   sub_saved_selection_date），任一窗有选点即亮，点击清焦点窗列）
        function updateRestartBtn() {
            var hasPoint = chartData && chartData.meta &&
                (chartData.meta.saved_selection_date || chartData.meta.sub_saved_selection_date);
            _restartEnabled = hasPoint;
        }

        function updateDualBtn() {
            // 双窗中始终可点（用于退出），仅在非双窗时按入口规则约束
            if (isDualWindow) {
                document.getElementById("btn-dual").disabled = false;
                return;
            }
            const isFutures = chartData && chartData.meta && chartData.meta.market === 'futures';
            if (isFutures) {
                // 期货：30m/5m/1m 可双窗口；15m 与股票同口径不得单窗进双窗（2026-11-23 裁决），
                // 15s 无下窗亦不可。注意 5m 保留——它有 1m 下窗，"最小周期"规则不适用。
                document.getElementById("btn-dual").disabled =
                    (currentFreq === '15m' || currentFreq === '15s');
            } else {
                // 股票：w/d/30m 可双窗口；15m/5m 不可（15m/5m 不单独作为主窗切双窗）
                document.getElementById("btn-dual").disabled = (currentFreq === '15m' || currentFreq === '5m');
            }
        }

        // ============================================================
        // 重启：清除选点，按冷启动重新加载
        // ============================================================
        window.cancelSelectedPoint = function() {
            document.getElementById("annotation-menu").classList.remove("show");
            if (!chartData || !chartData.meta) return;
            // 双窗取消选点（三期/四期独立选点）：清焦点窗周期列（对齐单窗语义）；
            // 复盘态全放开（重载后端按 CSV 恢复各窗 L，焦点列已清=方式A）
            const isFutures = chartData.meta.market === 'futures';
            const code = chartData.meta.symbol;
            // 焦点窗周期：双窗下窗焦点=下窗周期，其余=上窗周期（只用于清列）
            const freq = (isDualWindow && activeDualWindow === 'sub' && dualSubFreq) ? dualSubFreq : currentFreq;
            // 重载周期：双窗恒用上窗周期——清列与重载是两个动作，重载若按焦点窗
            // 周期（下窗周期）请求，analyze 会返回下窗单窗快照、currentFreq 被改写
            // 成下窗周期，双窗整体降一级（getDualSubFreq(下窗周期) 无配对可取）。
            const _loadFreq = isDualWindow ? currentFreq : freq;
            document.getElementById("loading").classList.remove("hidden");
            document.querySelector(".loading-text").textContent = "正在重置...";

            // 期货：清除选点 + 冷启动重连SSE（无start_time）
            const _seq = _bumpChartActionSeq(); // [N1] 捕获本次操作序号（期货/股票两分支共用）
            if (isFutures) {
                // 引擎运行中拦截：取消选点清 CSV，影响引擎下次重连的行情窗口（四类拦截之一）
                if (autoOrderRunning && isFuturesMode()) {
                    showAlert('交易引擎运行中，请先关闭，再取消选点');
                    return;
                }
                fetch("/api/futures/" + encodeURIComponent(code) + "/delete/point?freq=" + freq, { method: "DELETE" })  // 四期：双窗下 freq=焦点窗周期
                    .then(resp => resp.json())
                    .then(() => {
                        if (_isChartActionStale(_seq)) return; // [N1] 过期重置不得重连SSE（会掐断新操作的实时流）
                        // 不隐藏loading，交给connectRealtimeInit的init事件来隐藏
                        // 如果提前隐藏loading，会导致SSE重连失败时没有任何加载反馈
                        document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                        // 复盘态取消选点：保持复盘态（无选点窗口 [复盘点-N, 复盘点]）；
                        // 实时态：冷启动重连（原语义）
                        // 复盘点取上窗末根（chartData 恒为上窗数据）：按下窗周期
                        // 换算会把上窗日期截断成错粒度。
                        const replayEnd3 = (chartData.meta.is_replay && chartData.klines && chartData.klines.length > 0)
                            ? inputDateToApi(klineDateToInput(chartData.klines[chartData.klines.length - 1].date, _loadFreq), _loadFreq)
                            : null;
                        // 双窗：重连双窗 SSE（主窗周期 + 下窗周期），焦点列已清由后端
                        // 从 CSV 恢复；按焦点窗周期重连会把双窗降成下窗单窗。
                        if (isDualWindow && dualSubFreq) {
                            connectRealtimeDual(code, _loadFreq, dualSubFreq, replayEnd3);
                        } else {
                            connectRealtimeInit(code, _loadFreq, null, replayEnd3);
                        }
                    })
                    .catch(err => {
                        if (_isChartActionStale(_seq)) return; // [N1] 过期请求的失败不得弹窗打断新状态
                        document.getElementById("loading").classList.add("hidden");
                        document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                        showAlert("重置失败: " + err.message);
                    });
                return;
            }

            // 股票：清除选点 + 冷启动HTTP（复盘态：带 end_date 保持复盘态，R=复盘点不变）
            // Step 1: 调用后端清除CSV中该周期选点
            // （_seq 已在期货分支前声明，两分支共用）
            fetch("/api/stocks/" + encodeURIComponent(code) + "/delete/point?freq=" + freq, { method: "DELETE" })
                .then(resp => resp.json())
                .then(() => {
                    // Step 2: 冷启动重新加载（P2：股票双窗也显式透传 sub_freq）
                    const replayEndQuery = (chartData.meta.is_replay && chartData.klines && chartData.klines.length > 0)
                        ? "&end_date=" + encodeURIComponent(inputDateToApi(klineDateToInput(chartData.klines[chartData.klines.length - 1].date, _loadFreq), _loadFreq))
                        : "";
                    return fetch("/api/stocks/" + encodeURIComponent(code) + "/analyze?freq=" + _loadFreq + replayEndQuery + (isDualWindow && getDualSubFreq(_loadFreq) ? "&dual=1" : "") + (isDualWindow && dualSubFreq && freqLevel(_loadFreq) > freqLevel(dualSubFreq) ? "&sub_freq=" + dualSubFreq : ""));
                })
                .then(resp => {
                    if (!resp.ok) return resp.json().then(e => { throw new Error(e.error || "重置失败"); });
                    return resp.json();
                })
                .then(data => {
                    if (_isChartActionStale(_seq)) return; // [N1] 丢弃过期响应
                    // 全文替换 chartData
                    chartData = data;
                    if (chartData.meta.freq === "5分钟") {
                        currentFreq = "5m";
                    } else if (chartData.meta.freq === "30分钟") {
                        currentFreq = "30m";
                    } else if (chartData.meta.freq === "15分钟") {
                        currentFreq = "15m";
                    } else if (chartData.meta.freq === "周线") {
                        currentFreq = "w";
                    } else {
                        currentFreq = "d";
                    }
                    updateDateInputType();
                    document.getElementById("btn-d").classList.toggle("active", currentFreq === "d");
                    document.getElementById("btn-w").classList.toggle("active", currentFreq === "w");
                    document.getElementById("btn-30m").classList.toggle("active", currentFreq === "30m");
                    document.getElementById("btn-15m").classList.toggle("active", currentFreq === "15m");
                    document.getElementById("btn-5m").classList.toggle("active", currentFreq === "5m");
                    viewCount = VIEW_COUNT;
                    viewOffset = Math.max(0, chartData.klines.length - viewCount);
                    if (chartData.klines.length < viewCount) {
                        viewOffset = 0;
                    }
                    document.getElementById("stock-name").textContent = chartData.meta.name;
                    document.getElementById("stock-code").textContent = chartData.meta.symbol;
                    document.title = "缠论分析 - " + chartData.meta.name;
                    const lastDate = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
                    document.getElementById("goto-date-input").value = lastDate;
                    updateWeekday();
                    document.getElementById("loading").classList.add("hidden");
                    document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                    resizeCanvas();
                    render();
                    generateStats();
                    updateRestartBtn();
                    updateDualBtn();
                    // 双窗口模式：从 data.sub 恢复子级别数据
                    // （三期：下窗有选点时全量显示——sub.meta.saved_selection_date）
                    if (isDualWindow && data.sub) {
                        dualSubData = data.sub;
                        dualSubViewCount = (dualSubData.meta && dualSubData.meta.saved_selection_date)
                            ? dualSubData.klines.length : VIEW_COUNT;
                        dualSubViewOffset = Math.max(0, dualSubData.klines.length - dualSubViewCount);
                        if (dualSubData.klines.length < dualSubViewCount) {
                            dualSubViewOffset = 0;
                        }
                    }
                })
                .catch(err => {
                    if (_isChartActionStale(_seq)) return; // [N1] 过期请求的失败不得弹窗打断新状态
                    document.getElementById("loading").classList.add("hidden");
                    document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                    showAlert("重置失败: " + err.message);
                });
        };




// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] NavToolbar —— 导航工具栏组件（频率切换 / 日期跳转 / 坐标系统）

// ══════════════════════════════════════════════════════════════════

        // 坐标系切换（设置抽屉内 radio 触发）
        window.onCoordSystemChange = function(el) {
            if (el.value === 'log') {
                _logScale = true;
            } else {
                _logScale = false;
            }
            saveOverlaySettings();
            render();
        };

        window.initCoordSystemRadio = function() {
            var radios = document.getElementsByName('coord-system');
            for (var i = 0; i < radios.length; i++) {
                radios[i].checked = (_logScale && radios[i].value === 'log') || (!_logScale && radios[i].value === 'linear');
            }
        };

        function isIntradayFreq(freq) { return INTRADAY_FREQS_JS.indexOf(freq) >= 0; }

        // K线日期 → 输入框格式
        // K线日期: "2026/07/02" / "2026/07/02 10:35" / "2026/07/02 10:35:00"
        // date: "2026-07-02"  /  datetime-local: "2026-07-02T10:35"
        function klineDateToInput(klineDate, freq) {
            if (!klineDate) return "";
            var d = klineDate.replace(/\//g, "-");
            if (isIntradayFreq(freq)) {
                var dt = d.slice(0, 19);       // "YYYY-MM-DD HH:MM:SS"（15秒含秒，分钟级不越界）
                return dt.replace(" ", "T");
            }
            return d.slice(0, 10);
        }

        // 输入框值 → 后端API格式
        // date: "2026-07-02" / datetime-local: "2026-07-02T10:35"
        // API: "2026-07-02" / "2026-07-02 10:35"
        function inputDateToApi(inputVal, freq) {
            if (!inputVal) return "";
            if (isIntradayFreq(freq)) return inputVal.replace("T", " ").replace(/-/g, "/");
            return inputVal.slice(0, 10).replace(/-/g, "/");
        }

        // 切换输入框 type 属性（date ↔ datetime-local）
        function updateDateInputType() {
            var input = document.getElementById("goto-date-input");
            var weekday = document.getElementById("date-weekday");
            var isIntra = isIntradayFreq(currentFreq);
            var oldVal = input.value;
            if (isIntra) {
                input.type = "datetime-local";
                input.step = (currentFreq === "15s") ? "15" : "60";
                // 股票：限定盘中时间 09:00-15:59；期货：全天
                var isStock = chartData && chartData.meta && chartData.meta.symbol && !isFuturesCode(chartData.meta.symbol);
                if (isStock) {
                    input.min = "1990-01-01T09:00";
                    input.max = "2099-12-31T15:59";
                } else {
                    input.min = "1990-01-01T00:00";
                    input.max = "2099-12-31T23:59";
                }
                if (currentFreq === "15s") {
                    input.style.width = "190px";
                    if (weekday) weekday.style.right = "28px";
                } else {
                    input.style.width = "170px";
                    if (weekday) weekday.style.right = "28px";
                }
                if (oldVal && oldVal.indexOf("T") < 0) oldVal = oldVal + "T09:30";
            } else {
                input.type = "date";
                input.step = "1";
                input.min = "1990-01-01";
                input.max = "2099-12-31";
                input.style.width = "130px";
                if (oldVal && oldVal.indexOf("T") >= 0) oldVal = oldVal.slice(0, 10);
                if (weekday) weekday.style.right = "28px";
            }
            input.value = oldVal;
            // datetime-local：picker 打开时记录原始值
            if (isIntra) {
                input.onfocus = function() {
                    var v = input.value;
                    if (!v) return;
                    _datePickerInteracted = false;
                    _datePickerInputCount = 0;
                    _dateFocusOriginal = v;
                };
            } else {
                input.onfocus = null;
            }
        }

        // 请求被拒（init 错误帧）时把日历回落到「图上末根」：成功路径恒会把输入框
        // 改写成末根，失败路径不改 ⇒ 输入框停在用户请求值，与图上（**仍旧数据**）不一致。
        // 2026-10-21 现场：已交割合约点「今天」→ 日历 2026-10-21、图上仍是旧复盘点，
        // 用户只看到「日历和合约对不上」，看不出请求其实没生效。
        function _restoreDateInputToChart() {
            if (!chartData || !chartData.klines || chartData.klines.length === 0) return;
            const inp = document.getElementById("goto-date-input");
            if (!inp) return;
            inp.value = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
            if (typeof updateWeekday === "function") updateWeekday();
        }

        // 周期级别：数值越大级别越高（w=7 > d=6 > 30m=5 > 15m=4 > 5m=3 > 1m=2 > 15s=1）
        // 用于双窗口校验：下窗周期级别必须严格小于上窗周期级别
        function freqLevel(freq) {
            const levels = {'w': 7, 'd': 6, '30m': 5, '15m': 4, '5m': 3, '1m': 2, '15s': 1};
            return levels[freq] || 0;
        }

        // 周期中文标签（用于弹窗提示）
        function freqLabel(freq) {
            const labels = {'w': '周线', 'd': '日线', '30m': '30分钟', '15m': '15分钟', '5m': '5分钟', '1m': '1分钟', '15s': '15秒'};
            return labels[freq] || freq;
        }

        // ══════════════════════════════════════════════════════════════════
        // 顶栏三个数据按钮的可用性 —— 唯一写入点（2026-11-21 用户口径）
        //   ⑴ 期货页：「两融余额」「盘后量能」「股票扫描」一律灰化；
        //   ⑵ 股票页且周期为日K：前两个才可用，其它周期灰化；
        //   ⑶ 股票页：「股票扫描」恒可用，与周期无关。
        // 判据只认「是否期货 + 当前周期」，**不认标的**：两个面板取的是全市场
        // 日频聚合序列（只吃视口日期区间），个股 / 指数 / ETF 一视同仁。别把这里
        // 改成 amoIsAvailable() —— 那个带着 symbol === 'sh000001'，只服务底部槽位
        // 的「量能/两融 类MACD」叠加指标，二者互不影响。
        // 调用点：updateFreqButtonStates()（换图 / 换周期 / 双窗切换都会过）与
        // _setScanRunning()（扫描结束收口）。面板在自己的按钮变不可用时立即关闭，
        // 免得停在上一张图的视口区间。
        // ══════════════════════════════════════════════════════════════════
        function dataBtnAvailability(isFutures) {
            var fut = (typeof isFutures === "boolean") ? isFutures : isFuturesMode();
            var stock = !!(chartData && chartData.meta) && !fut;
            // PE/PB Band 对个股（A 股 / 港股）与 A 股指数都可用（v1.6 起不再按
            // is_index 灰化，v1.7 起放开港股个股）：三条取数链见下面第二段。
            // 判据是后端下发的 meta.is_index / meta.market（页面级 SSOT =
            // App.AppUtils.is_index），前端不复制判定规则。返回体的 pb_available
            // 当前前端**不读**（PB 置灰只认 meta.is_index），注释别写反。
            // 与 panels 的差别：本按钮**不要求日K** —— 数据本身是固定窗口
            // （10Y 日频）的估值序列，跟当前看的是哪根周期无关。
            var isIndex = !!(chartData && chartData.meta && chartData.meta.is_index);
            var market = (chartData && chartData.meta && chartData.meta.market) || "";
            // PE/PB Band 从 v1.6 起**不再按 is_index 灰化**：中证/上证/北证50 族指数
            // 有官方 PE 日频（后端走中证官网），只有深证系/国证系/板块指数没有源。
            // 那是「族群级」判定，SSOT 在 App.AppPEPB._index_pe_source —— 前端**不复制**，
            // 由后端给族级拒绝文案，面板里显示。
            // 港股从 v1.7 起**个股也开**（后端走 7615 F10 港股 band 入口，一票一次
            // 请求、10Y 日频）；仍灰的只有港股**指数**（恒生系没有日频估值源，
            // 后端 `call_pepb` 也直接拒绝）。判据只组合 meta 的两个字段，不认代码段。
            // 与 panels 的差别仍然成立：本按钮**不要求日K**（数据是固定窗口的日频
            // 估值序列，跟当前看的是哪根 K 线周期无关）。
            return { scan: stock, panels: stock && currentFreq === "d",
                     pepb: stock && !(market === "hk" && isIndex), is_index: isIndex,
                     futures: fut };
        }

        function syncDataBtnState(isFutures) {
            var av = dataBtnAvailability(isFutures);
            // 标题文案要按市场分叉（港股 / A 股 / 指数三套措辞），这里单取一次；
            // 可用性判据仍在 dataBtnAvailability 里，别把两处合成一份。
            var market = (chartData && chartData.meta && chartData.meta.market) || "";
            // 期货页只保留可用的三颗（盘中量能 / 画线 / 统计）：其余六颗
            // （盘后量能 / 两融余额 / 成长/价值 / ETF份额 / PE/PB BAND / 股票扫描）直接隐藏，
            // 不占顶栏宽度（窄屏少 6 颗按钮宽度，避免出横向滚动条）。
            // 股票页（含非日K灰化态）照旧显示，只按可用性灰化。
            var hideOnFutures = !!av.futures;
            var scan = document.getElementById("btn-scan");
            if (scan) {
                // 扫描进行中（含「正在中断」）由扫描流程自己管这个按钮，此处不抢
                if (!_scanRunning) scan.disabled = !av.scan;
                // title 跟着**此刻可否点击**走，不能只看 av.scan：扫描中切到期货页时
                // 按钮是活的（点击 = 中断），再写「仅股票页面可用」就与按钮亮着的事实
                // 自相矛盾。保留「扫描股票买卖点」前缀，其余 UI 文案一律挂在括号里。
                scan.title = _scanRunning ? "扫描股票买卖点（正在扫描，点击中断）"
                    : (av.scan ? "扫描股票买卖点" : "扫描股票买卖点（仅股票页面可用）");
                // 期货页隐藏灰化的扫描键；扫描进行中例外（它是唯一的中断入口）。
                scan.style.display = (hideOnFutures && !_scanRunning) ? "none" : "";
            }
            var amo = document.getElementById("btn-amo");
            if (amo) {
                amo.disabled = !av.panels;
                amo.title = av.panels ? "盘后量能" : "盘后量能（仅股票日K可用）";
                amo.style.display = hideOnFutures ? "none" : "";
            }
            var margin = document.getElementById("btn-margin");
            if (margin) {
                margin.disabled = !av.panels;
                margin.title = av.panels ? "两融余额（全A股沪深北三市）"
                                         : "两融余额（仅股票日K可用）";
                margin.style.display = hideOnFutures ? "none" : "";
            }
            // 「成长/价值」与 ETF份额 / 两融余额同口径：只认「是否期货 + 当前周期」，
            // 不认标的（面板是全历史日频比值，与当前 K 线视口 / 标的是否指数无关）。
            var growthValue = document.getElementById("btn-growth-value");
            if (growthValue) {
                growthValue.disabled = !av.panels;
                growthValue.title = av.panels ? "成长/价值（创业板指/科创50 ÷ 中证红利 比值）"
                                              : "成长/价值（仅股票日K可用）";
                growthValue.style.display = hideOnFutures ? "none" : "";
            }
            // 「股债收益差」与成长/价值 / ETF份额同口径：只认「是否期货 + 当前周期」，
            // 不认标的（面板是沪深300 2012-09 起月频序列，与当前 K 线视口 / 标的无关）。
            var equityBond = document.getElementById("btn-equity-bond");
            if (equityBond) {
                equityBond.disabled = !av.panels;
                equityBond.title = av.panels ? "股债收益差（沪深300 PE(TTM)倒数 − 10年国债 · 2012-09 起月频）"
                                             : "股债收益差（仅股票日K可用）";
                equityBond.style.display = hideOnFutures ? "none" : "";
            }
            // 「ETF份额」与盘后量能 / 两融余额同口径：只认「是否期货 + 当前周期」，
            // 不认标的（面板默认展示 510300 沪深300 的 5 年日频流通份额）。
            var etfShare = document.getElementById("btn-etf-share");
            if (etfShare) {
                etfShare.disabled = !av.panels;
                etfShare.title = av.panels ? "ETF份额（宽基ETF 近5年日频流通份额）"
                                           : "ETF份额（仅股票日K可用）";
                etfShare.style.display = hideOnFutures ? "none" : "";
            }
            // 「PE/PB BAND」的可用性：个股（A 股 / 港股）与 A 股指数都开（数据是
            // 日频估值序列，面板内可选 5Y / 10Y，默认 10Y，与当前 K 线周期无关）；
            // 港股指数灰化（恒生系没有任何日频估值源）。指数族群的差异（深证/国证/
            // 板块无源、指数无 PB）由后端给明确文案 + 面板内 PB 签置灰，前端不推一遍规则。
            var pepb = document.getElementById("btn-pepb");
            if (pepb) {
                pepb.disabled = !av.pepb;
                pepb.title = av.pepb
                    ? (av.is_index ? "PE/PB Band（指数 · 日频，中证/上证/北证50 与 881 行业指数有官方 PE；881 映射到申万行业指数的另有官方 PB）"
                                   : (market === "hk"
                                      ? "PE/PB Band（港股 · 日频，窗口 5Y / 10Y 可切，默认 10Y）"
                                      : "PE/PB Band（个股 · 日频，窗口 5Y / 10Y 可切，默认 10Y）"))
                    : (market === "hk"
                       ? "PE/PB Band（港股指数没有日频估值源，暂不支持）"
                       : "PE/PB Band（期货页 / 无图表时不可用）");
                pepb.style.display = hideOnFutures ? "none" : "";
            }
            // 不可用即关面板：否则切到指数 / 期货后，面板会留着上一只个股的曲线
            if (!av.pepb && typeof closePepbPanel === "function") closePepbPanel();
            if (!av.panels) {
                // 灰化即关面板：否则面板会停在上一张图 / 上一个周期的视口区间
                if (typeof closeAmoPanel === "function") closeAmoPanel();
                if (typeof closeMarginPanel === "function") closeMarginPanel();
                if (typeof closeEtfSharePanel === "function") closeEtfSharePanel();
                if (typeof closeGrowthValuePanel === "function") closeGrowthValuePanel();
                if (typeof closeEquityBondPanel === "function") closeEquityBondPanel();
            }
        }

        // 根据市场类型更新频率按钮的启用/禁用状态
        function updateFreqButtonStates(isFutures) {
            // 按市场折叠按钮（腾出顶部空间，用户要求）：
            //   股票: 周K/日K/30分/15分/5分；期货: 30分/15分/5分/1分/15秒
            //   15m 起两市场共享（期货 2026-11-23 开放），故不再按市场折叠
            const SHOW = {'w': !isFutures, 'd': !isFutures, '30m': true,
                          '15m': true, '5m': true, '1m': isFutures,
                          '15s': isFutures};
            for (const f in SHOW) {
                const el = document.getElementById('btn-' + f);
                if (el) el.style.display = SHOW[f] ? '' : 'none';
            }
            // 股票禁用 1m/15s，期货禁用 d/w
            document.getElementById('btn-d').disabled = isFutures;
            document.getElementById('btn-w').disabled = isFutures;
            document.getElementById('btn-1m').disabled = !isFutures;
            document.getElementById('btn-15s').disabled = !isFutures;
            // 共享周期：30m 始终启用
            document.getElementById('btn-30m').disabled = false;
            // 15m：两市场共享（单窗两市场都可用；双窗下按焦点/配对开合，见下）
            document.getElementById('btn-15m').disabled = false;
            // 双窗口下按焦点窗口开合 —— 两市场同构，只有配对空间表不同：
            //   下窗焦点：仅启用当前上窗配对空间内的周期（w 永不可作下窗）
            //   上窗焦点：禁用该市场的最小周期（无下窗可选）
            // 期货 5m 不在此列：它有 1m 下窗，"禁最小周期"的规则不适用（股票 5m 才是最小）
            if (isDualWindow) {
                const _pairs = isFutures ? FUTURES_DUAL_PAIRS_JS : STOCKS_DUAL_PAIRS_JS;
                if (activeDualWindow === 'sub') {
                    const subs = _pairs[currentFreq] || [];
                    document.getElementById('btn-w').disabled = true;
                    document.getElementById('btn-d').disabled = subs.indexOf('d') < 0;
                    document.getElementById('btn-30m').disabled = subs.indexOf('30m') < 0;
                    document.getElementById('btn-15m').disabled = subs.indexOf('15m') < 0;
                    document.getElementById('btn-5m').disabled = subs.indexOf('5m') < 0;
                    document.getElementById('btn-1m').disabled = (!isFutures) || subs.indexOf('1m') < 0;
                    document.getElementById('btn-15s').disabled = (!isFutures) || subs.indexOf('15s') < 0;
                } else if (isFutures) {
                    document.getElementById('btn-15s').disabled = true;   // 期货最小周期，无下窗
                } else {
                    document.getElementById('btn-5m').disabled = true;    // 股票最小周期，无下窗
                }
            } else {
                document.getElementById('btn-5m').disabled = false;
            }
            // 同步 active 状态：双窗口下根据焦点窗口决定高亮
            document.querySelectorAll('.freq-btn').forEach(b => b.classList.remove('active'));
            const highlightFreq = (isDualWindow && activeDualWindow === 'sub') ? dualSubFreq : currentFreq;
            const activeBtn = document.getElementById('btn-' + highlightFreq);
            if (activeBtn) activeBtn.classList.add('active');
            // 顶栏三个数据按钮的可用性（含「变不可用即关面板」）统一在这里收口
            syncDataBtnState(isFutures);
        }

        window.switchFreq = function(freq) {
            if (!chartData) return;
            // 交易引擎运行中禁止切换周期（仅期货页）：运行中的引擎绑定旧周期的 SSE 流，
            // 直接切换会与引擎状态错配，须先关闭自动下单。
            // 交易引擎是期货域功能，股票页切周期与引擎无关，不受此限制。
            if (autoOrderRunning && isFuturesMode()) {
                showAlert('交易引擎运行中，请先关闭，再切周期');
                return;
            }
            const isFutures = chartData && chartData.meta && chartData.meta.market === 'futures';
            // 期货双窗口下窗焦点：独立切换下窗周期，不联动上窗
            if (isDualWindow && activeDualWindow === 'sub' && isFutures) {
                if (dualSubFreq === freq) return;
                // 校验：下窗周期须在上窗的配对空间内（显式表，与后端 _FUTURES_DUAL_PAIRS 同源）
                if (!isValidFuturesDualPair(currentFreq, freq)) {
                    const subs = (FUTURES_DUAL_PAIRS_JS[currentFreq] || []).map(freqLabel).join("、");
                    showAlert("下窗周期配对无效: " + freqLabel(currentFreq) + "+" + freqLabel(freq)
                        + (subs ? "（" + freqLabel(currentFreq) + " 可选 " + subs + "）" : "（当前上窗无下窗可选）"));
                    return;
                }
                // 切换周期时取消区间选择
                if (_rangeSelect.mode === 'SELECTED_A') {
                    _rangeSelect = { mode: 'IDLE', startIdx: null, startFreq: null, startSymbol: null };
                }
                dualSubFreq = freq;
                updateDateInputType();
                updateDualBtn();
                updateFreqButtonStates(isFutures);
                const code = document.getElementById("stock-code-input").value.trim() || chartData.meta.symbol;
                if (code) {
                    document.getElementById("loading").classList.remove("hidden");
                    disconnectRealtime();
                    connectRealtimeDual(code, currentFreq, freq);
                }
                return;
            }
            // 股票双窗口下窗焦点：独立切换下窗周期（配对放宽），不联动上窗
            // （与期货同交互；重走 analyze 双窗接口，响应 data.sub 即新下窗数据）
            if (isDualWindow && activeDualWindow === 'sub' && !isFutures) {
                if (dualSubFreq === freq) return;
                // 校验：新下窗周期须在当前上窗的配对空间内（P2：3对 → 6对）
                if (!isValidStockDualPair(currentFreq, freq)) {
                    const subs = (STOCKS_DUAL_PAIRS_JS[currentFreq] || []).map(freqLabel).join("、");
                    showAlert("下窗周期配对无效: " + freqLabel(currentFreq) + "+" + freqLabel(freq)
                        + (subs ? "（" + freqLabel(currentFreq) + " 可选 " + subs + "）" : "（当前上窗无下窗可选）"));
                    return;
                }
                // 切换周期时取消区间选择
                if (_rangeSelect.mode === 'SELECTED_A') {
                    _rangeSelect = { mode: 'IDLE', startIdx: null, startFreq: null, startSymbol: null };
                }
                dualSubFreq = freq;
                updateDateInputType();
                updateDualBtn();
                updateFreqButtonStates(isFutures);
                const code2 = document.getElementById("stock-code-input").value.trim() || chartData.meta.symbol;
                if (code2) {
                    document.getElementById("loading").classList.remove("hidden");
                    const _seq = _bumpChartActionSeq(); // [N1] 捕获本次操作序号
                    fetch("/api/stocks/" + encodeURIComponent(code2) + "/analyze?freq=" + currentFreq
                        + "&dual=1&sub_freq=" + dualSubFreq)
                        .then(resp => {
                            if (!resp.ok) return resp.json().then(e => { throw new Error(e.error || "查询失败"); });
                            return resp.json();
                        })
                        .then(data => {
                            if (_isChartActionStale(_seq)) return; // [N1] 丢弃过期响应
                            chartData = data;
                            updateRestartBtn();
                            updateDualBtn();
                            if (data.sub) {
                                dualSubData = data.sub;
                                dualSubViewCount = VIEW_COUNT;
                                dualSubViewOffset = Math.max(0, dualSubData.klines.length - dualSubViewCount);
                                if (dualSubData.klines.length < dualSubViewCount) {
                                    dualSubViewOffset = 0;
                                }
                            }
                            document.getElementById("loading").classList.add("hidden");
                            render();
                            generateStats();
                            loadAnnotations();
                            saveLastState();
                        })
                        .catch(err => {
                            if (_isChartActionStale(_seq)) return; // [N1] 过期请求的失败不得弹窗打断新状态
                            showAlert("切换下窗周期失败: " + err.message);
                            document.getElementById("loading").classList.add("hidden");
                        });
                }
                return;
            }
            if (currentFreq === freq) return;
            // 期货双窗口（显式配对表）：新上窗必须有下窗可选（15s 是最小周期，不可作上窗），
            // 且当前下窗仍须落在新上窗的配对空间内，否则回退默认配对（同股票口径）
            if (isDualWindow && isFutures) {
                if (!FUTURES_DUAL_PAIRS_JS[freq]) {
                    showAlert("上窗周期必须大于下窗周期，" + freqLabel(freq) + "为期货最小周期，双窗口下不可选");
                    return;
                }
                if (!isValidFuturesDualPair(freq, dualSubFreq)) {
                    dualSubFreq = getDualSubFreq(freq);
                }
            }
            // 股票双窗口（配对放宽）：新上窗周期无任何下窗可选 → 拒绝切换
            // （5m 为股票最小周期）；当前下窗仍为合法配对则保持，否则回退默认配对
            if (isDualWindow && !isFutures) {
                if (!STOCKS_DUAL_PAIRS_JS[freq]) {
                    showAlert("上窗周期必须大于下窗周期，" + freqLabel(freq) + "为股票最小周期，双窗口下不可选");
                    return;
                }
                if (!isValidStockDualPair(freq, dualSubFreq)) {
                    dualSubFreq = getDualSubFreq(freq);
                }
            }
            // 切换周期时取消区间选择
            if (_rangeSelect.mode === 'SELECTED_A') {
                _rangeSelect = { mode: 'IDLE', startIdx: null, startFreq: null, startSymbol: null };
            }
            currentFreq = freq;
            updateDateInputType();
            updateDualBtn();
            if (isFutures) {
                lastFuturesFreq = freq; // 期货上下文切换周期，记录
            } else {
                lastStockFreq = freq;   // 股票上下文切换周期，记录
            }
            updateFreqButtonStates(isFutures);
            // 股票双窗口：切换周期始终作用于上窗，切换后焦点回到上窗
            if (isDualWindow && !isFutures) {
                activeDualWindow = 'main';
                updateActiveWindowClass();
                updateSlider();
            }
            // 切换周期后重新加载数据
            const code = document.getElementById("stock-code-input").value.trim() || chartData.meta.symbol;
            if (code) {
                document.getElementById("loading").classList.remove("hidden");
                // 期货：跳过HTTP，直接重连SSE（初始快照+增量合一）
                if (isFutures) {
                    disconnectRealtime();
                    if (isDualWindow) {
                        // 双窗口模式：上窗周期变，下窗保持不变
                        connectRealtimeDual(code, freq, dualSubFreq);
                    } else {
                        connectRealtimeInit(code, freq);
                    }
                    return;
                }
                const _seq = _bumpChartActionSeq(); // [N1] 捕获本次操作序号
                fetch("/api/stocks/" + encodeURIComponent(code) + "/analyze?freq=" + freq
                    + (isDualWindow && getDualSubFreq(freq) ? "&dual=1" : "")
                    + (isDualWindow && dualSubFreq && freqLevel(freq) > freqLevel(dualSubFreq) ? "&sub_freq=" + dualSubFreq : ""))
                    .then(resp => {
                        if (!resp.ok) return resp.json().then(e => { throw new Error(e.error || "查询失败"); });
                        return resp.json();
                    })
                    .then(data => {
                        if (_isChartActionStale(_seq)) return; // [N1] 丢弃过期响应
                        chartData = data;
                        updateRestartBtn();
                        updateDualBtn();
                        viewCount = VIEW_COUNT;
                        adjustViewForSavedPoint(); // 有选点时动态调整，显示全部K线
                        viewOffset = Math.max(0, chartData.klines.length - viewCount);
                        // K线不足一屏时右对齐
                        if (chartData.klines.length < viewCount) {
                            viewOffset = 0;
                        }
                        document.getElementById("stock-name").textContent = chartData.meta.name;
                        document.getElementById("stock-code").textContent = chartData.meta.symbol;
                        document.title = "缠论分析 - " + chartData.meta.name;
                        const lastDate = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, freq);
                        document.getElementById("goto-date-input").value = lastDate;
                        updateWeekday();
                        // 双窗口模式：从 data.sub 获取子级别数据
                        if (isDualWindow) {
                            // 下窗周期已在切换前校验/回退（保持合法配对不变），
                            // 此处不再重置为默认配对；响应 data.sub 即该配对的下窗数据
                            if (data.sub) {
                                dualSubData = data.sub;
                                dualSubViewCount = VIEW_COUNT;
                                dualSubViewOffset = Math.max(0, dualSubData.klines.length - dualSubViewCount);
                                if (dualSubData.klines.length < dualSubViewCount) {
                                    dualSubViewOffset = 0;
                                }
                            } else {
                                // 响应缺 sub（异常态）：保持旧下窗数据，仅提示
                                console.warn("[switchFreq] 双窗口响应缺少 data.sub");
                            }
                        }
                        document.getElementById("loading").classList.add("hidden");
                        render();
                        generateStats();
                        loadAnnotations();
                        saveLastState(); // 保存状态
                        startRealtimeIfFutures(data);
                    })
                    .catch(err => {
                        if (_isChartActionStale(_seq)) return; // [N1] 过期请求的失败不得弹窗打断新状态
                        showAlert("切换周期失败: " + err.message);
                        document.getElementById("loading").classList.add("hidden");
                    });
            }
        };

        // 根据保存的选点日期，动态调整 viewCount 和 viewOffset
        // 选点后后端已过滤，klines只包含选点之后的K线，直接全部显示
        function adjustViewForSavedPoint() {
            if (!chartData || !chartData.meta) return;
            if (!chartData.meta.saved_selection_date) return;
            if (!chartData.klines || chartData.klines.length === 0) return;
            viewCount = chartData.klines.length;
            viewOffset = 0;
        }

        window.gotoDate = function() {
            // 键盘Enter提供了精确日期，应在重置前捕获，用于跳过 isToday 安全网
            const keyEnter = _dateKeyEnter;
            // 「取消复盘」也在 wantLive 路径上，但它是「回到本合约最新」而非「要今天的行情」
            const cancelReplay = _cancelReplayIntent;
            _cancelReplayIntent = false;
            // 重置所有日期输入标志位，避免上次手动输入/键盘操作阻塞后续日历点击
            _dateKeyEnter = false;
            _dateKeyArrow = false;
            _dateManualTyping = false;
            _datePickerInteracted = false;
            _datePickerInputCount = 0;
            // 本次输入值已被 gotoDate 消费：清掉 onfocus 快照，否则后续 input.disabled=true
            // 触发的 blur（handleDateBlur）会把刚提交的日期回滚成原值。
            _dateFocusOriginal = "";
            if (!chartData) return;
            const code = chartData.meta.symbol;
            const freq = currentFreq;
            const dateStr = document.getElementById("goto-date-input").value.trim();
            if (!dateStr) return;
            const apiDate = inputDateToApi(dateStr, freq);
            // 日期是今天 → 冷启动（不传 end_date，加载全部K线）
            // 用本地日期避免 UTC 时区偏移（如 UTC+8 凌晨 0-8 点 toISOString 会返回昨天）
            const now = new Date();
            const todayStr = now.getFullYear() + '-' + String(now.getMonth()+1).padStart(2,'0') + '-' + String(now.getDate()).padStart(2,'0');
            const isToday = dateStr.startsWith(todayStr);
            // 期货：判断是否"回到最新/实时"——请求时间 ≥ 最后一根K线时间才算
            // （日内期货所有K线都是今天，不能用 isToday 判断，否则所有日内复盘都被拦截）
            const isFutures = chartData.meta.market === 'futures';
            const lastKlineInput = (chartData.klines && chartData.klines.length > 0)
                ? klineDateToInput(chartData.klines[chartData.klines.length - 1].date, freq)
                : "";
            // ═══ 复盘窗口 [L, R] 锚点（期货/股票共用，2026-10-03 二期扩展到期货）═══
            const isDualCtx = isDualWindow && getDualSubFreq(freq);
            const hasKlines = chartData.klines && chartData.klines.length > 0;
            const replayMode = !!(chartData.meta && chartData.meta.is_replay);
            const apiFirst = hasKlines ? inputDateToApi(klineDateToInput(chartData.klines[0].date, freq), freq) : "";
            const apiLast = hasKlines ? inputDateToApi(klineDateToInput(chartData.klines[chartData.klines.length - 1].date, freq), freq) : "";
            // 双窗下窗首根（三期独立选点）：下窗复盘窗口左边界
            const apiFirstSub = (isDualWindow && dualSubData && dualSubData.klines && dualSubData.klines.length > 0)
                ? inputDateToApi(klineDateToInput(dualSubData.klines[0].date, dualSubFreq), dualSubFreq) : "";
            const min15 = function(s) { return s.slice(0, 16); }; // 分钟粒度：15s周期首根含秒，避免秒位差异误判
            const isFutureDate = dateStr.slice(0, 10) > todayStr; // 输入框格式YYYY-MM-DD前缀，字典序即时间序
            // 回实时/回最新钳位：非复盘态末根=数据源最新，≥末根即回；
            // 复盘态末根=复盘点，不能拿它比，也不能只看日期：日内期货的复盘点本来就在
            // 今天，「今天 10:42」仍是复盘，只有输入 ≥ 当前分钟（或未来日期）才是回实时。
            // ⚠️ 「末根=数据源最新」只对**仍在更新**的序列成立。已交割/长期停牌的序列末根 =
            //    该合约最后交易日，右端早在过去，右侧其实有路（换到该日主力合约）。
            //    故非复盘态再加合取项「D ≥ 今天」：只有 D ≥ 末根 **且** D ≥ 今天，才是
            //    「R 已在最右、右侧无处可去」；D < 今天 且 D ≥ 末根 ⇒ 该序列已停更 ⇒
            //    放行给后端晚向诊断（A′ → 「切换」按钮），否则会被静默重连吞掉
            //    （图不变、日历跳回末根、无任何提示）。
            const nowMinuteInput = todayStr + 'T' + String(now.getHours()).padStart(2, '0')
                + ':' + String(now.getMinutes()).padStart(2, '0');
            const wantLive = isFutures && (!replayMode
                ? (dateStr >= lastKlineInput && dateStr.slice(0, 10) >= todayStr)
                : (isFutureDate || dateStr >= nowMinuteInput));
            if (wantLive) {
                // 复盘态回实时 = 取消复盘：引擎运行中拦截（四类拦截之一）
                if (autoOrderRunning && isFuturesMode()) {
                    showAlert('交易引擎运行中，请先关闭，再取消复盘');
                    return;
                }
                document.getElementById("goto-date-input").disabled = true;
                document.getElementById("loading").classList.remove("hidden");
                document.querySelector(".loading-text").textContent = "正在恢复实时行情...";
                // 「回最新/今天」意图带上 live=1：已交割合约没有「今天」，后端据此发 A″
                // （最后交易日 + 当前主力合约 → 「切换」），而不是静默停在末根。
                // 「取消复盘」不带 —— 它要的就是本合约最新一根（已交割合约即末根）。
                const liveIntent = !cancelReplay;
                if (isDualWindow && dualSubFreq) {
                    disconnectRealtime();
                    // 双窗口模式：保持用户独立选择的下窗周期
                    connectRealtimeDual(code, freq, dualSubFreq, null, null, null, false, liveIntent);
                } else {
                    // 保留选点起始时间（若有），与手选后的SSE重连逻辑一致
                    const savedDate = chartData.meta.saved_selection_date || null;
                    connectRealtimeInit(code, freq, savedDate, null, false, liveIntent);
                }
                // 不在这里隐藏loading，SSE的init事件回调会处理loading隐藏和input恢复
                return;
            }
            // 复盘模式下断开实时连接（请求时间早于最新K线才走到这里）
            disconnectRealtime();
            // ── 期货：复盘到过去 → 走 SSE 软断开（AppSSE end_time），不复用股票路由 ──
            // end_time 软断开承载期货复盘：连接保持存活、K线冻结在边界。
            // 复盘选日期/复盘至此统一由 gotoDate 并入 SSE，不走股票路由。
            if (isFutures) {
                // 引擎运行中拦截：复盘态选点/取消选点写 CSV，影响引擎窗口（四类拦截之一）
                if (autoOrderRunning && isFuturesMode()) {
                    showAlert('交易引擎运行中，请先关闭，再复盘');
                    return;
                }
                // 目标早于窗口左界 L **不在前端拦**：按方案 §2 规则⑥「改 R 不改 L」，
                // 仍以 L 为 start 发起复盘；由后端按「L 被谁钉住」分四类诊断
                // （合约范围 / 天勤10000根 / 选点 / 方式C），前端只按 code 渲染提示与出路
                // （Docs/选点&复盘方案v1.18.md §3.6）。
                document.getElementById("goto-date-input").disabled = true;
                document.getElementById("loading").classList.remove("hidden");
                document.querySelector(".loading-text").textContent = "正在复盘计算，请稍候...";
                if (isDualWindow && dualSubFreq) {
                    // 双窗复盘：两窗 L 各自冻结（双 start），R 共享=复盘点
                    connectRealtimeDual(chartData.meta.symbol, freq, dualSubFreq, apiDate, apiFirst, apiFirstSub);
                } else {
                    // 复盘继承选点：start=当前窗口首根（左边界L），后端 CSV 恢复兜底
                    connectRealtimeInit(chartData.meta.symbol, freq, apiFirst || realtimeStartTime, apiDate);
                }
                return;
            }
            // 股票：isToday安全网只给日历"今天"用（Edge时间未变时兜底）
            // 键盘Enter/右键复盘至此有精确日期 → 跳过isToday安全网，始终传end_date
            // ═══ 股票复盘窗口：atLatest 钳位（锚点已提前，期货/股票共用）═══
            // ≥最新K线（非复盘态末根=数据源最新）或今天/未来 → 钳到「回最新」：不带end_date冷启动，
            // 与「选今天」同路；复盘态末根=复盘点<最新，往右复盘必须放行走end_date
            const atLatest = hasKlines && (isToday || isFutureDate
                || (!replayMode && min15(apiDate) >= min15(apiLast)));
            const needEndDate = (!isToday || keyEnter) && !atLatest;
            // 复盘日期早于窗口左边界 → 弹窗拦截（右键只能命中可见K线，此拦截只对日历输入可达）
            // 双窗（三期）：两窗 L 各自冻结，任一窗越界即拦——判定基准 = max(L_main, L_sub)
            const _replayFloor = (isDualCtx && apiFirstSub && apiFirstSub > apiFirst) ? apiFirstSub : apiFirst;
            if (needEndDate && apiFirst && min15(apiDate) < min15(_replayFloor)) {
                showAlert("复盘日期 " + apiDate + " 早于已加载数据起点 " + _replayFloor + "，请扩大数据范围。");
                return;
            }
            const url = "/api/stocks/" + encodeURIComponent(code) + "/analyze?freq=" + freq
                + (needEndDate ? "&end_date=" + encodeURIComponent(apiDate) : "")
                + (needEndDate && apiFirst ? "&start_time=" + encodeURIComponent(apiFirst) : "")
                + (needEndDate && isDualCtx && apiFirstSub ? "&sub_start_time=" + encodeURIComponent(apiFirstSub) : "")
                + (isDualWindow && getDualSubFreq(freq) ? "&dual=1" : "")
                + (isDualWindow && dualSubFreq && freqLevel(freq) > freqLevel(dualSubFreq) ? "&sub_freq=" + dualSubFreq : "");
            document.getElementById("goto-date-input").disabled = true;
            document.getElementById("loading").classList.remove("hidden");
            document.querySelector(".loading-text").textContent = "正在复盘计算，请稍候...";
            const _seq = _bumpChartActionSeq(); // [N1] 捕获本次操作序号
            fetch(url)
                .then(resp => {
                    if (!resp.ok) return resp.json().then(e => { throw new Error(e.error || "跳转失败"); });
                    return resp.json();
                })
                .then(data => {
                    if (_isChartActionStale(_seq)) return; // [N1] 丢弃过期响应
                    chartData = data;
                    updateRestartBtn();
                    updateDualBtn();
                    // 双窗口模式：从 data.sub 恢复子级别数据
                    // （三期：下窗有选点时全量显示——sub.meta.saved_selection_date）
                    if (isDualWindow && data.sub) {
                        dualSubData = data.sub;
                        dualSubViewCount = (dualSubData.meta && dualSubData.meta.saved_selection_date)
                            ? dualSubData.klines.length : VIEW_COUNT;
                        dualSubViewOffset = Math.max(0, dualSubData.klines.length - dualSubViewCount);
                        if (dualSubData.klines.length < dualSubViewCount) {
                            dualSubViewOffset = 0;
                        }
                    }
                    viewCount = VIEW_COUNT;
                    adjustViewForSavedPoint(); // 有选点时动态调整，显示全部K线
                    viewOffset = Math.max(0, chartData.klines.length - viewCount);
                    // K线不足一屏时右对齐
                    if (chartData.klines.length < viewCount) {
                        viewOffset = 0;
                    }
                    document.getElementById("stock-name").textContent = chartData.meta.name;
                    document.getElementById("stock-code").textContent = chartData.meta.symbol;
                    document.title = "缠论分析 - " + chartData.meta.name;
                    // 复盘后输入框显示实际最后一根K线日期
                    const lastDate = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
                    document.getElementById("goto-date-input").value = lastDate;
                    updateWeekday();
                    resizeCanvas();
                    render();
                    loadAnnotations();
                })
                .catch(err => {
                    if (_isChartActionStale(_seq)) return; // [N1] 过期请求的失败不得弹窗打断新状态
                    showAlert("跳转失败: " + err.message);
                })
                .finally(() => {
                    document.getElementById("loading").classList.add("hidden");
                    document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                    document.getElementById("goto-date-input").disabled = false;
                });
        };

        window.handleDateKeydown = function(e) {
            if (e.key === 'Enter') { _dateKeyEnter = true; gotoDate(); return; }
            // 键盘改动同样算「用户已交互」：方向键/手输时 handleDateInput 会提前 return，
            // _datePickerInteracted 若一直为 false，handleDateBlur 会误判成「picker 开了没动」
            // 把刚调好的日期回滚成原值（实测：方向键调到 2022-10-20 回车后输入框退回
            // 2024-09-20，看起来像「回车没反应」）。
            if (e.key.startsWith('Arrow')) { _dateKeyArrow = true; _datePickerInteracted = true; return; }
            if (e.key !== 'Tab' && e.key !== 'Escape') { _dateManualTyping = true; _datePickerInteracted = true; }
        };

        window.handleDateChange = function() {
            updateWeekday();
            // 键盘/手动输入 → 不触发（Enter 已在 handleDateKeydown 中处理）
            if (_dateKeyEnter) { _dateKeyEnter = false; return; }
            if (_dateKeyArrow) { _dateKeyArrow = false; return; }
            if (_dateManualTyping) { _dateManualTyping = false; return; }
            // input 已处理（datetime-local "今天"），change 跳过避免重复
            if (_dateInputTriggered) { _dateInputTriggered = false; return; }
            // datetime-local 正常完成（用户选完日期+小时+分钟，picker关闭）→ 触发
            var _origDateBefore = (_dateFocusOriginal || "").split("T")[0];
            _dateFocusOriginal = "";
            _datePickerInteracted = false;
            _datePickerInputCount = 0;
            // 期货兜底：Edge点击日历"今天"时handleDateInput的检测可能未触发（只改日期段、
            // 时间保持原值），且 wantLive 按时间比较（今天早些时候仍是复盘），这里把
            // 「从别的日期切到今天」归一成 23:59；原值日期已经是今天、只改时分不得改写。
            if (chartData && chartData.meta && chartData.meta.market === 'futures') {
                var input2 = document.getElementById("goto-date-input");
                if (input2.type === "datetime-local") {
                    var now3 = new Date();
                    var ts3 = now3.getFullYear() + '-' + String(now3.getMonth()+1).padStart(2,'0') + '-' + String(now3.getDate()).padStart(2,'0');
                    if (input2.value.startsWith(ts3) && _origDateBefore && _origDateBefore !== ts3) {
                        input2.value = ts3 + 'T23:59';
                    }
                }
            }
            gotoDate();
        };

        window.handleDateBlur = function() {
            const input = document.getElementById("goto-date-input");
            // gotoDate 会先 disable 输入框再重连 ⇒ 这次 blur 是**程序造成的**，不是用户交互。
            // 放它进来会让「今天」兜底再发一次 gotoDate：① 同一请求白跑两遍；
            // ② 意图已在上一轮消费掉 ——「取消复盘」（已交割合约上）会被当成「今天」
            //    重发一次并弹出 A″，用户再也退不出复盘态（2026-10-21 实测）。
            if (input.disabled) return;
            var v = input.value;
            // 期货兜底：复盘后点击日历"今天"（日期段从别的日期切到今天），Edge的step="15"
            // 输入框可能不触发input/change事件 → blur时强制设23:59并触发gotoDate。
            // 原值日期已经是今天时无法区分「点今天」与「普通失焦」（值不变），一律不动，
            // 否则日内期货同日复盘后点一下输入框再点开就会掉回实时。
            if (chartData && chartData.meta && chartData.meta.market === 'futures'
                && chartData.meta.is_replay && input.type === "datetime-local") {
                var nowB = new Date();
                var tsB = nowB.getFullYear() + '-' + String(nowB.getMonth()+1).padStart(2,'0') + '-' + String(nowB.getDate()).padStart(2,'0');
                var datePart = v.split('T')[0] || "";
                var origDateB = (_dateFocusOriginal || "").split("T")[0];
                if (datePart === tsB && origDateB && origDateB !== tsB) {
                    // 用户点了"今天"但input/change未触发 → 直接恢复实时
                    input.value = tsB + 'T23:59';
                    _dateFocusOriginal = "";
                    _datePickerInteracted = false;
                    _datePickerInputCount = 0;
                    gotoDate();
                    return;
                }
            }
            // picker 打开后用户未交互 → 恢复原始值
            if (_dateFocusOriginal && !_datePickerInteracted) {
                input.value = _dateFocusOriginal;
                _dateFocusOriginal = "";
            }
            _dateFocusOriginal = "";
            _datePickerInteracted = false;
            _datePickerInputCount = 0;
            v = input.value;
            if (!v) return;
            const parts = v.split('-');
            if (parts.length === 3) {
                const d = parseInt(parts[2], 10);
                if (!isNaN(d) && d > 31) {
                    input.value = parts[0] + '-' + parts[1] + '-31';
                }
            }
            // 股票 datetime-local：小时超出盘中范围(09-15)则自动修正
            if (input.type === "datetime-local" && chartData && chartData.meta && !isFuturesCode(chartData.meta.symbol)) {
                var p = input.value.split('T');
                if (p.length === 2) {
                    var tp = p[1].split(':');
                    var hh = parseInt(tp[0], 10);
                    if (hh < 9) input.value = p[0] + 'T09:' + tp[1];
                    else if (hh > 15) input.value = p[0] + 'T15:' + tp[1];
                }
            }
            updateWeekday();
        };

        window.handleDateInput = function(e) {
            const input = e.target;
            const val = input.value;
            if (!val) return;
            // 年份部分超过4位时截断到4位
            const firstDash = val.indexOf('-');
            if (firstDash === -1) {
                if (val.length > 4) {
                    input.value = val.substring(0, 4);
                    setTimeout(() => { try { input.setSelectionRange(5, 5); } catch(_) {} }, 10);
                }
            } else {
                const yearStr = val.substring(0, firstDash);
                if (yearStr.length > 4) {
                    const rest = val.substring(firstDash);
                    input.value = yearStr.substring(0, 4) + rest;
                    setTimeout(() => { try { input.setSelectionRange(5, 5); } catch(_) {} }, 10);
                }
            }
            updateWeekday();
            // 键盘输入 → 不在此处理（等待 Enter 或 change）
            if (_dateManualTyping || _dateKeyEnter || _dateKeyArrow) return;
            // datetime-local 日历交互：
            // - 用户选了日期/时间 → 标记 _datePickerInteracted，blur 时不再恢复原始值
            // - 第1次交互，日期段从别的日期变成今天 → "今天"按钮，立即触发
            // - 原值日期本来就是今天、只改时分（日内期货同日复盘）→ 不触发，等 change
            // - 其他情况：不触发，等 change（正常完成选日期+小时+分钟后触发）
            if (input.type === "datetime-local" && _dateFocusOriginal) {
                _datePickerInteracted = true;
                _datePickerInputCount++;
                if (_datePickerInputCount === 1) {
                    var curParts = val.split('T');
                    var origParts = _dateFocusOriginal.split('T');
                    var now2 = new Date();
                    var todayStr = now2.getFullYear() + '-' + String(now2.getMonth()+1).padStart(2,'0') + '-' + String(now2.getDate()).padStart(2,'0');
                    if (curParts.length === 2 && origParts.length === 2 && curParts[0] === todayStr && origParts[0] !== todayStr) {
                        // "今天"按钮：日期段变成今天 → 设为 23:59，立即触发
                        input.value = curParts[0] + 'T23:59';
                        _dateFocusOriginal = "";
                        _datePickerInteracted = false;
                        _datePickerInputCount = 0;
                        _dateInputTriggered = true;
                        gotoDate();
                        return;
                    }
                }
            }
        };

        // 左右箭头步进（dateStep / fetchStep）已按需求删除：
        // 复盘由 gotoDate 的 SSE 软断开（end_time）统一承载，箭头逐根步进不再需要。

        window.updateWeekday = function() {
            var input = document.getElementById("goto-date-input");
            var span = document.getElementById("date-weekday");
            var v = input.value.trim();
            if (!v) { span.textContent = ""; return; }
            // 提取日期部分（兼容 datetime-local 的 T 分隔符）
            var datePart = v.split("T")[0];
            var parts = datePart.split('-');
            if (parts.length !== 3) { span.textContent = ""; return; }
            var d = new Date(parseInt(parts[0], 10), parseInt(parts[1], 10) - 1, parseInt(parts[2], 10));
            var weekNames = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
            span.textContent = weekNames[d.getDay()];
        };




// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] SymbolSearch —— 证券搜索组件（搜索 / 历史 / 代码加载）

// ══════════════════════════════════════════════════════════════════

        // ⚠️ 本表必须与后端 DataAPI/TqSdkAPI.FUTURES_ALIASES **键集一致**
        //   （收窄到 16 品种；原为 83 条全表）。
        //   用途：判定"用户敲的短代码是不是期货"。只改一边会出现
        //   「本表命中 → 认作期货 → connectRealtimeInit → 后端解析不出代码」的空转。
        //   契约测试：Trading/Test/test_p47_product_case_whitelist.py [4] 段
        //   （逐键比对本表 ⇔ FUTURES_ALIASES，改漏即打红）。
        //   注意：这不是"可交易清单"—— 可自动下单的只有 8 个品种，
        //   由后端 /api/trader/product-check 判定，前端不复制白名单。
        const FUTURES_ALIAS_KEYS = new Set(["IF","IH","IC","IM","AU","AG","CU","RB","M","P","JM","LH","TA","PTA","MA","SC","LC"]);
        // 郑商所品种根（三位月份短码的唯一合法交易所）：MA/TA/PTA。与后端
        // FUTURES_ALIASES 中值为 @CZCE.* 的键集同源（Test/test_futures_symbol_case.py [9]
        // 逐键比对，改漏即打红）。除 CZCE 外各所合约月份均为四位 YYMM（IF2612/rb2410）。
        const FUTURES_CZCE_KEYS = new Set(["MA","TA","PTA"]);

        // 判断是否为期货/期指代码 —— **全站唯一判据**（2026-10-20 收敛）。
        // 原先 loadStock 内另有一份内联判据，两套并存 ⇒ 「页面头判定期货、
        // loadStock 判成股票」时直接走错链路，且内联版区分大小写。
        // 大小写不敏感的依据：天勤 instrument_id 大小写敏感，但**用户输入**不该
        // 被大小写刁难 —— kq.m@cffex.im / KQ.M@CFFEX.IM 都应认作期货并交后端
        // normalize_futures_symbol 归一。旧写法把全小写输入判成股票代码，
        // 报「代码不存在」，与真实原因（期货大小写）完全错位。
        // 2026-12-17：月份合约短码（IF2612 / if2612 / rb2410 / MA605）也认作期货 ——
        //   品种根 ∈ FUTURES_ALIAS_KEYS（16 品种口径，与后端短码表同源）+ 3~4 位月份，
        //   后端 normalize_futures_symbol 还原成 CFFEX.IF2612 等交易所月份合约；
        //   否则 Enter 会按股票路径走 /api/stocks/IF2612/analyze 查无此码。
        //   三位月份仅郑商所（MA605）合法：IF123 / rb123 不是合约，判 false 交股票
        //   路径报「代码不存在」（与后端 _short_months_valid 同口径；评审 P3-1）。
        function isFuturesCode(code) {
            if (!code) return false;
            if (/^kqd?\.(m|i)@/i.test(code)) return true;          // KQ.m@ / KQ.i@ / KQD.m@
            if (/^[A-Za-z]+\.[A-Za-z]/.test(code)) return true;    // CFFEX.IF2409 / shfe.rb2410
            const up = code.toUpperCase();
            if (FUTURES_ALIAS_KEYS.has(up)) return true;           // IF / pta / rb
            const m = /^([A-Za-z]+)(\d{3,4})$/.exec(code);         // IF2612 / rb2410 / MA605
            if (!m) return false;
            const root = m[1].toUpperCase();
            if (!FUTURES_ALIAS_KEYS.has(root)) return false;
            return m[2].length === 4 || FUTURES_CZCE_KEYS.has(root);
        }

        // 归一化股票代码：标准写法唯一 = market(小写)+code(数字)，market 在前、无连接符。
        // 不再归一化任何历史写法（大写/带点/code在前一律保持原样回传，交后端严格解析拒绝）。
        // 全体调用方传至此处的都应是标准格式（search 结果 market+code / 固定入口 / 历史）。
        function normalizeCode(code) {
            if (!code) return "";
            return code.trim();
        }

        function isFixedCode(code) { return FIXED_CODES.has(normalizeCode(code)); }

        function getHistory() {
            try {
                let list = JSON.parse(localStorage.getItem(HISTORY_KEY)) || [];
                // 兼容旧格式（纯字符串）-> 转换为新格式（{code, name}）
                return list.map(c => typeof c === 'string' ? {code: c, name: ""} : c);
            } catch(e) { return []; }
        }

        function saveHistory(code, name) {
            const normCode = normalizeCode(code);
            // 固定快捷入口不写入历史，避免与顶部固定区重复
            if (isFixedCode(normCode)) return;
            let list = getHistory();
            list = list.filter(c => normalizeCode(c.code) !== normCode);
            list.unshift({code: normCode, name: name || ""});
            if (list.length > MAX_HISTORY) list = list.slice(0, MAX_HISTORY);
            localStorage.setItem(HISTORY_KEY, JSON.stringify(list));
        }

        function removeHistory(code) {
            const normCode = normalizeCode(code);
            let list = getHistory().filter(c => normalizeCode(c.code) !== normCode);
            localStorage.setItem(HISTORY_KEY, JSON.stringify(list));
            showHistory();
        }

        window.clearHistory = function() {
            localStorage.removeItem(HISTORY_KEY);
            // 仅清除用户历史，固定快捷入口保留并重新渲染
            showHistory();
        };

        // 输入框聚焦：**不再清空**已有代码（2026-10-20 用户反馈）。
        // 回归背景：原先的绑定是「聚焦即先 clearInput() 再展开历史」——鼠标点进输入框的
        //   瞬间就把代码抹掉；期货复盘常要切临近月份（CFFEX.IF2409 -> 2410），
        //   抹掉后只能整串重打，没法只改末两位。
        // 现语义：文本与光标都不动（光标按浏览器原生落在点击处，可直接改末两位）；
        //   有内容时亮出 × 清除按钮供「整串重输」；历史下拉照旧展开，可直接点选切换。
        window.onCodeInputFocus = function() {
            toggleInputClear();
            showHistory();
        };

        window.clearInput = function() {
            const input = document.getElementById("stock-code-input");
            input.value = "";
            document.getElementById("input-clear").style.display = "none";
        };

        window.onInputChange = function() {
            const input = document.getElementById("stock-code-input");
            document.getElementById("input-clear").style.display = input.value ? "" : "none";
            selectedIndex = -1;
            const val = input.value.trim();
            if (!val) {
                document.getElementById("stock-history").classList.remove("show");
                return;
            }
            // 带市场限定的完整代码（market 前或后、可带点、大小写不限）：一律不再走搜索，
            // 直接交后端统一严格解析。标准 market(小写)+code 会被正确加载，
            // 旧写法（带点/大写/code在前）会被严格解析拒绝并给出明确错误。
            if (/^(sh|sz|bj|hk)[.]?\d+$/i.test(val)
                || /^\d+[.]?(sh|sz|bj|hk)$/i.test(val)) {
                document.getElementById("stock-history").classList.remove("show");
                return;
            }
            // 纯数字（6位）也搜索，可能有同名（如000001=平安银行/上证指数）
            // 拼音或中文，延迟搜索
            clearTimeout(searchTimer);
            searchTimer = setTimeout(() => doSearch(val), 300);
        };

        // data-code 属性转义：只需处理会破坏双引号属性的三个字符。
        // 读回时浏览器已自动解码，dataset.code 拿到的是原值。
        function escAttr(s) {
            return String(s).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
        }

        window.onInputKeydown = function(e) {
            const el = document.getElementById("stock-history");
            // 可导航项 = 带 data-code 的条目（固定指数 / 用户历史 / 搜索结果三类同构）。
            // 2026-10-20 前的门禁是 `searchResults.length`，而 showHistory() 会把
            // searchResults 清空（历史视图本就不经搜索）——于是历史下拉展开时方向键
            // 直接落进「不可导航」早退分支，历史项只能用鼠标点。改为以 DOM 为准：
            // 只要渲染出了可导航条目，键盘就该能用。
            //
            // data-code 是**唯一契约**：它的值就是鼠标点击时传给 selectHistory 的
            // 那个代码。键鼠同源，不会出现「回车选的和点进去的不是同一个」。
            const navItems = el.classList.contains("show")
                ? el.querySelectorAll(".stock-history-item[data-code]")
                : [];
            if (!navItems.length) {
                if (e.key === "Enter") loadStock();
                return;
            }
            if (e.key === "ArrowDown") {
                e.preventDefault();
                selectedIndex = (selectedIndex + 1) % navItems.length;
                updateSearchSelection(navItems);
            } else if (e.key === "ArrowUp") {
                e.preventDefault();
                // -1（未导航）时向上应落到**最后一项**；写成 (i-1+len)%len 会得到
                // len-2，是经典 off-by-one
                selectedIndex = selectedIndex < 0
                    ? navItems.length - 1
                    : (selectedIndex - 1 + navItems.length) % navItems.length;
                updateSearchSelection(navItems);
            } else if (e.key === "Enter") {
                e.preventDefault();
                // 语义（2026-10-20 用户拍板）：**只有按过方向键才用高亮项**。
                // selectedIndex 就是这条语义的载具 —— 搜索结果由 doSearch 预设为 0
                // （保持「敲关键词回车选第一个」的原有手感），历史视图由 showHistory
                // 预设为 -1，只有 ↑/↓ 能把它变成非负。所以历史下拉里「不导航直接
                // 回车」= 加载输入框当前文字（含期货代码），不会莫名选中历史第一条。
                const item = navItems[selectedIndex];
                if (item) selectHistory(item.dataset.code);
                else loadStock();
            } else if (e.key === "Escape") {
                el.classList.remove("show");
            }
        };

        window.updateSearchSelection = function(items) {
            items.forEach((item, i) => {
                item.style.background = i === selectedIndex ? "#0f3460" : "";
                item.style.color = i === selectedIndex ? "#e0e0e0" : "";
            });
            // 历史列表可能长过一屏：高亮到看不见的项等于「按了没反应」。
            // nearest = 已在视野内就不动，避免每按一下整列表跳动。
            const cur = items[selectedIndex];
            if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: "nearest" });
        };

        window.doSearch = function(keyword) {
            fetch("/api/search?q=" + encodeURIComponent(keyword))
                .then(r => r.json())
                .then(data => {
                    const el = document.getElementById("stock-history");
                    if (data.need_refresh) {
                        el.innerHTML = '<div class="stock-history-item" style="color:#e94560;cursor:default;padding:10px;">' + (data.msg || '') + '</div>';
                        positionStockHistory();
                        el.classList.add("show");
                        return;
                    }
                    searchResults = data.results || [];
                    selectedIndex = -1;
                    if (!searchResults.length) {
                        el.classList.remove("show");
                        return;
                    }
                    el.innerHTML = searchResults.map((item, idx) => {
                        const safeCode = item.code.replace(/'/g, "\\'").replace(/\\/g, "\\\\");
                        const safeMarket = item.market.replace(/'/g, "\\'").replace(/\\/g, "\\\\");
                        const fullCode = item.market === 'futures' ? safeCode : safeMarket + safeCode;
                        const displayCode = item.market === 'futures' ? item.code : item.market + item.code;
                        // data-code 放**未做 JS 转义**的原值：键盘回车读它，鼠标点击
                        // 走 onclick 的 fullCode（转义只服务于内联 JS 字符串），
                        // 两者解析后必须相等 —— 由 test_frontend_smoke 的 ⑧ 段锁住
                        const rawFullCode = item.market === 'futures' ? item.code : item.market + item.code;
                        const typeMap = {"深A":"深A","沪A":"沪A","深B":"深B","沪B":"沪B","指数":"指数","基金":"基金","场外基金":"场外基金","港股":"港股"};
                        const typeLabel = typeMap[item.type] || item.type;
                        return `<div class="stock-history-item" data-idx="${idx}" data-code="${escAttr(rawFullCode)}"><span onclick="selectHistory('${fullCode}')" style="flex:1;display:block">${displayCode} - ${item.name} (${item.pinyin}) <span style="color:#888;font-size:11px;margin-left:8px">${typeLabel}</span></span></div>`;
                    }).join("");
                    positionStockHistory();
                    el.classList.add("show");
                    // 焦点自动移到第一个候选
                    selectedIndex = 0;
                    updateSearchSelection(el.querySelectorAll(".stock-history-item"));
                })
                .catch(() => {});
        };

        window.toggleInputClear = function() {
            const input = document.getElementById("stock-code-input");
            document.getElementById("input-clear").style.display = input.value ? "" : "none";
        };

        window.removeHistory = removeHistory;

        // 搜索历史/搜索结果下拉：改为 fixed 后必须按输入框视口坐标定位，
        // 否则 .header 的 overflow 会裁掉它（见 app.css .stock-history 注释）。
        function positionStockHistory() {
            const input = document.getElementById("stock-code-input");
            const el = document.getElementById("stock-history");
            if (!input || !el) return;
            const r = input.getBoundingClientRect();
            el.style.left = r.left + "px";
            el.style.top = (r.bottom + 2) + "px";   // 紧贴输入框下方
        }
        // 窗口尺寸变化（含窄屏响应式断点切换）时，若下拉已展开则重新对齐
        window.addEventListener("resize", function() {
            const el = document.getElementById("stock-history");
            if (el && el.classList.contains("show")) positionStockHistory();
        });

        window.showHistory = function() {
            const list = getHistory();
            const el = document.getElementById("stock-history");
            // 重置搜索态，确保历史视图下键盘导航不会误用旧的搜索结果
            searchResults = [];
            selectedIndex = -1;
            // 顶部固定快捷入口区（不可删除）
            let html = FIXED_INDICES.map(item => {
                const safe = item.code.replace(/'/g, "\\'").replace(/\\/g, "\\\\");
                return `<div class="stock-history-item" data-code="${escAttr(item.code)}"><span onclick="selectHistory('${safe}')" style="flex:1;display:block">${item.code} - ${item.name}</span></div>`;
            }).join("");
            // 用户浏览历史区（可单条删除）；首项顶部加分割线，与底部"清除全部"风格一致
            html += list.map((c, i) => {
                const safe = c.code.replace(/'/g, "\\'").replace(/\\/g, "\\\\");
                const label = c.name ? c.code + " - " + c.name : c.code;
                const sepStyle = i === 0 ? 'border-top:1px solid #0f3460;' : '';
                return `<div class="stock-history-item" data-code="${escAttr(c.code)}" style="${sepStyle}"><span onclick="selectHistory('${safe}')" style="flex:1;display:block">${label}</span><span class="stock-history-del" onclick="event.stopPropagation();removeHistory('${safe}')">&times;</span></div>`;
            }).join("");
            // 有用户历史时才显示"清除全部"（仅清用户历史，不影响固定项）
            if (list.length) {
                html += `<div class="stock-history-clear" onclick="event.stopPropagation();clearHistory()">清除全部</div>`;
            }
            el.innerHTML = html;
            positionStockHistory();
            el.classList.add("show");
        };

        window.loadStock = function() {
            const code = document.getElementById("stock-code-input").value.trim();
            if (!code) return;
            // 挂起的「切换到建议合约」在**入口**一次性捕获并清空（2026-10-18 评审 P3-e）：
            // 原先只在期货分支内清，若本函数先在别的路径早退，pending 残留 →
            // 之后同合约的任何一次加载被静默套上旧 endTime。
            // set 与 loadStock 是同步相邻（两处 set 后立即调本函数），入口捕获不改变主路径语义。
            // 唯一例外是 autoOrderRunning 守卫：那里**复原**意图（见守卫分支注释）。
            const _pendCapture = _pendingFuturesReplay;
            _pendingFuturesReplay = null;
            _tpslReset();  // S3：切代码/切周期/复盘/市场切换清空止盈止损推演
            // 交易引擎运行中禁止切换合约（仅期货页）：运行中的引擎绑定旧合约的持仓/SSE 流，
            // 直接切换会与引擎状态错配（切合约对账），须先关闭自动下单。
            // 交易引擎是期货域功能，股票页切合约与引擎无关，不受此限制。
            if (autoOrderRunning && isFuturesMode()) {
                // 复原切换意图（2026-10-18 复审 N2）：早退不清掉「切换到建议合约」的挂起，
                // 关掉引擎后的下一次加载仍会自动复盘到目标日。意图最多存活到下一次
                // loadStock —— 入口捕获要么符号匹配消费、要么兜底清空，不会无界残留。
                _pendingFuturesReplay = _pendCapture;
                showAlert('交易引擎运行中，请先关闭，再切合约');
                return;
            }
            // 切换股票时取消区间选择
            if (_rangeSelect.mode === 'SELECTED_A') {
                _rangeSelect = { mode: 'IDLE', startIdx: null, startFreq: null, startSymbol: null };
            }
            document.getElementById("stock-history").classList.remove("show");
            document.getElementById("loading").classList.remove("hidden");
            // 期货判定统一走全局 isFuturesCode（含别名表与大小写不敏感）。
            // 本处原有一份内联副本，与全局判据并存 ⇒ 两套真相；已删除。
            // 判断切换前是否为期指
            const wasFutures = chartData && chartData.meta && chartData.meta.market === 'futures';
            // ⚠️ 目标代码的归属只算一次，且**必须带实参调用**。
            //   isFuturesCode 是函数（不是布尔常量）：漏写 (code) 拿到的是函数对象，
            //   在条件里**恒真** —— 所有代码都被判成期货、全部走期货 SSE，
            //   股票/指数被送进天勤并报 non-existent instrument（2026-10-20 实测：
            //   期货页点固定入口「上证指数」→ sh000001 走 /api/futures/read/stream）。
            //   test_frontend_smoke ⑨ 段（跑真实 loadStock）与
            //   test_futures_symbol_case [10]（静态：裸引用）双重锁住。
            const targetIsFutures = isFuturesCode(code);
            // 同类继承上一周期，异类使用默认周期
            let fetchFreq;
            if (wasFutures && targetIsFutures) {
                // 期指C → 期指D：保持C的周期
                fetchFreq = lastFuturesFreq;
            } else if (!wasFutures && !targetIsFutures) {
                // 股票A → 股票B：保持A的周期
                fetchFreq = lastStockFreq;
            } else if (wasFutures && !targetIsFutures) {
                // 期指 → 股票：默认日K，重置为单窗口，同时彻底清理所有期货数据
                disconnectRealtime();
                fetch("/api/futures/cleanup", { method: "POST" }).catch(() => {});
                fetchFreq = 'd';
                if (isDualWindow) {
                    isDualWindow = false;
                    activeDualWindow = 'main';
                    dualSubData = null;
                    dualSubFreq = '';
                    dualHighlightRange = null;
                    dualRedRange = null;
                    dualNewZsData = null;
                    dualShowNewZs = false;
                    dualNewZsLeftDate = "";
                    dualNewZsRightDate = "";
                    document.getElementById("btn-dual").classList.remove("active");
                    // 红框调试面板已禁用（行内清理保留注释待恢复）
                    // const dbg = document.getElementById("redframe-debug");
                    // if (dbg) dbg.style.display = "none";
                    // 恢复单canvas布局
                    const container = document.getElementById("chart-container");
                    const mainDiv = document.getElementById("chart-main");
                    const subDiv = document.getElementById("chart-sub");
                    if (mainDiv) mainDiv.remove();
                    if (subDiv) subDiv.remove();
                    canvas = mainCanvas; ctx = mainCtx;
                    container.appendChild(canvas);
                    resizeCanvas();
                }
            } else {
                // 股票 → 期指：默认1分钟，重置为单窗口
                // 股票和期货周期体系不同（股票: w/d/30m/15m/5m，期货: 30m/15m/5m/1m/15s），
                // 下窗周期无法跨市场继承，强行继承会导致下窗周期>上窗周期
                fetchFreq = '1m';
                if (isDualWindow) {
                    isDualWindow = false;
                    activeDualWindow = 'main';
                    dualSubData = null;
                    dualSubFreq = '';
                    dualHighlightRange = null;
                    dualRedRange = null;
                    dualNewZsData = null;
                    dualShowNewZs = false;
                    dualNewZsLeftDate = "";
                    dualNewZsRightDate = "";
                    document.getElementById("btn-dual").classList.remove("active");
                    // 红框调试面板已禁用（行内清理保留注释待恢复）
                    // const dbg = document.getElementById("redframe-debug");
                    // if (dbg) dbg.style.display = "none";
                    // 恢复单canvas布局
                    const container = document.getElementById("chart-container");
                    const mainDiv = document.getElementById("chart-main");
                    const subDiv = document.getElementById("chart-sub");
                    if (mainDiv) mainDiv.remove();
                    if (subDiv) subDiv.remove();
                    canvas = mainCanvas; ctx = mainCtx;
                    container.appendChild(canvas);
                    resizeCanvas();
                }
            }
            currentFreq = fetchFreq;
            updateDateInputType();
            if (targetIsFutures) {
                updateFreqButtonStates(true); // 期货：禁用 d/w，启用 1m/15s
                // 「切换到建议合约」：目标是**那一天**的历史，所以直接以该日为右端加载
                // （方式C：L = 该日往前 N 根）。若先方式A 冷启动，已交割合约的窗口落在
                // 交割日附近，D 仍在左侧 ⇒ 会再弹一次「加载更多」，白跑一趟。
                // pending 已在函数入口捕获并清空（_pendCapture），此处只做符号匹配。
                const _pend = (_pendCapture
                    && _pendCapture.symbol.toUpperCase() === code.toUpperCase())
                    ? _pendCapture : null;
                const _endForLoad = _pend ? _pend.endTime : "";
                // 「切换」来的：不继承选点（后端对空 start_time 会从 CSV 恢复，
                // 而这次的目标是「看那一天」，继承会把 L 钉在旧选点上）
                const _resetSel = !!_pend;
                if (isDualWindow) {
                    // 双窗口换期货合约：走双窗 SSE，两窗同步重连
                    // （wasFutures→targetIsFutures 路径保持周期不变，dualSubFreq 仍然有效；
                    //   空/失效时按映射回退，期货周期全为日内，getDualSubFreq 必有解或回退 1m）
                    const subFreq = dualSubFreq || getDualSubFreq(fetchFreq) || '1m';
                    connectRealtimeDual(code, fetchFreq, subFreq, _endForLoad, "", "", _resetSel);
                } else {
                    connectRealtimeInit(code, fetchFreq, "", _endForLoad, _resetSel);
                }
                return;
            }
            updateFreqButtonStates(false); // 股票：禁用 1m/15s，启用 d/w
            // P2：双窗换标的保持当前下窗配对（对新周期仍合法则不变，否则回退默认）
            let reqSubFreq = '';
            if (isDualWindow) {
                if (dualSubFreq && isValidStockDualPair(fetchFreq, dualSubFreq)) {
                    reqSubFreq = dualSubFreq;
                } else {
                    reqSubFreq = getDualSubFreq(fetchFreq) || '';
                    dualSubFreq = reqSubFreq;
                }
            }
            const _seq = _bumpChartActionSeq(); // [N1] 捕获本次操作序号
            fetch("/api/stocks/" + encodeURIComponent(code) + "/analyze?freq=" + fetchFreq
                + (isDualWindow && getDualSubFreq(fetchFreq) ? "&dual=1" : "")
                + (isDualWindow && reqSubFreq ? "&sub_freq=" + reqSubFreq : ""))
                .then(resp => {
                    if (!resp.ok) return resp.json().then(e => { throw new Error(e.error || "查询失败"); });
                    return resp.json();
                })
                .then(data => {
                    if (_isChartActionStale(_seq)) return; // [N1] 丢弃过期响应
                    // 防御：检查 API 返回数据是否完整（缺少 meta 时后续 data.meta.name 会崩溃）
                    if (!data || !data.meta) {
                        const errMsg = data && data.error ? data.error : "API 返回数据缺少 meta 字段";
                        throw new Error("查询失败: " + errMsg);
                    }
                    saveHistory(code, data.meta.name);
                    chartData = data;
                    updateRestartBtn();
                    updateDualBtn();
                    // 根据返回数据的周期同步按钮状态
                    let returnedFreq;
                    if (data.meta.freq === "5分钟") {
                        returnedFreq = "5m";
                    } else if (data.meta.freq === "30分钟") {
                        returnedFreq = "30m";
                    } else if (data.meta.freq === "15分钟") {
                        returnedFreq = "15m";
                    } else if (data.meta.freq === "周线") {
                        returnedFreq = "w";
                    } else {
                        returnedFreq = "d";
                    }
                    currentFreq = returnedFreq;
                    lastStockFreq = currentFreq; // 更新股票周期记忆
                    updateDateInputType();
                    updateFreqButtonStates(false);
                    viewCount = VIEW_COUNT;
                    adjustViewForSavedPoint(); // 有选点时动态调整，显示全部K线
                    viewOffset = Math.max(0, chartData.klines.length - viewCount);
                    // K线不足一屏时右对齐
                    if (chartData.klines.length < viewCount) {
                        viewOffset = 0;
                    }
                    // K线不足一屏时右对齐
                    if (chartData.klines.length < viewCount) {
                        viewOffset = 0;
                    }
                    // 保持当前开关状态，不重置（切换个股时继承）
                    syncOverlayControls();
                    refreshOpenDataPanels(); // [P3-1] 视口已按新数据重算，开着的数据面板按需重取
                    document.getElementById("stock-name").textContent = chartData.meta.name;
                    document.getElementById("stock-code").textContent = chartData.meta.symbol;
                    document.title = "缠论分析 - " + chartData.meta.name;
                    const lastDate = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
                    document.getElementById("goto-date-input").value = lastDate;
                    updateWeekday();
                    resizeCanvas();
                    // 双窗口模式下同时加载下面窗口数据
                    if (isDualWindow) {
                        // P2：dualSubFreq 已在请求前按新周期校验/回退，
                        // 响应 data.sub 即该配对的下窗数据，不再重置为默认配对
                        if (data.sub) {
                            dualSubData = data.sub;
                            // B 操作双窗选点（上窗有选点）：下窗对齐上窗 [选点, 最新] 区间加载，
                            // 视口无 377 限制——下窗后端加载多少根，前端视口就显示多少根
                            // （与股票双窗选点后下窗全显规则一致；A/C 操作仍走 VIEW_COUNT 视口）
                            if (chartData && chartData.meta && chartData.meta.saved_selection_date) {
                                dualSubViewCount = dualSubData.klines.length;
                                dualSubViewOffset = 0;
                            } else {
                                dualSubViewCount = VIEW_COUNT;
                                dualSubViewOffset = Math.max(0, dualSubData.klines.length - dualSubViewCount);
                                if (dualSubData.klines.length < dualSubViewCount) {
                                    dualSubViewOffset = 0;
                                }
                            }
                        }
                    }
                    document.getElementById("loading").classList.add("hidden");
                    render();
                    generateStats();
                    loadAnnotations();
                    saveLastState(); // 保存状态
                    // 期货/期指：切换到实时模式
                    startRealtimeIfFutures(data);
                })
                .catch(err => {
                    if (_isChartActionStale(_seq)) return; // [N1] 过期请求的失败不得弹窗打断新状态
                    showAlert("查询失败: " + err.message);
                    document.getElementById("loading").classList.add("hidden");
                });
        };

        window.selectHistory = function(code) {
            document.getElementById("stock-code-input").value = code;
            document.getElementById("stock-history").classList.remove("show");
            window.loadStock();
        };




// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] StatsPanel —— 统计面板组件（左侧信息 / 复盘滑块联动）

// ══════════════════════════════════════════════════════════════════
        window.toggleStats = function() {
            // 股票态：同一颗按钮的语义是「回测」（§4.1）—— 统计面板读的是期货自动
            // 下单的成交账本（state.db），股票态本就没有可看的东西（§4.2 / Q7）。
            if (!isFuturesMode()) { toggleBacktestPanel(); return; }
            var panel = document.getElementById("stats-panel");
            if (!panel) return;
            if (panel.classList.contains("show")) {
                closeStatsPanel();
            } else {
                panel.classList.add("show");
                generateStats(true);  // 打开时强制刷新一次（要最新数据）；render() 热路径保持 force=false 走缓存
            }
        };

        window.closeStatsPanel = function() {
            var panel = document.getElementById("stats-panel");
            if (panel) panel.classList.remove("show");
        };

        // 打开面板后点击面板之外区域 → 自动关闭（与「市场量能」面板同款 mousedown 语义）
        // 两个面板共用同一条监听：它们占同一屏位、且同一时刻只可能有一个是 show
        // （市场态一变 syncStatsButtonLabel 就把另一个收掉）。
        document.addEventListener("mousedown", function(e) {
            var btn = document.getElementById("btn-stats");
            if (btn && btn.contains(e.target)) return;   // 点击按钮本身 → 交给 toggleStats 处理
            var pairs = [["stats-panel", closeStatsPanel], ["bt-panel", closeBacktestPanel]];
            for (var i = 0; i < pairs.length; i++) {
                var panel = document.getElementById(pairs[i][0]);
                if (!panel || !panel.classList.contains("show")) continue;
                if (panel.contains(e.target)) continue;  // 点击面板内部 → 不关闭
                pairs[i][1]();
            }
        });

        // ── 成交统计：与图表重绘解耦 ────────────────────────────────────
        // 旧「缠论统计」依赖可见区间(getVisibleKlines)，必须每次重绘重算，故挂在 render() 热路径上；
        // 新「成交统计」只依赖 symbol + state.db，与视图无关。若仍留在热路径里「先清空 → 再请求 → 再写回」，
        // 则每次重绘（鼠标移动 app.js:2699 / 1 秒倒计时 2628 / 缩放）都会制造一次可见闪断 → 面板「一闪一闪」。
        // 三道护栏：①结果按品种缓存 ②在途请求去重 + 过期响应丢弃 ③内容不变则零 DOM 写。
        var _tradeStatsCache = { symbol: null, data: null, html: null, seq: 0, inflight: false };
        var _TRADE_STATS_LOADING = '<div class="stats-loading" style="padding:8px;color:#a8b2d1;">加载成交统计…</div>';
        var _TRADE_STATS_NO_SYMBOL = '<div class="stats-row"><span class="stats-value">无品种上下文</span></div>';

        // 内容未变则不触碰 DOM —— 这是消除闪烁的关键。
        function _writeStatsHtml(html) {
            var box = document.getElementById("stats-content");
            if (!box) return false;
            if (_tradeStatsCache.html === html) return false;
            box.innerHTML = html;
            _tradeStatsCache.html = html;
            return true;
        }

        // force=true 只在「打开面板」时用（要最新数据）；render() 热路径一律 force=false → 命中缓存，零请求零闪烁。
        function generateStats(force) {
            var panel = document.getElementById("stats-panel");
            if (!panel || !panel.classList.contains("show")) return;
            if (!chartData || !chartData.meta || !chartData.meta.symbol) {
                _writeStatsHtml(_TRADE_STATS_NO_SYMBOL);
                return;
            }
            var symbol = chartData.meta.symbol;
            var cached = (_tradeStatsCache.symbol === symbol) ? _tradeStatsCache.data : null;
            if (!force && cached) {          // 命中缓存：同步渲染，不发请求、不显示「加载中」
                renderTradeStats(cached);
                return;
            }
            if (_tradeStatsCache.inflight && _tradeStatsCache.symbol === symbol) return;  // 在途请求去重
            var seq = ++_tradeStatsCache.seq;
            _tradeStatsCache.inflight = true;
            _tradeStatsCache.symbol = symbol;
            if (!cached) _writeStatsHtml(_TRADE_STATS_LOADING);   // 仅「该品种首屏无缓存」才显示占位
            var url = "/api/trader/trades?symbol=" + encodeURIComponent(symbol) + "&union=true";
            fetch(url, { cache: "no-store" })
                .then(function (r) { return r.ok ? r.json() : Promise.reject(new Error("HTTP " + r.status)); })
                .then(function (d) {
                    if (seq !== _tradeStatsCache.seq) return;     // 过期响应丢弃，防旧结果覆盖新品种
                    _tradeStatsCache.symbol = symbol;
                    _tradeStatsCache.data = d;
                    _tradeStatsCache.inflight = false;
                    renderTradeStats(d);
                })
                .catch(function (err) {
                    if (seq !== _tradeStatsCache.seq) return;
                    _tradeStatsCache.inflight = false;
                    _writeStatsHtml('<div class="stats-row"><span class="stats-value">统计加载失败：'
                        + (err && err.message ? err.message : err) + '</span></div>');
                });
        }

        // 读库可见性：把「真的没有成交」与「库读不出来」分开显示。
        // 后端 read_errors 只含真故障（库损坏 / 旧 schema 无 trades 表 / 打不开），
        // 不含「文件还没生成」—— 后者是正常空态，dbs_scanned 会体现。
        function statsReadErrors(d) { return (d && d.read_errors) || []; }

        function statsEsc(s) {
            return String(s == null ? "" : s)
                .replace(/&/g, "&amp;").replace(/</g, "&lt;")
                .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
        }

        function statsReadWarningHtml(d) {
            var errs = statsReadErrors(d);
            if (!errs.length) return "";
            return '<div class="stats-row"><span class="stats-label" style="color:#FFB020">读取警告</span>'
                + '<span class="stats-value" style="color:#FFB020;font-size:11px">'
                + errs.length + ' 个库读取失败，汇总不完整</span></div>';
        }

        // 统计口径标识：统计与自动下单共用同一份「买卖点类型过滤」勾选，
        // 用户取消勾选的某类其历史成交不计入统计。这里显式标出当前汇总数字
        // 是基于哪几类算的，避免「勾一下就把历史胜率静默重算」而无人察觉。
        function statsCaliberHtml(d) {
            var incl = d.bsp_types_included || ["0", "1", "2", "3"];
            var excluded = ["0", "1", "2", "3"].filter(function (t) {
                return incl.indexOf(t) < 0;
            });
            if (excluded.length === 0) {
                return '<div class="stats-row" style="font-size:11px;color:#a8b2d1;'
                    + 'padding-left:2px;">统计口径：全部 0/1/2/3 类'
                    + '（未启用买卖点类型过滤）</div>';
            }
            return '<div class="stats-row" style="background:rgba(255,176,32,0.10);'
                + 'border-left:3px solid #FFB020;padding:4px 6px;margin-bottom:6px;'
                + 'font-size:11px;color:#FFB020;">统计口径：'
                + incl.join("/") + '类</div>';
        }

        // 数据来源（§3.10.5）：多实例下「合了哪几个库」必须可见，否则
        // 统计数字的构成无法解释。sources[].path 形如
        // ...\Trading\State\SimNow\IF\state.db —— 取 state.db 前两段
        // （登录方式/品种）作为显示名；解析不出就显示倒数第二段。
        function statsSourcesHtml(d) {
            var srcs = (d && Array.isArray(d.sources)) ? d.sources : [];
            if (!srcs.length) return '';
            var names = srcs.map(function (s) {
                var segs = String(s.path || '').split(/[\\/]/);
                var dbi = -1;
                for (var i = segs.length - 1; i >= 0; i--) {
                    if (segs[i] === 'state.db') { dbi = i; break; }
                }
                if (dbi >= 2) return segs[dbi - 2] + '/' + segs[dbi - 1];
                return segs.length >= 2 ? segs[segs.length - 2] : (segs[0] || '?');
            });
            var rows = srcs.map(function (s) { return Number(s.rows || 0); });
            var line = names.map(function (n, i) {
                return n + '（' + rows[i] + '笔）';
            }).join('、');
            return '<div class="stats-row" style="font-size:11px;color:#a8b2d1;'
                + 'padding-left:2px;">数据来源：' + line + '</div>';
        }

        function renderTradeStats(d) {
            var count = (d && d.count) || 0;
            var readErrs = statsReadErrors(d);
            if (!count) {
                // 品种键解析失败优先说 —— 此时"没有匹配"是因为请求本身不可解释，
                // 而不是"库里没成交"，两者混在一起会把真问题藏掉。
                if (d && d.symbol_raw && !d.symbol_key) {
                    _writeStatsHtml('<div class="stats-empty">无法从「'
                        + statsEsc(d.symbol_raw) + '」解析品种键，未做任何匹配</div>');
                    return;
                }
                if (readErrs.length) {
                    var lines = "";
                    for (var i = 0; i < readErrs.length; i++) {
                        lines += '<div class="stats-row"><span class="stats-label" style="font-size:11px">'
                            + statsEsc(readErrs[i].path) + '</span>'
                            + '<span class="stats-value" style="color:#FFB020;font-size:11px">'
                            + statsEsc(readErrs[i].error || readErrs[i].status) + '</span></div>';
                    }
                    _writeStatsHtml('<div class="stats-empty">该品种暂无历史成交，'
                        + '但以下 ' + readErrs.length + ' 个库读取失败 —— 此结果不可信：</div>'
                        + '<div class="stats-rows">' + lines + '</div>');
                    return;
                }
                if (d && d.dbs_scanned === 0) {
                    _writeStatsHtml('<div class="stats-empty">未找到 state.db（尚无自动下单记录）</div>');
                    return;
                }
                _writeStatsHtml(statsCaliberHtml(d)
                    + '<div class="stats-empty">该品种暂无历史成交</div>');
                return;
            }
            var pct = function (x) { return (x * 100).toFixed(1) + "%"; };
            var yuan = function (x) { return Number(x).toFixed(2) + " 元"; };
            // 期望值的量纲是「元/笔」：= 总净盈亏 ÷ 总交易笔数，除完剩下的就是
            // 每笔。与 yuan() 分开写，是为了让「存量」与「每笔」两类字段在字面上
            // 就能区分开 —— 光看 "516.00 元" 分不出是这一笔还是平均每笔。
            var yuanPer = function (x) { return Number(x).toFixed(2) + " 元/笔"; };
            // 总净盈亏是存量口径，能到 7 位数；核心区一行四格、每格只有 ~100px 宽，
            // 直接排 "3400000.00 元" 会把格子撑破。过万进「万元」、过百万进
            // 「百万元」，两级各缩 4 个数量级，最长也只 11 个字符。
            // 缩位规则**不在这里实现**：money() / moneyScale() 全局只有一份
            // （见下方「金额缩位」一节），盈亏曲线纵轴调的是同一个 ——
            // 各写一份必然漂移，同一个数会在面板与轴上各给一种单位。
            // 只有总净盈亏走这套：期望值 / 平均每笔 / 最大单笔都是「每笔」量级，
            // 把 5000 元写成 "0.50 万元" 反而读不出数。
            var col = function (x) { return x >= 0 ? "#FF3C3C" : "#00F0F0"; };  // 涨红跌绿
            var num = function (x) { return x != null ? Number(x).toFixed(2) : "—"; };
            var html = "";
            // 统计口径标识（置于最顶，先于曲线与核心数）：一眼看出当前汇总数字
            // 是基于哪几类买卖点算的（用户取消勾选的某类其历史成交已被排除）。
            html += statsCaliberHtml(d);
            // 数据来源行（§3.10.5）：多实例下合并了哪些实例目录必须可见。
            html += statsSourcesHtml(d);
            // ① 曲线在上（对齐「市场量能」的 amo-chart 位置）
            html += '<canvas id="trade-equity-canvas"></canvas>';
            // ② 一行四格核心数（对齐「市场量能」的 amo-stats）
            // 盈利因子（总盈 ÷ 总亏）与盈亏比同属「策略整体质量」口径，
            // 提到核心区与总净盈亏 / 实际胜率 / 盈亏比并列；明细区不再重复这一行。
            html += '<div class="stats-hero">';
            html += '<div class="stats-cell"><span class="stats-label">总净盈亏</span><span class="stats-value" style="color:' + col(d.total_net) + '">' + money(d.total_net) + '</span></div>';
            html += '<div class="stats-cell"><span class="stats-label">实际胜率</span><span class="stats-value">' + pct(d.win_rate) + '</span></div>';
            html += '<div class="stats-cell"><span class="stats-label">盈亏比(赔率)</span><span class="stats-value">' + num(d.pl_ratio) + '</span></div>';
            html += '<div class="stats-cell"><span class="stats-label">盈利因子</span><span class="stats-value">' + num(d.profit_factor) + '</span></div>';
            html += '</div>';
            // ③ 明细行
            html += '<div class="stats-rows">';
            // 品种：统计口径是「整个期货品种」（同品种多月份合并），所以这里只给
            // 品种键（IF / IH / AU…）。不列合约名 —— 一旦列出 CFFEX.IF2612 这种写法，
            // 「品种合计」就会被读成「某一个合约的战绩」。
            if (d.symbol_key) {
                html += '<div class="stats-row"><span class="stats-label">期货品种</span><span class="stats-value" style="font-size:11px;text-align:right">' + statsEsc(d.symbol_key) + '</span></div>';
            }
            html += '<div class="stats-row"><span class="stats-label">成交笔数</span><span class="stats-value">' + count + '（胜 ' + d.wins + ' / 亏 ' + d.losses + (d.flat ? ' / 平 ' + d.flat : '') + '）</span></div>';
            // 类型胜负：按买卖点类型（0/1/2/3 类）拆胜/亏笔数，紧跟「成交笔数」之后、
            // 期望值之前（用户拍板：一眼看出每类买卖点的盈亏数量分布）。类型取自后端
            // compute_trade_stats 算好的 by_bsp_type（signal_key 中段=类型）；组里只有
            // 胜/亏（平手不计入）。净方向标：胜>亏 标「正」、亏>胜 标「负」、
            // 持平不标 —— 方便一眼看出哪类是净亏来源。
            // 布局：四段各写成一个独立的 <span class="stats-bsp-seg">，父行
            // .stats-bsp-row 用 flex + justify-content:space-between ——
            // 0类贴左、3类贴右、中间 1类/2类 等间距分布（用户拍板：不要挤在
            // 左边）。**不要**退回"一个 span + 段间空格"的老写法：面板一窄，
            // 那几个空格就撑不住间距，四段会连成一串读不出来；靠 flex 均分则
            // 与面板宽度无关。弹窗也因此**不加宽**，保持 440px。
            var bbs = d.by_bsp_type || {};
            html += '<div class="stats-row stats-bsp-row">';
            for (var bt = 0; bt <= 3; bt++) {
                var bg = bbs[String(bt)] || {wins: 0, losses: 0};
                var btag = bg.wins > bg.losses ? "正" : (bg.losses > bg.wins ? "负" : "");
                html += '<span class="stats-bsp-seg">' + bt + '类' + btag + '(胜' + bg.wins + '/亏' + bg.losses + ')</span>';
            }
            html += '</div>';
            // 期望值 = win_rate*avg_win + loss_rate*avg_loss = 总净盈亏 ÷ 总笔数，
            // 量纲就是「元/笔」，所以数值后面必须缀上「/笔」—— 否则它与上面的
            // 总净盈亏只差一个数字，读的人无从判断哪个是总量、哪个是每笔。
            html += '<div class="stats-row"><span class="stats-label">期望值</span><span class="stats-value" style="color:' + col(d.expectancy) + '">' + yuanPer(d.expectancy) + '</span></div>';
            // 这两个数就是「盈亏比(赔率)」的两个分量（pl_ratio = avg_win / |avg_loss|），
            // 标签必须写明「每笔」—— 光写「平均盈利」会被读成总量口径，与盈利因子混淆。
            // 后半截只写「亏损」不重复「平均每笔」：主语已由前半截给出，再写一遍
            // 只是把标签撑长 —— 明细区一格放不下就折行，右侧的值会被挤走。
            html += '<div class="stats-row"><span class="stats-label">平均每笔盈利/亏损</span><span class="stats-value"><span style="color:#FF3C3C">' + yuan(d.avg_win) + '</span> / <span style="color:#00F0F0">' + yuan(d.avg_loss) + '</span></span></div>';
            // 最大单笔盈亏合成一行：这两个数本来就是一对（最好的单笔 / 最坏的单笔），
            // 合成一行后与上面「平均每笔盈利/亏损」同构，也省下一行高度。
            // 同样不给发生时间 —— 这一格回答的是"最好/最坏会到多少"，时间是复盘表格里的事。
            html += '<div class="stats-row"><span class="stats-label">最大单笔盈利/亏损</span><span class="stats-value"><span style="color:#FF3C3C">' + yuan(d.max_win.net_cash) + '</span> / <span style="color:#00F0F0">' + yuan(d.max_loss.net_cash) + '</span></span></div>';
            html += statsReadWarningHtml(d);
            html += '</div>';
            if (_writeStatsHtml(html)) drawEquityCurve(d.equity_curve || []);
        }

        // ── 金额缩位：不过万 → 元，过万 → 万元，过百万 → 百万元 ──
        // 唯一实现。统计面板的「总净盈亏」与盈亏曲线**纵轴刻度**都调这里：
        // 两处各写一份必然漂移，同一个数会在面板写"3.40 万元"、在轴上写"340万"，
        // 读的人会当成两个口径。
        function moneyScale(v) {
            var a = Math.abs(Number(v));
            if (!isFinite(a)) a = 0;
            if (a >= 1e6) return { div: 1e6, unit: "百万元" };
            if (a >= 1e4) return { div: 1e4, unit: "万元" };
            return { div: 1, unit: "元" };
        }

        // 单个金额 → 字面量（固定 2 位小数），面板字段用。
        // 纵轴刻度**不用**它：轴的小数位数要跟着刻度步长走 —— 步长 5000 时
        // "0.00 / 0.50 / 1.00 万元"多出来的那两位是纯噪声，见 eqAxisNum。
        function money(x) {
            var v = Number(x), sc = moneyScale(v);
            return (v / sc.div).toFixed(2) + " " + sc.unit;
        }

        // ── 盈亏曲线坐标：刻度 / 数字 / 日期 ──
        // 纵轴"好看刻度"：步长取 1/2/5×10^k，一来刻度值都是整数好读，二来
        // 0 必然落在刻度上 —— 0 是盈与亏的分界，必须能一眼对上。
        // want = 期望条数；实际会多出 ≤2 条，因为首尾要凑到整步长上。
        function eqAxisTicks(minV, maxV, want) {
            var span = maxV - minV;
            if (!(span > 0)) return [minV];
            var raw = span / Math.max(2, want);
            var mag = Math.pow(10, Math.floor(Math.log10(raw)));
            var k = raw / mag;
            var step = (k <= 1 ? 1 : k <= 2 ? 2 : k <= 5 ? 5 : 10) * mag;
            var lo = Math.floor(minV / step) * step;
            var hi = Math.ceil(maxV / step) * step;
            var out = [];
            // 上限 9 条兜底：want 与 span 都异常时也不至于把画布画满
            for (var i = 0; i <= 9; i++) {
                var v = lo + i * step;
                if (v > hi + step * 1e-6) break;
                out.push(Math.abs(v) < step * 1e-9 ? 0 : v);   // 消掉 -0
            }
            return out;
        }

        // 纵轴刻度数字：带单位，单位与「总净盈亏」同一套缩位（元 → 万元 →
        // 百万元，见 moneyScale）。sc 由**整条轴的量级**选定、全轴共用一个单位 ——
        // 若逐条各自判档，一条轴上会出现"0 元 / 50.00 万元 / 1.00 百万元"
        // 这种同轴混单位，刻度之间反而没法直接比大小。
        // step 决定小数位数：位数按"能把这个步长写准"来定 —— 步长 0.25 百万元
        // 若只给 1 位小数，0.25/0.5/0.75 会被写成 0.3/0.5/0.8（刻度值全是错的）。
        function eqAxisNum(v, step, sc) {
            var div = (sc && sc.div) || 1, unit = (sc && sc.unit) || "元";
            var q = Math.abs(step || 0) / div, dec = 0;
            while (dec < 6
                   && Math.abs(q * Math.pow(10, dec) - Math.round(q * Math.pow(10, dec))) > 1e-6) {
                dec++;
            }
            var nv = v / div;
            if (Math.abs(nv) < 1e-9) nv = 0;   // 消掉 -0（"-0 元"）
            var s = nv.toFixed(dec);
            // 步长带小数时取到的刻度仍可能是整数（0 / 0.5 / 1）—— 整数别拖
            // ".0"，否则 0 会写成 "0.0"。
            if (dec > 0) s = s.replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
            return s + " " + unit;
        }

        // 横轴标签：与「市场量能」面板同源 —— 日期串直接交给它的 fmtAxisDate
        // （"YYYY-MM-DD" → "YY-MM-DD"），两个面板的日期写法因此不会各走各的。
        // wantTime=true（整条曲线都在同一天）时改给 "HH:MM" —— 同一天里并排
        // 三个 "26-09-18" 位置是有了、信息量为零；日内数据真正能区分的是时刻。
        // 解析不出来就返回空串 → 那根刻度只画线不画字（曲线本身照画，
        // 不能因为一行坏数据让整条轴变空白）。
        function eqAxisDate(s, wantTime) {
            var m = /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}))?/
                .exec(String(s == null ? "" : s));
            if (!m) return "";
            if (wantTime && m[4]) return m[4] + ":" + m[5];
            return fmtAxisDate(m[1] + "-" + m[2] + "-" + m[3]);
        }

        function drawEquityCurve(curve) {
            var cv = document.getElementById("trade-equity-canvas");
            if (!cv || !curve.length) return;
            // 用 body（含 14px 左右内边距）反推可用宽度，避免 440px 卡片里出现横向滚动条。
            var box = cv.parentNode || document.getElementById("stats-panel");
            var w = Math.max(240, ((box ? box.clientWidth : 0) || 300) - 28);
            var h = 240;
            var dpr = window.devicePixelRatio || 1;
            var n = curve.length;
            // 尺寸与数据都未变则跳过重绘：给 canvas.width 赋值会清空画布，重复调用会让曲线闪动。
            // key 存在 canvas 自身 dataset 上，故每次重建 DOM（新 canvas 无 key）仍会正常绘制一次。
            var key = w + "x" + h + "@" + dpr + "#" + n + ":"
                + curve[0].cumulative + ">" + curve[n - 1].cumulative;
            if (cv.dataset && cv.dataset.drawnKey === key) return;
            if (cv.dataset) cv.dataset.drawnKey = key;
            cv.width = w * dpr; cv.height = h * dpr;
            cv.style.width = w + "px"; cv.style.height = h + "px";
            var ctx = cv.getContext("2d");
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.clearRect(0, 0, w, h);

            // 只收有限值：某一笔的 cumulative 若是 NaN/undefined，丢掉该点即可；
            // 放它进 max/min 会把整条轴与曲线一起算成 NaN —— 那样画布全空白且不报错。
            var seq = [];
            for (var i = 0; i < n; i++) {
                var v = Number(curve[i].cumulative);
                if (isFinite(v)) seq.push({ i: i, v: v });
            }
            if (!seq.length) return;
            var vals = seq.map(function (p) { return p.v; }).concat([0]);
            var maxV = Math.max.apply(null, vals), minV = Math.min.apply(null, vals);
            if (maxV === minV) { maxV += 1; minV -= 1; }

            // 纵轴刻度：轴范围直接用刻度边界（曲线因此永远贴轴走，不会顶出可视区）
            ctx.font = "10px system-ui";
            var ticks = eqAxisTicks(minV, maxV, 4);
            var lo = ticks[0], hi = ticks[ticks.length - 1];
            // 刻度步长：小数位数由它决定（ticks 至少两条，见 eqAxisTicks）
            var step = ticks.length > 1 ? ticks[1] - ticks[0] : 0;
            var range = hi - lo;
            // 纵轴单位：按**整条轴的量级**选一档（元 / 万元 / 百万元），全轴统一。
            // 取首尾刻度的绝对值里大的那个 —— 刻度边界已经把数据包住了，
            // 所以这就是这条轴上会出现的最大的数。
            var sc = moneyScale(Math.max(Math.abs(lo), Math.abs(hi)));
            // 左留白按最宽的那个刻度值**实测**宽度算：写死 46px 时
            // 7 位数（"-1200000" 宽 45.4px，右对齐贴 x=42）会把负号切掉。
            // 现在标签还带单位（"3.40 百万元"约 60px），更得实测。
            var labW = 0;
            for (var t = 0; t < ticks.length; t++) {
                labW = Math.max(labW, ctx.measureText(eqAxisNum(ticks[t], step, sc)).width);
            }
            var padL = Math.ceil(labW) + 12, padR = 10, padT = 12, padB = 30;
            var plotW = Math.max(40, w - padL - padR), plotH = h - padT - padB;
            function yOf(v) { return padT + plotH * (1 - (v - lo) / range); }
            function xOf(idx) { return padL + (n <= 1 ? plotW / 2 : plotW * idx / (n - 1)); }
            var y0 = yOf(0);

            // ① 网格 + 纵轴刻度值 + 纵轴线
            ctx.lineWidth = 1; ctx.textBaseline = "middle"; ctx.textAlign = "right";
            ctx.strokeStyle = "#122a52";
            for (var g = 0; g < ticks.length; g++) {
                var gy = yOf(ticks[g]);
                ctx.beginPath(); ctx.moveTo(padL, gy); ctx.lineTo(w - padR, gy); ctx.stroke();
            }
            ctx.beginPath(); ctx.moveTo(padL, padT); ctx.lineTo(padL, padT + plotH); ctx.stroke();
            ctx.fillStyle = "#8892b0";
            for (var g2 = 0; g2 < ticks.length; g2++) {
                ctx.fillText(eqAxisNum(ticks[g2], step, sc), padL - 6, yOf(ticks[g2]));
            }

            // ② 0 轴：曲线跨 0 时单独标出；单边行情下 0 就是最外侧那条网格线
            //    （旧版无论何时都再画一条 0 虚线 + 一个"0"文字，于是 0 被画两遍）
            if (lo < 0 && hi > 0) {
                ctx.strokeStyle = "#888"; ctx.setLineDash([4, 3]);
                ctx.beginPath(); ctx.moveTo(padL, y0); ctx.lineTo(w - padR, y0); ctx.stroke();
                ctx.setLineDash([]);
            }

            // ③ 曲线与 0 轴之间的面积，再压曲线本身
            var j;
            ctx.beginPath();
            ctx.moveTo(xOf(seq[0].i), y0);
            for (j = 0; j < seq.length; j++) ctx.lineTo(xOf(seq[j].i), yOf(seq[j].v));
            ctx.lineTo(xOf(seq[seq.length - 1].i), y0);
            ctx.closePath();
            ctx.fillStyle = "rgba(255,215,0,0.10)"; ctx.fill();
            ctx.beginPath();
            for (j = 0; j < seq.length; j++) {
                var cx = xOf(seq[j].i), cy = yOf(seq[j].v);
                if (j === 0) ctx.moveTo(cx, cy); else ctx.lineTo(cx, cy);
            }
            ctx.strokeStyle = "#FFD700"; ctx.lineWidth = 1.5; ctx.stroke();

            // ④ 横轴：轴线 + 3 根刻度线 + 3 个日期（首 / 中 / 尾）
            //    条数固定 3，与「市场量能」面板同一口径 —— 横轴是「第几笔」，
            //    笔数只决定点与点的间距、不决定标签条数。1000 笔时落点仍是
            //    index 0 / 499 / 999，与 5 笔时的 0 / 2 / 4 完全同构，
            //    不会随笔数增长把横轴挤成一团。
            var baseY = padT + plotH;
            ctx.strokeStyle = "#2a3f6b"; ctx.lineWidth = 1;
            ctx.beginPath(); ctx.moveTo(padL, baseY); ctx.lineTo(w - padR, baseY); ctx.stroke();
            // 整条曲线落在同一个自然日 → 横轴给时刻而不是日期
            var day0 = String(curve[0].exit_at || "").slice(0, 10);
            var sameDay = !!day0 && day0 === String(curve[n - 1].exit_at || "").slice(0, 10);
            var mid = Math.floor((n - 1) / 2);
            var marks = (n <= 1) ? [0] : [0, mid, n - 1];
            var seen = {}, lastTxt = null;
            for (var li = 0; li < marks.length; li++) {
                var idx = marks[li];
                if (seen[idx]) continue;   // n=2 时 mid=0 与首刻度重合，去掉
                seen[idx] = 1;
                var lx = xOf(idx);
                ctx.strokeStyle = "#2a3f6b";
                ctx.beginPath(); ctx.moveTo(lx, baseY); ctx.lineTo(lx, baseY + 4); ctx.stroke();
                var dTxt = eqAxisDate(curve[idx].exit_at, sameDay);
                if (!dTxt) continue;
                if (dTxt === lastTxt) continue;   // 与前一个刻度同字 → 不重复画
                lastTxt = dTxt;
                // 首标签左对齐、尾标签右对齐（贴着绘图区边缘走，因此不会越界），
                // 中间的居中；只画一笔时居中。
                ctx.textAlign = (n === 1) ? "center"
                    : (idx === 0 ? "left" : (idx === n - 1 ? "right" : "center"));
                ctx.fillStyle = "#8892b0";
                ctx.fillText(dTxt, lx, baseY + 15);
            }

            // ⑤ 末端数值：回答"现在累计到多少"。靠右时就翻到点的左侧
            //    —— 旧版固定向右排，7 位数会被画布右缘裁掉（实测裁 7.4px）。
            var lastV = seq[seq.length - 1].v;
            var lastX = xOf(seq[seq.length - 1].i), lastY = yOf(lastV);
            // 末端值就是当前的累计净盈亏，与面板「总净盈亏」是同一个数
            // （TradeStats.py:197 total_net = Σ净盈亏；:213-222 cumulative 逐笔累加
            // 全部成交）—— 所以这里调的就是面板那个 money()，两处字面必然一致：
            // 曲线末端写"3.40 百万元"、面板也写"3.40 百万元"，不会一边缩位一边不缩。
            var tag = money(lastV);
            var tagW = ctx.measureText(tag).width;
            var tagLeft = (lastX + 8 + tagW <= w - padR);
            ctx.textAlign = tagLeft ? "left" : "right";
            ctx.fillStyle = lastV >= 0 ? "#FF3C3C" : "#00F0F0";
            ctx.beginPath(); ctx.arc(lastX, lastY, 2.5, 0, Math.PI * 2); ctx.fill();
            ctx.fillText(tag, tagLeft ? lastX + 8 : lastX - 8,
                Math.max(padT + 7, Math.min(padT + plotH - 7, lastY)));
            ctx.textBaseline = "alphabetic";
        }

        function updateSlider() {
            // 双窗口模式下，使用激活窗口的数据
            const data = (isDualWindow && activeDualWindow === 'sub' && dualSubData) ? dualSubData : chartData;
            const vo = (isDualWindow && activeDualWindow === 'sub') ? dualSubViewOffset : viewOffset;
            const vc = (isDualWindow && activeDualWindow === 'sub') ? dualSubViewCount : viewCount;
            if (!data || !data.klines.length) return;
            const track = document.getElementById("slider-track");
            const win = document.getElementById("slider-window");
            const label = document.getElementById("slider-label");
            const totalKlines = data.klines.length;
            const trackWidth = track.clientWidth;
            if (trackWidth <= 0) return;

            const windowWidth = Math.max(10, (vc / totalKlines) * trackWidth);
            const maxOffset = Math.max(0, totalKlines - vc);
            const windowLeft = (vo / totalKlines) * trackWidth;

            win.style.width = windowWidth + "px";
            win.style.left = Math.max(0, Math.min(windowLeft, trackWidth - windowWidth)) + "px";

            const displayCount = Math.round(vc);
            const displayOffset = Math.round(vo);
            const startIdx = Math.max(0, displayOffset);
            const endIdx = Math.min(totalKlines - 1, startIdx + displayCount - 1);
            const startDate = data.klines[startIdx].date.slice(0, 10);
            const endDate = data.klines[endIdx].date.slice(0, 10);
            const globalStart = Math.max(0, Math.floor(vo));
            const globalEnd = Math.min(totalKlines, globalStart + vc);
            const visBis = data.bis.filter(bi => {
                const si = data.klines.findIndex(k => k.date === bi.sdt);
                return si >= globalStart && si < globalEnd;
            });
            const visFxs = data.fxs.filter(fx => {
                const fi = data.klines.findIndex(k => k.date === fx.date);
                return fi >= globalStart && fi < globalEnd;
            });
            const visZs = data.zs.filter(zs => {
                const si = data.klines.findIndex(k => k.date === zs.sdt);
                return si >= globalStart && si < globalEnd;
            });
            const winLabel = isDualWindow ? (activeDualWindow === 'sub' ? '[下窗] ' : '[上窗] ') : '';
            label.textContent = winLabel + startDate + " - " + endDate + "   [K线]: " + displayCount + "/" + totalKlines + "   [分型]: " + visFxs.length + "/" + data.fxs.length + "   [笔]: " + visBis.length + "/" + data.bis.length + "   [中枢]: " + visZs.length + "/" + data.zs.length;
        }




// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] BacktestPanel —— 股票态「回测」面板（设计文档 §4）
//   · 按钮复用 #btn-stats：股票态文案「回测」、期货态「统计」（§4.1 —— 股票/期货
//     是**同一个按钮的两种市场态**，不是两个 DOM）。统计面板的数据源是期货自动下单
//     的成交账本（state.db），股票态本来就没有可看的东西 ⇒ 改名零功能损失（§4.2/Q7）。
//   · 数据来源 = 当前页面**加载序列** chartData.klines（**不是**视口
//     getVisibleKlines()）：后端按它跑一遍 ⇒ 区间天然「所见即所测」，
//     不需要另传 [L, R]（§4.4）。
//   · 不落盘（Q8 定案）：纯请求-响应；报告 / CSV 导出留给 CLI 批跑。
//   · 双窗态护栏（§4.4 前端护栏 ①）：回测只复刻**单窗口径**，双窗时禁用按钮并说明
//     原因 —— 不加护栏的话，用户会拿到与图上不一致的数字，且没有任何东西告诉他
//     那是「本次未启用区间套」的配置差异。
// ══════════════════════════════════════════════════════════════════

        var _btSeq = 0;          // 过期响应丢弃：切标的/周期后，在途的旧结果不得覆盖新结果
        var _btBtnLabel = null;  // 按钮文案缓存：render() 是热路径，文案未变就不碰 DOM

        window.toggleBacktestPanel = function() {
            var panel = document.getElementById("bt-panel");
            if (!panel) return;
            if (panel.classList.contains("show")) { closeBacktestPanel(); return; }
            panel.classList.add("show");
            runBacktest();
        };

        window.closeBacktestPanel = function() {
            var panel = document.getElementById("bt-panel");
            if (panel) panel.classList.remove("show");
        };

        // 按钮文案 + 双窗护栏同步（在 render() 里调；文案未变则不写 DOM）。
        // 放在 render() 而不是"加载完成回调"：市场态还随 freq 切换 / 复盘进出而变，
        // 散在多个调用点必然漏一处，而 render() 是所有这些路径的公共下游。
        function syncStatsButtonLabel() {
            var btn = document.getElementById("btn-stats");
            if (!btn || typeof chartData === "undefined" || !chartData || !chartData.meta) return;
            var futures = isFuturesMode();
            var label = futures ? "统计" : "回测";
            if (_btBtnLabel !== label) {
                // 市场态切换：两面板占同一屏位，同时 show 会叠在一起 ⇒ 收掉不适用的那个。
                // 首次同步（_btBtnLabel === null）跳过关闭动作：此时两面板本来就是初始
                // 隐藏态，且首屏 render() 可能早于 window.close*Panel 的赋值执行。
                if (_btBtnLabel !== null) {
                    if (futures) closeBacktestPanel(); else closeStatsPanel();
                }
                btn.textContent = label;
                _btBtnLabel = label;
            }
            var dual = (!futures && isDualWindow);
            btn.disabled = dual;
            btn.title = dual ? "当前为双窗态，回测只支持单窗口径 —— 请先切回单窗"
                             : (futures ? "" : "回测当前页面标的与周期（区间所见即所测）");
        }

        // 买卖点类型勾选（与自动下单 / 成交统计 / 股票扫描共用同一份 bspFilter，
        //   §4.7.3）：
        //   全勾 = 未启用过滤 → 不传 bsp_types（后端 None = 全放行）；
        //   四类全不勾 → 传空串（后端 "" = 全部过滤掉）。二者是**不同语义**，
        //   合并会让"全不勾"静默变成"全放行"，恰好相反。
        //   消费方 = 单页「回测」+ 扫描的「买/卖点」与「回测」两个模式；三者
        //   取的是同一个函数的返回值，故过滤口径不会漂移。
        function _btBspTypes() {
            var on = ["0", "1", "2", "3"].filter(function (t) { return !!bspFilter[t]; });
            return on.length === 4 ? null : on.join(",");
        }

        function _btWrite(html) {
            var box = document.getElementById("bt-content");
            if (box) box.innerHTML = html;
        }

        // 涨红跌青：正负两色**直接引用副图常量**（COLORS.up / COLORS.macdDown），
        //   不写字面量 —— 面板里同屏就有 MACD 柱，两处一旦各写一份，改一处就漂移。
        function _btCol(x) { return Number(x) >= 0 ? COLORS.up : COLORS.macdDown; }
        // `_btNA`（指数页「不适用」徽章）已随 2026-10-06「指数当个股」拍板删除：
        //   字段与个股完全一致地下发与渲染，不再有任何「不适用」分流；指数的假设
        //   由口径披露行说明（前端横幅 + Report.caliber_lines；面板底部 disclosures 不追加）。
        // 2026-10-06 补充裁定：正值**不带 + 号**（红/灰都不带）—— 正负由颜色表达，
        //   符号再表达一遍是冗余；负数自带的 `-` 号保留。
        function _btPct(x, nd) {
            if (x === null || x === undefined) return "—";
            var v = Number(x);
            return v.toFixed(nd === undefined ? 2 : nd) + "%";
        }
        function _btNum(x, nd) {
            if (x === null || x === undefined) return "—";
            var v = Number(x);
            return v.toFixed(nd === undefined ? 3 : nd);
        }
        // 金额 → 万元（保留 2 位、去尾零：50000 → "5 万元"，53396 → "5.34 万元"）。
        //   面板上的金额只有两处（目标成交额 / 最大成交额），量级都在 5 万上下 ——
        //   用「元」得数位数、用「亿元」又全变成 0.0x，万元是唯一读得顺的档。
        //   不复用 `_btNum`：金额与倍数/R 是两种量纲，格式各写各的。
        function _btWan(x) {
            if (x === null || x === undefined) return "—";
            var s = (Number(x) / 10000).toFixed(2);
            s = s.replace(/\.?0+$/, "");
            return s + " 万元";
        }

        function runBacktest() {
            if (!chartData || !chartData.meta || !chartData.meta.symbol) {
                _btWrite('<div class="stats-row"><span class="stats-value">无标的上下文</span></div>');
                return;
            }
            var klines = chartData.klines || [];
            if (!klines.length) {
                _btWrite('<div class="stats-row"><span class="stats-value">当前页面无 K 线数据</span></div>');
                return;
            }
            var symbol = chartData.meta.symbol;
            var body = { code: symbol, freq: currentFreq, klines: klines };
            var types = _btBspTypes();
            if (types !== null) body.bsp_types = types;

            var seq = ++_btSeq;
            _btWrite('<div class="stats-loading" style="padding:8px;color:#a8b2d1;">回测中…（'
                + klines.length + ' 根 ' + statsEsc(String(currentFreq)) + '）</div>');
            fetch("/api/stocks/" + encodeURIComponent(symbol) + "/backtest", {
                method: "POST",
                cache: "no-store",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(body)
            })
                .then(function (r) {
                    return r.json().then(function (d) {
                        if (!r.ok) throw new Error((d && d.detail) || ("HTTP " + r.status));
                        return d;
                    });
                })
                .then(function (d) {
                    if (seq !== _btSeq) return;      // 过期响应丢弃
                    renderBacktest(d);
                })
                .catch(function (err) {
                    if (seq !== _btSeq) return;
                    _btWrite('<div class="stats-row"><span class="stats-value">回测失败：'
                        + statsEsc(err && err.message ? err.message : String(err)) + '</span></div>');
                });
        }

        function renderBacktest(d) {
            var s = d.summary || {}, run = d.run || {}, cal = d.caliber || {}, tgt = d.target || {};
            // 出场原因三选一（止损 / 保本 / 跟踪止盈）的文案由**后端下发**
            //   （SSOT = Backtest/Report.py::exit_reason_labels，与 `python -m Backtest.Runner`
            //   的控制台摘要同一份）。前端不硬编码任何 reason 文案；查不到的 key **原样显示**
            //   —— 宁可露出一个英文标识符，也不要把没见过的原因静默吞掉。
            var reasonLabels = d.exit_reason_labels || {};
            var reasonLegend = d.exit_reason_legend || {};
            var html = "";

            // ① 口径标识置顶（口径先行：先说清这几个数字是在什么口径下算的）
            if (cal.bsp_types !== null && cal.bsp_types !== undefined) {
                html += '<div class="stats-row" style="background:rgba(255,176,32,0.10);'
                    + 'border-left:3px solid #FFB020;padding:4px 6px;margin-bottom:6px;'
                    + 'font-size:11px;color:#FFB020;">已按「买卖点类型」勾选做事前过滤：'
                    + statsEsc(cal.bsp_types || "（全不勾）") + ' 类</div>';
            }

            // ①b 指数标识（2026-10-06 拍板「指数当个股」）：字段与个股完全一致，
            //     不再有任何「不适用」分流；横幅只披露假想假设本身。
            //     判定不在前端做（前端只看后端 `is_index`）—— 页面级 SSOT 是
            //     `App.AppUtils.is_index`（含 88xx 板块指数 / ds 扩展指数 / hk 字母
            //     代码），**不是**取数层的 `DataAPI.TdxAPI._is_index_code`（那只认
            //     A 股指数段，漏 88xxxx）。前端复制一份必然漂移。
            var isIndex = !!(tgt.is_index || cal.is_index);
            if (isIndex) {
                html += '<div class="stats-row" style="background:rgba(0,240,240,0.10);'
                    + 'border-left:3px solid #00F0F0;padding:4px 6px;margin-bottom:6px;'
                    + 'font-size:11px;color:#5fd7de;">指数按个股假想：1点=1元、'
                    + '1手=100股、费率同个股（示意值，看信号质量）</div>';
            }

            // ② 核心区：一行五格（对齐「成交统计」面板的 .stats-hero）
            //   2026-10-06 统计口径统一轮（v2.1 定案）：六格 → 五格 —— 「净收益率(均)」
            //   （含浮口径）删除、期望值(R) 改为「期望值(%/笔)」：四指标（胜率 / 盈亏比 /
            //   盈利因子 / 期望值）一律**已实现**口径、未平仓笔不进任何分子分母，与期货
            //   「期望值(元/笔)」同构不同单位。期望值(%/笔) = 每笔净收益率% 的等权平均
            //   （`avg_net_return_pct`），保留 2 位小数。
            //   `bt-hero` 是给 CSS 的钩子：五格仍比期货统计面板的四格挤一格，
            //   保留这一处降一号标签字号（见 app.css 的 `.bt-hero` 规则）。
            html += '<div class="stats-hero bt-hero">';
            html += '<div class="stats-cell"><span class="stats-label">交易笔数</span><span class="stats-value">'
                + run.filled + '</span></div>';
            html += '<div class="stats-cell"><span class="stats-label">胜率</span><span class="stats-value">'
                + (s.win_rate === null || s.win_rate === undefined
                    ? "—" : (Number(s.win_rate) * 100).toFixed(1) + "%") + '</span></div>';
            html += '<div class="stats-cell"><span class="stats-label">盈亏比</span><span class="stats-value">'
                + _btNum(s.profit_loss_ratio, 3) + '</span></div>';
            html += '<div class="stats-cell"><span class="stats-label">盈利因子</span><span class="stats-value">'
                + _btNum(s.profit_factor, 3) + '</span></div>';
            html += '<div class="stats-cell"><span class="stats-label">期望值(%/笔)</span><span class="stats-value" style="color:'
                + _btCol(s.avg_net_return_pct) + '">' + _btPct(s.avg_net_return_pct) + '</span></div>';
            html += '</div>';

            // ③ 明细行
            //   标的显示**股票名**（2026-10-06 用户裁定）：`chartData.meta.name` 就是页面
            //   标题一直在用的那份；仅当它与本次响应的标的**同一个**时才替换（防串标的）。
            //   取不到名字就回落代码 —— 宁可显示 sh600036，也不要留一个空标签。
            var _dispName = statsEsc(tgt.code || "");
            if (typeof chartData !== "undefined" && chartData && chartData.meta
                && chartData.meta.name && chartData.meta.symbol === tgt.code) {
                _dispName = statsEsc(chartData.meta.name);
            }
            html += '<div class="stats-rows">';
            html += '<div class="stats-row"><span class="stats-label">标的 / 周期</span><span class="stats-value">'
                + _dispName + ' · ' + statsEsc(tgt.freq_label || "") + '</span></div>';
            html += '<div class="stats-row"><span class="stats-label">区间 / K线</span><span class="stats-value">'
                + statsEsc((tgt.date_from || "") + " ~ " + (tgt.date_to || "")) + '（' + tgt.bars + ' 根）</span></div>';
            // 仓位口径两项（§5.4d-quater：报告必须披露放大倍数）
            //   2026-10-06 用户裁定：金额一律用**万元** —— `50000 元` 要数位数，
            //   `5 万元` 一眼读出来。行序 = 目标成交额 → 最大成交额。
            //   同日补充裁定：①「最小申报 / 借道笔数」行删除（`min_lot` /
            //   `min_lot_derived_trades` 照常下发，CLI 摘要照印）；②「最大单笔放大」
            //   10-06 改名「实际成交额」、10-07 再改「最大成交额」—— 值格式不变
            //   （倍数（万元））；语义 = N 笔里实际成交额最大的那一笔（各用各的入场价）。
            //   v2.2（指数当个股）：指数不再「不适用」，照常显示（上证 3842 点的
            //   放大倍数 ≈ 7.7 倍，如实披露 —— 假设本身由口径行说明）。
            html += '<div class="stats-row"><span class="stats-label">目标成交额</span><span class="stats-value">'
                + (cal.target_amount === undefined || cal.target_amount === null
                    ? "—" : _btWan(cal.target_amount)) + '</span></div>';
            html += '<div class="stats-row"><span class="stats-label">最大成交额</span><span class="stats-value">'
                + ((cal.max_notional_multiple === null || cal.max_notional_multiple === undefined
                    ? "—" : Number(cal.max_notional_multiple).toFixed(2) + " 倍")
                   + '（' + _btWan(cal.max_notional) + '）') + '</span></div>';
            html += '<div class="stats-row"><span class="stats-label">胜负平</span><span class="stats-value">'
                + '胜 ' + s.w + ' / 亏 ' + s.l + ' / 平 ' + s.e + (s.u ? ' / 未平 ' + s.u : '') + '</span></div>';
            // 「平均持仓 / 最好·最差 R」行 2026-10-06 用户裁定**移除**：样本少时
            //   "仅 1 笔已平仓，最好＝最差"这类说明比信息本身还长。数据仍在
            //   summary（avg_bars_held / max_win_r / max_loss_r）里照常下发，
            //   CLI 摘要照印 —— 只是面板不再占一行版面。
            // 「首见信号 / 拒收 / 过滤」行同日裁定移除：这三个计数是
            //   引擎内部口径（`首见 = 过滤 + 拒收 + 开仓笔数`），与页面上画出来的买卖点
            //   对不上（图上只画勾选的类型），摆在面板里只会引出"为什么你说是 5 个、
            //   我只看得到 3 个"这类问题。数据仍在 `run` 里照常下发（CLI 摘要照印），
            //   谁要谁取，不再占用面板版面。

            // 「类型拆解（0类 1笔·均R +2.1）」行同日裁定**移除**：逐笔明细已逐行
            //   给出类型与 R 倍数，分组均值在单类型样本下是同义反复。
            //   `by_bsp_type` 照常下发，CLI 摘要照印 —— 只是面板不再占一行。
            // 出场原因（三选一）：三个枚举**恒显示**，即使某类 0 笔 —— 面板要看的是
            //   "这三条路各走了几次"，没触发过的那条不出现，就看不出来"这轮压根没走过保本"。
            var byReason = d.by_reason || {};
            var reasonKeys = Object.keys(reasonLabels);
            // 后端映射里没有、但桶里真出现过的 key 追加在后（不静默丢）
            Object.keys(byReason).sort().forEach(function (k) {
                if (reasonKeys.indexOf(k) < 0) reasonKeys.push(k);
            });
            if (reasonKeys.length) {
                // 计数行用**短名**（2026-10-06 用户裁定）：跟踪止盈 → 跟踪。
                //   只缩这一行 —— 逐笔明细与后端 `exit_reason_labels` 仍是全名
                //   （那里"跟踪止盈"是规则身份，缩成"跟踪"反而不知道在跟踪什么）。
                var _rShort = { "跟踪止盈": "跟踪" };
                var reasonTxt = reasonKeys.map(function (k) {
                    var n = (byReason[k] || {}).n || 0;
                    var lg = reasonLegend[k];
                    var _nm = _rShort[reasonLabels[k] || k] || reasonLabels[k] || k;
                    return '<span' + (lg ? ' title="' + statsEsc(lg) + '"' : '')
                        + ' style="cursor:' + (lg ? 'help' : 'default') + '">'
                        + statsEsc(_nm) + ' ' + n + '</span>';
                }).join('<span style="color:#4a5165"> · </span>');
                html += '<div class="stats-row"><span class="stats-label">出场原因</span><span class="stats-value" style="font-size:11px">'
                    + reasonTxt + '</span></div>';
            }

            html += '</div>';

            // ④ 逐笔明细 —— **最新在上**（2026-10-06 补充裁定）：倒序渲染。
            //   编号按**显示位置**从 1 递增（2026-10-06 同日裁定：首行必须是 1，
            //   往下依次增大；trade_id 仍随数据下发，只作跨轮次稳定标识，
            //   不再直接当序号 —— 倒序显示时它会让首行顶着最大号，违反直觉）。
            var trades = (d.trades || []).slice().reverse();
            html += '<div class="stats-rows" style="margin-top:6px;">';
            html += '<div class="stats-row"><span class="stats-label">逐笔明细</span>'
                + '<span class="stats-value" style="font-size:11px;color:#a8b2d1;">' + trades.length + ' 笔</span></div>';
            html += trades.map(function (t, i) {
                var side = t.side === "long" ? "多" : "空";
                // 出场原因走**后端下发的映射**；未平仓笔没有原因（它还没出场）
                var reason = (t.exit_reason === null || t.exit_reason === undefined)
                    ? "" : (reasonLabels[t.exit_reason] || t.exit_reason);
                var metric;
                if (t.open) {
                    // 持仓中：盈亏 = 截止**最后一根 K 线收盘价**的浮动（后端按"假如以该价
                    //   平掉"估的，成本与已平仓笔同一套函数 ⇒ 两族数字可直接比）。
                    //   末尾标个「浮」—— 免得把还没落袋的浮动当成成交结果。
                    var tip = "截止 " + (tgt.date_to || "最新")
                        + " 收盘价 " + _btNum(t.unrealized_price, 3)
                        + " 的浮动盈亏（未平仓；成本按该价平仓估算）";
                    if (t.unrealized_net_return_pct === null
                        || t.unrealized_net_return_pct === undefined) {
                        metric = '<span title="' + tip + '" style="color:'
                            + _btCol(t.unrealized_r) + '">' + _btNum(t.unrealized_r, 2) + 'R</span>'
                            + '<span style="color:#8b93a7;font-size:10px;"> 浮</span>';
                    } else {
                        metric = '<span title="' + tip + '" style="color:'
                            + _btCol(t.unrealized_net_return_pct) + '">'
                            + _btPct(t.unrealized_net_return_pct) + ' ('
                            + _btNum(t.unrealized_r, 2) + 'R)</span>'
                            + '<span style="color:#8b93a7;font-size:10px;"> 浮</span>';
                    }
                } else if (t.net_return_pct === null || t.net_return_pct === undefined) {
                    // 净收益率缺失（notional 为 0 的病态样本）时只留 R —— 纯兜底分支：
                    //   v2.2 后指数与个股同形、净收益率族恒有值，此分支正常不再触发。
                    metric = '<span style="color:' + _btCol(t.r_multiple) + '">'
                        + _btNum(t.r_multiple, 2) + 'R</span>';
                } else {
                    metric = '<span style="color:' + _btCol(t.net_return_pct) + '">'
                        + _btPct(t.net_return_pct) + ' (' + _btNum(t.r_multiple, 2) + 'R)</span>';
                }
                // 行首 2026-10-06 用户裁定：`#1` → `1.`；序号 = **显示位置**（i+1，
                //   首行必为 1）；日期后插 `R=xx` =
                //   该笔**入场时冻结的风险距离**（`r_distance`，单位元，
                //   `max(结构距离, atr_sl_multiple×ATR)`）—— 右端的 (+2.19R) 是"赚了几个 R"，
                //   这里的 R=0.66 是"1R 有多大"，一个是分母一个是商，缺一读不懂。
                //   未平仓笔同样有（入场那一刻就定了），故两支都显示。
                var _rd = (t.r_distance === null || t.r_distance === undefined)
                    ? "—" : Number(t.r_distance).toFixed(2);
                return '<div class="stats-row" style="font-size:11px;">'
                    + '<span class="stats-label">' + (i + 1) + '. ' + side + ' ' + statsEsc(t.bsp_type) + '类 '
                    + statsEsc(t.entry_date) + ' → ' + statsEsc(t.exit_date || "持仓中")
                    + ' R=' + _rd
                    + (reason ? ' ' + statsEsc(reason) : '') + '</span>'
                    + '<span class="stats-value">' + metric + '</span></div>';
            }).join("");
            html += '</div>';

            // ⑤ 口径披露（三条偏离，与「止盈止损」推演同款）
            html += '<div class="stats-rows" style="margin-top:6px;">';
            html += '<div class="stats-row"><span class="stats-label" style="font-size:11px;color:#a8b2d1;">口径披露</span>'
                + '<span class="stats-value" style="font-size:11px;color:#a8b2d1;text-align:right;">'
                + statsEsc((d.disclosures || []).join("；")) + '</span></div>';
            html += '</div>';

            _btWrite(html);
        }



// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] BspSettingsPanel —— 买卖点设置弹窗组件（BSP 过滤 / 均线周期）

// ══════════════════════════════════════════════════════════════════

        // ── BSP买卖点类型过滤 + 均线周期设置 ──

        // 把「买卖点类型」勾选同步给自动下单（交易引擎子进程）：
        //   与图上画哪些买卖点是同一份勾选 —— 未勾选的类型，自动下单忽略其信号
        //   （四个全不勾 = 不再有新的开仓 / 拆锁报单；运行态已有持仓的止损止盈
        //    走 L1-L3、不经信号，不受影响）。
        //   通道：POST /api/trader/signal-filter → 写引擎 state.db，引擎每个信号
        //   现读 → 盘中改勾选即时生效，无需重启自动下单子进程、与账户三态无关。
        //   失败只告警：显示过滤是本地行为，不能因为下单侧接口故障就挡住看图。
        // 后端 state.db 是「哪几类会被自动下单执行」的唯一真值源：打开设置面板
        // 时 GET 回填，换浏览器 / 多标签页 / 别处改过都能看到实际生效的那一份。
        // bspFilterLocalVer：本地勾选变更计数 —— GET 是异步的，回填返回前用户
        // 可能已经改了勾选，此时丢弃回填结果，绝不覆盖用户刚做的改动；
        // 推送成功时也自增一次，让"推送前发出、推送后才返回"的旧回填一并作废。
        var bspFilterLocalVer = 0;
        // bspFilterPushInFlight：在飞的推送数 —— 推送还没落地时到达的回填必然是
        // 改前的旧值，套用会把用户刚勾的改回去（显示与引擎再次相反）。
        var bspFilterPushInFlight = 0;

        function _bspPushDone() {
            bspFilterPushInFlight = Math.max(0, bspFilterPushInFlight - 1);
        }

        // 写入抽屉内的「自动下单状态」提示行。抽屉中现在不提供该元素，
        // 这里判空即返回；保留函数与全部调用点，是为了让「接口不可达 / 写入被拒 /
        // 推送完成」三条判定路径的调用位置保持完整，静态护栏可直接引用这些文本。
        function renderBspFilterEngineState(filt, unreachable) {
            var el = document.getElementById("bsp-filter-engine-state");
            if (!el) return;
            if (unreachable) {
                el.textContent = "自动下单状态未同步（接口不可达或写入被拒）：勾选只影响图上显示";
                return;
            }
            if (!filt) {
                el.textContent = "自动下单：未设置类型过滤 → 当前全部放行";
                return;
            }
            var on = ["0", "1", "2", "3"].filter(function (t) { return filt[t]; });
            el.textContent = on.length
                ? "自动下单当前认 " + on.join("/") + " 类（未勾选的类型不产生新的信号单）"
                : "自动下单当前不认任何类型：不再有信号驱动的新报单；已有持仓的止损止盈仍会照常离场";
        }

        function applyBspFilterFromTrader(filt) {
            var types = ["0", "1", "2", "3"];   // 与后端 BSP_TYPE_CHOICES 一一对应
            for (var i = 0; i < types.length; i++) {
                // filt 为空 = 引擎侧从未设置过滤 = 全部放行 → 回填为全勾，
                // 让面板显示与引擎真实行为一致
                bspFilter[types[i]] = filt ? !!filt[types[i]] : true;
            }
            var cbs = document.querySelectorAll('#bsp-filter-dialog input[name="bsp-filter"]');
            for (var j = 0; j < cbs.length; j++) cbs[j].checked = !!bspFilter[cbs[j].value];
            saveOverlaySettings();
            renderBspFilterEngineState(filt);
            render();
        }

        function syncBspFilterFromTrader() {
            var v = bspFilterLocalVer;
            try {
                fetch("/api/trader/signal-filter", { cache: "no-store" })
                    .then(function (resp) {
                        // 非 2xx（老后端没这条路由 / 接口故障）也要落到"未同步"：
                        // 直接 return null 会被下面当成"没数据"静默丢掉，状态行
                        // 永久停在"读取中…"，比不显示还糟。
                        return resp.ok ? resp.json() : null;
                    })
                    .then(function (data) {
                        if (bspFilterLocalVer !== v || bspFilterPushInFlight > 0) return;
                        if (!data) { renderBspFilterEngineState(null, true); return; }
                        applyBspFilterFromTrader(data.bsp_type_filter);
                    })
                    .catch(function () {
                        if (bspFilterLocalVer !== v) return;
                        renderBspFilterEngineState(null, true);
                    });
            } catch (e) { /* 后端不可达：保留本地显示，不挡看图 */ }
        }

        function pushBspFilterToTrader() {
            bspFilterLocalVer++;
            bspFilterPushInFlight++;
            try {
                fetch("/api/trader/signal-filter", {
                    method: "POST",
                    cache: "no-store",
                    headers: { "Content-Type": "application/json" },
                    // 固定发满四键：后端把"键不全"当参数错误拒掉（400），
                    // 完整性责任放在**唯一生产者**这一侧，别让一份被手工改过的
                    // localStorage 变成"少一个键 = 一次 400 提示"。
                    body: JSON.stringify({ bsp_types: {
                        "0": !!bspFilter["0"], "1": !!bspFilter["1"],
                        "2": !!bspFilter["2"], "3": !!bspFilter["3"]
                    } })
                }).then(function (resp) {
                    _bspPushDone();
                    if (!resp.ok) {
                        showToast("买卖点过滤未同步到自动下单（HTTP " + resp.status + "）");
                        renderBspFilterEngineState(null, true);
                        return;
                    }
                    // 推送已落地：版本号再自增一次（作废"改前发出"的回填），
                    // 并就地刷新状态行 —— 盘中改完立刻能核对"引擎现在认哪几类"，
                    // 不必靠重开面板。
                    bspFilterLocalVer++;
                    renderBspFilterEngineState(bspFilter);
                }).catch(function (e) {
                    _bspPushDone();
                    showToast("买卖点过滤未同步到自动下单：" + e.message);
                    renderBspFilterEngineState(null, true);
                });
            } catch (e) {
                _bspPushDone();
                showToast("买卖点过滤未同步到自动下单：" + e.message);
            }
        }

        window.openBspSettings = function() {
            // 以自动下单侧为准回填一次（异步；期间用户已手动改过则丢弃回填）
            var _stEl = document.getElementById("bsp-filter-engine-state");
            if (_stEl) _stEl.textContent = "自动下单状态读取中…";
            syncBspFilterFromTrader();
            // 打开前同步当前过滤状态到复选框
            var cbs = document.querySelectorAll('#bsp-filter-dialog input[name="bsp-filter"]');
            for (var i = 0; i < cbs.length; i++) {
                cbs[i].checked = bspFilter[cbs[i].value];
            }
            // 同步均线周期复选框
            var macbs = document.querySelectorAll('#bsp-filter-dialog input[name="ma-period"]');
            for (var i = 0; i < macbs.length; i++) {
                macbs[i].checked = !!maPeriods[macbs[i].value];
            }
            // 同步图层复选框（分型 / 笔 / 笔编号 / 线段 / 中枢 / 买卖点，2026-11-20 从
            // 顶栏与「其他」节搬来）：6 个全在 syncOverlayControls 一处回填，
            // 不为其中某一个单开特判。
            syncOverlayControls();
            initCoordSystemRadio();
            document.getElementById("bsp-filter-dialog").classList.add("show");
            document.getElementById("bsp-filter-overlay").classList.add("show");
        };

        window.closeBspSettings = function() {
            document.getElementById("bsp-filter-dialog").classList.remove("show");
            document.getElementById("bsp-filter-overlay").classList.remove("show");
        };

        // 即时生效：单个买卖点复选框变化
        window.onBspFilterChange = function(cb) {
            bspFilter[cb.value] = cb.checked;
            saveOverlaySettings();
            pushBspFilterToTrader();
            render();
        };

        // 即时生效：单个均线周期复选框变化
        window.onMaPeriodChange = function(cb) {
            if (cb.checked) maPeriods[cb.value] = true;
            else delete maPeriods[cb.value];
            saveOverlaySettings();
            render();
        };

        // 笔编号（showBiIdx）原先由 window.onShowBiIdxChange 单独写，抽屉里也单开一条
        // show-bi-idx 复选框；2026-11-20 并入「图层显示」后 value=biidx 走同一套
        // onOverlayChange → _overlaySet，那个只服务于已删控件的 window 入口随之删除，
        // 免得留下第二个写入口（控制台入口是 toggleOverlay("biidx")）。

        // 成交额/量显示模式的入口已收敛到 vol 槽绘图窗双击（setVolDisplayMode /
        // handleBottomAreaDblClick）：抽屉里不再放任何该模式的条目，免得同一状态
        // 出现两个写入口，也不在抽屉里留静态文案。

        window.bspFilterSelectAll = function() {
            var cbs = document.querySelectorAll('#bsp-filter-dialog input[name="bsp-filter"]');
            for (var i = 0; i < cbs.length; i++) {
                cbs[i].checked = true;
                bspFilter[cbs[i].value] = true;
            }
            saveOverlaySettings();
            pushBspFilterToTrader();
            render();
        };

        window.bspFilterSelectNone = function() {
            var cbs = document.querySelectorAll('#bsp-filter-dialog input[name="bsp-filter"]');
            for (var i = 0; i < cbs.length; i++) {
                cbs[i].checked = false;
                bspFilter[cbs[i].value] = false;
            }
            saveOverlaySettings();
            pushBspFilterToTrader();
            render();
        };

        window.maPeriodsSelectAll = function() {
            var cbs = document.querySelectorAll('#bsp-filter-dialog input[name="ma-period"]');
            for (var i = 0; i < cbs.length; i++) {
                cbs[i].checked = true;
                maPeriods[cbs[i].value] = true;
            }
            saveOverlaySettings();
            render();
        };

        window.maPeriodsSelectNone = function() {
            var cbs = document.querySelectorAll('#bsp-filter-dialog input[name="ma-period"]');
            for (var i = 0; i < cbs.length; i++) {
                cbs[i].checked = false;
            }
            maPeriods = {};
            saveOverlaySettings();
            render();
        };




// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] ScanPanel —— 扫描面板组件（模式对话框 / 逐只扫描 / 结果渲染 / 保存自选）

// ══════════════════════════════════════════════════════════════════

        // 扫描模式切换时，控制"最近N根"输入框的灰化状态
        // 标注扫描：只要有标注就命中，与日期无关，输入框置灰；扫描来源也置灰
        // 底分型扫描：找最后一个分型是底分型的个股，与日期无关，输入框置灰；扫描来源可用
        // 均线分类扫描：按最新收盘价分类，与日期无关，输入框置灰；扫描来源可用
        // 回测扫描：整条加载序列参与回测，与"最近N根"无关，输入框置灰；
        //           扫描来源与扫描周期**都可用**（回测必须知道扫谁、按什么周期扫）
        // PE-Band 扫描：判据只吃「PE 日频序列」（个股 10Y / 881 行业指数：映射
        //           到申万行业指数的按申万官方 PE，最长 10 年；未映射的约半年），
        //           与 K 线周期和"最近N根"都无关 —— 两者**都置灰**（用户 2026-12-06
        //           口径）；扫描来源全部可用：「板块指数2/3」是 881xxx 行业指数，
        //           后端按映射走申万估值链（AppPEPB._sw_series）或通达信 F10 链
        //           （AppPEPB._tdxhy_series），都能判。
        // 买卖点/放量/连涨/RSI 扫描：需要按最近N根K线过滤，输入框可用
        function updateScanRecentDisabled() {
            var row = document.getElementById("scan-recent-row");
            var input = document.getElementById("scan-recent-days");
            var freqRow = document.getElementById("scan-freq-row");
            var selected = document.querySelector('input[name="scan-mode"]:checked');
            var isAnn = selected && selected.value === "ann";
            var isMa = selected && selected.value === "ma";
            var isFxD = selected && selected.value === "fx_d";
            var isBacktest = selected && selected.value === "backtest";
            var isLianzhang = selected && selected.value === "lianzhang";
            var isRsi = selected && selected.value === "rsi";
            var isPepb = selected && selected.value === "pepb";
            if (row && input) {
                if (isAnn || isMa || isFxD || isBacktest || isPepb) {
                    row.style.opacity = "0.35";
                    row.style.pointerEvents = "none";
                    input.disabled = true;
                } else {
                    row.style.opacity = "1";
                    row.style.pointerEvents = "";
                    input.disabled = false;
                    // 连涨 / RSI：「最近N根」是核心参数，N=1（单根收红 / 单根 RSI）
                    //   几乎无意义 ⇒ 进入本模式时若当前值 < 2 自动填 3（用户仍可改）。
                    if ((isLianzhang || isRsi) && (parseInt(input.value, 10) || 0) < 2) {
                        input.value = 3;
                    }
                }
            }
            if (freqRow) {
                if (isAnn || isPepb) {
                    // 标注扫描与 PE-Band 扫描：周期也置灰（两者的判据都不吃 K 线周期）
                    freqRow.style.opacity = "0.35";
                    freqRow.style.pointerEvents = "none";
                } else {
                    // 底分型/买卖点扫描：周期可用
                    freqRow.style.opacity = "1";
                    freqRow.style.pointerEvents = "";
                }
            }
            // 标注模式下灰化"扫描来源"区域（标注扫描与来源无关）
            var srcSection = document.getElementById("scan-source-section");
            if (srcSection) {
                if (isAnn) {
                    srcSection.style.opacity = "0.35";
                    srcSection.style.pointerEvents = "none";
                } else {
                    srcSection.style.opacity = "1";
                    srcSection.style.pointerEvents = "";
                }
            }
            // PE-Band 仅判个股 PE：880xxx 概念指数没有对应估值链（后端 AppPEPB 将其判为
            //   非个股）⇒ 进入本模式时把「概念板块」取消勾选并置灰禁选，退出时恢复可用
            //   与进入前的勾选态（用 DOM 节点自身属性暂存，不引模块级变量）。
            var conceptSrc = document.querySelector('input[name="scan-source"][value="tdxgn"]');
            if (conceptSrc) {
                var conceptLabel = (conceptSrc.closest ? conceptSrc.closest("label") : null);
                if (isPepb) {
                    if (!conceptSrc.disabled) { conceptSrc._pepbWasChecked = !!conceptSrc.checked; }
                    conceptSrc.checked = false;
                    conceptSrc.disabled = true;
                } else {
                    if (conceptSrc.disabled && conceptSrc._pepbWasChecked) {
                        conceptSrc.checked = true;
                    }
                    conceptSrc.disabled = false;
                }
                if (conceptLabel) {
                    conceptLabel.style.opacity = isPepb ? "0.35" : "1";
                    conceptLabel.style.pointerEvents = isPepb ? "none" : "";
                }
            }
            //  PE-Band 不再灰化「板块指数2 / 板块指数3」：881xxx 行业指数已有官方
            //   PE 链（映射到申万的走 AppPEPB._sw_series，未映射的走
            //   AppPEPB._tdxhy_series），PE-Band 扫描与面板都能出结果。其余来源
            //   照旧，无需在此改勾选/禁用态。
            //   ⚠ 本函数被多个测试用 node 抽段**真执行**（只认入参与 DOM/window，
            //   不认模块级变量）；新增逻辑保持只读写 DOM/入参，别引模块级状态。
        }

        window.updateScanRecentDisabled = updateScanRecentDisabled;

        // 扫描来源→中文标签（多选时用顿号连接）
        function _scanSourceLabel() {
            var map = {"zxg": "自选股", "page_index": "成分股", "tdxhy2": "板块指数2", "tdxhy3": "板块指数3", "tdxgn": "概念板块", "all_a": "全A股"};
            var labels = [];
            for (var i = 0; i < _scanSources.length; i++) {
                labels.push(map[_scanSources[i]] || _scanSources[i]);
            }
            return labels.join("、");
        }

        // 全选 / 取消 扫描来源
        window.scanSourceSelectAll = function() {
            var cbs = document.querySelectorAll('input[name="scan-source"]');
            // 跳过被模式禁选的项（如 PE-Band 下的「概念板块」），否则全选会把它重新勾上
            for (var i = 0; i < cbs.length; i++) { if (!cbs[i].disabled) cbs[i].checked = true; }
        };

        window.scanSourceSelectNone = function() {
            var cbs = document.querySelectorAll('input[name="scan-source"]');
            for (var i = 0; i < cbs.length; i++) { cbs[i].checked = false; }
        };

        // 买卖点类型 → 现役主类型分段（0/1/2/3）
        //   `type` 是引擎 `BSP_TYPE.type2str()` 下发的**逗号复合串**：`BS_Point.type`
        //   是 list，同一笔同一 K 线位置可合并多个类型（`BuySellPoint/BSPointList.py`
        //   的 add_bs → add_another_bsp_prop），所以真实取值形如 "1"、"3"、"1,3"、
        //   "1,11"。去尾部 psab 变体后只留 0/1/2/3 —— 与后端
        //   `App/AppTPSL.py::_type_hits_0123`、`Trading/Engine/Engine.py::_bsp_type_allowed`
        //   **同一口径**（11/11p/22/22s/33a/33b 已废弃：默认 bs_type="0,1,2,3" 下不
        //   产出、不进自动下单、不进统计；它们只会作为复合串的尾巴出现）。
        //   历史缺陷（2026-10-31 前）：整串与 "0"/"1"/"2"/"3" 全等比较 ⇒ 复合串一律
        //   判不中，"1,11" 的买点行**标签区全空**、排序还垫底（typeKey=99）。
        function _bspMainTypes(p) {
            var segs = String((p && p.type) || "").replace(/\s/g, "").split(",");
            var out = [];
            for (var i = 0; i < segs.length; i++) {
                var t = segs[i].replace(/[psab]+$/, "");
                if ((t === "0" || t === "1" || t === "2" || t === "3") && out.indexOf(t) < 0) {
                    out.push(t);
                }
            }
            return out;
        }

        // 生成买卖点标签HTML（最多显示6个，超出显示+N）
        //   复合串按分量各出一个标签（"1,3" → 两个标签：1 类、3 类）。
        function buildBspTagsHtml(buyPoints, sellPoints) {
            var MAX_TAGS = 6;
            var allTags = [];
            function pushTags(points, side) {
                (points || []).forEach(function(p) {
                    _bspMainTypes(p).forEach(function(t) {
                        allTags.push('<span class="scan-bsp-tag ' + side + '">' + t + '</span>');
                    });
                });
            }
            pushTags(buyPoints, "buy");
            pushTags(sellPoints, "sell");
            var html = '<div class="scan-bsp-tags">';
            if (allTags.length <= MAX_TAGS) {
                html += allTags.join('');
            } else {
                html += allTags.slice(0, MAX_TAGS).join('');
                html += '<span class="scan-bsp-tag scan-bsp-more">+' + (allTags.length - MAX_TAGS) + '</span>';
            }
            html += '</div>';
            return html;
        }

        // 生成120均线列HTML
        //   类名用 `down`（跌破）而非原来的 `warn`：颜色已改为面板的下行青，
        //   名字若还叫 warn，后来人会以为它是"警示色"而去调黄/调红。
        //   `↑` 站上 = 无附加类（`.scan-col-ma` 的默认灰），强调只给 ↓ 一侧。
        function buildMa120Html(data) {
            if (data.below_ma120 === undefined || data.ma120_val === undefined) return '<span class="scan-col-ma">--</span>';
            if (data.ma120_val === 0) return '<span class="scan-col-ma">--</span>';
            if (data.below_ma120) {
                return '<span class="scan-col-ma down">↓' + data.ma120_val + '</span>';
            } else {
                return '<span class="scan-col-ma">↑' + data.ma120_val + '</span>';
            }
        }

        // 放量标签HTML：颜色对齐K线图中 A 那根"成交额柱"的颜色
        //   成交额柱：收阳(close>open) → 红柱 #FF3C3C；收阴 → 青绿柱 #00F0F0（见 drawVolume）
        function buildFangliangTagHtml(data) {
            var isRise = !!(data.a_is_rise);
            var cls = isRise ? "scan-tag-up" : "scan-tag-down";
            return '<span class="scan-bsp-tag ' + cls + '">放量</span>';
        }

        // 扫描模式对话框：取消
        window.scanModeDialogCancel = function() {
            document.getElementById("scan-mode-dialog").classList.remove("show");
        };

        // 扫描模式对话框：确认
        window.scanModeDialogConfirm = function() {
            var selected = document.querySelector('input[name="scan-mode"]:checked');
            if (!selected) return;
            _scanMode = selected.value;
            // 多选：读取所有勾选的 checkbox
            var sourceCbs = document.querySelectorAll('input[name="scan-source"]:checked');
            _scanSources = [];
            for (var i = 0; i < sourceCbs.length; i++) {
                _scanSources.push(sourceCbs[i].value);
            }
            if (_scanSources.length === 0) {
                _scanSources = ["zxg"];
                document.querySelector('input[name="scan-source"][value="zxg"]').checked = true;
            }
            var daysInput = document.getElementById("scan-recent-days");
            _scanRecentDays = parseInt(daysInput.value) || 1;
            if (_scanRecentDays < 1) _scanRecentDays = 1;
            // 读取扫描周期
            var freqRadio = document.querySelector('input[name="scan-freq"]:checked');
            if (freqRadio) {
                _scanFreq = freqRadio.value;
            }
            // 持久化到 localStorage，下次打开保持上次选择
            try {
                localStorage.setItem("scan_mode", _scanMode);
                localStorage.setItem("scan_recent_days", String(_scanRecentDays));
                localStorage.setItem("scan_sources", _scanSources.join(","));
                localStorage.setItem("scan_freq", _scanFreq);
            } catch(e) {}
            document.getElementById("scan-mode-dialog").classList.remove("show");
            // 注：原先勾选"成分股"时会先 PUT /scan/set/index 把指数代码写进
            // 后端**全局**，后端读全局来决定扫哪些成分股。多网页下后设置的
            // 页面会覆盖先设置的，两页会按同一指数扫。
            // 现改为在 read/candidates 与 scan/start 上随请求传
            // page_index_code（见 runScan），故不再需要这次写全局的调用。
            // 执行实际扫描
            doStartScan();
        };

        // 面板标题：**两套风格**（2026-10-31 定案，用户拍板）
        //   ① 判据里带「最新 N 根」的 4 个模式（放量/连涨/RSI/买-卖点）：
        //        `周期 · 最新 N 根 · 模式名`  —— N 是判据的一部分，必须上标题，
        //        否则同一张图换个 N 重扫，标题一模一样、结果不同。
        //   ② 判据与 N 无关的 4 个模式（均线/底分型/回测/PE-Band）：`周期 · 模式名`
        //      例外：PE-Band **不按 K 线周期扫**（周期控件置灰），标题里改挂它真正的
        //      口径 —— `PE-Band · 10Y`（窗口），否则会写成「日K · PE-Band」这种
        //      看着像"按日K扫出来的"的假信息。
        //   ③ 标注：查的是全周期标注库、与当前周期无关，**不套上面两套**，保持原文案。
        // 历史形态（2026-10-31 前）：8 个模式 8 种写法 —— 买/卖点用 innerHTML 拼
        //   13px/11px 混排，连涨写成 "日K 3连涨"、RSI 写成 "日K 3根RSI"、放量却
        //   不带 N，均线/底分型/回测各一套。同一块标题区出现 4 种字号与 5 种语序。
        var _SCAN_TITLE = {
            bsp:       { name: "买/卖点", window: true },
            fangliang: { name: "放量",   window: true },
            lianzhang: { name: "连涨",   window: true },
            rsi:       { name: "RSI",    window: true },
            ma:        { name: "均线",   window: false },
            fx_d:      { name: "底分型", window: false },
            pepb:      { name: "PE-Band", window: false },
            backtest:  { name: "回测",   window: false }
        };

        function updateScanTitle() {
            var el = document.getElementById("scan-title");
            if (_scanMode === "ann") {
                // 标注扫描：全周期，不显示当前周期
                el.textContent = "全周期 标注";
                return;
            }
            if (_scanMode === "pepb") {
                // PE-Band：窗口是判据的一部分（10Y 定版），而 K 线周期不是
                el.textContent = "PE-Band · 10Y";
                return;
            }
            var freqLabels = {"d": "日K", "w": "周K", "30m": "30分", "15m": "15分", "5m": "5分"};
            var freqLabel = freqLabels[_scanFreq] || _scanFreq;
            var spec = _SCAN_TITLE[_scanMode] || _SCAN_TITLE.bsp;
            el.textContent = spec.window
                ? (freqLabel + " · 最新 " + _scanRecentDays + " 根 · " + spec.name)
                : (freqLabel + " · " + spec.name);
        }

        window.startScanZxg = function() {
            var btnScanTop = document.getElementById("btn-scan");
            if (btnScanTop && btnScanTop.disabled) return;  // 灰化态（期货页）不许扫
            if (_scanRunning) {
                // 正在扫描中，再次点击 = 中断扫描
                _scanAborted = true;
                var btn = document.getElementById("btn-scan");
                btn.textContent = "正在中断...";
                btn.disabled = true;
                // 通知后端立即终止：
                // 中止：精确中止当前 task（worker 每票前检查中止标志）
                if (_scanTaskId) {
                    fetch("/api/stocks/scan/" + _scanTaskId + "/cancel", { method: "POST" }).catch(function(){});
                    _scanTaskId = null;
                }
                return;
            }
            // 弹出模式选择对话框
            // 从 localStorage 恢复上次的选择
            try {
                var savedMode = localStorage.getItem("scan_mode");
                if (savedMode === "bsp" || savedMode === "ann" || savedMode === "ma" || savedMode === "fx_d" || savedMode === "fangliang" || savedMode === "lianzhang" || savedMode === "rsi" || savedMode === "backtest" || savedMode === "pepb") {
                    _scanMode = savedMode;
                    var radio = document.querySelector('input[name="scan-mode"][value="' + savedMode + '"]');
                    if (radio) radio.checked = true;
                }
                var savedDays = localStorage.getItem("scan_recent_days");
                if (savedDays) {
                    _scanRecentDays = parseInt(savedDays) || 1;
                    document.getElementById("scan-recent-days").value = _scanRecentDays;
                }
                var savedSources = localStorage.getItem("scan_sources");
                if (savedSources) {
                    var arr = savedSources.split(",");
                    var valid = [];
                    for (var i = 0; i < arr.length; i++) {
                        var v = arr[i].trim();
                        if (v === "zxg" || v === "page_index" || v === "tdxhy2" || v === "tdxhy3" || v === "tdxgn" || v === "all_a") {
                            valid.push(v);
                        }
                    }
                    if (valid.length > 0) {
                        _scanSources = valid;
                        // 先全部取消，再勾选保存的
                        var allCbs = document.querySelectorAll('input[name="scan-source"]');
                        for (var i = 0; i < allCbs.length; i++) { allCbs[i].checked = false; }
                        for (var i = 0; i < valid.length; i++) {
                            var cb = document.querySelector('input[name="scan-source"][value="' + valid[i] + '"]');
                            if (cb) cb.checked = true;
                        }
                    }
                }
                var savedFreq = localStorage.getItem("scan_freq");
                if (savedFreq && ["w", "d", "30m", "15m", "5m"].indexOf(savedFreq) >= 0) {
                    _scanFreq = savedFreq;
                    var radio = document.querySelector('input[name="scan-freq"][value="' + savedFreq + '"]');
                    if (radio) radio.checked = true;
                }
                // 未显式配置过 → 保持 null（请求不带参，后端用 app_config 默认）；
                // 输入框留空，placeholder 展示后端下发的默认值。
                var savedMc = parseFloat(localStorage.getItem("scan_min_float_mc"));
                if (!isNaN(savedMc) && savedMc >= 0) _scanMinFloatMc = savedMc;
                var mcInput = document.getElementById("scan-min-float-mc");
                if (mcInput) {
                    mcInput.value = _scanMinFloatMc === null ? "" : String(_scanMinFloatMc);
                    if (_scanMinFloatMcServer !== null) mcInput.placeholder = String(_scanMinFloatMcServer);
                }
            } catch(e) {}
            // "成分股"选项一直可见：当前页面是可获取成分股的指数时可用，否则灰化禁用
            var pageIndexLabel = document.getElementById("label-page-index");
            var pageIndexCb = document.querySelector('input[name="scan-source"][value="page_index"]');
            if (pageIndexLabel && pageIndexCb) {
                // 是否灰化只看「当前打开的是不是指数」：以后端 meta.is_index 权威字段
                // 为准，唯一事实源。前端不做任何 code 正则推断——后端契约保证该字段必下发。
                var isSectorIndex = !!(chartData && chartData.meta && chartData.meta.is_index);
                if (isSectorIndex) {
                    pageIndexLabel.style.opacity = "1";
                    pageIndexLabel.style.pointerEvents = "";
                    pageIndexCb.disabled = false;
                } else {
                    pageIndexLabel.style.opacity = "0.35";
                    pageIndexLabel.style.pointerEvents = "none";
                    pageIndexCb.checked = false;
                    pageIndexCb.disabled = true;
                }
            }
            // 根据当前模式设置"最近N根"输入框的灰化状态
            updateScanRecentDisabled();
            document.getElementById("scan-mode-dialog").classList.add("show");
        };

        // 多来源合并：后端统一合并去重，前端只需传逗号分隔的来源列表
        // 成分股来源的板块指数代码**随本请求传入**（page_index_code），
        // 不再依赖「先 PUT /scan/set/index 写全局、后端再读全局」——多网页下
        // 后设置的页面会覆盖先设置的，导致两页都按同一指数扫错一整批成分股。
        function _fetchMergedStocks(sources, freq, pageIndexCode, scanToken) {
            var url = "/api/stocks/scan/read/candidates?source=" + sources.join(",");
            if (freq) url += "&freq=" + freq;
            if (pageIndexCode) url += "&page_index_code=" + encodeURIComponent(pageIndexCode);
            if (scanToken) url += "&scan_token=" + encodeURIComponent(scanToken);
            // 流通市值过滤阈值随请求走（与 page_index_code 同一多页契约）；0 = 后端关闭过滤且不取市值。
            // 未配置（null）时**不带参**：后端回退 app_config.scan_min_float_mc
            // ——前端一旦写死默认值，后端配置改动就被架空（2026-10-02 修复）。
            if (_scanMinFloatMc !== null) url += "&scan_min_float_mc=" + _scanMinFloatMc;
            return fetch(url)
                .then(function(r) { return r.json(); })
                .then(function(data) {
                    if (data.errors && data.errors.length > 0) {
                        console.warn("[扫描] 后端合并警告:", data.errors.join("; "));
                    }
                    return { stocks: data.stocks || [], pre_skipped: data.pre_skipped || 0 };
                });
        }

        // 批量扫描异步化（ProcessPool）
        // 提交全部股票到后端执行池（/api/stocks/scan/submit → task_id），轮询
        // /api/stocks/scan/{task_id}/read/status?since=N 增量获取结果；中止经 /api/stocks/scan/{task_id}/cancel。
        // 回调契约：onData(单票结果) 逐票增量喂入、onDone(err, interrupted) 终态
        // ——各模式渲染/过滤逻辑零改动，前端守护用例直接复用。
        // 增量游标：since 按 row.seq + 1 推进（>= 语义含首行），
        // 避免全量回传 O(n²)；轮询失败退避重试：连续 3 次熔断，
        // 不因单次网络抖动丢弃已扫描结果。
        // 提交体构造（独立成函数，让 bsp_types 的"带 / 不带"规则可被单独断言）：
        //   · `null` / `undefined`（页面四类全勾 = 未启用过滤）→ **不带该字段**，
        //     后端收到 None = 全放行；
        //   · `""`（四类全不勾）→ 如实带上，后端收到 "" = 全部过滤掉
        //     （买/卖点扫描零命中、回测扫描零成交）。
        //   两者语义**相反**，用 `if (opts.bsp_types)` 合并会把"全不勾"静默
        //   变成"全放行" —— 与单页回测 `_btBspTypes()` 是同一条坑（该函数的
        //   口径说明见 App/AppBacktest.py）。买/卖点扫描与回测扫描都消费它。
        function _scanSubmitBody(stocks, opts) {
            var body = {
                stocks: stocks,
                freq: opts.freq || "d",
                mode: opts.mode || "",
                recent: (opts.recent != null) ? String(opts.recent) : "1",
                source: opts.source || "zxg",
                scan_token: opts.scan_token || ""
            };
            if (opts.bsp_types !== undefined && opts.bsp_types !== null) {
                body.bsp_types = opts.bsp_types;
            }
            // RSI 阈值随请求走（仅 rsi 模式；**按侧单独带参**）——
            //   哪一侧显式配置过就带哪一侧，没配置的那侧**不带**，由后端
            //   `scan_one` 的 `RSI_OVERBOUGHT if rsi_over is None` / `RSI_OVERSOLD if
            //   rsi_under is None` **独立回退默认**。这与显示侧 `_applyRsiThresholds()`
            //   的补齐口径逐位一致 —— 用户只填超买 70 时：副图按 70 着色、扫描也按 70 判。
            //   ⚠ 两侧**不许**用 `&&` 捆成一句「都非 null 才整对带」（2026-10-14 修正）：
            //   那样单侧留空时整对不带 ⇒ 后端回 80/20，而副图已按 70 显示 ⇒ **同一屏内
            //   副图与扫描结果分叉**。后端本就支持部分配置，前端没必要替它做「整对」判断。
            //   ⚠ 也**不许**在前端补默认值再发（会架空后端默认值 SSOT，同市值口径）。
            if (opts.mode === "rsi") {
                if (opts.rsi_over != null) { body.rsi_over = opts.rsi_over; }
                if (opts.rsi_under != null) { body.rsi_under = opts.rsi_under; }
            }
            return body;
        }

        function _asyncScanAll(stocks, opts, onData, onDone) {
            var pollTimer = null;
            var stopped = false;
            var failCount = 0;
            var interrupted = false;

            function finish(err) {
                if (stopped) return;
                stopped = true;
                if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
                _scanTaskId = null;
                onDone(err || null, interrupted);
            }

            fetch("/api/stocks/scan/submit", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify(_scanSubmitBody(stocks, opts))
            })
            .then(function(r) { return r.json(); })
            .then(function(sub) {
                if (!sub || sub.error || !sub.task_id) {
                    finish((sub && sub.error) ? sub.error : "提交批量扫描失败");
                    return;
                }
                var taskId = sub.task_id;
                _scanTaskId = taskId;
                var since = 0;  // 下次期望的 seq（后端按 seq >= since 增量返回）
                var _seenSeq = {};   // 已收到的 seq 去重（防并发下重复 onData）

                // 稳健游标推进：since 只在「连续已见」时可前进。
                // 并发 worker 完成顺序随机，若用 since=max(seen)+1 快进，会把
                // 落库慢、尚未出现在快照的中间 seq 永久跳过（进度停在~50、
                // 扫到数量随完成顺序漂移）。正确做法：since 只推进到连续区块
                // 边界，缺口未填前保持不动，使所有 seq 最终都能被读到。
                function _advanceSince() {
                    while (_seenSeq[since]) { since++; }
                }

                function poll() {
                    if (stopped) return;
                    if (_scanAborted) {
                        interrupted = true;
                        if (taskId) fetch("/api/stocks/scan/" + taskId + "/cancel", { method: "POST" }).catch(function(){});
                        // 中止后继续轮询：worker 快速落库中止行，completed 收敛 total
                        // （保持原设计：手工终止时已扫描结果正常显示）
                    }
                    fetch("/api/stocks/scan/" + encodeURIComponent(taskId) + "/read/status" +
                          "?since=" + since + "&_t=" + Date.now())
                    .then(function(r) { return r.json(); })
                    .then(function(st) {
                        if (stopped) return;
                        failCount = 0;
                        if (!st || st.error) {
                            finish(st && st.error ? st.error : "查询扫描进度失败");
                            return;
                        }
                        var rows = st.results || [];
                        for (var i = 0; i < rows.length; i++) {
                            var seq = rows[i].seq;
                            if (_seenSeq[seq]) continue;      // 已处理，防重复
                            _seenSeq[seq] = true;
                            _advanceSince();                  // 连续区块边界推进
                            onData(rows[i].data || rows[i]);
                        }
                        if (st.status === "done" || st.status === "aborted" || st.status === "error") {
                            if (st.status === "aborted") interrupted = true;
                            finish(null);
                            return;
                        }
                        pollTimer = setTimeout(poll, 700);
                    })
                    .catch(function() {
                        if (stopped) return;
                        failCount++;
                        if (failCount >= 3) { finish("轮询扫描进度连续失败"); return; }
                        pollTimer = setTimeout(poll, 1500);
                    });
                }
                poll();
            })
            .catch(function(err) {
                finish(err && err.message ? err.message : String(err));
            });
        }

        // 实际执行扫描（由对话框确认后调用）
        // ══════════════════════════════════════════════════════════════
        // 扫描面板的两条契约（8 个模式共用；改这里 = 改全部）
        // ──────────────────────────────────────────────────────────────
        // ① 列序：[勾选][名称][代码][流通市值][模式专属列…][标签]
        //    名称/代码/市值三列由 `_scanRowHtml` 统一产出，模式只提供「专属列」与
        //    「标签」，所以新增一列不必再逐个模式改（历史：这四列曾在 8 个行循环里
        //    各写一遍，加列漏一处就是某模式少一列）。
        // ② 块序：头部行（进度/汇总）→ 口径行 → 市场分布行 → 行列表 | 空态
        //    进度期与终态走同一个 `_scanPanelHtml`，只换头部行。历史：口径行与
        //    市场分布行在进度期、终态各写一份，放量/底分型/买卖点的市场分布行
        //    因此**扫完就消失**（两份副本漂移，2026-10-31 前的老毛病）。
        // ──────────────────────────────────────────────────────────────

        // 流通市值（亿元）→ 展示文本。契约：后端 `float_mc` 单位为亿，缺值/NULL
        //   → `--`（不写 0，0 是"真的很小"与"没取到"分不开）。
        //   取整规则：>=100 亿取整（5 位以上小数没意义），<100 保留 1 位（30.5 亿），
        //   整数不带 `.0` —— 于是 30.0 显示 `30亿`、30.5 显示 `30.5亿`。
        // 流通市值列（第 3 列）：一律**四舍五入到整数**，不出现小数点。
        //   原先是「>=100 亿取整、<100 亿保留 1 位」，但本列字号 11px、列宽只够
        //   4~5 个字符 —— `83.4亿` 里那个点几乎看不见，极易被读成 `834亿`（差 10 倍）。
        //   小数位在这个尺寸下是负收益：既读不出，又占宽度，还可能看错量级。
        //   0 < 市值 < 1 亿（4000 万这类）取整会变成 `0亿`，那会被误读成"没取到"，
        //   故单列一档 `<1亿`：与缺值的 `--` 语义必须分开。
        function _fmtFloatMc(v) {
            if (v === null || v === undefined || v === "") return "--";
            var n = Number(v);
            if (!isFinite(n) || n <= 0) return "--";
            n = Math.round(n);
            return (n < 1 ? "<1亿" : n + "亿");
        }

        // 流通市值列的 HTML（列内唯一构造点）。
        //   ↓ 的语义与第四列 120 日均线一致：「低于某条线」—— 那边是 120 日线，
        //   这边是 50 亿。同一个青（CSS 里两条选择器共用一条 color 规则）+
        //   同一个箭头，读者不需要再学第二套记号。
        //   缺值 `--` 不加箭头不着色：没有数，就谈不上"低"。
        //   分界值写在这里（函数内常量）而不是模块级 `var`：这样这段逻辑没有外部
        //   依赖，测试/样图脚本抽这一个函数就能跑，不必连带注入一个全局变量。
        //   50 与扫描前置过滤的默认阈值（AppConfig SCAN_MIN_FLOAT_MC）同值，但
        //   **故意不共享**：那是可配置的业务过滤，把显示颜色挂在它上面，用户把
        //   阈值调成 200 亿时整个市值列会一起变青。这里是展示口径。
        function buildFloatMcHtml(v) {
            var LOW_YI = 50;
            var t = _fmtFloatMc(v);
            var n = Number(v);
            if (t === "--" || !isFinite(n) || n <= 0) {
                return '<span class="scan-col-mv">' + t + '</span>';
            }
            // 判据用**显示值**（四舍五入之后）：49.6 亿显示成 `50亿`，若还加 ↓
            //   就成了「↓50亿」—— 箭头说"低于 50"，数字写着 50，自相矛盾。
            if (Math.round(n) >= LOW_YI) {
                return '<span class="scan-col-mv">' + t + '</span>';
            }
            return '<span class="scan-col-mv low">↓' + t + '</span>';
        }

        // 单行渲染 —— 8 个模式的**唯一**行构造函数。
        //   r: 结果行（含 float_mc）；o: {checked, code, freq, title, cols, tags}
        //   · code/freq 可覆盖：标注模式的 code 形如 sh600519、freq 取该标注的周期；
        //   · cols 是模式专属列的 HTML 串（市值列之后、标签之前）；
        //   · 名称按 HTML 转义（复用 statsEsc，全仓只此一份转义器）。
        function _scanRowHtml(r, o) {
            o = o || {};
            var code = (o.code === undefined ? (r.code || "") : o.code);
            var freq = o.freq || _scanFreq;
            var title = o.title || "点击查看K线图";
            var html = '<div class="scan-stock-row" onclick="loadScanResult(\''
                + code + '\', \'' + freq + '\')" title="' + statsEsc(title) + '">';
            html += chkBox(code, !!o.checked);
            html += '<span class="scan-col-name">' + statsEsc(r.name || code) + '</span>';
            html += '<span class="scan-col-code">' + code + '</span>';
            html += buildFloatMcHtml(r.float_mc);
            // 120 日均线列（↓跌破 / ↑站上）—— 7 个模式的面板都有，**列序固定**
            //   在流通市值之后、模式自有列（周期 / 笔数 / 期望 / 涨幅）之前。
            //   由这里统一输出，各模式不再自己拼：原先只有买卖点自己传
            //   `cols: buildMa120Html(r)`，另外 6 个模式各行其是 ⇒ 加列就得改 7 处。
            //   唯一例外是标注模式（`ma120: false`）：那一行要放周期 + 标注文字，
            //   列数已经 7 个，再加就没有文字宽度了（用户裁定保持不变）。
            html += (o.ma120 === false ? "" : buildMa120Html(r));
            html += (o.cols || "");
            // 标签列没有内容就**不输出**（回测模式无标签）：空 span 仍会按
            //   min-width 占 36px，等于在行尾白留一列。
            // `tagsFixed`：标签列改**定宽**（`flex: 0 0 96px`，不参与剩余空间摊分）。
            //   默认的按内容宽（`flex: 0 1 auto`）会让列宽逐行浮动 —— 同一面板里
            //   "↓22.4% 1.7年" 与 "↓25.4% 10年" 差 20px，前面每个权重列都跟着挪，
            //   整行像被横向抖了一下（表现为列边界犬牙交错）。PE-Band 面板用它。
            if (o.tags) {
                html += '<span class="scan-col-tags'
                    + (o.tagsFixed ? ' scan-col-tags-fixed' : '') + '">'
                    + o.tags + '</span>';
            }
            html += '</div>';
            return html;
        }

        // 面板装配 —— 块序契约的唯一实现（进度期与终态共用）。
        //   head：头部行（进度期 = scan-loading，终态 = scan-summary）
        //   caliber：口径披露行（可空串）；rowsHtml：已渲染好的行（空态时忽略）
        function _scanPanelHtml(head, caliber, results, rowsHtml, emptyText) {
            var html = head || "";
            if (caliber) { html += caliber; }
            html += _scanMarketSummaryHtml(results);
            html += results.length
                ? rowsHtml
                : '<div class="scan-no-result">' + emptyText + '</div>';
            return html;
        }

        // 标注行内文字：取**距今天最近**的一条（不是最后一条 —— 后端返回的
        //   annotations 按写入序而非日期序，补标一条旧日期就会把行内文字换成旧的）。
        //   返回**全文**，不在 JS 里按字符数截断：`.scan-col-ann` 已有
        //   `text-overflow: ellipsis`，溢出由排版引擎加省略号；而 JS 侧任何一个固定
        //   字数上限都只是"我以为"，必然估错 —— 同一列里"止损位上移至320"是 9 字符
        //   92px、"止损位上移至32001"是 11 字符 106px，纯汉字 11 字符却是 132px。
        //   实测（headless Edge + Range 量宽）：131px 列减 8px 内距 = 123px 可用，
        //   纯汉字 10 个字刚好（120px）、11 个溢出 9px。旧写法把上限写死 11 ⇒
        //   11 个纯汉字的标注会被 CSS 硬切掉半个字且**不出现省略号**（看着像渲染 bug）。
        //   全文另存 title，悬停可读，信息不丢。
        function _closestAnnText(annotations) {
            var list = annotations || [];
            var today = new Date();
            today.setHours(0, 0, 0, 0);
            var closest = null;
            var best = Infinity;
            for (var i = 0; i < list.length; i++) {
                var d = new Date(String(list[i].date || "").replace(/\//g, "-"));
                if (isNaN(d.getTime())) { continue; }
                var diff = Math.abs(d - today);
                if (diff < best) { best = diff; closest = list[i].text; }
            }
            return closest ? String(closest) : "";
        }

        // 辅助：市场分布摘要（上海/深圳/北京/香港 计数），**全部 7 个扫描模式共用**
        //   （fx_d / ma / fangliang / bsp / lianzhang / rsi / backtest，外加标注模式）。
        //   code 契约（后端 `App/AppUtils.py::_get_stock_market_code`）：market(小写) + code(数字)、
        //   market 在前、**无任何连接符**（例 sh600519 / sz000001 / hk00700）；扫描链路的 market
        //   由 `AppScan.scan_one` 的 `_PREFIX_MAP` 产出，取值只有 sh / sz / bj / hk 四个。
        //   ⇒ 市场前缀取 code 的**前两字符**，大写化后与下面的字面量比较。
        //   ⚠ 不得改回按 "." 分段：点号形态（600519.SH 之类）在全链路**从未存在过** ——
        //     历史版本据此取市场，导致 4 个计数恒为 0、摘要恒为空串（2026-09-29 引入 → 2026-10-13 修复）。
        function _scanMarketSummaryHtml(results) {
            var shCount = 0, szCount = 0, bjCount = 0, hkCount = 0;
            for (var i = 0; i < results.length; i++) {
                var mkt = results[i].code.slice(0, 2).toUpperCase();
                if (mkt === "SH") { shCount++; }
                else if (mkt === "SZ") { szCount++; }
                else if (mkt === "BJ") { bjCount++; }
                else if (mkt === "HK") { hkCount++; }
            }
            var marketParts = [];
            if (shCount > 0) marketParts.push("上海 <span class=\"scan-num\">" + shCount + "</span> 只");
            if (szCount > 0) marketParts.push("深圳 <span class=\"scan-num\">" + szCount + "</span> 只");
            if (bjCount > 0) marketParts.push("北京 <span class=\"scan-num\">" + bjCount + "</span> 只");
            if (hkCount > 0) marketParts.push("香港 <span class=\"scan-num\">" + hkCount + "</span> 只");
            // 无匹配市场（ds 指数 / 期货代码 / 无前缀裸数字）时不留空 div —— 免得白撑 8px 空白。
            if (marketParts.length === 0) { return ""; }
            return '<div class="scan-summary" style="margin-top:8px;">' + marketParts.join("，") + '</div>';
        }

        function doStartScan() {
            var panel = document.getElementById("scan-panel");
            var body = document.getElementById("scan-body");
            var status = document.getElementById("scan-status");
            var btn = document.getElementById("btn-scan");

            panel.classList.add("show");
            panel.classList.remove("minimized");
            btn.classList.add("active");
            _setScanRunning(true);
            _scanAborted = false;

            // PE-Band 扫描恒按日频估值取数（周期控件已置灰）：这里显式发 "d"，
            //   一是候选目录（全A股）要按 lday 枚举，二是提交体里不带一个会误导
            //   后人的 "5m"。后端对该模式另有兜底（AppScan._scan_one 分流时不看 freq）。
            var freq = (_scanMode === "pepb") ? "d" : _scanFreq;
            updateScanTitle();
            status.textContent = "";

            // 标注扫描模式：直接查询标注缓存（全周期，不按 freq 过滤，与扫描来源无关）
            if (_scanMode === "ann") {
                body.innerHTML = '<div class="scan-loading"><div class="spinner"></div><br>正在查询标注数据...</div>';
                fetch("/api/stocks/scan/annotation")
                .then(function(resp) { return resp.json(); })
                .then(function(annData) {
                    _setScanRunning(false);
                    btn.classList.remove("active");
                    btn.textContent = "股票扫描";

                    var codes = annData.codes || [];
                    // 代码形态归一（2026-10-31）：原为 `c.code + "." + c.market`（"600519.sh"），
                    // 而全链路代码契约是 **market 在前、无连接符**（App/AppUtils.py 的
                    // `_get_stock_market_code` 明文「点号写法一律拒绝」）—— 点开这种行会把
                    // 后端解析不出的串塞进输入框，K 线加载失败；顺带让市场分布摘要
                    // （取 code 前两字符）能正常计数，8 个模式的行形态也因此一致。
                    var rows = codes.map(function(c) {
                        return {
                            code: (c.market || "") + c.code,
                            name: c.name || "",
                            freq: c.freq,
                            count: c.count,
                            float_mc: c.float_mc,
                            annotations: c.annotations || []
                        };
                    });
                    var freqLabelMap = {"d": "日K", "w": "周K", "30m": "30分", "15m": "15分", "5m": "5分", "60m": "60分", "1m": "1分", "15s": "15秒"};
                    var head = '<div class="scan-summary">全周期 标注 <span class="scan-num">' + rows.length + '</span> 只</div>';
                    var caliber = '<div class="scan-summary" style="font-size:10px;color:#7a8399;">'
                        + '查全周期标注库 · 与当前周期、扫描来源无关 · 行内文字 = 距今天最近的一条标注</div>';
                    var rowsHtml = rows.map(function(r) {
                        var full = _closestAnnText(r.annotations);
                        return _scanRowHtml(r, {
                            checked: false,
                            code: r.code,
                            freq: r.freq,
                            // 列宽约放 10 个纯汉字，全文进 title —— 截断因此不再等于
                            // 信息丢失（悬停即可读全）。列内文字**不截字符数**：见
                            // `_closestAnnText` 注释（字符预算在 JS 里必然估错）。
                            title: "点击查看K线图" + (full ? " · 标注：" + full : ""),
                            // 标注模式**不出** 120 日均线列（用户裁定）：这一行已是
                            //   名称/代码/市值/周期/标注文字/条数 7 列，标注文字是唯一
                            //   可伸缩列，再插一列就只剩 6 个汉字。
                            ma120: false,
                            cols: '<span class="scan-col-freq">' + (freqLabelMap[r.freq] || r.freq) + '</span>'
                                + '<span class="scan-col-ann">' + statsEsc(full) + '</span>',
                            tags: '<span class="scan-bsp-tag buy">' + r.count + '条</span>'
                        });
                    }).join("");
                    body.innerHTML = _scanPanelHtml(head, caliber, rows, rowsHtml, "未发现标注股票");
                    updateScanSaveBtn();
                })
                .catch(function(err) {
                    _setScanRunning(false);
                    btn.classList.remove("active");
                    btn.textContent = "股票扫描";
                    body.innerHTML = '<div class="scan-no-result">查询失败: ' + err.message + '</div>';
                });
                return;
            }

            // fx_d / ma / fangliang / bsp 四种扫描模式共用同一条执行管线
            // （原 4 个近复制分支，各含 3 个重复闭包，共 12 份近似副本）。
            // 差异收敛为 spec：mode 字符串 + 结果分类谓词 + 进度/结果渲染函数。
            var runScan = function(spec) {
                var sourceLabel = _scanSourceLabel();
                body.innerHTML = '<div class="scan-loading"><div class="spinner"></div><br>正在读取：' + sourceLabel + '...</div>';
                // ① 板块指数代码**随请求传入**（page_index_code），
                // 不再「先 PUT /scan/set/index 写后端全局、后端再读全局」——
                // 多网页下后设置的页面会覆盖先设置的，两页会按同一指数扫，
                // 静默扫错一整批成分股；② start() 返回本次扫描私有的
                // scan_token，后端按它隔离开始时间与跳过记录，本页的扫描
                // 不会被另一页覆盖。
                var pageIndexCode = (_scanSources.indexOf("page_index") >= 0
                        && chartData && chartData.meta && chartData.meta.symbol)
                        ? chartData.meta.symbol : "";
                var scanToken = "";
                var startUrl = "/api/stocks/scan/start";
                if (pageIndexCode) startUrl += "?page_index_code=" + encodeURIComponent(pageIndexCode);
                Promise.all([
                    fetch(startUrl, { method: "POST" }),
                    _fetchMergedStocks(_scanSources, freq, pageIndexCode)
                ])
                    .then(function(resps) {
                        return resps[0].json().then(function(scanStartData) {
                            if (scanStartData.need_refresh) {
                                _setScanRunning(false);
                                btn.classList.remove("active");
                                body.innerHTML = '<div class="scan-no-result" style="text-align:center;padding:20px;">' +
                                    '<div style="font-size:14px;color:#ff3c3c;margin-bottom:12px;">&#9888; ' + scanStartData.msg + '</div>' +
                                    '<button class="btn" onclick="refreshStockNames();closeScanPanel();" style="margin-top:8px;">立即刷新</button>' +
                                    '</div>';
                                return null;
                            }
                            // 记住本次扫描的会话标识，供 submit / end 携带
                            scanToken = scanStartData.scan_token || "";
                            return resps[1];
                        });
                    })
                    .then(function(data) {
                        if (data === null) return;
                        if (!data || !data.stocks || data.stocks.length === 0) {
                            _setScanRunning(false);
                            btn.classList.remove("active");
                            body.innerHTML = '<div class="scan-no-result">' + sourceLabel + '列表为空或文件不存在</div>';
                            return;
                        }
                        var stocks = data.stocks;
                        var total = stocks.length;
                        var preSkipped = data.pre_skipped || 0;
                        var results = [];
                        var skipped = 0;
                        var completed = 0;

                        body.innerHTML = spec.initialSummary(preSkipped, total);

                        function finishScan(interrupted) {
                            // 先清掉进度节流定时器，避免其 500ms 内的最后一次 _doUpdatePanel
                            // 把"正在扫描"写回 body，覆盖 render* 的结果（spinner 残留）
                            if (_updateTimer) { clearInterval(_updateTimer); _updateTimer = null; }
                            _pendingUpdate = false;
                            // 带 scan_token：结算本页这一次扫描
                            var endUrl = "/api/stocks/scan/end"
                                + (scanToken ? "?scan_token=" + encodeURIComponent(scanToken) : "");
                            fetch(endUrl, { method: "POST" }).then(function() {
                                spec.renderFinal(results, total + preSkipped, preSkipped + skipped, interrupted);
                            });
                        }

                        var _updateTimer = null;
                        var _pendingUpdate = false;
                        function updatePanel() {
                            if (_updateTimer) {
                                _pendingUpdate = true;
                                return;
                            }
                            _doUpdatePanel();
                            _updateTimer = setInterval(function() {
                                if (_pendingUpdate) {
                                    _pendingUpdate = false;
                                    _doUpdatePanel();
                                } else {
                                    clearInterval(_updateTimer);
                                    _updateTimer = null;
                                }
                            }, 500);
                        }
                        function _doUpdatePanel() {
                            // 进度期与终态**同一个装配器**（块序只此一份）：
                            //   头部行不同，其余（口径行 / 市场分布行 / 行列表）同源。
                            body.innerHTML = _scanPanelHtml(
                                spec.progressLine(completed, total, preSkipped, skipped, results),
                                spec.caliber ? spec.caliber(results) : "",
                                results,
                                results.length ? spec.renderRows(results) : "",
                                spec.emptyText);
                            updateScanSaveBtn();
                        }

                        // 提交到后端执行池，轮询增量结果
                        // （单票响应同形，模式过滤/渲染逻辑零改动）
                        btn.textContent = "中断扫描";
                        _asyncScanAll(stocks, {freq: freq, mode: spec.mode, recent: spec.recent, source: _scanSources.join(","), bsp_types: spec.bsp_types, scan_token: scanToken, rsi_over: _rsiOverUser, rsi_under: _rsiUnderUser}, function(data) {
                            completed++;
                            if (data.skipped) { skipped++; }
                            else if (data.error) { skipped++; }
                            else if (spec.classify(data)) {
                                // 响应**原样**入列：行字段由后端 scan_one 单点给全
                                //   （含 float_mc / below_ma120 / ma120_val），前端
                                //   不得再加"字段白名单"—— 8 个模式里只有均线加过，
                                //   于是它连漏两列（市值、120 日均线）。列要什么字段，
                                //   由 `_scanRowHtml` 决定，不在收数处裁剪。
                                results.push(data);
                            }
                            updatePanel();
                        }, function(err, interrupted) {
                            if (err) {
                                console.error("[" + spec.errLabel + "] " + err);
                                _setScanRunning(false);
                                _scanAborted = false;
                                btn.classList.remove("active");
                                btn.textContent = "股票扫描";
                                body.innerHTML = '<div class="scan-no-result">扫描失败: ' + err + '</div>';
                                return;
                            }
                            _setScanRunning(false);
                            _scanAborted = false;
                            btn.classList.remove("active");
                            btn.textContent = "股票扫描";
                            finishScan(interrupted);
                        });
                    })
                    .catch(function(err) {
                        _setScanRunning(false);
                        btn.classList.remove("active");
                        btn.textContent = "股票扫描";
                        body.innerHTML = '<div class="scan-no-result">读取' + sourceLabel + '失败: ' + err.message + '</div>';
                    });
            };

            // fx_d：底分型扫描（最后一个分型是底分型的个股）
            if (_scanMode === "fx_d") {
                runScan({
                    mode: "fx_d",
                    recent: _scanRecentDays,
                    errLabel: "底分型扫描",
                    initialSummary: function(preSkipped, total) {
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 0/' + total + '，跳过 ' + preSkipped + ' 只，底分型 0 只（0 / 0 / 0）</div>';
                    },
                    progressLine: function(completed, total, preSkipped, skipped, results) {
                        var strongest = 0, strong = 0, weak = 0;
                        for (var i = 0; i < results.length; i++) {
                            var s = results[i].fx_strength;
                            if (s === 2) { strongest++; }
                            else if (s === 1) { strong++; }
                            else { weak++; }
                        }
                        var fxSummary = results.length + ' 只（' + strongest + ' / ' + strong + ' / ' + weak + '）';
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 ' + (completed + "/" + total) + '，跳过 ' + (preSkipped + skipped) + ' 只，底分型 ' + fxSummary + '</div>';
                    },
                    classify: function(data) { return !!data.is_fx_d; },
                    // 行与终态共用 `_renderFxDRows`（块序由 _scanPanelHtml 定，这里只给内容）
                    renderRows: _renderFxDRows,
                    caliber: _fxdCaliberHtml,
                    emptyText: "当前周期下未发现底分型股票",
                    renderFinal: function(results, total, skipped, interrupted) {
                        renderFxDScanResults(results, total, skipped, interrupted);
                    }
                });
                return;
            }

            // ma：均线分类扫描（按最新收盘价未攻克的最小周期均线分类）
            if (_scanMode === "ma") {
                runScan({
                    mode: "ma",
                    recent: "1",
                    errLabel: "均线分类扫描",
                    initialSummary: function(preSkipped, total) {
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 0/' + total + '，跳过 ' + preSkipped + ' 只，命中 0 只</div>';
                    },
                    progressLine: function(completed, total, preSkipped, skipped, results) {
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 ' + (completed + "/" + total) + '，跳过 ' + (preSkipped + skipped) + ' 只，命中 ' + results.length + ' 只</div>';
                    },
                    classify: function(data) { return data.ma_category !== undefined && data.ma_category >= 0; },
                    // 本模式曾有一份**字段白名单**（normalize），逐字抄 code/name/
                    //   ma_category/last_close/float_mc 五个字段。它已经连漏两列：
                    //   加流通市值列时漏 float_mc；加 120 日均线列时漏 below_ma120 /
                    //   ma120_val ⇒ 这一列在均线面板里恒为 `--`（用户察觉"第四列
                    //   没有任何显示"）。后端 resp 本来就只有这么几个展示字段，抄
                    //   一遍白名单零收益、漏一项就少一列，故整份删除、响应原样入列。
                    renderRows: _renderMaRows,
                    caliber: _maCaliberHtml,
                    emptyText: "当前周期下未发现均线分类结果",
                    renderFinal: function(results, total, skipped, interrupted) {
                        renderMaScanResults(results, total, skipped, interrupted);
                    }
                });
                return;
            }

            // backtest：回测扫描 —— 对「扫描来源」内每票，按「扫描周期」跑一遍与
            // 页面「回测」按钮**同一套内核**（后端 scan_one 复用同一份 klines 加载
            // 序列调 AppBacktest），结果按期望值(%/笔)从大到小排。
            if (_scanMode === "backtest") {
                runScan({
                    mode: "backtest",
                    // recent 对本模式无意义（弹窗里该输入框已置灰）：整条加载序列
                    // 参与回测。这里传 "1" 只是满足提交体的字段形态，后端忽略它。
                    recent: "1",
                    errLabel: "回测扫描",
                    // 买卖点类型过滤：与页面「回测」按钮同一口径（§4.7.3 共用
                    // bspFilter）。`null`（四类全勾 = 未启用过滤）不带该字段，
                    // `""`（全不勾）如实带 —— 二者语义相反，见 _scanSubmitBody。
                    bsp_types: _btBspTypes(),
                    initialSummary: function(preSkipped, total) {
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在回测 0/' + total + '，跳过 ' + preSkipped + ' 只，有成交 0 只</div>';
                    },
                    progressLine: function(completed, total, preSkipped, skipped, results) {
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在回测 ' + (completed + "/" + total) + '，跳过 ' + (preSkipped + skipped) + ' 只，有成交 ' + results.length + ' 只</div>';
                    },
                    // 只收「至少 1 笔成交」的票（用户裁定）：0 笔的票没有期望值可读，
                    // 混在列表里只会稀释信噪比。"跳过"仍按既有口径单列。
                    classify: function(data) { return (data.filled || 0) >= 1; },
                    renderRows: _renderBacktestRows,
                    caliber: _btCaliberHtml,
                    emptyText: "当前周期下没有股票产生成交",
                    renderFinal: function(results, total, skipped, interrupted) {
                        renderBacktestScanResults(results, total, skipped, interrupted);
                    }
                });
                return;
            }

            // fangliang：放量扫描（最近 N 根内成交额最大者为 A，且 A 大于前 W 根峰值）
            //   W = 后端 app_config.SCAN_FANGLIANG_WINDOW_BARS（默认 120），经
            //   _scanFangliangWindowBars 下发给面板的**披露文案**；判定在后端，
            //   前端不重算 —— 两处口径必须同一句话（见 _fangliangCaliberHtml）。
            if (_scanMode === "fangliang") {
                runScan({
                    mode: "fangliang",
                    recent: _scanRecentDays,
                    errLabel: "放量扫描",
                    initialSummary: function(preSkipped, total) {
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 0/' + total + '，跳过 ' + preSkipped + ' 只，放量 0 只</div>';
                    },
                    progressLine: function(completed, total, preSkipped, skipped, results) {
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 ' + (completed + "/" + total) + '，跳过 ' + (preSkipped + skipped) + ' 只，放量 ' + results.length + ' 只</div>';
                    },
                    classify: function(data) { return !!data.is_fangliang; },
                    renderRows: _renderFangliangRows,
                    caliber: _fangliangCaliberHtml,
                    emptyText: "当前周期下未发现放量标的",
                    renderFinal: function(results, total, skipped, interrupted) {
                        renderFangliangScanResults(results, total, skipped, interrupted);
                    }
                });
                return;
            }

            // lianzhang：连涨扫描（最近 N 根 K 线逐根收红；口径 = K 线图红色，见后端
            //   AppScan.scan_one 的 lianzhang 分支，两处判据必须同一句话）
            if (_scanMode === "lianzhang") {
                runScan({
                    mode: "lianzhang",
                    recent: _scanRecentDays,
                    errLabel: "连涨扫描",
                    initialSummary: function(preSkipped, total) {
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 0/' + total + '，跳过 ' + preSkipped + ' 只，连涨 0 只</div>';
                    },
                    progressLine: function(completed, total, preSkipped, skipped, results) {
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 ' + (completed + "/" + total) + '，跳过 ' + (preSkipped + skipped) + ' 只，连涨 ' + results.length + ' 只</div>';
                    },
                    classify: function(data) { return !!data.is_lianzhang; },
                    renderRows: _renderLianzhangRows,
                    caliber: _lianzhangCaliberHtml,
                    emptyText: "当前周期下未发现连涨标的",
                    renderFinal: function(results, total, skipped, interrupted) {
                        renderLianzhangScanResults(results, total, skipped, interrupted);
                    }
                });
                return;
            }

            // rsi：RSI 超买 / 超卖扫描（最近 N 根内**任一根**的 RSI 值越过阈值即命中）。
            //   判据与阈值全在后端 AppScan.scan_one 的 rsi 分支（同一句话见那里的注释）；
            //   前端只做分组计数与渲染，**不重算 RSI**。
            if (_scanMode === "rsi") {
                runScan({
                    mode: "rsi",
                    recent: _scanRecentDays,
                    errLabel: "RSI扫描",
                    initialSummary: function(preSkipped, total) {
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 0/' + total + '，跳过 ' + preSkipped + ' 只，超卖 0 只，超买 0 只</div>';
                    },
                    progressLine: function(completed, total, preSkipped, skipped, results) {
                        var underCount = 0, overCount = 0;
                        for (var i = 0; i < results.length; i++) {
                            if (_rsiGroupOf(results[i]) === "under") { underCount++; } else { overCount++; }
                        }
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 ' + (completed + "/" + total) + '，跳过 ' + (preSkipped + skipped) + ' 只，超卖 ' + underCount + ' 只，超买 ' + overCount + ' 只</div>';
                    },
                    classify: function(data) { return !!data.is_rsi; },
                    renderRows: _renderRsiRows,
                    caliber: _rsiCaliberHtml,
                    emptyText: "当前周期下未发现 RSI 超买/超卖标的",
                    renderFinal: function(results, total, skipped, interrupted) {
                        renderRsiScanResults(results, total, skipped, interrupted);
                    }
                });
                return;
            }

            // pepb：PE-Band 触底扫描 —— 找出「最新 PE ≤ D 线」的个股。
            //   判据与档位全在后端 App/AppPEPB.pepb_scan_levels（与面板「PE/PB
            //   BAND」同一条取数链、同一个分档函数），前端只排序与渲染，**不重算
            //   档位** —— 重算一份必然与图上画的漂移。
            //   本模式不消费 bsp_types / rsi_*；recent 传 "1" 只是满足提交体形态
            //   （弹窗里该输入框已置灰，后端也不读）。
            if (_scanMode === "pepb") {
                runScan({
                    mode: "pepb",
                    recent: "1",
                    errLabel: "PE-Band 扫描",
                    initialSummary: function(preSkipped, total) {
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 0/' + total + '，跳过 ' + preSkipped + ' 只，PE 低于 D 线 0 只</div>';
                    },
                    progressLine: function(completed, total, preSkipped, skipped, results) {
                        return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 ' + (completed + "/" + total) + '，跳过 ' + (preSkipped + skipped) + ' 只，PE 低于 D 线 ' + results.length + ' 只</div>';
                    },
                    classify: function(data) { return !!data.is_pepb; },
                    renderRows: _renderPepbRows,
                    caliber: _pepbCaliberHtml,
                    emptyText: "未发现 PE 低于 D 线的个股",
                    renderFinal: function(results, total, skipped, interrupted) {
                        renderPepbScanResults(results, total, skipped, interrupted);
                    }
                });
                return;
            }

            // 买卖点扫描模式（默认）：按最新买卖点类型排序，先买点后卖点
            runScan({
                mode: "",
                recent: _scanRecentDays,
                errLabel: "买卖点扫描",
                // 买卖点类型过滤：与「设置 → 买卖点类型」同口径（2026-10-06 用户
                // 拍板）—— 判据在后端复用 Backtest.Filter.bsp_type_allowed（与
                // Trading 引擎 `_bsp_type_allowed` 逐字同源），故**图上画的 =
                // 扫描扫的 = 自动下单用的**。与「回测扫描」走同一个 _btBspTypes()，
                // 两个模式因此行为一致。四态语义见 _scanSubmitBody。
                bsp_types: _btBspTypes(),
                initialSummary: function(preSkipped, total) {
                    return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 0/' + total + '，跳过 ' + preSkipped + ' 只，买点 0 只，卖点 0 只</div>';
                },
                progressLine: function(completed, total, preSkipped, skipped, results) {
                    var buyCount = 0, sellCount = 0;
                    for (var i = 0; i < results.length; i++) {
                        if (isLatestBspBuy(results[i])) { buyCount++; } else { sellCount++; }
                    }
                    return '<div class="scan-loading"><div class="spinner"></div><br>正在扫描 ' + (completed + "/" + total) + '，跳过 ' + (preSkipped + skipped) + ' 只，买点 ' + buyCount + ' 只，卖点 ' + sellCount + ' 只</div>';
                },
                classify: function(data) {
                    return (data.buy_points && data.buy_points.length > 0) || (data.sell_points && data.sell_points.length > 0);
                },
                renderRows: _renderBspRows,
                caliber: _bspCaliberHtml,
                emptyText: "当前周期下未发现买卖点股票",
                renderFinal: function(results, total, skipped, interrupted) {
                    renderScanResults(results, total, skipped, interrupted);
                }
            });
        }


        // ============================================================
        // 股票名称刷新（原 GBBQ 刷新，现在仅刷新股票名称缓存）
        // ============================================================
        // ── 刷新股票名称 / 板块文件 / 指数归属 ────────────────────────────
        //   2026-11-20：页内文字进度（#refresh-status）已删。删因是它**不是**中性
        //   展示：那段 step 文案是 .header-right 里的 flex 项，实测（无头 Chrome 157，
        //   1920/1600/1440/1366/1280 五档，喂后端真实文案）——短文案「刷新股票名...」
        //   一出现，右半段控件整体左移 72–78px；真实长文案
        //   「下载成分股 3/9: infoharbor_block.dat（自定义板块）」（TdxAPI.refresh_block_files
        //   的 progress_callback 原文）左移最多 272.6px，并在 ≤1440px 视口把顶栏撑出
        //   横向滚动条（1440 溢出 89px / 1366 溢出 53px / 1280 溢出 139px）。
        //   后端 log 已逐步打印（[股名刷新] 步骤N/5 …、[板块刷新] …），页面上不重复。
        //   页内信号只剩四个，**都不参与顶栏布局**：图标转圈（进行中）、按钮置灰
        //   （防重入）、失败走 showAlert（原有）、成功走 showToast（2026-11-21 补）。
        //   补成功的动因是成功/失败不对称：失败有模态，成功只剩「图标停转」——
        //   一次几十秒的刷新跑完，用户无法区分「跑完了」和「早就停了」。toast 栈
        //   是 position:fixed 的独立层，不进 .header-right 的 flex 流，因此不会
        //   重现上面那段横移 / 横向滚动条。
        function _resetRefreshBtn(btn) {
            btn.disabled = false;
            btn.classList.remove("active");
            btn.querySelector("svg").style.animation = "";
        }

        window.refreshStockNames = function() {
            var btn = document.getElementById("btn-refresh");
            if (btn.disabled) return;
            btn.disabled = true;
            btn.classList.add("active");
            btn.querySelector("svg").style.animation = "spin 1s linear infinite";

            fetch("/api/stocks/refresh", { method: "POST" })
                .then(function(resp) { return resp.json(); })
                .then(function(data) {
                    // started / already_running 一样进轮询：后端守卫保证只有一条真线程，
                    // 前端只盯 running 旗（原先是两个内容完全相同的分支）。
                    pollRefreshStatus(btn);
                })
                .catch(function(err) {
                    _resetRefreshBtn(btn);
                    showAlert("启动刷新失败: " + err.message);
                });
        };

        function pollRefreshStatus(btn) {
            fetch("/api/stocks/refresh/read/status")
                .then(function(resp) { return resp.json(); })
                .then(function(data) {
                    if (data.running) {
                        setTimeout(function() { pollRefreshStatus(btn); }, 500);
                    } else {
                        _resetRefreshBtn(btn);
                        // 成功与失败必须对称：失败有弹窗，成功也给一条不占布局的
                        // 提示（2026-11-21 P3-6）。数据里带 error 才算失败，其余
                        // 终态（含 already_running 被别人跑完）都是完成。
                        if (data.error) showAlert("刷新失败: " + data.error);
                        else showToast("刷新完成");
                    }
                })
                .catch(function() {
                    _resetRefreshBtn(btn);
                });
        }

        // ── 终态装配：6 个模式共用的一块（头部汇总行 + 口径行 + 市场分布行 + 行/空态）──
        //   历史（2026-10-31 前）：每个模式一份 `renderXxxScanResults`，各自拼一遍
        //   这四块，块序还各不相同（有的把口径行摆市场分布行前面，有的后面）；
        //   行循环更是各写两遍（进度期一份、终态一份）—— 加一列要改 8 处，漏一处
        //   就是"某个模式少一列"，而市场分布行在放量/底分型/买卖点上**扫完就消失**
        //   正是两份副本漂移的直接结果。
        //   现在：行由 `_renderXxxRows` 出（进度/终态同一份），块序由 `_scanPanelHtml` 定。
        function _scanSummaryLine(countsHtml, total, skipped, interrupted) {
            var label = interrupted ? "（已中断）" : "";
            return '<div class="scan-summary">' + _scanSourceLabel() + ' <span class="scan-num">' + total
                + '</span> 只，跳过 <span class="scan-num">' + skipped + '</span> 只，扫描 <span class="scan-num">' + (total - skipped)
                + '</span> 只' + (countsHtml ? '，' + countsHtml : '') + label + '</div>';
        }

        // 终态写面板（6 个模式共用）。rowsFn / caliber 按**函数**传入，保证与
        //   进度期用的是同一份实现（不是同一段文案抄两遍）。
        function _paintScanFinal(countsHtml, caliber, results, rowsFn, emptyText,
                                 total, skipped, interrupted) {
            document.getElementById("scan-body").innerHTML = _scanPanelHtml(
                _scanSummaryLine(countsHtml, total, skipped, interrupted),
                caliber, results,
                results.length ? rowsFn(results) : "",
                emptyText);
            updateScanSaveBtn();
        }

        // ── 买/卖点扫描（默认模式）─────────────────────────────────────
        // 买卖点类型口径披露：扫描按它做**事前过滤**（后端同一门）。
        //   不写出来的话，勾选被改过 / 全不勾时用户只会看到"图上有买卖点、扫描却没
        //   扫到"，然后当成 bug 来查。措辞必须点明「事前」：被拒类型**不参与**
        //   "最新买卖点是买还是卖"的判定（§4.7.3 定案）—— 说成"结果里过滤掉"是错的。
        function _bspCaliberHtml() {
            return '<div class="scan-summary" style="font-size:10px;color:#7a8399;">'
                + '买卖点类型：' + statsEsc(_btBspTypesLabel(_btBspTypes()))
                + ' · 未勾选的类型不参与判定（事前过滤，非事后过滤）</div>';
        }

        // 买卖点结果行（进度期与终态共用一份）
        //   列：名称 · 代码 · 市值 · 120均线 · 买卖点标签；勾选：最新为买点。
        function _renderBspRows(results) {
            results.sort(function(a, b) { return getLatestBspSortKey(a) - getLatestBspSortKey(b); });
            var html = "";
            for (var i = 0; i < results.length; i++) {
                var r = results[i];
                html += _scanRowHtml(r, {
                    checked: isLatestBspBuy(r),
                    tags: buildBspTagsHtml(r.buy_points, r.sell_points)
                });
            }
            return html;
        }

        function renderScanResults(results, total, skipped, interrupted) {
            var buyCount = 0, sellCount = 0;
            for (var i = 0; i < results.length; i++) {
                if (isLatestBspBuy(results[i])) { buyCount++; } else { sellCount++; }
            }
            _paintScanFinal('买点 <span class="scan-num">' + buyCount + '</span> 只，卖点 <span class="scan-num">' + sellCount + '</span> 只',
                _bspCaliberHtml(), results, _renderBspRows,
                "当前周期下未发现买卖点股票", total, skipped, interrupted);
        }

        // ── 底分型扫描（fx_d）────────────────────────────────────────
        // 行：名称 · 代码 · 市值 · 标签（最强/强/弱分型）；勾选：强与最强。
        function _renderFxDRows(results) {
            results.sort(function(a, b) { return b.fx_strength - a.fx_strength; });
            var html = "";
            for (var i = 0; i < results.length; i++) {
                var r = results[i];
                var label = "弱分型", cls = "fx-weak", checked = false;
                if (r.fx_strength === 2) { label = "最强分型"; cls = "fx-strongest"; checked = true; }
                else if (r.fx_strength === 1) { label = "强分型"; cls = "fx-strong"; checked = true; }
                html += _scanRowHtml(r, {
                    checked: checked,
                    tags: '<span class="scan-bsp-tag ' + cls + '">' + label + '</span>'
                });
            }
            return html;
        }

        function renderFxDScanResults(results, total, skipped, interrupted) {
            var strongest = 0, strong = 0, weak = 0;
            for (var i = 0; i < results.length; i++) {
                var s = results[i].fx_strength;
                if (s === 2) { strongest++; }
                else if (s === 1) { strong++; }
                else { weak++; }
            }
            _paintScanFinal('底分型 <span class="scan-num">' + results.length + '</span> 只（' + strongest + ' / '
                + strong + ' / ' + weak + '）',
                _fxdCaliberHtml(), results, _renderFxDRows,
                "当前周期下未发现底分型股票", total, skipped, interrupted);
        }

        // 底分型口径披露行：判据是"最后一笔向下且已确认"，强度取该笔的 fx_strength
        //   三档 —— 不写出来，用户看到同一根底分型有时算"强"有时算"弱"只会当成 bug。
        function _fxdCaliberHtml() {
            return '<div class="scan-summary" style="font-size:10px;color:#7a8399;">'
                + '判据：最后一笔向下且已确认（is_sure）；强度按该笔分型强度分 最强 / 强 / 弱 三档</div>';
        }

        // ── 均线分类扫描（ma）────────────────────────────────────────
        // 行：名称 · 代码 · 市值 · 标签（类0~类8）；勾选：类 ≤ 3（强侧）。
        function _renderMaRows(results) {
            results.sort(function(a, b) { return a.ma_category - b.ma_category; });
            var html = "";
            for (var i = 0; i < results.length; i++) {
                var r = results[i];
                var cat = r.ma_category;
                html += _scanRowHtml(r, {
                    checked: cat <= 3,
                    tags: '<span class="scan-bsp-tag ma-cat' + cat + '">类' + cat + '</span>'
                });
            }
            return html;
        }

        function renderMaScanResults(results, total, skipped, interrupted) {
            var catCounts = {};
            for (var i = 0; i < results.length; i++) {
                var c = results[i].ma_category;
                catCounts[c] = (catCounts[c] || 0) + 1;
            }
            var catParts = [];
            for (var cat = 0; cat <= 8; cat++) {
                if (catCounts[cat]) { catParts.push("类" + cat + " <span class=\"scan-num\">" + catCounts[cat] + "</span> 只"); }
            }
            _paintScanFinal(catParts.length > 0 ? catParts.join("，") : "无",
                _maCaliberHtml(), results, _renderMaRows,
                "当前周期下未发现均线分类结果", total, skipped, interrupted);
        }

        // 均线口径披露行：类 N = 最新收盘价**未攻克**的最小周期均线序号（8 条均线
        //   5/13/21/34/55/89/144/233，"类0"= 全部攻克 = 最强）。这条不写，面板上的
        //   "类3" 就只是一串数字 —— 8 个模式里唯独均线的判据完全推不出来。
        function _maCaliberHtml() {
            return '<div class="scan-summary" style="font-size:10px;color:#7a8399;">'
                + '判据：最新收盘价站上 8 条均线（5/13/21/34/55/89/144/233）中的前 K 条，'
                + '类号 = 8 − K（类0 最强 = 全部站上，类8 最弱 = 一条都没站上）</div>';
        }

        // ── 放量扫描（fangliang）─────────────────────────────────────
        // 放量扫描口径披露行 —— 与连涨披露行（renderLianzhangScanResults）**同构**：
        //   同一 class（scan-summary）+ 同一字号/颜色，面板上两种模式的解释读起来是一套。
        //
        //   为什么必须写：放量判据不是「最近 N 根天天放量」，而是「最近 N 根里**最猛
        //   的那一根**，比它前面的比较窗口内任何一根都猛」—— 这条不看代码推不出来。
        //   不写清楚，用户看到图上某一根明明是巨量柱却没被扫出来（那根不在最近 N 根
        //   内 / 或没超过前窗峰值），只会当成 bug 来查。
        //
        //   窗口根数取自 _scanFangliangWindowBars（SSOT = 后端 SCAN_FANGLIANG_WINDOW_BARS），
        //   **不在文案里硬编码 120**；未拉到（离线/旧缓存）时回落中性措辞，宁可不给数字
        //   也不给错的数字。窗口根数、比较基准、数据不足的跳过语义三者都要说全。
        function _fangliangCaliberHtml() {
            var w = _scanFangliangWindowBars;
            var windowTxt = (typeof w === "number" && w >= 1)
                ? ('其前 ' + w + ' 根')
                : '其前一段比较窗口';
            return '<div class="scan-summary" style="font-size:10px;color:#7a8399;">'
                + '最近 ' + _scanRecentDays + ' 根 · 判据：其中成交额最大的一根'
                + ' > ' + windowTxt + '的最高成交额（成交额创新高即放量，比较窗口不足则不参评）。'
                + '成交额最大的那根K线收阳=红放量，收阴或平盘=青放量'
                + '</div>';
        }

        // 放量结果行（进度期与终态共用一份）
        //   列：名称 · 代码 · 市值 · 标签（阳线红 / 阴线青）；勾选：A 收阳。
        function _renderFangliangRows(results) {
            // 动态排序：红色（A为阳线，a_is_rise=true）排前面，绿色排后面；仅红色勾选
            results.sort(function(a, b) {
                return ((b.a_is_rise ? 1 : 0) - (a.a_is_rise ? 1 : 0));
            });
            var html = "";
            for (var i = 0; i < results.length; i++) {
                var r = results[i];
                html += _scanRowHtml(r, {
                    checked: !!r.a_is_rise,
                    tags: buildFangliangTagHtml(r)
                });
            }
            return html;
        }

        function renderFangliangScanResults(results, total, skipped, interrupted) {
            _paintScanFinal('放量 <span class="scan-num">' + results.length + '</span> 只',
                _fangliangCaliberHtml(), results, _renderFangliangRows,
                "当前周期下未发现放量标的", total, skipped, interrupted);
        }

        // ── 连涨扫描（lianzhang）─────────────────────────────────────
        // 连涨标签HTML：口径 = K 线红色（close > open），与 K 线图红柱同色
        function buildLianzhangTagHtml(data) {
            var n = data.recent_days || 0;
            return '<span class="scan-bsp-tag scan-tag-up">' + n + '连涨</span>';
        }

        // 连涨结果行（进度期与终态共用同一份，避免两处漂移）
        //   列：名称 · 代码 · 市值 ·「N连涨」标签 · 区间涨幅（降序，涨红跌绿）
        //   涨幅口径 = K 线图底部**十字白框**：悬停窗口首根时的读数（基期 = 首根
        //   前收，终点 = 末根收盘）—— 与后端 gain_pct 同一口径，**不是**首根开盘。
        //   勾选：命中即勾 —— 本模式的每一行都已满足判据，不存在「命中但有强弱之分」。
        function _renderLianzhangRows(results) {
            results.sort(function(a, b) { return (b.gain_pct || 0) - (a.gain_pct || 0); });
            var html = "";
            for (var i = 0; i < results.length; i++) {
                var r = results[i];
                var g = Number(r.gain_pct || 0);
                html += _scanRowHtml(r, {
                    checked: true,
                    cols: '<span class="scan-col-expect" style="color:' + _btCol(g) + '">' + _btPct(g) + '</span>',
                    tags: buildLianzhangTagHtml(r)
                });
            }
            return html;
        }

        // 连涨口径披露：判据与 K 线红色同源（收盘 > 开盘，平盘白线不算）；
        //   涨幅与 K 线图底部**十字白框**同源 —— 悬停窗口首根时的读数
        //   （基期 = 首根的前一根收盘，终点 = 末根收盘），**不是**首根开盘。
        //   不写清楚必被当成「图上明明是红的却没扫到」或「涨幅跟白框对不上」来查。
        function _lianzhangCaliberHtml() {
            return '<div class="scan-summary" style="font-size:10px;color:#7a8399;">'
                + '最近 ' + _scanRecentDays + ' 根 · 判据：逐根收红（收盘 > 开盘，平盘不算）'
                + ' · 涨幅 = 首根的前一根收盘 → 末根收盘（同 K 线图底部白框读数，非首根开盘）</div>';
        }

        function renderLianzhangScanResults(results, total, skipped, interrupted) {
            _paintScanFinal('连涨 <span class="scan-num">' + results.length + '</span> 只', _lianzhangCaliberHtml(),
                results, _renderLianzhangRows,
                "当前周期下未发现连涨标的", total, skipped, interrupted);
        }

        // ── RSI 扫描（rsi 模式）─────────────────────────────────────────
        // 组别读取：后端 rsi_group 是归类判定的**唯一事实源**（口径见
        //   AppScan.scan_one 的 rsi 分支：先看窗口末根，末根中性时超卖优先）。
        //   字段缺失（异常行 / 旧缓存）时按**同源字段分层兜底** —— 重演后端
        //   同一判据，不引入第二套口径：
        //     ① 阈值取该行**自带**的 rsi_under / rsi_over（后端每行回传）；
        //        无自带才退当前生效值 —— 扫描后用户改了配置时，行内字段仍是
        //        该行扫描时的口径（与 _rsiCaliberHtml 同约定）；
        //     ② 末根优先：rsi_last 越界即定组（与后端同序、同 <= / >= 边界）；
        //     ③ rsi_last 缺失或中性时退命中方向 rsi_hit_under（>0 ⇒ under，
        //        否则 over，同「超卖优先」）；
        //     ④ 连 hit 也无（理论上不可达，后端命中行必带）：确定性默认 over，
        //        不引入第三态。
        //   兜底只应对异常行/旧缓存；正常链路 rsi_group 恒在（后端每行输出）。
        function _rsiGroupOf(r) {
            r = r || {};
            if (r.rsi_group === "under" || r.rsi_group === "over") return r.rsi_group;
            var u = (r.rsi_under == null) ? RSI_SEG_UNDER : Number(r.rsi_under);
            var o = (r.rsi_over == null) ? RSI_SEG_OVER : Number(r.rsi_over);
            var v = Number(r.rsi_last);
            if (isFinite(v)) {
                if (isFinite(u) && v <= u) return "under";
                if (isFinite(o) && v >= o) return "over";
            }
            return (Number(r.rsi_hit_under) || 0) ? "under" : "over";
        }

        // RSI 标签HTML：配色与 K 线图副图 RSI **分段着色**同源（rsiColorOf）——
        //   超买 → MACD 红（.scan-tag-up = COLORS.macdUp）、超卖 → MACD 青
        //   （.scan-tag-down = COLORS.macdDown），正是副图折线越过上/下沿时的两段取色。
        //   文本 = 组名 + 关键极值（超卖取窗口最小 / 超买取窗口最大，**与排序键
        //   同一取值**，标签与排序不许各算一份）+ 越界根数/窗口根数。
        function buildRsiTagHtml(r) {
            var isUnder = _rsiGroupOf(r) === "under";
            var n = Number(r.recent_days || _scanRecentDays) || 0;
            var hits = Number(isUnder ? r.rsi_hit_under : r.rsi_hit_over) || 0;
            var v = Number(isUnder ? r.rsi_min : r.rsi_max);
            var txt = (isUnder ? "超卖 " : "超买 ") + (isFinite(v) ? v.toFixed(1) : "--");
            if (n > 0) { txt += " (" + hits + "/" + n + ")"; }
            return '<span class="scan-bsp-tag ' + (isUnder ? "scan-tag-down" : "scan-tag-up") + '">' + txt + '</span>';
        }

        // RSI 口径披露行 —— 与连涨/放量披露行**同构**（同 class + 同字号/颜色），
        //   进度期与终态共用同一份（防两处漂移）。
        //   **面板只留判据一句话**：含边界口径、与副图同源、排序规则等**实现侧
        //   保证一律不上面板** —— 它们分别由 AppScan 分支的 >= / <= 判据、rsiColorOf
        //   与 Test/test_scan_rsi_mode.py 钉住；写上面板只会变成读者看不懂的术语堆叠。
        //   阈值口径（阈值可配置化后）：**本次扫描实际生效值优先** —— 后端每行回传
        //   rsi_over / rsi_under；缺省（空面板 / 无回传字段）回落当前生效阈值
        //   （RSI_SEG_OVER / RSI_SEG_UNDER，派生自 RSI_REF_VALUES；**不写第二遍数字**）。
        //   扫描完成后用户再改配置，面板文案不跟着变，与已扫出的结果集保持同一口径。
        function _rsiCaliberHtml(rows) {
            var o = RSI_SEG_OVER, u = RSI_SEG_UNDER;
            if (rows && rows.length) {
                var r0 = rows[0] || {};
                if (r0.rsi_over != null && r0.rsi_under != null) {
                    o = r0.rsi_over; u = r0.rsi_under;
                }
            }
            return '<div class="scan-summary" style="font-size:10px;color:#7a8399;">'
                + '最近 ' + _scanRecentDays + ' 根 · 判据：其中任一根 RSI ≥ ' + o
                + '（超买）或 ≤ ' + u + '（超卖）</div>';
        }

        // RSI 结果行渲染（进度期与终态共用同一份，避免两处漂移）
        //   列：名称 · 代码 · 市值 ·「超卖/超买 + 极值 + 越界根数」标签
        //   组间（用户 2026-10-12 拍板）：**超卖组整体**排在超买组之前。
        //   组内（用户拍板「按极值」）：
        //     超卖组 → 窗口**最小** RSI 升序（跌得最深的排最前）；
        //     超买组 → 窗口**最大** RSI 降序（冲得最高的排最前）。
        //   勾选：命中即勾 —— 每行都已满足判据，与连涨/放量同约定。
        function _renderRsiRows(results) {
            results.sort(function(a, b) {
                var ga = _rsiGroupOf(a), gb = _rsiGroupOf(b);
                if (ga !== gb) { return ga === "under" ? -1 : 1; }
                if (ga === "under") {
                    return (Number(a.rsi_min) || 0) - (Number(b.rsi_min) || 0);
                }
                return (Number(b.rsi_max) || 0) - (Number(a.rsi_max) || 0);
            });
            var html = "";
            for (var i = 0; i < results.length; i++) {
                html += _scanRowHtml(results[i], { checked: true, tags: buildRsiTagHtml(results[i]) });
            }
            return html;
        }

        function renderRsiScanResults(results, total, skipped, interrupted) {
            var underCount = 0, overCount = 0;
            for (var i = 0; i < results.length; i++) {
                if (_rsiGroupOf(results[i]) === "under") { underCount++; } else { overCount++; }
            }
            // 空结果同样给披露行（口径不该只在有票时才出现）—— 与放量同约定。
            _paintScanFinal('超卖 <span class="scan-num">' + underCount + '</span> 只，超买 <span class="scan-num">' + overCount + '</span> 只',
                _rsiCaliberHtml(results), results, _renderRsiRows,
                "当前周期下未发现 RSI 超买/超卖标的", total, skipped, interrupted);
        }

        // ── PE-Band 触底扫描（pepb 模式）───────────────────────────────
        // 判据（后端唯一事实源 `App/AppPEPB.pepb_scan_levels`）：最新一条 PE ≤
        //   **D 线** —— 五档带线里**倒数第二低**的那条（E = 区间最低 = mults[0]、
        //   D = E + step = mults[1]）。同一交易日上 D 线价格 = D × 收盘/PE，所以
        //   「白线最新值 ≤ D 线最新值」与「PE ≤ D」是**同一个判定**，不是近似。
        //   前端不重算档位：一旦这里也算一遍，图上与列表迟早两套数。
        // 排序（用户 2026-12-06 口径）：当前 PE **降序**。
        // 列（用户 2026-12-06 口径）：`D 24.50`（阈值）在前、`PE 23.02`（当前）在后；
        //   标签：↓ 到 E 线（五档最低）还剩多少下跌空间；PE 恰为窗口最低时写
        //   「已到E」（不是「已破E」—— 严格跌破不可达，见 `buildPepbGapTagHtml`），
        //   再一枚年限标签。
        //   跌幅口径由后端 `pct_to_e` 给，前端**不重算**：(PE−E)/PE 与价格跌幅同解。
        // 120 日均线列**不出**（ma120:false）：本模式不加载 K 线，用 PE-Band 自己的
        //   收盘算一条会和其余模式（前复权 K 线）同名不同口径。
        function _pepbNum(v, digits) {
            // 缺值出 `--`，**不写 0.00**：0 是一个会被当成"PE 为零"的真实数值
            // （与 `_fmtFloatMc` 同一条约定）。Number(null) === 0 是这个坑的来源。
            if (v === null || v === undefined || v === "") return "--";
            var n = Number(v);
            if (!isFinite(n)) return "--";
            return n.toFixed(digits == null ? 2 : digits);
        }

        // 跌幅标签（用户 2026-12-06 口径）：**E 线比当前 PE 还低多少 %**，
        //   即从现价抄底后到 E 线（五档最低）还剩多少下跌空间。数值由后端
        //   `pct_to_e = (current_pe − e_pe) / current_pe × 100` 给（唯一事实源）；
        //   前端只做格式化与配色，绝不再算一遍。
        //   配色沿用面板的下行青（与「跌破 120 日线」同一个记号：还能往下走）。
        //
        //   **「已破E」是个不存在的状态**：E = 区间最低 PE，而当前 PE 就是同一
        //   条序列的末值 ⇒ (PE−E)/PE 恒 ≥ 0，最极端只能是 0（当日即窗口新低）。
        //   旧写法用 `gap <= 0` 判「已破」，把**相等**读成了**跌破** —— 国货航
        //   sz001391 就是这么被误标的（实测当前 PE 20.2889 正是 1.93 年样本的
        //   最低值，pct_to_e = 0.0）。故：`at_e`（后端布尔）或 gap === 0 → 「已到E」；
        //   gap < 0 只作取整边界的兜底，仍如实写「已破E」，正常取数走不到。
        function buildPepbGapTagHtml(r) {
            var gap = Number(r.pct_to_e);
            if (!isFinite(gap) || !isFinite(Number(r.current_pe))) return "";
            if (r.at_e === true || gap === 0) {
                return '<span class="scan-bsp-tag scan-tag-up" title="'
                    + "当前 PE 与 E 线（五档最低 = 窗口最低）重合：今日即区间新低，"
                    + "下方没有更低的历史估值可比，无剩余下跌空间"
                    + '">已到E</span>';
            }
            if (gap < 0) {
                // 兜底：E 是同一序列的最小值，只有浮点取整边界能落到这里。
                return '<span class="scan-bsp-tag scan-tag-up" title="'
                    + "pct_to_e < 0（仅取整边界可达）：当前 PE 低于 E 线"
                    + '">已破E</span>';
            }
            var title = "到 E 线（五档最低）还有 " + gap.toFixed(1)
                + "% 下跌空间；E 线比当前 PE 低 " + gap.toFixed(2) + "%";
            return '<span class="scan-bsp-tag scan-tag-down" title="' + title
                + '">' + "↓" + gap.toFixed(1) + '%</span>';
        }

        // 历史年限标签：**恒出一格**（满窗口写 "10年"，不足写 "PE x.x年"）。
        //   原先只在不足 10 年时出现 —— 同一面板里有的行 7 列、有的 6 列，标签
        //   起点也跟着漂移，用户看到的就是一排"犬牙交错"。恒定一格才能让列
        //   边界逐行严格一致（配合 `.scan-col-tags-fixed` 的定宽）。
        //   **年限短必须带 "PE" 前缀**：这个数打的是「正 PE 样本」的跨度，不是
        //   上市年限。裸写 "1.7年" 已经真实引发过质疑 —— 寒武纪 2020 上市、
        //   2026 年了，用户合理地问「凭什么只有 1.7 年」。真相是原始 1548 条里
        //   1138 条处于亏损期（PE ≤ 0，不进五档），正 PE 只剩 410 条 / 1.68 年。
        //   tooltip 把这层差额摊开，标签本身则只留 "PE " 当提示。
        function _pepbYearsTitle(r) {
            var y = Number(r.pe_years);
            var raw = Number(r.pe_raw_days), neg = Number(r.pe_neg_days);
            var txt = "正 PE 样本 ";
            if (r.pe_start && r.pe_end) { txt += r.pe_start + " ~ " + r.pe_end; }
            if (isFinite(y)) { txt += "（" + y.toFixed(1) + " 年）"; }
            if (isFinite(raw) && isFinite(neg) && neg > 0) {
                txt += "；原始 " + raw + " 条中 " + neg + " 条为亏损期（PE ≤ 0），"
                    + "不进五档 —— 年限短是亏损期不计入，不是数据缺失";
            } else {
                txt += "；亏损期（PE ≤ 0）不进五档";
            }
            return txt;
        }

        function buildPepbYearsTagHtml(r) {
            var y = (r || {}).pe_years;
            // 缺值出 `--`，不写 "0.0年"：Number(null) === 0，会渲染成"上市不足
            //   一年"—— 比"没有数据"更误导（与 `_pepbNum` 同一条约定）。
            var txt;
            if (y === null || y === undefined || y === "" || !isFinite(Number(y))) {
                txt = "--";
            } else {
                txt = Number(y) >= 9.5 ? "10年" : "PE " + Number(y).toFixed(1) + "年";
            }
            return '<span class="scan-bsp-tag scan-bsp-more" title="'
                + _pepbYearsTitle(r || {}) + '">' + txt + '</span>';
        }

        function _renderPepbRows(results) {
            results.sort(function(a, b) {
                var x = Number(a.current_pe), y = Number(b.current_pe);
                if (!isFinite(x)) { x = -Infinity; }
                if (!isFinite(y)) { y = -Infinity; }
                return y - x;                       // 当前 PE 降序
            });
            var html = "";
            for (var i = 0; i < results.length; i++) {
                var r = results[i];
                html += _scanRowHtml(r, {
                    checked: true,                  // 每行都已满足判据，命中即勾
                    ma120: false,                   // 本模式不加载 K 线（见上方注释）
                    tagsFixed: true,                // 标签列定宽 → 列边界逐行对齐
                    // 用户口径：先 `D xxx`（阈值）再 `PE xxx`（当前值）
                    cols: '<span class="scan-col-dpe">D ' + _pepbNum(r.d_pe) + '</span>'
                        + '<span class="scan-col-pe">PE ' + _pepbNum(r.current_pe) + '</span>',
                    tags: buildPepbGapTagHtml(r) + buildPepbYearsTagHtml(r)
                });
            }
            return html;
        }

        // 口径披露行：判据一句话（含「价格 ≤ D线 ⟺ PE ≤ D」的等价关系），
        //   外加**不参评三类**——它们是「跳过 N 只」里最容易被误读的部分，
        //   不写出来用户会以为漏扫。
        //   窗口（10Y）不在这里重复：面板标题已经是 `PE-Band · 10Y`，同一条
        //   信息写两遍只会挤掉判据的位置（用户口径：只说判据与不参评三类）。
        //   「年限 = 正 PE 样本」必须写出来：标签上的 "PE 1.7年" 只看一眼仍会被
        //   读成上市年限（已发生过一次），而 tooltip 在扫结果时不会去悬停。
        //   跌幅标签同样要写明基准是 E 线：列的 ↓x.x% 不是「低于 D 线」，而是
        //   「到 E 线还有多少下跌空间」，光看箭头会读成前者。
        function _pepbCaliberHtml(rows) {
            return '<div class="scan-summary" style="font-size:10px;color:#7a8399;">'
                + '判据：最新 PE ≤ D 线（五档带线倒数第二低）'
                + ' · 同一交易日「股价 ≤ D线」与「PE ≤ D」等价'
                + ' · 亏损期 / 数据过旧 / 不足 250 个交易日（881 未映射申万者 60）不参评（计入跳过）'
                + ' · 881 行业指数：映射到申万行业指数（F1≥0.70）的按其官方 PE 判定（最长 10 年，部分 5 年 / 3.3 年），其余走通达信 F10（约半年）'
                + ' · 标签年限 = 正 PE 样本跨度（亏损期不计，非上市年限）'
                + ' · 跌幅标签 = 到 E 线（五档最低）还剩多少下跌空间</div>';
        }

        function renderPepbScanResults(results, total, skipped, interrupted) {
            // 空结果同样给披露行（口径不该只在有票时才出现）—— 与放量/RSI 同约定。
            _paintScanFinal('PE 低于 D 线 <span class="scan-num">' + results.length + '</span> 只',
                _pepbCaliberHtml(results), results, _renderPepbRows,
                "未发现 PE 低于 D 线的标的（个股 / 行业指数）", total, skipped, interrupted);
        }

        // ── 回测扫描（backtest 模式）────────────────────────────────────
        // 买卖点类型过滤的中文披露：取值直接来自页面的 _btBspTypes()，**不重算** ——
        //   重算一份必然与提交给后端的那个串漂移（那里才是真口径）。
        function _btBspTypesLabel(types) {
            if (types === null || types === undefined) return "全部（未启用过滤）";
            if (types === "") return "全不勾（不会有任何成交）";
            return String(types).split(",").map(function(t) {
                return t.trim() + "类";
            }).join("、");
        }

        // 期望值取值：后端 `avg_net_return_pct` 已是百分数（已 ×100，见
        //   App/AppBacktest._pct），前端不再乘。区分 `null`（一笔都没平仓 ⇒
        //   期望值不可算）与 0（可算且为零）—— 排序与配色都要分开处理。
        function _btExpect(r) {
            var v = (r || {}).avg_net_return_pct;
            return (v === null || v === undefined) ? null : Number(v);
        }

        // 结果行渲染（进度期与终态**共用同一份**，避免两处漂移）
        //   列：名称 · 代码 · 市值 · 笔数 · 期望值(%/笔)
        //   排序：期望值从大到小；`null`（一笔都没平仓）沉底，不混在有值中间。
        function _renderBacktestRows(results) {
            results.sort(function(a, b) {
                var x = _btExpect(a), y = _btExpect(b);
                if (x === null && y === null) return 0;
                if (x === null) return 1;                 // 无值一律排在有值之后
                if (y === null) return -1;
                return y - x;
            });
            var html = "";
            for (var i = 0; i < results.length; i++) {
                var r = results[i];
                var exp = _btExpect(r);
                // 区间 / 笔数拆解放悬停：列宽有限，塞进行里会挤掉期望值
                var tip = (r.date_from && r.date_to)
                    ? ("回测区间 " + r.date_from + " ~ " + r.date_to + "（" + r.bars + " 根）"
                       + "，成交 " + r.filled + " 笔（已平 " + r.closed + " / 持仓 " + r.still_open + "）")
                    : "点击查看K线图";
                html += _scanRowHtml(r, {
                    // 默认勾选规则（用户裁定）：期望值 > 0 —— 跑完一键把正期望的票存进自选。
                    //   无值（还有未平仓笔）**不勾**：那是"还没结果"，不是"结果为正"。
                    checked: exp !== null && exp > 0,
                    title: tip,
                    cols: '<span class="scan-col-btcount">' + r.filled + ' 笔</span>'
                        + '<span class="scan-col-expect" style="color:'
                        + (exp === null ? "#8b93a7" : _btCol(exp)) + '">'
                        + (exp === null ? "—" : _btPct(exp)) + '</span>'
                });
            }
            return html;
        }

        function renderBacktestScanResults(results, total, skipped, interrupted) {
            var posCount = 0, naCount = 0;
            for (var i = 0; i < results.length; i++) {
                var e = _btExpect(results[i]);
                if (e === null) { naCount++; }
                else if (e > 0) { posCount++; }
            }
            var counts = '有成交 <span class="scan-num">' + results.length + '</span> 只（期望 > 0 <span class="scan-num">' + posCount + '</span> 只'
                + (naCount > 0 ? '，未平仓 ' + naCount + ' 只' : '') + '）';
            _paintScanFinal(counts, _btCaliberHtml(results), results, _renderBacktestRows,
                "当前周期下没有股票产生成交" + (skipped > 0 ? '（另有 ' + skipped + ' 只被跳过）' : ''),
                total, skipped, interrupted);
        }

        // 回测口径披露行：**必须披露** —— 扫描回测取的是后端 lookback 的最新 N 根，
        //   而页面若处「复盘 / 选点」态，单页回测的加载序列会被截断，同一票两处
        //   数字会不一样；不写清楚，日后必然被当成"回测有 bug"来查。
        //   无命中行时不出版（没有 r0 可读，区间/根数都无从谈起）。
        function _btCaliberHtml(results) {
            if (!results || !results.length) { return ""; }
            var freqLabels = {"d": "日K", "w": "周K", "30m": "30分", "15m": "15分", "5m": "5分"};
            var freqLabel = freqLabels[_scanFreq] || _scanFreq;
            var r0 = results[0];
            return '<div class="scan-summary" style="font-size:10px;color:#7a8399;">'
                + freqLabel + ' · 区间：最新 ' + r0.bars + ' 根（截至 '
                + statsEsc(r0.date_to || "—") + '）'
                + ' · 买卖点类型：' + statsEsc(_btBspTypesLabel(_btBspTypes()))
                + '</div>';
        }

        // 生成复选框HTML
        function isLatestBspBuy(r) {
            var buyPoints = r.buy_points || [];
            var sellPoints = r.sell_points || [];
            if (buyPoints.length === 0 && sellPoints.length === 0) return false;
            var lastBuyDate = buyPoints.length > 0 ? buyPoints[buyPoints.length - 1].date : "";
            var lastSellDate = sellPoints.length > 0 ? sellPoints[sellPoints.length - 1].date : "";
            // 最近的是买点
            if (!lastBuyDate && !lastSellDate) return false;
            if (!lastSellDate) return true;
            if (!lastBuyDate) return false;
            return lastBuyDate >= lastSellDate;
        }

        // 获取最新买卖点的两层排序键：
        // 第一层：先买点(0) 后卖点(1)；第二层：1→2→3→0
        // 返回数值越小排越前：买点一类→1, 买点二类→2, 买点三类→3, 买点0类→4,
        //                       卖点一类→11, 卖点二类→12, 卖点三类→13, 卖点0类→14, 无买卖点→99
        function getLatestBspSortKey(r) {
            var buyPoints = r.buy_points || [];
            var sellPoints = r.sell_points || [];
            if (buyPoints.length === 0 && sellPoints.length === 0) return 99;
            var lastBuyDate = buyPoints.length > 0 ? buyPoints[buyPoints.length - 1].date : "";
            var lastSellDate = sellPoints.length > 0 ? sellPoints[sellPoints.length - 1].date : "";
            var latestPoint = null;
            var isBuy = false;
            if (!lastSellDate) { latestPoint = buyPoints[buyPoints.length - 1]; isBuy = true; }
            else if (!lastBuyDate) { latestPoint = sellPoints[sellPoints.length - 1]; isBuy = false; }
            else if (lastBuyDate >= lastSellDate) { latestPoint = buyPoints[buyPoints.length - 1]; isBuy = true; }
            else { latestPoint = sellPoints[sellPoints.length - 1]; isBuy = false; }
            // 复合串（"1,3"/"1,11"）取**最强**分量：rank 里序号最小者 —— 与「先买点
            // 后卖点、类内 1→2→3→0」的既有排序语一致，"1,3" 按 1 类排。
            var rank = {"1": 1, "2": 2, "3": 3, "0": 4};
            var mains = _bspMainTypes(latestPoint);
            var typeKey = 99;   // 无现役主类型：理论上不可达（存储层只收 target bsp）
            for (var i = 0; i < mains.length; i++) {
                var k = rank[mains[i]];
                if (k && k < typeKey) { typeKey = k; }
            }
            return (isBuy ? 0 : 10) + typeKey;
        }

        function chkBox(code, checked) {
            return '<span class="scan-col-chk" onclick="event.stopPropagation()"><input type="checkbox" value="' + code + '" onchange="updateScanSaveBtn()" ' + (checked ? 'checked' : '') + '/></span>';
        }

        // 「保存到自选」进行中标志。保存链路会在服务端同步等一个登录窗口（时长由后端
        // THS_LOGIN_TIMEOUT 决定，默认 90s；卡死另有超时兜底，整次保存可能远长于窗口
        // 时长）；期间 onchange 会改按钮文案，故用此标志把写入权收归 saveScanToZxg。
        var _scanSaving = false;
        // 保存请求代号：每次 saveScanToZxg 递增。finish/slowTimer 捕获自己那一次的
        // 代号，定时器触发时若已被更新的请求顶掉（seq !== _scanSaveSeq）就放弃 ——
        // 旧请求的收尾不得覆盖新请求的按钮状态与标志（P2-1 时序问题的另一半）。
        var _scanSaveSeq = 0;
        // 点「保存到自选」先弹「备注文字」对话框：这里暂存本次勾选的代码，
        // 确认时连同文字一起交给 _doScanSave；取消/点遮罩/Esc 则什么都不做。
        var _scanSaveCodes = [];

        // 收集勾选的代码并更新按钮状态
        window.updateScanSaveBtn = function() {
            if (_scanSaving) return;      // 保存中：按钮由 saveScanToZxg 独占（含取消态）
            var checks = document.querySelectorAll("#scan-body .scan-col-chk input[type=checkbox]:checked");
            var allCbs = document.querySelectorAll("#scan-body .scan-col-chk input[type=checkbox]");
            var btn = document.getElementById("scan-save-btn");
            btn.disabled = allCbs.length === 0;
            btn.textContent = checks.length > 0 ? "保存到自选(" + checks.length + ")" : "保存到自选";
        };

        // 点「保存到自选」：先弹「备注文字」对话框（可留空 = 只保存不加备注），
        // 确认后由 _doScanSave 提交；取消 / 点遮罩 / Esc = 什么都不做。
        window.saveScanToZxg = function() {
            if (_scanSaving) return;      // 保存/写备注进行中：防直调重入（按钮此时已改绑）
            var checks = document.querySelectorAll("#scan-body .scan-col-chk input[type=checkbox]:checked");
            if (checks.length === 0) return;
            _scanSaveCodes = [];
            checks.forEach(function(cb) { _scanSaveCodes.push(cb.value); });
            var dlg = document.getElementById("ths-note-dialog");
            var inp = document.getElementById("ths-note-input");
            if (!dlg || !inp) {           // 对话框 DOM 缺失（旧缓存页面）→ 退回旧行为：不写备注直接保存
                _doScanSave(_scanSaveCodes.slice(), "");
                return;
            }
            var cnt = document.getElementById("ths-note-count");
            if (cnt) { cnt.textContent = "已勾选 " + _scanSaveCodes.length + " 只 · 文字留空 = 只保存自选，不写备注"; }
            inp.value = "";
            dlg.classList.add("show");
            setTimeout(function() { try { inp.focus(); } catch (e) {} }, 30);
        };

        // 备注文字对话框：确定（空文字也允许 = 不写备注）/ 取消 / 键盘（Enter 确定、Esc 取消）
        window.thsNoteDialogConfirm = function() {
            var dlg = document.getElementById("ths-note-dialog");
            var inp = document.getElementById("ths-note-input");
            var text = inp ? String(inp.value || "").trim() : "";
            if (dlg) dlg.classList.remove("show");
            if (_scanSaving) return;      // 防御：对话框开着期间已有请求在跑
            _doScanSave(_scanSaveCodes.slice(), text);
        };
        window.thsNoteDialogCancel = function() {
            var dlg = document.getElementById("ths-note-dialog");
            if (dlg) dlg.classList.remove("show");
        };
        window.thsNoteDialogKeydown = function(ev) {
            if (!ev) return;
            if (ev.key === "Enter") {
                if (ev.preventDefault) ev.preventDefault();
                thsNoteDialogConfirm();
            } else if (ev.key === "Escape") {
                if (ev.preventDefault) ev.preventDefault();
                if (ev.stopPropagation) ev.stopPropagation();   // 别让全局 Esc 再收起别的层
                thsNoteDialogCancel();
            }
        };

        // 保存勾选到自选股（通达信+同花顺）+ 可选：把 note 文字写入同花顺「备注」列
        // codes: 代码数组；note: 文字内容（空=不写备注）。由备注对话框确认后调用。
        function _doScanSave(codes, note) {
            if (!codes || codes.length === 0) return;
            var btn = document.getElementById("scan-save-btn");
            var seq = ++_scanSaveSeq;     // 本次请求代号（finish/slowTimer 的归属判据）
            _scanSaving = true;
            // 不置 disabled：保存中这个按钮的点击被改绑成「取消」，禁用会让它点不动。
            btn.disabled = false;
            btn.style.cursor = "pointer";
            btn.textContent = "保存中...（点此取消）";
            // 同花顺 Cookie 由后端自动获取；万一要弹登录窗口，请求会停在服务端等登录，
            // 这里补一句说明，避免用户以为卡死（4s 内回来的请求看不到这句）。
            var slowTimer = setTimeout(function() {
                if (seq !== _scanSaveSeq) return;   // 已被更新的请求顶掉：不覆写文案
                btn.textContent = "保存中(同花顺可能需要登录)...（点此取消）";
            }, 4000);
            // 请求可取消：子进程预算由 subprocess_budget() 给出（窗口上限 + 加载 +
            // 校验槽位 + 收尾），超时后还有进程树终止与读盘救援；旧实现无 signal 只能干等。
            var ctrl = (typeof AbortController === "function") ? new AbortController() : null;
            var cancelled = false;
            // 统一收尾：解除取消绑定 → 把按钮交回 updateScanSaveBtn。
            // 漏掉这一步会让按钮永久停在取消分支（再点只显示「已取消保存」）。
            function finish(delay) {
                setTimeout(function() {
                    if (seq !== _scanSaveSeq) return;   // 旧请求的收尾不得覆盖新请求
                    btn.onclick = window.saveScanToZxg;
                    btn.style.cursor = "";
                    btn.style.opacity = "";
                    btn.title = "";
                    _scanSaving = false;
                    updateScanSaveBtn();
                }, delay);
            }
            btn.onclick = function(ev) {
                if (ev) { ev.preventDefault(); }
                if (cancelled) return;
                cancelled = true;
                if (ctrl) ctrl.abort();
                clearTimeout(slowTimer);
                btn.textContent = "已取消保存";
                btn.title = "已取消：后端可能仍在等同花顺登录，可稍后重试";
                btn.disabled = true;
                finish(1200);
            };
            // 备注文字随保存请求一起提交（空则不带 note 参数，行为与旧版一致）
            var saveUrl = "/api/stocks/scan/save/zxg?codes=" + encodeURIComponent(codes.join(","));
            if (note) { saveUrl += "&note=" + encodeURIComponent(note); }
            fetch(saveUrl, { method: "POST", signal: ctrl ? ctrl.signal : undefined })
            // 必须先判 HTTP 状态：后端 `zxg_save` 的 except 分支回 **500 + {"error": ...}**，
            // 而 500 的 body 依然是合法 JSON——直接 `r.json()` 会把它当成功数据喂给下面的
            // 渲染：`tdx_saved` 取不到 → 走 else 分支显示「通达信： 已保存」，
            // 于是整次保存失败在界面上显示为成功。真浏览器 E2E（Test/e2e/）抓到的就是这条。
            .then(function(r) {
                return r.json().catch(function() { return {}; }).then(function(body) {
                    if (!r.ok) {
                        throw new Error((body && body.error) ? String(body.error) : ("HTTP " + r.status));
                    }
                    if (body && body.ok === false) {
                        throw new Error(body.error ? String(body.error) : "保存失败");
                    }
                    return body;
                });
            })
            .then(function(data) {
                clearTimeout(slowTimer);
                if (cancelled) return;                 // abort 后不再渲染结果
                // 结果展示期间点击无效（请求已结束，再点也不该改状态）
                btn.onclick = function(ev) { if (ev) { ev.preventDefault(); } };
                // 保存结果用与扫描面板汇总行一致的色：普通文字 #a8b2d1，高亮数字/状态 #ff3c3c
                btn.style.opacity = "1";
                var parts = [];
                if (data.tdx_saved > 0) {
                    parts.push("<span style='color:#a8b2d1'>通达信：</span><span style='color:#ff3c3c'>" + data.tdx_saved + "</span><span style='color:#a8b2d1'> 只</span>");
                } else {
                    parts.push("<span style='color:#a8b2d1'>通达信：</span><span style='color:#ff3c3c'> 已保存</span>");
                }
                // 同花顺状态：区分成功/已存在/失败/未配置
                if (data.ths_saved > 0) {
                    parts.push("<span style='color:#a8b2d1'>同花顺：</span><span style='color:#ff3c3c'>" + data.ths_saved + "</span><span style='color:#a8b2d1'> 只</span>");
                } else if (!data.ths_msg) {
                    // 无同花顺状态（该源未启用或后端未回 msg），静默不显示
                } else if (data.ths_msg === "ok") {
                    parts.push("<span style='color:#a8b2d1'>同花顺：</span><span style='color:#ff3c3c'> 已保存</span>");
                } else {
                    parts.push("<span style='color:#a8b2d1'>同花顺：失败</span>");
                    console.warn("[THS] 保存失败:", data.ths_msg);
                }
                // 失败原因挂 title（鼠标悬浮可见）：按钮宽度有限，只放状态；
                // 具体原因（如「2 只失败：传入股票代码有误」）不显示出来等于没报。
                btn.title = (data.ths_msg && data.ths_msg !== "ok")
                    ? ("同花顺：" + data.ths_msg) : "";
                // 同花顺「备注」写入：后端走同花顺本机接口（127.0.0.1:9500，不碰桌面），只启后台任务 +
                // 轮询进度；期间按钮保持「保存中」态（点击无效，不可取消），完成后出汇总。
                if (data.note_started) {
                    btn.onclick = function(ev) { if (ev) { ev.preventDefault(); } };
                    btn.style.cursor = "";
                    btn.title = "同花顺备注写入中（经本机接口写入，请保持同花顺客户端运行）...";
                    var pollNote = function() {
                        if (seq !== _scanSaveSeq) return;
                        fetch("/api/stocks/scan/save/zxg/note")
                        .then(function(r) { return r.json().catch(function() { return {}; }); })
                        .then(function(ns) {
                            if (seq !== _scanSaveSeq) return;
                            if (ns && ns.state === "running") {       // 仍在逐只写入：刷新进度
                                btn.textContent = "备注写入中 " + ns.done + "/" + ns.total + " ...";
                                setTimeout(pollNote, 1000);
                                return;
                            }
                            if (!ns || ns.state !== "done") {
                                // 面板服务重启/任务状态丢失：接口回 idle（total=0），
                                // 不能当「已写入」汇报（P3-3）。
                                btn.innerHTML = parts.join("&nbsp;&nbsp;&nbsp;")
                                    + "&nbsp;&nbsp;&nbsp;<span style='color:#a8b2d1'>备注：</span>"
                                    + "<span style='color:#e6a23c'>进度查询异常</span>";
                                btn.title = "同花顺备注进度查询异常（面板服务可能已重启），请到同花顺自选股确认备注结果";
                                if (typeof showToast === "function") {
                                    showToast("同花顺备注进度查询异常：服务可能已重启，请到同花顺自选股确认备注结果", 8000);
                                }
                                finish(3000);
                                return;
                            }
                            var np = "<span style='color:#a8b2d1'>备注：</span>";
                            if (ns && ns.written > 0) { np += "<span style='color:#ff3c3c'>" + ns.written + "</span><span style='color:#a8b2d1'> 只</span>"; }
                            if (ns && ns.skipped > 0) { np += "<span style='color:#a8b2d1'> 跳过 </span><span style='color:#ff3c3c'>" + ns.skipped + "</span>"; }
                            if (ns && ns.failed > 0) { np += "<span style='color:#a8b2d1'> 失败 </span><span style='color:#ff3c3c'>" + ns.failed + "</span>"; }
                            parts.push(np);
                            btn.innerHTML = parts.join("&nbsp;&nbsp;&nbsp;");
                            btn.title = (ns && ns.errors && ns.errors.length)
                                ? ("备注：" + ns.errors.join("；")) : "同花顺备注已写入";
                            // 有跳过/失败时必须弹一条显眼的提示：按钮汇总 3 秒后就复位，
                            // 失败原因只挂 title 等于没提示（用户会以为备注已经写进去了）。
                            if (ns && (ns.skipped > 0 || ns.failed > 0)) {
                                var nmsg = "同花顺备注未写入：成功 " + (ns.written || 0)
                                    + " 只，跳过 " + (ns.skipped || 0) + " 只，失败 " + (ns.failed || 0) + " 只";
                                if (ns.errors && ns.errors.length) { nmsg += "（" + ns.errors[0] + "）"; }
                                if (typeof showToast === "function") { showToast(nmsg, 8000); }
                            }
                            finish(3000);
                        })
                        .catch(function() {
                            if (seq !== _scanSaveSeq) return;
                            btn.innerHTML = parts.join("&nbsp;&nbsp;&nbsp;");
                            btn.title = "备注进度查询失败（写入任务可能仍在后台继续，请稍后看同花顺自选股）";
                            finish(2500);
                        });
                    };
                    setTimeout(pollNote, 800);
                    return;
                }
                if (note) {   // 填了文字但后台任务没启动（同花顺本机接口不可用等）：保存已成功，原因挂 title
                    btn.title = (btn.title ? btn.title + "；" : "")
                        + "备注未写入：" + (data.note_error || "未知原因");
                }
                btn.innerHTML = parts.join("&nbsp;&nbsp;&nbsp;");
                finish(2000);
            })
            .catch(function(err) {
                clearTimeout(slowTimer);
                if (cancelled) return;                 // 取消的收尾已由 onCancel 做完
                // 失败展示期点击无效（与成功分支一致）：这里若立即交回
                // saveScanToZxg，「保存失败」后的 1.5s 内可再次点击，而 _scanSaving
                // 要等 finish(1500) 才清 —— 两个并发保存请求 + 新旧收尾定时器互相
                // 踩踏（P2-1）。统一由 finish(1500) 复位，展示期点击一律 no-op。
                btn.onclick = function(ev) { if (ev) { ev.preventDefault(); } };
                btn.textContent = "保存失败";
                btn.title = (err && err.message) ? String(err.message) : "请求失败（详见服务端日志）";
                btn.disabled = false;
                btn.style.opacity = "";
                finish(1500);
            });
        };

        // 扫描运行态的**唯一写入点**（原 8 处 `_scanRunning = x` 裸赋值全部收敛到这里）。
        //   收敛动因：× 的禁用态必须与扫描态同步 —— 扫描中 closeScanPanel 直接 return
        //   （见下），旧交互是「点了没反应」；现在灰化 + title 说明原因。
        //   护栏：Test/test_scan_panel_collapse.py ③ 钉「模块内再无裸赋值」。
        function _setScanRunning(v) {
            _scanRunning = v;
            var panel = document.getElementById("scan-panel");
            var closeBtn = panel && panel.querySelector(".scan-close");
            if (closeBtn) {
                closeBtn.classList.toggle("disabled", !!v);
                closeBtn.title = v ? "扫描中不可关闭（请先点「股票扫描」中断）" : "关闭面板";
            }
            // 扫描开始/结束都收口一次按钮可用性：结束后若页面已切到期货，按钮必须
            // 保持灰化（扫描流程里的 `btn.disabled = false` 已被本函数取代）。
            syncDataBtnState();
        }

        window.closeScanPanel = function() {
            // 扫描中不允许关闭面板，用户需通过"中断扫描"按钮停止
            if (_scanRunning) return;
            document.getElementById("scan-panel").classList.remove("show");
            // 关闭面板时清除扫描缓存，释放内存
            fetch("/api/stocks/scan/close", { method: "POST" }).catch(function() {});
        };

        // 最小化 / 恢复的**统一入口**（按钮、点绘图区、Esc 三处都走这里 —— 保证
        //   按钮图标与 title 恒跟面板状态一致；toggle 只负责算目标态，不直接摸 DOM）。
        function _applyScanMinimized(min) {
            var panel = document.getElementById("scan-panel");
            if (!panel) { return; }
            panel.classList.toggle("minimized", !!min);
            var btn = panel.querySelector(".scan-minimize");
            if (btn) {
                btn.innerHTML = min ? "+" : "-";
                btn.title = min ? "恢复面板" : "最小化面板";
            }
        }

        window.toggleScanMinimize = function() {
            // 最小化/恢复扫描面板，扫描可后台继续不中断
            var panel = document.getElementById("scan-panel");
            if (panel) { _applyScanMinimized(!panel.classList.contains("minimized")); }
        };

        // 面板**展开**时，在 K 线绘图区 / 指标绘图区按下鼠标 ≡ 点「-」最小化
        //   （2026-10-13 需求；范围经用户拍板：只认绘图区，不含顶部工具栏按钮等区域）。
        //   · 判定锚点 = #chart-container：主图 canvas、双窗下窗 subCanvas、以及
        //     「十字光标 / MA 提示」两个浮层都在其中 —— 用 container 判定既不依赖
        //     canvas 变量（双窗重建会换对象），也不怕浮层挡住事件 target；
        //   · **幂等**：未展开 / 已最小化一律不响应 —— 不能复用 toggle，
        //     否则最小化态点一下绘图区会把收起的面板又弹开；
        //   · 只观察不拦截：不 preventDefault / stopPropagation，K 线拖拽平移、
        //     双击缩放、图上选点等原有交互原样生效；
        //   · 用 mousedown 而非 click：从面板内按下、拖到面板外松开时 click 的 target
        //     是公共祖先，会被误判成「点了绘图区」（与 AmoPanel 的关外逻辑同款）。
        document.addEventListener("mousedown", function(e) {
            var panel = document.getElementById("scan-panel");
            if (!panel || !panel.classList.contains("show")) { return; }
            if (panel.classList.contains("minimized")) { return; }
            if (!e.target || !e.target.closest) { return; }
            if (!e.target.closest("#chart-container")) { return; }
            _applyScanMinimized(true);
        });

        window.loadScanResult = function(code, freq) {
            // 加载该股票到当前页面，不关闭面板
            // 传入 freq（标注所在周期），确保用正确的周期加载K线，避免标注因周期不匹配而不显示
            document.getElementById("stock-code-input").value = code;
            if (freq) {
                lastStockFreq = freq; // 让 loadStock 使用标注所在的周期
            }
            loadStock();
        };




// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] EnergyPanel —— 预测量能面板（顶栏「预测量能」/ 左下角浮层）
        // 数据源：/api/energy/read → orch.call_energy（eltdx 7709 盘中实时口径）。
        //   · 面板内容是「沪深京三市盘中预测量能」，与当前标的、周期、股票/期货
        //     一律无关，因此按钮恒可用，**不进 syncDataBtnState() 的灰化名单**
        //     （那一套只服务 amo/margin 的「仅股票日K」判据）。
        //   · 打开即拉一次；轮询节奏按后端 status：trading→3s / break→30s /
        //     pre、closed→停。主站快照实测约 1.3s 刷新一次，3s 轮询 + 后端 2s TTL
        //     合起来最坏滞后约 5s（含网络），再密既没有信息增量也白白压主站。
        //   · 关闭面板即停轮询并释放数据（只留一个「上次指纹」用于下次首屏重闪）。
        //   · 末端指示点只在「数据指纹变了」时闪一次；没新数据的轮询不闪。
        //   · 版式照「开盘红」App 截图 1:1 复刻：白底、蓝色标签条、绿缩量/红增量、
        //     0 轴蓝线 + 「昨日|总量能」图例、绿色 y 轴刻度、底部注释。
// ══════════════════════════════════════════════════════════════════

        var _energyTimer = null;
        // 上次真正上屏的数据指纹。新指纹与它相同 ⇒ 后端这轮没有新数据（快照 TTL 合并、
        // 午休/收盘静止）⇒ 曲线原样重画，末端指示点不闪。null = 还没画过 ⇒ 首屏要闪。
        var _energySig = null;
        var EN_SHRINK = "#0aa53c";
        var EN_UP = "#e33b3b";
        // 连续失败次数：0 = 正常。拉数失败后按 energyRetryDelay() 退避重试，
        // 成功 / 关面板即清零。
        var _energyFail = 0;

        // 指纹取「驱动曲线形状」的三样：实际量能、曲线长度、末点值。
        // 盘中主站每 1.3s 推一次成交额，三者任一变化即视为新数据；
        // 后端 2s TTL 让前端 3s 轮询时常拿到同一份，三样全不变 ⇒ 不闪。
        function energySig(data) {
            var pts = data.points || [];
            var last = pts.length ? pts[pts.length - 1] : null;
            return [data.actual, pts.length, last ? String(last[1]) : "-"].join("|");
        }

        window.toggleEnergyPanel = function() {
            var panel = document.getElementById("energy-panel");
            if (!panel) return;
            if (panel.classList.contains("show")) {
                closeEnergyPanel();
            } else {
                panel.classList.add("show");
                loadEnergyData();
            }
        };

        window.closeEnergyPanel = function() {
            var panel = document.getElementById("energy-panel");
            if (panel) panel.classList.remove("show");
            stopEnergyPolling();
            // 关面板即丢弃指纹：下次打开会用最新数据重画一次曲线，该闪还是要闪
            _energySig = null;
            _energyFail = 0;   // 重开重新计失败次数，不带着上次的退避状态
        };

        function stopEnergyPolling() {
            if (_energyTimer) { clearTimeout(_energyTimer); _energyTimer = null; }
        }

        // 盘前 / 收盘后的兜底慢轮询窗口（本地时间，含边界）。
        // 为什么需要：1m 首根是 09:31，之前当日没有任何 bar，后端拿到的 day 还是
        // 昨日 → _session_status 首判 day != today 直接返回 closed（pre 分支要
        // 「当日已有 bar」才可达，真实盘前走不到）。若这时不排定时器，盘前打开的面板
        // 会永远停在昨日曲线上，只能关开一次自愈。窗口内按 60s 慢轮询，开盘后第一次
        // 拿到 trading 自动切回 3s；窗口外（收盘后/深夜）仍然不排。
        // 只依赖本地时钟，不判断「今天是不是交易日」—— 门禁 tdx_no_calendar_dep
        // 禁止 TDX 侧依赖交易日历。
        // 窗口常量写死在函数内（不外提模块级 var）：测试是按函数名抽出去跑的，
        // 外提的常量抽不走，只会逼测试在桩里复制一份数字、失去单一口径。
        function energyIdlePollMs() {
            var d = new Date();
            var hm = d.getHours() * 60 + d.getMinutes();
            return (hm >= 9 * 60 + 15 && hm <= 15 * 60 + 5) ? 60000 : 0;
        }

        function scheduleEnergyPoll(status) {
            stopEnergyPolling();
            // 盘中 3s（主站快照实测约 1.3s 刷新，后端 TTL 2s）；午休 30s；
            // 盘前/收盘走兜底慢轮询（见energyIdlePollMs）
            var ms = status === "trading" ? 3000
                   : (status === "break" ? 30000 : energyIdlePollMs());
            if (!ms) return;
            _energyTimer = setTimeout(function() {
                var p = document.getElementById("energy-panel");
                if (!p || !p.classList.contains("show")) { stopEnergyPolling(); return; }
                loadEnergyData();
            }, ms);
        }

        // 失败退避：第 n 次失败后等 2s / 4s / 8s，第 4 次失败放弃（返回 0）。
        // 盘中一次网络抖动或后端 500 不该让面板僵死在「加载失败」等用户关开面板。
        function energyRetryDelay(n) {
            return (n >= 1 && n <= 3) ? 2000 * Math.pow(2, n - 1) : 0;
        }

        function loadEnergyData() {
            // 首次打开要给反馈：r(t) 表在缓存缺失时要现拉 20 天分钟线（约 10s）
            var emptyEl = document.getElementById("energy-empty");
            var actualEl = document.getElementById("energy-actual");
            if (emptyEl && actualEl && actualEl.textContent === "--") {
                emptyEl.style.display = "block";
                emptyEl.textContent = "正在读取沪深京实时成交额（首次需构建历史样本，约 10 秒）…";
            }
            fetch("/api/energy/read")
                .then(function(resp) {
                    if (!resp.ok) {
                        return resp.json().then(function(e) {
                            throw new Error(e.detail || e.error || "查询失败");
                        });
                    }
                    return resp.json();
                })
                .then(function(data) {
                    _energyFail = 0;
                    renderEnergyPanel(data);
                    scheduleEnergyPoll(data.status);
                })
                .catch(function(err) {
                    stopEnergyPolling();
                    var empty = document.getElementById("energy-empty");
                    if (empty) { empty.style.display = "block"; empty.textContent = "加载失败: " + err.message; }
                    // 退避重试（见energyRetryDelay）：重试成功由 renderEnergyPanel 收起
                    // 这行错误文案；面板已被关掉就不再排。
                    var wait = energyRetryDelay(_energyFail + 1);
                    if (!wait) return;
                    _energyFail += 1;
                    _energyTimer = setTimeout(function() {
                        var p = document.getElementById("energy-panel");
                        if (!p || !p.classList.contains("show")) { stopEnergyPolling(); return; }
                        loadEnergyData();
                    }, wait);
                });
        }

        function fmtEnergyPct(v) {
            // 固定两位小数并带符号：-5.65 / +3.20（与截图「(-5.65%,缩量787亿)」同格式）
            var a = Math.abs(Number(v) || 0).toFixed(2);
            return (Number(v) < 0 ? "-" : "+") + a;
        }

        function renderEnergyPanel(data) {
            var panel = document.getElementById("energy-panel");
            if (!panel) return;
            // 盘前（后端 status=pre，当日一根成交量都没有）：只报「昨日总量能」。
            // 后端此时 actual=0/pct=0/points=[]，若照常拼文案会变成
            // 「预测量能 0亿(+0.00%,缩量0亿)」；-100% 那种假信号已在后端掐掉。
            var pre = data.status === "pre";
            var up = !pre && !data.shrink;          // 放量 → 红，缩量 → 绿；盘前走中性灰
            panel.classList.toggle("en-up", up);
            panel.classList.toggle("en-pre", pre);

            document.getElementById("energy-date").textContent = data.date || "--";
            // 实际量能只留整数亿（13261.46 → 13261）；继续传两位小数会让这行过长，
            // 与右侧「预测量能 13114亿」的整数口径也不一致。盘前尚未成交 → "--"。
            document.getElementById("energy-actual").textContent = pre ? "--" :
                String(Math.round(Number(data.actual) || 0));
            var word = up ? "增量" : "缩量";
            var absDelta = Math.abs(Math.round(Number(data.delta) || 0));
            document.getElementById("energy-pred").textContent = pre
                ? "盘前｜昨日总量能 " + Math.round(Number(data.yesterday) || 0) + "亿"
                : "今日｜预测量能 " + data.predict + "亿(" + fmtEnergyPct(data.pct) + "%,"
                  + word + absDelta + "亿)";

            var empty = document.getElementById("energy-empty");
            if (empty) empty.style.display = "none";

            // 只有「数据真的变了」才让末端红点闪 —— 否则每 3s 无脑闪一次，
            // 用户会以为一直在刷新。首屏（_energySig 为 null）算一次新数据。
            var sig = energySig(data);
            var fresh = sig !== _energySig;
            _energySig = sig;
            renderEnergyChart(data, up ? EN_UP : EN_SHRINK, fresh);
        }

        function renderEnergyChart(data, color, flash) {
            var canvas = document.getElementById("energy-chart");
            if (!canvas) return;

            // 响应式画布：按容器宽度定 CSS 尺寸，再按 DPR 放大内部分辨率
            var cssW = canvas.clientWidth || 428;
            var cssH = Math.round(cssW * 0.54);
            var dpr = window.devicePixelRatio || 1;
            canvas.width = Math.round(cssW * dpr);
            canvas.height = Math.round(cssH * dpr);
            var ctx = canvas.getContext("2d");
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.clearRect(0, 0, cssW, cssH);

            var W = cssW, H = cssH;
            var padL = 68, padR = 10, padT = 14, padB = 30;
            var plotW = W - padL - padR;
            var plotH = H - padT - padB;
            var pts = data.points || [];
            var font = "12px -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif";

            // y 轴量程按「曲线在 0 的哪一侧」选映射：
            //  · 缩量（全在 0 下）：照截图 —— 0 贴顶，向下 4 等分到最小值，
            //    间距 = |min|/4（-8.30/-16.61/-24.91/-33.22 就是这么来的）；
            //  · 放量（全在 0 上）：镜像 —— 0 贴底，向上 4 等分到最大值，刻度为正；
            //  · 跨 0（罕见）：按 {hi..lo} 整体 4 等分，0 轴落在区间内。
            // 三条分支只换 yOf 的映射，画法（虚线网格/刻度/0 轴/面积/曲线）完全共用。
            var loV = 0, hiV = 0;
            for (var i = 0; i < pts.length; i++) {
                if (pts[i][1] < loV) loV = pts[i][1];
                if (pts[i][1] > hiV) hiV = pts[i][1];
            }
            if (loV > -0.5 && hiV < 0.5) loV = -1;   // 全 0（刚开盘）→ 给个最小量程

            function xOf(k) { return padL + (Math.max(0, Math.min(240, k)) / 240) * plotW; }
            function yOf(v) {
                if (hiV > 0 && loV < 0) return padT + (hiV - v) / (hiV - loV) * plotH;
                if (hiV > 0) return padT + (hiV - v) / hiV * plotH;
                return padT + (0 - v) / (0 - loV) * plotH;
            }

            var tickVals = [];
            for (var g = 1; g <= 4; g++) {
                if (hiV > 0 && loV < 0) tickVals.push(hiV - (hiV - loV) * g / 4);
                else if (hiV > 0) tickVals.push(hiV * g / 4);
                else tickVals.push(loV * g / 4);
            }

            // 虚线网格 + 刻度值（缩量绿 / 放量红，同截图）
            ctx.font = font;
            ctx.textAlign = "right";
            ctx.textBaseline = "middle";
            for (var ti = 0; ti < tickVals.length; ti++) {
                var v = tickVals[ti];
                var gy = yOf(v);
                ctx.save();
                ctx.strokeStyle = "#ececec";
                ctx.lineWidth = 1;
                ctx.setLineDash([4, 4]);
                ctx.beginPath(); ctx.moveTo(padL, gy); ctx.lineTo(W - padR, gy); ctx.stroke();
                ctx.restore();
                ctx.fillStyle = color;
                ctx.fillText((v > 0 ? "+" : "") + v.toFixed(2) + "%", padL - 8, gy);
            }

            // 0 轴：蓝色实线（= 昨日总量能基准）
            var y0 = yOf(0);
            ctx.strokeStyle = "#2f7ce0";
            ctx.lineWidth = 1.4;
            ctx.beginPath(); ctx.moveTo(padL, y0); ctx.lineTo(W - padR, y0); ctx.stroke();
            ctx.fillStyle = "#8a8f99";
            ctx.fillText("0", padL - 8, y0);

            // 「昨日|总量能」图例（蓝方块 + 灰字）：缩量时 0 轴在顶 → 贴轴下方；
            // 放量时 0 轴在底、下面没空间 → 翻到轴上方。
            var legend = "昨日|总量能 " + Math.round(data.yesterday) + "亿";
            ctx.textAlign = "left";
            var lw = ctx.measureText(legend).width;
            var lx = W - padR - lw;
            var ly = (y0 + 26 <= padT + plotH) ? y0 + 26 : y0 - 26;
            ctx.fillStyle = "#2f7ce0";
            ctx.fillRect(lx - 21, ly - 7, 14, 14);
            ctx.fillStyle = "#8a8f99";
            ctx.fillText(legend, lx, ly);

            if (!pts.length) return;

            // 面积：曲线下方到底部（浅色，量级低到不影响读数）
            ctx.beginPath();
            ctx.moveTo(xOf(pts[0][0]), yOf(pts[0][1]));
            for (var j = 1; j < pts.length; j++) ctx.lineTo(xOf(pts[j][0]), yOf(pts[j][1]));
            ctx.lineTo(xOf(pts[pts.length - 1][0]), padT + plotH);
            ctx.lineTo(xOf(pts[0][0]), padT + plotH);
            ctx.closePath();
            ctx.fillStyle = (color === EN_UP) ? "rgba(227,59,59,0.08)" : "rgba(10,165,60,0.08)";
            ctx.fill();

            // 曲线
            ctx.beginPath();
            ctx.moveTo(xOf(pts[0][0]), yOf(pts[0][1]));
            for (var m = 1; m < pts.length; m++) ctx.lineTo(xOf(pts[m][0]), yOf(pts[m][1]));
            ctx.strokeStyle = color;
            ctx.lineWidth = 2;
            ctx.lineJoin = "round";
            ctx.stroke();

            // 横轴刻度：09:30 / 10:30 / 11:30 / 14:00 / 15:00（交易分钟线性）
            ctx.fillStyle = "#8a8f99";
            var marks = data.marks || [];
            for (var t = 0; t < marks.length; t++) {
                if (t === 0) ctx.textAlign = "left";
                else if (t === marks.length - 1) ctx.textAlign = "right";
                else ctx.textAlign = "center";
                ctx.fillText(marks[t].label, xOf(marks[t].k), padT + plotH + 20);
            }
            ctx.textAlign = "left";

            // 末端指示点：仅当这次是「新数据」才闪一下（与线用同一套 xOf/yOf，不会错位）。
            // 没有新数据就把上一轮的 .flash 摘掉 —— class 在不在严格等于「本次闪没闪」，
            // 也顺手掐断还没播完的动画，不让余影拖到下一轮。
            var dot = document.getElementById("energy-dot");
            if (!flash) {
                if (dot) dot.classList.remove("flash");
                return;
            }
            var last = pts[pts.length - 1];
            flashEnergyDot(xOf(last[0]), yOf(last[1]));
        }

        // 曲线末端「刚刷新」指示点：只在拿到新数据时调用，900ms 后自己淡回不可见。
        // 坐标由 renderEnergyChart 用 canvas 的 xOf/yOf 算好后传入（CSS px，与画布同原点）。
        function flashEnergyDot(x, y) {
            var dot = document.getElementById("energy-dot");
            if (!dot) return;
            dot.style.left = x + "px";
            dot.style.top = y + "px";
            dot.classList.add("show");
            // 同一个 animation 要重播，必须摘掉 class 再强制重排一次；
            // 否则第二次刷新时 class 已在，浏览器认为没变化，动画不动。
            dot.classList.remove("flash");
            void dot.offsetWidth;
            dot.classList.add("flash");
        }

        // 点击面板之外区域 → 关闭（与「市场量能 / 两融余额」同款 mousedown 语义）
        document.addEventListener("mousedown", function(e) {
            var panel = document.getElementById("energy-panel");
            if (!panel || !panel.classList.contains("show")) return;
            if (panel.contains(e.target)) return;
            var btn = document.getElementById("btn-amo-pred");
            if (btn && btn.contains(e.target)) return;
            closeEnergyPanel();
        });


// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] AmoPanel —— 市场量能面板（右上角「市场量能」按钮）
        // 数据源仅 TDX 本地指数日线（sh000001 + sz399106 成交额相加），无兜底。
        // 面板取的是全市场日频聚合序列，只需视口日期区间（getViewportDateRange 只读
        // k.date），所以「什么标的」不构成限制；**按钮能否点**由 syncDataBtnState()
        // 按 2026-11-21 口径决定：期货页灰化、股票页仅日K可用（其它周期灰化）。
        // 数据口径与 /api/amo 接口一字未改，也没有为「当前标的」另取一份数据。
// ══════════════════════════════════════════════════════════════════

        // 仍保留：底部槽位「市场量能/两融余额」类MACD 的可用性判据（只认指数日K），
        // 由 marginIndicatorAvailable 复用。**按钮已不再走这个判据**。
        function amoIsAvailable() {
            return !!(chartData && chartData.meta
                && chartData.meta.symbol === 'sh000001'
                && currentFreq === 'd');
        }

        window.toggleAmoPanel = function() {
            var btnAmo = document.getElementById("btn-amo");
            if (btnAmo && btnAmo.disabled) return;  // 灰化态（期货页 / 非日K）不许开
            var panel = document.getElementById("amo-panel");
            if (panel.classList.contains("show")) {
                closeAmoPanel();
            } else {
                // 与「两融余额 / ETF份额 / 成长/价值 / 股债收益差」互斥：面板共用同一浮层位置
                closeMarginPanel();
                if (typeof closeEtfSharePanel === "function") closeEtfSharePanel();
                if (typeof closeGrowthValuePanel === "function") closeGrowthValuePanel();
                if (typeof closeEquityBondPanel === "function") closeEquityBondPanel();
                panel.classList.add("show");
                loadAmoData();
            }
        };

        window.closeAmoPanel = function() {
            var panel = document.getElementById("amo-panel");
            if (panel) panel.classList.remove("show");
            // 关闭面板即释放数据（无持久化）
        };

        // 打开面板后点击面板之外区域 → 自动关闭面板并释放数据
        document.addEventListener("mousedown", function(e) {
            var panel = document.getElementById("amo-panel");
            if (!panel || !panel.classList.contains("show")) return;
            // 点击面板内部 或「市场量能」按钮本身（避免与按钮 toggle 抢）→ 不关闭
            if (panel.contains(e.target)) return;
            var btn = document.getElementById("btn-amo");
            if (btn && btn.contains(e.target)) return;
            closeAmoPanel();
        });

        function getViewportDateRange() {
            // 与 K 线可见视口「严格对齐」的日期区间：取最左/最右「落在画布内」的 K 线日期。
            // 不能直接用 getVisibleKlines() 的首/末元素——其末尾多取 viewCount+2 根
            // overscan，会把「视口右缘之外、屏幕上看不到」的 K 线也算进来，导致面板
            // 右边界比 K 线偏晚（如 K 线 1.13 而面板 1.15）。故右缘用 viewOffset+viewCount-1。
            if (!chartData || !chartData.klines || !chartData.klines.length) return null;
            var kl = chartData.klines;
            var start = Math.max(0, Math.floor(viewOffset));
            var end = Math.max(start, Math.min(kl.length - 1, Math.floor(viewOffset + viewCount) - 1));
            if (end < start) return null;
            return {
                startDate: kl[start].date.slice(0, 10),
                endDate: kl[end].date.slice(0, 10),
            };
        }

        function loadAmoData() {
            var range = getViewportDateRange();
            if (!range) return;
            // 视口左右边界日期（K线页面「视口」最左/最右可见 K 线）
            var startDate = range.startDate;
            var endDate = range.endDate;
            fetch("/api/amo/read?start_date=" + encodeURIComponent(startDate)
                + "&end_date=" + encodeURIComponent(endDate))
                .then(function(resp) {
                    if (!resp.ok) return resp.json().then(function(e) { throw new Error(e.detail || e.error || "查询失败"); });
                    return resp.json();
                })
                .then(function(data) {
                    renderAmoChart(data);
                })
                .catch(function(err) {
                    var empty = document.getElementById("amo-empty");
                    var canvas = document.getElementById("amo-chart");
                    if (empty) { empty.style.display = "block"; empty.textContent = "加载失败: " + err.message; }
                    if (canvas) { var ctx = canvas.getContext("2d"); ctx.clearRect(0, 0, canvas.width, canvas.height); }
                });
        }

        function fmtAmt(amtYi) {
            // 零售额/峰值金额友好显示：amtYi 单位为「亿元」。
            // >=10000亿（即1万亿）按「万亿」显示，否则按「亿」显示。
            if (amtYi == null) return "--";
            var a = Number(amtYi);
            if (Math.abs(a) >= 10000) return (a / 10000).toFixed(2) + " 万亿";
            return a + " 亿";
        }

        function fmtAxisDate(d) {
            // 全站日期契约 %Y/%m/%d；横轴仅展示 YY/MM/DD，标签更紧凑不至于裁切
            return d && d.length >= 10 ? d.slice(2) : d;
        }

        function renderAmoChart(data) {
            var canvas = document.getElementById("amo-chart");
            var empty = document.getElementById("amo-empty");
            if (!canvas) return;
            var ctx = canvas.getContext("2d");
            ctx.clearRect(0, 0, canvas.width, canvas.height);

            var dates = data.dates || [];
            var amounts = data.amounts || [];
            var stats = data.stats || {};

            // 统计栏
            document.getElementById("amo-current").textContent = fmtAmt(stats.current);
            document.getElementById("amo-peak").textContent = fmtAmt(stats.peak);
            var shrinkEl = document.getElementById("amo-shrink");
            // 缩至峰值占比 = 当前成交额 / 峰值成交额 ×100，口径同市场量能文章
            // （"成交额缩至峰值的百分之几"，例子 3.45万亿→0.97万亿=28%）。
            // 越低越接近地量底部：按文章规律，"回落至约50%及以下"进入接近阈值区(高亮)。
            if (stats.peak_ratio != null) {
                shrinkEl.textContent = stats.peak_ratio + "%";
                shrinkEl.classList.add("shrink");
                shrinkEl.classList.toggle("warn", stats.peak_ratio <= 50);
            } else {
                shrinkEl.textContent = "--";
                shrinkEl.classList.remove("shrink", "warn");
            }

            if (!dates.length) {
                if (empty) { empty.style.display = "block"; empty.textContent = "当前视口区间无成交额数据"; }
                return;
            }
            if (empty) empty.style.display = "none";

            var W = canvas.width, H = canvas.height;
            var padL = 8, padR = 8, padT = 12, padB = 24;
            var plotW = W - padL - padR;
            var plotH = H - padT - padB;
            var maxA = Math.max.apply(null, amounts);
            var minA = Math.min.apply(null, amounts);
            if (maxA === minA) maxA = minA + 1;
            var range = maxA - minA;
            var padRange = range * 0.1;
            var yMax = maxA + padRange;
            var yMin = Math.max(0, minA - padRange);
            var yRange = (yMax - yMin) || 1;

            function x(i) { return padL + (dates.length === 1 ? plotW / 2 : (i / (dates.length - 1)) * plotW); }
            function y(v) { return padT + (1 - (v - yMin) / yRange) * plotH; }

            // 网格线
            ctx.strokeStyle = "rgba(15,52,96,0.4)";
            ctx.lineWidth = 1;
            for (var g = 0; g <= 4; g++) {
                var gy = padT + (g / 4) * plotH;
                ctx.beginPath();
                ctx.moveTo(padL, gy);
                ctx.lineTo(W - padR, gy);
                ctx.stroke();
            }

            // 面积填充
            ctx.beginPath();
            ctx.moveTo(x(0), y(amounts[0]));
            for (var i = 1; i < amounts.length; i++) ctx.lineTo(x(i), y(amounts[i]));
            ctx.lineTo(x(amounts.length - 1), padT + plotH);
            ctx.lineTo(x(0), padT + plotH);
            ctx.closePath();
            var grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
            grad.addColorStop(0, "rgba(233,69,96,0.35)");
            grad.addColorStop(1, "rgba(233,69,96,0.02)");
            ctx.fillStyle = grad;
            ctx.fill();

            // 曲线
            ctx.beginPath();
            ctx.moveTo(x(0), y(amounts[0]));
            for (var j = 1; j < amounts.length; j++) ctx.lineTo(x(j), y(amounts[j]));
            ctx.strokeStyle = "#e94560";
            ctx.lineWidth = 1.6;
            ctx.stroke();

            // 峰值点标记（金色圆点 + 数值）
            var peakIdx = 0;
            for (var p = 1; p < amounts.length; p++) if (amounts[p] > amounts[peakIdx]) peakIdx = p;
            ctx.beginPath();
            ctx.arc(x(peakIdx), y(amounts[peakIdx]), 3.5, 0, Math.PI * 2);
            ctx.fillStyle = "#ffd700";
            ctx.fill();
            ctx.strokeStyle = "#fff";
            ctx.lineWidth = 1;
            ctx.stroke();
            ctx.fillStyle = "#ffd700";
            // 与统计栏「峰值成交额」数值（.amo-value 13px）同字号
            ctx.font = "12px sans-serif";
            ctx.fillText("峰值 " + fmtAmt(amounts[peakIdx]), x(peakIdx) + 6, y(amounts[peakIdx]) - 6);

            // 当前点标记（最右，青色圆点）
            var lastIdx = amounts.length - 1;
            ctx.beginPath();
            ctx.arc(x(lastIdx), y(amounts[lastIdx]), 3, 0, Math.PI * 2);
            ctx.fillStyle = "#64ffda";
            ctx.fill();

            // 日期轴（首/中/尾）：YY/MM/DD 紧凑格式；首左对齐、尾右对齐避免被画布裁掉
            ctx.fillStyle = "#8892b0";
            // 日期轴：比峰值文字再小一号 → 12px（原 10px 放大一号）
            ctx.font = "12px sans-serif";
            var midIdx = Math.floor((dates.length - 1) / 2);
            ctx.textAlign = "left";
            ctx.fillText(fmtAxisDate(dates[0]), padL, H - 8);
            ctx.textAlign = "center";
            ctx.fillText(fmtAxisDate(dates[midIdx]), x(midIdx), H - 8);
            ctx.textAlign = "right";
            ctx.fillText(fmtAxisDate(dates[lastIdx]), W - padR, H - 8);
            ctx.textAlign = "left";
        }



// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] PepbPanel —— PE-Band / PB-Band 面板（右上角「PE/PB BAND」按钮）
        // 数据源三条链（都日频、窗口上限 10Y）：
        //   · A 股个股：eltdx 7615 F10 估值序列（PE-TTM / PB-MRQ）+ 7709 日线不复权收盘；
        //   · 港股个股：F10 港股 band 入口一次取全（收盘与估值同源同日，PB = 年报净资产，
        //     切换签文案与图注都按后端下发的 pb_label 走）；
        //   · A 股指数：中证官网官方滚动 PE + 点位（**只有 PE**，PB 签置灰）。
        // 后端 /api/pepb/read 已算好隐含分母（denom = close / value），前端只把它
        // 乘上 5 档倍数画带线。
        //
        // 口径要点（写在渲染旁边是因为图上会看到台阶与断点，必须能追溯）：
        //   · 带线 = 倍数 × 隐含分母；倍数按 Wind PE-Band 口径取（E=区间最低、
        //     C=区间中位数、五档等距，顶线 A=2C−E）：顶线**不是**历史最高估值，
        //     所以价格线可以冲出上轨（Wind 图里就有），但永不跌破下轨；
        //   · 台阶：隐含分母只在**报告期期末**跳变（实测 600519 十年 2429 个交易日
        //     里分母只换约 40 次 = 每季一次，全部落在季末那一个交易日或其后的首个
        //     交易日：数据源按报告期切换，不是按财报实际披露日）。这是**数据源口径**，
        //     不在这里平滑 —— 平滑会造出一条任何软件都对不上的线。注意它带来一个
        //     已知的「前视偏差」：报告期末到实际披露日之间（中报约 1 个月、年报约
        //     4 个月），图上用到了当时市场
        //     不可能知道的分母；
        //   · 断点：PE ≤ 0（亏损期）的交易日后端已剔除，图上直接跨过去。
        // 「指数有没有日频估值源」的判据走后端下发的 meta.is_index
        // （页面级 SSOT = App.AppUtils.is_index + AppPEPB._index_pe_source），
        // 前端**不复制**判定规则。
        // 浮层位置与「两融余额 / 市场量能」相撞 → 三者互斥；
        // 数据在前端再缓存一层（键 = symbol|kind|window）：PE 与 PB 是两个独立
        // 请求，来回切 tab 不该每次都打后端；每条带时间戳、按 300s 过期
        // （见下方 _PEB_CACHE_TTL —— 后端另有 300s 进程级缓存）。
// ══════════════════════════════════════════════════════════════════

        var _pepbKind = "pe";          // 当前展示的指标：'pe' | 'pb'
        var _pepbWindow = "10Y";       // 当前统计窗口：'5Y' | '10Y'（默认 10Y）
        var _pepbCache = {};           // "sh600519|pe|10Y" -> {ts, data}（会话内，最多 12 条）
        var _PEB_CACHE_MAX = 12;
        // 会话缓存的时效：与后端 AppPEPB._CACHE 同口径（300s）。原先只按条数上限
        // 整表清、没有时间戳 ⇒ 只要不刷新 SPA 就永远看会话里那一份。最坏情况 =
        // 后端 300s + 前端 300s ≈ 10 分钟陈旧，可接受；要立刻看新数据得重开页面。
        var _PEB_CACHE_TTL = 300000;
        // 当前标的下各切换签是否可点。指数默认只有 PE（中证官方无 PB 日频）→ 置灰；
        // 例外：881xxx 中映射到申万行业指数的有申万官方 PB 日频，后端
        // payload.pb_available 给准确值，loadPepbData 拿到响应后按它校正 PB 签。
        var _pepbKindEnabled = { pe: true, pb: true };

        // 带线颜色：从「历史高位」到「历史低位」由暖到冷，与站内红涨绿跌不冲突
        // （这里表达的是**估值水位**，不是涨跌，故不用红绿二色对立）
        var _PEPB_BAND_COLORS = ["#e94560", "#e8a33d", "#8892b0", "#4a9eff", "#64ffda"];

        window.togglePepbPanel = function() {
            var btn = document.getElementById("btn-pepb");
            if (btn && btn.disabled) return;   // 灰化态（指数 / 期货 / 无图）不许开
            var panel = document.getElementById("pepb-panel");
            if (!panel) return;
            if (panel.classList.contains("show")) {
                closePepbPanel();
                return;
            }
            // 六块浮层在同一位置 → 打开这块先把另五块关掉
            if (typeof closeAmoPanel === "function") closeAmoPanel();
            if (typeof closeMarginPanel === "function") closeMarginPanel();
            if (typeof closeEtfSharePanel === "function") closeEtfSharePanel();
            if (typeof closeGrowthValuePanel === "function") closeGrowthValuePanel();
            if (typeof closeEquityBondPanel === "function") closeEquityBondPanel();
            panel.classList.add("show");
            loadPepbData();
        };

        window.closePepbPanel = function() {
            var panel = document.getElementById("pepb-panel");
            if (panel) panel.classList.remove("show");
            // 前端缓存保留：重开面板不必再走一次网络（后端缓存 300s 内也会命中）
        };

        // 只更新切换签的**外观**（active / 标题 / 统计栏文案），不触发取数。
        // 取数由调用方决定（用户点签 → 取数；切标的 → 取数）。
        function pepbApplyKind(kind) {
            _pepbKind = kind;
            var tp = document.getElementById("pepb-tab-pe");
            var tb = document.getElementById("pepb-tab-pb");
            if (tp) tp.classList.toggle("active", kind === "pe");
            if (tb) tb.classList.toggle("active", kind === "pb");
            var title = document.getElementById("pepb-title");
            if (title) title.textContent = kind === "pe" ? "PE-Band" : "PB-Band";
            var lc = document.getElementById("pepb-l-current");
            if (lc) lc.textContent = kind === "pe" ? "当前 PE" : "当前 PB";
        }

        // PB 分母的**市场默认口径**：只服务「取数前 / 取数失败」这两个没有响应体的
        // 时刻 —— 成功态一律用后端下发的 `pb_label`（唯一事实源，见 AppPEPB 的
        // _KIND_LABEL / _HK_KIND_LABEL）。港股 PB 的分母是最新年报净资产（实测腾讯
        // 只在 3~4 月跳一次），A 股是最新报告期（MRQ）；失败态若停在 HTML 初值，
        // 港股签就会显示成 A 股口径。
        function pepbPbDenom(market) {
            return market === "hk" ? "最新年报净资产" : "最新报告期净资产";
        }

        // PB 签可用性：指数没有官方 PB 日频 → 置灰并说明原因（不是「加载失败」）。
        // `market` 参与文案：港股个股放开后，签文本与分母说明都要在**请求发出之前**
        // 写对 —— 取数失败时 renderPepbChart 不执行，没有第二次纠正的机会。
        function setPepbPbEnabled(ok, market) {
            _pepbKindEnabled.pb = !!ok;
            var tb = document.getElementById("pepb-tab-pb");
            if (!tb) return;
            tb.disabled = !ok;
            if (!ok) {
                // 置灰标的（指数）没有 PB 序列：任何按市场的口径标签都会暗示
                // 「有数据、只是这里不可用」，所以统一复位成 HTML 初值 ——
                // 否则「港股个股 → 港股指数」会残留 PB(年报)（复审 P3-B）。
                tb.textContent = "PB(MRQ)";
                tb.title = "PB-Band 不可用：该指数没有官方 PB 日频（中证指数公司与通达信 F10 行业估值只公开 PE）；仅映射到申万行业指数的 881 有申万官方 PB";
                return;
            }
            // 成功态会被后端 `pb_label` 覆盖；这里管的是「加载中 / 加载失败」态
            tb.textContent = (market === "hk") ? "PB(年报)" : "PB(MRQ)";
            tb.title = "PB-Band（分母为" + pepbPbDenom(market) + "，台阶见底部图注）";
        }

        window.switchPepbKind = function(kind) {
            if (kind !== "pe" && kind !== "pb") return;
            if (kind === _pepbKind) return;
            // 灰化的签不响应（按钮 disabled 已挡一次，这里再兜一次：
            // 键盘 / 脚本触发时 disabled 挡不住）
            if (!_pepbKindEnabled[kind]) return;
            pepbApplyKind(kind);
            loadPepbData();   // 命中前端缓存则只重绘，零延迟
        };

        // 切统计窗口（5Y / 10Y）。窗口只改「取多长历史」，不改估值口径；
        // 缓存键带 window，所以 10Y → 5Y → 10Y 的来回切换第二次起都是本地命中。
        window.switchPepbWindow = function(win) {
            if (win !== "5Y" && win !== "10Y") return;
            if (win === _pepbWindow) return;
            _pepbWindow = win;
            var b5 = document.getElementById("pepb-win-5y");
            var b10 = document.getElementById("pepb-win-10y");
            if (b5) b5.classList.toggle("active", win === "5Y");
            if (b10) b10.classList.toggle("active", win === "10Y");
            loadPepbData();
        };

        // 点击面板之外 → 关闭（与两融面板同款；按钮本身不关，避免与 toggle 抢）
        document.addEventListener("mousedown", function(e) {
            var panel = document.getElementById("pepb-panel");
            if (!panel || !panel.classList.contains("show")) return;
            if (panel.contains(e.target)) return;
            var btn = document.getElementById("btn-pepb");
            if (btn && btn.contains(e.target)) return;
            closePepbPanel();
        });

        function pepbShowEmpty(msg) {
            var empty = document.getElementById("pepb-empty");
            var canvas = document.getElementById("pepb-chart");
            if (empty) { empty.style.display = "block"; empty.textContent = msg; }
            if (canvas) {
                var c = canvas.getContext("2d");
                c.clearRect(0, 0, canvas.width, canvas.height);
            }
            // 空态必须把**上一次**的统计栏与图注一并清掉：切到不支持的标的
            // （如深证成指、或取数失败的票）时，否则面板里会留着上一只票的
            // 「当前 PE / 区间最低 / 图注」，与「加载失败」文案并存 ——
            // 用户会把旧数字读成新标的的估值。
            ["pepb-current", "pepb-min", "pepb-max", "pepb-pct"].forEach(function(id) {
                var el = document.getElementById(id);
                if (!el) return;
                el.textContent = "--";
                if (id === "pepb-pct") el.style.color = "#a8b2d1";
            });
            var noteMain = document.getElementById("pepb-note-main");
            if (noteMain) noteMain.textContent = "";
            var noteDrop = document.getElementById("pepb-note-drop");
            if (noteDrop) { noteDrop.textContent = ""; noteDrop.style.display = "none"; }
        }

        function loadPepbData() {
            var meta = (chartData && chartData.meta) ? chartData.meta : null;
            if (!meta || !meta.symbol) {
                pepbShowEmpty("当前没有打开的图表");
                return;
            }
            if (meta.market === "futures") {
                pepbShowEmpty("期货不适用 PE/PB Band");
                return;
            }
            // 指数 PB 可用性：中证系与未映射的 881 只有 PE，但 881 里映射到申万
            // 行业指数的有官方 PB 日频（后端 payload.pb_available 是唯一事实源）。
            // 请求发出前无法预知，按该标的**上次已见到的** pb_available 决定；未知
            // 时指数先置灰，若此刻还停在上一只个股的 PB 先退回 PE —— 否则会拿
            // indexCode 去请求一个必然被拒的 kind；响应/缓存命中后再按
            // data.pb_available 校正 PB 签（点亮或置灰）。
            // 已知表挂在**函数自身**（loadPepbData._pbAvail）而不是模块级变量：
            // 单测 harness 只抽本函数段 + 几个辅助函数执行，模块级变量会 ReferenceError。
            // market 必须先取：PB 签的分母口径按市场写（港股=年报），而这一步
            // 发生在请求之前，取数失败后不会再有纠正机会。
            var market = meta.market || "";
            var symbol = meta.symbol || "";
            var code = symbol.indexOf(market) === 0 ? symbol.slice(market.length) : symbol;
            var pbKnown = (loadPepbData._pbAvail || {})[symbol];
            var pbOk = (pbKnown === undefined) ? !meta.is_index : !!pbKnown;
            setPepbPbEnabled(pbOk, market);
            if (meta.is_index && _pepbKind === "pb" && !pbOk) pepbApplyKind("pe");
            if (!market || !code) {
                pepbShowEmpty("无法解析当前标的代码");
                return;
            }
            // 缓存键带 window：5Y 与 10Y 是两套不同的序列（min~max 与点数都不同），
            // 只按 symbol|kind 存会把 5Y 的结果当成 10Y 用。
            var key = symbol + "|" + _pepbKind + "|" + _pepbWindow;
            var cached = _pepbCache[key];
            if (cached && (Date.now() - cached.ts) < _PEB_CACHE_TTL) {
                if (cached.data && typeof cached.data.pb_available === "boolean") {
                    if (!loadPepbData._pbAvail) loadPepbData._pbAvail = {};
                    loadPepbData._pbAvail[symbol] = cached.data.pb_available;
                    setPepbPbEnabled(cached.data.pb_available, market);
                }
                renderPepbChart(cached.data);
                return;
            }
            var empty = document.getElementById("pepb-empty");
            if (empty) { empty.style.display = "block"; empty.textContent = "加载中…"; }
            var url = "/api/pepb/read?market=" + encodeURIComponent(market)
                + "&code=" + encodeURIComponent(code)
                + "&kind=" + encodeURIComponent(_pepbKind)
                + "&window=" + encodeURIComponent(_pepbWindow);
            fetch(url)
                .then(function(resp) {
                    if (!resp.ok) {
                        return resp.json().then(function(e) {
                            throw new Error(e.detail || e.error || e.message || "查询失败");
                        });
                    }
                    return resp.json();
                })
                .then(function(data) {
                    if (data && typeof data.pb_available === "boolean") {
                        if (!loadPepbData._pbAvail) loadPepbData._pbAvail = {};
                        loadPepbData._pbAvail[symbol] = data.pb_available;
                    }
                    // 缓存键带 kind：PE/PB 是两套序列，切回来直接命中
                    if (Object.keys(_pepbCache).length >= _PEB_CACHE_MAX) _pepbCache = {};
                    _pepbCache[key] = { ts: Date.now(), data: data };
                    // 请求期间用户可能已切图 / 切 tab / 切窗口：只渲染「仍然对得上」的结果
                    if (key !== ((chartData && chartData.meta && chartData.meta.symbol) || "")
                                + "|" + _pepbKind + "|" + _pepbWindow) return;
                    // 指数 PB 签按后端 pb_available 校正（881 映射到申万行业指数 ⇒ true）
                    if (typeof data.pb_available === "boolean") {
                        setPepbPbEnabled(data.pb_available, market);
                    }
                    renderPepbChart(data);
                })
                .catch(function(err) {
                    pepbShowEmpty("加载失败: " + err.message);
                });
        }

        function renderPepbChart(data) {
            var canvas = document.getElementById("pepb-chart");
            var empty = document.getElementById("pepb-empty");
            var note = document.getElementById("pepb-note");
            if (!canvas) return;
            var ctx = canvas.getContext("2d");
            ctx.clearRect(0, 0, canvas.width, canvas.height);

            var dates = data.dates || [];
            var close = data.close || [];
            var denom = data.denom || [];
            var mults = data.mults || [];
            var stats = data.stats || {};

            // ── 统计栏 ──
            var isPe = (data.kind !== "pb");
            var fmtV = function(v) { return (v == null || isNaN(v)) ? "--" : Number(v).toFixed(2); };
            document.getElementById("pepb-current").textContent = fmtV(stats.current_value);
            document.getElementById("pepb-min").textContent = fmtV(stats.min);
            document.getElementById("pepb-max").textContent = fmtV(stats.max);
            var pctEl = document.getElementById("pepb-pct");
            if (stats.pct != null) {
                pctEl.textContent = stats.pct + "%";
                // 水位越低越便宜：低位用绿色系提示，高位用红色系（与站内红涨绿跌一致）
                pctEl.style.color = stats.pct <= 30 ? "#64ffda" : (stats.pct >= 80 ? "#e94560" : "#a8b2d1");
            } else {
                pctEl.textContent = "--";
                pctEl.style.color = "#a8b2d1";
            }

            if (!dates.length || !mults.length) {
                pepbShowEmpty("窗口内没有可用的估值序列");
                return;
            }
            if (empty) empty.style.display = "none";

            // ── 坐标范围：价格 + 全部带线一起定，保证 6 条曲线都在框内 ──
            var bandOf = function(mult) {
                var out = new Array(denom.length);
                for (var i = 0; i < denom.length; i++) out[i] = mult * denom[i];
                return out;
            };
            var bands = mults.map(bandOf);
            var lo = Infinity, hi = -Infinity;
            for (var i = 0; i < close.length; i++) {
                if (close[i] > hi) hi = close[i];
                if (close[i] < lo) lo = close[i];
            }
            for (var b = 0; b < bands.length; b++) {
                var arr = bands[b];
                for (var k = 0; k < arr.length; k++) {
                    if (arr[k] > hi) hi = arr[k];
                    if (arr[k] < lo) lo = arr[k];
                }
            }
            if (!isFinite(lo) || !isFinite(hi) || hi <= lo) {
                pepbShowEmpty("区间数值异常，无法绘制");
                return;
            }

            var W = canvas.width, H = canvas.height;
            // 左 46px 放纵坐标（价格）刻度，右 76px 放带线倍率标签
            var padL = 46, padR = 76, padT = 12, padB = 26;
            var plotW = W - padL - padR;
            var plotH = H - padT - padB;
            var padY = (hi - lo) * 0.06;
            var yMax = hi + padY, yMin = Math.max(0, lo - padY);
            var yRange = (yMax - yMin) || 1;
            var n = dates.length;

            function x(i) { return padL + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW); }
            function y(v) { return padT + (1 - (v - yMin) / yRange) * plotH; }

            // 纵轴刻度文案：小数位按**整轴量级**统一（不是逐值判断），这样 5 档刻度
            // 位数一致、左边缘对齐；几元的低价股给 2 位，千元股给 0 位以免撑破左边距
            function yLabel(v) {
                var digits = yMax >= 1000 ? 0 : (yMax >= 100 ? 1 : 2);
                return v.toFixed(digits);
            }

            // ── 网格 + 纵坐标刻度 ──
            // 纵轴是**价格**（与 Wind.NET / 东财 Choice 的 PE-Band、PB-Band 一致：
            // 左轴挂价格刻度，带线是「倍数 × 隐含分母」换算回价格的结果）。
            // 右轴的 ×NN.NN 倍率标签已经起到「估值刻度」的作用，两侧不重复标。
            ctx.strokeStyle = "rgba(15,52,96,0.4)";
            ctx.lineWidth = 1;
            ctx.fillStyle = "#8892b0";
            ctx.font = "10px sans-serif";
            ctx.textAlign = "right";
            for (var g = 0; g <= 4; g++) {
                var gy = padT + (g / 4) * plotH;
                ctx.beginPath();
                ctx.moveTo(padL, gy);
                ctx.lineTo(padL + plotW, gy);
                ctx.stroke();
                ctx.fillText(yLabel(yMax - (g / 4) * yRange), padL - 6, gy + 3.5);
            }

            // ── 5 条估值带线（先画带线、后画价格，价格压在上面）──
            ctx.lineJoin = "round";
            var _lab = [];   // 右端倍率标签：先收集、统一避让、最后画
            for (var bi = 0; bi < bands.length; bi++) {
                // 颜色数组是「高水位→低水位」，bands 由 mults 升序给出，故反向下标取色
                ctx.strokeStyle = _PEPB_BAND_COLORS[bands.length - 1 - bi] || "#8892b0";
                ctx.lineWidth = 1;
                ctx.globalAlpha = 0.85;
                ctx.beginPath();
                for (var p = 0; p < bands[bi].length; p++) {
                    var px = x(p), py = y(bands[bi][p]);
                    if (p === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
                }
                ctx.stroke();
                // 右端标签：倍数（带线 = 倍数 × 当日隐含分母，故倍数即估值刻度）
                _lab.push({
                    y: y(bands[bi][bands[bi].length - 1]),
                    color: _PEPB_BAND_COLORS[bands.length - 1 - bi] || "#8892b0",
                    text: "×" + mults[bi].toFixed(2)
                });
            }
            ctx.globalAlpha = 1;

            // 倍率标签避让：带线末端跨度小的时候（低价股、或 band 相对价格轴很窄，
            // 如 601127 五条末端只差 10px）5 个标签会糊成一团。按 y 升序强制最小
            // 间距向上推开、再从下界压回，保证 5 个都读得出来。位置可能略微偏离
            // 带线末端，但颜色与带线一一对应，不会误读；两侧不重复标估值刻度。
            _lab.sort(function(a, b) { return a.y - b.y; });
            var _LAB_GAP = 11;
            for (var li = 0; li < _lab.length; li++) {
                var _minY = (li === 0) ? padT + 8 : _lab[li - 1].y + _LAB_GAP;
                if (_lab[li].y < _minY) _lab[li].y = _minY;
            }
            for (var lj = _lab.length - 1; lj >= 0; lj--) {
                var _maxY = (lj === _lab.length - 1) ? padT + plotH - 2
                                                     : _lab[lj + 1].y - _LAB_GAP;
                if (_lab[lj].y > _maxY) _lab[lj].y = _maxY;
            }
            ctx.font = "10px sans-serif";
            ctx.textAlign = "left";
            for (var lk = 0; lk < _lab.length; lk++) {
                ctx.fillStyle = _lab[lk].color;
                ctx.fillText(_lab[lk].text, padL + plotW + 4, _lab[lk].y + 3);
            }

            // ── 价格线（不复权收盘，压在最上层）──
            ctx.beginPath();
            for (var q = 0; q < close.length; q++) {
                var qx = x(q), qy = y(close[q]);
                if (q === 0) ctx.moveTo(qx, qy); else ctx.lineTo(qx, qy);
            }
            ctx.strokeStyle = "#ffffff";
            ctx.lineWidth = 1.4;
            ctx.stroke();

            // 末点标记 + 值
            var lastIdx = close.length - 1;
            ctx.beginPath();
            ctx.arc(x(lastIdx), y(close[lastIdx]), 3, 0, Math.PI * 2);
            ctx.fillStyle = "#ffffff";
            ctx.fill();
            ctx.fillStyle = "#ffffff";
            ctx.font = "11px sans-serif";
            ctx.textAlign = "right";
            ctx.fillText(close[lastIdx].toFixed(2), padL + plotW - 2, y(close[lastIdx]) - 6);

            // ── 横轴：首 / 中 / 末三个日期（10 年跨度，标 3 个点足够）──
            ctx.fillStyle = "#8892b0";
            ctx.font = "10px sans-serif";
            ctx.textAlign = "left";
            ctx.fillText(fmtAxisDate(dates[0]), padL, H - 8);
            ctx.textAlign = "center";
            ctx.fillText(fmtAxisDate(dates[Math.floor(n / 2)]), padL + plotW / 2, H - 8);
            ctx.textAlign = "right";
            ctx.fillText(fmtAxisDate(dates[n - 1]), padL + plotW, H - 8);

            // ── 底部口径注：图上的台阶/断点必须能追溯 ──
            if (note) {
                var isHk = (data.source === "tdxhk");
                // 通达信 881 行业指数（板块指数2/3）：PE 走 F10 行业估值（官方只保留
                // 近约半年日频）、点位走 7709 日线（两源按日对齐），与中证指数的
                // 「同源同日」不同 —— 图注必须分叉说明。
                var isTdxhy = (data.source === "tdxhy");
                // 881 映射到申万行业指数（F1≥0.70）：估值走申万官方 PE/PB 日频、
                // 点位仍走通达信 881 日线（两源按交易日对齐）。与 tdxhy 的差别是
                // 历史长度（最长 10 年，部分只有约 5 年 / 3.3 年）与 PB 也可用。
                var isSw = (data.source === "sw");
                // PB 的口径标签由后端下发（`pb_label`）：A 股 = PB(MRQ)、港股 =
                // PB(年报)（分母是年报净资产，实测腾讯只在 3~4 月跳一次）。
                // 切换签跟着改，免得「港股看 PB、标签却写着 MRQ」；PB 签文案的
                // 唯一事实源在 AppPEPB._KIND_LABEL / _HK_KIND_LABEL。
                var pbTab = document.getElementById("pepb-tab-pb");
                if (pbTab && data.pb_label) {
                    pbTab.textContent = data.pb_label;
                    // 置灰态（指数）的 title 是「为什么不能用」，不能被这里覆盖。
                    // 分母说明按市场给（港股=年报 / A 股=报告期）：写成「见底部图注」
                    // 会把 A 股原来那句「分母为最新报告期净资产」一起泛化掉（P3-②）。
                    if (!pbTab.disabled) {
                        pbTab.title = "PB-Band（" + data.pb_label + "：分母为"
                            + pepbPbDenom(isHk ? "hk" : "") + "，台阶见底部图注）";
                    }
                }
                var denomLabel = isPe ? "EPS(TTM)" : (isHk ? "BPS(年报)" : (isSw ? "BPS(LF)" : "BPS(MRQ)"));
                // 括号里也必须按 PE / PB 分口径，不能一句话套两个指标：
                //   PE 对应 Wind「财务匹配规则」下拉的 TTM 档（滚动 12 个月净利润）；
                //   PB 的分母是**最新报告期净资产（MRQ）**—— 把 PB 写成「= TTM」是
                //   错的：TTM 是流量、MRQ 是时点存量，两者不是同一件事（曾写错过）。
                //   港股的 PB 分母是**年报**净资产，既不套 Wind 也不写 MRQ。
                //   881→申万链：申万官方 PE（整体法 TTM）/ PB（LF，最新报告期）。
                var caliber = isPe
                    ? (isHk ? "分母 = 滚动 12 个月净利润（TTM），非盈利预测"
                            : (isTdxhy ? "分母 = 行业成分股滚动 12 个月净利润合计（总市值加权），非盈利预测"
                                       : (isSw ? "分母 = 申万行业成分股滚动 12 个月净利润合计（整体法），非盈利预测"
                                               : "Wind 财务匹配规则 = TTM，非盈利预测")))
                    : (isHk ? "分母 = 最新年报每股净资产，非盈利预测"
                            : (isSw ? "分母 = 申万行业最新报告期净资产（整体法），非盈利预测"
                                    : "分母 = 最新报告期净资产 MRQ，非盈利预测"));
                var idx = (data.is_index === true);
                // 指数与个股只在「分子分母从哪来」上不同 —— 图注也必须分叉：
                // 中证指数用官方点位（与官方 PE 同源同日），通达信行业指数用
                // 行业指数点位（与 F10 行业 PE 两源按日对齐）；两者都**没有**台阶。
                var priceLabel = idx ? (isTdxhy ? "价格 = 通达信行业指数点位"
                                                : (isSw ? "价格 = 通达信行业指数点位"
                                                        : "价格 = 官方点位"))
                                     : (isHk ? "价格 = 港股不复权收盘" : "价格 = 不复权收盘");
                // 数据不足窗口：按全部显示，但必须写明「请求多久 / 实际多久」，
                // 否则用户会以为图上就是满 10 年（次新股 688981 只有 6.4 年、
                // 科创50 官方 PE 从 2020-07 起、北证50 从 2022-11 起）。
                var cov = data.coverage || null;
                var span = (_pepbWindow) + " 日频 " + stats.days + " 点（"
                    + stats.start_date + " ~ " + stats.end_date + "）";
                if (cov && cov.truncated) {
                    span = "请求 " + (_pepbWindow) + "，但数据自 " + cov.actual_start + " 起、实际 "
                        + Number(cov.actual_years).toFixed(2) + " 年 " + stats.days + " 点（"
                        + stats.start_date + " ~ " + stats.end_date + "），按全部显示";
                }
                var txt = "口径：" + (data.indicator || (isPe ? "PE(TTM)" : "PB(MRQ)"))
                    + "（" + caliber + "）· " + span
                    + " · " + priceLabel
                    + " · 带线 = 隐含" + denomLabel + "(" + fmtV(stats.current_denom) + ") × 5 档倍数（区间最低起、以区间中位数为中线、五档等距）"
                    + (idx ? (isTdxhy
                                  ? " · 指数 PE = 通达信 F10 行业估值（总市值加权滚动市盈率；官方仅保留近约半年日频，点位与 PE 按交易日对齐）"
                                  : (isSw
                                     ? " · 指数估值 = 申万行业指数官方值（881 按行业成分重合度 F1≥0.70 映射到申万行业，与 881 点位按交易日对齐，仅作近似参考）"
                                     : " · 指数 PE = 中证指数公司官方加权滚动市盈率（点位与估值同源同日）"))
                           : (isHk ? " · 台阶来自数据源按报告期切换分母（未平滑）"
                                   : " · 台阶来自报告期期末切换分母（数据源口径，非披露日；未平滑）"));
                // 剔除项单独渲染成红色：它是「图上为什么有个洞」的唯一解释，
                // 混在灰色正文里会被跳过。两段都用 textContent（不用 innerHTML），
                // 内容只有后端算出的整数天数，不存在注入面。
                // 措辞由后端给（dropped_reason）：个股「亏损/无价」、指数「无估值」。
                var main = document.getElementById("pepb-note-main");
                var drop = document.getElementById("pepb-note-drop");
                if (main) main.textContent = txt;
                if (drop) {
                    if (stats.dropped) {
                        drop.textContent = " · 剔除" + (stats.dropped_reason || "亏损/无价")
                            + " " + stats.dropped + " 天";
                        drop.style.display = "";
                    } else {
                        drop.textContent = "";
                        drop.style.display = "none";
                    }
                }
            }
        }

// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] MarginPanel —— 两融余额面板（右上角「两融余额」按钮）
        // 数据源：eltdx F10「大盘两融日序列汇总」，按 N001 日期把沪深北三市
        // N005（融资 + 融券余额，元）分行求和 → 全 A 股合计，对外换算为亿元。
        // 与「市场量能」面板互斥（共用同一浮层位置，打开一个即关闭另一个）。
        // 序列本身是全 A 股日频聚合，不认标的；按钮能否点由 syncDataBtnState()
        // 按 2026-11-21 口径决定：期货页灰化、股票页仅日K可用（其它周期灰化）。
        // F10 取数口径与 /api/margin 接口一字未改（末点完整性见 AppMargin._parse_rows）。
// ══════════════════════════════════════════════════════════════════

        window.toggleMarginPanel = function() {
            var btnMargin = document.getElementById("btn-margin");
            if (btnMargin && btnMargin.disabled) return;  // 灰化态（期货页 / 非日K）不许开
            var panel = document.getElementById("margin-panel");
            if (panel.classList.contains("show")) {
                closeMarginPanel();
            } else {
                // 与「市场量能 / ETF份额 / 成长/价值 / 股债收益差」互斥：面板共用同一浮层位置
                closeAmoPanel();
                if (typeof closeEtfSharePanel === "function") closeEtfSharePanel();
                if (typeof closeGrowthValuePanel === "function") closeGrowthValuePanel();
                if (typeof closeEquityBondPanel === "function") closeEquityBondPanel();
                panel.classList.add("show");
                loadMarginData();
            }
        };

        window.closeMarginPanel = function() {
            var panel = document.getElementById("margin-panel");
            if (panel) panel.classList.remove("show");
            // 关闭面板即释放数据（无持久化）
        };

        // 打开面板后点击面板之外区域 → 自动关闭面板并释放数据
        document.addEventListener("mousedown", function(e) {
            var panel = document.getElementById("margin-panel");
            if (!panel || !panel.classList.contains("show")) return;
            // 点击面板内部 或「两融余额」按钮本身（避免与按钮 toggle 抢）→ 不关闭
            if (panel.contains(e.target)) return;
            var btn = document.getElementById("btn-margin");
            if (btn && btn.contains(e.target)) return;
            closeMarginPanel();
        });

        // [P3-1 闭环 2026-11-21] 切图后按需重取打开着的数据面板。面板数据 =
        // 视口日期区间的全市场日频聚合（getViewportDateRange 只读 k.date），
        // 图表重新装载（切股票）后视口区间可能变化 —— 面板若开着就重取一次，
        // 保证与当前视口一致；关着则什么都不做（不预取）。
        // 调用点恰 1 处（loadStock 股票成功分支，带 [P3-1] 标记），数量与位置由
        // test_margin_panel ⑬ 钉住。
        // 期货装载路径（单窗 init / 双窗 init）**刻意不挂**：同路径上的
        // updateFreqButtonStates(true) → syncDataBtnState(isFutures) → av.panels=false
        // 已把两个面板关掉，挂上去必然是 no-op（2026-11-21 探针实测 0/0 取数，
        // 对照组 1/1）。等期货放开数据面板（dataBtnAvailability 的 panels 认期货）
        // 再连同判据一并挂上，否则就是给测试留一条恒真契约。
        // 实时帧处理器（handleRealtimeDataSingle/Dual）同样不挂 —— 那是逐拍推送，
        // 挂上去会每拍重取。
        function refreshOpenDataPanels() {
            var ap = document.getElementById("amo-panel");
            if (ap && ap.classList.contains("show")) loadAmoData();
            var mp = document.getElementById("margin-panel");
            if (mp && mp.classList.contains("show")) loadMarginData();
            // ETF份额面板固定展示 5 年窗口（不随视口），切图后若开着就刷新一次
            var ep = document.getElementById("etf-share-panel");
            if (ep && ep.classList.contains("show")) loadEtfShareData();
            // PE/PB Band 面板跟着**标的**走（不是视口）：切股票后 meta.symbol 变了，
            // 缓存键也随之改变，这里直接重取即为新标的的数据。
            var pp = document.getElementById("pepb-panel");
            if (pp && pp.classList.contains("show")) loadPepbData();
        }

        function loadMarginData() {
            // 视口日期区间与市场量能同源（getViewportDateRange）
            var range = getViewportDateRange();
            if (!range) return;
            fetch("/api/margin/read?start_date=" + encodeURIComponent(range.startDate)
                + "&end_date=" + encodeURIComponent(range.endDate))
                .then(function(resp) {
                    if (!resp.ok) return resp.json().then(function(e) { throw new Error(e.detail || e.error || "查询失败"); });
                    return resp.json();
                })
                .then(function(data) {
                    renderMarginChart(data);
                })
                .catch(function(err) {
                    var empty = document.getElementById("margin-empty");
                    var canvas = document.getElementById("margin-chart");
                    if (empty) { empty.style.display = "block"; empty.textContent = "加载失败: " + err.message; }
                    if (canvas) { var ctx = canvas.getContext("2d"); ctx.clearRect(0, 0, canvas.width, canvas.height); }
                });
        }

        function renderMarginChart(data) {
            var canvas = document.getElementById("margin-chart");
            var empty = document.getElementById("margin-empty");
            if (!canvas) return;
            var ctx = canvas.getContext("2d");
            ctx.clearRect(0, 0, canvas.width, canvas.height);

            var dates = data.dates || [];
            var balances = data.balances || [];
            var stats = data.stats || {};

            // 统计栏（与市场量能同版式：峰值 / 当前 / 缩至峰值）
            document.getElementById("margin-current").textContent = fmtAmt(stats.current);
            document.getElementById("margin-peak").textContent = fmtAmt(stats.peak);
            var shrinkEl = document.getElementById("margin-shrink");
            if (stats.peak_ratio != null) {
                shrinkEl.textContent = stats.peak_ratio + "%";
                shrinkEl.classList.add("shrink");
                shrinkEl.classList.toggle("warn", stats.peak_ratio <= 50);
            } else {
                shrinkEl.textContent = "--";
                shrinkEl.classList.remove("shrink", "warn");
            }

            if (!dates.length) {
                if (empty) { empty.style.display = "block"; empty.textContent = "当前视口区间无两融余额数据"; }
                return;
            }
            if (empty) empty.style.display = "none";

            var W = canvas.width, H = canvas.height;
            var padL = 8, padR = 8, padT = 12, padB = 24;
            var plotW = W - padL - padR;
            var plotH = H - padT - padB;
            var maxA = Math.max.apply(null, balances);
            var minA = Math.min.apply(null, balances);
            if (maxA === minA) maxA = minA + 1;
            var range = maxA - minA;
            var padRange = range * 0.1;
            var yMax = maxA + padRange;
            var yMin = Math.max(0, minA - padRange);
            var yRange = (yMax - yMin) || 1;

            function x(i) { return padL + (dates.length === 1 ? plotW / 2 : (i / (dates.length - 1)) * plotW); }
            function y(v) { return padT + (1 - (v - yMin) / yRange) * plotH; }

            // 网格线
            ctx.strokeStyle = "rgba(15,52,96,0.4)";
            ctx.lineWidth = 1;
            for (var g = 0; g <= 4; g++) {
                var gy = padT + (g / 4) * plotH;
                ctx.beginPath();
                ctx.moveTo(padL, gy);
                ctx.lineTo(W - padR, gy);
                ctx.stroke();
            }

            // 面积填充
            ctx.beginPath();
            ctx.moveTo(x(0), y(balances[0]));
            for (var i = 1; i < balances.length; i++) ctx.lineTo(x(i), y(balances[i]));
            ctx.lineTo(x(balances.length - 1), padT + plotH);
            ctx.lineTo(x(0), padT + plotH);
            ctx.closePath();
            var grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
            grad.addColorStop(0, "rgba(233,69,96,0.35)");
            grad.addColorStop(1, "rgba(233,69,96,0.02)");
            ctx.fillStyle = grad;
            ctx.fill();

            // 曲线
            ctx.beginPath();
            ctx.moveTo(x(0), y(balances[0]));
            for (var j = 1; j < balances.length; j++) ctx.lineTo(x(j), y(balances[j]));
            ctx.strokeStyle = "#e94560";
            ctx.lineWidth = 1.6;
            ctx.stroke();

            // 峰值点标记（金色圆点 + 数值）
            var peakIdx = 0;
            for (var p = 1; p < balances.length; p++) if (balances[p] > balances[peakIdx]) peakIdx = p;
            ctx.beginPath();
            ctx.arc(x(peakIdx), y(balances[peakIdx]), 3.5, 0, Math.PI * 2);
            ctx.fillStyle = "#ffd700";
            ctx.fill();
            ctx.strokeStyle = "#fff";
            ctx.lineWidth = 1;
            ctx.stroke();
            ctx.fillStyle = "#ffd700";
            ctx.font = "12px sans-serif";
            ctx.fillText("峰值 " + fmtAmt(balances[peakIdx]), x(peakIdx) + 6, y(balances[peakIdx]) - 6);

            // 当前点标记（最右，青色圆点）
            var lastIdx = balances.length - 1;
            ctx.beginPath();
            ctx.arc(x(lastIdx), y(balances[lastIdx]), 3, 0, Math.PI * 2);
            ctx.fillStyle = "#64ffda";
            ctx.fill();

            // 日期轴（首/中/尾）：与市场量能同源的 fmtAxisDate
            ctx.fillStyle = "#8892b0";
            ctx.font = "12px sans-serif";
            var midIdx = Math.floor((dates.length - 1) / 2);
            ctx.textAlign = "left";
            ctx.fillText(fmtAxisDate(dates[0]), padL, H - 8);
            ctx.textAlign = "center";
            ctx.fillText(fmtAxisDate(dates[midIdx]), x(midIdx), H - 8);
            ctx.textAlign = "right";
            ctx.fillText(fmtAxisDate(dates[lastIdx]), W - padR, H - 8);
            ctx.textAlign = "left";
        }


// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] GrowthValuePanel —— 成长/价值 比值面板（「成长/价值」按钮）
        // 数据源：成长端（创业板指 399006 / 科创50 000688）÷ 中证红利（000922）
        // 日收盘点位比值（App/AppGrowthValue.py：创业板指走新浪指数日线，科创50
        // 与中证红利走中证官网指数行情，单一来源无兜底）。两个口径各自固定起点
        // （创业板指 2010-06-01、科创50 2020-07-23），全历史日频。标题栏两个
        // 成长端单选（GV_TARGETS 驱动，沿用 ETF份额 .etf-radio 样式）切换
        // target 重取；选中值写 localStorage（growth_value_target），下次打开
        // 恢复。参考线：创业板指口径固定 0.3 / 0.7（约 p5 / p99，2026-12-23
        // 复核结论的两条极端强弱参考线，不是机械买卖信号）；科创50 口径由后端
        // 回传该口径全样本 p5 / p99（0.3 / 0.7 对它无意义：0.3 约 88% 分位、
        // 0.7 历史从未出现）。画布 / 图例 / 口径注全部按响应里的 thresholds
        // 与 target 动态出，口径注里的实证叙事（阈值首次触及日 → 其后最低/最高）
        // 取 stats.low_first_date / high_first_date / min_date / max_date，不写死
        // 任何历史日期或数值；统计栏为当前比值 / 历史分位 / 区间中位 / 历史区间。
        // 与其余四块浮层互斥（同一浮层位置）；按钮能否点由 syncDataBtnState()
        // 按 av.panels（股票日K）决定。
// ══════════════════════════════════════════════════════════════════

        var _gvReqSeq = 0;
        // 成长端单选清单（标签 SSOT）：顺序即标题栏显示顺序，默认第一项 cyb
        var GV_TARGETS = [
            { key: "cyb", label: "创业板指", title: "创业板指 ÷ 中证红利（日收盘比值 · 2010-06 至今）" },
            { key: "kc50", label: "科创50", title: "科创50 ÷ 中证红利（日收盘比值 · 2020-07 至今）" }
        ];
        var _gvTarget = GV_TARGETS[0].key;
        var _gvNavBound = false;
        var GV_STORE_TARGET = "growth_value_target";

        function gvTargetByKey(key) {
            for (var i = 0; i < GV_TARGETS.length; i++) {
                if (GV_TARGETS[i].key === key) return GV_TARGETS[i];
            }
            return null;
        }

        function saveGrowthValueTarget() {
            try { localStorage.setItem(GV_STORE_TARGET, _gvTarget); } catch (e) {}
        }

        function restoreGrowthValueTarget() {
            try {
                var k = localStorage.getItem(GV_STORE_TARGET);
                if (gvTargetByKey(k)) _gvTarget = k;
            } catch (e) {}
        }

        // 标题栏成长端单选（原生 radio，沿用 ETF份额 .etf-radio 样式）。
        // 事件委托挂在 #growth-value-indices 上（不挂 window 内联桥）。
        function bindGrowthValueNav() {
            if (_gvNavBound) return;
            var el = document.getElementById("growth-value-indices");
            if (!el) return;
            el.addEventListener("change", function(e) {
                var t = e.target;
                if (t && t.name === "growth-value-target") switchGrowthValueTarget(t.value);
            });
            _gvNavBound = true;
        }

        function renderGrowthValueNav() {
            bindGrowthValueNav();
            var el = document.getElementById("growth-value-indices");
            if (!el) return;
            var h = "";
            for (var i = 0; i < GV_TARGETS.length; i++) {
                var g = GV_TARGETS[i];
                var on = g.key === _gvTarget;
                h += '<label class="etf-radio' + (on ? " active" : "") + '" title="' + g.title + '">'
                    + '<input type="radio" name="growth-value-target" value="' + g.key + '"'
                    + (on ? " checked" : "") + '>'
                    + '<span>' + g.label + '</span></label>';
            }
            el.innerHTML = h;
        }

        function updateGrowthValueSub(startMonth) {
            var el = document.getElementById("growth-value-sub");
            if (!el) return;
            el.textContent = "÷ 中证红利（日收盘比值"
                + (startMonth ? " · " + startMonth + " 至今" : "") + "）";
        }

        function switchGrowthValueTarget(key) {
            var g = gvTargetByKey(key);
            if (!g) return;
            _gvTarget = g.key;
            saveGrowthValueTarget();
            renderGrowthValueNav();
            var panel = document.getElementById("growth-value-panel");
            if (panel && panel.classList.contains("show")) {
                updateGrowthValueSub("");
                loadGrowthValueData();   // 在途旧响应由 _gvReqSeq 作废
            }
        }

        window.toggleGrowthValuePanel = function() {
            var btn = document.getElementById("btn-growth-value");
            if (btn && btn.disabled) return;   // 灰化态（期货页 / 非日K）不许开
            var panel = document.getElementById("growth-value-panel");
            if (!panel) return;
            if (panel.classList.contains("show")) {
                closeGrowthValuePanel();
            } else {
                // 六块浮层共用同一位置：打开这块先把其余五块关掉
                if (typeof closeAmoPanel === "function") closeAmoPanel();
                if (typeof closeMarginPanel === "function") closeMarginPanel();
                if (typeof closePepbPanel === "function") closePepbPanel();
                if (typeof closeEtfSharePanel === "function") closeEtfSharePanel();
                if (typeof closeEquityBondPanel === "function") closeEquityBondPanel();
                // 恢复上次选中的成长端口径（无记录 / 脏值保持默认 cyb），再就位单选
                restoreGrowthValueTarget();
                renderGrowthValueNav();
                updateGrowthValueSub("");
                panel.classList.add("show");
                loadGrowthValueData();
            }
        };

        window.closeGrowthValuePanel = function() {
            _gvReqSeq += 1;   // 关闭后在途响应作废
            var panel = document.getElementById("growth-value-panel");
            if (panel) panel.classList.remove("show");
        };

        // 打开面板后点击面板之外区域 → 自动关闭面板
        document.addEventListener("mousedown", function(e) {
            var panel = document.getElementById("growth-value-panel");
            if (!panel || !panel.classList.contains("show")) return;
            if (panel.contains(e.target)) return;
            var btn = document.getElementById("btn-growth-value");
            if (btn && btn.contains(e.target)) return;
            closeGrowthValuePanel();
        });

        function fmtGvRatio(v) {
            if (v == null) return "--";
            var a = Number(v);
            if (!isFinite(a)) return "--";
            return a.toFixed(4);
        }

        function fmtGvThreshold(v) {
            // 阈值短格式：最多 4 位小数并去掉无意义尾零（0.3 → "0.3"，0.1369 → "0.1369"）
            if (!isFinite(Number(v))) return "--";
            return Number(v).toFixed(4).replace(/\.?0+$/, "");
        }

        function fmtGvAxisDate(d) {
            // 全站日期契约 %Y/%m/%d → 横轴口径 YY-MM-DD
            return d && d.length >= 10 ? d.slice(2).replace(/\//g, "-") : d;
        }

        function loadGrowthValueData() {
            var seq = ++_gvReqSeq;
            fetch("/api/growth-value/read?target=" + encodeURIComponent(_gvTarget))
                .then(function(resp) {
                    if (!resp.ok) return resp.json().then(function(e) {
                        throw new Error(e.detail || e.error || "查询失败");
                    });
                    return resp.json();
                })
                .then(function(data) {
                    if (seq !== _gvReqSeq) return;   // 已关闭 / 已发新请求：丢弃旧响应
                    var panel = document.getElementById("growth-value-panel");
                    if (!panel || !panel.classList.contains("show")) return;
                    renderGrowthValueChart(data);
                })
                .catch(function(err) {
                    if (seq !== _gvReqSeq) return;
                    var empty = document.getElementById("growth-value-empty");
                    var note = document.getElementById("growth-value-note");
                    var canvas = document.getElementById("growth-value-chart");
                    if (empty) {
                        empty.style.display = "block";
                        empty.textContent = "加载失败: " + err.message;
                    }
                    if (note) note.style.display = "none";
                    if (canvas) {
                        var c2 = canvas.getContext("2d");
                        c2.clearRect(0, 0, canvas.width, canvas.height);
                    }
                });
        }

        function renderGrowthValueChart(data) {
            var canvas = document.getElementById("growth-value-chart");
            var empty = document.getElementById("growth-value-empty");
            var note = document.getElementById("growth-value-note");
            if (!canvas) return;
            var ctx = canvas.getContext("2d");
            ctx.clearRect(0, 0, canvas.width, canvas.height);

            var dates = data.dates || [];
            var ratios = data.ratio || [];
            var stats = data.stats || {};
            var th = data.thresholds || {};
            var lowTh = Number(th.low);
            var highTh = Number(th.high);
            var tgt = data.target === "kc50" ? "kc50" : "cyb";
            var growthName = (data.symbols && data.symbols.growth
                && data.symbols.growth.name) || (tgt === "kc50" ? "科创50" : "创业板指");
            var startMonth = dates.length ? String(dates[0]).slice(0, 7).replace("/", "-") : "";
            updateGrowthValueSub(startMonth);
            var pctLabel = document.getElementById("growth-value-percentile-label");
            if (pctLabel && startMonth) {
                pctLabel.title = "当前比值在 " + startMonth + " 至今全样本中的分位";
            }

            document.getElementById("growth-value-current").textContent = fmtGvRatio(stats.current);
            var pctEl = document.getElementById("growth-value-percentile");
            if (pctEl) pctEl.textContent = stats.percentile == null ? "--" : stats.percentile + "%";
            document.getElementById("growth-value-median").textContent = fmtGvRatio(stats.median);
            var rangeEl = document.getElementById("growth-value-range");
            if (rangeEl) {
                rangeEl.textContent = (stats.min == null || stats.max == null) ? "--"
                    : fmtGvRatio(stats.min) + " ~ " + fmtGvRatio(stats.max);
            }
            // 阈值两侧占比与「非机械信号」提示（口径结论随响应数据上屏）
            if (note) {
                if (isFinite(lowTh) && isFinite(highTh)
                        && stats.below_low_pct != null && stats.above_high_pct != null) {
                    var loS = fmtGvThreshold(lowTh), hiS = fmtGvThreshold(highTh);
                    var loPct = Number(stats.below_low_pct).toFixed(1);
                    var hiPct = Number(stats.above_high_pct).toFixed(1);
                    // 实证文案全部由响应数据生成（阈值首次触及日 + 其后极值），
                    // 不写死历史日期/数值：kc50 阈值是动态 p5/p99，写死会与上屏数字漂移
                    var gvNoteDay = function(v) {
                        return v ? String(v).replace(/\//g, "-") : "";
                    };
                    var gvFacts = [];
                    if (stats.low_first_date && stats.min != null && stats.min_date) {
                        gvFacts.push(loS + " 首次出现于 " + gvNoteDay(stats.low_first_date)
                            + "，其后最低 " + fmtGvRatio(stats.min)
                            + "（" + gvNoteDay(stats.min_date) + "）");
                    }
                    if (stats.high_first_date && stats.max != null && stats.max_date) {
                        gvFacts.push(hiS + " 首次出现于 " + gvNoteDay(stats.high_first_date)
                            + "，其后最高 " + fmtGvRatio(stats.max)
                            + "（" + gvNoteDay(stats.max_date) + "）");
                    }
                    var tail = gvFacts.length ? "：" + gvFacts.join("；") : "";
                    note.style.display = "block";
                    note.textContent = "历史口径：" + loS + " 以下占 " + loPct
                        + "%、" + hiS + " 以上占 " + hiPct
                        + "%；两条线只作极端强弱参考，不是机械买卖信号" + tail + "。";
                } else {
                    note.style.display = "none";
                    note.textContent = "";
                }
            }

            if (!dates.length || !ratios.length) {
                if (empty) {
                    empty.style.display = "block";
                    empty.textContent = "暂无成长/价值比值数据";
                }
                return;
            }
            if (empty) { empty.style.display = "none"; empty.textContent = ""; }

            var W = canvas.width, H = canvas.height;
            var padL = 46, padR = 18, padT = 26, padB = 46;
            var plotW = W - padL - padR;
            var plotH = H - padT - padB;
            var n = ratios.length;
            var vals = [];
            for (var vi = 0; vi < n; vi++) {
                var rv = Number(ratios[vi]);
                if (isFinite(rv)) vals.push(rv);
            }
            if (!vals.length) {
                if (empty) { empty.style.display = "block"; empty.textContent = "暂无成长/价值比值数据"; }
                return;
            }
            var minR = Math.min.apply(null, vals);
            var maxR = Math.max.apply(null, vals);
            var lo = Math.min(minR, isFinite(lowTh) ? lowTh : minR);
            var hi = Math.max(maxR, isFinite(highTh) ? highTh : maxR);
            var yMin = Math.max(0, Math.floor((lo - 0.03) * 10) / 10);
            var yMax = Math.ceil((hi + 0.03) * 10) / 10;
            if (yMax - yMin < 0.2) yMax = yMin + 0.2;
            var step = 0.1;
            var nTicks = Math.round((yMax - yMin) / step);
            if (!(nTicks >= 1)) { nTicks = 5; yMax = yMin + 0.5; }

            function xOf(i) { return padL + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW); }
            function yOf(v) { return padT + (1 - (v - yMin) / (yMax - yMin)) * plotH; }

            ctx.fillStyle = "#ffffff";
            ctx.fillRect(0, 0, W, H);

            // 低位区（≤ low）/ 高位区（≥ high）淡底提示
            if (isFinite(lowTh)) {
                ctx.fillStyle = "rgba(47, 127, 209, 0.05)";
                ctx.fillRect(padL, yOf(lowTh), plotW, Math.max(0, padT + plotH - yOf(lowTh)));
            }
            if (isFinite(highTh)) {
                ctx.fillStyle = "rgba(224, 32, 32, 0.05)";
                ctx.fillRect(padL, padT, plotW, Math.max(0, yOf(highTh) - padT));
            }

            // 横向网格 + 左侧纵轴（0.1 步长、两位小数）
            ctx.font = "11px sans-serif";
            for (var g = 0; g <= nTicks; g++) {
                var val = yMin + g * step;
                var gy = yOf(val);
                ctx.strokeStyle = "#d9d9d9";
                ctx.lineWidth = 1;
                ctx.setLineDash([2, 3]);
                ctx.beginPath();
                ctx.moveTo(padL, gy);
                ctx.lineTo(W - padR, gy);
                ctx.stroke();
                ctx.setLineDash([]);
                ctx.fillStyle = "#666666";
                ctx.textAlign = "right";
                ctx.fillText(val.toFixed(2), padL - 6, gy + 4);
                ctx.fillStyle = "#999999";
                ctx.fillRect(padL - 3, gy - 2, 4, 4);
            }
            ctx.fillStyle = "#666666";
            ctx.textAlign = "left";
            ctx.fillText("比值", 6, padT - 10);

            // 历史极值参考线（低位 / 高位，数值随口径由响应 thresholds 给出）
            if (isFinite(lowTh)) {
                var ly2 = yOf(lowTh);
                ctx.strokeStyle = "#d97706";
                ctx.lineWidth = 1;
                ctx.setLineDash([5, 4]);
                ctx.beginPath();
                ctx.moveTo(padL, ly2);
                ctx.lineTo(W - padR, ly2);
                ctx.stroke();
                ctx.setLineDash([]);
                ctx.fillStyle = "#b45309";
                ctx.font = "10px sans-serif";
                ctx.textAlign = "right";
                ctx.fillText(fmtGvThreshold(lowTh) + " 低位参考（≈p5）", W - padR - 2, ly2 - 4);
                ctx.textAlign = "left";
            }
            if (isFinite(highTh)) {
                var hy2 = yOf(highTh);
                ctx.strokeStyle = "#d97706";
                ctx.lineWidth = 1;
                ctx.setLineDash([5, 4]);
                ctx.beginPath();
                ctx.moveTo(padL, hy2);
                ctx.lineTo(W - padR, hy2);
                ctx.stroke();
                ctx.setLineDash([]);
                ctx.fillStyle = "#b45309";
                ctx.font = "10px sans-serif";
                ctx.textAlign = "right";
                ctx.fillText(fmtGvThreshold(highTh) + " 高位参考（≈p99）", W - padR - 2, hy2 - 4);
                ctx.textAlign = "left";
            }

            // 面积 + 折线（蓝，同 ETF份额面板版式）
            var pts = [];
            for (var i = 0; i < n; i++) {
                var v = Number(ratios[i]);
                if (!isFinite(v)) continue;
                pts.push([xOf(i), yOf(v)]);
            }
            if (pts.length) {
                ctx.beginPath();
                ctx.moveTo(pts[0][0], padT + plotH);
                for (var a = 0; a < pts.length; a++) ctx.lineTo(pts[a][0], pts[a][1]);
                ctx.lineTo(pts[pts.length - 1][0], padT + plotH);
                ctx.closePath();
                var grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
                grad.addColorStop(0, "rgba(120, 170, 225, 0.55)");
                grad.addColorStop(1, "rgba(190, 215, 240, 0.35)");
                ctx.fillStyle = grad;
                ctx.fill();
                ctx.beginPath();
                ctx.moveTo(pts[0][0], pts[0][1]);
                for (var b = 1; b < pts.length; b++) ctx.lineTo(pts[b][0], pts[b][1]);
                ctx.strokeStyle = "#2f7fd1";
                ctx.lineWidth = 1.5;
                ctx.stroke();
            }

            // 全样本最低 / 最高点小圆点（不抢当前点）
            var minIdx = 0, maxIdx = 0;
            for (var p = 1; p < n; p++) {
                if (Number(ratios[p]) < Number(ratios[minIdx])) minIdx = p;
                if (Number(ratios[p]) > Number(ratios[maxIdx])) maxIdx = p;
            }
            ctx.fillStyle = "#8892b0";
            ctx.beginPath();
            ctx.arc(xOf(minIdx), yOf(ratios[minIdx]), 2.5, 0, Math.PI * 2);
            ctx.fill();
            ctx.beginPath();
            ctx.arc(xOf(maxIdx), yOf(ratios[maxIdx]), 2.5, 0, Math.PI * 2);
            ctx.fill();

            // 当前点（最右）+ 标签「当前 <比值>（<分位>% 分位）」
            var cx = xOf(n - 1), cy = yOf(ratios[n - 1]);
            ctx.beginPath();
            ctx.arc(cx, cy, 4, 0, Math.PI * 2);
            ctx.fillStyle = "#e02020";
            ctx.fill();
            ctx.strokeStyle = "#ffffff";
            ctx.lineWidth = 1.2;
            ctx.stroke();
            var curTxt = "当前 " + fmtGvRatio(stats.current)
                + (stats.percentile == null ? "" : "（" + stats.percentile + "% 分位）");
            ctx.font = "12px sans-serif";
            ctx.fillStyle = "#e02020";
            var curW = ctx.measureText(curTxt).width;
            if (cx - 8 - curW >= padL) {
                ctx.textAlign = "right";
                ctx.fillText(curTxt, cx - 8, cy - 7);
            } else {
                ctx.textAlign = "left";
                ctx.fillText(curTxt, cx + 8, cy - 7);
            }
            ctx.textAlign = "left";

            // 日期轴：约 8 个等距标签，首左对齐 / 尾右对齐
            ctx.fillStyle = "#666666";
            ctx.font = "11px sans-serif";
            var nLabels = Math.min(8, dates.length);
            for (var k = 0; k < nLabels; k++) {
                var idx = nLabels === 1 ? 0 : Math.round(k * (dates.length - 1) / (nLabels - 1));
                var lx = xOf(idx);
                if (k === 0) { ctx.textAlign = "left"; lx = padL; }
                else if (k === nLabels - 1) { ctx.textAlign = "right"; lx = W - padR; }
                else { ctx.textAlign = "center"; }
                ctx.fillText(fmtGvAxisDate(dates[idx]), lx, padT + plotH + 17);
            }

            // 图例（底部居中）：蓝线 = 比值；橙虚线 = 历史极值参考线（阈值随口径）
            ctx.font = "12px sans-serif";
            var lg1 = growthName + "/中证红利";
            var lg2 = fmtGvThreshold(lowTh) + " / " + fmtGvThreshold(highTh) + " 历史极值参考线";
            var lgW1 = 26 + ctx.measureText(lg1).width;
            var lgW2 = 26 + ctx.measureText(lg2).width;
            var lgX = Math.max(padL, (W - (lgW1 + 18 + lgW2)) / 2);
            var lgY = H - 10;
            ctx.strokeStyle = "#2f7fd1";
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            ctx.moveTo(lgX, lgY);
            ctx.lineTo(lgX + 20, lgY);
            ctx.stroke();
            ctx.beginPath();
            ctx.arc(lgX + 10, lgY, 2.5, 0, Math.PI * 2);
            ctx.fillStyle = "#2f7fd1";
            ctx.fill();
            ctx.fillStyle = "#555555";
            ctx.textAlign = "left";
            ctx.fillText(lg1, lgX + 26, lgY + 4);
            var lgX2 = lgX + lgW1 + 18;
            ctx.strokeStyle = "#d97706";
            ctx.lineWidth = 1;
            ctx.setLineDash([5, 4]);
            ctx.beginPath();
            ctx.moveTo(lgX2, lgY);
            ctx.lineTo(lgX2 + 20, lgY);
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.fillStyle = "#555555";
            ctx.fillText(lg2, lgX2 + 26, lgY + 4);
            ctx.textAlign = "left";
        }


// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] EquityBondPanel —— 股债收益差面板（「股债收益差」按钮）
        // 数据源：沪深300（000300）滚动市盈率（PE-TTM）倒数 − 中国 10 年期国债
        // 收益率（App/AppEquityBond.py：PE 取中证指数公司官网 perf/index-perf
        // 的 peg 字段 = 滚动市盈率（PE-TTM）；10 年期国债取 eltdx 宏观指标
        // 5_CNTY 月度收盘），2012-09 起（中证官网 PE-TTM 连续覆盖起点）月频
        // （月末最后交易日），单位 %。频率定案依据见 AppEquityBond 模块 docstring
        // （172 个月观测分位更稳健）。画布 / 图例 / 口径注全部按响应里的
        // thresholds 与 stats 动态生成，不写死任何历史日期或数值；统计栏为
        // 当前收益差 / 历史分位 / 沪深300 PE(TTM) / 10年国债（后两项即公式两端，
        // 便于对账）。参考线 p20 / p80：≤p20 低位区（股相对债贵）、≥p80 高位区
        // （股相对债便宜），只作历史分位参考、非机械买卖信号。当前点红字自动
        // 避让两条参考线文字（防重叠重影）；图例只写「股债收益差」（口径已在
        // 标题栏，不重复括号）。方向标注：画布上方 #equity-bond-direction 写明
        // 「越高＝股票相对债券越便宜（买入）；越低＝越贵（卖出）」，#equity-bond-state
        // 按当前分位给状态（≥80 偏便宜·买入暖红 / ≤20 偏贵·卖出冷绿 / 其余中性）；
        // 区域底色按本土习惯红多绿空（高位便宜区淡红、低位偏贵区淡绿）。
        // 与其余五块浮层
        // 互斥（同一浮层位置）；按钮能否点由 syncDataBtnState() 按 av.panels
        // （股票日K）决定。取数失败时统计栏四格 / 方向状态 / 当前标题清回占位
        // 并显示报错空态（不残留上一轮旧值）。
// ══════════════════════════════════════════════════════════════════

        var _ebReqSeq = 0;

        function fmtEbPct(v) {
            if (v == null) return "--";
            var a = Number(v);
            if (!isFinite(a)) return "--";
            return a.toFixed(2) + "%";
        }

        function fmtEbNum(v) {
            if (v == null) return "--";
            var a = Number(v);
            if (!isFinite(a)) return "--";
            return a.toFixed(2);
        }

        function fmtEbThreshold(v) {
            // 阈值 / 轴刻度短格式：最多 2 位小数并去掉无意义尾零（5.97→"5.97"，8→"8"）
            if (!isFinite(Number(v))) return "--";
            return Number(v).toFixed(2).replace(/\.?0+$/, "");
        }

        function fmtEbAxisDate(d) {
            // 全站日期契约 %Y/%m/%d → 横轴口径 YY-MM-DD
            return d && d.length >= 10 ? d.slice(2).replace(/\//g, "-") : d;
        }

        function updateEquityBondSub(startMonth) {
            var el = document.getElementById("equity-bond-sub");
            if (!el) return;
            el.textContent = "沪深300 PE(TTM)倒数 − 10年国债 · 月频"
                + (startMonth ? "（" + startMonth + " 至今）" : "");
        }

        window.toggleEquityBondPanel = function() {
            var btn = document.getElementById("btn-equity-bond");
            if (btn && btn.disabled) return;   // 灰化态（期货页 / 非日K）不许开
            var panel = document.getElementById("equity-bond-panel");
            if (!panel) return;
            if (panel.classList.contains("show")) {
                closeEquityBondPanel();
            } else {
                // 六块浮层共用同一位置：打开这块先把其余五块关掉
                if (typeof closeAmoPanel === "function") closeAmoPanel();
                if (typeof closeMarginPanel === "function") closeMarginPanel();
                if (typeof closePepbPanel === "function") closePepbPanel();
                if (typeof closeEtfSharePanel === "function") closeEtfSharePanel();
                if (typeof closeGrowthValuePanel === "function") closeGrowthValuePanel();
                updateEquityBondSub("");
                panel.classList.add("show");
                loadEquityBondData();
            }
        };

        window.closeEquityBondPanel = function() {
            _ebReqSeq += 1;   // 关闭后在途响应作废
            var panel = document.getElementById("equity-bond-panel");
            if (panel) panel.classList.remove("show");
        };

        // 打开面板后点击面板之外区域 → 自动关闭面板
        document.addEventListener("mousedown", function(e) {
            var panel = document.getElementById("equity-bond-panel");
            if (!panel || !panel.classList.contains("show")) return;
            if (panel.contains(e.target)) return;
            var btn = document.getElementById("btn-equity-bond");
            if (btn && btn.contains(e.target)) return;
            closeEquityBondPanel();
        });

        function loadEquityBondData() {
            var seq = ++_ebReqSeq;
            fetch("/api/equity-bond/read")
                .then(function(resp) {
                    if (!resp.ok) return resp.json().then(function(e) {
                        throw new Error(e.detail || e.error || "查询失败");
                    });
                    return resp.json();
                })
                .then(function(data) {
                    if (seq !== _ebReqSeq) return;   // 已关闭 / 已发新请求：丢弃旧响应
                    var panel = document.getElementById("equity-bond-panel");
                    if (!panel || !panel.classList.contains("show")) return;
                    renderEquityBondChart(data);
                })
                .catch(function(err) {
                    if (seq !== _ebReqSeq) return;
                    var empty = document.getElementById("equity-bond-empty");
                    var note = document.getElementById("equity-bond-note");
                    var canvas = document.getElementById("equity-bond-chart");
                    // 失败时把上一轮的统计栏 / 方向状态 / 当前标题一并清回占位，
                    // 避免「旧数值 + 报错空态」并存（与首次打开的占位口径一致）
                    ["equity-bond-current", "equity-bond-percentile",
                     "equity-bond-pe", "equity-bond-yield"].forEach(function(id) {
                        var el = document.getElementById(id);
                        if (el) el.textContent = "--";
                    });
                    var stateEl = document.getElementById("equity-bond-state");
                    if (stateEl) {
                        stateEl.textContent = "当前分位 --";
                        stateEl.className = "eb-state";
                    }
                    var curLabel = document.getElementById("equity-bond-current-label");
                    if (curLabel) curLabel.title = "";
                    if (empty) {
                        empty.style.display = "block";
                        empty.textContent = "加载失败: " + err.message;
                    }
                    if (note) {
                        note.style.display = "none";
                        note.textContent = "";
                    }
                    if (canvas) {
                        var c2 = canvas.getContext("2d");
                        c2.clearRect(0, 0, canvas.width, canvas.height);
                    }
                });
        }

        function renderEquityBondChart(data) {
            var canvas = document.getElementById("equity-bond-chart");
            var empty = document.getElementById("equity-bond-empty");
            var note = document.getElementById("equity-bond-note");
            if (!canvas) return;
            var ctx = canvas.getContext("2d");
            ctx.clearRect(0, 0, canvas.width, canvas.height);

            var dates = data.dates || [];
            var erps = data.erp || [];
            var stats = data.stats || {};
            var th = data.thresholds || {};
            var lowTh = Number(th.low);
            var highTh = Number(th.high);
            var startMonth = dates.length ? String(dates[0]).slice(0, 7).replace("/", "-") : "";
            updateEquityBondSub(startMonth);
            var pctLabel = document.getElementById("equity-bond-percentile-label");
            if (pctLabel && startMonth) {
                pctLabel.title = "当前收益差在 " + startMonth + " 至今月度样本中的分位";
            }
            var curLabel = document.getElementById("equity-bond-current-label");
            if (curLabel && stats.current_date) {
                curLabel.title = "当前收益差（"
                    + String(stats.current_date).replace(/\//g, "-") + " 收盘口径）";
            }

            var curEl = document.getElementById("equity-bond-current");
            if (curEl) curEl.textContent = fmtEbPct(stats.current);
            var pctEl = document.getElementById("equity-bond-percentile");
            if (pctEl) pctEl.textContent = stats.percentile == null ? "--" : stats.percentile + "%";
            var peEl = document.getElementById("equity-bond-pe");
            if (peEl) peEl.textContent = fmtEbNum(stats.current_pe);
            var yldEl = document.getElementById("equity-bond-yield");
            if (yldEl) yldEl.textContent = fmtEbPct(stats.current_yield);

            // 方向状态：按当前分位落到「偏便宜（买入）/ 偏贵（卖出）/ 中性区间」，
            // 省去读者对「高位＝便宜」换算；分位缺失时回到占位文案。
            var stateEl = document.getElementById("equity-bond-state");
            if (stateEl) {
                if (stats.percentile == null || !isFinite(Number(stats.percentile))) {
                    stateEl.textContent = "当前分位 --";
                    stateEl.className = "eb-state";
                } else {
                    var pv = Number(stats.percentile);
                    if (pv >= 80) {
                        stateEl.textContent = "当前 " + pv + "% 分位 · 偏便宜（买入）";
                        stateEl.className = "eb-state cheap";
                    } else if (pv <= 20) {
                        stateEl.textContent = "当前 " + pv + "% 分位 · 偏贵（卖出）";
                        stateEl.className = "eb-state rich";
                    } else {
                        stateEl.textContent = "当前 " + pv + "% 分位 · 中性区间";
                        stateEl.className = "eb-state";
                    }
                }
            }

            // 口径注：中位 / 极值区间 / p20·p80 两侧占比 + 非机械信号提示
            if (note) {
                if (isFinite(lowTh) && isFinite(highTh)
                        && stats.below_low_pct != null && stats.above_high_pct != null
                        && stats.median != null && stats.min != null && stats.max != null) {
                    var ebDay = function(v) {
                        return v ? String(v).replace(/\//g, "-") : "";
                    };
                    var rangeTxt = fmtEbPct(stats.min)
                        + (stats.min_date ? "（" + ebDay(stats.min_date) + "）" : "")
                        + " ~ " + fmtEbPct(stats.max)
                        + (stats.max_date ? "（" + ebDay(stats.max_date) + "）" : "");
                    note.style.display = "block";
                    note.textContent = "历史口径（" + (startMonth ? startMonth + " 至今，月频" : "月频")
                        + "）：中位 " + fmtEbPct(stats.median)
                        + "，区间 " + rangeTxt
                        + "；" + fmtEbPct(lowTh) + " 以下占 " + Number(stats.below_low_pct).toFixed(1)
                        + "%、" + fmtEbPct(highTh) + " 以上占 " + Number(stats.above_high_pct).toFixed(1)
                        + "%。数据源：沪深300 PE-TTM 取中证指数公司官网滚动市盈率"
                        + "（peg 字段，每月最后交易日），10 年国债取 eltdx 宏观指标"
                        + " 5_CNTY 月度收盘。两条线只作历史分位参考，"
                        + "不是机械买卖信号：收益差高只说明股票相对债券便宜，盈利下修时"
                        + "仍可继续走高。";
                } else {
                    note.style.display = "none";
                    note.textContent = "";
                }
            }

            if (!dates.length || !erps.length) {
                if (empty) {
                    empty.style.display = "block";
                    empty.textContent = "暂无股债收益差数据";
                }
                return;
            }
            if (empty) { empty.style.display = "none"; empty.textContent = ""; }

            var W = canvas.width, H = canvas.height;
            var padL = 46, padR = 18, padT = 26, padB = 46;
            var plotW = W - padL - padR;
            var plotH = H - padT - padB;
            var n = dates.length;
            var minE = Infinity, maxE = -Infinity;
            for (var vi = 0; vi < n; vi++) {
                var ev = Number(erps[vi]);
                if (!isFinite(ev)) continue;
                if (ev < minE) minE = ev;
                if (ev > maxE) maxE = ev;
            }
            if (!isFinite(minE) || !isFinite(maxE)) {
                if (empty) { empty.style.display = "block"; empty.textContent = "暂无股债收益差数据"; }
                return;
            }
            var lo = Math.min(minE, isFinite(lowTh) ? lowTh : minE);
            var hi = Math.max(maxE, isFinite(highTh) ? highTh : maxE);
            var span = hi - lo;
            var step = span <= 2 ? 0.5 : (span <= 6 ? 1 : (span <= 12 ? 2 : 5));
            var yMin = Math.floor((lo - step * 0.25) / step) * step;
            var yMax = Math.ceil((hi + step * 0.25) / step) * step;
            if (yMax - yMin < step * 2) yMax = yMin + step * 2;
            var nTicks = Math.round((yMax - yMin) / step);

            function xOf(i) { return padL + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW); }
            function yOf(v) { return padT + (1 - (v - yMin) / (yMax - yMin)) * plotH; }

            ctx.fillStyle = "#ffffff";
            ctx.fillRect(0, 0, W, H);

            // 高位区（≥ highTh，股相对债便宜·买入）淡红底 / 低位区（≤ lowTh，股相对债贵·卖出）淡绿底
            // （本土习惯红多绿空：越红＝越偏买入区，越绿＝越偏卖出区）
            if (isFinite(highTh)) {
                ctx.fillStyle = "rgba(224, 32, 32, 0.06)";
                ctx.fillRect(padL, padT, plotW, Math.max(0, yOf(highTh) - padT));
            }
            if (isFinite(lowTh)) {
                ctx.fillStyle = "rgba(27, 127, 75, 0.07)";
                ctx.fillRect(padL, yOf(lowTh), plotW, Math.max(0, padT + plotH - yOf(lowTh)));
            }

            // 横向网格 + 左侧纵轴（单位 %）
            ctx.font = "11px sans-serif";
            for (var g = 0; g <= nTicks; g++) {
                var val = yMin + g * step;
                var gy = yOf(val);
                ctx.strokeStyle = "#d9d9d9";
                ctx.lineWidth = 1;
                ctx.setLineDash([2, 3]);
                ctx.beginPath();
                ctx.moveTo(padL, gy);
                ctx.lineTo(W - padR, gy);
                ctx.stroke();
                ctx.setLineDash([]);
                ctx.fillStyle = "#666666";
                ctx.textAlign = "right";
                ctx.fillText(fmtEbThreshold(val) + "%", padL - 6, gy + 4);
                ctx.fillStyle = "#999999";
                ctx.fillRect(padL - 3, gy - 2, 4, 4);
            }
            ctx.fillStyle = "#666666";
            ctx.textAlign = "left";
            ctx.fillText("收益差 %", 4, padT - 10);

            // 历史分位参考线（p20 低位 / p80 高位，数值随响应 thresholds 给出）
            // 记录两条参考线文字的占位框：当前点标注要避让，防止红字叠在橙字上出重影。
            var thLabelRects = [];
            if (isFinite(lowTh)) {
                var ly2 = yOf(lowTh);
                ctx.strokeStyle = "#d97706";
                ctx.lineWidth = 1;
                ctx.setLineDash([5, 4]);
                ctx.beginPath();
                ctx.moveTo(padL, ly2);
                ctx.lineTo(W - padR, ly2);
                ctx.stroke();
                ctx.setLineDash([]);
                ctx.fillStyle = "#b45309";
                ctx.font = "10px sans-serif";
                ctx.textAlign = "right";
                var lowTxt = fmtEbThreshold(lowTh) + "% p20 低位线（股相对债贵 · 卖出）";
                ctx.fillText(lowTxt, W - padR - 2, ly2 - 4);
                thLabelRects.push({x1: W - padR - 2 - ctx.measureText(lowTxt).width,
                                   x2: W - padR - 2, y1: ly2 - 16, y2: ly2 - 1});
                ctx.textAlign = "left";
            }
            if (isFinite(highTh)) {
                var hy2 = yOf(highTh);
                ctx.strokeStyle = "#d97706";
                ctx.lineWidth = 1;
                ctx.setLineDash([5, 4]);
                ctx.beginPath();
                ctx.moveTo(padL, hy2);
                ctx.lineTo(W - padR, hy2);
                ctx.stroke();
                ctx.setLineDash([]);
                ctx.fillStyle = "#b45309";
                ctx.font = "10px sans-serif";
                ctx.textAlign = "right";
                var highTxt = fmtEbThreshold(highTh) + "% p80 高位线（股相对债便宜 · 买入）";
                ctx.fillText(highTxt, W - padR - 2, hy2 - 4);
                thLabelRects.push({x1: W - padR - 2 - ctx.measureText(highTxt).width,
                                   x2: W - padR - 2, y1: hy2 - 16, y2: hy2 - 1});
                ctx.textAlign = "left";
            }

            // 面积 + 折线（蓝，同 ETF份额 / 成长价值面板版式）
            var pts = [];
            for (var i = 0; i < n; i++) {
                var v = Number(erps[i]);
                if (!isFinite(v)) continue;
                pts.push([xOf(i), yOf(v)]);
            }
            if (pts.length) {
                ctx.beginPath();
                ctx.moveTo(pts[0][0], padT + plotH);
                for (var a = 0; a < pts.length; a++) ctx.lineTo(pts[a][0], pts[a][1]);
                ctx.lineTo(pts[pts.length - 1][0], padT + plotH);
                ctx.closePath();
                var grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
                grad.addColorStop(0, "rgba(120, 170, 225, 0.55)");
                grad.addColorStop(1, "rgba(190, 215, 240, 0.35)");
                ctx.fillStyle = grad;
                ctx.fill();
                ctx.beginPath();
                ctx.moveTo(pts[0][0], pts[0][1]);
                for (var b = 1; b < pts.length; b++) ctx.lineTo(pts[b][0], pts[b][1]);
                ctx.strokeStyle = "#2f7fd1";
                ctx.lineWidth = 1.5;
                ctx.stroke();
            }

            // 全样本最低 / 最高点小圆点（不抢当前点）
            var minIdx = 0, maxIdx = 0;
            for (var p = 1; p < n; p++) {
                if (Number(erps[p]) < Number(erps[minIdx])) minIdx = p;
                if (Number(erps[p]) > Number(erps[maxIdx])) maxIdx = p;
            }
            ctx.fillStyle = "#8892b0";
            ctx.beginPath();
            ctx.arc(xOf(minIdx), yOf(erps[minIdx]), 2.5, 0, Math.PI * 2);
            ctx.fill();
            ctx.beginPath();
            ctx.arc(xOf(maxIdx), yOf(erps[maxIdx]), 2.5, 0, Math.PI * 2);
            ctx.fill();

            // 当前点（最右）+ 标签「当前 <收益差>（<分位>% 分位）」
            var cx = xOf(n - 1), cy = yOf(erps[n - 1]);
            ctx.beginPath();
            ctx.arc(cx, cy, 4, 0, Math.PI * 2);
            ctx.fillStyle = "#e02020";
            ctx.fill();
            ctx.strokeStyle = "#ffffff";
            ctx.lineWidth = 1.2;
            ctx.stroke();
            var curTxt = "当前 " + fmtEbPct(stats.current)
                + (stats.percentile == null ? "" : "（" + stats.percentile + "% 分位）");
            ctx.font = "12px sans-serif";
            ctx.fillStyle = "#e02020";
            var curW = ctx.measureText(curTxt).width;
            var curOnLeft = (cx - 8 - curW >= padL);
            var curX = curOnLeft ? cx - 8 : cx + 8;
            var curX1 = curOnLeft ? curX - curW : curX;
            var curX2 = curX1 + curW;
            var ebLabelHits = function(y) {
                var r = {x1: curX1 - 2, x2: curX2 + 2, y1: y - 12, y2: y + 3};
                // 不出画布上沿、不压到下方日期轴
                if (r.y1 < 2 || r.y2 > padT + plotH + 2) return true;
                for (var t = 0; t < thLabelRects.length; t++) {
                    var q = thLabelRects[t];
                    if (r.x1 < q.x2 && r.x2 > q.x1 && r.y1 < q.y2 && r.y2 > q.y1) return true;
                }
                return false;
            };
            // 优先点上方；若与参考线文字（橙字）重叠则依次换到点下方 / 更上方 / 更下方
            var ebCands = [cy - 7, cy + 17, cy - 25, cy + 35];
            var curY = ebCands[0], curClear = false;
            for (var cc = 0; cc < ebCands.length; cc++) {
                if (!ebLabelHits(ebCands[cc])) { curY = ebCands[cc]; curClear = true; break; }
            }
            if (!curClear) {
                // 候选位全冲突（极端夹击）：垫白底，至少保证红字可读
                ctx.fillStyle = "rgba(255, 255, 255, 0.92)";
                ctx.fillRect(curX1 - 3, curY - 12, curW + 6, 16);
                ctx.fillStyle = "#e02020";
            }
            ctx.textAlign = curOnLeft ? "right" : "left";
            ctx.fillText(curTxt, curX, curY);
            ctx.textAlign = "left";

            // 日期轴：约 8 个等距标签，首左对齐 / 尾右对齐
            ctx.fillStyle = "#666666";
            ctx.font = "11px sans-serif";
            var nLabels = Math.min(8, dates.length);
            for (var k = 0; k < nLabels; k++) {
                var idx = nLabels === 1 ? 0 : Math.round(k * (dates.length - 1) / (nLabels - 1));
                var lx = xOf(idx);
                if (k === 0) { ctx.textAlign = "left"; lx = padL; }
                else if (k === nLabels - 1) { ctx.textAlign = "right"; lx = W - padR; }
                else { ctx.textAlign = "center"; }
                ctx.fillText(fmtEbAxisDate(dates[idx]), lx, padT + plotH + 17);
            }

            // 图例（底部居中）：蓝线 = 股债收益差（口径已写在标题栏，图例不再重复括号）；
            // 橙虚线 = p20 / p80 分位参考线
            ctx.font = "12px sans-serif";
            var lg1 = "股债收益差";
            var lg2 = fmtEbThreshold(lowTh) + " / " + fmtEbThreshold(highTh)
                + " 分位参考线（p20 / p80）";
            var lgW1 = 26 + ctx.measureText(lg1).width;
            var lgW2 = 26 + ctx.measureText(lg2).width;
            var lgX = Math.max(padL, (W - (lgW1 + 18 + lgW2)) / 2);
            var lgY = H - 10;
            ctx.strokeStyle = "#2f7fd1";
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            ctx.moveTo(lgX, lgY);
            ctx.lineTo(lgX + 20, lgY);
            ctx.stroke();
            ctx.beginPath();
            ctx.arc(lgX + 10, lgY, 2.5, 0, Math.PI * 2);
            ctx.fillStyle = "#2f7fd1";
            ctx.fill();
            ctx.fillStyle = "#555555";
            ctx.textAlign = "left";
            ctx.fillText(lg1, lgX + 26, lgY + 4);
            var lgX2 = lgX + lgW1 + 18;
            ctx.strokeStyle = "#d97706";
            ctx.lineWidth = 1;
            ctx.setLineDash([5, 4]);
            ctx.beginPath();
            ctx.moveTo(lgX2, lgY);
            ctx.lineTo(lgX2 + 20, lgY);
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.fillStyle = "#555555";
            ctx.fillText(lg2, lgX2 + 26, lgY + 4);
            ctx.textAlign = "left";
        }


// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] EtfSharePanel —— ETF份额面板（右上角「ETF份额」按钮）
        // 数据源：上交所每日披露的 ETF 基金份额（akshare fund_etf_scale_sse）+
        // 深交所「基金规模」历史接口（1 开头代码）；后端 App/AppETFShare.py
        // 分别按交易日 / 日期窗口回补并落本地日频缓存。标题栏是五个宽基指数的
        // 单选（300 / 500 / 1000 / 创业板 / 科创50，原生 radio 同「扫描周期」
        // 样式），选中指数后正文页签列出该指数下的 ETF（ETF_SHARE_GROUPS 一份
        // 清单同时驱动单选与页签）；切指数默认选该组第一只，切基金只改
        // _etfShareCode 并带 code 重取，默认 300 → 510300。选中的指数 / ETF
        // 写 localStorage（etf_share_index / etf_share_code），下次打开面板
        // 恢复上次选择。版式照 Wind
        // 「区间基金流通份额变动趋势」：白底、蓝色折线 + 浅蓝面积、左右纵轴
        // 「百万份」、底部日期轴与图例、峰值标注。
        // 与两融余额 / 盘后量能 / PE-BAND 互斥（同一浮层位置）；按钮能否点由
        // syncDataBtnState() 按 av.panels（股票日K）决定。
        // 首次全量回补约 2~3 分钟（上交所逐日并发；深交所分窗并发约 1 分钟）：
        // 后端立即返回已缓存部分 + building/progress，本面板轮询直到补齐
        // （building=false 且 pending=0 才停）。
// ══════════════════════════════════════════════════════════════════

        var _etfShareTimer = null;
        // 标的分组 SSOT：五个指数 → 该指数下的 ETF（code / 页签文案 / 悬停全称）。
        // 后端 AppETFShare 接受任意 5/1 开头 ETF 代码；这里只决定面板给出哪些选项。
        var ETF_SHARE_GROUPS = [
            { key: "300", label: "300", funds: [
                { code: "510300", label: "510300 华泰柏瑞", title: "华泰柏瑞沪深300ETF（510300）" },
                { code: "510330", label: "510330 华夏", title: "华夏沪深300ETF（510330）" },
                { code: "510310", label: "510310 易方达", title: "易方达沪深300ETF（510310）" },
                { code: "159919", label: "159919 嘉实", title: "嘉实沪深300ETF（159919）" }
            ] },
            { key: "500", label: "500", funds: [
                { code: "510500", label: "510500 南方", title: "南方中证500ETF（510500）" },
                { code: "512500", label: "512500 华夏", title: "华夏中证500ETF（512500）" },
                { code: "159922", label: "159922 嘉实", title: "嘉实中证500ETF（159922）" }
            ] },
            { key: "1000", label: "1000", funds: [
                { code: "512100", label: "512100 南方", title: "南方中证1000ETF（512100）" },
                { code: "560010", label: "560010 广发", title: "广发中证1000ETF（560010）" },
                { code: "159845", label: "159845 华夏", title: "华夏中证1000ETF（159845）" },
                { code: "159629", label: "159629 富国", title: "富国中证1000ETF（159629）" }
            ] },
            { key: "cyb", label: "创业板", funds: [
                { code: "159915", label: "159915 易方达", title: "易方达创业板ETF（159915）" },
                { code: "159952", label: "159952 广发", title: "广发创业板ETF（159952）" }
            ] },
            { key: "kc50", label: "科创50", funds: [
                { code: "588000", label: "588000 华夏", title: "华夏上证科创板50ETF（588000）" },
                { code: "588080", label: "588080 易方达", title: "易方达上证科创板50ETF（588080）" }
            ] }
        ];
        // 当前选中的指数分组与 ETF；默认 300 → 510300（沪深300）
        var _etfShareIndex = "300";
        var _etfShareCode = "510300";

        function etfShareGroupByKey(key) {
            for (var i = 0; i < ETF_SHARE_GROUPS.length; i++) {
                if (ETF_SHARE_GROUPS[i].key === key) return ETF_SHARE_GROUPS[i];
            }
            return null;
        }

        function etfShareGroupOfFund(code) {
            for (var i = 0; i < ETF_SHARE_GROUPS.length; i++) {
                var g = ETF_SHARE_GROUPS[i];
                for (var j = 0; j < g.funds.length; j++) {
                    if (g.funds[j].code === code) return g;
                }
            }
            return null;
        }

        // 选中的指数分组 / ETF 持久化到 localStorage（同 scan_mode 范式），
        // 下次打开面板恢复上次选择；脏值 / 已下线的分组回落默认 300 → 510300。
        var ETF_SHARE_STORE_INDEX = "etf_share_index";
        var ETF_SHARE_STORE_CODE = "etf_share_code";

        function saveEtfShareSelection() {
            try {
                localStorage.setItem(ETF_SHARE_STORE_INDEX, _etfShareIndex);
                localStorage.setItem(ETF_SHARE_STORE_CODE, _etfShareCode);
            } catch (e) {}
        }

        function restoreEtfShareSelection() {
            try {
                var g = etfShareGroupByKey(localStorage.getItem(ETF_SHARE_STORE_INDEX));
                if (!g) return;
                var savedCode = localStorage.getItem(ETF_SHARE_STORE_CODE);
                var hit = false;
                for (var i = 0; i < g.funds.length; i++) {
                    if (g.funds[i].code === savedCode) { hit = true; break; }
                }
                _etfShareIndex = g.key;
                _etfShareCode = hit ? savedCode : g.funds[0].code;
            } catch (e) {}
        }

        // 指数单选 / ETF 页签的交互走容器事件委托（不挂 window 内联桥）：
        //   · #etf-share-indices 的 change（input[name=etf-share-index]）→ 切指数
        //   · #etf-share-tabs 的 click（最近的 button[data-code]）→ 切基金
        var _etfShareNavBound = false;

        function bindEtfShareNav() {
            if (_etfShareNavBound) return;
            var idxEl = document.getElementById("etf-share-indices");
            var tabsEl = document.getElementById("etf-share-tabs");
            if (!idxEl || !tabsEl) return;
            idxEl.addEventListener("change", function(e) {
                var t = e.target;
                if (t && t.name === "etf-share-index") switchEtfShareIndex(t.value);
            });
            tabsEl.addEventListener("click", function(e) {
                var t = e.target;
                while (t && t !== tabsEl
                       && !(t.getAttribute && t.getAttribute("data-code"))) {
                    t = t.parentNode;
                }
                if (t && t !== tabsEl && t.getAttribute) {
                    switchEtfShareFund(t.getAttribute("data-code"));
                }
            });
            _etfShareNavBound = true;
        }

        // 渲染标题栏指数单选（原生 radio，同扫描周期样式）+ 正文该指数的 ETF 页签。
        function renderEtfShareNav() {
            bindEtfShareNav();
            var idxEl = document.getElementById("etf-share-indices");
            if (idxEl) {
                var rh = "";
                for (var i = 0; i < ETF_SHARE_GROUPS.length; i++) {
                    var g = ETF_SHARE_GROUPS[i];
                    var on = g.key === _etfShareIndex;
                    rh += '<label class="etf-radio' + (on ? " active" : "") + '">'
                        + '<input type="radio" name="etf-share-index" value="' + g.key + '"'
                        + (on ? " checked" : "") + '>'
                        + '<span>' + g.label + '</span></label>';
                }
                idxEl.innerHTML = rh;
            }
            renderEtfShareTabs();
        }

        function renderEtfShareTabs() {
            var tabsEl = document.getElementById("etf-share-tabs");
            if (!tabsEl) return;
            var g = etfShareGroupByKey(_etfShareIndex);
            if (!g) { tabsEl.innerHTML = ""; return; }
            var h = "";
            for (var i = 0; i < g.funds.length; i++) {
                var f = g.funds[i];
                h += '<button class="etf-tab' + (f.code === _etfShareCode ? " active" : "") + '"'
                    + ' data-code="' + f.code + '"'
                    + ' title="' + f.title + '">' + f.label + '</button>';
            }
            tabsEl.innerHTML = h;
        }

        function switchEtfShareIndex(key) {
            var g = etfShareGroupByKey(key);
            if (!g || !g.funds.length) return;
            _etfShareIndex = g.key;
            // 切指数默认选中该组第一只；旧基金的在途响应由 loadEtfShareData 丢弃
            _etfShareCode = g.funds[0].code;
            saveEtfShareSelection();
            renderEtfShareNav();
            var panel = document.getElementById("etf-share-panel");
            if (panel && panel.classList.contains("show")) loadEtfShareData();
        }

        function switchEtfShareFund(code) {
            if (!code) return;
            _etfShareCode = code;
            var g = etfShareGroupOfFund(code);
            if (g && g.key !== _etfShareIndex) {
                // 跨组的安全兜底：同时把指数单选切过去并重建页签
                _etfShareIndex = g.key;
                renderEtfShareNav();
            } else {
                renderEtfShareTabs();   // 同组只重建页签（高亮当前 ETF）
            }
            saveEtfShareSelection();
            var panel = document.getElementById("etf-share-panel");
            if (panel && panel.classList.contains("show")) loadEtfShareData();
        }

        window.toggleEtfSharePanel = function() {
            var btn = document.getElementById("btn-etf-share");
            if (btn && btn.disabled) return;   // 灰化态（期货页 / 非日K）不许开
            var panel = document.getElementById("etf-share-panel");
            if (!panel) return;
            if (panel.classList.contains("show")) {
                closeEtfSharePanel();
            } else {
                // 与其余五块浮层互斥（同一浮层位置）
                if (typeof closeAmoPanel === "function") closeAmoPanel();
                if (typeof closeMarginPanel === "function") closeMarginPanel();
                if (typeof closePepbPanel === "function") closePepbPanel();
                if (typeof closeGrowthValuePanel === "function") closeGrowthValuePanel();
                if (typeof closeEquityBondPanel === "function") closeEquityBondPanel();
                // 恢复上次选中的指数 / ETF（无记录或脏值保持默认），再就位单选与页签
                restoreEtfShareSelection();
                renderEtfShareNav();
                panel.classList.add("show");
                loadEtfShareData();
            }
        };

        window.closeEtfSharePanel = function() {
            if (_etfShareTimer) { clearTimeout(_etfShareTimer); _etfShareTimer = null; }
            var panel = document.getElementById("etf-share-panel");
            if (panel) panel.classList.remove("show");
        };

        // 打开面板后点击面板之外区域 → 自动关闭面板并停止轮询
        document.addEventListener("mousedown", function(e) {
            var panel = document.getElementById("etf-share-panel");
            if (!panel || !panel.classList.contains("show")) return;
            // 点击面板内部 或「ETF份额」按钮本身（避免与按钮 toggle 抢）→ 不关闭
            if (panel.contains(e.target)) return;
            var btn = document.getElementById("btn-etf-share");
            if (btn && btn.contains(e.target)) return;
            closeEtfSharePanel();
        });

        function loadEtfShareData() {
            if (_etfShareTimer) { clearTimeout(_etfShareTimer); _etfShareTimer = null; }
            var reqCode = _etfShareCode;   // 记下发请求时选中的基金，防切换后旧响应覆盖新面板
            fetch("/api/etf-share/read?code=" + encodeURIComponent(reqCode))
                .then(function(resp) {
                    if (!resp.ok) return resp.json().then(function(e) { throw new Error(e.detail || e.error || "查询失败"); });
                    return resp.json();
                })
                .then(function(data) {
                    if (reqCode !== _etfShareCode) return;   // 已切到别的基金：丢弃旧响应
                    renderEtfShareChart(data);
                    var panel = document.getElementById("etf-share-panel");
                    if (!panel || !panel.classList.contains("show")) return;
                    // 后台回补中每 2s 刷新一次（曲线逐步延长）；仅剩失败待重试
                    // （pending>0）时放缓到 6s，等后端冷却后自动补上；数据已齐
                    // 仍保留 60s 慢轮询：当日盘后披露 / 尾部刷新要它自动补进
                    // 当前打开的面板（关闭面板、切图或按钮灰化即 clearTimeout）。
                    if (data.building) {
                        _etfShareTimer = setTimeout(loadEtfShareData, 2000);
                    } else if (data.pending > 0) {
                        _etfShareTimer = setTimeout(loadEtfShareData, 6000);
                    } else {
                        _etfShareTimer = setTimeout(loadEtfShareData, 60000);
                    }
                })
                .catch(function(err) {
                    if (reqCode !== _etfShareCode) return;
                    var empty = document.getElementById("etf-share-empty");
                    var canvas = document.getElementById("etf-share-chart");
                    var status = document.getElementById("etf-share-status");
                    if (empty) { empty.style.display = "block"; empty.textContent = "加载失败: " + err.message; }
                    if (status) status.style.display = "none";
                    if (canvas) { var ctx = canvas.getContext("2d"); ctx.clearRect(0, 0, canvas.width, canvas.height); }
                });
        }

        function fmtEtfYi(v) {
            // 份额友好显示：后端单位为「亿份」
            if (v == null) return "--";
            var a = Number(v);
            if (!isFinite(a)) return "--";
            return a.toFixed(2) + " 亿份";
        }

        function fmtEtfMillions(v) {
            // 纵轴单位「百万份」：1 亿份 = 100 百万份，千分位整数（Wind 刻度口径）
            var n = Math.round(Number(v) * 100);
            return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
        }

        function fmtEtfAxisDate(d) {
            // 全站日期契约 %Y/%m/%d → Wind 横轴口径 YY-MM-DD
            return d && d.length >= 10 ? d.slice(2).replace(/\//g, "-") : d;
        }

        function renderEtfShareChart(data) {
            var canvas = document.getElementById("etf-share-chart");
            var empty = document.getElementById("etf-share-empty");
            var status = document.getElementById("etf-share-status");
            if (!canvas) return;
            var ctx = canvas.getContext("2d");
            ctx.clearRect(0, 0, canvas.width, canvas.height);

            var dates = data.dates || [];
            var shares = data.shares || [];
            var stats = data.stats || {};
            var building = !!data.building;
            var pr = data.progress || {};

            // 统计栏（与两融余额同版式：峰值 / 当前 / 缩至峰值）
            document.getElementById("etf-share-current").textContent = fmtEtfYi(stats.current);
            document.getElementById("etf-share-peak").textContent = fmtEtfYi(stats.peak);
            var shrinkEl = document.getElementById("etf-share-shrink");
            if (stats.peak_ratio != null) {
                shrinkEl.textContent = stats.peak_ratio + "%";
                shrinkEl.classList.add("shrink");
                shrinkEl.classList.toggle("warn", stats.peak_ratio <= 50);
            } else {
                shrinkEl.textContent = "--";
                shrinkEl.classList.remove("shrink", "warn");
            }

            // 状态行：后台回补进度 / 补齐失败待重试
            if (status) {
                if (building) {
                    status.style.display = "block";
                    status.textContent = "正在回补历史日频份额 " + (pr.done || 0) + " / " + (pr.total || 0)
                        + "（首次约 2~3 分钟，曲线随回补逐步延长）";
                } else if (data.pending > 0) {
                    status.style.display = "block";
                    // 缺失原因随接口返回（last_error）：区分网络 / 上游失败与服务器问题
                    var why = data.last_error ? String(data.last_error) : "";
                    if (why.length > 90) why = why.slice(0, 90) + "…";
                    status.textContent = "仍有 " + data.pending + " 个工作日未补齐，稍后自动重试"
                        + (why ? "（最近失败：" + why + "）" : "");
                } else {
                    status.style.display = "none";
                    status.textContent = "";
                }
            }

            if (!dates.length) {
                if (empty) {
                    empty.style.display = "block";
                    empty.textContent = building
                        ? "正在回补近 5 年日频流通份额 …（"
                          + (pr.done || 0) + " / " + (pr.total || 0) + "）"
                        : "暂无 ETF 份额数据";
                }
                return;
            }
            if (empty) { empty.style.display = "none"; empty.textContent = ""; }

            var W = canvas.width, H = canvas.height;
            var padL = 62, padR = 62, padT = 30, padB = 46;
            var plotW = W - padL - padR;
            var plotH = H - padT - padB;

            // 纵轴从 0 起（Wind 同款），步长取 1 / 2 / 2.5 / 5 × 10^k，约 5~6 格
            // （按 6 格取步长：1010.81 亿份 → 顶格 120,000 百万份 / 步长 20,000，
            //   与 Wind 截图的 0~120,000 刻度一致）
            var maxS = Math.max.apply(null, shares);
            var top = maxS * 1.05;
            if (!(top > 0)) top = 1;
            var rough = top / 6;
            var mag = Math.pow(10, Math.floor(Math.log(rough) / Math.LN10));
            var norm = rough / mag;
            var step = (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10) * mag;
            var yMax = Math.ceil(top / step) * step;
            var nTicks = Math.round(yMax / step);
            if (!(nTicks >= 1)) { nTicks = 5; yMax = step * 5; }

            function xOf(i) { return padL + (dates.length === 1 ? plotW / 2 : (i / (dates.length - 1)) * plotW); }
            function yOf(v) { return padT + (1 - v / yMax) * plotH; }

            // 画布底色（白，与面板同色）
            ctx.fillStyle = "#ffffff";
            ctx.fillRect(0, 0, W, H);

            // 网格线（浅灰虚线 + 左右小刻度方块）+ 左右两侧「百万份」刻度
            ctx.font = "11px sans-serif";
            for (var g = 0; g <= nTicks; g++) {
                var val = g * step;
                var gy = padT + (1 - val / yMax) * plotH;
                ctx.strokeStyle = "#d9d9d9";
                ctx.lineWidth = 1;
                ctx.setLineDash([2, 3]);
                ctx.beginPath();
                ctx.moveTo(padL, gy);
                ctx.lineTo(W - padR, gy);
                ctx.stroke();
                ctx.setLineDash([]);
                ctx.fillStyle = "#666666";
                ctx.textAlign = "right";
                ctx.fillText(fmtEtfMillions(val), padL - 8, gy + 4);
                ctx.textAlign = "left";
                ctx.fillText(fmtEtfMillions(val), W - padR + 8, gy + 4);
                ctx.fillStyle = "#999999";
                ctx.fillRect(padL - 3, gy - 2, 4, 4);
                ctx.fillRect(W - padR - 1, gy - 2, 4, 4);
            }
            ctx.fillStyle = "#666666";
            ctx.textAlign = "left";
            ctx.fillText("百万份", padL - 34, padT - 12);
            ctx.textAlign = "right";
            ctx.fillText("百万份", W - padR + 34, padT - 12);

            // 面积填充（浅蓝渐变）
            ctx.beginPath();
            ctx.moveTo(xOf(0), yOf(shares[0]));
            for (var i = 1; i < shares.length; i++) ctx.lineTo(xOf(i), yOf(shares[i]));
            ctx.lineTo(xOf(shares.length - 1), padT + plotH);
            ctx.lineTo(xOf(0), padT + plotH);
            ctx.closePath();
            var grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
            grad.addColorStop(0, "rgba(120, 170, 225, 0.55)");
            grad.addColorStop(1, "rgba(190, 215, 240, 0.35)");
            ctx.fillStyle = grad;
            ctx.fill();

            // 曲线（蓝）
            ctx.beginPath();
            ctx.moveTo(xOf(0), yOf(shares[0]));
            for (var j = 1; j < shares.length; j++) ctx.lineTo(xOf(j), yOf(shares[j]));
            ctx.strokeStyle = "#2f7fd1";
            ctx.lineWidth = 1.5;
            ctx.stroke();

            // 峰值标记（红色圆点 + 数值，与两融余额面板同款口径）：点在峰值日期上，
            // 文字默认在点右侧，贴右边界时翻到左侧，避免被画布裁掉
            var peakIdx = 0;
            for (var p = 1; p < shares.length; p++) {
                if (shares[p] > shares[peakIdx]) peakIdx = p;
            }
            var px = xOf(peakIdx), py = yOf(shares[peakIdx]);
            ctx.beginPath();
            ctx.arc(px, py, 4, 0, Math.PI * 2);
            ctx.fillStyle = "#e02020";
            ctx.fill();
            ctx.strokeStyle = "#ffffff";
            ctx.lineWidth = 1.2;
            ctx.stroke();
            var peakTxt = "峰值 " + fmtEtfYi(shares[peakIdx]);
            ctx.font = "12px sans-serif";
            ctx.fillStyle = "#e02020";
            var peakW = ctx.measureText(peakTxt).width;
            if (px + 8 + peakW <= W - padR - 4) {
                ctx.textAlign = "left";
                ctx.fillText(peakTxt, px + 8, py - 6);
            } else {
                ctx.textAlign = "right";
                ctx.fillText(peakTxt, px - 8, py - 6);
            }
            ctx.textAlign = "left";

            // 日期轴：约 8 个等距标签，首左对齐 / 尾右对齐避免被画布裁掉
            ctx.fillStyle = "#666666";
            ctx.font = "11px sans-serif";
            var nLabels = Math.min(8, dates.length);
            for (var k = 0; k < nLabels; k++) {
                var idx = nLabels === 1 ? 0 : Math.round(k * (dates.length - 1) / (nLabels - 1));
                var lx = xOf(idx);
                if (k === 0) { ctx.textAlign = "left"; lx = padL; }
                else if (k === nLabels - 1) { ctx.textAlign = "right"; lx = W - padR; }
                else { ctx.textAlign = "center"; }
                ctx.fillText(fmtEtfAxisDate(dates[idx]), lx, padT + plotH + 18);
            }

            // 图例：蓝线 + 圆点 +「流通份额」（底部居中，Wind 图例位置）
            var lw = 22, ly = H - 12;
            ctx.strokeStyle = "#2f7fd1";
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            ctx.moveTo(W / 2 - 38, ly);
            ctx.lineTo(W / 2 - 38 + lw, ly);
            ctx.stroke();
            ctx.beginPath();
            ctx.arc(W / 2 - 38 + lw / 2, ly, 2.5, 0, Math.PI * 2);
            ctx.fillStyle = "#2f7fd1";
            ctx.fill();
            ctx.fillStyle = "#555555";
            ctx.font = "12px sans-serif";
            ctx.textAlign = "left";
            ctx.fillText("流通份额", W / 2 - 38 + lw + 6, ly + 4);
            ctx.textAlign = "left";
        }


// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] RealtimeService —— 实时行情服务组件（期货 SSE 连接 / 增量上屏）

// ══════════════════════════════════════════════════════════════════

        // ========== 期货实时模式 ==========
        function startRealtimeIfFutures(data) {
            // 检查是否是期货/期指品种（股票路径中用于断开SSE，期货路径中用于连SSE）
            const isFutures = data.meta.market === 'futures';
            const badge = document.getElementById('realtime-badge');

            if (isFutures) {
                const freqMap = {'15秒':'15s','1分钟':'1m','5分钟':'5m','30分钟':'30m','15分钟':'15m','日线':'d','周线':'w'};
                if (data.meta.freq) {
                    currentFreq = freqMap[data.meta.freq] || currentFreq;
                }
                lastFuturesFreq = currentFreq; // 记录期货周期
                updateFreqButtonStates(true);
                connectRealtime(data.meta.symbol);
            } else {
                disconnectRealtime();
                updateFreqButtonStates(false);
            }
        }

        // ========== SSE 初始化连接（初始快照 + 增量合一） ==========
        // liveIntent：「回最新/今天」意图（true ⇒ URL 带 live=1，后端判停更合约并回 A″）
        function connectRealtimeInit(symbol, freq, startTime, endTime, resetSelection, liveIntent) {
            disconnectRealtime();
            realtimeSymbol = symbol;
            realtimeFreq = freq;
            realtimeStartTime = startTime || null;
            realtimeEndTime = endTime || null; // 复盘软断开边界
            replayPending = !!endTime;         // 复盘挂起（声明处有完整说明）
            isRealtimeMode = true;
            startCountdownTimer();
            // 复盘挂起要**立即**消失：stopCountdownTimer（disconnectRealtime 内）只把
            // 边界归 null，上一秒画在画布上的进度条像素还在 —— 补一次整图重绘擦掉它；
            // 此后每秒零空转（判据 null + 边界 null ⇒ _redrawCountdown 直接 return）。
            if (replayPending) render();
            const badge = document.getElementById('realtime-badge');
            badge.classList.add('visible');
            badge.classList.remove('stopped');
            badge.textContent = '● 实时';
            // loading 由调用方（loadStock/switchFreq）已设置
            syncAutoOrderWrap();

            try {
                let sseUrl = '/api/futures/read/stream?symbol=' + encodeURIComponent(symbol) + '&freq=' + encodeURIComponent(freq || '1m');
                if (startTime) {
                    sseUrl += '&start_time=' + encodeURIComponent(startTime);
                }
                if (endTime) {
                    // 复盘软断开：把终点传入前端，后端把更新停在该边界，不拉最新
                    sseUrl += '&end_time=' + encodeURIComponent(endTime);
                }
                if (resetSelection) {
                    // 切到建议合约：本次连接不继承 CSV 选点（原因见 connectRealtimeDual 同名分支）
                    sseUrl += '&reset_selection=1';
                }
                if (liveIntent) {
                    // 「回最新/今天」：交给后端判「该合约序列是否已停更」（已交割 / 长期停牌）。
                    // 停更 ⇒ init 回 A″ 错误帧（最后交易日 + 当前主力合约 → 「切换」），
                    // 不再静默重载成该合约末根（2026-10-21：IF2410 点「今天」→ 图跳 2024/10/18）。
                    sseUrl += '&live=1';
                }
                realtimeEventSource = new EventSource(sseUrl);
                realtimeConnected = true;

                // init 事件：初始全量快照
                realtimeEventSource.addEventListener('init', function(event) {
                    try {
                        const data = JSON.parse(event.data);
                        if (data.error) {
                            // 后端 init 错误必须让用户看见。左边界诊断（v1.18 §3.6）
                            //   contract_range（A）/ tq_10000（B/E）→ 提示 + 「切换」按钮
                            //     （换到该日主力合约，切过去后直接以目标日为右端加载）
                            //   way_c（C/F）/ before_selection（D/G）→ **只提示**
                            //     （方式C 的出路是调大 FUTURES_LOOKBACK_CONFIG 后重启；
                            //       方式D 要先取消选点——都不由程序代劳）
                            // 失败必须恢复日历输入框：gotoDate 发起前置了 disabled，
                            // 只有成功分支恢复 —— 少这一行会让复盘失败一次后日历永久禁用。
                            const _code = data.code || "";
                            const _target = realtimeEndTime || "";
                            disconnectRealtime();
                            document.getElementById("loading").classList.add("hidden");
                            document.getElementById("goto-date-input").disabled = false;
                            // 图未变（本次请求被拒）⇒ 日历回落到图上末根，别停在用户请求值上
                            _restoreDateInputToChart();
                            // 绕过天勤 10000 根 / 合约存续期：同品种存在「在当前周期能取到该日期」
                            // 的合约 → 一键切换，并在新合约 init 落地后自动复盘到该日期
                            if (data.suggest && (_code === "contract_range" || _code === "tq_10000")) {
                                // 带 end_time 的是「复盘到那一天」，不带的是「回最新/今天」：
                                // A″（停更合约的今天）切过去就该是实时图，不能让文案说「复盘到该日期」
                                const _switchHint = _target ? "并自动复盘到该日期。" : "并回到实时行情。";
                                showConfirm(data.error + "\n\n点击「切换」将打开 " + data.suggest
                                            + " " + _switchHint, {okText: "切换"})
                                    .then(function (ok) {
                                        if (!ok) return;
                                        _pendingFuturesReplay = {
                                            symbol: data.suggest,
                                            endTime: _target
                                        };
                                        document.getElementById("stock-code-input").value = data.suggest;
                                        window.loadStock();
                                    });
                                return;
                            }
                            showAlert(data.error);
                            return;
                        }
                        // 全量初始数据
                        chartData = data;
                        // 复盘数据已落地 ⇒ 解除挂起（判据回到「末根是否正在走」：
                        // 复盘态末根冻结在复盘点 ⇒ 仍不显示；回实时/取消复盘 ⇒ 正常显示）
                        replayPending = false;
                        // 用后端解析后的完整代码保存历史，避免别名导致历史记录不一致
                        const resolvedSymbol = data.meta.symbol || symbol;
                        saveHistory(resolvedSymbol, data.meta.name);
                        // 同步 realtimeSymbol 为解析后的完整代码
                        realtimeSymbol = resolvedSymbol;
                        // ⚠️ realtimeSymbol 变了必须跟着重算品种键（2026-10-09 用户反馈）：
                        //   autoOrderTradableFor 只在 syncAutoOrderWrap →
                        //   refreshAutoOrderTradable 里随 realtimeSymbol 更新。init 改写
                        //   symbol 后不补这一拍，autoOrderPageKey() 会一直返回空串 ⇒ 本页
                        //   绑定失效 ⇒ running 假 false：① 弹假的「交易引擎已退出!」；
                        //   ② §3.3「请先关闭，再复盘/选点」守卫静默放行（引擎仍在跑）。
                        syncAutoOrderWrap();
                        // 更新输入框为解析后的完整代码
                        document.getElementById("stock-code-input").value = resolvedSymbol;
                        updateRestartBtn();
                        updateDualBtn();
                        // 同步周期
                        const freqMap = {'15秒':'15s','1分钟':'1m','5分钟':'5m','30分钟':'30m','15分钟':'15m','日线':'d','周线':'w'};
                        currentFreq = freqMap[data.meta.freq] || freq;
                        lastFuturesFreq = currentFreq; // 更新期货周期记忆
                        updateFreqButtonStates(true);
                        viewCount = VIEW_COUNT;
                        adjustViewForSavedPoint(); // 有选点时动态调整，显示全部K线
                        viewOffset = Math.max(0, data.klines.length - viewCount);
                        if (data.klines.length < viewCount) viewOffset = 0;
                        document.getElementById("stock-name").textContent = data.meta.name;
                        document.getElementById("stock-code").textContent = data.meta.symbol;
                        document.title = "缠论分析 - " + data.meta.name;
                        if (data.klines.length > 0) {
                            const lastDate = klineDateToInput(data.klines[data.klines.length - 1].date, currentFreq);
                            document.getElementById("goto-date-input").value = lastDate;
                        }
                        updateWeekday();
                        document.getElementById("loading").classList.add("hidden");
                        document.getElementById("goto-date-input").disabled = false;
                        resizeCanvas();
                        render();
                        generateStats();
                    } catch(e) {
                        console.error('初始数据解析失败:', e);
                        document.getElementById("loading").classList.add("hidden");
                        document.getElementById("goto-date-input").disabled = false;
                    }
                });

                // update 事件：增量更新
                realtimeEventSource.addEventListener('update', function(event) {
                    try {
                        const data = JSON.parse(event.data);
                        handleRealtimeDataSingle(data);
                    } catch(e) {
                        console.error('实时数据解析失败:', e);
                    }
                });

                realtimeEventSource.onerror = function() {
                    // 立即关闭EventSource，阻止浏览器自带重连
                    realtimeEventSource.close();
                    replayPending = false;   // 断线 ⇒ 解除复盘挂起，绝不永久隐藏倒计时
                    realtimeConnected = false;
                    badge.classList.add('stopped');
                    badge.textContent = '● 断开';
                };

                realtimeEventSource.onopen = function() {
                    realtimeConnected = true;
                    badge.classList.remove('stopped');
                    badge.textContent = '● 实时';
                };
            } catch(e) {
                console.error('SSE连接失败:', e);
                badge.classList.add('stopped');
                badge.textContent = '● 离线';
                document.getElementById("loading").classList.add("hidden");
            }
        }

        // 期货双窗口SSE连接（独立于 connectRealtimeInit，与股票双窗口解耦）
        // startTime: 上窗选点时间 T（B 操作双窗：上窗 [T, 最新]、下窗自动对齐同一区间）
        // endTime: 复盘终点（软断开；复盘模式下后端忽略 startTime——复盘不加载选点）
        function connectRealtimeDual(symbol, mainFreq, subFreq, endTime, startTime, subStartTime, resetSelection, liveIntent) {
            disconnectRealtime();
            realtimeSymbol = symbol;
            realtimeFreq = mainFreq;
            dualSubFreq = subFreq;
            realtimeStartTime = startTime || null;
            realtimeEndTime = endTime || null; // 复盘软断开边界
            replayPending = !!endTime;         // 复盘挂起（声明处有完整说明）
            isRealtimeMode = true;
            startCountdownTimer();
            if (replayPending) render();       // 立即擦掉上一秒画的进度条（同单窗）
            const badge = document.getElementById('realtime-badge');
            badge.classList.add('visible');
            badge.classList.remove('stopped');
            badge.textContent = '● 实时';

            try {
                let sseUrl = '/api/futures/read/stream?symbol=' + encodeURIComponent(symbol)
                    + '&freq=' + mainFreq + '&dual=1&sub_freq=' + subFreq;
                if (startTime) {
                    // B 操作双窗选点（四期独立选点）：上窗/下窗各自的窗口左边界
                    sseUrl += '&start_time=' + encodeURIComponent(startTime);
                }
                if (subStartTime) {
                    sseUrl += '&sub_start_time=' + encodeURIComponent(subStartTime);
                }
                if (endTime) {
                    sseUrl += '&end_time=' + encodeURIComponent(endTime);
                }
                if (resetSelection) {
                    // 切到建议合约：本次连接不继承 CSV 选点（后端空 start_time
                    // 的默认语义是「从 CSV 恢复」，会把窗口 L 钉在该合约的旧选点上，
                    // 切过去立刻又报 before_selection——仅提示、没有出路）
                    sseUrl += '&reset_selection=1';
                }
                if (liveIntent) {
                    // 「回最新/今天」：停更合约 ⇒ A″ 诊断帧（同单窗；两窗同因只报一次）
                    sseUrl += '&live=1';
                }
                realtimeEventSource = new EventSource(sseUrl);
                realtimeConnected = true;

                realtimeEventSource.addEventListener('init', function(event) {
                    try {
                        const data = JSON.parse(event.data);
                        if (data.error) {
                            // 双窗同单窗：contract_range / tq_10000 → 提示 + 「切换」；
                            // way_c / before_selection → **只提示**（都不由程序代劳改 L）。
                            // 失败同样必须恢复日历输入框（原因见单窗同名注释）。
                            const _code = data.code || "";
                            const _target = realtimeEndTime || "";
                            disconnectRealtime();
                            document.getElementById("loading").classList.add("hidden");
                            document.getElementById("goto-date-input").disabled = false;
                            _restoreDateInputToChart();   // 同单窗：图未变 ⇒ 日历回到图上末根
                            // 同单窗：同品种存在能取到该日期的合约 → 一键切换 + 自动复盘
                            if (data.suggest && (_code === "contract_range" || _code === "tq_10000")) {
                                const _switchHint = _target ? "并自动复盘到该日期。" : "并回到实时行情。";
                                showConfirm(data.error + "\n\n点击「切换」将打开 " + data.suggest
                                            + " " + _switchHint, {okText: "切换"})
                                    .then(function (ok) {
                                        if (!ok) return;
                                        _pendingFuturesReplay = {
                                            symbol: data.suggest,
                                            endTime: _target
                                        };
                                        document.getElementById("stock-code-input").value = data.suggest;
                                        window.loadStock();
                                    });
                                return;
                            }
                            showAlert(data.error);
                            return;
                        }
                        if (data.main) {
                            chartData = data.main;
                            replayPending = false;   // 复盘数据已落地 ⇒ 解除挂起（同单窗）
                            const resolvedSymbol = chartData.meta.symbol || symbol;
                            saveHistory(resolvedSymbol, chartData.meta.name);
                            realtimeSymbol = resolvedSymbol;
                            // 品种键随 realtimeSymbol 重算（同单窗：不补这一拍会让
                            // autoOrderPageKey() 恒空 ⇒ 绑丢 ⇒ 假「已退出」+ 守卫放行）
                            syncAutoOrderWrap();
                            updateRestartBtn();
                            updateDualBtn();
                            const freqMap = {'15秒':'15s','1分钟':'1m','5分钟':'5m','30分钟':'30m','15分钟':'15m','日线':'d','周线':'w'};
                            currentFreq = freqMap[chartData.meta.freq] || currentFreq;
                            lastFuturesFreq = currentFreq;
                            viewCount = VIEW_COUNT;
                            adjustViewForSavedPoint();
                            viewOffset = Math.max(0, chartData.klines.length - viewCount);
                            if (chartData.klines.length < viewCount) { viewOffset = 0; viewCount = chartData.klines.length; }
                            document.getElementById("stock-name").textContent = chartData.meta.name;
                            document.getElementById("stock-code").textContent = chartData.meta.symbol;
                            document.title = "缠论分析 - " + chartData.meta.name;
                            if (chartData.klines.length > 0) {
                                const lastDate = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
                                document.getElementById("goto-date-input").value = lastDate;
                            }
                            updateWeekday();
                        }
                        if (data.sub) {
                            dualSubData = data.sub;
                            // B 操作双窗选点（上窗有选点）：下窗由后端对齐上窗 [选点, 最新] 区间加载，
                            // 视口无 377 限制——下窗后端加载多少根，前端视口就显示多少根
                            // （与股票双窗选点后下窗全显规则一致；A/C 操作仍走 VIEW_COUNT 视口）
                            if (chartData && chartData.meta && chartData.meta.saved_selection_date) {
                                dualSubViewCount = dualSubData.klines.length;
                                dualSubViewOffset = 0;
                            } else {
                                dualSubViewCount = VIEW_COUNT;
                                dualSubViewOffset = Math.max(0, dualSubData.klines.length - dualSubViewCount);
                                if (dualSubData.klines.length < dualSubViewCount) {
                                    dualSubViewOffset = 0;
                                }
                            }
                        }
                        document.getElementById("loading").classList.add("hidden");
                        document.querySelector(".loading-text").textContent = "正在加载K线数据...";
                        document.getElementById("goto-date-input").disabled = false;
                        updateFreqButtonStates(true);
                        render();
                    } catch (e) {
                        console.error('双窗口init解析失败:', e);
                        document.getElementById("goto-date-input").disabled = false;
                    }
                });

                realtimeEventSource.addEventListener('update', function(event) {
                    try {
                        const data = JSON.parse(event.data);
                        handleRealtimeDataDual(data);
                    } catch (e) {
                        console.error('双窗口update解析失败:', e);
                    }
                });

                realtimeEventSource.onerror = function() {
                    // 立即关闭EventSource，阻止浏览器自带重连
                    realtimeEventSource.close();
                    replayPending = false;   // 断线 ⇒ 解除复盘挂起，绝不永久隐藏倒计时
                    realtimeConnected = false;
                    badge.classList.add('stopped');
                    badge.textContent = '● 断开';
                };

                realtimeEventSource.onopen = function() {
                    realtimeConnected = true;
                    badge.classList.remove('stopped');
                    badge.textContent = '● 实时';
                };
            } catch (e) {
                console.error('双窗口SSE连接失败:', e);
                badge.classList.add('stopped');
                badge.textContent = '● 离线';
                document.getElementById("loading").classList.add("hidden");
            }
        }

        function connectRealtime(symbol, freq, startTime) {
            freq = freq || currentFreq || '1m';
            // 断开旧连接
            disconnectRealtime();
            realtimeSymbol = symbol;
            realtimeFreq = freq;
            realtimeStartTime = startTime || null;
            isRealtimeMode = true;
            startCountdownTimer();
            const badge = document.getElementById('realtime-badge');
            badge.classList.add('visible');
            badge.classList.remove('stopped');
            badge.textContent = '● 实时';
            syncAutoOrderWrap();

            try {
                let sseUrl = '/api/futures/read/stream?symbol=' + encodeURIComponent(symbol) + '&freq=' + encodeURIComponent(freq);
                if (startTime) {
                    sseUrl += '&start_time=' + encodeURIComponent(startTime);
                }
                realtimeEventSource = new EventSource(sseUrl);
                realtimeConnected = true;

                // 只监听 update 事件（重连不处理 init，避免覆盖已有数据）
                realtimeEventSource.addEventListener('update', function(event) {
                    try {
                        const data = JSON.parse(event.data);
                        handleRealtimeDataSingle(data);
                    } catch(e) {
                        console.error('实时数据解析失败:', e);
                    }
                });

                realtimeEventSource.onerror = function() {
                    // 立即关闭EventSource，阻止浏览器自带重连
                    realtimeEventSource.close();
                    replayPending = false;   // 断线 ⇒ 解除复盘挂起，绝不永久隐藏倒计时
                    realtimeConnected = false;
                    badge.classList.add('stopped');
                    badge.textContent = '● 断开';
                };

                realtimeEventSource.onopen = function() {
                    realtimeConnected = true;
                    badge.classList.remove('stopped');
                    badge.textContent = '● 实时';
                };
            } catch(e) {
                console.error('SSE连接失败:', e);
                badge.classList.add('stopped');
                badge.textContent = '● 离线';
            }
        }

        function disconnectRealtime() {
            stopCountdownTimer();
            replayPending = false;   // 离开实时链 ⇒ 解除复盘挂起（复位路径之一）
            isRealtimeMode = false;
            realtimeSymbol = null;
            realtimeFreq = null;
            realtimeStartTime = null;
            if (realtimeEventSource) {
                realtimeEventSource.close();
                realtimeEventSource = null;
            }
            realtimeConnected = false;
            const badge = document.getElementById('realtime-badge');
            badge.classList.remove('visible', 'stopped');
            syncAutoOrderWrap();
        }

        function handleRealtimeDataSingle(data) {
            if (!isRealtimeMode || !data || !data.klines) return;
            // 保存当前开关状态
            const savedShowBi = showBi, savedShowFx = showFx;
            const savedShowZs = showZs, savedShowSeg = showSeg, savedShowBsp = showBsp;

            // 保存用户当前的缩放和位置
            const oldKlinesCount = chartData && chartData.klines ? chartData.klines.length : 0;
            const savedViewCount = viewCount;
            const savedViewOffset = viewOffset;
            const wasAtRightEdge = (savedViewOffset + savedViewCount >= oldKlinesCount);

            // 更新图表数据
            chartData = data;

            // 更新元信息
            document.getElementById('stock-name').textContent = data.meta.name;
            document.getElementById('stock-code').textContent = data.meta.symbol;
            document.title = "缠论分析 - " + data.meta.name;
            if (data.meta.freq) {
                const freqMap = {'15秒':'15s','1分钟':'1m','5分钟':'5m','30分钟':'30m','15分钟':'15m','日线':'d'};
                currentFreq = freqMap[data.meta.freq] || currentFreq;
            }

            // 同步 freq 按钮状态
            updateFreqButtonStates(true);

            // 保持用户缩放不变：如果在最右端，左减一右加一；否则原地不动
            const newKlinesCount = data.klines.length;
            const delta = newKlinesCount - oldKlinesCount;
            viewCount = savedViewCount;
            if (wasAtRightEdge && delta > 0) {
                viewOffset = Math.max(0, savedViewOffset + delta);
            } else {
                viewOffset = savedViewOffset;
            }

            // 重绘
            updateSlider();
            resizeCanvas();
            render();
            updateRestartBtn();
            updateDualBtn();
        }

        function handleRealtimeDataDual(data) {
            if (!isRealtimeMode || !data) return;
            // 保存当前开关状态
            const savedShowBi = showBi, savedShowFx = showFx;
            const savedShowZs = showZs, savedShowSeg = showSeg, savedShowBsp = showBsp;

            if (data.main) {
                // 保存用户当前的缩放和位置
                const oldMainCount = chartData && chartData.klines ? chartData.klines.length : 0;
                const savedViewCount = viewCount;
                const savedViewOffset = viewOffset;
                const wasAtRightEdge = (savedViewOffset + savedViewCount >= oldMainCount);

                chartData = data.main;

                // 更新元信息
                if (data.main.meta) {
                    document.getElementById('stock-name').textContent = data.main.meta.name || '';
                    document.getElementById('stock-code').textContent = data.main.meta.symbol || '';
                    if (data.main.meta.freq) {
                        const freqMap = {'15秒':'15s','1分钟':'1m','5分钟':'5m','30分钟':'30m','15分钟':'15m','日线':'d'};
                        currentFreq = freqMap[data.main.meta.freq] || currentFreq;
                    }
                }

                // 保持用户缩放不变：如果在最右端，左减一右加一
                const newMainCount = data.main.klines ? data.main.klines.length : 0;
                const delta = newMainCount - oldMainCount;
                viewCount = savedViewCount;
                if (wasAtRightEdge && delta > 0) {
                    viewOffset = Math.max(0, savedViewOffset + delta);
                } else {
                    viewOffset = savedViewOffset;
                }
                // 修复上窗空白：多窗共享全局 viewOffset，旧序列比新序列长时会令偏移越界，
                // 越界使 getVisibleKlines 切出空切片 → 上窗静默空白。按新 main 长度夹紧。
                if (newMainCount > 0) {
                    viewOffset = (newMainCount < viewCount)
                        ? 0
                        : Math.max(0, Math.min(newMainCount - viewCount, viewOffset));
                }
            }
            if (data.sub) {
                // 保存子窗口的缩放和位置
                const oldSubCount = dualSubData && dualSubData.klines ? dualSubData.klines.length : 0;
                const savedSubCount = dualSubViewCount || VIEW_COUNT;
                const savedSubOffset = dualSubViewOffset || 0;
                const wasSubAtRightEdge = (savedSubOffset + savedSubCount >= oldSubCount);

                dualSubData = data.sub;

                const newSubCount = data.sub.klines ? data.sub.klines.length : 0;
                const subDelta = newSubCount - oldSubCount;
                dualSubViewCount = savedSubCount;
                if (wasSubAtRightEdge && subDelta > 0) {
                    dualSubViewOffset = Math.max(0, savedSubOffset + subDelta);
                } else {
                    dualSubViewOffset = savedSubOffset;
                }
                // 修复下窗空白：同主窗，按新 sub 长度夹紧视口偏移
                if (newSubCount > 0) {
                    dualSubViewOffset = (newSubCount < dualSubViewCount)
                        ? 0
                        : Math.max(0, Math.min(newSubCount - dualSubViewCount, dualSubViewOffset));
                }
            }
            updateSlider();
            render();
        }




// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] AnnotationPanel —— 文字标注组件（标注 CRUD / 右键菜单 / 弹窗）

// ══════════════════════════════════════════════════════════════════

        // ============================================================
        // 文字标注功能
        // ============================================================

        // 加载标注数据
        function loadAnnotations() {
            if (!chartData || !chartData.meta) return;
            const code = chartData.meta.symbol;
            const freq = currentFreq;
            const key = code + "|" + freq;
            fetch("/api/stocks/" + encodeURIComponent(code) + "/read/annotation?freq=" + freq)
                .then(function(resp) { return resp.json(); })
                .then(function(data) {
                    annotations = data.annotations || [];
                    _annLoadedKey = key;
                    render();
                })
                .catch(function(err) {
                    // 回读失败不许把本地无条件清空：拖动 / 改字刚成功时清空，画面上
                    // 的标注会整片消失（后端其实还在，下次成功回读才自愈）。
                    // 但换了标的 / 周期后，旧图的标注又不能挂到新图上冒充 ——
                    // 所以按「失败的 key 是否就是上次成功的那个」分两种处置。
                    if (_annLoadedKey !== key) {
                        annotations = [];
                        render();   // 清空必须重绘，否则旧标注的像素还留在画布上
                    }
                    console.warn("标注回读失败:", err);
                });
        }

        // 保存标注到后端
        function saveAnnotationToServer(dateStr, text, yOffset) {
            if (!chartData || !chartData.meta) return;
            const code = chartData.meta.symbol;
            const freq = currentFreq;
            fetch("/api/stocks/" + encodeURIComponent(code) + "/save/annotation", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    action: "add",
                    code: code,
                    freq: freq,
                    date: dateStr,
                    text: text,
                    y_offset: yOffset || 0
                })
            })
            .then(function(resp) { return resp.json(); })
            .then(function(data) {
                if (data.ok) {
                    // 添加到本地缓存
                    annotations.push({ date: dateStr, text: text, y_offset: yOffset || 0 });
                    // 顺手选中新标注（红框）：与画线「画完即选中」同一手感 ——
                    // 刚画错想删，直接点「删除」/ Del 即可，不用再去画面里找它。
                    _annSelKey = _annKeyOf({ date: dateStr, text: text });
                    _annSelMulti = [];
                    render();
                } else if (data.duplicate) {
                    // 后端按「同 date 同 text」去重（add_annotation 返回 False）：本次没
                    // 落盘，画面上仍是原来那条、y_offset 也不会更新 —— 不提示的话用户
                    // 只看到「弹框关了但什么都没多出来」。
                    showAlert("该日期下已有相同文字的标注，未重复添加。\n当前周期: " + freq);
                } else {
                    showAlert("标注未保存成功。" +
                              (data.error ? "\n原因: " + data.error : "") +
                              "\n当前周期: " + freq);
                    loadAnnotations();   // 本地列表可能与后端不一致，回读对齐
                }
            })
            .catch(function(err) { console.error("保存标注失败:", err); });
        }

        // 批量删除标注（工具条「删除」/ Del 的标注侧执行体）。
        //   （2026-12-10：原「单条删除 deleteAnnotationFromServer」已并入本函数 ——
        //    标注改走选中集后它再无调用方，留着就是两条删除路径各说各话。
        //   后端只有单条 action=delete（按 date+text 匹配），故逐条发、并发等齐，
        //   最后统一回读一次 —— 不像单条删除那样逐条弹提示：组里只要有一条没删掉
        //   就汇总报一次，不刷一屏「未找到该标注」。
        //   本地先摘掉再回读，界面不会出现「已经删了还留在图上」的那一帧。
        function _deleteAnnotations(keys) {
            if (!chartData || !chartData.meta || !keys || !keys.length) return;
            const code = chartData.meta.symbol;
            const freq = currentFreq;
            const items = [];
            for (let i = 0; i < keys.length; i++) {
                const ann = _annByKey(keys[i]);
                if (ann) items.push(ann);
            }
            if (!items.length) return;
            const posts = items.map(function(ann) {
                return fetch("/api/stocks/" + encodeURIComponent(code) + "/save/annotation", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        action: "delete",
                        code: code,
                        freq: freq,
                        date: ann.date,
                        text: ann.text
                    })
                })
                .then(function(resp) { return resp.json(); })
                .catch(function() { return { ok: false }; });
            });
            Promise.all(posts).then(function(res) {
                let bad = 0;
                for (let i = 0; i < res.length; i++) {
                    if (!res[i] || !res[i].ok) bad++;
                }
                const gone = {};
                for (let i = 0; i < keys.length; i++) gone[keys[i]] = 1;
                annotations = annotations.filter(function(a) {
                    return !gone[_annKeyOf(a)];
                });
                render();
                loadAnnotations();   // 回读后端真值（与单条删除同一口径）
                if (bad) {
                    showAlert("有 " + bad + " 条标注未删除成功，可能标注存在于其他周期。\n当前周期: " + freq);
                }
            });
        }

        // 右键菜单处理
        function onContextMenu(e) {
            e.preventDefault();
            if (!chartData) return;

            // 双窗口模式下，只在上面窗口支持标注
            if (isDualWindow && window._isRenderingBottom) return;

            const rect = canvas.getBoundingClientRect();
            const clickX = e.clientX - rect.left;
            const clickY = e.clientY - rect.top;

            // 确定点击的K线：现在只为「止盈止损 / 复盘至此」定位目标日期
            //（标注的增删改已搬进画线工具条 ⇒ 菜单不再判标注命中）
            const area = getChartArea();
            // 检查是否在K线主图区域内
            if (clickY < area.y || clickY > area.y + area.h) return;
            const klines = getVisibleKlines();
            if (!klines.length) return;
            const barStep = area.w / (klines.length < viewCount ? klines.length : viewCount);
            const subPixelOffset = (viewOffset - Math.floor(viewOffset)) * barStep;
            // 口径与工具条「A」同一份（_klineDateAt），不再两处各算一遍下标
            const kdate = _klineDateAt(clickX, area, barStep, subPixelOffset);
            if (!kdate) return;
            _annotationTargetDate = kdate;
            _annotationTargetX = e.clientX;
            _annotationTargetY = clickY;

            // 显示菜单。2026-12-10：标注四项搬进工具条后菜单只剩「取消选点 / 翻转视图 /
            // 止盈止损 / 复盘」—— 不再有 annotation-menu-add / -del-all / -delete-one /
            // -edit-one / -divider 五个节点（HTML 侧已删；这里若还去取，拿到 null
            // 就会在 .style 上抛 TypeError，把整个右键菜单打死）。
            const menu = document.getElementById("annotation-menu");
            const menuRestart = document.getElementById("annotation-menu-restart");
            const menuReplay = document.getElementById("annotation-menu-replay");
            const menuDivider2 = document.getElementById("annotation-menu-divider2");
            const menuMirror = document.getElementById("annotation-menu-mirror");
            const menuTpsl = document.getElementById("annotation-menu-tpsl");
            const menuTpslCancel = document.getElementById("annotation-menu-tpsl-cancel");
            const menuDivider3 = document.getElementById("annotation-menu-divider3");
            // 更新翻转视图菜单项文字（显示当前状态）
            menuMirror.textContent = _isMirrorMode ? "取消翻转" : "翻转视图";
            // 更新复盘菜单项文字：复盘激活期间变「取消复盘」（meta.is_replay：
            // 股票=请求带 end_date，期货=SSE end_time 软断开，两种复盘入场共用）
            const _replayActive = !!(chartData && chartData.meta && chartData.meta.is_replay);
            menuReplay.textContent = _replayActive ? "取消复盘" : "复盘至此";
            // 取消选点：只在真能取消时出现（原先「点中标注就藏起来」那条分支是给
            // 删除/修改标注让位的，标注项已撤 ⇒ 分支一并撤，避免菜单首项无谓消失）
            menuRestart.style.display = _restartEnabled ? "block" : "none";
            // 翻转视图始终显示（与是否点中标注无关，是全局视图模式）；
            // 复盘激活时「取消复盘」同样始终显示（全局状态，任意位置右键都能退出复盘）
            menuMirror.style.display = "block";
            menuReplay.style.display = "block";

            // 「止盈止损」仅股票页 + 命中 0123 类买卖点的 K 线显示（P2-1）；
            // 激活期间同根右键换成「取消盈损」（N1 方案 b：归一/取首/warn 在前端）
            const _tpslHit = !isFuturesMode() &&
                _tpslBspCandidates(_annotationTargetDate).length > 0;
            const _replayShown = menuReplay.style.display !== "none";
            // 菜单序（复盘组在末尾）：… 翻转视图 |div2| 止盈止损 |div3| 复盘组；
            // 分隔线只在两侧都有可见项时显示，避免悬空线
            menuDivider2.style.display = (_tpslHit || _replayShown) ? "block" : "none";
            menuDivider3.style.display = (_tpslHit && _replayShown) ? "block" : "none";
            menuTpsl.style.display = (!_tpslActive && _tpslHit) ? "block" : "none";
            menuTpslCancel.style.display = (_tpslActive && _tpslHit) ? "block" : "none";
            if (_tpslHit) menuTpsl.textContent = _tpslActive ? "取消盈损" : "止盈止损";

            menu.style.left = e.clientX + "px";
            menu.style.top = e.clientY + "px";
            menu.classList.add("show");
        }

        // 添加标注
        window.annotationAdd = function() {
            document.getElementById("annotation-menu").classList.remove("show");
            _annotationDialogMode = "add";
            document.getElementById("annotation-dialog-title").textContent = "添加文字标注";
            document.getElementById("annotation-dialog-date").textContent = "K线日期: " + _annotationTargetDate;
            document.getElementById("annotation-dialog-input").value = "";
            document.getElementById("annotation-dialog").classList.add("show");
            setTimeout(function() {
                document.getElementById("annotation-dialog-input").focus();
            }, 100);
        };

        // 复盘到右键点击的K线日期（等价于在复盘日期输入框中输入该日期）
        // 复盘激活期间（meta.is_replay）本项显示为「取消复盘」：填今天走 gotoDate 回到
        // 正常状态（股票=isToday 冷启动不带 end_date；期货=wantLive 恢复实时SSE），
        // 与日历选「今天」同一条路径
        window.annotationReplayToHere = function() {
            document.getElementById("annotation-menu").classList.remove("show");
            if (chartData && chartData.meta && chartData.meta.is_replay) {
                var nowC = new Date();
                var todayC = nowC.getFullYear() + '-' + String(nowC.getMonth()+1).padStart(2,'0') + '-' + String(nowC.getDate()).padStart(2,'0');
                var isFutC = chartData.meta.market === 'futures';
                var inpC = document.getElementById("goto-date-input");
                // datetime-local 补时间：期货 23:59 保证 wantLive（与 handleDateBlur「今天」兜底同款），股票 15:59 为盘中上限
                inpC.value = isIntradayFreq(currentFreq) ? (todayC + (isFutC ? 'T23:59' : 'T15:59')) : todayC;
                if (typeof updateWeekday === "function") updateWeekday();
                // 本条是「退出复盘、回到本合约最新」，不是「要今天的行情」：
                // 已交割合约上若按「今天」处理会报 A″（今天无该合约行情），
                // 而用户要的只是取消复盘 ⇒ 显式抑制 live=1。
                _cancelReplayIntent = true;
                gotoDate();  // 不设 _dateKeyEnter：让 isToday/wantLive 判定走「回最新」分支
                return;
            }
            if (!_annotationTargetDate) return;
            var input = document.getElementById("goto-date-input");
            var dateStr;
            if (isIntradayFreq(currentFreq)) {
                // 日内周期：保留完整时间，转成 datetime-local 格式
                dateStr = klineDateToInput(_annotationTargetDate, currentFreq);
            } else {
                // 日K/周K：只取日期部分
                dateStr = _annotationTargetDate.slice(0, 10).replace(/\//g, "-");
                if (!/^\d{4}-\d{2}-\d{2}$/.test(dateStr)) {
                    showAlert("无法识别该K线日期: " + _annotationTargetDate);
                    return;
                }
            }
            // 若与当前日期相同，仍强制重新复盘（避免用户改了其他条件后无响应）
            input.value = dateStr;
            if (typeof updateWeekday === "function") updateWeekday();
            _dateKeyEnter = true;  // 复用keyEnter标志，gotoDate中跳过isToday安全网，始终传end_date
            gotoDate();
        };

        // 切换翻转视图模式（K线涨跌互换、MACD红绿互换、缠论结构镜像）
        // 保底策略：如果反图渲染出错，自动切回正图并从后端重新加载，确保正图永远正确
        window.toggleMirrorMode = function() {
            document.getElementById("annotation-menu").classList.remove("show");
            var prevMode = _isMirrorMode;
            _isMirrorMode = !_isMirrorMode;
            try {
                render();
            } catch(e) {
                console.error("[翻转视图] 渲染出错，自动恢复正图:", e);
                _isMirrorMode = false;
                // chartData 可能被镜像数据污染（_renderChart 中途异常未恢复），
                // 从后端重新加载（命中缓存仅 0.001s），彻底恢复正图
                try {
                    loadStock();
                } catch(e2) {
                    console.error("[翻转视图] 恢复失败:", e2);
                }
            }
        };

        // 删除当前主选中的标注（原右键「删除标注」的替代入口：右键菜单已撤，
        // 面板「删除」/ Del 走 deleteSelectedDraw 的选中集；本函数留给控制台/脚本
        // 按单条调用，语义 = 只删主选中那一条，不动 Shift 多选集）
        window.annotationDeleteAnnotation = function() {
            document.getElementById("annotation-menu").classList.remove("show");
            _annPruneSelection();
            if (!_annSelKey) return;
            const key = _annSelKey;
            _annSelKey = null;
            _annSelMulti = [];
            render();
            _deleteAnnotations([key]);
        };

        // 修改右键点击命中的标注
        window.annotationEditAnnotation = function() {
            document.getElementById("annotation-menu").classList.remove("show");
            if (!_annotationClickTarget) return;
            _annotationDialogMode = "edit";
            _annotationEditOldText = _annotationClickTarget.text;
            _annotationTargetDate = _annotationClickTarget.date;
            _annotationTargetY = _annotationClickTarget.y_offset || 0;
            document.getElementById("annotation-dialog-title").textContent = "修改文字标注";
            document.getElementById("annotation-dialog-date").textContent = "K线日期: " + _annotationClickTarget.date;
            document.getElementById("annotation-dialog-input").value = _annotationClickTarget.text;
            document.getElementById("annotation-dialog").classList.add("show");
            setTimeout(function() {
                var inp = document.getElementById("annotation-dialog-input");
                inp.focus();
                inp.setSelectionRange(inp.value.length, inp.value.length);
            }, 100);
        };

        // 清空当前股票/周期全部标注（服务端 delete_all，一次请求）。
        //   入口只有画线工具条的「清空」（2026-12-10：与画线同一颗按钮收口，不再单独设
        //   「清空标注」；原 window.annotationDeleteAllGlobal 随之下线 —— 唯一调用方没了）。
        //   确认框在 clearAllDrawsConfirm，本函数只做删除，不弹框、不碰右键菜单 DOM。
        function _deleteAllAnnotations() {
            if (!chartData || !chartData.meta) return;
            if (!annotations || !annotations.length) return;   // 空集不发请求
            const code = chartData.meta.symbol;
            const freq = currentFreq;
            fetch("/api/stocks/" + encodeURIComponent(code) + "/save/annotation", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    action: "delete_all",
                    code: code,
                    freq: freq
                })
            })
            .then(function(resp) { return resp.json(); })
            .then(function(data) {
                if (data && data.ok) {
                    annotations = [];
                    // 整库清空了，选中键全部作废（否则 Del 会再去删不存在的一条）
                    _annSelKey = null;
                    _annSelMulti = [];
                    _annotationClickTarget = null;
                    render();
                } else {
                    // 后端没删成（该周期下已无标注 / 参数异常）：本地却还留着那些标注，
                    // 用户点过「确定」却看着标注没动。提示 + 回读对齐，别让它静默分叉。
                    showAlert("清空标注未生效。" +
                              (data && data.error ? "\n原因: " + data.error : "") +
                              "\n当前周期: " + freq);
                    loadAnnotations();
                }
            })
            .catch(function(err) { console.error("清空标注失败:", err); });
        }

        // 标注对话框键盘事件
        window.annotationDialogKeydown = function(e) {
            if (e.key === "Enter") {
                annotationDialogConfirm();
            } else if (e.key === "Escape") {
                annotationDialogCancel();
            }
        };

        // 标注对话框确认
        window.annotationDialogConfirm = function() {
            const text = document.getElementById("annotation-dialog-input").value.trim();
            if (!text) {
                showAlert("请输入标注文字");
                return;
            }
            document.getElementById("annotation-dialog").classList.remove("show");
            if (_annotationDialogMode === "edit" && _annotationEditOldText) {
                updateAnnotationOnServer(_annotationTargetDate, _annotationEditOldText, text, _annotationTargetY);
            } else {
                saveAnnotationToServer(_annotationTargetDate, text, _annotationTargetY);
            }
        };

        // 更新标注（修改模式：action=update 一次原子改写；后端单锁内 load→改写→save，
        // 不是早先的「先删后加」两次落盘 —— 那样中途崩就丢一条）
        function updateAnnotationOnServer(dateStr, oldText, newText, yOffset) {
            if (!chartData || !chartData.meta) return;
            const code = chartData.meta.symbol;
            const freq = currentFreq;
            fetch("/api/stocks/" + encodeURIComponent(code) + "/save/annotation", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    action: "update",
                    code: code,
                    freq: freq,
                    date: dateStr,
                    old_text: oldText,
                    text: newText,
                    y_offset: yOffset || 0
                })
            })
            .then(function(resp) { return resp.json(); })
            .then(function(data) {
                if (!data.ok) {
                    // 后端明确拒绝（旧身份已被别处删/换、参数缺失）：不能静默返回 ——
                    // 用户点了确定、界面毫无变化，是最难自查的一类失败。
                    showAlert("标注修改未保存成功。" +
                              (data.error ? "\n原因: " + data.error : "") +
                              "\n当前周期: " + freq);
                    loadAnnotations();   // 本地列表可能与后端已不一致，回读对齐
                    return;
                }
                // merged=True ⇒ 目标日期上已有同文字标注，后端把两条并成一条（**有损**）。
                // 原先这里只 filter+push：画面上会短暂出现两条同名标注（后端已是 1 条），
                // 用户完全看不出发生了什么 —— 拖动路径有提示，这条没有，属同一个缺陷的两半。
                if (data.merged) {
                    showAlert("该日期下已存在同文字标注，已合并为一条。\n当前周期: " + freq);
                }
                // 回读后端真值：合并时 y_offset 落在**目标那条**上，本地猜不准
                loadAnnotations();
            })
            .catch(function(err) {
                console.error("更新标注失败:", err);
                showAlert("标注修改未保存成功。\n当前周期: " + freq);
            });
        }

        // 标注对话框取消
        window.annotationDialogCancel = function() {
            document.getElementById("annotation-dialog").classList.remove("show");
        };

        // 计算标注框的布局信息（供绘制和命中检测共用）
        function getAnnotationLayout(ann, klineX, klineY, area) {
            const font = "bold 12px 'PingFang SC', 'Microsoft YaHei', sans-serif";
            ctx.font = font;
            const lineHeight = 16;
            const padX = 6, padY = 3;
            const maxCharsPerLine = 11;

            // 按每行最多11个字折行
            const lines = [];
            let remaining = ann.text;
            while (remaining.length > 0) {
                lines.push(remaining.substring(0, maxCharsPerLine));
                remaining = remaining.substring(maxCharsPerLine);
            }

            // 计算每行宽度，取最大
            let maxTextW = 0;
            const lineWidths = lines.map(function(line) {
                const w = ctx.measureText(line).width;
                if (w > maxTextW) maxTextW = w;
                return w;
            });

            const boxW = maxTextW + padX * 2;
            const boxH = lines.length * lineHeight + padY * 2;
            const boxY = klineY - boxH; // 框底对齐klineY

            // 居中：以K线X为中心
            let boxX = klineX - boxW / 2;

            // 边界修正：不超出视口
            if (boxX < area.x) {
                boxX = area.x;
            }
            if (boxX + boxW > area.x + area.w) {
                boxX = area.x + area.w - boxW;
            }

            return { lines: lines, lineWidths: lineWidths, maxTextW: maxTextW,
                     boxW: boxW, boxH: boxH, boxX: boxX, boxY: boxY,
                     lineHeight: lineHeight, padX: padX, padY: padY };
        }

        // 绘制标注文字
        function drawAnnotations(klines, area, priceRange, barStep, subPixelOffset) {
            // 换图/换周期后残留的选中键先作废（与 drawDrawings 里的 _drawPruneSelection
            // 同一处理点），否则红框会画在一条已经不在画面上的标注上。
            if (!window._isRenderingBottom) _annPruneSelection();
            if (!annotations || !annotations.length) return;
            const dateToIdx = {};
            for (let i = 0; i < klines.length; i++) {
                dateToIdx[klines[i].date] = i;
            }

            annotations.forEach(function(ann) {
                const idx = dateToIdx[ann.date];
                if (idx === undefined) return;
                const k = klines[idx];
                const kx = area.x + barStep * idx + barStep / 2 - subPixelOffset;
                const ky = _annVisualY(ann, k, area, priceRange);

                const layout = getAnnotationLayout(ann, kx, ky, area);
                // 选中态：与画线同色（红 #ff5252）+ 一圈红框。双窗下窗（副图）不画：
                // 标注手势只归主图（与 _drawGeom 只登记主图同一约定）。
                const selAnn = !window._isRenderingBottom && _annIsSelected(_annKeyOf(ann));

                // 绘制每行文字（无背景框，文字左对齐，白色加阴影；选中转红）
                ctx.fillStyle = selAnn ? "#ff5252" : "#ffffff";
                ctx.textAlign = "left";
                ctx.textBaseline = "middle";
                ctx.font = "bold 12px 'PingFang SC', 'Microsoft YaHei', sans-serif";
                ctx.shadowColor = "rgba(0, 0, 0, 0.85)";
                ctx.shadowBlur = 3;
                for (let li = 0; li < layout.lines.length; li++) {
                    const lineX = layout.boxX + layout.padX;
                    const lineY = layout.boxY + layout.padY + layout.lineHeight * li + layout.lineHeight / 2;
                    ctx.fillText(layout.lines[li], lineX, lineY);
                }
                ctx.shadowColor = "transparent";
                ctx.shadowBlur = 0;
                if (selAnn) {
                    ctx.strokeStyle = "#ff5252";
                    ctx.lineWidth = 1.4;
                    ctx.setLineDash([]);
                    ctx.strokeRect(layout.boxX, layout.boxY, layout.boxW, layout.boxH);
                }
            });
            ctx.textBaseline = "alphabetic"; // 恢复默认基线
        }




// ══════════════════════════════════════════════════════════════════
        // [COMPONENT] Bootstrap —— 应用引导（首屏 init / 状态持久化 / 全局监听注册）

// ══════════════════════════════════════════════════════════════════

        // 保存当前状态到 localStorage（仅股票，仅单窗口非复盘模式）
        function saveLastState() {
            if (!chartData || !chartData.meta) return;
            if (isDualWindow) return;  // 双窗口不保存
            if (chartData.meta.is_replay) return;  // 复盘模式不保存
            if (chartData.meta.market === 'futures') return;  // 期货不保存
            const state = {
                code: chartData.meta.symbol,
                freq: currentFreq,
                name: chartData.meta.name
            };
            try { localStorage.setItem('lastCodeFreq', JSON.stringify(state)); } catch(e) {}
        }

        // 从 localStorage 加载上次状态，仅股票有效
        function loadLastCodeFreq() {
            try {
                const raw = localStorage.getItem('lastCodeFreq');
                if (!raw) return null;
                const state = JSON.parse(raw);
                if (!state.code || !state.freq) return null;
                if (isFuturesCode(state.code)) return null;  // 排除期货残留
                return state;
            } catch(e) { return null; }
        }

        // ════════════════════════════════════════════════════════════════
        // [会话级视图恢复 fix#1-4] 仅作用于"刷新当前页"；冷启动保持现状（股票单窗口）
        // 用 sessionStorage（只在当前标签会话存活）保存"上次看到的状态"，
        // 从而：同一标签刷新（含睡眠→唤醒后刷新）→ 精确恢复到 股票/期货、
        // 单/双窗口、品种、周期、下窗周期；全新打开软件（新会话）→ sessionStorage
        // 为空 → 走原逻辑（localStorage 股票 / initDefault 上证指数）。复盘不保存。
        // ════════════════════════════════════════════════════════════════

        function saveLastView() {
            if (!chartData || !chartData.meta) return;
            if (chartData.meta.is_replay) return; // 复盘模式不保存（跨刷新不恢复）
            const view = {
                market: chartData.meta.market === 'futures' ? 'futures' : 'stock',
                symbol: chartData.meta.symbol,
                name: chartData.meta.name || '',
                freq: currentFreq,
                dual: !!isDualWindow,
                subFreq: dualSubFreq || ''
            };
            try { sessionStorage.setItem('chan_last_view', JSON.stringify(view)); } catch(e) {}
        }

        function loadLastView() {
            try {
                const raw = sessionStorage.getItem('chan_last_view');
                if (!raw) return null;
                const v = JSON.parse(raw);
                if (!v || !v.market || !v.symbol || !v.freq) return null;
                return v;
            } catch(e) { return null; }
        }

        // 恢复失败/超时的统一兜底：回退到默认股票单窗口（initDefault）
        function _resumeFallback() {
            console.error("会话恢复失败，回退到默认加载（股票单窗口）");
            try { disconnectRealtime(); } catch(e) {}
            initDefault();
        }

        // 全局看门狗：恢复启动后若长时间拿不到 chartData（网络异常/代码失效），
        // 兜底回退到默认，避免页面长期空白或停在"断开"。
        const _resumeWatchdog = (function(){
            let started = false;
            return function() {
                if (started) return;
                started = true;
                const deadline = Date.now() + 25000;
                (function tick() {
                    if (chartData) return;                    // 已成功，交给各自流程
                    if (Date.now() > deadline) {              // 超时兜底
                        started = false;
                        _resumeFallback();
                        return;
                    }
                    setTimeout(tick, 600);
                })();
            };
        })();

        // 双窗恢复：等单窗 chartData 就绪后，预置下窗周期，复用 toggleDualWindow 进入双窗
        // （toggleDualWindow 内部完成双窗 DOM 创建、期货双窗 SSE / 股票双窗请求的全部既有逻辑）
        function _scheduleResumeDual(view) {
            const deadline = Date.now() + 15000;
            (function poll() {
                if (!chartData || !chartData.meta) {
                    if (Date.now() > deadline) _resumeFallback();
                    else setTimeout(poll, 250);
                    return;
                }
                try {
                    const wantSub = view.subFreq || getDualSubFreq(view.freq) || '';
                    if (wantSub) dualSubFreq = wantSub;
                    if (window.toggleDualWindow) window.toggleDualWindow();
                } catch(e) {
                    console.error("恢复双窗口失败:", e);
                    _resumeFallback();
                }
            })();
        }

        // 股票单窗恢复加载（含渲染/历史/统计，与冷启动股票路径同参同语义）
        function _loadStockForResume(view) {
            const code = view.symbol, freq = view.freq;
            document.getElementById("loading").classList.remove("hidden");
            updateFreqButtonStates(false);
            updateDateInputType();
            const _seq = _bumpChartActionSeq(); // [N1] 捕获本次操作序号（恢复加载与用户操作竞争时让位）
            fetch("/api/stocks/" + encodeURIComponent(code) + "/analyze?freq=" + freq, { cache: "no-store" })
                .then(resp => { if (!resp.ok) return resp.json().then(e => { throw new Error(e.error || "查询失败"); }); return resp.json(); })
                .then(data => {
                    if (_isChartActionStale(_seq)) return; // [N1] 丢弃过期响应
                    if (!data || !data.meta) throw new Error(data && data.error ? data.error : "API 返回数据缺少 meta 字段");
                    chartData = data;
                    document.getElementById("stock-code-input").value = chartData.meta.symbol;
                    saveHistory(chartData.meta.symbol, chartData.meta.name);
                    document.getElementById("stock-name").textContent = chartData.meta.name;
                    document.getElementById("stock-code").textContent = chartData.meta.symbol;
                    document.title = "缠论分析 - " + chartData.meta.name;
                    let rf = "d";
                    if (data.meta.freq === "5分钟") rf = "5m";
                    else if (data.meta.freq === "30分钟") rf = "30m";
                    else if (data.meta.freq === "15分钟") rf = "15m";
                    else if (data.meta.freq === "周线") rf = "w";
                    currentFreq = rf; lastStockFreq = rf;
                    updateDateInputType(); updateFreqButtonStates(false);
                    viewCount = VIEW_COUNT; adjustViewForSavedPoint();
                    viewOffset = Math.max(0, chartData.klines.length - viewCount);
                    if (chartData.klines.length < viewCount) viewOffset = 0;
                    const lastDate = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
                    document.getElementById("goto-date-input").value = lastDate;
                    updateWeekday(); initialized = true;
                    syncOverlayControls(); updateRestartBtn(); updateDualBtn();
                    render();
                    document.getElementById("loading").classList.add("hidden");
                    document.getElementById("error").classList.add("hidden");
                    generateStats(); loadAnnotations();
                    disconnectRealtime();
                    if (view.dual) _scheduleResumeDual(view);   // 数据就绪后进入双窗
                    saveLastView();
                })
                .catch(err => {
                    if (_isChartActionStale(_seq)) return; // [N1] 过期恢复请求不得触发回退
                    console.error("恢复上次状态失败，回退默认:", err);
                    _resumeFallback();
                });
        }

        // 会话视图入口：按 market + dual 分派到对应既有加载/连接流
        function _restoreView(view) {
            initCanvas(); // 建立图表 canvas 与事件（与冷启动一致，供后续 render 使用）
            document.getElementById("stock-code-input").value = view.symbol;
            document.getElementById("loading").classList.remove("hidden");
            if (view.market === 'futures') {
                // 期货：init 回调内置 chartData/周期/按钮/渲染全套；需双窗时单窗就绪后进入
                lastFuturesFreq = view.freq;
                currentFreq = view.freq;
                updateFreqButtonStates(true);
                updateDateInputType();
                connectRealtimeInit(view.symbol, view.freq);
                if (view.dual) _scheduleResumeDual(view);
            } else {
                // 股票：单窗加载（内部按 view.dual 决定是否进入双窗）
                lastStockFreq = view.freq;
                currentFreq = view.freq;
                _loadStockForResume(view);
            }
            _resumeWatchdog(); // 全局兜底：长时间拿不到数据 → initDefault
        }

        async function init() {
            try {
                // 会话级恢复：仅"刷新当前页"生效（sessionStorage 只在当前标签会话存活）。
                // 冷启动（全新会话）sessionStorage 为空 → 不进入此分支，保持原逻辑（股票单窗口）。
                const sessView = loadLastView();
                if (sessView) {
                    _restoreView(sessView);
                    return;
                }
                // 先尝试从 localStorage 恢复上次状态
                const savedState = loadLastCodeFreq();
                if (savedState) {
                    // 有保存的股票状态，先置空，立即异步加载
                    chartData = null;
                    document.getElementById("stock-code-input").value = savedState.code;
                    // 设置初始周期
                    if (savedState.freq) {
                        currentFreq = savedState.freq;
                        lastStockFreq = savedState.freq;
                    }
                    initCanvas();
                    updateSlider();
                    updateFreqButtonStates(false);
                    updateRestartBtn();
                    updateDualBtn();
                    // 异步加载保存的股票数据
                    document.getElementById("loading").classList.remove("hidden");
                    const _seq = _bumpChartActionSeq(); // [N1] 捕获本次操作序号（恢复加载与用户操作竞争时让位）
                    fetch("/api/stocks/" + encodeURIComponent(savedState.code) + "/analyze?freq=" + savedState.freq, { cache: "no-store" })
                        .then(resp => {
                            if (!resp.ok) throw new Error("恢复失败");
                            return resp.json();
                        })
                        .then(data => {
                            if (_isChartActionStale(_seq)) return; // [N1] 丢弃过期响应
                            // 防御：检查 API 返回数据是否完整
                            if (!data || !data.meta) {
                                const errMsg = data && data.error ? data.error : "API 返回数据缺少 meta 字段";
                                throw new Error("恢复失败: " + errMsg);
                            }
                            chartData = data;
                            saveHistory(savedState.code, data.meta.name);
                            document.getElementById("stock-name").textContent = chartData.meta.name;
                            document.getElementById("stock-code").textContent = chartData.meta.symbol;
                            document.title = "缠论分析 - " + chartData.meta.name;
                            let returnedFreq;
                            if (data.meta.freq === "5分钟") returnedFreq = "5m";
                            else if (data.meta.freq === "30分钟") returnedFreq = "30m";
                            else if (data.meta.freq === "15分钟") returnedFreq = "15m";
                            else if (data.meta.freq === "周线") returnedFreq = "w";
                            else returnedFreq = "d";
                            currentFreq = returnedFreq;
                            lastStockFreq = currentFreq;
                            updateDateInputType();
                            updateFreqButtonStates(false);
                            viewCount = VIEW_COUNT;
                            adjustViewForSavedPoint();
                            viewOffset = Math.max(0, chartData.klines.length - viewCount);
                            if (chartData.klines.length < viewCount) viewOffset = 0;
                            syncOverlayControls();
                            initialized = true;
                            updateRestartBtn();
                            updateDualBtn();
                            const lastDate = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
                            document.getElementById("goto-date-input").value = lastDate;
                            updateWeekday();
                            render();
                            document.getElementById("loading").classList.add("hidden");
                            document.getElementById("error").classList.add("hidden");
                            generateStats();
                            loadAnnotations();
                            // 断开期货SSE（如果有）
                            disconnectRealtime();
                        })
                        .catch(err => {
                            if (_isChartActionStale(_seq)) return; // [N1] 过期恢复请求不得触发回退
                            console.error("恢复上次状态失败，回退到默认:", err);
                            try {
                                let errMsgEl2 = document.getElementById("error-msg");
                                if (errMsgEl2) {
                                    errMsgEl2.innerHTML = "恢复错误: " + (err && err.message ? String(err.message).replace(/</g, "&lt;") : String(err))
                                        + "<br><br><span style='font-size:12px;color:#aaa'>name=" + (err && err.name) + "<br>stack=" + (err && err.stack ? err.stack.replace(/</g, "&lt;") : "无") + "</span>";
                                }
                            } catch (e3) {}
                            // 回退到默认上证指数
                            document.getElementById("stock-code-input").value = "";
                            initDefault();
                        });
                    return;
                }
                // 无保存状态，默认加载上证指数
                initDefault();
            } catch (err) {
                console.error("初始化失败:", err);
                document.getElementById("loading").classList.add("hidden");
                document.getElementById("error").classList.remove("hidden");
            }
        }

        async function initDefault() {
            document.getElementById("loading").classList.remove("hidden");
            try {
                const _seq = _bumpChartActionSeq(); // [N1] 捕获本次操作序号（默认加载与用户操作竞争时让位）
                const resp = await fetch("/api/stocks/" + encodeURIComponent("sh000001") + "/analyze?freq=d", { cache: "no-store" });
                if (!resp.ok) throw new Error("默认加载失败");
                const data = await resp.json();
                if (_isChartActionStale(_seq)) return; // [N1] 丢弃过期响应
                // 防御：检查 API 返回数据是否完整（缺少 meta 时后续 chartData.meta.symbol 会崩溃）
                if (!data || !data.meta) {
                    const errMsg = data && data.error ? data.error : "API 返回数据缺少 meta 字段";
                    throw new Error("首屏数据加载失败: " + errMsg);
                }
                chartData = data;
                document.getElementById("stock-name").textContent = chartData.meta.name;
                document.getElementById("stock-code").textContent = chartData.meta.symbol;
                document.title = "缠论分析 - " + chartData.meta.name;
                initCanvas();
                updateSlider();
                if (chartData.meta.freq === "5分钟") currentFreq = "5m";
                else if (chartData.meta.freq === "30分钟") currentFreq = "30m";
                else if (chartData.meta.freq === "15分钟") currentFreq = "15m";
                else if (chartData.meta.freq === "周线") currentFreq = "w";
                else currentFreq = "d";
                updateDateInputType();
                lastStockFreq = currentFreq;
                updateFreqButtonStates(false);
                viewCount = VIEW_COUNT;
                adjustViewForSavedPoint();
                syncOverlayControls();
                viewOffset = Math.max(0, chartData.klines.length - viewCount);
                if (chartData.klines.length < viewCount) viewOffset = 0;
                initialized = true;
                updateRestartBtn();
                updateDualBtn();
                const lastDate = klineDateToInput(chartData.klines[chartData.klines.length - 1].date, currentFreq);
                document.getElementById("goto-date-input").value = lastDate;
                updateWeekday();
                render();
                document.getElementById("loading").classList.add("hidden");
                document.getElementById("error").classList.add("hidden");
                generateStats();
                loadAnnotations();
            } catch (err) {
                console.error("initDefault 失败:", err);
                // 把错误详情显示到页面上，方便用户直接查看（无需F12）
                try {
                    let errMsgEl = document.getElementById("error-msg");
                    if (errMsgEl) {
                        errMsgEl.innerHTML = "错误: " + (err && err.message ? String(err.message).replace(/</g, "&lt;") : String(err))
                            + "<br><br><span style='font-size:12px;color:#aaa'>name=" + (err && err.name) + "<br>stack=" + (err && err.stack ? err.stack.replace(/</g, "&lt;") : "无") + "</span>";
                    }
                } catch (e2) {}
                document.getElementById("loading").classList.add("hidden");
                document.getElementById("error").classList.remove("hidden");
            }
        }





// ══════════════════════════════════════════════════════════════════
        // [MERGED] AppState 状态访问层
        // 31 个共享状态变量的 getter/setter 访问器 + 8 个引导方法别名。
        // 闭包变量仍为唯一数据源（访问器同源读写，行为零漂移）；本层不新增
        // 任何 window.* 绑定（window API 面冻结），
        // 仅供控制台调试（ChanApp.state.<变量>）。
// ══════════════════════════════════════════════════════════════════
        ChanApp.state = (function() {
            const s = {};
            Object.defineProperties(s, {
                chartData: { get: function(){ return chartData; }, set: function(v){ chartData = v; } },
                showBi: { get: function(){ return showBi; }, set: function(v){ showBi = v; } },
                showFx: { get: function(){ return showFx; }, set: function(v){ showFx = v; } },
                showZs: { get: function(){ return showZs; }, set: function(v){ showZs = v; } },
                showSeg: { get: function(){ return showSeg; }, set: function(v){ showSeg = v; } },
                showBsp: { get: function(){ return showBsp; }, set: function(v){ showBsp = v; } },
                showBiIdx: { get: function(){ return showBiIdx; }, set: function(v){ showBiIdx = v; } },
                bspFilter: { get: function(){ return bspFilter; }, set: function(v){ bspFilter = v; } },
                maPeriods: { get: function(){ return maPeriods; }, set: function(v){ maPeriods = v; } },
                _logScale: { get: function(){ return _logScale; }, set: function(v){ _logScale = v; } },
                _bottomSlots: { get: function(){ return _bottomSlots; }, set: function(v){ _bottomSlots = v; } },
                _volDisplayMode: { get: function(){ return _volDisplayMode; }, set: function(v){ _volDisplayMode = v; } },
                _subBottomSlots: { get: function(){ return _subBottomSlots; }, set: function(v){ _subBottomSlots = v; } },
                currentFreq: { get: function(){ return currentFreq; }, set: function(v){ currentFreq = v; } },
                lastStockFreq: { get: function(){ return lastStockFreq; }, set: function(v){ lastStockFreq = v; } },
                lastFuturesFreq: { get: function(){ return lastFuturesFreq; }, set: function(v){ lastFuturesFreq = v; } },
                isDualWindow: { get: function(){ return isDualWindow; }, set: function(v){ isDualWindow = v; } },
                dualSubData: { get: function(){ return dualSubData; }, set: function(v){ dualSubData = v; } },
                dualSubFreq: { get: function(){ return dualSubFreq; }, set: function(v){ dualSubFreq = v; } },
                viewOffset: { get: function(){ return viewOffset; }, set: function(v){ viewOffset = v; } },
                viewCount: { get: function(){ return viewCount; }, set: function(v){ viewCount = v; } },
                isRealtimeMode: { get: function(){ return isRealtimeMode; }, set: function(v){ isRealtimeMode = v; } },
                realtimeSymbol: { get: function(){ return realtimeSymbol; }, set: function(v){ realtimeSymbol = v; } },
                realtimeFreq: { get: function(){ return realtimeFreq; }, set: function(v){ realtimeFreq = v; } },
                realtimeStartTime: { get: function(){ return realtimeStartTime; }, set: function(v){ realtimeStartTime = v; } },
                realtimeConnected: { get: function(){ return realtimeConnected; }, set: function(v){ realtimeConnected = v; } },
                annotations: { get: function(){ return annotations; }, set: function(v){ annotations = v; } },
                initialized: { get: function(){ return initialized; }, set: function(v){ initialized = v; } },
                _isMirrorMode: { get: function(){ return _isMirrorMode; }, set: function(v){ _isMirrorMode = v; } },
                activeDualWindow: { get: function(){ return activeDualWindow; }, set: function(v){ activeDualWindow = v; } },
                _ctrlPressed: { get: function(){ return _ctrlPressed; }, set: function(v){ _ctrlPressed = v; } },
                _measureRect: { get: function(){ return _measureRect; }, set: function(v){ _measureRect = v; } },
            });
            s.loadOverlaySettings = loadOverlaySettings;
            s.saveOverlaySettings = saveOverlaySettings;
            s.syncOverlayControls = syncOverlayControls;
            s.getShowMa = getShowMa;
            s.saveLastState = saveLastState;
            s.loadLastCodeFreq = loadLastCodeFreq;
            s.init = init;
            s.initDefault = initDefault;
            return s;
        })();


// ══════════════════════════════════════════════════════════════════
        // [EXEC] 引导执行序列 —— 顶层执行语句保持原文件相对顺序
        //（事件监听注册顺序影响同名事件派发序，禁止重排）
// ══════════════════════════════════════════════════════════════════

        // 启动时加载保存的设置
        loadOverlaySettings();
        _drawRestore();   // 恢复上次重启前的画线（按 symbol|freq 分图）
        // 首屏即与自动下单侧的生效值对齐：GET 只读回填，**不推送**（打开页面不该
        // 改动引擎策略）。缺失后端/接口不可达时保留本地显示，不阻断看图。
        syncBspFilterFromTrader();

        initCoordSystemRadio();

        // 流通市值过滤输入框（设置抽屉）：change 即持久化，不设 window 绑定（window 面冻结）
        (function() {
            var mcInput = document.getElementById("scan-min-float-mc");
            if (!mcInput) return;
            if (_scanMinFloatMcServer !== null) mcInput.placeholder = String(_scanMinFloatMcServer);
            if (!mcInput.value && _scanMinFloatMc !== null) mcInput.value = String(_scanMinFloatMc);
            mcInput.addEventListener("change", function() {
                // 清空输入框 = 回到「未配置」：删掉持久值，后续请求不带参（后端默认值生效）
                var raw = (mcInput.value || "").trim();
                if (raw === "") {
                    _scanMinFloatMc = null;
                    try { localStorage.removeItem("scan_min_float_mc"); } catch(e) {}
                    return;
                }
                var v = parseFloat(raw);
                if (isNaN(v) || v < 0) v = 0;
                _scanMinFloatMc = v;
                try { localStorage.setItem("scan_min_float_mc", String(v)); } catch(e) {}
            });
        })();

        // RSI 阈值输入框（设置抽屉）：成对校验（0 < 超卖 < 超买 < 100），change 即持久化。
        //   留空 = 该侧用默认（删持久值；扫描请求不带参，后端默认生效）——与流通市值
        //   过滤同一套「未配置」语义。合法变更后 _applyRsiThresholds() + render()：
        //   副图参考线 / 纵轴档位 / 分段着色即时跟随；扫描侧由下次扫描随请求携带
        //   （参数随请求走，不推送全局——多网页互不覆盖，同 page_index_code 契约）。
        (function() {
            var overInput = document.getElementById("rsi-threshold-over");
            var underInput = document.getElementById("rsi-threshold-under");
            if (!overInput || !underInput) return;
            // placeholder = 默认值（引用常量，不写第二遍数字）
            overInput.placeholder = String(RSI_DEFAULT_OVER);
            underInput.placeholder = String(RSI_DEFAULT_UNDER);

            function _readStored(key) {
                try {
                    var raw = localStorage.getItem(key);
                    if (raw === null) return null;
                    var v = parseFloat(raw);
                    return isNaN(v) ? null : v;
                } catch (e) { return null; }
            }
            function _writeStored(key, v) {
                try {
                    if (v === null) localStorage.removeItem(key);
                    else localStorage.setItem(key, String(v));
                } catch (e) {}
            }
            // 成对判据：0 < 超卖 < 超买 < 100（与后端 scan_one 的防御校验同一口径）
            function _rsiPairOk(o, u) { return o > u && o < 100 && u > 0; }
            function _syncRsiInputs() {
                overInput.value = (_rsiOverUser === null) ? "" : String(_rsiOverUser);
                underInput.value = (_rsiUnderUser === null) ? "" : String(_rsiUnderUser);
            }
            // 启动载入：两侧独立回退默认后成对校验；组合非法（异常数据）整体不应用
            (function _loadRsiThresholds() {
                var o = _readStored("scan_rsi_overbought");
                var u = _readStored("scan_rsi_oversold");
                var eo = (o === null) ? RSI_DEFAULT_OVER : o;
                var eu = (u === null) ? RSI_DEFAULT_UNDER : u;
                if (!_rsiPairOk(eo, eu)) return;
                _rsiOverUser = o;
                _rsiUnderUser = u;
                _applyRsiThresholds();
            })();
            function _commitRsiThresholds() {
                var rsO = (overInput.value || "").trim();
                var rsU = (underInput.value || "").trim();
                var o = (rsO === "") ? RSI_DEFAULT_OVER : parseFloat(rsO);
                var u = (rsU === "") ? RSI_DEFAULT_UNDER : parseFloat(rsU);
                if (isNaN(o) || isNaN(u) || !_rsiPairOk(o, u)) {
                    showToast("RSI 阈值不合法：需满足 0 < 超卖 < 超买 < 100");
                    _syncRsiInputs();
                    return;
                }
                _rsiOverUser = (rsO === "") ? null : o;
                _rsiUnderUser = (rsU === "") ? null : u;
                _writeStored("scan_rsi_overbought", _rsiOverUser);
                _writeStored("scan_rsi_oversold", _rsiUnderUser);
                _applyRsiThresholds();
                render();
            }
            _syncRsiInputs();
            overInput.addEventListener("change", _commitRsiThresholds);
            underInput.addEventListener("change", _commitRsiThresholds);
        })();

        // Esc键逐层收起浮层：设置抽屉 → 扫描模式对话框 → 区间选择 → 扫描面板最小化
        //   （2026-10-13 追加后两层；一次 Esc 只收最上面一层，故每层处理完 return。
        //    末层做「最小化」而不是「关闭」：关闭会清后端扫描缓存，属不可逆动作，
        //    必须显式点 ×）
        document.addEventListener('keydown', function(e) {
            if (e.key === 'Escape') {
                // 测量框最靠上（直接画在图上）⇒ 一次 Esc 先收它
                if (_measureRect) {
                    _measureRect = null;
                    render();
                    return;
                }
                // 「保存到自选」备注对话框最靠上（弹在扫描面板之上）⇒ 先收它
                var noteDlg = document.getElementById("ths-note-dialog");
                if (noteDlg && noteDlg.classList.contains("show")) {
                    thsNoteDialogCancel();
                    return;
                }
                var drawer = document.getElementById("bsp-filter-dialog");
                if (drawer.classList.contains("show")) {
                    closeBspSettings();
                    return;
                }
                var scanDlg = document.getElementById("scan-mode-dialog");
                if (scanDlg.classList.contains("show")) {
                    scanModeDialogCancel();
                    return;
                }
                if (_rangeSelect.mode === 'SELECTED_A') {
                    _rangeSelect = { mode: 'IDLE', startIdx: null, startFreq: null, startSymbol: null };
                    showToast("区间选择已取消");
                    render();
                    return;
                }
                var scanPanel = document.getElementById("scan-panel");
                if (scanPanel && scanPanel.classList.contains("show")
                        && !scanPanel.classList.contains("minimized")) {
                    _applyScanMinimized(true);
                }
            }
        });

        // Del 键删除选中的画线（输入框聚焦时不拦截，避免干扰日期/代码输入）
        document.addEventListener('keydown', function(e) {
            if (e.key !== 'Delete' && e.key !== 'Backspace') return;
            const t = e.target;
            if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
            if (_drawMode && _drawSelected) { deleteSelectedDraw(); e.preventDefault(); }
        });

        document.addEventListener('keyup', function(e) {
            // 兜底：松开Ctrl时清除红框（onMouseMove用e.ctrlKey是主要检测路径）
            if (e.key === 'Control' && isDualWindow) {
                _ctrlPressed = false;
                dualRedRange = null;
                dualShowNewZs = false;
                dualNewZsData = null;
                renderTop();
            }
        });


        document.addEventListener("click", function(e) {
            if (!e.target.closest(".stock-input")) {
                document.getElementById("stock-history").classList.remove("show");
            }
        });

        // 页面关闭时清理 SSE
        window.addEventListener('beforeunload', function() {
            disconnectRealtime();
        });

        (function() {
            const slider = document.getElementById("range-slider");
            const track = document.getElementById("slider-track");
            const win = document.getElementById("slider-window");
            const handleLeft = document.getElementById("slider-handle-left");
            const handleRight = document.getElementById("slider-handle-right");
            let sliderDragging = false;
            let dragType = null;
            let dragStartX = 0, dragStartOffset = 0, dragStartCount = 0, dragStartRightEdge = 0;

            // 获取当前激活窗口的 data
            function getActiveData() {
                if (isDualWindow && activeDualWindow === 'sub' && dualSubData) {
                    return dualSubData;
                }
                return chartData;
            }
            // 获取当前激活窗口的 viewOffset
            function getActiveViewOffset() {
                if (isDualWindow && activeDualWindow === 'sub') {
                    return dualSubViewOffset;
                }
                return viewOffset;
            }
            // 设置当前激活窗口的 viewOffset
            function setActiveViewOffset(v) {
                if (isDualWindow && activeDualWindow === 'sub') {
                    dualSubViewOffset = v;
                } else {
                    viewOffset = v;
                }
            }
            // 获取当前激活窗口的 viewCount
            function getActiveViewCount() {
                if (isDualWindow && activeDualWindow === 'sub') {
                    return dualSubViewCount;
                }
                return viewCount;
            }
            // 设置当前激活窗口的 viewCount
            function setActiveViewCount(v) {
                if (isDualWindow && activeDualWindow === 'sub') {
                    dualSubViewCount = v;
                } else {
                    viewCount = v;
                }
            }
            // 渲染当前激活窗口
            function renderActive() {
                updateActiveWindowClass();
                if (isDualWindow && activeDualWindow === 'sub') {
                    // 直接渲染下面窗口，跳过 updateDualNewZs() 避免滑块操作时误清除红框新中枢
                    if (!dualSubData || !subCtx) return;
                    const _savedCanvas = canvas, _savedCtx = ctx;
                    canvas = subCanvas; ctx = subCtx;
                    window._isRenderingBottom = true;
                    _renderChart(dualSubData, dualSubFreq, dualSubViewOffset, dualSubViewCount,
                        dualSubMouseX, dualSubMouseY, dualHighlightRange, dualRedRange);
                    window._isRenderingBottom = false;
                    canvas = _savedCanvas; ctx = _savedCtx;
                } else if (isDualWindow) {
                    renderTop();
                } else {
                    render();
                }
            }

            function getSliderInfo() {
                const data = getActiveData();
                const totalKlines = data ? data.klines.length : 1;
                const trackWidth = track.clientWidth;
                return { totalKlines, trackWidth };
            }

            handleLeft.addEventListener("mousedown", function(e) {
                e.preventDefault(); e.stopPropagation();
                sliderDragging = true; dragType = "left";
                dragStartX = e.clientX; dragStartCount = getActiveViewCount();
                dragStartRightEdge = getActiveViewOffset() + getActiveViewCount();
            });
            handleRight.addEventListener("mousedown", function(e) {
                e.preventDefault(); e.stopPropagation();
                sliderDragging = true; dragType = "right";
                dragStartX = e.clientX; dragStartCount = getActiveViewCount();
                dragStartOffset = getActiveViewOffset();
            });
            win.addEventListener("mousedown", function(e) {
                e.preventDefault(); e.stopPropagation();
                sliderDragging = true; dragType = "window";
                dragStartX = e.clientX; dragStartOffset = getActiveViewOffset();
            });
            track.addEventListener("mousedown", function(e) {
                const data = getActiveData();
                if (!data) return;
                e.preventDefault();
                const rect = track.getBoundingClientRect();
                const ratio = (e.clientX - rect.left) / rect.width;
                const totalKlines = data.klines.length;
                const vc = getActiveViewCount();
                const newOffset = ratio * totalKlines - vc / 2;
                setActiveViewOffset(Math.max(0, Math.min(totalKlines - vc, newOffset)));
                renderActive();
            });

            document.addEventListener("mousemove", function(e) {
                if (!sliderDragging || !getActiveData()) return;
                const { totalKlines, trackWidth } = getSliderInfo();
                if (trackWidth <= 0) return;
                const dx = e.clientX - dragStartX;
                const dk = (dx / trackWidth) * totalKlines;

                let vc = getActiveViewCount();
                let vo = getActiveViewOffset();
                if (dragType === "left") {
                    const newCount = Math.round(Math.max(3, Math.min(totalKlines, dragStartCount - dk)));
                    vc = newCount;
                    vo = Math.max(0, Math.round(dragStartRightEdge - vc));
                } else if (dragType === "right") {
                    const newCount = Math.round(Math.max(3, Math.min(totalKlines, dragStartCount + dk)));
                    const maxOffset = totalKlines - newCount;
                    vc = newCount;
                    vo = Math.min(vo, Math.max(0, maxOffset));
                } else if (dragType === "window") {
                    const newOffset = dragStartOffset + dk;
                    const maxOffset = totalKlines - vc;
                    vo = Math.max(0, Math.min(newOffset, maxOffset));
                }
                vc = Math.round(vc);
                vo = Math.round(vo);
                setActiveViewCount(vc);
                setActiveViewOffset(vo);
                renderActive();
            });

            document.addEventListener("mouseup", function() {
                sliderDragging = false; dragType = null;
            });
        })();

        // 关闭右键菜单（点击其他地方）
        document.addEventListener("click", function(e) {
            const menu = document.getElementById("annotation-menu");
            if (!menu.contains(e.target)) {
                menu.classList.remove("show");
            }
        });

        // ══════════════════════════════════════════════════════════════
        // [COMPONENT] AutoOrderService —— 自动下单开关（期货实时页顶部）
        // 状态源：GET  /api/trader/auto-order/status（轮询 5s）
        //   开：POST  /api/trader/auto-order/on   → 拉起引擎子进程
        //   关：POST  /api/trader/auto-order/off  → 停信号 + 运行态持仓离场（平今/平昨→空仓）、锁仓态保持
        // 仅在期货实时模式下显示（与"实时"徽标同步显隐）。
        // ══════════════════════════════════════════════════════════════
        let autoOrderBusy = false;        // 请求进行中（防连点）
        let autoOrderPollTimer = null;
        let autoOrderWorker = null;       // 轮询 Worker（后台标签不被节流；创建失败回退主线程定时器）
        // 异常退出探测的「上膛」标志（2026-10-09 明确语义）：true = 本页绑定**曾是**
        // 运行中 ⇒ 之后连续两拍不在跑才提示；null = 撤膛（用户主动起停、或已提示过一次）。
        // 由 _detectAutoOrderExit 与 onAutoOrderToggle 维护；调用方不要再用 running 覆盖。
        let autoOrderPrevRunning = null;
        // 连续「不在跑」拍数（2026-10-09 加）：异常退出提示的复核计数，防单拍瞬态假报
        let autoOrderNotRunningStreak = 0;
        let autoOrderLastLog = null;      // 引擎日志路径（异常退出提示用）
        let autoOrderLastOn = null;       // 上次轮询的开关态（状态变化时打控制台）
        let autoOrderRunning = false;     // 引擎进程是否运行中（切换合约/周期的 guard 依据）
        // 水位 / 冷却**按实例键控**（§3.10.4；实例键 = 登录方式 + 品种键，
        // 由 applyAutoOrderStatus 打进合并元素的 _instLabel，品种互斥 ⇒ 唯一）。
        // 为什么不能是单值：合并队列会把 A、B 两实例的告警按 ts 混在一起，单值
        // 水位一旦被 A 的高 ts 推到 100，B 实例稍后（后端瞬时读库失败那一轮没被
        // 读到）才出现的低 ts 新告警就被判成"旧闻"→ 既不弹框，又被随后的
        // ack 广播从库里清掉，**不可恢复**。冷却同理：键只带 code 会让"同 code
        // 的另一个实例"在 5 分钟内被静默 continue（连 console 都没有）。
        const autoOrderSeenAlertTs = {};  // 实例键 → 告警水位（<= 它的一律不再弹）
        const autoOrderSeenToastTs = {};  // 实例键 → 轻提示水位
        const autoOrderAlertCool = {};    // "实例键|code" → 上次弹框时刻（同因防连弹）
        const AUTO_ORDER_ALERT_COOL_MS = 5 * 60 * 1000;
        let autoOrderAlertAckHold = 0;    // 未确认的严重告警水位：>0 = 弹框还没关，暂缓 ack
        // 运行态保护价分段线（2026-09-28 改版：单线 → 分段阶梯）：
        //   runSegs = null（空仓/锁仓/引擎未下发段）→ 不画；非空 = segments 数组
        //   （每段 {phase, price, start_date, end_date}），每次轮询由 calcRunSegments
        //   重算，签名变化才触发整图重绘；aoRunSnap 缓存标签所需的 run 字段
        //   （r / anchor / side / wlr），与段列表同帧更新防错位。
        let runSegs = null;
        let runSegSig = null;
        let aoRunSnap = null;

        // ══════════════════════════════════════════════════════════════
        // 未标定品种置灰（2026-09-14 第 6 批）
        //   看行情**不设**品种限制（搜索/解析走全表别名表，见 AppChart.search_stocks）；
        //   品种约束只落在**下单侧**：不在下单白名单的品种把开关置灰 + 一行说明，
        //   让用户在"点之前"就知道不能下单，而不是点一下被弹框。
        //   ⚠️ 这是**体验优化，不是安全前置** —— 安全由 /auto-order/on 的启动拦截 +
        //      Engine 权威闸门覆盖。判定口径与开启路径**同一来源**
        //      （/api/trader/product-check），所以两边永不漂移。
        //   ⚠️ 只置灰**下单开关**，绝不用它去限制行情搜索 —— 那会退回
        //      "消费端加过滤"的旧做法（实测有 4 条绕过点，当天即被撤销）。
        // ══════════════════════════════════════════════════════════════
        let autoOrderTradable = { allowed: true, message: '', products: [] };
        let autoOrderTradableFor = null;   // 上面的状态对应哪个品种（防异步竞态贴错标签）

        function applyAutoOrderTradableUI() {
            const wrap = document.getElementById('auto-order-wrap');
            if (!wrap) return;
            const checkbox = document.getElementById('auto-order-checkbox');
            const hint = document.getElementById('auto-order-hint');
            // 引擎运行中**不置灰**：否则用户点不动开关、关不掉正在跑的引擎。
            const off = !autoOrderTradable.allowed && !autoOrderRunning;
            wrap.classList.toggle('disabled', off);
            // 请求进行中时开关的 disabled 由 onAutoOrderToggle 管，别抢
            if (checkbox && !autoOrderBusy) checkbox.disabled = off;
            if (hint) hint.textContent = off ? '该品种不支持自动下单' : '';
            if (off) {
                const list = autoOrderTradable.products.join(' / ');
                wrap.title = '该品种不支持自动下单\n\n' + (autoOrderTradable.message || '')
                    + (list ? '\n\n当前支持：' + list : '');
            }
        }

        async function refreshAutoOrderTradable() {
            const sym = realtimeSymbol;
            if (!sym) return;
            const chk = await checkSymbolTradable(sym);
            // 竞态：等待期间用户又换了品种 → 本次结果作废
            if (sym !== realtimeSymbol) return;
            autoOrderTradable = chk;
            autoOrderTradableFor = sym;
            applyAutoOrderTradableUI();
            // 品种键到位 → 立刻补一拍状态。本页绑定按品种键匹配
            // （matchAutoOrderInstance），而换品种后的首拍 status 轮询可能早于
            // 本次解析返回 —— 不补这一拍就会出现一个轮询周期（5s）的 bound=null，
            // autoOrderRunning 假 false → 切合约/切周期的守卫放行。
            pollAutoOrderStatus();
            if (!chk.allowed) {
                console.info('[auto-order] 品种未标定，开关已置灰: ' + sym
                    + '  ' + chk.message);
            }
        }

        // 开关随"实时"徽标显隐：仅期货实时模式展示
        function syncAutoOrderWrap() {
            const wrap = document.getElementById('auto-order-wrap');
            if (!wrap) return;
            const show = !!(isRealtimeMode && realtimeSymbol);
            wrap.classList.toggle('visible', show);
            if (show) {
                if (autoOrderTradableFor !== realtimeSymbol) {
                    // 换品种 → 先按"放行"渲染（不让旧品种的灰态残留），
                    // 再异步问后端纠偏。接口挂了 = 放行，与开启路径同一降级方向：
                    // 置灰只是提示，**绝不能因为查询失败就把开关卡死在灰态**。
                    autoOrderTradable = { allowed: true, message: '', products: [] };
                    applyAutoOrderTradableUI();
                    refreshAutoOrderTradable();
                }
                pollAutoOrderStatus();
            } else {
                // 隐藏时复位，避免灰态/说明残留在下一个品种上
                autoOrderTradable = { allowed: true, message: '', products: [] };
                autoOrderTradableFor = null;
                applyAutoOrderTradableUI();
            }
        }

        // 单次请求超时（主线程版；Worker 源码字符串内另有一份同名实现 ——
        // 两个作用域无法共享代码，只能各写一份，改时必须同步）。
        // 为什么必须有：fetch 默认**永不超时**，服务端万一 hang 住，上一轮
        // fetch 永远 pending 也不会自己结束 —— 轮询活着但永远没有下一拍。
        // ⚠️ 它只治"请求挂起"这一种失效，对 2026-09-24 那个"弹窗不弹/账本不刷"
        // **无效**：那次的根因在 Worker 里的相对 URL（见 AO_WORKER_SRC._statusUrl），
        // 请求根本没发出去，超时器永远等不到要等的东西。
        function _timeoutedFetch(url) {
            if (typeof AbortController === 'undefined') {
                return fetch(url, { cache: 'no-store' });
            }
            const ctl = new AbortController();
            const killer = setTimeout(function () { ctl.abort(); }, 8000);
            return fetch(url, { cache: 'no-store', signal: ctl.signal })
                .finally(function () { clearTimeout(killer); });
        }

        async function pollAutoOrderStatus() {
            try {
                const resp = await _timeoutedFetch('/api/trader/auto-order/status');
                if (!resp.ok) {
                    console.warn('[auto-order] status HTTP ' + resp.status);
                    return;
                }
                applyAutoOrderStatus(await resp.json());
            } catch (e) {
                console.warn('[auto-order] 轮询失败: ' + e.message);
            }
        }

        // 单段隔离执行器（2026-09-24）：状态应用里的每一段（开关 / 提示 /
        // 账本 / 保护价线）各自独立 —— 一段抛错只丢那一段，**不再连环停摆**。
        // 背景：原来各段裸跑在同一个回调里，任何一段抛异常，排在后面的段
        // 全部不执行且页面无提示（静默失效）；分段 + console.error 后，谁挂了
        // 一眼可见，其余段照常工作。
        // ⚠️ 定位边界：它保证的是「拿到数据之后」各段不互相拖累，属**可观测性**
        // 改造；「弹窗不弹 / 账本不刷」那次的根因在更上游 —— Worker 里的相对
        // URL 让轮询根本拿不到数据（见 AO_WORKER_SRC._statusUrl）。分段隔离
        // 对拿不到数据这一层无能为力，别把它当那次问题的修复。
        function _aoSafe(segName, fn) {
            try {
                fn();
            } catch (e) {
                console.error('[auto-order] ' + segName + ' 段执行失败: ', e);
            }
        }

        // 状态应用（poll 与后台 Worker 共用）。轮询本体已移到 Web Worker
        // （ao-poll-worker.js）：后台标签的主线程 setInterval 会被 Chrome
        // intensive throttling 节流到 ~1 次/分钟（页面隐藏 ≥5 分钟），Worker
        // 内定时器不受该节流，收到的消息任务也不被节流 —— 右下角系统通知
        // 因此恢复秒级（2026-09-23）。
        // 顶部「当前登录方式」徽标（2026-09-28）：跑起来之后一眼能看出连的是
        //   SimNow 还是实盘。此前完全看不出来 —— 只能翻 gateway.log 或去猜 .env，
        //   比"切换不方便"更容易出事（以为在仿真，其实在真钱上跑）。
        function renderAutoOrderLink(view, running) {
            const el = document.getElementById('auto-order-label');
            if (!el) return;
            const cur = (view && view.current) ? String(view.current) : '';
            const mkt = (view && view.market) ? String(view.market) : '';
            if (!cur || !running) {
                el.textContent = '自动下单';
                el.className = 'auto-order-label';
                el.title = '';
                return;
            }
            const isLive = (cur === 'live');
            if (isLive) {
                el.textContent = mkt || '实盘';
                el.className = 'auto-order-label live';
                el.title = '当前登录方式：' + (mkt || '实盘') + ' 实盘 —— 真实资金，成交即扣款';
            } else {
                el.textContent = 'SimNow';
                el.className = 'auto-order-label simnow';
                el.title = '当前登录方式：SimNow 仿真 —— 资金与成交均为模拟';
            }
        }

        // 子进程退出码 → 一句人话。只解释能一眼定性的机器级原因，其余原样给码：
        //   0xC0000005 访问违例（硬崩溃，Traceback 都来不及写）→ 日志尾部为空时
        //              这正是"为什么连日志都没有"的答案；
        //   0xC0000135 DLL 加载失败（Python / 依赖启动即挂）。
        // 后端逐实例带出 exit_rc（§3.2）；取不到就返回空串，不猜。
        function _rcHint(rc) {
            if (rc === null || rc === undefined || rc === '') return '';
            const n = Number(rc);
            if (isNaN(n)) return '';
            const u = n >>> 0;
            if (u === 0xC0000005) return '0xC0000005（访问违例：硬崩溃，异常栈都来不及写）';
            if (u === 0xC0000135) return '0xC0000135（DLL 加载失败：Python / 依赖启动即挂）';
            return (n === 0) ? '0（干净返回，非崩溃）'
                : ('0x' + u.toString(16).toUpperCase());
        }

        // 本页品种键（"KQ.m@CFFEX.IF" / "IF2609" / 别名 → "IF"）。
        // 前端**不复制**归一规则（剥合约月份、大小写）：那份规则的唯一来源是
        // Trading/Infra/Product.parse_product_key，出口是 /api/trader/product-check
        // 回带的 product（与"开启自动下单"的启动闸门同一实现）。前端再写一份
        // 必然与后端漂移 —— 品种白名单两处各写一遍就是这么出的事。
        // 取不到时返回 ''（首次轮询早于该请求返回 / 非白名单品种 → 后端给空串），
        // 调用方退回"合约全等"的老口径，绝不因为拿不到键而丢掉绑定。
        function autoOrderPageKey() {
            if (autoOrderTradableFor !== realtimeSymbol) return '';
            return (autoOrderTradable && autoOrderTradable.product) || '';
        }

        // 本页品种对应的实例（品种键优先、合约全等兜底）。
        // runningOnly=true → 本页绑定实例（开关/守卫依据，§3.7）；
        // runningOnly=false → 本页品种那个实例，不论在跑（退出弹窗要取它自己的
        //   逐实例投影 log_tail / exit_rc，见 §3.2 instances[]）。
        // 为什么必须按**品种键**绑：实例键就是品种键，而本页代码是"合约写法"。
        // 另一标签页把同一品种写成 CFFEX.IF2609 / IF2609 / 小写主连时，
        // 合约全等找不着实例 → bound=null → running 假 false → 切合约/切周期
        // 守卫放行（引擎还在跑，保护失效）；开关也会显示"关"、accepted 被丢弃。
        function matchAutoOrderInstance(insts, runningOnly) {
            const list = insts || [];
            const key = autoOrderPageKey();
            for (let i = 0; i < list.length; i++) {
                const it = list[i] || {};
                if (runningOnly && !it.running) continue;
                if (key && it.instance_key === key) return it;
                // 兜底：品种键未知（旧后端 / 本轮 product-check 未回 / 解析不出），
                // 或后端合成的实例键就是原样 symbol（旧后端无 instances[] 时）。
                if (realtimeSymbol && it.symbol === realtimeSymbol) return it;
            }
            return null;
        }

        // 异常退出探测（2026-10-09 从 applyAutoOrderStatus 内联块抽成独立函数）：
        //   ① 误报防线（用户反馈「选复盘时弹『交易引擎已退出!』，可引擎还在跑、
        //      刷新页面又显示开启」）：本页绑定靠**品种键**（pageKey 入参）。
        //      init 重解析 symbol / 换代码后的头几拍，autoOrderTradableFor !==
        //      realtimeSymbol ⇒ 键为空串 ⇒ bound 必为 null ⇒ running 假 false。
        //      故：键为空的一拍**不作结论**（只 console 记一笔）；且必须
        //      「本页绑定曾是运行中（上膛）→ 连续两拍不在跑」才提示 —— 单拍瞬态
        //      （绑定空窗 / 后端读库瞬时失败）不再假报。真崩溃会持续「不在跑」，
        //      照常提示，判别力未削弱。
        //   ② 状态语义（随之明确）：autoOrderPrevRunning = **上膛**（本页绑定曾是
        //      运行中），不再是「上一拍的原值」—— 后者每拍被覆盖，复核计数永远到不了
        //      2，真崩溃会被漏报。用户主动起停（onAutoOrderToggle 成功路径）复位为
        //      null = 撤膛，所以主动关闭绝不会被报成异常退出。
        //   ③ 抽成函数后门禁可按**函数名**锚点抽取 + node 真执行（见
        //      Test/test_ao_multi_instance_frontend.py），不再锚在一行内联条件上。
        function _detectAutoOrderExit(running, pageInst, bound, data, pageKey) {
            if (running) {                    // 本页绑定运行中 → 上膛
                autoOrderPrevRunning = true;
                autoOrderNotRunningStreak = 0;
                return false;
            }
            if (!pageKey) {                   // 绑定未知 ⇒ 结论不可信，不计数也不撤膛
                console.warn('[auto-order] 本页绑定未知（品种键未就位），本轮不作退出判断');
                return false;
            }
            autoOrderNotRunningStreak += 1;
            if (autoOrderBusy || autoOrderPrevRunning !== true
                    || autoOrderNotRunningStreak < 2) {
                return false;
            }
            autoOrderPrevRunning = false;     // 只报一次，避免每拍重复弹
            // 日志来源 = **本页品种那个实例**自己的逐实例投影（§3.2 instances[]）。
            // 不能只用顶层 log_tail：顶层那份只覆盖"最近一次操作"的那个实例，
            // 退出的不是它时（多实例：后启的 AU 在跑、IF 崩了）正文会退化成
            // "（日志文件不存在或为空）"+"完整日志：（未知）"，等于没提示。
            const _pi = pageInst || bound || null;
            const tail = (_pi && _pi.log_tail) || data.log_tail || '';
            const lf = (_pi && _pi.log_file) || data.log_file || null;
            const rcTxt = _rcHint(_pi ? _pi.exit_rc : undefined);
            console.warn('[auto-order] 交易引擎已退出，日志尾部:\n' + tail);
            showAlert('交易引擎已退出！\n\n交易引擎日志尾部（末 12 行）：\n'
                + (tail || '（本轮未取到日志内容：逐实例投影缺失，日志文件本身见下方路径）')
                + (rcTxt ? '\n\n子进程退出码：' + rcTxt : '')
                + '\n\n完整日志：' + (lf || '（未知）'));
            return true;
        }

        function applyAutoOrderStatus(data) {
            const checkbox = document.getElementById('auto-order-checkbox');
            if (!checkbox) return;
            // 多实例（§3.7）：instances[] = 全部托管实例；本页绑定 = 当前页面
            // 品种的运行中实例（品种互斥保证至多一个，§3.10.2）。旧后端无
            // instances[] 时，用顶层字段合成一个实例（渐进兼容）。
            const insts = Array.isArray(data.instances) ? data.instances
                : (data.symbol ? [{
                    symbol: data.symbol, freq: data.freq, running: !!data.running,
                    link: data.link || '', pid: data.pid,
                    log_file: data.log_file || null,
                    instance_key: data.symbol,
                    auto_order: data.auto_order || null,
                }] : []);
            const bound = matchAutoOrderInstance(insts, true);
            // 本页品种那个实例（含已退出的）：退出弹窗按它取日志尾部/退出码
            const pageInst = bound || matchAutoOrderInstance(insts, false);
            const running = !!bound;   // 本页品种有运行中实例（切换守卫依据，§3.7）
            // 链路视图顺手缓存：开关点击时不必为拿选项再发一次状态请求
            if (data.link_view) autoOrderLinkInfo = data.link_view;
            // 徽标跟随本页绑定的实例：current 覆写为该实例的登录方式
            const boundView = bound
                ? Object.assign({}, data.link_view || {}, { current: bound.link })
                : data.link_view;
            renderAutoOrderLink(boundView, running);
            const ao = bound ? (bound.auto_order || null) : null;
            const enabled = !!(ao && ao.enabled);
            const on = running && enabled;
            autoOrderRunning = running;   // 本页品种有运行中实例（切换守卫依据）
            // 状态变化 → 控制台输出完整信息（定位"自动关闭"问题）
            if (on !== autoOrderLastOn) {
                console.info('[auto-order] 状态: ' + (on ? '开' : '关')
                    + '  running=' + running + '  enabled=' + enabled
                    + '  pid=' + (bound ? bound.pid : null)
                    + '  link=' + (bound ? bound.link : '-')
                    + '  symbol=' + (bound ? bound.symbol + '/' + bound.freq : '-'));
                autoOrderLastOn = on;
            }
            const dot = document.getElementById('auto-order-dot');
            if (dot) { dot.classList.toggle('on', on); dot.classList.toggle('off', !on); }
            if (!autoOrderBusy) checkbox.checked = on;
            const posN = (ao && typeof ao.positions_n === 'number') ? ao.positions_n : 0;
            const aoState = (ao && ao.account_state) || '';
            const lockedN = (aoState === 'locked' && ao && ao.positions_n)
                ? ao.positions_n : 0;
            const aoRun = (ao && ao.run) || null;
            // 告警/轻提示合并（§3.10.4）：全部运行中实例的队列合并弹出，
            // 每条带实例前缀（"[仿真 IF]"）——多实例下只看本页会漏另一引擎的风险。
            const aoAlerts = [];
            const aoToasts = [];
            insts.forEach(function (i) {
                if (!i.running || !i.auto_order) return;
                const lb = (i.link === 'live' ? '实盘' : '仿真') + ' '
                    + (i.instance_key || i.symbol || '');
                (Array.isArray(i.auto_order.alerts) ? i.auto_order.alerts : [])
                    .forEach(function (a) {
                        aoAlerts.push(Object.assign({}, a, {
                            msg: (a.msg ? '[' + lb + '] ' + a.msg : a.msg),
                            _instLabel: lb }));
                    });
                (Array.isArray(i.auto_order.toasts) ? i.auto_order.toasts : [])
                    .forEach(function (t) {
                        aoToasts.push(Object.assign({}, t, {
                            msg: (t.msg ? '[' + lb + '] ' + t.msg : t.msg),
                            _instLabel: lb }));
                    });
            });
            const wrap = document.getElementById('auto-order-wrap');
            if (wrap && !wrap.classList.contains('disabled')) {
                const stateLabel = { flat: '空仓', locked: '锁仓', running: '运行' }[aoState]
                    || '未知';
                const netV = (ao && typeof ao.net_volume === 'number') ? ao.net_volume : 0;
                let tip;
                if (!bound) {
                    tip = '交易引擎：本页品种（' + (realtimeSymbol || '-') + '）无运行中实例';
                } else {
                    tip = '交易引擎：运行中（' + (bound.link === 'live' ? '实盘' : 'SimNow')
                        + ' · ' + (bound.instance_key || bound.symbol) + '）';
                    tip += '，账户状态：' + stateLabel
                        + (aoState === 'running' ? '（净敞口 ' + (netV > 0 ? '+' : '') + netV + ' 手）' : '');
                    if (bound.symbol) tip += '，' + bound.symbol + '/' + (bound.freq || '5m');
                    if (posN) tip += '，持仓 ' + posN + ' 手（已锁仓 ' + lockedN + '）';
                    // run = 当前这段敞口的风控锚与出场计划（后端 auto_order.run）：
                    // 与图上保护价线**同口径**：run 属于另一张图（切了品种 / 周期）
                    // 时，这些价对当前品种毫无意义 —— 线上不画，文字也不该报
                    // （2026-09-29 用户拍板）。
                    const _tipMeta = chartData && chartData.meta ? chartData.meta : null;
                    if (aoRun && _tipMeta && aoRun.symbol === _tipMeta.symbol
                        && aoRun.freq === currentFreq) {
                        tip += '；本段风控锚 ' + fmtPx(aoRun.anchor)
                            + '，止损 ' + fmtPx(aoRun.stop)
                            + '（' + aoRun.name + '）';
                    }
                    if (aoAlerts.length) tip += '；未确认告警 ' + aoAlerts.length + ' 条';
                    if (bound.log_file) tip += '，日志=' + bound.log_file;
                }
                tip += '；关闭时，锁仓或平仓（平今/昨）';
                wrap.title = tip;
            }
            // 半残数据防线（2026-09-24）：绑定实例在跑但 auto_order 投影缺失
            //   （后端读库瞬时失败被吞成 null）时，enabled=false 会把**用户开关
            //   重置成关**、账本被刷成空态 —— 比跳过这一轮糟糕得多。
            //   打 warn 跳过本轮，下轮轮询自然重试。
            if (running && !ao) {
                console.warn('[auto-order] 本轮绑定实例 auto_order 投影缺失（后端读库瞬时失败？），跳过本轮状态应用');
                return;
            }
            // 四段各自隔离（_aoSafe）：一段抛错不再连环停摆（弹窗/账本/画线
            // 全停且无提示的静默失效，2026-09-24 实盘教训），谁挂 console 可见。
            _aoSafe('告警', function () { handleAutoOrderAlerts(aoAlerts); });
            _aoSafe('轻提示', function () { handleAutoOrderToasts(aoToasts); });
            _aoSafe('账本', function () { refreshLedgerPanel(); });   // 账本面板（§3.10.1）：/ledger 聚合，面板关着时不拉
            // 运行态保护价分段线（2026-09-28：单线 → 分段阶梯）。为什么放主图：
            //   保护价是持仓期间**最需要盯着**的数，tooltip/徽标都要"找"才看得见
            //   —— 2026-09-23 实盘多仓浮盈 2.6R 回撤到 0.77R，全程不知道会在哪离场。
            //   分段阶梯把"现在在哪层、从哪根 bar 起生效、锁了多少 R"直接画在
            //   价格轴上；引擎每次抬价/新高都出新段，段签名变化才整图重绘
            //   （轮询 5s 一次，值没变别白画）。
            _aoSafe('保护价线', function () {
                const _rs = calcRunSegments(aoRun, runSegSig);
                if (_rs.changed) {
                    runSegs = _rs.segs;
                    runSegSig = _rs.sig;
                    aoRunSnap = aoRun ? { r: aoRun.r, anchor: aoRun.anchor,
                                          side: aoRun.side, wlr: aoRun.wlr,
                                          symbol: aoRun.symbol,
                                          freq: aoRun.freq } : null;
                    render();
                }
            });
            // 异常退出探测：独立函数（含「绑定未知不作结论 + 连续两拍复核」防线，
            // 见 _detectAutoOrderExit 定义处）。用 _aoSafe 包住：探测内部抛错不能
            // 拖垮后面几段（账本/保护价线）。⚠️ autoOrderPrevRunning 由该函数自己
            // 维护（上膛/撤膛语义），调用方**不要**再用 running 覆盖它。
            _aoSafe('退出探测', function () {
                _detectAutoOrderExit(running, pageInst, bound, data,
                    autoOrderPageKey());
            });
            if (running) autoOrderLastLog = (bound && bound.log_file) || null;
        }

        // ── 引擎账本面板（C，2026-09-18）：持仓，随轮询刷新 ──
        // 数据 = /api/trader/status 的 auto_order.positions。
        // 展示的是**交易引擎账本**（策略/止损止盈只认它），不是柜台真值 ——
        // 镜像可能滞后甚至整场为空（对账证据门的由来），柜台以快期3 为准。
        // 2026-09-24 用户拍板：成交节删除，面板只保留持仓（后端 trades_recent
        // 投影保留不动，只是前端不再消费）；同日二次拍板：持仓行加序号
        // （1. 空 2 手 … / 2. 多 2 手 …），按后端 positions 原序编号。
        let autoOrderLedgerData = null;
        // 点面板与按钮之外任意处即收起 —— 全局只挂一次监听。
        // 自动打开也走它（2026-10-08）：否则自动弹出的账本点哪儿都关不掉。
        function bindLedgerOutsideClose() {
            if (bindLedgerOutsideClose._bound) return;
            bindLedgerOutsideClose._bound = true;
            document.addEventListener('click', function (e) {
                const p = document.getElementById('auto-order-ledger-panel');
                const b = document.getElementById('auto-order-ledger-btn');
                if (p && b && !p.contains(e.target) && !b.contains(e.target)) {
                    p.style.display = 'none';
                }
            });
        }

        // 事件提示行（2026-10-08）：自动打开账本时把"刚才发生了什么"贴在面板顶。
        //   平仓后面板只剩"空仓"（成交节已于 2026-09-24 拍板删除），光看持仓
        //   说不出发生了什么 —— 这一行补的就是这段信息。账本数据每刷新一次
        //   即清（renderAutoOrderLedger 开头清）：一次性、不常驻，也不进成交
        //   列表（与"成交节已删"的拍板不冲突）。
        function setAolFlash(msg) {
            const el = document.getElementById('aol-flash');
            if (!el) return;
            if (!msg) { el.style.display = 'none'; el.textContent = ''; return; }
            el.textContent = '刚刚：' + msg;
            el.style.display = 'block';
        }

        // 报单成交后自动打开账本（2026-10-08 需求 ⑴⑵）：与手工点击的**切换**
        //   语义不同 —— 这里是幂等"确保打开"，面板已开着时再触发仍是开着，
        //   绝不能被 toggle 关掉（连续开平仓会闪成筛子）。
        function openAutoOrderLedger(flashMsg) {
            const panel = document.getElementById('auto-order-ledger-panel');
            if (!panel) return;
            panel.style.display = 'block';
            bindLedgerOutsideClose();
            renderAutoOrderLedger(autoOrderLedgerData);
            refreshLedgerPanel(true);   // 打开即拉一次聚合账本（§3.10.1）；本次刷新不覆盖提示行
            setAolFlash(flashMsg || '');   // 必须在渲染之后：同步渲染会清掉提示行
        }

        function toggleAutoOrderLedger(ev) {
            if (ev) ev.stopPropagation();
            const panel = document.getElementById('auto-order-ledger-panel');
            if (!panel) return;
            // 用内联 style 切换显隐，不依赖 app.css —— 即使样式表没更新，
            // 面板也绝不会以"漏出来的文字块"形式渲染在按钮旁边
            const willShow = (panel.style.display === 'none');
            panel.style.display = willShow ? 'block' : 'none';
            if (willShow) {
                bindLedgerOutsideClose();
                renderAutoOrderLedger(autoOrderLedgerData);
                refreshLedgerPanel();   // 打开即拉一次聚合账本（§3.10.1）
            }
        }
        function fmtAolPx(v) {
            const n = Number(v);
            return (v === null || v === undefined || isNaN(n)) ? '--' : String(n);
        }

        // 账本面板价格（统一一位小数）：7618 → 7618.0；7594.2 → 7594.2。
        // 仅展示层格式化，不做品种 tick 推断（2026-09-22 四次拍板）。
        function fmtAolPx1(v) {
            const n = Number(v);
            return (v === null || v === undefined || isNaN(n)) ? '--' : n.toFixed(1);
        }

        // 账本面板时间：ISO（2026-09-22T13:32:03+08:00）→ 26/09/22 13:32:03；
        // 纯日期（2026-09-22）→ 26/09/22；解析不动就原样返回，不猜。
        function fmtAolTime(s) {
            const str = String(s || '');
            let m = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}:\d{2}:\d{2})/.exec(str);
            if (m) return m[1].slice(2) + '/' + m[2] + '/' + m[3] + ' ' + m[4];
            m = /^(\d{4})-(\d{2})-(\d{2})/.exec(str);
            return m ? m[1].slice(2) + '/' + m[2] + '/' + m[3] : str;
        }
        function renderAutoOrderLedger(led, keepFlash) {
            autoOrderLedgerData = led;
            const panel = document.getElementById('auto-order-ledger-panel');
            if (!panel || panel.style.display === 'none') return;   // 关着不渲染
            // 一次性提示行的清除时机 = **别的**刷新带来的数据到达。
            // openAutoOrderLedger 会先拉一次账本、再设提示行；那一次刷新属于
            // 「同一事件」，必须由调用方显式传 keepFlash=true 豁免 —— 否则提示行
            // 活不过一个 fetch 往返，用户看不到自己当初为什么被弹开面板。
            if (!keepFlash) setAolFlash('');
            const posEl = document.getElementById('aol-positions');
            if (!posEl) return;
            const groups = (led && Array.isArray(led.groups)) ? led.groups : [];
            if (!groups.length) {
                posEl.textContent = '（暂无账本数据）';
                return;
            }
            // 两级分区（§3.10.1）：顶层 = 登录方式（SimNow / 实盘），区内每
            // 实例一个小节（(n) 品种（周期 · 运行中/已停止）），小节之下是该
            // 实例的持仓行。持仓序号保持**实例内**语义（"1 号仓" = 该实例的
            // 第一笔建仓，标题带实例标识后无歧义）。
            let html = '';
            groups.forEach(function (g) {
                const items = Array.isArray(g.items) ? g.items : [];
                if (!items.length) return;   // 空分区整区不显示
                html += '<div class="aol-group" style="font-weight:600;'
                    + 'margin:6px 0 2px;">' + (g.label || g.link || '?') + '</div>';
                items.forEach(function (it, gi) {
                    const st = it.running ? '运行中' : '已停止';
                    html += '<div class="aol-inst" style="margin:4px 0 2px;color:'
                        + (it.running ? '#8ab4ff' : '#8a8f98') + ';">(' + (gi + 1) + ') '
                        + (it.product_key || it.symbol || '?')
                        + '（' + (it.freq ? it.freq + ' · ' : '') + st + '）</div>';
                    const ps = Array.isArray(it.positions) ? it.positions : [];
                    if (!ps.length) {
                        html += '<div class="aol-row" style="color:#8a8f98;">空仓</div>';
                        return;
                    }
                    // 持仓序号按后端 positions **原序**编号（2026-09-24 拍板）：
                    // 不在前端重排，序号即"第几笔建仓"，刷新前后稳定可指代。
                    html += ps.map(function (p, i) {
                        const long = (p.side === 'LONG');
                        return '<div class="aol-row">'
                            + '<span class="aol-idx">' + (i + 1) + '.</span>'
                            + '<span class="aol-side ' + (long ? 'long' : 'short') + '">'
                            + (long ? '多' : '空') + ' ' + p.volume + '手</span>'
                            + (p.symbol ? '<span class="aol-dim">' + p.symbol + '</span>' : '')
                            + '<span>@ ' + fmtAolPx1(p.entry_price) + '</span>'
                            + '<span class="aol-dim">' + fmtAolTime(p.entry_at || p.entry_date || '')
                            + '</span></div>';
                    }).join('');
                });
            });
            posEl.innerHTML = html || '（暂无账本数据）';
        }

        // 聚合账本拉取（§3.10.1）：面板打开期间随轮询刷新；关着不拉。
        let _ledgerInFlight = false;
        function refreshLedgerPanel(keepFlash) {
            const panel = document.getElementById('auto-order-ledger-panel');
            if (!panel || panel.style.display === 'none') return;
            if (_ledgerInFlight) return;
            _ledgerInFlight = true;
            _timeoutedFetch('/api/trader/auto-order/ledger')
                .then(function (r) {
                    return r.ok ? r.json()
                                : Promise.reject(new Error('HTTP ' + r.status));
                })
                .then(function (led) {
                    _ledgerInFlight = false;
                    renderAutoOrderLedger(led, keepFlash);
                })
                .catch(function (e) {
                    _ledgerInFlight = false;
                    console.warn('[auto-order] 账本聚合失败: ' + e.message);
                });
        }

        // 价格显示：只去掉浮点尾巴，不做品种 tick 推断（tick 是后端的事）
        function fmtPx(v) {
            if (typeof v !== 'number' || !isFinite(v)) return '-';
            return String(Math.round(v * 1000) / 1000);
        }

        // ══════════════════════════════════════════════════════════════
        // [COMPONENT] 运行态保护价**分段**线（2026-09-28 改版：单线 → 分段阶梯）
        //   数据源 = /api/trader/auto-order/status → auto_order.run.segments
        //   （交易引擎把本段 run 的每次保护价生效区间记成一段：初始止损段自
        //   开仓 bar 起；浮盈过保本阈值 → 保本段；浮盈过盈亏比阈值 → 初始
        //   跟踪段；此后每根新高 bar → 移动跟踪段。引擎记录**实际发生**的
        //   抬价，入场价 = 实际成交价 —— 与股票页右键推演（信号 K 线收盘价
        //   的假设口径）本质不同；分段/标签口径照 v1.7 文档对齐）。
        //   三态语义（沿 2026-09-24 拍板）：空仓 / 锁仓 → run 为 None → 线不画；
        //   运行态 → 分段阶梯橙虚线，抬价/新高即出新段（左端=那根 bar）。
        //   结构（逻辑与绘制分离，纯函数可在 node 里单测）：
        //     calcRunSegments(aoRun, prevSig) → {segs, sig, changed}
        //     drawRunSegments(...)             → 主图渲染管线里的分段阶梯线 + 层标签
        // ══════════════════════════════════════════════════════════════
        function calcRunSegments(aoRun, prevSig) {
            const segs = (aoRun && Array.isArray(aoRun.segments)
                          && aoRun.segments.length) ? aoRun.segments : null;
            // 签名含 side：方向翻转必然开新 run，即使段值巧合相同也要重画。
            // symbol / freq 一并进签名：切合约 / 切周期时即便段值巧合相同，
            //   快照也要跟着换 —— 否则 {symbol, freq} 还停在上一段 run 上，
            //   绘制函数的品种校验拿旧值比新图，判定结果不可预期。
            // 无段时签名归一为 null —— 空仓 → 空仓的连续轮询不误判"变化"。
            const sig = segs === null ? null : JSON.stringify({
                side: String(aoRun.side || ""),
                symbol: String(aoRun.symbol || ""),
                freq: String(aoRun.freq || ""),
                segs: segs
            });
            let changed;
            if (segs === null || prevSig === null) {
                changed = (segs === null) !== (prevSig === null);
            } else {
                changed = sig !== prevSig;
            }
            return { segs: segs, sig: sig, changed: changed };
        }

        // 主图绘制管线里的保护价分段线：橙色横虚线阶梯 + 层末段标签。
        //   画法照股票页推演 drawTpslLines 的 v1.7 口径（同一份 tpslSegLabel 标签）：
        //   分段线按 bar 边缘衔接（起止同日的段靠边缘衔接才可见）；每层只在
        //   「该层最后一段」画标签；末段（仍在持仓）延伸到图右缘。
        //   颜色沿用橙（图上唯一无语义冲突的醒目色），多空不换色。
        //   非末段的右端 = 下一段左端（end_date 由引擎投影：下一段 start_date）。
        function drawRunSegments(klines, area, priceRange, barStep, subPixelOffset) {
            if (!runSegs || !runSegs.length) return;
            // 品种 / 周期不匹配（这段 run 属于另一张图）→ 不画，与股票页推演
            //   drawTpslLines 同口径：切了合约或周期，上一段 run 的保护价线
            //   留在新图上就是一条**价位完全无关**的橙线，比没有更误导。
            //   没有降级分支：kv run 的**唯一写入点**是引擎 `_persist_run`
            //   （必带 symbol / freq），run 结束即 `delete_key`、恢复时净敞口为
            //   0 也删 —— "有 run 却没品种周期"不可达。放行分支只会把真的缺
            //   失掩盖成"正常画线"，反而看不出投影链路断了。
            const meta = chartData && chartData.meta ? chartData.meta : null;
            if (aoRunSnap && (!meta || aoRunSnap.symbol !== meta.symbol
                              || aoRunSnap.freq !== currentFreq)) return;
            // 伪 plan：tpslSegLabel 只读 r / entry.price / entry.side /
            //   params.win_loss_ratio —— 期货 run 投影按同名字段下发
            //   （anchor = 实际成交价 = 风控锚；wlr 缺失时标签退化为不带倍数）。
            const plan = {
                r: aoRunSnap ? aoRunSnap.r : null,
                entry: { price: aoRunSnap ? aoRunSnap.anchor : null,
                         side: aoRunSnap ? String(aoRunSnap.side || "").toLowerCase() : "" },
                params: { win_loss_ratio: aoRunSnap ? aoRunSnap.wlr : null }
            };
            const map = buildGlobalDateMap();
            const globalStart = Math.max(0, Math.floor(viewOffset));
            const globalEnd = globalStart + viewCount;
            const segs = runSegs;
            let firstTrailing = -1;
            segs.forEach(function (seg, i) {
                if (firstTrailing < 0 && seg.phase === "trailing") firstTrailing = i;
            });
            // 裁剪区就是同一个 area —— save/clip 提到循环外，一次配对到底。
            //   旧写法把 save 放在循环内、restore 放在循环末：循环里的早退
            //   （`!isLayerLast` / 标签越界）会跳过 restore，同层多段时每帧
            //   泄漏一次状态栈 + clip 残留，把同帧后续绘制裁进主图矩形。
            //   提到循环外后，循环内的 return（= continue）不可能绕过 restore。
            ctx.save();
            ctx.beginPath();
            ctx.rect(area.x, area.y, area.w, area.h);
            ctx.clip();
            segs.forEach(function (seg, i) {
                const isLast = (i === segs.length - 1);
                const isLayerLast = isLast ||
                    (segs[i + 1] && segs[i + 1].phase !== seg.phase);
                const g1 = dateToGlobalIdx(seg.start_date, map);
                if (g1 === undefined) return;
                const g2 = dateToGlobalIdx(seg.end_date, map);
                if (g2 !== undefined && g2 < globalStart) return;
                if (g1 >= globalEnd) return;
                let x1 = (g1 < globalStart) ? area.x
                    : globalIdxToX(g1, globalStart, area.x, barStep, subPixelOffset) - barStep / 2;
                let x2 = (g2 === undefined || g2 >= globalEnd)
                    ? area.x + area.w
                    : globalIdxToX(g2, globalStart, area.x, barStep, subPixelOffset) + barStep / 2;
                x1 = Math.max(x1, area.x);
                x2 = Math.min(x2, area.x + area.w);
                // 末段且仍在持仓：保护价当前仍在生效 → 延伸到图右缘。
                if (isLast) x2 = area.x + area.w;
                if (x2 - x1 < 0.5) return;
                const y = priceToY(seg.price, area, priceRange);
                ctx.strokeStyle = "#FF9800";
                ctx.lineWidth = 1.5;
                ctx.setLineDash([6, 4]);
                ctx.beginPath();
                ctx.moveTo(x1, y);
                ctx.lineTo(x2, y);
                ctx.stroke();
                ctx.setLineDash([]);
                if (!isLayerLast) return;
                if (y < area.y + 12 || y > area.y + area.h - 4) return;
                const kind = (seg.phase === "trailing")
                    ? (i === firstTrailing ? "initial" : "moved") : null;
                const label = tpslSegLabel(seg, plan, kind);
                ctx.font = "11px monospace";
                const tw = ctx.measureText(label).width;
                let tx = Math.min(x2, area.x + area.w) - 6;
                tx = Math.max(tx, area.x + tw + 4);
                tx = Math.min(tx, area.x + area.w - 4);
                const ty = (y - 6 < area.y + 12) ? y + 15 : y - 6;
                ctx.fillStyle = "#FF9800";
                ctx.textAlign = "right";
                ctx.fillText(label, tx, ty);
            });
            ctx.restore();
        }

        // ══════════════════════════════════════════════════════════════
        // 股票页「止盈止损」图上推演（v1.5 §4）
        //   归一 + 同根取首 + console.warn 全在前端（N1 方案 b）；
        //   后端 /api/stocks/{code}/tpsl 只校验送去的单个 bsp。
        // ══════════════════════════════════════════════════════════════
        // type 复合串归一：任一分量去尾部 psab 变体后 ∈ {0,1,2,3} 即命中
        //（与后端 AppTPSL._type_hits_0123 / CEnum.BSP_TYPE.main_type 同口径）
        function _tpslTypeHit(typeStr) {
            return String(typeStr || "").split(",").some(function (seg) {
                return ["0", "1", "2", "3"].indexOf(seg.trim().replace(/[psab]+$/, "")) >= 0;
            });
        }
        // 同根候选（不在此处判市场：调用方已用 isFuturesMode 拦截）
        function _tpslBspCandidates(date) {
            if (!chartData || !chartData.bsps) return [];
            return chartData.bsps.filter(function (b) {
                return b.date === date && _tpslTypeHit(b.type);
            });
        }
        // 取首 + 可观测告警（N1：多于一个时 console.warn，不静默）
        function _tpslBspPick(date) {
            const cands = _tpslBspCandidates(date);
            if (!cands.length) return null;
            if (cands.length > 1) {
                console.warn("[止盈止损] 同根多个买卖点，取首个:", date,
                    cands.map(function (b) { return b.type; }).join(" / "));
            }
            return cands[0];
        }
        function _tpslReset() {
            if (!_tpslActive && !_tpslPlan) return;
            _tpslActive = false;
            _tpslPlan = null;
        }
        // 右键菜单 → 组装 payload → 后端推演 → 存计划 → 重绘
        window.stockTpslFromMenu = function () {
            document.getElementById("annotation-menu").classList.remove("show");
            if (_tpslActive || isFuturesMode() || !chartData || !chartData.klines) return;
            const bsp = _tpslBspPick(_annotationTargetDate);
            if (!bsp) return;
            const klines = chartData.klines;
            const entryIdx = klines.findIndex(function (k) { return k.date === bsp.date; });
            if (entryIdx < 0) return;
            const code = chartData.meta && chartData.meta.symbol ? chartData.meta.symbol : "";
            if (!code) return;
            const payload = {
                code: code,
                freq: currentFreq,
                klines: klines.slice(Math.max(0, entryIdx - 60)),   // 预热 60 根 + 推演到末根
                bsp: bsp
            };
            fetch("/api/stocks/" + encodeURIComponent(code) + "/tpsl", {
                method: "POST",
                cache: "no-store",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload)
            }).then(function (resp) {
                if (!resp.ok) {
                    resp.json().catch(function () { return {}; }).then(function (err) {
                        showToast("止盈止损推演失败（HTTP " + resp.status + "）" +
                            (err && err.detail ? "：" + err.detail : ""));
                    });
                    return null;
                }
                return resp.json();
            }).then(function (data) {
                if (!data) return;
                _tpslPlan = data;
                _tpslPlan.code = code;
                _tpslPlan.freq = currentFreq;
                _tpslActive = true;
                render();
            }).catch(function (e) {
                showToast("止盈止损推演请求异常：" + e);
            });
        };
        // 取消盈损：清计划 + 重绘（Q4：无提示、无结束弹窗）
        window.stockTpslCancel = function () {
            document.getElementById("annotation-menu").classList.remove("show");
            _tpslReset();
            render();
        };
        // 分段标签（纯函数，可在 node 里单测；2026-09-27 用户三改+四改+五改：
        //   ⑴ 标签画进图内右对齐（不再画到右侧价格轴留白——长标签会超出视口）；
        //   ⑵ 各段层名前置、空格分隔、无「保护」前缀；数值用全角括号 R（…）：
        //     止损/保本段显示 R 点数，跟踪段显示 3R 点数（win_loss_ratio×R，
        //     前缀动态取 params.win_loss_ratio）；终态段追加 已止损/已止盈(±盈亏R)）
        // kind：trailing 段用 —— "initial"=初次达盈亏比阈值的那段（3R 阈值线），
        //   "moved"=其后逐级上移的段（标签带锁盈 R 数与点数）；sl/breakeven 段忽略。
        function tpslSegLabel(seg, plan, kind) {
            const phaseLabel = { breakeven: "保本", trailing: "跟踪" }[seg.phase] || "止损";
            let label = phaseLabel + " " + _fmtPrice(seg.price);
            if (!plan) return label;
            const r = isFinite(plan.r) ? Math.round(plan.r * 100) / 100 : null;
            const wlr = plan.params ? Number(plan.params.win_loss_ratio) : NaN;
            const sign = (plan.entry && plan.entry.side === "short") ? -1 : 1;
            if (seg.phase === "trailing" && kind === "initial") {
                label = "初始跟踪 " + _fmtPrice(seg.price);
                if (r && isFinite(wlr) && wlr > 0) {
                    label += " " + wlr + "R（" + Math.round(wlr * r * 100) / 100 + "）";
                }
            } else if (seg.phase === "trailing" && kind === "moved" && r && r > 0) {
                const locked = Math.round((seg.price - plan.entry.price) * sign
                    / plan.r * 100) / 100;
                label = "移动跟踪 " + _fmtPrice(seg.price) + " " + locked
                    + "R（" + Math.round(locked * plan.r * 100) / 100 + "）";
            } else {
                if (r && seg.phase !== "trailing") {
                    label += " R（" + r + "）";
                }
            }
            const term = plan.terminal;
            if (seg.terminal && term && term.outcome) {
                label += " " + ({ sl_exit: "已止损", be_exit: "已止盈",
                    trail_exit: "已止盈" }[term.outcome] || "");
            }
            return label;
        }
        // 分段横虚线（v1.5 §4.6-⑤）：橙虚线与层标签口径与期货运行态分段线
        //   （drawRunSegments）同源同款（v1.7 标签/边缘衔接，2026-09-28 起
        //   期货侧单线已升级为分段线，两者互为镜像）；
        //   segments 分段、末段（含 terminal）画到图最右、标签加「已」与实际 R 数（含负，Q11）。
        function drawTpslLines(klines, area, priceRange, barStep, subPixelOffset) {
            if (!_tpslActive || !_tpslPlan) return;
            // 代码/周期不匹配（切视图后未显式取消）→ 不画（防旧线残留误导，S3）
            const meta = chartData && chartData.meta ? chartData.meta : null;
            if (!meta || _tpslPlan.code !== meta.symbol || _tpslPlan.freq !== currentFreq) return;
            const map = buildGlobalDateMap();
            const globalStart = Math.max(0, Math.floor(viewOffset));
            const globalEnd = globalStart + viewCount;
            const segs = _tpslPlan.segments || [];
            const term = _tpslPlan.terminal;
            let firstTrailing = -1;
            segs.forEach(function (seg, i) {
                if (firstTrailing < 0 && seg.phase === "trailing") firstTrailing = i;
            });
            // 与 drawRunSegments 同款：save/clip 提到循环外一次配对（循环内
            //   的早退跳过 restore 会漏状态栈 + 留 clip，两函数互为镜像，同修）。
            ctx.save();
            ctx.beginPath();
            ctx.rect(area.x, area.y, area.w, area.h);
            ctx.clip();
            segs.forEach(function (seg, i) {
                // 每层只在「该层最后一段」画标签（层名+R/2R+终态）；段宽不够也画，
                //   文字在保护线上方向左延伸（2026-09-27 实测：宽度门槛会把止损/保本
                //   标签整段吞掉）。逐段标注会糊成一片，故按层取末段。
                const isLast = (i === segs.length - 1);
                const isLayerLast = isLast ||
                    (segs[i + 1] && segs[i + 1].phase !== seg.phase);
                const g1 = dateToGlobalIdx(seg.start_date, map);
                if (g1 === undefined) return;
                const g2 = dateToGlobalIdx(seg.end_date, map);
                if (g2 !== undefined && g2 < globalStart) return;
                if (g1 >= globalEnd) return;
                // 段线按 bar 边缘衔接（X(g)±barStep/2）：跟踪段每根新高 bar 一段
                //   （起=止=同一天），按中心点画会得到零长度线段而不可见 —— 阶梯
                //   上升线靠边缘衔接才能逐级显示（2026-09-27 潍柴日K 实测修复）。
                let x1 = (g1 < globalStart) ? area.x
                    : globalIdxToX(g1, globalStart, area.x, barStep, subPixelOffset) - barStep / 2;
                let x2 = (g2 === undefined || g2 >= globalEnd)
                    ? area.x + area.w
                    : globalIdxToX(g2, globalStart, area.x, barStep, subPixelOffset) + barStep / 2;
                x1 = Math.max(x1, area.x);
                x2 = Math.min(x2, area.x + area.w);
                // 末段且未离场（仍在监控）：延伸到图右缘 —— 保护价当前仍在生效；
                //   已离场的段右端=触发 bar（六改⑴），历史段右端=下一段衔接处。
                if (isLast && !term) x2 = area.x + area.w;
                if (x2 - x1 < 0.5) return;
                const y = priceToY(seg.price, area, priceRange);
                ctx.strokeStyle = "#FF9800";
                ctx.lineWidth = 1.5;
                ctx.setLineDash([6, 4]);
                ctx.beginPath();
                ctx.moveTo(x1, y);
                ctx.lineTo(x2, y);
                ctx.stroke();
                ctx.setLineDash([]);
                // ⑴ 标签画进图内右对齐（层末段=通常也是图右缘），不再画到轴留白；
                //   左缘兜底不越出图区（完整可见）。文字不加粗（2026-09-27 用户要求）。
                if (!isLayerLast) return;
                if (y < area.y + 12 || y > area.y + area.h - 4) return;
                const kind = (seg.phase === "trailing")
                    ? (i === firstTrailing ? "initial" : "moved") : null;
                const label = tpslSegLabel(seg, _tpslPlan, kind);
                ctx.font = "11px monospace";
                const tw = ctx.measureText(label).width;
                let tx = Math.min(x2, area.x + area.w) - 6;
                tx = Math.max(tx, area.x + tw + 4);
                tx = Math.min(tx, area.x + area.w - 4);
                const ty = (y - 6 < area.y + 12) ? y + 15 : y - 6;
                ctx.fillStyle = "#FF9800";
                ctx.textAlign = "right";
                ctx.fillText(label, tx, ty);
            });
            ctx.restore();
        }

        // ══════════════════════════════════════════════════════════════
        // [COMPONENT] AlertDialog —— 模态提示框（替代原生 alert / confirm）
        //   全站「看完点确定」的提示统一走这里（原来是各调用点直接敲原生 alert）。
        //   不用原生弹窗的原因：
        //     ① 出口只有一个 —— 必须先点「确定」才能继续操作页面；
        //     ② 点框外区域关不掉（原生 alert 压根没有遮罩层可点）。
        //   关闭出口：
        //     alert（只有确定）—— 点「确定」/ 点遮罩 / 按 Esc / 按 Enter 都关；
        //     confirm（取消 + 确定，破坏性操作前用）—— 点「取消」/ 点遮罩 / 按 Esc
        //       都表示「不执行」，只有点「确定」或按 Enter 才返回 true。
        //   点遮罩与按 Esc 同义（照抄浏览器原生的这条）：alert 关掉即「确定」，
        //   confirm 关掉即「取消」—— 破坏性操作不该被一次误点框外触发。
        //   一次只弹一个：原生弹窗会排队串行，这里用队列复刻同一语义 —— 后到的
        //   消息等前一个关掉再出现，不会几层叠起来分不清哪条是哪条。
        //   返回值是 Promise，在关掉那一刻 resolve（alert 恒 true；confirm 真/假）：
        //   需要「人已看到才往下走」的调用方（如严重告警的 ack 回执，见
        //   ackIfAlertsSeen）挂 .then() 即可。
        // ══════════════════════════════════════════════════════════════
        const _alertQueue = [];       // 待弹消息（各带自己的 resolve）
        let _alertShowing = false;    // 当前屏幕上是否有框

        // kind: "alert"（只有确定）| "confirm"（取消 + 确定）| "choice"（选项 + 取消 + 确定）
        //   choice 的 opts = {options: [{value,label,hint,enabled,reason}], default: <value>}
        //   resolve 值：确定 → 选中项的 value；取消 / 点框外 / Esc → null
        function _pushDialog(msg, kind, opts) {
            return new Promise(function (resolve) {
                _alertQueue.push({
                    msg: String(msg === null || msg === undefined ? "" : msg),
                    kind: kind,
                    opts: opts || null,
                    resolve: resolve
                });
                if (!_alertShowing) _pumpAlertQueue();
            });
        }

        function showAlert(msg) { return _pushDialog(msg, "alert"); }

        // 破坏性操作前的二次确认 —— 返回值 Promise<boolean>，替代原生 confirm。
        // opts.okText：确认按钮文案（默认「确定」）。诊断类弹窗把动作写在按钮上
        // （如「切换」），用户不必在「确定」上猜点下去会发生什么。
        function showConfirm(msg, opts) { return _pushDialog(msg, "confirm", opts); }

        // 单选式确认（自动下单的登录链路选择）：返回值是选中项的 value，取消为 null。
        function showChoice(msg, opts) { return _pushDialog(msg, "choice", opts); }

        function _escHtml(s) {
            return String(s === null || s === undefined ? "" : s)
                .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
        }
        function _escAttr(s) {
            return _escHtml(s).replace(/"/g, "&quot;");
        }

        function _pumpAlertQueue() {
            const job = _alertQueue.shift();
            if (!job) { _alertShowing = false; return; }
            _alertShowing = true;
            const stale = document.getElementById("alert-dialog");
            if (stale && stale.parentNode) stale.parentNode.removeChild(stale);
            const overlay = _createAlertDialog(job.kind, job.opts);   // 按钮数随 kind 变，故每次重建
            const isConfirm = (job.kind === "confirm");
            const isChoice = (job.kind === "choice");
            // 点遮罩（框之外的区域）：alert ＝确定；confirm / choice ＝取消（防误删、防误选）
            const outsideResult = !isConfirm && !isChoice;
            const msgEl = overlay.querySelector(".alert-dialog-msg");
            const okBtn = overlay.querySelector('[data-act="ok"]');
            const cancelBtn = overlay.querySelector('[data-act="cancel"]');
            msgEl.textContent = job.msg;
            msgEl.scrollTop = 0;
            let closed = false;
            const close = function (result) {
                if (closed) return;      // 「确定」/「取消」/遮罩/Esc 几条出口可能同时到达
                closed = true;
                overlay.classList.remove("show");
                document.removeEventListener("keydown", onKey, true);
                // choice：确定 → 选中项的 value；取消 → null（调用方据此不启动）
                job.resolve(isChoice ? _choiceValue(overlay, result) : result);
                _pumpAlertQueue();       // resolve 是微任务，此刻队列已推进完
            };
            // Esc 与点遮罩同义；Enter 只认「确定」—— 确认框里回车是「我要执行」，
            // 不该被当成取消（原生 confirm 的 Enter 也是「确定」）。
            const onKey = function (e) {
                if (e.key === "Escape") { e.preventDefault(); close(outsideResult); }
                else if (e.key === "Enter") { e.preventDefault(); close(true); }
            };
            // 点框内不关（只有点遮罩才走 outsideResult）
            overlay.onclick = function (e) {
                if (e.target === overlay) close(outsideResult);
            };
            okBtn.onclick = function () { close(true); };
            if (cancelBtn) cancelBtn.onclick = function () { close(false); };
            document.addEventListener("keydown", onKey, true);
            overlay.classList.add("show");
            okBtn.focus();               // 焦点给「确定」，与原生 confirm 同一默认键
        }

        function _createAlertDialog(kind, opts) {
            const overlay = document.createElement("div");
            overlay.id = "alert-dialog";
            overlay.className = "alert-dialog";
            // 按钮沿用既有弹层的按钮样式与排列：app.html 里两个问答弹窗
            // （文字标注 / 股票扫描）都是「确定在左、取消在右」，这里照抄同一顺序，
            // 不给用户两套肌肉记忆。
            overlay.innerHTML = '<div class="alert-dialog-box">'
                + '<div class="alert-dialog-msg"></div>'
                + (kind === "choice" ? _buildChoiceOpts(opts) : "")
                + '<div class="annotation-dialog-btns">'
                + '<button class="annotation-dialog-btn primary" type="button" data-act="ok">'
                + _escHtml((opts && opts.okText) || "确定") + '</button>'
                + (kind === "confirm" || kind === "choice"
                    ? '<button class="annotation-dialog-btn" type="button" data-act="cancel">取消</button>'
                    : '')
                + '</div></div>';
            document.body.appendChild(overlay);
            return overlay;
        }

        // 选项区（登录链路选择）：不可用项**保留可见**并给出原因，而不是隐藏 ——
        // 用户该知道"为什么点不了实盘"，而不是看着只有一项发懵。
        function _buildChoiceOpts(opts) {
            const list = (opts && Array.isArray(opts.options)) ? opts.options : [];
            let firstOn = "";
            list.forEach(function (o) {
                if (o && o.enabled !== false && !firstOn) firstOn = String(o.value || "");
            });
            const def = String((opts && opts.default) || "");
            // 默认项（上次选择）不可用或压根没有 → 退到第一个可用项，
            // 绝不让一个禁用的单选框成为默认选中（那样"确定"会传出一个被拒的值）。
            const usable = list.some(function (o) {
                return o && String(o.value || "") === def && o.enabled !== false;
            });
            const want = usable ? def : firstOn;
            const rows = list.map(function (o) {
                const v = String((o && o.value) || "");
                const on = !!(o && o.enabled !== false);
                const sub = on ? String((o && o.hint) || "") : String((o && o.reason) || "");
                return '<label class="alert-dialog-opt' + (on ? '' : ' disabled') + '"'
                    + ' title="' + _escAttr(sub) + '">'
                    + '<input type="radio" name="alert-dialog-opt" value="' + _escAttr(v) + '"'
                    + (on && v === want ? ' checked' : '') + (on ? '' : ' disabled') + '>'
                    + '<span><span class="alert-dialog-opt-name">'
                    + _escHtml((o && o.label) || v) + '</span>'
                    + '<span class="alert-dialog-opt-hint">' + _escHtml(sub) + '</span>'
                    + '</span></label>';
            }).join("");
            return '<div class="alert-dialog-opts">' + rows + '</div>';
        }

        function _choiceValue(overlay, result) {
            if (!result) return null;
            const el = overlay.querySelector('input[name="alert-dialog-opt"]:checked');
            return el ? el.value : null;
        }

        // ══════════════════════════════════════════════════════════════
        // [COMPONENT] 自动下单告警弹窗（D11）
        // 后端把「资金不足 / 非交易时段 / 追价跑满 / 平仓连续被拒」这类需要人工
        // 介入的事件写成 alerts 队列（严重告警落盘，重启不丢），随状态轮询下发。
        // 本函数只做三件事：
        //   ① 按 ts 水位挑出新告警（同 code 5 分钟冷却，防一次故障连弹几十个框）
        //   ② severe → showAlert 模态框（点确定 / 点框外 / 按 Esc 都关）；warn → showToast 轻提示
        //   ③ 回 ack 把水位写回 state.db —— 不 ack 的话后端队列不清理，
        //      同一批告警每次轮询都会重来；ack 挂在弹框关掉之后（确认＝人已看到）
        // ⚠️ 弹框不阻塞交易引擎：交易引擎跑在独立子进程、行情走自己的 SSE 连接，
        //    页面这边弹框关不关得掉都影响不到它下单；
        //    真正要防的是"一次弹几十个" —— 所以冷却与"合并成一条"缺一不可。
        // ══════════════════════════════════════════════════════════════
        function handleAutoOrderAlerts(alerts) {
            // alerts = 合并后的全部运行中实例告警（applyAutoOrderStatus 已带实例
            // 前缀 _instLabel）。水位与冷却都按**实例键**分开记（§3.10.4）：
            // 单值水位会被另一实例的高 ts 推高，把本实例（上一轮后端读库瞬时失败
            // 没被读到）较低 ts 的新告警判成"旧闻"—— 既不弹框，又被随后的 ack
            // 广播清出库，**不可恢复**。冷却键不带实例则"同 code 的另一个实例"
            // 会在 5 分钟内被静默 continue（原来连 console 都没有）。
            if (!alerts || !alerts.length) return;
            const now = Date.now();
            const fresh = [];
            const edges = {};      // 实例键 → 本批见到的最大 ts（循环后并入各实例水位）
            let maxTs = 0;         // ack 水位：后端是全局水位（广播写全部实例库）
            for (let i = 0; i < alerts.length; i++) {
                const a = alerts[i] || {};
                const ts = Number(a.ts) || 0;
                if (!ts) continue;
                const ik = String(a._instLabel || '');
                if (ts > (edges[ik] || 0)) edges[ik] = ts;
                if (ts > maxTs) maxTs = ts;
                if (ts <= (autoOrderSeenAlertTs[ik] || 0)) continue;  // 本实例已处理过
                const ck = ik + '|' + String(a.code || 'unknown');
                if (now - (autoOrderAlertCool[ck] || 0) < AUTO_ORDER_ALERT_COOL_MS) {
                    continue;                     // 同实例同 code 冷却中，跳过弹框
                }
                autoOrderAlertCool[ck] = now;
                fresh.push(a);
            }
            // 水位推进：只推进到"本实例本批见过"的位置，实例之间互不掩盖
            Object.keys(edges).forEach(function (ik) {
                if (edges[ik] > (autoOrderSeenAlertTs[ik] || 0)) {
                    autoOrderSeenAlertTs[ik] = edges[ik];
                }
            });
            if (fresh.length) {
                const severe = [];
                const warn = [];
                for (let i = 0; i < fresh.length; i++) {
                    (fresh[i].level === 'severe' ? severe : warn).push(fresh[i]);
                }
                for (let i = 0; i < warn.length; i++) {
                    console.warn('[auto-order] 告警(' + warn[i].code + '): ' + warn[i].msg);
                    showToast('自动下单提醒：' + warn[i].msg);
                    aoSysNotify('自动下单提醒', warn[i].msg, 'ao-warn');
                }
                if (severe.length) {
                    console.error('[auto-order] 严重告警: ' + JSON.stringify(severe));
                    // 水位不在这里写回：确认＝人已看到，等弹框关掉再 ack
                    autoOrderAlertAckHold = Math.max(autoOrderAlertAckHold, maxTs);
                    const severeMsg = severe.map(function (a, i) {
                        return (i + 1) + '. ' + a.msg
                            + (a.n > 1 ? '（已重复 ' + a.n + ' 次）' : '');
                    }).join('\n\n');
                    aoSysNotify('自动下单：需人工介入', severeMsg, 'ao-alert');
                    showAlert('需人工介入！\n\n' + severeMsg).then(function () {
                        ackIfAlertsSeen();
                    });
                    return;                      // 本轮 ack 交给 ackIfAlertsSeen
                }
            }
            if (autoOrderAlertAckHold) return;   // 严重告警框还没关 → 水位先不写回
            ackAutoOrderAlerts(maxTs);
        }

        // 严重告警框关掉之后才回 ack：还有框在排队（含后续轮询新弹的）就继续等，
        // 避免「人还没看完、后端队列已被清空」。水位取见过的最大值。
        function ackIfAlertsSeen() {
            if (_alertShowing || _alertQueue.length) return;
            const ts = autoOrderAlertAckHold;
            autoOrderAlertAckHold = 0;
            ackAutoOrderAlerts(ts);
        }

        function ackAutoOrderAlerts(ts) {
            if (!ts || ts <= 0) return;
            fetch('/api/trader/auto-order/ack', {
                method: 'POST',
                cache: 'no-store',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ ts: ts })
            }).then(function (resp) {
                if (!resp.ok) console.warn('[auto-order] 告警 ack HTTP ' + resp.status);
            }).catch(function (e) {
                console.warn('[auto-order] 告警 ack 失败: ' + e.message);
            });
        }

        // ══════════════════════════════════════════════════════════════
        // [COMPONENT] 自动下单后台系统通知（2026-09-23 需求 ⑶）
        //   弹窗 / toast 都是页面内的 DOM：页面切到后台（用户去干别的）就看不见
        //   —— 严重告警回前台还能补看（没 ack 就一直挂着），轻提示 5 秒自动消失、
        //   错过即丢失。这里用浏览器 Notification API 补一条 Win11 右下角系统
        //   通知。与股票扫描那条 winotify 是两条独立通道：那条由 App 进程发、
        //   分不清用户此刻在不在看页面；本条由页面自己发 —— 「页面在不在前台」
        //   只有页面自己知道，这正是"只在后台时才提醒"的判定来源。
        //   三条纪律：
        //     ① 只在页面不在前台时发（hidden = 切了标签页/最小化；!focused =
        //        被别的程序盖住）。前台时弹窗本来就看得见，再发系统通知是噪音；
        //     ② 权限只在用户手势里要（开启自动下单那一刻），平时不搞授权弹窗；
        //     ③ 同 tag 通知互相覆盖（Action Center 不堆一摞），点击把页面拉回前台。
        //   已知边界：浏览器整个关掉就没有这条通道（页面都退了没人发）—— 服务端
        //     通道（winotify）是另一个待决项，见交付说明。非安全上下文（如用
        //     http://局域网IP 访问）无 Notification API，同样静默降级为只弹页内层。
        // ══════════════════════════════════════════════════════════════
        // 纯判据函数（不碰 DOM / Notification，可抽到 node 单测）：
        // supported=环境有无 Notification；permission=授权态；hidden=document.hidden；
        // focused=document.hasFocus()。授权且不在前台才提醒。
        function aoNotifyEligible(supported, permission, hidden, focused) {
            if (!supported || permission !== 'granted') return false;
            return hidden || !focused;
        }

        function aoSysNotify(title, body, tag) {
            const supported = (typeof Notification !== 'undefined');
            const perm = supported ? Notification.permission : 'denied';
            if (!aoNotifyEligible(supported, perm, document.hidden,
                                  document.hasFocus())) return;
            try {
                const n = new Notification(title, {
                    body: String(body || ''),
                    tag: String(tag || 'ao-notify')
                });
                n.onclick = function () { window.focus(); n.close(); };
            } catch (e) {
                console.warn('[auto-order] 系统通知失败: ' + e.message);
            }
        }

        // 只在「开启自动下单」的用户手势里调用（浏览器要求授权请求挂在手势上，
        // 放到 await 之后手势上下文就丢了）。已授权/已拒绝都不再打扰。
        function requestAoNotifyPermission() {
            if (typeof Notification === 'undefined') return;
            if (Notification.permission !== 'default') return;
            Notification.requestPermission().then(function (p) {
                if (p !== 'granted') {
                    showToast('浏览器未授权系统通知：页面在后台时将收不到自动下单提醒');
                }
            }).catch(function () { /* 老式回调实现：静默 */ });
        }

        // ══════════════════════════════════════════════════════════════
        // [COMPONENT] 自动下单轻提示 toast（2026-09-18 需求 ⑷）
        //   引擎把关键动作（开仓/平仓/保本/移动止盈/账单同步）写进 state.db 的
        //   toasts 队列，随状态轮询下发。与告警的分界：轻提示是「刚才发生了什么」
        //   —— 5 秒自动消失、不需要确认、不合并（两次开仓是两个独立事件都要弹）。
        //   首次拉取只定水位不回放历史：页面晚开不该把半小时前的开仓弹一遍。
        // ══════════════════════════════════════════════════════════════
        // 自动打开账本只认**成交**类 code（2026-10-08）：开仓成交 open_filled
        // （买卖点驱动的建仓，含翻仓 / 拆锁入场）与离场成交 close_filled
        // （平仓 / 锁仓离场，含移动止盈、保本止损、初始止损）。阶段跃迁
        // （run_breakeven / run_trailing）与账单同步（reconcile_sync）都不是
        // 报单结果，不打扰看图。
        const AOL_AUTOPEN_CODES = { open_filled: 1, close_filled: 1 };

        function handleAutoOrderToasts(toasts) {
            // toasts = 合并后的全部运行中实例轻提示（已带实例前缀 _instLabel）。
            // 水位同样按实例键控（§3.10.4）：单值水位下 A 实例的高 ts 会把
            // B 实例（本轮才被读到）较低 ts 的新提示一并判成"历史"，直接吞掉。
            if (!toasts || !toasts.length) return;
            const fresh = [];
            const edges = {};
            for (let i = 0; i < toasts.length; i++) {
                const t = toasts[i] || {};
                const ts = Number(t.ts) || 0;
                if (!ts) continue;
                const ik = String(t._instLabel || '');
                if (ts > (edges[ik] || 0)) edges[ik] = ts;
                const prev = autoOrderSeenToastTs[ik] || 0;
                // 首次拉到该实例的队列只定水位、不回放历史（页面晚开不该把
                // 半小时前的开仓弹一遍）—— 与原 prev>0 门同语义，只是逐实例。
                if (prev > 0 && ts > prev) {
                    fresh.push({ msg: String(t.msg || ''),
                                 code: String(t.code || '') });
                }
            }
            Object.keys(edges).forEach(function (ik) {
                if (edges[ik] > (autoOrderSeenToastTs[ik] || 0)) {
                    autoOrderSeenToastTs[ik] = edges[ik];
                }
            });
            // 同一轮多条成交取**最后一条**（最新）作为账本提示行文案
            let autoOpenMsg = '';
            for (let i = 0; i < fresh.length; i++) {
                if (!fresh[i].msg) continue;
                showToast('自动下单：' + fresh[i].msg);
                // toast 5 秒即逝，页面在后台时用户根本看不见 —— 同步补一条
                // 系统通知（同 tag 覆盖，多条合并成 Action Center 里一条）
                aoSysNotify('自动下单', fresh[i].msg, 'ao-toast');
                if (AOL_AUTOPEN_CODES[fresh[i].code]) {
                    autoOpenMsg = fresh[i].msg;
                }
            }
            if (autoOpenMsg) openAutoOrderLedger(autoOpenMsg);
        }

        // ══════════════════════════════════════════════════════════════
        // 品种白名单前置检查（2026-09-14「K线图 vs 自动下单」解耦配套）
        //   看行情不设品种限制（搜索走别名全表，第 5 批已收窄为 16 品种 / 17 别名，
        //   见 AppChart.search_stocks）；
        //   品种约束**只在下单侧**生效：开启前先问后端，闸门实现与
        //   /auto-order/on 的启动拦截同源（Product.assert_product_allowed），
        //   故"前端说能开"与"引擎允许开"永远一致。
        //   同一接口还驱动**开关置灰**（未标定品种开关变灰不可点，见
        //   applyAutoOrderTradableUI），一个来源两处用途，不会各写一份白名单。
        //   接口异常时**放行**（allowed=true）：宁可让引擎启动闸门兜底报错，
        //   也不能因为一个查询接口挂了就彻底开不了自动下单（置灰也不能因此卡死）。
        // ══════════════════════════════════════════════════════════════
        async function checkSymbolTradable(symbol) {
            try {
                const resp = await fetch('/api/trader/product-check?symbol='
                    + encodeURIComponent(symbol || ''), { cache: 'no-store' });
                if (!resp.ok) {
                    console.warn('[auto-order] 品种检查 HTTP ' + resp.status + '，按放行处理');
                    return { allowed: true, message: '' };
                }
                const j = await resp.json();
                return {
                    allowed: j.allowed !== false,
                    message: j.message || '',
                    product: j.product || '',
                    products: Array.isArray(j.products) ? j.products : []
                };
            } catch (e) {
                console.warn('[auto-order] 品种检查失败，按放行处理: ' + e.message);
                return { allowed: true, message: '' };
            }
        }

        // ── 登录链路选择（2026-09-28）：点开自动下单 → 先选 SimNow / 实盘 ──
        //   后端把选项与可用性随状态接口下发（link_view），这里不做任何本地判断：
        //   "实盘能不能选"只有一个判据来源（AppTrader.link_options），前端复制
        //   一份判据必然漂移（品种白名单一度两处各写一遍的教训）。
        let autoOrderLinkInfo = null;   // 最近一次轮询拿到的 link_view

        async function ensureAutoOrderLinkInfo() {
            if (autoOrderLinkInfo) return autoOrderLinkInfo;
            try {
                const resp = await _timeoutedFetch('/api/trader/auto-order/status');
                if (resp.ok) autoOrderLinkInfo = (await resp.json()).link_view || null;
            } catch (e) {
                console.warn('[auto-order] 读取登录链路失败: ' + e.message);
            }
            return autoOrderLinkInfo;
        }

        async function pickTradeLink() {
            const info = await ensureAutoOrderLinkInfo();
            const opts = (info && Array.isArray(info.options)) ? info.options : null;
            if (!opts || !opts.length) {
                showAlert('无法获取登录方式：'
                    + ((info && info.error) || '状态接口未返回选项，请检查交易网关配置'));
                return null;
            }
            const picked = await showChoice(
                '登录方式',
                { options: opts, default: String((info && info.last) || '') });
            return picked || null;
        }

        async function onAutoOrderToggle(checkbox) {
            const on = checkbox.checked;
            if (autoOrderBusy) { checkbox.checked = !on; return; } // 防连点
            if (on) requestAoNotifyPermission();  // 权限要挂在用户手势上，须在 await 之前
            autoOrderBusy = true;      // 选择期间就上锁：否则弹框期间再点会叠出第二个框
            checkbox.disabled = true;
            let link = null;
            const label = document.getElementById('auto-order-label');
            try {
                if (on && realtimeSymbol) {
                    // 只在"开启"路径检查；"关闭"永远允许 —— 不能因为页面品种变了就关不掉。
                    // 置灰已把这条挡在"点之前"，这里保留为**兜底**（接口降级为放行时，
                    // 用户仍可能点到；且升级/多标签页场景下前端状态可能过期）。
                    const chk = await checkSymbolTradable(realtimeSymbol);
                    if (!chk.allowed) {
                        checkbox.checked = false;   // 回弹开关，且**不发启动请求**
                        console.warn('[auto-order] 品种不支持自动下单，已取消开启: '
                            + realtimeSymbol + '  ' + chk.message);
                        showAlert('不支持自动下单\n\n' + chk.message);
                        return;
                    }
                }
                if (on) {
                    // 登录链路：确认 → 选中值；取消 / 点框外 / Esc → null = 不启动
                    link = await pickTradeLink();
                    if (!link) { checkbox.checked = false; return; }
                }
                if (label) label.textContent = on ? '启动中…' : '关闭中…';
                const opts = { method: 'POST', cache: 'no-store' };
                opts.headers = { 'Content-Type': 'application/json' };
                if (on) {
                    // 把当前页面品种/周期/服务地址带给引擎（--source sse 订阅该行情流）
                    opts.body = JSON.stringify({
                        symbol: realtimeSymbol || null,
                        freq: currentFreq || null,
                        sse_base: location.origin,
                        link: link            // 登录链路（simnow / live）
                    });
                } else {
                    // 关闭也带品种（§3.10.2）：只停本页品种的运行中实例——
                    // 多实例下不带 symbol 会走「停全部」，把别的品种一起停掉
                    opts.body = JSON.stringify({ symbol: realtimeSymbol || null });
                }
                console.info('[auto-order] ' + (on ? '开启' : '关闭') + ' 请求: '
                    + (opts.body || '(无 body)') + '  url=/api/trader/auto-order/'
                    + (on ? 'on' : 'off'));
                const resp = await fetch(on ? '/api/trader/auto-order/on' : '/api/trader/auto-order/off', opts);
                let detail = null;
                try {
                    const j = await resp.json();
                    detail = (j && j.detail) || null;
                } catch (e) { /* 非 JSON 响应 */ }
                console.info('[auto-order] 响应: HTTP ' + resp.status
                    + (detail ? '  detail=' + detail : ''));
                if (!resp.ok) {
                    throw new Error(detail || ('HTTP ' + resp.status));
                }
                // 起停成功后复位探测基线（2026-10-09 用户反馈）：开启 → 首次轮询即
                // 运行中；**关闭** → 用户主动关闭绝不能被判成「异常退出」而弹
                // 「交易引擎已退出!」（原实现只在 on 分支复位，关闭路径一旦那一拍
                // poll 没落地，下一轮 5s 轮询就会把主动关闭报成异常退出）。
                autoOrderPrevRunning = null;
                await pollAutoOrderStatus();
            } catch (err) {
                // 失败回弹 + 提示（实盘安全闸门 / 配置缺失等 AppError → detail）
                checkbox.checked = !on;
                console.error('[auto-order] ' + (on ? '开启' : '关闭') + '失败: '
                    + (err && err.message ? err.message : err));
                showAlert('交易引擎' + (on ? '开启' : '关闭') + '失败：' + (err && err.message ? err.message : err));
            } finally {
                autoOrderBusy = false;
                // 用置灰态重算 disabled，而不是无脑置 false ——
                // 否则一次开启/关闭请求就会把"未标定品种"的灰态解除
                applyAutoOrderTradableUI();
                // 仅在未成功起停时复位标签：开启成功路径已在 pollAutoOrderStatus()
                // 里把标签渲染成彩色链路（SimNow / 期货公司名），若这里无脑复位会
                // 让标签闪一下"自动下单"再等下一轮 5s 轮询才恢复（纯视觉瑕疵）。
                // 成功起停后 autoOrderRunning 已是目标态，跳过复位即可保持彩色标签。
                if (label && !autoOrderRunning) {
                    label.textContent = '自动下单';
                    label.className = 'auto-order-label';
                }
            }
        }

        // 关键修复：开关控件用内联 onchange="onAutoOrderToggle(this)"，
        // 内联事件在全局作用域执行。而本函数在 IIFE 闭包内，原本不可见，
        // 导致每次点开关都抛 ReferenceError、从不发请求
        // （症状：开关视觉上开了又自动关、后端无任何日志/state 目录）。
        // 挂到全局后内联 onchange 才能触达。
        window.onAutoOrderToggle = onAutoOrderToggle;

        // 同理：账本按钮用内联 onclick="toggleAutoOrderLedger(event)"，
        // 内联事件在全局作用域执行 —— 不挂 window 的话点击直接抛
        // ReferenceError，按钮看起来毫无反应（P65 复刻了上面开关的坑）。
        window.toggleAutoOrderLedger = toggleAutoOrderLedger;

        // 自动下单轮询 Worker 源码（r8 由独立文件 ao-poll-worker.js 合并内嵌：
        // 用户不想多一个文件。用 Blob URL 创建 —— Worker 独立事件循环的定时器
        // 不受 Chrome intensive throttling 节流，这与 Worker 的创建方式无关，
        // 源码内嵌不影响该性质。注意：本模板字符串内不得出现反引号与 ${。
        const AO_WORKER_SRC = `        // -*- coding: utf-8 -*-
        // 自动下单状态轮询 Worker
        // =======================
        // 为什么轮询要在 Worker 里跑：后台标签页的主线程 setInterval 会被 Chrome
        // intensive throttling 节流到 ~1 次/分钟（页面隐藏 ≥5 分钟后生效），自动下单
        // 的系统通知（Notification）因此延迟可达 60s+ —— 2026-09-23 实盘：快期3
        // 秒级显示仓单，右下角通知一分钟级别才出，而 events.jsonl 证明交易引擎在同一秒
        // 就写好了 toast，延迟全部在「前端轮询」这一环。Worker 内的全局作用域独立，
        // 定时器不受该节流；每 5s 拉一次状态 postMessage 回主线程，主线程收到消息
        // 立即应用（消息任务是普通任务，同样不被节流）。
        //
        // 协议：
        //   主线程 → Worker：{type: 'start', base}  开始轮询（启动即拉一次，不等首周期）
        //                    base = location.origin（**必带**：Worker 的 base 是
        //                    blob: URL，根相对路径解析不出来，见 _statusUrl）
        //                    {type: 'stop'}   停止轮询
        //   Worker → 主线程：{type: 'status', data: <status 响应 JSON>}
        //                    {type: 'poll-error', message}  本轮拉取失败（不再静默）
        //
        // fetch 走 _statusUrl() 拼出的**绝对** URL（base + '/api/...'），与本页面同源。

        var _timer = null;
        var POLL_MS = 5000;
        var API_BASE = '';        // 主线程 {type:'start', base} 下发，见 _statusUrl

        // ⚠️ status 必须拼成**绝对 URL**（origin + 路径）：根相对路径 '/api/...'
        // 在本 Worker 里**永远解析不出来** —— 这是 2026-09-24 定位到的根因。
        //   Worker 由 Blob URL 创建 → self.location.href = blob:http://host/<uuid>；
        //   blob: 是 cannot-be-a-base scheme（没有可解析的基路径），实测（无头
        //   Edge/Chromium，同源码对照）：
        //     new URL('/ping', self.location.href)  → throw Invalid URL
        //     fetch('/ping')                        → TypeError: Failed to parse
        //                                             URL from /ping
        //     fetch(location.origin + '/ping')      → HTTP 200 ✅
        //   于是 2026-09-23 把轮询搬进 Worker 后，每一次 _poll 都在这一行抛
        //   TypeError 并被 .catch 静默吞掉 —— 轮询"活着"但永远没有数据：
        //   开平仓弹窗不弹、账本不刷、保护价线不画、后台通知延迟，只有手动
        //   开关自动下单（onAutoOrderToggle 里那一次主线程 poll）才刷新一拍
        //   —— 实盘表现即"重开后连弹 5 条积压 + 账本同时刷新"。
        //   主线程下发的 base 优先，self.location.origin 只作兜底（Worker 的
        //   origin 与页面同源，blob: 继承之）。
        function _statusUrl() {
            return (API_BASE || self.location.origin || '')
                + '/api/trader/auto-order/status';
        }

        // 单次请求超时（AbortController 手写版，不用 AbortSignal.timeout ——
        // 那是 Chrome 103+ 才有）。为什么必须有：fetch 默认**永不超时**，
        // 服务端万一 hang 住（线程池占满 / 锁等待），上一轮 fetch 永远 pending
        // 也不会自己结束 —— 表现就是"轮询活着但永远没有下一拍"。8s = 2 倍
        // 正常轮询间隔。
        function _timeoutedFetch(url) {
            if (typeof AbortController === 'undefined') {
                return fetch(url, { cache: 'no-store' });
            }
            var ctl = new AbortController();
            var killer = setTimeout(function () { ctl.abort(); }, 8000);
            return fetch(url, { cache: 'no-store', signal: ctl.signal })
                .finally(function () { clearTimeout(killer); });
        }

        function _poll() {
            _timeoutedFetch(_statusUrl())
                .then(function (r) {
                    if (!r.ok) return null;      // HTTP 4xx/5xx：本轮放弃，下轮再试
                    return r.json();
                })
                .then(function (j) {
                    if (j) self.postMessage({ type: 'status', data: j });
                })
                .catch(function (e) {
                    // 不再静默：把失败回传主线程打 console.error。
                    //   静默 catch 正是这次根因潜伏一整天的直接原因 —— 同样的
                    //   失败若再发生，F12 里能立刻看到，而不是靠"现象猜"。
                    self.postMessage({ type: 'poll-error',
                        message: String((e && e.message) || e) });
                });
        }

        self.onmessage = function (e) {
            var d = e.data || {};
            if (d.type === 'start') {
                if (d.base) API_BASE = d.base;
                if (_timer) clearInterval(_timer);
                _timer = setInterval(_poll, POLL_MS);
                _poll();
            } else if (d.type === 'stop') {
                if (_timer) { clearInterval(_timer); _timer = null; }
            }
        };
`;

        // 轮询：实时模式下每 5s 刷新一次状态。
        // 轮询本体在上方 AO_WORKER_SRC（Web Worker）：后台标签的主线程
        // setInterval 会被 Chrome intensive throttling 节流到 ~1 次/分钟
        //（页面隐藏 ≥5 分钟后生效），Worker 内定时器不受该节流 —— 这正是
        // 2026-09-23「右下角系统通知延迟一分钟」的根因。Worker 创建失败
        //（无 Worker 环境 / 老浏览器）回退主线程 setInterval（旧行为，含
        // 实时页可见性判断；后台节流的延迟边界在该回退路径下仍然存在）。
        //
        // 可见性门控的取舍（与旧版**唯一**的行为差异，刻意保留，勿"对齐"回去）：
        //   旧版两条路径都有 `wrap.visible` 门控 —— 只有实时页可见才拉 status。
        //   Worker 路径必须去掉它，因为 p64 后台系统通知正是"页面隐藏时也要
        //   及时弹"的需求本身：加回门控 = 后台标签永不轮询 = 本次改动动机归零。
        //   代价只是页面不在实时页时仍每 5s 一次轻量 GET（status 是纯内存读）。
        //   回退路径保留门控：那条路径本就跑在老浏览器上、且已被节流到分钟级，
        //   它拿不到及时通知，留门控只为少发无谓请求 —— 两条路径的语义差是
        //   能力差导致的，不是漏写。
        (function startAutoOrderPolling() {
            let fellBack = false;
            function fallback() {
                if (fellBack) return;
                fellBack = true;
                autoOrderPollTimer = setInterval(function() {
                    const wrap = document.getElementById('auto-order-wrap');
                    if (wrap && wrap.classList.contains('visible')) {
                        pollAutoOrderStatus();
                    }
                }, 5000);
            }
            try {
                if (typeof Worker === 'undefined') { fallback(); return; }
                const _wblob = new Blob([AO_WORKER_SRC],
                    { type: 'application/javascript' });
                const w = new Worker(URL.createObjectURL(_wblob));
                w.onmessage = function(e) {
                    const d = e.data || {};
                    if (d.type === 'status' && d.data) applyAutoOrderStatus(d.data);
                    else if (d.type === 'poll-error') console.error('[auto-order] Worker 轮询失败: ' + d.message);
                };
                w.onerror = function() { fallback(); };
                autoOrderWorker = w;
                // 启动轮询：Worker 侧定时器只在收到 {type:'start'} 时才建立
                //（协议见 AO_WORKER_SRC 注释）。少了这一行 = Worker 建了却
                // 永不轮询，而 fallback 只在「无 Worker / 构造抛错 / onerror」
                // 三条路径触发 —— Blob Worker 语法正确不会走 onerror，于是
                // 新旧两条轮询路径同时归零：开关态、账户三态、未确认告警、
                // p64 系统通知、引擎账本、保护价徽标全部停摆，且页面无任何
                // 报错（静默失效）。接线由 test_p66 [4] 组用 node 跑真片段
                // 守卫：删掉这一行该组必红。
                //
                // base: location.origin —— **必带**。Worker 的 base 是 blob: URL
                // （cannot-be-a-base），根相对路径在那里解析不出来（2026-09-24
                // 根因，实测 fetch('/api/...') 抛 TypeError: Failed to parse URL
                // from /api/...），status 必须由主线程把 origin 送进去拼成绝对
                // URL。接线同样由 test_p66 [4-U8] 守卫：把 base 去掉该组必红。
                w.postMessage({ type: 'start', base: location.origin });
            } catch (e) { fallback(); }
        })();

        init();

        // 周期映射以后端为单一事实源：启动时从 /api/health 拉取周期映射，覆盖本地兜底常量
        (async function loadFreqMapFromBackend() {
            try {
                const resp = await fetch("/api/health", { cache: "no-store" });
                if (!resp.ok) return;
                const data = await resp.json();
                if (data && data.freq_sec_map && Object.keys(data.freq_sec_map).length > 0) {
                    FREQ_SEC_MAP_JS = data.freq_sec_map;
                }
                // 前端视口默认K线根数：优先用后端配置 VIEW_COUNT（校验为正整数，否则保留默认）
                if (data && data.config && typeof data.config.view_count === 'number'
                    && data.config.view_count > 0) {
                    VIEW_COUNT = data.config.view_count;
                }
                // 流通市值过滤下限：后端 SCAN_MIN_FLOAT_MC 为单一事实源，仅用于输入框
                // placeholder 与「未配置」语义，不覆盖用户显式设置值。
                if (data && data.config && typeof data.config.scan_min_float_mc === 'number'
                    && data.config.scan_min_float_mc >= 0) {
                    _scanMinFloatMcServer = data.config.scan_min_float_mc;
                    var _mcInput2 = document.getElementById("scan-min-float-mc");
                    if (_mcInput2) _mcInput2.placeholder = String(_scanMinFloatMcServer);
                }
                // 放量扫描比较窗口根数：同样以后端 SCAN_FANGLIANG_WINDOW_BARS 为
                // 单一事实源，仅用于结果面板的口径披露文案（不参与判定）。
                if (data && data.config
                    && typeof data.config.scan_fangliang_window_bars === 'number'
                    && data.config.scan_fangliang_window_bars >= 1) {
                    _scanFangliangWindowBars = data.config.scan_fangliang_window_bars;
                }
            } catch (e) { /* 离线兜底：保留本地常量 */ }
        })();

        // 关闭/刷新页面时保存状态（仅股票，期货不保存）
        window.addEventListener('beforeunload', function() { saveLastState(); saveLastView(); });


        // ChanApp 暴露至全局（控制台调试 ChanApp.state 入口；内部仍走闭包）
        window.ChanApp = ChanApp;

    })();