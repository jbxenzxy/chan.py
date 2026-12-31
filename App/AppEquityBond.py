# -*- coding: utf-8 -*-
"""
App/AppEquityBond.py —— 股债收益差功能域（沪深300 PE(TTM)倒数 − 中国10年期国债收益率）
=========================================================================
点击顶栏「股债收益差」按钮后的操作：取沪深300（000300）**上市以来**
（2005-04-08 指数发布日起）的月度滚动市盈率与中国 10 年期国债收益率，
按月末最后交易日对齐，计算并绘制股债收益差曲线：

    股债收益差(%) = 100 / 沪深300 PE(TTM) − 中国10年期国债收益率(%)

## 频率决策：月频（月末最后交易日），2026-12-31 定案

  1. 数据可得性（决定性）：需求要求「上市以来 + PE 用 TTM」。实测中证指数
     官网日频行情接口（``csindex-home/perf/index-perf``，字段 ``peg`` 即官方
     滚动市盈率）在 2011-06-28 之前 **1640 行全部为 null**（2005~2011 无
     PE 值），拿不到上市以来的日频 TTM PE；而乐咕乐股指数市盈率接口
     （``ak.stock_index_pe_lg``）提供 2005-04 起、261 个月的「滚动市盈率」
     （总市值加权 TTM）——月频是唯一能同时满足「上市以来 + PE(TTM)」的
     单一来源口径。两个来源混拼会在 2011-06 出现口径跳变（同一月末两源 PE
     相差约 0.4，收益差跳变约 0.2 个百分点），故不采用混频拼源。
  2. 指标属性：PE(TTM) 的分母按季报滚动更新，日频变化几乎全部来自股价
     分子（与点位同源、噪声大）；股债收益差衡量的是中期估值水位 / 股债
     相对性价比，持有期以月、季、年计，月频足够且更干净。
  3. 统计口径：日频样本自相关强，算历史分位会过度加权高波动阶段；月频
     261 个观测（上市以来 21.7 年）的分位 / 中位 / 极值更稳健，也不会因为
     「恰好某一天冲高」而改变分位结论。
  4. 对齐实测：261 个月末日期与东方财富 10 年期国债收益率 **全部同日有值**
     （0 缺失）；仍保留「向前取最近有效日、最多 7 个日历日」的兜底。

## 数据源（单一来源，无兜底）

  - 沪深300 PE(TTM)：乐咕乐股「指数市盈率」，akshare 封装
    ``ak.stock_index_pe_lg(symbol="沪深300")``；返回月度 DataFrame，列含
    「日期」「滚动市盈率」（总市值加权 TTM，即 PE-TTM；「等权滚动市盈率」
    「静态市盈率」不采用）。取「日期」+「滚动市盈率」，PE<=0 / 非数值行剔除。
    起点校验：最早有效月不得晚于上市日 + ``_COVER_SLACK_DAYS``（60 天）。
  - 中国 10 年期国债收益率：东方财富网数据中心「中美国债收益率」
    ``datacenter.eastmoney.com/api/data/get``（type=RPTA_WEB_TREASURYYIELD）。
    按 SOLAR_DATE 倒序分页（每页 500 条），取字段 ``EMM00166466``（中国国债
    收益率 10 年，单位 %）；某页最早日期 <= 起点（2005-04-08）即停，不拉
    全历史（1990 起 19 页）。
  - 对齐：以 PE 月度序列的月末日期为主表，同日取 10 年期国债收益率；若某月
    末在国债源缺值，向前取最近一个有效交易日（最多 ``_ALIGN_MAX_GAP_DAYS``
    个日历日），仍找不到则剔除该月。不补值、不插值。
  - 响应结构异常 / 空数据 / 起点截断 / 请求异常：抛 DataFetchError。

## 统计与参考线口径

  - 参考线取全样本 p20 / p80（最近秩法）：低位区 = 收益差 ≤ p20（股相对债
    贵）、高位区 = 收益差 ≥ p80（股相对债便宜）；阈值与两侧占比全部由响应
    数据生成，不写死任何历史日期或数值。
  - 回传当前历史分位、中位、极值区间、p5/p20/p80/p95，以及当前收益差的
    两个构成项（current_pe / current_yield / current_earnings_yield），供
    面板统计栏透明展示。

## 缓存

模块级进程内 TTL 缓存（``_CACHE``，默认 300s、上限 4 条），键为
``(窗口起点, 窗口终点)``；一次取数实测约 4~6s（akshare 乐咕 ~4s + 东财
12 页 ~1.3s），面板反复开关 / 切换互斥面板时不必重走网络。缓存读写为
整条赋值 / 整条读取。

对外入口（AppOrch re-export）：``call_equity_bond()``。
"""
import bisect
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

