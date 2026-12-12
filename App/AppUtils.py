# -*- coding: utf-8 -*-
"""
App/AppUtils.py —— App 层公共工具（代码解析 + 引擎纯函数/常量）
=========================================================================
本模块收纳两类无业务状态的公共工具，供 AppEngine / AppSSE 等统一导入：

  A. 证券代码解析
     _get_stock_name / _get_stock_market_code / _get_market_code
     依赖配置/数据源（app_config / app_data / DataAPI）。为最小化模块
     加载耦合，这些函数保持函数内 import（惰性依赖）。

  B. 引擎纯函数/常量
     MACD/EMA、周期映射、日期格式、左肩定位、中枢确认、期货双窗口映射、
     SSE 调试旗等。无状态纯函数/常量，以本模块为唯一事实源，
     AppEngine 与 AppSSE 统一从本模块导入（AppEngine 顶部 re-import 兼容）。

顶层 import 说明：引擎纯函数需要 app_config / KL_TYPE / CChanConfig /
CTqSdkAPI 顶层导入（均不反向 import App，无循环依赖）；代码解析函数
保持函数内 import。
"""
import os
import re

# ── 顶层依赖（引擎纯函数需要；均不反向 import App，无循环依赖）──
from App.AppConfig import app_config
# chan.py 核心（KL_TYPE 枚举）
from Common.CEnum import FREQ_SEC_TO_KL as _FREQ_SEC_TO_KL
from Common.CEnum import FREQ_TABLE, KL_TYPE
# 周期分类单一事实源（INTRADAY_FREQS / SUBSECOND_FREQS / _get_date_fmt）
from Common.func_util import INTRADAY_FREQS, SUBSECOND_FREQS, _get_date_fmt
# 缠论配置（_make_chan_config）
from ChanConfig import CChanConfig
# 天勤数据源（_get_kl_type 经 FREQ_SEC_MAP 换算；缺失时降级）
try:
    from DataAPI.TqSdkAPI import CTqSdkAPI
except ImportError:
    CTqSdkAPI = None
from App.AppLog import get_logger
log = get_logger(__name__)


# SSE 推送详细调试日志开关（设为 True 可恢复调试输出；单一事实源 app_config.sse_debug）
_SSE_DEBUG = app_config.sse_debug


# ═══════════════════════════════════════════════════════════════════
# 价格出口精度（单一事实源）
# ═══════════════════════════════════════════════════════════════════

_PRICE_OUT_DIGITS = 4


def _price_out(value):
    """价格字段出口精度：**不按 2 位裁**，只抹掉浮点尾噪。

    为什么不能 round(x, 2)：
      A 股不同品种的最小变动价不同 —— 股票 0.01 元（2 位），ETF/LOF/基金/
      可转债 0.001 元（3 位），期权更细。前端画 K 线用的 klines 在 **REST 路径**上
      是原始透传（`AppEngine` 直接透 `row["high"/"low"]`，不裁精度），画笔/段/中枢/
      星线用的是本函数出口的字段。两者精度不一致时，端点必然差 0～0.005 元：在
      161725 的 30 分钟图上约 19px、5 分钟图约 29px —— 表现为「笔没连到 K 线的
      影线尖端」。
      注意 SSE **期货推流**分支另有一套口径：bar/tick 的 OHLC 在 `AppSSE` 里按
      `round(..., 3)` 发出（本仓推流出口口径，不是最小变动价的依据），与本函数
      4 位出口相差 < 0.0005 元（亚像素），期货侧不受本条约束 —— 不要把这句话
      当成全路径通称。
      显示格式化统一由前端 `_fmtPrice()`（`toFixed(2)`）负责，后端不裁即可。

    为什么是 4 位而不是原值：抹掉 float 尾噪（0.545 → 0.545 而不是
    0.5450000000000000183），同时覆盖期权 4 位 tick；JSON 体积无实质变化。
    """
    return round(float(value), _PRICE_OUT_DIGITS)


# ═══════════════════════════════════════════════════════════════════
# A. 证券代码解析
# ═══════════════════════════════════════════════════════════════════

# 港股指数 HZ 文件代码 → 字母代码（与 DataAPI/TdxAPI.py 的 _HK_INDEX_HZ_MAP
# 互为镜像：数据层持正向表换算 27#HZxxxx 文件路径，应用层持反向表做代码归一。
# App/AppUtils 不 import 数据源（数据源门禁：仅 TqSdkAPI），故此处自含小表。）
_HK_HZ_TO_LETTER = {
    "HZ5017": "HSTECH",  # 恒生科技指数（Hang Seng TECH）
    "HZ5489": "HSIDI",   # 恒生创新药指数（Hang Seng Innovative Drug）
}

