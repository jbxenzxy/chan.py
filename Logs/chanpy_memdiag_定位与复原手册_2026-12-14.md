# chan.py MemoryError 定位与复原手册（MEMDIAG 埋点）

> 适用代码：`custom-dev` 提交 `de5df39`（2026-12-14 15:44，6 文件 +431/−17，门禁 213/213）
> 定位对象：打开期货 IF 合约自动运行数小时后 `WARNING [警告] 异常: MemoryError:` + Web 页面黑屏
> 本文取代 `MEMDIAG_说明.md` 的 **§收集** 与 **§复原** 两节；`MEMDIAG_说明.md` 仍保留安装步骤与原始设计意图
> 行号一律基于 `de5df39`，**只作提示**；真正可靠的是本文给的 grep 关键字与函数锚点

---

## 0. 三十秒版：又出问题时做三件事

| 步骤 | 动作 | 产出 |
|---|---|---|
| 1 | 复制 `D:\CChan\Logs\memdiag_<pid>_<YYYYMMDD>.log` | 内存曲线 + init 三段 + 异常栈 |
| 2 | 把控制台输出另存为 `D:\CChan\Logs\console_<日期>.txt` | 15 处 `exc_info` 的完整栈（**主日志不落盘，见 §2.1**） |
| 3 | 一句话现场：崩溃距打开 IF 多久 / 是否黑屏 / 有无切合约·切周期·开双窗 | 判读的前提 |

三样一起发。缺第 3 条也能查，但会多绕一圈。

---

## 1. 现在到底加了什么（改动总账 · 复原就照这张表）

### 1.1 逐文件清单

| 文件 | 性质 | 锚点（grep 用） | 数量 | 复原动作 |
|---|---|---|---|---|
| `App/AppMemDiag.py` | **新增** 365 行，纯观测模块 | 整个文件 | 1 | 直接删文件 |
| `App/AppSSE.py` | 导入 + 注释 + 调用点 | `_memdiag.` | **13 处** | 删 13 行 + 删 import 块 |
| `App/AppSSE.py` | 异常带栈 | `exc_info=True` | **15 处** | 见 §5.2：**建议保留** |
| `FrontAPI.py` | 启动埋点块（含 try/except 兜底） | `AppMemDiag` / `内存诊断` | 1 块（9 行） | 整块删除 |
| `App/AppData.py` | 异常带栈 | `exc_info=True` | 1 处 | 建议保留 |
| `App/AppScan.py` | 异常带栈 | `exc_info=True` | 1 处 | 建议保留 |
| `BuySellPoint/BSPointList.py` | `import traceback` + 补栈 | `print_exc` | 1 处（+1 行 import） | 建议保留 |

合计：**新增 1 文件 + 修改 5 文件**，`+431 / −17`（与提交一致）。

### 1.2 `App/AppSSE.py` 的 13 处调用点（精确分工）

| 行号 | 调用 | 作用 |
|---|---|---|
| 1060 | `conn_open()` | 单窗连接进入，`conn += 1` |
| 1061 | `mark("sse:enter")` | 连接开始（带 symbol/freq） |
| 1186 | `mark("sse:init_empty")` | `init_chan_symbol` 返回 None（无数据/网络） |
| 1193 | `mark("sse:init_built")` | **建链完成**（带 `klines=根数`；全程最大一次分配，实测 +48.8MB） |
| 1234 | `mark("sse:init_snapshot")` | **首屏快照构造完成**（带 `klines=kline_count`） |
| 1238 | `mark("sse:init_sent")` | **首帧真正写出**（`yield` 返回，说明没卡在发送） |
| 1248 | `dump("sse:init_snapshot_failed")` | 快照阶段异常，落栈 + 内存快照 |
| 1483 | `dump("sse:gen_exception")` | 单窗生成器外层异常，落栈 + 内存快照 |
| 1487 | `conn_close()` | 单窗 `finally`，`conn -= 1` |
| 1528 | `conn_open()` | 双窗连接进入 |
| 1529 | `mark("sse:dual_enter")` | 双窗连接开始 |
| 2067 | `dump("sse:dual_gen_exception")` | 双窗外层异常 |
| 2071 | `conn_close()` | 双窗 `finally` |

