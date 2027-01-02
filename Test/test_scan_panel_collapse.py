# -*- coding: utf-8 -*-
"""「扫描结果面板」收起交互契约（2026-10-13 需求）
====================================================================
需求（用户指定）：
  ⑴ 面板**展开**时，鼠标点在 **K 线绘图区 / 指标绘图区** ≡ 点「-」最小化面板；
     范围经用户拍板：只认绘图区，#chart-container 之外的顶部工具栏按钮等区域不响应。
  ⑵ 面板**最小化**后只剩「+」恢复键 —— × 只在展开态提供（关闭会清后端扫描缓存，
     属不可逆动作，收起后误点代价高）。
  附加（同轮确认）：Esc ≡ 最小化（逐层收起的最末层）；扫描中 × 灰化 + title 说明原因。

实现（Frontend/app.js / app.html / app.css）：
  · `_applyScanMinimized(min)` = 最小化/恢复的**唯一 DOM 写入点**，按钮 / 点绘图区 /
    Esc 三处都走它（按钮图标与 title 恒跟状态一致）；
  · `#chart-container` 上的 document mousedown 监听：未展开 / 已最小化一律 return（幂等，
    不能复用 toggle —— 否则最小化态点绘图区会把面板又弹开）；**只观察不拦截**
    （不 preventDefault / stopPropagation）；用 mousedown 而非 click（面板内按下、
    面板外松开时 click 的 target 是公共祖先，会被误判）；
  · `_setScanRunning(v)` = 扫描运行态的**唯一写入点**（原 8 处裸赋值收敛），同步
    × 的禁用态（扫描中 closeScanPanel 直接 return，灰化消除「点了没反应」）；
  · Esc 逐层收起：设置抽屉 → 扫描模式对话框 → 区间选择 → 面板最小化（一次一层）。

三层守护
--------------------------------------------------------------------
 [静态]  app.html / app.css / app.js 的结构与计数契约（唯一写入点、幂等 guard、
         不拦截、判定锚点唯一、window 面零新增 —— 防 test_phase6_guards 白名单红）；
 [状态机] 「保存到自选」按钮：进入保存 → 可取消 → finish() 复位三行。静态层钉
         唯一状态变量与三处出口，行为层（node 桩 DOM/fetch/定时器）跑真实函数体，
         验取消 / 成功 / 失败 / 失败态重入拒绝（P2-1）/ 旧收尾不覆盖新请求；
 [真渲染] 无头 Chrome 打开真实页面：真点绘图区 / 面板内 / 顶部按钮 / Esc，
         断言 minimized 状态迁移 + 最小化态 × 的 computed display === 'none'
         + 禁用态样式生效 + 事件未被吞（容器 mousedown 计数）。
         浏览器不在位时降级 SKIP（静态层已覆盖）。

跑法：python Test/test_scan_panel_collapse.py（退出码 0/1 即判决）
"""
import functools
import glob
import http.server
import io
import json
import os
import re
import subprocess
import sys
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
APPJS = os.path.join(ROOT, "Frontend", "app.js")
APPHTML = os.path.join(ROOT, "Frontend", "app.html")
APPCSS = os.path.join(ROOT, "Frontend", "app.css")
FRONTEND_DIR = os.path.join(ROOT, "Frontend")

_OK = []


def check(name, cond, detail=""):
    _OK.append(bool(cond))
    print(("  [PASS] " if cond else "  [FAIL] ") + name +
          ("" if cond else "  —— " + str(detail)[:260]))
    return cond


def _read(p):
    """行尾归一化：镜像（git archive，LF）与工作树（CRLF）都能跑。"""
    return io.open(p, encoding="utf-8").read().replace("\r\n", "\n")


def _slice(text, start_marker, end_marker="});"):
    """取 [start_marker, 其后首个 end_marker] 的片段（取不到返回空串）。"""
    i = text.find(start_marker)
    if i < 0:
        return ""
    j = text.find(end_marker, i)
    return text[i:j] if j > 0 else ""


# 「保存到自选」状态机的行为级探针：把 app.js 里**真实**的
 # `updateScanSaveBtn` / `saveScanToZxg` 两函数体灌进 node，桩掉 DOM / fetch /