# 沪深300（中证官网 / 乐咕乐股统一代码与简称）
_INDEX_CODE = "000300"
_INDEX_NAME = "沪深300"
_LISTING_DATE = "2005-04-08"          # 沪深300 指数发布日 = 「上市以来」窗口起点
# 乐咕月度表列名：总市值加权滚动市盈率（PE-TTM）
_PE_TTM_COLUMN = "滚动市盈率"
# 上市日到首个月末 + 长假 / 数据落库延迟的覆盖缓冲（日历天）
_COVER_SLACK_DAYS = 60
# 月末在国债源缺值（休市 / 漏披露）时向前取最近有效交易日的最大回溯（日历天）
_ALIGN_MAX_GAP_DAYS = 7

# 债券端：中国 10 年期国债收益率（东方财富数据中心）
_YIELD_URL = "https://datacenter.eastmoney.com/api/data/get"
_YIELD_TYPE = "RPTA_WEB_TREASURYYIELD"
_YIELD_TOKEN = "894050c76af8597a853f5b408b759f5d"
_YIELD_10Y_FIELD = "EMM00166466"       # 中国国债收益率10年（单位 %）
_YIELD_PAGE_SIZE = 500                  # 与 akshare bond_zh_us_yield_em 同页大小
_YIELD_MAX_PAGES = 30                   # 19 页覆盖 1990 至今；30 页留足余量

# 参考线分位（全样本动态计算，最近秩法）
_LOW_Q = 0.20
_HIGH_Q = 0.80

_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/120.0 Safari/537.36"),
}
_TIMEOUT_SEC = 15.0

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


def _akshare_mod():
    try:
        import akshare as ak
    except Exception as exc:
        raise DataFetchError(f"股债收益差数据源依赖缺失（akshare）: {exc}") from exc
    return ak


def _requests_mod():
    try:
        import requests
    except Exception as exc:
        raise DataFetchError(f"股债收益差数据源依赖缺失（requests）: {exc}") from exc
    return requests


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


def _days_between(earlier_iso: str, later_iso: str) -> int:
    return (date.fromisoformat(later_iso) - date.fromisoformat(earlier_iso)).days


# ═══════════════════════════════════════════════════════════════════════
# 数据源 1：乐咕乐股指数市盈率（沪深300 月度 PE-TTM）
# ═══════════════════════════════════════════════════════════════════════

def _fetch_index_pe_monthly() -> dict:
    """乐咕乐股取沪深300月度滚动市盈率 → {YYYY-MM-DD: PE-TTM}。

    经 akshare ``stock_index_pe_lg(symbol="沪深300")``：返回月度表，
    使用「日期」与「滚动市盈率」（总市值加权 TTM）两列；日期非法 / PE 非正 /
    非有限的行跳过；整批为空或最早有效月晚于上市日 + ``_COVER_SLACK_DAYS``
    （上游截断）按失败处理。
    """
    ak = _akshare_mod()
    try:
        df = ak.stock_index_pe_lg(symbol=_INDEX_NAME)
    except DataFetchError:
        raise
    except Exception as exc:
        raise DataFetchError(f"乐咕乐股沪深300 PE(TTM) 请求失败: {exc}") from exc
    if df is None or len(df) == 0:
        raise DataFetchError("乐咕乐股沪深300 PE(TTM) 返回空表")
    raw_cols = getattr(df, "columns", None)
    cols = set() if raw_cols is None else set(raw_cols)
    if "日期" not in cols or _PE_TTM_COLUMN not in cols:
        raise DataFetchError(
            f"乐咕乐股沪深300 PE(TTM) 缺列（需 日期 / {_PE_TTM_COLUMN}）")
    pes = {}
    for row in df.to_dict("records"):
        if not isinstance(row, dict):
            continue
        day = _norm_day(row.get("日期"))
        pe = _as_positive(row.get(_PE_TTM_COLUMN))
        if day and pe is not None:
            pes[day] = pe
    if not pes:
        raise DataFetchError("乐咕乐股沪深300 PE(TTM) 无有效数据")
    earliest = min(pes)
    if earliest > _add_days(_LISTING_DATE, _COVER_SLACK_DAYS):
        raise DataFetchError(
            f"乐咕乐股沪深300 PE(TTM) 未覆盖上市起点 {_LISTING_DATE}"
            f"（最早 {earliest}）")
    return pes


# ═══════════════════════════════════════════════════════════════════════
# 数据源 2：东方财富中美国债收益率（中国 10 年期）
# ═══════════════════════════════════════════════════════════════════════