> ⚠️ 双窗路径**只有** `dual_enter` / `dump` / `conn_close`，**没有** init 三段（`init_built/snapshot/sent`）。双窗模式下"黑屏卡在哪一段"这一问答不出来，只能看 `dump`。

### 1.3 `AppMemDiag` 的公开接口（复原时只需确认这些名字全部消失）

`start()` `stop()` `mark(name, **kv)` `dump(reason, exc=None, **kv)` `conn_open()` `conn_close()` `mem()` `path()` `state()`；模块常量 `_state` / `_lock`；线程名 `memdiag`（daemon）。

---

## 2. 会产出什么（日志格式字典）

### 2.1 两个输出位置，别搞混

| 输出 | 位置 | 内容 | 是否落盘 |
|---|---|---|---|
| 埋点日志 | `D:\CChan\Logs\memdiag_<pid>_<YYYYMMDD>.log` | `HEAD` / `TICK` / `MARK` / `DUMP` | ✅ 每行写后 flush，被 `taskkill /F` 也不丢 |
| 应用主日志 | **只有 stdout**（`App/AppLog.py` 只挂 `StreamHandler(sys.stdout)`，无 `FileHandler`） | 15 处 `exc_info` 的栈、uvicorn/starlette 报错、tqsdk 的 `与 wss://…` | ❌ **必须自己存** |

> 更正一处旧说法：早前说"发应用日志末 200 行"——那份日志**没有文件**，只存在于控制台窗口。存法见 §0 第 2 步。

**控制台怎么存（下次复现直接用这个起法，一次就有全文）**
```bat
cd /d D:\CChan
set PYTHONIOENCODING=utf-8
.venv\Scripts\python.exe FrontAPI.py > Logs\console_20261214.txt 2>&1
```
`logging.StreamHandler` 每条记录后都 flush，所以之后被 `taskkill /F` 杀掉也不丢最后几行。若崩溃时窗口还开着，也可以：窗口内鼠标选中 → `Ctrl+C` → 粘进 txt。