# 定时器 / AbortController，跑「进入 → 取消 → 复位」「守卫」「成功」「失败」
# 「失败态重入拒绝」「旧收尾不覆盖新请求」。
# 静态断言只能防删除（删一行 `_scanSaving = false;` 会红），防不住语义回退
# （例如把 finish() 改成只在成功分支调用、或去掉保存中的 return 守卫、或让
# catch 立即交回 onclick 重开并发请求 —— P2-1 的原始缺陷形态）。
_SAVE_NODE = r'''
const fs = require("fs");
const file = process.argv[process.argv.length - 1];
const src = fs.readFileSync(file, "utf8").replace(/\r\n/g, "\n");
const i = src.indexOf("var _scanSaving = false;");
const j = src.indexOf("// 扫描运行态的", i);
if (i < 0 || j < 0) {
  console.log("  FAIL 锚点丢失（_scanSaving 声明 / 扫描运行态注释）");
  process.exit(1);
}
const block = src.slice(i, j);

let fails = 0;
function assert(cond, msg) {
  console.log((cond ? "  PASS " : "  FAIL ") + msg);
  if (!cond) { fails++; }
}

const timers = [];
let tid = 0;
function st(fn, ms) { timers.push({ id: ++tid, fn: fn, ms: ms, dead: false }); return tid; }
function ct(id) { for (const t of timers) { if (t.id === id) { t.dead = true; } } }
function flush(ms) {
  timers.filter(t => !t.dead && t.ms === ms).forEach(t => { t.dead = true; t.fn(); });
}

const btn = { textContent: "", innerHTML: "", title: "", disabled: false,
              style: {}, onclick: null };
// 「保存到自选」备注文字对话框（2027-01-02 新增）的 DOM 桩
function mkClassList() {
  const s = {};
  return { add: function (k) { s[k] = true; }, remove: function (k) { delete s[k]; },
           contains: function (k) { return !!s[k]; } };
}
const noteDlg = { classList: mkClassList() };
const noteInput = { value: "", focused: false, focus: function () { this.focused = true; } };
const noteCnt = { textContent: "" };
const CHECKS = [{ value: "sz002523" }, { value: "sh600519" }];
const document = {
  querySelectorAll: function () { return CHECKS; },
  getElementById: function (id) {
    if (id === "ths-note-dialog") return noteDlg;
    if (id === "ths-note-input") return noteInput;
    if (id === "ths-note-count") return noteCnt;
    return btn;                       // scan-save-btn 及其余
  },
};
// 必须让 window === globalThis：真浏览器里 `window.updateScanSaveBtn = ...` 会
// 同时成为全局变量，于是 finish() 里的裸调用 `updateScanSaveBtn()` 能解析；
// 若把 window 做成普通对象，裸名就 ReferenceError（真浏览器行为差异）。
// 裸 setTimeout / clearTimeout / AbortController / fetch 仍解析到 factory 的
// **形参**（作用域链优先于 globalThis），桩不会被真实现顶掉。
const window = globalThis;
const ACs = [];
function FakeAC() { this.signal = { aborted: false }; this.aborted = false; ACs.push(this); }
FakeAC.prototype.abort = function () { this.aborted = true; this.signal.aborted = true; };
let pending = null;
let fetchCalls = 0;
function fakeFetch(url, opts) {
  fetchCalls += 1;
  return new Promise(function (resolve, reject) {
    pending = { url: url, opts: opts, resolve: resolve, reject: reject };
  });
}

const factory = new Function(
  "document", "window", "setTimeout", "clearTimeout", "AbortController",
  "fetch", "console", "encodeURIComponent",
  block + "\n;return { save: window.saveScanToZxg, update: window.updateScanSaveBtn," +
          " confirm: window.thsNoteDialogConfirm, cancel: window.thsNoteDialogCancel," +
          " keydown: window.thsNoteDialogKeydown, run: _doScanSave," +
          " isSaving: function () { return _scanSaving; } };");
const api = factory(document, window, st, ct, FakeAC, fakeFetch, console, encodeURIComponent);

async function tick() { await new Promise(function (r) { setImmediate(r); }); }

// 走完整弹框流程：点保存（弹框）→ 填文字 → 确定
function startSave(note) {
  api.save();
  noteInput.value = (note === undefined ? "" : note);
  api.confirm();
}

async function main() {
  // ── T0 备注对话框：点保存先弹框（不直接发请求）；取消 / Esc 不提交 ──
  api.save();
  assert(noteDlg.classList.contains("show") === true, "T0 点保存先弹备注对话框（.show）");
  assert(noteInput.value === "" && noteCnt.textContent.indexOf("已勾选 2 只") >= 0,
         "T0 对话框重置输入并显示已选只数，实得 " + JSON.stringify(noteCnt.textContent));
  assert(fetchCalls === 0 && api.isSaving() === false, "T0 确认前不发请求、不置保存中");
  api.cancel();
  assert(noteDlg.classList.contains("show") === false && fetchCalls === 0,
         "T0 取消：对话框关闭且不发请求");
  api.save();
  let pe0 = 0, se0 = 0;
  api.keydown({ key: "Escape", preventDefault: function () { pe0++; },
                stopPropagation: function () { se0++; } });
  assert(noteDlg.classList.contains("show") === false && pe0 === 1 && se0 === 1,
         "T0 输入框 Esc：关闭对话框并阻止冒泡（不误收其他层）");
  assert(fetchCalls === 0 && api.isSaving() === false, "T0 Esc 取消后无请求、未置保存中");

  // ── T1 进入保存态：Enter 确定 → 标志置位 / 文案 / 不置灰 / 点击改绑取消 / URL 带全部代码 ──
  api.save();
  let pe1 = 0;
  api.keydown({ key: "Enter", preventDefault: function () { pe1++; } });
  assert(pe1 === 1 && noteDlg.classList.contains("show") === false,
         "T1 输入框 Enter 触发确定并关闭对话框");
  assert(api.isSaving() === true, "T1 进入保存：_scanSaving = true");
  assert(btn.textContent === "保存中...（点此取消）",
         "T1 文案，实得 " + JSON.stringify(btn.textContent));
  assert(btn.disabled === false, "T1 保存中 disabled 必须 false（否则取消点不动）");
  assert(btn.onclick !== api.save, "T1 点击已改绑为取消（不再是 saveScanToZxg）");
  assert(!!pending && pending.url.indexOf("codes=sz002523%2Csh600519") > 0
         && pending.url.indexOf("note=") < 0,
         "T1 请求 URL 带全部勾选代码且空文字不带 note 参数，实得 " + (pending && pending.url));

  // ── T2 取消 → finish(1200) 复位 ──
  btn.onclick({ preventDefault: function () {} });
  assert(ACs.length === 1 && ACs[0].aborted === true, "T2 取消调用了 AbortController.abort()");
  assert(btn.textContent === "已取消保存", "T2 取消文案，实得 " + JSON.stringify(btn.textContent));
  assert(api.isSaving() === true, "T2 取消瞬间仍在收尾期，标志尚未复位");
  flush(1200);
  assert(api.isSaving() === false, "T2 finish(1200) 后 _scanSaving 复位为 false");
  assert(btn.onclick === api.save,
         "T2 finish 后 onclick 交回 saveScanToZxg（漏这步按钮永久停在取消分支）");
  assert(btn.disabled === false, "T2 finish 后 updateScanSaveBtn 恢复了 enabled");

  // ── T3 守卫：保存中 updateScanSaveBtn 不得抢写文案 ──
  // 同时钉「保存中再调 saveScanToZxg 不弹框、不发请求」（重入保护）
  startSave();
  const during = btn.textContent;
  const fcDuring = fetchCalls;
  api.save();
  assert(noteDlg.classList.contains("show") === false && fetchCalls === fcDuring,
         "T3 保存中重调 saveScanToZxg：不弹框、不发第二个请求");
  api.update();
  assert(btn.textContent === during, "T3 保存中 updateScanSaveBtn 直接 return，文案不被抢写");

  // ── T4 成功 → finish(2000) 复位 ──
  pending.resolve({ ok: true, status: 200, json: function () {
    return Promise.resolve({ tdx_saved: 2, ths_saved: 2, ths_msg: "ok" });
  } });
  await tick(); await tick(); await tick();
  assert(btn.innerHTML.indexOf("同花顺") >= 0, "T4 成功结果渲染了同花顺状态");
  assert(api.isSaving() === true, "T4 结果展示期仍在收尾（等 2000ms），标志未复位");
  flush(2000);
  assert(api.isSaving() === false, "T4 finish(2000) 后 _scanSaving 复位为 false");
  assert(btn.onclick === api.save, "T4 finish 后 onclick 交回 saveScanToZxg");

  // ── T5 失败 → finish(1500) 复位 ──
  startSave();
  pending.reject(new Error("boom"));
  await tick(); await tick(); await tick();
  assert(btn.textContent === "保存失败", "T5 失败文案，实得 " + JSON.stringify(btn.textContent));
  flush(1500);
  assert(api.isSaving() === false, "T5 finish(1500) 后 _scanSaving 复位为 false");
  assert(btn.onclick === api.save, "T5 finish 后 onclick 交回 saveScanToZxg");

  // ── T6 HTTP 500 必须走失败分支 ──
  // 后端 `App/AppScan.py::zxg_save` 的 except 分支回 **500 + {"error": ...}**，
  // 而 500 的 body 依然是合法 JSON：旧实现直接 `r.json()` 后就当成功数据渲染，
  // `tdx_saved` 取不到 → 显示「通达信： 已保存」，把整次失败显示成成功。
  // 这条只在真浏览器 E2E 里先被发现，这里补一条快测（E2E 依赖 Edge，慢）。
  startSave();
  pending.resolve({ ok: false, status: 500, json: function () {
    return Promise.resolve({ error: "boom500" });
  } });
  await tick(); await tick(); await tick();
  assert(btn.textContent === "保存失败",
         "T6 500 走失败分支，实得 " + JSON.stringify(btn.textContent));
  assert(String(btn.title).indexOf("boom500") >= 0,
         "T6 失败原因挂 title，实得 " + JSON.stringify(btn.title));
  flush(1500);
  assert(api.isSaving() === false, "T6 finish(1500) 后 _scanSaving 复位为 false");
  assert(btn.onclick === api.save, "T6 finish 后 onclick 交回 saveScanToZxg");

  // ── T7 500 且 body 不是 JSON（网关/反代常见）也必须判失败 ──
  startSave();
  pending.resolve({ ok: false, status: 502, json: function () {
    return Promise.reject(new SyntaxError("Unexpected token <"));
  } });
  await tick(); await tick(); await tick();
  assert(btn.textContent === "保存失败",
         "T7 非 JSON 的 5xx 仍判失败，实得 " + JSON.stringify(btn.textContent));
  assert(String(btn.title).indexOf("502") >= 0,
         "T7 title 退化为 HTTP 状态码，实得 " + JSON.stringify(btn.title));
  flush(1500);

  // ── T8 失败展示期（finish(1500) 未 flush）点击不得重入（P2-1）────────
  // 缺陷形态（2026-11-14 评审实测）：catch 立即交回 onclick，而 _scanSaving
  // 要等 finish(1500) 才清 ⇒ 1.5s 内再点 = 两个并发 POST + 新旧收尾互踩。
  startSave();
  pending.reject(new Error("boom"));
  await tick(); await tick(); await tick();
  assert(btn.textContent === "保存失败", "T8 前置：失败文案已显示");
  fetchCalls = 0;
  btn.onclick({ preventDefault: function () {} });   // 收尾期内用户再点
  assert(fetchCalls === 0, "T8 失败展示期点击不得打开第二个请求，实得 " + fetchCalls);
  assert(api.isSaving() === true, "T8 展示期 _scanSaving 仍为 true");
  assert(btn.textContent === "保存失败", "T8 展示期点击不改文案");
  flush(1500);
  assert(api.isSaving() === false && btn.onclick === api.save,
         "T8 finish(1500) 后正常复位、可重试");

  // ── T9 旧请求的 finish 定时器不得覆盖新请求（finish 请求 token）──────
  // 弹框流程下 UI 层在收尾期不可能重入（T3 的 _scanSaving 守卫拦住），故这里
  // 直接调 _doScanSave（未来若有别的调用方在收尾期发起新请求）验证 token 守卫。
  startSave();
  pending.reject(new Error("boom1"));
  await tick(); await tick(); await tick();   // 失败，finish(1500) 挂起
  api.run(["sz002523"], "");                  // 收尾期内直接发起第二个请求
  flush(1500);                                 // 旧请求的 finish 此时触发
  assert(api.isSaving() === true, "T9 旧 finish 不得清掉新请求的 _scanSaving");
  assert(btn.onclick !== api.save, "T9 旧 finish 不得把按钮交回 save（新请求仍绑取消）");
  assert(btn.textContent === "保存中...（点此取消）",
         "T9 新请求文案不被旧收尾覆写，实得 " + JSON.stringify(btn.textContent));
  pending.reject(new Error("boom2"));
  await tick(); await tick(); await tick();
  flush(1500);
  assert(api.isSaving() === false && btn.onclick === api.save,
         "T9 新请求自己的 finish 正常复位");

  // ── T10 备注文字：带 note 参数提交 → 后台任务轮询进度（running → done）──
  startSave("周线突破");
  assert(!!pending && pending.url.indexOf("note=" + encodeURIComponent("周线突破")) > 0,
         "T10 备注文字随保存请求提交，实得 " + (pending && pending.url));
  pending.resolve({ ok: true, status: 200, json: function () {
    return Promise.resolve({ tdx_saved: 2, ths_saved: 2, ths_msg: "ok",
                             note_started: true, note_error: "" });
  } });
  await tick(); await tick(); await tick();
  assert(btn.innerHTML.indexOf("同花顺") >= 0 && String(btn.title).indexOf("备注写入中") >= 0,
         "T10 保存成功后进入备注写入态（title 说明），实得 " + JSON.stringify(btn.title));
  assert(api.isSaving() === true && btn.onclick !== api.save,
         "T10 写备注期间保持保存中、点击无效（不可取消）");
  fetchCalls = 0;
  flush(800);                                  // setTimeout(pollNote, 800)
  await tick(); await tick();
  assert(fetchCalls === 1 && pending && pending.url === "/api/stocks/scan/save/zxg/note",
         "T10 轮询备注状态接口，实得 " + JSON.stringify(pending && pending.url));
  pending.resolve({ ok: true, status: 200, json: function () {
    return Promise.resolve({ state: "running", total: 2, done: 1, written: 1,
                             skipped: 0, failed: 0, errors: [] });
  } });
  await tick(); await tick(); await tick();
  assert(btn.textContent === "备注写入中 1/2 ...",
         "T10 进行中文案带进度，实得 " + JSON.stringify(btn.textContent));
  flush(1000);                                 // 下一次轮询
  await tick(); await tick();
  assert(fetchCalls === 2, "T10 每 1s 继续轮询，实得 " + fetchCalls);
  pending.resolve({ ok: true, status: 200, json: function () {
    return Promise.resolve({ state: "done", total: 2, done: 2, written: 1, skipped: 1,
                             failed: 0, errors: ["sz002523: 自选股列表里没有找到该代码"],
                             addition: "周线突破" });
  } });
  await tick(); await tick(); await tick();
  assert(btn.innerHTML.indexOf("备注") >= 0 && btn.innerHTML.indexOf("跳过") >= 0
         && btn.innerHTML.indexOf("同花顺") >= 0,
         "T10 完成后渲染备注汇总（写入/跳过，保留原保存结果），实得 " + btn.innerHTML);
  assert(String(btn.title).indexOf("没有找到") >= 0,
         "T10 跳过原因挂 title，实得 " + JSON.stringify(btn.title));
  assert(api.isSaving() === true, "T10 完成后仍在收尾（finish(3000)）");
  flush(3000);
  assert(api.isSaving() === false && btn.onclick === api.save,
         "T10 finish(3000) 后复位、可再次保存");

  // ── T10b 轮询期间后端重启（回 state=idle/total=0）：不得显示「已写入」──
  startSave("周线突破");
  pending.resolve({ ok: true, status: 200, json: function () {
    return Promise.resolve({ tdx_saved: 2, ths_saved: 2, ths_msg: "ok",
                             note_started: true, note_error: "" });
  } });
  await tick(); await tick(); await tick();
  fetchCalls = 0;
  flush(800);
  await tick(); await tick();
  assert(fetchCalls === 1 && pending && pending.url === "/api/stocks/scan/save/zxg/note",
         "T10b 轮询备注状态接口");
  pending.resolve({ ok: true, status: 200, json: function () {
    return Promise.resolve({ state: "idle", total: 0, done: 0, written: 0,
                             skipped: 0, failed: 0, errors: [], available: true });
  } });
  await tick(); await tick(); await tick();
  assert(btn.innerHTML.indexOf("进度查询异常") >= 0 && btn.innerHTML.indexOf("备注") >= 0,
         "T10b 后端重启回 idle：显示「进度查询异常」，实得 " + btn.innerHTML);
  assert(String(btn.title).indexOf("已写入") < 0 && String(btn.title).indexOf("重启") >= 0,
         "T10b title 不声称已写入、提示服务可能重启，实得 " + JSON.stringify(btn.title));
  flush(3000);
  assert(api.isSaving() === false && btn.onclick === api.save,
         "T10b finish(3000) 后复位");

  // ── T11 备注任务未启动（note_error）：保存结果照常显示，原因挂 title ──
  startSave("周线突破");
  pending.resolve({ ok: true, status: 200, json: function () {
    return Promise.resolve({ tdx_saved: 2, ths_saved: 2, ths_msg: "ok",
                             note_started: false,
                             note_error: "未检测到「同花顺 - 自选股」窗口" });
  } });
  await tick(); await tick(); await tick();
  assert(btn.innerHTML.indexOf("同花顺") >= 0 && String(btn.title).indexOf("备注未写入") >= 0
         && String(btn.title).indexOf("未检测到") >= 0,
         "T11 备注未启动：保存结果照常显示，原因挂 title，实得 " + JSON.stringify(btn.title));
  flush(2000);
  assert(api.isSaving() === false && btn.onclick === api.save,
         "T11 finish(2000) 后复位");

  process.exit(fails ? 1 : 0);
}
main();
'''


