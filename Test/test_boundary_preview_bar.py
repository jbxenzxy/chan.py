# -*- coding: utf-8 -*-
"""
边界预览根（假K线）—— 行为回归守护用例
=====================================================================
背景：SSE 快照末根（预览根）原先由「completed + 周期秒数」算术推算。休市时段
推算出来的那一刻交易所从不产生K线，于是图上多出一根不存在的假K线：它在整个
休市期间驻留，复市后被新时段价格覆盖而时间戳仍停在边界时刻。`--source sse`
自动下单路径同源消费这条快照，假K线会进交易引擎的 bar 流。

修法（2026-12-03，方案 A）：预览根一律对齐数据源当前形成中的那根K线
（`App.AppSSE._sync_forming_bar`），不再做算术推算。预览根带 `_preview` 标记，
增量快照按标记剥离（2026-12-03 17:xx 加固，见 ⑨~⑪）。本用例锁定十一条行为：

  ① 收盘边界不造根：数据源末根仍是 14:59 ⇒ 快照末根保持 14:59，不出现 15:00
  ② 复市补新根：数据源出现 10:30 ⇒ 末根追加为 10:30（真实 OHLC、vol=0、指标继承）
  ③ 更旧不回退：数据源末根比快照末根旧 ⇒ 不追加、不改写（防御分支）
  ④ 同根刷新：同一根的新价格 ⇒ 只改 OHLC，不动时间戳与根数
  ⑤ 15s 周期：日期串带秒，比较与追加同样成立
  ⑥ 结构棘轮：AppSSE 里不再出现「completed + 周期」的推算写法，且七处调用点齐全
     （单窗 init/tick/完成 3 + 双窗 init(上/下)/tick/完成 4），防止把算术推算改回来，
     也防止哪条路径又退回手写预览根字典。判据是 **AST 结构**（`Add` 且子树含 `x / 1e9`）
     + 按函数的预算台账，不是字符串匹配（2026-12-04 换；旧写法已被括号形态绕过）
  ⑦ 跨休市复市：11:29 保留，13:30 就地合并修正（vol 0→2305），不新增根
  ⑧ 无预览根尾部：休市期尾部只剩真确认根，chan 跳根不得把它弹掉
  ⑨ 更旧预览根（多根尾部）：chan 跳 ≥2 根时 11:30 预览根必须按标记剥离
  ⑩ 单根更旧预览根：同上，尾部只有一根预览态时也不得冒充确认根
  ⑪ 合并后清标记：预览根拿到确认值后摘 `_preview`，避免下一帧重复弹/追加
  ⑫ 一次跳多根：chan 连推 ≥2 根时，中间的确认根必须逐根补齐（不许只追加末根）
  ⑬ 双侧对称剥离：尾部两根都比 chan 末根新时全部弹掉（第 1 步必须 `while`）
  ⑭ 跨合并K线补齐：一次推进的K线分属 ≥2 个 CKLine 时，**每个** CKLine 里的新根都要补
     （只回溯 `lst[-1]` 会漏掉前一 CKLine 的新根；⑫ 的桩全塞在一个 CKLine 里，抓不到）

> ⑦⑨⑩⑪ 的预览根**一律由 `_sync_forming_bar` 现场生成**，不许在用例里手工塞
> `_preview` 标记：该标记是剥离判据的唯一输入，手工构造会让「生产端忘了打标记」
> 这种失效完全测不到（删掉 `_sync_forming_bar` 里的标记仍然全绿）。⑨ 另有一条
> 显式断言钉住标记本身。

运行：python Test/test_boundary_preview_bar.py            # 校验（run_all 组件）
      python Test/test_boundary_preview_bar.py --update   # 兼容 run_all --update
"""
import argparse
import ast
import os
import sys
from datetime import datetime

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TEST_DIR)
sys.path.insert(0, REPO_ROOT)

import typing
if not hasattr(typing, "Self"):
    try:
        import typing_extensions
        typing.Self = typing_extensions.Self
    except ImportError:
        pass

from App.AppSSE import _sync_forming_bar, _incremental_klines

FMT_1M = "%Y/%m/%d %H:%M"
FMT_15S = "%Y/%m/%d %H:%M:%S"


# ── 构造器：数据源行（tqsdk klines 行形状）与快照K线 ─────────────────
def _ns(y, mo, d, h, mi, s=0):
    """本地时间 → 纳秒时间戳（与 datetime.fromtimestamp 同一口径）。"""
    return int(datetime(y, mo, d, h, mi, s).timestamp() * 1e9)


def _src(ns, o, h, l, c):
    return {"datetime": ns, "open": o, "high": h, "low": l, "close": c}


