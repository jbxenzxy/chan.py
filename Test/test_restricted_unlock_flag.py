# -*- coding: utf-8 -*-
"""
Test/test_restricted_unlock_flag.py —— 限售解禁徽标（事前信号）回归
=====================================================================
背景（2026-12-05 用户提出）：减持徽标只看「已公告的减持计划窗口」，是**事后**
信号。摩尔线程 688795 于 2026-12-07 解禁 18590.6 万股（占总股本 39.55%），
而该股当时没有任何减持计划 ⇒ 旧版页面上一个风险提示都没有，用户可能在解禁前
买入。需求：把「限售解禁」也识别出来，与减持并列显示。

数据源：F10 7615 `capital_structure(code, "restricted")`（Entry=
CWServ.tdxf10_gg_gbjg / section xslt）。字段口径以实测为准：
T003 解禁日、T004 解禁数量（万股）、T010 总股本（万股）、T012 实施/预估。

判据（全部离线：桩掉 `_fetch_unlock_rows`，不出网、不读写 app_data）
  ① 摩尔线程真实行 → 2026-12-07 解禁 39.55%、185,906,357 股、state=ahead
     （与公司 2026-11-30 公告逐位吻合；这是本次需求的事故锚点）
  ② 只有历史解禁（牧原 002714 仅 2024-06-24 一条）→ 不提示
  ③ 三档提前量（2026-12-05 用户选定「按流通盘分档」，替代原来的 30/90 两档）：
     ③a 60 天后 3%、占流通 5% → 三档全不达标，不提示
     ③b 40 天后 2%、占流通 13% → 中档（45 天 / 占流通 ≥10%）提示
     ③c 40 天后 3.5%、占流通 3% → 中档（45 天 / 总股本 ≥3%）提示
     ③d 31 天后 1.71%、占流通 3.2%（001388 信通电子实盘形态）→ 不提示：
        基础档 30 天差 1 天、中档两条判据都不够——把边界钉住，不假装覆盖
  ④ 大额档放宽到 90 天（60 天后 15%）→ 提示
  ⑤ 90 天边界（91 天后 15%）→ 不提示
  ⑥ 占比门槛：未来 10 天但仅 0.5% → 不提示（噪声）
  ⑦ 刚解禁（2 天前 3%）→ 提示且 state=past；⑧ 6 天前 → 不提示
  ⑨ 同日多行（首发 5% + 定增 3%）先合并 → 8%，不拆成两条
  ⑩ 总股本缺字段 → pct=None 但仍按常规窗口提示（不因缺字段漏报）
  ⑪ 排序：未解禁在前、已解禁在后；非 A 股 / 指数 → 不提示
  ⑫ 前端棘轮：徽标读 restricted_unlock、含「解禁(已)」文案与 10%/1% 颜色阈值
  ⑬ 引擎棘轮：meta 里出现 restricted_unlock，且与减持是两个独立键
  ⑭ 占流通口径：摩尔线程 185,906,357 / 56,000,000 = 332%（与东财 FREE_RATIO
     331.98% 一致）；分母取「解禁前」流通股本，不是今天的
  ⑮ 多批次推进：同一只票的第二批分母 = 第一批解禁后的流通盘（25% → 20%，
     不是两条都按 25% 算）；股本结构取不到 → float_pct=None，不影响主判定
  ⑯ 缓存 TTL：三项风险徽标取数（减持 / 解禁 / 股本）统一 5 分钟
     ——原 24h/1h 会让盘后新发的公告等一天；ttl 参数本身必须真的生效
  ⑰ 显示顺序棘轮：解禁徽标必须在减持徽标**前面**（用户 2026-12-05 指定）
  ⑱ 减持也按体量分档：max_pct ≥1% 红、0.1~1% 橙、<0.1% 灰（与解禁同尺度）
  ⑲ 缓存命中时风险徽标重判：_refresh_risk_flags 只换 meta（浅拷贝）、
     不动缓存本体；include_extra=False（扫描）时原样返回，不多打网关
  ⑳ 同屏字重一致：两个徽标的行内 font-weight 声明必须相同（都无 or 都有），
     且 .crosshair-info 规则块内不得出现 font-weight —— 曾只有解禁数值段加粗，
     同一行 OHLC / 减持都是常规，看着像"数字没对齐"（用户 2026-12-05 反馈）
运行：python Test/test_restricted_unlock_flag.py
"""
import os
import re
import sys

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TEST_DIR)
sys.path.insert(0, REPO_ROOT)