# ══════════════════════════════════════════════════════════════════════
# ① 静态契约（DOM / CSS / app.js）
# ══════════════════════════════════════════════════════════════════════
def part_static():
    print("══ ① 静态契约（html 结构 / css 形态 / js 唯一写入点与监听语义）══")
    html = _read(APPHTML)
    css = _read(APPCSS)
    js = _read(APPJS)

    # ── DOM：两颗键的接线与 title ────────────────────────────────────
    check("① 展开态「-」= toggleScanMinimize()，带 title",
          '<span class="scan-minimize" onclick="toggleScanMinimize()" '
          'title="最小化面板">-</span>' in html)
    check("①「×」= closeScanPanel()，带 title（禁用态 title 由 _setScanRunning 覆写）",
          '<span class="scan-close" onclick="closeScanPanel()" '
          'title="关闭面板">×</span>' in html)
    _hdr_right = _slice(html, '<span class="scan-header-right">', "</div>")
    check("① 两颗键同处 .scan-header-right（防被挪出 header 后 CSS 隐藏失效）",
          "scan-minimize" in _hdr_right and "scan-close" in _hdr_right)

    # ── CSS：最小化态无 × / 扫描中 × 灰化 ────────────────────────────
    check("① 最小化态隐藏 ×（只留 + 恢复键）",
          ".scan-panel.minimized .scan-close { display: none; }" in css)
    check("① 最小化态**仍然**隐藏 body（原有契约未被挤掉）",
          ".scan-panel.minimized .scan-body { display: none; }" in css)
    _dis = _slice(css, ".scan-close.disabled {", "}")
    check("① 禁用态：灰化 + not-allowed",
          "opacity" in _dis and "not-allowed" in _dis, _dis)
    check("① 禁用态 hover **不**转红（否则看起来仍可点）",
          ".scan-close.disabled:hover" in css)

    # ── js：最小化统一入口 ──────────────────────────────────────────
    check("② `_applyScanMinimized` 定义恰 1 处",
          js.count("function _applyScanMinimized(min) {") == 1)
    check("② `classList.toggle(\"minimized\"` 全文件恰 1 处（唯一 DOM 写入点，"
          "防在别处再写一份状态）",
          js.count('classList.toggle("minimized"') == 1,
          js.count('classList.toggle("minimized"'))
    check("② toggleScanMinimize 走统一入口（图标/title 恒同步）",
          "_applyScanMinimized(!panel.classList.contains(\"minimized\"))" in js)
    check("②「点绘图区」与「Esc」也走统一入口（共 1 定义 + 3 调用）",
          js.count("_applyScanMinimized(") == 4, js.count("_applyScanMinimized("))

    # ── js：绘图区监听（判定锚点 / 幂等 / 不拦截 / mousedown）─────────
    # 注意：app.js 里有多个 mousedown 监听（stats / amo 面板各一），必须从**本段注释**
    #   起切，否则会切到别人的监听块上（曾出现「在错误的片段里断言 → 假通过」）。
    _mdown = _slice(js, "// 面板**展开**时，在 K 线绘图区")
    check("② 绘图区监听存在且判定锚点 = #chart-container（唯一）",
          'closest("#chart-container")' in _mdown
          and js.count('closest("#chart-container")') == 1,
          js.count('closest("#chart-container")'))
    check("② 幂等 guard：未展开 return + 已最小化 return（不能复用 toggle）",
          'contains("show")' in _mdown and 'contains("minimized")' in _mdown, _mdown[:200])
    # 只扫**代码行**（注释里本来就写着「不 preventDefault / stopPropagation」，
    #   连注释一起扫会把这条契约本身判红）。
    _mdown_code = "\n".join(l for l in _mdown.split("\n")
                            if not l.strip().startswith("//"))
    check("② 只观察不拦截：监听块（代码行）内无 preventDefault / stopPropagation",
          "preventDefault" not in _mdown_code
          and "stopPropagation" not in _mdown_code, _mdown_code[:200])
    check("② 用 mousedown 而非 click（面板内按下→面板外松开时 click 会误判为绘图区）",
          'closest("#chart-container")' not in
          _slice(js, 'document.addEventListener("click", function(e) {'))

    # ── js：扫描运行态唯一写入点 + × 禁用同步 ────────────────────────
    check("② `_setScanRunning` 定义恰 1 处、调用 8 处（原 8 个裸赋值点全收敛）",
          js.count("function _setScanRunning(v) {") == 1
          and js.count("_setScanRunning(true);") == 1
          and js.count("_setScanRunning(false);") == 7,
          (js.count("_setScanRunning(true);"), js.count("_setScanRunning(false);")))
    _bare = re.findall(r"(?<!let )\b_scanRunning = (?:true|false);", js)
    check("② 模块内再无 `_scanRunning = true/false` 裸赋值（含声明行豁免）",
          not _bare, _bare)
    _setter = _slice(js, "function _setScanRunning(v) {", "\n        }")
    check("② 禁用态在 `_setScanRunning` 内同步（disabled class + title 双向）",
          'classList.toggle("disabled", !!v)' in _setter
          and "扫描中不可关闭" in _setter and "关闭面板" in _setter, _setter[:220])

    # ── js：Esc 逐层收起（顺序 + 每层 return）────────────────────────
    _esc = _slice(js, "document.addEventListener('keydown', function(e) {")
    check("② Esc 分支含扫描模式对话框层（scanModeDialogCancel）",
          "scanModeDialogCancel();" in _esc)
    check("② Esc 分支末层 = 面板最小化（不是关闭 —— 关闭会清缓存）",
          "_applyScanMinimized(true);" in _esc
          and "closeScanPanel();" not in _esc, _esc[-260:])
    _order = [_esc.find("closeBspSettings();"),
              _esc.find("scanModeDialogCancel();"),
              _esc.find("_rangeSelect.mode === 'SELECTED_A'"),
              _esc.find("_applyScanMinimized(true);")]
    check("② 层序 = 抽屉 → 对话框 → 区间选择 → 面板（一次 Esc 只收一层，各层 return）",
          _order == sorted(_order) and -1 not in _order, _order)
    _sel = _esc[_order[2]:_order[3]] if -1 not in _order else ""
    check("② 区间选择层带 return（否则同一次 Esc 会连收两层）",
          re.search(r"render\(\);\s*\n\s*return;", _sel) is not None, _sel[-160:])

    # ── window 面零新增（防 test_phase6_guards 白名单假红）───────────
    check("② 内部函数不挂 window（window 白名单不动）",
          "window._applyScanMinimized" not in js
          and "window._setScanRunning" not in js)

    # ── js：「保存到自选」按钮状态机（此前零护栏，P3-5 缺口）─────────
    # 改造前 `grep -rn _scanSaving Test/` = 0：删掉 finish() 的复位三行、或去掉
    # 保存中的 return 守卫，全量门禁仍全绿。此节钉四件事：
    #   ① 唯一状态变量 + 唯一写入点（防在别处再开一份标志）；
    #   ② 三个出口（取消 / 成功 / 失败）都走 finish()；
    #   ③ finish() 内三行复位齐全（漏「交回 onclick」，按钮会永久停在取消分支）；
    #   ④ 保存中不置 disabled（置了就点不动取消）。
    _si = js.find("var _scanSaving = false;")
    _sj = js.find("// 扫描运行态的", _si + 1) if _si >= 0 else -1
    _blk = js[_si:_sj] if _si >= 0 and _sj > _si else ""
    check("③ 保存状态机切片有效（两个锚点都在，防在整文件上空转假通过）",
          2000 < len(_blk) < 16000, len(_blk))
    check("③ `var _scanSaving = false;` 全文件恰 1 处（唯一状态变量）",
          js.count("var _scanSaving = false;") == 1,
          js.count("var _scanSaving = false;"))
    # 声明行本身含 `_scanSaving = false;` 子串，故用否定后顾排除（否则恒为 2）
    _w_true = len(re.findall(r"(?<!var )_scanSaving = true;", _blk))
    _w_false = len(re.findall(r"(?<!var )_scanSaving = false;", _blk))
    check("③ 声明之外 _scanSaving 只写 2 次：进入置 true、finish 置 false（各 1）",
          _w_true == 1 and _w_false == 1, (_w_true, _w_false))
    _fin = _slice(_blk, "function finish(delay) {", "\n            }")
    check("③ finish() 三行复位齐全：解绑取消 → 清标志 → 交回 updateScanSaveBtn",
          "btn.onclick = window.saveScanToZxg;" in _fin
          and "_scanSaving = false;" in _fin
          and "updateScanSaveBtn();" in _fin, _fin[:300])
    check("③ 三个出口都调 finish()：取消 1200 / 成功 2000 / 失败 1500（各 1 处）",
          _blk.count("finish(1200);") == 1 and _blk.count("finish(2000);") == 1
          and _blk.count("finish(1500);") == 1,
          (_blk.count("finish(1200);"), _blk.count("finish(2000);"),
           _blk.count("finish(1500);")))
    _upd = _slice(_blk, "window.updateScanSaveBtn = function() {", "\n        };")
    check("③ updateScanSaveBtn 首条守卫 `if (_scanSaving) return;`"
          "（保存中文案不被 onchange 抢写）",
          "if (_scanSaving) return;" in _upd, _upd[:220])
    _dis_on = _blk.find("btn.disabled = true;")
    _cancel_at = _blk.find("btn.onclick = function(ev) {")
    check("③ 唯一一处 `disabled = true` 落在取消分支内（保存中可点取消，不置灰）",
          0 <= _dis_on and 0 <= _cancel_at and _dis_on > _cancel_at,
          (_dis_on, _cancel_at))
    check("③ 取消链路可中断：AbortController + ctrl.abort() 都在（无 signal 时降级）",
          'var ctrl = (typeof AbortController === "function")' in _blk
          and "ctrl.abort();" in _blk and "ctrl ? ctrl.signal : undefined" in _blk)
    check("③ slowTimer 三个出口都 clear（防 4s 定时器在收尾后覆写文案）",
          _blk.count("clearTimeout(slowTimer);") == 3,
          _blk.count("clearTimeout(slowTimer);"))
    _catch = _slice(_blk, ".catch(function(err) {", "});")
    check("③ 失败分支不立即交回 onclick（统一由 finish(1500) 复位，P2-1 防回潮）",
          bool(_catch) and "window.saveScanToZxg" not in _catch
          and "preventDefault" in _catch, _catch[:240])
    check("③ finish/slowTimer 带请求 token（旧请求的收尾不得覆盖新请求）",
          _fin.count("seq !== _scanSaveSeq") == 1
          and _slice(_blk, "var slowTimer = setTimeout", "}, 4000);")
          .count("seq !== _scanSaveSeq") == 1,
          _fin[:240])

    # ── 备注文字对话框（2027-01-02）：点「保存到自选」先弹框，确认才提交 ──
    #   DOM：app.html 的 #ths-note-dialog / #ths-note-input，内联事件全是 window 桥；
    #   流程：saveScanToZxg 只收集代码 + 弹框（不 fetch）；确定 → _doScanSave(codes, note)；
    #   提交：note 非空才带 note 参数；note_started 后轮询进度接口，期间不可取消。
    check("③ 备注对话框 DOM：app.html 含 #ths-note-dialog / #ths-note-input 且内联事件走 window 桥",
          'id="ths-note-dialog"' in html and 'id="ths-note-input"' in html
          and 'onkeydown="thsNoteDialogKeydown(event)"' in html
          and html.count("thsNoteDialogConfirm()") >= 1
          and html.count("thsNoteDialogCancel()") >= 2)
    check("③ saveScanToZxg 只弹框不直接发请求；确认后才由 _doScanSave 提交",
          "window.thsNoteDialogConfirm = function()" in _blk
          and "_doScanSave(_scanSaveCodes.slice(), text)" in _blk
          and 'fetch("/api/stocks/scan/save/zxg?codes="' not in _blk
          and 'var saveUrl = "/api/stocks/scan/save/zxg?codes="' in _blk
          and 'if (note) { saveUrl += "&note="' in _blk,
          _blk[:200])
    check("③ 备注进度轮询：接口 /api/stocks/scan/save/zxg/note + 独立收尾 finish(3000)/finish(2500)",
          '"/api/stocks/scan/save/zxg/note"' in _blk
          and _blk.count("finish(3000);") == 2 and _blk.count("finish(2500);") == 1
          and 'ns.state !== "done"' in _blk and "进度查询异常" in _blk,
          (_blk.count("finish(3000);"), _blk.count("finish(2500);")))


