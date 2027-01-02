# -*- coding: utf-8 -*-
"""
FrontAPI.py —— FastAPI 统一入口 · 面向前端 · REST + SSE
=========================================================================
单一路由源：全部 REST 路由与 SSE 流端点收敛于本文件，路由保持薄
（参数校验 + run_in_threadpool(orch.*) + 响应组装），业务段在 App/AppOrch.py。
引擎调用一律经 AppOrch 的 call_* 漏斗，本文件不直连引擎分析函数
（Test/test_phase3_guards.py G3 守护）。
SSE 实时流为同步生成器（每连接一条常驻线程，Starlette 在线程池中迭代，
阻塞调用不占事件循环）；生成器实现位于 App/AppSSE.py，数据源抽象
CSSESource/CTqSdkSession 位于 DataAPI/TqSdkCSSESource.py，本文件仅 re-export。

执行体（决定了哪些资源是共享的）：
    事件循环线程   async def 且内部无阻塞的路由（/api/health 等）
    线程池        绝大多数 REST（run_in_threadpool，默认 40 线程）
    进程池 worker  批量扫描（/scan/submit → spawn worker，内存隔离）
    SSE 常驻线程   /api/futures/read/stream（同步生成器，每连接 1 条）

锁：路由层不持锁。共享资源的锁由各持有者按资源持有，登记表见
AppOrch.SHARED_RESOURCE_REGISTRY（按资源索引，不是按入口索引）。
分析路径已免锁——CChan 构建经 tdx_data_context 每请求线程局部注入。

启动：
    python FrontAPI.py                     # 推荐入口（端口/地址走 App/AppConfig.py）
    uvicorn FrontAPI:app --port 18081      # 等效
"""
import sys
import os
import time
import traceback
from contextlib import asynccontextmanager



# ── 仓库根目录引导（App/ 包位于仓库根）────────────────────────────────
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

# Python 3.10 兼容垫片（原项目使用 typing.Self，需 3.11+；3.11+ 下自动跳过）
import typing
if not hasattr(typing, "Self"):
    try:
        from typing_extensions import Self
        typing.Self = Self
    except ImportError:
        pass

from fastapi import FastAPI, Query, HTTPException, Body, APIRouter, Request, Path
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, JSONResponse, FileResponse
from fastapi.concurrency import run_in_threadpool

from App.AppConfig import app_config
from App import AppOrch as orch
from App.AppOrch import AppError  # 领域异常统一在服务层定义

from App.AppLog import get_logger
# 统一 logger 名（AppLog 格式已不含 [%(name)s]，name 不再显示于日志）
log = get_logger("FrontAPI")

# 分析引擎层：引擎入口一律走 orch.* 漏斗，此处仅读取常量/纯函数/SSE 调试旗
from App import AppEngine as m  # noqa: F401
# SSE 实时流 / 期货功能域：SSE 内部实现位于 App/AppSSE.py
from App import AppSSE as _sse  # noqa: F401
# SSE 数据源抽象：tqsdk 仅在 DataAPI 层可见；API 层经 AppSSE re-export 消费，
# 不直连 DataAPI.TqSdkCSSESource（CSSESource 供注入用例，close_all 供退出回收）
from App.AppSSE import (  # noqa: F401
    CSSESource,
    close_all,
)


# ═══════════════════════════════════════════════════════════════════════
# 应用组装
# ═══════════════════════════════════════════════════════════════════════

@asynccontextmanager
async def lifespan(app):
    """应用生命周期：关闭时优雅回收 ProcessPool 与活跃 CTqSdkSession。

    未回收时 Ctrl+C 会让 worker 进程在 call_queue.get() 阻塞处收到
    KeyboardInterrupt 并打印 traceback（实测 SpawnProcess-1）。
    CTqSdkSession 同理：服务器退出时事件循环即将关闭，必须在此显式
    _close_all_sources() 关闭所有 TqApi（同步生成器 finally 虽可靠，
    但服务器退出时生成器可能仍在 wait_update 阻塞，主动回收更确定），
    否则进程退出时 TqApi 内部挂起任务被销毁，触发
    「Task was destroyed but it is pending!」级联。
    """
    yield
    try:
        from App.AppScanPool import shutdown as scan_pool_shutdown
        scan_pool_shutdown()
    except Exception as exc:  # noqa: BLE001 —— 关闭兜底不阻断退出
        log.info(f"[FrontAPI] 关闭 ProcessPool 异常: {type(exc).__name__}: {exc}")
    try:
        # run_in_threadpool：close_all 等待各生成器线程完成
        # api.close()（最迟 0.1s），不能阻塞事件循环
        await run_in_threadpool(close_all)
    except Exception as exc:  # noqa: BLE001 —— 关闭兜底不阻断退出
        log.info(f"[FrontAPI] 关闭 CTqSdkSession 异常: {type(exc).__name__}: {exc}")
    # 父进程(FastAPI)退出 → 自动下单子进程优雅收尾：
    #   服务退出后 SSE 源即消失，若不管子进程会无限重连空转成孤儿。
    #   此处 SIGTERM 子进程 → shutdown_and_lock_all（停信号 + 锁全部未锁定
    #   持仓）→ 优雅退出，不在服务退出后留下无人托管的交易进程。
    #   关服务用短超时（30s），别等满默认 150s（撞 uvicorn
    #   graceful-shutdown 阈值会被整服务强杀、连子进程收尾机会都没有）。
    try:
        await run_in_threadpool(orch.call_trader_stop, 30)
    except Exception as exc:  # noqa: BLE001 —— 关闭兜底不阻断退出
        log.info(f"[FrontAPI] 关闭自动下单子进程异常: {type(exc).__name__}: {exc}")


app = FastAPI(title="缠论分析 API", version="1.2.0", docs_url="/docs",
              lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_request(request: Request, call_next):
    """仅记录请求异常；正常请求不再打印 → / ← 起止日志（避免刷屏）。"""
    try:
        return await call_next(request)
    except Exception:
        log.error("%s %s 异常", request.method, request.url.path)
        raise


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    """领域异常 → 统一日志 + 统一 JSON（状态码读取异常自身）"""
    log.info(f"领域异常 {exc.__class__.__name__}: {exc} ({request.url.path})")
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.__class__.__name__, "detail": str(exc)},
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    """未预期异常兜底：500 + 日志，不向客户端泄漏内部细节"""
    traceback.print_exc()
    return JSONResponse(
        status_code=500,
        content={"error": "InternalError", "detail": "服务器内部错误"},
    )