import typing
if not hasattr(typing, "Self"):
    import typing_extensions
    typing.Self = typing_extensions.Self

from DataAPI import ElTdxAPI  # noqa: E402

TODAY = "2026-12-05"          # 屏幕上最后一根日 K 的日期（周六，摩尔线程解禁前 2 天）
TOTAL = 47002.8217            # 摩尔线程总股本（万股），实测 T010


def _row(date, wan, total=TOTAL, status="实施", source="首发、公开增发网下配售股份",
         ann="2026-11-30"):
    """F10 `restricted` 分区原始行（实测字段 T003/T004/T010/T012/T006/T011）。"""
    return {"T003": date, "T004": wan, "T010": total, "T012": status,
            "T006": source, "T011": ann}


# 摩尔线程 688795 · 2026-12-05 实测自 7615 网关（节选 4 条，含事故那一条）
MOORE_ROWS = [
    _row(20260907, 2577.451),                          # 已实施（9 月那批网下配售）
    _row(20261207, 18590.6357),                        # ★ 事故锚点：39.55%
    _row(20271206, 140, status="预估", ann="20251204"),
    _row(20281205, 14544.0251, status="预估", ann="20251204"),
]

# 摩尔线程 688795 · 股本结构实测（T004 = 该变动日**之后**的流通股本，单位**股**）
MOORE_FLOAT_ROWS = [
    {"T002": "2025-12-05", "T003": 470028217, "T004": 29382386, "T005": 440645831},
    {"T002": "2026-06-05", "T003": 470028217, "T004": 30225490, "T005": 439802727},
    {"T002": "2026-09-07", "T003": 470028217, "T004": 56000000, "T005": 414028217},
    {"T002": "2026-12-07", "T003": 470028217, "T004": 241906357, "T005": 228121860},
]


def _flag(rows, market="sh", code="688795", today=TODAY, float_rows=MOORE_FLOAT_ROWS):
    """桩掉两个取数入口（解禁日历 + 股本结构），跑真实判定链路。

    调用前后恢复模块级缓存（不污染同进程用例）。
    """
    saved_fetch = ElTdxAPI._fetch_unlock_rows
    saved_float = ElTdxAPI._fetch_float_rows
    saved_cache = dict(ElTdxAPI._UNLOCK_CACHE)
    saved_fcache = dict(ElTdxAPI._FLOAT_CACHE)
    ElTdxAPI._UNLOCK_CACHE.clear()
    ElTdxAPI._FLOAT_CACHE.clear()
    ElTdxAPI._fetch_unlock_rows = lambda _code: [dict(r) for r in rows]
    ElTdxAPI._fetch_float_rows = lambda _code: [dict(r) for r in (float_rows or [])]
    try:
        return ElTdxAPI.get_restricted_unlock_flag(market, code, today)
    finally:
        ElTdxAPI._fetch_unlock_rows = saved_fetch
        ElTdxAPI._fetch_float_rows = saved_float
        ElTdxAPI._UNLOCK_CACHE.clear()
        ElTdxAPI._UNLOCK_CACHE.update(saved_cache)
        ElTdxAPI._FLOAT_CACHE.clear()
        ElTdxAPI._FLOAT_CACHE.update(saved_fcache)