# 股票页（非期货）可选中的市场前缀 —— **单一事实源**。
#   判定「是不是股票页标的」的三处都从这里取，不许各抄一份：
#     ① 本模块 `_get_market_code` 的标准写法解析（`market+code`）；
#     ② `App/AppBacktest.py::_split_code`（回测入口的入参校验）；
#     ③ `App/AppTPSL.py::build_plan`（止盈止损入口的入参校验）。
#   漏一个市场的后果：那个市场的标的在该按钮上**必 400**，而 `is_index` 却认识它
#   （页面「成分股」已按指数置灰）—— 两处自相矛盾，且报错只写"未知市场前缀"，
#   从错误信息看不出是白名单漏了（ds 就是这么漏掉的：2026-10-05 审核发现）。
#   `ds` = 通达信扩展/中证指数段（如 ds932000 中证2000，`AppChart` 预设列表里有）。
#   本元组的市场集合必须与 `is_index` 的覆盖一致：sh / sz / bj / hk / ds。
STOCK_MARKETS = ("sh", "sz", "bj", "hk", "ds")


def _get_stock_name(market, code):
    """获取股票名称（委托 app_data.get_stock_name）"""
    from App.AppData import app_data
    return app_data.get_stock_name(market, code)


def _get_stock_market_code(code):
    """识别股票/指数代码，返回 (market, code)；无法识别返回 (None, code)。

    写法统一契约（长痛不如短痛，数字代码只认一种标准）：
      标准格式 = market(小写) + code(数字)，market 在前、无任何连接符。
      例：sh600519 / sz000001 / hk00700 / ds932000 / bj430047。
    其它一切历史写法（点号连接、code 在前、market 大写、后缀、.HK 等）一律
      拒绝并返回 (None, 原样)——绝不静默兼容，杜绝新功能又照着旧做法写。
    保留的非写法便利：
      · 港股指数的「hk+指数名」：hkHSTECH → ('hk','HSTECH')
      · 港股指数的「hk+HZ 文件代码」：hkHZ5489 → ('hk','HSIDI')（反向查表归一）
      · 别名/简称关键词：HSI / HSTECH / 中证2000 / ZZ2000（大小写不敏感）
      · 裸数字（无 market 限定）仍按首位自动推断默认市场
    """
    code = code.strip()

    # ── 便捷别名与关键词（非 market+code 写法）──
    _DS_INDEX_ALIASES = {
        "ZZ2": ("ds", "932000"), "ZZ2000": ("ds", "932000"),
        "中证2000": ("ds", "932000"), "932000": ("ds", "932000"),
    }
    _HK_INDEX_ALIASES = {
        "HSTECH": ("hk", "HSTECH"), "HSI": ("hk", "HSI"),
        "HSCEI": ("hk", "HSCEI"), "HSCCI": ("hk", "HSCCI"),
        "HSIDI": ("hk", "HSIDI"),           # 恒生创新药指数
        "HSKJ": ("hk", "HSTECH"),           # 恒生科技（拼音首字母）
        "HSCXY": ("hk", "HSIDI"),           # 恒生创新药（拼音首字母）
    }
    _up = code.upper()
    if _up in _DS_INDEX_ALIASES:
        return _DS_INDEX_ALIASES[_up]
    if _up in _HK_INDEX_ALIASES:
        return _HK_INDEX_ALIASES[_up]
    # 港股指数的 hk+指数名 便捷写法
    if code[:2].lower() == 'hk':
        suffix = code[2:].upper()
        if suffix.isalpha():
            return 'hk', suffix
        # hk+HZ 通达信港股指数文件代码（如 hkHZ5489 恒生创新药 → HSIDI）：
        # 反向查 _HK_HZ_TO_LETTER 归一为字母代码，使数据层 _hk_day_file
        # 命中 27#HZxxxx.day（若直接透传 HZ 代码会走 31# 个股路径而失配）。
        if re.match(r'^HZ\d+$', suffix):
            letter = _HK_HZ_TO_LETTER.get(suffix)
            if letter:
                return 'hk', letter

    # ── 唯一标准数字写法：market(小写) + code(4~6位数字)，无连接符 ──
    m = re.match(r'^([a-z]{2})(\d{4,6})$', code)
    if m and m.group(1) in STOCK_MARKETS:
        mkt, c = m.group(1), m.group(2)
        if mkt == 'hk' and len(c) == 4:
            return mkt, '0' + c   # 港股 4 位补零（通达信文件统一 5 位）
        return mkt, c

    # ── 裸数字默认市场推断（与写法正交：无 market 限定）──
    if len(code) == 5 and code.isdigit():
        return 'hk', code
    if len(code) == 4 and code.isdigit():
        return 'hk', '0' + code
    if len(code) == 6 and code.isdigit():
        hk_file = os.path.join(app_config.vipdoc_dir, "ds", "lday", f"31#{code}.day")
        if os.path.exists(hk_file):
            return 'hk', code
        ds_file = os.path.join(app_config.vipdoc_dir, "ds", "lday", f"62#{code}.day")
        if os.path.exists(ds_file):
            return 'ds', code
    mkt = _infer_bare_code_market(code)
    if mkt:
        return mkt, code
    for _m in ['sh', 'sz']:
        f = os.path.join(app_config.vipdoc_dir, _m, "lday", f"{_m}{code}.day")
        if os.path.exists(f):
            return _m, code
    f = os.path.join(app_config.vipdoc_dir, "ds", "lday", f"31#{code}.day")
    if os.path.exists(f):
        return 'hk', code
    f = os.path.join(app_config.vipdoc_dir, "ds", "lday", f"62#{code}.day")
    if os.path.exists(f):
        return 'ds', code
    return None, code


