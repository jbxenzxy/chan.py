# -*- coding: utf-8 -*-
"""
App/AppETFShare.py —— ETF 份额功能域（基金流通份额日频曲线）
=========================================================================
点击顶栏「ETF份额」按钮后的操作：读取交易所每日披露的 ETF 基金份额，
按滚动窗口「近 N 年」（默认 5 年：终点 = date.today()，起点 = 今天往前推
N 年，对应面板副标题「近5年ETF流通份额变动趋势」）的日频序列绘制曲线。

数据源（在线 + 本地日频缓存，无其它兜底）：
  - akshare `fund_etf_scale_sse(date="YYYYMMDD")`：上交所每日披露的 ETF
    基金份额（`query.sse.com.cn` 的 COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L，
    列：基金代码 / 基金简称 / 统计日期 / 基金份额，单位「份」）。
  - 每次调用只返回**一个统计日**的全市场 ETF 份额；要复刻五年日频只能按
    交易日逐日查询（约 1200+ 个工作日）。实测单请求约 1.7s（akshare 每次
    新建连接），16 线程并发实测约 0.15s/日 ⇒ 首次全量回补约 2~3 分钟。
  - 故本模块落 {app_data_dir}/etf_share_cache.json 日频缓存：
      首次打开按「工作日」全量回补（非交易日 / 未披露当日返回空 → 记入
      no_data，不再重复请求）；之后每次只补最近若干工作日以及缺失日。
      首次回补在后台守护线程里跑，call_etf_share 立即返回已缓存部分并带
      building / progress / pending，前端轮询直至补齐。
  - 非交易日 akshare 内部对空 result 取列会抛 KeyError（"are in the [columns]"），
    本模块把它归为「该日无披露」而不是数据源故障；其它异常（断网 / 超时 /
    接口变更）保留为失败，不写入 no_data，冷却后重试。
  - 份额单位：接口为「份」，缓存与对外返回统一换算为「亿份」（落盘保留 4 位、
    对外 2 位）。1 亿份 = 100 百万份，前端纵轴按 Wind 口径以「百万份」标注。

标的：默认 510300（沪深300ETF）。当前只支持上交所 ETF（代码 5 开头）；
深市 ETF 不在本模块范围，传入返回 BadRequestError。

锁：模块级 `_LOCK`（RLock）保护缓存字典、构建状态与 no_data 集合；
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
_FUND_NAMES = {"510300": "沪深300ETF"}
_DEFAULT_YEARS = 5
_MIN_YEARS = 1
_MAX_YEARS = 10
_CACHE_VERSION = 1
_FETCH_WORKERS = 16
_SAVE_EVERY = 25
# 最近 7 天内的「无披露」日（可能是尚未披露的当日 / 节假日）：最短重查间隔（秒）
_RECENT_DAYS = 7
_RECHECK_SEC = 120.0
# 出现过抓取失败后的重试冷却（秒）：避免断网时每次轮询都重打全量日期
_RETRY_COOLDOWN_SEC = 30.0


# ═══════════════════════════════════════════════════════════════════════
# 模块状态（均由 _LOCK 保护）
# ═══════════════════════════════════════════════════════════════════════

# {"version": 1, "funds": {code: {"name": str, "series": {YYYY-MM-DD: 亿份},
#                                 "no_data": {YYYY-MM-DD: "YYYY-MM-DD HH:MM:SS"}}}}
_CACHE = None
_STATE = {
    "building": False,
    "code": None,
    "done": 0,
    "total": 0,
    "last_error": None,
    "last_fail_ts": 0.0,
    "started_ts": 0.0,
}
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
    if (not isinstance(data, dict)
            or data.get("version") != _CACHE_VERSION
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
            funds[str(code)] = {
                "name": str(item.get("name") or ""),
                "series": series,
                "no_data": nd,
            }
    _CACHE = {"version": _CACHE_VERSION, "funds": funds}
    return _CACHE


def _fund_locked(code: str) -> dict:
    cache = _ensure_cache_locked()
    fund = cache["funds"].get(code)
    if fund is None:
        fund = {"name": _FUND_NAMES.get(code, ""), "series": {}, "no_data": {}}
        cache["funds"][code] = fund
    elif not fund.get("name"):
        fund["name"] = _FUND_NAMES.get(code, "")
    return fund


def _snapshot_locked() -> dict:
    cache = _ensure_cache_locked()
    out_funds = {}
    for code, fund in cache["funds"].items():
        out_funds[code] = {
            "name": fund.get("name") or _FUND_NAMES.get(code, ""),
            "series": dict(fund["series"]),
            "no_data": dict(fund["no_data"]),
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
# 数据源：akshare 上交所每日 ETF 份额
# ═══════════════════════════════════════════════════════════════════════

def _fetch_one(code: str, ymd: str):
    """拉单个统计日该 ETF 的份额。

    返回 (ymd, shares_yi | None, fund_name)：
      - shares_yi 为 None：当日无该基金披露（非交易日 / 尚未披露 / 代码不在列表），
        由调用方记入 no_data；不视为失败。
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
            return ymd, None, ""
        raise DataFetchError(f"上交所 ETF 份额返回异常 {ymd}: {exc}") from exc
    except DataFetchError:
        raise
    except Exception as exc:
        raise DataFetchError(f"上交所 ETF 份额请求失败 {ymd}: {exc}") from exc
    if df is None or len(df) == 0:
        return ymd, None, ""
    try:
        codes = df["基金代码"].astype(str).str.zfill(6)
        hit = df[codes == code]
    except Exception as exc:
        raise DataFetchError(f"上交所 ETF 份额返回结构异常 {ymd}: {exc}") from exc
    if hit.empty:
        return ymd, None, ""
    row = hit.iloc[0]
    try:
        fv = float(row["基金份额"])
    except (TypeError, ValueError):
        return ymd, None, ""
    if not math.isfinite(fv) or fv <= 0:
        return ymd, None, ""
    name = _FUND_NAMES.get(code) or str(row.get("基金简称") or "")
    return ymd, round(fv / 1e8, 4), name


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
    """该工作日是否需要（重新）请求。

    - 从没查过 → 需要；
    - 查过且无披露（no_data）：
        · 近 7 天内的日期：可能只是尚未披露 / 节假日，超过 _RECHECK_SEC 再查一次
          （否则一旦被判 no_data 就永远补不进当日数据）；
        · 7 天以前：按无披露定论（节假日），不再请求。
    """
    if ymd not in no_data:
        return True
    recent_from = (date.fromisoformat(today_iso) - timedelta(days=_RECENT_DAYS)).isoformat()
    if ymd < recent_from:
        return False
    ts = no_data.get(ymd) or ""
    try:
        t = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return True
    return (datetime.now() - t).total_seconds() >= _RECHECK_SEC


