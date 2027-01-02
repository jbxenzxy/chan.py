# -*- coding: utf-8 -*-
"""同花顺自选股「备注」列（客户端文字标记）读写 —— 走同花顺本机接口（127.0.0.1:9500）

为什么这样实现（2027-01-02 复核）：
  · 备注落盘在客户端用户目录 StockMark.xml（GB2312）：`<item code="17:600900"
    index="..."/>`。index 是客户端自加密串（base64 → 位流：首字节编码数字标记
    0xd1/0xd3 + index<<2，正文与时间戳是变长密文），没有公开算法，外部**编不出**
    合法 index —— 直写文件写不了文字备注。
  · 客户端运行时把标记常驻内存，并定时把内存整份覆盖写回 StockMark.xml（实测
    12:39:31 / 13:39:31 / 13:59:31 三次落盘）；界面读的也是内存。外部直写既会被
    下一次落盘覆盖、也不会刷新界面 —— 直写文件这条路走不通。
  · 客户端自带本机 MCP/JSON-RPC 服务（hexin.exe 监听 127.0.0.1:9500，日志
    Logger/McpTool.*.log），工具 stock_mark 提供 get_mark_info / set_mark_info /
    remove_mark_info：与「保存到自选」调同花顺云端接口同性质 —— 纯程序接口，
    不碰鼠标键盘、不需要窗口在前台；写入后客户端自己重绘自选股（Redraw 日志
    StockMarkTool::op_set_mark_info）并落盘 StockMark.xml。

接口要点（同花顺 9.70.30 实测）：
  · JSON-RPC：POST http://127.0.0.1:9500/ ，method=tools/call ，
    params={"name":"stock_mark","arguments":{...}}。
  · codelist 必须是 `market:code`（17:600900 / 33:002475 / 177:HK0700 /
    169:SOXL / 36:159316 / 48:885700），裸代码查不到；批量逗号分隔。
    market:code 与 StockMark.xml 的 code 同构，由 DataAPI/ThsCloudZxgAPI 的
    split_ths_code 按代码段表推出；split 推不准市场号的少数代码（177:K81810 /
    217:CN0Y / UNSI:NBI）靠 all:true 读回的条目自带 market 反查（见 resolve_mark）。
  · 读取：get_mark_info all:true marktype:1 一次拿全（含 market 真值 + text）；
    写入：set_mark_info codelist=<key> marktype:1 text/simpleText/color，
    客户端自动保留原数字标记序号 index。
  · 本机服务对带 Accept-Encoding 的请求（urllib / http.client 默认会带）会回
    Invalid JSON 或直接断连 —— 必须用裸 socket 发 Connection: close 的请求。
  · 单次调用约 10~40ms（旧桌面自动化逐只 5~9s），且不依赖窗口、焦点、鼠标键盘。

字数上限（对话框页面脚本 checkContainerCount / submitInfo 实证）：
  · 文字备注上限 **450 字**（MARKTYPE==1 → count=450；图形标记 500）。JS 按
    String.length 计（BMP 汉字/ASCII 各 1，扩展区字符 2）。
  · 超限时计数变红、submitInfo 直接 return 并提示「内容文字最多支持450字」：
    **拒绝提交而非截断** —— 旧备注不会被挤掉或截掉。
  · 故合成结果超过 450 字的标的由本模块**跳过不写**（原备注原样保留），并在
    任务状态里给出原因；不做截断（截断等于悄悄改坏用户的旧备注）。

合成规则（用户口径）：
  · 当前备注为空（含只有空白）：三空格 + 文字内容；
  · 当前备注非空：保留原前导空白，把「文字内容 + 一个空格」插在原第一个文字之前。
    例：原="   董事减持"、新="观察" → "   观察 董事减持"。

依赖：仅标准库（socket / json）；代码→市场映射用 DataAPI/ThsCloudZxgAPI.py。
"""
import json
import logging
import os
import re
import socket
import threading
import time

log = logging.getLogger(__name__)

# ── 备注规则（纯逻辑，可单测）────────────────────────────────────────────
NOTE_MAX_CHARS = 450        # 客户端文字备注上限（页面脚本 checkContainerCount）
NOTE_PAD = "   "            # 空备注时的固定三空格前缀（同花顺客户端既有惯例）


class NoteOverflow(ValueError):
    """合成后的备注超过 450 字上限（客户端会拒绝提交，调用方须跳过）。"""

    def __init__(self, length):
        super().__init__(f"备注 {length} 字，超过上限 {NOTE_MAX_CHARS} 字，未写入（原备注保留）")
        self.length = length


