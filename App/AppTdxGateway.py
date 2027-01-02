# -*- coding: utf-8 -*-
"""通达信量化网关（tqcenter 本地 HTTP 服务）客户端 —— 自选股即时刷新

背景（为什么要这个模块）：
  直接改写 `<TDX_INSTALL_DIR>/T0002/blocknew/zxg.blk` 后，正在运行的通达信客户端
  不会重新读取该文件 —— 用户必须手动「自定义板块设置→确定」或重启客户端才能看到
  同步过来的标的。通达信 V7.73 客户端运行时会在本机监听量化网关
  `127.0.0.1:17709`（tqcenter），提供 `get_stock_list_in_sector` /
  `clear_sector` / `send_user_block` 等方法；经该网关写入 `ZXG`（自选股）后，
  客户端网格界面**立即刷新**，且由客户端自行落盘 ZXG.blk，无需重启。

协议（实测）：
  POST http://127.0.0.1:17709/
  body: {"id": 1, "method": "<方法名>", "params": {...}}
  成功: {"id": 1, "result": {"ErrorId": "0", "Msg": "...", "run_id": "0"}}
  失败: result.ErrorId 非 "0"（如 codestr error），或 JSON 顶层含 error

  · get_stock_list_in_sector(block_code="ZXG", block_type=1, list_type=0)
        → result.Value: ["600519.SH", "000001.SZ", ...]
  · clear_sector(block_code="ZXG")
  · send_user_block(block_code="ZXG", stock_list=[...], show=False, block_bond=0)
        追加写入（已存在的代码会被移到末尾）。可写代码格式（实测）：
        600519.SH / 000001.SZ / 920001.BJ / 00700.HK / AAPL.US /
        HZ5489.HI（港股指数，blk 行 27#HZ5489）/
        A_NBI.WI（美股指数，blk 行 12#A_NBI）/
        000001.SH / 399001.SZ / 000300.SH / 000905.SH / 000852.SH /
        399006.SZ / 000688.SH（标准指数）/
        880008.SH / 881075.SH（通达信 88/188 板块/私有指数）。
        标准指数与私有指数均可用：2027-01-02 08:55 对运行中的 TDX V7.73 读取
        ZXG 全量 114 只（含上述 7 个标准指数 + 12 个 188/88 私有指数）→
        clear_sector → send_user_block(原列表) → 回读逐项相等，zxg.blk 由
        客户端重写回原顺序（评审 P3-2 实机复核；故 replace 全量列表不会
        因保留指数被整批拒绝而静默回退）。
        例外：部分港股（如 03441）实时列表显示为 03441.OT，但入参仍须写
        03441.HK（发 03441.OT 会报 codestr error）；比较/去重时 .OT 与
        .HK 按同一标的归一。

约束：
  · 仅用标准库；不 import AppData/DataAPI，供 App/AppData.py 的 live 同步路径
    惰性导入（数据层纯度护栏要求）。
  · `TDX_GATEWAY_HOST` / `TDX_GATEWAY_PORT` 环境变量可覆盖端点（默认
    127.0.0.1:17709），主要供测试使用。
"""
import json
import logging
import os
import socket
import time
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 17709
RPC_TIMEOUT = 10.0
SEND_TIMEOUT = 30.0
VERIFY_TIMEOUT = 2.0
VERIFY_INTERVAL = 0.1
PROBE_TIMEOUT = 0.4


class TdxGatewayError(RuntimeError):
    """网关不可达、返回错误或回读校验不一致。"""


def _endpoint():
    host = (os.environ.get("TDX_GATEWAY_HOST") or "").strip() or DEFAULT_HOST
    raw = (os.environ.get("TDX_GATEWAY_PORT") or "").strip()
    port = DEFAULT_PORT
    if raw:
        try:
            port = int(raw)
        except ValueError:
            port = DEFAULT_PORT
    return host, port


def gateway_available(timeout=PROBE_TIMEOUT):
    """本机量化网关端口是否在监听（快速 TCP 探测，不发送请求）。"""
    host, port = _endpoint()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _rpc(method, params=None, timeout=RPC_TIMEOUT):
    """调用网关方法并返回 result 字典；任何失败都转成 TdxGatewayError。"""
    host, port = _endpoint()
    payload = json.dumps(
        {"id": 1, "method": method, "params": params or {}},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        f"http://{host}:{port}/",
        data=payload,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError) as e:
        raise TdxGatewayError(f"{method} 请求失败：{e}") from e
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise TdxGatewayError(f"{method} 返回非 JSON：{raw[:120]!r}") from e
    if isinstance(data, dict) and data.get("error"):
        raise TdxGatewayError(f"{method} 错误：{data.get('error')}")
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result, dict):
        raise TdxGatewayError(f"{method} 返回缺少 result：{raw[:120]!r}")
    if "ErrorId" in result and str(result.get("ErrorId")) not in ("0", ""):
        raise TdxGatewayError(
            f"{method} 失败（ErrorId={result.get('ErrorId')}）：{result.get('Msg', '')}")
    return result


