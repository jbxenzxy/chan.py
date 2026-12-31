# -*- coding: utf-8 -*-
"""
App/AppEnergy.py —— 预测量能功能域（沪深京盘中预测量能）
=========================================================================
点击顶栏「预测量能」按钮后的操作：按「历史同时段累计占比」推算当日
沪深京三市全日成交额，并给出从开盘到当前时刻的预测曲线。

与「市场量能」（AppAMO，读本地 .day 日线，只看日频历史）的区别：
本模块是**盘中实时**口径，数据全部来自 eltdx 7709 行情通道。

数据源（在线，无本地兜底）：
  - eltdx TdxClient（项目已要求 eltdx>=3.3.2，与 AppMargin 同一条依赖）。
    ⚠️ 每个 client 的**首次行情请求**会先拉 0x044d 全市场代码表加载价格精度
    （`_ensure_decimals → codes.all`：sh 19 页 / sz 17 页 / bj 2 页，整组页
    共用一个请求 deadline）⇒ 全进程只留一个 client、串行复用（见「共享行情
    连接」节）。2026-12-25 实测：冷启动 2.65s、热快照 0.07s。
  - 实时累计成交额：quotes.get_snapshots(["sh000001","sz399001","bj899050"])
    三只指数的 QuoteSnapshot.amount（元）相加 = 沪深京合计成交额。
  - 当日/历史分钟成交额：bars.get(code, period="1m", count=..., all_pages=True)
    1 分钟 K 线自带 amount 字段（元），每日固定 240 根
    （09:31..11:30 + 13:01..15:00）。
    注意 all_pages=True 时 count 不生效（eltdx 只校验 page_size，逐页拉到服务端
    空页为止）：实测单只 23280 根 / 97 个交易日 / 约 3~4s。样本不是「2400 根」，
    而是由 _RATIO_DAYS=20 从这堆全量里截最近 20 个完整交易日。

三市口径（2026-11-26 与开盘红 App 逐位对齐，见 Docs/预测量能.md）：
  - 沪市 = sh000001（上证指数，amount = 沪市成交额）
  - 深市 = sz399001（深证成指，amount = 深市成交额；与深证综指 sz399106 同值）
  - 北交所 = bj899050（北证50，仅覆盖 50 只，占全市场 <1%，按近似处理）
  实测 2026-11-26 11:30：3687.19 + 4275.78 + 54.83 = 8017.80 亿。

预测模型（r 表法）：
    P(t) = C(t) / r(t)
    C(t) = 当日截至第 t 根 bar 的累计成交额
    r(t) = 过去 N 个交易日「同 bar 序号累计 / 全日总量」的加权均值
  bar 序号而非时间标签对齐：盘中 11:30 那根 bar 服务端会标成 13:00，
  按时间对齐会整体错位；按序号 0..239 对齐天然免疫。
  权重 = 0.5 ** ((N-1-i)/halflife)，越近权重越大（默认 N=20、halflife=10）。
  形状异常日（指数调仓 / 午后爆量）整日剔除：判据是「11:30 累计占比」偏离
  样本中位数超过 max(4×MAD, 8 个百分点)，见 `_drop_outlier_days`。
  回测（2026-10-15~11-25，30 个交易日，r 表用前 20 日）：11:30 MAPE 5.7%、
  14:00 3.3%、收盘 0.1%。

基准（面板「昨日|总量能」）= **展示日的前一个交易日**，取自与曲线同一次分钟线
拉取（`_fetch_today_minutes` 的 520 根窗口装得下「当日 + 上一交易日」）。
不取 r 表里的日总量：那是「建表那一刻」的快照，收盘后首次重建落在 15:00:13，
服务端那时还没发布当日 15:00 那根（收盘集合竞价），当日的合计会少一根。

r 表缓存：落 {app_data_dir}/energy_ratio.json。重建判据两段：收盘后首次请求
一次（`_is_stale`，把上一交易日收进样本）；以及样本末日落后于「最近完整交易
日」（由 live 的 day / prev_day 推出，隔 N 天后再打开也能补齐；`probed_for`
记录已为哪个交易日重建过，源延迟时不反复拉）。重建走全量翻页：三只各约
3~4s、合计约 10s，不能每请求都拉。
实时快照 2s TTL、当日分钟线 60s TTL，避免前端轮询打穿行情主站。

锁：`_CLIENT_LOCK` 只保护 eltdx 行情连接（共享 client 的创建 / 重建与调用
串行化，见下方「共享行情连接」节）。其余只读在线行情 + 算统计，不进 CChan
引擎、不写共享状态；缓存是模块级 dict 的键级赋值 / 整体替换（GIL 下单键写
原子），不做「读-改-写」序列、也不原地 append —— 读方最坏读到「新 cum 配旧
ts」，多拉一次行情。
排队代价（故障场景）：主站故障时每次 `_call` 最坏 2×`_TDX_TIMEOUT_SEC`
（首试超时 + 重建重试超时），全程持锁 ⇒ 其余请求在 `_CLIENT_LOCK` 上排队，
N 个积压请求最坏 ≈N×2×12s 才逐个返回 DataFetchError；当前**没有**「连续失败
后短路段」缓存，这是拿故障期隔离性换健康期零冷启动的取舍（旧 thread-local
版各线程独立、单线程最坏 16s 不传染，但每个新线程都要重付 2.65s 代码表）。
"""
import json
import os
import statistics
import threading
import time
from datetime import datetime

