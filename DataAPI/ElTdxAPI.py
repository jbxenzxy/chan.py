"""
eltdx 数据源适配器（通达信网络行情客户端封装）。

定位：本模块封装 eltdx 客户端这一个通达信网络数据源，对外暴露 eltdx 的
五类取数能力（均**仅覆盖 A 股**）：
  1. 除权除息（XDXR）——7709 协议 0x000f 事件表，供 TdxAPI 前复权流水线消费；
  2. PE-TTM（滚动市盈率）——7615 F10/TQLEX HTTP 网关 valuation 估值表
     （ReqId=200191），**按代码单只查询**（类似股东增减持；不再走 0x06B9
     全市场统计文件）；
  3. 流通市值——0x0010 财务批量（流通股本）× 0x054c 快照（最新价）；
  4. 股东增减持计划——7615 F10/TQLEX HTTP 网关（按代码查询）；
  5. 板块文件下载 / 刷新——0x06B9 通用文件读取；
  6. 指数成分股——7615 F10/TQLEX HTTP 网关 index_members（Entry=
     CWServ.skef10_zs_cfgsj_cfgjcsj），按指数分页拉全。
  7. 限售解禁时间表——7615 F10/TQLEX HTTP 网关 capital_structure 的
     restricted 分区（Entry=CWServ.tdxf10_gg_gbjg，section xslt），
     按代码查询「某一日解禁多少股 / 占总股本几成」，供 K 线页解禁徽标使用。
PE 单位：倍；流通市值单位：亿元。「按市场 / 标的类型选源」是业务编排规则，
收口在 App 层（App/AppEngine.py 的 _fetch_pe_ttm_live），不在 DataAPI 层。

职责：为使用方提供统一、标准化的 eltdx 取数入口。App 层不直接依赖本模块的
统计取数；本模块是 TdxAPI 前复权流水线与 App 层 PE-TTM 取数共同依赖的
下游数据源。

依赖方向：TdxAPI / App 层 → 本模块（单向）。本模块不反向 import
二者，避免 import 环。

数据源：
  - eltdx（7709 协议）——唯一数据源。
  - 单一数据源是刻意设计：失败即显著报错（见 get_xdxr_data 的 log.error），
    不做静默降级。

**港股不支持**：eltdx 无 hk 通道（codes.all("hk") 抛 ValueError、0x054c
快照对 hk 不可用），故本模块三个入口一律只服务 sh / sz / bj。港股 PE-TTM
仍由 DataAPI/TxAPI.py 提供。
"""
import inspect
import threading
import logging
import time
import warnings

import pandas as pd
from datetime import datetime

log = logging.getLogger(__name__)

_xdxr_lock = threading.Lock()

# xdxr 独立缓存：key=(market, code)，同一股票跨周期不重复拉取
_xdxr_cache = {}

# 失败退避：key=(market, code) → 上次失败时刻(epoch)。
# eltdx 接口失败时不写负缓存（保可重试），但用短 TTL 抑制高频重试与刷屏：
# 同股票的失败在 XDXR_RETRY_TTL 秒内直接快速返回 None，逾期后再重试并重新报错。
XDXR_RETRY_TTL = 60
_xdxr_fail_ttl = {}


# ============================================================
# 列名标准化
# ============================================================
# eltdx 返回的字段本就按标准名构造，这里再做一层标准化兜底；
# col_map 同时保留一批历史别名，使上游字段名变动时无需改调用方。
def _normalize_xdxr_df(df):
    """
    将传入的 DataFrame 列名统一为标准列名。

    date 可由 (year, month, day) 三列合成，也可直接给 date / 除权日 等别名。
    songzhuangu = 送股+转增 合计（每10股），随后拆分到 songgu。
    最终保证输出含 date, category, fenhong, songgu, zhuanzeng, peigu, peigujia。
    """
    if df is None or len(df) == 0:
        return df

    # ── 处理拆分日期 (year, month, day → date) ──
    if 'year' in df.columns and 'month' in df.columns and 'day' in df.columns:
        def _make_date(row):
            try:
                y = int(row['year']); m = int(row['month']); d = int(row['day'])
                return datetime(y, m, d)
            except Exception:
                return None
        df['date'] = df.apply(_make_date, axis=1)
        # 日期列已创建，不再需要 day->date 映射

    # ── 列名映射 ──
    col_map = {
        # 日期列（仅在无 year/month/day 时生效）
        'date': 'date', 'ex_date': 'date', 'datetime': 'date', 'time': 'date',
        'td': 'date', '除权除息日': 'date', '除权日': 'date',
        'ex_dividend_date': 'date', 'trade_date': 'date',
        # 事件类别
        'category': 'category', 'type': 'category', '类别': 'category',
        'event_type': 'category', 'event': 'category',
        # 分红（每10股）
        'fenhong': 'fenhong', 'cash_div': 'fenhong', 'cash': 'fenhong',
        '分红': 'fenhong', 'dividend': 'fenhong', 'div': 'fenhong',
        # 送转股合计（每10股）— eltdx c3_value 即映射到此处
        'songzhuangu': 'songzhuangu',
        # 送股（每10股）
        'songgu': 'songgu', 'bonus_share': 'songgu', '送股': 'songgu',
        'bonus': 'songgu', 'stock_div': 'songgu', 'sg': 'songgu', 'song': 'songgu',
        # 转增（每10股）
        'zhuanzeng': 'zhuanzeng', 'transfer': 'zhuanzeng', '转增': 'zhuanzeng',
        'zhuan': 'zhuanzeng', 'zz': 'zhuanzeng', 'trans': 'zhuanzeng',
        # 配股（每10股）
        'peigu': 'peigu', 'rights_issue': 'peigu', '配股': 'peigu',
        'allotment': 'peigu', 'rights': 'peigu', 'pg': 'peigu',
        # 配股价
        'peigujia': 'peigujia', 'rights_price': 'peigujia', '配股价': 'peigujia',
        'allotment_price': 'peigujia', 'pgj': 'peigujia',
        # 股票代码
        'code': 'code', 'symbol': 'code', '股票代码': 'code',
    }

    rename = {}
    for col in df.columns:
        col_lower = col.lower().strip().replace('_', '').replace(' ', '')
        if col_lower in col_map:
            rename[col] = col_map[col_lower]
        elif col in col_map:
            rename[col] = col_map[col]
        else:
            for key, target in col_map.items():
                if len(key) >= 3 and key in col_lower:
                    rename[col] = target
                    break

    if rename:
        df = df.rename(columns=rename)
        pass  # 列名映射完成

    # ── 统一 songgu/zhuanzeng: songzhuangu 是送转合计，拆到 songgu ──
    if 'songzhuangu' in df.columns:
        # 将 songzhuangu 的值作为 songgu（送转合计），zhuanzeng 留 0
        if 'songgu' not in df.columns:
            df['songgu'] = df['songzhuangu'].fillna(0)
        else:
            df['songgu'] = df['songgu'].fillna(0) + df['songzhuangu'].fillna(0)
        df.drop(columns=['songzhuangu'], inplace=True)

    # 确保必要的列存在
    required_cols = ['date', 'category', 'fenhong', 'songgu', 'zhuanzeng', 'peigu', 'peigujia']
    for col in required_cols:
        if col not in df.columns:
            df[col] = 0

    return df


# ============================================================
# eltdx 除权除息（活动数据源，基于 7709 协议 0x000f 命令）
# ============================================================
# eltdx TdxClient 单例复用：每次新建 TdxClient 都会重新解析 hosts 并可能触发
# 服务器探测（probe_hosts），探测后写排名缓存（persist=True）在 Windows 下常因
# 文件被占用抛 OSError → RuntimeWarning（"unable to persist eltdx server ranking"）。
# 扫描每票都走 xdxr，若每次新建会反复触发该警告。改为模块级单例 + probe_hosts=False：
#   - 单例：连接复用，避免重复探测/重复解析 hosts；
#   - probe_hosts=False：关闭启动探测（探测仅用于选最快服务器，非必需；
#     连接失败时 eltdx 内部仍会按 hosts 顺序重连），从根上消除该警告。
_eltdx_client = None
_eltdx_client_ready = False
# 能力探测 / 告警抑制的一次性开关（见 _supports_on_missing、_quiet_eltdx_missing_warnings）
_ON_MISSING_SUPPORTED = None      # None=未探测，True/False=探测结果
_MISSING_WARN_QUIET = False


def _check_eltdx_api_compat(client):
    """校验当前 eltdx 具备本模块所需的最小接口集（缺一即抛升级指引）。

    两代接口都查：
      - `corporate.capital_changes` —— 前复权必需，3.0.0 起提供；
      - 批量取数方法的 `on_missing` 关键字 —— 缺票跳过必需，**3.3.2 起提供**。
        缺它时 `finance_batch(..., on_missing="skip")` 会落成
        `TypeError: unexpected keyword argument`，提示完全不可读（调用点在
        lambda 里，栈上根本看不出是版本问题），故在入口提前拦。
    签名探测结果进程内缓存，热路径（逐票 xdxr）只多一次字典查表级开销。
    """
    corporate = getattr(client, "corporate", None)
    if corporate is None or not hasattr(corporate, "capital_changes"):
        raise RuntimeError(
            "[eltdx 接口不兼容] 前复权所需的 client.corporate.capital_changes 不存在："
            "当前 eltdx 版本过旧，请升级：pip install -U 'eltdx>=3.3.2'。"
        )
    if not _supports_on_missing(client):
        raise RuntimeError(
            "[eltdx 接口不兼容] 批量取数方法缺少 on_missing 关键字（eltdx 3.3.2 起提供）："
            "旧版本遇到退市 / 停牌票会让整批 80 只一起取数失败。"
            "请升级：pip install -U 'eltdx>=3.3.2'。"
        )
    return client


def _supports_on_missing(client):
    """**两条**批量取数方法是否都支持 on_missing（eltdx 3.3.2+）。结果进程内缓存。

    必须逐条探，不能只探一条：
      · 两条命令分别属于 quotes / corporate 两个 API 对象，签名各自演进；
      · 只探 `get_snapshots` 时，若上游某版本只给其中一条加了参数，另一条会在
        `finance_batch(..., on_missing="skip")` 处抛
        `TypeError: unexpected keyword argument` —— 调用点在 lambda 里，栈上
        完全看不出是版本问题，用户只会看到「取数异常」。
    任一条不支持即判 False，由 `_check_eltdx_api_compat` 统一抛升级指引。
    """
    global _ON_MISSING_SUPPORTED
    if _ON_MISSING_SUPPORTED is None:
        try:
            probes = (client.quotes.get_snapshots, client.corporate.finance_batch)
            _ON_MISSING_SUPPORTED = all(
                "on_missing" in inspect.signature(fn).parameters for fn in probes)
        except (TypeError, ValueError, AttributeError):
            _ON_MISSING_SUPPORTED = False
    return _ON_MISSING_SUPPORTED


