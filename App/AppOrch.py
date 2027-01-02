# -*- coding: utf-8 -*-
"""
App/AppOrch.py —— 业务编排层（服务层）聚合入口
=========================================================================
本文件为聚合入口（re-export），各功能文件按业务能力拆分
（App + 动词命名，与 AppConfig/AppData/AppEngine 平铺）：
  - AppChart.py      图表交互（左上角输入代码、切换周期、双窗口、复盘、手动选点、红框中枢）
  - AppSSE.py        SSE 实时流（期货实时行情推送 / 期货复盘 / 期货选点 / 期货元数据）
  - AppScan.py       股票扫描（右上角「股票扫描」按钮）
  - AppRefresh.py    刷新（右上角「刷新」按钮：股票名/指数归属/PE-TTM/板块）

标注归 AppChart（图表右键标注属图表交互域）。

本文件持有：
  - 领域异常层级 re-export（AppError 等 7 类，定义在 App/AppErrors.py；
    Test/test_phase2_guards.py 引用）
  - SHARED_RESOURCE_REGISTRY 共享资源登记表（按资源索引，取代原
    LOCK_POLICY；Test/test_phase3_guards.py 守护）
  - 全部业务函数 re-export（FrontAPI 的 orch.xxx 调用零改动）

依赖方向：
  FrontAPI.py → App/AppOrch.py → 各功能文件 → AppEngine / AppData（单向）

锁：本层不持有锁。共享资源的锁由各持有者（AppData / AppScanPool /
AppRefresh / DataAPI）按资源持有，登记表见 SHARED_RESOURCE_REGISTRY。

使用方式：
    from App.AppOrch import analyze_stock, Scanner, call_analysis
    result = call_analysis("sh600519", freq="d")
"""
# ── 各功能域 re-export ─────────────────────────────────────────────────
from App.AppChart import (
    call_analysis, analyze_stock,
    call_manual_select_point, call_futures_manual_select_point,
    call_compute_red_range_zs,
    stock_manual_select_point, futures_manual_select_point, compute_red_range_zs,
    search_stocks,
    get_annotations, handle_annotation_action, call_stock_tpsl, call_stock_backtest,
    clear_saved_point, futures_clear_saved_point,
    save_last_code_freq, load_last_code_freq,
    futures_cleanup, get_futures_aliases, get_futures_name,
    tq_available, get_futures_freqs, get_futures_freq_sec_map,
    get_stock_names_cache_file,
)
from App.AppScan import (
    Scanner, scanner,
    get_annotated_codes, read_zxg_stocks, zxg_save, zxg_note_status,
    save_scan_to_ths_cloud,
    load_float_mc_cache, fetch_float_mc_all, update_float_mc_cache,
)
from App.AppRefresh import (
    load_stock_names_from_cache_file, refresh_stock_names,
    load_index_belong_cache, get_pe_ttm, get_index_belong,
    refresh_status, refresh_stock_names_async,
)
from App.AppMargin import call_margin
# ETF份额（AppETFShare）：上交所每日披露的 ETF 基金流通份额（日频缓存 + 后台回补）
from App.AppETFShare import call_etf_share
# 成长/价值（AppGrowthValue）：创业板指/科创50 ÷ 中证红利 日收盘比值（各口径全历史）
from App.AppGrowthValue import call_growth_value
# 股债收益差（AppEquityBond）：沪深300 PE-TTM倒数 − 中国10年期国债收益率
#   （中证官网 PE-TTM + eltdx 国债，2012-09 起月频）
from App.AppEquityBond import call_equity_bond
from App.AppAMO import call_amo
# 预测量能（AppEnergy）：盘中实时口径，走 eltdx 7709（与市场量能的本地日线口径不同源）
from App.AppEnergy import call_energy
# PE/PB Band（AppPEPB）：A 股个股（eltdx 7615/7709）/ 港股个股（F10 港股 band
# 入口，一次取全）/ A 股指数（中证官网）三条 10Y 日频估值链
from App.AppPEPB import call_pepb
# 自动下单（AppTrader）：进程托管单例 + 三个 call_* 漏斗（API 层只认 orch.*）
from App.AppTrader import AppTrader, trader  # noqa: E402