def _infer_bare_code_market(bare_code):
    """单一事实源：裸代码首位 → 市场（沪深同号消歧的地面规则）。

    _get_stock_market_code 的 A 股判断段与 AppChart.search_stocks 的市场兜底
    共用此函数，避免两份首位规则各自演化又互相打架（历史上「每次加功能就改坏
    沪深重名」的根源之一）。规则覆盖 A 股与 B 股：

      - hk: 4/5 位纯数字（历史港股写法，如 00700 / 9926）
      - sh: 6xx(沪A) / 5xx(沪ETF) / 9xx(沪B) / 88xx(板块指数) / 99xx(指数)
      - sz: 0xx(深A) / 3xx(创业板) / 1xx(深ETF) / 2xx(深B)
    无法判定返回 None（交由上层文件探测/兜底决定）。
    """
    if not isinstance(bare_code, str) or not bare_code.isdigit():
        return None
    if len(bare_code) == 4 or len(bare_code) == 5:
        return "hk"
    if bare_code[:1] in ("6", "5", "9"):
        return "sh"
    if bare_code.startswith(("88", "99")):
        return "sh"
    if bare_code[:1] in ("0", "3", "1", "2"):
        return "sz"
    return None


def is_index(market, code):
    """是否为指数（单一事实源；注入 meta.is_index / 前端「成分股」置灰判定）。

    与 _infer_bare_code_market / _get_stock_market_code 的指数分段保持一致：
      - sh: 88xx 板块指数 / 99xx 指数 / 000xxx 上证·中证指数（如 sh000001 上证指数）
      - sz: 399xxx 深市指数（sz000xxx 为深市股票，如 sz000001 平安银行，非指数）
      - ds: 中证/扩展指数（932xxx 等）
      - hk: hk+指数名（HSTECH/HSI/HSCEI/HSCCI 等字母代码；数字代码为个股）
      - bj: 899xxx 北交所指数（899050 北证50）；8xxxxx/4xxxxx 为北交所个股
    前端灰化「成分股」只认此结果，不再靠 code 正则自行推断。

    市场集合与 `STOCK_MARKETS` 必须一致（股票页可选中的市场）—— 改这里就要一起看
    那里，否则又会出现「入口白名单拒绝、本函数却认识」的自相矛盾（ds 的旧账）。
    """
    if not market or not isinstance(code, str):
        return False
    if market == "sh":
        return code.startswith(("88", "99")) or code.startswith("000")
    if market == "sz":
        return code.startswith("399")
    if market == "ds":
        return True
    if market == "hk":
        return not code.isdigit()  # hk 字母代码=指数名
    if market == "bj":
        # 899xxx 是北交所**指数**（899050 北证50，唯一在用的一段）；
        # 8xxxxx / 4xxxxx 才是北交所个股。此前这里直接 return False，
        # 把 899050 当个股送去取数，PE/PB BAND 按钮不灰化但后端必然报
        # 「估值序列为空」—— 用户会误判成数据故障。
        return code.startswith("899")
    return False


def is_stock(market, code):
    """是否为**个股**（指数 / 基金 / 债券一律 False）。

    PE-Band 扫描（`AppPEPB.pepb_scan_levels`）只对个股做判定：指数另有中证官方
    PE 链、ETF/LOF 没有「每股盈利」口径、可转债更没有 PE。这些标的混进扫描来源
    时（自选股里常有 510300、520500，板块指数 880xxx 也常被一起勾上），照常走
    取数只会拿到「估值序列为空」—— 日志读起来像数据故障，看不出是「这只标的
    本来就不该扫」。

    **默认按个股处理，只排除「确定不是个股」的段**：A 股代码段会新增（北交所
    92xxxx、科创 689xxx 都是后来才有的），纯白名单一旦漏段就是**漏扫真个股**
    （静默发生，比多扫一只 ETF 严重得多）。唯一例外是沪市 —— 沪市股票段只有
    6xxxxx 与 900xxx，且国债段在 0 上（019547），排除法会漏，故「认 6 / 900」
    反而是更稳的那一侧。

    指数判定**复用 `is_index`**（页面级 SSOT），不复制一遍 88xx/399xxx/899xxx 的
    分段 —— 两份规则必然漂移。

    与 `is_index` 同样只接受小写 market（调用方负责规范化）。
    """
    if not market or not isinstance(code, str):
        return False
    if is_index(market, code):
        return False
    if market == "sh":
        # 沪市个股**只有** 6xxxxx（600/601/603/605/688/689）与 900xxx（B 股）：
        #   0xxxxx = 国债 / 地方债（019547 记账式国债、010107 等），
        #   1xxxxx = 企业债 / 可转债（110/113），5xxxxx = 基金（50/51/52/56/58），
        #   000/88/99 是指数（已由 is_index 拦下）。
        # 这里反过来**认 6 与 900**，不写「排除 1/5」：国债段在 0 上，排除法漏它。
        return code[:1] == "6" or code[:3] == "900"
    if market == "sz":
        # 深市：15/16/18 = 基金（159 ETF / 16x LOF / 18x 封闭式），
        #       10/11/12 = 债券（12x 可转债为主）。
        # 深市个股为 000/001/002/003/300/301 与 200(B 股)，无 1 开头。
        return code[:2] not in ("15", "16", "18", "10", "11", "12")
    if market == "bj":
        # 北交所：43/83/87/88/92 为个股；899 指数已由 is_index 拦下，无基金/债券段。
        return True
    return False