# ══════════════════════════════════════════════════════════════════════
# ③ 保存到自选：状态机行为（node 桩；node 不在位降级 SKIP）
# ══════════════════════════════════════════════════════════════════════
def part_save_state():
    """「保存到自选」按钮状态机的行为级验证（node 桩 DOM / fetch / 定时器）。

    为什么不停在静态断言：静态层只能证明「某行文本还在」，证明不了状态机真的
    会把按钮交回来（例如把 finish() 只留在成功分支、或让 updateScanSaveBtn
    在保存中照样覆写文案）。这里跑的是 app.js 里的**函数体原文**，只换宿主 API。
    """
    print("══ ③ 保存到自选：状态机行为（进入 / 取消 / 守卫 / 成功 / 失败）══")
    try:
        proc = subprocess.run(
            ["node", "-e", _SAVE_NODE, APPJS],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=120)
    except FileNotFoundError:
        print("  [SKIP] node 不可用，行为级跳过（静态层 ③ 已覆盖结构与计数）")
        return
    except subprocess.TimeoutExpired:
        check("③ 保存按钮状态机行为（node 桩）", False, "node 执行超时（120s）")
        return
    out = (proc.stdout or "").strip()
    for line in out.splitlines():
        print("  " + line)      # node 侧自带 PASS/FAIL 前缀，缩进对齐本文件风格
    check("③ 保存按钮状态机行为：13 条路径全绿（T0~T11 + T10b）（node 桩，rc=0，含备注对话框/取消不提交/500/非 JSON 5xx/失败态重入/旧收尾不覆盖新请求/备注进度轮询）",
          proc.returncode == 0,
          "rc=%s，末段输出：%s" % (proc.returncode, out[-400:]))


