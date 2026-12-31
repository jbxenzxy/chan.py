# -*- coding: utf-8 -*-
"""
App/AppETFShare.py —— ETF 份额功能域（基金流通份额日频曲线）
=========================================================================
点击顶栏「ETF份额」按钮后的操作：读取交易所每日披露的 ETF 基金份额，
按滚动窗口「近 N 年」（默认 5 年：终点 = date.today()，起点 = 今天往前推
N 年，对应面板标题栏「近5年ETF流通份额：300 / 500 / 1000 / 创业板 / 科创50」）
的日频序列绘制曲线。

支持的标的（五个宽基指数的 15 只 ETF，均为国资/汇金托底常买的一批；
分组与页签展示由前端 Frontend/app.js 的 ETF_SHARE_GROUPS 定义）：
  - 沪深300（4 只）：上交所 510300 华泰柏瑞 / 510330 华夏 / 510310 易方达，
    深交所 159919 嘉实
  - 中证500（3 只）：上交所 510500 南方 / 512500 华夏，深交所 159922 嘉实
  - 中证1000（4 只）：上交所 512100 南方 / 560010 广发，
    深交所 159845 华夏 / 159629 富国
  - 创业板（2 只）：深交所 159915 易方达 / 159952 广发
  - 科创50（2 只）：上交所 588000 华夏 / 588080 易方达

数据源（在线 + 本地日频缓存，无其它兜底）：
  - 上交所：akshare `fund_etf_scale_sse(date="YYYYMMDD")` —— 上交所每日披露的
    全市场 ETF 基金份额（`query.sse.com.cn` 的 COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L，
    列：基金代码 / 基金简称 / 统计日期 / 基金份额，单位「份」）。
    每次调用返回**一个统计日的全市场列表**，所以 510300/510330/510310 共用
    同一次请求：回补某一只时同一天的三只一起落缓存。
    单请求约 1.7s（akshare 每次新建连接），16 线程并发约 0.15s/日 ⇒ 首次全量
    回补约 2~3 分钟；非交易日 / 未披露当日返回空 → 记入 no_data（近 7 天按
    120s 冷却重查；T 日当天写入的条目即使超过 7 天也再重查一次，防「尚未
    披露」被永久封存，详见 `_needs_prefetch`）。
  - 深交所：深交所基金规模历史接口
    `https://www.szse.cn/api/report/ShowReport/data`（CATALOGID=scsj_fund_jjgm，
    jjlb=ETF，txtDm=基金代码，txtStart/txtEnd=日期区间，PAGENO=页码，列：
    日期 size_date / 基金代码 fund_code / 基金简称 security_short_name /
    基金规模 current_size，单位「万份」）。akshare 的 `fund_etf_scale_szse()`
    只给当日快照、没有历史，所以这里直接走该接口：
      · 单次查询日期跨度上限约 6 个月（实测 183 天可查、351 天返回空）⇒ 按
        `_SZ_WINDOW_DAYS` 天切窗回补，每窗按 metadata.pagecount 翻页（每页 20 条）；
      · 缓存记 covered 已覆盖区间，增量只补新露出的区间 + 近 `_SZ_REFRESH_DAYS`
        天的滚动刷新（防「当日披露晚一天」漏补）；
      · 响应先校验业务信封（metadata.recordcount / pagecount + data 列表）：
        限流 / 抖动时「合法 JSON 但缺业务字段」的空壳直接判通道异常（换通道 / 失败）；
      · 窗口 recordcount=0（空窗）只有在「纯周末窗口」或「整体早于该基金首个
        数据日（上市前区间）」时才记 covered，其余按失败重试 —— 防上游空响应
        被当成「该窗无数据」写进 covered 后留下永久数据洞。
  - 上交所非交易日 akshare 内部对空 result 取列会抛 KeyError（"are in the [columns]"），
    本模块把它归为「该日无披露」而不是数据源故障；其它异常（断网 / 超时 /
    接口变更）保留为失败，不写入 no_data / covered，冷却后重试。
  - 份额单位：接口为「份」（深交所「万份」），缓存与对外返回统一换算为「亿份」
    （落盘保留 4 位、对外 2 位）。1 亿份 = 100 百万份，前端纵轴按 Wind 口径以
    「百万份」标注。

锁：模块级 `_LOCK`（RLock）保护缓存字典、构建状态与 no_data / covered；
落盘走 `_SAVE_LOCK` + 临时文件 os.replace 原子替换（`App/*.json` 属运行时
缓存，不入库）。构建线程为 daemon（服务退出不被首次回补拖住）。
"""
import json
import math
import os
import queue
import threading
import time
from datetime import date, datetime, timedelta

from App.AppConfig import app_config
from App.AppErrors import BadRequestError, DataFetchError
from App.AppLog import get_logger

log = get_logger(__name__)


# ═══════════════════════════════════════════════════════════════════════
# 常量
# ═══════════════════════════════════════════════════════════════════════