class ThsNoteError(RuntimeError):
    """同花顺本机接口不可用 / 调用失败（消息可直接展示给用户）。"""


def js_len(text):
    """按客户端页面的 JS String.length 口径计字数（扩展区字符算 2）。"""
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in str(text or ""))


def one_line(text):
    """把输入折成单行：换行/回车变空格并去首尾空白（备注列是单行显示）。"""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    return " ".join(raw.split("\n")).strip()


def compose_note(existing, addition):
    """按用户口径合成新备注文本（纯函数）。

    existing: 当前备注（get_mark_info 读出的原文）
    addition: 用户输入的文字内容（会先折成单行）
    返回合成后的完整备注；超过 450 字抛 NoteOverflow。
    """
    addition = one_line(addition)
    if not addition:
        raise ValueError("文字内容为空")
    base = str(existing or "").rstrip("\r\n")
    if not base.strip():
        text = NOTE_PAD + addition
    else:
        body = base.lstrip()
        lead = base[: len(base) - len(body)]
        text = lead + addition + " " + body
    length = js_len(text)
    if length > NOTE_MAX_CHARS:
        raise NoteOverflow(length)
    return text


# ── 同花顺本机 MCP 接口（127.0.0.1:9500）─────────────────────────────────
MCP_HOST = "127.0.0.1"
MCP_PORT = 9500
_RPC_TIMEOUT = 8.0
_RPC_RETRIES = 3
_HK_FORM_RE = re.compile(r"^(?:HK|K)(\d+)$", re.I)


def mcp_port():
    """本机接口端口：默认 9500，可用环境变量 THS_MCP_PORT 覆盖。"""
    try:
        return int(str(os.environ.get("THS_MCP_PORT") or "").strip() or MCP_PORT)
    except ValueError:
        return MCP_PORT


def _dechunk_body(data):
    """解码 HTTP/1.1 `Transfer-Encoding: chunked` 响应体（P3-3）。"""
    out = bytearray()
    rest = data
    while rest:
        line, sep, rest = rest.partition(b"\r\n")
        if not sep:
            raise ValueError("本机接口 chunked 响应不完整")
        size_text = line.split(b";", 1)[0].strip()
        try:
            size = int(size_text, 16)
        except ValueError:
            raise ValueError(f"本机接口 chunked 长度非法：{size_text[:20]!r}")
        if size == 0:
            break
        if len(rest) < size:
            raise ValueError("本机接口 chunked 响应体不完整")
        out.extend(rest[:size])
        rest = rest[size:]
        if rest.startswith(b"\r\n"):
            rest = rest[2:]
        elif rest:
            raise ValueError("本机接口 chunked 响应缺少分隔符")
    return bytes(out)


def _mcp_rpc(method, params=None, timeout=_RPC_TIMEOUT):
    """一次 JSON-RPC 调用：裸 socket + Connection: close（原因见模块头）。

    同时解析 HTTP 状态行与 chunked 编码（P3-3）：非 2xx 状态或 chunked 响应
    不再表现为「连不上/格式异常」，而是给出可定位的原因。
    """
    body_obj = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body_obj["params"] = params
    body = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
    port = mcp_port()
    head = (f"POST / HTTP/1.1\r\nHost: {MCP_HOST}:{port}\r\n"
            "Content-Type: application/json\r\n"
            "Accept: application/json, text/event-stream\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n")
    sock = socket.create_connection((MCP_HOST, port), timeout=timeout)
    try:
        sock.sendall(head.encode("utf-8") + body)
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        sock.close()
    raw_head, sep, raw_body = b"".join(chunks).partition(b"\r\n\r\n")
    if not sep:
        raise ValueError("本机接口响应格式异常")
    head_lines = raw_head.decode("iso-8859-1", "replace").split("\r\n")
    parts = head_lines[0].split() if head_lines else []
    status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    if not (200 <= status < 300):
        snippet = raw_body[:120].decode("utf-8", "replace")
        raise ValueError(f"本机接口 HTTP {status or '???'}：{snippet}")
    headers = {}
    for line in head_lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    if "chunked" in headers.get("transfer-encoding", "").lower():
        raw_body = _dechunk_body(raw_body)
    return json.loads(raw_body.decode("utf-8", "replace"))


