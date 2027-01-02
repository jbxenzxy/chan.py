# -*- coding: utf-8 -*-
"""同花顺自选股「备注」列写入（2027-01-02 需求）

需求：点「保存到自选」时弹对话框输入文字，确认后把文字写入同花顺自选股备注列：
  ⑴ 当前备注为空：文字前加三个空格写入；
  ⑵ 当前备注非空：文字加在原备注第一个文字前，文字后空一格；
  ⑶ 同花顺备注上限 450 字（客户端页面脚本 checkContainerCount/submitInfo
     实证）：超限时客户端**拒绝提交**（提示「内容文字最多支持450字」）而不是
     截断/挤掉旧备注 —— 故本模块超限时跳过该只、原备注保留。

写入通道：同花顺本机 MCP 接口 127.0.0.1:9500 的 stock_mark 工具（get/set_mark_info）
    —— 纯程序接口，不碰鼠标键盘（不再用桌面自动化；直写 StockMark.xml 因 index
    密文 + 客户端定时回写覆盖而不可行，见 App/AppThsNote.py 模块头）。
    本用例全程不碰真实接口（纯逻辑 / 假 _mark_call / 本地假 HTTP 服务 / 注入
    writer / zxg_save 打桩），锁住可离线验证的部分：

  ① 合成规则纯函数：空备注→三空格+文字；非空→原前导空白+文字+空格+原正文；
     多行折单行；空文字拒绝；js_len 口径（扩展区字符算 2）与 450 边界
     （≤450 通过，>450 抛 NoteOverflow 且不截断）。
  ② MCP 层：代码→market:code 映射（含港股/美股/板块/北交所）；resolve_mark 精确
     匹配与少数 split 推不准市场的宽松匹配（K81810 / CN0Y / NBI），纯数字 A 股
     不跨市场误配；write_one：合成→set_mark_info（codelist/text/simpleText/color）
     →回读校验，超 450 跳过不写，success=false / 抛错 / 回读不一致 记 failed；
     _mark_call 解析 structuredContent / content 文本 / isError / JSON-RPC error；
     裸 socket 协议层对假本机 HTTP 服务（POST / + Connection: close + 无
     Accept-Encoding，首连断连后重试成功；chunked 响应解码、非 2xx 状态给出
     HTTP 原因——评审 P3-3）。
  ③ 任务层状态机：空文字/空代码/本机接口不在线拒绝；逐只写入计数（written /
     skipped / failed）与错误明细；writer 抛异常兜底为 failed；未知状态归一为
     failed；并发任务互斥（running 时拒绝第二个）；get_status 返回副本；
     默认写入器只拉一次全量标记；任务异常兜底也守 _MAX_ERRORS 上限（P3-3）。
  ④ AppScan.zxg_save 接线：带 note 才启动后台任务（原样透传代码与文字）；
     空 note 保持旧行为（不碰 AppThsNote）；任务启动失败/抛异常不影响保存主流程，
     原因落 note_error；zxg_note_status 合并 available 并带异常兜底；
     zxg_save 旧签名（只传 codes）仍可用。
  ⑤ 路由与前端契约（静态）：FrontAPI 新路由 GET /api/stocks/scan/save/zxg/note
     与 POST 的 note 参数；app.html 备注对话框；app.js 先弹框后提交且不再出现
     旧的「每只约 5~9 秒」桌面自动化文案。

运行：python Test/test_ths_note.py     # 非 0 退出即失败
"""
import json
import os
import socket
import sys
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)
import _stub_env                                        # noqa: E402
_stub_env.install()
sys.path.insert(0, _REPO_ROOT)

from App import AppThsNote as N                         # noqa: E402
import App.AppScan as _scan                             # noqa: E402

_RESULTS = []


