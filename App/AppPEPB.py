# -*- coding: utf-8 -*-
"""
App/AppPEPB.py —— PE/PB Band 功能域（个股）
=========================================================================
点击页面右上角「PE/PB BAND」按钮后的操作：对**当前页面的 A 股个股标的**取
近 10 年日频估值序列 + 同日收盘价，反算隐含分母，画出 PE-Band / PB-Band。

数据源（在线，无本地兜底）：
  - 估值序列：eltdx 7615 F10（TQLEX，HTTP POST）`F10Client.stock_pepb_percentile`，
    底层 Entry ``HQServ.hq_nlp_gpsj``、ReqId ``200124``。
    参数 ``indicator`` 0=PE(TTM) / 1=PB(MRQ)，``window`` 1Y/3Y/5Y/10Y，
    ``period`` 0=日 / 1=周 / 2=月。每行 ``N001`` 交易日(YYYYMMDD)、
    ``N002`` 指标值；``t1`` 给区间统计 TotalNum / Min / Mid。
  - 价格：eltdx 7709 行情通道 `TdxClient.bars.get(period="day", adjust=None)`，
    **不复权**原始收盘价。

## 估值口径（对应 Wind「财务匹配规则」）
本模块用的是 **PE(TTM) / PB(MRQ)**，都**不是**「盈利预测」档 —— 但两者的分母
不属于同一类口径，不能一句话套两个指标：
  - PE 对应 Wind「财务匹配规则」下拉里的「**TTM**」档：分子是当日实际收盘价，
    分母是**已披露的滚动 12 个月**归母净利润（服务端字段名即 PE(TTM)，与
    `resources.read_stats().stat[..].pe_ttm` 同源同口径）；
  - PB 对应的是**最新报告期净资产（MRQ）**。Wind 那个下拉里并没有「MRQ」选项，
    所以**不要写成「PB = TTM」**：TTM 是流量（滚动 12 个月净利润），MRQ 是时点
    存量（最近一期净资产），两者不是同一件事，混写会让图注自相矛盾。
    同样不含任何 forecast。
  - 实证：接口返回的 ``Val`` 与 `read_stats` 的 ``pe_ttm`` 逐位同口径；同一交易日
    的「价 ÷ PE」得到**恒定**的隐含 EPS（如 600519 末三日均为 65.7243），
    说明分母是报告期实测值、不随股价或分析师预期漂移。
  ⇒ 若要与 Wind 的「盈利预测」档对齐，本模块**做不到**：eltdx 的盈利预测只到
    `F10Client.profit_forecast()`（评级/一致预期统计），没有「按预测 EPS 逐日
    重算的估值历史序列」，拼接会得到一条无法回溯的口径混合曲线。这一格必须
    另找数据源，不在本模块伪装。

## Band 计算口径
纵轴是价格，带线 = 倍数 × 隐含分母：
  1. 隐含分母 ``denom_t = close_t / value_t``（PE 反算 EPS，PB 反算 BPS）。
     因为 value 是「当日实际价 ÷ 当期已披露分母」算出来的，反算回去得到的就是
     **当天那套财报口径下的分母**，与价格同口径、可乘回价格轴。
  2. 倍数档位按 **Wind 的 PE-Band 画法**：``E = 区间最低``、``C = 区间中位数``、
     ``step = (C-E)/2``，五档 ``E / E+step / C / C+step / 2C-E`` 等距。
     顶线因此**不等于历史最高估值**，实际价格线可以冲出上轨（Wind 图里就有
     这种情形），但永远不会跌破下轨（下轨即历史最低估值）—— 这两点正是
     「A = 2C-E」区别于「A = max」的可观测特征。
     不取「极值等距（min~max 五等分，A=max）」的原因：个股估值右偏严重
     （600519 10Y 的中位数只落在 min~max 的 26.1% 处，601127 只有 6.1%），
     A=max 时 47%~81% 的样本挤在底下一档，中间三档几乎没有信息量。
  3. **不做平滑**：个股的隐含分母只在**报告期期末**切换（数据源口径，不是
     披露日；TTM 分母每季换一次，10Y 实测 41 段台阶），带线随之为台阶 ——
     这是真实口径，Wind 图上也一样。此前指数版做过「台阶转 6 周斜坡」，那是
     因为原取数是 13 个年频稀锚点（采样不足），与这里「日频估值 + 真实台阶」
     是两回事，不要混用。
  4. PE ≤ 0（亏损期）的交易日**剔除**：负 PE 无法定义价格轴上的带线，留着
     只会把 min 拉到负数、把整条带压扁。剔除点在返回里用 ``dropped`` 计数
     留痕，前端图注说明「亏损期不参与」。

## 复权口径（关键，别改）
价格必须用**不复权**收盘。``value`` 是「当时实际价 ÷ 当时已披露分母」，
若把价格换成前复权，除权日之前的价格被人为压低、之后不变，而分母不变 ⇒
每个除权点都会凭空多出一级台阶，隐含分母在除权日跳变、带线与价格错位。
这与指数不同：指数无分红除权，此前指数版用原始点位即可，不存在该问题。

## 缓存
模块级进程内 TTL 缓存（``_CACHE``，默认 300s、上限 8 条）：一次取数实测约
1.3~1.9s（估值 3 页 + 日线一次），而面板会被「PE/PB 切换」「关掉再开」「切回
同一只票」反复触发，不缓存会每次都阻塞一次网络往返。只存内存、**不落盘**，
键含 (market, code, kind, window)；容量满即淘汰最旧（面板只服务当前一只票，
8 条足够，且防止长期运行后无界增长）。

## 锁
本模块**无锁**。只读在线接口并算统计，不进 CChan 缠论引擎、不写共享状态；
``_CACHE`` 的读写在同一进程的 GIL 下以「整条赋值 / 整条读取」方式进行，
最坏情况是两次并发请求各拉一次数据，不会产生半条缓存。
"""
import math
import time

