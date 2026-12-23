# -*- coding: utf-8 -*-
"""
App/AppGrowthValue.py —— 成长/价值 比值功能域（创业板指 / 科创50 ÷ 中证红利）
=========================================================================
点击顶栏「成长/价值」按钮后的操作：读取成长端指数（创业板指 399006 或
科创50 000688）与中证红利（000922）的日收盘点位，按共同交易日绘制
「成长端 ÷ 中证红利」日收盘比值曲线。面板标题栏提供两个成长端单选
（创业板指 / 科创50），默认创业板指；两者样本起点固定为各自发布日，
全历史样本不随视口变化：
  - 创业板指 399006：2010-06-01 起（创业板指发布日），全历史约 4022 日；
  - 科创50 000688：2020-07-23 起（科创50 发布日），全历史约 1557 日。
统计与参考线口径：
  - 创业板指口径沿用 2026-12-23 复核结论：固定参考线 0.3 / 0.7（约全样本
    p5 / p99），不是机械买卖信号（0.3 在 2010~2012 年多次提前触发，曾一路
    跌到 0.2525；2014-02 比值已达 0.69 后创业板仍继续上行；0.7 仅出现于
    2021、2026 两轮）。
  - 科创50 口径没有 0.3 / 0.7 这类外部约定阈值，改用其全样本自身的
    p5 / p99 作为极端参考线（最近秩法，随全样本动态计算）。0.3 对科创50
    口径约处 88% 分位、0.7 历史从未出现（最高 0.4396），直接沿用会失真。
  - 两个口径都回传当前历史分位、区间中位、极值区间、阈值两侧交易日占比与
    阈值首次触及日（low_first_date / high_first_date），前端口径注全部由
    响应数据生成（「极端强弱参考，非机械信号」+ 触及后仍继续创极值的实证），
    不写死任何历史日期或数值。

数据源（每个指数各一条官方 / 行情主站日线，单源无兜底）：
  - 创业板指（sz399006）：新浪财经日线接口
    ``money.finance.sina.com.cn/quotes_service/api/json_v2.php/
      CN_MarketData.getKLineData?symbol=sz399006&scale=240&ma=no&datalen=...``
    返回 JSON 数组 [{day, open, high, low, close, volume}, ...]，升序，单次
    覆盖全部历史（4022 根）；``datalen`` 取 8000 留出余量。
  - 科创50（000688）、中证红利（000922）：中证指数公司官网行情接口
    ``www.csindex.com.cn/csindex-home/perf/index-perf?indexCode=...&
      startDate=YYYYMMDD&endDate=YYYYMMDD``
    返回 {code, data:[{tradeDate, close, ...}, ...]}，按交易日升序（中证官方
    口径）；按各自起点过滤（中证红利在 2010-06-01 之前已有行情）。
  - 两序列取共同交易日（交集）求比值；任一侧缺某日即剔除，不补值、不前值
    填充（避免把停牌 / 漏披露日算成 0 涨跌）。
  - 响应结构异常 / code 非 200 / 空数据 / 请求异常：抛 DataFetchError；
    非法 target 参数：抛 BadRequestError。

无状态：不落盘、不加锁。每次调用只做两次只读 HTTP 请求并现算统计。

对外入口（AppOrch re-export）：``call_growth_value(target="cyb"|"kc50")``。
"""
import math
import statistics
import time
from datetime import date

from App.AppErrors import BadRequestError, DataFetchError
from App.AppLog import get_logger

log = get_logger(__name__)


# ═══════════════════════════════════════════════════════════════════════
# 常量
# ═══════════════════════════════════════════════════════════════════════

# 成长端口径 1：创业板指（399006），新浪指数日线（深证系列指数 399xxx）
_START_DATE = "2010-06-01"            # = 创业板指发布日，全历史比值口径
_GROWTH_SYMBOL = "sz399006"
_GROWTH_CODE = "399006"
_GROWTH_NAME = "创业板指"
_SINA_URL = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
             "CN_MarketData.getKLineData")
_SINA_DATALEN = 8000

# 成长端口径 2：科创50（000688），中证指数公司官网行情（中证系列 000xxx）
_KC50_START_DATE = "2020-07-23"       # = 科创50 发布日
_KC50_CODE = "000688"
_KC50_NAME = "科创50"