def _mark_call(arguments, timeout=_RPC_TIMEOUT):
    """调用 stock_mark 工具，返回 structuredContent（dict）；失败抛 ThsNoteError。"""
    resp = None
    last = None
    for attempt in range(_RPC_RETRIES):
        try:
            resp = _mcp_rpc("tools/call",
                            {"name": "stock_mark", "arguments": arguments},
                            timeout=timeout)
            last = None
            break
        except (OSError, ValueError) as exc:      # 连接被拒/被重置/非 JSON（服务偶发）
            last = exc
            resp = None
            if attempt + 1 < _RPC_RETRIES:
                time.sleep(0.2 * (attempt + 1))
    if resp is None:
        detail = f"{type(last).__name__}: {last}" if last is not None else "无响应"
        raise ThsNoteError(
            f"未能连接同花顺本机接口（{MCP_HOST}:{mcp_port()}）："
            f"请先启动并登录同花顺客户端（{detail}）")
    if isinstance(resp, dict) and resp.get("error"):
        err = resp["error"] or {}
        msg = err.get("message") if isinstance(err, dict) else str(err)
        raise ThsNoteError(f"同花顺本机接口报错：{msg or '未知错误'}")
    result = resp.get("result") if isinstance(resp, dict) else None
    result = result if isinstance(result, dict) else {}
    if result.get("isError"):
        detail = ""
        for item in result.get("content") or []:
            if isinstance(item, dict) and item.get("text"):
                detail += str(item["text"])
        raise ThsNoteError(f"同花顺拒绝本次操作：{detail or '未知原因'}")
    sc = result.get("structuredContent")
    if isinstance(sc, dict):
        return sc
    # 少数版本只回 content[0].text（JSON 字符串）
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("text"):
            try:
                parsed = json.loads(item["text"])
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return parsed
    raise ThsNoteError("同花顺本机接口返回内容无法解析")


def client_available():
    """同花顺本机接口是否在线（客户端运行中且 127.0.0.1:9500 在监听）。"""
    try:
        sock = socket.create_connection((MCP_HOST, mcp_port()), timeout=0.5)
    except OSError:
        return False
    try:
        sock.close()
    except OSError:
        pass
    return True


def list_marks():
    """读出全部已标记条目（all:true，含 market/code/text/simpleText/color/index）。"""
    sc = _mark_call({"operation": "get_mark_info", "all": True, "marktype": 1})
    return [m for m in (sc.get("marks") or []) if isinstance(m, dict)]


def mark_key(mark):
    """条目在 StockMark.xml / codelist 里的键：market:code。"""
    return f"{mark.get('market', '')}:{mark.get('code', '')}"


def pair_key(code):
    """系统内代码 → (同花顺 `market:code`, 裸代码 stockcode)。

    market:code 与 StockMark.xml 的 code 同构（按 DataAPI 的代码段表推出）；
    裸代码用于宽松匹配。
    """
    from DataAPI.ThsCloudZxgAPI import split_ths_code
    stockcode, marketid = split_ths_code(str(code or "").strip())
    return f"{marketid}:{stockcode}", stockcode


def _norm_code(s):
    """港股 K/HK 两种写法归一为 HK+4 位数字（其它原样大写）。"""
    up = str(s or "").strip().upper()
    m = _HK_FORM_RE.match(up)
    if m:
        return "HK" + m.group(1).lstrip("0").zfill(4)
    return up


def resolve_mark(code, marks):
    """在全量标记里找这只股票的条目 → (写入用 key, 条目或 None)。

    先按 pair_key 的 market:code 精确匹配；匹配不到时只对「split 推不准市场号」
    的代码（港股 K/HK 写法、字母代码 CN0Y/NBI 等）按代码主体宽松匹配，并取条目
    自带的 market；纯数字 A 股不宽松匹配（避免把 17:000001 沪指误当 33:000001）。
    """
    key, stockcode = pair_key(code)
    for m in marks or []:
        if mark_key(m) == key:
            return key, m
    want = _norm_code(stockcode)
    if want.startswith("HK") or not want.isdigit():
        for m in marks or []:
            if _norm_code(m.get("code")) == want:
                return mark_key(m), m
    return key, None


def write_one(code, addition, marks=None):
    """对单只股票执行一次备注写入。返回 (status, reason)。

    status: "written" 成功 / "skipped" 跳过（合成超 450 字，原备注保留）
            / "failed" 失败（接口不可用、写入报错、回读不一致）
    marks: 预读的全量标记（list_marks()）；不传则现读一次。
    """
    if marks is None:
        try:
            marks = list_marks()
        except ThsNoteError as exc:
            return "failed", str(exc)
    key, mark = resolve_mark(code, marks)
    existing = str((mark or {}).get("text") or "")
    try:
        text = compose_note(existing, addition)
    except NoteOverflow as exc:
        return "skipped", str(exc)
    except ValueError as exc:
        return "failed", str(exc)
    args = {
        "operation": "set_mark_info",
        "codelist": key,
        "marktype": 1,
        "text": text,
        "simpleText": str((mark or {}).get("simpleText") or ""),
        "color": str((mark or {}).get("color") or "#ff0000"),
    }
    try:
        ret = _mark_call(args)
    except ThsNoteError as exc:
        return "failed", str(exc)
    if not ret.get("success", True):
        return "failed", "同花顺返回写入失败（success=false）"
    # 回读校验：接口偶发 success 但没生效时当场暴露，避免前端显示「已写入」却没写成
    try:
        got = _mark_call({"operation": "get_mark_info", "codelist": key, "marktype": 1})
    except ThsNoteError:
        return "written", ""          # 写入已受理，回读失败不反向判失败
    rows = [r for r in (got.get("marks") or []) if isinstance(r, dict)]
    now = str(rows[0].get("text") or "") if rows else ""
    if now != text:
        return "failed", f"回读不一致：期望 {text[:24]!r}，实际 {now[:24]!r}"
    return "written", ""


