# -*- coding: utf-8 -*-
"""
App/AppScan.py —— 股票扫描功能域
=========================================================================
点击页面右上角「股票扫描」按钮后的操作。

本模块收纳：
  - Scanner 类（批量扫描服务：遍历代码列表、逐票调用 analyze_stock、
    汇总结果、追踪进度）+ 全局单例 scanner
  - 自选股读写（read_zxg_stocks / zxg_save / get_annotated_codes）
  - 同花顺云端自选股（save_scan_to_ths_cloud）
  - 扫描预过滤 + 行业索引读取 + 扫描态（_quick_prefilter_pass /
      read_tdxhy_l2_indices / read_tdxhy_l3_indices 等）
  - 流通市值批量获取 + 缓存壳（_fetch_float_mc_all / fetch_float_mc_all /
      load_float_mc_cache / update_float_mc_cache）
  - Windows 扫描完成通知（_send_windows_notification）

依赖方向：AppScan.py → AppEngine / AppData / AppScanPool（单向）
批量扫描提交/状态/中止委托 AppScanPool（入口适配器），共享结果经 SQLite
AppScanStore 跨进程；本模块保持纯业务、零并发框架依赖。
"""
import itertools
import os
import threading
import time
import traceback
from collections import Counter
from datetime import datetime, timedelta

# 分析引擎层（App/AppEngine.py）
from App import AppEngine as _m

# 结构化缓存键工厂（消除字符串拼接歧义与漂移）
from App.AppData import app_data, make_live_key

# 配置中心（扫描预过滤阈值等）
from App.AppConfig import app_config

# RSI 扫描判据的**唯一来源**：周期与超买/超卖阈值（与 K 线图副图同源，见 AppUtils
# 里那三个常量的注释）。这里走模块级导入 —— AppUtils 不反向依赖本模块，无循环风险
# （已实测 `from App.AppScan import Scanner` + `from App.AppUtils import ...` 同时成立）。
from App.AppUtils import RSI_CYCLE, RSI_OVERBOUGHT, RSI_OVERSOLD, calculate_rsi

# 板块成分读取（扫描来源 page_index）
from DataAPI.TdxAPI import get_index_stocks

# 概念板块指数读取（扫描来源 tdxgn：infoharbor_block.dat 的 #GN_ 段头）
from DataAPI.TdxAPI import read_infoharbor_concept_indices

# 流通市值批量获取（A 股走 eltdx；该口径本就只覆盖 A 股，无需按市场分流）
from DataAPI.ElTdxAPI import fetch_float_mc

from App.AppLog import get_logger
log = get_logger(__name__)

# 非法 RSI 阈值告警的「每进程只报一次」闸门（消费点：Scanner.scan_one 的 rsi 分支）。
#   阈值是**请求级**入参 —— 同一批扫描里每一票拿到的都是同一对值，按票告警会在全 A 股
#   （约 5000 票）时刷出 5000 条同文 warning，把同期真正的问题日志淹掉。改为进程级
#   闸门后，进程池场景下最多 worker 数条，且首批就能看到原始入参。
_RSI_BAD_THRESHOLD_WARNED = False

# A 股个股市场白名单（扫描侧）—— 与 `AppPEPB._ELTDX_MARKETS` 同集合：PE-Band
# 扫描（mode="pepb"）走 eltdx 估值链，只覆盖沪深京个股；港股（hk）另有**面板**用
# 的 F10 港股 band 链（`AppPEPB._build_hk_payload`，2026-12-09 加），但本模式不
# 覆盖：批量扫描要有全市场候选清单与网关级熔断，两者都只对 A 股估值链成立，
# 故港股按「不参评」处理。此处不 import 那个私有常量，避免扫描层反向依赖估值
# 模块的内部实现 —— 两边都只是「市场代码词表」，由本注释钉住同源。
_A_SHARE_MARKETS = ("sh", "sz", "bj")

# ── 估值网关（7615 F10）连续失败熔断 ──────────────────────────────────
# 为什么需要：PE-Band 单票要打 1~3 次 F10 估值请求，网关抖动时一次请求最坏
# 要等满连接超时（v5 起调用侧已砍掉 IPv6 白等：最坏 1 × timeout；此前是
# 2 × timeout —— IPv6 恒不可达还各给一次）。全 A 股 5000 票 × 4s，即使
# 10 个 worker 也要半小时 —— 网关明明已经不可用，扫描却还在一条一条地等。
#
# 阈值 3：**只统计慢失败**（单只 ≥3.5s，见 `_SCAN_GATE_SLOW_SEC`）—— 502 那种
# 0.2s 的快失败不熔断：它不浪费时间，而且下一只很可能就通。连着 3 只都要等
# 一个连接超时，才说明是「网关/链路整体不可用」，而不是某只票取不到数。
# 熔断后**不永久关死**（见 `_GATE_HOLD_SEC`）：worker 进程是长驻的，模块级状态
# 会跨任务残留，只靠「清零」会在下一次扫描一开始就全线跳过 —— 所以按时间窗
# 自愈，2 分钟后重新试探（再探 3 只不通就再熔断 2 分钟）。
_SCAN_GATE_FAIL_LIMIT = 3
# 慢失败门槛：**必须小于单地址超时**（`AppPEPB._F10_TIMEOUT_SEC` = 4s），这是
# 闸门能否落地的前提，不是随手取的数。
# 旧值 5.0 是「2 × timeout」时代的产物（IPv6 白等 + IPv4，最坏 8~12.5s，见下方
# 跨进程账本一节的实测）；v5 在调用侧把域名解析成 IPv4 字面量后，单票最坏只剩
# 1 × timeout —— 2026-12-06 真实日志 59 条失败**全部**落在 4.01~4.62s，一条都
# 够不到 5.0 ⇒ `_gate_note_fail(slow=…)` 恒收到 False ⇒ 熔断一次都没触发，
# 59 只 × 4s 全白等，而账本里连一条记录都没留下。
# 取 3.5s：压在一次连接超时之下，「等满一次 timeout」必算慢失败；502 级别的
# 快失败（0.2s）仍被排除在熔断之外（它不浪费时间，下一只可能就通）。
# 棘轮：`Test/test_scan_pepb_mode.py` 的 ②n0 断言本值 < `AppPEPB._F10_TIMEOUT_SEC`，
# 超时上调而不跟着调门槛，门禁当场红。
_SCAN_GATE_SLOW_SEC = 3.5
_GATE_HOLD_SEC = 120.0
_GATE_FAILS = {"streak": 0, "tripped_at": 0.0}

# ── 跨进程失败账本（关键：进程内计数在批量扫描下必然失效）──────────────
# 扫描是 `ProcessPoolExecutor(max_workers=10)`：每个 worker 是独立进程，`_GATE_FAILS`
# 各算各的。自选股/成分股只有 9~10 只时，10 个 worker **每进程只领到 1 只**，
# 谁都不够 3 次阈值 ⇒ 熔断永不触发，用户白等 9 × 12.5s ≈ 2 分钟（2026-12-06
# 真实日志：601318/601328/601336/… 连续 9 行 12.5s 无一熔断）。
# 账本落在 SQLite 同目录（`SCAN_TASK_DB` 改了就跟着走，测试天然隔离），
# 每行一个时间戳，只按**时间窗**过期 —— 不因单次成功清零：某个 worker 恰好
# 成功（命中缓存/网络抖动）不能证明网关恢复，而 3 次 ≥5s 的慢失败已经在
# 说明网关整体不可用。
_GATE_SHARED_TTL = 1.0        # 读文件结果的进程内缓存时长（5000 只票不能每只都读盘）
_GATE_SHARED_MAX_LINES = 400  # 超过就重写压缩，防文件无限增长
_GATE_SHARED_CACHE = {"at": 0.0, "n": 0}
_GATE_SHARED_ENV = "PEPB_GATE_LOG"   # 测试/多实例隔离（与 SCAN_TASK_DB 同思路）


def _gate_shared_path():
    """失败账本路径：`PEPB_GATE_LOG` 优先（测试隔离），否则与扫描 SQLite 同目录。"""
    env = os.environ.get(_GATE_SHARED_ENV)
    if env:
        return env
    try:
        from App.AppScanStore import _default_db_path
        base = os.path.dirname(_default_db_path()) or "."
    except Exception:                       # noqa: BLE001 —— 定位失败就退到临时目录
        import tempfile
        base = tempfile.gettempdir()
    return os.path.join(base, "pepb_gate.log")