# 配置中心（缓存目录单一事实源）
from App.AppConfig import app_config
# 领域异常（数据源失败 → DataFetchError）
from App.AppErrors import DataFetchError
from App.AppLog import get_logger

log = get_logger(__name__)


# ═══════════════════════════════════════════════════════════════════════
# 常量
# ═══════════════════════════════════════════════════════════════════════

# 沪深京三市：沪市 / 深市 / 北交所（顺序即面板「实际量能」的相加顺序）
_CODES = ("sh000001", "sz399001", "bj899050")

# 每交易日固定 240 根 1 分钟 K 线（09:31..11:30 + 13:01..15:00）
_BARS_PER_DAY = 240

# 预测模型参数（见 Docs/预测量能.md 的敏感性扫描：N=20/halflife=10 最优）
_RATIO_DAYS = 20
_RATIO_HALFLIFE = 10.0

# 异常日剔除（`_drop_outlier_days`）：日级形状指标 = 11:30 累计占比，
# 偏离样本中位数超过 max(k×MAD, 8 个百分点) 就整日剔除。
# 2026-11-27 实测 0.4595（20 日中位 0.6034、MAD 0.0320）：午后 13:01-14:00
# 一小时成交 6973 亿 = 全天 34.6%，10:40 同刻占比只有 0.3229 —— 78 个交易
# 日里唯一跌破 0.33 的一天。不剔除时它按 halflife 拿最高权重入表，
# r(10:40) 会从 0.478 掉到 0.464（-3%），此后每次预测都系统性偏高。
_RATIO_OUTLIER_MAD = 4.0
_RATIO_OUTLIER_MIN = 0.08

# eltdx 单请求端到端 deadline（秒；覆盖排队 / 连接 / 握手 / 发送 / 响应）。
# 首次行情请求要在一个请求里翻完 0x044d 代码表（sh 19 页 / sz 17 页 / bj 2 页，
# 整组页共用一个 deadline）：2026-12-25 实测冷启动 2.65s、热快照 0.07s。
# 8s 只给到 ~350ms/页，主站一慢就把冷启动打成 ResponseTimeout；留 12s。
_TDX_TIMEOUT_SEC = 12.0

# 行情主站快照实测约 1.3 秒刷新一次（2026-11-26 13:00 盘中 60s 窗口、0.45s
# 轮询分辨率下检出 45 次变化，间隔中位 1.37s）。TTL 取 2s：既贴身跟随主站，
# 又把「多标签页 / 多客户端同时轮询」合并成每 2 秒最多一次上游请求。
_SNAP_TTL_SEC = 2.0
# 当日分钟线 60s TTL：曲线是分钟粒度，一分钟内不会变；拉一次要 3 次
# bars 调用（≈3s），不能跟着前端 3s 轮询走。
# 注意末点不吃这个 TTL —— call_energy 会用实时快照覆盖 cum[-1]，
# 所以曲线最右端仍然每 2 秒动一次，只是横轴位置一分钟才右移一格。
_MINUTE_TTL_SEC = 60.0

# 拉分钟线的根数：240 当日 + 240 上一交易日 + 余量。**必须装得下两天**：
# 「昨日总量能」直接从这条窗口里取（见 `_fetch_today_minutes`），窗口只够一天
# 就只能回头去求 r 表的快照值 —— 那正是 2026-11-26 把 13261.46 亿记成
# 13104.88 亿的来路。实测 520 根 = 11-25 240 根 + 11-26 240 根 + 今日 1 根，
# 三只合计 0.17s（与 320 根的耗时无差别，都是一次请求）。
_MINUTE_COUNT = 520

# 「昨日总量能」的完整性以沪深两市为准（北交所 bj899050 只覆盖 50 只、
# 占全市场 <1%，缺日按 0 计 —— 与当日曲线的合并口径一致）
_BASIS_CODES = _CODES[:2]

# 交易时段（本地时间，含边界）
_AM_OPEN, _AM_CLOSE = (9, 30), (11, 30)
_PM_OPEN, _PM_CLOSE = (13, 0), (15, 0)