def rec(tag, name, ok, detail=""):
    _RESULTS.append((tag, name, bool(ok)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {tag} {name}")
    if detail and not ok:
        print(f"         {detail}")


def _shadow(obj, **attrs):
    """临时替换对象属性，返回 restore()。"""
    saved = {k: (k in obj.__dict__, obj.__dict__.get(k)) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)

    def restore():
        for k, (was_own, old) in saved.items():
            if was_own:
                obj.__dict__[k] = old
            else:
                obj.__dict__.pop(k, None)
    return restore


# ══════════════════════════════════════════════════════════════════════
# ① 合成规则（纯函数，对齐用户口径 + 同花顺 450 字上限）
# ══════════════════════════════════════════════════════════════════════
def test_compose():
    cn = N.compose_note
    # ⑴ 空备注 → 三空格 + 文字
    rec("①a", "空备注 → 三空格 + 文字",
        cn("", "观察") == "   观察" and cn(None, "观察") == "   观察", repr(cn("", "观察")))
    rec("①b", "仅空白备注按空备注处理（三空格 + 文字）",
        cn("   \r\n", "观察") == "   观察" and cn("  ", "观察") == "   观察",
        repr(cn("   \r\n", "观察")))
    # ⑵ 非空备注 → 原前导空白 + 文字 + 空格 + 原正文
    rec("①c", "非空备注（带三空格前导）→ 前导 + 文字 + 空格 + 原正文",
        cn("   董事减持", "观察") == "   观察 董事减持", repr(cn("   董事减持", "观察")))
    rec("①d", "非空备注（无前导空白）→ 不加前导空格，文字 + 空格 + 原正文",
        cn("周线形态有规律", "观察") == "观察 周线形态有规律",
        repr(cn("周线形态有规律", "观察")))
    rec("①e", "非空备注（其他前导空白）→ 保留原前导空白",
        cn("  中欧医疗创新C", "周线") == "  周线 中欧医疗创新C"
        and cn("\t伊朗Hormuz", "观察") == "\t观察 伊朗Hormuz",
        repr(cn("  中欧医疗创新C", "周线")))
    # 多行折单行 / 去首尾
    rec("①f", "输入文字折成单行并去首尾空白（备注列单行显示）",
        cn("", "  第一行\n第二行\r\n第三行  ") == "   第一行 第二行 第三行"
        and N.one_line(" a\r\nb ") == "a b",
        repr(cn("", "  第一行\n第二行\r\n第三行  ")))
    # 空文字拒绝
    bad = 0
    for v in ("", "   ", "\r\n", None):
        try:
            cn("", v)
        except ValueError:
            bad += 1
    rec("①g", "空文字内容拒绝（ValueError）", bad == 4, f"bad={bad}")
    # 备注原文尾部换行（旧对话框复制产物）不计入
    rec("①h", "备注原文尾部 \\r\\n 被忽略",
        cn("   董事减持\r\n", "观察") == "   观察 董事减持",
        repr(cn("   董事减持\r\n", "观察")))
    # js_len：BMP / ASCII 计 1，扩展区（>0xFFFF）计 2
    rec("①i", "js_len 按 JS String.length 口径（扩展区字符算 2）",
        N.js_len("abc") == 3 and N.js_len("汉字") == 2
        and N.js_len("😀") == 2 and N.js_len("a😀b") == 4,
        f"{N.js_len('abc')},{N.js_len('汉字')},{N.js_len('😀')}")
    # 450 边界：恰好 450 通过，451 抛 NoteOverflow 且不截断
    ok450 = cn("", "a" * 447) == "   " + "a" * 447          # 3 + 447 = 450
    over = None
    try:
        cn("", "a" * 448)                                    # 3 + 448 = 451
    except N.NoteOverflow as exc:
        over = exc
    rec("①j", "450 字上限：恰好 450 通过、451 抛 NoteOverflow（不截断）",
        ok450 and isinstance(over, N.NoteOverflow) and over.length == 451
        and "450" in str(over) and "原备注保留" in str(over),
        f"ok450={ok450} over={over!r}")
    # 已有长备注 + 新文字 → 合成超限：抛异常（绝不截断/挤掉旧文字）
    long_existing = "   泰" + "甲" * 444                     # 3 + 1 + 444 = 448
    ok_exact = cn(long_existing, "乙") == "   乙 " + "泰" + "甲" * 444  # 3+1+1+1+444=450
    raised = False
    try:
        cn(long_existing, "乙丙")                            # 451
    except N.NoteOverflow as exc:
        raised = exc.length == 451
    rec("①k", "旧备注很长时：合成 450 可写、451 抛 NoteOverflow（旧备注保留）",
        ok_exact and raised, f"ok_exact={ok_exact} raised={raised}")
    # 扩展区字符占 2：3 个空格 + 223 个 emoji(446) = 449 OK；224 个 = 451 超限
    ok_emoji = N.js_len(cn("", "😀" * 223)) == 449 and True
    emoji_over = False
    try:
        cn("", "😀" * 223 + "甲")                            # 449 + 1 = 450 OK
    except N.NoteOverflow:
        emoji_over = True
    emoji_over2 = False
    try:
        cn("", "😀" * 224)                                   # 448 + 3 = 451
    except N.NoteOverflow as exc:
        emoji_over2 = exc.length == 451
    rec("①l", "扩展区字符按 2 计（223 emoji+甲=450 可写，224 emoji=451 超限）",
        ok_emoji and not emoji_over and emoji_over2, f"{ok_emoji},{emoji_over},{emoji_over2}")


# ══════════════════════════════════════════════════════════════════════
# ② MCP 层（假 _mark_call / 假本机 HTTP 服务，不碰真实接口）
# ══════════════════════════════════════════════════════════════════════
class _FakeMCP(object):
    """最小假同花顺本机接口：TCP server，按脚本回 JSON 响应或直接断连。"""

    def __init__(self, script):
        self.script = list(script)       # bytes=响应 JSON；None=直接断开连接
        self.requests = []
        self._srv = socket.socket()
        self._srv.bind(("127.0.0.1", 0))
        self.port = self._srv.getsockname()[1]
        self._srv.listen(8)
        self._stop = False
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def _loop(self):
        while not self._stop:
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            try:
                conn.settimeout(2)
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                head, _sep, rest = data.partition(b"\r\n\r\n")
                length = 0
                for line in head.split(b"\r\n")[1:]:
                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":", 1)[1])
                while len(rest) < length:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    rest += chunk
                self.requests.append(head.decode("latin-1") + "\n" + rest.decode("utf-8", "replace"))
                item = self.script.pop(0) if self.script else b'{"jsonrpc":"2.0","id":1,"result":{}}'
                if item is None:
                    conn.close()
                    continue
                if isinstance(item, dict) and "raw" in item:   # 原样回包（P3-3 探针）
                    conn.sendall(item["raw"])
                    continue
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                             b"Content-Length: " + str(len(item)).encode() + b"\r\n"
                             b"Connection: close\r\n\r\n" + item)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def close(self):
        self._stop = True
        try:
            self._srv.close()
        except OSError:
            pass