_FUND_CODE = "510300"
# 展示名（SSOT）：面板红字只显示基金管理人（华泰柏瑞 / 华夏 / 易方达 / 嘉实 /
# 南方 / 广发 / 富国），指数分组与具体代码由标题栏单选和下方 ETF 页签区分。
# 交易所官方简称（如 300ETF / 中证500 / 1000基金 / 科创板50）口径不统一，这里
# 统一成管理人简称；登记过的代码一律以本表为准（覆盖缓存里可能残留的旧展示名）。
_FUND_NAMES = {
    # 沪深300（4 只）
    "510300": "华泰柏瑞",
    "510330": "华夏",
    "510310": "易方达",
    "159919": "嘉实",
    # 中证500（3 只）
    "510500": "南方",
    "512500": "华夏",
    "159922": "嘉实",
    # 中证1000（4 只）
    "512100": "南方",
    "560010": "广发",
    "159845": "华夏",
    "159629": "富国",
    # 创业板（2 只）
    "159915": "易方达",
    "159952": "广发",
    # 科创50（2 只）
    "588000": "华夏",
    "588080": "易方达",
}
_SSE_CODES = tuple(c for c in _FUND_NAMES if c.startswith("5"))
_DEFAULT_YEARS = 5
_MIN_YEARS = 1
_MAX_YEARS = 10
_CACHE_VERSION = 2
_FETCH_WORKERS = 16
_SAVE_EVERY = 25
# 最近 7 天内的「无披露」日（可能是尚未披露的当日 / 节假日）：最短重查间隔（秒）
_RECENT_DAYS = 7
_RECHECK_SEC = 120.0
# 出现过抓取失败后的重试冷却（秒）：避免断网时每次轮询都重打全量日期
_RETRY_COOLDOWN_SEC = 30.0
# 深交所历史规模接口：地址（HTTPS 主通道 + HTTP 降级通道）/ 单窗跨度（天）/
# 尾部刷新天数 / 刷新最短间隔（秒）。本机网络到 szse.cn:443 偶发在 TLS 重协商
# 阶段被对端断开（RemoteDisconnected，整站 HTTPS 都不可用），同域名 HTTP 仍正常，
# 故 _sz_request 先 HTTPS、连接/TLS 层失败再降级 HTTP（公开披露数据、无凭据）。
_SZ_URL = "https://www.szse.cn/api/report/ShowReport/data"
_SZ_URL_HTTP = "http://www.szse.cn/api/report/ShowReport/data"
_SZ_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/120.0 Safari/537.36"),
    "Referer": "https://www.szse.cn/market/fund/volume/etf/index.html",
}
_SZ_TIMEOUT = 15.0
_SZ_WINDOW_DAYS = 180
_SZ_REFRESH_DAYS = 14
_SZ_REFRESH_SEC = 300.0
_SZ_MAX_PAGES = 50
# 深交所分窗并发度：单窗 7 页 × ~2.5s ⇒ 串行 11 窗约 2.5 分钟，6 线程约 40s
_SZ_WORKERS = 6


# ═══════════════════════════════════════════════════════════════════════
# 模块状态（均由 _LOCK 保护）
# ═══════════════════════════════════════════════════════════════════════

# {"version": 2, "funds": {code: {
#     "name": str,
#     "series": {YYYY-MM-DD: 亿份},
#     "no_data": {YYYY-MM-DD: "YYYY-MM-DD HH:MM:SS"},   # 上交所无披露日
#     "covered": [[start, end], ...],                   # 深交所已覆盖区间
#     "last_refresh_ts": float,                         # 深交所尾部刷新时间戳
# }}}
_CACHE = None


def _new_state() -> dict:
    return {
        "building": False,
        "code": None,
        "done": 0,
        "total": 0,
        "last_error": None,
        "last_fail_ts": 0.0,
        "started_ts": 0.0,
    }


# 按交易所分状态：上交所是逐日并发池、深交所是分窗回补，互不阻塞
_STATE = {"sh": _new_state(), "sz": _new_state()}
_LOCK = threading.RLock()
_SAVE_LOCK = threading.Lock()


# ═══════════════════════════════════════════════════════════════════════
# 缓存读写
# ═══════════════════════════════════════════════════════════════════════

def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _cache_file() -> str:
    """日频份额缓存路径（SSOT = AppConfig.etf_share_cache_file）。"""
    return app_config.etf_share_cache_file


def _exchange_of(code: str):
    """代码 → 交易所（'sh' / 'sz'）；非沪深 ETF 代码返回 None。"""
    if len(code) == 6 and code.isdigit():
        if code.startswith("5"):
            return "sh"
        if code.startswith("1"):
            return "sz"
    return None


def _merge_covered(ranges) -> list:
    """合并覆盖区间 [[s, e], ...]（升序、相邻/重叠合并）。非法项直接丢弃。"""
    cleaned = []
    for it in ranges or []:
        if isinstance(it, (list, tuple)) and len(it) == 2:
            s, e = str(it[0])[:10], str(it[1])[:10]
            if len(s) == 10 and len(e) == 10 and s <= e:
                cleaned.append([s, e])
    cleaned.sort(key=lambda r: r[0])
    out = []
    for s, e in cleaned:
        if out:
            ps, pe = out[-1]
            nxt = (date.fromisoformat(pe) + timedelta(days=1)).isoformat()
            if s <= nxt:
                if e > pe:
                    out[-1][1] = e
                continue
        out.append([s, e])
    return out