# 缓存文件版本号：结构变更时自增，旧缓存自动失效重建
# v2：删掉「表内记昨日总量」（yesterday_total / prev_total），基准改由实时分钟线
#     窗口提供 —— v1 的表会把 2026-11-26 记成 13104.88 亿（少一根 15:00）
# 2026-11-30 的「形状异常日剔除」有意**不 bump**：旧表结构没变，剔掉 11-04 只让
# r(10:40) 动 0.79%，且最长存续到当晚重建；而 `_get_ratio` 没有「重建失败回退旧表」
# 分支，bump 会把「离线可用旧表」变成「离线必错」。
_CACHE_VERSION = 2

# 模块级缓存（键级赋值 / 整体替换，无锁）
_RATIO_CACHE = None          # {"trade_date","bars","samples","built_at"}
_SNAP_CACHE = {"ts": 0.0, "amount": 0.0}
_MINUTE_CACHE = {"ts": 0.0, "day": "", "prev_day": "", "prev_total": 0.0, "cum": []}


# ═══════════════════════════════════════════════════════════════════════
# 数据源：eltdx 取数
# ═══════════════════════════════════════════════════════════════════════

def _new_client():
    from eltdx import TdxClient
    return TdxClient(timeout=_TDX_TIMEOUT_SEC)


# ── 共享行情连接（全进程一个 TdxClient，`_CLIENT_LOCK` 串行化）──────────
# 为什么共享：eltdx 对**每个 client 的首次行情请求**会先翻 0x044d 全市场代码
# 表加载价格精度（`_ensure_decimals → codes.all`，sh 19 页 / sz 17 页 / bj 2
# 页，整组页共用一个 deadline；2026-12-25 实测冷启动 2.65s、热快照 0.07s）。
# 旧写法按线程各持一个（thread-local）⇒ 每个新工作线程都要重付这份全市场
# 代码表；并发轮询 / 超时重试时多个 client 同时翻页，把一次抖动放大成连续
# ResponseTimeout。
# 为什么串行：eltdx client 在任一次请求超时/失败后即失效（实测下一次直接抛
# ConnectionClosedError「7709 runtime command channel is closed」，连 close()
# 都会再抛超时）⇒ 失败后只能整只丢弃重建；重建要 close 旧 client，若还有别
# 的线程在途会把它也打成 channel closed。本模块热路径 0.07s、轮询 ≥3s，健康
# 时串行无代价；主站故障时每次 `_call` 最坏 2×`_TDX_TIMEOUT_SEC` 都持锁，其余
# 请求逐个排队（N 个积压最坏 ≈N×2×12s，无连续失败短路），见模块 docstring「锁」。
_CLIENT_LOCK = threading.Lock()
_CLIENT = None


def _client_locked():
    """取共享 client（须持 `_CLIENT_LOCK`）"""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = _new_client()
    return _CLIENT


def _drop_client_locked():
    """丢弃并关闭共享 client（须持 `_CLIENT_LOCK`）；失效 client 的 close 会再抛超时"""
    global _CLIENT
    cli, _CLIENT = _CLIENT, None
    if cli is not None:
        try:
            cli.close()
        except Exception:      # noqa: BLE001 —— 已失效的 client close() 会再抛超时
            pass


# eltdx 传输层异常（按**类名**识别，不 import eltdx —— 缺包 / 旧版也要能跑）。
# 命中任一 MRO 类名才算「行情连接异常」；真 bug（TypeError 等）原样穿透、不重试。
_TRANSPORT_EXC_NAMES = frozenset({
    "TransportError", "ResponseTimeoutError", "ConnectionClosedError",
    "PoolBusyError", "PushOverflowError", "TransportCloseTimeoutError",
    "ProtocolError",
})


def _is_transport_exc(exc) -> bool:
    if isinstance(exc, OSError):
        return True
    return any(cls.__name__ in _TRANSPORT_EXC_NAMES for cls in type(exc).__mro__)


def _call(fn):
    """在共享行情连接上执行 fn(client)；连接异常时丢弃重建一次重试。

    重试分支同理：重试用的 client 是刚重建的新连接，其上若抛非传输异常（真 bug）
    ⇒ 不丢弃、原样上抛（与首次调用「非传输异常不丢连接」同一口径）；只有重试仍
    是传输失败才丢弃它（它同样已失效，留着只会让下一个请求再吃一次「runtime
    command channel is closed」）并收敛成 DataFetchError（502 结构化 JSON，不再
    让 FrontAPI 兜底打整屏 traceback）。
    非传输异常（真 bug）不重试、不丢连接，原样上抛。
    """
    with _CLIENT_LOCK:
        try:
            return fn(_client_locked())
        except Exception as exc:
            if not _is_transport_exc(exc):
                raise
            log.warning(f"[预测量能] 行情连接异常，重建后重试: {exc}")
            _drop_client_locked()
            try:
                return fn(_client_locked())
            except Exception as retry_exc:
                if not _is_transport_exc(retry_exc):
                    raise
                _drop_client_locked()
                log.warning(f"[预测量能] 行情连接重建后仍失败: {retry_exc}")
                raise DataFetchError(
                    f"eltdx 行情连接不可用（重建重试后仍失败）: {retry_exc}"
                ) from retry_exc