# 价值端：中证指数公司官网指数行情（中证红利 000922）
_VALUE_INDEX_CODE = "000922"
_VALUE_NAME = "中证红利"
_CSINDEX_URL = "https://www.csindex.com.cn/csindex-home/perf/index-perf"

# 创业板指口径固定参考线（2026-12-23 复核结论，SSOT）：约 p5 / p99
_LOW_THRESHOLD = 0.3
_HIGH_THRESHOLD = 0.7
# 科创50 口径无外部约定阈值：用全样本自身分位（与创业板指同构：低位 p5 / 高位 p99）
_KQ_LOW = 0.05
_KQ_HIGH = 0.99

_DEFAULT_TARGET = "cyb"
_TARGETS = {
    "cyb": {
        "key": "cyb",
        "label": _GROWTH_NAME,
        "code": _GROWTH_CODE,
        "start": _START_DATE,
        # 固定阈值 (low, high)；None 表示按全样本分位动态计算
        "thresholds": (_LOW_THRESHOLD, _HIGH_THRESHOLD),
    },
    "kc50": {
        "key": "kc50",
        "label": _KC50_NAME,
        "code": _KC50_CODE,
        "start": _KC50_START_DATE,
        "thresholds": None,
    },
}

_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/120.0 Safari/537.36"),
}
_TIMEOUT_SEC = 15.0


def _requests_mod():
    try:
        import requests
    except Exception as exc:
        raise DataFetchError(f"成长/价值比值数据源依赖缺失（requests）: {exc}") from exc
    return requests


def _norm_day(raw) -> str:
    """把 8 位 YYYYMMDD 或 YYYY-MM-DD 归一为 YYYY-MM-DD；非法返回空串。"""
    s = str(raw or "").strip()[:10]
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    if (len(s) == 10 and s[4] == "-" and s[7] == "-"
            and s.replace("-", "").isdigit()):
        return s
    return ""


def _as_close(raw):
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v <= 0:
        return None
    return v


def _resolve_target(target) -> tuple:
    """把外部 target 参数归一为已登记口径；非法值抛 BadRequestError。"""
    key = str(target or _DEFAULT_TARGET).strip().lower()
    prof = _TARGETS.get(key)
    if prof is None:
        allowed = " / ".join(sorted(_TARGETS))
        raise BadRequestError(
            f"不支持的成长/价值口径: {target!r}（可选 {allowed}）")
    return key, prof


# ═══════════════════════════════════════════════════════════════════════
# 数据源 1：新浪财经指数日线（创业板指 399006）
# ═══════════════════════════════════════════════════════════════════════

def _fetch_growth_closes(start_iso: str = _START_DATE) -> dict:
    """新浪日线取创业板指收盘 → {YYYY-MM-DD: close}（仅保留 >= start_iso）。

    返回体须为 JSON 数组；单条 {day, close} 非法跳过。整批为空或最早日期
    晚于 start_iso（上游截断，说明 datalen 不够或历史被改写）都按失败处理。
    """
    requests = _requests_mod()
    params = {"symbol": _GROWTH_SYMBOL, "scale": "240", "ma": "no",
              "datalen": str(_SINA_DATALEN)}
    headers = dict(_HEADERS)
    headers["Referer"] = "https://finance.sina.com.cn/"
    try:
        resp = requests.get(_SINA_URL, params=params, headers=headers,
                            timeout=_TIMEOUT_SEC)
        resp.raise_for_status()
        payload = resp.json()
    except DataFetchError:
        raise
    except Exception as exc:
        raise DataFetchError(f"新浪指数日线请求失败 {_GROWTH_SYMBOL}: {exc}") from exc
    if not isinstance(payload, list):
        raise DataFetchError(f"新浪指数日线返回结构异常 {_GROWTH_SYMBOL}")
    closes = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        day = _norm_day(item.get("day"))
        close = _as_close(item.get("close"))
        if day and close is not None:
            closes[day] = close
    if not closes:
        raise DataFetchError(f"新浪指数日线无有效数据 {_GROWTH_SYMBOL}")
    earliest = min(closes)
    if earliest > start_iso:
        raise DataFetchError(
            f"新浪指数日线 {_GROWTH_SYMBOL} 未覆盖起点 {start_iso}"
            f"（最早 {earliest}）")
    return {d: v for d, v in closes.items() if d >= start_iso}


