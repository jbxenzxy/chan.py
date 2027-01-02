# -*- coding: utf-8 -*-
"""同花顺→通达信自选股同步：自动登录 + 通达信客户端即时刷新（2027-01-02）

背景：
  ⑴ `Script/ths_sync_to_tdx.py` 原实现构造 `CThsCloudZxg(cookie_file=None)` 只读
     缓存不校验，`check_login()` 失败即打印「请更新 Cookie」退出 —— 没接上项目
     已有的三级 Cookie 自动获取链路（`ThsCookieSource.ensure_cookie`）。
  ⑵ 同步只写 `zxg.blk` 文件，运行中的通达信客户端不重读该文件，必须重启才能
     看到新标的；实际客户端本机监听量化网关 127.0.0.1:17709，经
     clear_sector + send_user_block 写入 ZXG 板块后界面立即刷新。

本用例锁住（**全程打桩 / 本地假网关，不触碰真实通达信与自选股文件**）：
  ① 脚本自动登录范式：后台无登录态 → 自动弹登录窗口（force/allow_interactive/
     skip_browser）；缓存 Cookie 失效 → 强制重取并重试；全失败返回 None；
     显式 --cookie-file 失效直接失败、不触发自动获取。
  ② zxg.blk 行 ↔ 网关代码转换：A 股/北交所/港股/美股全通；港股指数 .HI、
     美股指数 .WI、TDX 重写后的 49# 港股行同样可映射；未知行返回 None。
  ③ 网关客户端（假 HTTP 网关）：replace=clear+send+回读校验；append 跳过已存在
     且保持原顺序；.OT/.HK 归一（03441 实时列表 .OT、入参 .HK，失败恢复时 .OT
     转回 .HK 再发）；写入失败自动恢复原列表并抛 TdxGatewayError；端口关闭不可用。
  ④ AppData.sync_zxg_blk(live=True)：替换/追加走网关即时刷新；港股/美股指数经
     .HI/.WI 走网关（不再回退）；网关不可用 / 自定义路径 / 含未知行时回退直接
     写文件且不触碰网关；保留指数排在最前。
  ⑤ 脚本 main 端到端接线：同花顺返回的标的经 live 路径写入假网关（clear→send），
     保留的标准指数/私有指数在前，顺序正确。
  ⑥ 面板「保存到自选」路径：AppScan.zxg_save 调 save_to_zxg_blk(live=True)，
     经网关纯追加（绝不 clear）、已存在的代码不重发、文件已有但客户端缺失时
     仍补齐；港股指数经 .HI 追加、03441 按 .OT/.HK 归一；网关不可用/默认
     live=False 时保持写文件兜底。
  ⑦ 评审 P3-1：网关 RPC 阻塞期间不持 _user_store_lock / zxg.blk.lock（其他
     自选文件读写不被堵），网关写操作之间仍由独立 .gw.lock 串行；④h / ⑥h
     用阻塞的 send_user_block 实测锁可获取、文件已先落盘。

运行：python Test/test_ths_sync_live_refresh.py     # 非 0 退出即失败
"""
import contextlib
import importlib.util
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)
import _stub_env                                        # noqa: E402
_stub_env.install()
sys.path.insert(0, _REPO_ROOT)

from App import AppData as AD                           # noqa: E402
from App.AppData import app_data                        # noqa: E402
from App import AppTdxGateway as GW                     # noqa: E402
from DataAPI import ThsCloudZxgAPI as ZxgMod            # noqa: E402
from DataAPI import ThsCookieSource as SrcMod           # noqa: E402

_RESULTS = []