def _fetch_minute_days(client, code: str) -> dict:
    """拉某标的的 1 分钟 K 线，按交易日切分 → {日期: [每分钟成交额(元), ...]}

    all_pages=True 时 count 不生效（eltdx 只校验 page_size，逐页拉到服务端返回
    空页为止），传 2400 只是表达「要分钟线」的意图，实收是全量：实测单只 23280
    根 / 97 个交易日。样本由 _build_ratio 截最近 _RATIO_DAYS=20 个完整交易日。

    ⚠️ 返回的日数组是**变长**的（每日本身有多少根就多少根，只封顶 240），
    且收盘那一刻最后一根会先带一个几乎为 0 的占位值（见 `_build_ratio`），
    所以「当日能不能进样本」由 `_build_ratio` 的日历条件决定，不看这里的形状。
    """
    series = client.bars.get(code, period="1m", count=2400, all_pages=True)
    days = {}
    for bar in series.bars:
        day = bar.time.strftime("%Y-%m-%d")
        arr = days.setdefault(day, [])
        if len(arr) < _BARS_PER_DAY:
            arr.append(float(bar.amount))
    return days


def _fetch_snapshot_total(client) -> float:
    """三市实时累计成交额合计（元）"""
    quotes = client.quotes.get_snapshots(list(_CODES))
    total = 0.0
    for q in quotes:
        total += float(q.amount)
    return total


def _fetch_today_minutes(client) -> tuple:
    """当日（或最近交易日）三市分钟成交额

    返回 (日期, [累计成交额(元), ...], bar 数, 上一交易日, 上一交易日总量(元))

    注意 count 是**跨日总根数**，必须按日期切出最后一天；直接累加会把昨日
    尾巴算进来（实测会把 8017 亿做成 13591 亿）。

    上一交易日与当日出自**同一次拉取、同一条窗口**（`_MINUTE_COUNT` 装得下两天），
    所以「昨日总量能」恒等于展示日的前一个交易日，与 r 表何时重建无关。
    上一交易日总量在沪深两市都满 240 根时才认，否则回 0（调用方据此报错），
    绝不拿一条残缺的日线去当基准。
    """
    per_code = {}
    last_day = ""
    for code in _CODES:
        series = client.bars.get(code, period="1m", count=_MINUTE_COUNT)
        if not series.bars:
            raise DataFetchError(f"eltdx 未返回分钟线: {code}")
        days = {}
        for b in series.bars:
            days.setdefault(b.time.strftime("%Y-%m-%d"), []).append(float(b.amount))
        day = series.bars[-1].time.strftime("%Y-%m-%d")
        last_day = max(last_day, day)
        per_code[code] = days

    # 上一交易日 = 窗口里早于 last_day 的最大日期（取 max 而非 min：窗口最左
    # 那天常被截断，比如 11-24 只有尾巴 39 根）
    prev_day = max((d for days in per_code.values() for d in days if d < last_day),
                   default="")

    # 只用「三市共同的最新交易日」；个别市场缺当日数据时按 0 计（北交所 <1%）
    merged = [0.0] * _BARS_PER_DAY
    bars_seen = 0
    for code, days in per_code.items():
        arr = days.get(last_day)
        if arr is None:
            log.warning(f"[预测量能] {code} 无 {last_day} 分钟线，按 0 计")
            continue
        bars_seen = max(bars_seen, min(len(arr), _BARS_PER_DAY))
        for i, amt in enumerate(arr[:_BARS_PER_DAY]):
            merged[i] += amt

    cum = []
    acc = 0.0
    for i in range(bars_seen):
        acc += merged[i]
        cum.append(acc)

    prev_total = 0.0
    if prev_day:
        complete = True
        for code, days in per_code.items():
            arr = days.get(prev_day) or []
            if code in _BASIS_CODES and len(arr) < _BARS_PER_DAY:
                complete = False
            prev_total += sum(arr)
        if not complete:
            log.warning(f"[预测量能] 上一交易日 {prev_day} 分钟线不足 "
                        f"{_BARS_PER_DAY} 根，基准不可用")
            prev_total = 0.0
    return last_day, cum, bars_seen, prev_day, prev_total