def _get_market_code(code):
    """
    解析代码，返回 (market, code)
    market: 'sh' / 'sz' / 'hk' / 'ds' / 'futures'
    """
    try:
        from DataAPI.TqSdkAPI import _get_futures_code
    except ImportError:
        _get_futures_code = None
    code = code.strip()
    if _get_futures_code:
        # 不预先 upper()：规范化在 normalize_futures_symbol 内部按「品种根
        # 事实写法」做，外层 upper 会把 SHFE.rb 写成 SHFE.RB —— 天勤拒绝。
        futures_code = _get_futures_code(code)
        if futures_code:
            return 'futures', futures_code
    return _get_stock_market_code(code)


# ═══════════════════════════════════════════════════════════════════
# B. 引擎纯函数/常量
# ═══════════════════════════════════════════════════════════════════
# 依赖方向：本部分 → AppConfig / DataAPI / ChanConfig / Common（单向）
#   - 纯函数/常量零业务状态，不触碰 app_data 实例字段；
#   - 周期/日期/配置相关常量单源于此，消除 AppEngine/AppSSE 双来源。

# ── MACD / RSI 计算（纯函数）──
def ema(data, period):
    """计算EMA"""
    result = []
    k = 2.0 / (period + 1)
    for i, val in enumerate(data):
        if i == 0:
            result.append(val)
        else:
            result.append(val * k + result[-1] * (1 - k))
    return result


def calculate_macd(closes, fast=12, slow=26, signal=9):
    """计算 MACD（展示侧算值出口：SSE 快照 / HTTP 两条路径共用）。

    整窗门槛与 `App/AppSSE._apply_macd_full` 同源：整窗不足 `MACD_MIN_BARS`
    根 ⇒ **整窗置 0**。EMA 以首根自身值为种子，样本不足时 dif/dea 是未收敛
    的伪值，画出来会把零线附近的柱子放大成假信号。

    2026-10-11 补：这道门槛此前**只存在于 SSE 侧**，本函数缺 ⇒ HTTP 股票
    路径（`App/AppEngine` 的两处调用）在「新股 / 极短窗口」下与 SSE 路径给出
    不同结果；前端 `app.js::calcVolMacdMap` 的类 MACD 早已自带同款门槛，其注释
    写「与后端同规则」，实为后端缺失。补齐后三处同源于 `MACD_MIN_BARS`。
    """
    if len(closes) < MACD_MIN_BARS:
        return [{"dif": 0.0, "dea": 0.0, "macd": 0.0} for _ in closes]
    ema_fast = ema(closes, fast)
    ema_slow = ema(closes, slow)
    dif = [f - s for f, s in zip(ema_fast, ema_slow)]
    dea = ema(dif, signal)
    macd = [2 * (d - a) for d, a in zip(dif, dea)]
    return [{"dif": dif[i], "dea": dea[i], "macd": macd[i]} for i in range(len(closes))]


# MACD 参与计算所需的最少根数：不足则整窗置 0。**三处同源**，改任一处必须同步其余：
#   ① `App/AppUtils.calculate_macd`（展示侧算值，HTTP 股票路径走它）
#   ② `App/AppSSE._apply_macd_full`（快照 / 全量路径）
#   ③ `App/AppSSE._tick_update_metrics`（tick / 增量路径）
# 由 `Test/test_sse_incremental.py` 的「门槛同源」护栏比对各处引用方式与数字。
MACD_MIN_BARS = 26
_K12 = 2.0 / 13.0
_K26 = 2.0 / 27.0
_K9 = 2.0 / 10.0