@app.get("/api/health", tags=["meta"])
async def api_health():
    """健康检查：入口标识 + 配置摘要（凭据打码）+ 周期映射（前端共享）"""
    # 周期映射以后端为单一事实源（CTqSdkAPI.FREQ_SEC_MAP 接口属性），
    # 前端经 /api/health 拉取；取数经期货域元数据出口，API 层不直连
    # DataAPI.TqSdkAPI。
    _freq_sec_map = _sse.get_futures_freq_sec_map()
    return {
        "status": "ok",
        "entry": "FrontAPI",
        "version": app.version,
        "symbol_code": m.SYMBOL_CODE,
        "config": app_config.as_dict(redact=True),
        "freq_sec_map": _freq_sec_map,
    }


# ═══════════════════════════════════════════════════════════════════════
# 辅助：统一 JSON 响应
# ═══════════════════════════════════════════════════════════════════════

def _json_response(data, status_code: int = 200):
    """统一 JSON 返回（带无缓存响应头）"""
    return JSONResponse(
        content=data,
        status_code=status_code,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


# ═══════════════════════════════════════════════════════════════════════
# SSE · 数据源抽象
# CSSESourceClosed / CSSESource / CTqSdkSession / 注册表的实现位于
# DataAPI/TqSdkCSSESource.py（tqsdk 仅在 DataAPI 层可见）；
# FrontAPI 仅引用自身消费的符号（CSSESource 注入用例 / close_all 退出回收），
# CSSESourceClosed 与 CTqSdkSession 由 AppSSE/测试直连原模块，不在此转口。
# ═══════════════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════════════
# SSE · 同步生成器（每连接一条常驻线程）
# 生成器实现位于 App/AppSSE.py，此处仅 re-export，
# 保持 FrontAPI.sse_futures_stream_single/dual 对测试（test_sse_gray /
# test_sse_sequence / test_phase3_guards）与路由可见，入口保持「薄」。
# 数据源抽象（CSSESource/CTqSdkSession）在 DataAPI/TqSdkCSSESource.py；
# 业务函数（init_chan_symbol/_extract_realtime_snapshot/_sse_frame 等）
# 在 App/AppSSE.py —— 生成器按「src 协议 + 服务层业务函数」消费，不触碰 tqsdk。
# ═══════════════════════════════════════════════════════════════════════
from App.AppSSE import (  # noqa: F401
    sse_futures_stream_single,
    sse_futures_stream_dual,
    _sse_frame,
    _validate_futures_dual_pair,
    _validate_futures_freq,
)



# ═══════════════════════════════════════════════════════════════════════
# REST 路由（单一路由源）
# 路由保持薄：参数校验 + run_in_threadpool(orch.*) + 响应组装。
# 引擎调用全部走 AppOrch 漏斗（共享资源登记表见 AppOrch.SHARED_RESOURCE_REGISTRY）。
# ═══════════════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════════════
# API 命名规范（定稿 · 新增接口请遵守）
# ═══════════════════════════════════════════════════════════════════════
# 一、函数/路径统一结构：api + [stocks|futures] + 动词 + 名字
#     股票独有带 stocks；期货独有带 futures；共用不带前缀。
# 二、动词统一约定：
#     读取只读数据      →  read        （不用 get）
#     写入/持久化       →  save        （不用 write）
#     触发类动作        →  start/end/close/cancel/submit/refresh/cleanup
#     选点/删点         →  select / delete
#     设置              →  set
# 三、动作动词精确语义：
#     end     正常结束一个进行中的过程/会话（如扫描正常收尾）
#     close   关闭面板/界面、清理缓存（UI 层）
#     cancel  中途终止一个进行中的任务（协作式，worker 检查标志后停止）
#     abort   强制/紧急中断（立即停止、丢弃未完成工作；当前无使用场景，不保留端点）
# ═══════════════════════════════════════════════════════════════════════
router = APIRouter()


# ── 路由 — 核心数据 ───────────────────────────────────────────────────

@router.get("/api/stocks/{code}/analyze")
async def api_stocks_analyze(
    code: str = Path(...),
    freq: str = Query("d"),
    end_date: str = Query(None),
    start_time: str = Query(None),
    sub_start_time: str = Query(None),
    dual: bool = Query(False),
    sub_freq: str = Query(None),
):
    """获取股票缠论分析数据（orch.call_analysis）
    sub_start_time：双窗下窗独立选点起点（dual=1 时消费）

    **不提供强刷参数**：风险徽标与 PE/PB Band 各有 300s 进程缓存自动过期。曾有
    一个 `?nocache=1`，2026-12-06 删除——前端 10 处 /analyze 拼接都不带它（页面
    无从触发），而它声称能清的 PE/PB 缓存另有一层前端会话缓存（`_pepbCache`,
    300s）挡着，清了后端也看不到新值，属有承诺无兑现。缠论结果 LRU 本就不受
    影响：两行风险徽标已从 LRU 解耦，命中缓存也会重判（AppEngine._refresh_risk_flags）。
    """
    if not code:
        raise HTTPException(status_code=400, detail="请输入股票代码")
    try:
        result = await run_in_threadpool(orch.call_analysis, code, freq=freq,
                                         end_date=end_date, start_time=start_time,
                                         sub_start_time=sub_start_time, dual=dual,
                                         sub_freq=sub_freq)
    except AppError:
        raise  # 领域异常：交给统一异常处理器
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {exc}")

    if "error" in result:
        return _json_response(result, 400)

    # 持久化最近代码/周期（仅非复盘路径持久化；本路由 analyze 到不了期货——
    # analyze_stock 入口对期货代码已明确拒绝，market!="futures" 属历史防御）
    #
    # （多页语义，非并发缺陷）：这是**进程级单例**，多页浏览不同标
    # 的时互相覆盖，最终只记住最后 analyze 的那一个。
    #   · 并发安全性：已达标。save_last_code_freq 持 _user_store_lock +
    #     原子落盘，多页同时写不会写坏文件——**不需要再加锁**。
    #   · 语义：名称是「上次查看」，多页下"最后看的那个"胜出**符合**该语义，
    #     故不改行为。用户若感知为"服务端记住了我看的股票"，那是对单页时代
    #     的习惯推断，不是本功能的承诺。
    #   · 若要改成"每个标签页各记各的"，正确位置是**前端 localStorage**
    #     （它本来就是标签页级状态），而不是在后端加任何锁或分片——把会话级
    #     状态放在进程级才是共同的根因（指导书模式 A）。
    if not end_date and result.get("meta", {}).get("market") != "futures":
        await run_in_threadpool(orch.save_last_code_freq, code, freq)

    return _json_response(result)


@router.post("/api/stocks/{code}/select/point")
async def api_stocks_select_point(
    code: str = Path(...),
    freq: str = Query("d"),
    bi_idx: str = Query("-1"),
    end_date: str = Query(None),
    dual: bool = Query(False),
    sub_freq: str = Query(None),
    main_freq: str = Query(None),
):
    """股票手动选点（orch.call_manual_select_point）

    双窗选点：dual=1 时 freq=双击所在窗口周期，
    main_freq=上窗周期（下窗选点必传），sub_freq=下窗周期。
    end_date：复盘态选点（单窗）传当前复盘点——定位与重建都按
    复盘窗口 [选点, end_date] 承载（改L不改R）；双窗不支持。
    """
    if not code or bi_idx == "-1":
        raise HTTPException(status_code=400, detail="缺少必要参数 code 或 bi_idx")
    try:
        result = await run_in_threadpool(orch.call_manual_select_point, code,
                                         freq=freq, bi_idx=bi_idx,
                                         end_date=end_date, dual=dual,
                                         sub_freq=sub_freq, main_freq=main_freq)
    except AppError:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {exc}")
    if "error" in result:
        return _json_response(result, 400)
    return _json_response(result)


@router.get("/api/stocks/{code}/red-range")
async def api_stocks_red_range(
    code: str = Path(...),
    freq: str = Query("d"),
    left_date: str = Query(...),
    right_date: str = Query(...),
    end_date: str = Query(None),
):
    """红框中枢计算（orch.call_compute_red_range_zs）"""
    if not code or not left_date or not right_date:
        raise HTTPException(status_code=400, detail="参数错误: code/left_date/right_date 不能为空")
    try:
        result = await run_in_threadpool(orch.call_compute_red_range_zs, code,
                                         sub_freq=freq, left_date=left_date,
                                         right_date=right_date, end_date=end_date)
    except AppError:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {exc}")
    if "error" in result:
        return _json_response(result, 400)
    return _json_response(result)


# ── 路由 — 搜索 ───────────────────────────────────────────────────────

@router.get("/api/search")
async def api_search(q: str = Query(...)):
    """股票代码/名称/拼音搜索（orch.search_stocks，业务段已下沉）"""
    if not q:
        raise HTTPException(status_code=400, detail="请输入搜索关键词")
    result = await run_in_threadpool(orch.search_stocks, q)
    return _json_response(result)


# ── 路由 — 扫描 ───────────────────────────────────────────────────────

@router.get("/api/stocks/scan/read/candidates")
async def api_stocks_scan_read_candidates(source: str = Query("zxg"),
                                          page_index_code: str = Query(""),
                                          scan_token: str = Query(""),
                                          scan_min_float_mc: float = Query(None),
                                          freq: str = Query("d")):
    """返回股票列表（支持逗号分隔多来源；orch.Scanner.stock_list）

    page_index_code：**本次请求**要用的板块指数代码（成分股来源）。
    必须随请求传入，不能让后端去读进程级全局——多网页下
    A 页选沪深300、B 页选中证500 时，读全局会让两页都按最后设置的
    那个扫，静默扫错一整批成分股。
    scan_min_float_mc：流通市值过滤下限（亿），随本请求传入（前端设置
    抽屉配置、localStorage 持久化）；None=后端配置默认；<=0=不按市值过滤
    （仍取数 —— 市值是结果行的展示列，取数与过滤解耦）。freq：扫描周期，
    全A股候选目录随它切换（周/日→lday，分钟→fzline）。
    """
    if scan_min_float_mc is not None and scan_min_float_mc < 0:
        scan_min_float_mc = 0.0
    result = await run_in_threadpool(orch.scanner.stock_list, source,
                                     page_index_code or None, scan_token or None,
                                     scan_min_float_mc, freq)
    return _json_response(result)


@router.put("/api/stocks/scan/set/index")
async def api_stocks_scan_set_index(code: str = Query("")):
    """【已废弃】设置板块指数代码（全局兜底，仅供旧客户端兼容）

    新路径：把代码作为 page_index_code 参数传给
    GET /api/stocks/scan/read/candidates，随请求走、不落全局。
    """
    result = await run_in_threadpool(orch.scanner.set_page_index_code, code)
    if "error" in result:
        return _json_response(result, 400)
    return _json_response(result)


@router.post("/api/stocks/scan/start")
async def api_stocks_scan_start(page_index_code: str = Query("")):
    """新一轮扫描开始 → {ok, scan_token}

    scan_token 是本次扫描的私有上下文标识，后续 end / submit 需带上它，
    两个页面同时扫描才不会互相覆盖。
    """
    result = await run_in_threadpool(orch.scanner.start, page_index_code or None)
    return _json_response(result)


@router.post("/api/stocks/scan/end")
async def api_stocks_scan_end(scan_token: str = Query("")):
    """扫描结束（按 scan_token 结算那一次扫描）"""
    result = await run_in_threadpool(orch.scanner.end, scan_token or None)
    return _json_response(result)


@router.post("/api/stocks/scan/close")
async def api_stocks_scan_close():
    """关闭扫描面板（仅回收面板自身状态，不清空共享分析缓存）"""
    result = await run_in_threadpool(orch.scanner.clear_cache)
    return _json_response(result)


# ── 路由 — 批量扫描异步化（ProcessPool）───────────────────────────────
# 批量扫描统一走 ProcessPool：任务提交返回 task_id，前端轮询
# /api/stocks/scan/{task_id}/read/status 获取进度与结果（扫描结果经
# SQLite AppScanStore 跨进程共享）。
# RESTful 分层路由：/api/stocks/scan/submit ·
# /api/stocks/scan/{task_id}/read/status · /api/stocks/scan/{task_id}/cancel；
# 请求体平铺字段 → Swagger 自动生成字段 schema 与默认值。

@router.post("/api/stocks/scan/submit")
async def api_stocks_scan_submit(stocks: list = Body(...),
                               freq: str = Body("d"),
                               mode: str = Body(""),
                               recent: str = Body("1"),
                               source: str = Body("zxg"),
                               scan_token: str = Body(""),
                               bsp_types: typing.Optional[str] = Body(None),
                               rsi_over: typing.Optional[float] = Body(None),
                               rsi_under: typing.Optional[float] = Body(None)):
    """提交批量扫描 → {task_id, total}（ProcessPool 异步执行）

    body: {stocks: [{code, prefix, _source}], freq, mode, recent, source,
           scan_token, bsp_types, rsi_over, rsi_under}
    返回 task_id；进度经 /api/stocks/scan/{task_id}/read/status 轮询。
    scan_token 用于把收割线程的跳过记录写回发起它的那次扫描。
    bsp_types：买/卖点扫描与回测扫描消费（页面「设置 → 买卖点类型」勾选串）：
    缺省不传 = None = 全放行；`""` = 四类全不勾（零命中 / 零成交）—— 二者语义
    不同，不可用 `if bsp_types` 合并（同 App/AppBacktest.py 的口径说明）。
    rsi_over / rsi_under：rsi 扫描的超买 / 超卖阈值（页面「设置 → RSI 阈值」，
    仅显式配置过才传）。缺省 None ⇒ 后端回退 AppUtils 默认；非法整对回退默认
    （防御见 App/AppScan.py 的 rsi 分支）。
    mode="pepb"：PE-Band 触底扫描（判据 = 最新 PE ≤ D 线）。该模式**不读 freq 与
    recent**（弹窗里两者已置灰，前端固定发 freq="d"），也不消费 bsp_types / rsi_*。
    """
    if not stocks:
        return _json_response({"error": "股票列表为空"}, 400)
    result = await run_in_threadpool(
        orch.scanner.submit_batch_scan, stocks, freq, mode, recent, source,
        scan_token or None, bsp_types, rsi_over, rsi_under)
    if "error" in result:
        return _json_response(result, 400)
    return _json_response(result)


@router.get("/api/stocks/scan/{task_id}/read/status")
async def api_stocks_scan_read_status(task_id: str = Path(...),
                               since: int = Query(0, ge=0)):
    """批量扫描状态轮询（前端每 1-2s 调用，增量读取）

    since: 游标，返回 seq >= since 的结果行（含首行）；前端按
    row.seq + 1 推进，避免全量回传 O(n²)。
    返回 {task_id, status, total, completed, results, error}；
    任务不存在返回 404。
    """
    result = await run_in_threadpool(
        orch.scanner.get_batch_scan_status, task_id, since)
    if result is None:
        return _json_response({"error": f"任务不存在: {task_id}"}, 404)
    return _json_response(result)


@router.post("/api/stocks/scan/{task_id}/cancel")
async def api_stocks_scan_cancel_task(task_id: str = Path(...)):
    """中止批量扫描任务（worker 每票前检查中止标志）"""
    result = await run_in_threadpool(orch.scanner.abort_batch_scan, task_id)
    if "error" in result:
        return _json_response(result, 404)
    return _json_response(result)


# ── 路由 — 两融余额 ──────────────────────────────────────────────────

@router.get("/api/margin/read")
async def api_margin_read(
    start_date: str = Query(...),
    end_date: str = Query(...),
):
    """获取全 A 股两融余额数据（orch.call_margin）

    数据源为 eltdx F10「大盘两融日序列汇总」：按日期把沪 / 深 / 北三市
    N005（融资 + 融券余额，元）分行求和，对外换算为亿元，无本地兜底；
    start_date/end_date 为 K 线页面「视口」左右边界日期。
    """
    if not start_date or not end_date:
        raise HTTPException(status_code=400, detail="参数错误: start_date/end_date 不能为空")
    try:
        result = await run_in_threadpool(orch.call_margin, start_date, end_date)
    except AppError:
        raise  # 领域异常：交给统一异常处理器
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {exc}")
    if "error" in result:
        return _json_response(result, 400)
    return _json_response(result)


# ── 路由 — ETF份额 ──────────────────────────────────────────────────

@router.get("/api/etf-share/read")
async def api_etf_share_read(
    code: str = Query("510300"),
    years: int = Query(5),
):
    """获取 ETF 基金流通份额日频序列（orch.call_etf_share）

    数据源为上交所每日披露的 ETF 基金份额（akshare fund_etf_scale_sse，
    逐交易日查询并落本地日频缓存）；默认 510300 沪深300ETF、近 5 年。
    首次回补在后台线程进行，响应带 building/progress/pending，前端轮询补齐。
    """
    try:
        result = await run_in_threadpool(orch.call_etf_share, code, years)
    except AppError:
        raise  # 领域异常：交给统一异常处理器
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {exc}")
    if "error" in result:
        return _json_response(result, 400)
    return _json_response(result)


# ── 路由 — 成长/价值 比值 ──────────────────────────────────────────

@router.get("/api/growth-value/read")
async def api_growth_value_read(target: str = Query("cyb")):
    """获取成长/价值 日收盘比值序列（orch.call_growth_value）

    成长端支持 target=cyb（创业板指 399006，默认，2010-06-01 起，固定
    0.3/0.7 参考线）与 target=kc50（科创50 000688，2020-07-23 起，参考线
    取该口径全样本 p5/p99）。数据源：创业板指走新浪指数日线，科创50 与
    中证红利 000922 走中证指数公司官网行情，均单一来源无兜底。
    """
    try:
        result = await run_in_threadpool(orch.call_growth_value, target)
    except AppError:
        raise  # 领域异常：交给统一异常处理器
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {exc}")
    if "error" in result:
        return _json_response(result, 400)
    return _json_response(result)


# ── 路由 — 股债收益差 ──────────────────────────────────────────────

@router.get("/api/equity-bond/read")
async def api_equity_bond_read():
    """获取股债收益差月度序列（orch.call_equity_bond）

    口径：沪深300（000300）滚动市盈率（PE-TTM）倒数 − 中国 10 年期国债收益率，
    2012-09 起（中证官网 PE-TTM 连续覆盖起点）、月频（每月末最后交易日）。
    数据源：PE 取中证指数公司官网 perf/index-perf 的 peg 字段（滚动市盈率
    = PE-TTM）；10 年期国债取 eltdx 宏观指标 5_CNTY 月度收盘，按自然月对齐。
    """
    try:
        result = await run_in_threadpool(orch.call_equity_bond)
    except AppError:
        raise  # 领域异常：交给统一异常处理器
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {exc}")
    if "error" in result:
        return _json_response(result, 400)
    return _json_response(result)


# ── 路由 — 市场量能 ──────────────────────────────────────────────────

@router.get("/api/amo/read")
async def api_amo_read(
    start_date: str = Query(...),
    end_date: str = Query(...),
):
    """获取市场量能数据（orch.call_amo）

    数据源仅 TDX 本地指数日线（sh000001 + sz399106 成交额相加），
    无任何兜底；start_date/end_date 为 K 线页面「视口」左右边界日期。
    """
    if not start_date or not end_date:
        raise HTTPException(status_code=400, detail="参数错误: start_date/end_date 不能为空")
    try:
        result = await run_in_threadpool(orch.call_amo, start_date, end_date)
    except AppError:
        raise  # 领域异常：交给统一异常处理器
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {exc}")
    if "error" in result:
        return _json_response(result, 400)
    return _json_response(result)


# ── 路由 — 预测量能（盘中实时）────────────────────────────────────────

@router.get("/api/energy/read")
async def api_energy_read():
    """获取沪深京预测量能（orch.call_energy）

    盘中实时口径，数据源为 eltdx 7709 行情通道（三市指数快照 + 分钟线），
    无本地兜底。不接任何标的/周期参数 —— 面板内容与当前看图标的无关，
    故股票页、期货页、任意周期都可调用。
    """
    try:
        result = await run_in_threadpool(orch.call_energy)
    except AppError:
        raise  # 领域异常：交给统一异常处理器
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {exc}")
    if "error" in result:
        return _json_response(result, 400)
    return _json_response(result)


# ── 路由 — PE/PB Band（A 股个股 + 港股个股 + A 股指数）────────────────

@router.get("/api/pepb/read")
async def api_pepb_read(
    market: str = Query(...),
    code: str = Query(...),
    kind: str = Query("pe"),
    window: str = Query("10Y"),
):
    """获取 PE-Band / PB-Band 数据（orch.call_pepb）

    三条取数链：A 股个股走 eltdx 7615 F10 估值序列（PE-TTM / PB-MRQ，日频）
    + 7709 日线**不复权**收盘；港股个股走同一网关的港股 band 入口（PE-TTM /
    PB(年报)，收盘与估值同源同日，一个请求给全 10Y）；A 股指数走中证指数公司
    perf 接口（官方滚动 PE + 点位，**同源同日**，只有 PE、无 PB 日频）。
    market/code 取自页面标的 meta；指数由后端按 is_index（页面级 SSOT）分流，
    深证系/国证系/板块指数、港股指数与「指数要 PB」都在取数前给可解释的拒绝
    文案（前端只灰港股指数，不复制指数族群规则）。
    """
    if not market or not code:
        raise HTTPException(status_code=400, detail="参数错误: market/code 不能为空")
    try:
        result = await run_in_threadpool(orch.call_pepb, market, code, kind, window)
    except AppError:
        raise  # 领域异常：交给统一异常处理器
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {exc}")
    if "error" in result:
        return _json_response(result, 400)
    return _json_response(result)


# ── 路由 — 自选股保存 ─────────────────────────────────────────────────

@router.post("/api/stocks/scan/save/zxg")
async def api_stocks_scan_save_zxg(codes: str = Query(""), note: str = Query("")):
    """保存勾选的股票到通达信+同花顺自选股（orch.zxg_save，业务段已下沉）

    note: 可选，写入同花顺自选股「备注」列的文字内容（空=不写备注）；
          同花顺加自选成功后启动后台备注任务（走同花顺本机接口 127.0.0.1:9500，
          不碰桌面），进度轮询 GET /api/stocks/scan/save/zxg/note。
    """
    data, status = await run_in_threadpool(orch.zxg_save, codes, note)
    return _json_response(data, status)


@router.get("/api/stocks/scan/save/zxg/note")
async def api_stocks_scan_save_zxg_note():
    """同花顺备注写入任务状态（保存后前端轮询：state=running/done + 计数/原因）"""
    data = await run_in_threadpool(orch.zxg_note_status)
    return _json_response(data)


# ── 路由 — 选点管理 ───────────────────────────────────────────────────

@router.delete("/api/stocks/{code}/delete/point")
async def api_stocks_delete_point(
    code: str = Path(...),
    freq: str = Query("d"),
):
    """清除股票选点"""
    if not code:
        return _json_response({"error": "缺少code参数"}, 400)
    result = await run_in_threadpool(orch.clear_saved_point, code, freq)
    return _json_response(result)


# ── 路由 — 期货/期指 ──────────────────────────────────────────────────

@router.post("/api/futures/{symbol}/select/point")
async def api_futures_select_point(
    symbol: str = Path(...),
    freq: str = Query("15s"),
    bi_idx: str = Query("-1"),
    end_date: str = Query(None),
    start_time: str = Query(None),
):
    """期货手动选点（orch.call_futures_manual_select_point）
    期货选点统一走领域异常，AppError 由统一异常处理器捕获
    end_date：复盘态选点传当前复盘点——重建窗口 [选点, 复盘点]，保持复盘态
    start_time：前端当前视图左边界 L——后端定位窗口与前端视图同源的唯一来源
    （缺省时退回 CSV 选点 → 方式C 默认窗口）"""
    if not symbol or bi_idx == "-1":
        return _json_response({"error": "缺少必要参数 symbol 或 bi_idx"}, 400)
    # 选点周期也必须落在期货开放集内（同 read/stream：此前无校验，
    # `?freq=1h` 会按 15s 重建再选点，`60m`/`d` 会照单全收取点）。
    _freq_err = _validate_futures_freq(freq)
    if _freq_err:
        return _json_response({"error": _freq_err}, 400)
    try:
        result = await run_in_threadpool(orch.call_futures_manual_select_point, symbol,
                                         freq=freq, bi_idx=bi_idx, end_date=end_date,
                                         start_time=start_time)
    except AppError:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {exc}")
    return _json_response(result)


@router.delete("/api/futures/{symbol}/delete/point")
async def api_futures_delete_point(symbol: str = Path(...), freq: str = Query("15s")):
    """期货清除选点"""
    if not symbol:
        return _json_response({"error": "缺少symbol参数"}, 400)
    result = await run_in_threadpool(orch.futures_clear_saved_point, symbol, freq)
    return _json_response(result)


@router.post("/api/futures/cleanup")
async def api_futures_cleanup():
    """清理期货残留数据（期指切股票时由前端 fire-and-forget 调用）

    【· P0 修复】**不再**调用 close_all()。

    原实现先 close_all() 关闭**所有**活跃 CTqSdkSession——那是主机级操作，
    一个页面切走期货会把其余所有期货页面的 SSE 流一并掐断，并清空它们的
    K线缓存、下窗 chan 与选点。多网页下这是**每次必错**的确定性故障。

    修复后的职责划分（作用域纪律，指导书维度 0.2 模式 B）：
      · **本页面的会话**（TqApi 连接、本连接 K线记录、本连接下窗 chan）
        → 由本页面 SSE 生成器的 finally 自行回收（单窗 :660 / 双窗 :1181-1185）。
        前端在调用本端点前已 disconnectRealtime()，生成器随即走 finally。
      · **本端点**只做孤儿清扫：若此刻已无任何活跃期货会话，清掉残留缓存；
        若仍有会话（别的页面在看，或本页 SSE 尚未走完 finally），**跳过**
        以免误伤——那些会话会自行清理。

    close_all() 现仅供 lifespan 服务器退出钩子使用。
    run_in_threadpool 包裹：清扫涉及文件/锁等待，不能阻塞事件循环。
    """
    result = await run_in_threadpool(orch.futures_cleanup)
    return _json_response({
        "ok": True,
        # swept=False 表示"有页面仍在看期货，已跳过清扫"——属正常，非错误
        "swept": result.get("swept", False),
        "active_sessions": result.get("active_sessions", 0),
    })


@router.get("/api/futures/read/status")
async def api_futures_read_status():
    """期货状态"""
    return _json_response({"ok": True, "architecture": "self-contained"})


@router.get("/api/futures/read/config")
async def api_futures_read_config():
    """期货可用周期列表"""
    result = await run_in_threadpool(orch.get_futures_freqs)
    return _json_response(result)


# ── 路由 — SSE 实时推送（期货） ────────────────────────────────────────

@router.get("/api/futures/read/stream")
def api_futures_read_stream(
    symbol: str = Query(...),
    freq: str = Query("15s"),
    start_time: str = Query(None),
    sub_start_time: str = Query(None),
    dual: bool = Query(False),
    sub_freq: str = Query(None),
    end_time: str = Query(None),
    reset_selection: bool = Query(False),
    live: bool = Query(False),
):
    """SSE 实时推送（期货单/双窗口）· 同步生成器
    sub_start_time：双窗下窗独立选点起点（dual=1 时消费，四期一致原则）

    reset_selection：切到建议合约的这次连接不继承 CSV 选点（复盘态）。
    空 start_time 既表示「前端没带 L」也表示「前端不要 L」，后端默认是前者
    （从 CSV 恢复）；切到建议合约（月份合约）时该合约若存过晚于 D 的选点，
    窗口 L 会被它钉住 → 又报 before_selection（仅提示、无「切换」出路），
    等于白切一次。切过去的目标是「看那一天」，故显式声明不继承。

    每个 SSE 连接 = 1 条常驻线程（同步生成器 + StreamingResponse）。
    本端点返回同步生成器 sse_futures_stream_single/dual，Starlette 检测到
    同步迭代器后自动在线程池中迭代（iterate_in_threadpool），阻塞调用
    （connect/wait_update/step_load 等）天然发生在线程内，不占事件循环。
    事件协议基线见 Test/test_sse_gray.py。

    end_time: 复盘终点（软断开）。传入时建 chan 截断到该边界，end_time
    之后不再推进（复盘看历史不被实时拉最新）；不传为实时流/选点起点流。

    live: 本次连接是**「回最新 / 今天」意图**（前端日历「今天」/手输今天/未来日期）。
    无 end_time 时，若该合约序列已停更（已交割 / 长期停牌），后端发 A″ 诊断帧
    （最后交易日 + 当前主力合约 → 前端「切换」），不再静默给一张停在交割日的图。
    初载/切合约不带它：那时用户要的是「看这个合约」，停在末根是对的。
    """
    if not symbol:
        raise HTTPException(status_code=400, detail="缺少symbol参数")

    if not orch.tq_available():
        raise HTTPException(status_code=503, detail="天勤数据源不可用")

    if dual:
        # 配对校验放在建流之前：非法配对直接 400，不进 SSE（生成器一旦开流，
        # 错误只能落成 init 帧，且前端可绕过自己的弹窗直接打接口）。
        _pair_err = _validate_futures_dual_pair(freq, sub_freq)
        if _pair_err:
            raise HTTPException(status_code=400, detail=_pair_err)
        gen = sse_futures_stream_dual(symbol, freq, sub_freq, start_time, sub_start_time,
                                      end_time, reset_selection=reset_selection, live=live)
    else:
        # 单窗周期同样要在建流前拒：`freq` 是 Query 参数，前端按钮折叠挡不住
        # 直接打接口；此前 `?freq=d`/`60m`（表内未开放）真会出图，`1h` 变 15s。
        _freq_err = _validate_futures_freq(freq)
        if _freq_err:
            raise HTTPException(status_code=400, detail=_freq_err)
        gen = sse_futures_stream_single(symbol, freq, start_time, end_time,
                                        reset_selection=reset_selection, live=live)

    return StreamingResponse(
        gen,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "Access-Control-Allow-Origin": "*",
        },
    )