# ═══════════════════════════════════════════════════════════════════════
# 数据源 2：中证指数公司官网行情（中证红利 000922 / 科创50 000688）
# ═══════════════════════════════════════════════════════════════════════

def _fetch_csindex_closes(index_code: str, start_iso: str) -> dict:
    """中证官网行情取指数收盘 → {YYYY-MM-DD: close}（仅保留 >= start_iso）。

    业务信封校验：HTTP 200 之外还必须 ``code == "200"`` 且 ``data`` 为列表；
    单条 {tradeDate, close} 非法跳过；整批为空按失败处理。
    """
    requests = _requests_mod()
    params = {
        "indexCode": index_code,
        "startDate": start_iso.replace("-", ""),
        "endDate": date.today().strftime("%Y%m%d"),
    }
    headers = dict(_HEADERS)
    headers["Referer"] = "https://www.csindex.com.cn/"
    try:
        resp = requests.get(_CSINDEX_URL, params=params, headers=headers,
                            timeout=_TIMEOUT_SEC)
        resp.raise_for_status()
        payload = resp.json()
    except DataFetchError:
        raise
    except Exception as exc:
        raise DataFetchError(f"中证指数行情请求失败 {index_code}: {exc}") from exc
    if not isinstance(payload, dict):
        raise DataFetchError(f"中证指数行情返回结构异常 {index_code}")
    if str(payload.get("code")) != "200":
        raise DataFetchError(
            f"中证指数行情返回错误 {index_code}: "
            f"{payload.get('msg') or payload.get('code')}")
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise DataFetchError(f"中证指数行情缺 data 列表 {index_code}")
    closes = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        day = _norm_day(item.get("tradeDate"))
        close = _as_close(item.get("close"))
        if day and close is not None:
            closes[day] = close
    if not closes:
        raise DataFetchError(f"中证指数行情无有效数据 {index_code}")
    return {d: v for d, v in closes.items() if d >= start_iso}


def _fetch_value_closes(start_iso: str = _START_DATE) -> dict:
    """中证官网行情取中证红利收盘（AppGrowthValue 价值端单一来源）。"""
    return _fetch_csindex_closes(_VALUE_INDEX_CODE, start_iso)


def _fetch_kc50_closes(start_iso: str = _KC50_START_DATE) -> dict:
    """中证官网行情取科创50收盘（成长端口径 2 单一来源）。"""
    return _fetch_csindex_closes(_KC50_CODE, start_iso)


# ═══════════════════════════════════════════════════════════════════════
# 统计
# ═══════════════════════════════════════════════════════════════════════

def _percentile(sorted_vals: list, p: float):
    """有序序列的最近秩分位（与复核脚本同口径：s[min(n-1, int(p*n))]）。"""
    if not sorted_vals:
        return None
    idx = min(len(sorted_vals) - 1, max(0, int(p * len(sorted_vals))))
    return sorted_vals[idx]


