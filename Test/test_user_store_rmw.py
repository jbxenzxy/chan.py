# -*- coding: utf-8 -*-
"""user_store 并发 RMW 动态守护：标注并发读写不丢失更新
=====================================================================
背景：「功能 × 并发安全矩阵」的 **选点/删点/标注** 行，
其多标签页 ✅ 判定依据是 `_user_store_lock`（RLock）串行化全部用户
持久化数据的读-改-写 + 原子落盘。此前该锁只有静态扫描守护
（test_lock_completeness）与遍历安全性动态测试（test_lock_v6_fixes ①，
读者 vs 写者不崩），**「并发写者之间不丢失更新」没有动态用例**——
若有人把 add_annotation 的锁去掉或改细粒度，RMW 立刻丢更新，静默。

本用例用并发压测锁死 RMW 原子性（压测量级足以让无锁版必然翻车）：
  ① N 线程并发 add_annotation 到不同 key —— 终态条数 == N×M（无丢失）
  ② 同 key 并发 add 不同文本 —— 终态 == N×M 条唯一文本（无丢失）
  ③ 同 key 并发 add 相同文本 —— 去重语义成立：终态每文本恰 1 条
  ④ 先并发 add 后并发 delete —— 终态 == 添加数 − 删除数（无复活/误删）

注：get_annotations_for 返回的是内部 list 本体（与 N2 裸 property 同款
契约缺口，下游仅序列化只读使用）。本用例不锁定该泄漏行为，只锁并发
正确性；若后续给读路径补快照，本用例无需改动。

运行：python Test/test_user_store_rmw.py
"""
import os
import sys
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _REPO_ROOT)

from App.AppData import app_data  # noqa: E402

results = []