# ── 路由 — 股票名称刷新 ───────────────────────────────────────────────

@router.post("/api/stocks/refresh")
async def api_stocks_refresh():
    """启动股票名称刷新"""
    result = await run_in_threadpool(orch.refresh_stock_names_async)
    return _json_response(result)


@router.get("/api/stocks/refresh/read/status")
async def api_stocks_refresh_read_status():
    """查询刷新状态"""
    result = await run_in_threadpool(orch.refresh_status)
    return _json_response(result)


# ── 路由 — 标注 ───────────────────────────────────────────────────────

@router.get("/api/stocks/{code}/read/annotation")
async def api_stocks_read_annotation(code: str = Path(...), freq: str = Query("d")):
    """获取标注数据"""
    if not code:
        return _json_response({"error": "缺少code参数"}, 400)
    anns = await run_in_threadpool(orch.get_annotations, code, freq)
    return _json_response({"annotations": anns, "code": code, "freq": freq})


@router.post("/api/stocks/{code}/save/annotation")
async def api_stocks_save_annotation(code: str = Path(...), body: dict = Body(...)):
    """标注增删改（orch.handle_annotation_action，40 行校验逻辑已下沉）"""
    data, status = await run_in_threadpool(orch.handle_annotation_action, body)
    return _json_response(data, status)