# ═══════════════════════════════════════════════════════════════════════
# 后台回补（daemon 线程池）
# ═══════════════════════════════════════════════════════════════════════

def _build_worker(code: str, todo_q: queue.Queue) -> None:
    """从队列逐日取数并写回内存缓存；每 _SAVE_EVERY 条 / 最后一条落盘一次。"""
    while True:
        try:
            ymd = todo_q.get_nowait()
        except queue.Empty:
            return
        failed = None
        name = ""
        val = None
        try:
            _, val, name = _fetch_one(code, ymd)
        except Exception as exc:        # noqa: BLE001 —— 单日失败不拖垮整批
            failed = str(exc)
        now = _now_str()
        finished = False
        with _LOCK:
            fund = _fund_locked(code)
            if failed is None:
                if name and not fund.get("name"):
                    fund["name"] = name
                if val is None:
                    fund["no_data"][ymd] = now
                else:
                    fund["series"][ymd] = val
                    fund["no_data"].pop(ymd, None)
                    _STATE["last_error"] = None
            else:
                _STATE["last_error"] = failed
                _STATE["last_fail_ts"] = time.time()
            _STATE["done"] += 1
            remaining = _STATE["total"] - _STATE["done"]
            if remaining <= 0:
                _STATE["building"] = False
                finished = True
            # 在 _LOCK 内落盘：保证写盘顺序与 done 顺序一致（否则先取快照的线程
            # 可能后抢到文件锁，把更旧的快照盖到最终快照上），同时让外部观察到
            # building=False 时缓存文件已是最新。
            if _STATE["done"] % _SAVE_EVERY == 0 or remaining <= 0:
                _save_disk(_snapshot_locked())
            elapsed = time.time() - float(_STATE.get("started_ts") or time.time())
            done_now = _STATE["done"]
            total_now = _STATE["total"]
            items = len(fund["series"])
        if finished:
            log.info(f"[ETF份额] 回补结束: code={code} 本次 {done_now}/{total_now} 日，"
                     f"累计 {items} 个交易日，耗时 {elapsed:.1f}s"
                     + (f"，末次错误: {failed}" if failed else ""))