# ═══════════════════════════════════════════════════════════════════════
# r(t) 表：构建 / 缓存
# ═══════════════════════════════════════════════════════════════════════

def _drop_outlier_days(hist, full):
    """剔除形状异常日（指数调仓 / 午后爆量），返回真正入表的样本

    指标取「11:30 累计占比」：分时形状里最稳的单一刻度。异常日在这里会掉到
    0.46 以下（正常日 0.55~0.69），而它恰好拿 halflife 的最高权重 —— 一天的
    偏差就能把整张表拖偏 2~3 个百分点。

    判据用中位数 ± k×MAD 而不是均值 ± k×标准差：异常日本身会把标准差撑大，
    3σ 判据反而放它过去。另设 8 个百分点的绝对下限：样本形状几乎一致时
    MAD 趋近 0，纯 MAD 判据会把只差半个点的正常日也判成离群。

    剔除后不足 5 天就整批保留 —— 宁可带一个异常日，也不能拿 4 天建表。
    """
    if len(hist) <= 5:
        return hist
    shares = [sum(full[d][:_BARS_PER_DAY // 2]) / sum(full[d]) for d in hist]
    med = statistics.median(shares)
    mad = statistics.median([abs(s - med) for s in shares])
    limit = max(_RATIO_OUTLIER_MAD * mad, _RATIO_OUTLIER_MIN)
    kept = [d for d, s in zip(hist, shares) if abs(s - med) <= limit]
    if len(kept) < 5 or len(kept) == len(hist):
        return hist
    log.info(
        "[预测量能] r(t) 表剔除形状异常日: %s（11:30 占比中位 %.3f，阈值 ±%.3f）"
        % (", ".join(d for d in hist if d not in kept), med, limit))
    return kept


def _build_ratio(client) -> dict:
    """拉历史分钟线构建 r(t) 表（最近 _RATIO_DAYS 个完整交易日，剔除形状异常日）"""
    per_day = {}
    for code in _CODES:
        for day, arr in _fetch_minute_days(client, code).items():
            agg = per_day.get(day)
            if agg is None:
                agg = [0.0] * _BARS_PER_DAY
                per_day[day] = agg
            for i, amt in enumerate(arr):
                agg[i] += amt

    # 完整交易日：① **当日一律不进样本** —— 收盘后首次重建落在 15:00:13，服务端
    # 那时才吐出 15:00 那根，里面只有收盘竞价的前几秒（2026-11-26 实测那一刻合计
    # 0.08 亿，回填后 156.67 亿）；它根数够、末格也有量，任何「结构完整性」判据都
    # 看不出来，只有「今天是哪天」这个日历条件挡得住。② 首尾都有量（剔除半天/
    # 停市/残缺日：per_day 的数组是 240 格定长，残缺日的尾格是 0）。
    today = datetime.now().strftime("%Y-%m-%d")
    full = {d: v for d, v in per_day.items()
            if d < today and v[0] > 0 and v[-1] > 0}
    hist = sorted(full)[-_RATIO_DAYS:]
    if len(hist) < 5:
        raise DataFetchError(f"eltdx 可用完整交易日不足（{len(hist)} 天），无法构建 r(t) 表")

    # 形状异常日整日剔除（指数调仓 / 午后消息爆量）：它们的「同刻占比」与
    # 正常日差 5 个点以上，又拿最高权重，不剔除会让整张表偏移 2~3%。
    hist = _drop_outlier_days(hist, full)

    cum_of, tot_of = {}, {}
    for day in hist:
        acc, c = 0.0, []
        for amt in full[day]:
            acc += amt
            c.append(acc)
        cum_of[day] = c
        tot_of[day] = acc

    weights = [0.5 ** ((len(hist) - 1 - i) / _RATIO_HALFLIFE) for i in range(len(hist))]
    wsum = sum(weights)
    bars = []
    for k in range(_BARS_PER_DAY):
        num = 0.0
        for w, day in zip(weights, hist):
            num += w * (cum_of[day][k] / tot_of[day])
        bars.append(round(num / wsum, 8))

    return {
        "version": _CACHE_VERSION,
        "trade_date": hist[-1],                  # r 表的样本末日（最近一个完整交易日）
        "bars": bars,
        "samples": len(hist),
        "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _ratio_file() -> str:
    return app_config.energy_ratio_file


def _load_ratio_disk():
    path = _ratio_file()
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        log.warning(f"[预测量能] r(t) 缓存读取失败，将重建: {path} ({exc})")
        return None
    if (data.get("version") != _CACHE_VERSION
            or len(data.get("bars") or []) != _BARS_PER_DAY
            or not data.get("trade_date")):
        log.info("[预测量能] r(t) 缓存结构过期，将重建")
        return None
    return data


def _save_ratio_disk(data: dict) -> None:
    path = _ratio_file()
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as exc:
        # 落盘失败不影响本次预测，下次再试
        log.warning(f"[预测量能] r(t) 缓存写入失败: {path} ({exc})")


def _is_stale(data: dict) -> bool:
    """r(t) 缓存是否该重建

    判据：**收盘后**、且样本末日落后于「最近一个已收盘交易日」才重建。盘中
    （含 15:00 前）本函数返回 False；盘中样本是否落后由 `_needs_rebuild` 按
    `ref_iso`（最近完整交易日）另行判定并强制重建一次（隔 N 天盘中打开也能
    补齐），两者合起来才决定 `_get_ratio` 是否重建。

    例外：开头两条防御分支（`trade_date` 为空、落在未来）**不看是否收盘**，盘中
    同样返回 True —— 那是缓存结构损坏 / 系统时钟回拨，宁可先重建一次。上一段的
    「盘中不重建」只覆盖正常缓存路径。

    周末与法定假日行情源不产生新分钟线，重建也推不动样本末日；若没有「今天
    收盘后已试过」这层兜底，同一个缓存会一直被判定过期 —— 15:00 之后每个请求
    都重拉全量分钟线（三只各约 3~4s），长假里天天如此。所以用 built_at 记一笔：
    今天收盘后已经建过就不再试。反向条件同样重要：built_at 是今天**收盘前**的
    （例如盘前冷启动建过一次），15:00 后仍要重建一次，好把**昨日**的完整
    数据收进样本（当日永不进样本，见 `_build_ratio`）。
    """
    trade_date = data.get("trade_date") or ""
    if not trade_date:
        return True
    today = datetime.now().strftime("%Y-%m-%d")
    if trade_date > today:
        return True                      # 脏数据 / 系统时钟回拨
    if trade_date >= today:
        return False                     # 当日不进样本，正常走不到这里；留作防御
    if not _now_after_close():
        return False                     # 今天还没收盘，今天的数据不该进样本
    # 15:00 之后样本末日仍落后：今天可能不是交易日（周末/法定假日），也可能
    # 行情源还没更新。built_at 是「今天且已过收盘」⇒ 已经试过，别反复拉。
    built = data.get("built_at") or ""
    if built[:10] != today:
        return True
    return built[11:16] < "%02d:%02d" % _PM_CLOSE


def _now_after_close() -> bool:
    now = datetime.now()
    return (now.hour, now.minute) >= _PM_CLOSE


def _ratio_ref(day: str, prev_day: str) -> str:
    """最近一个「完整交易日」：r 表样本末日应达到的日期。

    - day == 今天（盘前 / 盘中 / 盘后）：今天的数据不完整（盘中没走完；盘后
      15:00 那根只有收盘竞价零头，`_build_ratio` 一律把当日剔除），最近完整
      交易日 = prev_day（上一交易日）；
    - day != 今天（周末 / 节假日 / 今天尚无行情）：day 就是最近一个已收盘的
      交易日，可进样本；
    - prev_day 缺失（分钟线窗口不足两个交易日）→ 返回 ""（不额外强建表）。
    """
    today = datetime.now().strftime("%Y-%m-%d")
    if day == today:
        return prev_day or ""
    return day or ""


def _needs_rebuild(data: dict, ref_iso: str) -> bool:
    """r(t) 缓存是否该重建：`_is_stale` + 「样本末日是否够到最近完整交易日」。

    原判据盘中永远不重建（只看收盘后）：隔 N 天（整夜未开机 / 长假 / 跨周末）
    后盘中打开，r 表仍是 N 天前的样本。追加判据 trade_date < ref_iso（最近完整
    交易日）→ 重建，把缺的交易日补进样本。
    防反复：重建完成即把 probed_for 记为本次 ref 落盘；若重建后仍没到 ref
    （行情源延迟发布），同一 ref 不再重试（probed_for == ref_iso），等下一个
    交易日 ref 变化再试 —— 绝不每次轮询都重拉全量分钟线。
    """
    if _is_stale(data):
        return True
    if not ref_iso:
        return False
    td = data.get("trade_date") or ""
    if td >= ref_iso:
        return False
    return data.get("probed_for") != ref_iso


def _get_ratio(ref_iso: str = "") -> dict:
    """取 r(t) 表（内存 → 磁盘 → 重建）

    ref_iso = 最近完整交易日（`call_energy` 由 live 的 day/prev_day 推出）；
    空串表示不检查样本末日（兼容无参调用 / 排障）。
    """
    global _RATIO_CACHE
    if _RATIO_CACHE is not None and not _needs_rebuild(_RATIO_CACHE, ref_iso):
        return _RATIO_CACHE

    data = None if _RATIO_CACHE is not None else _load_ratio_disk()
    if data is not None and not _needs_rebuild(data, ref_iso):
        _RATIO_CACHE = data
        return data

    t0 = time.time()
    data = _call(_build_ratio)
    data["probed_for"] = ref_iso
    _save_ratio_disk(data)
    _RATIO_CACHE = data
    log.info(f"[预测量能] r(t) 表重建完成: 样本 {data['samples']} 天 "
             f"({data['trade_date']} 止，ref={ref_iso or '-'}) "
             f"耗时 {time.time() - t0:.2f}s")
    return data


# ═══════════════════════════════════════════════════════════════════════
# 实时快照 / 当日曲线（带 TTL）
# ═══════════════════════════════════════════════════════════════════════

def _live() -> dict:
    """实时取数（单连接内按各自 TTL 决定要不要真拉）

    曲线（3 次 bars）与快照（1 次 snapshots）的 TTL 不同：曲线 60s、快照 2s。
    两者都没过期时不建连接；只有一个过期时共用同一条连接，省一次握手。
    返回 {"day", "cum": [...], "snap": 三市合计(元), "prev_day", "prev_total"}
    其中 prev_day/prev_total 是「展示日的前一个交易日」及其总量 —— 基准与曲线
    同源，两者一起进 60s 缓存，不会出现「曲线换了日、基准还停在上一版」。
    """
    def _minute_stale():
        return not (bool(_MINUTE_CACHE["cum"])
                    and time.time() - _MINUTE_CACHE["ts"] < _MINUTE_TTL_SEC)

    def _snap_stale():
        return not (_SNAP_CACHE["amount"] > 0
                    and time.time() - _SNAP_CACHE["ts"] < _SNAP_TTL_SEC)

    if _minute_stale() or _snap_stale():
        def _pull(client):
            # 到锁内再判一次：等锁期间别的请求可能已把缓存刷新（`_call` 串行化）
            if _minute_stale():
                day, cum, _, prev_day, prev_total = _fetch_today_minutes(client)
                _MINUTE_CACHE["day"] = day
                _MINUTE_CACHE["cum"] = cum
                _MINUTE_CACHE["prev_day"] = prev_day
                _MINUTE_CACHE["prev_total"] = prev_total
                _MINUTE_CACHE["ts"] = time.time()
            if _snap_stale():
                _SNAP_CACHE["amount"] = _fetch_snapshot_total(client)
                _SNAP_CACHE["ts"] = time.time()
        _call(_pull)

    return {
        "day": _MINUTE_CACHE["day"],
        "cum": _MINUTE_CACHE["cum"],
        "snap": _SNAP_CACHE["amount"],
        "prev_day": _MINUTE_CACHE["prev_day"],
        "prev_total": _MINUTE_CACHE["prev_total"],
    }


# ═══════════════════════════════════════════════════════════════════════
# 预测与对外结构
# ═══════════════════════════════════════════════════════════════════════

def _predict(ratio_bars, cum_yuan: float, k: int):
    """第 k 根 bar（1-based）的预测量能（元）；r 越界返回 None"""
    if k <= 0 or k > len(ratio_bars):
        return None
    r = ratio_bars[k - 1]
    if r <= 0:
        return None
    return cum_yuan / r


def _session_status(day: str) -> str:
    """pre（盘前）/ trading（连续竞价）/ break（午休）/ closed（收盘或非交易日）"""
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    if day != today:
        return "closed"
    hm = (now.hour, now.minute)
    if hm < _AM_OPEN:
        return "pre"
    if hm <= _AM_CLOSE or _PM_OPEN <= hm <= _PM_CLOSE:
        return "trading"
    if _AM_CLOSE < hm < _PM_OPEN:
        return "break"
    return "closed"


def _yi(yuan: float) -> float:
    """元 → 亿元（保留 2 位小数）"""
    return round(yuan / 1e8, 2)


def call_energy():
    """预测量能数据（同步入口，REST 路由经 run_in_threadpool 调用）

    返回结构（全部为「亿元」，除 pct）：
      {
        "date": "11-26",            # 面板标题用（MM-DD）
        "trade_date": "2026-11-26",
        "status": "trading|break|closed|pre",
        "actual": 8017.80,          # 实际量能
        "predict": 13140,           # 预测量能（整数）
        "yesterday": 13928.30,      # 昨日总量能（= 展示日的前一个交易日）
        "pct": -5.65,               # 较昨日（%，两位小数）
        "delta": -787,              # 增量(+) / 缩量(-)，整数亿
        "shrink": True,             # 是否缩量（前端配色用）
        "bars_done": 120,           # 已走完的分钟 bar 数
        "points": [[k, pct], ...],  # 曲线：bar 序号 → 较昨日 %
        "marks": [{"k":0,"label":"09:30"}, ...]   # 横轴刻度
      }

    盘前（当日还没有成交量）时 bars_done=0、points=[]、predict=0、pct=0.0、
    delta=0 —— 只把「昨日总量能」报准，不吐 -100% 这种假信号。
    """
    t0 = time.time()
    curve = _live()
    day, cum = curve["day"], curve["cum"]
    if not cum:
        raise DataFetchError("eltdx 未返回当日分钟线（行情主站不可用）")

    # r(t) 表：最近完整交易日由 live 的 day/prev_day 推出，隔 N 天后的盘中打开
    # 也能把样本补到最近完整交易日（见 `_ratio_ref` / `_needs_rebuild`）
    ratio = _get_ratio(_ratio_ref(day, curve.get("prev_day") or ""))
    ratio_bars = ratio["bars"]

    # 基准 = 展示日的前一个交易日，与曲线出自同一次分钟线拉取（`_live` 的 60s 缓存）。
    # **不读 r 表里的日总量**：那是「建表那一刻」的快照，收盘后首次重建落在 15:00:13，
    # 服务端那时还没发布当日 15:00 那根（收盘集合竞价），当日合计会少一根；
    # 且当天不会再次重建（`_is_stale` 首判 trade_date >= today），错值一直冻到次日。
    yesterday = float(curve.get("prev_total") or 0.0)
    if yesterday <= 0:
        raise DataFetchError("未取到上一交易日总量（分钟线窗口不足两个交易日）")

    # 当日累计：末尾用实时快照覆盖（快照比分钟线新一拍）
    snap_total = curve["snap"]
    is_today = (day == datetime.now().strftime("%Y-%m-%d"))
    if is_today and snap_total > cum[-1]:
        cum = cum[:-1] + [snap_total]

    bars_done = len(cum)
    actual = cum[-1]
    if actual <= 0:
        # 盘前：服务端已经吐出当日 09:31 那根占位 bar（amount=0），照常换算会得到
        # 「预测 0 亿 / -100.00% / 缩量 yesterday 亿」纯噪声 —— 盘前只报基准。
        bars_done = 0
        predict, pct, delta, shrink = 0, 0.0, 0, False
    else:
        predict = _predict(ratio_bars, actual, bars_done) or actual

        # 走完 240 根即收盘，预测值直接取实际值。r 表末根其实恒等于 1（_build_ratio
        # 的分母就是当日 cum[-1]，末根分子也是 cum[-1]），所以这一步通常等于没做；
        # 保留它是兜底：r 表被外部改坏 / 缓存被手改成末根 < 1 时，末点会冒出虚假正偏差。
        if bars_done >= _BARS_PER_DAY:
            predict = actual

        pct = round((predict / yesterday - 1.0) * 100.0, 2)
        delta = int(round((predict - yesterday) / 1e8))
        shrink = predict < yesterday

    points = []
    for k in range(1, bars_done + 1):
        p = _predict(ratio_bars, cum[k - 1], k)
        if p is None:
            continue
        points.append([k, round((p / yesterday - 1.0) * 100.0, 2)])

    result = {
        "date": day[5:],
        "trade_date": day,
        "status": _session_status(day),
        "actual": _yi(actual),
        "predict": int(round(_yi(predict))),
        "yesterday": _yi(yesterday),
        "pct": pct,
        "delta": delta,
        "shrink": shrink,
        "bars_done": bars_done,
        "points": points,
        "marks": [
            {"k": 0, "label": "09:30"},
            {"k": 60, "label": "10:30"},
            {"k": 120, "label": "11:30"},
            {"k": 180, "label": "14:00"},
            {"k": 240, "label": "15:00"},
        ],
    }
    log.debug(f"[api] /api/energy/read 完成: {day} bar={bars_done} "
              f"实际={result['actual']}亿 预测={result['predict']}亿 "
              f"耗时 {time.time() - t0:.2f}s")
    return result


def clear_cache() -> None:
    """清空进程内缓存（当前无调用方，保留作手动刷新 / 排障入口；不动磁盘）

    全仓无人调用、测试也是直接 mock _get_ratio/_live，评审记为清洁度项。保留的
    理由是它只做键级复位、无副作用，出问题时能一行把进程拉回「冷启动」语义。
    """
    global _RATIO_CACHE
    _RATIO_CACHE = None
    _SNAP_CACHE.update({"ts": 0.0, "amount": 0.0})
    _MINUTE_CACHE.update({"ts": 0.0, "day": "", "prev_day": "", "prev_total": 0.0, "cum": []})