# ── 任务层：后台线程逐只写入 + 状态快照 ────────────────────────────────────
_lock = threading.Lock()
_MAX_ERRORS = 10
_status = {
    "state": "idle",     # idle / running / done
    "total": 0,
    "done": 0,
    "written": 0,
    "skipped": 0,
    "failed": 0,
    "errors": [],        # 失败/跳过原因（最多 _MAX_ERRORS 条）
    "addition": "",
}


def get_status():
    """任务状态快照（副本，供前端轮询）。"""
    with _lock:
        snap = dict(_status)
        snap["errors"] = list(_status["errors"])
        return snap


def _default_writer():
    """默认写入器：先拉一次全量标记，再逐只写（每只 1 次 set + 1 次回读）。"""
    cache = {"marks": None, "error": ""}

    def _write(code, addition):
        if cache["marks"] is None and not cache["error"]:
            try:
                cache["marks"] = list_marks()
            except ThsNoteError as exc:
                cache["error"] = str(exc)
        if cache["error"]:
            return "failed", cache["error"]
        return write_one(code, addition, marks=cache["marks"])

    return _write


def start_task(codes, addition, writer=None):
    """启动后台线程，把 addition 写入 codes 各票的同花顺备注列。

    codes: 代码列表；addition: 用户输入的文字内容
    writer: 单票写入函数（测试注入用），默认走同花顺本机接口
    返回 {"ok": bool, "error": str}
    """
    addition = one_line(addition)
    if not addition:
        return {"ok": False, "error": "文字内容为空"}
    codes = [str(c).strip() for c in (codes or []) if str(c).strip()]
    if not codes:
        return {"ok": False, "error": "没有需要写备注的标的"}
    if writer is None and not client_available():
        return {"ok": False,
                "error": f"未检测到同花顺本机接口（{MCP_HOST}:{mcp_port()}）："
                         "请先启动并登录同花顺客户端"}
    with _lock:
        if _status["state"] == "running":
            return {"ok": False, "error": "已有备注写入任务在进行中，请等它结束再试"}
        _status.update(state="running", total=len(codes), done=0, written=0,
                       skipped=0, failed=0, errors=[], addition=addition)
    log.info("[ths-note] 启动任务：%d 只 %r 文字=%r", len(codes), codes, addition)
    t = threading.Thread(target=_run_task, args=(codes, addition, writer),
                         name="ths-note", daemon=True)
    t.start()
    return {"ok": True}


def _run_task(codes, addition, writer):
    write = writer or _default_writer()
    try:
        for code in codes:
            t0 = time.time()
            try:
                status, reason = write(code, addition)
            except Exception as exc:
                status, reason = "failed", f"{type(exc).__name__}: {exc}"
            if status not in ("written", "skipped", "failed"):
                status, reason = "failed", f"未知状态 {status}"
            if status == "written":
                log.info("[ths-note] %s -> written (%.2fs)", code, time.time() - t0)
            else:
                log.info("[ths-note] %s -> %s: %s (%.2fs)", code, status, reason,
                         time.time() - t0)
            with _lock:
                _status["done"] += 1
                _status[status] += 1
                if status != "written" and reason and len(_status["errors"]) < _MAX_ERRORS:
                    _status["errors"].append(f"{code}: {reason}")
    except Exception as exc:
        log.info("[ths-note] 任务异常终止: %s: %s", type(exc).__name__, exc)
        with _lock:
            if len(_status["errors"]) < _MAX_ERRORS:
                _status["errors"].append(
                    f"任务异常终止: {type(exc).__name__}: {exc}")
    finally:
        with _lock:
            _status["state"] = "done"
            snap = {k: _status[k] for k in ("total", "written", "skipped", "failed")}
        log.info("[ths-note] 任务结束：%r", snap)
