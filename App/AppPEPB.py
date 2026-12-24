# -*- coding: utf-8 -*-
"""
App/AppPEPB.py —— PE/PB Band 功能域（A 股个股 + 港股个股 + 中证系指数）
=========================================================================
点击页面右上角「PE/PB BAND」按钮后的操作：对**当前页面的标的**取近 10 年
日频估值序列 + 同日收盘价/点位，反算隐含分母，画出 PE-Band / PB-Band。

三类标的、三条取数链，画法与统计完全共用：
  - **A 股个股**（sh/sz/bj 的 6 位股票代码）：估值走 eltdx 7615 F10、价格走
    eltdx 7709 日线；PE(TTM) 与 PB(MRQ) **都有**日频历史。
  - **港股个股**（hk + 4/5 位数字代码，如 hk00700）：走 7615 F10 的港股
    「深度分析·PE/PB band」入口（page2 网关），**一个请求就返回整条序列**
    （日期 / 不复权收盘 / 估值），分子分母同源同日 ⇒ 不另取日线、不按日期
    对齐。PE(TTM) 与 PB(年报) 都有 10Y 日频（口径差异见「港股口径」一节）。
  - **指数**（中证/上证/北证50 族）：估值与点位都走中证指数公司官网
    `perf/index-perf`（同源同日，无需对齐）；**只有 PE（官方滚动市盈率）**，
    无 PB 日频 —— 指数版的 PB 签在面板里置灰、后端也直接拒绝（见 `call_pepb`）。
    深证系（sz 399xxx）无源，按族拒绝（见 `_index_pe_source`）。
  - **通达信行业指数**（sh 881xxx，即扫描来源「板块指数2/3」）：按
    `App/tdxhy_sw_map.json` 的 881→申万行业映射（F1 ≥ `_SW_MIN_F1`=0.70）分成
    两条链（见 `_index_pe_source`）：
      · **已映射的 881**（128 个二级里的 113 个、309 个三级里的 216 个）→ 估值
        走申万宏源指数分析接口（PE / PB **都有**日频；其中约 1/3 有 10 年、
        2/3 只有 2021-12-13 之后约 5 年或 2023-09 之后约 3.3 年 —— 申万 2021 版
        分类的新代码以 2021-12-13 为基日，见 `_fetch_sw_series`），点位仍走
        eltdx 7709 日线（sh881xxx），两源按日期对齐；**PE 与 PB 都能画**。
      · **未映射 / F1 < 0.70 的 881** → PE 走 eltdx 7615 F10 行业估值（page2
        网关 ``CWServ.skef10_hy_hydw_gzsppm``，01 表）、点位走 eltdx 7709 日线
        （sh881xxx），两源按日期对齐。**官方只保留最近约 122 个交易日（约半年）**
        的行业 PE 日频，窗口参数拉不长；PB 只有当日快照（02 表）没有日频历史
        ⇒ 只有 PE，PB 签置灰、后端拒绝。
    其余 88xxxx（880/882/886/99 等）无源，仍按族拒绝。

A 股个股数据源（在线，无本地兜底）：
  - 估值序列：eltdx 7615 F10（TQLEX，HTTP POST），Entry ``HQServ.hq_nlp_gpsj``、
    ReqId ``200124``。**传输**走本模块的 `_KeepAliveValuation`（每线程一条长
    连接，报文与 `F10Client.stock_pepb_percentile` 逐字段一致，理由见该类的
    注释），**解析**仍交回 eltdx 的 `parse_tqlex_response`，模型层不复制一份。
    参数 ``indicator`` 0=PE(TTM) / 1=PB(MRQ)，``window`` 1Y/3Y/5Y/10Y，
    ``period`` 0=日 / 1=周 / 2=月。每行 ``N001`` 交易日(YYYYMMDD)、
    ``N002`` 指标值；``t1`` 给区间统计 TotalNum / Min / Mid。
  - 价格：eltdx 7709 行情通道 `TdxClient.bars.get(period="day", adjust=None)`，
    **不复权**原始收盘价。

港股个股数据源（在线，无本地兜底）：
  - **一个请求拿全**：``CWServ.skef10_hk_sdfx_pepb_band``（page2 网关，与 A 股的
    static 网关不是同一台）+ Params
    ``["01", 5 位代码, 窗口, "PE"|"PB", "D"]``。每行 ``N001`` 日期
    (YYYY-MM-DD)、``N002`` 收盘、``N009`` 估值；``N003`` 是服务端给的隐含分母，
    ``N004``~``N008`` 是它自己算的五档带线（与本模块 `_band_mults` 逐位同解，
    差别只在 PE 只给 4 位小数带来的 1e-4 级四舍五入）。**这五列不参与计算** ——
    面板走自己的分档，港股与 A 股共用同一个口径；它们只用来核对「我们没把
    分档改歪」（实测 00700 / 01109 的 10Y 档位与服务端逐位一致）。
  - 参数是**字符串枚举**，不是数字：``hqzq`` 取 ``D``/``W``/``M``（日/周/月；
    写成 ``0`` / ``"day"`` 不报错，只会静默退化成**只有末行**的响应 —— 实测
    Count=1 且五档全等于收盘价），``sjfw`` 只认 1Y/3Y/5Y/10Y（其余值 -1005）。
    这两个「填错不报错」的坑是本模块接港股时最容易踩的，别改成数字。
  - 10Y 日频实测 2462 行、单次 0.55~1.7s，**不翻页**（`_PAGE_SIZE` /
    `TotalNum` 那套翻页判停只服务 A 股接口）。
  - **字段缺失按「剔除」处理，不静默丢行**：``N002``（收盘）/ ``N009``（估值）为
    null 或空串时折成 NaN 交给 `_join_series` 计进 ``dropped``，图注的「剔除 N 天」
    与实际一致；只有「连日期都解析不出」的行才丢（协议级噪声，无法定位到某一天）。
    依赖的 eltdx 版本较新：缺 ``hk_pepb_band`` / ``mg_hk_base_url`` /
    ``DEFAULT_MG_HK_BASE_URL`` 三处任一，都会收敛成「请升级 eltdx」的 `DataFetchError`。

## 港股口径（与 A 股的两处差异，别照抄）
  - **PB 的分母是「最新年报」每股净资产，不是 MRQ**：港股 F10 的资产负债表本身
    有季报（腾讯 2026-09-30 净资产 1639 亿元、06-30 1496 亿元），但 PB 序列的
    分母从 2026-04 起一直停在年报值（140.5），下一次跳变要等 2027 年 3~4 月
    ⇒ 标签只能写 ``PB(年报)``，套 A 股的 MRQ 会让图注与数据自相矛盾。
  - **收盘与估值同一个响应** ⇒ 不存在 A 股那种「估值日缺收盘」的两源对齐剔除；
    ``dropped`` 的成因是「PE ≤ 0（亏损期）」与「该行缺收盘/缺估值」两类（后者由
    `_wire_float` 折成 NaN 后仍进 `_join_series` 计数，不会静默丢行）。整段亏损时
    服务端把 N004~N008 置 null，本模块只用正 PE 样本分档，与 A 股同解。

指数数据源（在线，无本地兜底）：
  - 一个请求同时给点位与估值：``GET perf/index-perf?indexCode=&startDate=&endDate=``，
    每行 ``tradeDate`` / ``close``（点位）/ ``peg``（**滚动市盈率，不是 PEG**）。
    交叉验证：000300 在 20261204 本接口 ``peg=13.13``，与同日
    ``data-service/indexValuation`` 的 ``peg`` 逐位相同（同表 ``pe`` 静态口径
    13.82 > peg，符合盈利增长方向）。
  - 响应里**没有 PB**，且 ``indexValuation`` 只给当日 8 只快照、任何日期参数都
    无效（``date`` / ``tradeDate`` / ``searchDate`` 四种写法实测全部忽略）⇒
    指数版只有 PE 一条链。
  - 年轻指数会在 startDate 位置插一行**基点占位**（``close=1000``、``peg=null``），
    真实数据从基日才开始；``peg`` 缺失行一律剔除，``start_date`` 自然落到官方
    PE 首日：科创50 = 2020/07/06（基日 2019-12-31）、北证50 = 2022/11/21
    （基日 2022-04-29）、中证2000 = 2023/06/13（点位回溯到 2016）。

## 881 → 申万行业指数（App/tdxhy_sw_map.json）
  - 映射来源：按 2026-12-23 成分快照算 F1 = 2·召回·精确/(召回+精确)；只采用
    F1 ≥ `_SW_MIN_F1`(0.70) 的 329 条（二级 113 / 三级 216）。数据本体在
    `App/tdxhy_sw_map.json`（`_load_sw_map` 读一次缓存）。
  - 接口：`GET https://www.swsresearch.com/institute-sw/api/index_analysis/
    index_analysis_report/?page=&page_size=&index_type=二级行业|三级行业&
    start_date=YYYY-MM-DD&end_date=YYYY-MM-DD&type=DAY&swindexcode=<申万代码>`，
    每行 `bargaindate / swindexcode / swindexname / closeindex / pe / pb`；
    **按单个 `swindexcode` 查询**（全量 all 10 年 23 万行、page_size=5000 每页
    要 24s；单行业一页 0.5~1.5s 就够），`page_size=3000` 单行业 10 年一次取全。
  - **历史长度不是都能 10 年**（实测 329 条映射）：102 条起自 2016-12（10 年）、
    182 条起自 2021-12-13（约 5 年，申万 2021 版新分类基日）、45 条起自
    2023-09（约 3.3 年）。`coverage.truncated` 会如实标；不补数、不拼接旧版。
  - **必须剔掉 `swindexname` 以 `Imp_` 开头的行**：同一代码在旧版分类里是另一个
    行业（如 801951 煤炭开采夹着 2016-2017 的 19 行 `Imp_计算机`）。正常改名
    （851325 鞋帽→鞋帽及其他）不带 `Imp_` 前缀，保留。
  - 口径：申万行业指数官方 PE（整体法 TTM）/ PB（LF，最新报告期净资产），
    标签用 `PE(TTM)` / `PB(LF)`（覆盖 `_finish_payload` 的 `pb_label`）。
  - SSL：www.swsresearch.com 只发站点证书不发中间证书（akshare 对该站点的
    session 也是 `verify=False`），所以 `_sw_http_get` 显式 `verify=False`。

## 数据不足窗口（个股与指数同一口径）
用户请求 10Y / 5Y 只是**上限**，取到什么算什么，**不补、不假装**：
  - 个股：次新股上市不满 10 年（688981 请求 10Y → 1550 点、起点 2020/07/16）；
  - 指数：官方 PE 晚于窗口起点（科创50 只有 2020/07/06 起、中证2000 只有
    2023/06/13 起）。
返回体里 ``coverage`` 如实写「请求几年 / 实际从哪天起 / 实际几年 / 是否被截短」，
前端图注据此写成「请求 10Y 但数据自 X 起，实际 N.NN 年，按全部显示」——
否则用户会以为图上就是满 10 年。

## 估值口径（对应 Wind「财务匹配规则」）
本模块用的是 **PE(TTM) / PB(MRQ)**，都**不是**「盈利预测」档 —— 但两者的分母
不属于同一类口径，不能一句话套两个指标：
  - PE 对应 Wind「财务匹配规则」下拉里的「**TTM**」档：分子是当日实际收盘价，
    分母是**已披露的滚动 12 个月**归母净利润（服务端字段名即 PE(TTM)，与
    `resources.read_stats().stat[..].pe_ttm` 同源同口径）；
  - PB 对应的是**最新报告期净资产（MRQ）**。Wind 那个下拉里并没有「MRQ」选项，
    所以**不要写成「PB = TTM」**：TTM 是流量（滚动 12 个月净利润），MRQ 是时点
    存量（最近一期净资产），两者不是同一件事，混写会让图注自相矛盾。
    同样不含任何 forecast。
  - 实证：接口返回的 ``Val`` 与 `read_stats` 的 ``pe_ttm`` 逐位同口径；同一交易日
    的「价 ÷ PE」得到**恒定**的隐含 EPS（如 600519 末三日均为 65.7243），
    说明分母是报告期实测值、不随股价或分析师预期漂移。
  ⇒ 若要与 Wind 的「盈利预测」档对齐，本模块**做不到**：eltdx 的盈利预测只到
    `F10Client.profit_forecast()`（评级/一致预期统计），没有「按预测 EPS 逐日
    重算的估值历史序列」，拼接会得到一条无法回溯的口径混合曲线。这一格必须
    另找数据源，不在本模块伪装。

## Band 计算口径
纵轴是价格，带线 = 倍数 × 隐含分母：
  1. 隐含分母 ``denom_t = close_t / value_t``（PE 反算 EPS，PB 反算 BPS）。
     因为 value 是「当日实际价 ÷ 当期已披露分母」算出来的，反算回去得到的就是
     **当天那套财报口径下的分母**，与价格同口径、可乘回价格轴。
  2. 倍数档位按 **Wind 的 PE-Band 画法**：``E = 区间最低``、``C = 区间中位数``、
     ``step = (C-E)/2``，五档 ``E / E+step / C / C+step / 2C-E`` 等距。
     顶线因此**不等于历史最高估值**，实际价格线可以冲出上轨（Wind 图里就有
     这种情形），但永远不会跌破下轨（下轨即历史最低估值）—— 这两点正是
     「A = 2C-E」区别于「A = max」的可观测特征。
     不取「极值等距（min~max 五等分，A=max）」的原因：个股估值右偏严重
     （600519 10Y 的中位数只落在 min~max 的 26.1% 处，601127 只有 6.1%），
     A=max 时 47%~81% 的样本挤在底下一档，中间三档几乎没有信息量。
  3. **不做平滑**：个股的隐含分母只在**报告期期末**切换（数据源口径，不是
     披露日；TTM 分母每季换一次，10Y 实测 41 段台阶），带线随之为台阶 ——
     这是真实口径，Wind 图上也一样。此前指数版做过「台阶转 6 周斜坡」，那是
     因为原取数是 13 个年频稀锚点（采样不足），与这里「日频估值 + 真实台阶」
     是两回事，不要混用。
     **指数没有台阶**：官方加权 PE 每日随成分调整与盈利滚动连续微变，所以指数
     版图注不写「台阶/报告期」那句（两版图注由 ``is_index`` 分叉，不是同一句话
     套两种标的）。
  4. PE ≤ 0（亏损期）的交易日**剔除**：负 PE 无法定义价格轴上的带线，留着
     只会把 min 拉到负数、把整条带压扁。剔除点在返回里用 ``dropped`` 计数
     留痕，前端图注说明「亏损期不参与」。指数侧同一位置剔的是「官方当期没给
     PE」的日子（``dropped_reason = 无估值``），计数含义一致、文案分叉。

## 复权口径（关键，别改）
价格必须用**不复权**收盘。``value`` 是「当时实际价 ÷ 当时已披露分母」，
若把价格换成前复权，除权日之前的价格被人为压低、之后不变，而分母不变 ⇒
每个除权点都会凭空多出一级台阶，隐含分母在除权日跳变、带线与价格错位。
指数侧不存在这件事：指数无分红除权，用的是官方**点位**（与官方 PE 同源同日），
天然满足「分子分母同口径」。

## 扫描选股（PE-Band 触底，``pepb_scan_levels``）
「股票扫描 → PE-Band」模式（`App/AppScan.py` 的 ``mode="pepb"``）只回答一个问题：
**最新一条 PE 是否落在五档带线的 D 线（倒数第二低档）之下**。判据与面板逐位同解，
不是另起一套近似：
  - 五档升序为 ``E / D / C / C+step / A``（E = 区间最低、C = 区间中位数），
    ``D = mults[1]``，即用户口径的「倒数第二低」；
  - 同一交易日上 ``D线价格 = mults[1] × (收盘 / PE)``，而 ``收盘 = PE × (收盘 / PE)``
    ⇒ **``收盘 ≤ D线价格`` ⟺ ``PE ≤ mults[1]``**（两边同时除以同一个正数）。
    所以扫描**不需要取价格序列**，判据也不会因为「取不到价 / 价与估值差一天」
    而变形 —— 这正是「白线最新值 ≤ D线最新值」的字面含义。
  - 取数与面板**同一条链**（`_stock_series`）：同一批剔除（无收盘 / PE≤0）、
    同一个分档函数（`_band_mults`）。曾试过「只翻服务端 t1 统计（Min/Mid）省掉
    翻页」—— 实测**不成立**：t1 含缺收盘日的估值，面板剔了它们（601127 缺 25 天、
    000651 缺 7 天），中位数差 0.44% / 0.24%，档位末两位随之不同 ⇒ 会出现
    「图上没到 D 线、扫描却报了」。宁可每票多花约 1 秒，也不让判据漂。
  - 成本：每票 3 次估值翻页 + 1 次日线，实测 1.2~3.0s（与单页面板取数同量级）；
    批量扫描跑在进程池 worker 里，worker 数由 `app_config.scan_pool_workers` 决定
    （自动模式上限 4、总上限 10），全 A 股 ≈ 5000 只 / 10 worker × 2s ≈ 15 分钟 ——
    与「买/卖点」全 A 扫描同量级，不是这个模式特有的慢。页级重试见
    `_VALUATION_RETRIES`：单票最坏 = 2 页成功 + 1 页「2 × 超时」≈ 9s，只在网关
    抖动期发生；网关**整体**不可用时由 `AppScan` 的慢失败熔断挡住，不逐只白等。

**不参评（计入面板的「跳过」，不是「未命中」）**的三类，都在 ``pepb_scan_levels``
里判、都由后端给原因：最新一条 PE ≤ 0（亏损期，最新价与 PE 不可定义）、
序列过旧（``end_date`` 距今超过 ``_SCAN_STALE_DAYS``，停牌/退市票的 PE 会冻在
停牌前，不当「触底」报）、有效天数不足 ``_SCAN_MIN_DAYS``（次新股几个月的
min/median 撑不起通道，样本越少越容易全员命中）。

**港股不参与扫描**：面板拿的是 page2 的单票接口（一票一次请求、无翻页），而
扫描要有全市场候选清单与网关级熔断（`AppScan` 的两道闸门只覆盖 A 股估值链）。
把港股塞进来会让「全 A 股扫描」变成「A 股 + 港股混合批次」，耗时与失败面都
不可控 —— 故 `pepb_scan_levels` 仍按「仅 A 股个股」拒绝，文案见该函数。

## 缓存
模块级进程内 TTL 缓存（``_CACHE``，默认 300s、上限 8 条）：一次取数实测约
1.3~1.9s（A 股 = 估值 3 页 + 日线一次；港股 = 一个请求 0.55~1.7s），而面板会被
「PE/PB 切换」「关掉再开」「切回同一只票」反复触发，不缓存会每次都阻塞一次
网络往返。只存内存、**不落盘**，
键含 (market, code, kind, window)；容量满即淘汰最旧（面板只服务当前一只票，
8 条足够，且防止长期运行后无界增长）。

## 锁
本模块**无锁**。只读在线接口并算统计，不进 CChan 缠论引擎、不写共享状态；
``_CACHE`` 的读写在同一进程的 GIL 下以「整条赋值 / 整条读取」方式进行，
最坏情况是两次并发请求各拉一次数据，不会产生半条缓存。
"""
import json
import math
import socket
import threading
import time
from datetime import date, datetime, timedelta
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit

