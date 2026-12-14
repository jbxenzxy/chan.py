# -*- coding: utf-8 -*-
"""
App/AppMemDiag.py —— 内存诊断埋点（只观测，不参与任何业务判断）
=====================================================================
为什么需要它
------------
2026-12-14 的 `WARNING [警告] 异常: MemoryError:` 只在 `except` 里打了一行
「类型名 + 空消息」，**没有栈、没有内存数值**，事后无法区分下面三件事中的哪一件：

  (a) 自身内存缓慢上涨（引用泄漏 / RSS high-water 抬升）
  (b) 进程外内存压力（浏览器、其他 Python、微信等把可用内存吃低）
  (c) 失败落在 init 段（建 chan ≈ +49MB、首屏快照 ≈ +23MB）
      还是稳态段（单帧快照+序列化 ≈ +17MB）

本模块只做三件事，全部是只读观测：

  1. 周期线（默认 60s，紧张时 5s）：进程 rss/private/peak/commit +
     系统 commit used/limit + 可用物理 + 线程数 + 活跃 SSE 连接数。
     ⇒ 崩溃前 30 分钟的**斜率**即可区分 (a) 与 (b)。
  2. 事件点 `mark(name)`：带「距上一个事件点的 rss 差值与耗时」。
     ⇒ 把 init 段切成 build_chan / first_snapshot / first_frame 三段，
       直接看出黑屏那次是哪一段的分配失败的。
  3. `dump(reason)`：落完整现场（含 traceback）。

产出位置
--------
`<仓库根>/Logs/memdiag_<pid>_<YYYYMMDD>.log` —— 与应用日志分离，
带 PID 所以重启不覆盖；每行 `MEMDIAG ` 前缀，便于 grep 后整段贴出来分析。
`mark` / `dump` 同时往主日志打一行（终端也能看见）。

安全约束（诊断不能把业务搞挂）
------------------------------
  - 本模块内部任何异常一律吞掉，计数 `_state["err"]`，绝不向上抛。
  - psutil 缺失/失效时自动降级（拿不到的字段记 0，不报错）。
  - 线程为 daemon，`stop()` 可停；`start()` 幂等。

用法
----
    from App import AppMemDiag as memdiag
    memdiag.start()                      # FrontAPI 启动时调一次
    memdiag.mark("sse:init_built", symbol=symbol)
    memdiag.conn_open() / memdiag.conn_close()
    memdiag.dump("MemoryError", exc=e)   # 只在真出错时调用

自检：`python -m App.AppMemDiag`（打印一行内存并对文件写一行 mark）
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
import traceback
from datetime import datetime

_MB = 1048576.0
_GB = 1073741824.0

_lock = threading.RLock()
_state = {
    "started": False,
    "t0": time.time(),
    "conn": 0,
    "conn_peak": 0,
    "marks": 0,
    "dumps": 0,
    "err": 0,
    "last_mark_t": 0.0,
    "last_mark_rss": 0.0,
    "logger": None,
    "path": "",
    "interval": 60.0,
    "high_interval": 5.0,
    "high_rss_mb": 1200.0,
    "high_commit_pct": 90.0,
    "stop": False,
    "thread": None,
}


# ────────────────────────── 采集 ──────────────────────────
def _global_memory_status():
    """Windows GlobalMemoryStatusEx：取**系统 commit**（物理+页面文件）用量。

    这是判断 (b) 进程外压力的唯一直接指标——任务管理器里显示的「物理内存
    可用 3GB」并不代表 commit 还有余量，MemoryError 卡的是 commit。
    """
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", wintypes.DWORD),
                        ("dwMemoryLoad", wintypes.DWORD),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return None
        return {
            "total_phys": float(st.ullTotalPhys),
            "avail_phys": float(st.ullAvailPhys),
            "total_pagefile": float(st.ullTotalPageFile),
            "avail_pagefile": float(st.ullAvailPageFile),
        }
    except Exception:
        return None


def mem() -> dict:
    """一次性采集内存指标（单位 MB / GB，拿不到的记 0）。"""
    d = {
        "rss": 0.0, "priv": 0.0, "peak": 0.0, "commit": 0.0,
        "sys_avail_gb": 0.0, "sys_commit_used_gb": 0.0, "sys_commit_limit_gb": 0.0,
        "threads": 0, "blocks": 0,
    }
    try:
        import psutil
        p = psutil.Process()
        mi = p.memory_info()
        d["rss"] = mi.rss / _MB
        # private / pagefile 在不同 psutil 版本命名不同，取到哪个用哪个
        d["priv"] = getattr(mi, "private", 0) / _MB
        d["commit"] = getattr(mi, "pagefile", 0) / _MB
        d["peak"] = getattr(mi, "peak_wset", 0) / _MB
        d["threads"] = p.num_threads()
    except Exception:
        _state["err"] += 1
    try:
        g = _global_memory_status()
        if g:
            d["sys_avail_gb"] = g["avail_phys"] / _GB
            d["sys_commit_used_gb"] = (g["total_pagefile"] - g["avail_pagefile"]) / _GB
            d["sys_commit_limit_gb"] = g["total_pagefile"] / _GB
    except Exception:
        _state["err"] += 1
    try:
        d["blocks"] = sys.getallocatedblocks()
    except Exception:
        _state["err"] += 1
    return d


def _fmt(d: dict) -> str:
    pct = 0.0
    if d["sys_commit_limit_gb"] > 0:
        pct = d["sys_commit_used_gb"] / d["sys_commit_limit_gb"] * 100.0
    # commit（= Windows PagefileUsage）才是 MemoryError 真正卡的量：
    # 它常远大于 rss（已提交但未驻留的 arena），所以两个都要看。
    return ("rss=%.1fMB commit=%.1fMB peak=%.1fMB | "
            "sysavail=%.2fGB syscommit=%.2f/%.2fGB(%.0f%%) thr=%d blocks=%d"
            % (d["rss"], d["commit"], d["peak"],
               d["sys_avail_gb"], d["sys_commit_used_gb"], d["sys_commit_limit_gb"],
               pct, d["threads"], d["blocks"]))


# ────────────────────────── 输出 ──────────────────────────
def _log_dir() -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = os.path.join(root, "Logs")
    try:
        os.makedirs(out, exist_ok=True)
        return out
    except Exception:
        return root


def _ensure_logger() -> logging.Logger:
    with _lock:
        lg = _state["logger"]
        if lg is not None:
            return lg
        lg = logging.getLogger("memdiag")
        lg.setLevel(logging.INFO)
        lg.propagate = False          # 独立落盘，不污染应用日志格式
        if not lg.handlers:
            try:
                path = os.path.join(
                    _log_dir(),
                    "memdiag_%d_%s.log" % (os.getpid(), datetime.now().strftime("%Y%m%d")))
                fh = logging.FileHandler(path, encoding="utf-8", delay=False)
                fh.setFormatter(logging.Formatter("%(message)s"))
                lg.addHandler(fh)
                _state["path"] = path
            except Exception:
                lg.addHandler(logging.NullHandler())   # 落盘失败也不能影响业务
        _state["logger"] = lg
        return lg


def _write(line: str) -> None:
    try:
        _ensure_logger().info(line)
    except Exception:
        _state["err"] += 1


def _main_log(line: str) -> None:
    """事件点/现场往主日志也打一行（终端可见，便于崩溃时直接看到）。"""
    try:
        logging.getLogger(__name__).info(line)
    except Exception:
        _state["err"] += 1


def _uptime_min() -> float:
    return (time.time() - _state["t0"]) / 60.0


# ────────────────────────── 对外 API ──────────────────────────
def mark(name: str, **extra) -> None:
    """记一个带名字的时间点：自动附「距上一个时间点的 rss 差值与耗时」。"""
    try:
        with _lock:
            now = time.time()
            d = mem()
            seg = ""
            if _state["last_mark_t"]:
                seg = " dt=%.2fs d_rss=%+.1fMB" % (
                    now - _state["last_mark_t"], d["rss"] - _state["last_mark_rss"])
            kv = "".join(" %s=%s" % (k, v) for k, v in extra.items())
            line = "MEMDIAG MARK %-24s up=%.1fm conn=%d%s %s%s" % (
                name, _uptime_min(), _state["conn"], seg, _fmt(d), kv)
            _write(line)
            _main_log(line)
            _state["last_mark_t"] = now
            _state["last_mark_rss"] = d["rss"]
            _state["marks"] += 1
    except Exception:
        _state["err"] += 1


def dump(reason: str, exc: BaseException | None = None, **extra) -> None:
    """落完整现场：一行摘要 + traceback。用于 MemoryError 等致命异常。"""
    try:
        with _lock:
            d = mem()
            _state["dumps"] += 1
            bar = "=" * 92
            kv = "".join(" %s=%s" % (k, v) for k, v in extra.items())
            head = "MEMDIAG DUMP reason=%s t=%s up=%.1fm conn=%d conn_peak=%d%s" % (
                reason, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                _uptime_min(), _state["conn"], _state["conn_peak"], kv)
            _write(bar)
            _write(head)
            _write("MEMDIAG DUMP " + _fmt(d))
            if exc is not None:
                _write("MEMDIAG DUMP exc=%s: %s" % (type(exc).__name__, exc))
                _write(traceback.format_exc())
            _write(bar)
            _main_log(head)
            _main_log("MEMDIAG DUMP " + _fmt(d))
    except Exception:
        _state["err"] += 1


def conn_open() -> None:
    """SSE 连接进入（生成器开始执行）。用于判断「连接是否越积越多」。

    这里只计数、不打点：调用方随后会打自己的 `sse:enter` / `sse:dual_enter`，
    重复打两行只会让日志噪音翻倍。
    """
    try:
        with _lock:
            _state["conn"] += 1
            if _state["conn"] > _state["conn_peak"]:
                _state["conn_peak"] = _state["conn"]
    except Exception:
        _state["err"] += 1


def conn_close() -> None:
    """SSE 连接退出（生成器 finally）。"""
    try:
        with _lock:
            _state["conn"] = max(0, _state["conn"] - 1)
            n = _state["conn"]
        mark("conn:close", conn=n)
    except Exception:
        _state["err"] += 1


def state() -> dict:
    """当前内部状态（测试/自检用）。"""
    with _lock:
        return dict(_state)


def path() -> str:
    """诊断日志文件路径（未启动时也返回将要使用的路径）。"""
    with _lock:
        if not _state["path"]:
            _ensure_logger()
        return _state["path"]


# ────────────────────────── 周期线 ──────────────────────────
def _tick_once() -> float:
    """写一行周期线，返回下一次的间隔（紧张时缩短到 high_interval）。"""
    d = mem()
    pct = (d["sys_commit_used_gb"] / d["sys_commit_limit_gb"] * 100.0
           if d["sys_commit_limit_gb"] > 0 else 0.0)
    line = "MEMDIAG TICK up=%.1fm conn=%d %s" % (_uptime_min(), _state["conn"], _fmt(d))
    _write(line)
    tight = d["rss"] >= _state["high_rss_mb"] or pct >= _state["high_commit_pct"]
    return _state["high_interval"] if tight else _state["interval"]


def _loop() -> None:
    while not _state["stop"]:
        try:
            wait = _tick_once()
        except Exception:
            _state["err"] += 1
            wait = _state["interval"]
        deadline = time.time() + wait
        # 分段 sleep，保证 stop() 能及时收尾
        while not _state["stop"] and time.time() < deadline:
            time.sleep(max(0.05, min(1.0, deadline - time.time())))


def start(interval: float = 60.0, high_interval: float = 5.0,
          high_rss_mb: float = 1200.0) -> bool:
    """启动周期采样线程（幂等）。返回 True 表示本次真正启动。"""
    with _lock:
        _state["interval"] = float(interval)
        _state["high_interval"] = float(high_interval)
        _state["high_rss_mb"] = float(high_rss_mb)
        if _state["started"]:
            return False
        _state["stop"] = False
        _ensure_logger()
        th = threading.Thread(target=_loop, name="memdiag", daemon=True)
        _state["thread"] = th
        _state["started"] = True
        _state["t0"] = time.time()
        _write("MEMDIAG HEAD pid=%d py=%s log=%s" % (
            os.getpid(), sys.version.split()[0], _state["path"]))
        _write("MEMDIAG TICK up=0.0m conn=0 " + _fmt(mem()))
        th.start()
        return True


def stop() -> None:
    with _lock:
        _state["stop"] = True


if __name__ == "__main__":
    start(interval=1.0, high_interval=1.0)
    mark("selftest", note="manual")
    print(_fmt(mem()))
    print("memdiag log:", path())
    time.sleep(1.5)
    stop()