def _load_disk_raw():
    path = _cache_file()
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        log.warning(f"[ETF份额] 缓存读取失败，将重建: {path} ({exc})")
        return None
    # version 1（单基金、无 covered）按迁移口径读入，不丢已回补的 510300 序列
    if (not isinstance(data, dict)
            or data.get("version") not in (1, _CACHE_VERSION)
            or not isinstance(data.get("funds"), dict)):
        log.info("[ETF份额] 缓存结构过期，将重建")
        return None
    return data


def _ensure_cache_locked() -> dict:
    """把磁盘缓存加载进内存（仅首次；此后以内存为准由构建线程增量更新）。"""
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    raw = _load_disk_raw()
    funds = {}
    if raw:
        for code, item in raw.get("funds", {}).items():
            if not isinstance(item, dict):
                continue
            code = str(code)
            series = {}
            for d, v in (item.get("series") or {}).items():
                if isinstance(v, (int, float)) and math.isfinite(v) and v > 0:
                    series[str(d)[:10]] = float(v)
            nd = {}
            raw_nd = item.get("no_data")
            if isinstance(raw_nd, dict):
                nd = {str(k)[:10]: str(v) for k, v in raw_nd.items()}
            elif isinstance(raw_nd, list):      # 兼容万一的旧形（纯日期列表）
                nd = {str(k)[:10]: "" for k in raw_nd}
            try:
                last_refresh = float(item.get("last_refresh_ts") or 0.0)
            except (TypeError, ValueError):
                last_refresh = 0.0
            funds[code] = {
                "name": str(item.get("name") or ""),
                "series": series,
                "no_data": nd,
                "covered": _merge_covered(item.get("covered")),
                "last_refresh_ts": last_refresh,
            }
    _CACHE = {"version": _CACHE_VERSION, "funds": funds}
    return _CACHE


def _fund_locked(code: str) -> dict:
    cache = _ensure_cache_locked()
    fund = cache["funds"].get(code)
    if fund is None:
        fund = {"name": _FUND_NAMES.get(code, ""), "series": {}, "no_data": {},
                "covered": [], "last_refresh_ts": 0.0}
        cache["funds"][code] = fund
    elif code in _FUND_NAMES:
        fund["name"] = _FUND_NAMES[code]     # 展示名以登记表为准（覆盖旧缓存名）
    elif not fund.get("name"):
        fund["name"] = _FUND_NAMES.get(code, "")
    return fund


def _snapshot_locked() -> dict:
    cache = _ensure_cache_locked()
    out_funds = {}
    for code, fund in cache["funds"].items():
        out_funds[code] = {
            "name": _FUND_NAMES.get(code) or fund.get("name") or "",
            "series": dict(fund["series"]),
            "no_data": dict(fund["no_data"]),
            "covered": [list(r) for r in (fund.get("covered") or [])],
            "last_refresh_ts": float(fund.get("last_refresh_ts") or 0.0),
        }
    return {"version": _CACHE_VERSION, "funds": out_funds}


def _save_disk(snapshot: dict) -> None:
    """原子落盘（临时文件 + os.replace）；失败只记 warning，不影响本次响应。"""
    path = _cache_file()
    with _SAVE_LOCK:
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False, sort_keys=True)
            os.replace(tmp, path)
        except OSError as exc:
            log.warning(f"[ETF份额] 缓存写入失败: {path} ({exc})")


# ═══════════════════════════════════════════════════════════════════════
# 通用小工具（两份数据源的响应解析共用）
# ═══════════════════════════════════════════════════════════════════════

def _as_int(raw):
    """宽松整数解析：转不出整数返回 None（用于校验上游 metadata 计数）。"""
    if isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        pass
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _norm_code(raw) -> str:
    """基金代码归一化为 6 位数字串。

    去空白、去 float 尾巴（"510300.0" → "510300"）、左补 6 位：交易所清单
    若把代码列读成 float（列里混入 NaN 时常见），直接 zfill 会得到
    "510300.0" 而整日命中失败 → 这里统一收口。非数字原样返回（带前导零补齐）。
    """
    s = str(raw if raw is not None else "").strip()
    if "." in s:
        s = s.split(".", 1)[0]
    return s.zfill(6)


# ═══════════════════════════════════════════════════════════════════════
# 数据源：上交所每日 ETF 份额（akshare fund_etf_scale_sse）
# ═══════════════════════════════════════════════════════════════════════