from App.AppErrors import DataFetchError
from App.AppLog import get_logger

log = get_logger(__name__)


# ═══════════════════════════════════════════════════════════════════════
# 常量
# ═══════════════════════════════════════════════════════════════════════

# 7615 F10 网关超时。eltdx 的 IPv4-first 连接器只是**排序**：IPv4 连不上仍会
# 按序试下一个地址 —— static.tdx.com.cn 同时解析出 1 个 IPv4 与 1 个 IPv6，而
# IPv6 实测恒不可达（7615/7709 都整段超时），网关抖动时单票最坏 = 地址数 ×
# timeout：旧日志「一只票 12.5s」= 2 × 6s、「30.2s」= 2 × 15s 就是这么来的。
#
# v5 起白等段被砍掉：`_f10_base_url_v4()` 在**我们的调用侧**把域名解析成 IPv4
# 字面量、由 `_KeepAliveValuation` 直连（实测 Host 头为 IP 时服务端照常应答、
# 返回与域名形式一致；eltdx 包本体不动），地址数从 2 变 1 —— 最坏耗时 =
# 1 × timeout。v6 起这条 IPv4 字面量同时是长连接的 host（见
# `_KeepAliveValuation`），不会再出现「每请求重新解析一次域名」。
#
# 4s 的依据：IPv4 正常 connect 实测 0.03s，整个单票（3 页估值 + 1 次日线）
# 1.2~2.6s，单次 connect 的 4s 已有 100 倍余量；最快失败也要 4s 才放弃。再往
# 下压（2s）会把运营商偶发的 SYN 重传误判成网关故障（Linux 默认首次 SYN 重传
# 就在 1s、Windows 3s），宁可多等 2s 也不误杀。
_F10_TIMEOUT_SEC = 4.0
_BARS_TIMEOUT_SEC = 8.0

# IPv4 解析结果缓存 TTL：网关换 IP 极少（换的是 DNS 记录），60s 内不重解析；
# DNS 解析失败**不缓存**，下一只票立即重试，不让一次抖动把整轮扫描拖进域名
# 回退路径。两个网关（A 股 static / 港股 page2）各一份缓存，TTL 共用这个值。
_BASE_RESOLVE_TTL = 60.0
_F10_BASE_V4 = {"at": 0.0, "url": None}
_HK_BASE_V4 = {"at": 0.0, "url": None}

# eltdx 仅服务 A 股个股（7709 的 Market 枚举只有 SZ/SH/BJ；港股 F10 另走 hk_*）
_ELTDX_MARKETS = ("sh", "sz", "bj")

# 港股个股：走 page2 网关的「深度分析·PE/PB band」入口，一个请求返回整条日频
# 序列（收盘 + 估值同源同日），既不用翻页，也不用像 A 股那样另取日线做日期对齐。
_HK_MARKETS = ("hk",)
# 窗口 / 指标 / 周期的**线上取值是字符串枚举**，不是数字：``hqzq`` 填 "0" 或
# "day" 不报错，只会静默退化成「只有末行」的响应（Count=1、五档全等于收盘价），
# 面板看着「有数据但五条带线贴在一起」。改这三个常量前先在真网关验一遍
# （实测记录见模块 docstring「港股个股数据源」）。
_HK_TAB = {"pe": "PE", "pb": "PB"}
_HK_PERIOD = "D"                       # D=日频 / W=周 / M=月
# 港股口径标签：PB 的分母是**最新年报**每股净资产（实证见模块 docstring），
# 不套 A 股的 MRQ —— 两处用同一个词，图注会与数据自相矛盾。
_HK_KIND_LABEL = {"pe": "PE(TTM)", "pb": "PB(年报)"}
# 旧版 eltdx 的兜底文案（SSOT）：requirements 只卡 >=3.3.2，而港股这条链要的是
# 三样东西 —— `hk_pepb_band` 方法、`mg_hk_base_url` 构造参数、`DEFAULT_MG_HK_BASE_URL`
# 常量。三处任一缺失都不能让面板裸炸成 500，所以缺口的文案统一引这一句。
_ELTDX_HK_HINT = "请升级 eltdx（pip install -U eltdx）后重试"

# 指数市场白名单：比个股多一个 ds —— ds 段只有指数（中证扩展指数 932xxx 等），
# 但 eltdx 的估值序列不认它，所以它不在上面的个股白名单里。
_INDEX_MARKETS = ("sh", "sz", "bj", "ds")

# 中证指数公司官网「指数行情」接口：同一响应同时给点位与滚动市盈率，
# 不需要像个股那样把两个源按日期对齐。
_INDEX_PERF_URL = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
_INDEX_TIMEOUT_SEC = 15.0
# 字段名是 peg，但语义是**滚动市盈率**（不是 PEG 增速调整）—— 见模块 docstring 的
# 交叉验证；写成常量是为了让「换字段」这件事只有一个落点。
_INDEX_PE_FIELD = "peg"
_INDEX_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"),
    "Referer": "https://www.csindex.com.cn/",
}

# 通达信行业指数（881xxx，板块指数2/3）：F10 行业估值（page2 网关）的「估值水平
# 排名」表。实测 Params ["01", 881代码, "o"]：
#   result_sets[1] = 该行业 PE 日频（T001 代码 / T002 名称 / T003 日期 /
#   T004 市盈率，升序），**固定只有最近 122 个交易日（约半年）**，第三参换窗口
#   取值被服务端忽略、加第四参报 -1005；result_sets[0] 为空。
# PB 只在 02 表的行业行里给当日快照（T007），没有日频历史 ⇒ 881 指数只有 PE。
# 口径：官方行业 PE = 成分股总市值加权滚动市盈率（实测与「Σ总市值 / Σ(总市值/PE)」
# 重建值在 6 天窗口误差 < 0.2%），行业整体亏损时 T004 为负（进剔除账）。
_TDXHY_PREFIX = "881"
_TDXHY_ENTRY = "CWServ.skef10_hy_hydw_gzsppm"
_TDXHY_PE_KIND = "01"

# 881xxx → 申万行业指数（映射表 App/tdxhy_sw_map.json，见模块 docstring）：
#   · 文件一次性加载（`_load_sw_map` 缓存），只认 F1 ≥ `_SW_MIN_F1` 的条目；
#   · 接口按**单个 swindexcode** 查（单行业 10 年 2400+ 行，page_size=3000 一次
#     取全；全量 all 分页 5000 行/页要 20+ 分钟）；
#   · 历史长度受申万 2021 版分类基日（2021-12-13）限制：映射里约 2/3 行业只有
#     约 5 年或 3.3 年 —— `coverage.truncated` 大多为 True，这是数据源事实；
#   · 口径标签：申万行业指数官方 PE(TTM，整体法) / PB(LF，最新报告期)。
_SW_MAP_FILE = "tdxhy_sw_map.json"
_SW_MIN_F1 = 0.70
_SW_ANALYSIS_URL = ("https://www.swsresearch.com/institute-sw/api/"
                    "index_analysis/index_analysis_report/")
_SW_TIMEOUT_SEC = 20.0
_SW_PAGE_SIZE = 3000
_SW_MAX_PAGES = 6
_SW_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"),
}
_SW_KIND_LABEL = {"pe": "PE(TTM)", "pb": "PB(LF)"}
_SW_INDEX_TYPE = {2: "二级行业", 3: "三级行业"}

# 指标 → eltdx indicator 参数；同时也是对外 kind 的白名单
_KIND_TO_INDICATOR = {"pe": "0", "pb": "1"}
_KIND_LABEL = {"pe": "PE(TTM)", "pb": "PB(MRQ)"}

# 窗口：用户定版默认 10Y（接口上限就是 10Y，更早的历史拿不到）
_WINDOW = "10Y"
_WINDOWS = ("1Y", "3Y", "5Y", "10Y")
_WINDOW_YEARS = {"1Y": 1, "3Y": 3, "5Y": 5, "10Y": 10}

# 「数据不足窗口」的容差：请求 10Y 时实测起点比末点早 10 年 ± 1 个交易日，
# 超过 30 天还没到窗口起点，就是数据真短于窗口（次新股 / 指数基点或官方 PE 晚于
# 窗口起点）—— 此时按数据起点起**全部显示**，并在 coverage 里如实标注。
_TRUNC_TOL_DAYS = 30