def rec(no, title, ok, detail=""):
    results.append((ok, no, title, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {no} {title}")
    if detail:
        print(f"        {detail}")


_CLEANUP_CODES = []


def _mk_code(i):
    """压测专用代码段（sh9xxxxx 不与真实行情/历史数据混淆）"""
    _CLEANUP_CODES.append(f"sh{900000 + i}")
    return _CLEANUP_CODES[-1]


def _purge_test_range():
    """清扫 sh9xxxxx 压测专用区间（含历史残留），并回写落盘。

    annotations 文件已由 main() 重定向到临时目录（2026-10-02）：压测
    全程不触碰真实 App/text_annotation.json，中途崩溃也不会把 sh9*
    压测条目留在真实文件里；本函数照旧在压测前清 sh9* 区间保证计数
    基线干净，压测后由 _cleanup() 收尾。
    """
    junk = [k for k in list(app_data._annotations) if k.startswith("sh9")]
    for k in junk:
        app_data._annotations.pop(k, None)
    if junk:
        app_data.save_annotations()


def _cleanup():
    for c in _CLEANUP_CODES:
        app_data.delete_all_annotations(c, "d")
        app_data._annotations.pop(f"{c}_d", None)
    _CLEANUP_CODES.clear()
    _purge_test_range()


def _run_threads(jobs):
    """jobs: [(fn, args), ...] —— 参数显式随任务携带，防丢参静默崩溃"""
    ts = [threading.Thread(target=fn, args=args) for fn, args in jobs]
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    return ts


# ── ① 跨 key 并发 add：无丢失更新 ──────────────────────────────────
def test_add_distinct_keys():
    N_THREADS, N_KEYS = 4, 100
    errs = []

    def worker(w):
        try:
            for k in range(N_KEYS):
                code = f"sh{900000 + w * N_KEYS + k}"
                if not app_data.add_annotation(code, "d", "2024-01-02", f"t{w}"):
                    errs.append(f"w{w} add {code} 返回 False")
        except Exception as e:                          # noqa: BLE001
            errs.append(repr(e))

    _run_threads([(worker, (w,)) for w in range(N_THREADS)])
    expected_codes = [f"sh{900000 + i}" for i in range(N_THREADS * N_KEYS)]
    total = sum(len(app_data._annotations.get(f"{c}_d", []))
                for c in expected_codes)
    ok = not errs and total == N_THREADS * N_KEYS
    rec("①", "跨 key 并发 add 无丢失更新", ok,
        f"{N_THREADS} 线程 × {N_KEYS} key → 终态 {total} 条（期望 {N_THREADS * N_KEYS}）"
        + ("" if ok else f"；问题: {errs[0] if errs else '终态条数不符（丢失更新）'}"))


# ── ② 同 key 并发 add 不同文本：无丢失更新 ─────────────────────────
def test_add_same_key_distinct_text():
    code = _mk_code(990001)
    N_THREADS, N_TEXT = 4, 50
    errs = []

    def worker(w):
        try:
            for n in range(N_TEXT):
                app_data.add_annotation(code, "d", "2024-01-03", f"w{w}:{n}")
        except Exception as e:                          # noqa: BLE001
            errs.append(repr(e))

    _run_threads([(worker, (w,)) for w in range(N_THREADS)])
    got = app_data._annotations.get(f"{code}_d", [])
    ok = not errs and len(got) == N_THREADS * N_TEXT
    rec("②", "同 key 并发 add 不同文本无丢失", ok,
        f"{N_THREADS} 线程 × {N_TEXT} 文本 → 终态 {len(got)} 条"
        f"（期望 {N_THREADS * N_TEXT}）" + ("" if ok else f"；问题: {errs[0] if errs else '终态条数不符（丢失更新）'}"))


# ── ③ 同 key 并发 add 相同文本：去重语义成立 ───────────────────────
def test_add_same_key_dedup():
    code = _mk_code(990002)
    N_THREADS, N_TRY = 4, 50
    errs = []

    def worker(w):
        try:
            for _ in range(N_TRY):
                app_data.add_annotation(code, "d", "2024-01-04", "dup")
        except Exception as e:                          # noqa: BLE001
            errs.append(repr(e))

    _run_threads([(worker, (w,)) for w in range(N_THREADS)])
    got = app_data._annotations.get(f"{code}_d", [])
    ok = not errs and len(got) == 1
    rec("③", "同 key 并发 add 相同文本恰去重为 1", ok,
        f"{N_THREADS} 线程 × {N_TRY} 次重复添加 → 终态 {len(got)} 条（期望 1）")


# ── ④ 先并发 add 后并发 delete：无复活/误删 ────────────────────────
def test_concurrent_delete():
    code = _mk_code(990003)
    N_THREADS, N_TEXT = 4, 50
    texts = [f"w{w}:{n}" for w in range(N_THREADS) for n in range(N_TEXT)]

    def adder(w):
        for n in range(N_TEXT):
            app_data.add_annotation(code, "d", "2024-01-05", f"w{w}:{n}")

    _run_threads([(adder, (w,)) for w in range(N_THREADS)])
    before = len(app_data._annotations.get(f"{code}_d", []))

    # 删除一半文本（确定性目标集），并发执行
    to_delete = texts[: len(texts) // 2]
    chunk = (len(to_delete) + N_THREADS - 1) // N_THREADS

    def deleter(w):
        part = to_delete[w * chunk:(w + 1) * chunk]
        for t in part:
            app_data.delete_annotation(code, "d", "2024-01-05", t)

    _run_threads([(deleter, (w,)) for w in range(N_THREADS)])
    remain = {a["text"] for a in app_data._annotations.get(f"{code}_d", [])}
    expect = set(texts[len(to_delete):])
    ok = before == len(texts) and remain == expect
    rec("④", "并发 delete 无复活/误删", ok,
        f"添加 {before}（期望 {len(texts)}）→ 删 {len(to_delete)} → "
        f"剩 {len(remain)}（期望 {len(expect)}）")


# ── ⑤ update_annotation：旧身份 → 新身份一次改写（标注拖动换锚定 K 线走这条）──
def test_update_annotation_atomic():
    code = _mk_code(990900)
    app_data.delete_all_annotations(code, "d")
    app_data._annotations.pop(f"{code}_d", None)
    app_data.add_annotation(code, "d", "2024-01-01", "A", 100)
    app_data.add_annotation(code, "d", "2024-01-02", "B", 200)
    errs = []

    def lst():
        return app_data._annotations.get(f"{code}_d", [])

    if not app_data.update_annotation(code, "d", "2024-01-01", "A", "2024-02-01", "A", 333):
        errs.append("换 date 返回 False")
    moved = [a for a in lst() if a.get("date") == "2024-02-01" and a.get("text") == "A"]
    if len(lst()) != 2:
        errs.append(f"换 date 后条数 {len(lst())}（期望 2，说明不是原子改写）")
    if len(moved) != 1 or moved[0].get("y_offset") != 333:
        errs.append(f"新身份不对: {moved}")
    # 旧身份已不存在 ⇒ False，且不得凭空造一条
    if app_data.update_annotation(code, "d", "2024-01-01", "A", "2024-03-01", "A", 1):
        errs.append("旧身份已不存在却返回 True")
    if any(a.get("date") == "2024-03-01" for a in lst()):
        errs.append("凭空多了一条")
    # 目标身份已存在 ⇒ 去重合并（不出现两条同 date 同 text）
    if not app_data.update_annotation(code, "d", "2024-01-02", "B", "2024-02-01", "A", 444):
        errs.append("合并返回 False")
    same = [a for a in lst() if a.get("date") == "2024-02-01" and a.get("text") == "A"]
    if len(same) != 1 or same[0].get("y_offset") != 444:
        errs.append(f"合并口径不对: {lst()}")
    rec("⑤", "update_annotation 旧身份→新身份一次改写（换 date / 去重合并 / 旧身份缺失）",
        not errs, "；".join(errs) or f"终态 {lst()}")


# ── ⑥ 同文字整组平移：提交顺序决定存活条数（前端 _annMoveOrder 是唯一防线）──
def test_group_move_same_text_order():
    """两条同文字标注 A(d05)/B(d07) 整组右移两格：A→d07、B→d09。

    后端 update 对「新身份已存在」按 add 口径去重合并 ⇒ **先提交 A** 时，A 的落点
    正是 B 的原点，A 被合并删掉、B 再挪走 → 两条剩一条（且两次都返回 True，静默）。
    所以前端必须先腾空落点（右移从右往左）并串行提交。
    """
    code = _mk_code(990901)

    def reset():
        app_data.delete_all_annotations(code, "d")
        app_data._annotations.pop(f"{code}_d", None)
        app_data.add_annotation(code, "d", "2024-01-05", "支撑", 100)
        app_data.add_annotation(code, "d", "2024-01-07", "支撑", 300)

    def lst():
        return sorted((a.get("date"), a.get("y_offset"))
                      for a in app_data._annotations.get(f"{code}_d", []))

    errs = []
    # 先腾空落点（右移从右往左）：B 先走 d07→d09，A 再 d05→d07 ⇒ 两条都在
    reset()
    app_data.update_annotation(code, "d", "2024-01-07", "支撑", "2024-01-09", "支撑", 300)
    app_data.update_annotation(code, "d", "2024-01-05", "支撑", "2024-01-07", "支撑", 100)
    good = lst()
    if good != [("2024-01-07", 100), ("2024-01-09", 300)]:
        errs.append(f"按方向排序后应两条都在，实际 {good}")
    # 顺序颠倒（A 先落 B 的原点）⇒ 去重合并发生：这正是前端必须排序的理由。
    # 断言口径（双向）：**正序两条全活必须绿**；逆序只断言「合并发生了」——
    # 即同文字不允许出现同日期重复，而**不**断言「必然少一条」。理由：合并是
    # 当前口径下的有损兜底，将来若改成「拒绝合并 / 返回 merged 让前端提示」，
    # 把「少一条」钉成规格会让改动者假红。
    reset()
    ok1 = app_data.update_annotation(code, "d", "2024-01-05", "支撑", "2024-01-07", "支撑", 100)
    ok2 = app_data.update_annotation(code, "d", "2024-01-07", "支撑", "2024-01-09", "支撑", 300)
    bad = lst()
    bad_dates = [d for d, _ in bad]
    if not (ok1 and ok2):
        errs.append(f"逆序两次 update 都应返回 True（合并也算成功），实际 ok={ok1}/{ok2}")
    if len(bad_dates) != len(set(bad_dates)):
        errs.append(f"逆序出现同日期同文字重复 ⇒ 去重合并没生效: {bad}")
    rec("⑥", "同文字整组平移：按位移方向排序两条全活；逆序合并发生（同日期不重复）",
        not errs, "；".join(errs) or f"正序 {good} / 逆序 {bad}")


# ── ⑦ merged 标记：合并是**有损**的，后端必须能告诉前端「这次合并掉了」──
def test_update_annotation_merged_flag():
    """return_detail=True 时 update_annotation 带出 merged，默认仍返回 bool。

    /save/annotation 的 update 分支靠这个标记给用户提示；漏掉它就退化成
    「拖动后标注自己没了、两次请求都返回 ok」的静默丢条。
    """
    code = _mk_code(990902)
    app_data.delete_all_annotations(code, "d")
    app_data._annotations.pop(f"{code}_d", None)
    app_data.add_annotation(code, "d", "2024-03-01", "支撑", 100)
    app_data.add_annotation(code, "d", "2024-03-02", "支撑", 200)

    errs = []
    # 普通改写：不合并
    plain = app_data.update_annotation(code, "d", "2024-03-01", "支撑",
                                       "2024-03-03", "支撑", 111, return_detail=True)
    if plain != {"ok": True, "merged": False}:
        errs.append(f"普通改写应 ok/merged=False，实际 {plain}")
    # 落点已有同日期同文字：合并
    m = app_data.update_annotation(code, "d", "2024-03-02", "支撑",
                                   "2024-03-03", "支撑", 222, return_detail=True)
    if m != {"ok": True, "merged": True}:
        errs.append(f"命中去重合并应 merged=True，实际 {m}")
    # 旧身份不存在：ok=False 且不算合并
    miss = app_data.update_annotation(code, "d", "2024-09-09", "支撑",
                                      "2024-09-10", "支撑", 0, return_detail=True)
    if miss != {"ok": False, "merged": False}:
        errs.append(f"旧身份不存在应 ok=False/merged=False，实际 {miss}")
    # 默认口径不变：老调用方拿到的还是 bool（不是 dict —— dict 恒真值会吞掉失败）
    if app_data.update_annotation(code, "d", "2024-09-09", "支撑",
                                  "2024-09-10", "支撑", 0) is not False:
        errs.append("默认返回值必须是 bool False，不能是 dict/namedtuple")
    rec("⑦", "update_annotation 合并标记 merged + 默认返回 bool 向后兼容",
        not errs, "；".join(errs) or f"{plain} / {m} / {miss}")


def main():
    print("=" * 60)
    print("user_store 并发 RMW 守护（审计 v1.3 §四 选点/删点/标注行）")
    print("=" * 60)
    # 持久化隔离（2026-10-02）：标注文件重定向到临时目录（类属性替换
    # 手法对齐 test_lock_v6_fixes ③）。
    import tempfile
    _prop_orig = type(app_data).annotations_file
    _ud = tempfile.mkdtemp(prefix="rmw_anno_")
    type(app_data).annotations_file = property(
        lambda self: os.path.join(_ud, "text_annotation.json"))
    try:
        _purge_test_range()          # 压测前清 sh9* 基线（含历史残留）
        try:
            test_add_distinct_keys()
            test_add_same_key_distinct_text()
            test_add_same_key_dedup()
            test_concurrent_delete()
            test_update_annotation_atomic()
            test_group_move_same_text_order()
            test_update_annotation_merged_flag()
        finally:
            _cleanup()
    finally:
        type(app_data).annotations_file = _prop_orig

    print()
    bad = [r for r in results if not r[0]]
    if bad:
        print(f"===== user_store RMW 守护: 失败 {len(bad)} 项 =====")
        for ok, no, title, _ in bad:
            print(" -", no, title)
        return False
    print(f"===== user_store RMW 守护: 全部通过（{len(results)} 项）=====")
    return True


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