def call_trader_start(out_dir=None, symbol=None, freq=None, sse_base=None,
                      link=None):
    """启动交易引擎子进程（实盘安全闸门在 AppTrader.start 内预检）。

    配置统一来自 Trading/Config.py（无 config.json）。
    symbol/freq/sse_base：前端开关传当前页面品种/周期/服务地址，
    引擎以 --source sse 订阅 chan.py 行情流（缺省走 cfg.source / 内置默认）。
    link：登录链路（simnow / live），前端选择框的选中值；指定后以环境变量
    注入子进程覆盖 broker 三件套，免掉"切换登录方式要手改 .env"。
    """
    return trader.start(out_dir=out_dir, symbol=symbol, freq=freq,
                        sse_base=sse_base, link=link)


def call_trader_stop(timeout=None, symbol=None):
    """关闭自动下单：写 .stop_request → 引擎锁全部未锁定持仓 → 优雅退出。

    timeout：可选覆盖优雅退出宽限（秒）。服务退出（lifespan）场景建议传短
    超时，避免关服务等满 150s 或与 uvicorn graceful-shutdown 阈值
    冲突被强杀；用户主动点关闭则用默认宽限。
    symbol：带品种 → 只停该品种的运行中实例（品种互斥保证至多一个，§3.10.2）；
    不带 → 停全部（兼容旧前端调用与 lifespan 服务退出）。
    """
    return trader.stop(timeout=timeout, symbol=symbol)


def call_trader_status():
    """自动下单状态快照（进程 + 引擎开关 + 持仓 + 未确认告警）。"""
    return trader.status()


def call_trader_ack(ts=None):
    """确认自动下单告警（D11）：把 ack 水位写进自动下单子进程的 state.db。

    ts 为水位线（前端弹完告警框后回传）；已确认的告警不再随 status 下发。
    """
    return trader.ack_alerts(ts=ts)


def call_trader_set_bsp_filter(types=None):
    """写入「买卖点类型过滤」勾选（显示设置 → 自动下单信号门）。

    types：{"0": true, "1": false, "2": true, "3": true} 形态的勾选表，
    与 K 线图「显示设置 → 买卖点类型（可多选）」同一份勾选。
    写进自动下单子进程的 state.db，引擎每个信号现读 → 盘中改勾选即时生效。
    """
    return trader.set_bsp_filter(types=types)


def call_trader_get_bsp_filter():
    """读回「买卖点类型过滤」的实际生效值（None = 从未设置，全部放行）。"""
    return trader.get_bsp_filter()


def call_trader_ledger():
    """账本面板聚合投影（§3.10.1）：全部实例按 登录方式 → 品种 分组。

    数据 = 运行中实例（内存注册表）∪ 全部实例目录（State/<登录方式>/<品种键>
    两层扫描）；已停止实例读其 state.db 持久投影（引擎关着也能看账本）。
    """
    return trader.ledger()


def call_trader_check_symbol(symbol=None):
    """查询某品种是否允许自动下单（前端开关的前置提示出口，2026-09-14）。

    与「K线图 vs 自动下单 解耦」配套：看行情不设品种限制，品种约束只在
    下单侧。前端在开启自动下单前先调它，不通过则弹「不支持自动下单」且不发
    启动请求 —— 避免"点一下就报错"。闸门实现与 start() 同源（见
    AppTrader.check_symbol_allowed），本函数只做漏斗。
    """
    return trader.check_symbol_allowed(symbol=symbol)


def call_trader_trades(symbol=None, union=True):
    """K 线页「成交统计」面板：按品种汇总已兑现成交（账户无关，simnow+实盘合并）。

    symbol 为前端当前品种（chartData.meta.symbol）；union=True 合并全部 state.db。
    """
    return trader.trades_stats(symbol=symbol, union=union)