def _ok_body(sc):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {
        "content": [{"type": "text", "text": json.dumps(sc, ensure_ascii=False)}],
        "structuredContent": sc}}, ensure_ascii=False).encode("utf-8")


def _fake_mark_call(marks=None, store=None, calls=None, set_result=None):
    """假 _mark_call：all 查询回 marks；按 key set 写 store；按 key 回读 store。"""
    store = {} if store is None else store
    calls = [] if calls is None else calls

    def _call(args, timeout=None):
        calls.append(dict(args))
        op = args.get("operation")
        if op == "get_mark_info":
            if args.get("all"):
                return {"marks": list(marks or []), "operation": "stock_mark"}
            key = str(args.get("codelist") or "")
            if key in store:
                return {"marks": [{"text": store[key]}], "operation": "stock_mark"}
            return {"marks": [], "operation": "stock_mark"}
        if op == "set_mark_info":
            if set_result is not None:
                return dict(set_result)
            store[str(args.get("codelist") or "")] = str(args.get("text") or "")
            return {"operation": "stock_mark", "success": True}
        return {"operation": "stock_mark"}

    return _call, calls, store


def test_mcp_layer():
    # ②a 代码 → market:code 映射（与 StockMark.xml 的 code 同构）
    cases = {
        "sz002475": "33:002475", "sh600900": "17:600900", "600900.SH": "17:600900",
        "hk00700": "177:HK0700", "00700.HK": "177:HK0700", "SOXL": "169:SOXL",
        "159316": "36:159316", "885700": "48:885700", "1A0001": "16:1A0001",
        "920001": "151:920001", "520500": "20:520500",
    }
    got = {c: N.pair_key(c)[0] for c in cases}
    rec("②a", "pair_key：系统代码 → market:code（A股/港股/美股/ETF/板块/北交所）",
        all(got[c] == want for c, want in cases.items()), str(got))

    # ②b resolve_mark：精确匹配 + 港股/字母代码宽松匹配 + 纯数字不跨市场
    marks = [
        {"code": "600900", "market": "17", "text": "   长江", "simpleText": "",
         "color": "#ff0000", "index": 2},
        {"code": "K81810", "market": "177", "text": "   港股K", "simpleText": "",
         "color": "#ff0000", "index": 0},
        {"code": "CN0Y", "market": "217", "text": "   中证", "simpleText": "",
         "color": "#ff0000", "index": 0},
        {"code": "NBI", "market": "UNSI", "text": "   纳指生科", "simpleText": "",
         "color": "#ff0000", "index": 0},
        {"code": "000001", "market": "17", "text": "   上证指数", "simpleText": "",
         "color": "#ff0000", "index": 0},
    ]
    k1, m1 = N.resolve_mark("sh600900", marks)
    k2, m2 = N.resolve_mark("hk81810", marks)
    k3, m3 = N.resolve_mark("CN0Y", marks)
    k4, m4 = N.resolve_mark("NBI", marks)
    k5, m5 = N.resolve_mark("sz000001", marks)          # 只有 17:000001（沪指）时不误配
    k6, m6 = N.resolve_mark("sz002475", marks)
    rec("②b", "resolve_mark：精确匹配 / 港股 K 写法与字母代码宽松匹配 / 纯数字不跨市场",
        k1 == "17:600900" and m1 is not None
        and k2 == "177:K81810" and m2 is not None
        and k3 == "217:CN0Y" and m3 is not None
        and k4 == "UNSI:NBI" and m4 is not None
        and k5 == "33:000001" and m5 is None
        and k6 == "33:002475" and m6 is None,
        f"{k1},{k2},{k3},{k4},{k5},{k6}")

    # ②c write_one：空备注 → 三空格+文字；参数含 codelist/marktype/simpleText/color；回读校验
    fake, calls, store = _fake_mark_call(marks=[], store={})
    restore = _shadow(N, _mark_call=fake)
    try:
        st, reason = N.write_one("sh600900", "观察", marks=[])
        sets = [c for c in calls if c.get("operation") == "set_mark_info"]
        rec("②c", "write_one 空备注：codelist=17:600900 + 三空格文字 + 回读一致 → written",
            st == "written" and reason == ""
            and len(sets) == 1 and sets[0].get("codelist") == "17:600900"
            and sets[0].get("marktype") == 1 and sets[0].get("text") == "   观察"
            and sets[0].get("simpleText") == "" and sets[0].get("color") == "#ff0000"
            and "index" not in sets[0]                    # 不带 index：客户端自动保留原数字标记
            and len([c for c in calls if c.get("operation") == "get_mark_info"]) == 1,
            f"st={st} reason={reason} sets={sets}")
    finally:
        restore()

    # ②d write_one：已有备注 → 插前；保留原 simpleText/color
    marks_d = [{"code": "600900", "market": "17", "text": "   董事减持", "simpleText": "减",
                "color": "#00ff00", "index": 5}]
    fake, calls, store = _fake_mark_call(marks=marks_d, store={"17:600900": "   董事减持"})
    restore = _shadow(N, _mark_call=fake)
    try:
        st, reason = N.write_one("sh600900", " 观察\n", marks=marks_d)
        sets = [c for c in calls if c.get("operation") == "set_mark_info"]
        rec("②d", "write_one 已有备注：插在最前（前导+文字+空格+原正文），沿用原 simpleText/color",
            st == "written" and sets and sets[0].get("text") == "   观察 董事减持"
            and sets[0].get("simpleText") == "减" and sets[0].get("color") == "#00ff00",
            f"st={st} reason={reason} sets={sets}")
    finally:
        restore()

    # ②e 超 450 字 → skipped 且不调用 set（原备注保留）
    long_txt = "   泰" + "甲" * 444
    marks_e = [{"code": "600900", "market": "17", "text": long_txt, "simpleText": "",
                "color": "#ff0000", "index": 0}]
    fake, calls, _store = _fake_mark_call(marks=marks_e, store={"17:600900": long_txt})
    restore = _shadow(N, _mark_call=fake)
    try:
        st, reason = N.write_one("sh600900", "乙丙", marks=marks_e)
        rec("②e", "write_one 合成超 450 字 → skipped 且不发 set（原备注保留）",
            st == "skipped" and "450" in reason
            and not [c for c in calls if c.get("operation") == "set_mark_info"],
            f"st={st} reason={reason} calls={calls}")
    finally:
        restore()

    # ②f 失败分支：set 抛错 / success=false / 回读不一致 → failed
    def boom(args, timeout=None):
        raise N.ThsNoteError("未能连接同花顺本机接口（127.0.0.1:9500）")

    restore = _shadow(N, _mark_call=boom)
    try:
        st1, r1 = N.write_one("sh600900", "观察", marks=[])
    finally:
        restore()
    fake2, _c2, _s2 = _fake_mark_call(marks=[], set_result={"success": False})
    restore = _shadow(N, _mark_call=fake2)
    try:
        st2, r2 = N.write_one("sh600900", "观察", marks=[])
    finally:
        restore()

    def mismatch(args, timeout=None):
        if args.get("operation") == "set_mark_info":
            return {"success": True}
        return {"marks": [{"text": "   别的文字"}]}

    restore = _shadow(N, _mark_call=mismatch)
    try:
        st3, r3 = N.write_one("sh600900", "观察", marks=[])
    finally:
        restore()
    rec("②f", "write_one 失败分支：抛错 / success=false / 回读不一致 均记 failed",
        st1 == "failed" and "未能连接" in r1
        and st2 == "failed" and "success=false" in r2
        and st3 == "failed" and "回读不一致" in r3,
        f"{st1}:{r1} | {st2}:{r2} | {st3}:{r3}")

    # ②g _mark_call 解析：structuredContent / content 文本 / isError / JSON-RPC error
    r_ok = {"result": {"structuredContent": {"marks": [], "operation": "stock_mark"}}}
    r_txt = {"result": {"content": [{"type": "text",
                                     "text": "{\"marks\":[{\"text\":\"   A\"}]}"}]}}
    r_err = {"result": {"isError": True,
                        "content": [{"type": "text", "text": "missing required param: operation"}]}}
    r_rpc = {"error": {"code": -32700, "message": "Invalid JSON"}}
    seq = [r_ok, r_txt, r_err, r_rpc]
    restore = _shadow(N, _mcp_rpc=lambda method, params=None, timeout=None: seq.pop(0))
    try:
        a = N._mark_call({"operation": "get_mark_info"})
        b = N._mark_call({"operation": "get_mark_info"})
        e1 = e2 = ""
        try:
            N._mark_call({"operation": "x"})
        except N.ThsNoteError as exc:
            e1 = str(exc)
        try:
            N._mark_call({"operation": "x"})
        except N.ThsNoteError as exc:
            e2 = str(exc)
        rec("②g", "_mark_call：structuredContent / content 文本 解析；isError 与 JSON-RPC error 抛 ThsNoteError",
            a.get("marks") == [] and b.get("marks") == [{"text": "   A"}]
            and "missing required param" in e1 and "Invalid JSON" in e2,
            f"{a} | {b} | {e1} | {e2}")
    finally:
        restore()

    # ②h 裸 socket 协议层：POST / + Connection: close + 无 Accept-Encoding；首连断连后重试成功
    srv = _FakeMCP([None, _ok_body({"operation": "stock_mark", "success": True})])
    old_port = os.environ.get("THS_MCP_PORT")
    os.environ["THS_MCP_PORT"] = str(srv.port)
    try:
        # 先发 RPC：首连被服务端直接断连（脚本 None）→ 必须重试到第二次才成功
        sc = N._mark_call({"operation": "set_mark_info", "codelist": "17:600900",
                           "marktype": 1, "text": "   测试", "simpleText": "", "color": "#ff0000"})
        reqs = [r for r in srv.requests if r.startswith("POST ")]
        avail = N.client_available()          # 纯连通探测（不发请求）
    finally:
        if old_port is None:
            os.environ.pop("THS_MCP_PORT", None)
        else:
            os.environ["THS_MCP_PORT"] = old_port
        srv.close()
    # 停服后不可用：指向一个确定没人监听的临时端口（bind 后立即 close）
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    free_port = probe.getsockname()[1]
    probe.close()
    os.environ["THS_MCP_PORT"] = str(free_port)
    try:
        avail_after = N.client_available()
    finally:
        if old_port is None:
            os.environ.pop("THS_MCP_PORT", None)
        else:
            os.environ["THS_MCP_PORT"] = old_port
    rec("②h", "裸 socket 协议：POST /、Connection: close、不带 Accept-Encoding；断连重试后成功；停服后不可用",
        avail is True and sc.get("success") is True and len(reqs) == 2
        and reqs[0].startswith("POST / HTTP/1.1")
        and "Connection: close" in reqs[0] and "Accept-Encoding" not in reqs[0]
        and "tools/call" in reqs[-1] and "stock_mark" in reqs[-1] and "17:600900" in reqs[-1]
        and avail_after is False,
        f"avail={avail} sc={sc} n={len(reqs)} after={avail_after}")

    # ②i 同花顺若改用 Transfer-Encoding: chunked（P3-3）：能正确解出 JSON
    body = _ok_body({"marks": [{"code": "600900", "text": "  分块"}],
                     "operation": "stock_mark"})
    pieces = [body[:17], body[17:63], body[63:]]
    chunked = b"".join(
        hex(len(p))[2:].encode() + b"\r\n" + p + b"\r\n" for p in pieces if p)
    raw_chunked = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                   b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                   + chunked + b"0\r\n\r\n")
    srv = _FakeMCP([{"raw": raw_chunked}])
    old_port = os.environ.get("THS_MCP_PORT")
    os.environ["THS_MCP_PORT"] = str(srv.port)
    got_chunked = {}
    chunk_err = ""
    try:
        got_chunked = N._mark_call({"operation": "get_mark_info", "all": True})
    except Exception as exc:                    # noqa: BLE001
        chunk_err = f"{type(exc).__name__}: {exc}"
    finally:
        if old_port is None:
            os.environ.pop("THS_MCP_PORT", None)
        else:
            os.environ["THS_MCP_PORT"] = old_port
        srv.close()
    rec("②i", "chunked 响应（Transfer-Encoding: chunked）正确解码",
        not chunk_err and got_chunked.get("marks") == [{"code": "600900", "text": "  分块"}],
        f"err={chunk_err!r} got={got_chunked}")

    # ②j 非 2xx 状态（P3-3）：给可定位原因（HTTP 500），重试 3 次后抛 ThsNoteError
    raw_500 = (b"HTTP/1.1 500 Internal Server Error\r\nContent-Type: text/plain\r\n"
               b"Content-Length: 11\r\nConnection: close\r\n\r\nserver down")
    srv = _FakeMCP([{"raw": raw_500}, {"raw": raw_500}, {"raw": raw_500}])
    os.environ["THS_MCP_PORT"] = str(srv.port)
    err_500 = ""
    try:
        N._mark_call({"operation": "get_mark_info", "all": True})
    except N.ThsNoteError as exc:
        err_500 = str(exc)
    finally:
        if old_port is None:
            os.environ.pop("THS_MCP_PORT", None)
        else:
            os.environ["THS_MCP_PORT"] = old_port
        srv.close()
    rec("②j", "非 2xx 响应给出 HTTP 状态原因（HTTP 500），不再只显示格式异常",
        "HTTP 500" in err_500 and "未能连接" in err_500,
        f"err={err_500!r}")