def _quiet_eltdx_missing_warnings():
    """把 eltdx 的 `MissingCodesWarning` 压掉，改由 `_log_missing` 记账。

    `on_missing="skip"` 每次命中缺票都 `warnings.warn` 一条，全市场 63 批会刷
    几十行，内容与 `_log_missing` 完全重复。这里装一条**进程级一次性**过滤器。

    这不是「把问题藏起来」：缺票明细由 `_log_missing` 以 log.info（含代码清单、
    条数）与 log.warning（整批一只都没回来）打出，信息量不低于原始 warning。
    用 `filterwarnings` 而不是 `catch_warnings` 是因为后者会在 with 块期间替换
    全局 filters，多线程下不安全；本函数可能在扫描线程中被调用。
    """
    global _MISSING_WARN_QUIET
    if _MISSING_WARN_QUIET:
        return
    try:
        from eltdx.exceptions import MissingCodesWarning
    except Exception:
        return                       # 旧版 eltdx 没有该告警类，无需处理
    warnings.filterwarnings("ignore", category=MissingCodesWarning)
    _MISSING_WARN_QUIET = True


def _ensure_eltdx_client():
    """确保 eltdx TdxClient 单例已创建，返回 client 或 None。线程安全。"""
    global _eltdx_client, _eltdx_client_ready
    if _eltdx_client_ready and _eltdx_client is not None:
        return _eltdx_client
    try:
        from eltdx import TdxClient
        # probe_hosts=False：关闭启动服务器探测（探测会写排名缓存，
        # Windows 下文件占用会抛 OSError → RuntimeWarning，且非必需）
        _eltdx_client = TdxClient(timeout=10, probe_hosts=False)
        _eltdx_client_ready = True
        return _eltdx_client
    except Exception:
        _eltdx_client_ready = False
        _eltdx_client = None
        return None


def _get_xdxr_eltdx(market, code):
    """通过 eltdx 获取除权除息数据。在锁内调用。
    返回与 _normalize_xdxr_df 兼容的 DataFrame，失败返回 None。
    使用 client.corporate.capital_changes(code)，其中 0x000f 标签 1 即除权除息事件。字段映射：
      CapitalChangeRecord.c1_value=分红(每10股) · c2_value=配股价 ·
      c3_value=送转(每10股) · c4_value=配股数量(每10股)。
    """
    # 注意：此处不包 try/except——网络 / 接口（含 _check_eltdx_api_compat 的
    # RuntimeError 升级指引）异常一律上抛，由 get_xdxr_data 显著上报，不吞成「无数据」。
    client = _ensure_eltdx_client()
    if client is None:
        return None
    _check_eltdx_api_compat(client)   # 接口失效即抛错，避免静默降级
    market_code = f"{market.lower()}{code}"
    with client:
        block = client.corporate.capital_changes(market_code)
    records = getattr(block, "records", ()) or ()
    rows = []
    for r in records:
        # 仅保留除权除息（标签 1）事件
        if int(getattr(r, "category_raw", 0)) != 1:
            continue
        d = getattr(r, "date", None)
        if d is not None and not isinstance(d, datetime):
            d = datetime(d.year, d.month, d.day)
        rows.append({
            'code': getattr(r, 'code', code),
            'date': d,
            'category': int(getattr(r, 'category_raw', 1)),
            'fenhong': float(getattr(r, 'c1_value', 0) or 0),
            'peigujia': float(getattr(r, 'c2_value', 0) or 0),
            'songzhuangu': float(getattr(r, 'c3_value', 0) or 0),
            'peigu': float(getattr(r, 'c4_value', 0) or 0),
        })
    df = pd.DataFrame(rows, columns=['code', 'date', 'category',
                                     'fenhong', 'peigujia', 'songzhuangu', 'peigu'])
    if len(df) == 0:
        # 该股票历史上无除权除息事件：属「正常空结果」，返回 None（区别于异常）
        return None
    return _normalize_xdxr_df(df)


# 如需新增数据源：在 get_xdxr_data 的来源元组中追加 (名称, 取数函数) 即可，
# 返回值需能被 _normalize_xdxr_df 标准化；**不要**恢复静默 continue 式降级。


def get_xdxr_data(market, code):
    """
    获取指定股票的除权除息数据。
    线程安全：多线程并发时，网络请求串行化，避免 socket 竞争。

    优先级：
      1. 缓存（内存命中，跳过网络请求）
      2. eltdx（唯一数据源，基于 7709 协议、0x000f 命令；失败即报错而非静默降级）

    返回 pandas DataFrame，统一列名：
      date, category, fenhong, peigu, peigujia, songgu, zhuanzeng
    其中 fenhong/songgu/zhuanzeng/peigu 均为"每10股"单位。
    返回 None 表示无除权除息数据或 eltdx 获取失败。
    """
    if market.lower() not in ('sh', 'sz'):
        return None

    cache_key = (market, code)
    with _xdxr_lock:
        if cache_key in _xdxr_cache:
            return _xdxr_cache[cache_key]

        # 失败退避：eltdx 刚失败过（TTL 内）不再重试，快速返回 None，避免反复触发
        # 10s 超时 + 重复报错；逾期后自然重试并重新显著报错。
        _last_fail = _xdxr_fail_ttl.get(cache_key)
        if _last_fail is not None and time.time() - _last_fail < XDXR_RETRY_TTL:
            return None

        _failed = False
        for _src_name, _src_fn in (
            ("eltdx", _get_xdxr_eltdx),
        ):
            try:
                df = _src_fn(market, code)
            except Exception as _e:
                # 网络 / 接口（含 _check_eltdx_api_compat 的 RuntimeError 升级指引）异常：显著上报
                _failed = True
                log.error("[xdxr] %s 取数失败(market=%s, code=%s): %s",
                          _src_name, market, code, _e)
                # 尝试下一数据源；当前仅 eltdx 一个，continue 后即进入 _failed 分支
                continue
            if df is not None and len(df) > 0:
                _xdxr_fail_ttl.pop(cache_key, None)   # 取数成功：清除失败退避记录
                _xdxr_cache[cache_key] = df
                return df
            # df is None：该源无记录，继续尝试下一数据源
            continue

        if _failed:
            # 至少一个源异常且无成功数据：记录失败时刻用于退避、不写负缓存（保留可重试）
            _xdxr_fail_ttl[cache_key] = time.time()
            return None
        # 所有数据源均空结果 = 该股历史上无除权除息（正常空结果）：走 info，避免全市场
        # 扫描被「历史上无除权」刷满 ERROR；缓存 None 避免重复查询。
        log.info("[xdxr] %s: %s 无除权除息记录（正常空结果；网络/接口异常会另行上报 error）",
                 market, code)
        _xdxr_cache[cache_key] = None
        return None


# ============================================================
# 板块文件下载 / 刷新（基于 eltdx 0x06B9 通用文件读取）
# ============================================================
# 注意：spblock.dat 服务器不经文件下载通道服务（实测返回 0 字节），
# 刷新时保留旧文件（该文件由通达信客户端「盘后下载」单独写入）。
_MAX_BLOCK_FILE_BYTES = 8_000_000


def download_block_file_via_eltdx(file_name, hosts=None):
    """通过 eltdx 0x06B9 下载单个板块文件，返回原始字节；不可用/失败返回 None。

    hosts: 'host:port' 字符串列表；为 None 时使用 eltdx 默认服务器列表。
    """
    try:
        from eltdx import TdxClient
    except Exception:
        return None
    try:
        client = TdxClient(timeout=10, probe_hosts=False, hosts=hosts)
        with client:
            data = client.resources.download_file(
                file_name, max_bytes=_MAX_BLOCK_FILE_BYTES, chunk_size=0x4000
            )
        if not data:
            return None
        return data
    except Exception:
        return None


def download_block_files_via_eltdx(file_names, hosts=None, on_file=None):
    """批量下载板块文件，返回 {file_name: bytes}（失败/不可用的不计入）。

    单次连接内顺序下载，避免每文件重建连接；任一文件失败不影响其余。

    on_file: 可选回调 on_file(file_name, ok, nbytes)，每下完一个文件调用一次。
    刷新链路用它把「正在下载第 i/N 个文件」实时报到前端 —— 批量下载本身耗时
    可观（见 TdxAPI.refresh_block_files），没有逐文件回调时 UI 的 step 文字会
    在整个下载期间静止不动，用户只会感觉到"卡住了"。
    """
    result = {}
    try:
        from eltdx import TdxClient
    except Exception:
        return result
    try:
        client = TdxClient(timeout=10, probe_hosts=False, hosts=hosts)
        with client:
            for file_name in file_names:
                data = None
                try:
                    data = client.resources.download_file(
                        file_name, max_bytes=_MAX_BLOCK_FILE_BYTES, chunk_size=0x4000
                    )
                except Exception:
                    data = None
                if data:
                    result[file_name] = data
                if on_file is not None:
                    try:
                        on_file(file_name, bool(data), len(data) if data else 0)
                    except Exception:
                        pass
    except Exception:
        pass
    return result


# ============================================================
# 行情统计：PE-TTM / 流通市值（仅 A 股；eltdx 无港股通道）
# ============================================================
# 两个取数函数与 DataAPI/TxAPI.py 的对应函数**契约一致**，使
# App 层（AppEngine._fetch_pe_ttm_live）能按标的类型选源后互换调用：
#   - fetch_pe_ttm_single(market, code) → {mkt+code: PE-TTM(倍)}（7615 HTTP 单只）
#   - fetch_float_mc(stock_list)        → {code: 流通市值(亿元)}
#
# 选源规则（唯一一份）在 App/AppEngine.py：A 股个股 → 本模块；指数 / 港股 → TxAPI。
# 港股不在本模块服务范围：eltdx 的 codes.all("hk") / 0x054c 对 hk 均不可用。
ELTDX_MARKETS = ("sh", "sz", "bj")

# 逐批请求上限。实测 0x0010 财务批量与 0x054c 快照在 **80 只/批** 稳定；
# 单批放大到 200 只时服务端会截断（返回 100 条）或给出错位响应，
# 故取 80（与 eltdx helpers 内部同值）。
STATS_BATCH = 80

# 批次整体失败后的补救拆分粒度（见 _salvage_fetch）。取 8 的依据是 eltdx
# 3.3.2 的库内恢复预算 `_RECOVERY_REQUESTS = 32`（eltdx/api/_batch.py）：库内
# 定位「哪几只缺失」的代价约 2k·log2(n/k)，8 只小段即使**全缺**也只要 ~16 次，
# 稳稳落在 32 之内；而 80 只批在缺失过半时必然打满 32 次抛 budget exhausted。
_SALVAGE_SUBCHUNK = 8


def _is_protocol_error(err):
    """异常是否属于「协议解析失败」——即批次载荷层面出问题的信号。

    eltdx 分层：ProtocolError（编码 / 解码失败，数据层面 ⇒ 拆段重取有意义）
    vs TransportError（超时 / 断连 / 池忙，网络层面 ⇒ 拆分与重试都无意义，
    逐只重试只会把 1 次超时放大成 80 次）。
    `MissingCodesError` 继承 `ProtocolError`（eltdx/exceptions.py），但本模块
    一律以 `on_missing="skip"` 调用，缺票不会走到这里；真走上来（例如未来有人
    改回 `raise`）也会被当作可拆段处理，行为安全。
    eltdx 未安装或异常层次变动时按类名兜底，避免把网络故障误判成坏代码。
    """
    try:
        from eltdx.exceptions import ProtocolError
        return isinstance(err, ProtocolError)
    except Exception:
        return "ProtocolError" in type(err).__name__


