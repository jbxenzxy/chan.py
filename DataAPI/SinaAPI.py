# -*- coding: utf-8 -*-
"""
DataAPI/SinaAPI.py —— 新浪财经数据源适配器
=========================================================================
收口「新浪财经行情接口」（hq.sinajs.cn/list=）的数据获取与字段解析：
  - A股股票名称（字段 [0]）

调用方（AppRefresh）只做「拼参 → 调 SinaAPI → 缓存」，
不直连新浪接口、不解析字段。单向依赖：App → SinaAPI。
与 ElTdxAPI / AkshareAPI / TxAPI 同为数据源抽象单轨化的一个收口点。
"""
import logging
import time

log = logging.getLogger(__name__)

# 新浪行情接口地址（支持一次批量查询多只，逗号分隔）
_SINA_BASE = "http://hq.sinajs.cn/list="

# 新浪行情接口的市场前缀（bj 无 hq_str_ 记录，请求后被自然跳过）
_SINA_MARKETS = ("sh", "sz", "bj")


def _normalize_sina_pair(pair):
    """把调用方传入的 (bare_code, market) 归一到确定顺序，容忍两种写法。

    契约：mkt_code_pairs 的每一项都是 (bare_code, market)，如 ("600519", "sh")。
    **但顺序写反的代价极大**：本模块历史上把顺序解反，拼出 `600519sh` 这种非法
    list= 参数，而新浪对这类**畸形参数**返回 HTTP 200 + `hq_str_sys_auth="FAILED"`
    —— 既不抛异常、也没有任何日志，5000+ 只 A 股名称被静默全部丢弃，最终表现为
    「刷新后股票名变成代码、拼音搜不到」。故此处显式归一，两种顺序都能正确工作。

    注意区分两种「拿不到名称」：
      - `hq_str_sys_auth="FAILED"`：list= 参数结构非法（如 600519sh）或鉴权未通过；
      - 格式合法但新浪无该代码行情（如 `sh999999`）→ HTTP 200 + `hq_str_sh999999=""`
        空串，这是正常现象（不是拼参错误），不可与 FAILED 混为一谈。
    """
    a, b = str(pair[0]).strip().lower(), str(pair[1]).strip().lower()
    if a in _SINA_MARKETS and b not in _SINA_MARKETS:
        return b, a                      # 调用方写成了 (market, code)
    return a, b