def get_sector_codes(block_code="ZXG", timeout=RPC_TIMEOUT):
    """读取板块当前成员（网关内存中的实时列表），返回带后缀的代码列表。"""
    result = _rpc(
        "get_stock_list_in_sector",
        {"block_code": block_code, "block_type": 1, "list_type": 0},
        timeout=timeout,
    )
    value = result.get("Value")
    if value is None:
        value = result.get("value", [])
    if not isinstance(value, list):
        raise TdxGatewayError(f"get_stock_list_in_sector 返回 Value 非列表：{value!r}")
    return [str(v) for v in value]


def _send_user_block(block_code, codes, timeout=SEND_TIMEOUT):
    _rpc(
        "send_user_block",
        {"block_code": block_code, "stock_list": list(codes),
         "show": False, "block_bond": 0},
        timeout=timeout,
    )


def _clear_sector(block_code, timeout=RPC_TIMEOUT):
    _rpc("clear_sector", {"block_code": block_code}, timeout=timeout)


def _norm_code(code):
    """比较/去重用的归一化：实时列表把部分港股（如 03441）显示为 .OT，
    而网关入参统一用 .HK；两者按同一标的处理。"""
    s = str(code or "").strip()
    if s.endswith(".OT"):
        return s[:-3] + ".HK"
    return s


def _sendable_code(code):
    """把实时列表读回的代码转回可发送形式（.OT → .HK，网关不收 .OT）。"""
    return _norm_code(code)


def _wait_live(block_code, expected, timeout=VERIFY_TIMEOUT):
    """轮询回读，直到网关内存列表与 expected 按归一化一致或超时。"""
    want = [_norm_code(c) for c in expected]
    deadline = time.monotonic() + timeout
    last = []
    while True:
        last = get_sector_codes(block_code)
        if [_norm_code(c) for c in last] == want:
            return True, last
        if time.monotonic() >= deadline:
            return False, last
        time.sleep(VERIFY_INTERVAL)


def replace_user_block(block_code, codes, timeout=SEND_TIMEOUT):
    """清空板块后按顺序写入 codes，并回读校验（自选股 block_code="ZXG"）。

    失败时**尽力恢复原列表**再抛 TdxGatewayError（避免网关 clear 成功后
    写入失败把用户自选股清空）。返回 {"block_code", "count"}。
    """
    wanted = list(dict.fromkeys(c for c in codes if c))
    original = get_sector_codes(block_code)  # 读取失败直接抛：此时尚未改动任何数据
    try:
        _clear_sector(block_code)
        if wanted:
            _send_user_block(block_code, wanted, timeout=timeout)
        ok, got = _wait_live(block_code, wanted)
        if not ok:
            raise TdxGatewayError(
                f"写入后回读不一致：期望 {len(wanted)} 只，实际 {len(got)} 只")
    except Exception as e:
        try:
            _clear_sector(block_code)
            if original:
                _send_user_block(block_code, [_sendable_code(c) for c in original],
                                 timeout=timeout)
                ok, _got = _wait_live(block_code, original)
                restore_msg = "已恢复原列表" if ok else "已尝试恢复原列表但回读不一致"
            else:
                restore_msg = "原列表为空"
        except Exception as re:
            restore_msg = f"恢复原列表也失败：{re}"
        raise TdxGatewayError(f"{e}；{restore_msg}") from e
    return {"block_code": block_code, "count": len(wanted)}


def append_user_block(block_code, codes, timeout=SEND_TIMEOUT):
    """向板块追加 codes（已存在的代码不重复发送 —— 网关会把重复代码移到末尾，
    破坏用户原有排序），并回读校验。返回 {"block_code", "count", "added"}。"""
    wanted = list(dict.fromkeys(c for c in codes if c))
    if not wanted:
        return {"block_code": block_code, "count": 0, "added": []}
    live = get_sector_codes(block_code)
    existing = {_norm_code(c) for c in live}
    to_add = [c for c in wanted if _norm_code(c) not in existing]
    if to_add:
        _send_user_block(block_code, to_add, timeout=timeout)
        expected = live + to_add
        ok, got = _wait_live(block_code, expected)
        if not ok:
            raise TdxGatewayError(
                f"追加后回读不一致：期望 {len(expected)} 只，实际 {len(got)} 只")
    return {"block_code": block_code, "count": len(to_add), "added": to_add}