def test_moore_threads_unlock_is_reported():
    """① 摩尔线程 2026-12-07 解禁 39.55% 必须被识别（本次需求锚点）"""
    flag = _flag(MOORE_ROWS)
    assert flag["active"] is True, "39.55% 的解禁没被识别，用户仍会在解禁前买入"
    evs = flag["events"]
    assert len(evs) == 1, "除 12-07 外不应有别的事件进窗，实际 %r" % (evs,)
    e = evs[0]
    assert e["date_full"] == "2026-12-07" and e["days"] == 2 and e["state"] == "ahead"
    assert e["pct"] == 39.55, "占比应为 39.55%%（18590.6357/47002.8217），实际 %r" % (e["pct"],)
    assert e["shares"] == 185906357, "股数应为 185,906,357（公告原文），实际 %r" % (e["shares"],)
    assert e["status"] == "实施", "该批次已有解禁公告，状态应为实施，实际 %r" % (e["status"],)
    assert flag["max_pct"] == 39.55


def test_past_only_rows_do_not_warn():
    """② 只有历史解禁（牧原）→ 不提示"""
    rows = [_row(20240624, 15011.2584, total=546535.2559, source="非公开发行限售")]
    flag = _flag(rows, market="sz", code="002714")
    assert flag == {"active": False, "events": []}, flag


def test_far_small_batch_ignored():
    """③a 60 天后 3%、占流通 5% → 三档全不达标，不提示"""
    rows = [_row(20270203, 3000, total=100000)]
    floats = [{"T002": "2026-11-20", "T004": 600000000}]      # 3e7/6e8 = 5%
    assert _flag(rows, float_rows=floats)["active"] is False


def test_mid_tier_by_float_ratio():
    """③b 40 天后 2%、占流通 13% → 中档（45 天 / 占流通 ≥10%）提示"""
    rows = [_row(20270114, 2000, total=100000)]               # 占总股本 2%（不足 3%）
    floats = [{"T002": "2026-11-20", "T004": 150000000}]      # 2e7/1.5e8 = 13.3%
    flag = _flag(rows, float_rows=floats)
    assert flag["active"] is True, "占流通 13% 应靠中档提前 45 天预警"
    e = flag["events"][0]
    assert e["days"] == 40 and e["pct"] == 2.0 and e["float_pct"] == 13.3


def test_mid_tier_by_total_pct():
    """③c 40 天后 3.5%、占流通 2.9% → 中档（45 天 / 总股本 ≥3%）提示"""
    rows = [_row(20270114, 3500, total=100000)]               # 占总股本 3.5%
    floats = [{"T002": "2026-11-20", "T004": 1200000000}]     # 3.5e7/1.2e9 = 2.9%
    flag = _flag(rows, float_rows=floats)
    assert flag["active"] is True, "总股本 3.5% 应自己够中档，不依赖流通口径"


def test_boundary_one_day_outside_base_window():
    """③d 31 天后 1.71%、占流通 3.2%（001388 信通电子实盘形态）→ 不提示

    实盘来源：2026-12-04 收盘后，001388 解禁日 2027-01-04 = 31 天，占总股本
    1.71%、占流通 3.2%；用户 2026-12-05 打开页面只看到「减持」、没有「解禁」。
    基础档 30 天差 1 天，中档两条判据（总股本 ≥3% / 占流通 ≥10%）都不够——
    这里的期望就是「不显示」，下个交易日 days=28 时自然出现。
    """
    rows = [_row(20270105, 1710, total=100000)]               # 1.71%
    floats = [{"T002": "2026-11-20", "T004": 534000000}]      # 1.71e7/5.34e8 = 3.2%
    assert _flag(rows, float_rows=floats)["active"] is False


def test_big_batch_widened_to_90_days():
    """④ 60 天后 15%（≥10% 大额）→ 提示（提前 3 个月预警）"""
    rows = [_row(20270203, 15000, total=100000)]
    flag = _flag(rows)
    assert flag["active"] is True, "大额解禁应放宽到 90 天"
    assert flag["events"][0]["days"] == 60 and flag["events"][0]["pct"] == 15.0


def test_big_pct_beyond_90_days_ignored():
    """⑤ 91 天后 15% → 不提示（超最长窗口）"""
    rows = [_row(20270306, 15000, total=100000)]
    assert _flag(rows)["active"] is False