from App.AppErrors import DataFetchError
from App.AppLog import get_logger

log = get_logger(__name__)


# ═══════════════════════════════════════════════════════════════════════
# 常量
# ═══════════════════════════════════════════════════════════════════════

_F10_TIMEOUT_SEC = 15.0
_BARS_TIMEOUT_SEC = 8.0

# eltdx 仅服务 A 股个股（7709 的 Market 枚举只有 SZ/SH/BJ；港股 F10 另走 hk_*）
_ELTDX_MARKETS = ("sh", "sz", "bj")

# 指标 → eltdx indicator 参数；同时也是对外 kind 的白名单
_KIND_TO_INDICATOR = {"pe": "0", "pb": "1"}
_KIND_LABEL = {"pe": "PE(TTM)", "pb": "PB(MRQ)"}

# 窗口：用户定版默认 10Y（接口上限就是 10Y，更早的历史拿不到）
_WINDOW = "10Y"
_WINDOWS = ("1Y", "3Y", "5Y", "10Y")

# 单页 1000 是实测上限（2000 起服务端返回结构异常，eltdx 抛 IndexError）
_PAGE_SIZE = 1000
_MAX_PAGES = 12

# 带线条数（价格线之外）：5 档 = 最低 / 下中 / 中位 / 上中 / 顶（五档等距）
_BAND_COUNT = 5

_RETRIES = 1

# 进程内缓存
_CACHE_TTL_SEC = 300.0
_CACHE_MAX = 8
_CACHE = {}          # key -> (expire_ts, payload)