@router.post("/api/stocks/{code}/tpsl")
async def api_stocks_tpsl(code: str = Path(...), body: dict = Body(...)):
    """股票页「止盈止损」图上推演（v1.5 §4；纯推演零副作用）"""
    data = await run_in_threadpool(orch.call_stock_tpsl, dict(body or {}, code=code))
    return _json_response(data)


@router.post("/api/stocks/{code}/backtest")
async def api_stocks_backtest(code: str = Path(...), body: dict = Body(...)):
    """股票页「回测」（设计文档 §4.3；同步返回、不落盘 —— Q8）

    body: {code, freq, klines, bsp_types?}
    `klines` = 当前页面**加载序列**（`chartData.klines`，非视口）⇒ 区间所见即所测。
    单标的单周期，实测秒级 ⇒ 不需要任务队列 / 进度轮询（那留给 CLI 全市场批跑）。
    """
    data = await run_in_threadpool(orch.call_stock_backtest, dict(body or {}, code=code))
    return _json_response(data)


@router.get("/api/stocks/scan/annotation")
async def api_stocks_scan_annotation(freq: str = Query("")):
    """自选扫描：返回有标注的股票列表"""
    codes = await run_in_threadpool(orch.get_annotated_codes, freq)
    return _json_response({"codes": codes, "total": len(codes)})