def _build_result(dates: list, ratios: list, target: str = _DEFAULT_TARGET) -> dict:
    """由对齐后的日期与比值序列组装接口返回体（斜杠日期契约同全站）。

    target 决定标的标签 / 成分代码与参考线口径：
      - cyb：固定 0.3 / 0.7；
      - kc50：用本样本 p5 / p99 动态作为极端参考线（4 位小数，与比值同精度，
        阈值两侧占比按该输出阈值统计，文案与数字自洽）。
    """
    prof = _TARGETS[target]
    n = len(dates)
    sorted_r = sorted(ratios)
    current = ratios[-1]
    min_idx = min(range(n), key=lambda i: ratios[i])
    max_idx = max(range(n), key=lambda i: ratios[i])
    percentile = round(sum(1 for r in ratios if r <= current) / n * 100.0, 1)
    if prof["thresholds"] is not None:
        low_th, high_th = prof["thresholds"]
    else:
        low_th = round(_percentile(sorted_r, _KQ_LOW), 4)
        high_th = round(_percentile(sorted_r, _KQ_HIGH), 4)
    below_low_pct = round(
        sum(1 for r in ratios if r <= low_th) / n * 100.0, 1)
    above_high_pct = round(
        sum(1 for r in ratios if r >= high_th) / n * 100.0, 1)
    # 阈值首次触及日（用于前端口径注由数据生成叙事，不写死历史日期/数值）
    low_first_idx = next((i for i, r in enumerate(ratios) if r <= low_th), None)
    high_first_idx = next((i for i, r in enumerate(ratios) if r >= high_th), None)
    out_dates = [d.replace("-", "/") for d in dates]
    return {
        "target": target,
        "dates": out_dates,
        "ratio": [round(r, 4) for r in ratios],
        "stats": {
            "current": round(current, 4),
            "current_date": out_dates[-1],
            "percentile": percentile,
            "median": round(statistics.median(sorted_r), 4),
            "p5": round(_percentile(sorted_r, 0.05), 4),
            "p95": round(_percentile(sorted_r, 0.95), 4),
            "p99": round(_percentile(sorted_r, 0.99), 4),
            "min": round(ratios[min_idx], 4),
            "min_date": out_dates[min_idx],
            "max": round(ratios[max_idx], 4),
            "max_date": out_dates[max_idx],
            "below_low_pct": below_low_pct,
            "above_high_pct": above_high_pct,
            "low_first_date": (out_dates[low_first_idx]
                               if low_first_idx is not None else None),
            "high_first_date": (out_dates[high_first_idx]
                                if high_first_idx is not None else None),
            "n": n,
        },
        "thresholds": {"low": low_th, "high": high_th},
        "symbols": {
            "growth": {"code": prof["code"], "name": prof["label"]},
            "value": {"code": _VALUE_INDEX_CODE, "name": _VALUE_NAME},
        },
    }


# ═══════════════════════════════════════════════════════════════════════
# 同步入口（REST 路由经 run_in_threadpool 调用）
# ═══════════════════════════════════════════════════════════════════════

def call_growth_value(target: str = _DEFAULT_TARGET):
    """成长/价值 日收盘比值（成长端支持 cyb 创业板指 / kc50 科创50）。

    - target="cyb"（默认）：创业板指 399006 ÷ 中证红利，2010-06-01 起，
      参考线固定 0.3 / 0.7（约 p5 / p99）。
    - target="kc50"：科创50 000688 ÷ 中证红利，2020-07-23 起，参考线取
      该口径全样本 p5 / p99（动态）。
    - 返回 {target, dates(斜杠 %Y/%m/%d), ratio(4 位小数), stats{current,
      current_date, percentile, median, p5, p95, p99, min, min_date, max,
      max_date, below_low_pct, above_high_pct, low_first_date,
      high_first_date, n}, thresholds{low, high}, symbols{growth, value}}。
    - low_first_date / high_first_date = 序列中首个 ≤low / ≥high 的交易日
      （无则为 None），供前端口径注由数据生成叙事，不写死历史日期/数值。
    - 非法 target → BadRequestError；数据源异常 / 无共同交易日 → DataFetchError。
    """
    key, prof = _resolve_target(target)
    start = prof["start"]
    t0 = time.time()
    log.debug(f"[api] /api/growth-value/read 开始: target={key} "
              f"growth={prof['code']} value={_VALUE_INDEX_CODE} start={start}")
    if key == "kc50":
        growth = _fetch_kc50_closes(start)
    else:
        growth = _fetch_growth_closes(start)
    value = _fetch_value_closes(start)
    dates = sorted(set(growth) & set(value))
    if not dates:
        raise DataFetchError(
            f"{prof['label']}与中证红利无共同交易日（起点 {start}）")
    ratios = [growth[d] / value[d] for d in dates]
    result = _build_result(dates, ratios, key)
    log.debug(f"[api] /api/growth-value/read 完成: target={key} {len(dates)} 天 "
              f"当前 {result['stats']['current']} "
              f"分位 {result['stats']['percentile']}% "
              f"耗时 {time.time() - t0:.2f}s")
    return result