def _gate_shared_add(ts):
    """追加一条慢失败记录（跨 worker 进程可见）。写不进去只降级为进程内计数。"""
    path = _gate_shared_path()
    try:
        with open(path, "a", encoding="ascii") as fh:
            fh.write("%.3f\n" % ts)
        # 压缩：文件超限就只留窗口内的记录。多进程并发重写最坏是丢几条旧记录，
        # 不影响判定（旧记录本来就快过期了）。
        if os.path.getsize(path) > _GATE_SHARED_MAX_LINES * 12:
            with open(path, "r", encoding="ascii", errors="replace") as fh:
                keep = [ln for ln in fh.read().splitlines()
                        if _gate_shared_ts_ok(ln, ts)]
            with open(path, "w", encoding="ascii") as fh:
                fh.write("".join(x + "\n" for x in keep[-_GATE_SHARED_MAX_LINES // 2:]))
        _GATE_SHARED_CACHE["at"] = 0.0      # 自己写过了，下次强制读盘
    except Exception:                       # noqa: BLE001 —— 只读文件系统/权限异常
        pass


def _gate_shared_ts_ok(line, now):
    try:
        return (now - float(line.strip())) < _GATE_HOLD_SEC
    except ValueError:
        return False


def _gate_shared_recent():
    """时间窗内的慢失败条数（跨进程）；读失败按 0 处理，绝不因此熔断。"""
    now = time.time()
    cache = _GATE_SHARED_CACHE
    if (now - cache["at"]) < _GATE_SHARED_TTL:
        return cache["n"]
    n = 0
    try:
        with open(_gate_shared_path(), "r", encoding="ascii", errors="replace") as fh:
            lines = fh.readlines()[-_SCAN_GATE_FAIL_LIMIT * 10:]
        n = sum(1 for ln in lines if _gate_shared_ts_ok(ln, now))
    except OSError:
        n = 0
    cache["at"], cache["n"] = now, n
    return n


def _gate_tripped():
    """当前是否处于熔断窗口内。

    两路任一成立即熔断：① 本进程连续慢失败到阈值（单 worker 快速连续挂）；
    ② **跨进程**时间窗内累计慢失败到阈值（10 worker 各挂 1 只有效）。
    """
    if _GATE_FAILS["streak"] >= _SCAN_GATE_FAIL_LIMIT:
        if (time.time() - _GATE_FAILS["tripped_at"]) < _GATE_HOLD_SEC:
            return True
        # 窗口过了：进程内计数作废，交给共享账本决定（长驻 worker 不能永久关死）
        _GATE_FAILS["streak"] = 0
    return _gate_shared_recent() >= _SCAN_GATE_FAIL_LIMIT


def _gate_mute_path():
    """熔断提示的跨进程「已打过」标记文件（与共享账本同目录、随其重定向）。"""
    return _gate_shared_path() + ".mute"


def _gate_log_pause_once():
    """熔断提示**整轮只打一行**：独占创建 `.mute` 标记（跨进程判定）。

    「是否已打过这行」必须跨进程判定 —— 进程内标志只对本进程生效，10 个
    worker 各自跨一次阈值就各打一行（2026-12-06 实测复现：12 只失败打出
    10 条同文「暂停 120s」）。这里用 `open("x")` 独占创建标记：只有一个进程
    创建成功；标记存活超过 `_GATE_HOLD_SEC`（熔断窗已过）先删再建，让下一轮
    故障仍能提示。标记写不了（只读盘等）降级为每进程一行：宁多勿漏。
    """
    path = _gate_mute_path()
    now = time.time()
    try:
        with open(path, "x", encoding="ascii") as fh:
            fh.write(repr(now))
        return True
    except FileExistsError:
        try:
            if now - os.path.getmtime(path) >= _GATE_HOLD_SEC:
                os.unlink(path)
                with open(path, "x", encoding="ascii") as fh:
                    fh.write(repr(now))
                return True
        except OSError:
            return False
        return False
    except OSError:
        return True  # 标记机制不可用：降级为每进程一行


def _gate_note_fail(slow):
    """记一次取数失败；``slow`` 为假时不计入熔断计数（快失败不当成网关不可用）。

    跨过阈值时打**一行**日志（不按票刷 —— 与 `_RSI_BAD_THRESHOLD_WARNED` 同理：
    全 A 股会刷出几千条同文，把真正的问题日志淹掉）。是否已打过由
    `_gate_log_pause_once` 的跨进程独占标记判定，见其 docstring。
    """
    if not slow:
        return
    _GATE_FAILS["streak"] += 1
    _gate_shared_add(time.time())
    tripped = _gate_shared_recent()
    if tripped >= _SCAN_GATE_FAIL_LIMIT and _gate_log_pause_once():
        _GATE_FAILS["tripped_at"] = time.time()
        log.info(f"[耗时-扫描-PE-Band] 估值网关连续 {_SCAN_GATE_FAIL_LIMIT} 只取数超时"
                 f"（跨 worker 累计 {tripped} 只），暂停 PE-Band 判定 "
                 f"{int(_GATE_HOLD_SEC)}s（期间票计入跳过，网关恢复后需重扫）")


def _gate_note_ok():
    """本进程一次成功就清零**进程内**计数 —— 网关是好的，前面的失败只是抖动。

    共享账本**不清零**：别的 worker 还在连续挂，一次成功不能证明网关恢复
    （缓存命中、恰好的抖动都会让单次成功出现）。它按 `_GATE_HOLD_SEC` 时间窗
    自然过期。
    """
    _GATE_FAILS["streak"] = 0


# ═══════════════════════════════════════════════════════════════════════
# 扫描态 + 预过滤 / 行业索引读取
# ═══════════════════════════════════════════════════════════════════════

# 股票名称缓存：别名 = app_data 实例字段**本体**（共享同一对象）
# N2 收口：出口已改名 names_cache_raw_unsafe。本别名是 RAW_EXIT_ALLOWLIST
# 登记过的引用，**只做 .get() 点查**（CPython 下原子）；遍历须走
# app_data.names_snapshot()。
_stock_names_cache = app_data.names_cache_raw_unsafe

# 扫描跳过记录（收集后统一打印）
#
# 演进说明：
#   阶段：列表是**模块级全局**，且整个逃出 AppOrch.SHARED_RESOURCE_
#   REGISTRY，既没登记也没加锁。两个执行体在碰它（收割线程追加、REST 线程
#   清空/遍历/计数），`.clear()` 与 `len()`/遍历不是原子的组合操作，清空
#   发生在遍历中途会让汇总明细整批丢失或串批次——不抛异常，一直没人发现。
#   当时的修法是加 _scan_skip_log_lock 并收敛出四个加锁访问器。
#   阶段：加锁解决了崩溃与丢失，但没解决**跨页串批**——它仍是进程级
#   单例，两个页面同时扫描时，A 页的开始会清空 B 页的记录，B 页结束时会
#   打印 A 页的明细。故本列表进一步下沉为**每次扫描私有**
#   （_ScanSession.skip_log，见下方会话区），此处不再保留全局副本。
# 访问器 append_scan_skip / clear_scan_skip / scan_skip_snapshot /
# scan_skip_count 保留（签名新增可选 scan_token），按 token 定位会话。


def append_scan_skip(msg, scan_token=None):
    """加锁追加一条跳过记录（扫描线程 / 收割线程调用）

    按 scan_token 归属到**发起它的那一次扫描**，不同页面的扫描
    各写各的，不会互相串批。未提供 token（旧调用方）时回退到最近一次会话。
    """
    sess = get_scan_session(scan_token)
    if sess is None:
        return
    with sess.lock:
        sess.skip_log.append(msg)


def clear_scan_skip(scan_token=None):
    """加锁清空跳过记录（新一轮扫描开始时调用）"""
    sess = get_scan_session(scan_token)
    if sess is None:
        return
    with sess.lock:
        sess.skip_log.clear()


def scan_skip_snapshot(scan_token=None):
    """加锁取跳过记录的**快照**（遍历一律经此，勿直接碰列表本体）"""
    sess = get_scan_session(scan_token)
    if sess is None:
        return []
    with sess.lock:
        return list(sess.skip_log)


def scan_skip_count(scan_token=None):
    """加锁取跳过记录条数"""
    sess = get_scan_session(scan_token)
    if sess is None:
        return 0
    with sess.lock:
        return len(sess.skip_log)

# 已删 _scan_lock
# 它从未真正生效：① API 进程没有任何路由调用 scan_one（FrontAPI 只有
# submit / status / cancel 三个批量入口）；② 批量路径的 scan_one 跑在
# ProcessPool worker 内，每个 worker 串行取任务、且每个进程各持一份
# _scan_lock，永不竞争。保留它只会让人误以为「扫描靠这把锁保护引擎缓存」。
# 真正的隔离来自进程边界（spawn，每 worker 独立缓存）+ CChan 构建的
# 每请求数据注入。

# ═══════════════════════════════════════════════════════════════════════
# 扫描会话上下文（任务级状态不得放在进程级）
# ═══════════════════════════════════════════════════════════════════════
# 原实现用模块级全局承载「当前这一次扫描」的上下文：
#     _scan_start_time（开始时间）、_page_index_code（板块指数代码）
# 它们是**任务级**状态（属于某一次扫描），却放在**进程级**、无锁、无分片键。
#
# 多网页下后发起的扫描会覆盖先发起的参数（维度 0.2「模式 A」）。最危险的
# 是 _page_index_code：A 页选沪深300成分股、B 页选中证500 → 两页都按最后
# 设置的那个扫，**静默扫错一整批股票**，且没有任何报错。
#
# 注意：**给它补一把锁并不能解决问题**——加锁只是让两页「串行地互相覆盖」，
# 锁的类型选对了、层级错了，结果仍然错（指导书维度 0.3）。真正的修法是
# 让它不再共享：每次扫描一个私有会话对象，按 scan_token 索引。
#
# 会话内承载：开始时间（耗时统计）、板块指数代码、跳过记录。
# start() 建会话并返回 token；end() / append_scan_skip() / stock_list()
# 一律按 token 定位自己那一份，不同页面互不干扰。


class _ScanSession:
    """一次扫描的私有上下文（每页一份，进程内按 token 隔离）"""

    __slots__ = ("token", "start_time", "page_index_code", "skip_log", "lock")

    def __init__(self, token, page_index_code=None):
        self.token = token
        self.start_time = time.time()
        self.page_index_code = page_index_code
        self.skip_log = []                    # 本会话的跳过记录
        self.lock = threading.Lock()          # 只护本会话的 skip_log

    def elapsed(self):
        return time.time() - self.start_time


_scan_sessions = {}                    # scan_token -> _ScanSession
_scan_sessions_lock = threading.Lock()  # 只护注册表本身（dict 级别）
_scan_token_seq = itertools.count(1)
# 旧客户端（不传 scan_token）回退到最近一次会话，保持向后兼容
_legacy_scan_session = None
# task_id -> scan_token：让 ProcessPool 收割线程能把跳过记录写回**发起它的
# 那一次扫描**（收割线程只拿得到 task_id，见 AppScanPool._monitor_task）
_task_scan_token = {}


def _reap_stale_scan_sessions_locked():
    """清扫超时弃扫会话（审计 N3）。**调用方必须已持 _scan_sessions_lock。**

    TTL 可经环境变量 CHAN_SCAN_SESSION_TTL_SEC 覆盖（秒；非法值回落默认 24h）。
    每次调用现场读取，不把 env 值持久化进全局（便于测试内动态切换）。
    被清扫会话的 legacy 兜底引用一并置空；随后回收 _task_scan_token 中
    指向已不存在会话的死键，避免该表无界增长。
    """
    global _legacy_scan_session
    ttl = _SCAN_SESSION_TTL
    env_val = os.environ.get("CHAN_SCAN_SESSION_TTL_SEC")
    if env_val:
        try:
            ttl = float(env_val)
        except (TypeError, ValueError):
            pass
    now = time.time()
    stale = [t for t, s in _scan_sessions.items()
             if now - s.start_time > ttl]
    for t in stale:
        dropped = _scan_sessions.pop(t, None)
        if dropped is not None and _legacy_scan_session is dropped:
            _legacy_scan_session = None
    # 死键清扫：无论本轮是否有 stale，只要表非空就顺手扫一遍
    #（task_id 反查到已注销会话即为死键；表通常很小，扫描开销可忽略）
    if _task_scan_token:
        for tid, t in list(_task_scan_token.items()):
            if t not in _scan_sessions:
                _task_scan_token.pop(tid, None)


# 会话最长驻留时间（秒）。正常路径 end() 会注销会话；页面扫描中途被关闭/
# 刷新时 end() 永远不会被调（审计 N3），会话会驻留 _scan_sessions。
# 不引入后台线程：new_scan_session 每次建新会话前惰性清扫超时旧会话。
# 可用环境变量 CHAN_SCAN_SESSION_TTL_SEC 覆盖（测试/复现脚本用）；
# 默认 24h 远超一次正常扫描时长，误伤在跑会话的概率可忽略。
_SCAN_SESSION_TTL = 24 * 3600


def new_scan_session(page_index_code=None):
    """建一次扫描的私有会话，返回 (scan_token, session)

    审计 N3：建会话前惰性清扫超时旧会话（弃扫残留），同时回收
    _task_scan_token 中指向已不存在会话的死键（该表同样只增不减）。
    """
    global _legacy_scan_session
    with _scan_sessions_lock:
        _reap_stale_scan_sessions_locked()
        token = f"sc{next(_scan_token_seq)}"
        sess = _ScanSession(token, page_index_code)
        _scan_sessions[token] = sess
        _legacy_scan_session = sess
    return token, sess


def get_scan_session(scan_token=None):
    """取会话；无 token 时回退到最近一次会话（旧客户端兼容）"""
    if scan_token:
        with _scan_sessions_lock:
            return _scan_sessions.get(scan_token)
    return _legacy_scan_session


def drop_scan_session(scan_token=None):
    """结算并注销会话（注销后同名 token 再取返回 None，end() 幂等）"""
    global _legacy_scan_session
    sess = None
    with _scan_sessions_lock:
        if scan_token:
            sess = _scan_sessions.pop(scan_token, None)
        elif _legacy_scan_session is not None:
            sess = _legacy_scan_session
            _scan_sessions.pop(sess.token, None)
        if _legacy_scan_session is sess:
            _legacy_scan_session = None
    return sess


def bind_task_scan_token(task_id, scan_token):
    """把批量任务 task_id 绑定到发起它的扫描会话（供收割线程回写）"""
    if not task_id or not scan_token:
        return
    with _scan_sessions_lock:
        _task_scan_token[task_id] = scan_token


def scan_token_for_task(task_id):
    """按 task_id 反查扫描会话 token（收割线程用）"""
    if not task_id:
        return None
    with _scan_sessions_lock:
        return _task_scan_token.get(task_id)


def drop_task_scan_token(task_id):
    """任务终态后解绑，避免 _task_scan_token 只增不减"""
    if not task_id:
        return
    with _scan_sessions_lock:
        _task_scan_token.pop(task_id, None)


# 页面指数代码【已废弃·仅供兼容】
# 新路径：由前端在 /api/stocks/scan/read/candidates 上以 page_index_code
# 参数显式传入，随请求走，不落全局（见 Scanner.stock_list）。
# 保留本全局只为兼容仍在调用 PUT /scan/set/index 的旧客户端。
_page_index_code = None


def _send_windows_notification(title, message):
    """发送 Windows 10/11 Toast 通知（右下角弹出，扫描完成提示）。
    winotify 零依赖，仅需 PowerShell（Windows 内置），无需额外安装任何包。
    只需在 venv 中执行一次: pip install winotify
    在新线程中执行，不阻塞主流程。
    """
    def _notify():
        try:
            from winotify import Notification
            toast = Notification(app_id="缠论扫描", title=title, msg=message, duration="short")
            toast.show()
        except ImportError:
            log.info("[通知] 未安装 winotify，请在 venv 中执行: pip install winotify")
        except Exception as e:
            log.info(f"[通知] 发送失败: {type(e).__name__}: {e}")

    t = threading.Thread(target=_notify, daemon=True)
    t.start()


def _quick_prefilter_pass(market, code, check_st=True, min_float_mc=None):
    """
    快速预过滤：检查ST/*ST/退市、流通市值条件。
    用于中证1000等大范围扫描时提前跳过不满足条件的股票。
    返回 (pass_filter, float_mc, skip_reason)：
      - pass_filter=True 表示通过过滤，可以继续分析
      - pass_filter=False 表示应跳过
      - skip_reason 为跳过原因字符串（如 "ST" / "流通市值<50亿"）
    参数:
      check_st: 是否做 ST/*ST/退市过滤（2026-10-02 起自选股/成分股/全A股
                统一启用；板块指数2/3 来源不走预过滤）
      min_float_mc: 流通市值下限（亿）；None=用配置默认 app_config.scan_min_float_mc；
                    <=0=关闭市值过滤（阈值由前端设置抽屉配置，随请求传入）
    """
    from App.AppUtils import is_st_like_name as _is_st_like_name
    try:
        # 1. 过滤 ST/*ST/退市股票（通过名称缓存判断；判定谓词 = App.AppUtils 单一事实源）
        if check_st:
            try:
                # market 兼容两种编码：字母（stock_list 预过滤现传 sh/sz/bj）与
                # 数字（1/0/2，历史编码）。此前只认数字 → compound_key 恒拼成
                # "bj"+code，sh/sz 名称永远查不到，ST 过滤事实失效（2026-10-02 修复）。
                compound_key = (market if market in ("sh", "sz", "bj") else
                                ("sh" if market == "1" else "sz" if market == "0" else "bj")) + code
                info = _stock_names_cache.get(compound_key, {})
                name = info.get("name", "") if isinstance(info, dict) else str(info) if info else ""
                if name and _is_st_like_name(name):
                    return (False, None, "ST")
            except Exception:
                pass  # 名称查找失败不跳过

        # 2. 流通市值过滤：从缓存获取（扫描前已确保缓存有数据；阈值<=0 整段跳过）
        # 阈值：随请求传入，缺省回退配置中心 app_config.scan_min_float_mc
        _min_float_mc = app_config.scan_min_float_mc if min_float_mc is None else min_float_mc
        if _min_float_mc <= 0:
            return (True, None, None)
        float_mc = app_data.get_float_mc_from_cache(code)
        if float_mc is not None:
            if float_mc < _min_float_mc:
                return (False, float_mc, f"流通市值<{_min_float_mc:g}亿")
        else:
            log.info(f"[预过滤] {code} 流通市值未知")

        return (True, float_mc, None)
    except Exception as e:
        import traceback as _tb
        log.info(f"[预过滤] {code} 异常: {type(e).__name__}: {e}")
        _tb.print_exc()
        return (True, None, None)


def _row_float_mc(code):
    """流通市值（亿元）—— 扫描结果行第 4 列取值，未命中返回 None。

    与预过滤 `_quick_prefilter_pass` 读的是**同一张缓存、同一个取数口**
    （`app_data.get_float_mc_from_cache`），所以「筛掉的」与「显示的数字」不可能
    是两套值。差别只在进程：scan_one 跑在 spawn 出来的 worker 里，app_data 是空壳，
    故先按需加载本地 JSON（`load_float_mc_cache` 幂等，每进程只读一次盘）。
    """
    try:
        app_data.load_float_mc_cache()
        return app_data.get_float_mc_from_cache(code)
    except Exception as e:  # noqa: BLE001 —— 展示字段取数失败不得打断扫描
        log.info(f"[流通市值] 行字段取数失败 {code}: {type(e).__name__}: {e}")
        return None


def _row_ma120(klines):
    """120 日均线值与「是否收在其下方」—— 扫描结果行的跨模式展示列。

    这一列原先只有买/卖点模式算（在其分支里现算现发），现在**除标注与
    PE-Band 之外的所有模式**都要显示，故上提为共用口径：这两类缺席的原因
    各不相同，都不是遗漏 —— 标注行的列数已满（用户裁定），PE-Band 根本不
    加载 K 线（模式运行在估值序列上，见 `_scan_one_pepb`）。

    口径与买/卖点分支被替换掉的那段**逐字一致**：收盘均值 `sum(closes[-120:])/120`
    四舍五入 2 位；末根收盘**严格小于**均值才算"下方"（等于算上方，与 K 线
    站上均线的直觉一致，也避免浮点相等时抖动）。

    返回 `{"below_ma120": bool, "ma120_val": float}`。K 线不足 120 根（新股 /
    停牌 / 长时间无数据）或末根收盘 <=0 ⇒ `ma120_val=0`，前端显示 `--` ——
    **不发 0**，因为 0 是一个会被当成"均线价位为 0"的真实数值。
    """
    try:
        closes = [float(k.get("close") or 0) for k in (klines or [])]
        last_close = closes[-1] if closes else 0.0
        if last_close > 0 and len(closes) >= 120:
            ma120_val = round(sum(closes[-120:]) / 120, 2)
            return {"below_ma120": last_close < ma120_val, "ma120_val": ma120_val}
    except Exception as e:  # noqa: BLE001 —— 展示字段算不出来不得打断扫描
        log.info(f"[120日均线] 行字段计算失败: {type(e).__name__}: {e}")
    return {"below_ma120": False, "ma120_val": 0}


def _fetch_float_mc_all(stock_list):
    """批量获取 A 股流通市值（A 股走 eltdx；该口径只覆盖 A 股，无需选源）。

    stock_list: [{"code": "600519", "prefix": "1"}, ...]
    返回: {code: float_mc(亿元)}；取数异常**向上抛**——调用方（扫描前置
    取数）已有「回退本地缓存 + 缓存过期告警」兜底，不在本层再吞一次。
    """
    return fetch_float_mc(stock_list)


def fetch_float_mc_all(stock_list):
    """获取 A 股流通市值（获取侧）"""
    return _fetch_float_mc_all(stock_list)


def load_float_mc_cache():
    """加载流通市值缓存（转发 AppData，供 AppOrch 再导出 facade）"""
    return app_data.load_float_mc_cache()


def update_float_mc_cache(mv_dict):
    """合并并落盘流通市值缓存（转发 AppData，供 AppOrch 再导出 facade）"""
    return app_data.update_float_mc_cache(mv_dict)


def _debug_read_page_index_stocks(sector_code):
    """获取当前页面指数的成分股（网络抓取限时保护）

    删除扫描中断标志（abort_check）传递——遗留中止链路
    （Scanner.abort / _scan_aborted）已随前端 task cancel 语义删除，
    成分抓取限时由 TdxAPI._run_with_timeout 兜底。
    """
    if not sector_code:
        return []
    return get_index_stocks(sector_code)


def read_tdxhy_l2_indices():
    """返回二级行业板块指数列表（X 码 4 位者对应的 881yyy，数量随
    通达信行业树变化，不得写死；权威源见 AppData.load_tdxhy_mapping）
    （委托 app_data.tdxhy_l2_indices）"""
    return app_data.tdxhy_l2_indices()


def read_tdxhy_l3_indices():
    """返回三级行业板块指数列表（X 码 6 位者对应的 881yyy，数量随
    通达信行业树变化，不得写死；权威源见 AppData.load_tdxhy_mapping）
    （委托 app_data.tdxhy_l3_indices）"""
    return app_data.tdxhy_l3_indices()


# 概念板块来源剔除的「非题材」板块（#GN_ 全量里混入的定义类板块，用户 2026-12-30 拍板）：
# 通达信88 / ST板块 / 次新股 / 含H股 / 含B股 / 含GDR / 含可转债。
_CONCEPT_NON_THEME_CODES = frozenset({
    "880515", "880516", "880529", "880501", "880502", "880634", "880524",
})


def read_concept_indices():
    """返回概念板块指数列表（扫描来源 tdxgn；扫描对象是 880xxx 概念指数自身的 K 线，
    与板块指数2/3 返回指数名单本身同构，不是把成分股摊平）。

    代码集合与题材归属以 infoharbor_block.dat 的 #GN_ 段头为权威（不走成分股过滤，
    否则无成分行的 880524 会被丢掉）；剔除 `_CONCEPT_NON_THEME_CODES` 的非题材项。
    名称优先取与扫描结果行同源的名称缓存（app_data.get_stock_name，源自 tdxzs.cfg
    全称），缓存缺失才回退 infoharbor 的简称——避免列表名与结果行/图头两个名字。
    """
    result = []
    for item in read_infoharbor_concept_indices():
        code = item.get("code", "")
        if not code or code in _CONCEPT_NON_THEME_CODES:
            continue
        name = app_data.get_stock_name("sh", code) or item.get("name", "")
        result.append({"code": code, "prefix": "1", "name": name})
    return result


# 全A股候选的新鲜度闸门（单位：自然日）。
# 本地 vipdoc 只按文件名枚举，已退市 / 长期停牌票的 .day 会一直留在目录里，
# 混进候选有两个后果：① 它们的 K 线停在停牌前，扫出来的「信号」是过期信号；
# ② eltdx 批量取数遇到这类代码会整批失败（0x054c 快照根本不返回该票记录 →
#    snapshot record marker not found；0x0010 财务批次的记录随之错位 →
#    invalid ASCII response code），把 80 只一批的请求打成 80 次串行重试。
# 基准取「本批候选里最新的那一根」而不是「今天」：节假日后或整机 vipdoc 都
# 未更新时都不会误杀；票复牌后新 K 线一到就自动回到候选，无需人工清理文件。
# <=0 = 关闭闸门（退回纯文件名枚举：read_all_a_stocks 连末根日期都不读）。
STALE_KLINE_DAYS = 20


def _drop_stale_candidates(stocks: list, last_dates: list[datetime | None]) -> list:
    """按「最后一根 K 线早于基准日 STALE_KLINE_DAYS 天」剔除僵尸票。

    Args:
        stocks: [{"prefix": "1", "code": "600519"}, ...]
        last_dates: 与 stocks 等长的 list[datetime|None]。**元素必须是 datetime**
            （内部日志要调 last.date()，传 date 会 AttributeError）；当前唯一
            调用方 read_all_a_stocks 经 read_last_bar_date 拿到的就是 datetime。

    Returns:
        过滤后的 stocks（保持原顺序）。

    阈值只来自模块常量 STALE_KLINE_DAYS（单一事实源；测试经 mock 该常量改写，
    不另设可调入口）。读不出日期（None）的票**一律保留**：合成文件 / 损坏文件 /
    未知格式都不该因为「判不出来」被静默丢出候选 —— 闸门的目标是明确的僵尸票，
    不是猜。
    """
    days = STALE_KLINE_DAYS
    if days <= 0 or not stocks:
        return stocks
    known = [d for d in last_dates if d is not None]
    if not known:
        return stocks
    newest = max(known)
    cutoff = newest - timedelta(days=days)
    kept, dropped = [], []
    for stock, last in zip(stocks, last_dates):
        if last is not None and last < cutoff:
            dropped.append((stock["code"], last))
        else:
            kept.append(stock)
    if dropped:
        preview = "、".join(f"{code}@{last.date().isoformat()}" for code, last in dropped[:10])
        tail = " …" if len(dropped) > 10 else ""
        # 大面积剔除 = 本地 K 线没跟上（盘后只下载了部分市场 / 股票池不完整），
        # 静默 INFO 会让用户只看到「扫描结果少了一半」而无从排查，升级 warning：
        #   - 占比 ≥20%（正常停牌/退市剔除本机实测 4/5227 ≈ 0.08%，不会误报）；或
        #   - 被剔票集中在单一市场板块（首位数字 6=沪 / 0=深主板 / 3=创业板，≥90%
        #     且 ≥10 只 **且占比 ≥2%**——单只剔除本就 100% 集中，不构成「整段缺失」
        #     信号；2% ≈ 本机 104 只，远低于任一子市场体量（科创板 ≈11%、创业板
        #     ≈25%），20 天窗口内零星同市场停牌不会误报）。
        ratio = len(dropped) / len(stocks)
        top_mkt, top_n = Counter(code[0] for code, _ in dropped).most_common(1)[0]
        concentrated = (ratio >= 0.02 and len(dropped) >= 10
                        and top_n >= 0.9 * len(dropped))
        if ratio >= 0.2 or concentrated:
            # 集中度只在「整段缺失但量不大」时有诊断价值：占比分支触发时分布本就
            # 分散，若照样写「集中在首位数字 X（50/100）」会把排查方向带偏，
            # 故按触发原因二选一措辞。
            where = (f"，被剔票集中在首位数字 {top_mkt}（{top_n}/{len(dropped)}）"
                     if concentrated else "")
            log.warning("[全A股] 新鲜度闸门剔除 %d/%d 只（%.0f%%，基准 %s，阈值 %d 天）%s，"
                        "疑似本地 K 线未更新，请检查通达信盘后下载：%s%s",
                        len(dropped), len(stocks), ratio * 100,
                        newest.date().isoformat(), days, where, preview, tail)
        else:
            log.info("[全A股] 新鲜度闸门剔除 %d 只（基准 %s，阈值 %d 天）：%s%s",
                     len(dropped), newest.date().isoformat(), days, preview, tail)
    return kept


def read_all_a_stocks(freq="d"):
    """全A股候选（沪市+深市，不含北交所）：本地 vipdoc 已有 K 线的 A 股个股。

    数据源 = 通达信本地 vipdoc（与 K 线主源同源，Docs/数据源.md §〇），
    **目录随扫描周期**：
      周/日K → {sh|sz}/lday/*.day（周线由日线合成）；
      5m/15m/30m → {sh|sz}/fzline/*.lc5（5分钟线文件，15m/30m 由 5m 合成）——
      分钟周期候选 = 本地已下载过 5 分钟线的票：vipdoc 没有的票 analyze
      取不到分钟 K 线，扫了也白扫。
    逐文件名按 TdxAPI 前缀常量单一事实源过滤个股段（sh: 60/68 主板+科创；
    sz: 00/30 主板+创业，剔除 399 指数段，判定与 is_shareholder_reduction_target
    的「仅个股」同构），bj 目录不收 = 天然不含北交所。前缀编码对齐 zxg.blk
    （0=深 / 1=沪，见 _read_zxg_blk_file）。

    **新鲜度闸门**（2026-10-26 新增，见 STALE_KLINE_DAYS）：文件名枚举会把已退市
    票的历史文件一直算作候选，故对入选个股再读一次「最后一根 K 线日期」，早于
    「本批最新日期 - STALE_KLINE_DAYS 天」的剔除。仅在已通过前缀过滤的个股上
    取日期，指数 / ETF / B 股不额外读盘。分钟周期（fzline/*.lc5）判据**叠加
    .day 日期取较旧者**：停牌票的 .lc5 会被通达信续写零成交量占位 bar 而恒
    「新鲜」，单看分钟文件闸门失效；.day 缺失不参与比较（不误杀仅分钟候选）。
    **STALE_KLINE_DAYS <= 0 时不读盘**：整段跳过（直接返回文件名枚举结果），
    不先付 5000+ 次 getsize/open 再在 _drop_stale_candidates 里短路。
    """
    from DataAPI.TdxAPI import (
        SH_INCLUDE_PREFIXES, SH_INDEX_PREFIXES,
        SZ_INCLUDE_PREFIXES, SZ_INDEX_PREFIXES,
        read_last_bar_date,
    )
    use_minute = freq in ("5m", "15m", "30m")
    sub, ext = ("fzline", ".lc5") if use_minute else ("lday", ".day")
    # 关闸判定提到循环外：STALE_KLINE_DAYS<=0 的语义是「退回纯文件名枚举」，
    # 读盘必须一起跳过（2026-10-28 修：此前读盘在过滤之前无条件执行，关闸白付 I/O）。
    gate_on = STALE_KLINE_DAYS > 0
    stocks = []
    last_dates = []
    for mkt, prefix_num in (("sh", "1"), ("sz", "0")):
        line_dir = os.path.join(app_config.vipdoc_dir, mkt, sub)
        if not os.path.isdir(line_dir):
            continue
        for fname in os.listdir(line_dir):
            if not (fname.startswith(mkt) and fname.endswith(ext)):
                continue
            code = fname[len(mkt):-len(ext)]
            if mkt == "sh":
                hit = (code.startswith(SH_INCLUDE_PREFIXES)
                       and not code.startswith(SH_INDEX_PREFIXES))
            else:
                hit = (code.startswith(SZ_INCLUDE_PREFIXES)
                       and not code.startswith(SZ_INDEX_PREFIXES))
            if not hit:
                continue
            stocks.append({"prefix": prefix_num, "code": code})
            if not gate_on:
                continue
            last = read_last_bar_date(os.path.join(line_dir, fname), use_minute)
            if use_minute:
                # 分钟周期判据叠加 .day 日期（取较旧者）：通达信给停牌票的 .lc5
                # 按交易日整段续写零成交量占位 bar（价格冻结在停牌前收盘），分钟
                # 文件恒「新鲜」——单看分钟文件闸门形同虚设（实测 5m 候选 5228 只
                # 剔除 0 只，停牌票照旧进池产出过期信号）。日线没有占位问题
                # （停牌日不写 .day 记录），与闸门语义一致。.day 缺失（None）不
                # 参与比较，「有 .lc5 无 .day」的票不因「判不出」被误杀。
                day_last = read_last_bar_date(
                    os.path.join(app_config.vipdoc_dir, mkt, "lday", mkt + code + ".day"),
                    False)
                if day_last is not None and (last is None or day_last < last):
                    last = day_last
            last_dates.append(last)
    if not gate_on:
        return stocks
    return _drop_stale_candidates(stocks, last_dates)




# ═══════════════════════════════════════════════════════════════════════
# 自选股 / 标注扫描
# ═══════════════════════════════════════════════════════════════════════

def get_annotated_codes(freq=""):
    """自选扫描：返回有标注的股票列表（/api/annotations_scan）"""
    from App.AppData import app_data
    return app_data.get_annotated_codes(freq)


def read_zxg_stocks():
    """读取自选股列表（/api/zxg_list）"""
    from App.AppData import app_data
    return app_data.read_zxg_stocks()


def zxg_save(codes, note=""):
    """保存勾选股票到通达信 + 同花顺自选股（/api/zxg_save）

    codes: 逗号分隔字符串
    note:  可选，要写入同花顺自选股「备注」列的**文字内容**（空=不写备注，旧行为）。
           备注走同花顺本机接口（127.0.0.1:9500 的 stock_mark，与「保存到自选」调
           云端接口同性质，不碰桌面；详见 App/AppThsNote.py 模块头），这里启动后台
           任务并立即返回 note_started；前端轮询 GET /api/stocks/scan/save/zxg/note。
    返回 (result_dict, status_code)。
    """
    from App.AppData import app_data

    codes_list = codes.split(",") if codes else []
    if not codes_list:
        return {"error": "codes为空"}, 400

    try:
        codes_raw = [c.strip() for c in codes_list]
        codes_ths = list(dict.fromkeys(codes_raw))

        # 通达信（live=True：写文件后经通达信量化网关追加进运行中的客户端，
        # 自选股列表即时刷新；网关不可用时已落盘，重启客户端后可见）
        log.info(f"[保存] 通达信: 输入 {len(codes_raw)} 只, 代码={codes_raw}")
        tdx_added = app_data.save_to_zxg_blk(codes_raw, live=True)
        log.info(f"[保存] 通达信: 实际写入 {tdx_added} 只")

        # 同花顺
        ths_added = 0
        ths_msg = ""
        log.info(f"[保存] 同花顺: 输入 {len(codes_ths)} 只, 代码={codes_ths}")
        if _m._THS_CLOUD_AVAILABLE:
            try:
                cloud_result = _m.save_scan_to_ths_cloud(codes_ths)
                if "error" in cloud_result:
                    raise Exception(cloud_result["error"])
                ths_added = len(cloud_result.get("added", []))
                ths_skipped = len(cloud_result.get("skipped", []))
                ths_failed = cloud_result.get("failed") or []
                # msg 必须反映真实结果：全失败也回 "ok" 会让按钮显示「同花顺：已保存」，
                # 用户以为存上了而实际 0 只（2026-11-11 代码格式 bug 就是这么被掩盖的）。
                if ths_failed:
                    first = ths_failed[0]
                    err = first.get("msg", "") if isinstance(first, dict) else str(first)
                    ths_msg = f"{len(ths_failed)} 只失败：{err}"
                else:
                    ths_msg = "ok"
                log.info(f"[保存] 同花顺: 新增{ths_added}, "
                      f"跳过{ths_skipped}, "
                      f"失败{len(ths_failed)}, "
                      f"Cookie来源={cloud_result.get('source', '?')}")
            except Exception as e:
                # 消息由 DataAPI/ThsCookieSource 组装（已写明试过哪几条通道），
                # 不再要求用户「去运行 ths_capture_cookie.py」—— Cookie 由程序自动取。
                # `ThsCookieUnavailable.details` 是**逐条通道**的失败原因（文件过期 /
                # 浏览器未登录 / 登录窗超时…）。旧写法只取 `str(e)`，明细整段丢掉：
                # 面板只显示「失败」、日志里也查不出是哪条通道坏的。
                ths_msg = str(e) or type(e).__name__
                details = [str(d).strip() for d in (getattr(e, "details", None) or [])]
                details = [d for d in details if d]
                if details:
                    ths_msg = "；".join([ths_msg] + details)
                log.info(f"[保存] 同花顺: 失败 - {ths_msg}")
        else:
            ths_msg = "DataAPI/ThsCloudZxgAPI.py 未找到，请确保 DataAPI/ 目录完整"
            log.info(f"[保存] 同花顺: {ths_msg}")

        # 备注文字：同花顺加自选成功后启动后台任务（走同花顺本机接口，不碰桌面）。
        # 备注是增强项：启动失败不影响「保存到自选」主流程，原因经 note_error 回传。
        note_text = str(note or "").strip()
        note_started = False
        note_error = ""
        if note_text:
            try:
                from App import AppThsNote
                _nr = AppThsNote.start_task(codes_ths, note_text)
                note_started = bool(_nr.get("ok"))
                if not note_started:
                    note_error = str(_nr.get("error") or "备注写入任务启动失败")
            except Exception as exc:
                note_error = f"{type(exc).__name__}: {exc}"
            log.info(f"[保存] 同花顺备注: started={note_started} 文字={note_text!r} "
                     f"err={note_error}")

        log.info(f"[保存] 汇总: 通达信={tdx_added}, 同花顺={ths_added}, msg={ths_msg}")
        return {
            "ok": True,
            "tdx_saved": tdx_added,
            "ths_saved": ths_added,
            "ths_msg": ths_msg,
            "note_started": note_started,
            "note_error": note_error,
        }, 200
    except Exception as exc:
        traceback.print_exc()
        return {"error": str(exc)}, 500


def zxg_note_status():
    """同花顺备注写入任务状态（GET /api/stocks/scan/save/zxg/note，前端轮询用）。

    返回 AppThsNote.get_status() 快照 + available（同花顺本机接口是否在线）。
    """
    try:
        from App import AppThsNote
        snap = AppThsNote.get_status()
        snap["available"] = bool(AppThsNote.client_available())
        return snap
    except Exception as exc:
        return {"state": "idle", "total": 0, "done": 0, "written": 0,
                "skipped": 0, "failed": 0, "errors": [], "addition": "",
                "available": False, "error": f"{type(exc).__name__}: {exc}"}


# ═══════════════════════════════════════════════════════════════════════
# 同花顺云端自选股
# ═══════════════════════════════════════════════════════════════════════

def save_scan_to_ths_cloud(codes):
    """保存扫描结果到同花顺云端自选股"""
    if not _m._THS_CLOUD_AVAILABLE or _m.save_scan_to_ths_cloud is None:
        return {"error": "DataAPI/ThsCloudZxgAPI.py 未找到，请确保该文件在 DataAPI/ 目录"}
    return _m.save_scan_to_ths_cloud(codes)


# ═══════════════════════════════════════════════════════════════════════
# 扫描：批量扫描服务（状态收敛到类内部）
# ═══════════════════════════════════════════════════════════════════════

class Scanner:
    """批量扫描服务：遍历代码列表、逐票调用 analyze_stock、汇总结果、追踪进度。

    对外通过本类方法访问，避免路由层直接操作模块级状态。
    """

    # ── 状态访问器（收敛到类内部）────────────────
    @property
    def skip_log(self):
        """跳过记录**快照**（调用方常在锁外遍历它，故返回副本）

        无 scan_token 时回退到最近一次会话（旧客户端兼容）。
        """
        return scan_skip_snapshot()

    @property
    def start_time(self):
        """最近一次扫描的开始时间（旧接口；多页场景请按 scan_token 取会话）"""
        sess = get_scan_session()
        return sess.start_time if sess is not None else None

    @property
    def page_index_code(self):
        """【已废弃·仅兼容】全局兜底值——新路径由请求参数传入，见 stock_list"""
        return _page_index_code

    @page_index_code.setter
    def page_index_code(self, value):
        global _page_index_code
        _page_index_code = value

    # ── 股票列表 ─────────────────────────────────────────────────────
    def stock_list(self, source="zxg", page_index_code=None, scan_token=None,
                   min_float_mc=None, freq="d"):
        """返回股票列表（支持逗号分隔多来源）

        min_float_mc：流通市值过滤下限（亿），随本请求传入（前端设置抽屉
        配置、localStorage 持久化）。None=用配置默认 app_config.scan_min_float_mc；
        <=0=**不按市值过滤**（候选全保留）。注意：<=0 仍会做市值批量取数 ——
        市值已是扫描结果行的一列（前端每行显示），取数与过滤自 2026-10-31 起解耦，
        见下方 `_need_float_mc` 处的说明。
        freq：扫描周期（w/d/30m/15m/5m），全A股候选目录随它切换
        （周/日→lday，分钟→fzline），随本请求传入。

        page_index 来源的板块指数代码**由请求参数传入**，不再读
        进程级全局。原实现读全局 _page_index_code，多网页下 A 页选沪深300、
        B 页选中证500 时，两页都会按最后设置的那个扫——静默扫错一整批
        成分股，且不报错。

        取值优先级：显式参数 > 本扫描会话 > 全局兜底（旧客户端）。
        """
        sources = [s.strip() for s in source.split(",") if s.strip()]

        # 解析本次要用的板块指数代码（每页一份，不落全局）
        if page_index_code:
            _idx_code = page_index_code
        else:
            _sess = get_scan_session(scan_token)
            _idx_code = (_sess.page_index_code if _sess is not None else None) or _page_index_code

        # 归一化板块指数代码（与 set_page_index_code 共用 utils._get_stock_market_code
        # 单一事实源）：前端按标准契约传 market+裸码（sh000852），而成分取数契约
        # get_index_stocks 只认无前缀裸板块代码（881xxx/880xxx/399xxx/000xxx）。
        # 若这一层漏归一化，带前缀代码会被透传下去，命中不了 CSI_INDICES 精确匹配，
        # 落入中证 csindex 兜底拼出不存在的 "sh000852cons.xls"，返回非 Excel 内容，
        # 抛 "Excel file format cannot be determined"，成分为空、扫描池为 0。
        if _idx_code:
            from App import AppUtils as _u
            _mkt, _bare = _u._get_stock_market_code(_idx_code)
            if _mkt:
                _idx_code = _bare

        # 全A股候选目录随扫描周期切换（周/日→lday，分钟→fzline）
        _freq = freq if freq in ("w", "d", "30m", "15m", "5m") else "d"
        _SOURCE_READERS = {
            "zxg": (read_zxg_stocks, "自选股"),
            "page_index": (lambda: _debug_read_page_index_stocks(_idx_code), "成分股"),
            "tdxhy2": (read_tdxhy_l2_indices, "板块指数2"),
            "tdxhy3": (read_tdxhy_l3_indices, "板块指数3"),
            "tdxgn": (read_concept_indices, "概念板块"),
            "all_a": (lambda: read_all_a_stocks(_freq), "全A股"),
        }

        src_stocks = {}
        errors = []
        for src in sources:
            reader = _SOURCE_READERS.get(src)
            if reader is None:
                errors.append(f"未知来源: {src}")
                continue
            read_fn, src_label = reader
            try:
                src_stocks[src] = read_fn()
            except Exception as e:      # noqa: BLE001 —— 单来源失败不得中断整批扫描
                # 与下方「流通市值」「预过滤」同构：记录 + 降级，其余来源照常合并。
                # 行业映射权威源缺失即走此路（消息含可执行指引）；前端把 errors
                # 打到控制台，后端 WARNING 留痕，避免「静默 0 只候选」。
                src_stocks[src] = []
                errors.append(f"{src_label} 来源失败: {e}")
                log.warning(f"[扫描来源] {src_label} 读取失败，已跳过该来源: {e}")

        # 合并去重
        merged = []
        seen = {}
        for src in sources:
            stocks = src_stocks.get(src)
            if not stocks:
                continue
            for stk in stocks:
                key = (stk["code"], stk["prefix"])
                if key not in seen:
                    stk["_source"] = src
                    seen[key] = len(merged)
                    merged.append(stk)
                else:
                    exist_idx = seen[key]
                    exist_src = merged[exist_idx].get("_source", "")
                    if exist_src == "zxg" and src != "zxg":
                        merged[exist_idx]["_source"] = src

        # 批量获取流通市值（自选股/成分股/全A股 任一来源都需要；
        # 板块指数2/3 维持现状不过滤不取数）。阈值 <=0 = 关闭过滤。
        _threshold = app_config.scan_min_float_mc if min_float_mc is None else min_float_mc
        _mc_enabled = _threshold > 0
        # 取数条件与过滤阈值**解耦**（2026-10-31）：流通市值已是结果行的一列
        # （每个模式每行都显示，见 `_row_float_mc`），所以只要有 A 股来源就必须
        # 有值。阈值 <=0 的语义是"不按市值筛"，不是"不要这个数字"——旧写法把
        # 取数绑在 `_mc_enabled` 上，用户一关过滤，面板整列变 `--`，看着像坏了。
        _need_float_mc = any(s in ("zxg", "page_index", "all_a") for s in sources)
        if not _mc_enabled:
            log.info(f"[流通市值] 阈值={_threshold:g}（不按市值过滤，仍取数供展示）")
        if _need_float_mc:
            app_data.load_float_mc_cache()
            if app_data.float_mc_loaded:
                # 原为 `len(app_data.float_mc_cache_raw_unsafe)` —— 裸读共享容器。
                # 改走 app_data 加锁取数口，与写者（update_float_mc_cache）
                # 共用 _user_store_lock，也给后来人留一个正确的样板。
                # 注意：这是**全局累积缓存**（跨次扫描 dict.update 合并、只增不减），
                # 数字通常大于本次成分股数，属正常现象，勿与成分股数量对照。
                log.info(f"[流通市值] 本地缓存已加载 {app_data.float_mc_count()} 只"
                         f"（全局累积，非本次成分股数）")
            try:
                t_mc = time.time()
                mv_dict = fetch_float_mc_all(merged)
                if mv_dict:
                    total_stocks = len(merged)
                    got_count = len(mv_dict)
                    miss_count = total_stocks - got_count
                    app_data.update_float_mc_cache(mv_dict)
                    if miss_count <= 0:
                        log.info(f"[流通市值] eltdx 获取全部 {got_count} 只 (耗时{time.time()-t_mc:.1f}s)")
                    else:
                        # 差值含两类：非 A 股（港股/美股，本口径本就不覆盖）与
                        # 真缺失（无股本/无快照）。只报总数，不误指为接口失败。
                        log.info(f"[流通市值] eltdx 获取 {got_count}/{total_stocks} 只，"
                                 f"{miss_count} 只未获取到（含非 A 股）(耗时{time.time()-t_mc:.1f}s)")
                else:
                    log.info("[流通市值] eltdx 未返回数据，使用本地缓存")
                    if app_data.float_mc_cache_stale():
                        log.warning("[流通市值] 警告：eltdx 未返回数据，且本地缓存已过期，"
                                    "本次流通市值判定可能使用旧数据，建议稍后重新刷新。")
            except Exception as e:
                log.info(f"[流通市值] eltdx 异常: {type(e).__name__}: {e}，使用本地缓存")
                if app_data.float_mc_cache_stale():
                    log.warning("[流通市值] 警告：eltdx 异常，且本地缓存已过期，"
                                "本次流通市值判定可能使用旧数据，建议稍后重新刷新。")

        # 后端预过滤
        pre_filtered = merged
        pre_skip_count = 0
        pre_skip_log = []
        try:
            t_pre_all = time.time()
            _PFX_MAP = {"0": "sz", "1": "sh", "2": "bj"}
            filtered = []
            for stk in merged:
                src = stk.get("_source", "zxg")
                if src in ("tdxhy2", "tdxhy3", "tdxgn"):
                    filtered.append(stk)
                    continue
                code = stk.get("code", "")
                prefix = stk.get("prefix", "")
                market = _PFX_MAP.get(prefix, "")
                if not market or not code:
                    filtered.append(stk)
                    continue
                # 市值过滤：自选股/成分股/全A股统一启用（阈值<=0 时函数内跳过）；
                # ST/退市过滤：2026-10-02 用户拍板，自选股/成分股/全A股统一启用
                # （check_st 缺省 True；板块指数2/3 不走预过滤，不受影响）。
                pass_ok, pre_mc, skip_reason = _quick_prefilter_pass(
                    market, code,
                    min_float_mc=(_threshold if _mc_enabled else 0))
                if not pass_ok:
                    pre_skip_count += 1
                    pre_skip_log.append(f"[预过滤] {code} 跳过 ({skip_reason})")
                else:
                    filtered.append(stk)
            pre_filtered = filtered
            elapsed = time.time() - t_pre_all
            if pre_skip_count > 0:
                log.info(f"[预过滤] 批量预过滤完成: 跳过 {pre_skip_count} 只，剩余 {len(pre_filtered)} 只 (耗时 {elapsed:.1f}s)")
                for line in pre_skip_log:
                    log.info(line)
            else:
                log.info(f"[预过滤] 批量预过滤完成: 全部通过 {len(pre_filtered)} 只 (耗时 {elapsed:.1f}s)")
        except Exception as e:
            log.info(f"[预过滤] 批量预过滤异常: {type(e).__name__}: {e}")

        return {
            "stocks": pre_filtered,
            "sources": sources,
            "total": len(pre_filtered),
            "pre_skipped": pre_skip_count,
            "errors": errors if errors else None,
        }

    # ── 单只扫描 ─────────────────────────────────────────────────────
    def scan_one(self, code, freq="d", prefix="", recent="1", source="zxg", mode="",
                 bsp_types=None, rsi_over=None, rsi_under=None):
        """扫描单只股票 —— **结果行契约的唯一收口**（调用方：AppScanPool._worker_scan_one）。

        本方法只做一件事：调业务分支 `_scan_one`，再给命中的行补上跨模式共用字段。
        目前补一个 `float_mc`（流通市值，亿元）：它是面板每行都显示的一列，与模式
        无关。放在这里而非各 `return` 上，是因为 `_scan_one` 有 10 处 return、且
        每个新模式都会再加一处 —— 逐处补等于给"漏一处就是一列空白"留门（历史
        同型事故：市场分布行在进度期与终态各写一份，扫完就消失）。
        取数口径见 `_row_float_mc`；失败/未命中返回 None（前端显示 `--`），
        不影响命中判定 —— 市值不参与任何模式的判据。

        另一个跨模式展示列 `below_ma120` / `ma120_val`（120 日均线）**不在这里补**：
        它由 K 线算出来，而 K 线是 `_scan_one` 内部的分析产物，收口拿不到；再取一次
        等于对同一票取两遍数据。故在 `_scan_one` 里算一次（`ma120_fields`）、由各
        模式的命中 return 带出。两者的分工是"依赖外部数据源的在收口、依赖本次分析
        产物的一起算"，不是两套规矩。
        """
        resp = self._scan_one(code, freq=freq, prefix=prefix, recent=recent,
                              source=source, mode=mode, bsp_types=bsp_types,
                              rsi_over=rsi_over, rsi_under=rsi_under)
        if isinstance(resp, dict) and "error" not in resp:
            resp["float_mc"] = _row_float_mc(code)
        return resp

    def _scan_one(self, code, freq="d", prefix="", recent="1", source="zxg", mode="",
                  bsp_types=None, rsi_over=None, rsi_under=None):
        """扫描单只股票（唯一调用方：AppScanPool._worker_scan_one，worker 进程内）

        并发安全不依赖锁，而是三层隔离：
          · 进程边界  —— spawn worker，每进程独立 app_data 与分析缓存；
          · 数据注入  —— CChan 构建经 tdx_data_context 每请求线程局部注入；
          · 缓存操作  —— app_data.cache_* 各自持 stocks_cache_lock。
        （本模块顶部注释记录了为何不需要该锁）

        bsp_types: `mode=""`（买/卖点扫描，默认模式）与 `mode="backtest"` 两处消费
        —— 页面「设置 → 买卖点类型」的勾选串（如 `"0,3"`）。两处都是**事前过滤**
        且与单页「回测」按钮同源（§4.7.3 共用一份 bspFilter），所以"扫描模式选
        回测还是买/卖点"得到的是同一个门。`None` = 未启用过滤（全放行）与
        `""` = 四类全不勾（零命中 / 零成交）是两种**不同**语义，透传时不得合并
        （口径详注见 App/AppBacktest.py）。其余模式不消费该参数。

        rsi_over / rsi_under: `mode="rsi"` 消费的超买 / 超卖阈值（页面「设置 →
        RSI 阈值」；仅显式配置过才随请求传参）。`None` = 未传 ⇒ 回退本模块默认
        （RSI_OVERBOUGHT / RSI_OVERSOLD）。非法组合（不满足 0 < 超卖 < 超买
        < 100）整对回退默认并告警 —— 前端已同口径校验，此处兜底非法客户端。

        模式枚举（本函数的 if 链顺序即判定顺序）：`""` 买/卖点（默认）·
        `"fx_d"` 底分型 · `"ma"` 均线分类 · `"fangliang"` 放量 · `"lianzhang"`
        连涨 · `"rsi"` RSI · `"backtest"` 回测 · `"pepb"` PE-Band 触底。
        **只有 `"pepb"` 不开 K 线**（在 `analyze_stock` 之前分流到
        `_scan_one_pepb`），其余模式都要 K 线与缠论结果。
        """
        t_scan_start = time.time()
        try:
            recent_days = max(1, int(recent))
        except ValueError:
            recent_days = 1

        if not code:
            return {"error": "缺少code参数"}

        try:
            t0 = time.time()
            _PREFIX_MAP = {"0": "sz", "1": "sh", "2": "bj", "hk": "hk"}
            market_prefix = _PREFIX_MAP.get(prefix, "")
            qualified_code = (market_prefix + code) if market_prefix else code
            market = market_prefix.lower() if market_prefix else ""

            # ── PE-Band 扫描模式（mode="pepb"）──
            # 与其他七个模式的根本差别：**不建 K 线 / 缠论**。判据只吃估值序列
            # （PE 日频），「扫描周期」（周K/30分…）与「最近 N 根」对它没有意义，
            # 前端那两个控件在本模式下直接置灰。故在 `analyze_stock` 之前分流，
            # 少一次 CChan 构建（每票 1~3s），也不给无效参数任何影响结果的机会。
            if mode == "pepb":
                return self._scan_one_pepb(market, code)

            # cache_chan=False：扫描模式不缓存 CChan 对象与 K 线 records
            # （内存大头），只留轻量 result；配合扫描完成即销毁进程池
            # （AppScanPool.destroy_pool），实现「即用即弃」、状态可恢复。
            # include_extra=False：扫描只消费 K 线/缠论结果（meta 仅用 name），
            # 跳过 PE-TTM/归属/股东增减持 展示性取数——后者逐票打 7615 网关，
            # 1000 只扫描就是 1000 次 HTTP，纯浪费（用户定版）。
            result = _m.analyze_stock(qualified_code, freq=freq, cache_chan=False, include_extra=False)

            t_analyze = time.time() - t0
            if "error" in result:
                append_scan_skip(f"{code} - {result['error']}")
                log.info(f"[耗时-扫描] {code} 分析失败: {result['error']}, 耗时{t_analyze:.3f}s")
                return {"error": result["error"]}

            t0 = time.time()
            bsps = result.get("bsps", [])
            stock_name = result.get("meta", {}).get("name", f"{code}")
            klines = result.get("klines", [])
            # 120 日均线：**除标注与 PE-Band 外的模式都要显示这一列**，所以在这里
            #   算一次、由各模式的「命中 return」带出去（未命中行不渲染，不必带）。
            #   放在这里而非 scan_one 收口：收口拿不到 klines，而 klines 属于
            #   本函数的分析产物；再取一次等于对同一票做两次取数。
            ma120_fields = _row_ma120(klines)
            t_filter = 0

            # ── 底分型扫描模式 ──
            if mode == "fx_d":
                bis = result.get("bis", [])
                is_fx_d = False
                fx_strength = 0
                if bis:
                    last_bi = bis[-1]
                    if last_bi.get("is_sure", True) and last_bi.get("direction") == "down":
                        is_fx_d = True
                        fx_strength = last_bi.get("fx_strength", 0)
                t_filter = time.time() - t0
                if is_fx_d:
                    t_total = time.time() - t_scan_start
                    log.info(f"[耗时-扫描-底分型] {code} 总{t_total:.3f}s(分析{t_analyze:.3f}s 过滤{t_filter:.3f}s) 是底分型")
                    return {
                        "code": market + code, "name": stock_name,
                        "is_fx_d": True,
                        "last_close": klines[-1]["close"] if klines else 0,
                        "freq": freq,
                        "fx_strength": fx_strength,
                        **ma120_fields,
                    }
                else:
                    mkt, cd = _m._get_market_code(qualified_code)
                    if mkt and cd:
                        app_data.cache_remove(make_live_key(mkt, cd, freq))
                    t_total = time.time() - t_scan_start
                    log.info(f"[耗时-扫描-底分型] {code} 总{t_total:.3f}s(分析{t_analyze:.3f}s 过滤{t_filter:.3f}s) 不是底分型")
                    return {"code": code, "is_fx_d": False}

            # ── 均线分类扫描模式 ──
            if mode == "ma":
                ma_periods = [5, 13, 21, 34, 55, 89, 144, 233]
                closes = [k.get("close", 0) for k in klines]
                last_close = closes[-1] if closes else 0
                ma_category = -1
                if last_close > 0 and len(closes) >= max(ma_periods):
                    conquered = 0
                    for p in ma_periods:
                        ma_val = sum(closes[-p:]) / p
                        if last_close >= ma_val:
                            conquered += 1
                    ma_category = 8 - conquered
                t_filter = time.time() - t0
                t_total = time.time() - t_scan_start
                log.info(f"[耗时-扫描-均线] {code} 总{t_total:.3f}s(分析{t_analyze:.3f}s 过滤{t_filter:.3f}s) 分类:{ma_category}")
                resp_data = {
                    "code": market + code,
                    "name": stock_name,
                    "ma_category": ma_category,
                    "last_close": round(last_close, 2),
                    "freq": freq,
                    # 本模式**不是**「命中才 return」的形态（分类值 -1 也照样返回，
                    # 由前端 classify 判 >=0 才入列），所以当初统计「6 个命中 return
                    # 带 ma120」时把它漏了 —— 面板第四列于是恒为 `--`。跨模式展示列
                    # 与命中与否无关：只要这一行会上屏，就必须给全字段。
                    **ma120_fields,
                }
                if ma_category > 3:
                    mkt, cd = _m._get_market_code(qualified_code)
                    if mkt and cd:
                        app_data.cache_remove(make_live_key(mkt, cd, freq))
                return resp_data

            # ── 放量扫描模式 ──
            if mode == "fangliang":
                # 逻辑（以日K为例）：最近 recent_days 根记为 N+1..N+N，
                # 取其中成交额最大者 A；再从 N 起往前数 120 根作比较窗口
                # （窗口根数可配：app_config.scan_fangliang_window_bars）。
                # 若 A 大于该窗口内任意一天的成交额（即 A > 窗口内最大
                # 成交额），则该标的放量命中。
                #
                # 边界处理：K线数据不足（不足 recent_days+窗口根数）或近期
                # 最大成交额 A 为 0 时，视为无效标的，直接静默跳过（不打印日志）。
                window_bars = int(app_config.scan_fangliang_window_bars or 120)
                if window_bars < 1:
                    window_bars = 120
                need_bars = recent_days + window_bars
                is_fangliang = False
                amount_a = 0
                peak_prev = 0
                a_is_rise = False
                if len(klines) >= need_bars:
                    recent_kl = klines[-recent_days:]
                    amount_a = max((k.get("amount", 0) for k in recent_kl), default=0)
                    if amount_a > 0:
                        prev_window = klines[-(need_bars):-recent_days]
                        peak_prev = max((k.get("amount", 0) for k in prev_window), default=0)
                        is_fangliang = amount_a > peak_prev
                        # 找出 A 所在的那根K线，记录其涨跌（收阳/收阴），
                        # 用以对齐扫描结果标签与K线图中该根"成交额柱"的颜色。
                        a_kline = next(
                            (k for k in recent_kl if (k.get("amount", 0) or 0) == amount_a),
                            None)
                        if a_kline is not None:
                            a_is_rise = a_kline.get("close", 0) > a_kline.get("open", 0)

                if not is_fangliang:
                    # 数据不足 / A为0 / 未放量：统一静默返回未命中，不打印日志
                    mkt, cd = _m._get_market_code(qualified_code)
                    if mkt and cd:
                        app_data.cache_remove(make_live_key(mkt, cd, freq))
                    return {"code": code, "is_fangliang": False}

                last_close = klines[-1]["close"] if klines else 0
                t_filter = time.time() - t0
                t_total = time.time() - t_scan_start
                log.info(f"[耗时-扫描-放量] {code} 总{t_total:.3f}s(分析{t_analyze:.3f}s 过滤{t_filter:.3f}s) "
                         f"A张={amount_a:g} 前窗峰值={peak_prev:g} 放量=是")
                return {
                    "code": market + code, "name": stock_name,
                    "is_fangliang": True,
                    "last_close": last_close,
                    "freq": freq,
                    "amount_a": amount_a,
                    "peak_prev": peak_prev,
                    "a_is_rise": a_is_rise,
                    **ma120_fields,
                }

            # ── 连涨扫描模式 ──
            # 判据与 K 线图上的**红色 K 线**同源（Frontend/app.js::drawCandles）：
            #   红色 ⟺ close > open（**严格**不等；close == open 画白色十字线，
            #   既非红也非绿 ⇒ 不算）。即「最近 N 根逐根收红」= EVERY(C>O, N)。
            #   注意它与通达信 `UPNDAY`（连涨 = 逐根高于**前一根收盘**）**不是**
            #   同一判据 —— 本模式比的是本根开/收盘，跳空低开仍可能收红。
            # 边界：K 线不足 N 根、或任一根非红 ⇒ 未命中，静默跳过（不打印日志）。
            if mode == "lianzhang":
                need_bars = recent_days
                seg = klines[-need_bars:] if len(klines) >= need_bars else []
                is_lianzhang = bool(seg) and all(
                    (k.get("close", 0) or 0) > (k.get("open", 0) or 0) for k in seg)
                if not is_lianzhang:
                    mkt, cd = _m._get_market_code(qualified_code)
                    if mkt and cd:
                        app_data.cache_remove(make_live_key(mkt, cd, freq))
                    return {"code": code, "is_lianzhang": False}

                # 涨幅口径与 K 线图底部**十字白框**同源（Frontend/app.js 的两处
                #   白框渲染：悬停某根时显示「N 根 +涨跌(涨幅%)」）：
                #     基期 = 悬停那根的**前一根收盘**（无前根时回落该根开盘）；
                #     终点 = 最右可见根收盘。
                #   本模式窗口恒为最后 N 根 ⇒ 等价于「悬停窗口首根」的白框读数：
                #     (末根收盘 − 首根前收) / 首根前收 —— **不是**首根开盘。
                #   代数上 = N 根单根涨幅（同为「收盘/前收」）的复利连乘。
                #   可为负：三根连红但整体跳空下跌是可能的。
                i_first = len(klines) - need_bars
                prev_close = (klines[i_first - 1].get("close", 0) or 0) if i_first >= 1 \
                    else (seg[0].get("open", 0) or 0)
                last_close = seg[-1].get("close", 0) or 0
                gain_pct = (round((last_close - prev_close) / prev_close * 100.0, 2)
                            if prev_close != 0 else 0.0)
                t_filter = time.time() - t0
                t_total = time.time() - t_scan_start
                log.info(f"[耗时-扫描-连涨] {code} 总{t_total:.3f}s(分析{t_analyze:.3f}s "
                         f"过滤{t_filter:.3f}s) {need_bars}连涨 涨幅={gain_pct:g}%")
                return {
                    "code": market + code, "name": stock_name,
                    "is_lianzhang": True,
                    "last_close": last_close,
                    "freq": freq,
                    "recent_days": need_bars,
                    "gain_pct": gain_pct,
                    "date_from": seg[0].get("date", ""),
                    "date_to": seg[-1].get("date", ""),
                    **ma120_fields,
                }

            # ── RSI 扫描模式 ──
            # 判据（与 K 线图副图**同一条 RSI 线**、**同一对阈值**）：
            #   rsi = calculate_rsi(全量收盘序列)（周期 = RSI_CYCLE，与副图同源）；
            #   取最近 N 根窗口 win = rsi[-N:]；命中 ⟺ any(v >= 超买) or any(v <= 超卖)
            #   —— 是「窗口内**出现过**」而非「只看最后一根」，N 由页面「最近N根」给出。
            #   注意必须在**全量序列**上算完再切片：RSI 是递推平滑量，只喂窗口内的 N 根
            #   会得到与图上完全不同的数（前 period-1 根走的是简单平均播种）。
            # 归类（决定结果面板的排序分组；口径由用户 2026-10-12 拍板「按最近一根的
            #   RSI 归类，末根中性时按极值兜底」）：
            #     ① 先看**窗口最后一根** rsi_last：<= 超卖 → 超卖组 / >= 超买 → 超买组；
            #     ② 末根落在 (超卖, 超买) 开区间（已回到中性区）→ 按极值兜底：
            #        窗口内出现过超卖即归超卖组，否则归超买组（此时必然出现过超买）。
            #        即末根中性时**超卖优先** —— 与「小于20的排在大于80的前面」同向。
            # 边界：K 线数 < N + RSI_CYCLE ⇒ 未命中，静默跳过（与连涨/放量同约定）。
            #   门槛 = N + RSI_CYCLE（不是裸 N，也不是 max(N, RSI_CYCLE+1)）：窗口取末 N 根
            #   [L-N, L-1]，要让其中**每根**都脱离**播种区**（前 period-1 根用简单平均，数值
            #   与递推段不可比，不该参与判定），必须 L - N >= RSI_CYCLE（窗口起点 >= 首个
            #   递推索引）。旧式 max(N, RSI_CYCLE+1) 只保证窗口**末根**脱离播种区：N >= 13 时
            #   max 退化为 N（允许 L=N ⇒ 窗口起点回到 0，整段含播种值）；2 <= N <= 12 时门槛
            #   13 同样不足（如 N=3、L=13 ⇒ 窗口 [10..12]，含 10/11 两根播种值）。
            if mode == "rsi":
                # 阈值：随请求传入（设置抽屉配置，仅显式配置过才传）；缺省回退默认
                #   （默认值的 SSOT 在本模块顶部 RSI_OVERSOLD / RSI_OVERBOUGHT）。
                #   防御校验：前端已同口径校验（0 < 超卖 < 超买 < 100），此处兜底
                #   非法客户端 —— 非法整对回退默认 + 告警，不阻断本票扫描。
                try:
                    _rsi_over = RSI_OVERBOUGHT if rsi_over is None else float(rsi_over)
                    _rsi_under = RSI_OVERSOLD if rsi_under is None else float(rsi_under)
                except (TypeError, ValueError):
                    _rsi_over, _rsi_under = RSI_OVERBOUGHT, RSI_OVERSOLD
                if not (0 < _rsi_under < _rsi_over < 100):
                    # 告警闸门（模块级 `_RSI_BAD_THRESHOLD_WARNED`，见其定义处注释）：
                    #   同一批扫描里每票的入参都相同 ⇒ 按票告警会刷出 N(票) 条同文
                    #   warning。这里只在本进程首次命中时告警（带上原始入参，够定位），
                    #   之后静默回退默认 —— 回退**行为**不变，只是不再重复刷屏。
                    global _RSI_BAD_THRESHOLD_WARNED
                    if not _RSI_BAD_THRESHOLD_WARNED:
                        _RSI_BAD_THRESHOLD_WARNED = True
                        log.warning(f"[扫描-RSI] 阈值参数非法(超买={rsi_over} 超卖={rsi_under})，"
                                    f"回退默认 {RSI_OVERBOUGHT}/{RSI_OVERSOLD}"
                                    f"（本进程只报一次，后续同批票静默回退）")
                    _rsi_over, _rsi_under = RSI_OVERBOUGHT, RSI_OVERSOLD
                need_bars = recent_days + RSI_CYCLE
                closes = [k.get("close", 0) or 0 for k in klines]
                # 两条前置门槛，任一不满足都按「未命中」静默跳过（输出形与连涨/放量同款：
                # 只回 code + is_rsi=False，不进结果列表、由页面计入「跳过」）：
                #   ① K 线数 < N + RSI_CYCLE：窗口 [L-N, L-1] 的起点会落进**播种区**（前
                #      period-1 根走简单平均，见 calculate_rsi 的 docstring），数值与递推段
                #      不可比，不该参与判定；
                #   ② 整条收盘序列**一个价都没变**（停牌 / 一字板 / 无成交）：RSI 会走
                #      公式的边界分支（downs == 0 → 按 ups > 0 给 100 否则给 0）得 0，
                #      那是**退化值不是超卖**。K 线图副图对这类票同样画出一条贴 0 的平线，
                #      但它不会被误读成"曾经超卖"，扫描侧更不该把它们当命中报出来。
                if len(closes) < need_bars or min(closes) == max(closes):
                    mkt, cd = _m._get_market_code(qualified_code)
                    if mkt and cd:
                        app_data.cache_remove(make_live_key(mkt, cd, freq))
                    return {"code": code, "is_rsi": False}

                rsi_series = calculate_rsi(closes)
                win = rsi_series[-recent_days:]
                hit_under = sum(1 for v in win if v <= _rsi_under)
                hit_over = sum(1 for v in win if v >= _rsi_over)
                if not hit_under and not hit_over:
                    mkt, cd = _m._get_market_code(qualified_code)
                    if mkt and cd:
                        app_data.cache_remove(make_live_key(mkt, cd, freq))
                    return {"code": code, "is_rsi": False}

                rsi_last = win[-1]
                if rsi_last <= _rsi_under:
                    rsi_group = "under"
                elif rsi_last >= _rsi_over:
                    rsi_group = "over"
                else:
                    rsi_group = "under" if hit_under else "over"
                rsi_min, rsi_max = min(win), max(win)
                t_filter = time.time() - t0
                t_total = time.time() - t_scan_start
                log.info(f"[耗时-扫描-RSI] {code} 总{t_total:.3f}s(分析{t_analyze:.3f}s "
                         f"过滤{t_filter:.3f}s) 阈值{_rsi_over:g}/{_rsi_under:g} "
                         f"最近{recent_days}根 末值={rsi_last:.2f} "
                         f"最小={rsi_min:.2f} 最大={rsi_max:.2f} 组={rsi_group} "
                         f"越界{hit_under + hit_over}根(超卖{hit_under}/超买{hit_over})")
                return {
                    "code": market + code, "name": stock_name,
                    "is_rsi": True,
                    "freq": freq,
                    "recent_days": recent_days,
                    "rsi_over": _rsi_over,
                    "rsi_under": _rsi_under,
                    "rsi_group": rsi_group,
                    "rsi_last": round(rsi_last, 2),
                    "rsi_min": round(rsi_min, 2),
                    "rsi_max": round(rsi_max, 2),
                    "rsi_hit_under": hit_under,
                    "rsi_hit_over": hit_over,
                    "last_close": klines[-1]["close"] if klines else 0,
                    **ma120_fields,
                }

            # ── 回测扫描模式 ──
            # 对每票跑一遍与页面「回测」按钮**同一套内核**（App/AppBacktest），
            # 把页面那次请求的输入整体搬到 worker 里：K 线直接复用本函数上面
            # `analyze_stock` 的加载序列（与页面送上去的 `chartData.klines`
            # 同源、同 lookback 派生），**不二次取数**。
            #
            # 与页面回测的唯一口径差异（需在结果面板披露）：扫描时没有"当前
            # 页面"，故区间恒取 lookback 配置的最新 N 根；页面若正处**复盘 /
            # 选点**态，其加载序列会被截断，同一票两边数字可以不同。
            #
            # `recent` 对本模式无意义（弹窗中该输入框置灰），整条序列参与回测。
            if mode == "backtest":
                market_code = (market + code) if market else code
                if not market:
                    # prefix 缺失（正常清单不会出现）：按裸代码推断市场，
                    # 别让一票的代码形态问题变成一次"回测失败"。
                    from App import AppUtils as _u
                    _mkt, _bare = _u._get_stock_market_code(code)
                    if _mkt:
                        market_code = _mkt + _bare
                from App.AppBacktest import compute_stock_backtest
                try:
                    bt = compute_stock_backtest(
                        market_code,
                        {"freq": freq, "klines": klines, "bsp_types": bsp_types},
                    )
                except Exception as exc:  # noqa: BLE001 —— 单票收敛为"跳过"
                    # 新股 / 停牌票的 klines 为空或不足会让内核抛 BadRequestError。
                    # 这是**数据问题不是批量故障**，按跳过处理并计入既有"跳过 N 只"
                    # 汇总（否则一票缺数据会让整批扫描以"扫描失败"收场）。
                    append_scan_skip(f"{code} - 回测跳过: {exc}")
                    t_total = time.time() - t_scan_start
                    log.info(f"[耗时-扫描-回测] {code} 跳过: {exc}, 总{t_total:.3f}s")
                    return {"code": market_code, "error": f"回测跳过: {exc}"}

                _tgt = bt.get("target") or {}
                _run = bt.get("run") or {}
                _sum = bt.get("summary") or {}
                t_filter = time.time() - t0
                t_total = time.time() - t_scan_start
                log.info(f"[耗时-扫描-回测] {code} 总{t_total:.3f}s(分析{t_analyze:.3f}s "
                         f"回测{t_filter:.3f}s) 成交{_run.get('filled')}笔 "
                         f"期望{_sum.get('avg_net_return_pct')}")
                # ⚠ K 线缓存**不删**（与 bsp / fx_d / fangliang 的轻过滤模式相反）：
                # 本模式是重计算（CChan + Runner + Metrics），缓存留着供用户
                # 点开大图时直接复用，删了等于把刚算完的东西扔掉。
                return {
                    "code": market_code, "name": stock_name,
                    "freq": freq,
                    "bars": int(_tgt.get("bars") or 0),
                    "date_from": _tgt.get("date_from"),
                    "date_to": _tgt.get("date_to"),
                    "filled": int(_run.get("filled") or 0),
                    "closed": int(_run.get("closed") or 0),
                    "still_open": int(_run.get("still_open") or 0),
                    "win_rate": _sum.get("win_rate"),
                    "avg_net_return_pct": _sum.get("avg_net_return_pct"),
                    "profit_loss_ratio": _sum.get("profit_loss_ratio"),
                    "profit_factor": _sum.get("profit_factor"),
                    "expectancy_r": _sum.get("expectancy_r"),
                    **ma120_fields,
                }

            # ── 买卖点扫描模式 ──
            # 买卖点类型过滤（与「设置 → 买卖点类型」同口径）：
            #   **事前过滤** —— 不通过的类型不进候选，连"最新买卖点是买还是卖"
            #   的判定都不参与（§4.7.3 定案：放行后再滤 = 事后过滤 ⇒ 被拒类型
            #   会间接影响放行类型）。
            #   判据复用 `Backtest.Filter.bsp_type_allowed` —— 它与 Trading 引擎的
            #   `_bsp_type_allowed` 逐字同源、由 `Trading/Test/test_p59_bsp_type_filter.py`
            #   钉住，也与前端 `drawBspMarkers` 的显示口径一致 ⇒
            #   **图上画的 = 扫描扫的 = 自动下单用的**，三者过同一条门。
            #   `bsp_types=None`（页面四类全勾 = 未启用过滤）⇒ 全放行；`""`（四类
            #   全不勾）⇒ 一条点都收不到（命中数天然为 0），二者语义相反不可合并。
            from Backtest.Filter import bsp_type_allowed, filter_from_choices
            _bsp_filt = None if bsp_types is None else filter_from_choices(bsp_types)
            recent_dates = set()
            for k in klines[-recent_days:]:
                recent_dates.add(k.get("date", ""))
            buy_points = []
            sell_points = []
            for bsp in bsps:
                if bsp.get("date", "") not in recent_dates:
                    continue
                if not bsp_type_allowed(bsp.get("type", ""), _bsp_filt):
                    continue
                point = {
                    "type": bsp.get("type", ""),
                    "price": bsp.get("price", 0),
                    "date": bsp.get("date", ""),
                }
                if bsp.get("is_buy", False):
                    buy_points.append(point)
                else:
                    sell_points.append(point)
            has_points = buy_points or sell_points

            t_filter = time.time() - t0

            if not buy_points:
                mkt, cd = _m._get_market_code(qualified_code)
                if mkt and cd:
                    app_data.cache_remove(make_live_key(mkt, cd, freq))

            if has_points:
                t_total = time.time() - t_scan_start
                log.info(f"[耗时-扫描] {code} 总{t_total:.3f}s(分析{t_analyze:.3f}s 过滤{t_filter:.3f}s) 有买卖点")
                return {
                    "code": market + code, "name": stock_name,
                    "buy_points": buy_points,
                    "sell_points": sell_points,
                    "last_close": klines[-1]["close"] if klines else 0,
                    "freq": freq,
                    **ma120_fields,
                }
            else:
                t_total = time.time() - t_scan_start
                log.info(f"[耗时-扫描] {code} 总{t_total:.3f}s(分析{t_analyze:.3f}s 过滤{t_filter:.3f}s) 无买卖点")
                return {"code": code, "buy_points": [], "sell_points": []}

        except Exception as exc:
            append_scan_skip(f"{code} - 异常: {exc}")
            t_total = time.time() - t_scan_start
            log.info(f"[耗时-扫描] {code} 异常: {exc}, 总耗时{t_total:.3f}s")
            return {"error": str(exc)}

    def _scan_one_pepb(self, market, code):
        """PE-Band 触底扫描的单票判定（``mode="pepb"``；唯一调用方 `_scan_one`）。

        判据与口径**全部在 `App.AppPEPB.pepb_scan_levels`**：它走与面板
        「PE/PB BAND」同一条取数链、同一个分档函数，返回的 ``d_pe`` 就是图上
        D 线（五档里倒数第二低）。本函数只做扫描行的组装与跳过归类，**不重算
        任何档位** —— 重算一份必然与图上画的漂移。

        四类结果（与其余模式同一套「命中 / 未命中 / 跳过 / 出错」形状）：
          · 命中（``最新 PE ≤ D 线``）→ 带齐展示字段的行，进结果列表；
          · 未命中 → ``is_pepb=False``，静默（与连涨 / RSI 同约定，不刷日志）；
          · **不参评**（亏损期 / 数据过旧 / 历史不足 / 港股 / 非个股）→
            ``skipped=True`` + ``reason``，由前端计入「跳过」；**不**写
            append_scan_skip —— 全 A 股里亏损股上千只，逐条进跳过明细会把真正的
            异常淹掉；
          · **非个股**（指数 / ETF / 可转债，`AppUtils.is_stock` 判定）→ 同为
            不参评，但日志单列一行「非个股，PE-Band 扫描只针对个股」且不带耗时：
            它根本没取数，写成「取数失败」会被读成数据故障；
            **例外**：881xxx 通达信行业指数（来源「板块指数2/3」）由
            `pepb_scan_levels` 走估值链判定（映射到申万行业指数的走申万官方
            PE/PB，F1<0.70 的走 F10 行业 PE），不落进这一格；
          · 取数 / 参数异常 → 既有 error 行 + 跳过明细（那是「算不出来」）；
          · **熔断窗口内**（网关连续失败 ≥ `_SCAN_GATE_FAIL_LIMIT` 只）→ 同样
            计跳过，**不再逐只等网关**：单票最坏 = 「三页里任一页 2 × 超时」≈ 9s
            （页级重试见 `AppPEPB._VALUATION_RETRIES`），全 A 股会从几分钟拖成
            几小时，而失败早已注定。旧注释写「30s+（IPv6/IPv4 各一次连接超时）」
            是 v5 之前的口径，已随 IPv4 直连作废。

        展示列：名称 · 代码 · 市值 · D 线 · 当前 PE · 到 E 线跌幅 · 标签。
        **不带 120 日均线列**（前端 `_scanRowHtml` 的 `ma120:false`）：本模式不
        加载 K 线，用 PE-Band 自己的收盘算一条 MA120 会与其余模式（按前复权 K 线
        算）变成同名不同口径 —— 宁可这一列缺席，也不给两套数。
        """
        qualified = (market + code) if market else code
        t0 = time.time()

        if market not in _A_SHARE_MARKETS:
            # 港股 / 期货代码混进自选股：本模式只有 A 股估值链，按「不参评」处理
            # （不是错误 —— 用户的自选股本来就允许有港股；港股的面板链见
            # AppPEPB._build_hk_payload，与批量扫描无关）。
            return {"code": qualified, "is_pepb": False, "skipped": True,
                    "reason": f"{market.upper() or '未知'} 无 A 股口径 PE"}

        # 熔断窗口内**不再逐只等网关**（单票最坏 = 连接超时，见模块级
        # `_SCAN_GATE_FAIL_LIMIT` 的注释）：直接计跳过，让整轮扫描尽快收尾。
        if _gate_tripped():
            n_gate = max(_gate_shared_recent(), _GATE_FAILS["streak"])
            return {"code": qualified, "is_pepb": False, "skipped": True,
                    "reason": (f"估值网关连续失败（累计 {n_gate} 只 ≥ "
                               f"{_SCAN_GATE_FAIL_LIMIT}），本票未判定；"
                               f"熔断 {int(_GATE_HOLD_SEC)}s 后自愈")}

        try:
            from App.AppPEPB import pepb_scan_levels
            lv = pepb_scan_levels(market, code, "10Y")
        except Exception as exc:  # noqa: BLE001 —— 单票取数失败收敛为「跳过」
            _gate_note_fail((time.time() - t0) >= _SCAN_GATE_SLOW_SEC)
            append_scan_skip(f"{code} - PE-Band: {exc}")
            log.info(f"[耗时-扫描-PE-Band] {code} 取数失败: {exc}, "
                     f"总{time.time() - t0:.3f}s")
            return {"error": f"PE-Band: {exc}"}
        else:
            # 非个股的判定排在取数之前，**没碰网关** —— 不能当成「网关恢复」的证据，
            # 否则一屏指数/ETF 就能把连续失败计数清零，熔断形同虚设。
            if not lv.get("non_stock"):
                _gate_note_ok()

        if not lv.get("eligible"):
            # 不参评：不写 errno 级错误，只带原因回前端（计入「跳过」）。
            # 非个股（指数 / ETF / 可转债）单列一行、且**不带耗时**：它根本没取数，
            # 「取数失败 … 总0.000s」会被读成数据故障，与「这只标的不该扫」语义相反。
            if lv.get("non_stock"):
                log.info(f"[耗时-扫描-PE-Band] {code} 非个股，"
                         f"PE-Band 扫描只针对个股")
                return {"code": qualified, "is_pepb": False, "skipped": True,
                        "reason": lv.get("reason", "非个股")}
            return {"code": qualified, "is_pepb": False, "skipped": True,
                    "reason": lv.get("reason", "")}

        if not lv["hit"]:
            return {"code": qualified, "is_pepb": False}

        name = ""
        try:
            name = app_data.get_stock_name(market, code) or ""
        except Exception as exc:  # noqa: BLE001 —— 名称取不到不影响命中判定
            log.info(f"[耗时-扫描-PE-Band] {code} 名称取数失败: {type(exc).__name__}: {exc}")

        # 日志与**扫描结果面板逐字段对齐**（2026-12-06）：面板那一行只有
        # `D xx` / `PE xx` / `↓x.x%`（= 到 E 线还剩多少跌幅）三格。旧行多打一个
        # 「距D」，而它的分母是 D、距E 的分母是当前 PE —— 同一条日志里两个基数
        # 并列，读起来必然「跟面板对不上」（601136 实测：距D=28.25% 而面板 ↓5.3%）。
        # 分母说明见 `AppPEPB.pepb_scan_levels` 的 pct_below_d / pct_to_e 两段。
        at_e_note = " 压线E" if lv.get("at_e") else ""
        log.info(f"[耗时-扫描-PE-Band] {code} 总{time.time() - t0:.3f}s "
                 f"D={lv['d_pe']:.2f} PE={lv['current_pe']:.2f} "
                 f"距E={lv['pct_to_e']:.2f}%{at_e_note} "
                 f"区间{lv['start_date']}~{lv['end_date']}")
        return {
            "code": qualified,
            "name": name or code,
            "is_pepb": True,
            "freq": "d",              # 本模式恒为日频估值（周期控件已置灰）
            "current_pe": lv["current_pe"],
            "d_pe": lv["d_pe"],
            "e_pe": lv["e_pe"],
            "c_pe": lv["c_pe"],
            # 跌幅列的唯一事实源：前端只渲染，不重算（见 AppPEPB.pepb_scan_levels）
            "pct_to_e": lv["pct_to_e"],
            # 「当前 PE 恰在 E 线上」的唯一事实源（E = 区间最低 ⇒ 严格跌破不可达）：
            # 前端据此写「已到E」，不再用 `pct_to_e <= 0` 去猜「跌破」。
            # `pct_below_d` 不进展示行：它的分母是 D，与到 E 线的跌幅不是同一个量。
            "at_e": bool(lv.get("at_e")),
            "pe_window": lv["window"],
            "pe_days": lv["days"],
            "pe_years": lv["years"],
            "pe_start": lv["start_date"],
            "pe_end": lv["end_date"],
            # 年限标签的解释料：原始估值条数 vs 亏损期条数。`pe_years` 是**正 PE
            # 样本**跨度，不等于上市年限 —— 前端 tooltip 要用这两个数说明差额
            # 全在亏损期（寒武纪：1548 条里 1138 条 PE ≤ 0）。
            "pe_raw_days": lv.get("raw_days"),
            "pe_neg_days": lv.get("neg_days"),
        }

    # ── 扫描生命周期 ─────────────────────────────────────────────────
    def start(self, page_index_code=None):
        """新一轮扫描开始 → {"ok": True, "scan_token": ...}

        为本次扫描建一个**私有会话**，返回 scan_token。后续
        end(scan_token) / 扫描期间的跳过记录都归属到这个 token，
        两个页面同时扫描各用各的上下文，不会互相覆盖。
        """
        token, _sess = new_scan_session(page_index_code=page_index_code)
        try:
            _m._load_stock_names_from_cache_file()
        except Exception as e:
            log.warning(f"[警告] 异常: {type(e).__name__}: {e}", exc_info=True)
        return {"ok": True, "scan_token": token}

    def end(self, scan_token=None):
        """扫描结束（按 scan_token 结算那一次扫描；无 token 回退最近一次）

        幂等：会话注销后重复 end() 不会重复弹通知（原实现靠把
        _scan_start_time 置 None 来防重，现由会话生命周期承担）。
        """
        # 先取会话**快照**，再注销——注销后 scan_skip_snapshot() 就取不到了
        sess = get_scan_session(scan_token)
        if sess is None:
            # 已结算过（重复 end）/ token 失效 —— 幂等返回，不再弹通知
            return {"count": 0, "already_ended": True}
        token = sess.token
        elapsed = sess.elapsed()
        minutes = int(elapsed // 60)
        seconds = int(elapsed % 60)
        time_str = f"{minutes}分{seconds}秒" if minutes > 0 else f"{seconds}秒"

        # 整段基于**同一次快照**（且只取本会话的），
        # 避免「判空 → 遍历 → 计数」之间被收割线程的追加 / 别页的清空插队。
        _skip_snapshot = scan_skip_snapshot(token)
        if _skip_snapshot:
            log.info("========== 扫描异常/失败股票明细 ==========")
            log.info(f"共 {len(_skip_snapshot)} 只:")
            for i, item in enumerate(_skip_snapshot, 1):
                log.info(f"  {i}. {item}")
            log.info("============================================\n")
        else:
            log.info(f"[扫描明细] 全部扫描成功（耗时 {time_str}），无异常股票")

        skip_count = len(_skip_snapshot)
        msg = f"耗时 {time_str}"
        if skip_count > 0:
            msg += f"，跳过 {skip_count} 只"
        _send_windows_notification("扫描完成", msg)

        drop_scan_session(token)
        return {"count": skip_count}

    def clear_cache(self):
        """关闭扫描面板：不再清空共享股票分析缓存。
        收敛：批量扫描与单票分析共享同一分析缓存（LRU 上限 50），
        关闭面板时清空会误伤用户正在查看的图表缓存，故关闭不再清空
        （原下载完成回调已随「盘后下载」功能移除）。
        返回 cleared=0 保持前端兼容（前端仅 POST 不读响应）。"""
        return {"cleared": 0}

    # ── 批量扫描异步化（ProcessPool 先行）────────────────────
    # 薄封装：AppScan 保持纯业务、零并发框架依赖（模块级不 import
    # concurrent.futures），批量入口委托 App/AppScanPool（入口适配器）。
    # 双路径：交互单票仍走 scan_one（线程池），批量走 ProcessPool；
    # 共享结果经 SQLite AppScanStore 跨进程。

    def submit_batch_scan(self, stocks, freq="d", mode="", recent="1", source="zxg",
                          scan_token=None, bsp_types=None, rsi_over=None, rsi_under=None):
        """提交批量扫描 → {task_id, total}（薄封装，委托 AppScanPool）

        stocks: [{code, prefix, _source}, ...]（scan_stock_list 合并列表）。
        任务在 ProcessPool 异步执行，进度经 get_batch_scan_status 轮询。

        bsp_types: 买/卖点扫描与回测扫描消费的买卖点类型勾选串，随请求透传到
        worker（口径同单页回测，见 scan_one）。

        rsi_over / rsi_under: rsi 扫描消费的超买 / 超卖阈值，随请求透传到 worker
        （口径同 scan_one：None 回退默认、非法整对回退）。

        scan_token：本次扫描的会话标识（由 start() 返回）。池的收割线程
        只拿得到 task_id，故在此绑定 task_id → scan_token，让它能把跳过
        记录写回**发起它的那一次扫描**而非全局。
        """
        from App.AppScanPool import submit_batch_scan as _submit
        result = _submit(stocks, freq=freq, mode=mode, recent=recent, source=source,
                         bsp_types=bsp_types, rsi_over=rsi_over, rsi_under=rsi_under)
        task_id = result.get("task_id") if isinstance(result, dict) else None
        if task_id and scan_token:
            # 未传 token 的旧客户端无需绑定：append_scan_skip 会回退到
            # _legacy_scan_session，行为与改动前一致。
            bind_task_scan_token(task_id, scan_token)
        return result

    def get_batch_scan_status(self, task_id, since=0):
        """批量扫描状态轮询视图（薄封装，委托 AppScanStore，增量读取）

        返回 {task_id, status, total, completed, results, error}；
        results 为 seq >= since 的增量行；任务不存在返回 None。
        """
        from App.AppScanPool import get_status as _status
        return _status(task_id, since=since)

    def abort_batch_scan(self, task_id):
        """中止批量扫描（薄封装，委托 AppScanPool）"""
        from App.AppScanPool import abort as _abort
        return _abort(task_id)

    def set_page_index_code(self, code):
        """设置当前板块指数代码（前端传标准 market+code，归一为裸板块代码）

        前端提交 chartData.meta.symbol（标准 market(小写)+code，如 sh880491 /
        sz399001 / ds932000 / sh000300）。get_index_stocks 只认裸板块代码
        （881xxx/880xxx/399xxx/000xxx），故先剥离 market 前缀归一，避免带前缀
        代码失配 `.startswith("88"/"399")` 判定。
        """
        global _page_index_code
        from App import AppUtils as _u
        code = code.strip()
        if code:
            mkt, bare = _u._get_stock_market_code(code)
            normalized = bare if mkt else code
            _page_index_code = normalized
            log.info(f"[成分股] 已设置板块指数代码: {normalized}")
            return {"ok": True, "code": normalized}
        else:
            return {"error": "缺少code参数"}


# 全局单例
scanner = Scanner()
