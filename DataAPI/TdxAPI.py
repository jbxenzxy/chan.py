"""
通达信本地文件数据源适配器（供 chan.py 的 custom 数据源使用）
包含：适配器类 + 二进制文件读取 + 周期合成 + 前复权处理 + 数据加载管道

前复权功能：
  基于通达信除权除息数据（xdxr），对原始K线进行前复权处理。
  数据获取策略：eltdx（通达信网络行情，7709 协议）。单一数据源，失败即显著报错。
  通过 set_tdx_config(forward_adjust_enabled=True) 启用。

使用方法：将此文件放到 chan.py 仓库的 DataAPI/ 目录下
"""

import os
import re
import math
import struct
import pandas as pd
from datetime import datetime, timedelta
import threading as _threading
import logging
log = logging.getLogger(__name__)
from contextlib import contextmanager
from collections import OrderedDict
import numpy as np

from Common.CEnum import AUTYPE, KL_TYPE, DATA_FIELD
from DataAPI.CommonStockAPI import CCommonStockApi
from KLine.KLine_Unit import CKLine_Unit

# 通达信研究行业 X代码↔881代码映射表（从官方PDF 3.6节提取）
# 映射表硬编码内嵌于 App/AppData.py（原独立数据文件 tdxhy_mapping_data.py
# 已合并入 AppData.py），由 App 层单一加载函数 AppData.load_tdxhy_mapping()
# 加载后，经 set_tdx_hy_mapping 注入（与 set_tdx_config 同一注入模式，
# DataAPI 与 App 互不依赖）。
_TDXHY_X_TO_881 = {}
_TDXHY_881_TO_X = {}


# ── A 股代码段（单一事实源：collect_codes_from_vipdoc 收录 / eltdx 取数预筛共用）──
SH_INDEX_PREFIXES = ("000", "95", "99")   # 上证系列指数（000xxx / 95xxxx / 99xxxx）；900xxx 沪B 不在此列
SH_INCLUDE_PREFIXES = ("60", "68")        # 沪市主板 / 科创板
SH_EXCLUDE_PREFIXES = ("11", "12", "13", "50", "51", "52", "53", "54", "55",
                       "56", "57", "58", "59", "588", "90", "91", "92", "93",
                       "94", "95", "96", "97", "98", "10", "00", "09")
SZ_INDEX_PREFIXES = ("399",)              # 深市指数（399xxx）
SZ_INCLUDE_PREFIXES = ("00", "30", "39")  # 深市主板 / 创业板 / 390-398
SZ_EXCLUDE_PREFIXES = ("10", "11", "12", "13", "14", "15", "16", "17", "18", "20", "395")
BJ_STOCK_PREFIXES = ("8", "4", "92")       # 北交所个股（8xxxxx / 4xxxxx / 92xxxx）


def is_a_share_stock(market, code):
    """是否在 eltdx 取数（PE-TTM / 股东增减持）时视作「可询价标的」。

    与 collect_codes_from_vipdoc._is_a_stock_code 共用上方前缀常量（同一判定），
    返回 True 表示「应当照常取数」：
      True  = A股个股 + 指数（eltdx 能 infer_market，照常取数）
      False = ETF / 基金 / 债券 / B股 / 可转债（eltdx 无法 infer_market，预筛跳过）

    关键点：**指数与个股同样需要取数**，故不在本函数排除；仅排除 eltdx 无法识别
    的 ETF / 基金 / 债券 / B股 等代码段，从源头避免 `unable to infer market`
    异常与告警日志。「搜索框不显示 ETF」正是同一套前缀判定（搜索缓存只收录
    个股 + 指数，天然就过滤掉了 ETF/基金/债券/B股）。
    """
    if not isinstance(code, str) or not code.isdigit() or len(code) != 6:
        return False
    market = (market or "").lower()
    if market == "sh":
        if code.startswith(SH_INDEX_PREFIXES):
            return True
        if code.startswith(SH_INCLUDE_PREFIXES):
            return True
        if code.startswith(SH_EXCLUDE_PREFIXES):
            return False
        return False
    if market == "sz":
        if code.startswith(SZ_INDEX_PREFIXES):
            return True
        if code.startswith(SZ_INCLUDE_PREFIXES):
            return True
        if code.startswith(SZ_EXCLUDE_PREFIXES):
            return False
        return False
    if market == "bj":
        return code.startswith(BJ_STOCK_PREFIXES)
    return False


def _is_index_code(market, code):
    """**取数层**的指数代码段判定（前缀规则 = 上方模块级单一事实源）。

      上证系列：`000xxx`（上证指数 000001 / 沪深300 000300 …）/ `95xxxx` / `99xxxx`
      深市系列：`399xxx`（深证成指 399001 / 创业板指 399006 …）

    ⚠ **这不是「当前页面是不是指数」的 SSOT**。页面级判定是
      `App/AppUtils.is_index`（额外覆盖 `88xxxx` 板块指数、`ds` 中证扩展指数、
      `hk` 字母代码港股指数，并驱动 `meta.is_index` / 前端「成分股」置灰）。
      两者**故意不合并**：本函数只回答"这个代码段在通达信/eltdx 取数里算不算
      A 股指数"，范围严格限定在本模块前缀表能表达的段。
      ⇒ 任何面向页面的分流（如回测「元口径不适用」）必须走 `AppUtils.is_index`，
        用本函数会漏掉 `sh880491` 这类板块指数，与 `meta.is_index` 自相矛盾。

    ⚠ **必须带 market 一起判**：同一 6 位代码在两个市场含义不同 ——
      `sh000001` = 上证指数，而 `sz000001` = 平安银行 ⇒ 只看代码判不出来。

    ⚠ 北交所指数（`899xxx`，如北证50）**不在本判定内**：`BJ_STOCK_PREFIXES`
      把 `8xxxxx` 归为个股，现有前缀表未定义北交所指数段。要支持须先补前缀表。

    用途：`is_shareholder_reduction_target` 剔除指数段（股东增减持只对上市公司）。
    """
    if not isinstance(code, str) or not code.isdigit() or len(code) != 6:
        return False
    m = (market or "").lower()
    if m == "sh":
        return code.startswith(SH_INDEX_PREFIXES)
    if m == "sz":
        return code.startswith(SZ_INDEX_PREFIXES)
    return False


def _is_b_share(market, code):
    """沪B(900xxx) / 深B(200xxx)。

    双保险：SH_INDEX_PREFIXES 已收窄为 ('000','95','99')，900xxx 不再被视为指数、
    会落入 SH_EXCLUDE_PREFIXES('90') 被排除；深B 200xxx 也已在 SZ_EXCLUDE_PREFIXES
    内。故 eltdx 取数预筛与搜索缓存 collect_codes_from_vipdoc 现已通过同一套前缀表
    一致地排除沪B/深B，本函数仅作显式可读兜底（与前缀表判定结果一致）。"""
    if not isinstance(code, str) or len(code) != 6:
        return False
    market = (market or "").lower()
    if market == "sh":
        return code.startswith("90")
    if market == "sz":
        return code.startswith("20")
    return False


def is_pe_ttm_target(market, code):
    """PE-TTM 取数标的：A 股个股 + 指数（指数有市盈率，须照常取数）。
    排除 ETF / 基金 / 债券 / 可转债 / B股（eltdx 无法 infer_market）。
    复用 is_a_share_stock（= 搜索 wheel 的个股+指数判定）。"""
    if not is_a_share_stock(market, code):
        return False
    return not _is_b_share(market, code)


def is_shareholder_reduction_target(market, code):
    """股东增减持取数标的：仅 A 股个股。指数不是上市公司、无股东增减持概念须排除；
    排除 ETF / 基金 / 债券 / 可转债 / B股 / 指数。在 is_a_share_stock（个股+指数）
    基础上剔除 B股 与 指数段，仅留个股。"""
    if not is_a_share_stock(market, code):
        return False
    if _is_b_share(market, code):
        return False
    if _is_index_code(market, code):
        return False
    return True


def collect_codes_from_vipdoc(vipdoc_dir):
    """
    从 vipdoc 目录下的 .day 文件名收集所有股票代码。
    适用于没有 shm.tnf/szm.tnf 的通达信普通版。
    返回 {code: {"name": "", "pinyin": "", "market": "sh/sz/hk"}} 字典。

    包含范围：
      A股: 主板(60xxxx/00xxxx)、创业板(30xxxx)、科创板(68xxxx)、北交所(8xxxxx/4xxxxx)
           指数(000001上证/399001深成指/399006创业板指 等 399xxx/000xxx指数)
           ETF(51xxxx沪市ETF/15xxxx深市ETF/159xxx)
      港股: ds/lday 目录下的 31#XXXXX.day 文件

    排除范围：
      债券(11xxxx/12xxxx/13xxxx沪市债券, 10xxxx/11xxxx/12xxxx深市债券)
      基金(50xxxx沪市封闭基金, 16xxxx/18xxxx深市基金)
      其他(1xxxxx北交所债券, 20xxxx/90xxxx B股, 395xxx通达信内部板块)
    """
    result = {}

    def _is_a_stock_code(code, mkt_dir):
        """判断是否为需要包含的 A 股代码（含指数；前缀规则走模块级单一事实源）。"""
        if not code.isdigit() or len(code) != 6:
            return False
        if mkt_dir == "sh":
            if code.startswith(SH_INDEX_PREFIXES):
                return True
            if code.startswith(SH_INCLUDE_PREFIXES):
                return True
            if code.startswith(SH_EXCLUDE_PREFIXES):
                return False
            return False
        elif mkt_dir == "sz":
            if code.startswith(SZ_INDEX_PREFIXES):
                return True
            if code.startswith(SZ_INCLUDE_PREFIXES):
                return True
            if code.startswith(SZ_EXCLUDE_PREFIXES):
                return False
            return False
        return False

    # === 收集A股代码 ===
    sh_count = 0
    sz_count = 0
    for mkt_dir, prefix in [("sh", "sh"), ("sz", "sz")]:
        lday_dir = os.path.join(vipdoc_dir, mkt_dir, "lday")
        if not os.path.isdir(lday_dir):
            continue
        for fname in os.listdir(lday_dir):
            if fname.startswith(prefix) and fname.endswith(".day"):
                code = fname[len(prefix):-4]
                if _is_a_stock_code(code, mkt_dir):
                    compound_key = mkt_dir + code
                    if compound_key not in result:
                        result[compound_key] = {"name": "", "pinyin": "", "market": mkt_dir}
                        if mkt_dir == "sh":
                            sh_count += 1
                        else:
                            sz_count += 1

    # === 收集港股代码（ds目录）===
    hk_count = 0
    ds_lday_dir = os.path.join(vipdoc_dir, "ds", "lday")
    if os.path.isdir(ds_lday_dir):
        for fname in os.listdir(ds_lday_dir):
            if fname.startswith("31#") and fname.endswith(".day"):
                # 港股格式：31#00700.day
                code = fname[3:-4]  # 提取 00700
                if code.isdigit():
                    # 港股代码统一补前导零到5位
                    hk_code = code.zfill(5)
                    compound_key = "hk" + hk_code
                    if compound_key not in result:
                        result[compound_key] = {"name": "", "pinyin": "", "market": "hk"}
                        hk_count += 1

    return result


def set_tdx_hy_mapping(x_to_881=None, to_x=None):
    """由 App 引擎层启动时调用，注入通达信研究行业映射表

    数据文件 App/AppData.py 内嵌映射表由 AppData.load_tdxhy_mapping() 单一
    加载，本函数只收值不寻址；注入对象直存（同一 dict 身份），
    注入前调用方为空表（跨层依赖方向保持 DataAPI → 不 import App）。

    fail-fast 注入模式：任一侧注入后若双表仍存在空表，直接抛 ValueError，
    不以空表继续运行。
    """
    global _TDXHY_X_TO_881, _TDXHY_881_TO_X
    if x_to_881:
        if not to_x and not _TDXHY_881_TO_X:
            raise ValueError("行业映射 to_x 为空，注入失败（静默降级已禁止）")
        _TDXHY_X_TO_881 = x_to_881
    if to_x:
        if not x_to_881 and not _TDXHY_X_TO_881:
            raise ValueError("行业映射 x_to_881 为空，注入失败（静默降级已禁止）")
        _TDXHY_881_TO_X = to_x
    if not _TDXHY_X_TO_881 or not _TDXHY_881_TO_X:
        raise ValueError("行业映射数据为空，注入失败（静默降级已禁止）")


def get_tdx_hy_mapping():
    """返回当前行业映射的只读副本 (x_to_881, to_x)（守护用例/调试用）"""
    return dict(_TDXHY_X_TO_881), dict(_TDXHY_881_TO_X)


# ============================================================
# 模块级配置（由 App 引擎层调用 set_tdx_config() 设置）
# ============================================================
_tdx_config = {
    "vipdoc_dir": None,
    "forward_adjust_enabled": False,
}

# 港股指数：应用层字母代码（HSTECH/HSIDI 等）→ 通达信 HZ 文件代码。
# 通达信港股指数日线文件为 `27#HZ{代码}.day`（如 27#HZ5017.day），
# 而非港股个股的 31# 前缀。读文件前须用此表把字母代码换算为 HZ 代码。
# （注意：与 App/AppData.py 中仅供「同花顺→通达信自选股同步」脚本使用的
#   ZXG_HK_INDEX_MAP 无关；此处是行情读取路径的本地映射。）
_HK_INDEX_HZ_MAP = {
    "HSTECH": "HZ5017",  # 恒生科技指数（Hang Seng TECH）
    "HSIDI": "HZ5489",   # 恒生创新药指数（Hang Seng Innovative Drug）
}

