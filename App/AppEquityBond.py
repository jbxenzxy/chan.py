# -*- coding: utf-8 -*-
"""
App/AppEquityBond.py —— 股债收益差功能域（沪深300 PE-TTM 倒数 − 中国10年期国债收益率）
====================================================================================
点击顶栏「股债收益差」按钮后的操作：取沪深300（000300）的月度市盈率与中国
10 年期国债收益率，按自然月对齐（PE 取每月最后交易日），计算并绘制股债
收益差曲线：

    股债收益差(%) = 100 / 沪深300 PE(TTM) − 中国10年期国债收益率(%)

## 数据源：PE 用中证指数官网 PE-TTM，国债用 eltdx 宏观指标

  1. 沪深300 滚动市盈率（PE-TTM）：中证指数公司官网
     ``GET https://www.csindex.com.cn/csindex-home/perf/index-perf?
     indexCode=000300&startDate=&endDate=``（请求头带 Referer
     www.csindex.com.cn），每行 ``tradeDate`` / ``close`` / ``peg``；其中
     ``peg`` 是**滚动市盈率（PE-TTM）**，不是 PEG（与 AppPEPB 指数链路同源
     同字段），一个请求返回全区间。实测 ``peg`` 自 2011-06-28 首次有值，但
     2012-09-03 之前断续（2012-01~02 整月无值、2011-06-29~07-14 等零散缺
     失），**2012-09-04 起连续无缺口** ⇒ 窗口取 2012-09 起；缺失行按剔除
     处理，不补值、不插值。
     注：eltdx 指数估值（``qh_index_valuation``）只有整体法**动态市盈率**
     （T005），拿不到 PE-TTM，用户明确要求必须 PE-TTM、不能用动态 PE，故
     PE 走中证官网、不再用 eltdx 指数估值。
  2. 中国 10 年期国债收益率：eltdx ``MacExClient.macro_kline("5_CNTY",
     period=Period.MONTHLY, count=800)``（市场 38 宏观指标，``5_CNTY`` =
     中国10年期国债，单位 %）。返回月度 bar（2006-03 起 250 条），取
     ``close``（月末值）；宏观 bar 的日期标签有时是自然月末而非交易日
     （实测 2022-01-30 / 2022-12-31 / 2026-02-28），因此与 PE 按自然月
     ``YYYY-MM`` 对齐，不按具体日期。与东方财富同月值逐月核对：247 个同月
     最大差 0.0001（仅 4 位小数舍入）。

## 窗口：2012-09 起（中证官网 PE-TTM 连续覆盖起点）

  需求原为「沪深300 上市以来（2005-04）」；中证官网 PE-TTM 在
  2005-04~2011-06 全为 null、2011-06~2012-09 断续，连续覆盖自 2012-09-04
  起（对应首个月末交易日 2012-09-28）⇒ 窗口起点取 2012-09。实测
  2012-09~2026-12 共 172 个月，PE 与国债逐月 0 缺失。

## 频率决策：月频（月末最后交易日）

  1. 数据可得性：中证官网 PE-TTM 日频连续覆盖只有 2012-09 之后；月频取每月
     最后交易日，与国债月度 bar 天然同频（均按 YYYY-MM 对齐）。
  2. 指标属性：PE 分母按季报滚动，日频波动几乎全部来自股价（与点位同源、
     噪声大）；股债收益差衡量中期估值水位 / 股债相对性价比，持有期以月、
     季、年计。
  3. 统计口径：日频样本自相关强，算历史分位会过度加权高波动阶段；月频
     172 个观测的分位 / 中位 / 极值更稳健，不会因「恰好某一天冲高」改变
     分位结论。

## 统计与参考线口径

  - 参考线取全样本 p20 / p80（最近秩法）：低位区 = 收益差 ≤ p20（股相对债
    贵）、高位区 = 收益差 ≥ p80（股相对债便宜）；阈值与两侧占比全部由响应
    数据生成，不写死任何历史日期或数值。
  - 回传当前历史分位、中位、极值区间、p5/p20/p80/p95，以及当前收益差的
    两个构成项（current_pe / current_yield / current_earnings_yield），供
    面板统计栏透明展示。

## 缓存

模块级进程内 TTL 缓存（``_CACHE``，默认 300s、上限 4 条），键为
``(窗口起点, 窗口终点)``；一次取数实测约 2~3s（中证官网 1 次请求 + eltdx
宏观 1 次请求），面板反复开关 / 切换互斥面板时不必重走网络。缓存读写为
整条赋值 / 整条读取。

对外入口（AppOrch re-export）：``call_equity_bond()``。
"""
import math
import statistics
import time
from datetime import date, timedelta