def _bar(date_str, ns, o, h, l, c, vol=0, dif=0, dea=0, macd=0, rsi=0):
    """快照K线构造器。**故意不提供 `_preview` 参数**：预览根必须由生产端
    `_sync_forming_bar` 现场生成，手工打标记会让「生产端忘打标记」测不到
    （见模块 docstring 末段）。"""
    return {"date": date_str, "timestamp": ns // 1000000,
            "open": o, "high": h, "low": l, "close": c,
            "vol": vol, "amount": 0,
            "dif": dif, "dea": dea, "macd": macd, "rsi": rsi}


# ── ① 收盘边界：数据源没有下一根 ⇒ 不造根 ──────────────────────────
def test_no_fake_bar_at_close(failures):
    ns_1459 = _ns(2026, 12, 3, 14, 59)
    ex = [
        _bar("2026/12/03 14:58", _ns(2026, 12, 3, 14, 58), 100.0, 101.0, 99.5, 100.5, vol=120),
        _bar("2026/12/03 14:59", ns_1459, 100.5, 101.2, 100.0, 100.8, vol=37),
    ]
    n_before = len(ex)
    # 15:00:01 壁钟触发时，数据源末根仍是 14:59（交易所没有 15:00 这根）
    changed = _sync_forming_bar(ex, _src(ns_1459, 100.5, 101.2, 100.0, 100.9), FMT_1M)
    if not changed:
        failures.append("① 同根刷新应返回 True（数据源有该根的更新价）")
        print("[FAIL] ① 收盘边界: 同根刷新未生效")
        return
    if len(ex) != n_before:
        failures.append(f"① 造出多余的根：{n_before} → {len(ex)}（末根={ex[-1]['date']}）")
        print(f"[FAIL] ① 收盘边界: 根数 {n_before} → {len(ex)}，出现 {ex[-1]['date']}")
        return
    if ex[-1]["date"] != "2026/12/03 14:59":
        failures.append(f"① 末根日期被改成 {ex[-1]['date']}（应保持 14:59）")
        print(f"[FAIL] ① 收盘边界: 末根日期 {ex[-1]['date']}")
        return
    if any(k["date"].endswith("15:00") for k in ex):
        failures.append("① 出现 15:00 假K线")
        print("[FAIL] ① 收盘边界: 出现 15:00 假K线")
        return
    print("[PASS] ① 收盘边界: 数据源仍是 14:59 ⇒ 不造 15:00 根（仅刷新 OHLC）")


# ── ② 复市：数据源出现新时段首根 ⇒ 追加为预览根 ────────────────────
def test_append_on_reopen(failures):
    ns_1014 = _ns(2026, 12, 3, 10, 14)
    ns_1030 = _ns(2026, 12, 3, 10, 30)
    ex = [
        _bar("2026/12/03 10:13", _ns(2026, 12, 3, 10, 13), 671.0, 671.5, 670.5, 671.0,
             vol=1933, dif=1.25, dea=0.75, macd=1.0, rsi=61.5),
        _bar("2026/12/03 10:14", ns_1014, 671.5, 671.5, 671.0, 671.0, vol=1372,
             dif=1.5, dea=1.1, macd=0.8, rsi=58.0),
    ]
    changed = _sync_forming_bar(ex, _src(ns_1030, 672.0, 672.5, 671.8, 672.2), FMT_1M)
    if not changed:
        failures.append("② 复市首帧应追加新根，实际未改动")
        print("[FAIL] ② 复市: 未追加")
        return
    if len(ex) != 3 or ex[-1]["date"] != "2026/12/03 10:30":
        failures.append(f"② 追加结果不对：len={len(ex)} 末根={ex[-1]['date']}")
        print(f"[FAIL] ② 复市: len={len(ex)} 末根={ex[-1]['date']}")
        return
    last = ex[-1]
    if (last["open"], last["high"], last["low"], last["close"]) != (672.0, 672.5, 671.8, 672.2):
        failures.append(f"② 预览根 OHLC 未取数据源真实值：{last}")
        print(f"[FAIL] ② 复市: OHLC={last['open']}/{last['high']}/{last['low']}/{last['close']}")
        return
    if last["timestamp"] != ns_1030 // 1000000:
        failures.append(f"② timestamp 口径错：{last['timestamp']} != {ns_1030 // 1000000}")
        print(f"[FAIL] ② 复市: timestamp {last['timestamp']}")
        return
    if last["vol"] != 0:
        failures.append(f"② 预览根 vol 应为 0（成交量等新根确认才落定），实际 {last['vol']}")
        print(f"[FAIL] ② 复市: vol={last['vol']}")
        return
    prev = ex[-2]
    if (last["dif"], last["dea"], last["macd"], last["rsi"]) != \
            (prev["dif"], prev["dea"], prev["macd"], prev["rsi"]):
        failures.append("② 预览根指标未继承前一根")
        print("[FAIL] ② 复市: 指标未继承")
        return
    print("[PASS] ② 复市: 追加 10:30 预览根（真实 OHLC / vol=0 / 指标继承 / timestamp 对齐）")