**怎么确认拿的是"那一次"的文件**
1. 控制台里那行 `[信息] 内存诊断日志: D:\CChan\Logs\memdiag_<pid>_<日期>.log` 就是路径本体；
2. 文件首行 `MEMDIAG HEAD pid=…` 的 pid 要与控制台那行一致；
3. `Logs\` 下可能有多个 pid 的文件，取 mtime 最接近崩溃时刻的那份。

同一 pid + 同一天是**追加**；重启进程 = 新 pid = 新文件，旧文件不覆盖。

### 2.2 四种行的字段

**HEAD**（进程启动写一次）
```
MEMDIAG HEAD pid=1234 py=3.14.7 log=D:\CChan\Logs\memdiag_1234_20261214.log
```

**TICK**（常态 60s 一行；`rss ≥ 1200MB` 或 `syscommit ≥ 90%` 时缩到 5s）
```
MEMDIAG TICK up=182.3m conn=1 rss=266.3MB commit=702.4MB peak=310.2MB | sysavail=2.94GB syscommit=29.8/31.48GB(95%) thr=12 blocks=812344
```
> 上面这行只示意字段顺序与格式，**数值不是实测值**（`peak` 是提交峰值，正常应 ≥ 当前 `commit`）。

| 字段 | 含义 | 判读价值 |
|---|---|---|
| `up` | 进程启动至今分钟数 | 对上"跑了几小时" |
| `conn` | **当前** SSE 连接数（见 §4.1 的假阳性坑） | 重连风暴 / 残留连接 |
| `rss` | 工作集 | 看得见的那部分 |
| `commit` | 进程提交量（Windows PagefileUsage） | **MemoryError 真正卡的量**，常是 rss 的 2~6 倍 |
| `peak` | 进程提交峰值 | 历史最高，判断是否曾经逼近极限 |
| `sysavail` | 系统物理可用 | 进程外压力的第一个指标 |
| `syscommit` | 系统提交 已用/上限 (百分比) | 进程外压力的**直接**指标 |
| `thr` / `blocks` | 线程数 / Python 已分配块数 | 线程泄漏、对象泄漏 |

> `priv` 已采集进 `mem()`，但 `_fmt()` 不输出——日志里看不到，别找。

**MARK**（事件点，自动带"距上个事件"的差值）
```
MEMDIAG MARK sse:init_built          up=12.3m conn=1 dt=5.20s d_rss=+48.8MB rss=153.3MB commit=... | ... symbol=KQ.m@CFFEX.IF klines=10000
```
`dt` = 距上一个 MARK 的秒数；`d_rss` = RSS 差值。

**DUMP**（只在前三种失败时写）
```
============================================================================================
MEMDIAG DUMP reason=sse:init_snapshot_failed t=2026-12-14 15:44:26 up=61.2m conn=1 conn_peak=1 symbol=...
MEMDIAG DUMP rss=... commit=... peak=... | sysavail=... syscommit=...
MEMDIAG DUMP exc=MemoryError:
<完整 traceback，直到 AppSSE.py 的具体行号>
============================================================================================
```
`reason` 只有三种：`sse:init_snapshot_failed` / `sse:gen_exception` / `sse:dual_gen_exception`。

---

## 3. 判读决策树（三问三答）

### Q1 内存是"自身上涨"还是"外面没余量"？——看崩溃前 30 分钟的 TICK

| 现象 | 结论 | 下一步 |
|---|---|---|
| `commit` 单调上升，`d` 稳定为正（如 +2~5MB/min） | 自身在缓涨（泄漏或缓存只增不裁） | 用 MARK 段找增长点，定位到具体阶段 |
| `commit` 平，但 `syscommit` 逼近 100% / `sysavail` 走低 | **进程外压力**，与 chan.py 无关 | 查同时段谁在吃内存（浏览器/其他 Python/微信），不改本项目 |
| `commit` 与 `syscommit` 同步上升 | 自身涨 + 外部也紧 | 先按"自身涨"处理 |

**基准值**（本机实测，10000 根、15s、单窗）：稳态 `rss ≈ 263~267MB`；`commit` 通常显著大于 `rss`（Windows PagefileUsage 含已提交未驻留的 arena，量级 2~6 倍），所以两个都要看、别只看 rss。阶段性增量：建链 **+48.8MB**、首屏快照 **+23.2MB**、单帧序列化瞬时 **+17.4MB** ⇒ 一次 init 约需 **75MB 余量**，一帧稳态推送约需 **55MB 余量**。`peak` 明显高于这些数，说明进程曾经被推得更高。

### Q2 黑屏卡在哪一段？——看 init 三段是否齐全

| 日志形态 | 含义 | 下一步 |
|---|---|---|
| 有 `init_built`，无 `init_snapshot` | 快照算不出来 | 看有没有 `init_snapshot_failed` 的 DUMP 栈 |
| 有 `init_snapshot`，无 `init_sent` | **卡在发送**（客户端不读/背压停滞） | 查浏览器标签是否在后台、是否长连接被限流 |
| 三段都无，只有 `sse:enter` | 建链阶段就失败（含 `TqApi` 创建） | 看主日志里 `CTqSdkSession`/`connect` 附近的栈 |
| 有 `init_empty` | `init_chan_symbol` 返回 None | 网络/数据源问题，不是内存 |
| 完全没有 `sse:enter` | 埋点没生效或请求没进来 | 确认启动路径（§4.6）+ 端口 |

### Q3 是不是前端重连风暴？

- `conn` 反复 0→1→0，且 `sse:enter` 密集（间隔 ≈3s）⇒ EventSource 自动重连风暴（无退避）。这也解释了"连续两行一模一样的报错"——每次重连都在同一处失败。
- `conn` 只增不减 ⇒ 先读 §4.1，别急着当"残留连接"。

---

## 4. 已知坑（判读时会骗你的六条）

### 4.1 `conn` 会假阳性（唯一已知缺陷，本次决定不改）
`conn_open()` 在 `try` **之外**（`App/AppSSE.py :: _sse_single_gen`：`_memdiag.conn_open()` 在函数前段，`try` 在其后），中间是 `CTqSdkSession()`（`TqSdkCSSESource.py` 的 `__init__`：4 个 dict + 2 把 Lock + 1 个 Event + 注册表加锁）。内存见底时它**可能**抛；一旦抛在这里，`finally` 的 `conn_close()` 不会执行 ⇒ `conn` 永久 +1。
**辨伪**：`conn` 涨的时候，先在主日志搜 `连接异常`、在控制台搜 `CTqSdkSession` 的栈——有栈就是假阳性，直接按栈定案。

### 4.2 `与 wss://free-api.shinnytech.com/... 的网络连接已建立` 的位置不能用来定步骤
它是 tqsdk 独立线程的裸 `print`（`TqSdkCSSESource.py` 里改写过 `TqApi._print`），会插在任意位置。实测常见顺序：`⓪ 连接天勤 耗时 5.2s` 先出，这行**后**出。