class MacdStream:
    """MACD 的 **O(1) 增量**状态机 —— 逐根喂 close，3 个标量状态。

    与 RSI 的关键差别：MACD 是**纯一阶 IIR**、没有播种期 ⇒ 状态从头到尾就是
    `ema12` / `ema26` / `dea` 三个数，**不随 K 线根数 n 增长**（RSI 多一段「前
    period-1 个 diff 用简单平均」的播种期，所以是两段式、状态多一个累加和 + 计数）。

    递推式与 `ema()`、`App/AppSSE._apply_macd_incremental` 逐字相同（含 `k = 2/(period+1)`
    的取值与乘加顺序），且 `dea` 用**未取整**的 `dif` 递推 ⇒ 与 `_apply_macd_full`
    **逐位相等**。由 `Test/test_sse_incremental.py` 的「MACD 增量 ≡ 全量」护栏用 `==` 钉住。

    `feed()` 恒返回 `(dif, dea, macd)` 三元组（未取整）。**注意门槛的含义**：
    `MACD_MIN_BARS` 是 `_apply_macd_full` 的**整窗**门槛 —— 整窗不足 26 根才整窗置 0，
    窗内前 25 根**照样有值**（EMA 首根即自身值）。所以本类不做门槛判断，**由调用方
    按整窗长度决定是否置 0**（见 `App/AppSSE._tick_update_metrics`）。
    """

    __slots__ = ("n", "ema12", "ema26", "dea")

    def __init__(self):
        self.n = 0          # 已喂根数
        self.ema12 = 0.0
        self.ema26 = 0.0
        self.dea = 0.0

    def feed(self, close):
        """喂一根 close，返回**该根**的 (dif, dea, macd)（未取整）"""
        if self.n == 0:
            # 与 ema() 的播种口径一致：首根 EMA 直接取自身值 ⇒ dif[0] = 0、dea[0] = 0
            self.ema12 = close
            self.ema26 = close
            self.dea = 0.0
        else:
            self.ema12 = close * _K12 + self.ema12 * (1.0 - _K12)
            self.ema26 = close * _K26 + self.ema26 * (1.0 - _K26)
            self.dea = (self.ema12 - self.ema26) * _K9 + self.dea * (1.0 - _K9)
        self.n += 1
        dif = self.ema12 - self.ema26
        return dif, self.dea, 2.0 * (dif - self.dea)

    def copy(self):
        """快照当前状态（tick 路径用它保存「倒数第二根为止」的状态，供末根重算）"""
        o = MacdStream()
        o.n = self.n
        o.ema12 = self.ema12
        o.ema26 = self.ema26
        o.dea = self.dea
        return o


# RSI 周期：全项目**单一来源**。五处必须同值，改动其中任一处都要同步其余：
#   ① `Math/RSI.py` 的 `period` 默认值（核心指标模型）
#   ② `ChanConfig.CChanConfig` 的 `rsi_cycle` 默认值
#   ③ `App/AppUtils.RSI_CYCLE`（本常量，展示侧 calculate_rsi / _make_chan_config）
#   ④ `Backtest/Runner.default_chan_config()` 的覆盖值
#   ⑤ `Frontend/app.js` 的标签文案 `RSI(12)`
# 由 `Test/test_bottom_slots.py` 的「RSI 周期同源」护栏逐条校验（只看数字、不看注释）。
RSI_CYCLE = 12

# ── RSI 超买 / 超卖阈值：**默认值**与 K 线图副图「分段着色」判据同源 ──
# 扫描（`AppScan.scan_one` 的 `rsi` 模式）与前端画图默认用**同一对**阈值，否则会出现
# 「图上把这一段画成超买红、扫描却不报」的错位 —— 用户只会当成 bug 来查。
#   · 前端 `Frontend/app.js`：`RSI_DEFAULT_OVER / RSI_DEFAULT_UNDER`（离线兜底，
#     与下面的 max / min 同值，由测试钉住）；运行值 `RSI_REF_VALUES`（中轴 + 超买 /
#     超卖两条参考线）由 `_applyRsiThresholds()` 按用户配置重算，分段着色阈值
#     直接取它的 max / min（`RSI_SEG_OVER` / `RSI_SEG_UNDER`）；
#   · 本处三个常量是**默认值的权威源**：超买/超卖同样由 max / min 派生
#     （**不写字面量阈值**，防两处各自改数）；用户配置（设置抽屉 → localStorage →
#     随扫描请求传参，见 `scan_one` 的 rsi_over / rsi_under）优先，未配置回退本处。
#   ⚠ max / min 只许作用在**阈值对** `RSI_REF_VALUES[1:]`（即 [中轴, 超买, 超卖] 的
#     后两位）上 —— 与前端 `RSI_SEG_OVER/UNDER = max/min(RSI_REF_VALUES.slice(1))`
#     **逐字同形**。对整个三元组取会把**常量中轴 50** 算进来：日后有人把中轴调过
#     超买（如中轴 90）⇒ 上沿被顶在 90，与前端按真实超买值判的扫描结果分叉。
#     默认 (50, 80, 20) 下两种写法取值相同（80 / 20）⇒ 本次改动**零行为变化**，
#     纯粹是让前后端不再各写一种派生式（防未来的分叉）。
# 由 `Test/test_scan_rsi_mode.py` 的「阈值同源」护栏逐条校验（只看数字、不看注释）。
RSI_REF_VALUES = (50, 80, 20)
RSI_OVERBOUGHT = max(RSI_REF_VALUES[1:])   # 超买上沿：≥ 此值即超买（**含边界**，与副图同口径）
RSI_OVERSOLD = min(RSI_REF_VALUES[1:])     # 超卖下沿：≤ 此值即超卖（**含边界**）