# ── ③ 更旧不回退 ──────────────────────────────────────────────────
def test_stale_source_does_not_rollback(failures):
    ns_1500 = _ns(2026, 12, 2, 15, 0)
    ns_1459 = _ns(2026, 12, 2, 14, 59)
    ex = [_bar("2026/12/02 15:00", ns_1500, 100.0, 100.0, 100.0, 100.0)]
    snapshot = [dict(k) for k in ex]
    changed = _sync_forming_bar(ex, _src(ns_1459, 99.0, 99.9, 98.8, 99.5), FMT_1M)
    if changed:
        failures.append("③ 数据源更旧却改动了快照（会回退已确认末根）")
        print("[FAIL] ③ 更旧不回退: 被改动")
        return
    if ex != snapshot:
        failures.append(f"③ 数据源更旧却改写了末根：{snapshot[-1]} → {ex[-1]}")
        print("[FAIL] ③ 更旧不回退: 末根被改写")
        return
    print("[PASS] ③ 更旧不回退: 数据源比快照旧 ⇒ 既不追加也不改写")


# ── ④ 同根刷新：不动时间戳与根数 ───────────────────────────────────
def test_same_bar_refresh(failures):
    ns_1030 = _ns(2026, 12, 3, 10, 30)
    ex = [_bar("2026/12/03 10:30", ns_1030, 671.0, 671.0, 671.0, 671.0)]
    ts_before, date_before = ex[-1]["timestamp"], ex[-1]["date"]
    changed = _sync_forming_bar(ex, _src(ns_1030, 671.5, 671.8, 671.2, 671.6), FMT_1M)
    if not changed:
        failures.append("④ 同根新价格应刷新 OHLC，实际未改动")
        print("[FAIL] ④ 同根刷新: 未生效")
        return
    if len(ex) != 1 or ex[-1]["date"] != date_before or ex[-1]["timestamp"] != ts_before:
        failures.append(f"④ 同根刷新改了根数/时间戳：len={len(ex)} date={ex[-1]['date']}")
        print("[FAIL] ④ 同根刷新: 根数或时间戳被改")
        return
    if (ex[-1]["open"], ex[-1]["close"]) != (671.5, 671.6):
        failures.append(f"④ OHLC 未刷新：{ex[-1]}")
        print(f"[FAIL] ④ 同根刷新: OHLC={ex[-1]['open']}/{ex[-1]['close']}")
        return
    print("[PASS] ④ 同根刷新: 只改 OHLC，根数与时间戳不变")


# ── ⑤ 15s 周期：带秒日期串的比较与追加 ─────────────────────────────
def test_15s_format(failures):
    ns_1014 = _ns(2026, 12, 3, 10, 14, 45)
    ns_1030 = _ns(2026, 12, 3, 10, 30, 0)
    ex = [_bar("2026/12/03 10:14:45", ns_1014, 671.0, 671.5, 670.8, 671.2)]
    changed = _sync_forming_bar(ex, _src(ns_1030, 672.0, 672.2, 671.9, 672.1), FMT_15S)
    if not changed or len(ex) != 2 or ex[-1]["date"] != "2026/12/03 10:30:00":
        failures.append(f"⑤ 15s 追加失败：len={len(ex)} 末根={ex[-1]['date']}")
        print(f"[FAIL] ⑤ 15s: len={len(ex)} 末根={ex[-1]['date']}")
        return
    # 同格式字符串比较必须与时间序一致（否则「更旧不回退」判据会在跨位进位时失效）
    later = datetime(2026, 12, 3, 10, 30, 0).strftime(FMT_15S)
    earlier = datetime(2026, 12, 3, 9, 59, 59).strftime(FMT_15S)
    if not earlier < later:
        failures.append(f"⑤ 日期串比较与时间序不一致：{earlier} < {later} 为假")
        print("[FAIL] ⑤ 15s: 日期串比较方向错")
        return
    print("[PASS] ⑤ 15s 周期: 追加与日期串比较方向均正确")