# 单页 1000 是实测上限（2000 起服务端返回结构异常，eltdx 抛 IndexError）
_PAGE_SIZE = 1000
_MAX_PAGES = 12

# ── 扫描选股（mode="pepb"）专用阈值 ────────────────────────────────────
# 序列过旧 ⇒ 不参评：停牌 / 退市票的最后一条 PE 会冻在停牌前，若照常判「触底」，
# 扫出来的是「已经不能买」的票。20 天与「全A股候选新鲜度闸门」
# （`AppScan.STALE_KLINE_DAYS`）同量级：覆盖春节长假 + 两端周末仍有余量。
_SCAN_STALE_DAYS = 20
# 有效点数下限 ⇒ 不参评：上市几个月的票 min≈median，五档几乎重合，任何票都会
# 「≤ D 线」。250 ≈ 一个交易年，够撑起一条能读的通道（面板本身不设此下限 ——
# 单看一只票时用户自己看得见起点，扫描是批量下结论，必须设门槛）。
_SCAN_MIN_DAYS = 250
# 行业指数（881xxx）的有效点数下限：官方 F10 行业 PE 只保留约 122 个交易日
# （约半年），沿用 250 会让全部 881 永远「历史不足」；60 ≈ 一个季度，低于它
# min/median 撑不起五档通道（与个股 250 同一个理由，只是数据源上限更短）。
_SCAN_INDEX_MIN_DAYS = 60

# 带线条数（价格线之外）：5 档 = 最低 / 下中 / 中位 / 上中 / 顶（五档等距）
_BAND_COUNT = 5

# ── 估值翻页的**页级重试**（2026-12-06）────────────────────────────────
# 症状：网关抖动期「一条建连被丢」的表现是**恰好等满 `_F10_TIMEOUT_SEC`**
# （2026-12-06 实测 59 条失败，耗时全落在 4.01~4.62s 这一档），单票因此整只
# 判死 —— 那一轮 59/71 只丢了；几分钟后同一批代码重跑 10/10 一次成功
# （1.2~1.5s/票），说明丢的是**连接**、数据本身是好的。页请求幂等，补一次
# 几乎必得。
# 为什么按页不按票：3 页里通常是中间/末页挂，重试整票会把已成功的页重拉一遍
# （每页 0.2~0.4s），按页只花「那一页 + 退避」。
# 为什么退避只有 150ms：只需要服务端从瞬时队列里缓过来，不等它「恢复健康」
# （那是熔断层的事，见 `AppScan._SCAN_GATE_SLOW_SEC` 与 `_gate_tripped`）。
_VALUATION_RETRIES = 1
_VALUATION_RETRY_BACKOFF_SEC = 0.15

# 可重试的异常：按**类名**判定，不 import eltdx —— 与 `_TRANSPORT_EXC_NAMES`
# 同一手法（测试环境的旧版 eltdx 没有这些类也要能跑）。`ProtocolError`
# （服务端返回坏 JSON）**不在**其中：再问一次还是坏的，只会把单票耗时翻倍。
_RETRY_EXC_NAMES = frozenset({"TransportError"})

# 进程内缓存
_CACHE_TTL_SEC = 300.0
_CACHE_MAX = 8
_CACHE = {}          # key -> (expire_ts, payload)


def _norm_date(raw) -> str:
    """服务端日期 YYYYMMDD → YYYY-MM-DD（内部统一连字符，对外转斜杠）。"""
    s = str(raw or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    return s[:10].replace("/", "-")


def _ipv4_literal(url, cache):
    """网关 URL → **IPv4 直连**形式（DNS 结果按 `_BASE_RESOLVE_TTL` 缓存）。

    `F10Client` 的 IPv4-first 只是**排序**：IPv4 连不上仍会按序试 IPv6 ——
    本机两边的 DNS 都把 IPv6 排在前面而 IPv6 恒不可达，那段就是 1×timeout 的
    白等，网关抖动时把单票最坏耗时翻倍（A 股 12.5s/8s 的另一半）。这里在
    **调用侧**把域名解析成 IPv4 字面量（实测 Host 头为 IP 时两个网关都照常
    应答），eltdx 包本体不动。

    解析失败（DNS 挂 / 无 A 记录）回退域名形式且**不缓存失败**：一次抖动不该
    把后面所有请求锁进「每票多等 1×timeout」的路径。
    """
    now = time.time()
    cached = cache["url"]
    if cached and (now - cache["at"]) < _BASE_RESOLVE_TTL:
        return cached
    parts = urlsplit(url)
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port,
                                   socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        infos = []
    if infos:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        url = urlunsplit((parts.scheme, "%s:%d" % (infos[0][4][0], port),
                          parts.path or "", "", ""))
        cache.update(at=now, url=url)
    return url


def _f10_base_url_v4():
    """A 股 TQLEX base_url 的 IPv4 直连形式（默认值的 SSOT 仍是 eltdx）。

    解析规则见 `_ipv4_literal`；这里只负责取 eltdx 的默认地址并交给
    `_KeepAliveValuation` 当长连接的 host。
    """
    from eltdx.f10.client import DEFAULT_TQLEX_BASE_URL  # SSOT：默认值只此一处

    return _ipv4_literal(DEFAULT_TQLEX_BASE_URL, _F10_BASE_V4)


def _hk_base_url_v4():
    """港股 F10（page2）base_url 的 IPv4 直连形式（同款理由，见 `_ipv4_literal`）。

    与 A 股网关是两个域名、两份缓存：一个网关换 IP 不该让另一个网关的连接跟着
    重建（`_KeepAliveValuation` 拿 A 股的地址做自己的 pin）。
    """
    from eltdx.f10.client import DEFAULT_MG_HK_BASE_URL  # SSOT：默认值只此一处

    return _ipv4_literal(DEFAULT_MG_HK_BASE_URL, _HK_BASE_V4)


def _is_retryable_transport(exc) -> bool:
    """是否值得**原样重发一次**的传输层失败。

    判定只看类名（``_RETRY_EXC_NAMES``）与 ``OSError``（``TimeoutError`` /
    ``URLError`` 都是它子类）—— 与 `_as_fetch_error` 同一口径，避免「这里重试、
    那里不认」的两套标准。其余异常（参数错、序列为空、坏 JSON）一律不重试。
    """
    return type(exc).__name__ in _RETRY_EXC_NAMES or isinstance(exc, OSError)


# ── 估值网关的**长连接**传输层（v6，2026-12-06）─────────────────────────
# 定量依据：同一分钟、同一网关、10 线程各 1200 次真实请求（page_size=1000、
# IPv4 直连）对照 ——
#   · eltdx 现状（每请求 `build_opener()` 新建）：建连 1199 次，失败 1 次，
#     p = 0.083%，TPS 31.2，中位 0.285s；
#   · 每线程复用一条 `HTTPConnection`：建连 10 次，失败 0，TPS 45.9，中位 0.191s。
# 唯一那次失败耗时 4.05s、落在 connect 阶段，是 SYN 被丢的形状；链路本身健康
# （显式 IPv4 并发 1→16 全 0 失败）。真正的放大器是**乘法**：每票 3 页 ×
# 5000 票 ≈ 15000 次建连，把 0.083% 放大成 12.5 次 ≈ 每轮必有 4~8 只票判死 ——
# 用户日志里「每次扫描都有几条取数失败」就是这道乘法，不是那几只票有问题。
# 建连数降三个数量级后乘法项消失（服务端 keep-alive 实测可用：同一连接串行
# 8 次 8/8 成功），顺带吞吐 +47%。
# 只换传输、不动解析：报文与 `F10Client.stock_pepb_percentile` 逐字段一致，响应
# 仍交回 eltdx 的 `parse_tqlex_response`（模型层不复制；⑥a 有字节级护栏）。
_F10_ENTRY = "HQServ.hq_nlp_gpsj"
_F10_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json",
    "User-Agent": "eltdx/1.0",
}
# 闲置多久就主动弃用连接。服务端空闲回收阈值未知（30s 内实测仍可用），宁可
# 提前换一条也不赌它还没被回收 —— 赌错的代价是下一个请求白失败一次。
_F10_KEEPALIVE_IDLE_SEC = 25.0


def _tqlex_transport_error(message: str):
    """→ eltdx 的 `TransportError`（文案沿用库内写法）。

    特意复用 eltdx 的异常类型而不是自定义：`_as_fetch_error` 与
    `_is_retryable_transport` 都按**类名** ``TransportError`` 识别，换个类名会让
    既有的「收敛成 502 结构化 JSON」和「页级重试」同时失效。
    """
    from eltdx.exceptions import TransportError

    return TransportError(message)


