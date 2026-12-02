# -*- coding: utf-8 -*-
"""
Test/test_shareholder_reduction_direction.py —— 股东增减持「方向」过滤回归
=====================================================================
背景（2026-12-02 实盘事故）：牧原股份 002714 日 K 页徽标常驻
「减持: √ 07-21~07-20」——用户质疑「现在不是 7 月」。核实结果：公司**不存在**
任何减持计划，当天看到的是 2026-07-21 那条「董事/高管增持 5 亿元实施完毕，
承诺 12 个月内不减持」的**锁定承诺**。

根因：F10 7615（CWServ.tdxf10_gg_gdyj / section gdzjcjh）的 N002 方向字段实测
有三种取值 —— `拟减持` / `拟增持` / `承诺不减持`；`get_shareholder_reduction_flag`
用 `"减持" not in direction` 做子串判定，「承诺不减持」字面含「减持」二字，遂被
当成减持计划，配上 2026-07-21~2027-07-20 的一年期承诺窗口 ⇒ 徽标从 7 月一直挂到
次年 7 月。语义上它是「不卖」，与抛压方向正好相反。

判据（全部离线：桩掉 `_fetch_plan_rows`，不出网、不读写 app_data）
  ① 牧原真实两行（承诺不减持 进行中 + 拟增持 完成）→ active=False（事故锚点）
  ② 拟减持 进行中覆盖今日 → active=True，窗口/股比/股东照旧（正向锚点，
     防「过滤过头」把真减持也一起吞掉）
  ③ 承诺不减持 与 拟减持 并存 → 只取拟减持窗口，不得被一年期承诺拉长
  ④ 拟增持 单独存在 → active=False（原有行为不变）
  ⑤ 其它「不减持」写法（不减持承诺）同样排除
  ⑥ 进度黑名单仍生效：拟减持 但进度=完成 → active=False
  ⑦ 跨年窗口：拟减持 2026-11-01~2027-01-31 → start_full/end_full 带年份，
     供前端渲染「2026-11-01~2027-01-31」而不是倒挂的「11-01~01-31」
  ⑧ 前端棘轮：徽标路径必须按 start_full/end_full 判年份（防回退成纯 MM-DD）

运行：python Test/test_shareholder_reduction_direction.py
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

TODAY = "2026-12-01"          # 屏幕上最后一根日 K 的日期


def _row(**over):
    """F10 原始行（键 N001~N012），默认是一条「进行中」的拟减持计划。"""
    row = {
        "N001": "2026-11-01", "N002": "拟减持", "N003": "某股东",
        "N004": "持股5%以上股东", "N005": "1000000", "N006": "1.00",
        "N007": None, "N008": None,
        "N009": "2026-11-01", "N010": "2026-12-31", "N011": "进行中",
    }
    row.update(over)
    return row


# 牧原股份 002714 · 2026-07-21 两条原始行（2026-12-02 实测自 7615 网关）
MUYUAN_ROWS = [
    _row(N001="2026-07-21", N002="承诺不减持", N003="曹治年、高曈、秦牧原等 12 人",
         N004="董事长、董事、总裁…", N005=None, N006=None,
         N009="2026-07-21", N010="2027-07-20", N011="进行中"),
    _row(N001="2026-07-21", N002="拟增持", N003="曹治年、高曈、秦牧原等 12 人",
         N004="董事长、董事、总裁…", N005=None, N006=None,
         N009="2026-06-26", N010="2026-12-25", N011="完成"),
]


def _flag(rows, today=TODAY):
    """桩掉取数入口，跑真实判定链路；调用前后恢复模块级缓存（不污染同进程用例）。"""
    saved_fetch = ElTdxAPI._fetch_plan_rows
    saved_cache = dict(ElTdxAPI._REDUCTION_CACHE)
    ElTdxAPI._REDUCTION_CACHE.clear()
    ElTdxAPI._fetch_plan_rows = lambda _code: [dict(r) for r in rows]
    try:
        return ElTdxAPI.get_shareholder_reduction_flag("sz", "002714", today)
    finally:
        ElTdxAPI._fetch_plan_rows = saved_fetch
        ElTdxAPI._REDUCTION_CACHE.clear()
        ElTdxAPI._REDUCTION_CACHE.update(saved_cache)


def test_promise_not_to_reduce_is_not_a_reduction():
    """① 牧原事故锚点：承诺不减持 + 拟增持(完成) ⇒ 不显示减持徽标"""
    flag = _flag(MUYUAN_ROWS)
    assert flag == {"active": False}, (
        "「承诺不减持」被当成减持计划复活：%r（正是 2026-12-02 牧原 07-21~07-20 事故形态）"
        % (flag,))


def test_real_reduction_still_reported():
    """② 正向锚点：真拟减持不得被过滤"""
    flag = _flag([_row()])
    assert flag.get("active") is True, "真拟减持被误过滤：%r" % (flag,)
    w = flag["windows"][0]
    assert (w["start"], w["end"]) == ("11-01", "12-31"), w
    assert (w["start_full"], w["end_full"]) == ("2026-11-01", "2026-12-31"), w
    assert w["pct"] == 1.0 and w["holder"] == "某股东", w


def test_promise_does_not_extend_real_window():
    """③ 并存时只算拟减持窗口：一年期承诺不得把区间拉到 2027"""
    rows = [
        _row(N001="2026-01-01", N002="承诺不减持", N009="2026-01-01",
             N010="2027-12-31", N011="进行中"),
        _row(N001="2026-11-01", N002="拟减持", N009="2026-11-01",
             N010="2026-12-31", N011="进行中"),
    ]
    flag = _flag(rows)
    w = flag["windows"][0]
    assert (w["start_full"], w["end_full"]) == ("2026-11-01", "2026-12-31"), (
        "承诺期污染了真实减持区间：%r" % (w,))


def test_increase_direction_ignored():
    """④ 拟增持不计入（原有行为不变）"""
    flag = _flag([_row(N002="拟增持")])
    assert flag == {"active": False}, "拟增持被当成减持：%r" % (flag,)


def test_other_not_reduce_wordings_ignored():
    """⑤「不减持」通用否定：别的写法也不得漏进来"""
    for wording in ("不减持承诺", "承诺不减持股份", "不减持"):
        flag = _flag([_row(N002=wording)])
        assert flag == {"active": False}, "%s 被当成减持：%r" % (wording, flag)


def test_completed_plan_still_filtered():
    """⑥ 进度黑名单仍生效（本改动没有把这条链路改坏）"""
    flag = _flag([_row(N011="完成")])
    assert flag == {"active": False}, "已完成的拟减持又被算成抛压：%r" % (flag,)


def test_cross_year_window_keeps_full_dates():
    """⑦ 跨年窗口必须给出带年份的 start_full/end_full（前端据此避免 MM-DD 倒挂）"""
    flag = _flag([_row(N001="2026-11-01", N009="2026-11-01", N010="2027-01-31")])
    w = flag["windows"][0]
    assert (w["start"], w["end"]) == ("11-01", "01-31"), w
    assert (w["start_full"], w["end_full"]) == ("2026-11-01", "2027-01-31"), w


def test_frontend_badge_uses_full_dates_for_cross_year():
    """⑧ 前端棘轮：徽标渲染必须按 start_full/end_full 判年份"""
    path = os.path.join(REPO_ROOT, "Frontend", "app.js")
    with open(path, encoding="utf-8") as f:
        js = f.read()
    assert "_winLabel" in js, "徽标跨年标签函数被删（回退成纯 MM-DD）"
    idx = js.index("_winLabel")
    seg = js[idx: idx + 900]
    for token in ("start_full", "end_full", "y1 !== y2"):
        assert token in seg, "徽标跨年分支缺少 %r（跨年窗口会重新倒挂）" % token


def main():
    test_promise_not_to_reduce_is_not_a_reduction()
    print("[PASS] ① 承诺不减持不再被当成减持（牧原 07-21~07-20 事故锚点）")
    test_real_reduction_still_reported()
    print("[PASS] ② 真拟减持照常上报（窗口/股比/股东）")
    test_promise_does_not_extend_real_window()
    print("[PASS] ③ 承诺期不污染真实减持区间")
    test_increase_direction_ignored()
    print("[PASS] ④ 拟增持仍不计入")
    test_other_not_reduce_wordings_ignored()
    print("[PASS] ⑤「不减持」类其它写法一并排除")
    test_completed_plan_still_filtered()
    print("[PASS] ⑥ 进度黑名单仍生效")
    test_cross_year_window_keeps_full_dates()
    print("[PASS] ⑦ 跨年窗口给出带年份的 full 日期")
    test_frontend_badge_uses_full_dates_for_cross_year()
    print("[PASS] ⑧ 前端徽标按年份分支渲染")
    print("ALL 股东增减持方向过滤 TESTS PASS")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as e:
        print(f"[FAIL] {e}")
        sys.exit(1)