def _fetch_sse_day(ymd: str, codes):
    """拉上交所单个统计日的全市场 ETF 份额，抽出 codes 里的基金。

    返回 (ymd, {code: (shares_yi, fund_name)})：
      - 当日无披露（非交易日 / 尚未披露）或 codes 都未命中 → {}，由调用方记
        no_data；不视为失败。
      - 请求失败 / 依赖缺失 / 返回结构异常：抛 DataFetchError（不写入 no_data）。
    """
    try:
        import akshare as ak
    except Exception as exc:
        raise DataFetchError(f"ETF份额数据源依赖缺失（akshare）: {exc}") from exc
    # akshare fund_etf_scale_sse 的 date 参数是紧凑格式 YYYYMMDD（它内部按
    # date[:4]/[4:6]/[6:] 拼 "YYYY-MM-DD"）；传带连字符的 ISO 日期会被切成
    # 非法 STAT_DATE，接口返回空表 ⇒ 必须在这里转换。
    api_date = ymd.replace("-", "")
    try:
        df = ak.fund_etf_scale_sse(date=api_date)
    except KeyError as exc:
        # akshare 对空 result 建 DataFrame 后取列会抛 KeyError("None of [...] are in
        # the [columns]")：非交易日 / 当日尚未披露都是这条路径。
        if "are in the [columns]" in str(exc):
            return ymd, {}
        raise DataFetchError(f"上交所 ETF 份额返回异常 {ymd}: {exc}") from exc
    except DataFetchError:
        raise
    except Exception as exc:
        raise DataFetchError(f"上交所 ETF 份额请求失败 {ymd}: {exc}") from exc
    if df is None or len(df) == 0:
        return ymd, {}
    want = set(codes)
    vals = {}
    try:
        raw_codes = df["基金代码"].astype(str).str.strip()
        for idx in range(len(df)):
            row = df.iloc[idx]
            c = _norm_code(raw_codes.iloc[idx])
            if c not in want:
                continue
            try:
                fv = float(row["基金份额"])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(fv) or fv <= 0:
                continue
            name = _FUND_NAMES.get(c) or str(row.get("基金简称") or "")
            vals[c] = (round(fv / 1e8, 4), name)
    except Exception as exc:
        raise DataFetchError(f"上交所 ETF 份额返回结构异常 {ymd}: {exc}") from exc
    return ymd, vals


def _fetch_one(code: str, ymd: str):
    """单只基金、单个统计日的上交所份额（`_fetch_sse_day` 的单基金便捷封装）。

    返回 (ymd, shares_yi | None, fund_name)；无披露返回 (ymd, None, "")。
    """
    ymd, vals = _fetch_sse_day(ymd, (code,))
    if code not in vals:
        return ymd, None, ""
    v, name = vals[code]
    return ymd, v, name


# ═══════════════════════════════════════════════════════════════════════
# 数据源：深交所每日 ETF 份额（深交所「基金规模」历史接口）
# ═══════════════════════════════════════════════════════════════════════

def _sz_request(params: dict) -> dict:
    """单次请求深交所基金规模 JSON，返回第一张表（metadata/data）。

    HTTPS 与 HTTP 两个入口按序尝试：本机网络到 szse.cn:443 偶发在 TLS 重协商
    阶段被对端断开（requests 报 RemoteDisconnected），此时降级到同域名 HTTP
    入口（公开披露数据、无凭据，返回结构一致）。
    """
    try:
        import requests
    except Exception as exc:
        raise DataFetchError(f"深交所 ETF 份额数据源依赖缺失（requests）: {exc}") from exc
    errors = []
    for url in (_SZ_URL, _SZ_URL_HTTP):
        scheme = url.split("://", 1)[0]
        headers = dict(_SZ_HEADERS)
        headers["Referer"] = scheme + _SZ_HEADERS["Referer"][len("https"):]
        try:
            r = requests.get(url, params=params, headers=headers,
                             timeout=_SZ_TIMEOUT)
            r.raise_for_status()
            data = r.json()
        except Exception as exc:
            errors.append(f"{scheme} 通道 {type(exc).__name__}: {str(exc)[:120]}")
            continue
        if not (isinstance(data, list) and data and isinstance(data[0], dict)):
            errors.append(f"{scheme} 通道返回结构异常")
            continue
        table = data[0]
        meta = table.get("metadata")
        # 业务信封校验：真实响应必带 metadata（含 recordcount / pagecount 计数）
        # 与 data 列表。限流 / 抖动时「合法 JSON 但缺业务字段」的空壳若放过去，
        # 会被 _fetch_sz_window 读成「该窗无记录」进而写 covered 留下永久数据洞。
        if not (isinstance(meta, dict)
                and _as_int(meta.get("recordcount")) is not None
                and _as_int(meta.get("pagecount")) is not None
                and isinstance(table.get("data"), list)):
            errors.append(
                f"{scheme} 通道返回结构异常（缺业务字段 metadata.recordcount / data）")
            continue
        return table
    raise DataFetchError("深交所 ETF 份额请求失败（" + "；".join(errors) + "）")