def test_min_pct_threshold():
    """⑥ 未来 10 天但仅 0.5% → 不提示（噪声门槛 1%）"""
    rows = [_row(20261215, 500, total=100000)]
    assert _flag(rows)["active"] is False


def test_just_unlocked_still_flagged():
    """⑦ 2 天前刚解禁 3% → 提示，state=past（卖压还在消化）"""
    rows = [_row(20261203, 3000, total=100000)]
    flag = _flag(rows)
    assert flag["active"] is True
    assert flag["events"][0]["state"] == "past" and flag["events"][0]["days"] == -2


def test_unlocked_long_ago_ignored():
    """⑧ 6 天前解禁 → 不提示（回看窗口 5 天）"""
    rows = [_row(20261129, 3000, total=100000)]
    assert _flag(rows)["active"] is False


def test_same_day_rows_are_merged():
    """⑨ 同日两行（首发 5% + 定增 3%）合并成 8%，不拆两条"""
    rows = [_row(20261210, 5000, total=100000),
            _row(20261210, 3000, total=100000, source="非公开发行限售")]
    flag = _flag(rows)
    assert len(flag["events"]) == 1, "同日应合并，实际 %r" % (flag["events"],)
    assert flag["events"][0]["pct"] == 8.0
    assert "首发" in flag["events"][0]["source"] and "非公开发行" in flag["events"][0]["source"]


def test_missing_total_shares_does_not_crash():
    """⑩ 总股本缺字段 → pct=None，但常规窗口内仍提示（不因缺字段漏报）"""
    rows = [_row(20261210, 5000, total=None)]
    flag = _flag(rows)
    assert flag["active"] is True and flag["events"][0]["pct"] is None


def test_ordering_and_non_stock_filter():
    """⑪ 未解禁排在前；非 A 股 / 指数不提示"""
    rows = [_row(20261203, 3000, total=100000),      # 已解禁（2 天前）
            _row(20261210, 5000, total=100000)]      # 未解禁（5 天后）
    flag = _flag(rows)
    assert [e["state"] for e in flag["events"]] == ["ahead", "past"], flag["events"]
    assert _flag(MOORE_ROWS, market="hk", code="00700") == {"active": False, "events": []}
    assert _flag(MOORE_ROWS, market="sh", code="000001") == {"active": False, "events": []}


def test_frontend_badge_ratchet():
    """⑫ 前端徽标：读 restricted_unlock、含「解禁(已)」与 10%/1% 颜色阈值"""
    js = open(os.path.join(REPO_ROOT, "Frontend", "app.js"), encoding="utf-8").read()
    idx = js.find("chartData.meta.restricted_unlock")
    assert idx > 0, "前端未读取 meta.restricted_unlock（解禁徽标被删/改名）"
    # 窗口按「整段徽标代码」取：色板声明在 restricted_unlock 判空**之前**（两个
    # 徽标共用），故左边界往前挪到 unlockBadge 声明处，右边界留足注释长度。
    start = js.rfind("let unlockBadge", 0, idx)
    assert start > 0, "找不到 unlockBadge 声明（色板与徽标代码段被拆散）"
    seg = js[start: start + 4000]
    for token in ("解禁(已)", "解禁(预)", "riskColor", "RISK_RED", "RISK_ORANGE",
                  "unlockBadge", "占流通", "float_pct", "topFlow"):
        assert token in seg, "解禁徽标缺少 %r" % (token,)
    # 徽标必须真的拼进 crosshair-info，不能只算不挂
    assert "unlockBadge +\n" in js or "unlockBadge +" in js, "解禁徽标没拼进信息行"


def test_engine_meta_has_independent_unlock_key():
    """⑬ 引擎棘轮：meta 里 restricted_unlock 与 shareholder_reduction 并列（互不替代）"""
    src = open(os.path.join(REPO_ROOT, "App", "AppEngine.py"), encoding="utf-8").read()
    assert '"restricted_unlock"' in src, "meta 缺 restricted_unlock 键"
    assert '"shareholder_reduction"' in src, "减持键被误删"
    idx = src.find('"restricted_unlock"')
    assert "_get_unlock_flag(" in src[idx: idx + 300], "meta 未接 _get_unlock_flag"
    assert "get_restricted_unlock_flag" in src, "未导入限售解禁取数入口"


