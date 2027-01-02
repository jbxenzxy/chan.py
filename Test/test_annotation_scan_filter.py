# -*- coding: utf-8 -*-
"""标注扫描过滤口径：只列有文字标注的标的（2027-01-02 用户口径）

用户口径：「股票扫描功能中，扫描模式选标注，只需把有文字标注的筛选出来，
如果仅有画线，无需筛选出来」。

背景：
  · 画线存前端 localStorage（键 chan_draw_lines），不落后端标注库；
  · 后端标注库 text_annotation.json 中可能存在历史遗留的无 text / 空 text
    记录；原 `AppData.get_annotated_codes` 只判 `anns` 非空就出行，且
    `count = len(anns)`，会把没有文字标注的键也列进标注扫描结果。
  · 现口径：键下至少有一条非空白 text 记录才出行，count 只数有文字的条目，
    annotations 只返回有文字的条目。

本用例（临时目录隔离标注文件，不触碰真实标注）：
  ① 仅有空 text / 空白 text / 无 text 字段的键 → 不出现
  ② 有文字标注的键 → 出现，count / annotations 正确
  ③ 混合（有文字 + 空文字）→ count 只数文字条目，annotations 只含有文字的
  ④ freq 过滤照旧（d / w 各自只返回对应周期）
  ⑤ 行契约不变：annotations 条数 == count、字段齐全（code/market/name/freq/
     float_mc）

运行：python Test/test_annotation_scan_filter.py     # 非 0 退出即失败
"""
import os
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)
sys.path.insert(0, _REPO_ROOT)

import _stub_env  # noqa: E402
_stub_env.install()

from App.AppData import app_data  # noqa: E402

_results = []


def rec(tag, name, ok, detail=""):
    _results.append((tag, name, bool(ok)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {tag} {name}")
    if detail:
        print(f"         {detail}")


def _run():
    tmp_dir = tempfile.mkdtemp(prefix="annotation_scan_filter_")
    orig_prop = type(app_data).annotations_file
    with app_data._user_store_lock:
        had_loaded = app_data._annotations_loaded
        orig_annotations = {k: list(v) for k, v in app_data._annotations.items()}
    type(app_data).annotations_file = property(
        lambda self: os.path.join(tmp_dir, "text_annotation.json"))
    try:
        with app_data._user_store_lock:
            app_data._annotations.clear()
            app_data._annotations.update({
                # ② 纯文字标注
                "sh600519_d": [
                    {"date": "2026/12/11", "text": "放量突破", "y_offset": 240},
                ],
                # ③ 混合：一条文字 + 两条空/空白文字
                "sh600000_d": [
                    {"date": "2026/12/11", "text": "真实标注", "y_offset": 0},
                    {"date": "2026/12/12", "text": ""},
                    {"date": "2026/12/13", "text": "   "},
                ],
                # ① 仅画线 / 仅空文字：不应出行
                "sz000001_d": [
                    {"date": "2026/12/12", "text": ""},
                    {"date": "2026/12/13", "text": "   "},
                ],
                "sz000002_d": [
                    {"date": "2026/12/14"},
                ],
                # ④ 周期过滤
                "sh600036_w": [
                    {"date": "2026/12/10", "text": "周线标注", "y_offset": 12},
                ],
            })
            app_data._annotations_loaded = True

        all_rows = app_data.get_annotated_codes("")
        by_code = {}
        for r in all_rows:
            by_code[(r.get("market", "") + r.get("code", ""), r.get("freq"))] = r

        rec("①", "仅有空文字/空白文字/无 text 字段的键 → 不进入标注扫描",
            ("sz000001", "d") not in by_code and ("sz000002", "d") not in by_code,
            f"keys={sorted(by_code)}")

        r519 = by_code.get(("sh600519", "d"))
        rec("②", "有文字标注的键出现，count=1 且 annotations 带文字",
            r519 is not None and r519.get("count") == 1
            and r519.get("annotations") == [{"date": "2026/12/11", "text": "放量突破"}],
            f"row={r519}")

        r600 = by_code.get(("sh600000", "d"))
        rec("③", "混合键：count 只数文字条目、annotations 只含有文字的",
            r600 is not None and r600.get("count") == 1
            and r600.get("annotations") == [{"date": "2026/12/11", "text": "真实标注"}],
            f"row={r600}")

        rows_d = app_data.get_annotated_codes("d")
        rows_w = app_data.get_annotated_codes("w")
        codes_d = sorted(r.get("code") for r in rows_d)
        codes_w = sorted(r.get("code") for r in rows_w)
        rec("④", "freq 过滤照旧：d 不含周线键、w 只返回周线键",
            codes_d == ["600000", "600519"] and codes_w == ["600036"],
            f"d={codes_d} w={codes_w}")

        all_ok = True
        bad = []
        for r in all_rows:
            need = {"code", "market", "name", "freq", "count", "float_mc", "annotations"}
            if not need.issubset(r.keys()):
                all_ok = False
                bad.append(f"缺字段 {need - set(r.keys())}")
            if r.get("count") != len(r.get("annotations") or []):
                all_ok = False
                bad.append(f"{r.get('code')} count={r.get('count')} "
                           f"anns={len(r.get('annotations') or [])}")
            if not all(str(a.get("text", "")).strip() for a in r.get("annotations") or []):
                all_ok = False
                bad.append(f"{r.get('code')} 含空白文字条目")
        rec("⑤", "行契约不变：字段齐全、count==annotations 条数、无空白文字条目",
            all_ok and len(all_rows) == 3, f"rows={len(all_rows)}; {'; '.join(bad[:3])}")
    finally:
        type(app_data).annotations_file = orig_prop
        with app_data._user_store_lock:
            app_data._annotations.clear()
            app_data._annotations.update(orig_annotations)
            app_data._annotations_loaded = had_loaded


_run()
failed = [r for r in _results if not r[2]]
print("\n" + "=" * 64)
print(f"共 {len(_results)} 项，通过 {len(_results) - len(failed)}，失败 {len(failed)}")
for tag, name, _ok in failed:
    print(f"  ✗ {tag} {name}")
print("=" * 64)
sys.exit(1 if failed else 0)