def calculate_rsi(closes, period=RSI_CYCLE):
    """计算 RSI（口径逐字照抄核心 Math/RSI.py，避免两套实现打架）。

    与核心的唯一差别是输入形态：核心 `Math/RSI.py` 是逐根 `add(close)`、内部维护
    `close_arr`；这里一次性喂完整序列，故用局部列表复刻同一套分支 —— 含
    「前 period-1 根用**简单平均**」这个**非标准**播种口径（标准 Wilder 是
    「前 period 根 SMA 做种子」）。首根恒 50.0；down == 0 时按 up 是否 > 0 给 100 / 0。

    改这里的分支必须同步改 `Math/RSI.py`（反之亦然）—— 两者由
    `Test/test_bottom_slots.py` 的「RSI 数值对齐」护栏逐点钉住。
    """
    diff = []
    ups = []
    downs = []
    out = []
    for i, close in enumerate(closes):
        if i == 0:
            out.append(50.0)
            continue
        diff.append(close - closes[i - 1])
        if len(diff) < period:
            up_sum = sum(x for x in diff if x > 0)
            down_sum = sum(-x for x in diff if x < 0)
            ups.append(up_sum / len(diff))
            downs.append(down_sum / len(diff))
        else:
            if diff[-1] > 0:
                upval, downval = diff[-1], 0.0
            else:
                upval, downval = 0.0, -diff[-1]
            ups.append((ups[-1] * (period - 1) + upval) / period)
            downs.append((downs[-1] * (period - 1) + downval) / period)
        if downs[-1] == 0:
            out.append(100.0 if ups[-1] > 0 else 0.0)
        else:
            rs = ups[-1] / downs[-1]
            out.append(100.0 - 100.0 / (1.0 + rs))
    return out


def _nsum_add(total, comp, x):
    """增量复刻 **CPython 3.12+ 的 float `sum()`**（Neumaier 补偿求和）。

    为什么要复刻：`calculate_rsi` 的播种期写的是 `sum(x for x in diff if x > 0)`。
    CPython 3.12 起对 float 的 `sum()` 不再是朴素累加，而是带补偿项的 Neumaier 求和
    —— 朴素 `+=` 与它有 ~1e-15 的相对差，于是"增量 ≡ 全量"只能做到"差不多相等"。
    这里把同一个补偿递推**增量地**走一遍（状态演化与 `sum(同前缀)` 完全一致），
    逐位差即归零。返回值取 `total + comp`，与 `sum()` 的返回口径相同。
    """
    t = total + x
    if abs(total) >= abs(x):
        comp += (total - t) + x
    else:
        comp += (x - t) + total
    return t, comp


class RsiStream:
    """RSI 的 **O(1) 增量**状态机 —— 逐根喂 close，口径与 `calculate_rsi` 逐位一致。

    为什么状态是"小"的（这点和早前的注释判断不同，见 `_apply_rsi_full`）：
    `calculate_rsi` 里那三个 `diff / ups / downs` 列表只是**局部变量**，递推真正
    依赖的只有：
      · 播种期（前 `period` 根）：`up_sum` / `down_sum` —— 正/负 diff 的**累加和**，
        增量时 `+=` 即可，不需要保留每根 diff；
      · Wilder 期：只需**上一根**的 `up` / `down` 均值。
    即语义状态 **4 组 / 6 个数值**（`diff_len`、`up_sum`、`down_sum`、上一根 `up`/`down`；
    另加 `prev_close` 才能算出当根 `d`）—— 与 MACD 增量的 3 个标量（ema12/ema26/dea）
    同量级，**不随 K 线根数 n 增长**，故不需要"逐根全长序列"。

    口径说明：`__slots__` 共 10 个字段，比上面多出来的 4 个不是递推状态 ——
    `period` 是常量、`n` 只用于「状态是否落后于当前序列」的自检、
    `up_c` / `down_c` 是 `_nsum_add` 的补偿项（为逐位复刻 `sum()` 而存在）。

    浮点一致性：播种期按同一顺序累加、Wilder 期用同一条表达式递推 ⇒ 与
    `calculate_rsi` **bit-for-bit 相等**（不是"误差范围内"）。由
    `Test/test_bottom_slots.py` 的「RSI 增量 ≡ 全量」护栏用 `==` 逐点钉住。
    """

    __slots__ = ("period", "n", "prev_close", "diff_len",
                 "up_t", "up_c", "down_t", "down_c", "up", "down")

    def __init__(self, period=RSI_CYCLE):
        self.period = period
        self.n = 0            # 已喂根数
        self.prev_close = None
        self.diff_len = 0     # = len(diff)：已产生的 diff 个数（n - 1）
        # 播种期的两个累加和，用 (total, 补偿项) 增量复刻 CPython 的 sum() —— 见 _nsum_add
        self.up_t = 0.0
        self.up_c = 0.0
        self.down_t = 0.0
        self.down_c = 0.0
        self.up = 0.0         # 上一根的 up 均值（= ups[-1]）
        self.down = 0.0       # 上一根的 down 均值（= downs[-1]）

    def feed(self, close):
        """喂一根 close，返回**该根**的 RSI（与 calculate_rsi 的第 n 项同值）"""
        if self.n == 0:
            self.n = 1
            self.prev_close = close
            return 50.0
        d = close - self.prev_close
        self.prev_close = close
        self.n += 1
        self.diff_len += 1
        if self.diff_len < self.period:
            # 播种期：非标准的「前 period-1 根用简单平均」
            if d > 0:
                self.up_t, self.up_c = _nsum_add(self.up_t, self.up_c, d)
            elif d < 0:
                self.down_t, self.down_c = _nsum_add(self.down_t, self.down_c, -d)
            self.up = (self.up_t + self.up_c) / self.diff_len
            self.down = (self.down_t + self.down_c) / self.diff_len
        else:
            # Wilder 期：只依赖上一根的 up / down
            upval = d if d > 0 else 0.0
            downval = -d if d < 0 else 0.0
            self.up = (self.up * (self.period - 1) + upval) / self.period
            self.down = (self.down * (self.period - 1) + downval) / self.period
        if self.down == 0:
            return 100.0 if self.up > 0 else 0.0
        rs = self.up / self.down
        return 100.0 - 100.0 / (1.0 + rs)

    def copy(self):
        """快照当前状态（tick 路径用它保存「倒数第二根为止」的状态，供末根重算）"""
        o = RsiStream(self.period)
        o.n = self.n
        o.prev_close = self.prev_close
        o.diff_len = self.diff_len
        o.up_t = self.up_t
        o.up_c = self.up_c
        o.down_t = self.down_t
        o.down_c = self.down_c
        o.up = self.up
        o.down = self.down
        return o