def test_float_ratio_uses_float_before_unlock():
    """⑭ 占流通口径：摩尔线程 185,906,357 / 56,000,000 = 332%（东财 FREE_RATIO 331.98%）"""
    flag = _flag(MOORE_ROWS)
    e = flag["events"][0]
    assert e["float_shares"] == 56000000, \
        "分母应取「解禁前」流通股本（2026-09-07 变更后 5600 万股），实际 %r" % (e["float_shares"],)
    assert e["float_pct"] == 332.0, "占流通比应为 332%%，实际 %r" % (e["float_pct"],)


def test_multi_batch_float_denominator_progresses():
    """⑮ 多批次推进：第二批分母含第一批解禁量（25% → 20%），不都按今天的流通盘算"""
    rows = [_row(20261210, 5000, total=100000),        # 5 天后，占总股本 5%
            _row(20270103, 5000, total=100000)]        # 29 天后，同样 5%
    floats = [{"T002": "2026-11-20", "T004": 200000000}]   # 流通 2 亿股
    flag = _flag(rows, float_rows=floats)
    evs = flag["events"]
    assert [e["days"] for e in evs] == [5, 29], "应按日期近→远，实际 %r" % (evs,)
    assert evs[0]["float_pct"] == 25.0, "第一批 5e7/2e8 应为 25%%，实际 %r" % (evs[0]["float_pct"],)
    assert evs[0]["float_shares"] == 200000000
    assert evs[1]["float_shares"] == 250000000, \
        "第二批分母应含第一批解禁量，实际 %r" % (evs[1]["float_shares"],)
    assert evs[1]["float_pct"] == 20.0, "第二批 5e7/2.5e8 应为 20%%，实际 %r" % (evs[1]["float_pct"],)


def test_missing_float_rows_degrades_gracefully():
    """⑮b 股本结构取不到 → float_pct=None，总股本口径照旧提示（不因缺辅助数据漏报）"""
    flag = _flag(MOORE_ROWS, float_rows=[])
    e = flag["events"][0]
    assert e["float_pct"] is None and e["float_shares"] is None, e
    assert e["pct"] == 39.55, "总股本口径不应受影响，实际 %r" % (e["pct"],)


def test_f10_cache_honors_ttl():
    """⑯ 三项风险徽标取数统一 5 分钟，且 ttl 参数真的生效"""
    assert ElTdxAPI._UNLOCK_CACHE_TTL == 300, \
        "解禁缓存 TTL 应 5 分钟，实际 %r" % (ElTdxAPI._UNLOCK_CACHE_TTL,)
    assert ElTdxAPI._REDUCTION_CACHE_TTL == 300, \
        "减持缓存 TTL 应 5 分钟（与解禁同频），实际 %r" % (ElTdxAPI._REDUCTION_CACHE_TTL,)

    class _Clock:
        t = 1000.0

        def time(self):
            return self.t

    clock = _Clock()
    saved_time = ElTdxAPI.time
    calls = []
    cache = {}
    ElTdxAPI.time = clock
    try:
        fetch = lambda: (calls.append(1), [{"x": 1}])[1]      # noqa: E731
        ElTdxAPI._f10_cached_fetch("t", "k", fetch, cache, 60)
        clock.t += 59
        ElTdxAPI._f10_cached_fetch("t", "k", fetch, cache, 60)
        assert len(calls) == 1, "TTL 内不该重取，实际取了 %d 次" % len(calls)
        clock.t += 2
        ElTdxAPI._f10_cached_fetch("t", "k", fetch, cache, 60)
        assert len(calls) == 2, "超过 TTL 必须重取（否则盘后新公告要等一天）"
    finally:
        ElTdxAPI.time = saved_time