### 4.3 `MARK` 的段差只算 `d_rss`，不算 `d_commit`
而文档的论点是"commit 才是卡 MemoryError 的量"。看 MARK 时要读**绝对** `commit`，别见 `d_rss=+0.0MB` 就判"没涨"。

### 4.4 `psutil` 未进 `requirements.txt`
当前 venv 里有 7.2.2，属"偶然可用"。换环境后 `commit` / `peak` / `thr` 会变 0，只剩 `syscommit`（走 ctypes，不受影响）。真变成常驻监控时要把 psutil 补进 requirements。

### 4.5 本机 `syscommit` 常驻 90%+
所以 `high_commit_pct=90` 会长期命中 ⇒ 全程 5s 采样（约 2MB/天）。**这是预期行为**，不是异常。

### 4.6 埋点只在 `FrontAPI.py` 的 `__main__` 块启动
`start()`（`App/AppMemDiag.py :: start`）在 `FrontAPI.py :: __main__` 的 `if __name__ == "__main__":` 块内。真实三条入口都走这里：PyCharm `Python.FrontAPI`、`Script/ChanPy.exe`（`entry=FrontAPI.py`）、`python FrontAPI.py`。
**唯一会漏**：手敲 `uvicorn FrontAPI:app`（`app` 是 `FrontAPI.py :: app` 的模块级对象）⇒ 只有 `MARK`、没有 `TICK`。看到日志里一行 `TICK` 都没有，就先怀疑启动方式。

---

## 5. 复原步骤（问题解决之后）

### 5.1 判定可以复原的前提
根因已经写进结论（是自身上涨 / 进程外压力 / 背压停滞之一），且不再需要这份曲线。**日志文件本身是证据，别删**。

### 5.2 分两类处理

**A 类：建议永久保留**（纯粹的可观测性提升，不改变行为，共 18 处）
```bash
# 17 处 exc_info=True：App/AppSSE.py ×15、App/AppData.py ×1、App/AppScan.py ×1
# 1 处补栈：BuySellPoint/BSPointList.py 的 traceback.print_exc()（含 :2 的 import traceback）
```
理由：这类改动把"只有类型名和空消息"变成"有栈"。MemoryError 之后仍然会遇到别的异常吞栈，留着没有成本。

**B 类：纯埋点，可整体摘除**
```bash
# 1) 删文件
rm App/AppMemDiag.py                            # Windows: del App\AppMemDiag.py

# 2) 删 App/AppSSE.py 的 13 处调用 + import 块
#    锚点：_memdiag.  ；import 块 = "from App import AppMemDiag as _memdiag" 及上方 4 行注释
# 3) 删 FrontAPI.py 的启动块（锚点：AppMemDiag / 内存诊断，共 9 行，含 try/except）
```