# ── ⑥ 结构棘轮：算术推算不得回潮 + 调用点齐全 ──────────────────────
# 「纳秒时间戳折成秒再往上加数」这种写法**只允许出现在下面登记的诊断位置**。
# 这些位置的消费方式是「与 now 比较」或写日志（lag / bar_end_ts / bar_expected_end），
# 都不产出 K 线时间戳；预览根的时间戳只能来自数据源（`_sync_forming_bar`）。
# 旧实现用 `completed_dt_ns / 1e9 + freq_sec` 推算下一根 —— 休市时推出 11:31 / 15:01
# 两根交易所从不产生的假根，这是本文件整套用例的起因。
#
# 为什么不能用字符串匹配（2026-12-04 换掉的原写法）：
#   · 旧断言 `"completed_dt_ns / 1e9 + freq_sec" in source` 在 1203 之后**已经被就地绕过**了
#     —— 存活的写法是 `(completed_dt_ns / 1e9) + freq_sec`（多了括号），字面量匹配不到；
#   · 换个变量名（`comp_ns / 1e9 + fs`）或改个空格即可绕过。
# 现判据按 AST 结构：`BinOp(Add)` 且子树里含 `x / 1e9`，命中即计数（不往下递归，
# 所以 `a + b + c` 只算 1 处），再按**所在函数**对预算。
#
# 预算**只许减不许增**（棘轮）：当前 3/3 是 1203 的 4/4 收敛后的值（各少了
# 「completed + 周期」那一处）。新增一处必须先在评审里说清「为什么它不是预览根」，
# 再同步此表 —— 否则就是悄悄把病根请回来。
_SEC_ADD_BUDGET = {
    "_sse_single_gen": 3,      # lag / bar_end_ts(+BAR_COMPLETION_BUFFER) / bar_expected_end
    "_process_one_window": 3,  # 同上，双窗路径各一份
}


def _sec_add_sites(source):
    """AST：统计「秒级时间戳 + 偏移」的加法分布，返回 {所在函数: 次数}。"""
    tree = ast.parse(source)

    def div_by_1e9(node):
        for sub in ast.walk(node):
            if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.Div):
                rhs = sub.right
                if isinstance(rhs, ast.Constant) and isinstance(rhs.value, (int, float)) \
                        and float(rhs.value) == 1e9:
                    return True
        return False

    counts = {}

    def walk(node, fn_name):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                walk(child, fn_name=child.name)
            elif isinstance(child, ast.BinOp) and isinstance(child.op, ast.Add) \
                    and div_by_1e9(child):
                counts[fn_name] = counts.get(fn_name, 0) + 1   # 命中即剪枝：嵌套只算 1 处
            else:
                walk(child, fn_name)

    walk(tree, "<module>")
    return counts


def _fromtimestamp_adds(source):
    """AST：`datetime.fromtimestamp(… + …)` —— 时间戳在转换时被加过偏移的行号。

    预览根的时间戳必须原样来自数据源；任何一个「先折秒再加周期」的 fromtimestamp
    都是旧病根的直接形态，容忍度为 0（当前代码里一处也没有）。
    """
    hits = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if (getattr(fn, "id", None) or getattr(fn, "attr", None)) != "fromtimestamp":
            continue
        for arg in node.args:
            if any(isinstance(x, ast.BinOp) and isinstance(x.op, ast.Add)
                   for x in ast.walk(arg)):
                hits.append(node.lineno)
                break
    return hits


def test_no_arithmetic_preview(failures):
    src_path = os.path.join(REPO_ROOT, "App", "AppSSE.py")
    with open(src_path, "r", encoding="utf-8") as f:
        source = f.read()

    bad_ft = _fromtimestamp_adds(source)
    if bad_ft:
        failures.append("⑥ AppSSE.py 里 fromtimestamp(...) 又被喂了「时间戳 + 周期」的算式"
                        "（行 %s）" % bad_ft)
        print("[FAIL] ⑥ 结构棘轮: fromtimestamp 参数里做加法 @ 行 %s" % bad_ft)
        return

    sites = _sec_add_sites(source)
    over = {k: v for k, v in sorted(sites.items()) if v > _SEC_ADD_BUDGET.get(k, 0)}
    if over:
        failures.append("⑥ 「秒级时间戳 + 周期」算式超出预算：%s（预算 %s）"
                        % (over, _SEC_ADD_BUDGET))
        print("[FAIL] ⑥ 结构棘轮: 算式超预算 %s（实测全部 %s；预算 %s）"
              % (over, sites, _SEC_ADD_BUDGET))
        return

    tree = ast.parse(source)
    calls = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = getattr(fn, "id", None) or getattr(fn, "attr", None)
            if name == "_sync_forming_bar":
                calls += 1
    if calls != 7:
        failures.append(f"⑥ _sync_forming_bar 调用点为 {calls} 处（应 7 处："
                        "单窗 init/tick/完成 3 + 双窗 init(上/下)/tick/完成 4）")
        print(f"[FAIL] ⑥ 结构棘轮: 调用点 {calls} 处")
        return
    print("[PASS] ⑥ 结构棘轮: 无算术推算残留（算式台账 %s / 预算 %s），7 处调用点齐全"
          "（单窗 init/tick/完成 3 + 双窗 init 上/下 + tick + 完成 4）"
          % (sites, _SEC_ADD_BUDGET))


