# -*- coding: utf-8 -*-
"""日线价格除数标定守护（2026-12-11，对应提交 76a7e27 新增逻辑）
=====================================================================
背景：`.day` 的整数价格单位并不统一 —— 股票 0.01 元（÷100）、ETF/LOF/基金
0.001 元（÷1000）、可转债 0.0001 元（÷10000）。改动前一律 ÷100，于是
161725 的 0.638 被读成 63.8、可转债 111.4970 被读成 11149.7。修复方式是拿
同标的 `.lc5`（浮点实际价）交叉标定除数，不按代码段硬猜。

**这块逻辑此前零门禁覆盖**：标定错了只表现为「图上的价格差 10~100 倍」，
退化成「永远 100」也全绿 —— 没有任何断言会红。本组件钉 12 条：

  ① 合成股票（raw 1209 / lc5 12.09）        → 100，read 出 close=12.09
  ② 合成 ETF（raw 638 / lc5 0.638）         → 1000，close=0.638
  ③ 合成可转债（raw 1114970 / lc5 111.4970）→ 10000，close=111.497
  ④ 缺 .lc5 → 回退 100 且**不写缓存**；补上 .lc5 后立刻标出 1000（不用重启）
  ⑤ 有 .lc5 但无同日交集 → 回退 100 + 只告警一次（原因可诊断、不刷屏、不缓存）
  ⑥ 四种候选都超 2% 容差 → 回退 100（不瞎猜）
  ⑦ hk/ds 早退 100（扩展市场是 float 实际价，不走整数折算）
  ⑧ read_tdx_day_file 不传 price_divisor 仍走旧行为（向后兼容）
  ⑨ 标定成功的结论命中进程内缓存（文件删掉后仍返回同一除数）
  ⑩ 交集空但两侧末根差 3 天（.day 停在周五、.lc5 已有周一）→ 末根二次标定救回
  ⑪ 两侧末根差 8 天 > 5 天守卫 → 仍回退（不把「停牌 + 新数据」误判成同一日）
  ⑫ 周线重采样 4 位：周 high = 周内日线最高（111.525，不再被 round(x,2) 裁成 111.53）

隔离：合成 .day/.lc5 全落 tempfile 目录；vipdoc_dir 注入后**还原**；缓存与
告警集合测试前后清空 —— 不碰真实通达信目录，也不污染进程状态。

运行：python Test/test_day_divisor_calib.py
"""
import os
import struct
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _REPO_ROOT)

from DataAPI import TdxAPI  # noqa: E402

results = []


def rec(no, title, ok, detail=""):
    results.append((ok, no, title, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {no} {title}")
    if detail:
        print(f"        {detail}")


# ── 合成记录 ───────────────────────────────────────────────────────
def _day_rec(date_int, o, h, l, c):
    """.day：日期(I4) 开(I4) 高(I4) 低(I4) 收(I4) 额(f4) 量(I4) 保留(I4)"""
    return struct.pack("<IIIIIfII", date_int, o, h, l, c, 0.0, 0, 0)


def _lc5_rec(y, mo, d, o, h, l, c):
    """.lc5：日期(u2 编码) 时间(u2) 开(f4) 高(f4) 低(f4) 收(f4) 额(f4) 量(u4) 保留(u4)"""
    dr = (y - 2004) * 2048 + mo * 100 + d
    return struct.pack("<HHfffffII", dr, 900, o, h, l, c, 0.0, 0, 0)


def _write(vp, market, code, day_rows, lc5_rows=None):
    d = os.path.join(vp, market, "lday")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f"{market}{code}.day"), "wb") as f:
        for r in day_rows:
            f.write(_day_rec(*r))
    if lc5_rows is not None:
        m = os.path.join(vp, market, "fzline")
        os.makedirs(m, exist_ok=True)
        with open(os.path.join(m, f"{market}{code}.lc5"), "wb") as f:
            for r in lc5_rows:
                f.write(_lc5_rec(*r))


class _LogCap:
    """只收 warning：用来断言「失败告警恰好一次」。"""

    def __init__(self):
        self.warns = []

    def warning(self, msg, *a, **k):
        self.warns.append(str(msg))

    def __getattr__(self, name):
        def _noop(*a, **k):
            return None
        return _noop