from App.AppErrors import DataFetchError
from App.AppLog import get_logger

log = get_logger(__name__)


# ═══════════════════════════════════════════════════════════════════════
# 常量
# ═══════════════════════════════════════════════════════════════════════

# 标的与窗口
_INDEX_CODE = "000300"
_INDEX_NAME = "沪深300"
# 中证官网 PE-TTM 连续覆盖自 2012-09-04 起（此前 peg 全为 null 或断续）
# ⇒ 窗口起点取 2012-09 月初（首个月末交易日 2012-09-28）
_WINDOW_START = "2012-09-01"
# 窗口起点到首个可得日期 + 上游落库延迟的覆盖缓冲（日历天）
_COVER_SLACK_DAYS = 60

# 数据源 1：中证指数官网指数行情（含滚动市盈率 peg = PE-TTM）
_PE_URL = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
_PE_FIELD = "peg"               # 滚动市盈率（PE-TTM），不是 PEG
_PE_DATE_FIELD = "tradeDate"    # YYYYMMDD
_PE_TIMEOUT_SEC = 30
_PE_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://www.csindex.com.cn/",
    "Accept": "application/json",
}

# 数据源 2：eltdx MacExClient.macro_kline（市场 38 宏观指标）
_BOND_MACRO_CODE = "5_CNTY"     # 中国10年期国债收益率（单位 %）
_BOND_BAR_COUNT = 800           # 月度实际 250 条（2006-03 起），向上留余量

# 参考线分位（全样本动态计算，最近秩法）
_LOW_Q = 0.20
_HIGH_Q = 0.80

# 进程内 TTL 缓存（同 AppPEPB 的最小范式：整条赋值 / 整条读取）
_CACHE_TTL_SEC = 300.0
_CACHE_MAX = 4
_CACHE = {}          # key -> (expire_ts, payload)


def _cache_get(key):
    hit = _CACHE.get(key)
    if not hit:
        return None
    expire_ts, payload = hit
    if time.time() > expire_ts:
        _CACHE.pop(key, None)
        return None
    return payload


def _cache_put(key, payload):
    now = time.time()
    _CACHE[key] = (now + _CACHE_TTL_SEC, payload)
    if len(_CACHE) > _CACHE_MAX:
        for stale_key in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:len(_CACHE) - _CACHE_MAX]:
            _CACHE.pop(stale_key, None)


def clear_cache():
    """清空股债收益差缓存（测试 / 排查用；正常路径靠 TTL 过期）。"""
    _CACHE.clear()


def _requests_mod():
    """延迟导入 requests（缺包时给 DataFetchError，不污染模块顶层）。"""
    try:
        import requests
    except Exception as exc:
        raise DataFetchError(f"股债收益差数据源依赖缺失（requests）: {exc}") from exc
    return requests


def _eltdx_mod():
    """延迟导入 eltdx（缺包时给 DataFetchError，不污染模块顶层）。"""
    try:
        import eltdx
        from eltdx import mac as _mac  # noqa: F401  确保 eltdx.mac 挂在包上
    except Exception as exc:
        raise DataFetchError(f"股债收益差数据源依赖缺失（eltdx）: {exc}") from exc
    return eltdx