# ── 路由 — 自动下单开关（期货 K 线页顶部开关 → 进程托管）────────────
# 开启 = 拉起 Trading/main.py 子进程（--source sse 实时接入）；
# 关闭 = SIGTERM → 引擎 shutdown_and_lock_all（停信号 + 锁全部未锁定持仓）
#        → 优雅退出。实盘安全闸门在 AppTrader.start 预检（BadRequestError → 400）。
# 执行体：run_in_threadpool（Popen / 等待退出是阻塞调用，不能占事件循环）。


@router.post("/api/trader/auto-order/on", tags=["trader"])
async def api_trader_auto_order_on(body: dict = Body(default={})):
    """开启自动下单（启动交易引擎子进程，SSE 订阅当前页面品种）。

    body（可选）：{"symbol": "KQ.m@CFFEX.IF", "freq": "5m",
                   "sse_base": "http://127.0.0.1:18081",
                   "link": "simnow"}
    symbol/freq/sse_base 不传时走 Trading/Config.py 的 source 段，再缺省
    KQ.m@CFFEX.IF / 5m；link 为登录链路（simnow / live），由开关弹出的选择框
    给出，不传则沿用配置（等价改造前的行为）。
    """
    try:
        result = await run_in_threadpool(
            orch.call_trader_start,
            symbol=body.get("symbol"), freq=body.get("freq"),
            sse_base=body.get("sse_base"), link=body.get("link"))
    except AppError:
        raise  # 领域异常：交给统一异常处理器（安全闸门/配置缺失 → 4xx）
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"启动自动下单失败: {exc}")
    return _json_response(result)