# ── ⑦ 跨休市复市：确认时合并，不把上一时段已确认根弹掉 ────────────────
def _ckl(date_str, ns, o, h, l, c, vol):
    """最小 CKLine 桩：_incremental_klines 只用到 time / OHLC / trade_info。"""
    tm = type("TM", (), {"ts": ns / 1e9, "toFmtStr": lambda self, fmt: date_str})()
    ti = type("TI", (), {"metric": {"volume": vol, "turnover": 0}})()
    return type("U", (), {"time": tm, "open": o, "high": h, "low": l,
                          "close": c, "trade_info": ti})()


def test_merge_preview_across_break(failures):
    """午休 11:30–13:30：快照尾部是 [11:29 已确认, 13:30 预览]，chan 确认 13:30。

    方案 A 下预览根补在上一时段末根之后，日期与 chan 末根相同 ⇒ 走「就地合并修正」，
    11:29 必须留下（旧写法会在剥离预览根时把它一起弹掉，半小时的根凭空消失）。
    """
    ex = [
        _bar("2026/12/03 11:29", _ns(2026, 12, 3, 11, 29), 100.0, 100.6, 99.8, 100.4, vol=518),
    ]
    # 预览根由生产端生成（13:30 是数据源当前形成中的那根，vol=0、指标继承 11:29）
    if not _sync_forming_bar(ex, _src(_ns(2026, 12, 3, 13, 30), 100.4, 100.4, 100.4, 100.4),
                             FMT_1M):
        failures.append("⑦ 复市首帧未追加预览根")
        print("[FAIL] ⑦ 跨休市合并: 预览根未生成")
        return
    if len(ex) != 2 or ex[-1]["date"] != "2026/12/03 13:30" or ex[-1]["vol"] != 0:
        failures.append(f"⑦ 预览根构造异常：len={len(ex)} 末根={ex[-1]['date']} "
                        f"vol={ex[-1]['vol']}")
        print("[FAIL] ⑦ 跨休市合并: 预览根构造异常")
        return
    kl = type("KL", (), {"lst": [type("LV", (), {"lst": [
        _ckl("2026/12/03 13:30", _ns(2026, 12, 3, 13, 30), 100.4, 101.0, 100.2, 100.9, 2305)]})]})()
    out, idx = _incremental_klines(ex, kl, FMT_1M)

    ok = (len(out) == 2
          and out[0]["date"] == "2026/12/03 11:29"
          and out[1]["date"] == "2026/12/03 13:30"
          and out[1]["vol"] == 2305
          and abs(out[1]["close"] - 100.9) < 1e-6
          and idx == 1)
    if not ok:
        failures.append("⑦ 跨休市复市：11:29 被弹出 / 13:30 未合并修正")
        print(f"[FAIL] ⑦ 跨休市合并: len={len(out)} dates={[b['date'] for b in out]} "
              f"vol={out[-1].get('vol')} idx={idx}")
        return
    print("[PASS] ⑦ 跨休市复市: 11:29 保留，13:30 合并修正（vol 0→2305）")


def test_merge_no_preview_tail(failures):
    """休市期尾部**没有预览根**（只剩真实确认根），chan 一次跳到 13:30。

    方案 A 的新常态：休市时不追加预览根 ⇒ 快照末条是真实确认根。若剥离判据写成
    「末条日期 ≠ chan 末根就弹掉」，会把这根真实确认根（此处 11:29，vol=518）
    一起弹掉，增量缓存复用不自愈，图上永久少一根。
    """
    ex = [
        _bar("2026/12/03 11:28", _ns(2026, 12, 3, 11, 28), 100.0, 100.5, 99.9, 100.2, vol=300),
        _bar("2026/12/03 11:29", _ns(2026, 12, 3, 11, 29), 100.0, 100.6, 99.8, 100.4, vol=518),
    ]
    kl = type("KL", (), {"lst": [type("LV", (), {"lst": [
        _ckl("2026/12/03 13:30", _ns(2026, 12, 3, 13, 30), 100.4, 101.0, 100.2, 100.9, 2305)]})]})()
    out, idx = _incremental_klines(ex, kl, FMT_1M)

    dates = [b["date"][-5:] for b in out]
    ok = (len(out) == 3 and dates == ["11:28", "11:29", "13:30"]
          and out[1]["vol"] == 518 and out[2]["vol"] == 2305 and idx == 2)
    if not ok:
        failures.append("⑧ 无预览根尾部：11:29 被当预览根弹掉 / 13:30 未追加")
        print(f"[FAIL] ⑧ 无预览根尾部: len={len(out)} dates={dates} "
              f"vols={[b.get('vol') for b in out]} idx={idx}")
        return
    print("[PASS] ⑧ 无预览根尾部: 11:29 保留（vol=518），13:30 追加（vol=2305）")


