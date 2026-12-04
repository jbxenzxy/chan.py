# -*- coding: utf-8 -*-
"""P2-1 回放：确认 bar 交付时点后移 + 信号新鲜度过滤档位 —— 真实数据回放验证
=====================================================================

**范围声明（2026-12-04 二轮补）**：本组件是「交付节拍口径」的**模型推演** —— A/B 两版
帧由本文件的 `EARLY_DELAY_MS` / `LATE_DELAY_MS` 常量建模生成，只把 payload 喂给引擎侧
`SseSource._on_frame`，**不调用** AppSSE 的 `_sync_forming_bar` / `_incremental_klines`。
因此它能验「confirmed 延迟一根」「signal 新鲜度过滤」的口径差异，**不能**验预览根的
生产是否正确（后者由 `Test/test_boundary_preview_bar.py` ⑥/⑭ 与 `Test/test_bottom_slots.py`
② 守）。把它记成「修复已被验证」会高估覆盖 —— 撤掉 AppSSE 的预览根修复，本组件仍全绿。

验证目标（文档 §12.4「上线前必做（非代码）：P2-1 回测（含信号新鲜度过滤）」）：

  口径 A（修复前 AppSSE 行为）：
    · 壁钟过界（bar_end + BAR_COMPLETION_BUFFER=1s）即造出名义下一根假根
      （ts = 末根 ts + 周期，**不管休市**；OHLC 取末根 close、vol=0）；
    · 复市后 tick 覆盖只写 OHLC 四字段（61da344 AppSSE.py:1914-1917），
      **假根 ts/date 保持名义值**直至确认替换；
    · 引擎侧 confirmed 模式因此把「确认 bar」的交付提前到壁钟帧。
  口径 B（修复后 AppSSE 行为，6c47278..732fed9）：
    · 快照末根一律取数据源真实末根（_sync_forming_bar / 无推算根）；
    · confirmed bar 的交付推迟到「数据源推进帧」（下一根首笔 tick，
      实测 probe_serial +6.2s~+6.5s，本回放取 +7s 建模）。

差异面（按帧模型推演，回放实证）：
  E1 bar 交付时点：相邻根 A 比 B 提前 1 帧（≈6s）；休市边界根 A 在休市前
     1s 交付、B 在复市后 ≈7s 交付 —— 差 ≈ 整个休市时长（价格影响窗口）。
  E2 信号新鲜度过滤（signal_k_tol_bars=1）：连续在线两版 signal 事件序列
     应一致（差异只落在 _frame_keys 集合，事件已被更早帧 yield）；差异
     实证面在**重连**（首连累计重放 + 空幂等集）：
       · 盘中/休市区间重连：A 的假根把 latest 顶远 1 根 → 归属「最新真
         确认根的前一根」的信号 A 丢弃、B 放行（纠正误杀）；
       · 复市后重连：A 的假根 ts 停在名义值 → 归属休市边界根的信号 A 按
         dist=1 放行（假新鲜）、B 按真实 gap 丢弃（纠正假新鲜）。

跑法（需 venv python）：
  python Test/test_replay_p21_delivery_timing.py                    # 默认 fixture + 只出报告
  python Test/test_replay_p21_delivery_timing.py <klines_json> [out.json]
  python Test/test_replay_p21_delivery_timing.py --assert           # 门禁口径：不满足不变式即非 0

fixture 解析顺序：命令行 → `Test/p21_klines_1m.json`（真实 1m，约 1 万根，需另备）
→ `Test/p21_klines_1m.sample.json`（**合成样例**，303 根，只锁交付时点模型）。
一个都没有 ⇒ 打印 `[SKIPPED]` 哨兵并 exit 0（门禁按「缺依赖未验」统计，不当通过）。

`--assert` 钉三条不变式（口径 B = 修复后）：
  ① B 交付的根 ⊆ 数据源真实确认根（不得出现数据源不存在的根 = 假根回潮）；
  ② B 的交付时间戳严格递增（不重放、不倒序）；
  ③ 判别力自证：数据含跨休市根时，口径 A 必须仍产出「数据源不存在的名义根」
     —— 若 A 与 B 同构，这套 A/B 对照就失去意义（护栏恒绿而无拦截力）。
零网络、零模拟盘连接；chan 走 custom:TdxAPI.CtdxAPI 离线链路（同 Backtest.Runner）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
for _p in (REPO_ROOT,):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ── chan 链路（同 Backtest/Runner.py 的离线口径）──────────────────────
from Backtest.Runner import default_chan_config, kl_type_of          # noqa: E402
from Common.CEnum import AUTYPE                                       # noqa: E402
from DataAPI import TdxAPI                                            # noqa: E402
import Chan as ChanMod                                                # noqa: E402
from Trading.Source.SSE import SseSource                              # noqa: E402

DATE_FMT = "%Y/%m/%d %H:%M"
FREQ = "1m"
BAR_MS = 60000
EARLY_DELAY_MS = 1000     # 壁钟帧：bar_end + BAR_COMPLETION_BUFFER(1s)
LATE_DELAY_MS = 7000      # 真根帧：bar_end + 成根延迟（probe_serial 实测 6.2~6.5s，取 7s）


def _ts_of(date_str: str) -> int:
    return int(datetime.strptime(date_str, DATE_FMT).timestamp() * 1000)


# ── 1. 数据加载 ───────────────────────────────────────────────────────
def load_records(path: str):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    rows = data["klines"]
    recs = []
    for r in rows:
        dt = datetime.strptime(r["date"], DATE_FMT)
        recs.append({
            "dt": dt,
            "open": float(r["open"]), "high": float(r["high"]),
            "low": float(r["low"]), "close": float(r["close"]),
            "vol": int(float(r.get("vol") or 0)),
            "amount": float(r.get("amount") or 0),
        })
    return rows, recs


# ── 2. chan 全量计算：确认根时间轴 + bsp 首见帧 ──────────────────────
def run_chan(recs):
    """逐帧 step_load，返回：
    confirm_ts[i]  = 第 i 根（0 基）的确认时间戳（ms）
    bsp_first_seen = {bsp_key: {"first_frame": 帧号, "confirm_idx": 该根序号, "dict": bsp dict}}
    bsp_confirm_seq = [(帧号, [新见 bsp key...])] —— 按帧序的信号出现流
    """
    cfg = default_chan_config()
    confirm_ts = []
    bsp_keys_prev = set()
    bsp_first_seen = {}
    bsp_confirm_seq = []
    with TdxAPI.tdx_data_context(recs):
        chan = ChanMod.CChan(
            code="KQ.m@DCE.i", begin_time=None, end_time=None,
            data_src="custom:TdxAPI.CTdxAPI", lv_list=[kl_type_of(FREQ)],
            config=cfg, autype=AUTYPE.NONE, market_type="stock",
        )
        for frame, _ in enumerate(chan.step_load(), start=1):
            cur_klu = chan[0][-1][-1]
            confirm_ts.append(int(datetime(
                cur_klu.time.year, cur_klu.time.month, cur_klu.time.day,
                cur_klu.time.hour, cur_klu.time.minute).timestamp() * 1000))
            # 本帧可见 bsp 全集（AppSSE :2281 同口径：get_latest_bsp(number=0)）
            cur_keys = set()
            for bsp in chan.get_latest_bsp(idx=0, number=0):
                klu = bsp.klu
                d = klu.time.toFmtStr(DATE_FMT)
                ts = _ts_of(d)
                key = f"{d}|{bsp.type2str()}|{'B' if bsp.is_buy else 'S'}"
                cur_keys.add(key)
                if key not in bsp_keys_prev:
                    f_klu = bsp.bi.get_end_klu()
                    bsp_first_seen[key] = {
                        "first_frame": frame, "confirm_idx": len(confirm_ts) - 1,
                        "ts": ts, "date": d,
                        "dict": {
                            "date": d, "timestamp": ts,
                            "type": bsp.type2str(), "is_buy": bool(bsp.is_buy),
                            "price": round(float(klu.close), 3),
                            "high": round(float(klu.high), 3),
                            "low": round(float(klu.low), 3),
                            "fractal_low": round(float(f_klu.low), 3),
                            "fractal_high": round(float(f_klu.high), 3),
                        },
                    }
            new_keys = sorted(cur_keys - bsp_keys_prev)
            if new_keys:
                bsp_confirm_seq.append((frame, new_keys))
            bsp_keys_prev = cur_keys
    return confirm_ts, bsp_first_seen, bsp_confirm_seq


# ── 3. 帧模型 → 两种口径的帧序列 ─────────────────────────────────────
# bsp 可见性（实盘口径，两版相同——chan 喂入只吃确认根，A/B 无差）：
#   归属根 j 的 bsp 在「chan 确认 j」后进入快照 ≈ 数据源推进到 j+1 的时刻
#   （相邻根 = confirm_ts[j+1]+LATE；休市根 = 复市 late 同公式）。末根不确认 → 不可见。
# 注：离线 step_load 的 bsp 首见帧可能晚于归属根喂入帧（分型右肩确认滞后），
#   该近似只影响 bsps 可见时刻 ±1 根，不影响 A/B 差异方向（差异全部来自
#   klines 末根形态 → latest → dist 与 confirmed bar 交付）。

def _visible_from(v, confirm_ts):
    j = v["confirm_idx"]
    if j + 1 < len(confirm_ts):
        return confirm_ts[j + 1] + LATE_DELAY_MS
    return confirm_ts[j] + BAR_MS + LATE_DELAY_MS  # 末根（回放终点近似）


def _bar_dict(i, confirm_ts):
    return {"date": datetime.fromtimestamp(confirm_ts[i] / 1000).strftime(DATE_FMT),
            "timestamp": confirm_ts[i],
            "open": 0.0, "high": 0.0, "low": 0.0, "close": 0.0,
            "vol": 0}


def gen_frames(confirm_ts, bsp_first_seen):
    """按时刻生成帧：yield (t_ms, kind, i, payload_A, payload_B)。

    klines 只传末根形态（SseSource._on_frame 只读 klines[-1]）：
      · bar_i    = 真确认根 i（confirmed 模式的 _prev_bar 交付值）
      · fake     = A 口径壁钟假根（ts = 名义下一根 = ts_i+60s，**不随休市修正**）
      · prev_A   = A 口径复市后的「被 tick 覆盖的假根」（OHLC 真值、ts 仍名义值）
      · prev_B   = B 口径预览根（ts = 真实下一根）
    """
    N = len(confirm_ts)
    for i in range(N - 1):
        ts_i = confirm_ts[i]
        ts_next = confirm_ts[i + 1]
        gap = ts_next - ts_i
        bar_i = _bar_dict(i, confirm_ts)
        fake = {"date": datetime.fromtimestamp((ts_i + BAR_MS) / 1000).strftime(DATE_FMT),
                "timestamp": ts_i + BAR_MS,
                "open": 0.0, "high": 0.0, "low": 0.0, "close": 0.0, "vol": 0}
        if gap == BAR_MS:
            # early_i：壁钟过界帧（bar_end + 1s）
            t_e = ts_i + BAR_MS + EARLY_DELAY_MS
            vis_e = [v["dict"] for v in bsp_first_seen.values() if _visible_from(v, confirm_ts) <= t_e]
            yield (t_e, "early", i,
                   {"klines": [bar_i, fake], "bsps": vis_e},
                   {"klines": [bar_i], "bsps": vis_e})
            # late_i：数据源推进帧（bar_end + 7s）→ chan 确认根 i；A 的假根被 tick
            # 覆盖成真预览根（ts=ts_next），与 B 同构 → 两版 latest 相同
            t_l = ts_i + BAR_MS + LATE_DELAY_MS
            vis_l = [v["dict"] for v in bsp_first_seen.values() if _visible_from(v, confirm_ts) <= t_l]
            prev = {"date": datetime.fromtimestamp(ts_next / 1000).strftime(DATE_FMT),
                    "timestamp": ts_next,
                    "open": 0.0, "high": 0.0, "low": 0.0, "close": 0.0, "vol": 0}
            yield (t_l, "late", i,
                   {"klines": [bar_i, prev], "bsps": vis_l},
                   {"klines": [bar_i, prev], "bsps": vis_l})
        else:
            # 休市边界：early_i 壁钟照造（假根 ts=ts_i+60s 名义值）
            t_e = ts_i + BAR_MS + EARLY_DELAY_MS
            vis_e = [v["dict"] for v in bsp_first_seen.values() if _visible_from(v, confirm_ts) <= t_e]
            yield (t_e, "early", i,
                   {"klines": [bar_i, fake], "bsps": vis_e},
                   {"klines": [bar_i], "bsps": vis_e})
            # 休市区间帧：假根挂起（A），B 末根仍是真确认根 i
            k = 1
            while ts_i + BAR_MS * (k + 1) + EARLY_DELAY_MS < ts_next + LATE_DELAY_MS:
                t_h = ts_i + BAR_MS * (k + 1) + EARLY_DELAY_MS
                yield (t_h, "holiday", i,
                       {"klines": [bar_i, fake], "bsps": vis_e},
                       {"klines": [bar_i], "bsps": vis_e})
                k += 1
            # 复市 late：chan 确认根 i。A 的假根 OHLC 被 tick 覆盖但 **ts 不变**
            # （61da344 AppSSE.py:1914-1917 只写 OHLC）→ latest 停在名义值；
            # B 的预览根 ts = 真实 ts_next。
            t_l = ts_next + LATE_DELAY_MS
            vis_l = [v["dict"] for v in bsp_first_seen.values() if _visible_from(v, confirm_ts) <= t_l]
            prev_A = {"date": fake["date"], "timestamp": fake["timestamp"],
                      "open": 0.0, "high": 0.0, "low": 0.0, "close": 0.0, "vol": 0}
            prev_B = {"date": datetime.fromtimestamp(ts_next / 1000).strftime(DATE_FMT),
                      "timestamp": ts_next,
                      "open": 0.0, "high": 0.0, "low": 0.0, "close": 0.0, "vol": 0}
            yield (t_l, "reopen_late", i,
                   {"klines": [bar_i, prev_A], "bsps": vis_l},
                   {"klines": [bar_i, prev_B], "bsps": vis_l})


def _default_fixture():
    """默认 fixture：真实 1m 优先，其次合成样例；都没有返回 None（→ 打 SKIPPED 哨兵）。"""
    for p in (os.path.join(HERE, "p21_klines_1m.json"),
              os.path.join(HERE, "p21_klines_1m.sample.json")):
        if os.path.exists(p):
            return p
    return None


def main():
    argv = sys.argv[1:]
    assert_mode = "--assert" in argv
    pos = [a for a in argv if not a.startswith("--")]
    src = pos[0] if pos else _default_fixture()
    if not src or not os.path.exists(src):
        print("[SKIPPED] p21 交付时点回放缺 fixture：Test/p21_klines_1m.json（真实 1m）"
              "与 Test/p21_klines_1m.sample.json（合成样例）都不在 ⇒ 本组件未参与验证")
        return 0
    out_path = pos[1] if len(pos) > 1 else os.path.join(
        tempfile.gettempdir(), "p21_replay_result.json")   # 门禁跑也不落脏仓库
    rows, recs = load_records(src)
    print("数据根数 =", len(recs), "首 =", rows[0]["date"], "末 =", rows[-1]["date"])

    print("chan step_load 计算 bsp（10000 根 1m，约 1~3 分钟）…", flush=True)
    confirm_ts, bsp_first_seen, bsp_confirm_seq = run_chan(recs)
    print("确认根 =", len(confirm_ts), "bsp 总数 =", len(bsp_first_seen),
          "首见帧分布 =", len(bsp_confirm_seq))

    # ── E1: 连续在线回放 ─────────────────────────────────────────
    srcA = SseSource({"freq": FREQ, "bar_mode": "confirmed", "signal_k_tol_bars": 1}, None)
    srcB = SseSource({"freq": FREQ, "bar_mode": "confirmed", "signal_k_tol_bars": 1}, None)
    evA, evB = [], []
    frame_meta = []
    for (t, kind, i, pa, pb) in gen_frames(confirm_ts, bsp_first_seen):
        for ev in srcA._on_frame(pa):
            evA.append((t, kind, i, ev[0], getattr(ev[1], "timestamp", None),
                        getattr(ev[1], "key", None)))
        for ev in srcB._on_frame(pb):
            evB.append((t, kind, i, ev[0], getattr(ev[1], "timestamp", None),
                        getattr(ev[1], "key", None)))
        frame_meta.append((t, kind, i))
    barsA = [(t, kind, ts) for (t, kind, i, et, ts, k) in evA if et == "bar"]
    barsB = [(t, kind, ts) for (t, kind, i, et, ts, k) in evB if et == "bar"]
    sigA = [(t, k) for (t, kind, i, et, ts, k) in evA if et == "signal"]
    sigB = [(t, k) for (t, kind, i, et, ts, k) in evB if et == "signal"]

    print()
    print("=" * 72)
    print("E1 连续在线：bar 交付对比")
    print("=" * 72)
    print("A 口径 bar 事件 =", len(barsA), "  B 口径 bar 事件 =", len(barsB))
    keysA = [ts for (_, _, ts) in barsA]
    keysB = [ts for (_, _, ts) in barsB]
    print("bar 根序列一致 =", keysA == keysB)
    if keysA != keysB:
        sa, sb = set(keysA), set(keysB)
        onlyA = sorted(sa - sb)
        onlyB = sorted(sb - sa)
        print("仅 A 交付的根 =", [datetime.fromtimestamp(t / 1000).strftime(DATE_FMT) for t in onlyA[:5]])
        print("仅 B 交付的根 =", [datetime.fromtimestamp(t / 1000).strftime(DATE_FMT) for t in onlyB[:5]])
        # 找首个顺序差异
        for idx, (a, b) in enumerate(zip(keysA, keysB)):
            if a != b:
                print("首个顺序差异 @ 交付序号", idx, "A =", a, "B =", b)
                break
    # 交付时差（同根 ts 在两版的帧时刻差），分相邻根 / 休市根
    mapB = {}
    for (t, kind, ts) in barsB:
        mapB.setdefault(ts, []).append((t, kind))
    diffs_adj, diffs_gap = [], []
    for (t, kind, ts) in barsA:
        if ts in mapB:
            d = t - mapB[ts][0][0]
            if d > BAR_MS:
                diffs_gap.append((d, kind, ts))
            else:
                diffs_adj.append((d, kind, ts))
    import statistics as st
    if diffs_adj:
        vals = [d for (d, k, ts) in diffs_adj]
        print("相邻根：A 比 B 早交付 n={}，提前量中位 = {}ms（模型 {}ms）".format(
            len(vals), st.median(vals), LATE_DELAY_MS - EARLY_DELAY_MS))
    if diffs_gap:
        print("休市/跳根：A 比 B 早交付 n={}（即 A 在休市前 1s 已交付、B 复市后才交付）：".format(len(diffs_gap)))
        for (d, k, ts) in sorted(diffs_gap, key=lambda x: -x[0])[:10]:
            print("   根 {} 提前 {:.1f} 分钟（kind={}）".format(
                datetime.fromtimestamp(ts / 1000).strftime(DATE_FMT), d / 60000, k))
    n_gap_root = sum(1 for i in range(len(confirm_ts) - 1)
                     if confirm_ts[i + 1] - confirm_ts[i] > BAR_MS)
    print("回放数据中 gap>60s 的根数 =", n_gap_root)
    print()
    print("E1 signal 事件：A =", len(sigA), " B =", len(sigB),
          " 序列一致 =", [k for (_, k) in sigA] == [k for (_, k) in sigB])

    # ── E2: 重连实验 ─────────────────────────────────────────────
    print()
    print("=" * 72)
    print("E2 重连（首连累计重放 + 空幂等集）：signal 放行差异")
    print("=" * 72)
    scen = {"early": 0, "late": 0, "holiday": 0, "reopen_late": 0}
    diff_cnt = {"B_放行_A丢弃": 0, "A_放行_B丢弃": 0}
    diff_samples = []
    scanned = 0
    for (t, kind, i, pa, pb) in gen_frames(confirm_ts, bsp_first_seen):
        scen[kind] += 1
        scanned += 1
        sA = SseSource({"freq": FREQ, "bar_mode": "confirmed", "signal_k_tol_bars": 1}, None)
        sB = SseSource({"freq": FREQ, "bar_mode": "confirmed", "signal_k_tol_bars": 1}, None)
        ka = set(k for (_, k) in
                 [(ev[0], getattr(ev[1], "key", None)) for ev in sA._on_frame(pa)]
                 if k)
        kb = set(k for (_, k) in
                 [(ev[0], getattr(ev[1], "key", None)) for ev in sB._on_frame(pb)]
                 if k)
        if ka != kb:
            onlyA = ka - kb   # A 放行 B 丢弃
            onlyB = kb - ka   # B 放行 A 丢弃
            if onlyB:
                diff_cnt["B_放行_A丢弃"] += 1
            if onlyA:
                diff_cnt["A_放行_B丢弃"] += 1
            if len(diff_samples) < 12:
                ts_i = confirm_ts[i]
                fake_ts = ts_i + BAR_MS
                dA = {k.split("|")[0]: round((fake_ts - bsp_first_seen[k]["ts"]) / BAR_MS, 2)
                      for k in (onlyA | onlyB)}
                dB = {k.split("|")[0]: round((ts_i - bsp_first_seen[k]["ts"]) / BAR_MS, 2)
                      for k in (onlyA | onlyB)}
                diff_samples.append({
                    "t": datetime.fromtimestamp(t / 1000).strftime(DATE_FMT),
                    "kind": kind, "i": i, "latestB": ts_i, "latestA": fake_ts,
                    "distA": dA, "distB": dB,
                    "B放行A丢弃": sorted(onlyB)[:3],
                    "A放行B丢弃": sorted(onlyA)[:3],
                })
    print("重连场景数 =", scanned, scen)
    print("差异场景 =", diff_cnt)
    for s in diff_samples:
        print("  ", json.dumps(s, ensure_ascii=False)[:220])

    # ── E3: 交付延迟的价格影响窗口（1m 粒度上界）───────────────────
    print()
    print("=" * 72)
    print("E3 交付延迟的价格影响窗口（|close_i → open_{i+1}| 与根 i+1 振幅）")
    print("=" * 72)
    gaps_adj, gaps_hol, amp_hol = [], [], []
    for i in range(len(confirm_ts) - 1):
        gap_t = confirm_ts[i + 1] - confirm_ts[i]
        if gap_t == BAR_MS:
            gaps_adj.append(abs(recs[i + 1]["open"] - recs[i]["close"]))
        else:
            gaps_hol.append(abs(recs[i + 1]["open"] - recs[i]["close"]))
            amp_hol.append(recs[i + 1]["high"] - recs[i + 1]["low"])
    import statistics as st
    def pct(a, p):
        a = sorted(a)
        return a[min(len(a) - 1, int(len(a) * p))] if a else 0.0
    if gaps_adj:
        print("相邻根：跳空中位 = {:.2f}，90 分位 = {:.2f}，99 分位 = {:.2f}（n={})".format(
            st.median(gaps_adj), pct(gaps_adj, .9), pct(gaps_adj, .99), len(gaps_adj)))
    if gaps_hol:
        print("休市边界：跳空中位 = {:.2f}，90 分位 = {:.2f}，最大 = {:.2f}（n={})".format(
            st.median(gaps_hol), pct(gaps_hol, .9), max(gaps_hol), len(gaps_hol)))
        print("复市首根全振幅中位 = {:.2f}，90 分位 = {:.2f}（延迟窗口价格影响上界）".format(
            st.median(amp_hol), pct(amp_hol, .9)))

    # ── --assert：门禁口径的三条不变式 ──────────────────────────────
    if assert_mode:
        real_ts = set(confirm_ts)
        problems = []
        phantom_B = [ts for (_, _, ts) in barsB if ts not in real_ts]
        if phantom_B:
            problems.append("B 交付了数据源不存在的根（假根回潮）: %s" % [
                datetime.fromtimestamp(t / 1000).strftime(DATE_FMT)
                for t in phantom_B[:5]])
        seqB = [ts for (_, _, ts) in barsB]
        if seqB != sorted(seqB) or len(seqB) != len(set(seqB)):
            problems.append("B 的交付时间戳非严格递增（重放 / 倒序）")
        phantom_A = [ts for (_, _, ts) in barsA if ts not in real_ts]
        if n_gap_root > 0 and not phantom_A:
            problems.append("口径 A 未产出任何名义根 ⇒ A/B 对照失去判别力"
                            "（模型退化，护栏会恒绿而无拦截力）")
        if problems:
            print()
            for x in problems:
                print("[FAIL]", x)
            print(f"===== p21 交付时点回放: 不变式失败 {len(problems)} 项 =====")
            return 1
        print()
        print("[PASS] 不变式：B 无假根 / 交付时间戳严格递增 / A 仍具判别力"
              f"（A 名义根 {len(phantom_A)} 个，数据 gap 根 {n_gap_root} 个）")

    result = {
        "data": {"n": len(recs), "first": rows[0]["date"], "last": rows[-1]["date"]},
        "chan": {"confirm_bars": len(confirm_ts), "bsp_total": len(bsp_first_seen)},
        "E1": {"barsA": len(barsA), "barsB": len(barsB),
               "bar_seq_same": keysA == keysB,
               "adj_early_n": len(diffs_adj),
               "gap_early_n": len(diffs_gap),
               "gap_roots_in_data": n_gap_root,
               "signalA": len(sigA), "signalB": len(sigB),
               "signal_seq_same": [k for (_, k) in sigA] == [k for (_, k) in sigB],
               "gap_delivery_top": [{"bar": datetime.fromtimestamp(ts / 1000).strftime(DATE_FMT),
                                     "ahead_min": d / 60000, "kind": k}
                                    for (d, k, ts) in sorted(diffs_gap, key=lambda x: -x[0])[:20]]},
        "E2": {"scenes": scen, "diff": diff_cnt, "samples": diff_samples},
        "E3": {"adj_jump_median": st.median(gaps_adj) if gaps_adj else None,
               "adj_jump_p99": pct(gaps_adj, .99) if gaps_adj else None,
               "hol_jump_median": st.median(gaps_hol) if gaps_hol else None,
               "hol_jump_max": max(gaps_hol) if gaps_hol else None,
               "hol_amp_median": st.median(amp_hol) if amp_hol else None,
               "hol_amp_p90": pct(amp_hol, .9) if amp_hol else None},
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print()
    print("OK →", out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