### 5.3 复原后的验证（缺一不可）

| 检查 | 命令 | 期望 |
|---|---|---|
| 残留零命中 | `grep -rn "AppMemDiag\|_memdiag" App/ FrontAPI.py BuySellPoint/` | 无输出 |
| 无新符号 | `grep -rn "MEMDIAG" App/ FrontAPI.py` | 无输出 |
| 门禁 | `python Test/run_all.py` | `213 项全通过，rc=0` |
| 线程无残留 | 起服务后看 TICK 不再出现、`thr` 不进日志 | — |

---

## 6. 明确"没有做"的事（避免以后误以为做过）

以下四项都在讨论过之后**刻意没有改**，因为根因未定，改了就是猜：

| 候选修法 | 为什么不改 |
|---|---|
| tick 帧限速（300~500ms 合并） | 背压已证实存在（uvicorn `send()` 首行 `await drain()`），慢客户端不会堆积内存 |
| lookback 从 10000 降到 2000~3000 | 只是把峰值按比例降，与"为什么几小时后见底"无关 |
| 序列化降级 / 分块 | 同上；先要知道是不是这条路 |
| 线程模型改动 | 无任何证据指向线程/连接泄漏（10 轮建关 chan 稳态 +0.00MB） |

**改代码的验收口径（下次动业务代码必须照此）**：用 `probe_leak_loop.py --cap-mb` 二分出崩溃阈值 **C\***（当前基线：cap=200MB 时第 0 帧必崩，栈在 `_sse_frame` 的 `json.dumps`）。改后用同一脚本同一组 cap 复测，**C\* 上移 = 改对了，不动 = 没改对**。禁止用"跑两天没报错"当验收。

---

## 7. 已排除的三条路（省得重走）

| 假设 | 实验 | 结果 |
|---|---|---|
| 慢客户端导致服务端堆积 | `probe_backpressure.py`（slow 停读 / fast 全速，2.6MB 帧） | **排除**：slow 组 3 帧 / 7.8MB 后停滞 90s，RSS 恒 9.2MB |
| 每帧引用泄漏 | `probe_leak_loop.py` 600 次 × 2 轮 + tracemalloc 快照 diff | **排除**：traced +0.010MB/600 次（≈17B/次，噪声） |
| 会话泄漏（重连/切合约/切周期） | `probe_session_leak.py` 10 轮建→用→关 chan | **排除**：`chan_alive=False`，稳态 +0.00MB/轮 |
| 单帧瞬时峰值（正结论） | `probe_frame_peak.py` | 一帧 2.04MB 输出需 **+17.4MB** 瞬时堆（5× 放大） |

---

## 8. 相关文件索引（工作区，不随包交付）

| 文件 | 用途 |
|---|---|
| `probe_backpressure.py` | 背压 A/B（已跑，结论见 §7） |
| `probe_leak_loop.py` | 循环泄漏 + `--cap-mb` 崩溃阈值 C\* |
| `probe_session_leak.py` | 会话级泄漏（建/关 chan） |
| `probe_frame_peak.py` | 单帧序列化瞬时峰值 |
| `probe_sse_rate.py` / `probe_sse_mem.py` / `probe_sse_trace.py` | 真实天勤帧率/内存/被吞异常的栈 |
| `probe_sse_longrun.py` | 长跑基线，**未跑通**（收盘后 `wait_update` 不出帧，需开盘时段） |
| `verify_review_claims.py` / `verify_review_ast.py` | 复核 `de5df39` 与交付是否一致（内容 md5、AST 符号集） |
| `chanpy_sse_memoryerror_分析_2026-12-14.md` | 前期分析与勘误（含被推翻的结论，别当现状读） |

---

## 9. 一句话交接

埋点已经装好并随 `de5df39` 上线，**只观测不改行为**；下次崩了按 §0 收三样东西，按 §3 三问定方向，按 §4 六坑辨伪；结论落地后用 §5 摘除 B 类、保留 A 类。