def _fetch_sz_window(code: str, start_iso: str, end_iso: str):
    """拉深交所某只 ETF 在 [start_iso, end_iso] 的每日份额（万份 → 亿份）。

    返回 [(ymd, shares_yi, name), ...] 升序；仅当上游 recordcount=0（该窗确实
    没有任何披露记录）才返回 []；网络 / 返回结构异常 / 上游说 recordcount>0
    却解析不出本基金任何一行 → 抛 DataFetchError（调用方据此不更新 covered）。
    """
    seen = {}
    page = 0
    pages = 1
    total = None
    while page < pages and page < _SZ_MAX_PAGES:
        page += 1
        params = {
            "SHOWTYPE": "JSON",
            "CATALOGID": "scsj_fund_jjgm",
            "jjlb": "ETF",
            "txtDm": code,
            "txtStart": start_iso,
            "txtEnd": end_iso,
            "PAGENO": str(page),
        }
        table = _sz_request(params)
        md = table.get("metadata") or {}
        if total is None:
            total = _as_int(md.get("recordcount"))
        try:
            pages = max(1, int(md.get("pagecount") or 1))
        except (TypeError, ValueError):
            pages = 1
        rows = table.get("data") or []
        if not rows:
            break
        for row in rows:
            if not isinstance(row, dict):
                continue
            rc = _norm_code(row.get("fund_code"))
            if rc != code:
                continue
            ymd = str(row.get("size_date") or "")[:10]
            if len(ymd) != 10:
                continue
            raw = str(row.get("current_size") or "").replace(",", "").strip()
            try:
                fv = float(raw)
            except (TypeError, ValueError):
                continue
            # 接口单位「万份」；1 亿份 = 10000 万份
            if not math.isfinite(fv) or fv <= 0:
                continue
            name = _FUND_NAMES.get(code) or str(row.get("security_short_name") or "")
            seen[ymd] = (round(fv / 1e4, 4), name)
    if not seen and (total is None or total > 0):
        # 上游声明有记录（或计数缺失无法证明为空）却一行都没解析出来：
        # 按失败处理，不能让「空结果」被当成「该窗无数据」写进 covered
        raise DataFetchError(
            f"深交所 ETF 份额窗口 {start_iso}~{end_iso} 返回异常"
            f"（recordcount={total}，解析 0 行）")
    return [(d, seen[d][0], seen[d][1]) for d in sorted(seen)]


# ═══════════════════════════════════════════════════════════════════════
# 日期与缺失日判定
# ═══════════════════════════════════════════════════════════════════════

def _weekdays(start_iso: str, end_iso: str):
    """[start, end] 闭区间内全部工作日（周一~周五，不含法定假日判定）。"""
    d = date.fromisoformat(start_iso)
    e = date.fromisoformat(end_iso)
    out = []
    while d <= e:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _shift_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year - years)
    except ValueError:              # 2 月 29 日 → 2 月 28 日
        return d.replace(year=d.year - years, day=28)


def _needs_prefetch(ymd: str, no_data: dict, today_iso: str) -> bool:
    """该工作日是否需要（重新）请求（上交所口径）。

    - 从没查过 → 需要；
    - 查过且无披露（no_data）：
        · 近 7 天内的日期：可能只是尚未披露 / 节假日，超过 _RECHECK_SEC 再查一次
          （否则一旦被判 no_data 就永远补不进当日数据）；
        · 7 天以前：按无披露定论（节假日），不再请求 —— 例外见下条；
        · 「写入日期 == 该日期」（T 日当天就查空）的 no_data：交易所 23:00 才
          更新当日份额，T 日白天查到的「空」可能只是尚未披露，却被写成无披露；
          若之后超过 7 天才再打开面板，原逻辑会把它当节假日封存，留下永久缺口。
          故这类日期无论隔多久都再给一次重查机会（冷却同 _RECHECK_SEC）：
          重查后时间戳刷新为当天（日期 > ymd），若仍为空即按无披露定论，不会
          再次进入本分支 ⇒ 每条最多多 1 次请求，不扫历史节假日、无空转。
    """
    if ymd not in no_data:
        return True
    ts = no_data.get(ymd) or ""
    try:
        t = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return True
    recent_from = (date.fromisoformat(today_iso) - timedelta(days=_RECENT_DAYS)).isoformat()
    if ymd < recent_from and ts[:10] != ymd:
        return False
    return (datetime.now() - t).total_seconds() >= _RECHECK_SEC


def _uncovered_ranges(start_iso: str, end_iso: str, covered) -> list:
    """[start_iso, end_iso] 中不在 covered 里的区间（升序、闭区间）。"""
    cur = date.fromisoformat(start_iso)
    end = date.fromisoformat(end_iso)
    out = []
    for s, e in _merge_covered(covered):
        if e < start_iso or s > end_iso:
            continue
        s2 = max(s, start_iso)
        e2 = min(e, end_iso)
        if cur.isoformat() < s2:
            out.append([cur.isoformat(),
                        (date.fromisoformat(s2) - timedelta(days=1)).isoformat()])
        nxt = date.fromisoformat(e2) + timedelta(days=1)
        if nxt > cur:
            cur = nxt
    if cur <= end:
        out.append([cur.isoformat(), end.isoformat()])
    return out