def _norm_day(raw) -> str:
    """把 YYYYMMDD / YYYY-MM-DD（可带时间后缀 / date 对象）归一为 YYYY-MM-DD；非法返回空串。"""
    s = str(raw or "").strip()[:10]
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    if (len(s) == 10 and s[4] == "-" and s[7] == "-"
            and s.replace("-", "").isdigit()):
        return s
    return ""


def _as_positive(raw):
    """PE 等必须为正的数值；非数值 / 非有限 / <= 0 返回 None。"""
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v <= 0:
        return None
    return v


def _as_finite(raw):
    """收益率等可为任意有限值；非数值 / 非有限返回 None。"""
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v


def _add_days(day_iso: str, days: int) -> str:
    y, m, d = (int(x) for x in day_iso.split("-"))
    return (date(y, m, d) + timedelta(days=days)).isoformat()


def _month_key(day_iso: str) -> str:
    return day_iso[:7]


# ═══════════════════════════════════════════════════════════════════════
# 数据源 1：中证指数官网指数行情（沪深300 逐日 PE-TTM）
# ═══════════════════════════════════════════════════════════════════════

def _fetch_index_pe_daily(start_iso: str, end_iso: str) -> dict:
    """中证官网取沪深300逐日 PE-TTM → {YYYY-MM-DD: PE}（仅窗口内）。

    ``GET perf/index-perf?indexCode=000300&startDate=YYYYMMDD&endDate=YYYYMMDD``
    返回 ``{code, msg, data:[{tradeDate, close, peg, ...}], success}``；取
    ``tradeDate`` 与 ``peg``（滚动市盈率 = PE-TTM）。日期非法 / peg 缺失
    （null）/ PE 非正 / 非有限 / 窗口外的行跳过；HTTP 非 200、非 JSON、
    响应结构异常、无有效行、最早有效日晚于窗口起点 + 覆盖缓冲 → 失败。
    """
    requests = _requests_mod()
    params = {
        "indexCode": _INDEX_CODE,
        "startDate": start_iso.replace("-", ""),
        "endDate": end_iso.replace("-", ""),
    }
    try:
        resp = requests.get(_PE_URL, params=params, headers=_PE_HEADERS,
                            timeout=_PE_TIMEOUT_SEC)
    except Exception as exc:
        raise DataFetchError(f"中证官网沪深300 PE-TTM 请求失败: {exc}") from exc
    status = getattr(resp, "status_code", None)
    if status != 200:
        raise DataFetchError(f"中证官网沪深300 PE-TTM 返回 HTTP {status}")
    try:
        payload = resp.json()
    except Exception as exc:
        raise DataFetchError(f"中证官网沪深300 PE-TTM 返回非 JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise DataFetchError("中证官网沪深300 PE-TTM 返回结构异常")
    rows = payload.get("data")
    if not isinstance(rows, (list, tuple)):
        raise DataFetchError("中证官网沪深300 PE-TTM 返回结构异常（data 非列表）")
    pes = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = _norm_day(row.get(_PE_DATE_FIELD))
        pe = _as_positive(row.get(_PE_FIELD))
        if day and pe is not None and start_iso <= day <= end_iso:
            pes[day] = pe
    if not pes:
        raise DataFetchError("中证官网沪深300 PE-TTM 无有效数据")
    earliest = min(pes)
    if earliest > _add_days(start_iso, _COVER_SLACK_DAYS):
        raise DataFetchError(
            f"中证官网沪深300 PE-TTM 未覆盖窗口起点 {start_iso}（最早 {earliest}）")
    return pes


# ═══════════════════════════════════════════════════════════════════════
# 数据源 2：eltdx 宏观指标 5_CNTY（中国 10 年期国债月度收益率）
# ═══════════════════════════════════════════════════════════════════════

def _fetch_bond_yield_monthly(end_iso: str) -> dict:
    """eltdx 取中国 10 年期国债月度 bar → {YYYY-MM: 月末收益率%}。

    ``MacExClient.macro_kline("5_CNTY", period=Period.MONTHLY, count=800)``：
    返回 2006-03 起 250 条月度 bar，取 ``datetime`` 的 ``YYYY-MM`` 与
    ``close``（月末值）；bar 日期标签可能是自然月末而非交易日，故只保留
    年月键供对齐。月份非法 / close 非有限跳过；空数据 / 覆盖不到窗口起点
    → DataFetchError。
    """
    eltdx = _eltdx_mod()
    try:
        with eltdx.MacExClient() as client:
            bars = client.macro_kline(
                _BOND_MACRO_CODE, period=eltdx.mac.Period.MONTHLY,
                count=_BOND_BAR_COUNT)
    except DataFetchError:
        raise
    except Exception as exc:
        raise DataFetchError(f"eltdx 中国10年期国债请求失败: {exc}") from exc
    if not isinstance(bars, (list, tuple)) or not bars:
        raise DataFetchError("eltdx 中国10年期国债返回空数据")
    end_month = end_iso[:7]
    yields = {}
    for bar in bars:
        dt = getattr(bar, "datetime", None)
        if dt is None or not hasattr(dt, "strftime"):
            continue
        month = dt.strftime("%Y-%m")
        val = _as_finite(getattr(bar, "close", None))
        if month and val is not None and month <= end_month:
            yields[month] = val
    if not yields:
        raise DataFetchError("eltdx 中国10年期国债无有效数据")
    earliest_day = min(yields) + "-01"
    if earliest_day > _add_days(_WINDOW_START, _COVER_SLACK_DAYS):
        raise DataFetchError(
            f"eltdx 中国10年期国债未覆盖窗口起点 {_WINDOW_START}"
            f"（最早 {min(yields)}）")
    return yields


# ═══════════════════════════════════════════════════════════════════════
# 对齐与统计
# ═══════════════════════════════════════════════════════════════════════

def _monthly_pe(pe_daily: dict) -> dict:
    """日频 PE → {YYYY-MM: (该月最后交易日, PE)}（月末最后交易日口径）。"""
    out = {}
    for day in sorted(pe_daily):
        out[_month_key(day)] = (day, pe_daily[day])
    return out


def _align_monthly(pe_month: dict, yield_month: dict) -> dict:
    """按自然月对齐：PE 取该月最后交易日，国债取该月月度 bar 收盘。

    某月国债无值则剔除该月；不补值、不插值。返回 {day: (pe, yield)}。
    """
    aligned = {}
    for month in sorted(pe_month):
        y = yield_month.get(month)
        if y is None:
            continue
        day, pe = pe_month[month]
        aligned[day] = (pe, y)
    return aligned


def _percentile(sorted_vals: list, p: float):
    """有序序列的最近秩分位（与 AppGrowthValue 同口径：s[min(n-1, int(p*n))]）。"""
    if not sorted_vals:
        return None
    idx = min(len(sorted_vals) - 1, max(0, int(p * len(sorted_vals))))
    return sorted_vals[idx]


def _build_result(dates: list, erp: list, aligned: dict) -> dict:
    """由对齐后的日期、收益差序列与两端成分组装接口返回体（日期斜杠契约同全站）。"""
    n = len(dates)
    sorted_e = sorted(erp)
    current = erp[-1]
    min_idx = min(range(n), key=lambda i: erp[i])
    max_idx = max(range(n), key=lambda i: erp[i])
    percentile = round(sum(1 for v in erp if v <= current) / n * 100.0, 1)
    low_th = round(_percentile(sorted_e, _LOW_Q), 2)
    high_th = round(_percentile(sorted_e, _HIGH_Q), 2)
    below_low_pct = round(sum(1 for v in erp if v <= low_th) / n * 100.0, 1)
    above_high_pct = round(sum(1 for v in erp if v >= high_th) / n * 100.0, 1)
    out_dates = [d.replace("-", "/") for d in dates]
    last_pe, last_yield = aligned[dates[-1]]
    return {
        "dates": out_dates,
        "erp": [round(v, 2) for v in erp],
        "stats": {
            "current": round(current, 2),
            "current_date": out_dates[-1],
            "percentile": percentile,
            "median": round(statistics.median(sorted_e), 2),
            "p5": round(_percentile(sorted_e, 0.05), 2),
            "p20": low_th,
            "p80": high_th,
            "p95": round(_percentile(sorted_e, 0.95), 2),
            "min": round(erp[min_idx], 2),
            "min_date": out_dates[min_idx],
            "max": round(erp[max_idx], 2),
            "max_date": out_dates[max_idx],
            "below_low_pct": below_low_pct,
            "above_high_pct": above_high_pct,
            "current_pe": round(last_pe, 2),
            "current_yield": round(last_yield, 2),
            "current_earnings_yield": round(100.0 / last_pe, 2),
            "n": n,
        },
        "thresholds": {"low": low_th, "high": high_th},
        "symbols": {
            "index": {"code": _INDEX_CODE, "name": _INDEX_NAME},
            "bond": {"code": "CGB10Y", "name": "中国10年期国债收益率"},
        },
        # 频率口径随响应回传（月频 = 月末最后交易日），前端标题 / 口径注据此上屏
        "window": {"frequency": "monthly", "start": out_dates[0],
                   "end": out_dates[-1]},
    }


# ═══════════════════════════════════════════════════════════════════════
# 同步入口（REST 路由经 run_in_threadpool 调用）
# ═══════════════════════════════════════════════════════════════════════

def call_equity_bond():
    """股债收益差（沪深300 PE-TTM 倒数 − 中国 10 年期国债，2012-09 起月频）。

    - PE：中证指数官网 ``peg``（滚动市盈率 = PE-TTM）；国债：eltdx 宏观指标
      ``5_CNTY`` 月度收盘；两者按自然月 YYYY-MM 对齐，PE 取每月最后交易日。
    - 窗口：2012-09 起（中证官网 PE-TTM 连续覆盖起点）；月频。
    - 返回 {dates(斜杠 %Y/%m/%d), erp(%，2 位小数), stats{current,
      current_date, percentile, median, p5, p20, p80, p95, min, min_date,
      max, max_date, below_low_pct, above_high_pct, current_pe,
      current_yield, current_earnings_yield, n}, thresholds{low, high},
      symbols{index, bond}, window{frequency, start, end}}。
    - 数据源异常 / 无共同有效月份 / 上游截断 → DataFetchError。
    """
    today = date.today()
    start_iso = _WINDOW_START
    end_iso = today.isoformat()
    cache_key = (start_iso, end_iso)
    hit = _cache_get(cache_key)
    if hit is not None:
        log.debug(f"[api] /api/equity-bond/read 缓存命中: {start_iso}~{end_iso}")
        return hit
    t0 = time.time()
    log.debug(f"[api] /api/equity-bond/read 开始: index={_INDEX_CODE} "
              f"source=csindex+eltdx start={start_iso} end={end_iso}")
    pe_daily = _fetch_index_pe_daily(start_iso, end_iso)
    yield_month = _fetch_bond_yield_monthly(end_iso)
    aligned = _align_monthly(_monthly_pe(pe_daily), yield_month)
    if not aligned:
        raise DataFetchError(
            f"沪深300 PE-TTM 与 10 年期国债收益率无共同有效月份"
            f"（窗口 {start_iso}~{end_iso}）")
    dates = sorted(aligned)
    erp = [100.0 / aligned[d][0] - aligned[d][1] for d in dates]
    result = _build_result(dates, erp, aligned)
    _cache_put(cache_key, result)
    log.debug(f"[api] /api/equity-bond/read 完成: {len(dates)} 个月 "
              f"当前 {result['stats']['current']}% "
              f"分位 {result['stats']['percentile']}% "
              f"耗时 {time.time() - t0:.2f}s")
    return result