def _salvage_fetch(codes, batch_fn):
    """整批取数失败后的补救：先按 _SALVAGE_SUBCHUNK 拆段，再对仍失败的段逐只。

    返回 (rows, bad)，bad 为 [(code, 原因)]。
    **成功的段直接复用本次响应**，不重复请求 —— 数据在补救过程中就已拿全。

    为什么不再递归二分（2026-10-31，eltdx 3.3.2 起）：
      eltdx 3.3.2 把「批次里有票没返回 ⇒ 整批报错」改成了 on_missing 策略。
      本模块一律传 on_missing="skip"（见 fetch_float_mc 的两个 lambda），缺票由
      库内**在 32 次请求的预算内**自行定位并返回其余记录，不再抛异常上浮。
      能逃出库的 ProtocolError 只剩两类（eltdx/api/_batch.py recover_batch）：
        ① `... recovery request budget exhausted (32)` —— 缺失过密，库内预算不足；
        ② 载荷异常（invalid record / unexpected or duplicate record /
           count exceeds request）—— 库内已判为不可自动恢复，直接上抛。
      旧实现在应用层再递归二分一次，等于给**每个子批重新发放一份 32 次预算**：
      实测 80 只批的整批故障从 ~90 次请求放大到上千次，单颗坏码也要 100+ 次。
      改为「拆段 + 逐只」后请求数由结构本身封顶，没有放大路径。

    请求上限：ceil(n/8) + n 次。且**只要有一段成功**，就证明载荷本身可解析、
    失败是代码相关，才继续逐只；若所有段都失败**且段数 > 1**，判定为与代码
    无关的整批故障（帧级错位 / 服务端整批不可解析），立刻止损、不逐只 ——
    实测整批故障 10 次请求即止（旧实现 76 次应用层调用、wire 上千次）。
    n <= _SALVAGE_SUBCHUNK 时整批只有一段，「所有段都失败」无判别力（小股池
    会整批丢），故照常逐只，代价最多 n(≤8) 次请求。

    非协议类异常（超时 / 断连）**不拆不逐只**：批一级已重试过 1 次，到这一层再
    放大只会把 1 次断连变成 n 次等待 —— 与 _chunked_stats_fetch 的批一级口径
    一致，只把「尚未取到」的代码记 bad 后立即返回。
    """
    rows, bad = [], []

    def _transport_bad(exc):
        """非协议类异常（超时 / 断连）时，把「尚未取到」的代码记 bad。

        两个排除项缺一不可：
          · `done` —— 已经从 rows 拿到的，不算失败；
          · `recorded` —— **已经因协议错记过 bad 的**，不得再记一次。
        逐只阶段「某只协议错、紧接着另一只传输错」时，那只协议错的票不在 `done`
        里（失败的不进 rows），只按 `done` 过滤就会让同一 code 在日志里出现两条、
        把失败只数报虚（`_salvage_or_drop` 的计数与预览直接读这个列表）。
        """
        done = {_row_code(r) for r in rows}
        recorded = {c for c, _ in bad}
        return [(c, f"{type(exc).__name__}: {exc}")
                for c in codes if c not in done and c not in recorded]

    pieces = [codes[i:i + _SALVAGE_SUBCHUNK]
              for i in range(0, len(codes), _SALVAGE_SUBCHUNK)]
    failed = []
    for piece in pieces:
        try:
            rows.extend(batch_fn(piece))
        except Exception as _e:
            if not _is_protocol_error(_e):
                bad.extend(_transport_bad(_e))
                return rows, bad
            failed.append(piece)
    if not failed:
        return rows, bad
    if len(failed) == len(pieces) and len(pieces) > 1:
        # 每一段都失败**且段数 > 1** ⇒ 故障与具体代码无关。逐只重试只会把 1 次
        # 故障放大成 n 次。
        # 段数 == 1（n <= _SALVAGE_SUBCHUNK：自选股 / 小板块这类小股池）不走这个
        # 止损 —— 整批只有一段，「所有段都失败」没有判别力，逐只最多再打 n(≤8)
        # 次请求就能救回毒丸旁边的票；按段数止损会把这几只全部记 bad（市值列
        # 整列 `--`），而请求数省下的只是个位数。
        bad.extend((c, "拆段后所有段均失败，判整批故障，未细分") for c in codes)
        return rows, bad
    for piece in failed:
        for code in piece:
            try:
                rows.extend(batch_fn([code]))
            except Exception as _e:
                if not _is_protocol_error(_e):
                    bad.extend(_transport_bad(_e))
                    return rows, bad
                bad.append((code, f"{type(_e).__name__}: {_e}"))
    return rows, bad


def _salvage_or_drop(start, chunk, batch_fn, reason, tag="[eltdx 统计]"):
    """对整段失败批次做拆段补救，补救结果打日志后返回可用 rows。

    首轮协议失败与「重试后转为协议失败」共用此入口，保证两条路径的分类与
    日志口径一致。
    """
    rows, bad = _salvage_fetch(chunk, batch_fn)
    if bad:
        preview = "、".join(f"{c}（{why}）" for c, why in bad[:5])
        tail = " …" if len(bad) > 5 else ""
        log.warning("%s 批次 %d-%d %s，拆段后仍 %d 只取数失败"
                    "（无数据 / 载荷异常 / 整批故障，原因附后）：%s%s",
                    tag, start, start + len(chunk), reason, len(bad), preview, tail)
    return rows


def _row_code(row):
    """记录对应的 full_code（`sh600000` 这种 8 位形态）。

    两条批量命令的记录都自带 `full_code`（eltdx 的 `recover_batch` 就靠它按请求
    顺序重组，见 eltdx/api/_batch.py）；`exchange` + `code` 是兜底拼法，防止上游
    字段改名后 _log_missing 把**整批**误报成「均未返回」。
    """
    full_code = getattr(row, "full_code", None)
    if isinstance(full_code, str):
        return full_code
    exchange = getattr(row, "exchange", None)
    code = getattr(row, "code", None)
    if isinstance(exchange, str) and isinstance(code, str):
        return exchange + code
    return None


def _log_missing(tag, start, chunk, rows):
    """把「请求了但没返回」的代码显式记一笔。

    eltdx 3.3.2 起 `on_missing="skip"` 把缺票从「异常」降级为「少几条记录」，
    代价是静默丢数据——差集必须由调用方自己还原。缺票本身是常态（退市 /
    长期停牌 / 当日无行情），记 log.info；**整批一只都没回来**才是服务端异常，
    记 log.warning。

    tag 带命令标识（0x0010 / 0x054c）：两条命令跑同一批代码，不标就出现两行
    一模一样的「未返回」，看起来像重复执行，实际是一条命令丢一次。
    """
    returned = {_row_code(r) for r in rows}
    missing = [c for c in chunk if c not in returned]
    if not missing:
        return
    preview = "、".join(missing[:8])
    tail = f" …（共 {len(missing)} 只）" if len(missing) > 8 else ""
    if len(missing) == len(chunk):
        log.warning("%s 批次 %d-%d 整批 %d 只均未返回（服务端异常？）：%s%s",
                    tag, start, start + len(chunk), len(chunk), preview, tail)
    else:
        log.info("%s 批次 %d-%d 服务端未返回 %d/%d 只（退市 / 长期停牌）：%s%s",
                 tag, start, start + len(chunk), len(missing), len(chunk), preview, tail)


def _chunked_stats_fetch(full_codes, batch_fn, extract, label=""):
    """按 STATS_BATCH 分批取数，返回 {full_code: 值}。

    label: 日志用的命令标识（如 "0x0010 股本"）。两条批量命令共用本函数，
           不标则同批缺票会打出两行完全相同的日志、无法区分是哪条命令丢的。

    缺票语义（2026-10-31，eltdx 3.3.2 起）：batch_fn 一律以 `on_missing="skip"`
    调用（见 fetch_float_mc 的两个 lambda），服务端没给的代码**不再抛异常**，
    而是落在返回记录之外。差集由 _log_missing 还原并记账 —— 少了这一步，
    「跳过」就等于静默丢数据。

    单批异常时按异常性质分流，不再一律逐只重试 80 次：
      - ProtocolError（载荷层面）⇒ 拆段补救（_salvage_fetch），其余照常取数。
        3.3.2 之后能上浮的只剩「缺失过密打满库内 32 次预算」与「载荷异常」两类。
      - 其他异常（超时 / 断连 / 池忙）⇒ 整批重试 1 次：仍抛协议错（错位帧）
        则转入拆段，仍是传输错才整批跳过。这类错误逐只重试只会把 1 次超时
        放大成 80 次；瞬时抖动重试即可成功（上层已有「本地缓存兜底」，且缓存
        是合并写、缺失即放行，不会误杀）。
    """
    tag = f"[eltdx 统计][{label}]" if label else "[eltdx 统计]"
    out = {}
    for start in range(0, len(full_codes), STATS_BATCH):
        chunk = full_codes[start:start + STATS_BATCH]
        try:
            rows = list(batch_fn(chunk))
        except Exception as _e:
            if not _is_protocol_error(_e):
                try:
                    rows = list(batch_fn(chunk))
                except Exception as _retry_err:
                    if not _is_protocol_error(_retry_err):
                        log.warning("%s 批次 %d-%d 传输失败（重试 1 次仍失败），整批跳过：%s: %s",
                                    tag, start, start + len(chunk),
                                    type(_retry_err).__name__, _retry_err)
                        continue
                    log.warning("%s 批次 %d-%d 重试后转为协议失败（首轮 %s），转入拆段补救",
                                tag, start, start + len(chunk), type(_e).__name__)
                    rows = _salvage_or_drop(start, chunk, batch_fn,
                                            f"重试后转为协议失败（首轮 {type(_e).__name__}）",
                                            tag=tag)
                else:
                    log.info("%s 批次 %d-%d 传输抖动，重试 1 次成功",
                             tag, start, start + len(chunk))
            else:
                log.warning("%s 批次 %d-%d 取数失败，拆段补救：%s: %s",
                            tag, start, start + len(chunk), type(_e).__name__, _e)
                rows = _salvage_or_drop(start, chunk, batch_fn, "取数失败", tag=tag)
        _log_missing(tag, start, chunk, rows)
        out.update(extract(rows))
    return out


def _is_code6(value):
    """是否 6 位数字代码。

    服务端在批次里含无行情代码时会返回错位载荷：实测有些批次**不报错**，
    而是把 HTML / CSS 片段当成 code 解出来（如 'tyle["'、'n()">'、'olor: '）。
    这类脏记录必须挡在映射键之外 —— 否则它以随机键写进结果，还会顶掉同批
    真实票的位置（整批 80 只的数据随之丢失，且不产生任何异常）。
    """
    return isinstance(value, str) and len(value) == 6 and value.isdigit()