# ═══════════════════════════════════════════════════════════════════════
# 共享资源登记表（按「资源」索引，不是按「入口」索引）
# =====================================================================
# 为什么改主键：原 LOCK_POLICY 以「入口函数名」为主键、以 SERIAL/SCAN/…
# 为类别，表里没有一列写着「护哪个资源」。结果锁与资源对不上号——同一份
# 缓存被两把不同的外层锁「恰好」覆盖，新增一条访问路径就会静默漏锁。
#
# 判断顺序（对每个数据问三句，再决定要不要锁）：
#   ① 被哪种执行体承载？（事件循环 / 线程池 / 进程池 worker / SSE 常驻线程）
#   ② 在哪个作用域共享？（进程内堆 / 跨进程文件 / 每请求局部 / 只读）
#   ③ 存在跨执行体的**写-写**或**读-改-写**吗？（纯只读共享不需要锁）
#
# 锁的作用域必须与资源的作用域同级：
#   进程内堆对象 → threading.Lock / RLock
#   跨进程       → OS 层（SQLite WAL / fcntl / multiprocessing.Lock）
#                  ⚠ threading.Lock 跨进程**无效但看起来有效**，是最大陷阱
#   事件循环内   → asyncio.Lock，且临界区不得跨 await
#
# 消除共享优先于加锁：CTdxAPI._tdx_data 原是类变量（进程级共享），改为
# 每请求线程局部注入后，AppEngine._stock_analysis_lock 与 AppChart.
# _ENGINE_LOCK 一并删除——两把锁护的是同一个根因。
# 完整论述见 Docs/chan_lock_design_v5.md。
# ═══════════════════════════════════════════════════════════════════════