def rec(tag, name, ok, detail=""):
    _RESULTS.append((tag, name, bool(ok)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {tag} {name}")
    if detail:
        print(f"         {detail}")


# ── 本地假通达信量化网关（HTTP）────────────────────────────────────────
class _GWState:
    def __init__(self, initial=None):
        self.live = list(initial or [])
        self.calls = []
        self.lock = threading.Lock()
        self.fail_codes = set()
        self.block = None      # threading.Event：非空时 send_user_block 阻塞到 set（P3-1 探针）


def _start_fake_gateway(initial=None):
    state = _GWState(initial)

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):                   # 静默，不污染测试输出
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n)
            try:
                req = json.loads(raw.decode("utf-8"))
                method = req.get("method")
                params = req.get("params") or {}
                with state.lock:
                    state.calls.append((method, dict(params)))
                    if method == "get_stock_list_in_sector":
                        out = {"id": 1, "result": {"Value": list(state.live)}}
                    elif method == "clear_sector":
                        state.live = []
                        out = {"id": 1, "result": {"ErrorId": "0", "Msg": "清空成功"}}
                    elif method == "send_user_block":
                        codes = list(params.get("stock_list") or [])
                        if state.block is not None:          # P3-1：模拟网关慢响应
                            state.block.wait(5.0)
                        # 与真实网关一致：整批拒绝；.OT 不可作入参（codestr error）
                        if any(c in state.fail_codes or c.endswith(".OT") for c in codes):
                            out = {"id": 1, "result": {"ErrorId": "2", "Msg": "codestr error"}}
                        else:
                            for c in codes:
                                # 真实客户端把 03441.HK 归类为 03441.OT 显示
                                stored = "03441.OT" if c == "03441.HK" else c
                                if stored in state.live:
                                    state.live.remove(stored)
                                state.live.append(stored)
                            out = {"id": 1, "result": {"ErrorId": "0",
                                                       "Msg": "Add User Block Completed"}}
                    else:
                        out = {"id": 1, "result": {"ErrorId": "1", "Msg": "unknown method"}}
            except Exception as e:                      # noqa: BLE001
                out = {"error": str(e)}
            body = json.dumps(out, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, state


@contextlib.contextmanager
def _env_port(port):
    old_port = os.environ.get("TDX_GATEWAY_PORT")
    old_host = os.environ.get("TDX_GATEWAY_HOST")
    os.environ["TDX_GATEWAY_PORT"] = str(port)
    os.environ.pop("TDX_GATEWAY_HOST", None)
    try:
        yield
    finally:
        if old_port is None:
            os.environ.pop("TDX_GATEWAY_PORT", None)
        else:
            os.environ["TDX_GATEWAY_PORT"] = old_port
        if old_host is not None:
            os.environ["TDX_GATEWAY_HOST"] = old_host


@contextlib.contextmanager
def _fake_gateway(initial=None):
    srv, state = _start_fake_gateway(initial)
    try:
        with _env_port(srv.server_address[1]):
            yield state
    finally:
        srv.shutdown()
        srv.server_close()


def _closed_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ── 临时通达信目录（只读代理 AppData.app_config，绝不碰真实目录）─────────
class _CfgProxy:
    def __init__(self, real, **override):
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "_over", override)

    def __getattr__(self, name):
        over = object.__getattribute__(self, "_over")
        if name in over:
            return over[name]
        return getattr(object.__getattribute__(self, "_real"), name)


@contextlib.contextmanager
def _tmp_tdx():
    tmp = tempfile.mkdtemp(prefix="ths_sync_live_")
    old_cfg = AD.app_config
    AD.app_config = _CfgProxy(old_cfg, tdx_install_dir=tmp)
    try:
        blk_dir = os.path.join(tmp, "T0002", "blocknew")
        os.makedirs(blk_dir, exist_ok=True)
        yield tmp, os.path.join(blk_dir, "zxg.blk")
    finally:
        AD.app_config = old_cfg
        shutil.rmtree(tmp, ignore_errors=True)


def _write_blk(path, lines):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="gbk", newline="") as f:
        f.write("\r\n".join(lines) + "\r\n")


def _read_blk(path):
    with open(path, "r", encoding="gbk") as f:
        return [ln.strip() for ln in f if ln.strip()]