def _finance_shares_map(records):
    """0x0010 财务批量记录 → {full_code: 流通股本(股)}。

    流通股本为 0/None 的代码不计入（如部分北交所标的无流通股本，
    市值本就无从计算）——不写 0，交由调用方按「未获取到」统计。

    脏 code 过滤（`_is_code6`）是**廉价兜底，不是主防线**：eltdx 3.3.2 已在
    协议层校验「市场号 + 六位 ASCII 数字 + 记录必须属于本次请求的代码集合」，
    正常情况永不命中。一旦命中说明上游校验退化，必须**响**——否则脏记录会以
    随机键写进结果并顶掉同批真实票的位置（整批数据丢失且无异常）。
    """
    out = {}
    dirty = []
    for r in records:
        exchange = getattr(r, "exchange", None) or ""
        code = getattr(r, "code", None)
        shares = getattr(r, "circulating_shares", None)
        if exchange and _is_code6(code):
            if shares:
                out[f"{exchange}{code}"] = float(shares)
        else:
            dirty.append(repr(code))
    if dirty:
        log.warning("[eltdx 统计] 0x0010 出现 %d 条非法代码记录（eltdx 协议校验退化？"
                    "已验证 3.3.2 应永不出现），示例：%s", len(dirty), "、".join(dirty[:5]))
    return out


def _snapshot_price_map(rows):
    """0x054c 快照 → {full_code: 最新价(元)}

    脏 code 过滤口径同 `_finance_shares_map`：3.3.2 协议层已保证「六位数字 +
    属于请求集合」，此处的 `_is_code6` 只是兜底；命中即告警。
    """
    out = {}
    dirty = []
    for r in rows:
        full_code = getattr(r, "full_code", None)
        price = getattr(r, "last_price", None)
        if isinstance(full_code, str) and len(full_code) == 8 and _is_code6(full_code[2:]):
            if price:
                out[full_code] = float(price)
        else:
            dirty.append(repr(full_code))
    if dirty:
        log.warning("[eltdx 统计] 0x054c 出现 %d 条非法代码记录（eltdx 协议校验退化？"
                    "已验证 3.3.2 应永不出现），示例：%s", len(dirty), "、".join(dirty[:5]))
    return out


# 7615 F10/TQLEX HTTP 网关超时。eltdx 3.2.0 起 F10 默认 IPv4-first（直连实测
# 113~133ms），3s 余量已很大；走代理的环境约 310~360ms 也在余量内。
_PE_SINGLE_TIMEOUT = 3.0
# 瞬时抖动重试：单请求超时后再试 1 次（成功即返回），打开 K 线页面时可扛住偶发抖动。
_PE_SINGLE_RETRIES = 1
# 熔断器：连续失败达阈值（网关整体不可达）后冷却期内直接返回 {}，
# 防止反复点开股票时每只都白等 超时×(1+重试)。
_PE_CB_THRESHOLD = 3      # 连续失败次数阈值
_PE_CB_COOLDOWN = 600     # 熔断冷却 10 分钟
_PE_CB_FAILS = 0          # 连续失败计数（受 _PE_CB_LOCK 保护）
_PE_CB_OPEN_UNTIL = 0.0   # 熔断解除时刻（epoch）；0=未熔断
_PE_CB_LOCK = threading.Lock()


def _fetch_valuation_rows(code):
    """取单只股票的 7615 估值表原始行（list[dict]，键含 PETTM / DATE 等）。

    走 eltdx >= 3.2.0 官方 F10Client（IPv4-first，与股东增减持 _fetch_plan_rows
    同策略）。取数失败抛异常，由调用方的重试/熔断处理。
    """
    from eltdx.f10 import F10Client
    resp = F10Client(timeout=_PE_SINGLE_TIMEOUT).valuation(code)
    if not getattr(resp, "ok", False):
        raise RuntimeError("网关返回 ok=False")
    rows = []
    for table in getattr(resp, "tables", ()) or ():
        rows.extend(list(getattr(table, "rows", ()) or ()))
    return rows


def _pe_value_from_valuation_rows(key, rows):
    """从估值表行中取 PETTM 字段 → {key: float}；无值 / 非法返回 {}。

    PETTM 为服务端返回的字符串（如 "49.31"）；行内 DATE 最大者即最新估值。
    无 PETTM / 为 0 / 非法数值 → 该票无 PE（正常空结果），返回 {}；
    **负值保留**（亏损股口径，与 0x06B9 全量表过滤规则一致）。
    """
    best = None
    best_date = None
    for r in rows:
        v = r.get("PETTM")
        if v is None or str(v).strip() == "":
            continue
        try:
            val = float(v)
        except (TypeError, ValueError):
            continue
        if val == 0:
            continue
        d = r.get("DATE")
        if best is None or (d is not None and (best_date is None or d > best_date)):
            best, best_date = val, d
    return {key: best} if best is not None else {}