def _chunk_range(start_iso: str, end_iso: str, max_days: int = _SZ_WINDOW_DAYS):
    """把闭区间切成跨度不超过 max_days 个自然日的小窗。"""
    cur = date.fromisoformat(start_iso)
    end = date.fromisoformat(end_iso)
    out = []
    while cur <= end:
        nxt = min(end, cur + timedelta(days=max_days - 1))
        out.append((cur.isoformat(), nxt.isoformat()))
        cur = nxt + timedelta(days=1)
    return out


def _merge_windows(windows):
    """合并重叠 / 相邻且合并后不超 _SZ_WINDOW_DAYS 的窗口；保留 is_refresh 或。"""
    items = sorted(windows, key=lambda w: w[0])
    out = []
    for ws, we, ir in items:
        if out:
            ps, pe, pir = out[-1]
            span = (date.fromisoformat(we) - date.fromisoformat(ps)).days + 1
            nxt = (date.fromisoformat(pe) + timedelta(days=1)).isoformat()
            if ws <= nxt and span <= _SZ_WINDOW_DAYS:
                if we > pe:
                    out[-1] = (ps, we, pir or ir)
                else:
                    out[-1] = (ps, pe, pir or ir)
                continue
        out.append((ws, we, ir))
    return out


def _sz_plan_windows(start_iso: str, end_iso: str, fund: dict, now: float):
    """深交所回补计划：未覆盖区间切窗 + 到期的尾部刷新窗口；返回 [(ws,we,is_refresh)]。"""
    todo = []
    for s, e in _uncovered_ranges(start_iso, end_iso, fund.get("covered") or []):
        for ws, we in _chunk_range(s, e):
            todo.append((ws, we, False))
    due = (now - float(fund.get("last_refresh_ts") or 0.0)) >= _SZ_REFRESH_SEC
    if due:
        rs = max(start_iso,
                 (date.fromisoformat(end_iso) - timedelta(days=_SZ_REFRESH_DAYS - 1)).isoformat())
        re_ = end_iso
        hit = False
        marked = []
        for ws, we, ir in todo:
            if ws <= rs and we >= re_:
                marked.append((ws, we, True))
                hit = True
            else:
                marked.append((ws, we, ir))
        todo = marked
        if not hit:
            todo.append((rs, re_, True))
    return _merge_windows(todo)


# ═══════════════════════════════════════════════════════════════════════
# 后台回补（daemon 线程；上交所线程池，深交所单线程分窗）
# ═══════════════════════════════════════════════════════════════════════

def _build_sse_worker(codes, todo_q: queue.Queue) -> None:
    """上交所：从队列逐日取数，一次请求回填 codes 里全部基金。"""
    st = _STATE["sh"]
    while True:
        try:
            ymd = todo_q.get_nowait()
        except queue.Empty:
            return
        failed = None
        vals = {}
        try:
            _, vals = _fetch_sse_day(ymd, codes)
        except Exception as exc:        # noqa: BLE001 —— 单日失败不拖垮整批
            failed = str(exc)
        now = _now_str()
        finished = False
        with _LOCK:
            if failed is None:
                for c in codes:
                    fund = _fund_locked(c)
                    if c in vals:
                        v, nm = vals[c]
                        if nm and not fund.get("name"):
                            fund["name"] = nm
                        fund["series"][ymd] = v
                        fund["no_data"].pop(ymd, None)
                    else:
                        fund["no_data"][ymd] = now
                # last_error 只在 _start_sse_build_locked 开新一轮时清空：
                # 并发回补里某个成功日不能把同轮别的失败原因抹掉
            else:
                st["last_error"] = failed
                st["last_fail_ts"] = time.time()
            st["done"] += 1
            remaining = st["total"] - st["done"]
            if remaining <= 0:
                st["building"] = False
                finished = True
            # 在 _LOCK 内落盘：保证写盘顺序与 done 顺序一致（否则先取快照的线程
            # 可能后抢到文件锁，把更旧的快照盖到最终快照上），同时让外部观察到
            # building=False 时缓存文件已是最新。
            if st["done"] % _SAVE_EVERY == 0 or remaining <= 0:
                _save_disk(_snapshot_locked())
            elapsed = time.time() - float(st.get("started_ts") or time.time())
            done_now = st["done"]
            total_now = st["total"]
            code_log = st.get("code")
            items = sum(len(_fund_locked(c)["series"]) for c in codes)
        if finished:
            log.info(f"[ETF份额] 上交所回补结束: code={code_log} 本次 "
                     f"{done_now}/{total_now} 日，覆盖 {len(codes)} 只基金，"
                     f"各基金累计最多 {items} 个交易日，耗时 {elapsed:.1f}s"
                     + (f"，末次错误: {failed}" if failed else ""))