def _load_script():
    path = os.path.join(_REPO_ROOT, "Script", "ths_sync_to_tdx.py")
    spec = importlib.util.spec_from_file_location("ths_sync_to_tdx_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_SCRIPT = _load_script()


# ══════════════════════════════════════════════════════════════════════
# ① 脚本自动登录范式（打桩 ensure_cookie / CThsCloudZxg）
# ══════════════════════════════════════════════════════════════════════
def _run_connect(ensure_seq, login_map, cookie_file=None):
    calls = []

    def fake_ensure(*args, **kwargs):
        calls.append({"args": args, "kwargs": dict(kwargs)})
        item = ensure_seq.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    class FakeZxg:
        def __init__(self, cookie=None, cookie_file=None):
            self.cookie = cookie
            self.cookie_file = cookie_file

        def check_login(self, force=False):
            return login_map.get(self.cookie, True)

    old_ensure, old_cls = SrcMod.ensure_cookie, ZxgMod.CThsCloudZxg
    SrcMod.ensure_cookie, ZxgMod.CThsCloudZxg = fake_ensure, FakeZxg
    try:
        api = _SCRIPT._connect_ths_api(cookie_file)
    finally:
        SrcMod.ensure_cookie, ZxgMod.CThsCloudZxg = old_ensure, old_cls
    return api, calls


def test_auto_login():
    # A. 后台无可用登录态 → 自动弹登录窗口，登录成功返回该 Cookie
    seq = [SrcMod.ThsCookieUnavailable("无可用登录态", ["file: 过期"]), ("CK_A", "login")]
    api, calls = _run_connect(seq, {"CK_A": True})
    ok_a = (api is not None and api.cookie == "CK_A" and len(calls) == 2)
    kw0 = calls[0]["kwargs"] if calls else {}
    kw1 = calls[1]["kwargs"] if len(calls) > 1 else {}
    ok_a2 = (kw0.get("force", False) is False and kw0.get("allow_interactive", False) is False
             and kw1.get("force") is True and kw1.get("allow_interactive") is True
             and kw1.get("skip_browser") is True)
    rec("①A", "后台无登录态 → 自动弹登录窗口（force/allow_interactive/skip_browser）",
        ok_a and ok_a2, f"api={getattr(api, 'cookie', None)} calls={len(calls)} kw1={kw1}")

    # B. 缓存 Cookie 校验失效 → 强制重取（弹窗）后重试成功
    seq = [("CK_OLD", "file"), ("CK_NEW", "login")]
    api, calls = _run_connect(seq, {"CK_OLD": False, "CK_NEW": True})
    kw1 = calls[1]["kwargs"] if len(calls) > 1 else {}
    rec("①B", "缓存 Cookie 失效 → 强制重取并重试（来源 login）",
        api is not None and api.cookie == "CK_NEW" and len(calls) == 2
        and kw1.get("force") is True and kw1.get("allow_interactive") is True,
        f"api={getattr(api, 'cookie', None)} calls={len(calls)}")

    # C. 两次取到的 Cookie 都校验失败 → 返回 None（调用方退出码 1，不抛异常）
    seq = [("CK_OLD", "file"), ("CK_FAIL", "login")]
    api, calls = _run_connect(seq, {"CK_OLD": False, "CK_FAIL": False})
    rec("①C", "重取后仍判失效 → 返回 None（明确失败不静默继续）",
        api is None and len(calls) == 2, f"api={api} calls={len(calls)}")

    # D. 自动登录不可用（网断/THS_AUTO_LOGIN=0 等）→ 抛出明细后返回 None
    seq = [SrcMod.ThsCookieUnavailable("无可用", ["file: 过期"]),
           SrcMod.ThsCookieUnavailable("失败", ["login: 已关闭或处于失败冷却期"])]
    api, calls = _run_connect(seq, {})
    rec("①D", "自动登录失败 → 返回 None（不抛 traceback）",
        api is None and len(calls) == 2, f"api={api} calls={len(calls)}")

    # E. 显式 --cookie-file 失效：直接失败，绝不走 ensure_cookie 自动通道
    seq = []
    api, calls = _run_connect(seq, {None: False}, cookie_file="explicit_cookie.txt")
    rec("①E", "显式 --cookie-file 失效 → 直接报错，不走自动获取",
        api is None and len(calls) == 0, f"api={api} ensure_calls={len(calls)}")


# ══════════════════════════════════════════════════════════════════════
# ② 行 ↔ 网关代码转换
# ══════════════════════════════════════════════════════════════════════
def test_code_conversion():
    conv = AD._zxg_line_to_gateway_code
    pairs = [
        ("1600519", "600519.SH"),
        ("0000001", "000001.SZ"),
        ("2920001", "920001.BJ"),
        ("31#00700", "00700.HK"),
        ("74#AAPL", "AAPL.US"),
        ("1000001", "000001.SH"),
        ("0399001", "399001.SZ"),
        ("1880008", "880008.SH"),
    ]
    bad = []
    for line, code in pairs:
        if conv(line) != code:
            bad.append(f"{line}->{conv(line)}!={code}")
        back = AD._code_to_zxg_line(code)
        if back != line:
            bad.append(f"roundtrip {code}->{back}!={line}")
    rec("②a", "8 类支持格式 行→网关代码→行 双向一致", not bad, "; ".join(bad[:5]))

    extra = [
        ("27#HZ5489", "HZ5489.HI"),
        ("27#HZ5017", "HZ5017.HI"),
        ("12#A_NBI", "A_NBI.WI"),
        ("49#03441", "03441.HK"),
    ]
    bad_extra = []
    for line, code in extra:
        if conv(line) != code:
            bad_extra.append(f"{line}->{conv(line)}!={code}")
    rec("②b", "港股/美股指数行与 49# 港股行 → .HI/.WI/.HK 网关代码",
        not bad_extra, "; ".join(bad_extra[:5]))

    rejects = ["0#000000", "", "31#", "74#", "27#", "12#"]
    wrong = [x for x in rejects if conv(x) is not None]
    rec("②c", "未知/残缺行 → None（决定回退，不误走网关）",
        not wrong, f"误转换={wrong}")


# ══════════════════════════════════════════════════════════════════════
# ③ 网关客户端（假 HTTP 网关）
# ══════════════════════════════════════════════════════════════════════
def test_gateway_client():
    with _fake_gateway([]) as state:
        avail = GW.gateway_available()
        GW.replace_user_block("ZXG", ["600519.SH", "000001.SZ"])
        live1 = list(state.live)
        methods1 = [c[0] for c in state.calls]
        rec("③a", "replace = 读取原列表 → clear → send → 回读校验",
            avail and live1 == ["600519.SH", "000001.SZ"]
            and "clear_sector" in methods1
            and methods1.index("clear_sector") < methods1.index("send_user_block"),
            f"live={live1} methods={methods1}")

        # append：已存在的不重发（重发会把该代码移到末尾，破坏原顺序）
        res = GW.append_user_block("ZXG", ["000001.SZ", "000002.SZ"])
        send_calls = [c for c in state.calls if c[0] == "send_user_block"]
        last_sent = send_calls[-1][1].get("stock_list") if send_calls else None
        rec("③b", "append 只发送缺失代码（已存在的 000001.SZ 不重发、顺序不变）",
            state.live == ["600519.SH", "000001.SZ", "000002.SZ"]
            and res.get("added") == ["000002.SZ"]
            and last_sent == ["000002.SZ"],
            f"live={state.live} added={res.get('added')} last_sent={last_sent}")

        # .OT/.HK 归一：03441 入参 03441.HK，实时列表显示 03441.OT；再次追加不重发
        res_ot = GW.append_user_block("ZXG", ["03441.HK"])
        n_sends = sum(1 for c in state.calls if c[0] == "send_user_block")
        res_ot2 = GW.append_user_block("ZXG", ["03441.HK"])
        n_sends2 = sum(1 for c in state.calls if c[0] == "send_user_block")
        rec("③b2", "03441.HK 入参归一为 .OT 显示；再次追加不重发",
            res_ot.get("added") == ["03441.HK"]
            and state.live == ["600519.SH", "000001.SZ", "000002.SZ", "03441.OT"]
            and res_ot2.get("added") == [] and n_sends == n_sends2,
            f"added={res_ot.get('added')}/{res_ot2.get('added')} "
            f"sends={n_sends}->{n_sends2} live={state.live}")

        # 写入失败 → 自动恢复原列表再抛错（原列表含 03441.OT，恢复须转回 .HK 再发）
        before = list(state.live)
        state.fail_codes = {"BAD.SH"}
        raised = False
        msg = ""
        try:
            GW.replace_user_block("ZXG", ["BAD.SH", "600519.SH"])
        except GW.TdxGatewayError as e:
            raised = True
            msg = str(e)
        state.fail_codes = set()
        rec("③c", "replace 写入失败 → 恢复原列表（含 .OT 转 .HK 回发）后抛错",
            raised and state.live == before and "恢复" in msg,
            f"raised={raised} live={state.live} msg={msg[:80]}")

        # 空列表 = 清空
        GW.replace_user_block("ZXG", [])
        rec("③d", "replace([]) 清空板块", state.live == [], f"live={state.live}")

    with _env_port(_closed_port()):
        avail2 = GW.gateway_available()
        raised2 = False
        try:
            GW.replace_user_block("ZXG", ["600519.SH"])
        except GW.TdxGatewayError:
            raised2 = True
        rec("③e", "端口关闭 → gateway_available False 且调用抛 TdxGatewayError",
            avail2 is False and raised2, f"available={avail2} raised={raised2}")


# ══════════════════════════════════════════════════════════════════════
# ④ AppData.sync_zxg_blk(live=True)
# ══════════════════════════════════════════════════════════════════════
def test_sync_live():
    # 4a. 替换模式：走网关，保留指数在前 + 新代码按序
    with _tmp_tdx() as (_tmp, blk), _fake_gateway(["999999.SH"]) as state:
        _write_blk(blk, ["1880008", "1000001", "1600000"])
        res = app_data.sync_zxg_blk(["600519.SH", "000002.SZ"], path=blk,
                                   append=False, live=True)
        rec("④a", "替换模式 live=True → 网关 clear+send 即时刷新（保留指数在前）",
            res.get("live") is True and res.get("written") == 2 and res.get("preserved") == 2
            and state.live == ["880008.SH", "000001.SH", "600519.SH", "000002.SZ"],
            f"res={res} live={state.live}")

    # 4b. 网关不可用 → 回退直接写文件（保留 + 新代码均按原格式落盘）
    with _tmp_tdx() as (_tmp, blk), _env_port(_closed_port()):
        _write_blk(blk, ["1880008", "1000001", "1600000"])
        res = app_data.sync_zxg_blk(["600519.SH"], path=blk, append=False, live=True)
        lines = _read_blk(blk)
        rec("④b", "网关不可用 → 回退写 zxg.blk（reason=gateway_unavailable）",
            res.get("live") is False and res.get("reason") == "gateway_unavailable"
            and lines == ["1880008", "1000001", "1600519"],
            f"res={res} lines={lines}")

    # 4c. 含港股/美股指数 → 网关支持 .HI/.WI，全程走网关即时刷新（不再回退）
    with _tmp_tdx() as (_tmp, blk), _fake_gateway(["880008.SH"]) as state:
        _write_blk(blk, ["1880008", "1000001"])
        res = app_data.sync_zxg_blk(["600519.SH", "HS2198.HK", "NBI.US"], path=blk,
                                   append=False, live=True)
        sends = [c[1].get("stock_list") for c in state.calls
                 if c[0] == "send_user_block"]
        want = ["880008.SH", "000001.SH", "600519.SH", "HZ5489.HI", "A_NBI.WI"]
        rec("④c", "含港股/美股指数 → 网关 .HI/.WI 写入并即时刷新（不回退写文件）",
            res.get("live") is True and res.get("reason") == ""
            and state.live == want and sends and sends[-1] == want
            and _read_blk(blk) == ["1880008", "1000001"],
            f"res={res} live={state.live} sends={sends} lines={_read_blk(blk)}")

    # 4d. 追加模式：只把新增代码送网关；已有代码不重发
    with _tmp_tdx() as (_tmp, blk), _fake_gateway(
            ["880008.SH", "000001.SH", "600519.SH"]) as state:
        _write_blk(blk, ["1880008", "1000001", "1600519"])
        res = app_data.sync_zxg_blk(["000002.SZ"], path=blk, append=True, live=True)
        sends = [c[1].get("stock_list") for c in state.calls
                 if c[0] == "send_user_block"]
        ok_append = (res.get("live") is True and res.get("written") == 1
                     and state.live == ["880008.SH", "000001.SH", "600519.SH", "000002.SZ"]
                     and sends and sends[-1] == ["000002.SZ"])
        rec("④d", "追加模式 live=True → 只发送新增代码，原顺序不变",
            ok_append, f"res={res} live={state.live} sends={sends}")

        # 追加的代码网关实时列表里已存在 → 不重复发送，仍判成功
        calls_before = len(state.calls)
        res2 = app_data.sync_zxg_blk(["600519.SH"], path=blk, append=True, live=True)
        new_sends = [c for c in state.calls[calls_before:] if c[0] == "send_user_block"]
        rec("④e", "追加已在网关列表中的代码 → 零 send 调用、不改变顺序",
            res2.get("live") is True and res2.get("written") == 1
            and state.live == ["880008.SH", "000001.SH", "600519.SH", "000002.SZ"]
            and not new_sends,
            f"res={res2} live={state.live} new_sends={new_sends}")

    # 4f. 自定义路径（--tdx-path 覆盖）→ 不走网关，直接写文件
    with _tmp_tdx() as (tmp, _blk), _fake_gateway(["880008.SH"]) as state:
        other = os.path.join(tmp, "custom", "zxg.blk")
        _write_blk(other, ["1880008"])
        res = app_data.sync_zxg_blk(["600519.SH"], path=other, append=False, live=True)
        rec("④f", "自定义路径 live=True → 不触碰网关（reason=custom_path）",
            res.get("live") is False and res.get("reason") == "custom_path"
            and state.calls == [] and _read_blk(other) == ["1880008", "1600519"],
            f"res={res} gw_calls={state.calls} lines={_read_blk(other)}")

    # 4g. 非 live 调用保持旧行为（不探测网关、返回 live=False）
    with _tmp_tdx() as (_tmp, blk), _fake_gateway([]) as state:
        _write_blk(blk, ["1880008"])
        res = app_data.sync_zxg_blk(["600519.SH"], path=blk)
        rec("④g", "默认 live=False → 仅写文件，零网关调用（旧调用方零影响）",
            res.get("live") is False and state.calls == []
            and _read_blk(blk) == ["1880008", "1600519"],
            f"res={res} gw_calls={state.calls}")

    # 4h. P3-1：网关 RPC 阻塞期间不持 _user_store_lock / zxg.blk.lock
    with _tmp_tdx() as (_tmp, blk), _fake_gateway(["880008.SH", "000001.SH"]) as state:
        _write_blk(blk, ["1880008", "1000001"])
        state.block = threading.Event()
        box = {}

        def _run_live():
            box["res"] = app_data.sync_zxg_blk(["600519.SH"], path=blk,
                                               append=False, live=True)

        th = threading.Thread(target=_run_live, daemon=True)
        th.start()
        deadline = time.time() + 3.0
        while time.time() < deadline and not any(
                c[0] == "send_user_block" for c in list(state.calls)):
            time.sleep(0.02)
        rpc_blocked = any(c[0] == "send_user_block" for c in list(state.calls))
        got_user_lock = app_data._user_store_lock.acquire(timeout=0.3)
        if got_user_lock:
            app_data._user_store_lock.release()
        file_lock_free = False
        try:
            with AD.file_lock(blk + ".lock", timeout=0.3):
                file_lock_free = True
        except TimeoutError:
            pass
        state.block.set()
        th.join(5.0)
        res = box.get("res") or {}
        rec("④h", "P3-1：网关 RPC 阻塞期间不持 _user_store_lock / zxg.blk.lock"
                  "（其他自选文件读写不被堵）；网关专用锁仍串行",
            rpc_blocked and got_user_lock and file_lock_free and not th.is_alive()
            and res.get("live") is True
            and state.live == ["880008.SH", "000001.SH", "600519.SH"],
            f"blocked={rpc_blocked} user_lock={got_user_lock} file_lock={file_lock_free} "
            f"alive={th.is_alive()} res={res} live={state.live}")


# ══════════════════════════════════════════════════════════════════════
# ⑤ 脚本 main 端到端接线
# ══════════════════════════════════════════════════════════════════════
def test_script_main():
    class _FakeApi:
        def get_self_stocks(self):
            return [
                {"code": "600519", "marketid": "17", "name": "贵州茅台"},
                {"code": "000002", "marketid": "33", "name": "万科A"},
            ]

    with _tmp_tdx() as (_tmp, blk), _fake_gateway(["880008.SH", "000001.SH"]) as state:
        _write_blk(blk, ["1880008", "1000001", "1600000"])
        old_connect = _SCRIPT._connect_ths_api
        old_argv = sys.argv
        _SCRIPT._connect_ths_api = lambda cookie_file=None: _FakeApi()
        sys.argv = ["ths_sync_to_tdx.py"]
        err = ""
        try:
            _SCRIPT.main()
        except SystemExit as e:
            err = f"SystemExit({e.code})"
        except Exception as e:                          # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
        finally:
            _SCRIPT._connect_ths_api = old_connect
            sys.argv = old_argv
        expected = ["880008.SH", "000001.SH", "600519.SH", "000002.SZ"]
        methods = [c[0] for c in state.calls]
        rec("⑤", "脚本 main：同花顺标的经网关写入 ZXG（保留指数在前 + 新代码按序）",
            not err and state.live == expected
            and "clear_sector" in methods and "send_user_block" in methods
            and methods.index("clear_sector") < methods.index("send_user_block"),
            f"err={err!r} live={state.live} methods={methods}")


# ══════════════════════════════════════════════════════════════════════
# ⑥ 面板「保存到自选」AppScan.zxg_save → save_to_zxg_blk(live=True)
# ══════════════════════════════════════════════════════════════════════
def test_panel_save_live():
    # 6a. 面板保存：经网关纯追加（绝不 clear），已存在的代码不重发、原顺序不变
    with _tmp_tdx() as (_tmp, blk), _fake_gateway(
            ["880008.SH", "000001.SH", "600519.SH"]) as state:
        _write_blk(blk, ["1880008", "1000001", "1600519"])
        added = app_data.save_to_zxg_blk(["600519.SH", "000002.SZ"], live=True)
        methods = [c[0] for c in state.calls]
        sends = [c[1].get("stock_list") for c in state.calls
                 if c[0] == "send_user_block"]
        rec("⑥a", "面板保存 live=True → 网关纯追加新增代码（无 clear、原顺序不变）",
            added == 1
            and state.live == ["880008.SH", "000001.SH", "600519.SH", "000002.SZ"]
            and "clear_sector" not in methods and sends == [["000002.SZ"]]
            and _read_blk(blk) == ["1880008", "1000001", "1600519", "0000002"],
            f"added={added} live={state.live} methods={methods} sends={sends} "
            f"lines={_read_blk(blk)}")

    # 6b. 文件里已有该代码（上次仅写文件未重启），客户端实时列表缺失 → 仍补齐
    with _tmp_tdx() as (_tmp, blk), _fake_gateway(["880008.SH"]) as state:
        _write_blk(blk, ["1600519"])
        added = app_data.save_to_zxg_blk(["600519.SH"], live=True)
        rec("⑥b", "文件已有但客户端实时缺失 → 仍推送补齐（added=0、文件不变）",
            added == 0 and state.live == ["880008.SH", "600519.SH"]
            and _read_blk(blk) == ["1600519"],
            f"added={added} live={state.live} lines={_read_blk(blk)}")

    # 6c. 默认 live=False：旧调用方零影响（仅写文件、不探测网关）
    with _tmp_tdx() as (_tmp, blk), _fake_gateway(["880008.SH"]) as state:
        _write_blk(blk, ["1880008"])
        added = app_data.save_to_zxg_blk(["600519.SH"])
        rec("⑥c", "默认 live=False → 仅写文件、零网关调用",
            added == 1 and state.calls == []
            and _read_blk(blk) == ["1880008", "1600519"],
            f"added={added} gw_calls={state.calls} lines={_read_blk(blk)}")

    # 6d. 网关不可用（通达信未运行）→ 落盘兜底，不报错
    with _tmp_tdx() as (_tmp, blk), _env_port(_closed_port()):
        _write_blk(blk, ["1880008"])
        added = app_data.save_to_zxg_blk(["600519.SH"], live=True)
        rec("⑥d", "网关不可用 → 仍写入 zxg.blk 兜底（重启后可见）",
            added == 1 and _read_blk(blk) == ["1880008", "1600519"],
            f"added={added} lines={_read_blk(blk)}")

    # 6e. 含港股指数 → 网关 .HI 同样支持，走网关追加（不再整批回退）
    with _tmp_tdx() as (_tmp, blk), _fake_gateway(["880008.SH"]) as state:
        _write_blk(blk, ["1880008"])
        added = app_data.save_to_zxg_blk(["600519.SH", "HS2198.HK"], live=True)
        sends = [c[1].get("stock_list") for c in state.calls
                 if c[0] == "send_user_block"]
        rec("⑥e", "面板保存含港股指数 → 经网关 .HI 追加并即时刷新",
            added == 2
            and state.live == ["880008.SH", "600519.SH", "HZ5489.HI"]
            and sends == [["600519.SH", "HZ5489.HI"]]
            and _read_blk(blk) == ["1880008", "1600519", "27#HZ5489"],
            f"added={added} gw_live={state.live} sends={sends} lines={_read_blk(blk)}")

    # 6g. 03441：文件写 31#03441，网关入参 03441.HK，实时列表显示 03441.OT（归一不误判）
    with _tmp_tdx() as (_tmp, blk), _fake_gateway(["880008.SH"]) as state:
        _write_blk(blk, ["1880008"])
        added = app_data.save_to_zxg_blk(["03441.HK"], live=True)
        sends = [c[1].get("stock_list") for c in state.calls
                 if c[0] == "send_user_block"]
        rec("⑥g", "面板保存 03441.HK → 网关 .OT 归一校验通过、即时刷新",
            added == 1 and state.live == ["880008.SH", "03441.OT"]
            and sends == [["03441.HK"]]
            and _read_blk(blk) == ["1880008", "31#03441"],
            f"added={added} gw_live={state.live} sends={sends} lines={_read_blk(blk)}")

    # 6h. P3-1：面板保存的网关追加同样在锁外（RPC 阻塞期间文件已落盘、锁可获取）
    with _tmp_tdx() as (_tmp, blk), _fake_gateway(["880008.SH"]) as state:
        _write_blk(blk, ["1880008"])
        state.block = threading.Event()
        box = {}

        def _run_save():
            box["added"] = app_data.save_to_zxg_blk(["600519.SH"], live=True)

        th = threading.Thread(target=_run_save, daemon=True)
        th.start()
        deadline = time.time() + 3.0
        while time.time() < deadline and not any(
                c[0] == "send_user_block" for c in list(state.calls)):
            time.sleep(0.02)
        rpc_blocked = any(c[0] == "send_user_block" for c in list(state.calls))
        got_user_lock = app_data._user_store_lock.acquire(timeout=0.3)
        if got_user_lock:
            app_data._user_store_lock.release()
        file_lock_free = False
        try:
            with AD.file_lock(blk + ".lock", timeout=0.3):
                file_lock_free = True
        except TimeoutError:
            pass
        lines_during_rpc = _read_blk(blk)      # 文件在网关调用前已落盘
        state.block.set()
        th.join(5.0)
        rec("⑥h", "P3-1：面板保存网关追加在锁外（RPC 阻塞期间文件已落盘、锁可获取）",
            rpc_blocked and got_user_lock and file_lock_free and not th.is_alive()
            and box.get("added") == 1
            and state.live == ["880008.SH", "600519.SH"]
            and lines_during_rpc == ["1880008", "1600519"],
            f"blocked={rpc_blocked} user_lock={got_user_lock} file_lock={file_lock_free} "
            f"alive={th.is_alive()} added={box.get('added')} live={state.live} "
            f"lines_during={lines_during_rpc}")

    # 6f. AppScan.zxg_save 接线：必须把 live=True 传下去（否则面板保存仅写文件）
    import App.AppScan as _scan
    seen = []

    def _fake_save(codes, live=False):
        seen.append((list(codes), live))
        return len(codes)

    had_own = "save_to_zxg_blk" in _scan.app_data.__dict__
    old_own = _scan.app_data.__dict__.get("save_to_zxg_blk")
    old_m = (_scan._m._THS_CLOUD_AVAILABLE, _scan._m.save_scan_to_ths_cloud)
    _scan.app_data.save_to_zxg_blk = _fake_save
    _scan._m._THS_CLOUD_AVAILABLE = True
    _scan._m.save_scan_to_ths_cloud = lambda codes: {
        "added": list(codes), "skipped": [], "failed": [], "source": "test"}
    err = ""
    res, code = {}, None
    try:
        res, code = _scan.zxg_save("600519, 000001")
    except Exception as e:                              # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
    finally:
        if had_own:
            _scan.app_data.__dict__["save_to_zxg_blk"] = old_own
        else:
            _scan.app_data.__dict__.pop("save_to_zxg_blk", None)
        _scan._m._THS_CLOUD_AVAILABLE, _scan._m.save_scan_to_ths_cloud = old_m
    rec("⑥f", "AppScan.zxg_save 调 save_to_zxg_blk 时传 live=True",
        not err and code == 200 and bool(seen) and seen[0][1] is True
        and len(seen[0][0]) == 2 and res.get("tdx_saved") == 2,
        f"err={err!r} code={code} seen={seen} res={res}")


def _safe(name, fn):
    try:
        fn()
    except Exception as e:                              # noqa: BLE001
        import traceback
        traceback.print_exc()
        rec("!!", f"{name} 异常中断: {type(e).__name__}: {e}", False)


_safe("auto_login", test_auto_login)
_safe("code_conversion", test_code_conversion)
_safe("gateway_client", test_gateway_client)
_safe("sync_live", test_sync_live)
_safe("script_main", test_script_main)
_safe("panel_save_live", test_panel_save_live)

failed = [r for r in _RESULTS if not r[2]]
print("\n" + "=" * 64)
print(f"共 {len(_RESULTS)} 项，通过 {len(_RESULTS) - len(failed)}，失败 {len(failed)}")
for tag, name, _ok in failed:
    print(f"  ✗ {tag} {name}")
print("=" * 64)
sys.exit(1 if failed else 0)