def test_stale_preview_tail_two_bars(failures):
    """尾部预览根**比 chan 末根更旧**（chan 一次跳 ≥2 根）⇒ 必须按标记剥离。

    chan 跳根时，上一帧的预览根会落在 chan 末根之前。若剥离只判「日期比 chan
    末根新」，这根 vol=0 的预览态会被当成确认根留下，且缓存复用不自愈 —— 图上
    多一根假K线直到重连，与方案 A 的目标冲突。
    """
    ex = [
        _bar("2026/12/03 11:28", _ns(2026, 12, 3, 11, 28), 100.0, 100.5, 99.9, 100.2, vol=300),
        _bar("2026/12/03 11:29", _ns(2026, 12, 3, 11, 29), 100.0, 100.6, 99.8, 100.4, vol=518),
    ]
    # 11:30 是上一帧的预览根：必须由生产端生成，本用例才咬得住「生产端忘打标记」
    if not _sync_forming_bar(ex, _src(_ns(2026, 12, 3, 11, 30), 100.4, 100.4, 100.4, 100.4),
                             FMT_1M):
        failures.append("⑨ 数据源推进到 11:30 时应追加预览根")
        print("[FAIL] ⑨ 更旧预览根尾部: 预览根未生成")
        return
    if ex[-1].get("_preview") is not True:
        failures.append(
            "⑨ _sync_forming_bar 未给预览根打 _preview 标记 ⇒ `_incremental_klines` "
            "的剥离判据整体失效（预览态会冒充确认根，缓存复用不自愈）")
        print("[FAIL] ⑨ 生产端预览标记缺失: _preview="
              f"{ex[-1].get('_preview')}")
        return
    kl = type("KL", (), {"lst": [type("LV", (), {"lst": [
        _ckl("2026/12/03 13:30", _ns(2026, 12, 3, 13, 30), 100.4, 101.0, 100.2, 100.9, 2305)]})]})()
    out, idx = _incremental_klines(ex, kl, FMT_1M)

    dates = [b["date"][-5:] for b in out]
    ok = (len(out) == 3 and dates == ["11:28", "11:29", "13:30"]
          and out[2]["vol"] == 2305 and idx == 2)
    if not ok:
        failures.append("⑨ 更旧预览根尾部：11:30 预览根未剥离 / 13:30 未追加")
        print(f"[FAIL] ⑨ 更旧预览根尾部: len={len(out)} dates={dates} "
              f"vols={[b.get('vol') for b in out]} idx={idx}")
        return
    print("[PASS] ⑨ 更旧预览根尾部: 11:30 预览根被剥离，11:29 真值保留，13:30 追加")


def test_stale_preview_single_tail(failures):
    """尾部是**单根预览根**且比 chan 末根旧 ⇒ 同样按标记剥离，不冒充确认根。"""
    ex = [
        _bar("2026/12/03 11:28", _ns(2026, 12, 3, 11, 28), 100.0, 100.5, 99.9, 100.2, vol=300),
    ]
    _sync_forming_bar(ex, _src(_ns(2026, 12, 3, 11, 29), 100.3, 100.6, 100.1, 100.5), FMT_1M)
    if len(ex) != 2 or ex[-1].get("_preview") is not True:
        failures.append("⑩ 预览根未由生产端生成（缺 _preview 标记）")
        print("[FAIL] ⑩ 单根更旧预览根: 预览根构造异常")
        return
    kl = type("KL", (), {"lst": [type("LV", (), {"lst": [
        _ckl("2026/12/03 13:30", _ns(2026, 12, 3, 13, 30), 100.4, 101.0, 100.2, 100.9, 2305)]})]})()
    out, idx = _incremental_klines(ex, kl, FMT_1M)

    dates = [b["date"][-5:] for b in out]
    ok = (len(out) == 2 and dates == ["11:28", "13:30"]
          and out[1]["vol"] == 2305 and idx == 1)
    if not ok:
        failures.append("⑩ 单根更旧预览根：未剥离（预览态冒充确认根）")
        print(f"[FAIL] ⑩ 单根更旧预览根: len={len(out)} dates={dates} "
              f"vols={[b.get('vol') for b in out]} idx={idx}")
        return
    print("[PASS] ⑩ 单根更旧预览根: 11:29 预览态被剥离，13:30 追加")