# ══════════════════════════════════════════════════════════════════════
# ③ 任务层状态机（writer 注入，不碰真实接口）
# ══════════════════════════════════════════════════════════════════════
def _reset_status():
    with N._lock:
        N._status.update(state="idle", total=0, done=0, written=0, skipped=0,
                         failed=0, errors=[], addition="")


def _wait_done(timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = N.get_status()
        if st["state"] == "done":
            return st
        time.sleep(0.01)
    return N.get_status()


def test_task_layer():
    _reset_status()
    # 拒绝分支：空文字 / 空代码 / 本机接口不在线
    r_empty = N.start_task(["600519.SH"], "   ", writer=lambda c, a: ("written", ""))
    r_codes = N.start_task([], "观察", writer=lambda c, a: ("written", ""))
    restore = _shadow(N, client_available=lambda: False)
    try:
        r_offline = N.start_task(["600519.SH"], "观察")
        avail_offline = N.client_available()
    finally:
        restore()
    rec("③a", "空文字 / 空代码 / 本机接口不在线 均拒绝启动",
        r_empty.get("ok") is False and "文字内容为空" in r_empty.get("error", "")
        and r_codes.get("ok") is False and "没有需要写备注的标的" in r_codes.get("error", "")
        and r_offline.get("ok") is False and "本机接口" in r_offline.get("error", "")
        and avail_offline is False,
        f"{r_empty} {r_codes} {r_offline}")
    rec("③b", "client_available() 返回 bool（不抛异常）",
        isinstance(N.client_available(), bool))

    # 计数与错误明细
    _reset_status()
    calls = []

    def fake_writer(code, addition):
        calls.append((code, addition))
        if code == "600519.SH":
            return ("written", "")
        if code == "000001.SZ":
            return ("skipped", "备注 451 字，超过上限 450 字，未写入（原备注保留）")
        return ("failed", "未能连接同花顺本机接口（127.0.0.1:9500）")

    r = N.start_task(["600519.SH", "000001.SZ", "300750.SZ", "  "], " 周线\n突破 ", writer=fake_writer)
    st = _wait_done()
    rec("③c", "逐只计数：written/skipped/failed + 跳过空代码 + 文字折单行",
        r == {"ok": True} and st["state"] == "done" and st["total"] == 3
        and st["done"] == 3 and st["written"] == 1 and st["skipped"] == 1
        and st["failed"] == 1 and st["addition"] == "周线 突破"
        and calls == [("600519.SH", "周线 突破"), ("000001.SZ", "周线 突破"),
                      ("300750.SZ", "周线 突破")]
        and st["errors"] == ["000001.SZ: 备注 451 字，超过上限 450 字，未写入（原备注保留）",
                             "300750.SZ: 未能连接同花顺本机接口（127.0.0.1:9500）"],
        f"r={r} st={st} calls={calls}")

    # writer 抛异常 → failed，任务不中断
    _reset_status()

    def boom_writer(code, addition):
        if code == "600519.SH":
            raise RuntimeError("boom")
        return ("written", "")

    N.start_task(["600519.SH", "000001.SZ"], "观察", writer=boom_writer)
    st = _wait_done()
    rec("③d", "writer 抛异常：记 failed 并继续下一只；未知状态归一为 failed",
        st["written"] == 1 and st["failed"] == 1
        and any("RuntimeError: boom" in e for e in st["errors"]),
        str(st))

    _reset_status()

    def weird_writer(code, addition):
        return ("oops", "???")

    N.start_task(["600519.SH"], "观察", writer=weird_writer)
    st = _wait_done()
    rec("③e", "writer 返回未知状态 → failed（不静默吞掉）",
        st["failed"] == 1 and any("未知状态 oops" in e for e in st["errors"]), str(st))

    # 并发互斥
    _reset_status()
    started = threading.Event()
    release = threading.Event()

    def slow_writer(code, addition):
        started.set()
        release.wait(3)
        return ("written", "")

    r1 = N.start_task(["600519.SH"], "甲", writer=slow_writer)
    started.wait(1.5)
    r2 = N.start_task(["000001.SZ"], "乙", writer=slow_writer)
    release.set()
    st = _wait_done()
    rec("③f", "并发互斥：running 时拒绝第二个任务（提示等它结束）",
        r1 == {"ok": True} and r2.get("ok") is False
        and "已有备注写入任务" in r2.get("error", "")
        and st["written"] == 1 and st["total"] == 1 and st["addition"] == "甲",
        f"r1={r1} r2={r2} st={st}")

    # get_status 返回副本
    _reset_status()
    N.start_task(["600519.SH"], "甲", writer=lambda c, a: ("skipped", "原因X"))
    _wait_done()
    snap = N.get_status()
    snap["errors"].append("被外部改掉")
    snap["state"] = "hacked"
    snap2 = N.get_status()
    rec("③g", "get_status 返回副本（外部改快照不影响内部状态）",
        snap2["errors"] == ["600519.SH: 原因X"] and snap2["state"] == "done",
        str(snap2))

    # ③h 默认写入器（writer=None）：只拉一次全量标记，逐只 set + 回读
    _reset_status()
    marks_h = [{"code": "600900", "market": "17", "text": "   旧备注", "simpleText": "",
                "color": "#ff0000", "index": 3}]
    fake, calls_h, store_h = _fake_mark_call(marks=marks_h, store={"17:600900": "   旧备注"})
    restore = _shadow(N, client_available=lambda: True, _mark_call=fake)
    try:
        r = N.start_task(["sh600900", "sz002475"], "新")
        st = _wait_done()
    finally:
        restore()
    all_reads = [c for c in calls_h if c.get("operation") == "get_mark_info" and c.get("all")]
    sets_h = [c for c in calls_h if c.get("operation") == "set_mark_info"]
    rec("③h", "默认写入器：全量标记只读一次；两只分别 set+回读；有旧备注的插前、空备注加三空格",
        r.get("ok") is True and st["written"] == 2 and st["failed"] == 0
        and len(all_reads) == 1 and len(sets_h) == 2
        and store_h.get("17:600900") == "   新 旧备注"
        and store_h.get("33:002475") == "   新"
        and len(calls_h) == 5,
        f"r={r} st={st} n_all={len(all_reads)} sets={sets_h} store={store_h} calls={len(calls_h)}")

    # ③i 任务异常兜底也遵守 _MAX_ERRORS 上限（P3-3）
    _reset_status()

    class _BadEq(object):
        def __eq__(self, other):
            raise RuntimeError("eq boom")

        def __hash__(self):
            return 0

    def _bad_eq_writer(code, addition):
        return _BadEq(), "x"

    with N._lock:
        N._status.update(state="running", total=1, done=0, written=0, skipped=0,
                         failed=0, errors=[f"e{i}" for i in range(N._MAX_ERRORS)],
                         addition="x")
    N._run_task(["a"], "x", _bad_eq_writer)
    st_i = N.get_status()
    rec("③i", "任务异常兜底也守 _MAX_ERRORS（已有 10 条时不再追加第 11 条）",
        st_i["state"] == "done" and len(st_i["errors"]) == N._MAX_ERRORS,
        f"state={st_i['state']} errors={len(st_i['errors'])}")


# ══════════════════════════════════════════════════════════════════════
# ④ AppScan.zxg_save 接线（打桩，不建网络/不碰客户端）
# ══════════════════════════════════════════════════════════════════════
def test_zxg_wiring():
    seen_tasks = []
    task_ret = {"ok": True, "error": ""}

    def fake_start_task(codes, addition, writer=None):
        seen_tasks.append((list(codes), addition))
        return dict(task_ret)

    stubs = _shadow(
        _scan.app_data, save_to_zxg_blk=lambda codes, live=False: len(codes))
    m_restore = _shadow(
        _scan._m, _THS_CLOUD_AVAILABLE=True,
        save_scan_to_ths_cloud=lambda codes: {"added": list(codes), "skipped": [],
                                              "failed": []})
    note_restore = _shadow(N, start_task=fake_start_task)
    try:
        # 带文字：启动后台任务 + 原样透传（codes/文字去首尾）
        seen_tasks.clear()
        task_ret.update(ok=True, error="")
        res, code = _scan.zxg_save("600519.SH, 000001.SZ", note="  观察 ")
        rec("④a", "zxg_save(note=文字)：保存成功后启动备注任务并原样透传",
            code == 200 and res.get("ok") is True and res.get("note_started") is True
            and res.get("note_error") == "" and res.get("tdx_saved") == 2
            and res.get("ths_saved") == 2
            and seen_tasks == [(["600519.SH", "000001.SZ"], "观察")],
            f"res={res} seen={seen_tasks}")

        # 空文字：保持旧行为，不碰 AppThsNote
        seen_tasks.clear()
        res, code = _scan.zxg_save("600519.SH")
        rec("④b", "zxg_save() 旧签名 / 空 note：不启动备注任务（旧行为不变）",
            code == 200 and res.get("ok") is True and res.get("note_started") is False
            and res.get("note_error") == "" and seen_tasks == [],
            f"res={res} seen={seen_tasks}")

        # 任务启动失败：保存仍成功，原因落 note_error
        seen_tasks.clear()
        task_ret.update(ok=False, error="未检测到同花顺本机接口（127.0.0.1:9500）：请先启动并登录同花顺客户端")
        res, code = _scan.zxg_save("600519.SH", note="观察")
        rec("④c", "备注任务启动失败：保存主流程不受影响，原因落 note_error",
            code == 200 and res.get("ok") is True and res.get("note_started") is False
            and "未检测到" in res.get("note_error", "") and res.get("tdx_saved") == 1,
            f"res={res}")

        # start_task 抛异常同样兜住
        def raise_start(codes, addition, writer=None):
            raise RuntimeError("start boom")

        note_restore()
        note_restore = _shadow(N, start_task=raise_start)
        res, code = _scan.zxg_save("600519.SH", note="观察")
        rec("④d", "start_task 抛异常：兜住为 note_error，保存仍返回 200",
            code == 200 and res.get("note_started") is False
            and "RuntimeError: start boom" in res.get("note_error", ""),
            f"res={res}")

        # zxg_note_status 合并 available
        note_restore()
        note_restore = _shadow(
            N,
            get_status=lambda: {"state": "running", "total": 3, "done": 1,
                                "written": 1, "skipped": 0, "failed": 0,
                                "errors": [], "addition": "观察"},
            client_available=lambda: True)
        st = _scan.zxg_note_status()
        rec("④e", "zxg_note_status 合并 available（running 状态透传）",
            st.get("state") == "running" and st.get("available") is True
            and st.get("total") == 3 and st.get("done") == 1, str(st))

        # 异常兜底
        def raise_status():
            raise RuntimeError("status boom")

        note_restore()
        note_restore = _shadow(N, get_status=raise_status)
        st = _scan.zxg_note_status()
        rec("④f", "zxg_note_status 异常兜底（回 idle 结构 + error）",
            st.get("state") == "idle" and st.get("available") is False
            and "status boom" in st.get("error", ""), str(st))
    finally:
        note_restore()
        m_restore()
        stubs()


# ══════════════════════════════════════════════════════════════════════
# ⑤ 路由与前端契约（静态：与 phase3/phase6/前端冒烟 互补的意图断言）
# ══════════════════════════════════════════════════════════════════════
def test_contracts():
    def _read(rel):
        with open(os.path.join(_REPO_ROOT, rel), encoding="utf-8") as f:
            return f.read().replace("\r\n", "\n")

    api = _read("FrontAPI.py")
    rec("⑤a", "FrontAPI：POST 带 note 参数 + 新增 GET 备注进度路由",
        '@router.get("/api/stocks/scan/save/zxg/note")' in api
        and 'note: str = Query("")' in api
        and "orch.zxg_save, codes, note" in api
        and "orch.zxg_note_status" in api)
    orch = _read("App/AppOrch.py")
    rec("⑤b", "AppOrch 导出 zxg_note_status（import + __all__）",
        "zxg_note_status" in orch and '"zxg_note_status"' in orch)
    html = _read("Frontend/app.html")
    js = _read("Frontend/app.js")
    rec("⑤c", "前端：备注对话框 DOM + 保存先弹框、确认才提交、进度轮询",
        'id="ths-note-dialog"' in html and 'id="ths-note-input"' in html
        and 'onkeydown="thsNoteDialogKeydown(event)"' in html
        and "window.thsNoteDialogConfirm = function()" in js
        and "window.thsNoteDialogCancel = function()" in js
        and "window.thsNoteDialogKeydown = function(ev)" in js
        and "function _doScanSave(codes, note)" in js
        and '"/api/stocks/scan/save/zxg/note"' in js
        and 'saveUrl += "&note="' in js)
    rec("⑤d", "app.html 的备注对话框含 450 字与两种写入规则提示",
        "450 字" in html and "三个空格" in html and "插在最前面" in html)
    mod = _read("App/AppThsNote.py")
    rec("⑤e", "实现契约：本机接口 127.0.0.1:9500 + stock_mark；不再有桌面自动化（无 win32/鼠标键盘）",
        "127.0.0.1:9500" in mod and "stock_mark" in mod and "StockMark.xml" in mod
        and "win32" not in mod and "5~9 秒" not in js)


def _safe(name, fn):
    try:
        fn()
    except Exception as e:                              # noqa: BLE001
        import traceback
        traceback.print_exc()
        rec("!!", f"{name} 异常中断: {type(e).__name__}: {e}", False)


_safe("compose", test_compose)
_safe("mcp_layer", test_mcp_layer)
_safe("task_layer", test_task_layer)
_safe("zxg_wiring", test_zxg_wiring)
_safe("contracts", test_contracts)

failed = [r for r in _RESULTS if not r[2]]
print("\n" + "=" * 64)
print(f"共 {len(_RESULTS)} 项，通过 {len(_RESULTS) - len(failed)}，失败 {len(failed)}")
for tag, name, _ok in failed:
    print(f"  ✗ {tag} {name}")
print("=" * 64)
sys.exit(1 if failed else 0)