def fetch_a_names(mkt_code_pairs, batch_size=50, timeout=15, interval=0.3):
    """新浪财经行情接口批量获取 A股股票名称（字段 [0]）。

    mkt_code_pairs: list[(bare_code, market)]，market ∈ {sh, sz}；
    新浪仅 sh/sz 有 hq_str_ 记录，bj 无对应记录时自然跳过。
    interval: 相邻批次间的间隔秒数（新浪对高频访问有限流，0 表示不节流）。
    返回 {(market+code): 名称}；网络 / 解析失败自动跳过该条，空数据返回 {}。
    返回为 GBK 编码，须显式解码。与 TxAPI.fetch_hk_names 的返回形态一致（market+code）。

    整批无有效返回时分三级留痕：
      - 有批次返回 hq_str_sys_auth="FAILED" → WARNING（参数畸形/鉴权，提示核查拼参）；
      - 有批次请求异常（网络/HTTP 错误）→ WARNING（接口可用性）；
      - 其余只有空行情串 → INFO（代码格式正确但新浪无行情，如通达信 99xxxx 内部指数）。
    部分批次无有效返回（其余批次成功）同样留痕：含 FAILED/请求异常 → WARNING，
    仅部分批次空行情 → INFO。
    """
    if not mkt_code_pairs:
        return {}
    import urllib.request
    result = {}
    total = len(mkt_code_pairs)
    batch_count = 0
    empty_batches = 0
    pure_empty_batches = 0
    auth_failed_batches = 0
    error_batches = 0
    last_error = ""
    requested_sample = []
    for i in range(0, total, batch_size):
        batch = [_normalize_sina_pair(p) for p in mkt_code_pairs[i:i + batch_size]]
        batch_num = i // batch_size + 1
        batch_count += 1
        parsed_here = 0
        batch_auth_failed = False
        batch_request_failed = False
        requested_codes = [f"{market}{code}" for code, market in batch]
        if len(requested_sample) < 5:
            requested_sample.extend(requested_codes[:5 - len(requested_sample)])
        try:
            codes_str = ",".join(requested_codes)
            url = _SINA_BASE + codes_str
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://finance.sina.com.cn/",
            })
            resp = urllib.request.urlopen(req, timeout=timeout)
            content = resp.read().decode("gbk", errors="ignore")
            if 'sys_auth="FAILED"' in content:
                auth_failed_batches += 1
                batch_auth_failed = True
            for line in content.strip().split("\n"):
                line = line.strip()
                if not line or "=" not in line:
                    continue
                var_part, val_part = line.split("=", 1)
                val_part = val_part.strip().strip('"').strip(";").strip('"')
                if not val_part:
                    continue
                var_name = var_part.strip().replace("var ", "")
                # 形如 hq_str_sh600519="贵州茅台,..."
                for mkt_prefix in ("sh", "sz"):
                    marker = f"hq_str_{mkt_prefix}"
                    if var_name.startswith(marker):
                        bare_code = var_name[len(marker):]
                        fields = val_part.split(",")
                        if fields:
                            name = fields[0].strip()  # 股票名称在第 1 个字段
                            if name:
                                result[mkt_prefix + bare_code] = name
                                parsed_here += 1
                        break
        except Exception as e:
            error_batches += 1
            batch_request_failed = True
            last_error = f"{type(e).__name__}: {e}"
            log.info(f"[股名刷新] 新浪A股批次{batch_num}失败: {e}")
        if parsed_here == 0:
            empty_batches += 1
            if not batch_auth_failed and not batch_request_failed:
                pure_empty_batches += 1
        if interval and i + batch_size < total:
            time.sleep(interval)
    if batch_count and empty_batches == batch_count:
        if auth_failed_batches:
            extra_parts = []
            if error_batches:
                extra_parts.append(f"{error_batches} 批请求异常（最后错误: {last_error}）")
            if pure_empty_batches:
                extra_parts.append(f"{pure_empty_batches} 批无行情记录")
            extra_err = ("；另有 " + "、".join(extra_parts)) if extra_parts else ""
            log.warning(
                f"[股名刷新] 新浪A股 {batch_count} 批全部无有效返回（共请求 {total} 只）"
                f' —— {auth_failed_batches} 批返回 hq_str_sys_auth="FAILED"'
                f"（HTTP 200 的 list= 参数畸形或鉴权未通过，如顺序写反的 600519sh），"
                f"请核查 SinaAPI 拼参顺序 / Referer{extra_err}；"
                f'注：格式合法但新浪无行情的代码只返回空串 hq_str_xxx=""，不会出现 FAILED')
        elif error_batches:
            extra_empty = f"；另有 {pure_empty_batches} 批无行情记录" if pure_empty_batches else ""
            log.warning(
                f"[股名刷新] 新浪A股 {batch_count} 批全部无有效返回（共请求 {total} 只）"
                f" —— {error_batches} 批请求异常（最后错误: {last_error}），"
                f"请核查网络或新浪接口可用性{extra_empty}")
        else:
            sample = ", ".join(requested_sample)
            log.info(
                f"[股名刷新] 新浪A股 {batch_count} 批均无行情记录（共请求 {total} 只，"
                f"如 {sample}） —— 拼参与鉴权正常，代码格式合法但新浪无行情"
                f"（如通达信 99xxxx 内部指数），已跳过")
    elif auth_failed_batches or error_batches or pure_empty_batches:
        # 部分批次无有效返回：只统计整批全空会漏掉混合场景（如 1 批 FAILED + 其余成功），
        # 含 FAILED/请求异常 → WARNING；仅部分批次新浪无行情 → INFO。
        # 三类计数互斥：FAILED/异常批不再重复计入「无行情记录」
        detail = []
        if auth_failed_batches:
            detail.append(f'{auth_failed_batches} 批返回 hq_str_sys_auth="FAILED"'
                          f"（list= 参数畸形或鉴权未通过）")
        if error_batches:
            detail.append(f"{error_batches} 批请求异常（最后错误: {last_error}）")
        if pure_empty_batches:
            detail.append(f"{pure_empty_batches} 批无行情记录")
        log_fn = log.warning if (auth_failed_batches or error_batches) else log.info
        log_fn(
            f"[股名刷新] 新浪A股部分批次无有效返回（共 {batch_count} 批，"
            f"请求 {total} 只，已取回 {len(result)} 只名称） —— " + "；".join(detail))
    return result