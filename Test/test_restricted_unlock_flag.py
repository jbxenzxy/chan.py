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
  ③ 常规窗口外的远期批次（60 天后 3%）→ 不提示（避免常年挂徽标）
  ④ 大额批次放宽到 90 天（60 天后 15%）→ 提示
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
  ⑯ 缓存 TTL：解禁/股本走 1 小时（_UNLOCK_CACHE_TTL），不是减持那份 24 小时
     ——否则盘后新发的解禁公告要等一天才上屏
  ⑰ 显示顺序棘轮：解禁徽标必须在减持徽标**前面**（用户 2026-12-05 指定）
运行：python Test/test_restricted_unlock_flag.py
"""
import os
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
    """③ 60 天后 3%（常规窗口 30 天外、且未达大额门槛）→ 不提示"""
    rows = [_row(20270203, 3000, total=100000)]
    assert _flag(rows)["active"] is False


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
    # 窗口按「整段徽标代码」取：注释与分支会变长，取太紧会把断言切在词中间
    seg = js[idx: idx + 3000]
    for token in ("解禁(已)", "解禁(预)", "topPct >= 10", "topPct >= 1", "unlockBadge",
                  "占流通", "float_pct", "topFlow"):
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
    """⑯ 解禁/股本缓存 1 小时（不是减持那份 24 小时），且 ttl 参数真的生效"""
    assert ElTdxAPI._UNLOCK_CACHE_TTL == 3600, \
        "解禁缓存 TTL 应 1 小时，实际 %r" % (ElTdxAPI._UNLOCK_CACHE_TTL,)
    assert ElTdxAPI._REDUCTION_CACHE_TTL == 24 * 3600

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


def main():
    test_moore_threads_unlock_is_reported()
    print("[PASS] ① 摩尔线程 12-07 解禁 39.55% 被识别（事故锚点）")
    test_past_only_rows_do_not_warn()
    print("[PASS] ② 只有历史解禁 → 不提示")
    test_far_small_batch_ignored()
    print("[PASS] ③ 远期小额批次不提示")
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
    print("[PASS] ⑯ 缓存 TTL 1 小时且参数生效")
    test_unlock_badge_rendered_before_reduction()
    print("[PASS] ⑰ 解禁徽标排在减持之前")
    print("ALL 限售解禁徽标 TESTS PASS")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as e:
        print(f"[FAIL] {e}")
        sys.exit(1)