def main():
    print("=" * 62)
    print("日线价格除数标定守护（.day 整数价 ÷ 100/1000/10000）")
    print("=" * 62)

    vp = tempfile.mkdtemp(prefix="day_div_")
    old_vp = TdxAPI._tdx_config.get("vipdoc_dir")
    TdxAPI.set_tdx_config(vipdoc_dir=vp)
    TdxAPI._DAY_PRICE_DIVISOR_CACHE.clear()
    TdxAPI._DAY_DIVISOR_WARNED.clear()
    try:
        # ① 股票
        _write(vp, "sz", "000001",
               [(20240102, 1200, 1215, 1195, 1209)],
               [(2024, 1, 2, 12.00, 12.15, 11.95, 12.09)])
        div = TdxAPI._calibrate_day_divisor("sz", "000001")
        fp = TdxAPI.find_day_file("sz", "000001")
        close = TdxAPI.read_tdx_day_file(fp, price_divisor=div)[-1]["close"]
        rec("①", "股票（0.01 元）→ 100，read 出 12.09", div == 100 and abs(close - 12.09) < 1e-9,
            f"divisor={div} close={close}")

        # ② ETF
        _write(vp, "sz", "159915",
               [(20240102, 636, 642, 635, 638)],
               [(2024, 1, 2, 0.636, 0.642, 0.635, 0.638)])
        div = TdxAPI._calibrate_day_divisor("sz", "159915")
        close = TdxAPI.read_tdx_day_file(TdxAPI.find_day_file("sz", "159915"),
                                         price_divisor=div)[-1]["close"]
        rec("②", "ETF/LOF（0.001 元）→ 1000，read 出 0.638",
            div == 1000 and abs(close - 0.638) < 1e-9, f"divisor={div} close={close}")

        # ③ 可转债
        _write(vp, "sz", "127045",
               [(20240102, 1114900, 1115100, 1114800, 1114970)],
               [(2024, 1, 2, 111.49, 111.51, 111.48, 111.4970)])
        div = TdxAPI._calibrate_day_divisor("sz", "127045")
        close = TdxAPI.read_tdx_day_file(TdxAPI.find_day_file("sz", "127045"),
                                         price_divisor=div)[-1]["close"]
        rec("③", "可转债（0.0001 元）→ 10000，read 出 111.497",
            div == 10000 and abs(close - 111.497) < 1e-6, f"divisor={div} close={close}")

        # ④ 缺 .lc5 → 回退 100、不缓存；补数据后不用重启
        _write(vp, "sz", "161725", [(20240102, 636, 642, 635, 638)])
        d1, why1 = TdxAPI._calibrate_day_divisor_why("sz", "161725")
        got1 = TdxAPI._day_price_divisor("sz", "161725")
        cached_after_fail = ("sz", "161725") in TdxAPI._DAY_PRICE_DIVISOR_CACHE
        _write(vp, "sz", "161725", [(20240102, 636, 642, 635, 638)],
               [(2024, 1, 2, 0.636, 0.642, 0.635, 0.638)])
        got2 = TdxAPI._day_price_divisor("sz", "161725")
        rec("④", "缺 .lc5 → 100 且不缓存；补上后立刻 1000（免重启）",
            d1 == 100 and why1 == "no_min_file" and got1 == 100 and not cached_after_fail
            and got2 == 1000,
            f"why={why1} 首次={got1} 写入缓存={cached_after_fail} 补数据后={got2}")

        # ⑤ 有 .lc5 但无同日交集（真机 sh501023 形状：.day 停更、.lc5 只有近期）
        _write(vp, "sz", "501023",
               [(20211011, 1195, 1195, 1181, 1185)],
               [(2026, 12, 10, 1.185, 1.185, 1.185, 1.185)])
        why2 = TdxAPI._calibrate_day_divisor_why("sz", "501023")[1]
        cap = _LogCap()
        old_log = TdxAPI.log
        TdxAPI.log = cap
        try:
            a = TdxAPI._day_price_divisor("sz", "501023")
            b = TdxAPI._day_price_divisor("sz", "501023")
        finally:
            TdxAPI.log = old_log
        rec("⑤", "无同日交集 → 回退 100，只告警一次且原因可诊断",
            why2 == "no_overlap" and a == 100 and b == 100 and len(cap.warns) == 1
            and "no_overlap" in cap.warns[0],
            f"why={why2} 两次={a}/{b} 告警 {len(cap.warns)} 条"
            + ("" if len(cap.warns) != 1 else f"（{cap.warns[0][:48]}…）"))

        # ⑥ 四种候选都超容差 → 不瞎猜
        _write(vp, "sz", "300001",
               [(20240102, 1200, 1215, 1195, 1209)],
               [(2024, 1, 2, 5.0, 5.0, 5.0, 5.0)])
        why3 = TdxAPI._calibrate_day_divisor_why("sz", "300001")[1]
        rec("⑥", "四种除数都超 2% 容差 → 回退 100（不瞎猜）", why3 == "out_of_tol",
            f"why={why3}")

        # ⑦ hk/ds 早退
        rec("⑦", "hk/ds 早退 100（float 实际价，不走整数折算）",
            TdxAPI._day_price_divisor("hk", "00700") == 100
            and TdxAPI._day_price_divisor("ds", "123456") == 100,
            "无文件依赖，纯分支判定")

        # ⑧ 缺省 divisor 保持旧行为
        close = TdxAPI.read_tdx_day_file(TdxAPI.find_day_file("sz", "000001"))[-1]["close"]
        rec("⑧", "read_tdx_day_file 不传 price_divisor 仍走旧 ÷100", abs(close - 12.09) < 1e-9,
            f"close={close}")

        # ⑨ 标定成功的结论命中缓存
        _write(vp, "sz", "510300",
               [(20240102, 3850, 3862, 3845, 3858)],
               [(2024, 1, 2, 3.850, 3.862, 3.845, 3.858)])
        first = TdxAPI._day_price_divisor("sz", "510300")
        os.remove(TdxAPI._min_file_path("sz", "510300"))
        second = TdxAPI._day_price_divisor("sz", "510300")
        rec("⑨", "标定成功结论命中进程缓存（删掉 .lc5 仍返回同值）",
            first == 1000 and second == first, f"首次={first} 删文件后={second}")

        # ⑩ 交集为空但两侧末根只差 3 天 → 用末根二次标定救回（P3-2）
        #    形状：.day 停在周五（2024-01-05），.lc5 已有周一（2024-01-08）的分钟线
        _write(vp, "sz", "159999",
               [(20240105, 3850, 3862, 3845, 3858)],
               [(2024, 1, 8, 3.858, 3.858, 3.858, 3.858)])
        div, why = TdxAPI._calibrate_day_divisor_why("sz", "159999")
        rec("⑩", "交集空 + 两侧末根差 3 天 → 末根二次标定出 1000（不再回退 100）",
            div == 1000 and why == "ok", f"divisor={div} why={why}")

        # ⑪ 日期守卫：末根差 8 天 > 5 → 仍回退（不把「停牌 + 新数据」当同一日）
        _write(vp, "sz", "159998",
               [(20240101, 3850, 3862, 3845, 3858)],
               [(2024, 1, 9, 3.858, 3.858, 3.858, 3.858)])
        div2, why2b = TdxAPI._calibrate_day_divisor_why("sz", "159998")
        rec("⑪", "两侧末根差 8 天 > 5 天守卫 → 仍回退 100 + no_overlap",
            div2 == 100 and why2b == "no_overlap", f"divisor={div2} why={why2b}")

        # ⑫ 周线重采样精度：日线已是 4 位（转债 0.0001 元），周线不许再裁回 2 位
        #    （P3-1：round(x,2) 会让周线 high 2.416 → 2.42，笔端点贴不到影线尖端）
        _write(vp, "sz", "113575",
               [(20240102, 1114900, 1115100, 1114800, 1114970),
                (20240103, 1114970, 1115250, 1114950, 1115200),
                (20240104, 1115200, 1115220, 1114900, 1115000)],
               [(2024, 1, 4, 111.52, 111.522, 111.49, 111.50)])
        day = TdxAPI.read_tdx_day_file(TdxAPI.find_day_file("sz", "113575"),
                                       price_divisor=10000)
        wk = TdxAPI._resample_day_to_week(day)
        rec("⑫", "周线 OHLC 4 位：周 high = 周内日线最高（111.525，不是 111.53/111.52）",
            len(wk) == 1 and wk[0]["high"] == 111.525 and wk[0]["close"] == 111.5,
            f"周 high={wk[0]['high'] if wk else None} close={wk[0]['close'] if wk else None}")
    finally:
        TdxAPI._tdx_config["vipdoc_dir"] = old_vp
        TdxAPI._DAY_PRICE_DIVISOR_CACHE.clear()
        TdxAPI._DAY_DIVISOR_WARNED.clear()

    print()
    bad = [r for r in results if not r[0]]
    if bad:
        print(f"===== 日线除数标定守护: 失败 {len(bad)} 项 =====")
        for ok, no, title, _ in bad:
            print(" -", no, title)
        return False
    print(f"===== 日线除数标定守护: 全部通过（{len(results)} 项）=====")
    return True


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