def test_unlock_badge_rendered_before_reduction():
    """⑰ 顺序棘轮：解禁徽标排在减持徽标之前（用户 2026-12-05 指定）"""
    js = open(os.path.join(REPO_ROOT, "Frontend", "app.js"), encoding="utf-8").read()
    i_unlock = js.find("unlockBadge +")
    i_reduce = js.find("reductionBadge;")
    assert i_unlock > 0, "解禁徽标没拼进 crosshair-info"
    assert i_reduce > 0, "减持徽标没拼进 crosshair-info"
    assert i_unlock < i_reduce, "解禁徽标必须排在减持徽标之前（实际 %d > %d）" % (i_unlock, i_reduce)


def test_reduction_badge_graded_by_size():
    """⑱ 减持也按体量分档（与解禁同尺度），不再恒红"""
    js = open(os.path.join(REPO_ROOT, "Frontend", "app.js"), encoding="utf-8").read()
    idx = js.find("reduction.max_pct")
    assert idx > 0, "减持徽标没读 meta.max_pct（无法按体量分档）"
    seg = js[idx: idx + 900]
    for token in ("rPct >= 1", "rPct >= 0.1", "RISK_RED", "RISK_ORANGE", "RISK_GREY"):
        assert token in seg, "减持分级缺少 %r" % (token,)
    assert "color:#e74c3c" not in js, "仍有硬编码 #e74c3c（应统一走 RISK_* 色板）"


def test_refresh_risk_flags_on_cache_hit():
    """⑲ 缓存命中也重判风险徽标：只换 meta（浅拷贝），不污染缓存本体"""
    from App import AppEngine as engine
    stale = {"active": False, "windows": []}
    cached_meta = {"name": "X", "shareholder_reduction": stale,
                   "restricted_unlock": {"active": False, "events": []}}
    cached_result = {"meta": cached_meta, "klines": [{"date": "2026/12/04"}]}

    saved_r = engine._get_reduction_flag
    saved_u = engine._get_unlock_flag
    seen = []
    engine._get_reduction_flag = lambda m, c, t: seen.append(t) or {"active": True, "windows": [{}]}
    engine._get_unlock_flag = lambda m, c, t: {"active": True, "events": []}
    try:
        fresh = engine._refresh_risk_flags(cached_result, "sz", "300804", True)
        assert fresh is not cached_result, "应返回新 dict，不能就地改缓存对象"
        assert fresh["meta"] is not cached_meta, "meta 必须浅拷贝后再覆盖"
        assert fresh["meta"]["shareholder_reduction"]["active"] is True, "命中缓存也要重判减持"
        assert fresh["meta"]["restricted_unlock"]["active"] is True, "命中缓存也要重判解禁"
        assert cached_meta["shareholder_reduction"] is stale, "缓存本体被污染了"
        assert fresh["klines"] is cached_result["klines"], "K 线应原样复用，不重复计算"
        assert seen == ["2026/12/04"], "基准日应取最后一根 K 线，实际 %r" % (seen,)

        calls = []
        engine._get_reduction_flag = lambda *a: calls.append(1) or {"active": False}
        assert engine._refresh_risk_flags(cached_result, "sz", "300804", False) is cached_result
        assert not calls, "include_extra=False（扫描）不该为风险徽标多打网关"
    finally:
        engine._get_reduction_flag = saved_r
        engine._get_unlock_flag = saved_u


def _badge_assign_stmt(js, marker):
    """取 `marker` 起始的那条赋值语句（到行尾），只用于字重比对。

    必须按行截断：徽标上方注释里出现过 `font-weight:bold` 字样，
    整段切片会把注释一起算进来，判据就永远红。
    """
    idx = js.find(marker)
    assert idx > 0, "找不到 %r 的赋值语句（前端结构变了，需同步本判据）" % (marker,)
    eol = js.find("\n", idx)
    return js[idx: eol if eol > 0 else idx + 600]