def _start_build_locked(code: str, todo) -> None:
    """启动一次后台回补（调用方必须持 _LOCK 且确认当前无构建在跑）。"""
    _STATE["building"] = True
    _STATE["code"] = code
    _STATE["done"] = 0
    _STATE["total"] = len(todo)
    _STATE["last_error"] = None
    _STATE["started_ts"] = time.time()
    q = queue.Queue()
    for d in todo:
        q.put(d)
    n = max(1, min(_FETCH_WORKERS, len(todo)))
    for i in range(n):
        t = threading.Thread(target=_build_worker, args=(code, q),
                             name=f"etf-share-{code}-{i}", daemon=True)
        t.start()


# ═══════════════════════════════════════════════════════════════════════
# 同步入口（REST 路由经 run_in_threadpool 调用）
# ═══════════════════════════════════════════════════════════════════════

def call_etf_share(code: str = _FUND_CODE, years: int = _DEFAULT_YEARS):
    """ETF 基金流通份额日频数据（最近 years 年，默认 5 年）。

    - 入参：code 默认 "510300"（仅支持上交所 5 开头代码）；years 1~10。
    - 返回 {code, name, dates(斜杠 %Y/%m/%d), shares(亿份, 2 位小数),
      stats:{peak, peak_date, current, current_date, peak_ratio},
      building, progress:{done, total}, pending}；数据源失败抛 DataFetchError，
      参数非法抛 BadRequestError。
    - 首次回补在后台进行：building=True 时返回已缓存部分与前端口径的进度；
      pending 为补齐失败 / 仍待重查的缺失工作日数（0 = 已齐全）。
    """
    code = (code or _FUND_CODE).strip()
    if not (len(code) == 6 and code.isdigit()):
        raise BadRequestError(f"ETF 代码非法: {code!r}（应为 6 位数字）")
    if not code.startswith("5"):
        raise BadRequestError(f"ETF份额目前仅支持上交所 ETF（代码 5 开头）: {code}")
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
        missing = [d for d in weekdays
                   if d not in fund["series"]
                   and _needs_prefetch(d, fund["no_data"], end_iso)]
        now = time.time()
        can_start = (not _STATE["building"]
                     and now - float(_STATE["last_fail_ts"] or 0.0) >= _RETRY_COOLDOWN_SEC)
        if missing and can_start:
            log.info(f"[ETF份额] 启动回补: code={code} 待补 {len(missing)} 个工作日 "
                     f"（{missing[0]} ~ {missing[-1]}）")
            _start_build_locked(code, missing)
        building = bool(_STATE["building"])
        done = int(_STATE["done"])
        total = int(_STATE["total"])
        last_error = _STATE["last_error"]
        series = dict(fund["series"])
        no_data = dict(fund["no_data"])
        name = fund.get("name") or _FUND_NAMES.get(code, "") or code
        if building:
            pending = 0
        else:
            pending = sum(1 for d in weekdays
                          if d not in series and _needs_prefetch(d, no_data, end_iso))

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
    }
    log.debug(f"[api] /api/etf-share/read 完成: {len(dates_iso)} 天 "
              f"building={building} 耗时 {time.time() - t0:.2f}s")
    return result