# 港股指数：应用层字母代码 → 恒生指数公司官方 Factsheet PDF 关键字。
# 这类港股指数由恒生指数公司发布，中证指数(000xxx)/深交所(399xxx)等中港A股
# 权威渠道均不覆盖，故「成分股」扫描来源须走官方 Factsheet PDF（结构化表格，
# 依 ISIN 列判别成分行）解析。
_HK_INDEX_FACT_SHEET = {
    "HSTECH": "hsteche",   # 恒生科技指数（30 只）
    "HSIDI": "hsidie",     # 恒生创新药指数（40 只）
}
# 当前支持成分检索的港股指数集合（大小写不敏感）
_HK_INDEX_CODES = set(_HK_INDEX_FACT_SHEET)

# 成分抓取用 UA（经实际验证，中港数据站点对 UA/Referer 有反爬过滤）
_HK_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
          "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def _hk_index_hz_code(code):
    """港股指数字母代码 → 通达信 HZ 文件代码；非指数原样返回。"""
    return _HK_INDEX_HZ_MAP.get((code or "").upper(), code)


def _hk_day_file(code):
    """港股日线文件路径：指数走 27#HZ{...}.day，个股走 31#{code}.day。"""
    hz = _hk_index_hz_code(code)
    if hz != code:
        return os.path.join(_tdx_config["vipdoc_dir"], "ds", "lday", f"27#{hz}.day")
    return os.path.join(_tdx_config["vipdoc_dir"], "ds", "lday", f"31#{code}.day")


def set_tdx_config(vipdoc_dir=None, forward_adjust_enabled=None):
    """设置通达信数据源所需的全局配置（由 App 引擎层启动时调用）"""
    if vipdoc_dir is not None:
        _tdx_config["vipdoc_dir"] = vipdoc_dir
    if forward_adjust_enabled is not None:
        _tdx_config["forward_adjust_enabled"] = forward_adjust_enabled


# 板块文件（block_*.dat）网络下载/刷新用的通达信行情服务器列表。
# 现统一经 eltdx 0x06B9 读取；与除权除息无关（除权除息现走 eltdx）。
TDX_BLOCK_SERVERS = [
    ('115.238.90.165', 7709),   # 最快的服务器，放在第一位
    ('119.147.212.81', 7709),
    ('120.76.152.2', 7709),
    ('180.153.18.170', 7709),
    ('218.75.126.9', 7709),
    ('60.12.136.250', 7709),
    ('60.191.117.167', 7709),
    ('59.173.18.140', 7709),
    ('60.28.23.80', 7709),
    ('218.60.29.136', 7709),
    ('106.14.190.13', 7709),
    ('47.103.48.45', 7709),
    ('124.71.223.19', 7709),
    ('106.37.229.202', 7709),
    ('180.153.18.171', 7709),
    ('218.108.98.244', 7709),
]


# ============================================================
# 通达信数据读取
# ============================================================

# 日线 .day 的整数价格单位并不统一，实测至少三种：
#   股票（sh6/sz00/sz30…）       0.01 元  → ÷100    （平安银行 raw 1209 = 12.09）
#   ETF/LOF/基金（sh5/sz15/sz16）0.001 元 → ÷1000   （161725 raw 638 = 0.638）
#   可转债（sz127045）           0.0001 元 → ÷10000 （raw 1114970 = 111.4970）
# 按代码段猜必漏（B股/科创/北交所各有例外，且交易所会改规则），故改为**与同标的
# 5 分钟文件交叉标定**：同一个交易日的收盘价，哪个 10 的幂次除数贴近 .lc5 的实际价
# 就用哪个。标定不成立（无 .lc5 / 无同日记录 / 四种都差得远）→ 回退 100，即本函数
# 引入前的原行为；**回退结论不进缓存**（补完 .lc5 不用重启），且首次失败打一条
# WARNING 说明原因 —— 否则 ETF 10~100 倍错价是静默的。
_DAY_PRICE_DIVISOR_CACHE = {}
_DAY_DIVISOR_WARNED = set()      # 标定失败只告警一次（每标的），不刷屏
_DAY_DIVISOR_CANDIDATES = (10, 100, 1000, 10000)


def _min_file_path(market, code):
    """分钟线 .lc5 文件路径（A股/港股/扩展市场共用一处，避免三份拷贝）。"""
    if market == 'hk':
        hz = _hk_index_hz_code(code)
        prefix = f"27#{hz}" if hz != code else f"31#{code}"
        return os.path.join(_tdx_config["vipdoc_dir"], "ds", "fzline", f"{prefix}.lc5")
    if market == 'ds':
        return os.path.join(_tdx_config["vipdoc_dir"], "ds", "fzline", f"62#{code}.lc5")
    return os.path.join(_tdx_config["vipdoc_dir"], market, "fzline", f"{market}{code}.lc5")


def _read_tail_bytes(path, nbytes, rec_size):
    """从文件尾部读 nbytes（按记录长度对齐），用于只取末若干根 K 线。"""
    size = os.path.getsize(path)
    n = min(nbytes, size)
    n -= n % rec_size
    if n <= 0:
        return b""
    with open(path, "rb") as f:
        f.seek(size - n)
        return f.read(n)


def _divisor_from_pair(raw, real, tol):
    """同一个交易日的「.day 整数收盘 / .lc5 实际收盘」→ 贴近的除数；都不贴近返回 None。

    四种候选都是 10 的幂次，相邻两级相差 10 倍，而 tol 只有 2% ⇒ 认错级不可能
    「刚好在容差内」，真正的失败模式只有「价格本身变动过大」，这时返回 None 回退。
    """
    if real <= 0 or raw <= 0:
        return None
    best = min(_DAY_DIVISOR_CANDIDATES, key=lambda div: abs(raw / div - real))
    if abs(raw / best - real) / abs(real) <= tol:
        return best
    return None


# no_overlap 二次标定的日期守卫：两侧末根相差超过这么多自然日就仍然放弃
# （只在 `.lc5` 尾部**有成交**时生效；停牌冻结的尾部由 _frozen_tail_close 另判，见下）
_DAY_TAIL_MAX_GAP_DAYS = 5


# .lc5 记录：日期(u2) 时间(u2) 开/高/低/收/额(f4×5) 量(u4) 保留(u4)
_LC5_DTYPE = np.dtype([
    ("date_raw", "<u2"), ("time_raw", "<u2"),
    ("open", "<f4"), ("high", "<f4"), ("low", "<f4"), ("close", "<f4"),
    ("amount", "<f4"), ("vol", "<u4"), ("reserved", "<u4"),
])


def _lc5_close_map(min_path, read_bytes):
    """读 `.lc5` 末尾 read_bytes 字节 → ({YYYYMMDD: 当日最后收盘(实际价)}, 原始数组)。

    数组原样返回给 `_frozen_tail_close` 判冻结，省一次读盘。
    """
    arr = np.frombuffer(_read_tail_bytes(min_path, read_bytes, 32), dtype=_LC5_DTYPE)
    if len(arr) == 0:
        return {}, arr
    years = arr["date_raw"].astype(np.int64) // 2048 + 2004
    months = (arr["date_raw"].astype(np.int64) % 2048) // 100
    days = arr["date_raw"].astype(np.int64) % 2048 % 100
    out = {}
    for y, mo, d, c in zip(years, months, days, arr["close"]):
        if 1990 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31 and c > 0:
            out[y * 10000 + mo * 100 + int(d)] = float(c)
    return out, arr


def _frozen_tail_close(arr):
    """`.lc5` 尾部窗口若「成交量全 0 且收盘价恒定」⇒ 该价就是最后一次成交价。

    停牌 / 退市后通达信仍持续写填充行：价格冻在最后一笔成交价、成交量写 0。
    这种价格不是新报价，与 `.day` 末根收盘比出来的比值仍然等于整数除数 ——
    真机 15 只 `no_overlap` 实测比值偏差 **0.000%**（7 只本该 1000/10000 的被
    日期守卫误拒，价格错 10~100 倍；另 8 只本该 100，回退恰好正确）。这 15 只里
    13 只的 `.lc5` 文件本身有同日数据（由调用方加宽窗口标出），只剩 sh501023 /
    sz128044 这种「整个文件都是填充行」的靠这条兜底。

    窗口里只要出现过一笔成交（`vol != 0`），价格就可能已经变动，此时返回 None，
    交回日期守卫。`max != min` 同理：价格不恒定就不是冻结。
    """
    if arr is None or len(arr) == 0:
        return None
    if bool(np.any(arr["vol"] != 0)):
        return None
    closes = arr["close"].astype(np.float64)
    if closes.min() <= 0 or closes.max() != closes.min():
        return None
    return float(closes[-1])