# ══════════════════════════════════════════════════════════════════════
# ② 真渲染层（无头 Chrome；浏览器不在位降级 SKIP）
# ══════════════════════════════════════════════════════════════════════
SET_STATE = r"""
(args) => {
  const p = document.getElementById('scan-panel');
  // 用 != null 而不是 !== undefined：Python 侧 None 会被序列化成 JSON null，
  //   null !== undefined 为真 ⇒ 会把「不传的项」误当成 false 执行 toggle
  //   （曾实测：set_state(min=False) 顺手把 show 也 toggle 掉了，面板直接隐藏）。
  if (args.show != null) { p.classList.toggle('show', !!args.show); }
  if (args.min != null) { p.classList.toggle('minimized', !!args.min); }
  return { show: p.classList.contains('show'), min: p.classList.contains('minimized') };
}
"""

READ_STATE = r"""
() => {
  const p = document.getElementById('scan-panel');
  const btn = p.querySelector('.scan-minimize');
  return { show: p.classList.contains('show'),
           min: p.classList.contains('minimized'),
           icon: btn ? btn.textContent.trim() : '',
           title: btn ? btn.title : '',
           closeDisplay: getComputedStyle(p.querySelector('.scan-close')).display };
}
"""


def find_playwright():
    try:
        import playwright  # noqa: F401
        from playwright.sync_api import sync_playwright  # noqa: F401
        return sync_playwright, ""
    except Exception as e:  # noqa: BLE001
        return None, str(e).splitlines()[0][:120]