@router.post("/api/trader/auto-order/off", tags=["trader"])
async def api_trader_auto_order_off(body: dict = Body(default={})):
    """关闭自动下单（停止接收信号 + 锁全部未锁定持仓后退出引擎）。

    body 可选：{"symbol": "<页面品种>"} —— 带品种只停该品种的运行中实例
    （品种互斥保证至多一个）；缺省停全部（兼容旧前端调用与 lifespan）。
    """
    try:
        result = await run_in_threadpool(
            orch.call_trader_stop, symbol=(body or {}).get("symbol"))
    except AppError:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"关闭自动下单失败: {exc}")
    return _json_response(result)


@router.post("/api/trader/auto-order/ack", tags=["trader"])
async def api_trader_auto_order_ack(body: dict = Body(default={})):
    """确认告警（D11）：前端弹完告警框后回 ack，已确认的告警不再下发。

    body：{"ts": 1757xxxx.xx} —— 水位线，确认该时刻（含）之前发生的全部告警。
    无 body / ts 缺失时直接返回 acked=0（前端在无告警时不会调用本接口）。
    """
    try:
        result = await run_in_threadpool(
            orch.call_trader_ack, ts=body.get("ts"))
    except AppError:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"确认自动下单告警失败: {exc}")
    return _json_response(result)