def calculate_rsi_stream(closes, period=RSI_CYCLE):
    """`RsiStream` 的批量包装（结果与 `calculate_rsi` 应完全一致，供护栏比对）"""
    s = RsiStream(period)
    return [s.feed(c) for c in closes]


def _inherit_metrics_for_preview_bar(klines_list):
    """让预览K线（列表最后一根）继承前一根已确认K线的指标值，避免跳变。

    预览K线的 OHLC 取自数据源当前形成中的那根K线（见 AppSSE._sync_forming_bar），
    指标则直接继承前一根已确认K线的值：重算全序列反而引入误差，等后续真实 tick
    到来时再由 tick 路径用真实数据重算覆盖。

    继承字段 = SSE 下发给前端的全部指标（dif / dea / macd + rsi）。
    """
    if len(klines_list) < 2:
        return
    prev = klines_list[-2]
    klines_list[-1]['dif'] = prev.get('dif', 0)
    klines_list[-1]['dea'] = prev.get('dea', 0)
    klines_list[-1]['macd'] = prev.get('macd', 0)
    klines_list[-1]['rsi'] = prev.get('rsi', 0)


# ── 周期映射（秒数 → KL_TYPE；取数唯一来源）──
# _FREQ_SEC_TO_KL 已从 Common/CEnum.py 的 FREQ_TABLE 派生视图导入（顶部 import）。
# 新增频率只需改 CEnum.FREQ_TABLE。


def _get_kl_type_by_sec(freq_sec):
    """秒数 → KL_TYPE（唯一来源；AppSSE._build_futures_chan 使用）"""
    return _FREQ_SEC_TO_KL.get(freq_sec, KL_TYPE.K_15S)


def _get_kl_type(freq):
    """根据频率字符串返回对应的 KL_TYPE 枚举值（委托秒数映射，经 FREQ_SEC_MAP 换算）"""
    freq_sec = CTqSdkAPI.FREQ_SEC_MAP.get(freq, 86400) if CTqSdkAPI else 86400
    return _get_kl_type_by_sec(freq_sec)


def _get_freq_label(freq):
    """根据频率字符串返回中文标签（来源 Common/CEnum.py 的 FREQ_TABLE；无标签回退'日线'）"""
    row = FREQ_TABLE.get(freq)
    return row[2] if row and row[2] else "日线"


# ── 缠论配置（统一构造）──
# 取值口径：除下面显式打开的两项外，一律单源于 ChanConfig.CChanConfig 的默认值。
#   显式项 = RSI 指标（`cal_rsi=True` + `rsi_cycle=12`）：核心默认关，此处打开，
#   使 `klu.rsi` 可供笔级背驰 / 买卖点使用
#   （Math/RSI.py → KLine_Unit 逐根挂值 → Bi.Cal_Rsi）。
#   只覆盖"入口工厂"、不改 ChanConfig 的默认值 —— 改默认会波及 Chan.py / main.py
#   等所有裸 `CChanConfig()` 调用方（那是另一件事，需要单独议）。
#   Backtest/Runner.default_chan_config() 必须同传这两项：两边由
#   Backtest/Test/test_bt02_config_contract.py 钉「逐字段相等」。
def _make_chan_config():
    """统一的缠论配置，股票和期货共用。除 RSI 开关外单源于 ChanConfig.CChanConfig 默认值"""
    return CChanConfig({"cal_rsi": True, "rsi_cycle": RSI_CYCLE})