def _norm_date(raw) -> str:
    """服务端日期 YYYYMMDD → YYYY-MM-DD（内部统一连字符，对外转斜杠）。"""
    s = str(raw or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    return s[:10].replace("/", "-")


def _fetch_valuation_series(code6: str, indicator: str, window: str):
    """拉全单只股票的日频估值序列 → [(YYYY-MM-DD, 值), ...]（日期升序）。

    必须**翻页**：`stock_pepb_percentile` 单页最多 1000 行，10Y 日频实测
    2429 行，只取第 1 页会静默截成前 3 年 —— 这是本功能最容易踩的坑
    （服务端不会报错，只会少给）。``t1.TotalNum`` 是权威总数，据此判停。

    ⚠️ code6 必须是 **6 位纯数字**：本接口不接受 ``sh600519`` 这类带市场
    前缀的写法 —— 实测带前缀返回 ``TotalNum=0``（不是报错，是空结果），
    极易被误判成「该票没有估值历史」。市场校验由调用方先做。
    """
    from eltdx import F10Client

    client = F10Client(timeout=_F10_TIMEOUT_SEC)
    out = []
    total = None
    for page in range(1, _MAX_PAGES + 1):
        resp = client.stock_pepb_percentile(
            code6, indicator=indicator, window=window, period="0",
            page=page, page_size=_PAGE_SIZE,
        )
        tables = list(getattr(resp, "tables", ()) or ())
        rows = list(getattr(tables[0], "rows", ()) or ()) if tables else []
        if total is None and len(tables) > 1:
            stats_rows = list(getattr(tables[1], "rows", ()) or ())
            if stats_rows:
                try:
                    total = int(stats_rows[0].get("TotalNum") or 0)
                except (TypeError, ValueError):
                    total = None
        if not rows:
            break
        out.extend(rows)
        if total is not None and len(out) >= total:
            break

    series = []
    for row in out:
        if not isinstance(row, dict):
            continue
        date_iso = _norm_date(row.get("N001"))
        if len(date_iso) != 10:
            continue
        try:
            value = float(row.get("N002"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        series.append((date_iso, value))
    series.sort(key=lambda item: item[0])
    # 同日重复只留最后一条（分页边界可能重叠）
    dedup = {}
    for date_iso, value in series:
        dedup[date_iso] = value
    series = sorted(dedup.items())

    if total is not None and len(series) < total:
        # 只告警不抛：缺的那几天多半是服务端当日尚未写入（尾日），
        # 抛错会让整张图打不开，而少几天不影响band形态。
        log.warning("[PE/PB Band] %s 序列不完整：服务端 total=%d，实收 %d 行",
                    code6, total, len(series))
    if not series:
        raise DataFetchError(f"估值序列为空（{code6}，{window}）")
    return series


def _fetch_close_map(symbol: str):
    """拉日线收盘 → {YYYY-MM-DD: close}（**不复权**，见模块 docstring）。

    ``adjust`` 显式传 None：eltdx 默认就不复权，但写出来是为了防止日后
    有人「顺手加个 qfq」，那会让带线在每个除权点错位。
    """
    from eltdx import TdxClient

    with TdxClient(timeout=_BARS_TIMEOUT_SEC) as client:
        resp = client.bars.get(symbol, period="day", count=3000,
                               adjust=None, all_pages=True)
    bars = list(getattr(resp, "bars", ()) or ())
    close_map = {}
    for bar in bars:
        t = getattr(bar, "time", None)
        if t is None:
            continue
        date_iso = t.strftime("%Y-%m-%d")
        try:
            close_map[date_iso] = float(bar.close)
        except (TypeError, ValueError):
            continue
    if not close_map:
        raise DataFetchError(f"日线收盘为空（{symbol}）")
    return close_map


def _band_mults(values):
    """窗口估值 → 5 档倍数（Wind PE-Band 口径：E=区间最低、C=区间中位数、五档等距）。

    ``E = min(values)``、``C = median(values)``、``step = (C-E)/2``，
    五档为 ``E / E+step / C / C+step / 2C-E``。
    顶线 ``2C-E`` 不等于历史最高估值 —— 这是 Wind 图「价格线可以冲出上轨、
    但不会跌破下轨」的成因，也是与「min~max 五等分」唯一的实质差别。

    中线取**中位数**而非均值：个股估值右偏（长尾），均值被少数极值拉高会让
    中线偏高；中位数才是「一半时间比它便宜」的分界，与图注的水位口径一致。
    """
    if not values:
        raise DataFetchError("估值序列为空，无法分档")
    value_min = min(values)
    value_max = max(values)
    if not (math.isfinite(value_min) and math.isfinite(value_max)):
        raise DataFetchError("估值区间非法")
    if value_max <= value_min:
        # 常数序列（极端：全程同一估值）：五档合并为一档，避免除零
        return [round(value_min, 4)] * _BAND_COUNT
    ordered = sorted(values)
    n = len(ordered)
    center = ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2.0
    step = (center - value_min) / 2.0
    return [round(value_min + i * step, 4) for i in range(_BAND_COUNT)]


def _build_payload(market: str, code: str, kind: str, window: str):
    """取数 + 对齐 + 反算隐含分母 + 算统计，返回可直接下发的 dict。"""
    indicator = _KIND_TO_INDICATOR[kind]
    label = _KIND_LABEL[kind]
    symbol = market + code

    raw_series = _fetch_valuation_series(code, indicator, window)
    close_map = _fetch_close_map(symbol)

    dates, closes, values, denoms = [], [], [], []
    dropped = 0
    for date_iso, value in raw_series:
        close = close_map.get(date_iso)
        if close is None or not math.isfinite(close) or close <= 0:
            dropped += 1
            continue
        # 估值 ≤ 0：亏损期 PE 无意义（PB 极少为负，同样剔除）
        if not math.isfinite(value) or value <= 0:
            dropped += 1
            continue
        dates.append(date_iso)
        closes.append(round(close, 2))
        values.append(round(value, 4))
        denoms.append(round(close / value, 6))

    if not dates:
        raise DataFetchError(
            f"{symbol} 在 {window} 窗口内没有可用的 {label} 序列"
            f"（剔除 {dropped} 个无价/非正值交易日）")

    value_min = min(values)
    value_max = max(values)
    mults = _band_mults(values)

    ordered = sorted(values)
    n = len(ordered)
    median = ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2.0
    current_value = values[-1]
    span = value_max - value_min

    result = {
        "symbol": symbol,
        "market": market,
        "code": code,
        "kind": kind,
        "indicator": label,
        "window": window,
        "frequency": "daily",
        # 全站 K 线日期契约是斜杠格式，横轴直接对齐
        "dates": [d.replace("-", "/") for d in dates],
        "close": closes,
        "value": values,
        # 隐含分母（PE→EPS(TTM)，PB→BPS(MRQ)）；带线 = mults × denom
        "denom": denoms,
        "mults": mults,
        "stats": {
            "current_value": round(current_value, 4),
            "current_close": closes[-1],
            "current_denom": denoms[-1],
            "min": round(value_min, 4),
            "max": round(value_max, 4),
            "median": round(median, 4),
            "mean": round(math.fsum(values) / n, 4),
            # 当前估值在历史区间的水位（0%=最便宜，100%=最贵）
            "pct": round((current_value - value_min) / span * 100.0, 2) if span > 0 else None,
            "days": n,
            "start_date": dates[0].replace("-", "/"),
            "end_date": dates[-1].replace("-", "/"),
            "dropped": dropped,
        },
    }
    return result


def _cache_get(key):
    hit = _CACHE.get(key)
    if not hit:
        return None
    expire_ts, payload = hit
    if expire_ts < time.time():
        _CACHE.pop(key, None)
        return None
    return payload


def _cache_put(key, payload):
    now = time.time()
    _CACHE[key] = (now + _CACHE_TTL_SEC, payload)
    if len(_CACHE) > _CACHE_MAX:
        # 淘汰最旧（按过期时刻）：面板只服务当前一只票，无需精细 LRU
        for stale_key in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:len(_CACHE) - _CACHE_MAX]:
            _CACHE.pop(stale_key, None)


def clear_cache():
    """清空进程内缓存（测试 / 手动排障用）。"""
    _CACHE.clear()


def call_pepb(market: str, code: str, kind: str = "pe", window: str = _WINDOW):
    """PE/PB Band 数据（同步入口，REST 路由经 run_in_threadpool 调用）。

    - market/code 来自页面标的（``meta.market`` / ``meta.symbol``），**指数一律拒绝**：
      页面级判定 SSOT 是 `App.AppUtils.is_index`，这里第二次校验，防止前端灰化
      失效时把指数送进来 —— eltdx 的估值序列接口对指数返回空（``TotalNum=0``），
      不拦住会得到一个「取数失败」的误导性报错。
    - kind: 'pe' / 'pb'
    - window: 1Y / 3Y / 5Y / 10Y（默认 10Y，接口上限）
    - 返回见 `_build_payload`；取数失败抛 DataFetchError
    """
    from App.AppUtils import is_index

    market = (market or "").lower().strip()
    code = (code or "").strip()
    kind = (kind or "pe").lower().strip()
    window = (window or _WINDOW).upper().strip()

    if kind not in _KIND_TO_INDICATOR:
        raise DataFetchError(f"未知指标类型: {kind}（仅支持 pe / pb）")
    if window not in _WINDOWS:
        raise DataFetchError(f"未知窗口: {window}（仅支持 {'/'.join(_WINDOWS)}）")
    # 市场先于代码长度判：hk 是 5 位字母/数字代码，先判长度会得到
    # 「代码格式非法」这种与真实原因（不支持港股）不符的报错。
    if market not in _ELTDX_MARKETS:
        raise DataFetchError(
            f"暂不支持 {market.upper() or '未知'} 市场（仅 A 股个股：沪深京）")
    if len(code) != 6 or not code.isdigit():
        raise DataFetchError(f"代码格式非法: {code}（需要 6 位数字）")
    if is_index(market, code):
        raise DataFetchError(
            "指数不支持 PE/PB Band：数据源没有「指数层面的 PE/PB 日频历史序列」，"
            "仅提供当日估值快照（PE-TTM/PB-MRQ），画不出历史通道")

    key = (market, code, kind, window)
    cached = _cache_get(key)
    if cached is not None:
        log.debug("[PE/PB Band] 缓存命中 %s", key)
        return cached

    t0 = time.time()
    payload = _build_payload(market, code, kind, window)
    _cache_put(key, payload)
    log.info("[PE/PB Band] %s%s %s %s：%d 点（%s ~ %s），剔除 %d，耗时 %.2fs",
             market, code, _KIND_LABEL[kind], window,
             payload["stats"]["days"], payload["stats"]["start_date"],
             payload["stats"]["end_date"], payload["stats"]["dropped"],
             time.time() - t0)
    return payload