class _KeepAliveValuation:
    """进程内**每线程一条** TQLEX 长连接，替掉「每个请求新建一个 opener」。

    接口与 `F10Client.stock_pepb_percentile` 同名同参，所以 `_fetch_valuation_page`
    的页级重试、`_fetch_valuation_series` 的翻页判停一行都不用改 —— 换掉的只是
    底下「每请求一条新连接」这件事本身。
    """

    def __init__(self):
        self._base_url = None
        self._host = None
        self._port = 80
        self._path = "/TQLEX"
        self._conn = None
        self._at = 0.0
        self._pin(_f10_base_url_v4())

    def _pin(self, url):
        """按 base_url 定下 host/port/path，并弃用旧连接。"""
        parts = urlsplit(url)
        self._host = parts.hostname
        self._port = parts.port or 80
        self._path = "%s?%s" % (parts.path or "/TQLEX",
                                urlencode({"Entry": _F10_ENTRY}))
        self._base_url = url
        self.close()

    def _follow_base_url(self):
        """解析结果变了（`_F10_BASE_V4` 的 60s TTL 到期后换了 IP）⇒ 换连接。

        旧实现每个请求都过一次 `_f10_base_url_v4()`，长驻进程能在 60s 内跟上
        网关 IP 变化；长连接若把 host 固定在「进程级」，就退化成「IP 变了只能
        重启进程」。这一行就是那 60s 时效的落点。
        """
        url = _f10_base_url_v4()
        if url != self._base_url:
            self._pin(url)

    def close(self):
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except OSError:          # pragma: no cover —— 关不掉也只能放弃
                pass

    def _send(self, body):
        """POST 一次 → 原始响应体；**陈旧连接**自动换一条重发。

        `TimeoutError` 故意**不**走这条静默重连：它代表 SYN 被丢（真网关抖动），
        该由页级重试去退避、去记日志。在这里再赌一次只会把单票最坏耗时翻倍，
        还把「重试过」这件事藏起来 —— 用户看到的就只剩一条 8s 的失败。
        """
        retried = False
        while True:
            self._follow_base_url()
            if self._conn is not None and \
                    time.monotonic() - self._at > _F10_KEEPALIVE_IDLE_SEC:
                self.close()
            reused = self._conn is not None
            if not reused:
                self._conn = HTTPConnection(self._host, self._port,
                                            timeout=_F10_TIMEOUT_SEC)
            try:
                self._conn.request("POST", self._path, body=body,
                                   headers=_F10_HEADERS)
                resp = self._conn.getresponse()
                status = resp.status
                data = resp.read()
            except (HTTPException, OSError) as exc:
                self.close()
                # 复用的连接被服务端回收：本机看到的是 EOF/重置，`reused` 就是
                # 「这条连接是上一个请求留下的」这一事实，据此判定可以静默重发。
                if reused and not retried and not isinstance(exc, TimeoutError):
                    retried = True
                    continue
                raise _tqlex_transport_error(
                    "TQLEX request failed for %s: %s" % (_F10_ENTRY, exc)) from exc
            if status >= 400:
                self.close()
                raise _tqlex_transport_error(
                    "TQLEX HTTP error %d for %s" % (status, _F10_ENTRY))
            if resp.will_close:
                self.close()          # 服务端要求关，下个请求重新建连
            else:
                self._at = time.monotonic()
            return data

    def stock_pepb_percentile(self, code, indicator="0", *, window="1Y",
                              period="0", page=1, page_size=300):
        """个股 PE/PB 历史与分位（ReqId 200124），报文与 eltdx 逐字段一致。"""
        from eltdx.exceptions import ProtocolError
        from eltdx.f10 import parse_tqlex_response
        from eltdx.protocol.unit import split_code

        market_id, _, code6 = split_code(code)
        payload = {
            "ReqId": "200124",
            "code": code6,
            "setcode": str(market_id),
            "sjfw": window,
            "sdate": "",
            "edate": "",
            "zb": indicator,
            "hqzq": period,
            "cwppgz": 1,
            "jglx": 0,
            "Page": page if page != 0 else 1,
            "PageSize": str(page_size),
            "modname": "mod_gpsj.dll",
        }
        body = json.dumps([payload], ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8")
        raw = self._send(body)
        try:
            parsed = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProtocolError(
                "TQLEX returned invalid JSON for %s" % _F10_ENTRY) from exc
        if not isinstance(parsed, dict):
            raise ProtocolError(
                "TQLEX returned non-object JSON for %s" % _F10_ENTRY)
        return parse_tqlex_response(_F10_ENTRY, [payload], parsed)


# 每线程一条：进程池 worker 是单线程，天然一条；将来若改成线程池，也不会两个
# 线程同时往同一条 `HTTPConnection` 上写（它不线程安全）。
_TLS = threading.local()


def _valuation_client():
    """当前线程的估值传输层（连接随线程/进程结束由 OS 回收，无需手工疏散）。"""
    client = getattr(_TLS, "valuation", None)
    if client is None:
        client = _TLS.valuation = _KeepAliveValuation()
    return client


def _fetch_valuation_page(client, code6: str, indicator: str, window: str, page: int):
    """取**一页**估值行，页级重试的唯一落点（常量说明见 `_VALUATION_RETRIES`）。

    重试成功后**打一行**日志：正常行（零重试）不刷任何东西，而网关抖动期这一行
    正是「数据其实拿到了、只是第一次被丢」的唯一证据 —— 没有它，用户只会在
    失败明细里看到「取数失败」，误以为整轮都不可用。
    """
    last = None
    for attempt in range(1 + _VALUATION_RETRIES):
        try:
            resp = client.stock_pepb_percentile(
                code6, indicator=indicator, window=window, period="0",
                page=page, page_size=_PAGE_SIZE,
            )
        except Exception as exc:            # noqa: BLE001 —— 只收敛传输层，见上
            if attempt >= _VALUATION_RETRIES or not _is_retryable_transport(exc):
                raise
            last = exc
            time.sleep(_VALUATION_RETRY_BACKOFF_SEC)
            continue
        if attempt:
            log.info("[PE/PB Band] %s 第 %d 页重试 %d 次后取到（首次: %s）",
                     code6, page, attempt, last)
        return resp
    raise last                            # pragma: no cover —— 循环必 return/raise


def _fetch_valuation_series(code6: str, indicator: str, window: str):
    """拉全单只股票的日频估值序列 → [(YYYY-MM-DD, 值), ...]（日期升序）。

    必须**翻页**：`stock_pepb_percentile` 单页最多 1000 行，10Y 日频实测
    2429 行，只取第 1 页会静默截成前 3 年 —— 这是本功能最容易踩的坑
    （服务端不会报错，只会少给）。``t1.TotalNum`` 是权威总数，据此判停。

    ⚠️ code6 必须是 **6 位纯数字**：本接口不接受 ``sh600519`` 这类带市场
    前缀的写法 —— 实测带前缀返回 ``TotalNum=0``（不是报错，是空结果），
    极易被误判成「该票没有估值历史」。市场校验由调用方先做。
    """
    client = _valuation_client()          # 每线程一条长连接，见 `_KeepAliveValuation`
    out = []
    total = None
    for page in range(1, _MAX_PAGES + 1):
        resp = _fetch_valuation_page(client, code6, indicator, window, page)
        tables = list(getattr(resp, "tables", ()) or ())
        rows = list(getattr(tables[0], "rows", ()) or ()) if tables else []
        if total is None and len(tables) > 1:
            stats_rows = list(getattr(tables[1], "rows", ()) or ())
            if stats_rows:
                try:
                    total = int(stats_rows[0].get("TotalNum") or 0)
                except (TypeError, ValueError):
                    total = None
        if not rows:
            break
        out.extend(rows)
        if total is not None and len(out) >= total:
            break

    series = []
    for row in out:
        if not isinstance(row, dict):
            continue
        date_iso = _norm_date(row.get("N001"))
        if len(date_iso) != 10:
            continue
        try:
            value = float(row.get("N002"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        series.append((date_iso, value))
    series.sort(key=lambda item: item[0])
    # 同日重复只留最后一条（分页边界可能重叠）
    dedup = {}
    for date_iso, value in series:
        dedup[date_iso] = value
    series = sorted(dedup.items())

    if total is not None and len(series) < total:
        # 只告警不抛：缺的那几天多半是服务端当日尚未写入（尾日），
        # 抛错会让整张图打不开，而少几天不影响band形态。
        log.warning("[PE/PB Band] %s 序列不完整：服务端 total=%d，实收 %d 行",
                    code6, total, len(series))
    if not series:
        raise DataFetchError(f"估值序列为空（{code6}，{window}）")
    return series


def _fetch_close_map(symbol: str):
    """拉日线收盘 → {YYYY-MM-DD: close}（**不复权**，见模块 docstring）。

    ``adjust`` 显式传 None：eltdx 默认就不复权，但写出来是为了防止日后
    有人「顺手加个 qfq」，那会让带线在每个除权点错位。
    """
    from eltdx import TdxClient

    with TdxClient(timeout=_BARS_TIMEOUT_SEC) as client:
        resp = client.bars.get(symbol, period="day", count=3000,
                               adjust=None, all_pages=True)
    bars = list(getattr(resp, "bars", ()) or ())
    close_map = {}
    for bar in bars:
        t = getattr(bar, "time", None)
        if t is None:
            continue
        date_iso = t.strftime("%Y-%m-%d")
        try:
            close_map[date_iso] = float(bar.close)
        except (TypeError, ValueError):
            continue
    if not close_map:
        raise DataFetchError(f"日线收盘为空（{symbol}）")
    return close_map


# ── 港股取数（7615 F10 / page2）────────────────────────────────────────
def _hk_client():
    """港股 F10 客户端（**每次新建**：一个标的就一次请求，不需要长连接池）。

    与 A 股 `_KeepAliveValuation` 的取舍不同 —— 那边是「5000 票 × 3 页」的乘法
    （建连失败率被放大成「每轮必有几只票判死」），才值得维护每线程一条长连接；
    面板这边一票一次请求、还有 300s 缓存，新建一条连接的代价（~0.03s）远小于
    维护连接状态的复杂度。
    """
    from eltdx.f10.client import F10Client

    return F10Client(timeout=_F10_TIMEOUT_SEC, mg_hk_base_url=_hk_base_url_v4())


def _tdxhy_client():
    """通达信行业 F10 客户端（page2 网关，IPv4 直连；一个标的仅一次请求，每次新建）。

    与 `_hk_client` 同一个网关（``CWServ.skef10_hy_*`` 前缀命中 eltdx 的
    ``_MG_HK_ENTRY_PREFIXES``，走 ``mg_hk_base_url``），但单独成函数：港股链的
    测试会打桩 `_hk_client`，两条链不互相劫持。
    """
    from eltdx.f10.client import F10Client

    return F10Client(timeout=_F10_TIMEOUT_SEC, mg_hk_base_url=_hk_base_url_v4())


def _wire_float(raw) -> float:
    """网关字段 → float；**缺失 / 非数值 / 非有限值统一折成 NaN**，不在这里丢行。

    港股的收盘（N002）与估值（N009）在同一个响应里，但两者都可能是 null 或空串
    （服务端按标的/日期给不全时）。若在这一层 `continue`，这些行既不会进 `raw`、
    也不会进任何剔除计数 —— 图注的「剔除 N 天」就会比实际少，与 A 股链
    （`n_no_close` / `n_non_pos` 两类都计数）的契约不一致。
    NaN 交给 `_join_series` 后会被归到「无价」（收盘 NaN）或「非正值」（估值 NaN）
    那一格，计数与留痕都在同一处产生。
    """
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return float("nan")
    return val if math.isfinite(val) else float("nan")


def _fetch_hk_series(code5: str, kind: str, window: str):
    """港股 F10 **一次取全**日频序列 → [(YYYY-MM-DD, 收盘, 估值), ...]（升序）。

    与 A 股的 `_fetch_valuation_series` 有两处结构性差异，别照搬：
      · **不翻页**：一个请求就返回整条（10Y 实测 2462 行），没有 TotalNum 可对账，
        也没有页边界重叠；
      · **收盘与估值同源同日**：不需要 `_fetch_close_map`，也就不存在两源日期
        对不齐导致的剔除。

    页级重试沿用 `_VALUATION_RETRIES`（丢连接是同一个网关家族的老毛病）。
    服务端 ``ErrorCode != 0``（实测代码不存在 → -1005「数据库执行失败」）在这里
    收敛成领域异常，不留给调用方去猜「空序列 = 没这只票」。

    **字段缺失不在这里丢行**：能解析出日期的行一律返回，``N002`` / ``N009`` 缺失
    折成 NaN 交给 `_join_series` 计数（见 `_wire_float`）—— 「这一天没收盘」和
    「这一天亏损」在图注上是两个数，但都必须出现在剔除账里。
    """
    try:
        client = _hk_client()
    except (ImportError, AttributeError, TypeError) as exc:
        # `_hk_client` 只做「导入 F10Client + 解析网关地址 + 构造」三件事，这里抛的
        # 三类异常都等价于「所装 eltdx 没有港股支持」：旧版缺 `DEFAULT_MG_HK_BASE_URL`
        # 是 ImportError、缺 `mg_hk_base_url` 形参是 TypeError（实测老版本两者都缺）。
        # 不收敛的话面板拿到的是 500 + ImportError 栈，读不出「装个新版就好」。
        raise DataFetchError(
            f"当前 eltdx 版本不支持港股 PE/PB band"
            f"（{type(exc).__name__}: {exc}）：{_ELTDX_HK_HINT}") from exc
    fetch = getattr(client, "hk_pepb_band", None)
    if fetch is None:
        # 旧版 eltdx 没有这个入口（本机实测 3.3.7 有；requirements 只卡 >=3.3.2）。
        # 不接的话用户看到的是 500 + AttributeError，读不出「升级依赖」这件事。
        raise DataFetchError(
            f"当前 eltdx 没有 hk_pepb_band（港股 PE/PB band）接口：{_ELTDX_HK_HINT}")
    resp = None
    last = None
    for attempt in range(1 + _VALUATION_RETRIES):
        try:
            resp = fetch(code5, sjfw=window, tab_value=_HK_TAB[kind],
                         hqzq=_HK_PERIOD)
        except Exception as exc:            # noqa: BLE001 —— 只收敛传输层，见下
            if attempt >= _VALUATION_RETRIES or not _is_retryable_transport(exc):
                raise
            last = exc
            time.sleep(_VALUATION_RETRY_BACKOFF_SEC)
            continue
        if attempt:
            log.info("[PE/PB Band] 港股 %s 重试 %d 次后取到（首次: %s）",
                     code5, attempt, last)
        break
    if resp is None:                        # pragma: no cover —— 循环必 break/raise
        raise last
    if getattr(resp, "error_code", 0):
        raise DataFetchError(
            f"港股估值网关拒绝（{code5}，ErrorCode={resp.error_code}）——"
            f"代码不存在，或该股没有 {window} 的 {_HK_KIND_LABEL[kind]} 历史")
    tables = list(getattr(resp, "result_sets", ()) or ())
    rows = list(getattr(tables[0], "rows", ()) or ()) if tables else []

    parsed = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        date_iso = _norm_date(row.get("N001"))
        if len(date_iso) != 10:
            # 没有日期就画不到横轴上，这不是"这一天缺值"，是协议级噪声 —— 只能丢，
            # 也没法留痕（连它是哪天都不知道）。有日期但没价/没估值的行不在此列。
            continue
        parsed.append((date_iso, _wire_float(row.get("N002")),
                       _wire_float(row.get("N009"))))
    # 服务端按日期**降序**给（首行是最新一天）：统一翻成升序再按日去重，
    # 与 A 股链的 `_fetch_valuation_series` 同一条「升序 + 同日留最后一条」契约。
    dedup = {}
    for date_iso, close, value in parsed:
        dedup[date_iso] = (close, value)
    series = [(d, c, v) for d, (c, v) in sorted(dedup.items())]
    if not series:
        raise DataFetchError(f"港股估值序列为空（{code5}，{window}）")
    return series


def _fetch_tdxhy_pe_series(code6: str, window: str):
    """通达信 881 行业指数 → F10 行业估值 PE 日频 ``[(YYYY-MM-DD, pe), ...]``（升序）。

    一次请求取全（服务端已给 122 行，不翻页）；``02`` 表只有当日快照、没有日频
    历史，故 PB 不走这条链。负值（行业整体亏损）**不在这里丢**：交给 `_join_series`
    计进 ``non_pos``，扫描还要用 ``raw_series[-1]`` 判「最新一条是不是亏损期」。
    传输层异常在这里收敛成 `DataFetchError`（与 `_hk_series` 同一手法）。
    """
    try:
        client = _tdxhy_client()
    except (ImportError, AttributeError, TypeError) as exc:
        raise DataFetchError(
            f"当前 eltdx 版本不支持通达信行业估值（{type(exc).__name__}: {exc}）："
            f"{_ELTDX_HK_HINT}") from exc
    resp = None
    last = None
    for attempt in range(1 + _VALUATION_RETRIES):
        try:
            resp = client.params(_TDXHY_ENTRY, _TDXHY_PE_KIND, code6, "o")
        except Exception as exc:            # noqa: BLE001 —— 只收敛传输层
            if attempt >= _VALUATION_RETRIES or not _is_retryable_transport(exc):
                err = _as_fetch_error(exc, "通达信行业估值网关", _F10_TIMEOUT_SEC,
                                      _VALUATION_RETRIES)
                if err is not None:
                    raise err from exc
                raise
            last = exc
            time.sleep(_VALUATION_RETRY_BACKOFF_SEC)
            continue
        if attempt:
            log.info("[PE/PB Band] 行业 %s 重试 %d 次后取到（首次: %s）",
                     code6, attempt, last)
        break
    if resp is None:                        # pragma: no cover —— 循环必 break/raise
        raise last
    if getattr(resp, "error_code", 0):
        raise DataFetchError(
            f"通达信行业估值网关拒绝（{code6}，ErrorCode={resp.error_code}）——"
            f"该行业没有 PE 日频序列")
    tables = list(getattr(resp, "result_sets", ()) or ())
    rows = list(getattr(tables[1], "rows", ()) or ()) if len(tables) > 1 else []
    parsed = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        date_iso = _norm_date(row.get("T003"))
        if len(date_iso) != 10:
            continue
        try:
            value = float(row.get("T004"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        parsed.append((date_iso, value))
    dedup = {}
    for date_iso, value in parsed:
        dedup[date_iso] = value
    series = sorted(dedup.items())
    if not series:
        raise DataFetchError(
            f"{code6} 没有通达信行业 PE 日频序列（F10 行业估值返回 {len(rows)} 行、"
            f"无可用 T004）")
    return series


def _tdxhy_series(code: str, window: str):
    """通达信 881 行业指数：行业 PE + 7709 指数点位对齐 → 与 `_stock_series` 同形 7 元组。

    面板（`_build_tdxhy_payload`）与扫描（`pepb_scan_levels`）共用这一份对齐：
    ``denom = 点位 / PE`` 即「点位里的每单位盈利」，与中证指数链同构。剔除仍走
    `_join_series` 两格（缺点位 / PE ≤ 0），``drop_info`` 口径与个股链一致。
    """
    symbol = "sh" + code
    try:
        raw_series = _fetch_tdxhy_pe_series(code, window)
    except Exception as exc:  # noqa: BLE001
        err = _as_fetch_error(exc, "通达信行业估值网关", _F10_TIMEOUT_SEC,
                              _VALUATION_RETRIES)
        if err is None:
            raise
        raise err from exc
    try:
        close_map = _fetch_close_map(symbol)
    except Exception as exc:  # noqa: BLE001
        err = _as_fetch_error(exc, "行情网关", _BARS_TIMEOUT_SEC)
        if err is None:
            raise
        raise err from exc

    dates, closes, values, denoms, n_no_close, n_non_pos = _join_series(
        raw_series, close_map)
    drop_info = {"raw": len(raw_series), "no_close": n_no_close,
                 "non_pos": n_non_pos}
    return (dates, closes, values, denoms, n_no_close + n_non_pos,
            raw_series[-1], drop_info)


# ── 881 → 申万行业指数（映射表 App/tdxhy_sw_map.json，见模块 docstring）──
_SW_MAP_CACHE = None


def _load_sw_map():
    """读 `App/tdxhy_sw_map.json` → {881代码: 映射条目}（只留 f1 ≥ `_SW_MIN_F1`）。

    文件缺失 / 损坏 / 结构不对 → 返回空表并打 WARNING（全部 881 退回通达信
    F10 半年链），不抛：映射表是数据文件、不是权威源，缺了不该让整个 PE/PB
    Band 打不开。加载结果缓存（文件随代码发布，运行期不变）。
    """
    global _SW_MAP_CACHE
    if _SW_MAP_CACHE is not None:
        return _SW_MAP_CACHE
    # 用 Path.read_text 而非 open()：本模块有「不碰文件系统」护栏（test_no_persistence
    # 扫 `open(`），映射表是随包发布的只读数据文件，不是缓存落盘。
    path = Path(__file__).with_name(_SW_MAP_FILE)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("[PE/PB Band] 881→申万映射表读取失败（%s）：%s —— "
                    "881 全部退回通达信 F10 链", path, exc)
        _SW_MAP_CACHE = {}
        return _SW_MAP_CACHE
    mapping = {}
    for key, level in (("L2", 2), ("L3", 3)):
        table = raw.get(key) if isinstance(raw, dict) else None
        if not isinstance(table, dict):
            continue
        for code, item in table.items():
            if not isinstance(item, dict):
                continue
            sw_code = str(item.get("sw_code") or "").strip()
            if not sw_code:
                continue
            try:
                f1 = float(item.get("f1"))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(f1) or f1 < _SW_MIN_F1:
                continue
            mapping[str(code)] = {
                "level": level,
                "name": str(item.get("name") or ""),
                "sw_code": sw_code,
                "sw_name": str(item.get("sw_name") or ""),
                "f1": f1,
            }
    _SW_MAP_CACHE = mapping
    log.info("[PE/PB Band] 881→申万映射表加载 %d 条（F1 ≥ %.2f）",
             len(mapping), _SW_MIN_F1)
    return _SW_MAP_CACHE


def _sw_index_info(market: str, code: str):
    """881xxx 在映射表里 → 映射条目；未映射 / 非 881 → None。"""
    if not _is_tdxhy_index(market, code):
        return None
    return _load_sw_map().get(code)


def _sw_http_get(params):
    """调申万指数分析接口并返回 JSON（单独成函数：便于单测打桩，不联网）。

    `verify=False`：www.swsresearch.com 只发站点证书、不发中间证书（akshare 对
    该站的 session 同样关校验）；`InsecureRequestWarning` 只在该请求内屏蔽，
    不全局关 urllib3 告警。
    """
    import warnings

    import requests

    with warnings.catch_warnings():
        try:
            from urllib3.exceptions import InsecureRequestWarning
            warnings.simplefilter("ignore", InsecureRequestWarning)
        except Exception:  # pragma: no cover —— urllib3 一定在（requests 依赖）
            pass
        resp = requests.get(_SW_ANALYSIS_URL, params=params, headers=_SW_HEADERS,
                            timeout=_SW_TIMEOUT_SEC, verify=False)
    if resp.status_code != 200:
        raise DataFetchError(
            f"申万行业指数接口返回 HTTP {resp.status_code}"
            f"（swindexcode={params.get('swindexcode')}）")
    try:
        payload = resp.json()
    except ValueError as exc:
        raise DataFetchError(f"申万行业指数接口返回非 JSON：{exc}") from exc
    return payload


def _sw_window_bounds(window: str):
    """窗口 → (start, end) 的 date（与 `_fetch_index_series` 同一算法）。"""
    years = _WINDOW_YEARS[window]
    today = date.today()
    try:
        start = today.replace(year=today.year - years)
    except ValueError:          # 2/29 —— 目标年没有这一天，退到 2/28
        start = today.replace(year=today.year - years, day=28)
    return start, today


def _fetch_sw_series(sw_code: str, level: int, window: str):
    """申万行业指数 → ``[(YYYY-MM-DD, pe, pb), ...]``（升序）。

    - 按**单个 swindexcode** 查（`index_type=二级行业|三级行业`，`type=DAY`），
      `page_size=3000` 下 10 年一次取全（最多 2650 行）；
    - 剔除 ``swindexname`` 以 ``Imp_`` 开头的行：同代码旧版分类里是另一个行业
      （801951 在 2016-2017 有 19 行 ``Imp_计算机``）；正常改名不带前缀，保留；
    - ``pe`` / ``pb`` 缺失折成 NaN 交给 `_join_series` 计进 ``dropped``，
      不在这里丢行（与港股 `_wire_float` 同一契约）。
    """
    start, today = _sw_window_bounds(window)
    index_type = _SW_INDEX_TYPE.get(level) or "二级行业"
    params = {
        "page": "1",
        "page_size": str(_SW_PAGE_SIZE),
        "index_type": index_type,
        "start_date": start.isoformat(),
        "end_date": today.isoformat(),
        "type": "DAY",
        "swindexcode": sw_code,
    }
    rows = []
    for page in range(1, _SW_MAX_PAGES + 1):
        params["page"] = str(page)
        payload = _sw_http_get(params)
        if not isinstance(payload, dict) or str(payload.get("code")) != "200":
            msg = payload.get("message") if isinstance(payload, dict) else payload
            raise DataFetchError(
                f"申万行业指数接口拒绝（swindexcode={sw_code}）：{msg}")
        data = payload.get("data") or {}
        batch = data.get("results") or []
        rows.extend(batch)
        try:
            total = int(data.get("count") or 0)
        except (TypeError, ValueError):
            total = 0
        if not batch or len(rows) >= total:
            break
    parsed = []
    n_legacy = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("swindexname") or "").startswith("Imp_"):
            n_legacy += 1
            continue
        date_iso = _norm_date(row.get("bargaindate"))
        if len(date_iso) != 10:
            continue
        parsed.append((date_iso, _wire_float(row.get("pe")), _wire_float(row.get("pb"))))
    if n_legacy:
        log.info("[PE/PB Band] 申万 %s 剔除旧版同代码异行业行 %d 条（Imp_ 前缀）",
                 sw_code, n_legacy)
    dedup = {}
    for date_iso, pe, pb in parsed:
        dedup[date_iso] = (pe, pb)
    series = [(d, pe, pb) for d, (pe, pb) in sorted(dedup.items())]
    if not series:
        raise DataFetchError(f"申万行业指数 {sw_code} 在 {window} 窗口内没有估值序列")
    return series


def _sw_series(code: str, kind: str, window: str):
    """881 → 申万行业指数：申万官方 PE/PB + 7709 指数点位对齐 → 与 `_stock_series`
    同形 7 元组（面板 `_build_sw_payload` 与扫描 `pepb_scan_levels` 共用）。

    两源按交易日对齐（申万估值 + 通达信 881 点位），剔除走 `_join_series` 两格
    （缺点位 / 估值缺失或 ≤ 0）；``raw_tail`` 保留最后一条原始值，供扫描判
    「最新一条是不是亏损期」（申万行业 PE 亏损时为负或缺失）。
    """
    info = _sw_index_info("sh", code)
    if info is None:
        raise DataFetchError(f"{code} 没有 881→申万行业映射，不能走申万估值链")
    try:
        raw = _fetch_sw_series(info["sw_code"], info["level"], window)
    except Exception as exc:  # noqa: BLE001 —— 传输层异常收敛为领域异常
        err = _as_fetch_error(exc, "申万行业指数接口", _SW_TIMEOUT_SEC)
        if err is None:
            raise
        raise err from exc
    try:
        close_map = _fetch_close_map("sh" + code)
    except Exception as exc:  # noqa: BLE001
        err = _as_fetch_error(exc, "行情网关", _BARS_TIMEOUT_SEC)
        if err is None:
            raise
        raise err from exc
    raw_series = [(d, pe if kind == "pe" else pb) for d, pe, pb in raw]
    dates, closes, values, denoms, n_no_close, n_non_pos = _join_series(
        raw_series, close_map)
    drop_info = {"raw": len(raw_series), "no_close": n_no_close,
                 "non_pos": n_non_pos}
    return (dates, closes, values, denoms, n_no_close + n_non_pos,
            raw_series[-1], drop_info)


def _is_tdxhy_index(market: str, code: str) -> bool:
    """是否通达信研究行业指数（sh 881xxx，即「板块指数2/3」的取数范围）。

    族级判定，只看市场+代码段：881xxx 是通达信研究行业（一/二/三级），F10 行业
    估值有官方 PE 日频；同段的 880/882/886/99xxxx 不是研究行业，仍按无源拒绝。
    """
    return (market == "sh" and len(code) == 6 and code.isdigit()
            and code.startswith(_TDXHY_PREFIX))


def _index_pe_source(market: str, code: str):
    """A 股指数 → 官方 PE 日频可不可得（**族级判定，先于取数**）。

    返回 ``(source, reason)``：可得时 ``("csindex", None)`` / ``("tdxhy", None)``
    / ``("sw", None)``，否则 ``(None, 原因)``。
    用族级判定而不是「发一次请求看 data 是否为空」的原因：深证系与 880/882/886
    等板块族本来就**没有**公开接口，先发请求会把「这一族没有源」误报成「取数
    失败」，还会让拒绝路径依赖网络（离线 / 单测直接挂），错误文案也说不到点子上。

    - 可得：``sh 000xxx``（上证综指/上证50/上证180/科创50，以及沪深300/中证500/
      中证1000/中证全指等在中证代码段里的指数）、``ds 9xxxxx``（中证扩展指数，
      如 932000 中证2000 在软件里是 ds932000）、``bj 899xxx``（北证50）。
    - 可得（``sh 881xxx`` 通达信研究行业指数，两条链）：
      · 在 `App/tdxhy_sw_map.json` 映射表里（F1 ≥ `_SW_MIN_F1`）→ ``"sw"``：
        申万行业指数官方 PE/PB 日频（PE、PB 都有；历史最长 10 年，部分行业
        受申万 2021 版分类基日限制只有约 5 年或 3.3 年，见 `_fetch_sw_series`）；
      · 未映射 / F1 < 0.70 → ``"tdxhy"``：通达信 F10 行业 PE（**只有 PE，约半年**）。
    - 不可得：``sz 399xxx``（深证成指/创业板指/国证2000/国证A指）—— 实测
      ``perf/index-perf`` 对 399001/399006/399303/399317 一律返回 ``data:[]``，
      国证官网指数页无估值 tab；``sh 88xxxx`` 中除 881xxx 外的板块指数（880/882/
      886 等）与 ``sh 99xxxx`` 同样无源。
    """
    if market == "sh":
        if code.startswith("000"):
            return "csindex", None
        if _is_tdxhy_index(market, code):
            # 881 分两条链：映射到申万行业指数的走申万估值（PE/PB，最长 10 年），
            # 未映射 / F1 < 0.70 的走通达信 F10 行业 PE（仅约半年）。
            return ("sw", None) if _sw_index_info(market, code) else ("tdxhy", None)
        return None, (
            f"{code} 是通达信板块指数（非 881xxx 研究行业指数），没有公开的 PE 日频序列："
            "通达信 F10 行业估值只覆盖 881xxx 行业指数，中证指数公司只对 sh 000xxx 段提供")
    if market in ("ds", "bj"):
        return "csindex", None
    if market == "sz":
        return None, (
            f"{code} 属于深证系/国证系（sz 399xxx），官方无 PE 日频序列：中证指数"
            "公司接口返回空、国证官网指数页不提供估值历史")
    return None, f"{market.upper()} 指数没有可用的 PE 日频序列"


def _index_http_get(params):
    """调中证 index-perf 并返回 JSON（单独成函数：便于单测打桩，不联网）。"""
    import requests

    resp = requests.get(_INDEX_PERF_URL, params=params, headers=_INDEX_HEADERS,
                        timeout=_INDEX_TIMEOUT_SEC)
    if resp.status_code != 200:
        raise DataFetchError(
            f"中证指数行情接口返回 HTTP {resp.status_code}（indexCode={params.get('indexCode')}）")
    try:
        return resp.json()
    except ValueError as exc:
        raise DataFetchError(f"中证指数行情接口返回非 JSON：{exc}") from exc


def _fetch_index_series(market: str, code: str, window: str):
    """拉指数的官方 PE + 点位日频序列 → ([(YYYY-MM-DD, close, pe), ...], dropped)。

    - 同源同日：``close``（点位）与 ``peg``（滚动市盈率）来自**同一个响应**，
      不存在「估值与价格差一天」的对齐问题（个股的 F10 + 7709 是两源才要对齐）。
    - ``peg`` 缺失 / ≤ 0 的行剔除并计数（``dropped``）：既包括年轻指数的基点
      占位行（``close=1000``、``peg=null``），也包括官方 PE 尚未覆盖的历史段。
    - 只请求窗口区间（末点 = 今天，起点 = 今天 - N 年）；数据不足 N 年时接口
      自然少给，**不补数**，由 ``_coverage`` 如实标注。
    """
    years = _WINDOW_YEARS[window]
    today = date.today()
    try:
        start = today.replace(year=today.year - years)
    except ValueError:          # 2/29 —— 目标年没有这一天，退到 2/28
        start = today.replace(year=today.year - years, day=28)

    payload = _index_http_get({
        "indexCode": code,
        "startDate": start.strftime("%Y%m%d"),
        "endDate": today.strftime("%Y%m%d"),
    })
    if not isinstance(payload, dict):
        raise DataFetchError(f"中证指数行情接口返回结构异常（{code}）")
    rows = payload.get("data") or []

    parsed, dropped = [], 0
    for row in rows:
        if not isinstance(row, dict):
            dropped += 1
            continue
        date_iso = _norm_date(row.get("tradeDate"))
        if len(date_iso) != 10:
            dropped += 1
            continue
        try:
            close = float(row.get("close"))
            pe = float(row.get(_INDEX_PE_FIELD))
        except (TypeError, ValueError):
            # peg 为 null（未披露 / 基点占位行）走这里
            dropped += 1
            continue
        if not (math.isfinite(close) and close > 0
                and math.isfinite(pe) and pe > 0):
            dropped += 1
            continue
        parsed.append((date_iso, close, pe))

    # 同日重复只留最后一条（分页/重复行防护，与个股侧同一策略）
    dedup = {}
    for date_iso, close, pe in sorted(parsed):
        dedup[date_iso] = (close, pe)
    series = [(d, c, p) for d, (c, p) in sorted(dedup.items())]

    if not series:
        raise DataFetchError(
            f"{code} 在 {window} 窗口内没有官方 PE 日频序列（中证接口返回 "
            f"{len(rows)} 行、全部无可用的 {_INDEX_PE_FIELD}）")
    if dropped:
        log.warning("[PE/PB Band] 指数 %s 剔除 %d 行（无 peg / 基点占位 / 非法值）",
                    code, dropped)
    return series, dropped


def _coverage(dates, window: str):
    """请求窗口 vs 实际覆盖（用户口径：数据不足窗口按全部显示，但要说清）。"""
    years = _WINDOW_YEARS.get(window, 0)
    end = datetime.strptime(dates[-1], "%Y-%m-%d").date()
    actual_start = datetime.strptime(dates[0], "%Y-%m-%d").date()
    try:
        req_start = end.replace(year=end.year - years)
    except ValueError:
        req_start = end.replace(year=end.year - years, day=28)
    return {
        "requested": window,
        "requested_years": years,
        "requested_start": req_start.strftime("%Y/%m/%d"),
        "actual_start": dates[0].replace("-", "/"),
        "actual_years": round((end - actual_start).days / 365.25, 2),
        "truncated": actual_start > req_start + timedelta(days=_TRUNC_TOL_DAYS),
    }


def _band_mults(values):
    """窗口估值序列 → 5 档倍数（Wind PE-Band 口径：E=区间最低、C=区间中位数、五档等距）。

    ``E = min(values)``、``C = median(values)``、``step = (C-E)/2``，
    五档为 ``E / E+step / C / C+step / 2C-E``。
    顶线 ``2C-E`` 不等于历史最高估值 —— 这是 Wind 图「价格线可以冲出上轨、
    但不会跌破下轨」的成因，也是与「min~max 五等分」唯一的实质差别。

    中线取**中位数**而非均值：个股估值右偏（长尾），均值被少数极值拉高会让
    中线偏高；中位数才是「一半时间比它便宜」的分界，与图注的水位口径一致。

    **面板（`_finish_payload`）与扫描（`pepb_scan_levels`）共用这一个函数**：
    扫描的「D 线」就是这里的 ``mults[1]`` —— 两处各写一份五等分必然漂移。
    """
    if not values:
        raise DataFetchError("估值序列为空，无法分档")
    value_min = min(values)
    value_max = max(values)
    if not (math.isfinite(value_min) and math.isfinite(value_max)):
        raise DataFetchError("估值区间非法")
    if value_max <= value_min:
        # 常数序列（极端：全程同一估值）：五档合并为一档，避免除零
        return [round(value_min, 4)] * _BAND_COUNT
    ordered = sorted(values)
    n = len(ordered)
    center = ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2.0
    step = (center - value_min) / 2.0
    return [round(value_min + i * step, 4) for i in range(_BAND_COUNT)]


def _finish_payload(market: str, code: str, kind: str, window: str,
                    dates, closes, values, denoms, dropped: int,
                    is_index: bool, source: str, dropped_reason: str,
                    empty_error: str, indicator=None, pb_label=None,
                    pb_available=None):
    """三条取数链的公共收口：分档 + 统计 + 对外字段。

    个股（A 股 / 港股）与指数只在「怎么拿到 dates/closes/values」上不同，画在
    图上之后完全一样（同一个 ``_band_mults``、同一套 stats），所以收口必须只有
    一处 —— 分成三份实现的话，日后改口径必然改漏一边。

    ``indicator`` / ``pb_label`` 是**口径标签的覆盖口**：A 股用 PE(TTM)/PB(MRQ)，
    港股 PB 的分母是年报净资产 ⇒ 该链传 PB(年报)（实证见模块 docstring）；
    881→申万链传 PE(TTM)/PB(LF)。不传时落回 `_KIND_LABEL`，即 A 股口径。

    ``pb_available`` 默认 ``not is_index``（中证/通达信 F10 指数无 PB 日频）；
    881→申万链有官方 PB 日频 ⇒ 显式传 True，前端据此点亮 PB 签。
    """
    if not dates:
        raise DataFetchError(empty_error)

    value_min = min(values)
    value_max = max(values)
    mults = _band_mults(values)

    ordered = sorted(values)
    n = len(ordered)
    median = ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2.0
    current_value = values[-1]
    span = value_max - value_min

    return {
        "symbol": market + code,
        "market": market,
        "code": code,
        "kind": kind,
        "indicator": indicator or _KIND_LABEL[kind],
        # PB 签的口径标签（与当前 kind 无关）：前端切到 PB 时用它改写切换签，
        # 免得「港股看 PB 却写着 MRQ」—— 分母到底是什么，只有后端知道。
        "pb_label": pb_label or _KIND_LABEL["pb"],
        "window": window,
        "frequency": "daily",
        # 标的类型 + 取数链 + 指数有没有 PB：前端图注按 is_index 分叉（价格=官方
        # 点位 vs 不复权收盘、指数无台阶说明），PB 签按 pb_available 置灰。
        "is_index": bool(is_index),
        "source": source,
        "pb_available": (not is_index) if pb_available is None else bool(pb_available),
        # 请求窗口 vs 实际覆盖：数据不足窗口时「按全部显示」，但必须如实标注
        "coverage": _coverage(dates, window),
        # 全站 K 线日期契约是斜杠格式，横轴直接对齐
        "dates": [d.replace("-", "/") for d in dates],
        "close": closes,
        "value": values,
        # 隐含分母（PE→EPS(TTM)，PB→BPS(MRQ)）；带线 = mults × denom
        "denom": denoms,
        "mults": mults,
        "stats": {
            "current_value": round(current_value, 4),
            "current_close": closes[-1],
            "current_denom": denoms[-1],
            "min": round(value_min, 4),
            "max": round(value_max, 4),
            "median": round(median, 4),
            "mean": round(math.fsum(values) / n, 4),
            # 当前估值在历史区间的水位（0%=最便宜，100%=最贵）
            "pct": round((current_value - value_min) / span * 100.0, 2) if span > 0 else None,
            "days": n,
            "start_date": dates[0].replace("-", "/"),
            "end_date": dates[-1].replace("-", "/"),
            "dropped": dropped,
            # 红色剔除提示的措辞也由后端给：个股是「亏损/无价」，指数是「无估值」
            # （指数不会亏损，缺的是官方当期没给 PE 的日子）—— 前端不拼业务词。
            "dropped_reason": dropped_reason,
        },
    }


# 按异常**类名**识别 eltdx 传输层异常：不 import eltdx（测试环境装的旧版没有
# 这些类也能跑），命中才收敛，其余异常原样穿透 —— 真 bug 不能盖成「网关问题」。
_TRANSPORT_EXC_NAMES = frozenset({"TransportError", "ProtocolError"})


def _as_fetch_error(exc, source, timeout=None, retries=None):
    """eltdx 传输层异常 → ``DataFetchError``（502 结构化 JSON，不打 traceback）。

    之前 ``TransportError`` 直接穿透到 FrontAPI 的兜底 500：控制台糊一屏
    traceback、前端只看到「服务器内部错误」。收敛成领域异常后，统一异常
    处理器（``@app.exception_handler(AppError)``）给前端结构化 detail，扫描
    侧的「取数失败」日志也随之变成一行可读原因；``__cause__`` 保留原始异常
    供 debug。``TimeoutError``/``URLError`` 都是 ``OSError`` 子类，一并命中。
    非传输层异常返回 None，由调用方 bare ``raise`` 原样放行。

    ``timeout`` 默认 F10 的 4s，**行情链路必须传 `_BARS_TIMEOUT_SEC`**：文案里
    的「单地址超时 Ns」是读者判断「该不该重扫」的依据，8s 的日线链路写成 4s
    会让人以为它比实际更快失败（2026-12-06 修正）。
    ``retries`` = 该链路已经在**页级**重试过几次；None 表示这条链路不重试，
    文案里就不提重试 —— 旧文案写死的「稍后重试」是句空话（没有任何重试代码），
    2026-12-06 按实删除。
    """
    if type(exc).__name__ in _TRANSPORT_EXC_NAMES or isinstance(exc, OSError):
        timeout = _F10_TIMEOUT_SEC if timeout is None else timeout
        tail = "" if retries is None else "，页级重试 %d 次后仍失败" % retries
        return DataFetchError(
            "%s连接超时/不可达（TQLEX，单地址超时 %gs%s）—— %s: %s"
            % (source, timeout, tail, type(exc).__name__, exc))
    return None


def _stock_series(code: str, symbol: str, kind: str, window: str):
    """个股：估值序列 + 日线对齐 + 反算隐含分母 → (dates, closes, values, denoms,
    dropped, raw_tail, drop_info)。

    **面板（`_build_payload`）与扫描（`pepb_scan_levels`）共用这一份对齐口径**：
    哪些日子被剔除（无收盘 / 估值非正）、按哪一天的价、分母怎么反算，只有这里
    一处实现 —— 分成两份的话，日后改口径必然改漏一边，而扫描一旦与面板分叉，
    用户点开图就会看到「图上没到 D 线、扫描却报了」。

    ``raw_tail`` = 未过滤序列的最后一条 ``(YYYY-MM-DD, 原始估值)``：扫描要用它
    判「最新一条是不是亏损期」（PE ≤ 0）—— 过滤后的 ``values[-1]`` 给出的是
    **上一个正值日**，拿它判「当前是否亏损」会得到几年前的答案。

    ``drop_info`` = ``{"raw": 原始条数, "no_close": 无收盘剔除, "non_pos":
    非正值剔除}``：**两种剔除必须分开计数**。合计数（``dropped``）看不出原因，
    而扫描的年限标签正卡在这里 —— 一只 2020 年上市的新股只剩 1.7 年 PE 样本，
    原因几乎全是「上市后连年亏损、PE 为负」，不是「数据缺失」。混在一起说
    「剔除 1138 条」等于没解释，用户只会问「凭什么只有 1.7 年」。
    """
    try:
        raw_series = _fetch_valuation_series(code, _KIND_TO_INDICATOR[kind], window)
    except Exception as exc:  # noqa: BLE001 —— 传输层异常收敛为领域异常（见下）
        err = _as_fetch_error(exc, "估值网关", _F10_TIMEOUT_SEC, _VALUATION_RETRIES)
        if err is None:
            raise
        raise err from exc
    try:
        close_map = _fetch_close_map(symbol)
    except Exception as exc:  # noqa: BLE001
        err = _as_fetch_error(exc, "行情网关", _BARS_TIMEOUT_SEC)
        if err is None:
            raise
        raise err from exc

    dates, closes, values, denoms, n_no_close, n_non_pos = _join_series(
        raw_series, close_map)
    drop_info = {"raw": len(raw_series), "no_close": n_no_close,
                 "non_pos": n_non_pos}
    return (dates, closes, values, denoms, n_no_close + n_non_pos,
            raw_series[-1], drop_info)


def _join_series(raw_series, close_map):
    """估值序列 × 收盘映射 → 四条平行数组 + 两类剔除计数（**三条链共用**）。

    A 股（估值 7615 + 日线 7709，两个源）与港股（同一响应自带收盘，``close_map``
    由响应自己建）只是**收盘从哪来**不同；剔除判据、四舍五入位数、计数方式必须
    只有一份 —— 否则同一只票在面板与扫描里会给出不同的隐含分母，而扫描的
    「≤ D 线」判据正是建立在分母之上的。
    """
    dates, closes, values, denoms = [], [], [], []
    n_no_close = 0
    n_non_pos = 0
    for date_iso, value in raw_series:
        close = close_map.get(date_iso)
        if close is None or not math.isfinite(close) or close <= 0:
            n_no_close += 1
            continue
        # 估值 ≤ 0：亏损期 PE 无意义（PB 极少为负，同样剔除）
        if not math.isfinite(value) or value <= 0:
            n_non_pos += 1
            continue
        dates.append(date_iso)
        closes.append(round(close, 2))
        values.append(round(value, 4))
        denoms.append(round(close / value, 6))
    return dates, closes, values, denoms, n_no_close, n_non_pos


def _hk_series(code5: str, kind: str, window: str):
    """港股：一次取数 → 与 `_stock_series` **同形的 7 元组**（面板与统计共用）。

    收盘就在同一条响应里，所以 ``close_map`` 由自己建。剔除仍走共用的
    `_join_series` 两格，另在 ``drop_info`` 里单独记 ``missing``（估值字段缺失的
    行数）：这些行与「亏损期」在 `_join_series` 里同归 ``non_pos``，但对外文案
    必须分得清「亏」和「没数据」—— ``non_pos == raw`` 只有在 ``missing == 0``
    时才能解释成「整段亏损」。

    传输层异常在这一层收敛成 `DataFetchError`（与 `_stock_series` 同一手法）：
    网关超时不该穿透成 500，前端也就能把「不可达」与「没有这只票」分开显示。
    """
    try:
        raw = _fetch_hk_series(code5, kind, window)
    except Exception as exc:  # noqa: BLE001 —— 传输层异常收敛为领域异常（见下）
        err = _as_fetch_error(exc, "港股估值网关", _F10_TIMEOUT_SEC,
                              _VALUATION_RETRIES)
        if err is None:
            raise
        raise err from exc
    close_map = {d: c for d, c, _v in raw}
    missing = sum(1 for _d, _c, v in raw if not math.isfinite(v))
    dates, closes, values, denoms, n_no_close, n_non_pos = _join_series(
        [(d, v) for d, _c, v in raw], close_map)
    drop_info = {"raw": len(raw), "no_close": n_no_close, "non_pos": n_non_pos,
                 "missing": missing}
    return (dates, closes, values, denoms, n_no_close + n_non_pos,
            (raw[-1][0], raw[-1][2]), drop_info)


def _build_payload(market: str, code: str, kind: str, window: str):
    """个股：F10 估值序列 + 7709 日线按日期对齐 + 反算隐含分母 + 算统计。"""
    symbol = market + code
    label = _KIND_LABEL[kind]

    dates, closes, values, denoms, dropped, _raw, _drop = _stock_series(
        code, symbol, kind, window)
    return _finish_payload(
        market, code, kind, window, dates, closes, values, denoms, dropped,
        is_index=False, source="eltdx", dropped_reason="亏损/无价",
        empty_error=(f"{symbol} 在 {window} 窗口内没有可用的 {label} 序列"
                     f"（剔除 {dropped} 个无价/非正值交易日）"))


def _build_hk_payload(market: str, code: str, kind: str, window: str):
    """港股：F10 一次取数（收盘 + 估值同源同日）+ 反算隐含分母 + 算统计。

    与 `_build_payload` 的差别只在取数（以及 PB 的口径标签，见模块 docstring
    「港股口径」）；分档、统计、对外字段全部走同一个 `_finish_payload`。
    """
    label = _HK_KIND_LABEL[kind]
    dates, closes, values, denoms, dropped, _raw, drop = _hk_series(
        code, kind, window)
    empty_error = (f"{market}{code} 在 {window} 窗口内没有可用的 {label} 序列"
                   f"（剔除 {dropped} 个无价/非正值交易日）")
    # 剔除措辞：只有「估值 ≤ 0 且一行不缺」才叫亏损期；一旦有缺收盘 / 缺估值的行，
    # 就退回与 A 股同一个词「亏损/无价」—— 天数仍是准确的合计，别把它说成全是亏损。
    dropped_reason = "亏损期"
    if drop["missing"] or drop["no_close"]:
        dropped_reason = "亏损/无价"
    if not dates and drop["raw"]:
        if drop["missing"]:
            # 估值字段缺失（N009 null / 空串）：与亏损期同归 non_pos，但**不能说成亏损**
            # —— 服务端也可能只是这一段没给估值。文案要能区分"亏"与"没数据"。
            empty_error = (f"{market}{code} 在 {window} 窗口内的 {drop['raw']} 个交易日"
                           f"全部没有可用估值（{label} 缺失或 ≤ 0），画不出估值带")
        elif drop["non_pos"] == drop["raw"]:
            # 整段亏损（港股里很常见：康方生物 09926 的 10Y 全是负 PE）：报「没有
            # 序列」会让人以为代码错了或接口坏了，真正原因是这条链**定义不出**带线。
            empty_error = (f"{market}{code} 在 {window} 窗口内的 {drop['raw']} 个交易日"
                           f"全部处于亏损期（{label} ≤ 0），画不出估值带")
    return _finish_payload(
        market, code, kind, window, dates, closes, values, denoms, dropped,
        is_index=False, source="tdxhk", dropped_reason=dropped_reason,
        empty_error=empty_error,
        indicator=label, pb_label=_HK_KIND_LABEL["pb"])


def _build_index_payload(market: str, code: str, kind: str, window: str):
    """指数：官方 PE + 点位（同源同日）+ 反算隐含分母 + 算统计。

    ``denom = 点位 / 滚动市盈率`` 的含义是「点位里的每单位盈利」，与个股的
    ``close / PE`` = EPS 同构，所以带线 ``mult × denom`` 落在同一根价格轴上。
    """
    series, dropped = _fetch_index_series(market, code, window)
    dates = [d for d, _c, _p in series]
    closes = [round(c, 2) for _d, c, _p in series]
    values = [round(p, 4) for _d, _c, p in series]
    denoms = [round(c / p, 6) for _d, c, p in series]

    return _finish_payload(
        market, code, kind, window, dates, closes, values, denoms, dropped,
        is_index=True, source="csindex", dropped_reason="无估值",
        empty_error=(f"{code} 在 {window} 窗口内没有官方 PE 日频序列"
                     f"（剔除 {dropped} 行无估值数据）"))


def _build_tdxhy_payload(market: str, code: str, kind: str, window: str):
    """通达信 881 行业指数：F10 行业 PE + 7709 指数点位对齐 + 反算隐含分母 + 算统计。

    与中证指数的差别只在取数（两源按日对齐，不是同源同日）与数据长度：F10 行业
    PE 官方只保留近约 122 个交易日，请求任何窗口都只有这半年，``coverage`` 会照实
    标 ``truncated=True``；PB 无日频历史，调用前已被 `call_pepb` 拒绝。
    """
    dates, closes, values, denoms, dropped, _raw, drop_info = _tdxhy_series(
        code, window)
    empty_error = (f"{code} 在 {window} 窗口内没有可用的通达信行业 PE 序列"
                   f"（剔除 {dropped} 天无点位/非正值 PE）")
    return _finish_payload(
        market, code, kind, window, dates, closes, values, denoms, dropped,
        is_index=True, source="tdxhy", dropped_reason="亏损/无估值",
        empty_error=empty_error)


def _build_sw_payload(market: str, code: str, kind: str, window: str):
    """881 → 申万行业指数：申万官方 PE/PB + 7709 指数点位对齐 + 反算隐含分母。

    与通达信 F10 链（`_build_tdxhy_payload`）的差别：估值是申万官方 PE(TTM) /
    PB(LF)，**两种 kind 都能画**（`pb_available=True`）；历史长度视申万 2021 版
    分类基日而定（部分行业 10 年、多数约 5 年 / 3.3 年，`coverage` 如实标注，
    ``truncated=True`` 时前端写「请求 10Y，但数据自 X 起…按全部显示」）。
    """
    info = _sw_index_info(market, code) or {}
    dates, closes, values, denoms, dropped, _raw, _drop = _sw_series(
        code, kind, window)
    label = _SW_KIND_LABEL[kind]
    empty_error = (f"{code}（{info.get('sw_name') or info.get('name') or '申万行业'}）"
                   f"在 {window} 窗口内没有可用的 {label} 序列"
                   f"（剔除 {dropped} 天无点位/非正值估值）")
    return _finish_payload(
        market, code, kind, window, dates, closes, values, denoms, dropped,
        is_index=True, source="sw", dropped_reason="亏损/无估值",
        empty_error=empty_error,
        indicator=label, pb_label=_SW_KIND_LABEL["pb"], pb_available=True)


def _cache_get(key):
    hit = _CACHE.get(key)
    if not hit:
        return None
    expire_ts, payload = hit
    if expire_ts < time.time():
        _CACHE.pop(key, None)
        return None
    return payload


def _cache_put(key, payload):
    now = time.time()
    _CACHE[key] = (now + _CACHE_TTL_SEC, payload)
    if len(_CACHE) > _CACHE_MAX:
        # 淘汰最旧（按过期时刻）：面板只服务当前一只票，无需精细 LRU
        for stale_key in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:len(_CACHE) - _CACHE_MAX]:
            _CACHE.pop(stale_key, None)


def clear_cache():
    """清空进程内估值序列缓存（**仅测试 / 手动排障用**，无生产调用点）。

    曾由 `FrontAPI` 的 `nocache=1` 分支经 AppOrch 转发调用，2026-12-06 随该
    参数一并删除：前端 `_pepbCache` 还有一层 300s 会话缓存，清了后端也看不到
    新值。正常路径靠 `_CACHE_TTL_SEC`（300s）自动过期即可。
    """
    _CACHE.clear()


def call_pepb(market: str, code: str, kind: str = "pe", window: str = _WINDOW):
    """PE/PB Band 数据（同步入口，REST 路由经 run_in_threadpool 调用）。

    - market/code 来自页面标的（``meta.market`` / ``meta.symbol``）。是不是指数由
      `App.AppUtils.is_index`（页面级 SSOT）判定，这里**按判定结果走五条链**：
      A 股个股 → eltdx（PE 与 PB 都有日频）；港股个股 → F10 港股 band 入口
      （PE 与 PB 都有 10Y 日频）；指数 → 中证官网（只有 PE）；881xxx 且映射到
      申万行业指数（F1 ≥ 0.70）→ 申万行业估值 + 7709 点位（PE、PB 都有，最长
      10 年，部分行业约 5 年 / 3.3 年，见 `_build_sw_payload`）；其余 881xxx →
      F10 行业估值 + 7709 点位（**只有 PE，约半年**，见 `_build_tdxhy_payload`）。
    - 三道拒绝都在**取数之前**，所以都零网络开销、离线也报得准：
      ① 市场不在白名单（A 股个股沪深京 + 港股个股；指数只认 A 股指数）；
      ② 族群本身无源（sz 399xxx / sh 88xxxx 中非 881xxx / 99xxxx，见
      `_index_pe_source`）；
      ③ kind='pb' 撞上没有 PB 日频的指数（中证系 / 未映射的 881；映射到申万的
      881 例外，PB 走申万官方 PB(LF)）。
    - kind: 'pe' / 'pb'
    - window: 1Y / 3Y / 5Y / 10Y（默认 10Y，接口上限）。数据不足窗口时按数据起点起
      **全部显示**，`coverage.truncated` 标注截短，前端图注照实写。
    - 返回见 `_finish_payload`；取数失败抛 DataFetchError
    """
    from App.AppUtils import is_index

    market = (market or "").lower().strip()
    code = (code or "").strip()
    kind = (kind or "pe").lower().strip()
    window = (window or _WINDOW).upper().strip()

    if kind not in _KIND_TO_INDICATOR:
        raise DataFetchError(f"未知指标类型: {kind}（仅支持 pe / pb）")
    if window not in _WINDOWS:
        raise DataFetchError(f"未知窗口: {window}（仅支持 {'/'.join(_WINDOWS)}）")

    is_idx = bool(is_index(market, code))
    # 市场先于代码长度判：港股是 4/5 位代码、指数名还是字母，先判长度会得到
    # 「代码格式非法」这种与真实原因（市场不支持）不符的报错。
    # 三类白名单互不相同：ds 段只有指数（中证扩展指数）；hk 只放个股（港股指数
    # 没有日频估值源）；A 股个股段不能收 ds。
    if is_idx:
        if market not in _INDEX_MARKETS:
            raise DataFetchError(
                f"暂不支持 {market.upper() or '未知'} 指数（仅 A 股指数：上证/中证/"
                f"北证50 族；港股指数没有日频估值源）")
        if len(code) != 6 or not code.isdigit():
            raise DataFetchError(f"代码格式非法: {code}（需要 6 位数字）")
    elif market in _HK_MARKETS:
        if not code.isdigit() or len(code) > 5:
            raise DataFetchError(
                f"代码格式非法: {code}（港股需要 4~5 位数字，如 00700）")
        # 历史上 9926 / 00700 两种写法都在用：统一补到 5 位，缓存键与服务端
        # 参数才不会因为「同一只票两种写法」各存一份。
        code = code.zfill(5)
    else:
        if market not in _ELTDX_MARKETS:
            raise DataFetchError(
                f"暂不支持 {market.upper() or '未知'} 市场"
                f"（仅 A 股个股：沪深京 + 港股个股）")
        if len(code) != 6 or not code.isdigit():
            raise DataFetchError(f"代码格式非法: {code}（需要 6 位数字）")

    source = None
    if is_idx:
        source, why = _index_pe_source(market, code)
        if source is None:
            raise DataFetchError(why)
        if kind == "pb" and source != "sw":
            raise DataFetchError(
                "指数不支持 PB-Band：中证指数公司与通达信 F10 行业估值都只给 PE 日频"
                "（PB 仅当日快照），画不出历史通道；只有映射到申万行业指数的 881 "
                "有申万官方 PB 日频")

    key = (market, code, kind, window)
    cached = _cache_get(key)
    if cached is not None:
        log.debug("[PE/PB Band] 缓存命中 %s", key)
        return cached

    t0 = time.time()
    if is_idx:
        builder = {"sw": _build_sw_payload,
                   "tdxhy": _build_tdxhy_payload}.get(source, _build_index_payload)
    elif market in _HK_MARKETS:
        builder = _build_hk_payload
    else:
        builder = _build_payload
    payload = builder(market, code, kind, window)
    _cache_put(key, payload)
    log.info("[PE/PB Band] %s%s [%s] %s %s：%d 点（%s ~ %s），剔除 %d，耗时 %.2fs",
             market, code, payload["source"], payload["indicator"], window,
             payload["stats"]["days"], payload["stats"]["start_date"],
             payload["stats"]["end_date"], payload["stats"]["dropped"],
             time.time() - t0)
    return payload


# ═══════════════════════════════════════════════════════════════════════
# 扫描选股（mode="pepb"）：最新 PE 是否落在 D 线（倒数第二低档）之下
# ═══════════════════════════════════════════════════════════════════════

def pepb_scan_levels(market: str, code: str, window: str = _WINDOW):
    """扫描判定（个股）：最新 PE 是否 ≤ D 线（五档里**倒数第二低**）。

    判据与面板 `call_pepb` 逐位同解（推导见模块 docstring）：同一交易日上
    ``D线价格 = mults[1] × 收盘/PE``，于是 ``收盘 ≤ D线价格 ⟺ PE ≤ mults[1]``。
    判据因此落在 PE 轴上，与「白线最新值 ≤ D线最新值」完全等价。

    取数走 `_stock_series` —— **与面板同一份对齐口径**（同一批剔除、同一批
    分母）。这里曾试过「只翻服务端 t1 统计（Min/Mid）省掉翻页」，实测不成立：
    t1 的统计含**缺收盘日**的估值，而面板把那些日子剔了（601127 缺 25 天、
    000651 缺 7 天，中位数差 0.44% / 0.24%，档位末两位也随之不同）⇒ 会有
    「图上没到 D 线、扫描却报了」的边角。宁可每票多花 1 秒，也不让判据漂。

    返回（**不抛**业务性不参评，只抛取数/参数错误）::

        {"ok": True, "eligible": True, "hit": bool,
         "current_pe": 13.13, "d_pe": 14.69, "e_pe": 10.1, "c_pe": 13.16,
         "mults": [E, D, C, C+step, A], "pe_min":…, "pe_median":…,
         "pct_below_d": 10.6,        # >0 = 低于 D 线多少个百分点
         "pct_to_e": 23.28,         # E 线比当前 PE 低多少 %（= 到 E 线还剩多少跌幅）
         "days": 2428, "end_date": "2026/12/04", "start_date": "2016/12/06",
         "years": 9.95, "window": "10Y", "dropped": 0,
         "raw_days": 2428,           # 原始估值条数（未剔除）
         "neg_days": 0}              # 亏损期条数（PE ≤ 0，不进五档）

        ``years`` 是 **「正 PE 样本」的跨度，不是上市年限**：亏损期 PE 为负，
        不进五档（会拉穿 min、五档全塌），所以连亏多年的新股只有很短的正 PE
        样本 —— 寒武纪 2020-07 上市，原始 1548 条里 1138 条为负，正 PE 只剩
        410 条 / 1.68 年。前端标签必须写「正 PE」前缀并带 tooltip 给原始条数，
        否则用户会拿上市年限来质疑这个数字（已经真实发生过一次）。

        命中行的「跌幅标签」用 ``pct_to_e`` = ``(当前PE − E) / 当前PE × 100``：
        分母是**当前 PE**（与「股价还要跌多少 %」逐位相同），不是 D 线、也不是 E；
        E = ``mults[0]`` 是五档里最低那条，所以它量的是**抄底后到 E 线还剩多少
        下跌空间**（用户 2026-12-06 口径）。例：PE 23.02 / E 17.6616 ⇒ 23.28%。

        **「跌破 E 线」不存在**：``current_pe`` 是这条序列自己的末值、``E`` 是它
        的最小值，所以 ``pct_to_e`` 恒 ≥ 0（浮点取整边界之外不会为负）—— 能到
        的最极端就是 ``== 0``，即当日 PE 就是窗口最低（新低 / 恰好压在 E 线上）。
        这个唯一的边界由 ``at_e`` 显式给出（布尔）。前端**不再**用
        ``pct_to_e <= 0`` 去猜：那会把「相等」读成「跌破」，国货航 sz001391 就
        这么被误标成「已破E」—— 实测其当前 PE 20.2889 正是 1.93 年样本的最低值。

        ``pct_below_d`` = ``(D − 当前PE) / D``，量的是「已在 D 线下方多少（以 D
        为分母）」，与 ``pct_to_e`` 的分母不同、**不可并列读**；只作统计返回
        （测试用它对账分母口径），不上屏、也不进扫描日志（日志只打 D / PE / 距E）。

        不参评时 ``{"ok": True, "eligible": False, "hit": False, "reason": "…"}``
        —— 用 ``ok`` 区分「算过」与「没算成」，用 ``eligible`` 区分「能不能判」。

        四类不参评：亏损期 / 数据过旧 / 历史不足，以及**非个股**（指数 / 基金 /
        债券，见 `AppUtils.is_stock`）。非个股额外带 ``"non_stock": True``，让
        调用方把它和前三类区分开 —— 它不是「这只票判不了」，而是「这只标的
        本来就不该扫进来」，日志文案也不同（不写「取数失败」，以免读成数据故障）。

        **通达信 881 行业指数例外**：它也是「指数」（`is_stock` 为假），但扫描来源
        「板块指数2/3」就是它 —— 不按非个股拒绝。映射到申万行业指数（F1 ≥ 0.70）
        的 881 走 `_sw_series`（与面板 `_build_sw_payload` 同一条链、同一个
        `_band_mults`；官方 PE 最长 10 年、部分约 5 年 / 3.3 年），有效点数下限
        按个股的 `_SCAN_MIN_DAYS`（250）；其余 881 走 `_tdxhy_series`（与面板
        `_build_tdxhy_payload` 同一条链；官方 F10 行业 PE 只保留约 122 个交易日，
        下限用 `_SCAN_INDEX_MIN_DAYS`=60）。其余指数 / 基金 / 债券（如 sh880008、
        ETF、可转债）仍按非个股跳过。
    """
    from App.AppUtils import is_stock

    market = (market or "").lower().strip()
    code = (code or "").strip()
    window = (window or _WINDOW).upper().strip()

    if window not in _WINDOWS:
        raise DataFetchError(f"未知窗口: {window}（仅支持 {'/'.join(_WINDOWS)}）")
    if market not in _ELTDX_MARKETS:
        # 港股面板可用（见 `_build_hk_payload`），但**不进批量扫描**：扫描要有
        # 全市场候选清单 + 网关级熔断，而 page2 这条链是「一票一次请求」且没有
        # 对应的熔断账本（`AppScan` 的两道闸门只认 A 股估值链）。文案必须点明
        # 「扫描的范围」，否则用户会以为港股也坏了。
        raise DataFetchError(
            f"暂不支持 {market.upper() or '未知'} 个股的 PE-Band 扫描"
            f"（扫描只覆盖 A 股个股：沪深京；港股可在面板查看，不参与批量扫描）")
    if len(code) != 6 or not code.isdigit():
        raise DataFetchError(f"代码格式非法: {code}（需要 6 位数字）")
    is_tdxhy = _is_tdxhy_index(market, code)
    if not is_stock(market, code) and not is_tdxhy:
        # 指数 / ETF / 可转债混进扫描来源时**不参评**，而不是报错：它们没有
        # 「每股盈利」口径，走取数只会拿到「估值序列为空」—— 日志读起来像数据
        # 故障。调用方据 ``non_stock`` 打一行「非个股」并计入跳过（不算异常）。
        # 881 行业指数例外（来源「板块指数2/3」就是它），走下面的 `_tdxhy_series`。
        return {"ok": True, "eligible": False, "hit": False, "non_stock": True,
                "reason": "非个股（指数 / 基金 / 债券）"}

    symbol = market + code
    if is_tdxhy:
        if _sw_index_info(market, code):
            # 映射到申万行业指数的 881：官方 PE 最长 10 年（部分 5 年 / 3.3 年），
            # 门槛用 `_SCAN_MIN_DAYS`（与个股同一条：250 个交易日）。
            dates, _closes, values, _denoms, dropped, (raw_date, raw_pe), drop_info = \
                _sw_series(code, "pe", window)
            min_days = _SCAN_MIN_DAYS
        else:
            dates, _closes, values, _denoms, dropped, (raw_date, raw_pe), drop_info = \
                _tdxhy_series(code, window)
            min_days = _SCAN_INDEX_MIN_DAYS
    else:
        dates, _closes, values, _denoms, dropped, (raw_date, raw_pe), drop_info = \
            _stock_series(code, symbol, "pe", window)
        min_days = _SCAN_MIN_DAYS

    # ① 亏损期：看**原始序列最后一条**（不是过滤后的 values[-1] —— 那是上一个
    #    正值日，可能已是几年前）。PE ≤ 0 时「最新股价 ≤ D 线」无从定义。
    if raw_pe <= 0:
        return {"ok": True, "eligible": False, "hit": False,
                "reason": f"亏损期（最新 PE {raw_pe:g} ≤ 0）",
                "end_date": raw_date.replace("-", "/")}

    if not dates:
        raise DataFetchError(
            f"{symbol} 在 {window} 窗口内没有可用的 PE 序列"
            f"（剔除 {dropped} 个无价/非正值交易日）")

    end_date = datetime.strptime(dates[-1], "%Y-%m-%d").date()
    # ② 数据过旧：停牌 / 退市票的最后一条 PE 冻在停牌前，照常判会把「已不能买」
    #    的票报成触底。门槛见 `_SCAN_STALE_DAYS`。
    if (date.today() - end_date).days > _SCAN_STALE_DAYS:
        return {"ok": True, "eligible": False, "hit": False,
                "reason": f"数据过旧（最后一条 {end_date:%Y/%m/%d}）",
                "end_date": end_date.strftime("%Y/%m/%d")}

    # ③ 历史不足：min≈median 时五档几乎重合，任何票都会「≤ D 线」。见
    #    `_SCAN_MIN_DAYS`（个股与映射到申万行业指数的 881 用 250；未映射的 881
    #    用 `_SCAN_INDEX_MIN_DAYS`=60，因为官方 F10 行业 PE 只保留约 122 个交易日；
    #    面板不设此门槛 —— 单看一只时用户自己看得见起点）。
    if len(values) < min_days:
        return {"ok": True, "eligible": False, "hit": False,
                "reason": f"历史不足（{len(values)} 个交易日 < {min_days}）",
                "end_date": end_date.strftime("%Y/%m/%d")}

    mults = _band_mults(values)          # 与面板同一个分档函数
    d_pe = mults[1]
    current_pe = values[-1]
    return {
        "ok": True,
        "eligible": True,
        "hit": current_pe <= d_pe,
        # 唯一的「压线」边界：当前 PE 就是窗口最低（今日即新低，与 E 线重合）。
        # E = 序列最小值 ⇒ 严格「跌破」不可达，前端据这个布尔区分「已到E」与
        # 「↓x.x%」，不用 pct_to_e <= 0 去猜（见本函数 docstring）。
        "at_e": current_pe <= mults[0],
        "current_pe": round(current_pe, 2),
        "d_pe": d_pe,
        "e_pe": mults[0],
        "c_pe": mults[2],
        "mults": mults,
        "pe_min": round(min(values), 4),
        "pe_median": mults[2],
        # 低于 D 线多少个百分点（正数 = 已在 D 线下方，0 = 恰好压线）：**只作统计
        # 返回** —— 分母是 D，与 pct_to_e 的 PE 分母不同，并列读必然「对不上」
        # （2026-12-06 601136 的日志 距D=28.25% / 距E=5.32% 即此）。故不上屏、不进日志。
        "pct_below_d": round((d_pe - current_pe) / d_pe * 100.0, 2),
        # 「E 线比当前 PE 还低多少个百分点」= 从现价跌到 E 线（五档最低）还剩多少空间。
        # 分母必须是**当前 PE**：同一交易日价格 = PE × 隐含分母，(PE−E)/PE 与
        # (现价−E线价格)/现价 逐位相等，用户读到的就是「还能跌多少 %」。
        # 用未 round 的 values[-1] 算，避免与展示用的两位小数二次取整产生漂移。
        "pct_to_e": round((current_pe - mults[0]) / current_pe * 100.0, 2),
        "days": len(values),
        "dropped": dropped,
        "raw_days": drop_info["raw"],
        # 亏损期交易日数（PE ≤ 0，不进五档）：年限标签「短」的**主因**，
        #   前端 tooltip 用它把「1.7 年」讲清楚（不是数据缺失，是前几年亏损）。
        "neg_days": drop_info["non_pos"],
        "start_date": dates[0].replace("-", "/"),
        "end_date": end_date.strftime("%Y/%m/%d"),
        # 实际年限按真实日期算（与面板 coverage.actual_years 同法），不按条数折算。
        # **口径：这是「正 PE 样本」的跨度，不是上市年限** —— 亏损期的 PE 为负，
        #   不进五档（会拉穿 min、五档全塌），所以 2020 年上市、连亏到 2025 的票
        #   只有 1.7 年样本（寒武纪实测：原始 1548 条里 1138 条为负）。标签文案
        #   必须带「正 PE」前缀，否则读者会当成上市年限去质疑。
        "years": round((end_date - datetime.strptime(dates[0], "%Y-%m-%d").date()).days
                       / 365.25, 2),
        "window": window,
    }