def test_preview_flag_cleared_after_merge(failures):
    """预览根被确认为真值（同日期合并）后，必须摘掉 _preview 标记。

    否则下一帧剥离循环会把这根**已确认**的根再弹一次，白跑一次 pop+append，
    并让 changed_idx 在无变化时抖动、触发多余的 MACD 重算。
    """
    ex = [
        _bar("2026/12/03 11:28", _ns(2026, 12, 3, 11, 28), 100.0, 100.5, 99.9, 100.2, vol=300),
    ]
    _sync_forming_bar(ex, _src(_ns(2026, 12, 3, 11, 29), 100.3, 100.6, 100.1, 100.5), FMT_1M)
    if len(ex) != 2 or ex[-1].get("_preview") is not True:
        failures.append("⑪ 预览根未由生产端生成（缺 _preview 标记）")
        print("[FAIL] ⑪ 合并后清标记: 预览根构造异常")
        return
    kl = type("KL", (), {"lst": [type("LV", (), {"lst": [
        _ckl("2026/12/03 11:29", _ns(2026, 12, 3, 11, 29), 100.0, 100.6, 99.8, 100.4, 518)]})]})()
    out, idx = _incremental_klines(ex, kl, FMT_1M)

    ok = (len(out) == 2 and out[1]["vol"] == 518
          and not out[1].get("_preview") and idx == 1)
    if not ok:
        failures.append("⑪ 合并后未清预览标记：下一帧会把确认根再弹一次")
        print(f"[FAIL] ⑪ 合并后清标记: len={len(out)} vol={out[1].get('vol')} "
              f"_preview={out[1].get('_preview')} idx={idx}")
        return
    print("[PASS] ⑪ 合并后清标记: 11:29 落定为真值（vol=518）且 _preview 已摘")


def test_multi_jump_fills_intermediate(failures):
    """chan 一次推进 ≥2 根（冷门合约补根 / 断线重连补偿）⇒ 中间确认根逐根补齐。

    只 append `lst[-1]` 会让中间根**永久缺失**（增量缓存复用不自愈）：11:28 之后
    直接出现 13:30，11:29 / 11:30 两根真确认根凭空消失 —— 图上少两根，MACD/RSI
    也漏喂。修法是从 klc 尾部回溯到已覆盖处逐根 append（见 `_incremental_klines`）。
    """
    ex = [
        _bar("2026/12/03 11:28", _ns(2026, 12, 3, 11, 28), 100.0, 100.5, 99.9, 100.2, vol=300),
    ]
    kl = type("KL", (), {"lst": [type("LV", (), {"lst": [
        _ckl("2026/12/03 11:29", _ns(2026, 12, 3, 11, 29), 100.2, 100.6, 100.0, 100.5, 518),
        _ckl("2026/12/03 11:30", _ns(2026, 12, 3, 11, 30), 100.5, 100.7, 100.3, 100.6, 407),
        _ckl("2026/12/03 13:30", _ns(2026, 12, 3, 13, 30), 100.6, 101.0, 100.2, 100.9, 2305)]})]})()
    out, idx = _incremental_klines(ex, kl, FMT_1M)

    dates = [b["date"][-5:] for b in out]
    vols = [b.get("vol") for b in out]
    ok = (dates == ["11:28", "11:29", "11:30", "13:30"]
          and vols == [300, 518, 407, 2305] and idx == 1)
    if not ok:
        failures.append("⑫ 一次跳多根：中间确认根未补齐（增量缓存永久缺失）")
        print(f"[FAIL] ⑫ 多根补齐: dates={dates} vols={vols} idx={idx}")
        return
    print("[PASS] ⑫ 一次跳多根: 中间确认根 11:29/11:30 补齐（vol 逐根取自 chan）")