# ── 日期格式（freq → 统一日期格式，与 CChan 输出格式一致）──
# CSV列：股票代码,股票名,年K选点,季K选点,月K选点,周K选点,日K选点,30分选点,15分选点,5分选点,1分选点
# INTRADAY_FREQS / SUBSECOND_FREQS / _get_date_fmt 已于顶部从 Common.func_util
# 导入（周期分类单一事实源），不再在此复制双副本。


# ── 中枢/左肩辅助（纯函数）──
def _bi_overlap_range(bi, zg, zd):
    """判断笔与中枢区间[zd, zg]是否严格重叠，与 chan.py has_overlap 默认语义一致。"""
    return min(zg, bi._high()) > max(zd, bi._low())


def _calc_zs_confirm_edt_from_bis(zs_obj, all_bi_list, date_fmt):
    """
    计算中枢事实确认结束时间。

    zs.end/edt 表示中枢内部最后一笔的结束时间；confirm_edt 表示第一根
    与中枢区间无重叠、且后面已经有 next 的笔的结束时间。这样可以避免
    用尾部无后继的笔过早确认中枢结束；当 next 是虚笔时，也能符合
    trigger_step=True 的实时语义。
    """
    try:
        end_idx = zs_obj.end_bi.idx
        zg, zd = zs_obj.high, zs_obj.low
    except Exception:
        return ""
    for bi in all_bi_list[end_idx + 1:]:
        if _bi_overlap_range(bi, zg, zd):
            continue
        if getattr(bi, "next", None) is None:
            return ""
        return bi.get_end_klu().time.toFmtStr(date_fmt)
    return ""


def _find_left_shoulder_time(kl_list, bi_list, bi_idx, freq):
    """
    找到分型左肩第一根原始K线的时间T。

    用户双击的分型K线是合并K线（分型中间K线），分型由三根合并K线组成：
    左肩 | 中间（分型）| 右肩。左肩合并K线可能由多根原始K线经过包含处理形成，
    需要找到左肩合并K线中最左边（最早）的那根原始K线对应的时间。

    参数:
        kl_list: KLine_List对象
        bi_list: 笔列表
        bi_idx: 前端双击命中的笔索引（该笔的begin_klu就是分型中间K线）
        freq: 周期

    返回:
        str: 格式化的时间字符串，如 "2026-01-09" 或 "2026-01-09 10:00"
        None: 定位失败
    """
    entry_bi = bi_list[bi_idx]
    begin_klu = entry_bi.get_begin_klu()  # 分型中间K线对应的klu

    # 在kl_list.lst中找到包含begin_klu的合并K线索引（分型中间位置）
    mid_idx = None
    for i, klc in enumerate(kl_list.lst):
        if hasattr(klc, 'lst') and klc.lst:
            for klu in klc.lst:
                if klu is begin_klu:
                    mid_idx = i
                    break
        if mid_idx is not None:
            break

    if mid_idx is None or mid_idx <= 0:
        log.warning(f"[警告] 无法定位分型中间K线在kl_list.lst中的位置")
        return None

    # 左肩 = 分型合并K线的前一个合并K线
    left_klc = kl_list.lst[mid_idx - 1]  # type: ignore[union-attr]

    # 取左肩原始K线序列的第一根（最左边）
    if hasattr(left_klc, 'lst') and left_klc.lst:  # type: ignore[union-attr]
        first_klu = left_klc.lst[0]  # type: ignore[union-attr]
    else:
        # 没有包含关系，左肩就是一根原始K线
        first_klu = (left_klc.get_high_peak_klu() or left_klc.get_low_peak_klu())

    if first_klu is None:
        log.warning(f"[警告] 无法获取左肩K线单元")
        return None

    return first_klu.time.toFmtStr(_get_date_fmt(freq))


# ── 证券名称判定（ST/*ST/退市整理）──
# 单一事实源：扫描预过滤（AppScan._quick_prefilter_pass 跳过 ST 股）与
# 搜索框（AppChart.search_stocks 不显示 ST 股）共用同一判定，防两端漂移。
# 语义沿用原名称刷新的落盘过滤口径：*ST / ST 前缀 / 名含「退」。
def is_st_like_name(name):
    """名称是否为 ST/*ST/退市整理股（空名返回 False）。"""
    if not name:
        return False
    return name.startswith("*ST") or name.startswith("ST") or "退" in name


# ── 期货双窗口周期映射（上窗周期 → 下窗周期）──
_FUTURES_DUAL_FREQ_MAP = {
    "30m": "5m",
    "15m": "5m",
    "5m": "1m",
    "1m": "15s",
}