def test_risk_badges_share_same_font_weight():
    """⑳ 同屏字重一致：解禁与减持徽标的行内 font-weight 声明必须相同"""
    js = open(os.path.join(REPO_ROOT, "Frontend", "app.js"), encoding="utf-8").read()
    pat = re.compile(r"font-weight\s*:\s*([A-Za-z0-9]+)")
    w_unlock = pat.findall(_badge_assign_stmt(js, "unlockBadge = `"))
    w_reduce = pat.findall(_badge_assign_stmt(js, "reductionBadge = `"))
    assert w_unlock == w_reduce, (
        "解禁徽标字重 %r 与减持徽标字重 %r 不一致——同一行里两种字重会被看成"
        "「数字没对齐」（用户 2026-12-05 反馈）" % (w_unlock, w_reduce))

    # 反向哨兵：CSS 侧不得给这一行整体加字重，否则行内 style 与规则块两处口径
    css = open(os.path.join(REPO_ROOT, "Frontend", "app.css"), encoding="utf-8").read()
    m = re.search(r"\.crosshair-info\s*\{[^}]*\}", css)
    assert m, ".crosshair-info 规则块缺失（样式锚点变了，需同步本判据）"
    assert "font-weight" not in m.group(0), \
        ".crosshair-info 规则块里写了 font-weight，与行内 style 形成两处口径"


def main():
    test_moore_threads_unlock_is_reported()
    print("[PASS] ① 摩尔线程 12-07 解禁 39.55% 被识别（事故锚点）")
    test_past_only_rows_do_not_warn()
    print("[PASS] ② 只有历史解禁 → 不提示")
    test_far_small_batch_ignored()
    print("[PASS] ③a 三档全不达标 → 不提示")
    test_mid_tier_by_float_ratio()
    print("[PASS] ③b 中档靠占流通比升档（45 天）")
    test_mid_tier_by_total_pct()
    print("[PASS] ③c 中档靠总股本比升档（45 天）")
    test_boundary_one_day_outside_base_window()
    print("[PASS] ③d 001388 实盘边界（31 天 1.71%/占流通 3.2%）→ 不提示")
    test_big_batch_widened_to_90_days()
    print("[PASS] ④ 大额批次预警放宽到 90 天")
    test_big_pct_beyond_90_days_ignored()
    print("[PASS] ⑤ 90 天边界外不提示")
    test_min_pct_threshold()
    print("[PASS] ⑥ 1% 占比门槛生效")
    test_just_unlocked_still_flagged()
    print("[PASS] ⑦ 刚解禁仍提示（state=past）")
    test_unlocked_long_ago_ignored()
    print("[PASS] ⑧ 回看窗口外不提示")
    test_same_day_rows_are_merged()
    print("[PASS] ⑨ 同日多行合并")
    test_missing_total_shares_does_not_crash()
    print("[PASS] ⑩ 总股本缺失不崩且不漏报")
    test_ordering_and_non_stock_filter()
    print("[PASS] ⑪ 排序 + 非 A 股/指数过滤")
    test_frontend_badge_ratchet()
    print("[PASS] ⑫ 前端徽标棘轮")
    test_engine_meta_has_independent_unlock_key()
    print("[PASS] ⑬ 引擎 meta 独立键棘轮")
    test_float_ratio_uses_float_before_unlock()
    print("[PASS] ⑭ 占流通口径（332%，分母取解禁前）")
    test_multi_batch_float_denominator_progresses()
    print("[PASS] ⑮ 多批次分母推进（25% → 20%）")
    test_missing_float_rows_degrades_gracefully()
    print("[PASS] ⑮b 股本结构缺失降级")
    test_f10_cache_honors_ttl()
    print("[PASS] ⑯ 缓存 TTL 5 分钟且参数生效")
    test_unlock_badge_rendered_before_reduction()
    print("[PASS] ⑰ 解禁徽标排在减持之前")
    test_reduction_badge_graded_by_size()
    print("[PASS] ⑱ 减持按体量分档（不再恒红）")
    test_refresh_risk_flags_on_cache_hit()
    print("[PASS] ⑲ 命中缓存时风险徽标重判（不污染缓存）")
    test_risk_badges_share_same_font_weight()
    print("[PASS] ⑳ 解禁/减持徽标同屏字重一致")
    print("ALL 限售解禁徽标 TESTS PASS")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as e:
        print(f"[FAIL] {e}")
        sys.exit(1)