# 资源名 → (作用域, 保护手段, 访问者, 说明)
SHARED_RESOURCE_REGISTRY = {
    "stocks_analysis_cache": (
        "进程内", "AppData._stocks_cache_lock (RLock)", "REST / SSE",
        "股票分析结果 LRU（含 dual_main/dual_sub 结构化键）+ 股票下窗 CChan "
        "运行时缓存。读写/淘汰/失效全部经 app_data.cache_* / "
        "stocks_sub_cache_*，每个入口各自持锁。"),
    "futures_analysis_cache": (
        "进程内", "AppData._futures_cache_lock (RLock)", "SSE 写 / REST 读、清",
        "期货下窗 CChan。独立成锁：不应与 REST 的毫秒级缓存操作抢同一把锁。"
        "【v6 更正】写者不是「SSE 常驻线程」——starlette 对同步生成器是**每帧"
        "一次独立的 anyio.to_thread.run_sync**，SSE 帧就跑在普通线程池线程上，"
        "与连接无绑定，不要据此推导任何免锁结论。"),
    "user_store_files": (
        "进程内 + 文件", "AppData._user_store_lock (RLock) + 原子落盘",
        "REST / worker（只读加载）",
        "标注 text_annotation.json、选点 saved_point.csv、last_code_freq.json、"
        "float_mc_cache.json、zxg.blk。都是短耗时读-改-写，合并为一把锁消除"
        "跨锁顺序死锁；统一走 safe_write_json_file / _atomic_write_text。"),
    "scan_pool": (
        "进程内", "AppScanPool._scan_pool_lock", "REST",
        "ProcessPool 单例 + _active_scans 引用计数。护的是「父进程的池对象」，"
        "不是 worker 之间的共享——后者归 OS 管。"),
    "scan_tasks.db": (
        "跨进程", "SQLite WAL + busy_timeout（OS 文件锁）",
        "REST / ProcessPool worker",
        "批量扫描结果。跨进程资源**不能**用 threading.Lock 保护，真正生效的"
        "是 SQLite 自身的 WAL 与写重试。"),
    "refresh_status": (
        "进程内", "AppRefresh._refresh_state_lock（写经 _set_refresh_status）",
        "REST / 刷新工作线程",
        "刷新进度字典；running 的「检查 + 置位」必须在锁内完成（CAS）。"
        "v6 修正：原先**只有读者**持锁、写者全裸写，属「看起来有锁」——"
        "现已收敛到 _set_refresh_status，读快照与写真正互斥。"),
    # ── v6 补登记（v5 漏项，见 Docs/chan_lock_audit_v6.md）────────────
    "meta_caches（_names / _pe / _belong）": (
        "进程内", "AppData._meta_cache_lock (RLock)", "REST / 刷新工作线程 / 扫描线程",
        "股票名称 / PE-TTM / 指数归属三张惰性表。v5 **完全未登记**：写者是刷新"
        "线程（replace_names / merge_index_belong 的 clear()+update()），读者"
        "是全部 REST 与扫描线程。点查（.get）在 CPython 下原子，**遍历不安全**"
        "——遍历一律经 names_snapshot() / pe_snapshot() / belong_snapshot()。"
        "惰性加载改为「先填本地字典、整体提交后才置 loaded 旗」+ 双检锁，"
        "杜绝并发读者拿到半成品（原实现先置位后填充，且 flag 一旦为真本轮不再重试）。"
        "注：本条目**不含** _float_mc（流通市值）——它不归 _meta_cache_lock 管，"
        "见下一条。"),
    "float_mc 缓存（_float_mc / _float_mc_loaded / _float_mc_saved_at）": (
        "进程内", "AppData._user_store_lock (RLock)", "刷新工作线程（写） / 扫描预过滤（读）",
        "流通市值缓存。v5/v6 均**漏登**：原 meta_caches 条目只写了 "
        "_names / _pe / _belong，而 _float_mc 实际由 _user_store_lock 保护"
        "（load_float_mc_cache / update_float_mc_cache 两条写路径同一把锁，"
        "与用户态文件写共用）。属「登记表挂名不实」——条目在，覆盖面不对。"
        "读侧 get_float_mc_from_cache / float_mc_cache_stale 为无锁点查，"
        "按本项目既定标准（点查在 CPython 下原子）可接受；但**遍历**须先"
        "取快照，勿直接碰 float_mc_cache_raw_unsafe 裸出口。"),
    "scan_skip_log（已下沉为每次扫描私有）": (
        "每任务局部", "AppScan._ScanSession.lock（经 append/clear/snapshot/count 访问器，按 scan_token 定位）",
        "REST / 扫描收割线程",
        "扫描跳过明细列表。v5 **整个漏登**：追加者是收割线程，清空/遍历/计数"
        "者是 REST 线程。list.append 原子，但 clear 与「len + 遍历」的组合不原子，"
        "清空插进遍历中途会让明细整批丢失或串批次——不抛异常，故长期无人发现。"
        "v1.2 随 X3 再下沉：原为**进程级单例**，加锁只解决丢失，解决不了跨页"
        "串批（A 页开始会清空 B 页的记录、B 页结束会打印 A 页的明细）。现每次"
        "扫描一个 _ScanSession 按 scan_token 索引，收割线程经 task_id → "
        "scan_token 反查写回发起它的那一次扫描。"),
    "futures_sub_chan 对象图": (
        "进程内", "AppData._futures_chan_locks（按 key 的 RLock）+ _futures_cache_lock",
        "SSE（写） / REST（读）",
        "期货下窗 CChan。容器由 _futures_cache_lock 保护，但**缓存里存的是活着的"
        "对象图**：SSE 每根K线 step_load→do_init 就地清空重建 kl_datas，容器锁护"
        "不住读取方拿到指针之后的遍历。故按 key 单列对象图锁，让「SSE 重建」与"
        "「REST 遍历」互斥；读取方临界区压到最小（锁内只做 list(bi_list) 浅拷贝）。"),
    "zxg.blk（跨进程）": (
        "跨进程", "AppData._user_store_lock + file_lock（OS 级）+ 原子落盘",
        "REST / 独立同步脚本进程",
        "v6 修正：原登记表称「由 _user_store_lock + 原子落盘保护」，但生产路由"
        "走的 save_to_zxg_blk 是**无锁非原子追加**；且另一写者 sync_zxg_blk 跑在"
        "**独立脚本进程**里，threading.Lock 对它天然无效——正是 §1.2 点名的最危险"
        "误用，只是它出现在文件层而没被识别。现已统一为读-改-写 + 原子落盘，"
        "并叠加 OS 级文件锁覆盖跨进程场景。"),
    "xdxr_cache": (
        "进程内", "DataAPI.TdxAPI._xdxr_lock", "REST / worker（各进程独立）",
        "除权除息缓存，DataAPI 内部，与本层正交。"),
    "tq_session_registry": (
        "进程内", "DataAPI.TqSdkCSSESource._ACTIVE_SOURCES_LOCK / 实例 _lock",
        "SSE / REST（close_all）",
        "TqApi 活跃源注册表与单源记录缓存，DataAPI 内部，与本层正交。"),
    # ── 已消除的共享（无需锁；登记在此以防回潮）──────────────────
    "CTdxAPI._tdx_data": (
        "每请求局部", "无需锁（tdx_data_context 线程局部注入）",
        "REST / worker",
        "原为类变量、进程级共享，是 _stock_analysis_lock + _ENGINE_LOCK 的"
        "唯一根因。改为每请求注入后数据全程是调用方局部变量，CChan 构建"
        "天然线程安全。"),
    "CChan / TqApi / CTqSdkSession": (
        "每连接局部", "无需锁", "SSE",
        "SSE 每连接独立 TqApi + CChan + 记录缓存（session_context 绑定）。"
        "注意这不代表 SSE 线程与 REST 线程隔离——app_data 仍然共享。"
        "【v6 更正】绑定方式必须是**逐帧重绑定**（AppSSE._per_frame_session）："
        "每帧一次独立线程派发，生成器入口 `session_set` 一次只能覆盖第一帧，"
        "实测 6 连接×12 帧有 4/6 跨线程、28 帧读到别人会话。且**不可用 "
        "contextvars 替代**（run_sync 在上下文副本里执行，帧内 set 不回传）。"),
    "app_config / vipdoc .day / FREQ_SEC_MAP": (
        "只读共享", "无需锁（无写者）", "全部",
        "启动后只读。判断标准是「有没有写者」，不是「是不是共享」。"),
}