def _calibrate_by_tail(raw_close, real_close, tol, frozen_close=None):
    """交集为空时，用**两侧末根**再试一次；拿不到就返回 None（调用方回退 100）。

    两条路，互相独立（调用方已先把读窗口加宽到整个文件；到这里说明整个文件都没有
    与 `.day` 同一天的记录）：

    1. **日期相近**（相差 ≤5 自然日）：`.day` 只落后 `.lc5` 一两天（当天 `.day` 还没
       落盘、`.lc5` 已有收盘）⇒ 末根就是同一量级的价格，标定成立。相差上千天的
       情形若 `.lc5` 尾部有成交，价格可能已变动，回退并告警。
    2. **价格冻结**（`frozen_close` 非 None，由 `_frozen_tail_close` 判定）：停牌 /
       退市后 `.lc5` 全是「量为 0、价格恒定」的填充行，该价即最后一笔成交价，
       **与日期差多少天无关** ⇒ 直接与 `.day` 末根收盘比。

    真机实测（2026-12-11，9279 只）：15 只曾判 `no_overlap`，13 只由加宽窗口标出，
    剩 sh501023（.day 停 2021）、sz128044（停 2024）由路径 2 标出，比值偏差 0.000%。
    """
    if not raw_close or not real_close:
        return None
    day_last = max(raw_close)
    min_last = max(real_close)
    pairs = []
    if day_last in real_close:
        pairs.append((raw_close[day_last], real_close[day_last]))
    if min_last in raw_close:
        pairs.append((raw_close[min_last], real_close[min_last]))
    try:
        d_last = datetime(day_last // 10000, (day_last // 100) % 100, day_last % 100)
        m_last = datetime(min_last // 10000, (min_last // 100) % 100, min_last % 100)
    except ValueError:
        return None
    if abs((d_last - m_last).days) <= _DAY_TAIL_MAX_GAP_DAYS:
        pairs.append((raw_close[day_last], real_close[min_last]))
    if frozen_close is not None:
        # 冻结价 = 最后一笔成交价 ⇒ 日期守卫在这条路上没有意义（停牌可以停几年）
        pairs.append((raw_close[day_last], frozen_close))
    seen = set()
    for raw, real in pairs:
        if (raw, real) in seen:      # 同一天的两条路径只需算一次
            continue
        seen.add((raw, real))
        div = _divisor_from_pair(raw, real, tol)
        if div is not None:
            return div
    return None


def _calibrate_day_divisor_why(market, code, look_days=5, tol=0.02):
    """标定 + 失败原因：返回 (除数, reason)，只有 reason == 'ok' 才算真标出来。

    reason：ok / no_min_file / no_day_file / no_min_data / no_overlap / out_of_tol
    'no_min_file'（没下载 5 分钟数据）与 'no_overlap'（下载了但两侧没有同一交易日）
    是两条完全不同的路：真机实测 sh501023 属于后者 —— .day 停在 2021-10-11（退市后
    不再更新）、.lc5 只有近期数据，交集为空。它的尾部价格却冻结在 1.1850（退市前
    最后成交价），与 .day 末根 1185 比值精确 1000 ⇒ 由 `_calibrate_by_tail` 的冻结
    价路径标出，不再回退（见 `_frozen_tail_close`）。
    """
    min_path = _min_file_path(market, code)
    day_path = find_day_file(market, code)
    if not os.path.exists(min_path):
        return 100, "no_min_file"
    if not os.path.exists(day_path):
        return 100, "no_day_file"

    # .lc5 尾部 400 根（≈8 个交易日）→ {YYYYMMDD: 当日最后收盘(实际价)}
    real_close, arr = _lc5_close_map(min_path, 32 * 400)
    if not real_close:
        return 100, "no_min_data"

    # .day 尾部 200 根 → {YYYYMMDD: 收盘整数(未除)}
    raw_close = {}
    day_tail = _read_tail_bytes(day_path, 32 * 200, 32)
    for i in range(0, len(day_tail), 32):
        row = day_tail[i:i + 32]
        if len(row) < 32:
            break
        date_int, _o, _h, _l, c = struct.unpack("<IIIII", row[:20])
        raw_close[int(date_int)] = int(c)

    common = sorted(set(real_close) & set(raw_close), reverse=True)[:look_days]
    for date_int in common:
        div = _divisor_from_pair(raw_close[date_int], real_close[date_int], tol)
        if div is not None:
            return div, "ok"
    if common:
        return 100, "out_of_tol"

    # 交集为空 ⇒ 先把窗口**加宽到整个 .lc5 文件**再试。尾部 400 根只覆盖约 8 个交易日，
    # `.day` 停更更久的标的在窗口里永远见不到同一个交易日，但文件本身里就有 ——
    # 真机 15 只 `no_overlap` 里 13 只属这一类（sz127033 的 .lc5 从 2024-12 起、
    # .day 停在 2025-09，交点数 185）。只在确认窗口交集为空时才读全文件，
    # 正常标定不进这条分支（.lc5 最大约 750KB，按标的/进程缓存后只付一次）。
    size = os.path.getsize(min_path)
    if size > 32 * 400:
        wide_close, wide_arr = _lc5_close_map(min_path, size)
        wide_common = sorted(set(wide_close) & set(raw_close), reverse=True)[:look_days]
        for date_int in wide_common:
            div = _divisor_from_pair(raw_close[date_int], wide_close[date_int], tol)
            if div is not None:
                return div, "ok"
        if wide_common:
            return 100, "out_of_tol"
        if wide_close:
            real_close, arr = wide_close, wide_arr

    # 整个文件仍无同日数据（.lc5 里只有停牌填充行）⇒ 两侧末根：日期守卫 ≤5 自然日，
    # 或尾部价格冻结（填充行的价格就是最后一笔成交价），救不回才回退
    div = _calibrate_by_tail(raw_close, real_close, tol,
                             frozen_close=_frozen_tail_close(arr))
    if div is not None:
        return div, "ok"
    return 100, "no_overlap"


def _calibrate_day_divisor(market, code, look_days=5, tol=0.02):
    """用 .lc5（浮点实际价）标定 .day 的整数价格除数。返回 10/100/1000/10000。

    只在两侧都有**同一交易日**记录时才有结论；找不到就返回 100（原行为）。
    失败原因走 `_calibrate_day_divisor_why`。
    """
    return _calibrate_day_divisor_why(market, code, look_days, tol)[0]


def _day_price_divisor(market, code):
    """日线价格除数（进程内缓存**只记标定成功的结论**；失败每次重试）。

    为什么失败不进缓存：`.lc5` 往往晚于 `.day` 才下载（先看日线、后补分钟数据），
    把一次性的 100 钉死在缓存里，补完数据仍要重启才生效。失败重试的代价只有两次
    `os.path.exists`（无 .lc5 时）或一次尾部读（600 条记录），可忽略。
    """
    if market in ('hk', 'ds'):
        return 100  # 扩展市场是 float 实际价，不走整数折算
    key = (market, code)
    cached = _DAY_PRICE_DIVISOR_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        divisor, reason = _calibrate_day_divisor_why(market, code)
    except Exception as e:  # 标定本身出错也不许影响读数，回退原行为
        log.warning(f"[警告] 日线价格精度标定异常({market}{code}): {type(e).__name__}: {e}")
        return 100
    if reason == 'ok':
        _DAY_PRICE_DIVISOR_CACHE[key] = divisor
    elif key not in _DAY_DIVISOR_WARNED:  # 每标的只告警一次，不刷屏
        _DAY_DIVISOR_WARNED.add(key)
        log.warning(f"[警告] 日线价格精度未标定({market}{code}): {reason} → 按旧口径 ÷100 读取；"
                    f"ETF/LOF/可转债需同标的 5 分钟数据（.lc5）才能校正，缺数据时价格会差 10~100 倍")
    return divisor


def read_tdx_day_file(filepath, max_records=None, market=None, price_divisor=None):
    """
    读取通达信日线 .day 文件
    格式：每条记录32字节

    A股格式（sh/sz）：
      日期(I4) 开盘(I4) 最高(I4) 最低(I4) 收盘(I4) 成交额(f4) 成交量(I4) 保留(I4)
      整数价格按 price_divisor 折算为实际价格（单位：元）：
      price_divisor=100 → 股票（0.01 元/单位）；1000 → ETF/LOF/基金（0.001 元/单位）；
      10000 → 可转债 / 可交换债 / 回购（0.0001 元/单位）。缺省 100 保持本参数引入
      前的行为；调用方传 `_day_price_divisor(market, code)` 由数据标定得出，
      不按代码段硬猜。

    扩展市场格式（港股/通达信扩展指数等，ds目录）：
      日期(I4) 开盘(f4) 最高(f4) 最低(f4) 收盘(f4) 成交额(f4) 成交量(I4) 结算价(I4)
      价格是float类型，直接就是实际价格，不需要除以100
    """
    is_ext_market = (market in ('hk', 'ds'))
    divisor = 100.0 if price_divisor is None else float(price_divisor)
    records = []
    with open(filepath, "rb") as f:
        data = f.read()
    record_size = 32
    total = len(data) // record_size

    if max_records and max_records < total:
        start = (total - max_records) * record_size
    else:
        start = 0
    for idx_offset, i in enumerate(range(start, len(data), record_size)):
        row = data[i:i + record_size]
        if len(row) < record_size:
            break
        try:
            year = 0
            month = 0
            day = 0
            if is_ext_market:
                # 扩展市场（港股/期货）：价格是float，直接是实际值
                date_int, o, h, l, c, amount, vol, _ = struct.unpack('<IfffffII', row)
            else:
                # 标准A股：价格是int，需除以100
                date_int, o, h, l, c, amount, vol, _ = struct.unpack('<IIIIIfII', row)
            year = date_int // 10000
            month = (date_int % 10000) // 100
            day = date_int % 100
            if year < 1990 or year > 2030 or month < 1 or month > 12 or day < 1 or day > 31:
                continue
            dt = datetime(year, month, day)
            if is_ext_market:
                # 扩展市场价格是float，直接使用（已经是实际价格）
                # float精度修正，保留3位小数
                o, h, l, c = round(o, 3), round(h, 3), round(l, 3), round(c, 3)
            else:
                # A股：整数价格 ÷ divisor 得到实际价（元）
                # divisor=100 股票 / 1000 ETF·LOF·基金 / 10000 可转债，由数据标定
                # （见 _day_price_divisor；11 号段可转债在 .day 里是 0.0001 元/单位）
                o, h, l, c = o / divisor, h / divisor, l / divisor, c / divisor
            # 通达信原始数据中偶尔存在OHLC不一致（如收盘价<最低价），
            # chan.py严格校验 high>=max(o,c) 且 low<=min(o,c)，需修正
            h = max(h, o, c)
            l = min(l, o, c)
            records.append({
                "dt": dt,
                "open": o, "high": h, "low": l, "close": c,
                "vol": vol, "amount": amount,
            })
        except (ValueError, OverflowError, struct.error):
            continue
    return records


def read_last_bar_date(filepath, is_minute=False):
    """只读「最后一根 K 线」的日期，不解析整文件。

    用途：扫描候选的新鲜度判定。全A股约 5000 只，逐只调 read_tdx_day_file
    会把整个文件解析成 records（合计数 GB），耗时不可接受；本函数 seek 到
    文件尾只解一条 32 字节记录，单文件开销与文件大小无关。

    日期编码与既有解析器保持同一口径（不另立一套）：
      - 日线 .day：与 read_tdx_day_file 一致，前 4 字节 <I 为 YYYYMMDD。
      - 分钟线 .lc5：与 _parse_tdx_min_binary 一致，前 2 字节 <H 为
        year = num // 2048 + 2004、month = (num % 2048) // 100、day = (num % 2048) % 100。

    Returns:
        datetime；文件不存在 / 不足一条完整记录 / 日期越界 / **日期在未来** → None。
        **调用方须把 None 当「无法判定」，而不是「陈旧」** —— 读不出日期本身
        不构成剔除理由（合成/损坏文件、新格式都不该被静默丢出候选）。
    """
    try:
        size = os.path.getsize(filepath)
    except OSError:
        return None
    n_records = size // 32
    if n_records <= 0:
        return None
    try:
        with open(filepath, "rb") as f:
            f.seek((n_records - 1) * 32)
            raw = f.read(32)
    except OSError:
        return None
    if len(raw) < 4:
        return None
    try:
        if is_minute:
            num = struct.unpack("<H", raw[:2])[0]
            year = num // 2048 + 2004
            month = (num % 2048) // 100
            day = (num % 2048) % 100
        else:
            date_int = struct.unpack("<I", raw[:4])[0]
            year = date_int // 10000
            month = (date_int % 10000) // 100
            day = date_int % 100
        if year < 1990 or year > 2030 or month < 1 or month > 12 or day < 1 or day > 31:
            return None
        dt = datetime(year, month, day)
        # 未来日期同属「无法判定」⇒ None（2026-10-28）。末条记录字节损坏 / 错位时
        # 可能解出合法但**晚于今天**的日期（上面的边界只卡到 2030）。放行它会让
        # 新鲜度闸门的基准 newest = max(...) 被顶到未来（App/AppScan.py
        # _drop_stale_candidates），cutoff 随之前移到未来之前，整批正常票被误剔。
        # 这里不夹紧到 today 而返回 None，是为了保住「基准取本批最新而非今天」的
        # 设计（整机 vipdoc 都旧时不误杀）：None 的既有语义 = 保留。
        if dt > datetime.now():
            return None
        return dt
    except (ValueError, OverflowError, struct.error):
        return None


def _parse_tdx_min_binary(filepath, market):
    """
    解析通达信分钟线二进制文件(.lc5/.lc1) -- numpy批量读取优化版。
    通达信分钟线文件格式（每条记录 32 字节，小端序）：
      H(日期) + H(时间) + f(开) + f(高) + f(低) + f(收) + f(成交额) + I(成交量) + I(保留)
      日期编码: year = num // 2048 + 2004, month = (num % 2048) // 100, day = (num % 2048) % 100
      时间: 从0点开始的分钟数 (HH*60+MM)
    返回原始分钟线记录列表（未做周期合成）；read_tdx_5min_file / read_tdx_1min_file 共用，避免重复副本。
    """
    record_size = 32
    with open(filepath, "rb") as f:
        raw = f.read()

    n_records = len(raw) // record_size
    if n_records == 0:
        return []

    dt = np.dtype([
        ("date_raw", "<u2"),
        ("time_raw", "<u2"),
        ("open", "<f4"),
        ("high", "<f4"),
        ("low", "<f4"),
        ("close", "<f4"),
        ("amount", "<f4"),
        ("vol", "<u4"),
        ("reserved", "<u4"),
    ])
    arr = np.frombuffer(raw[:n_records * record_size], dtype=dt)

    date_raw = arr["date_raw"]
    years = date_raw // 2048 + 2004
    months = (date_raw % 2048) // 100
    days = date_raw % 2048 % 100

    time_raw = arr["time_raw"]
    hours = time_raw // 60
    minutes = time_raw % 60

    valid = (
        (years >= 1990) & (years <= 2100) &
        (months >= 1) & (months <= 12) &
        (days >= 1) & (days <= 31) &
        (hours <= 23) & (minutes <= 59)
    )

    # 交易时间过滤：A股 9:30-11:30, 13:00-15:00；港股 9:30-12:00, 13:00-16:00
    if market == 'hk':
        valid &= (
            ((hours == 9) & (minutes >= 30)) |
            (hours == 10) |
            (hours == 11) |
            ((hours == 12) & (minutes == 0)) |
            (hours == 13) |
            (hours == 14) |
            (hours == 15) |
            ((hours == 16) & (minutes == 0))
        )
    else:
        valid &= (
            ((hours == 9) & (minutes >= 30)) |
            (hours == 10) |
            (hours == 11) |
            (hours == 13) |
            (hours == 14) |
            ((hours == 15) & (minutes == 0))
        )

    years = years[valid]
    months = months[valid]
    days = days[valid]
    hours = hours[valid]
    minutes = minutes[valid]
    opens = arr["open"][valid]
    highs = arr["high"][valid]
    lows = arr["low"][valid]
    closes = arr["close"][valid]
    amounts = arr["amount"][valid]
    vols = arr["vol"][valid]
    reserved = arr["reserved"][valid]

    # 检测是否为指数文件（指数分钟线的保留字段存的是涨跌家数，非零；个股保留字段为 0）
    # 经通达信官方确认：指数的分钟线数据只有成交额，没有成交量。
    # 指数分钟线文件中成交量字段实际存的是"成交额/100"（非真实成交量），需要忽略，成交量设为0。
    is_index = len(reserved) > 0 and np.any(reserved != 0)
    if is_index:
        log.info("[信息] 检测到指数文件，成交量字段不可靠（通达信确认指数分钟线仅有成交额，无成交量），将设为0")

    df = np.column_stack([years, months, days, hours, minutes, opens, highs, lows, closes, vols, amounts])

    if len(df) == 0:
        return []

    records = []
    for row in df:
        yr, mo, dy, hr, mn, o, h, l, c, v, a = row
        dt_obj = datetime(int(yr), int(mo), int(dy), int(hr), int(mn))
        # OHLC一致性修正（通达信原始数据偶尔存在close<low或close>high）
        h = max(float(h), float(o), float(c))
        l = min(float(l), float(o), float(c))
        records.append({
            "dt": dt_obj,
            "open": float(o),
            "high": float(h),
            "low": float(l),
            "close": float(c),
            "vol": int(v) // 100,  # 通达信分钟线成交量单位是"股"，除以100转为"手"（柱状图已改用成交额绘制，此字段仅作参考）
            "amount": float(a),
        })
    return records


def read_tdx_5min_file(filepath, market="sh", aggregate_30m=True):
    """
    解析通达信5分钟线二进制文件(.lc5) -- numpy批量读取优化版。
    aggregate_30m=True: 从5分钟线合成为30分钟线（默认，兼容旧行为）。
    aggregate_30m=False: 直接返回5分钟线原始数据。
    底层二进制解析共用 _parse_tdx_min_binary（与 read_tdx_1min_file 共享，避免重复副本）。
    """
    records = _parse_tdx_min_binary(filepath, market)
    if len(records) == 0:
        return []

    # 如果不需要合成30分钟线，直接返回5分钟线原始数据
    if not aggregate_30m:
        return [{
            "dt": r["dt"],
            "open": round(r["open"], 3),
            "high": round(r["high"], 3),
            "low": round(r["low"], 3),
            "close": round(r["close"], 3),
            "vol": r["vol"],
            "amount": round(r["amount"], 2),
        } for r in records]

    # 合成 30 分钟线：复用模块级 _resample_5m_to_30m（单一事实源）。
    # 旧实现曾在此处内联 _bucket_30min，属重复实现——已改为委托（锚点法，A股/港股均正确）。
    return _resample_5m_to_30m(records, market)


def read_tdx_1min_file(filepath, market="sh"):
    """
    解析通达信1分钟线二进制文件(.lc1) -- numpy批量读取优化版。
    与 read_tdx_5min_file 共用底层二进制解析 _parse_tdx_min_binary，
    仅数据源扩展为 .lc1，返回原始1分钟线（1分已是最小粒度，无周期合成）。
    """
    records = _parse_tdx_min_binary(filepath, market)
    if len(records) == 0:
        return []
    return [{
        "dt": r["dt"],
        "open": round(r["open"], 3),
        "high": round(r["high"], 3),
        "low": round(r["low"], 3),
        "close": round(r["close"], 3),
        "vol": r["vol"],
        "amount": round(r["amount"], 2),
    } for r in records]


def _resample_5m(records, period_min):
    """
    5m → period_min 分钟 K 线的【唯一】合成实现（15m / 30m 共用）。

    分桶规则（09:30 锚点法）：
      每根 5m 的 dt 是**结束时刻**；以其所在交易日的 09:30 为锚点，
      把 dt 向上取整（ceil）到对齐该锚点的 period_min 分钟网格边界。
        boundary = ceil((dt - 09:30) / period_min) * period_min

      A股交易时间: 9:30-11:30, 13:00-15:00  → 15m 得 16 桶 / 30m 得 8 桶
      港股交易时间: 9:30-12:00, 13:00-16:00 → 15m 得 22 桶 / 30m 得 11 桶
      两市场均自 09:30 起算且桶边界落在同一网格上，故算法**与 market 无关**
      （已逐桶验证：每桶恰含 period_min/5 根 5m）。

    历史背景：本函数原为 _resample_5m_to_15m / _resample_5m_to_30m 两份
    逐行相同的拷贝（仅 ceil 常数与临时键名不同），且 30m 的分桶逻辑还曾
    在 read_tdx_5min_file 内联了第三份。重复副本正是港股 30m 分桶 bug 长期
    未被修掉的原因（修一处另一处仍错）。此处合并为单一事实源。

    由调用方在 5m 前复权后调用，避免对合成后的 K 线做二次复权。
    """
    if not records:
        return []

    _KEY = "_resample_bucket"
    for r in records:
        dt = r["dt"]
        ref = dt.replace(hour=9, minute=30, second=0, microsecond=0)
        minutes_since = int((dt - ref).total_seconds()) // 60
        boundary_min = ((minutes_since + period_min - 1) // period_min) * period_min
        r[_KEY] = ref + timedelta(minutes=boundary_min)

    buckets = OrderedDict()
    for r in records:
        b = r[_KEY]
        if b not in buckets:
            buckets[b] = {
                "open": r["open"], "high": r["high"], "low": r["low"],
                "close": r["close"], "vol": r["vol"], "amount": r["amount"],
            }
        else:
            buckets[b]["high"] = max(buckets[b]["high"], r["high"])
            buckets[b]["low"] = min(buckets[b]["low"], r["low"])
            buckets[b]["close"] = r["close"]
            buckets[b]["vol"] += r["vol"]
            buckets[b]["amount"] += r["amount"]

    result = []
    for b, v in buckets.items():
        o2, h2, l2, c2 = v["open"], v["high"], v["low"], v["close"]
        h2 = max(h2, o2, c2)
        l2 = min(l2, o2, c2)
        result.append({
            "dt": b,
            "open": round(o2, 3),
            "high": round(h2, 3),
            "low": round(l2, 3),
            "close": round(c2, 3),
            "vol": v["vol"],
            "amount": round(v["amount"], 2),
        })

    # 清理临时分桶属性
    for r in records:
        r.pop(_KEY, None)

    return result


def _resample_5m_to_30m(records, market="sh"):
    """
    将5分钟K线合成为30分钟K线。薄封装 → _resample_5m(records, 30)。
    read_tdx_5min_file 的 30m 合成也委托到此。
    market 参数保留仅为兼容既有调用方；锚点法对 A股/港股一致，不按市场分支。
    修掉的既有 bug（v4.0 即存在，非 15m 引入）：旧手写分支把港股 11:35~11:55
    错并进 11:30 桶、15:35~15:55 错并进 15:30 桶，致港股每日 4 根 30m 失真。
    回归测试见 Test/test_15m_period.py::test_resample_30m_hk_bucket_fix。
    """
    return _resample_5m(records, 30)


def _resample_5m_to_15m(records, market="sh"):
    """
    将5分钟K线合成为15分钟K线。薄封装 → _resample_5m(records, 15)。
    桶例：A股 9:45,10:00,...,11:30, 13:15,...,15:00；港股延伸至 12:00 / 16:00。
    market 参数保留仅为兼容既有调用方（锚点法与市场无关）。
    """
    return _resample_5m(records, 15)


def _resample_day_to_week(day_records):
    """
    将日线数据合成为周线数据
    规则：每周一到周五的数据合成一根周K线
    - 周开盘价 = 本周第一个交易日的开盘价
    - 周收盘价 = 本周最后一个交易日的收盘价
    - 周最高价 = 本周最高价的最大值
    - 周最低价 = 本周最低价的最小值
    - 周成交量 = 本周成交量之和
    - 周成交额 = 本周成交额之和
    - 周显示日期 = 本周最后一个交易日（周五或最新）
    """
    if not day_records:
        return []
    import datetime

    weeks = OrderedDict()
    for r in day_records:
        dt = r["dt"]
        # 计算该日期所在周的周一
        monday = dt - datetime.timedelta(days=dt.weekday())
        week_key = monday.strftime("%Y-%m-%d")
        if week_key not in weeks:
            weeks[week_key] = {
                "dt": monday,
                "open": r["open"],
                "high": r["high"],
                "low": r["low"],
                "close": r["close"],
                "vol": r["vol"],
                "amount": r["amount"],
                "last_dt": dt,
            }
        else:
            weeks[week_key]["high"] = max(weeks[week_key]["high"], r["high"])
            weeks[week_key]["low"] = min(weeks[week_key]["low"], r["low"])
            weeks[week_key]["close"] = r["close"]
            weeks[week_key]["vol"] += r["vol"]
            weeks[week_key]["amount"] += r["amount"]
            weeks[week_key]["last_dt"] = dt

    result = []
    for week_key, v in weeks.items():
        o2, h2, l2, c2 = v["open"], v["high"], v["low"], v["close"]
        h2 = max(h2, o2, c2)
        l2 = min(l2, o2, c2)
        result.append({
            "dt": v["last_dt"],
            # 4 位：与结构端点的 _price_out 同精度。2 位会让周线 OHLC 与日线聚合值
            # 差到 0.005（ETF/可转债：2.416 → 2.42），笔端点便贴不到影线尖端。
            "open": round(o2, 4),
            "high": round(h2, 4),
            "low": round(l2, 4),
            "close": round(c2, 4),
            "vol": v["vol"],
            "amount": round(v["amount"], 2),
        })
    return result


# ============================================================
# 前复权模块
# 核心原理（通达信官方公式，符合交易所"股东财富不变"原则）：
#   前复权后价格 = (复权前价格 - 每股现金红利 + 配股比例 × 配股价)
#                 / (1 + 送股比例 + 转增比例 + 配股比例)
# 前复权递推方式：从最新日期向前，遇到除权除息日时，该日之前的所有OHLC都乘以 a 再加 b。
# XDXR 数据获取：由 DataAPI/ElTdxAPI.py 提供（eltdx 单一数据源，失败即显著报错）。
# ============================================================

from DataAPI.ElTdxAPI import get_xdxr_data, download_block_files_via_eltdx
from DataAPI.AkshareAPI import fetch_index_cons


# 构建复权事件
def _build_adjust_events(xdxr_df):
    """
    从 xdxr DataFrame 构建复权事件列表。
    每个事件包含：(日期, a系数, b系数)

    通达信前复权公式：
      a = 1 / (1 + 送股比例 + 转增比例 + 配股比例)
      b = (配股比例 × 配股价 - 每股现金红利) / (1 + 送股比例 + 转增比例 + 配股比例)

    注意：通达信送股/转增/配股/分红单位均为"每10股"，需除以10转为每股。
    """
    events = []

    for _, row in xdxr_df.iterrows():
        # 日期列已标准化为 'date'（datetime 对象）
        date_val = row['date']
        if date_val is None or (isinstance(date_val, float) and pd.isna(date_val)):
            continue
        if isinstance(date_val, datetime):
            event_date = date_val
        elif isinstance(date_val, str):
            date_str = date_val.replace('-', '').replace('/', '')
            if len(date_str) != 8:
                continue
            event_date = datetime.strptime(date_str, '%Y%m%d')
        else:
            date_str = str(int(date_val))
            if len(date_str) != 8:
                continue
            event_date = datetime.strptime(date_str, '%Y%m%d')

        # 每10股 → 每股，遇 NaN 视为 0
        def _safe_float(val):
            try:
                v = float(val)
            except (ValueError, TypeError):
                return 0.0
            if math.isnan(v) or math.isinf(v):
                return 0.0
            return v

        songgu = _safe_float(row.get('songgu', 0)) / 10.0
        zhuanzeng = _safe_float(row.get('zhuanzeng', 0)) / 10.0
        peigu = _safe_float(row.get('peigu', 0)) / 10.0
        peigujia = _safe_float(row.get('peigujia', 0))
        fenhong = _safe_float(row.get('fenhong', 0)) / 10.0

        # 通达信官方前复权公式（配股比例计入分母，符合交易所"股东财富不变"原则）：
        #   前复权后价格 = (复权前价格 - 每股现金红利 + 配股比例 × 配股价)
        #                 / (1 + 送股比例 + 转增比例 + 配股比例)
        total_ratio = songgu + zhuanzeng + peigu

        if total_ratio == 0 and fenhong == 0:
            continue

        if total_ratio == 0:
            a = 1.0
            b = -fenhong
        else:
            a = 1.0 / (1.0 + total_ratio)
            b = (peigu * peigujia - fenhong) / (1.0 + total_ratio)

        events.append((event_date, a, b))

    events.sort(key=lambda x: x[0])
    return events


# 前复权主函数
def _forward_adjust(records, market, code, end_date=None):
    """
    对原始K线数据进行前复权处理。

    参数:
      records:  list[dict], 原始K线数据
               每条记录: dt, open, high, low, close, vol, amount
      market:   str, "sh" 或 "sz"
      code:     str, 6位股票代码
      end_date: datetime 或 None, 复盘截止日期。
                当 end_date 不为 None 时（复盘模式），只使用 date <= end_date
                的除权除息事件做前复权，以 end_date 为最新锚点递推。
                当 end_date 为 None 时（冷启动模式），使用全部历史事件，
                以最新日期为锚点递推。

    返回:
      (records, did_adjust): records 为前复权后的K线数据（原地修改），
                             did_adjust 为 True 表示实际执行了复权处理
    """
    # 市场过滤：仅沪深个股支持前复权（港股 ds 无 xdxr 数据源，跳过）
    if market.lower() not in ('sh', 'sz'):
        return records, False

    # 入口过滤：根据 market 和 code 前缀判断是否为个股
    # 防御性入口拦截：仅个股参与前复权，指数/ETF/板块即使拿到 xdxr 记录也不复权
    # SH：6 开头为个股（600/601/603/605/688），其余为指数/ETF/板块
    # SZ：000/001/002/003/300/301 为个股，399 为指数，其余为 ETF/板块
    if market.lower() == 'sh' and not code.startswith('6'):
        return records, False
    if market.lower() == 'sz' and not code.startswith(('000', '001', '002', '003', '300', '301')):
        return records, False

    xdxr_df = get_xdxr_data(market, code)
    if xdxr_df is None or len(xdxr_df) == 0:
        return records, False

    events = _build_adjust_events(xdxr_df)
    if not events:
        return records, False

    # 复盘模式：只保留 end_date 及之前的除权除息事件
    # 以 end_date 为"最新锚点"做前复权，A 之后的事件不纳入计算
    if end_date is not None:
        events = [(evt_date, a, b) for evt_date, a, b in events if evt_date <= end_date]
        if not events:
            return records, False

    if len(records) > 1 and records[0]["dt"] > records[1]["dt"]:
        records.sort(key=lambda r: r["dt"])

    # 复合次序必须为「时间正序」：最旧的除权事件先作用于更早的 K 线，
    # 再依次叠加较新的事件。
    # 仿射变换 P' = a*P + b 不满足交换律。两个事件 E1(旧)/E2(新)：
    #   正序 E1->E2 : a1*a2*P + a2*b1 + b2
    #   逆序 E2->E1 : a1*a2*P + a1*b2 + b1
    #   差 = b1*(a2-1) + b2*(1-a1)
    # 只有「全是纯现金分红」(a=1) 或「全是纯送转」(b=0) 时两者才相等，
    # A 股送转与分红并存是常态，故必须正序。
    # 语义理由：现金红利按「除权后的股数」派发 —— 10送10 之后每股实收红利翻倍，
    # 只有先折到除权后股数口径(a)再扣红利(b)，才是真实的持股现金流。
    for event_date, a, b in events:
        adjusted_count = 0
        for r in records:
            if r["dt"] < event_date:
                r["open"] = r["open"] * a + b
                r["high"] = r["high"] * a + b
                r["low"] = r["low"] * a + b
                r["close"] = r["close"] * a + b
                adjusted_count += 1

    return records, True


def find_day_file(market, code):
    """查找日线数据文件路径"""
    if market == 'hk':
        return _hk_day_file(code)
    if market == 'ds':
        return os.path.join(_tdx_config["vipdoc_dir"], "ds", "lday", f"62#{code}.day")
    return os.path.join(_tdx_config["vipdoc_dir"], market, "lday", f"{market}{code}.day")


def read_main_level_records(market, code, freq, return_raw=False, end_date=None):
    """
    从通达信文件读取主级别K线数据，含前复权和周期合成。
    各周期数据加载 + 前复权（统一在原始数据层面处理，避免二次复权）。

    返回值统一为 (records, did_adjust) 二元组，did_adjust 表示是否实际执行了前复权。
    当 return_raw=True 时，返回 (records, raw_records, did_adjust) 三元组。

    当 return_raw=True 时：
      - freq='30m': 返回 (records_30m, raw_5m, did_adjust) 三元组，raw_5m 是前复权后的5m数据
      - freq='w':    返回 (records_w, raw_d, did_adjust) 三元组，raw_d 是前复权后的日线数据
    供双窗口子级别复用，避免重复读取和二次复权。

    end_date: datetime 或 None, 复盘截止日期。传入后前复权只以 end_date
              为最新锚点递推，A 之后的除权事件不参与复权。
    """
    if freq in ('30m', '15m', '5m'):
        data_file = _min_file_path(market, code)
        if not os.path.exists(data_file):
            return ([], [], False) if return_raw else ([], False)
    else:
        data_file = find_day_file(market, code)
        if not os.path.exists(data_file):
            return ([], [], False) if return_raw else ([], False)

    if freq == '30m':
        raw_5m = read_tdx_5min_file(data_file, market=market, aggregate_30m=False)
        did_adjust = False
        if _tdx_config["forward_adjust_enabled"]:
            raw_5m, did_adjust = _forward_adjust(raw_5m, market=market, code=code, end_date=end_date)
        records_30m = _resample_5m_to_30m(list(raw_5m), market=market)
        if return_raw:
            return records_30m, raw_5m, did_adjust
        return records_30m, did_adjust
    elif freq == '15m':
        raw_5m = read_tdx_5min_file(data_file, market=market, aggregate_30m=False)
        did_adjust = False
        if _tdx_config["forward_adjust_enabled"]:
            raw_5m, did_adjust = _forward_adjust(raw_5m, market=market, code=code, end_date=end_date)
        records_15m = _resample_5m_to_15m(list(raw_5m), market=market)
        if return_raw:
            return records_15m, raw_5m, did_adjust
        return records_15m, did_adjust
    elif freq == '5m':
        records = read_tdx_5min_file(data_file, market=market, aggregate_30m=False)
        did_adjust = False
        if _tdx_config["forward_adjust_enabled"]:
            records, did_adjust = _forward_adjust(records, market=market, code=code, end_date=end_date)
        return records, did_adjust
    elif freq == 'w':
        # 日线及以上：整数价格除数由同标的 5 分钟文件标定（股票 100 / ETF·LOF 1000）
        records = read_tdx_day_file(data_file, market=market,
                                    price_divisor=_day_price_divisor(market, code))
        did_adjust = False
        if _tdx_config["forward_adjust_enabled"]:
            records, did_adjust = _forward_adjust(records, market=market, code=code, end_date=end_date)
        records_w = _resample_day_to_week(records)
        if return_raw:
            return records_w, records, did_adjust
        return records_w, did_adjust
    else:
        records = read_tdx_day_file(data_file, market=market,
                                    price_divisor=_day_price_divisor(market, code))
        did_adjust = False
        if _tdx_config["forward_adjust_enabled"]:
            records, did_adjust = _forward_adjust(records, market=market, code=code, end_date=end_date)
        return records, did_adjust


def read_sub_level_records(market, code, freq, sub_freq, records, end_date=None):
    """
    双窗口模式：加载子级别K线数据。
    返回与主级别相同时间范围的子级别records列表。
    数据来源与主级别一致：从通达信原始文件读取，做前复权处理。

    end_date: datetime 或 None, 复盘截止日期。传入后前复权只以 end_date
              为最新锚点递推。
    """
    if sub_freq in ('30m', '15m', '5m'):
        min_file = _min_file_path(market, code)
        if not os.path.exists(min_file):
            log.warning(f"[警告] 子级别数据文件不存在: {min_file}")
            return None
        sub_records = read_tdx_5min_file(min_file, market=market, aggregate_30m=False)
        if _tdx_config["forward_adjust_enabled"]:
            sub_records, _ = _forward_adjust(sub_records, market=market, code=code, end_date=end_date)
        if sub_freq == '30m':
            sub_records = _resample_5m_to_30m(sub_records, market=market)
        elif sub_freq == '15m':
            sub_records = _resample_5m_to_15m(sub_records, market=market)
    elif sub_freq == 'd':
        day_file = find_day_file(market, code)
        if not os.path.exists(day_file):
            log.warning(f"[警告] 子级别数据文件不存在: {day_file}")
            return None
        sub_records = read_tdx_day_file(day_file, market=market,
                                        price_divisor=_day_price_divisor(market, code))
        if _tdx_config["forward_adjust_enabled"]:
            sub_records, _ = _forward_adjust(sub_records, market=market, code=code, end_date=end_date)
    else:
        return None

    if len(sub_records) < 5:
        log.warning(f"[警告] 子级别数据不足({len(sub_records)}条)")
        return None

    # 过滤到与主级别相同的时间范围（略大一点，确保边界包含）
    if records:
        main_start = records[0]["dt"]
        main_end = records[-1]["dt"]
        sub_records = [r for r in sub_records if main_start - timedelta(days=1) <= r["dt"] <= main_end + timedelta(days=1)]

    log.info(f"[信息] 子级别({sub_freq})数据加载: {len(sub_records)}条")
    return sub_records


# ============================================================
# 每请求数据注入（线程局部）
# ============================================================
# 背景：原 CTdxAPI._tdx_data 是**类变量**，set_data() 作为 classmethod 写
# 进程级全局，CChan 内部实例化的 CTdxAPI 再从类上读。数据流经一个进程级
# 共享可变对象，并发请求必然互相覆盖 —— 这正是 AppEngine._stock_analysis_lock
# 存在的唯一根因。
#
# 改为每请求线程局部注入后，数据全程是调用方的局部变量，CChan 构建天然
# 线程安全，该锁随之删除（与期货/SSE 路径的 session_context 同一机制）。
_CURRENT_TDX_DATA = _threading.local()


@contextmanager
def tdx_data_context(data):
    """线程局部注入本请求的 K 线数据，供随后创建的 CTdxAPI 实例读取。

    CChan 经 data_src="custom:TdxAPI.CTdxAPI" 自行实例化数据源（构造参数
    只有 code/k_type，无法携带数据），故用线程局部传递本请求数据。
    必须与 CChan 的 step_load 消费放在同一个 with 内 —— 数据源实例是在
    step_load 内部惰性创建的（见 Chan.py get_load_stock_iter）。

    data 形态（与历史类变量一致）：
      - list[dict]            单级别模式，所有级别共用同一份数据
      - dict{KL_TYPE: [...]}  多级别模式，按 k_type 取

    离开 with 自动还原上一層值：线程池线程复用不会把数据串到别的请求。
    """
    prev = getattr(_CURRENT_TDX_DATA, "data", None)
    _CURRENT_TDX_DATA.data = data
    try:
        yield
    finally:
        _CURRENT_TDX_DATA.data = prev


# ============================================================
# 适配器类
# ============================================================
class CTdxAPI(CCommonStockApi):
    """通达信本地文件数据源适配器

    K 线数据经 tdx_data_context() 每请求线程局部注入，实例只在 __init__
    时绑定一次快照引用（数据本身仍是调用方的局部对象，不跨请求共享）。
    脱离上下文直接实例化（如 DataAPI.get_stock_api 工厂）时数据为空，
    _get_records() 返回 [] —— 显式空结果优于静默读到别人的数据。
    """

    def __init__(self, code, k_type=KL_TYPE.K_DAY, begin_date=None, end_date=None, autype=AUTYPE.QFQ):
        super().__init__(code, k_type, begin_date, end_date, autype)
        self.is_stock = True
        self._tdx_data = getattr(_CURRENT_TDX_DATA, "data", None)

    @classmethod
    def do_init(cls):
        pass

    @classmethod
    def do_close(cls):
        pass

    # ── 股票数据获取（统一经数据源适配器单轨）────────────────────
    # 引擎层不直连模块级 read_main_level_records / read_sub_level_records，
    # 统一经本适配器（CCommonStockApi 实现）读取；模块级函数为内部实现细节。
    @classmethod
    def fetch_main_level(cls, market, code, freq, return_raw=False, end_date=None):
        """读取主级别K线（委托模块级 read_main_level_records）

        return_raw=True 时返回 (main_records, sub_records, forward_adjust_done)
        三元组（双窗口共用读取优化路径）；否则返回 (records, forward_adjust_done)。
        """
        return read_main_level_records(market, code, freq,
                                       return_raw=return_raw, end_date=end_date)

    @classmethod
    def fetch_sub_level(cls, market, code, freq, sub_freq, records, end_date=None):
        """读取子级别K线（委托模块级 read_sub_level_records）"""
        return read_sub_level_records(market, code, freq, sub_freq, records,
                                      end_date=end_date)

    def SetBasciInfo(self):
        self.is_stock = True

    def _get_records(self):
        """根据 self.k_type 从本请求注入的 _tdx_data 中取出对应级别的 records"""
        if not self._tdx_data:
            return []
        if isinstance(self._tdx_data, dict):
            # 多级别模式：按 k_type 取对应级别的数据
            return self._tdx_data.get(self.k_type, [])
        else:
            # 单级别模式：直接使用
            return self._tdx_data

    def get_kl_data(self):
        """逐根 yield 返回 CKLine_Unit"""
        from Common.CTime import CTime
        for row in self._get_records():
            dt = row["dt"]
            time = CTime(dt.year, dt.month, dt.day, dt.hour, dt.minute)
            klu_dict = {
                DATA_FIELD.FIELD_TIME: time,
                DATA_FIELD.FIELD_OPEN: row["open"],
                DATA_FIELD.FIELD_CLOSE: row["close"],
                DATA_FIELD.FIELD_HIGH: row["high"],
                DATA_FIELD.FIELD_LOW: row["low"],
                DATA_FIELD.FIELD_VOLUME: row["vol"],
                DATA_FIELD.FIELD_TURNOVER: row["amount"],
            }
            yield CKLine_Unit(klu_dict)


# ============================================================
# 板块文件（.blk）读写
# ============================================================

def _get_blocknew_dir():
    """从 vipdoc_dir 推导 T0002/blocknew 目录"""
    vipdoc = _tdx_config.get("vipdoc_dir", "")
    if not vipdoc:
        return ""
    return os.path.join(os.path.dirname(vipdoc), "T0002", "blocknew")


def _get_hq_cache_dir():
    """从 vipdoc_dir 推导 T0002/hq_cache 目录"""
    vipdoc = _tdx_config.get("vipdoc_dir", "")
    if not vipdoc:
        return ""
    return os.path.join(os.path.dirname(vipdoc), "T0002", "hq_cache")


def get_blk_path(blk_name):
    """
    获取板块文件路径。
    blk_name: "zxg" → T0002/blocknew/zxg.blk
              "中证1000" → T0002/blocknew/中证1000.blk
    """
    return os.path.join(_get_blocknew_dir(), blk_name + ".blk") if _get_blocknew_dir() else ""


def read_blk_file(blk_path):
    """
    读取通达信 .blk 板块文件，返回股票代码列表。
    文件格式：GBK编码，每行一个代码。
    A股格式：7位纯数字（1位交易所前缀 + 6位股票代码），如 "0600000"、"1600001"
    港股个股：31#{5位代码}，如 31#00700
    港股指数：27#{HZ代码}，如 27#HZ5489
    美股个股：74#{代码}，如 74#XBI
    美股指数：12#A_{代码}，如 12#A_NBI

    说明：App/AppData.py 另持一份同名解析（服务其自选股读取），两者
    互不依赖、各自自含为既定职责边界（不引入顶层中立模块强并）。
    """
    if not blk_path or not os.path.exists(blk_path):
        return []
    stocks = []
    try:
        with open(blk_path, "r", encoding="gbk") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                if len(line) == 7 and line.isdigit():
                    # A 股：7位纯数字（前缀0/1/2 + 6位代码）
                    prefix = line[0]
                    code = line[1:7]
                    stocks.append({"prefix": prefix, "code": code})
                elif line.startswith("31#") and len(line) == 8:
                    # 港股个股：31# + 5位数字
                    code = line[3:].strip()
                    if code.isdigit():
                        code = code.zfill(5)
                        stocks.append({"prefix": "hk", "code": code})
                elif line.startswith("74#") and len(line) > 3:
                    # 美股个股：74# + 代码（如 74#XBI）
                    code = line[3:].strip()
                    if code:
                        stocks.append({"prefix": "us", "code": code})
                elif line.startswith("27#") and len(line) > 3:
                    # 港股指数：27# + HZ代码（如 27#HZ5489）
                    code = line[3:].strip()
                    if code:
                        stocks.append({"prefix": "hk", "code": code})
                elif line.startswith("12#") and len(line) > 3:
                    # 美股指数：12# + 代码（如 12#A_NBI）
                    code = line[3:].strip()
                    if code:
                        stocks.append({"prefix": "us", "code": code})
    except Exception as e:
        log.error(f"[错误] 读取板块文件失败 {blk_path}: {e}")
    return stocks


# ============================================================
# 自选股读写（read_zxg_stocks / save_to_zxg_blk / _ZXG_HK_INDEX_MAP /
# _ZXG_US_INDEX_MAP）属业务数据层职责，实现位于 App/AppData.py
# （含路径推导与 blk 解析：AppData.zxg_blk_path / _read_zxg_blk_file，
# 与本模块互不依赖）；本模块的 get_blk_path / read_blk_file 保留为
# 通用 .blk 解析工具（Test/test_blk_parsing.py 守护双解析器一致性）。
# 调用方式：from App.AppData import app_data
#           app_data.read_zxg_stocks() / app_data.save_to_zxg_blk(codes)
# ============================================================


# ============================================================
# 板块成分股缓存（infoharbor_block.dat 本地解析，支持所有 88 指数）
# ============================================================
_INFOHARBOR_BLOCK_CACHE = None       # dict: sector_code → {"name": str, "stocks": [...]}
_INFOHARBOR_BLOCK_CACHE_LOADED = False
# 概念板块（#GN_ 段头全量，含无成分股行的段）单独缓存：不能复用上面那份
# 「有成分股才保留」的过滤结果（880524 含可转债 declared=0 且无成分行，会被滤掉）
_INFOHARBOR_GN_CACHE = None          # list: [{"code": "880501", "name": "含H股"}, ...]
_INFOHARBOR_GN_CACHE_LOADED = False


# 板块文件下载实现见 DataAPI/ElTdxAPI.py 的 download_block_files_via_eltdx。


def _safe_replace_file(path, raw_data):
    """先写临时文件，再用 os.replace 原子替换正式文件；失败时保留旧文件。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + ".tmp"
    try:
        with open(tmp_path, "wb") as f:
            f.write(raw_data)
        os.replace(tmp_path, path)
        return True
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


# 板块刷新日志展示名：按文件说明其作用；值为 None 表示不加括号说明。
# 注意：spblock.dat 实际装的是「中/小/微盘宽基」（中证500/1000/2000、国证2000、深证成指），
# block_zs.dat 装的是「标准/中小盘宽基」（沪深300、上证50、中证800、科创50 等），两者互补，不要按字面误解。
_BLOCK_FILE_DISPLAY = {
    "tdxhy.cfg": "研究行业新版",
    "infoharbor_block.dat": "概念 / 风格板块",
    "spblock.dat": "中/小/微盘宽基：中证500/1000/2000、国证2000",
    "block_zs.dat": "标准宽基指数：沪深300、上证50、中证800、科创50",
    "block_gn.dat": None,
    "block_fg.dat": None,
}


def _validate_downloaded_block_file(file_name, raw_data):
    """下载后做轻量格式校验，校验通过才覆盖旧文件。"""
    if not raw_data:
        return False

    if file_name == "spblock.dat":
        # spblock.dat 是 GBK 文本：以 `#板块名` 头行 + 每行一个 7 位代码，非 2800 字节定长二进制。
        try:
            text = raw_data.decode("gbk", errors="ignore")
        except Exception:
            return False
        # 至少含一个板块头（# 开头），且含数字代码，否则视为下载到脏数据。
        return "#" in text and any(ch.isdigit() for ch in text)

    if file_name == "infoharbor_block.dat":
        try:
            head = raw_data[:4096].decode("gbk", errors="ignore")
        except Exception:
            return False
        return "#GN_" in head or "#FG_" in head or "#ZS_" in head

    if file_name in ("block_zs.dat", "block_gn.dat", "block_fg.dat"):
        if len(raw_data) < 386:
            return False
        try:
            block_count = struct.unpack_from("<H", raw_data, 384)[0]
        except Exception:
            return False
        return 0 < block_count < 10000

    if file_name == "tdxhy.cfg":
        # 研究行业映射（GBK 文本）：格式 market|stock_code|old_T_code|||new_X_code
        # 至少含字段分隔符 "|" 与行业 X 码标记 "X"，否则视为下载到脏数据。
        try:
            text = raw_data.decode("gbk", errors="ignore")
        except Exception:
            return False
        return "|" in text and "X" in text

    return False


# 单文件刷新逻辑已内联进 refresh_block_files（eltdx 批量下载后逐文件校验/替换/记日志）。


def refresh_block_files(progress_callback=None):
    """
    公开函数：强制刷新板块文件。

    安全刷新策略：
      1. 不先删除旧文件；
      2. 先经 eltdx 0x06B9 批量下载到内存；
      3. 校验成功后写入 .tmp，再用 os.replace 原子替换；
      4. 任一文件刷新失败时保留旧文件。
    """
    global _INFOHARBOR_BLOCK_CACHE, _INFOHARBOR_BLOCK_CACHE_LOADED
    global _INFOHARBOR_GN_CACHE, _INFOHARBOR_GN_CACHE_LOADED
    global _TDXHY_CACHE, _TDXHY_CACHE_LOADED

    vipdoc_dir = _tdx_config.get("vipdoc_dir", "")
    if vipdoc_dir:
        block_cache_dir = os.path.join(os.path.dirname(vipdoc_dir), "T0002", "hq_cache")
    else:
        block_cache_dir = None

    if not block_cache_dir:
        log.warning("[板块刷新] 无法确定 hq_cache 目录，跳过板块文件下载")
        return

    os.makedirs(block_cache_dir, exist_ok=True)

    # 顺序即优先级：重要的、确定能下到的排前面；spblock.dat 实测常取不到
    # （服务端不经文件下载通道服务），放最后，避免它拖在前面影响其余文件的
    # 进度反馈。
    block_files = [
        "tdxhy.cfg",
        "infoharbor_block.dat",
        "block_zs.dat",
        "block_gn.dat",
        "block_fg.dat",
        "spblock.dat",
    ]

    hosts = [f"{h}:{p}" for h, p in TDX_BLOCK_SERVERS]

    # 逐文件进度回传：批量下载是全流程里最慢的一段，不回传的话前端 step 文字
    # 会一直停在「刷新成分股...」，表现为"进度卡住/变慢"。
    _total = len(block_files)
    _done = {"n": 0}

    def _on_file(file_name, ok, nbytes):
        _done["n"] += 1
        _desc = _BLOCK_FILE_DISPLAY.get(file_name)
        _suffix = f"（{_desc}）" if _desc else ""
        if progress_callback:
            progress_callback(f"下载成分股 {_done['n']}/{_total}: {file_name}{_suffix}")

    try:
        downloaded = download_block_files_via_eltdx(block_files, hosts=hosts,
                                                    on_file=_on_file)
    except Exception as e:
        log.warning(f"[板块刷新] eltdx 下载异常，保留旧文件: {e}")
        downloaded = {}

    refreshed = 0
    for bf in block_files:
        raw = downloaded.get(bf)
        _desc = _BLOCK_FILE_DISPLAY.get(bf)
        _suffix = f"（{_desc}）" if _desc else ""
        if not raw:
            log.warning(f"[板块刷新] {bf}{_suffix} 服务端 size 无效，保留旧文件")
            continue
        if not _validate_downloaded_block_file(bf, raw):
            log.warning(f"[板块刷新] {bf} 格式校验失败，保留旧文件")
            continue
        local_path = os.path.join(block_cache_dir, bf)
        _safe_replace_file(local_path, raw)
        log.info(f"[板块刷新] ✅ {bf}{_suffix} 刷新成功: {len(raw)} 字节")
        refreshed += 1

    if refreshed == 0:
        log.warning("[板块刷新] 所有文件均未刷新成功，继续使用旧文件")
    else:
        log.info(f"[板块刷新] 刷新完成: {refreshed}/{len(block_files)} 个文件成功, 已保存到 {block_cache_dir}")

    _INFOHARBOR_BLOCK_CACHE = None
    _INFOHARBOR_BLOCK_CACHE_LOADED = False
    _INFOHARBOR_GN_CACHE = None
    _INFOHARBOR_GN_CACHE_LOADED = False
    # 若本批次包含 tdxhy.cfg，使研究行业映射的内存缓存失效，下次扫描用新文件重读
    if "tdxhy.cfg" in block_files:
        _TDXHY_CACHE = None
        _TDXHY_CACHE_LOADED = False


def _parse_infoharbor_block(raw_data):
    """
    解析新版通达信 infoharbor_block.dat。

    样例格式：
      #GN_商业航天,522,880548,20240530,20260710,,
      0#000026,0#000032,1#600xxx,...

    返回:
      {
        "880548": {"name": "商业航天", "type": "GN", "stocks": [...]},
        ...
      }
    """
    result = {}
    if not raw_data:
        return result

    try:
        text = raw_data.decode("gbk", errors="ignore")
    except Exception:
        return result

    current = None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            parts = line.split(",")
            title = parts[0][1:].strip()
            if "_" in title:
                block_type, block_name = title.split("_", 1)
            else:
                block_type, block_name = "", title
            declared_count = 0
            if len(parts) > 1 and parts[1].strip().isdigit():
                declared_count = int(parts[1].strip())
            block_code = parts[2].strip() if len(parts) > 2 else ""
            current = {
                "type": block_type,
                "name": block_name,
                "declared_count": declared_count,
                "stocks": [],
            }
            if block_code:
                result[block_code] = current
            continue

        if current is None:
            continue

        for token in line.split(","):
            token = token.strip()
            if not token:
                continue
            m = re.fullmatch(r"(\d)#(\d{5,6})", token)
            if not m:
                continue
            prefix, code = m.group(1), m.group(2)
            current["stocks"].append({
                "code": code,
                "prefix": prefix,
                "name": code,
            })

    # 仅保留数量自洽且有成分股的板块；declared_count=0 的空板块不参与成分股查询
    filtered = {}
    for code, item in result.items():
        stocks = item.get("stocks", [])
        declared = item.get("declared_count", 0)
        if stocks and (declared == 0 or declared == len(stocks)):
            filtered[code] = item
    return filtered


def _read_infoharbor_blocks():
    """读取本地 infoharbor_block.dat，返回 sector_code → 成分股信息。"""
    global _INFOHARBOR_BLOCK_CACHE, _INFOHARBOR_BLOCK_CACHE_LOADED
    if _INFOHARBOR_BLOCK_CACHE_LOADED:
        return _INFOHARBOR_BLOCK_CACHE or {}

    result = {}
    hq_cache = _get_hq_cache_dir()
    if hq_cache:
        path = os.path.join(hq_cache, "infoharbor_block.dat")
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    raw = f.read()
                result = _parse_infoharbor_block(raw)
                if result:
                    log.info(f"[板块成分股] ✅ 从 infoharbor_block.dat 读取 {len(result)} 个带代码板块")
            except Exception as e:
                log.warning(f"[板块成分股] ⚠️ 读取 infoharbor_block.dat 失败: {e}")

    _INFOHARBOR_BLOCK_CACHE = result
    _INFOHARBOR_BLOCK_CACHE_LOADED = True
    return result


def _parse_infoharbor_gn_indices(raw_data):
    """解析 infoharbor_block.dat 的 #GN_ 段头，返回 [{"code", "name"}, ...]（文件序）。

    只认段头（`#GN_名称,成员数,880xxx,...`），**不**要求段内有成分股行，也不能复用
    `_parse_infoharbor_block`——后者会按「有成分股且数量自洽」过滤，把 880524
    含可转债（段头 declared=0、无成分行）等段丢掉，而概念板块扫描的标的是
    880xxx 指数自身的 K 线，只要段头即可。
    """
    result = []
    if not raw_data:
        return result
    try:
        text = raw_data.decode("gbk", errors="ignore")
    except Exception:
        return result
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("#GN_"):
            continue
        parts = line.split(",")
        name = parts[0][len("#GN_"):].strip()
        code = parts[2].strip() if len(parts) > 2 else ""
        if name and re.fullmatch(r"\d{6}", code):
            result.append({"code": code, "name": name})
    return result


def read_infoharbor_concept_indices():
    """返回本地 infoharbor_block.dat 的 #GN_ 概念板块指数全量（代码 + infoharbor 名）。

    名称为 infoharbor 里的**简称**（与 tdxzs.cfg 第 6 列同值）；显示名由调用方
    （AppScan.read_concept_indices）优先取名称缓存的全称。未命中文件返回 []。
    """
    global _INFOHARBOR_GN_CACHE, _INFOHARBOR_GN_CACHE_LOADED
    if _INFOHARBOR_GN_CACHE_LOADED:
        return _INFOHARBOR_GN_CACHE or []

    result = []
    hq_cache = _get_hq_cache_dir()
    if hq_cache:
        path = os.path.join(hq_cache, "infoharbor_block.dat")
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    raw = f.read()
                result = _parse_infoharbor_gn_indices(raw)
                if result:
                    log.info(f"[概念板块] ✅ 从 infoharbor_block.dat 读取 {len(result)} 个 #GN_ 概念板块")
            except Exception as e:
                log.warning(f"[概念板块] ⚠️ 读取 infoharbor_block.dat 失败: {e}")

    _INFOHARBOR_GN_CACHE = result
    _INFOHARBOR_GN_CACHE_LOADED = True
    return result


def _read_infoharbor_sector_stocks(sector_code):
    """优先按 880xxx 代码从 infoharbor_block.dat 读取成分股。"""
    blocks = _read_infoharbor_blocks()
    item = blocks.get(sector_code)
    if not item:
        return []
    stocks = item.get("stocks", [])
    if stocks:
        log.info(f"[板块成分股] ✅ 从 infoharbor_block.dat 找到 '{item.get('name', sector_code)}' 共 {len(stocks)} 只成分股")
    return stocks


def get_index_stocks(sector_code):
    """
    根据通达信板块指数代码，获取其成分股列表。

    支持的类型：
    - 881xxx: 研究行业(新版) → 本地 tdxhy.cfg
    - 880xxx: 概念/风格板块 → 本地 infoharbor_block.dat（未命中返回空，提示点「刷新」恢复）
    - 000xxx/399xxx: 标准指数 → AKShare (中证指数公司)

    返回: [{"code": "000001", "prefix": "0", "name": "000001"}, ...]
    """
    log.info(f"[板块成分股] 查询 sector_code={sector_code}")

    # Step 1: 881xxx（研究行业新版）→ 本地 tdxhy.cfg
    if sector_code.startswith("881"):
        return _read_tdxhy_sector_stocks(sector_code)

    # Step 1.5: 港股指数（HSTECH/HSIDI 等）→ 恒指官方 Factsheet PDF。
    # 必须放在「标准指数→AKShare 中证指数」之前：否则 HSTECH 之类字母代码会落入
    # 中证指数接口（index_stock_cons_csindex），把恒指代码当 6 位中证代码请求，
    # 返回非 Excel 内容抛 "Excel file format cannot be determined"。
    if sector_code.upper() in _HK_INDEX_CODES:
        return _read_hk_index_stocks(sector_code.upper())

    # Step 2: 标准指数（000xxx / 399xxx 等）→ 本地或 AKShare 统一获取
    if not sector_code.startswith("88"):
        return _read_standard_index_stocks(sector_code)

    # Step 3: 880xxx（概念/风格板块）→ 优先读取 infoharbor_block.dat
    stocks = _read_infoharbor_sector_stocks(sector_code)
    if stocks:
        return stocks

    # infoharbor_block.dat 未命中 → 告警并返回空列表（可点「刷新」按钮重新下载后重试）
    log.warning(
        f"[板块成分股] infoharbor_block.dat 未命中板块 {sector_code}，"
        f"返回空列表；请点「刷新」按钮恢复 infoharbor_block.dat 后重试"
    )
    return []


# 权威市场 → 板块前缀（与通达信市场前缀约定一致：1=沪、0=深、2=北交所/新三板）
_MARKET_PREFIX = {"sh": "1", "sz": "0", "bj": "2"}


def _prefix_by_digit(code):
    """无权威市场信息时，按代码首数字兜底推断板块前缀。

    映射：6xx→沪(1)、0x/3x→深(0)、8x/4x→北交所(2)、2xx→深B(0)、其余默认沪(1)。
    注意：9xx 无法区分（沪B 900 / 北交所 920），且兜底远不如 csindex「交易所」
    字段权威——凡能拿到 market 的上游必须优先用 _MARKET_PREFIX。
    """
    first = code[0]
    if first == "6":
        return "1"          # 沪：60 主板 / 688 科创板
    if first in "03":
        return "0"          # 深：000 主板 / 300 创业板
    if first in "84":
        return "2"          # 北交所：8xxxxx / 旧 4xxxxx
    if first == "2":
        return "0"          # 深B 200xxx（归深市场）
    return "1"              # 9xx 及其余：默认沪


def _index_cons_to_stocks(items):
    """将 AkshareAPI.fetch_index_cons 的 {code, market} 结果转为板块成分结构。

    优先采用 csindex「交易所」字段给出的权威市场（_MARKET_PREFIX），
    只有拿不到才退回首数字兜底。此前旧规则 first in "689" 会把北交所
    8xxxxx/920xxx 误判为沪市(prefix=1)——北交所从未被测试故一直潜伏，
    现以权威 market 为准予以修复。
    items: list[dict]，每项 {"code", "market"}。
    """
    stocks = []
    seen = set()
    for it in items:
        code = it.get("code", "")
        if code in seen:
            continue
        seen.add(code)
        prefix = _MARKET_PREFIX.get(it.get("market")) or _prefix_by_digit(code)
        stocks.append({"code": code, "prefix": prefix, "name": code})
    return stocks


def _parse_stocks_from_df(df, source_label):
    """从 AKShare DataFrame 中提取成分股列表（公共逻辑）"""
    stocks = []
    code_col = None
    for col in ["成分券代码", "证券代码", "品种代码", "代码", "con_code", "symbol", "stock_code"]:
        if col in df.columns:
            code_col = col
            break
    if code_col is None:
        log.info(f"[板块成分股] {source_label} 返回未知列名: {list(df.columns)}")
        return []

    seen_codes = set()
    for _, row in df.iterrows():
        code = str(row[code_col]).strip()
        if "." in code:
            code = code.split(".")[0]
        if len(code) == 6 and code.isdigit():
            if code in seen_codes:
                continue
            seen_codes.add(code)
            stocks.append({"code": code, "prefix": _prefix_by_digit(code), "name": code})

    return stocks


def _run_with_timeout(fn, timeout):
    """在守护线程中执行阻塞网络抓取，限时返回，避免扫描卡死。

    背景：akshare/requests 等成分抓取可能因网络异常无限阻塞（无超时、原生调用
    不可打断）。扫描「成分股」来源在 API 线程池线程里解析股票清单，若阻塞则
    「中断扫描」也结束不了（见 App/app 单组来源 page_index 卡死历史）。本函数：
      守护线程执行，主线程 join 分片轮询——超过 timeout 直接放弃，返回 None。
    （abort_check 中止链路已随任务级 cancel 语义下线，参数随之删除。）
    返回 fn 结果；超时返回 None；fn 内部异常原样透出（调用方捕获）。
    """
    import threading
    box = {}

    def _run():
        try:
            box["r"] = fn()
        except Exception as e:  # noqa: BLE001 —— 集中透出，调用方按需捕获
            box["e"] = e

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    waited, step = 0.0, 0.5
    while waited < timeout:
        t.join(timeout=step)
        waited += step
        if not t.is_alive():
            break
    if t.is_alive():
        log.warning(f"[板块成分股] 网络获取超时(>{timeout:.0f}s)，返回空（可重试）")
        return None
    if "e" in box:
        raise box["e"]
    return box.get("r")


def _read_sh_index_stocks_exchange():
    """上证指数(000001)成分 = 沪市全部A股，上交所官网 query.sse.com.cn 直连。

    与深证成指(399001)直连深交所官网一致：从上交所官方查询接口实时获取当前
    「全部A股」清单（主板A股 STOCK_TYPE=1 + 科创板 STOCK_TYPE=8 两段合并去重），
    而不走通达信本地 vipdoc/sh/lday 枚举（该目录会混入其它指数/基金/代码段，
    market+code 整改后不可再当作指数成分来源）。
    返回 [{"code","prefix","name"}, ...]；网络抓取经 _run_with_timeout 限时。
    """
    import requests

    url = "https://query.sse.com.cn/sseQuery/commonQuery.do"
    headers = {
        "Host": "query.sse.com.cn",
        "Pragma": "no-cache",
        "Referer": "https://www.sse.com.cn/assortment/stock/list/share/",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36",
    }

    def _fetch():
        stocks, seen = [], set()
        for stock_type in ("1", "8"):  # 1=主板A股, 8=科创板
            params = {
                "STOCK_TYPE": stock_type,
                "REG_PROVINCE": "",
                "CSRC_CODE": "",
                "STOCK_CODE": "",
                "sqlId": "COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L",
                "COMPANY_STATUS": "2,4,5,7,8",
                "type": "inParams",
                "isPagination": "true",
                "pageHelp.cacheSize": "1",
                "pageHelp.beginPage": "1",
                "pageHelp.pageSize": "10000",
                "pageHelp.pageNo": "1",
                "pageHelp.endPage": "1",
            }
            r = requests.get(url, params=params, headers=headers, timeout=15)
            r.raise_for_status()
            data = r.json()
            for row in data.get("result") or []:
                code = str(row.get("A_STOCK_CODE", "")).strip()
                if "." in code:
                    code = code.split(".")[0]
                name = str(row.get("SEC_NAME_CN", "")).strip()
                if len(code) != 6 or not code.isdigit():
                    continue
                if not code.startswith("6"):
                    continue  # 仅A股（主板600/601/603 + 科创688/689）
                if code in seen:
                    continue
                seen.add(code)
                stocks.append({"code": code, "prefix": "1", "name": name or code})
        return stocks

    return _run_with_timeout(_fetch, timeout=25)


def _normalize_hk_code(raw):
    """把港股成分代码规整为 5 位零填充（00700 等）；非法返回 None。"""
    if raw is None:
        return None
    m = re.search(r"(\d{1,5})", str(raw).strip())
    if not m:
        return None
    return m.group(1).zfill(5)


def _build_hk_stock_records(codes):
    """codes: 港股代码列表 → [{code,prefix:'hk',name}]（去重保序）"""
    seen, stocks = set(), []
    for c in codes or []:
        c = _normalize_hk_code(c)
        if c is None or c in seen:
            continue
        seen.add(c)
        stocks.append({"code": c, "prefix": "hk", "name": c})
    return stocks


def _extract_hk_codes_from_pdf_text(texts):
    """从恒指 Factsheet 页文本提取成分代码（5 位零填充）。

    因子 1（用作主解析）——**ISIN 锚点**，与 PDF 引擎排版无关：
    港股/中概企业在港上市证券的 ISIN 一律以 KY / CN / HK 开头（12 位），
    每一成分行必含 ISIN。因此只要某行出现这种 ISIN，就取紧贴在它**前方**
    的 1~5 位数字作为股票代码。该法不依赖「代码在第几列」，
    因此无论 pypdf 是按空格分列、粘连成 '0700KYG...'、还是换行位置不同，
    都能命中；同时天然排除指数行/日期/权重等无 ISIN 的噪声。

    因子 2（兜底）——旧「CONSTITUENTS 段 + 代码+ISIN 两 token」严格模式，
    应对个别引擎把行内文本排成不同顺序的场景。
    """

    def _anchor(code_list):
        """以通用 12 位 ISIN 为锚收集紧邻其前的短数字代码。

        证券 ISIN 一律 12 位：2 位国家/地区码 + 9 位字母数字 + 1 位数字校验，
        如 KYG875721634（开曼）/ BMG5984D0714（百慕大）/ HK0000072722（香港）。
        不可只认 KY/CN/HK，否则会漏掉注册地在百慕大(BM)、泽西(JE)等地的
        成分公司（如华润啤酒 03320 即 BM 开头）。逐行锚定 ISIN 后取紧邻前
        方的短数字作为代码，与列序、粘连与否（'0700KYG...'）均无关。
        """
        for text in texts:
            if not text:
                continue
            for line in text.splitlines():
                for m in re.finditer(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", line):
                    pre = line[: m.start()].rstrip()
                    cm = re.search(r"(\d{1,5})$", pre)
                    if cm:
                        code_list.append(cm.group(1).zfill(5))

    def _strict(code_list):
        """兜底：CONSTITUENTS 段之后『首列1-5位数字 + 第2列12位ISIN』。"""
        for text in texts:
            if not text:
                continue
            idx = text.find("CONSTITUENTS")
            seg = text[idx:] if idx >= 0 else text
            for line in seg.splitlines():
                toks = line.split()
                if len(toks) < 2:
                    continue
                if re.fullmatch(r"\d{1,5}", toks[0]) and re.fullmatch(r"[0-9A-Z]{6,15}", toks[1]):
                    code_list.append(toks[0].zfill(5))

    codes = []
    _anchor(codes)
    if len(codes) < 8:
        codes = []
        _strict(codes)
    return codes


def _parse_pdf_hk_codes(pdf_bytes):
    """多引擎解析恒指 Factsheet PDF 成分表，返回 5 位代码列表。

    依序尝试 pdfplumber / PyMuPDF / pypdf / pdfminer.six——任一引擎取到
    >=8 个成分代码即采纳（过滤解析噪声），否则回退下一引擎；全失败返回 []。
    各库均在使用时按需 import，缺哪个就跳过哪个，保证零硬依赖。
    """
    from io import BytesIO

    # 1) pdfplumber（列对齐最好；x_tolerance=2 防止 iso 列被合并、丢失前导0）
    try:
        import pdfplumber
        texts = []
        with pdfplumber.open(BytesIO(pdf_bytes)) as pdf:
            for p in pdf.pages:
                texts.append(p.extract_text(x_tolerance=2) or "")
        codes = _extract_hk_codes_from_pdf_text(texts)
        if len(codes) >= 8:
            return codes
    except Exception:
        pass

    # 2) PyMuPDF
    try:
        import fitz
        texts = []
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            for pg in doc:
                texts.append(pg.get_text() or "")
        codes = _extract_hk_codes_from_pdf_text(texts)
        if len(codes) >= 8:
            return codes
    except Exception:
        pass

    # 3) pypdf（务必优先普通 extract_text()：新版 pypdf(实测 6.16.2) 的
    #    extraction_mode="layout" 会把代码列与 ISIN 列拆到不同行，破坏锚点解析；
    #    普通模式返回 '3690 KYG596691041 MEITUAN' 式逐行文本，跨版本一致）。
    try:
        from pypdf import PdfReader
        reader = PdfReader(BytesIO(pdf_bytes))
        texts = []
        for pg in reader.pages:
            try:
                texts.append(pg.extract_text() or "")
            except TypeError:
                # 极旧版 pypdf 无普通模式则回退 layout
                texts.append(pg.extract_text(extraction_mode="layout") or "")
        codes = _extract_hk_codes_from_pdf_text(texts)
        if len(codes) >= 8:
            return codes
    except Exception:
        pass

    # 4) pdfminer.six
    try:
        from pdfminer.high_level import extract_text
        text = extract_text(BytesIO(pdf_bytes))
        codes = _extract_hk_codes_from_pdf_text([text])
        if len(codes) >= 8:
            return codes
    except Exception:
        pass

    return []


def _pdf_parse_diagnostics(pdf_bytes, sector_code):
    """解析失败时输出 PDF 库版本 + 抽取文本片段，便于定位真实排版差异。"""
    from io import BytesIO
    texts, engine, ver = [], None, None
    try:
        import pypdf
        from pypdf import PdfReader
        engine, ver = "pypdf", getattr(pypdf, "__version__", "?")
        try:
            reader = PdfReader(BytesIO(pdf_bytes))
            texts = [(p.extract_text() or "") for p in reader.pages]
        except TypeError:
            reader = PdfReader(BytesIO(pdf_bytes))
            texts = [(p.extract_text(extraction_mode="layout") or "") for p in reader.pages]
    except Exception:
        engine = "pypdf(不可用)"
    joined = "".join(texts)
    idx = joined.find("CONSTITUENTS")
    snippet = (joined[idx: idx + 300]) if idx >= 0 else joined[:300]
    log.info(f"[板块成分股][诊断] {sector_code}: 解析引擎={engine} 版本={ver} 文本长度={len(joined)}")
    log.info(f"[板块成分股][诊断] {sector_code}: 文本片段>>> {snippet!r}")


def _read_hk_index_stocks(sector_code):
    """港股指数（HSTECH/HSIDI 等）成分股：恒生指数公司官方 Factsheet PDF。

    返回 [{code, prefix:'hk', name}, ...]；下载与解析均走 _run_with_timeout 限时。
    sector_code 应为大写字母指数代码。
    """
    import requests

    sheet_key = _HK_INDEX_FACT_SHEET.get(sector_code)

    def _fetch_fact_sheet():
        url = ("https://www.hsi.com.hk/static/uploads/contents/en/"
               f"dl_centre/factsheets/{sheet_key}.pdf")
        r = requests.get(url, headers={"User-Agent": _HK_UA}, timeout=25)
        r.raise_for_status()
        return r.content

    # ── 第一优先级：恒生指数公司官方 Factsheet PDF（权威，覆盖全部支持指数）──
    if sheet_key:
        try:
            pdf_bytes = _run_with_timeout(_fetch_fact_sheet, timeout=30)
            if not pdf_bytes:
                log.info(f"[板块成分股] 恒指官方 Factsheet 下载超时/中断: {sector_code}")
            else:
                codes = _parse_pdf_hk_codes(pdf_bytes)
                stocks = _build_hk_stock_records(codes)
                if stocks:
                    log.info(f"[板块成分股] ✅ 恒生指数公司 Factsheet 获取 '{sector_code}' "
                             f"共 {len(stocks)} 只港股成分股")
                    return stocks
                _pdf_parse_diagnostics(pdf_bytes, sector_code)
                log.warning(f"[板块成分股] 恒指官方 Factsheet 解析无成分: {sector_code}"
                            f"（未安装 pdfplumber/PyMuPDF/pypdf/pdfminer 任一 PDF 解析库？）")
        except Exception as e:
            log.warning(f"[板块成分股] 恒指官方 Factsheet 获取 {sector_code} 失败: {e}")
            import traceback
            traceback.print_exc()

    log.warning(f"[板块成分股] 港股指数 {sector_code} 成分获取失败（官方 Factsheet 下载/解析异常）")
    return []


def _fetch_csi_index_stocks(sector_code):
    """中证指数成分股统一取数（经 AkshareAPI.fetch_index_cons 收口）。

    中证四大指数（000300/000905/000852/000688）与「其他指数（000xxx 非中证、
    932xxx 等）」的 csindex 回退逻辑相同，提取归一复用。限时 25s。
    返回 [{"code","prefix","name"}, ...]；空 / 失败返回 []。
    """
    try:
        items = _run_with_timeout(
            lambda: fetch_index_cons(sector_code),
            timeout=25)
        if not items:
            log.info(f"[板块成分股] 中证指数 返回空数据: {sector_code}")
            return []
        stocks = _index_cons_to_stocks(items)
        log.info(f"[板块成分股] ✅ 中证指数 获取 '{sector_code}' 共 {len(stocks)} 只成分股")
        return stocks
    except Exception as e:
        log.warning(f"[板块成分股] 中证指数 获取 {sector_code} 失败: {e}")
        import traceback
        traceback.print_exc()
        return []


def _read_standard_index_stocks(sector_code):
    """
    根据指数代码获取成分股。

    路由逻辑：
    - 上证指数（000001）：综合指数 = 沪市全部A股（上交所官网直连，与 399xxx 风格一致）
    - 中证指数（000300/000905/000852/000688 等）：中证指数官网（官方直连）
    - 深交所指数（399xxx）：深交所官网 ShowReport XLS（官方直连）

    所有网络抓取均限时（_run_with_timeout），避免扫描因网络阻塞而卡死。
    """
    # ── 上证指数（000001）：综合指数 = 沪市全部A股（上交所官网直连）──
    # 放最前：000001 与 399xxx 同风格从上交所官网取全部A股，不走通达信本地
    # vipdoc/sh/lday 枚举（该目录还混有其它指数，不能作指数成分来源）。
    if sector_code == "000001":
        stocks = _read_sh_index_stocks_exchange()
        log.info(f"[板块成分股] 📈 上证指数(000001) 上交所A股共 {len(stocks or [])} 只")
        return stocks or []

    # ── 中证指数（000300/000905/000852/000688 等）→ csindex（经 AkshareAPI 收口）──
    CSI_INDICES = {"000300", "000905", "000852", "000688"}
    if sector_code in CSI_INDICES:
        return _fetch_csi_index_stocks(sector_code)

    # ── 深交所指数（399xxx）→ 深交所官网 XLS 直连（限时+可中断）──
    if sector_code.startswith("399"):
        try:
            import requests
            import pandas as _pd
            from io import BytesIO

            url = f"https://www.szse.cn/api/report/ShowReport?SHOWTYPE=xls&CATALOGID=1747_zs&ZSDM={sector_code}"

            def _fetch():
                r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
                r.raise_for_status()
                for engine in [None, "xlrd"]:
                    try:
                        return _pd.read_excel(BytesIO(r.content), dtype=str, engine=engine)
                    except Exception:
                        if engine is None:
                            continue
                        raise

            df = _run_with_timeout(_fetch, timeout=25)
            if df is None:
                return []
            if df.empty:
                log.info(f"[板块成分股] 深交所 返回空数据: {sector_code}")
                return []
            stocks = _parse_stocks_from_df(df, f"深交所({sector_code})")
            log.info(f"[板块成分股] ✅ 深交所 获取 '{sector_code}' 共 {len(stocks)} 只成分股")
            return stocks
        except Exception as e:
            log.warning(f"[板块成分股] 深交所 获取 {sector_code} 失败: {e}")
            import traceback
            traceback.print_exc()
            return []

    # ── 其他指数（000xxx 非中证、932xxx 等）→ 尝试 csindex（经 AkshareAPI 收口）──
    return _fetch_csi_index_stocks(sector_code)


# ============================================================
# 研究行业成分股（新版，881xxx代码，从本地 tdxhy.cfg 读取）
# ============================================================
_TDXHY_CACHE = None       # dict: X_code → [{"code","prefix","name"}, ...]
_TDXHY_CACHE_LOADED = False


def _parse_tdxhy_cfg():
    """
    解析本地 tdxhy.cfg 文件，构建 X代码 → 成分股映射。

    tdxhy.cfg 格式：market|stock_code|old_T_code|||new_X_code
    例如：0|000001|T1001|||

    返回：{X_code: [{"code","prefix","name"}, ...]}
    """
    global _TDXHY_CACHE, _TDXHY_CACHE_LOADED
    if _TDXHY_CACHE_LOADED:
        return _TDXHY_CACHE or {}

    _TDXHY_CACHE_LOADED = True
    result = {}

    hq_cache = _get_hq_cache_dir()
    if not hq_cache:
        log.warning("[板块成分股] hq_cache 目录不存在，无法读取 tdxhy.cfg")
        _TDXHY_CACHE = result
        return result

    tdxhy_path = os.path.join(hq_cache, "tdxhy.cfg")
    if not os.path.exists(tdxhy_path):
        log.warning(f"[板块成分股] tdxhy.cfg 不存在: {tdxhy_path}")
        _TDXHY_CACHE = result
        return result

    try:
        with open(tdxhy_path, "r", encoding="gbk", errors="ignore") as f:
            lines = f.readlines()
    except Exception as e:
        log.warning(f"[板块成分股] 读取 tdxhy.cfg 失败: {e}")
        _TDXHY_CACHE = result
        return result

    for line in lines:
        line = line.strip()
        if not line:
            continue
        parts = line.split("|")
        if len(parts) < 6:
            continue
        market = parts[0]
        stock_code = parts[1]
        x_code = parts[5].strip()
        if not x_code:
            continue

        # 市场前缀映射
        prefix_map = {"0": "0", "1": "1", "2": "2"}
        prefix = prefix_map.get(market, market)

        if x_code not in result:
            result[x_code] = []
        result[x_code].append({"code": stock_code, "prefix": prefix, "name": stock_code})

    _TDXHY_CACHE = result
    log.info(f"[板块成分股] 解析 tdxhy.cfg 完成: {len(lines)} 行, {len(result)} 个X代码, "
          f"共 {sum(len(v) for v in result.values())} 条股票映射")
    return result


def _read_tdxhy_sector_stocks(sector_code):
    """
    根据 881xxx 研究行业代码，从 tdxhy.cfg 获取成分股。

    对于父级X代码（如半导体），聚合并所有子级X代码的股票。
    对于子级X代码（如半导体材料），只返回该子级股票。

    返回：[{"code":"000001","prefix":"0","name":"000001"}, ...]
    """
    if sector_code not in _TDXHY_881_TO_X:
        log.info(f"[板块成分股] 881代码 {sector_code} 不在映射表中")
        return []

    x_code, sector_name = _TDXHY_881_TO_X[sector_code]
    log.info(f"[板块成分股] 板块名称: '{sector_name}' (代码={sector_code}, X={x_code})")

    # 解析 tdxhy.cfg
    x_to_stocks = _parse_tdxhy_cfg()
    if not x_to_stocks:
        log.info("[板块成分股] tdxhy.cfg 缓存为空")
        return []

    # 找到所有属于该X代码的子级代码
    children = [c for c in x_to_stocks if c.startswith(x_code)]
    all_stocks = []
    for child in sorted(children):
        child_stocks = x_to_stocks.get(child, [])
        all_stocks.extend(child_stocks)

    if children:
        level = "父级" if len(children) > 1 else "子级"
        child_codes = sorted(children)[:5]
        more = f" ...共{len(children)}个" if len(children) > 5 else ""
        log.info(f"[板块成分股] {level}聚合: X={x_code} → 子级={child_codes}{more} → 共 {len(all_stocks)} 只成分股")

    # 去重
    seen = set()
    stocks = []
    for s in all_stocks:
        key = s["code"]
        if key not in seen:
            seen.add(key)
            stocks.append(s)

    if stocks:
        log.info(f"[板块成分股] ✅ tdxhy.cfg 找到 '{sector_name}' 共 {len(stocks)} 只成分股")
    else:
        log.error(f"[板块成分股] ❌ tdxhy.cfg 中未找到 '{sector_name}' 的成分股")

    return stocks


# ============================================================
# save_to_zxg_blk 与 _ZXG_HK_INDEX_MAP/_ZXG_US_INDEX_MAP 属业务数据层
# 职责，实现位于 App/AppData.py。
# 调用方式：from App.AppData import app_data
#           app_data.save_to_zxg_blk(codes)
# ============================================================

# ============================================================
if __name__ == "__main__":
    print("通达信本地文件数据源模块已加载。")
    print("可用功能：")
    print("  - CTdxAPI: 适配器类（P2 已删 CTdxAPI_Sliced 切片适配器）")
    print("  - set_tdx_config(): 设置模块级配置（vipdoc_dir, forward_adjust_enabled）")
    print("  - read_tdx_day_file(): 读取日线 .day 文件")
    print("  - read_tdx_5min_file(): 读取5分钟线 .lc5 文件")
    print("  - read_tdx_1min_file(): 读取1分钟线 .lc1 文件")
    print("  - read_main_level_records(): 主级别数据加载管道")
    print("  - read_sub_level_records(): 子级别数据加载管道")
    print("  - _resample_day_to_week(): 日线->周线合成")
    print("  - _resample_5m_to_30m(): 5m->30m 合成")
    print("  - _resample_5m_to_15m(): 5m->15m 合成")
    print("")
    print("前复权功能：")
    print("  - _forward_adjust(): 对原始K线进行前复权处理")
    print("  - get_xdxr_data(): 获取除权除息数据（DataAPI/ElTdxAPI.py · 当前仅 eltdx）")
    print("  - 通过 set_tdx_config(forward_adjust_enabled=True) 启用前复权")
    print("")
    print("板块功能：")
    print("  - get_index_stocks(): 获取指数/板块成分股（881→tdxhy.cfg、880→infoharbor, 标准指数→AKShare）")