def _start_sse_build_locked(code: str, missing) -> None:
    """启动上交所后台回补（调用方必须持 _LOCK 且确认当前无构建在跑）。"""
    st = _STATE["sh"]
    st["building"] = True
    st["code"] = code
    st["done"] = 0
    st["total"] = len(missing)
    st["last_error"] = None
    st["started_ts"] = time.time()
    # 一次请求能拿到全市场清单：把登记的上交所代码全带上，一次回补三只一起填
    codes = tuple(sorted(set(_SSE_CODES) | {code}))
    q = queue.Queue()
    for d in missing:
        q.put(d)
    n = max(1, min(_FETCH_WORKERS, len(missing)))
    for i in range(n):
        t = threading.Thread(target=_build_sse_worker, args=(codes, q),
                             name=f"etf-share-sh-{i}", daemon=True)
        t.start()


def _sz_empty_window_legit(fund: dict, ws: str, we: str) -> bool:
    """深交所某窗返回 0 条记录时，是否可判为「确实无数据」（可写 covered）。

    - 纯周末窗口（窗内没有工作日）→ 合法空；
    - 基金已有数据，且首个数据日在该窗之后 → 上市前区间，合法空；
    - 其余（窗内/之前已有该基金数据，或整只基金尚无任何数据）→ 不可信：
      上游限流 / 抖动给的空响应，按失败路径处理（不写 covered，冷却后重试），
      避免把空响应当成「该窗无数据」写进 covered 后留下永久数据洞。
    """
    if not _weekdays(ws, we):
        return True
    series = fund.get("series") or {}
    return bool(series) and min(series) > we


def _build_sz_worker(code: str, todo_q: queue.Queue) -> None:
    """深交所：从队列逐窗取数并写回缓存；每完成一窗落盘一次。"""
    st = _STATE["sz"]
    while True:
        try:
            ws, we, is_refresh = todo_q.get_nowait()
        except queue.Empty:
            return
        failed = None
        rows = []
        try:
            rows = _fetch_sz_window(code, ws, we)
        except Exception as exc:        # noqa: BLE001 —— 单窗失败不拖垮其余
            failed = str(exc)
        finished = False
        with _LOCK:
            fund = _fund_locked(code)
            if failed is None and not rows and not _sz_empty_window_legit(fund, ws, we):
                # 上游 recordcount=0 但该窗并不是上市前/纯周末：空响应不可信，
                # 按失败处理（不写 covered，冷却后重试）
                failed = (f"深交所 ETF 份额窗口 {ws}~{we} 返回 0 条记录"
                          f"（疑似上游空响应）")
            if failed is None:
                for ymd, val, nm in rows:
                    if nm and not fund.get("name"):
                        fund["name"] = nm
                    fund["series"][ymd] = val
                fund["covered"] = _merge_covered(
                    list(fund.get("covered") or []) + [[ws, we]])
                if is_refresh:
                    fund["last_refresh_ts"] = time.time()
                # 同上：last_error 不在单窗成功时清，避免并发成功抹掉失败窗原因
            else:
                st["last_error"] = failed
                st["last_fail_ts"] = time.time()
            st["done"] += 1
            remaining = st["total"] - st["done"]
            if remaining <= 0:
                st["building"] = False
                finished = True
            _save_disk(_snapshot_locked())
            elapsed = time.time() - float(st.get("started_ts") or time.time())
            done_now = st["done"]
            total_now = st["total"]
            items = len(fund["series"])
        if finished:
            log.info(f"[ETF份额] 深交所回补结束: code={code} 本次 "
                     f"{done_now}/{total_now} 窗，累计 {items} 个交易日，"
                     f"耗时 {elapsed:.1f}s"
                     + (f"，末次错误: {failed}" if failed else ""))


def _start_sz_build_locked(code: str, windows) -> None:
    """启动深交所后台回补（调用方必须持 _LOCK 且确认当前无构建在跑）。"""
    st = _STATE["sz"]
    st["building"] = True
    st["code"] = code
    st["done"] = 0
    st["total"] = len(windows)
    st["last_error"] = None
    st["started_ts"] = time.time()
    q = queue.Queue()
    for w in windows:
        q.put(w)
    n = max(1, min(_SZ_WORKERS, len(windows)))
    for i in range(n):
        t = threading.Thread(target=_build_sz_worker, args=(code, q),
                             name=f"etf-share-sz-{i}", daemon=True)
        t.start()


# ═══════════════════════════════════════════════════════════════════════
# 同步入口（REST 路由经 run_in_threadpool 调用）
# ═══════════════════════════════════════════════════════════════════════