@router.get("/api/trader/auto-order/status", tags=["trader"])
async def api_trader_auto_order_status():
    """自动下单状态（进程运行 + 引擎开关 + 持仓快照）"""
    try:
        result = await run_in_threadpool(orch.call_trader_status)
    except AppError:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"查询自动下单状态失败: {exc}")
    return _json_response(result)


@router.get("/api/trader/auto-order/ledger", tags=["trader"])
async def api_trader_auto_order_ledger():
    """账本面板聚合投影：全部实例按 登录方式 → 品种 分组。

    数据 = 运行中实例（内存注册表）∪ 全部实例目录持久投影；已停止实例的
    alerts/toasts 置空（运行时队列只属于活进程）。无参数、只读。
    """
    try:
        result = await run_in_threadpool(orch.call_trader_ledger)
    except AppError:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"查询账本聚合失败: {exc}")
    return _json_response(result)


@router.post("/api/trader/signal-filter", tags=["trader"])
async def api_trader_signal_filter_set(body: dict = Body(default={})):
    """写入「买卖点类型过滤」（K 线图「显示设置 → 买卖点类型（可多选）」）。

    body：{"bsp_types": {"0": true, "1": false, "2": true, "3": true}}

    语义：未勾选的买卖点类型，自动下单忽略其信号；四个全不勾 = 不再有新的
    开仓 / 拆锁报单。运行态已有持仓的离场由 L1-L3 负责、不经信号通道，
    故不受本过滤影响（不会让持仓失去止损止盈）。

    写进自动下单子进程的 state.db（与 auto_order_enabled 同一条通道），
    引擎每个信号现读 —— 盘中改勾选下一个信号即生效，无需重启子进程。
    """
    try:
        result = await run_in_threadpool(
            orch.call_trader_set_bsp_filter, body.get("bsp_types"))
    except AppError:
        raise  # 领域异常：交给统一异常处理器
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"写入买卖点类型过滤失败: {exc}")
    return _json_response(result)


@router.get("/api/trader/signal-filter", tags=["trader"])
async def api_trader_signal_filter_get():
    """读回自动下单当前生效的买卖点类型过滤。

    null = 用户从未推送过勾选（新状态目录 / 升级前部署）→ 引擎全部放行。
    """
    try:
        result = await run_in_threadpool(orch.call_trader_get_bsp_filter)
    except AppError:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"查询买卖点类型过滤失败: {exc}")
    return _json_response(result)


@router.get("/api/trader/product-check", tags=["trader"])
async def api_trader_product_check(symbol: str = Query(
        default="", description="待检查的品种/合约代码，如 KQ.m@SHFE.rb 或 rb")):
    """查询某品种是否允许自动下单（2026-09-14「K线图 vs 自动下单」解耦配套）。

    前端在**开启自动下单前**调用：allowed=False 时弹「不支持自动下单」并回弹开关，
    **不发起启动请求**（避免"点一下就报错"）。查询本身无副作用，故用 GET。

    闸门实现与 `/auto-order/on` 的启动前置拦截同源
    （AppTrader.check_symbol_allowed → Product.assert_product_allowed），
    保证"前端说能开"与"引擎允许开"一致。接口不可用时前端按放行处理，
    由引擎启动闸门兜底。
    """
    try:
        result = await run_in_threadpool(orch.call_trader_check_symbol, symbol)
    except AppError:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"品种检查失败: {exc}")
    return _json_response(result)