def launch_browser(pw):
    """本机 Chrome 优先（与 test_scan_dialog_layout.py 同一处置）。"""
    notes = []
    try:
        return pw.chromium.launch(channel="chrome"), "本机 Chrome", notes
    except Exception as e:  # noqa: BLE001
        notes.append("channel=chrome: " + str(e).splitlines()[0][:90])
    try:
        return pw.chromium.launch(), "捆绑 chromium", notes
    except Exception as e:  # noqa: BLE001
        notes.append("捆绑 chromium: " + str(e).splitlines()[0][:90])
    for pat in ("~/AppData/Local/ms-playwright/chromium-*/chrome-win64/chrome.exe",
                "~/AppData/Local/ms-playwright/chromium-*/chrome-win/chrome.exe"):
        for cand in glob.glob(os.path.expanduser(pat)):
            try:
                return (pw.chromium.launch(executable_path=cand),
                        os.path.basename(cand), notes)
            except Exception as e:  # noqa: BLE001
                notes.append(os.path.basename(cand) + ": " + str(e).splitlines()[0][:90])
    return None, "", notes


def part_render():
    print("══ ② 真渲染（无头 Chrome 真点：绘图区 / 面板内 / 顶部按钮 / Esc）══")
    sync_playwright, why = find_playwright()
    if sync_playwright is None:
        print("  [SKIP] " + why + "（静态层已覆盖契约）")
        return

    class _Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    httpd = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(_Quiet, directory=FRONTEND_DIR))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]

    with sync_playwright() as pw:
        browser, which, notes = launch_browser(pw)
        if browser is None:
            print("  [SKIP] 无可用无头浏览器：" + " / ".join(notes[:3]))
            httpd.shutdown()
            return
        print("  （无头浏览器：%s）" % which)
        page = browser.new_page(viewport={"width": 1600, "height": 900})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)[:160]))

        def route_api(route):
            body = (json.dumps({"config": {"view_count": 233}})
                    if "/api/health" in route.request.url else "{}")
            route.fulfill(status=200, content_type="application/json", body=body)

        page.route("**/api/**", route_api)
        page.goto("http://127.0.0.1:%d/app.html" % port, wait_until="load")
        page.wait_for_timeout(800)

        # 首屏 API 打桩数据不足，页面会弹出 #error.error-overlay **全屏盖住绘图区**
        #   （本用例只测面板收起交互，与首屏数据无关）⇒ 显式隐藏；并把「探针点最上层
        #   元素属于容器」钉成前提 —— 否则会退化成「点了个寂寞」的假红（曾实测：
        #   点击全被 error-overlay 吃掉，容器 mousedown 计数恒 0）。
        page.evaluate("""() => {
             const e = document.getElementById('error');
             if (e) { e.style.display = 'none'; }
           }""")
        page.wait_for_timeout(120)

        chart = page.locator("#chart-container").bounding_box()
        check("② 前提：#chart-container 已在位（绘图区判定锚点）",
              bool(chart) and chart["width"] > 200 and chart["height"] > 200, chart)
        probe = [chart["x"] + chart["width"] * 0.75,
                 chart["y"] + chart["height"] * 0.35]
        top_el = page.evaluate(
            """([x, y]) => {
                 const el = document.elementFromPoint(x, y);
                 return el ? (el.tagName + (el.id ? '#' + el.id : '')
                              + (el.className ? '.' + String(el.className).split(' ')[0] : ''))
                           : 'NONE';
               }""", probe)
        check("② 前提：探针点最上层元素属于 #chart-container（无遮挡）",
              page.evaluate(
                  """([x, y]) => {
                       const el = document.elementFromPoint(x, y);
                       return !!(el && el.closest && el.closest('#chart-container'));
                     }""", probe), top_el)

        def set_state(show=None, min=None):
            return page.evaluate(SET_STATE, {"show": show, "min": min})

        def state():
            return page.evaluate(READ_STATE)

        # 事件未被吞：在容器上挂 mousedown 计数（本测试自身注入，非生产代码）
        page.evaluate(
            """() => {
                 window.__mDown = 0;
                 document.getElementById('chart-container')
                     .addEventListener('mousedown', () => { window.__mDown += 1; });
               }""")

        # ── A. 点绘图区 ⇒ 最小化（且事件正常派发到容器）──────────────
        set_state(show=True, min=False)
        page.mouse.click(probe[0], probe[1])
        page.wait_for_timeout(120)
        s = state()
        check("A 点绘图区 → 面板最小化", s["min"] is True and s["show"] is True, s)
        check("A 按钮图标 / title 同步成「+」/ 恢复面板（走统一入口，不是裸 classList）",
              s["icon"] == "+" and s["title"] == "恢复面板", s)
        check("A 事件未被吞：容器自身 mousedown 计数 == 1",
              page.evaluate("() => window.__mDown") == 1)

        # ── B. 已最小化时再点绘图区 ⇒ 幂等（不回弹）──────────────────
        page.mouse.click(probe[0], probe[1])
        page.wait_for_timeout(120)
        s = state()
        check("B 已最小化再点绘图区 → 仍最小化（不能是 toggle）", s["min"] is True, s)

        # ── C. 点面板内部 ⇒ 不最小化 ─────────────────────────────────
        set_state(min=False)
        header = page.locator("#scan-panel .scan-header").bounding_box()
        check("C 前提：面板 header 可见（量测前提）", bool(header),
              (header, state()))
        if header:
            page.mouse.click(header["x"] + header["width"] * 0.35,
                             header["y"] + header["height"] * 0.5)
            page.wait_for_timeout(120)
            s = state()
            check("C 点面板内部 → 不最小化", s["min"] is False, s)

        # ── D. 点顶部工具栏按钮 ⇒ 不最小化 ───────────────────────────
        btn = page.locator("#btn-scan").bounding_box()
        check("D 前提：#btn-scan（顶部按钮）在位", bool(btn), btn)
        page.mouse.click(btn["x"] + btn["width"] * 0.5, btn["y"] + btn["height"] * 0.5)
        page.wait_for_timeout(150)
        s = state()
        check("D 点顶部按钮 → 不最小化（范围只认绘图区）", s["min"] is False, s)
        page.evaluate("() => { try { scanModeDialogCancel(); } catch (e) {} }")
        set_state(min=False)

        # ── E. 最小化态「×」被隐藏（computed），展开态在 ────────────
        set_state(min=True)
        s = state()
        check("E 最小化态 × 的 computed display === 'none'（真渲染，非仅 CSS 字面）",
              s["closeDisplay"] == "none", s)
        set_state(min=False)
        s = state()
        check("E 展开态 × 恢复可见", s["closeDisplay"] != "none", s)

        # ── F. 扫描中 × 禁用态样式真生效 ─────────────────────────────
        dis = page.evaluate(
            """() => {
                 const el = document.querySelector('#scan-panel .scan-close');
                 el.classList.add('disabled');
                 const cs = getComputedStyle(el);
                 const out = { opacity: cs.opacity, cursor: cs.cursor, color: cs.color };
                 el.classList.remove('disabled');
                 return out;
               }""")
        check("F 禁用态：opacity < 1 且 cursor = not-allowed",
              float(dis["opacity"]) < 1 and dis["cursor"] == "not-allowed", dis)

        # ── G. Esc ⇒ 最小化（展开态）────────────────────────────────
        set_state(min=False)
        page.keyboard.press("Escape")
        page.wait_for_timeout(120)
        s = state()
        check("G Esc → 面板最小化（且不是关闭：面板仍 show）",
              s["min"] is True and s["show"] is True, s)

        # ── H. Esc 在对话框打开时只收对话框（一次一层）──────────────
        set_state(min=False)
        page.evaluate(
            "() => document.getElementById('scan-mode-dialog').classList.add('show')")
        page.keyboard.press("Escape")
        page.wait_for_timeout(120)
        dlg = page.evaluate(
            "() => document.getElementById('scan-mode-dialog')"
            ".classList.contains('show')")
        s = state()
        check("H 对话框开着时 Esc 只收对话框，面板保持展开（一次只收一层）",
              dlg is False and s["min"] is False, (dlg, s))

        page.unroute_all(behavior="ignore")
        browser.close()
    httpd.shutdown()

    if errs:
        print("  （页面非致命 JS 错误 %d 条，不判红：%s）" % (len(errs), errs[:2]))


def main():
    print("=" * 68)
    print("扫描结果面板收起交互契约（点绘图区最小化 / 最小化态无 × / Esc / 扫描中灰化）")
    print("=" * 68)
    part_static()
    part_save_state()
    part_render()
    print("-" * 68)
    total, passed = len(_OK), sum(_OK)
    print("合计 %d 项，通过 %d，失败 %d" % (total, passed, total - passed))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