def call_etf_share(code: str = _FUND_CODE, years: int = _DEFAULT_YEARS):
    """ETF 基金流通份额日频数据（最近 years 年，默认 5 年）。

    - 入参：code 默认 "510300"（上交所 5 开头 / 深交所 1 开头的 6 位 ETF 代码；
      面板预置五个宽基指数共 15 只，见模块头注释）；years 1~10。
    - 返回 {code, name, dates(斜杠 %Y/%m/%d), shares(亿份, 2 位小数),
      stats:{peak, peak_date, current, current_date, peak_ratio},
      building, progress:{done, total}, pending, last_error}；数据源失败抛
      DataFetchError，参数非法抛 BadRequestError。
    - 首次回补在后台进行：building=True 时返回已缓存部分与前端口径的进度；
      pending 为补齐失败 / 仍待重查的缺失工作日数（0 = 已齐全）；
      last_error 为最近一次失败的原因（None = 无失败，供状态行定位网络 / 上游）。
    """
    code = (code or _FUND_CODE).strip()
    if not (len(code) == 6 and code.isdigit()):
        raise BadRequestError(f"ETF 代码非法: {code!r}（应为 6 位数字）")
    ex = _exchange_of(code)
    if ex is None:
        raise BadRequestError(
            f"ETF份额仅支持上交所（5 开头）/深交所（1 开头）ETF: {code}")
    try:
        years = int(years)
    except (TypeError, ValueError):
        raise BadRequestError(f"years 非法: {years!r}")
    if years < _MIN_YEARS or years > _MAX_YEARS:
        raise BadRequestError(f"years 需在 {_MIN_YEARS}~{_MAX_YEARS} 之间: {years}")

    # 滚动窗口「近 N 年」：终点 = 今天，起点 = 今天往前推 N 年
    # （面板副标题「近5年ETF流通份额变动趋势」，起止日期随今天滚动）
    today = date.today()
    start_iso = _shift_years(today, years).isoformat()
    end_iso = today.isoformat()
    log.debug(f"[api] /api/etf-share/read 开始: code={code} years={years} "
              f"range={start_iso}~{end_iso}")
    t0 = time.time()

    with _LOCK:
        fund = _fund_locked(code)
        weekdays = _weekdays(start_iso, end_iso)
        st = _STATE[ex]
        now = time.time()
        can_start = (not st["building"]
                     and now - float(st["last_fail_ts"] or 0.0) >= _RETRY_COOLDOWN_SEC)
        if ex == "sh":
            missing = [d for d in weekdays
                       if d not in fund["series"]
                       and _needs_prefetch(d, fund["no_data"], end_iso)]
            if missing and can_start:
                log.info(f"[ETF份额] 启动上交所回补: code={code} 待补 {len(missing)} "
                         f"个工作日（{missing[0]} ~ {missing[-1]}）")
                _start_sse_build_locked(code, missing)
        else:
            windows = _sz_plan_windows(start_iso, end_iso, fund, now)
            if windows and can_start:
                log.info(f"[ETF份额] 启动深交所回补: code={code} 待补 "
                         f"{len(windows)} 窗（{windows[0][0]} ~ {windows[-1][1]}）")
                _start_sz_build_locked(code, windows)
        building = bool(st["building"])
        done = int(st["done"])
        total = int(st["total"])
        last_error = st["last_error"]
        series = dict(fund["series"])
        no_data = dict(fund["no_data"])
        name = fund.get("name") or _FUND_NAMES.get(code, "") or code
        if building:
            pending = 0
        elif ex == "sh":
            pending = sum(1 for d in weekdays
                          if d not in series and _needs_prefetch(d, no_data, end_iso))
        else:
            pending = sum(len(_weekdays(s, e)) for s, e in
                          _uncovered_ranges(start_iso, end_iso, fund.get("covered") or []))

    if not series and not building and last_error:
        raise DataFetchError(last_error)

    dates_iso = sorted(d for d in series if start_iso <= d <= end_iso)
    shares_yi = [series[d] for d in dates_iso]
    progress = {"done": done, "total": total}

    if not dates_iso:
        log.debug(f"[api] /api/etf-share/read 完成: 区间暂无数据 "
                  f"({start_iso}~{end_iso}) building={building} "
                  f"耗时 {time.time() - t0:.2f}s")
        return {
            "code": code,
            "name": name,
            "dates": [],
            "shares": [],
            "stats": {"peak": None, "peak_date": None,
                      "current": None, "current_date": None,
                      "peak_ratio": None},
            "building": building,
            "progress": progress,
            "pending": pending,
            "last_error": last_error,
        }

    peak_idx = max(range(len(shares_yi)), key=lambda i: shares_yi[i])
    peak = shares_yi[peak_idx]
    current = shares_yi[-1]
    peak_ratio = round(current / peak * 100.0, 2) if peak > 0 else None
    out_dates = [d.replace("-", "/") for d in dates_iso]
    result = {
        "code": code,
        "name": name,
        "dates": out_dates,
        "shares": [round(v, 2) for v in shares_yi],
        "stats": {
            "peak": round(peak, 2),
            "peak_date": out_dates[peak_idx],
            "current": round(current, 2),
            "current_date": out_dates[-1],
            "peak_ratio": peak_ratio,
        },
        "building": building,
        "progress": progress,
        "pending": pending,
        "last_error": last_error,
    }
    log.debug(f"[api] /api/etf-share/read 完成: {len(dates_iso)} 天 "
              f"building={building} 耗时 {time.time() - t0:.2f}s")
    return result