@router.get("/api/trader/trades", tags=["trader"])
async def api_trader_trades(
        symbol: str = Query(
            default="", description="品种/合约代码，如 KQ.m@CFFEX.IF 或 IF2609"),
        union: bool = Query(
            default=True, description="合并 simnow+实盘 全部 state.db")):
    """按品种汇总历史成交统计（账户无关）。

    前端 K 线页「成交统计」面板数据源：已兑现往返的累计净值曲线、
    实际胜率、盈亏比、盈利因子、最大单笔盈亏等。只读打开 state.db，不写库。
    """
    try:
        result = await run_in_threadpool(orch.call_trader_trades, symbol, union)
    except AppError:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"查询成交统计失败: {exc}")
    return _json_response(result)


# ── 路由挂载（单一路由源）────────────────────────────────────────────
app.include_router(router)


# ── 静态资源：Frontend/ ──────────────────────────────────────────────
# 修复：删除 OUTPUT_DIR 回退分支。AppEngine 无 OUTPUT_DIR（该符号
# 仅存于历史注释与守护测试），Frontend/ 目录缺失时原回退分支必然抛
# AttributeError；前端静态资源缺失即部署错误，改为显式 fail fast。
_frontend_dir = app_config.frontend_dir
if not os.path.isdir(_frontend_dir):
    raise RuntimeError(
        f"[错误] Frontend/ 目录不存在 ({_frontend_dir})：前端静态资源缺失，"
        f"请检查部署（原回退分支引用不存在的 AppEngine.OUTPUT_DIR）")

# 入口页：app.html（r8 由 index.html 改名，与 app.css / app.js 命名统一）。
# 原挂载用 StaticFiles(html=True)，其「目录 → index.html」约定是文件名必须
# 叫 index.html 的唯一原因 —— 改名后入口改由显式根路由返回，html=True 随之
# 去掉。显式路由必须注册在 mount 之前（mount("/") 是 catch-all，注册在后
# 会被它吞掉、永远匹配不到）。
@app.get("/", include_in_schema=False)
async def _frontend_entry():
    # app.html 缺失 = 前后端版本不同步（r8 改名后只更新了 .py 没同步
    # Frontend/）。FileResponse 在这种情形下抛的是裸 500，运维只能看到空白页。
    # 与 Frontend/ 目录缺失同一口径：显式 fail fast，把缺失路径与处置写进 detail。
    _entry = os.path.join(_frontend_dir, "app.html")
    if not os.path.isfile(_entry):
        raise HTTPException(
            status_code=500,
            detail=(f"[错误] 入口页缺失（{_entry}）：Frontend/ 下没有 app.html，"
                    f"前后端版本不同步 —— 请同步部署 Frontend/ 目录"
                    f"（r8 起入口页由 index.html 改名为 app.html）"))
    # no-cache 是缓存契约的根：app.html 每次都回源校验（未变 304），浏览器才能
    # 看到最新的前端引用。此前裸 FileResponse 无缓存头 → 启发式缓存把 app.html
    # 本身缓存住，app.js?v=N 抬了也送不到浏览器（2026-10-09 拍板废除 ?v=N，
    # 缓存击穿全部由服务端头接管，护栏见 Test/test_aol_ledger_display.py ⑤）。
    return FileResponse(_entry, headers={
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    })

class _NoCacheStaticFiles(StaticFiles):
    """静态资源统一带 no-cache（2026-10-09 用户拍板，废除 app.js?v=N 人工版本号）：
    浏览器每次回源条件校验 —— 文件未变 304、变了 200 拿新内容，普通刷新即生效，
    无需强刷。缓存击穿从「人肉抬版本号」改为「HTTP 头强制」，忘配即门禁红
    （护栏见 Test/test_aol_ledger_display.py ⑤ 与 Test/test_phase6_guards.py ⑧）。"""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


app.mount("/", _NoCacheStaticFiles(directory=_frontend_dir), name="frontend")


# ═══════════════════════════════════════════════════════════════════════
# 入口
# ═══════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import socket
    import uvicorn

    HOST = app_config.host
    PORT = app_config.port

    # ── 端口占用检测 ──────────────────────────────────────────────────
    try:
        _probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        _probe.bind((HOST, PORT))
        _probe.close()
    except OSError:
        log.error(f"[错误] 端口 {PORT} 已被占用！")
        log.error("[错误] 可能原因：FrontAPI.py 或其他服务仍在运行。")
        log.info(f"[解决] Windows 可执行: netstat -ano | findstr {PORT} 查看占用 PID，")
        log.info("[解决] 然后执行: taskkill /PID <PID> /F 结束旧进程。")
        sys.exit(1)

    last_code, last_freq = orch.load_last_code_freq()  # AppOrch 漏斗读 AppData
    if last_code:
        log.info(f"[信息] 恢复上次: {last_code} (周期: {last_freq})")
    else:
        log.info(f"[信息] 使用默认股票: {m.SYMBOL_CODE}")

    # 内存诊断埋点（只读观测）：每 60s 一行进程/系统内存线 + SSE 连接生命周期，
    # 落到 Logs/memdiag_<pid>_<日期>.log。加它的原因：2026-12-14 的 MemoryError
    # 只留下「类型名 + 空消息」，事后无法判断是自身缓慢上涨还是进程外内存压力。
    try:
        from App import AppMemDiag as _memdiag
        _memdiag.start()
        log.info(f"[信息] 内存诊断日志: {_memdiag.path()}")
    except Exception as _e:
        log.warning(f"[警告] 内存诊断启动失败: {type(_e).__name__}: {_e}")

    log.info(f"[信息] FastAPI 服务器启动: http://{HOST}:{PORT}")
    log.info(f"[信息] API 文档:   http://{HOST}:{PORT}/docs")
    log.info(f"[信息] K线图表页:  http://{HOST}:{PORT}/")
    log.info(f"[信息] 健康检查:   http://{HOST}:{PORT}/api/health")
    log.info("[信息] SSE:       /api/futures/read/stream（同步生成器，每连接一条常驻线程）")
    # Uvicorn 默认把日志写 stderr（终端标红）。传 log_config=None 让其
    # 复用 AppLog.py 已配置的 root (stdout)，startup/error 日志改为 stdout，
    # 与应用日志同色；access 日志已由 access_log=False 关闭。
    uvicorn.run(app, host=HOST, port=PORT, log_config=None,
                log_level="info", access_log=False)