def fetch_pe_ttm_single(market, code):
    """eltdx **单只查询** **A 股** PE-TTM（滚动市盈率），返回 {mkt+code: float}。

    market: 'sh'/'sz'/'bj'；其余市场（如 hk）直接忽略——返回 {}，选源见
    App/AppEngine.py。
    数据源：7615 F10 / TQLEX HTTP 网关 `F10Client.valuation`（Entry=
    HQServ.hq_nlp_gpsj，ReqId=200191 估值表，**按代码单只查询**）——与股东
    增减持同类：打开一只股票时取一次，**不做全量拉取、不落盘**（2026-09
    用户定版：不再走 0x06B9 zhb.zip / tdxstat.cfg 全市场统计文件，删除原
    fetch_pe_ttm / fetch_pe_ttm_all 批量取数）。
    网络层：eltdx >= 3.2.0 官方 F10Client（IPv4-first）；重试 1 次 + 连续
    失败 3 次熔断 10 分钟（与股东增减持同策略）。
    取数失败**抛异常**（由 AppData 记 error 显著上报，不静默返回 {} ——
    「取数失败」与「该票无 PE」必须可区分）。
    """
    market = (market or "").lower()
    if market not in ELTDX_MARKETS:
        return {}
    # eltdx 仅服务 A 股个股 + 指数；ETF/基金/债券/B股 会被 eltdx 内部
    # infer_market 抛错。取数前预筛，避免无谓的异常与告警（与搜索缓存同一套
    # 前缀判定，搜索框据此不收录 ETF/基金/债券/B股，但指数照常收录并取数）。
    from DataAPI.TdxAPI import is_pe_ttm_target as _is_target
    if not _is_target(market, code):
        log.debug("[PE-TTM] 跳过非个股/指数标的(%s%s): eltdx 不支持", market, code)
        return {}
    global _PE_CB_FAILS, _PE_CB_OPEN_UNTIL
    key = market + code
    now = time.time()
    with _PE_CB_LOCK:
        if now < _PE_CB_OPEN_UNTIL:
            # 熔断中：网关刚被判定整体不可达，直接放弃本次（静默返回 {}，
            # 冷却期结束后的第一次失败会再打一条汇总日志）。
            return {}
    last_err = None
    rows = None
    for _attempt in range(1 + _PE_SINGLE_RETRIES):
        try:
            rows = _fetch_valuation_rows(code)
            last_err = None
            break
        except Exception as _e:              # noqa: BLE001
            last_err = _e
    if last_err is not None:
        with _PE_CB_LOCK:
            _PE_CB_FAILS += 1
            if _PE_CB_FAILS >= _PE_CB_THRESHOLD:
                _PE_CB_OPEN_UNTIL = time.time() + _PE_CB_COOLDOWN
                log.warning("[PE-TTM] 连续 %d 次取数失败（末次: %s%s: %s），"
                            "熔断 %d 分钟内跳过该数据源",
                            _PE_CB_FAILS, market, code, last_err,
                            _PE_CB_COOLDOWN // 60)
            else:
                log.warning("[PE-TTM] 取数失败(%s%s): %s", market, code, last_err)
        raise RuntimeError(f"[PE-TTM] 取数失败({market}{code}): {last_err}")
    with _PE_CB_LOCK:
        _PE_CB_FAILS = 0
        _PE_CB_OPEN_UNTIL = 0.0
    return _pe_value_from_valuation_rows(key, rows)


def fetch_float_mc(stock_list):
    """eltdx 批量获取 **A 股** 流通市值，返回 {code: 流通市值(亿元)}。

    stock_list: list[{"code": "600519", "prefix": "1"}, ...]，prefix
                0→sz / 1→sh / 2→bj；其它前缀（hk / us）一律跳过——与改造前的
                腾讯路径一致：流通市值本就只覆盖 A 股。
    口径：流通市值 = 流通股本(0x0010) × 最新价(0x054c)，与 eltdx
          StockProfile.circulating_market_value 同源同式；单位由「元」→「亿元」
          （腾讯 [44] 返回亿元且只有两位小数，本路径为原值，精度更高）。
    缺失语义：无股本 / 股本为 0 / 无快照的代码不计入结果，不写 0。
    缺票语义：两条批量命令都以 `on_missing="skip"` 调用（eltdx 3.3.2 起）。
          服务端没返回的代码（退市 / 长期停牌 / 当日无行情）**不再让整批报错**，
          由 _chunked_stats_fetch 记录差集后跳过；默认的 `"raise"` 会让一颗缺票
          拖掉整批 80 只。**要求 eltdx >= 3.3.2**（`on_missing` 自 3.3.2 起提供，
          见 `_check_eltdx_api_compat`）。
    """
    _PFX_TO_MKT = {"0": "sz", "1": "sh", "2": "bj"}
    full_codes = []
    for stk in stock_list or ():
        mkt = _PFX_TO_MKT.get(stk.get("prefix", ""), "")
        code = stk.get("code", "")
        if mkt and code:
            full_codes.append(mkt + code)
    if not full_codes:
        return {}
    full_codes = list(dict.fromkeys(full_codes))    # 去重保序：同一票不重复请求

    client = _ensure_eltdx_client()
    if client is None:
        raise RuntimeError(
            "[eltdx 不可用] 流通市值取数需要 eltdx，请安装/升级："
            "pip install -U 'eltdx>=3.3.2'"
        )
    _check_eltdx_api_compat(client)     # 缺 on_missing() 直接抛升级指引，不落成 TypeError
    _quiet_eltdx_missing_warnings()     # 缺票改由 _log_missing 记账，见该函数注释
    with client:
        # 先跑完股本批再取快照批：两批互不依赖，但股本批的失败面更小（财务批
        # 载荷规整），先跑它可让后续快照批的补救日志只覆盖真正的快照故障。
        # 注意：这与「前一个请求失败会让下一个请求读到错位响应」无关 —— eltdx
        # 运行时按 message identity（msg_id + msg_type）配对响应，不匹配的帧归
        # Push 丢弃（crates/eltdx-runtime/src/slot.rs `on_frame`），不会串包。
        shares = _chunked_stats_fetch(
            full_codes,
            lambda ch: list(getattr(client.corporate.finance_batch(ch, on_missing="skip"),
                                    "records", ()) or ()),
            _finance_shares_map,
            label="0x0010 股本",
        )
        prices = _chunked_stats_fetch(
            full_codes,
            lambda ch: list(client.quotes.get_snapshots(ch, on_missing="skip")),
            _snapshot_price_map,
            label="0x054c 快照",
        )

    result = {}
    for full_code in full_codes:
        shares_val = shares.get(full_code)
        price_val = prices.get(full_code)
        if not shares_val or not price_val:
            continue
        result[full_code[2:]] = shares_val * price_val / 1e8
    return result


# ============================================================
# 重要股东买卖：股东增减持计划（通达信 F10 7615 网关，按代码查询）
# ============================================================
# 数据源：eltdx.f10.F10Client.shareholder_change_plans（7615 TQLEX 网关
#   Entry=CWServ.tdxf10_gg_gdyj + section gdzjcjh）。
#   **要求 eltdx >= 3.2.0**：该版本起 F10 默认 IPv4-first（f10/_http.py 的
#   _connect_ipv4_first），修复了旧版裸 urlopen 在「本机 IPv6 出口不通」时
#   每请求卡 8~12s 的地址序问题。
# 这是「按代码查询」的协议命令（与 xdxr 同类），**不是** PE-TTM 那样一次性
# 下载全市场统计文件；故按单只股票取数 + 进程缓存，不落盘全市场文件。
# 列名（实测 7615 网关 ColName 返回 N001..N012，与 eltdx 解析一致）：
#   N001 公告日期  N002 变动方向  N003 股东名称  N004 股东身份
#   （N002 实测取值三种：拟减持 / 拟增持 / **承诺不减持**。最后一种是「增持完毕
#     后 N 个月内不卖」的锁定承诺，语义与抛压相反；消费方必须按方向做否词排除，
#     不能只看有没有「减持」二字——见 get_shareholder_reduction_flag。）
#   N005 拟减持股数  N006 占总股本%  N007/N008 拟增持股数(下限/上限)
#   N009 变动起始日期  N010 变动截止日期  N011 进度(完成/进行中/未实施)
_REDUCTION_CACHE = {}          # mkt+code -> (epoch, [原始行])
# 风险徽标类取数（减持 / 解禁 / 股本）统一 5 分钟：这三项只服务 K 线页那两行
# 提示，值钱在「新公告当天就能看到」。原 24h/1h 的前提是「命中即不重取」，但
# 结果是分析结果 LRU 里那两行也跟着固化了（见 AppEngine._refresh_risk_flags），
# 用户 2026-12-05 提「每次打开都取行不行」——实测单只三项冷取 ~1.0s，摊到 5 分钟
# 一次的打开频率上对 7615 网关无压力（单只单次实测 330~570ms）。
_REDUCTION_CACHE_TTL = 300
# 7615 F10 网关**共用**的是传输层参数（超时/重试）：股东增减持、限售解禁、股本
# 结构都打同一个 HTTP 网关（只是 Entry/section 不同），超时与重试必须一套口径。
# 熔断器**不共用单值**（见下方 _F10_CB_*）：section 级故障只锁自己那一槽，
# 网关整体不可达时由「多槽同时触顶」升级成全局位，仍然不会「每个数据源各白等
# 一遍」（K 线页两行徽标 = 6 次超时的老问题由全局位与负缓存兜住）。
# HTTP 超时：eltdx 3.2.0 起 F10 默认 IPv4-first（直连实测 113~133ms），
# 3s 余量已很大；走代理的环境约 310~360ms 也在余量内。
_F10_TIMEOUT = 3.0
# 瞬时抖动重试：单请求超时后再试 1 次（成功即返回），扫描逐票调用时可扛住偶发抖动。
_F10_RETRIES = 1
# 熔断器（**按数据源分槽**）：同一个 7615 网关下各 section 的可用性是独立的
# —— `capital_structure("structure")` 挂了不代表 `gdzjcjh`（股东增减持）也挂。
# 1205 版把「连续失败计数 + 开闸位」都做成全局单值，结果一个分区故障会让**所有**
# 数据源在冷却期内直接返回 []：实测（probe_cb_recheck.py / probe_cb_cross_symbol.py）
# 解禁侧把计数顶到 3 后，取**另一标的**的减持 `_fetch_plan_rows` 调用 0 次、
# 徽标静默消失 600s；解除全局位后同参对照立刻恢复（1 次 / active=true）。
# 故计数与开闸位按 tag 分槽；全局位保留，但只在「≥2 个不同 tag **各自触顶**且
# 间隔 ≤ _F10_CB_WINDOW」时才开，用于网关整体不可达时少白等整轮超时。
_F10_CB_THRESHOLD = 3      # 单个数据源连续失败次数阈值
_F10_CB_COOLDOWN = 600     # 熔断冷却 10 分钟
_F10_CB_WINDOW = 60        # 全局位判定窗口：≥2 个 tag 各自触顶的时刻相距不超过此值
_F10_CB_FAILS = {}         # tag -> 连续失败次数（受 _F10_LOCK 保护）
_F10_CB_OPEN = {}          # tag -> 该数据源冷却解除时刻（epoch）；缺键=未熔断
_F10_CB_TRIPPED = {}       # tag -> 最近一次触顶时刻（epoch），只喂全局位判定
_F10_CB_GLOBAL_OPEN = 0.0  # 网关级熔断解除时刻（epoch）；0=未熔断
# 失败负缓存：同一 key 失败后在 _F10_NEG_TTL 内不再打网关。同一轮分析里两个
# 徽标会先后撞同一个分区、用户反复开同一只票也会重复撞；TTL 取 30s——比数据
# 缓存 TTL(300s) 短一个量级，恢复够快，又挡住短时间内的重复超时（每次失败
# 实付 1+1 次 × _F10_TIMEOUT）。盘后新公告最坏等一个数据缓存 TTL(300s) 才可见
# ——没有 HTTP 强刷口（原 ?nocache=1 已删，前端从来没接线）。
_F10_NEG_TTL = 30.0
_F10_LOCK = threading.Lock()


def _fetch_plan_rows(code):
    """取「股东增减持计划」原始行（list[dict-like]，键 N001~N012）。

    走 eltdx >= 3.2.0 官方 F10Client：3.2.0 起 F10 默认 IPv4-first
    （`f10/_http._connect_ipv4_first`：getaddrinfo 后稳定排序 AF_INET 优先、
    逐地址回落，保留代理/Host/SNI/证书校验，不改全局 socket），上游已修复
    「本机 IPv6 黑洞 → 每次卡 8~12s」的问题；IPv6-only 域名也仍可连。
    取数失败抛异常，由调用方的重试/熔断处理。
    """
    from eltdx.f10 import F10Client
    resp = F10Client(timeout=_F10_TIMEOUT).shareholder_change_plans(code)
    if not getattr(resp, "ok", False):
        raise RuntimeError("网关返回 ok=False")
    return list(getattr(resp, "rows", ()) or ())


def _trip_global_if_gateway_down(now=None):
    """≥2 个不同 tag 在 _F10_CB_WINDOW 内各自触顶 → 判为网关级故障，开全局位。

    调用方必须已持 _F10_LOCK。返回本次是否新开了全局位（只用于日志措辞）。

    为什么不是「≥2 个 tag 各失败过一次」：单次分析里两行徽标会先后请求两个
    section，只要两边同时抖一下就会立刻锁死全局 10 分钟——那等于把 P1-1 想
    消除的误伤换个门槛带回来。要求「各自触顶」才是「反复失败」的证据。
    """
    global _F10_CB_GLOBAL_OPEN
    now = time.time() if now is None else now
    recent = {t for t, ts in _F10_CB_TRIPPED.items() if now - ts <= _F10_CB_WINDOW}
    if len(recent) < 2:
        return False
    _F10_CB_GLOBAL_OPEN = now + _F10_CB_COOLDOWN
    return True


def _f10_cached_fetch(tag, key, fetch, cache, ttl=None):
    """7615 F10 通用取数壳：进程缓存 → 熔断 → 重试 1 次 → 原始行。

    tag   : 数据源标识（'股东增减持' / '限售解禁' / '股本结构'），同时是熔断分槽的键
    key   : 缓存键（mkt+code）
    fetch : () -> list[dict-like]，失败以抛异常表示
    cache : 调用方持有的 {key: (epoch, rows)}（各数据源独立）；失败时本壳写入
            (epoch, [], _F10_NEG_TTL) 三元组，命中判定优先读三元组自己的 ttl
    ttl   : 缓存有效期（秒）；None → 沿用 _REDUCTION_CACHE_TTL(5min)。
            解禁/股本传 _UNLOCK_CACHE_TTL(5min)——盘后新发的公告不该等一天。

    失败一律返回 []（不抛）：这些是**展示性**数据（K 线页徽标），拿不到就不显示，
    不能把主分析路径拖垮。熔断按 tag 分槽（_F10_CB_FAILS / _F10_CB_OPEN），
    单分区故障不会牵连别的数据源；全局位 _F10_CB_GLOBAL_OPEN 只在多源同时
    触顶时开（见 _trip_global_if_gateway_down）。
    """
    now = time.time()
    if ttl is None:
        ttl = _REDUCTION_CACHE_TTL
    with _F10_LOCK:
        cached = cache.get(key)
        if cached:
            eff_ttl = cached[2] if len(cached) > 2 else ttl
            if now - cached[0] < eff_ttl:
                return cached[1]
        cb_open = now < _F10_CB_GLOBAL_OPEN or now < _F10_CB_OPEN.get(tag, 0.0)
    if cb_open:
        # 熔断中：该数据源（或整个网关）刚被判定不可用，直接放弃本次
        # （不占扫描耗时）。静默返回——冷却期结束后的第一次失败会再打一条汇总日志。
        return []
    last_err = None
    rows = None
    for _ in range(1 + _F10_RETRIES):
        try:
            rows = fetch()
            last_err = None
            break
        except Exception as _e:      # noqa: BLE001 —— 网关异常类型不统一，统一兜底
            last_err = _e
    if last_err is not None:
        with _F10_LOCK:
            fails = _F10_CB_FAILS.get(tag, 0) + 1
            _F10_CB_FAILS[tag] = fails
            # 负缓存写在失败分支：同 key 短期内不再重复付超时（见 _F10_NEG_TTL）
            cache[key] = (time.time(), [], _F10_NEG_TTL)
            if fails >= _F10_CB_THRESHOLD:
                _F10_CB_FAILS[tag] = 0
                _F10_CB_OPEN[tag] = time.time() + _F10_CB_COOLDOWN
                _F10_CB_TRIPPED[tag] = time.time()
                gateway = _trip_global_if_gateway_down()
                log.warning(
                    "[%s] 连续 %d 次取数失败（末次: %s），熔断 %d 分钟内跳过该数据源%s",
                    tag, fails, last_err, _F10_CB_COOLDOWN // 60,
                    "；多源同时失败，判为网关级，全部数据源一并跳过" if gateway else "",
                )
            else:
                log.warning("[%s] 取数失败(%s): %s", tag, key, last_err)
        return []
    with _F10_LOCK:
        # 成功即清零本槽：其它 tag 的失败计数不因本源成功而消失（反之亦然）
        _F10_CB_FAILS.pop(tag, None)
        _F10_CB_OPEN.pop(tag, None)
        _F10_CB_TRIPPED.pop(tag, None)
        cache[key] = (now, rows)
    return rows


def get_shareholder_reduction_plans(market, code):
    """获取某股票的「股东增减持计划」原始列表（按代码查，进程缓存 5 分钟）。

    返回 list[dict]，每条字段：
        announce_date, direction, holder, identity,
        reduce_shares, reduce_pct, start, end, progress
    非 A 股（指数 / 港股 / 期货等）、取数失败 → 返回 []。

    网络层：eltdx 官方客户端（IPv4-first，见 _fetch_plan_rows）。
    **F10 的 IPv4-first 自 eltdx 3.2.0 起；本模块整体下界是 3.3.2**
    （批量接口需要 on_missing，见 requirements.txt / _check_eltdx_api_compat）。
    旧版裸 urlopen 在本机 IPv6 不通时每次卡 8~12s，不做旧版回退——依赖以
    requirements 明确，避免双路径难排查。
    """
    if market.lower() not in ('sh', 'sz', 'bj'):
        return []
    # 股东增减持仅服务 A 股个股；ETF/基金/债券/B股/指数 都会被 eltdx 内部
    # infer_market 抛错或无意义。取数前预筛，避免无谓的异常与告警（与搜索缓存
    # 同一套前缀判定，且指数段在本路径显式剔除——指数无股东）。
    from DataAPI.TdxAPI import is_shareholder_reduction_target as _is_target
    if not _is_target(market, code):
        return []
    rows = _f10_cached_fetch("股东增减持", market.lower() + code,
                             lambda: _fetch_plan_rows(code), _REDUCTION_CACHE)
    plans = []
    for item in rows:
        plans.append({
            "announce_date": item.get("N001"),
            "direction": item.get("N002"),
            "holder": item.get("N003"),
            "identity": item.get("N004"),
            "reduce_shares": item.get("N005"),
            "reduce_pct": item.get("N006"),
            "start": item.get("N009"),
            "end": item.get("N010"),
            "progress": item.get("N011"),
        })
    return plans


def _parse_plan_date(s):
    """把 'YYYY-MM-DD' / 'YYYY/MM/DD' / 'YYYYMMDD'（可带 ' HH:MM[:SS]' 时间尾部，
    来自日内周期 K 线日期）解析为 date；无法解析返回 None。

    注意：应用里 K 线日期用 func_util._get_date_fmt 的 %Y/%m/%d（斜杠）格式，
    而 eltdx 网关返回的减持计划日期是 %Y-%m-%d（短横）；两者都要兼容。
    """
    if not s:
        return None
    s = str(s).strip()
    s = s.split(" ")[0]          # 丢弃时间部分（日内周期日期形如 2026/09/11 15:00）
    s = s.replace("/", "-")      # 兼容 / 与 - 分隔符
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _fmt_mmdd(d):
    """date → 'MM-DD'（徽标里展示的紧凑形式），None 原样返回 None。"""
    if d is None:
        return None
    return d.strftime("%m-%d")


def get_shareholder_reduction_flag(market, code, today):
    """判断「当前交易日 today」是否落在某条「拟减持」计划的 减持窗口（公告日~变动截止日）内。

    today: 'YYYY-MM-DD' / 'YYYY/MM/DD' / 'YYYYMMDD'（建议传 K 线最新一根日期 = 屏幕上当前交易日）。
    命中任一条「进行中」拟减持计划即返回 active=True，并把**所有被命中窗口合并为
    一个最大连续区间**（最早起始 ~ 最晚截止；因命中窗口都包含 today，并集天然
    连续无空洞，整段即潜在抛压区间）；windows 恒为 1 条，另附最大拟减持股比 /
    股东名单；否则返回 {'active': False}。

    方向（N002）过滤：只保留**含「减持」且不含「不减持」**的方向（否词黑名单，
    与下面的进度黑名单同一口径：未知新取值默认保留，只挡住语义相反的已知项）。
    F10 的 N002 实测有三种——拟减持 / 拟增持 / 承诺不减持；「承诺不减持」
    字面含「减持」二字，但语义是董监高增持完毕后 N 个月内不卖的**锁定承诺**
    （窗口 = 承诺起始 ~ 承诺期满，通常整一年），与抛压方向正好相反。只做
    `"减持" not in direction` 的子串判定会把它当成减持计划：牧原股份 002714
    2026-07-21 公告「增持 5 亿完毕 + 12 个月不减持」，徽标遂在 2026-12 常驻
    「减持: √ 07-21~07-20」（用户 2026-12-02 实盘发现）。
    增持方向（拟增持 / 增持）同样不计入。

    进度（N011）过滤：仅「进行中」的计划计入抛压——「完成」（已实施完毕、
    抛压已释放）与「停止实施」（计划取消）不计入；未知状态默认保留。

    窗口 = **公告日(N001) ~ 变动截止日(N010)**。语义：减持计划一经公告，
    潜在抛压即告成立，持续到窗口截止——这正是「公告日到截止日」的业务含义。
    N009（变动起始日）仅作 N001 缺失时的回退，不作为常规下界。
    若源数据错乱导致 起始 > 截止，该行跳过。

    注意：本函数触发 7615 网关 HTTP 调用（eltdx >= 3.2.0 IPv4-first，直连实测
    113~133ms、超时 3s；进程内每代码缓存 5 分钟；失败重试 1 次 + 连续失败熔断
    10 分钟），**可安全同步调用**——AppEngine 在 K 线主分析路径上直接调用它。
    曾经「每次 8~12s」的卡顿根因是旧版 eltdx 默认 urlopen 走了本机不通的
    IPv6（3.2.0 已在上游修复），与本函数本身的逻辑无关。
    """
    if market.lower() not in ('sh', 'sz', 'bj'):
        return {"active": False}
    today_d = _parse_plan_date(today)
    if today_d is None:
        return {"active": False}
    plans = get_shareholder_reduction_plans(market, code)
    windows = []      # [(end, start_str, end_str, pct, holder), ...] 只保留「今日命中」的窗口
    hit_pct = None
    all_holders = []
    for p in plans:
        direction = p.get("direction") or ""
        # 方向 = 减持 且 不是「不减持」（N002 实测：拟减持 / 拟增持 / 承诺不减持）。
        # 「承诺不减持」含「减持」子串，只做 `"减持" not in direction` 会把它当成
        # 抛压计划（牧原 002714 事故根因），必须先按「不减持」否词排除。
        if "减持" not in direction or "不减持" in direction:
            continue
        # 进度过滤（N011 实测词表：进行中 / 完成 / 停止实施）：
        # 「完成」= 已实施完毕、抛压已释放；「停止实施」= 计划取消。均不计入抛压区间。
        # 用黑名单匹配而非白名单（未知新状态默认保留，宁可多显示不漏抛压）。
        progress = str(p.get("progress") or "")
        if any(k in progress for k in ("完成", "停止实施", "失效", "终止", "结束", "取消")):
            continue
        # 窗口 = 公告日(N001) ~ 变动截止日(N010)。语义：公告披露后即可视为
        # 潜在抛压开始，直到窗口截止；N009（变动起始日）仅作 N001 缺失时的回退。
        lo = _parse_plan_date(p.get("announce_date")) or _parse_plan_date(p.get("start"))
        hi = _parse_plan_date(p.get("end"))
        if lo is None or hi is None or lo > hi:
            continue
        if lo <= today_d <= hi:
            window = {
                "start": _fmt_mmdd(lo),
                "end": _fmt_mmdd(hi),
                "start_full": lo.strftime("%Y-%m-%d"),
                "end_full": hi.strftime("%Y-%m-%d"),
            }
            try:
                pct = float(p["reduce_pct"])
            except (TypeError, ValueError):
                pct = None
            window["pct"] = pct
            window["holder"] = p.get("holder")
            windows.append(window)
            if pct is not None and (hit_pct is None or pct > hit_pct):
                hit_pct = pct
            holder = p.get("holder")
            if holder and holder not in all_holders:
                all_holders.append(holder)
    if not windows:
        return {"active": False}
    # 合并为**最大连续区间**（最早起始 ~ 最晚截止）：能进入 windows 的窗口都
    # 包含 today，故它们的并集天然连续、无空洞——整段都可视作潜在抛压区间
    # （用户定版口径：不管命中几条计划，徽标只显示一个「06-14~12-16」式大区间）。
    # 股东名「/」串接去重、占比取最大。
    lo_full = min(w["start_full"] for w in windows)   # ISO 日期可直接按字符串比较
    hi_full = max(w["end_full"] for w in windows)
    span_holders = []
    span_pct = None
    for w in windows:
        h = w.get("holder")
        if h and h not in span_holders:
            span_holders.append(h)
        if w.get("pct") is not None and (span_pct is None or w["pct"] > span_pct):
            span_pct = w["pct"]
    windows = [{
        "start": lo_full[5:],                # MM-DD
        "end": hi_full[5:],                  # MM-DD
        "start_full": lo_full,
        "end_full": hi_full,
        "pct": span_pct,
        "holder": "/".join(span_holders),
    }]
    return {
        "active": True,
        "windows": windows,                  # 恒 1 条：{start, end, start_full, end_full, pct, holder}
        "max_pct": hit_pct,
        "holders": all_holders,
        # 兼容旧字段（首个被命中窗口 = 区间截止日）—— 前端徽标默认取第一个
        "end": windows[0]["end_full"],
    }


# ============================================================
# 限售解禁：未来解禁时间表（7615 F10 股本结构 restricted 分区，按代码查询）
# ============================================================
# 数据源：eltdx.f10.F10Client.capital_structure(code, "restricted")
#   （Entry=CWServ.tdxf10_gg_gbjg，Params ["<code>","xslt"]）。
# 与「股东增减持」（Entry=CWServ.tdxf10_gg_gdyj / gdzjcjh）是两个 Entry，
# 但打同一个 7615 HTTP 网关，故共用 _F10_* 超时 / 重试 / 熔断。
#
# 为什么需要它（2026-12-05 用户提出）：减持徽标只看「已公告的减持计划窗口」，
# 是**事后**信号；限售解禁是**事前**信号——股份还没人能卖，卖压已经排在门口。
# 摩尔线程 688795：2026-12-07 解禁 18590.6 万股（占总股本 39.55%），而该股
# 当时没有任何减持计划 ⇒ 旧版徽标一片空白，用户可能在解禁前买入。
#
# 字段（**以实测为准**：eltdx docs/methods/F10-股本结构.md 的对照表把 T004/T014
# 写反了 —— 实测 T004 才是万股数量、T014 是相关价格）：
#   T003 解禁日（int YYYYMMDD）   T004 解禁数量（**万股**）
#   T010 总股本（**万股**）       T012 状态（实施 / 预估）
#   T006 股份来源（首发、公开增发网下配售股份 / 非公开发行限售 …）
#   T011 公告日                   T014 相关价格（元/股）
# 实测校验（2026-12-05，三只票对上交易所公告/总股本）：
#   688795 2026-12-07：18590.6357 / 47002.8217 = 39.55%
#     ↔ 公司 2026-11-30 公告「185,906,357 股、占总股本 39.55%」逐位吻合；
#       restricted_detail 同日 47 名股东 T004 合计 18590.64 万股，与聚合行一致。
#   002714 2024-06-24：15011.2584 / 546535.2559 = 2.75%（非公开发行限售）。
#   600000 2020-09-04：124831.6498 / 2935213.1712 = 4.25%。
#
# 状态语义：`实施` = 已有解禁公告、日期确定（公告日 T011 有值）；
#           `预估` = 按招股书 / 承诺期推算的远期批次（T011 常为上市日）。
#           两者都保留，展示层对「预估」加标记，避免把推算日期当既成事实。
_UNLOCK_CACHE = {}             # mkt+code -> (epoch, [原始行])
# 解禁日历 / 股本结构缓存 5 分钟（与减持同频，理由见 _REDUCTION_CACHE_TTL）。
_UNLOCK_CACHE_TTL = 300
# 股本结构（取流通股本单位）与解禁日历同源同频，共用一个 TTL。
_FLOAT_CACHE = {}              # mkt+code -> (epoch, [股本变动行])
# 提示口径（全部按**自然日**算，与 K 线交易日无关）——三档提前量：
#   档位越高提前越久，档位判据 = 总股本占比 **或** 占流通比，任一达标即入档。
#   占比下限统一 1%（占总股本）——低于 1% 的批次连档位判断都不进，属噪声。
#   ① 基础档  30 天：占总股本 ≥ 1%
#   ② 中档    45 天：占总股本 ≥ 3%  或 占流通 ≥ 10%
#   ③ 大额档  90 天：占总股本 ≥ 10% 或 占流通 ≥ 50%
# 为什么加「占流通」判据：冲击强度取决于流通盘被放大多少倍，不是占总股本多少
# ——688795 的 39.55% 对应流通盘 ×4.32（占流通 332%）；反过来小盘股占总股本
# 8% 也可能让流通盘 +60%。只看总股本能预警的只是「大公司发得多」，漏掉「小
# 流通盘被放量」。用户 2026-12-05 选定此分档（此前只有 30/90 两档、且都只看
# 总股本，001388 信通电子 31 天/占流通 3.2% 落在缝里，只剩「30 天边界」一条路）。
_UNLOCK_AHEAD_DAYS = 30        # 基础档
_UNLOCK_MIN_PCT = 1.0          # 入档下限（占总股本 %）
_UNLOCK_MID_AHEAD_DAYS = 45    # 中档
_UNLOCK_MID_PCT = 3.0          # 中档：总股本口径
_UNLOCK_MID_FLOAT_PCT = 10.0   # 中档：占流通口径
_UNLOCK_BIG_AHEAD_DAYS = 90    # 大额档
_UNLOCK_BIG_PCT = 10.0         # 大额档：总股本口径
_UNLOCK_BIG_FLOAT_PCT = 50.0   # 大额档：占流通口径
_UNLOCK_LOOKBACK_DAYS = 5      # 刚解禁的回看窗口：卖压还在消化，仍标注（state=past）


def _fetch_unlock_rows(code):
    """取「限售解禁」原始行（list[dict-like]，键 T003/T004/T010/T012/T006/T011）。

    失败抛异常，由 _f10_cached_fetch 的重试 / 熔断处理。
    """
    from eltdx.f10 import F10Client
    resp = F10Client(timeout=_F10_TIMEOUT).capital_structure(code, "restricted")
    if not getattr(resp, "ok", False):
        raise RuntimeError("网关返回 ok=False")
    return list(getattr(resp, "rows", ()) or ())


def _fetch_float_rows(code):
    """取「股本结构」原始行（键 T002 变动日 / T003 总股本 / T004 流通股本 / T005 限售股本）。

    ⚠ 与 restricted 分区的单位不同：**T004 这里是「股」，不是「万股」**
    （688795 2026-12-07 行 T004=241,906,357，与东财 FREE_SHARES=24190.6357 万股一致）。
    行按变动日排列，每行 T004 = **该变动日之后**的流通股本；故「解禁前流通股本」
    取上一条有效行的 T004（本次实现按批次推进累加，见 get_restricted_unlock_flag）。
    """
    from eltdx.f10 import F10Client
    resp = F10Client(timeout=_F10_TIMEOUT).capital_structure(code, "structure")
    if not getattr(resp, "ok", False):
        raise RuntimeError("网关返回 ok=False")
    return list(getattr(resp, "rows", ()) or ())


def _f10_shares(v):
    """F10 「股」单位字段 → int；None / 空串 / 非数字 / ≤0 → None（区别于 _f10_wan 的万股）。"""
    try:
        n = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    return int(round(n)) if n > 0 else None


def _current_float_shares(rows, today_d):
    """从股本结构行取「today 当日或之前最近一次变动后」的流通股本（股）。

    无可用行 / 字段缺失 → None（调用方据此跳过占流通比，不影响总股本口径的判定）。
    """
    best = None
    for item in rows:
        d = _parse_plan_date(item.get("T002"))
        if d is None or d > today_d:
            continue
        shares = _f10_shares(item.get("T004"))
        if not shares:
            continue
        if best is None or d > best[0]:
            best = (d, shares)
    return best[1] if best else None


def _f10_wan(v):
    """F10 数值字段 → float（万股）；None / 空串 / 非数字 / ≤0 → None。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def get_restricted_unlock_flag(market, code, today):
    """判断「当前交易日 today」附近是否存在需要提示的限售股解禁事件。

    today: 'YYYY-MM-DD' / 'YYYY/MM/DD' / 'YYYYMMDD'（建议传 K 线最新一根日期）。

    提示口径（三条同时成立才进 events）：
      ① 占比下限：解禁数量 / 总股本 ≥ _UNLOCK_MIN_PCT（过去事件同门槛——
         刚解禁的小额批次不值得占一行）；
      ② 提前量三档，取**最宽**的一档（总股本口径 或 占流通口径，任一达标即入档）：
           基础档 30 天：占总股本 ≥ 1%
           中档   45 天：占总股本 ≥ 3%  或 占流通 ≥ 10%
           大额档 90 天：占总股本 ≥ 10% 或 占流通 ≥ 50%
         回看窗口：解禁日不早于 today - _UNLOCK_LOOKBACK_DAYS 仍标注（state=past）；
      ③ 同日多行（首发限售 + 定增限售等）先按解禁日**合并**再判，避免拆成两条。

    取数代价：档位判据用到「占流通比」，但股本结构只在**确实需要**时才取——
    先按总股本口径做廉价筛选，只有「占比 ≥ 1% 且落在 31~90 天」这种需靠流通
    口径才能定档的批次，才会为它多打一次 7615 往返（实测 ~330ms，绝大多数
    股票零额外请求）。

    返回：
      {'active': False, 'events': []}  无提示
      {'active': True,
       'events': [{date_full, date, days, state, pct, float_pct, float_shares,
                   shares, status, source}, ...],
       'max_pct': float|None}
      events 排序 = 先「未解禁」按日近→远，再「已解禁」按日近→远（前端取前 2）。
      state: 'ahead' 未解禁 / 'past' 刚解禁（卖压消化中）。
      pct       = 解禁股数 / **总股本**（%，主口径，与减持一致、跨股可比）
      float_pct = 解禁股数 / **解禁前流通股本**（%，冲击强度口径；分母按批次推进，
                  多批次股票不会都拿今天的流通盘当分母）。股本结构取不到 → None。

    与减持徽标的分工：减持 = 已公告的减持计划窗口（股东已获准卖）；
    解禁 = 限售股转为可流通（股东**刚取得**卖的权利）。两者可以都不存在，
    也可能先后出现，故是两个独立标记，不互相替代。

    已知数据源缺口（不在这里兜）：通达信 `restricted` 会缺整批「其他类型/
    承诺限售」，实测 294 只样本里 6 只完全没有未来批次（占比 17%~31%），
    详见 Docs/数据源.md；补源需引入东财，属待决策项。
    """
    if market.lower() not in ('sh', 'sz', 'bj'):
        return {"active": False, "events": []}
    # 解禁只对 A 股个股有意义（指数无股本、ETF/债券/B股 不该走这条）。
    from DataAPI.TdxAPI import is_shareholder_reduction_target as _is_target
    if not _is_target(market, code):
        return {"active": False, "events": []}
    today_d = _parse_plan_date(today)
    if today_d is None:
        return {"active": False, "events": []}
    rows = _f10_cached_fetch("限售解禁", market.lower() + code,
                             lambda: _fetch_unlock_rows(code), _UNLOCK_CACHE,
                             _UNLOCK_CACHE_TTL)
    buckets = {}          # date -> {wan, total, status, sources}
    for item in rows:
        d = _parse_plan_date(item.get("T003"))
        if d is None:
            continue
        days = (d - today_d).days
        if days < -_UNLOCK_LOOKBACK_DAYS or days > _UNLOCK_BIG_AHEAD_DAYS:
            continue
        b = buckets.setdefault(d, {"wan": 0.0, "total": None, "status": "", "sources": []})
        wan = _f10_wan(item.get("T004"))
        if wan:
            b["wan"] += wan
        total = _f10_wan(item.get("T010"))
        if total:
            b["total"] = total
        status = str(item.get("T012") or "").strip()
        # 「实施」优先：同一天既有已公告批次又有推算批次时，日期可信度取高的那个
        if "实施" in status or not b["status"]:
            b["status"] = status
        src = str(item.get("T006") or "").strip()
        if src and src not in b["sources"]:
            b["sources"].append(src)

    # 第一遍：纯内存按「总股本口径」分类，不出网。
    #   certain —— 已达标（含已过解禁日的回看批）；pending —— 落在 31~90 天且
    #              占总股本 ≥1%，要靠「占流通比」才能定档，取完股本结构后二次判。
    certain, pending = [], []
    for d, b in buckets.items():
        days = (d - today_d).days
        pct = round(b["wan"] / b["total"] * 100, 2) if (b["wan"] and b["total"]) else None
        if pct is None:
            # 总股本缺字段（实测极少见）：只在基础档窗口内提示，无法做占比门槛
            if -_UNLOCK_LOOKBACK_DAYS <= days <= _UNLOCK_AHEAD_DAYS:
                certain.append((d, days, pct, b))
            continue
        if days < 0:
            if pct >= _UNLOCK_MIN_PCT:
                certain.append((d, days, pct, b))
            continue
        if pct < _UNLOCK_MIN_PCT:
            continue          # 低于占比下限：任何档都不进（噪声下限，与档位无关）
        if days <= _UNLOCK_AHEAD_DAYS:
            certain.append((d, days, pct, b))
        elif days <= _UNLOCK_MID_AHEAD_DAYS and pct >= _UNLOCK_MID_PCT:
            certain.append((d, days, pct, b))
        elif days <= _UNLOCK_BIG_AHEAD_DAYS and pct >= _UNLOCK_BIG_PCT:
            certain.append((d, days, pct, b))
        elif days <= _UNLOCK_BIG_AHEAD_DAYS:
            pending.append((d, days, pct, b))
    if not certain and not pending:
        return {"active": False, "events": []}

    # 分母基准：today 收盘后的流通股本（「股本结构」分区，**只在真要提示时才取**——
    # 绝大多数股票没有解禁事件，没必要为它们多打一次网关往返）。
    # 解禁对股价的冲击强度取决于「流通盘要被放大多少倍」，不是「占总股本多少」：
    # 688795 的 39.55% 只占四成股本，却让流通盘从 5600 万股变成 24190 万股
    # （×4.32，占**解禁前流通股** 332%）。总股本口径保留为主口径（与减持一致、
    # 跨股可比），流通口径作附加信息（float_pct），两者都给。
    float_rows = _f10_cached_fetch("股本结构", market.lower() + code,
                                   lambda: _fetch_float_rows(code), _FLOAT_CACHE,
                                   _UNLOCK_CACHE_TTL)
    cur_float = _current_float_shares(float_rows, today_d)
    shares_by_date = {d: (b["wan"] * 10000) for d, b in buckets.items()}

    def _float_prev_for(d):
        """该批次「解禁前」的流通股本 = today 的流通股本，按批次时间推进加减。

           today 之后、d 之前的批次还没进 today 的值 → 加上；
           today 及之前、但日期不早于 d 的批次（含 d 当日）已计入 → 减掉。
        这样多批次股票的第二、三批分母会跟着变大，不会把 2027 年那批
        还按今天的流通盘算成夸大比例。无可用数据 → None。
        """
        if not cur_float:
            return None
        delta = 0.0
        for dd, sh in shares_by_date.items():
            if today_d < dd < d:
                delta += sh
            elif d <= dd <= today_d:
                delta -= sh
        return int(round(cur_float + delta)) if cur_float + delta > 0 else None

    def _float_pct_for(shares, d):
        """→ (占解禁前流通股本 %, 解禁前流通股本)；缺任一侧 → (None, None)。"""
        prev = _float_prev_for(d)
        pct_v = round(shares / prev * 100, 1) if (shares and prev) else None
        return pct_v, prev

    # pending 二次定档：只可能「升档」（30→45 或 30→90 / 45→90），不会降档，
    # 因为总股本口径已在第一遍用过，这里只补流通口径的一条判据。
    for d, days, pct, b in pending:
        shares = int(round(b["wan"] * 10000)) if b["wan"] else None
        fp, _prev = _float_pct_for(shares, d)
        if fp is None:
            continue                      # 股本结构取不到：退回「不入档」，不猜
        if ((days <= _UNLOCK_BIG_AHEAD_DAYS and fp >= _UNLOCK_BIG_FLOAT_PCT)
                or (days <= _UNLOCK_MID_AHEAD_DAYS and fp >= _UNLOCK_MID_FLOAT_PCT)):
            certain.append((d, days, pct, b))
    if not certain:
        return {"active": False, "events": []}

    events = []
    for d, days, pct, b in certain:
        shares = int(round(b["wan"] * 10000)) if b["wan"] else None
        float_pct, float_prev = _float_pct_for(shares, d)
        events.append({
            "date_full": d.strftime("%Y-%m-%d"),
            "date": d.strftime("%m-%d"),
            "days": days,
            "state": "ahead" if days >= 0 else "past",
            "pct": pct,
            "float_pct": float_pct,
            "float_shares": float_prev,
            "shares": shares,
            "status": b["status"],
            "source": "/".join(b["sources"]),
        })
    # 先未解禁（近日在前），再刚解禁（近日在前）
    events.sort(key=lambda e: (0, e["days"]) if e["state"] == "ahead" else (1, abs(e["days"])))
    events = events[:4]
    pcts = [e["pct"] for e in events if e["pct"] is not None]
    return {
        "active": True,
        "events": events,
        "max_pct": max(pcts) if pcts else None,
    }


def clear_risk_flag_caches():
    """清空「风险徽标」三项进程缓存 + **数据源级**熔断状态（减持 / 解禁 / 股本）。

    **内部排障口，不对 HTTP 暴露**：正常路径靠 _REDUCTION_CACHE_TTL /
    _UNLOCK_CACHE_TTL（均 5 分钟）自动过期。曾配过一个 `?nocache=1` 查询参数，
    2026-12-06 按「有承诺无兑现」删除：前端 10 处 /analyze 拼接都不带它（页面
    无从触发），而它号称能清的 PEPB 缓存另有一层前端会话缓存挡着（清了也看不到
    新值），留着只会误导维护者。保留本函数供单测做状态隔离与排障脚本 import 后
    手工重置，不必重启进程。

    清理范围（熔断按 tag 分槽后的口径）：
      · 三项缓存字典（失败负缓存也存在这三个字典里，一并清掉）
      · tag 级失败计数 / tag 级冷却 / 触顶时刻 —— 三个数据源全部重置
    **不清** _F10_CB_GLOBAL_OPEN：那一位表达「网关整体不可达」，手动刷新把它
    清零等于一次强刷就白等一轮超时，且掩盖真实的网关故障。

    为什么 tag 级冷却是可清的：单源瞬时抖动累积到 3 次就会锁该源 10 分钟，
    不给手动逃生口就只能干等；而这一位只影响该 tag，重试代价是被限定的
    （一次 1+1 次超时，且负缓存会挡住紧跟着的第二次）。
    """
    with _F10_LOCK:
        _REDUCTION_CACHE.clear()
        _UNLOCK_CACHE.clear()
        _FLOAT_CACHE.clear()
        _F10_CB_FAILS.clear()
        _F10_CB_OPEN.clear()
        _F10_CB_TRIPPED.clear()


# ============================================================
# 指数成分股（7615 F10 index_members）
# ============================================================
# 数据源：eltdx.f10.F10Client.index_members（7615 TQLEX 网关
#   Entry=CWServ.skef10_zs_cfgsj_cfgjcsj）；服务端 100 条/页，指数越大往返
#   越多（实测 000300=3 页 / 000905=5 页 / 000852=10 页 / 000688=1 页）。
# 与 AKShare index_stock_cons_csindex（csindex OSS 上一个 xls、单请求拿全）
# 的取舍：正常态本接口**更慢**（多页往返），但不依赖网页静态文件、单页可重试、
# 且服务端返回 total 可校验是否被静默截断 —— 「有界 + 可自检」是把它当主源的
# 理由；AppRefresh 按「eltdx 主源 → AKShare 兜底」取数。
#   **要求 eltdx >= 3.3.2**：该版本起才有 F10Client.index_members。
_INDEX_MEMBERS_TIMEOUT = 5.0
_INDEX_MEMBERS_RETRIES = 1


def _fetch_index_member_table(index_code):
    """取单个指数的成分股表（eltdx IndexMemberTable，已自动翻页）。

    走 eltdx 官方 F10Client（IPv4-first，与 _fetch_valuation_rows 同策略）。
    取数失败抛异常，由 fetch_index_members 的重试处理。
    """
    from eltdx.f10 import F10Client
    return F10Client(timeout=_INDEX_MEMBERS_TIMEOUT).index_members(index_code)


class IndexMemberItems(list):
    """``fetch_index_members`` 的返回值：普通 list + 主源丢弃行数。

    为什么不改成 ``(items, dropped)`` / dict 包装：主源与 AKShare 兜底的
    返回结构必须能被 ``AppRefresh._index_belong_items`` 无差别互换，改签名
    会连带改所有调用方与打桩。list 子类让 ``if items`` / ``len(items)`` /
    迭代 / ``== [ ... ]`` 全部保持原语义，只多一个**附加**计数；不需要它的
    调用方（AKShare 兜底返回普通 list）用 ``getattr(items, "dropped", 0)``
    取 0 即可，DataAPI 不反向依赖 App。
    """

    def __init__(self, items=(), dropped=0):
        super().__init__(items)
        self.dropped = int(dropped)


def fetch_index_members(index_code):
    """eltdx 7615 F10 取指数成分股 → ``[{"code": 6位, "market": "sh"/"sz"/"bj"}]``。

    返回结构与 ``AkshareAPI.fetch_index_cons`` **完全一致**，调用方可无差别
    互换；额外带 ``dropped`` 属性（被过滤/去重行数，见 ``IndexMemberItems``），
    供 App 层把「合法过滤」与「成分不全」区分开。
    market 直接来自服务端市场标记 N004（0=sz / 1=sh / 2=bj，见
    ``eltdx.f10.models.ID_TO_MARKET``），故不需要 AKShare 那条「中文交易所名
    → 前缀」映射。

    两处自检（AKShare 那条路没有）：
      · ``total``（服务端报告的样本数）与**实收行数** ``len(rows)`` 不一致 →
        抛异常，避免分页被截断时「少几十只」静默通过；
      · 代码非 6 位数字 / 重复 / market 不在 ``ELTDX_MARKETS`` 的行丢弃并告警
        （计进 ``dropped``）。本层**不推断市场** —— 推断是 App 层
        ``_infer_bare_code_market`` 的职责（DataAPI 不反向依赖 App），条数不足
        由调用方的期望条数校验兜住。

    ⚠ 判据必须是**原始行数**：拿过滤/去重后的条数比对 ``total``，会把「有一只
    票被过滤」误报成「分页被截断」，让该指数主源静默失效、退回兜底源。

    取数失败**抛异常**（与 fetch_pe_ttm_single 同语义，不静默返回 []），
    使调用方能区分「取数失败」与「该指数真的没有成分股」。
    """
    last_err = None
    for _attempt in range(1 + _INDEX_MEMBERS_RETRIES):
        try:
            table = _fetch_index_member_table(index_code)
        except Exception as e:              # noqa: BLE001 —— 失败由下方统一重试
            last_err = e
            continue
        rows = list(getattr(table, "rows", ()) or ())
        items = []
        seen = set()
        dropped = 0
        for row in rows:
            code = (getattr(row, "code", None) or "").strip()
            market = (getattr(row, "market", None) or "").strip().lower()
            if len(code) != 6 or not code.isdigit() or code in seen:
                dropped += 1
                continue
            if market not in ELTDX_MARKETS:
                dropped += 1
                continue
            seen.add(code)
            items.append({"code": code, "market": market})
        total = getattr(table, "total", None)
        if total is not None and len(rows) != total:
            raise RuntimeError(
                f"分页不完整: 服务端 total={total}, 实收 {len(rows)} 行")
        if dropped:
            log.warning("[指数成分] %s 丢弃 %d 行（非6位代码/重复/market 表外），"
                        "实收 %d 只（服务端 total=%s）",
                        index_code, dropped, len(items), total)
        return IndexMemberItems(items, dropped)
    raise RuntimeError(f"[指数成分] {index_code} 取数失败: {last_err}")