# ═══════════════════════════════════════════════════════════════════════
# 领域异常层级（定义在 App/AppErrors.py）
# 服务层只抛领域异常，API 层通过统一中间件捕获。
# ═══════════════════════════════════════════════════════════════════════

from App.AppErrors import (
    AppError,
    BadRequestError,
    DataFetchError,
    AnalysisError,
    ConfigError,
    NotFoundError,
    PersistenceError,
)


# ═══════════════════════════════════════════════════════════════════════
# 兼容别名：旧 import 路径仍可用
# ═══════════════════════════════════════════════════════════════════════

# ScannerService 旧名兼容（Test/test_phase3_guards.py 等引用）
ScannerService = Scanner

__all__ = [
    # 异常
    "AppError", "BadRequestError", "DataFetchError", "AnalysisError",
    "ConfigError", "NotFoundError", "PersistenceError",
    # 共享资源登记表（按资源索引）
    "SHARED_RESOURCE_REGISTRY",
    # 分析漏斗（AppChart）
    "call_analysis", "analyze_stock", "call_stock_tpsl", "call_stock_backtest",
    "call_manual_select_point", "call_futures_manual_select_point",
    "call_compute_red_range_zs",
    "stock_manual_select_point", "futures_manual_select_point",
    "compute_red_range_zs",
    "search_stocks",
    "clear_saved_point", "futures_clear_saved_point",
    "save_last_code_freq", "load_last_code_freq",
    "futures_cleanup", "get_futures_aliases", "get_futures_name",
    "tq_available", "get_futures_freqs", "get_futures_freq_sec_map",
    "get_stock_names_cache_file",
    # 扫描（AppScan）
    "Scanner", "ScannerService", "scanner",
    "get_annotated_codes", "read_zxg_stocks", "zxg_save", "zxg_note_status",
    "save_scan_to_ths_cloud",
    "load_float_mc_cache", "fetch_float_mc_all",
    "update_float_mc_cache",
    # 刷新（AppRefresh）
    "load_stock_names_from_cache_file", "refresh_stock_names",
    "load_index_belong_cache", "get_pe_ttm",
    "get_index_belong", "refresh_status", "refresh_stock_names_async",
    # 两融余额（AppMargin）
    "call_margin",
    # ETF份额（AppETFShare）
    "call_etf_share",
    # 成长/价值（AppGrowthValue）
    "call_growth_value",
    # 股债收益差（AppEquityBond）
    "call_equity_bond",
    # 市场量能（AppAMO）
    "call_amo",
    # 预测量能（AppEnergy）
    "call_energy",
    # PE/PB Band（AppPEPB）
    "call_pepb",
    # 标注（AppChart）
    "get_annotations", "handle_annotation_action",
    # 自动下单（AppTrader）
    "AppTrader", "trader",
    "call_trader_start", "call_trader_stop", "call_trader_status",
    "call_trader_ledger",
    "call_trader_ack", "call_trader_check_symbol", "call_trader_trades",
    "call_trader_set_bsp_filter", "call_trader_get_bsp_filter",
]