def test_multi_jump_across_cklines(failures):
    """⑭ chan 跳根横跨合并K线边界：每个 CKLine 里的新根都要补。

    `kl_list.lst` 是 **CKLine** 列表，一根 CKLine 内含多个 KLU。补齐循环若只回溯
    `lst[-1]`（最后一根合并K线），前一 CKLine 里的新根会被整段漏掉 —— 跳 2 根就漏，
    且缓存复用不自愈（图上缺根、MACD/RSI 漏喂、changed_idx 错位）。本用例的桩刻意
    让 11:29 单独占一根 CKLine、11:30 / 13:30 落在下一根；⑫ 的桩三根同在一个
    CKLine 里，所以它咬不到这种「只补最后一个 CKLine」的半修状态。
    """
    ex = [
        _bar("2026/12/03 11:28", _ns(2026, 12, 3, 11, 28), 100.0, 100.5, 99.9, 100.2, vol=300),
    ]
    kl = type("KL", (), {"lst": [
        type("LV", (), {"lst": [
            _ckl("2026/12/03 11:29", _ns(2026, 12, 3, 11, 29), 100.2, 100.6, 100.0, 100.5, 518)]})(),
        type("LV", (), {"lst": [
            _ckl("2026/12/03 11:30", _ns(2026, 12, 3, 11, 30), 100.5, 100.7, 100.3, 100.6, 407),
            _ckl("2026/12/03 13:30", _ns(2026, 12, 3, 13, 30), 100.6, 101.0, 100.2, 100.9, 2305)]})(),
    ]})()
    out, idx = _incremental_klines(ex, kl, FMT_1M)

    dates = [b["date"][-5:] for b in out]
    vols = [b.get("vol") for b in out]
    ok = (dates == ["11:28", "11:29", "11:30", "13:30"]
          and vols == [300, 518, 407, 2305] and idx == 1)
    if not ok:
        failures.append("⑭ 跨合并K线补齐：前一 CKLine 里的新根被漏掉")
        print(f"[FAIL] ⑭ 跨 CKLine 补齐: dates={dates} vols={vols} idx={idx}")
        return
    print("[PASS] ⑭ 跨 CKLine 补齐: 11:29（独立 CKLine）+ 11:30/13:30（下一 CKLine）全部补齐")


def test_two_newer_preview_entries(failures):
    """尾部同时有两根比 chan 末根**更新**的条目 ⇒ 必须全部弹掉（第 1 步的 while）。

    现状每帧最多追加一根预览根，因此该形态**不可达**；但第 1 步若退回单次 `if`，
    这里会残留 11:30（vol=0 的预览态），与第 2 步的 `while` 不对称 —— 用例锁的是
    「对称剥离」这条不变量，而不是可达性。
    """
    ex = [
        _bar("2026/12/03 11:28", _ns(2026, 12, 3, 11, 28), 100.0, 100.5, 99.9, 100.2, vol=300),
    ]
    _sync_forming_bar(ex, _src(_ns(2026, 12, 3, 11, 29), 100.2, 100.6, 100.0, 100.5), FMT_1M)
    ex.append({"date": "2026/12/03 11:30", "timestamp": _ns(2026, 12, 3, 11, 30) // 1000000,
               "open": 100.5, "high": 100.5, "low": 100.5, "close": 100.5,
               "vol": 0, "amount": 0, "dif": 0, "dea": 0, "macd": 0, "rsi": 0,
               "_preview": True})
    kl = type("KL", (), {"lst": [type("LV", (), {"lst": [
        _ckl("2026/12/03 11:28", _ns(2026, 12, 3, 11, 28), 100.0, 100.5, 99.9, 100.2, 300)]})]})()
    out, idx = _incremental_klines(ex, kl, FMT_1M)

    dates = [b["date"][-5:] for b in out]
    ok = dates == ["11:28"] and out[0]["vol"] == 300 and idx == 0
    if not ok:
        failures.append("⑬ 两根更新预览态：第 1 步未弹净（残留预览根冒充确认根）")
        print(f"[FAIL] ⑬ 双侧对称剥离: dates={dates} idx={idx}")
        return
    print("[PASS] ⑬ 双侧对称剥离: 11:29/11:30 两根更新预览态全部弹掉，只留 11:28")


def main():
    ap = argparse.ArgumentParser(description="边界预览根（假K线）守护用例")
    ap.add_argument("--update", action="store_true", help="兼容 run_all --update")
    ap.parse_args()

    failures = []
    test_no_fake_bar_at_close(failures)
    test_append_on_reopen(failures)
    test_stale_source_does_not_rollback(failures)
    test_same_bar_refresh(failures)
    test_15s_format(failures)
    test_no_arithmetic_preview(failures)
    test_merge_preview_across_break(failures)
    test_merge_no_preview_tail(failures)
    test_stale_preview_tail_two_bars(failures)
    test_stale_preview_single_tail(failures)
    test_preview_flag_cleared_after_merge(failures)
    test_multi_jump_fills_intermediate(failures)
    test_multi_jump_across_cklines(failures)
    test_two_newer_preview_entries(failures)

    print()
    if failures:
        print(f"===== 边界预览根: 失败 {len(failures)} 项 =====")
        for x in failures:
            print(" -", x)
        return False
    print("===== 边界预览根: 全部通过 =====")
    return True


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