def _fetch_bond_yield_10y(start_iso: str, end_iso: str) -> dict:
    """东方财富国债收益率取中国 10 年期 → {YYYY-MM-DD: 收益率%}（仅窗口内）。

    接口按 SOLAR_DATE 倒序返回，每页 ``_YIELD_PAGE_SIZE`` 条；本函数按页
    从新到旧翻，某页最早日期 <= 窗口起点（或已到最后一页）即停。信封校验：
    ``result`` 必须是 dict 且 ``data`` 是列表（首页）；后续页 ``result`` 缺失
    按失败处理（网络 / 限流异常），不静默截断成更短窗口。
    """
    requests = _requests_mod()
    yields = {}
    for page in range(1, _YIELD_MAX_PAGES + 1):
        params = {
            "type": _YIELD_TYPE,
            "sty": "ALL",
            "st": "SOLAR_DATE",
            "sr": "-1",
            "token": _YIELD_TOKEN,
            "p": str(page),
            "ps": str(_YIELD_PAGE_SIZE),
            "pageNo": str(page),
            "pageNum": str(page),
        }
        try:
            resp = requests.get(_YIELD_URL, params=params, headers=_HEADERS,
                                timeout=_TIMEOUT_SEC)
            resp.raise_for_status()
            payload = resp.json()
        except DataFetchError:
            raise
        except Exception as exc:
            raise DataFetchError(
                f"东方财富国债收益率请求失败（第 {page} 页）: {exc}") from exc
        if not isinstance(payload, dict):
            raise DataFetchError("东方财富国债收益率返回结构异常")
        result = payload.get("result")
        if not isinstance(result, dict):
            raise DataFetchError(
                f"东方财富国债收益率缺 result（第 {page} 页）: "
                f"{payload.get('message') or payload.get('code')}")
        rows = result.get("data")
        if not isinstance(rows, list):
            raise DataFetchError(f"东方财富国债收益率缺 data 列表（第 {page} 页）")
        if not rows:
            break
        page_oldest = None
        for item in rows:
            if not isinstance(item, dict):
                continue
            day = _norm_day(item.get("SOLAR_DATE"))
            if not day:
                continue
            if page_oldest is None or day < page_oldest:
                page_oldest = day
            val = _as_finite(item.get(_YIELD_10Y_FIELD))
            if val is not None and start_iso <= day <= end_iso:
                yields[day] = val
        if page_oldest is None:
            raise DataFetchError(
                f"东方财富国债收益率第 {page} 页无有效日期")
        if page_oldest <= start_iso or len(rows) < _YIELD_PAGE_SIZE:
            break
    if not yields:
        raise DataFetchError("东方财富国债收益率无有效 10 年期数据")
    earliest = min(yields)
    if earliest > _add_days(start_iso, _COVER_SLACK_DAYS):
        raise DataFetchError(
            f"东方财富国债收益率未覆盖窗口起点 {start_iso}（最早 {earliest}）")
    return yields


# ═══════════════════════════════════════════════════════════════════════
# 对齐与统计
# ═══════════════════════════════════════════════════════════════════════

def _align_monthly(pe_map: dict, yield_map: dict) -> dict:
    """月末 PE 序列为主表，取同日国债收益率 → {day: (pe, yield)}。

    某月末在国债源缺值时向前取最近一个有效交易日（回溯 <= 7 个日历日），
    仍找不到则剔除该月；不补值、不插值。
    """
    ydays = sorted(yield_map)
    aligned = {}
    for day in sorted(pe_map):
        y = yield_map.get(day)
        if y is None:
            idx = bisect.bisect_right(ydays, day) - 1
            if idx < 0:
                continue
            prev = ydays[idx]
            if _days_between(prev, day) > _ALIGN_MAX_GAP_DAYS:
                continue
            y = yield_map[prev]
        aligned[day] = (pe_map[day], y)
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
    """股债收益差（沪深300 PE(TTM) 倒数 − 中国 10 年期国债收益率，上市以来月频）。

    - 窗口：沪深300 上市以来（2005-04-08 发布日起）；月频 = 月末最后交易日。
    - 返回 {dates(斜杠 %Y/%m/%d), erp(%，2 位小数), stats{current,
      current_date, percentile, median, p5, p20, p80, p95, min, min_date,
      max, max_date, below_low_pct, above_high_pct, current_pe,
      current_yield, current_earnings_yield, n}, thresholds{low, high},
      symbols{index, bond}, window{frequency, start, end}}。
    - 数据源异常 / 无共同有效日期 / 上游截断 → DataFetchError。
    """
    today = date.today()
    start_iso = _LISTING_DATE
    end_iso = today.isoformat()
    cache_key = (start_iso, end_iso)
    hit = _cache_get(cache_key)
    if hit is not None:
        log.debug(f"[api] /api/equity-bond/read 缓存命中: {start_iso}~{end_iso}")
        return hit
    t0 = time.time()
    log.debug(f"[api] /api/equity-bond/read 开始: index={_INDEX_CODE} "
              f"source=legu-monthly start={start_iso} end={end_iso}")
    pe_map = _fetch_index_pe_monthly()
    yield_map = _fetch_bond_yield_10y(start_iso, end_iso)
    aligned = _align_monthly(pe_map, yield_map)
    if not aligned:
        raise DataFetchError(
            f"沪深300 PE(TTM) 与 10 年期国债收益率无共同有效日期"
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
