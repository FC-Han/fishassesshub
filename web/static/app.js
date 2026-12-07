/* ==========================================================================
   模型库界面 · 前端逻辑
   零依赖：没有构建步骤，没有 CDN。改完刷新即可。
   数据只从 /api/* 取，本文件不内嵌任何模型结论。
   ========================================================================== */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const esc = (v) =>
  String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const fmt = (n, d = 0) =>
  n === null || n === undefined || Number.isNaN(n)
    ? "—"
    : Number(n).toLocaleString("zh-CN", { minimumFractionDigits: d, maximumFractionDigits: d });

const state = {
  models: [],
  dims: { questions: [], data_items: [] },
  overview: null,
  health: null,
  view: "overview",
  search: "",
  family: null,
  only: "all",           // all | web | tested | ready
  selected: null,        // 抽屉里的模型
  selQ: [],              // 选型：选中的问题
  selHave: {},           // 选型：数据项 → 年数 | true
  selResult: null,
  selBusy: false,
  showAllInf: false,
  run: null,             // 当前运行
  runTimer: null,
  examples: [],
  reportKind: "web",
  reportId: null,
};

/* ------------------------------------------------------------------ 网络 */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { error: text }; }
  if (!res.ok) throw new Error((data && data.error) || `HTTP ${res.status}`);
  return data;
}

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("#toasts").append(el);
  setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity .3s"; }, 2600);
  setTimeout(() => el.remove(), 3000);
}

/* ------------------------------------------------------------------ 主题 */
function initTheme() {
  const saved = localStorage.getItem("theme");
  const sys = matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  document.documentElement.dataset.theme = saved || sys;
  $("#themeBtn").onclick = () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("theme", next);
  };
}

/* ------------------------------------------------------------------ 启动 */
async function boot() {
  initTheme();
  wireGlobal();
  try {
    const [cat, ov, health] = await Promise.all([
      api("/api/catalog"), api("/api/overview"), api("/api/health"),
    ]);
    state.models = cat.models;
    state.dims = cat.dimensions;
    state.overview = ov;
    state.health = health;
    $("#navCount").textContent = state.models.length;
    renderEnv();
  } catch (err) {
    $("#view").innerHTML = `<div class="empty">无法连接后端：${esc(err.message)}</div>`;
    return;
  }
  route();
}

function renderEnv() {
  const el = $("#envBadge");
  const h = state.health || {};
  const ok = !!h.ok;
  el.className = `env ${ok ? "ok" : "bad"}`;
  $(".env-text", el).textContent = ok
    ? (h.r_version || "R 就绪").replace(/^R version /, "R ").split(" (")[0]
    : "R 未就绪";
  el.title = ok ? `${h.rscript}\n${h.rlib || ""}` : "找不到 Rscript，运行台会失败";
}

/* ------------------------------------------------------------------ 路由 */
const TITLES = {
  overview: "概览", models: "模型库", select: "选型", run: "运行台", results: "结果",
};

function route() {
  const hash = (location.hash || "#/overview").replace(/^#\//, "");
  const [view, arg] = hash.split("/");
  state.view = TITLES[view] ? view : "overview";
  $$("#nav a").forEach((a) => a.classList.toggle("on", a.dataset.view === state.view));
  $("#crumbs").innerHTML = `<b>${esc(TITLES[state.view])}</b>`;

  if (state.view === "overview") renderOverview();
  else if (state.view === "models") renderModels();
  else if (state.view === "select") renderSelect();
  else if (state.view === "run") renderRun();
  else renderResults(arg);

  window.scrollTo({ top: 0 });
}

function wireGlobal() {
  window.addEventListener("hashchange", route);
  $("#globalSearch").addEventListener("input", (e) => {
    state.search = e.target.value.trim();
    if (state.view !== "models") location.hash = "#/models";
    else renderModels();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "TEXTAREA") {
      e.preventDefault();
      $("#globalSearch").focus();
    }
    if (e.key === "Escape") closeDrawer();
  });
  $("#drawer").addEventListener("click", (e) => {
    if (e.target.closest("[data-close]")) closeDrawer();
  });
  $("#drawerBody").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-copy]");
    if (btn) {
      const text = btn.dataset.copy;
      try { await navigator.clipboard.writeText(text); toast("命令已复制", "ok"); }
      catch { toast("复制失败，请手动选中", "bad"); }
    }
    const jump = e.target.closest("[data-run-model]");
    if (jump) {
      const id = jump.dataset.runModel;
      closeDrawer();
      location.hash = "#/run";
      setTimeout(() => {
        const sel = $("#modelSelect");
        if (sel) { sel.value = id; sel.dispatchEvent(new Event("change")); }
      }, 120);
    }
  });
}

/* ================================================================== 概览 */
function renderOverview() {
  const o = state.overview;
  const c = o.counts;
  const fams = o.families;

  const kpi = (label, value, unit, foot) => `
    <div class="kpi">
      <div class="label">${label}</div>
      <div class="value">${value}${unit ? `<small>${unit}</small>` : ""}</div>
      <div class="foot">${foot}</div>
    </div>`;

  const maxN = Math.max(...fams.map((f) => f.n));

  $("#view").innerHTML = `
    <div class="page-head">
      <div>
        <h1>模型库</h1>
        <div class="sub">${c.models} 个条目 · ${c.families} 个模型族 · ${c.docs} 份文档登记在册。每个数字都能指回仓库里的文件。</div>
      </div>
      <div class="spacer"></div>
      <button class="btn" onclick="location.hash='#/select'">
        <svg viewBox="0 0 20 20"><path d="M4 10h12M11 5l5 5-5 5"/></svg>
        从数据出发选模型
      </button>
    </div>

    <div class="kpis">
      ${kpi("条目总数", c.models, "",
            c.tested === c.models ? "全部跑通官方示例"
                                  : `其中 ${c.tested} 个跑通过官方示例`)}
      ${kpi("网页一键流水线", c.web_runnable, "", "上传 → 体检 → 选型 → 跑 → 报告；其余模型在对话里同样能跑")}
      ${kpi("已过 L1 软件复现", c.l1, "", "能复现上游产物，不等于统计上可信")}
      ${kpi("L2 统计验证", c.l2, "", "模拟-重估通过的门槛，目前只有 1 个")}
      ${kpi("许可明确", c.lic_clear, "", `共 ${c.models} 个，其余待复核或未知`)}
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-head"><h2>模型族分布</h2><span class="spacer"></span>
          <span class="small dim">条宽 = 条目数；实色 = 网页有入口</span></div>
        <div class="card-pad">
          <div class="bars">
            ${fams.map((f) => `
              <div class="bar-row">
                <span class="dim" title="${esc(f.label)}">${esc(f.label)}</span>
                <div class="bar-track">
                  <div class="bar-fill" style="width:${(f.n / maxN) * 100}%;${
                    f.web_runnable ? "" : "background:var(--panel-3)"
                  }"></div>
                </div>
                <span class="bar-num">${f.n}</span>
              </div>`).join("")}
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head"><h2>能回答什么问题</h2></div>
        <div class="card-pad">
          <div class="list">
            ${state.dims.questions.slice(0, 6).map((q) => `
              <li><b style="color:var(--fg)">${esc(q.label)}</b>
                <span class="dim small"> — ${esc((q.definition || "").slice(0, 46))}…</span></li>`).join("")}
          </div>
          <div class="hint" style="margin-top:12px">
            共 ${state.dims.questions.length} 个问题 × ${state.dims.data_items.length} 项数据。
            <a href="#/select" style="color:var(--accent)">用选型页</a>按「有什么数据」反查模型。
          </div>
        </div>
      </div>
    </div>

    <div class="card" style="margin-top:16px">
      <div class="card-head"><h2>最近运行</h2><span class="spacer"></span>
        <a class="small" style="color:var(--accent)" href="#/results">全部 →</a></div>
      <div class="card-pad" style="padding:0">
        ${runTable(o.runs || [], false)}
      </div>
    </div>
  `;
}

function statusBadge(status) {
  const map = {
    ok: ["ok", "完成"], running: ["accent", "运行中"], pending: ["mute", "排队"],
    failed: ["bad", "失败"], skipped: ["warn", "未通过"], cancelled: ["mute", "已取消"],
  };
  const [cls, label] = map[status] || ["mute", status || "—"];
  return `<span class="badge ${cls}"><span class="d"></span>${label}</span>`;
}

function fmtDur(s) {
  if (s === null || s === undefined) return "—";
  if (s < 1) return `${s.toFixed(2)} s`;
  if (s < 10) return `${s.toFixed(1)} s`;
  return `${Math.round(s)} s`;
}

function runTable(runs, withActions = true) {
  if (!runs.length) {
    return `<div class="empty">
      <svg viewBox="0 0 20 20"><path d="M4 15.5V4.5M4 15.5h12"/><path d="M7 12l3-3.5 2.5 2L16.5 5"/></svg>
      还没有运行记录。去<a href="#/run" style="color:var(--accent);margin-left:4px">运行台</a>跑一次。</div>`;
  }
  return `<table class="table">
    <thead><tr>
      <th>运行</th><th>模型</th><th>状态</th><th>说明</th><th>用时</th><th>时间</th>
      ${withActions ? "<th></th>" : ""}
    </tr></thead>
    <tbody>
      ${runs.map((r) => `<tr>
        <td><span class="mono small">${esc(r.id)}</span>
          ${r.source === "repo" ? '<span class="tag" style="margin-left:6px">仓库</span>' : ""}</td>
        <td>${r.model ? `<span class="mono" style="color:var(--accent)">${esc(r.model)}</span>`
          : `<span class="dim small">${r.status === "failed" || r.status === "skipped" ? "未选定" : "—"}</span>`}</td>
        <td>${statusBadge(r.status)}</td>
        <td class="small dim" style="max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
          ${esc(r.phase || "")}</td>
        <td class="num small dim">${fmtDur(r.duration_s)}</td>
        <td class="small dim">${esc((r.created || "").replace("T", " ").slice(0, 16))}</td>
        ${withActions ? `<td class="num">${
          r.has_report
            ? `<a class="btn sm" href="#/results/${r.source === "repo" ? "repo" : "web"}/${encodeURIComponent(r.id)}">看报告</a>`
            : ""}</td>` : ""}
      </tr>`).join("")}
    </tbody>
  </table>`;
}

/* ================================================================== 模型库 */
const ONLY_OPTS = [
  ["all", "全部"], ["web", "网页可跑"], ["tested", "跑通示例"], ["ready", "agent_ready"],
];

function filteredModels() {
  const q = state.search.toLowerCase();
  return state.models.filter((m) => {
    if (state.family && m.family !== state.family) return false;
    if (state.only === "web" && !m.web_runnable) return false;
    if (state.only === "tested" && m.execution_status !== "runs_example") return false;
    if (state.only === "ready" && !m.agent_ready) return false;
    if (!q) return true;
    const hay = [
      m.id, m.name, m.name_zh, m.family_zh, m.role_zh, m.engine, m.implements_model,
      (m.profile?.primary || []).join(" "), m.notes,
    ].join(" ").toLowerCase();
    return hay.includes(q);
  });
}

function renderModels() {
  const models = filteredModels();
  const fams = state.overview.families;

  $("#view").innerHTML = `
    <div class="page-head">
      <div>
        <h1>模型库</h1>
        <div class="sub">${models.length} / ${state.models.length} 个条目。点卡片看能力矩阵、数据要求与逐条检查项。</div>
      </div>
    </div>

    <div class="toolbar">
      <div class="filters">
        ${ONLY_OPTS.map(([k, label]) => `
          <span class="chip ${state.only === k ? "on" : ""}" data-only="${k}">${label}</span>`).join("")}
        <span class="sep"></span>
        <span class="chip ${!state.family ? "on" : ""}" data-fam="">全部族</span>
        ${fams.map((f) => `<span class="chip ${state.family === f.id ? "on" : ""}" data-fam="${esc(f.id)}">
          ${esc(f.label)}<span class="n">${f.n}</span></span>`).join("")}
      </div>
    </div>

    <div class="models" id="modelGrid">
      ${models.length ? models.map(modelCard).join("") : `<div class="empty">没有符合条件的条目。清掉筛选再试。</div>`}
    </div>
  `;

  $$("#view .chip").forEach((el) => {
    el.onclick = () => {
      if (el.dataset.fam !== undefined) state.family = el.dataset.fam || null;
      else state.only = el.dataset.only;
      renderModels();
    };
  });
  $$("#modelGrid .mcard").forEach((el) => {
    el.onclick = () => openModel(el.dataset.id);
  });
}

function modelCard(m) {
  const caps = (m.profile?.primary || []).slice(0, 3)
    .map((qid) => state.dims.questions.find((q) => q.id === qid))
    .filter(Boolean).map((q) => `<span class="tag">${esc(q.label)}</span>`);

  const status = m.web_runnable ? "s-ok"
    : m.execution_status === "runs_example" ? "s-warn"
    : m.execution_status === "blocked" ? "s-bad" : "s-mute";

  const lic = { clear: ["ok", "许可明确"], unknown: ["mute", "许可未知"], review_required: ["warn", "需复核"] }[m.license_status] || ["mute", m.license_status];

  return `<article class="mcard" data-id="${esc(m.id)}">
    <div class="mcard-top">
      <span class="dot-status ${status}" title="${esc(m.execution_zh)}"></span>
      <div style="min-width:0;flex:1">
        <div class="mcard-name">${esc(m.name_zh || m.name)}
          <span class="en">${esc(m.name || m.id)}</span></div>
      </div>
      <span class="mcard-id">${esc(m.id)}</span>
    </div>
    <div class="mcard-caps">${caps.join("") || '<span class="tag dim">未登记能力</span>'}</div>
    <div class="mcard-foot">
      <span class="badge ${lic[0]}">${lic[1]}</span>
      <span class="badge ${m.validation_status === "not_tested" ? "mute" : m.validation_status === "l2_statistical_validated" ? "ok" : "warn"}">${esc(m.validation_zh)}</span>
      <span class="spacer"></span>
      <span class="small dim">${esc(m.family_zh)}</span>
    </div>
  </article>`;
}

/* ------------------------------------------------------------ 模型详情 */
async function openModel(id) {
  const body = $("#drawerBody");
  body.innerHTML = `<div class="sk" style="height:28px;width:52%;margin-bottom:14px"></div>
    <div class="sk" style="height:14px;width:70%;margin-bottom:28px"></div>
    ${Array.from({ length: 5 }, () => '<div class="sk" style="height:74px;margin-bottom:10px"></div>').join("")}`;
  $("#drawer").setAttribute("aria-hidden", "false");
  document.body.style.overflow = "hidden";

  let m;
  try { m = await api(`/api/model/${encodeURIComponent(id)}`); }
  catch (err) { body.innerHTML = `<div class="empty">读取失败：${esc(err.message)}</div>`; return; }
  state.selected = m;

  const p = m.profile || {};
  const qLabel = (qid) => (state.dims.questions.find((q) => q.id === qid) || {}).label || qid;
  const dLabel = (did) => (state.dims.data_items.find((d) => d.id === did) || {}).label || did;

  const matrix = state.dims.questions.map((q) => {
    const e = (p.questions || {})[q.id];
    const lv = e ? e.level : "not_supported";
    return `<div class="q" title="${esc(q.definition || "")}">${esc(q.label)}</div>
      <div class="lv"><span class="pip ${lv === "primary" ? "primary" : lv === "conditional" ? "conditional" : "none"}"></span>
      <span class="small dim">${lv === "primary" ? "直接" : lv === "conditional" ? "有条件" : "不支持"}</span></div>`;
  }).join("");

  const essential = (p.data_requirements?.essential || []).map((d) => `
    <li><b style="color:var(--fg)">${esc(dLabel(d.id))}</b>
      ${d.min_years ? `<span class="mono small" style="color:var(--accent)">≥ ${d.min_years} 年</span>` : ""}
      ${d.quality ? `<div class="small dim" style="margin-top:1px">${esc(d.quality)}</div>` : ""}</li>`).join("");

  const recommended = (p.data_requirements?.recommended || []).map((d) => `
    <li><b style="color:var(--fg)">${esc(dLabel(d.id))}</b>
      <span class="small dim">— ${esc(d.note || "")}</span></li>`).join("");

  const v = m.validation || {};
  const checks = (m.validation_detail?.checks || []).map((c) => `
    <div class="check">
      <span class="badge ${c.status === "pass" ? "ok" : c.status === "fail" ? "bad" : "mute"}" style="align-self:flex-start">${esc(c.status)}</span>
      <span class="cid">${esc(c.id)}</span>
      <span class="cdesc">${esc(c.description)}</span>
    </div>`).join("");

  const docs = (m.docs || []).map((d) => `
    <li><a href="${esc(d.url)}" target="_blank" rel="noopener" style="color:var(--accent)">${esc(d.title)}</a>
      <span class="small dim"> · ${esc(d.doc_type || "")}${d.link_status === "verified" ? " · 链接已核实" : ""}</span>
      ${d.use_when ? `<div class="small dim">${esc(d.use_when)}</div>` : ""}</li>`).join("");

  const cmds = (m.commands || []).map((c) => `
    <div style="margin-bottom:8px">
      <div class="small dim" style="margin-bottom:4px">${esc(c.label)}</div>
      <div class="code">${esc(c.cmd)}<button class="copy-btn" data-copy="${esc(c.cmd)}">复制</button></div>
    </div>`).join("");

  const sources = (m.sources || []).map((s) => `
    <li class="small"><span class="dim">${esc(s.label)}</span>
      ${s.href ? `<a href="${esc(s.href)}" target="_blank" rel="noopener" style="color:var(--accent)">${esc(s.value)}</a>`
               : `<span class="mono">${esc(s.value)}</span>`}
      ${s.note ? `<div class="dim" style="margin-top:2px">${esc(s.note)}</div>` : ""}</li>`).join("");

  const execBadge = m.web_runnable
    ? `<span class="badge accent"><span class="d"></span>网页可直接跑</span>`
    : m.execution_status === "runs_example"
      ? `<span class="badge warn"><span class="d"></span>命令行可跑</span>`
      : `<span class="badge mute"><span class="d"></span>${esc(m.execution_zh)}</span>`;

  body.innerHTML = `
    <div class="d-head">
      <div style="display:flex;gap:9px;align-items:center;flex-wrap:wrap">
        <span class="mcard-id">${esc(m.id)}</span>
        ${execBadge}
        <span class="badge ${m.license_status === "clear" ? "ok" : m.license_status === "review_required" ? "warn" : "mute"}">${esc(m.license_zh)}</span>
        <span class="badge ${m.agent_ready ? "ok" : "mute"}">${m.agent_ready ? "agent_ready" : "未 ready"}</span>
      </div>
      <div class="d-title">${esc(m.name_zh || m.name)}</div>
      <div class="d-sub">${esc(m.name || "")}${m.implements_model ? " · " + esc(m.implements_model) : ""}</div>
    </div>

    <dl class="d-kv">
      <dt>模型族</dt><dd>${esc(m.family_zh)} <span class="dim small">(${esc(m.family)})</span></dd>
      <dt>角色</dt><dd>${esc(m.role_zh)}</dd>
      <dt>引擎</dt><dd>${esc(m.engine || "—")}</dd>
      <dt>版本</dt><dd class="mono small">${esc(m.version_pin?.package_version || m.version_pin?.commit || "—")}</dd>
      <dt>执行</dt><dd>${esc(m.execution_zh)}</dd>
      <dt>验证</dt><dd>${esc(m.validation_zh)}${v.n ? ` <span class="dim small">（${v.pass} 通过 / ${v.fail} 未过，共 ${v.n} 项）</span>` : ""}</dd>
      <dt>证据等级</dt><dd>${esc(p.confidence || "—")} <span class="dim small">· ${esc(p.provenance || "")}</span></dd>
      <dt>来源状态</dt><dd>${esc(m.source_status_zh || "未登记")}</dd>
      <dt>本站文档</dt><dd>${esc(m.documentation_status_zh || "未登记")}</dd>
    </dl>

    ${p.scope?.statement ? `<div class="d-sec"><h4>适用范围</h4>
      <div class="small" style="color:var(--fg-2);line-height:1.6">${esc(p.scope.statement)}</div>
      ${(p.scope.not_suitable_for || []).length ? `<ul class="list" style="margin-top:8px">
        ${p.scope.not_suitable_for.map((x) => `<li>不适用：${esc(x)}</li>`).join("")}</ul>` : ""}
    </div>` : ""}

    <div class="d-sec"><h4>能回答什么问题</h4>
      <div class="matrix">${matrix || '<div class="dim">未登记</div>'}</div>
    </div>

    ${essential ? `<div class="d-sec"><h4>必需数据</h4><ul class="list">${essential}</ul>
      ${p.data_requirements?.sufficiency ? `<div class="hint" style="margin-top:8px">${esc(p.data_requirements.sufficiency)}</div>` : ""}
    </div>` : ""}

    ${recommended ? `<div class="d-sec"><h4>建议补充</h4><ul class="list">${recommended}</ul></div>` : ""}

    ${(p.assumptions || []).length ? `<div class="d-sec"><h4>必须成立的假定</h4>
      <ul class="list">${p.assumptions.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>` : ""}

    ${(p.caveats || []).length ? `<div class="d-sec"><h4>已知的坑（实测）</h4>
      <ul class="list warn">${p.caveats.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>` : ""}

    ${checks ? `<div class="d-sec"><h4>验证检查项 ${v.overall_zh ? `· ${esc(v.overall_zh)}` : ""}</h4>
      <div class="checks">${checks}</div>
      ${v.gating_fail ? `<div class="hint" style="margin-top:8px;color:var(--warn)">其中 ${v.gating_fail} 条是 gating 项且未通过——按本项目纪律，这类项不过就不该被自动选用。</div>` : ""}
    </div>` : ""}

    ${cmds ? `<div class="d-sec"><h4>怎么跑</h4>${cmds}
      ${m.web_runnable ? `<button class="btn primary" data-run-model="${esc(m.id)}">在运行台跑这个模型</button>` : ""}
    </div>` : ""}

    ${docs ? `<div class="d-sec"><h4>文档</h4><ul class="list">${docs}</ul></div>` : ""}

    <div class="d-sec"><h4>来源</h4>
      ${sources ? `<ul class="list">${sources}</ul>`
                : `<div class="dim small">台账没有登记仓库或文档入口。这不是「没有来源」，
                     是本库还没核到——状态：${esc(m.source_status_zh || "未登记")}。</div>`}
    </div>

    ${m.notes ? `<div class="d-sec"><h4>备注</h4>
      <div class="small" style="color:var(--fg-2);line-height:1.65;white-space:pre-wrap">${esc(m.notes)}</div></div>` : ""}
  `;
}

function closeDrawer() {
  $("#drawer").setAttribute("aria-hidden", "true");
  document.body.style.overflow = "";
}

/* ================================================================== 选型 */
function renderSelect(keepScroll = false) {
  const qs = state.dims.questions;
  const ds = state.dims.data_items;
  const y = window.scrollY;

  $("#view").innerHTML = `
    <div class="page-head">
      <div>
        <h1>选型</h1>
        <div class="sub">先锁定问题，再看手里有什么数据。结论分三档：可以回答 / 有条件 / 不可行，每条排除都给具体原因。</div>
      </div>
      <div class="spacer"></div>
      <button class="btn" id="resetSel">清空</button>
    </div>

    <div class="wizard">
      <div style="display:flex;flex-direction:column;gap:14px">
        <div class="card">
          <div class="card-head"><h2>要回答什么问题</h2>
            <span class="spacer"></span><span class="small dim">可多选</span></div>
          <div class="card-pad" style="padding:10px">
            <div class="qlist">
              ${qs.map((q) => `<label class="qitem ${state.selQ.includes(q.id) ? "on" : ""}" data-q="${esc(q.id)}">
                <input type="checkbox" ${state.selQ.includes(q.id) ? "checked" : ""}>
                <span><span class="qt">${esc(q.label)}</span>
                  <span class="qd">${esc((q.definition || "").slice(0, 40))}</span></span>
              </label>`).join("")}
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-head"><h2>手里有什么数据</h2>
            <span class="spacer"></span><span class="small dim">年数可不填</span></div>
          <div class="card-pad" style="padding:12px 14px">
            <div class="ditems">
              ${ds.slice(0, 12).map((d) => `<label class="dn" style="display:flex;gap:7px;align-items:center">
                  <input type="checkbox" data-d="${esc(d.id)}" ${state.selHave[d.id] ? "checked" : ""}>
                  <span>${esc(d.label)}</span></label>
                <input type="number" min="0" placeholder="年" data-y="${esc(d.id)}"
                  value="${typeof state.selHave[d.id] === "number" ? state.selHave[d.id] : ""}"
                  ${state.selHave[d.id] ? "" : "disabled"}>`).join("")}
            </div>
            <details style="margin-top:10px">
              <summary class="small dim" style="cursor:pointer">其余 ${ds.length - 12} 项</summary>
              <div class="ditems" style="margin-top:8px">
                ${ds.slice(12).map((d) => `<label class="dn" style="display:flex;gap:7px;align-items:center">
                    <input type="checkbox" data-d="${esc(d.id)}" ${state.selHave[d.id] ? "checked" : ""}>
                    <span>${esc(d.label)}</span></label>
                  <input type="number" min="0" placeholder="年" data-y="${esc(d.id)}"
                    value="${typeof state.selHave[d.id] === "number" ? state.selHave[d.id] : ""}"
                    ${state.selHave[d.id] ? "" : "disabled"}>`).join("")}
              </div>
            </details>
          </div>
        </div>

        <button class="btn primary" id="doSelect" style="width:100%" ${state.selBusy ? "disabled" : ""}>
          ${state.selBusy ? "计算中…" : "查候选模型"}
        </button>
        <div class="hint">选型器是仓库里的 <span class="mono">tools/select_model.py</span>，网页只是把它的输入做成表单，判断逻辑没有第二份。</div>
      </div>

      <div id="selOut">${renderSelectResult()}</div>
    </div>
  `;

  $$("#view .qitem").forEach((el) => {
    el.onclick = (e) => {
      if (e.target.tagName !== "INPUT") e.preventDefault();
      const id = el.dataset.q;
      state.selQ = state.selQ.includes(id) ? state.selQ.filter((x) => x !== id) : [...state.selQ, id];
      renderSelect(true);
    };
  });
  $$("#view [data-d]").forEach((el) => {
    el.onchange = () => {
      const id = el.dataset.d;
      if (el.checked) state.selHave[id] = true;
      else delete state.selHave[id];
      renderSelect(true);
    };
  });
  $$("#view [data-y]").forEach((el) => {
    el.onchange = () => {
      const id = el.dataset.y;
      const v = el.value.trim();
      if (v === "") state.selHave[id] = true;
      else state.selHave[id] = Math.max(0, parseInt(v, 10) || 0);
    };
  });
  $("#resetSel").onclick = () => { state.selQ = []; state.selHave = {}; state.selResult = null; renderSelect(true); };
  $("#doSelect").onclick = doSelect;

  const more = $("#showAllInf");
  if (more) more.onclick = () => { state.showAllInf = true; renderSelect(true); };

  const box = $("#selOut");
  if (box) {
    box.addEventListener("click", (e) => {
      const hit = e.target.closest("[data-open]");
      if (hit) openModel(hit.dataset.open);
    });
  }
  if (keepScroll) window.scrollTo({ top: y });
}

async function doSelect() {
  state.selBusy = true;
  state.showAllInf = false;
  renderSelect(true);
  const have = {};
  for (const [k, v] of Object.entries(state.selHave)) have[k] = v === true ? null : v;
  try {
    state.selResult = await api("/api/select", {
      method: "POST",
      body: JSON.stringify({ questions: state.selQ, have }),
    });
  } catch (err) {
    toast(`选型失败：${err.message}`, "bad");
  } finally {
    state.selBusy = false;
    renderSelect(true);
  }
}

function renderSelectResult() {
  const r = state.selResult;
  if (!r) {
    return `<div class="card"><div class="empty">
      <svg viewBox="0 0 20 20"><path d="M4 4.5h12M4 10h8M4 15.5h5"/><path d="M13.5 13.5l1.8 1.8 3-3.6"/></svg>
      选好问题与数据后点「查候选模型」。<br>
      <span class="small">不选数据也可以——那时它只回答「谁能回答这个问题」，不会用「没给数据」否决全部候选。</span>
    </div></div>`;
  }

  const tier = (key, title, badge, note) => {
    const list = r[key];
    if (!list.length) return "";
    const cap = 6;
    const expanded = key !== "infeasible" || state.showAllInf;
    const shown = expanded ? list : list.slice(0, cap);
    const rest = list.length - shown.length;
    return `<div class="tier">
      <div class="tier-head"><h3>${title}</h3>
        <span class="badge ${badge}">${list.length}</span>
        <span class="small dim">${note}</span></div>
      ${shown.map((x) => hitCard(x, key)).join("")}
      ${rest > 0 ? `<button class="btn sm" id="showAllInf">展开其余 ${rest} 个（大多数是缺必需数据，逐条写了原因）</button>` : ""}
    </div>`;
  };

  return `
    <div class="card" style="margin-bottom:14px">
      <div class="card-pad" style="display:flex;gap:18px;flex-wrap:wrap;align-items:center">
        <div><div class="eyebrow">可以回答</div>
          <div class="mono" style="font-size:20px;color:var(--ok)">${r.counts.ready}</div></div>
        <div><div class="eyebrow">有条件</div>
          <div class="mono" style="font-size:20px;color:var(--warn)">${r.counts.conditional}</div></div>
        <div><div class="eyebrow">不可行</div>
          <div class="mono" style="font-size:20px;color:var(--bad)">${r.counts.infeasible}</div></div>
        <div class="spacer" style="margin-left:auto"></div>
        <div class="small dim" style="max-width:340px;text-align:right">
          顺序 = 问题契合度 → 证据等级 → 可运行程度 → 缺推荐项数。不含「谁更准」——那需要基准测试，本库没做过全模型对比。
        </div>
      </div>
    </div>
    ${tier("ready", "可以回答", "ok", "问题直接支持、必需数据齐")}
    ${tier("conditional", "有条件", "warn", "问题只被有条件支持，或年限不足")}
    ${tier("infeasible", "不可行", "bad", "每条都写了具体原因")}
  `;
}

function hitCard(x, tier) {
  const reasons = (x.reasons || []).slice(0, 3);
  const shorts = x.shortfalls || [];
  return `<div class="hit" data-open="${esc(x.model_id)}">
    <div class="hit-top">
      <span class="hit-id">${esc(x.model_id)}</span>
      <span class="hit-nm">${esc(x.name_zh || x.name || "")}</span>
      <span class="badge ${x.confidence === "high" ? "ok" : x.confidence === "medium" ? "warn" : "mute"}">证据 ${esc(x.confidence)}</span>
      ${x.web_runnable ? '<span class="badge accent">网页可跑</span>' : ""}
      ${x.agent_ready ? '<span class="badge ok">ready</span>' : ""}
    </div>
    ${reasons.map((s) => `<div class="hit-reason">✕ ${esc(s)}</div>`).join("")}
    ${shorts.map((s) => `<div class="hit-reason" style="color:var(--warn)">△ ${esc(s)}</div>`).join("")}
    <div class="hit-foot">
      <span>验证 ${esc(x.validation || "未实测")}</span>
      <span>·</span><span>执行 ${esc(x.execution || "—")}</span>
      ${(x.missing_recommended || []).length ? `<span>·</span><span>缺建议项 ${x.missing_recommended.length}</span>` : ""}
      <span class="spacer" style="margin-left:auto"></span>
      <span style="color:var(--accent)">看详情 →</span>
    </div>
  </div>`;
}

/* ================================================================== 运行台 */
function renderRun() {
  const models = state.models.filter((m) => m.web_runnable);
  const run = state.run;

  $("#view").innerHTML = `
    <div class="page-head">
      <div>
        <h1>运行台</h1>
        <div class="sub">填数据 → 体检 → 选型 → 跑模型 → 出报告。同一输入永远走同一分支，失败就停在失败。</div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-head"><h2>输入</h2><span class="spacer"></span>
          <span class="small dim">CSV：year,catch / year,index</span></div>
        <div class="card-pad" style="display:flex;flex-direction:column;gap:14px">

          <div class="field">
            <label><b>渔获 CSV</b>（必需）</label>
            <textarea id="catchCsv" placeholder="year,catch&#10;1990,1200&#10;1991,1380"></textarea>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <button class="btn sm" data-ex="ices_anglerfish_catch">用真实示例（ICES 安康鱼 1986–2015）</button>
              <button class="btn sm" data-ex="sim_catch">用模拟示例（有真值）</button>
              <label class="btn sm" style="cursor:pointer">上传文件
                <input type="file" accept=".csv,.txt" id="catchFile" hidden></label>
            </div>
          </div>

          <div class="field">
            <label><b>丰度指数 CSV</b>（可选，有它才能用 SPiCT / ASPIC）</label>
            <textarea id="indexCsv" placeholder="year,index&#10;1990,0.87" style="min-height:84px"></textarea>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <button class="btn sm" data-ex="sim_index">用模拟示例指数</button>
              <label class="btn sm" style="cursor:pointer">上传文件
                <input type="file" accept=".csv,.txt" id="indexFile" hidden></label>
            </div>
          </div>

          <div class="form-grid">
            <div class="field">
              <label>模型</label>
              <select id="modelSelect">
                <option value="auto">自动（按数据选）</option>
                ${models.map((m) => `<option value="${esc(m.id)}">${esc(m.id)} · ${esc(m.name_zh || "")}</option>`).join("")}
              </select>
            </div>
            <div class="field">
              <label>问题</label>
              <select id="questionSelect">
                ${state.dims.questions.map((q) => `<option value="${esc(q.id)}" ${q.id === "status_vs_reference" ? "selected" : ""}>${esc(q.label)}</option>`).join("")}
              </select>
            </div>
          </div>
          <div class="hint" id="modelHint"></div>

          <details>
            <summary class="small dim" style="cursor:pointer">模型参数（DB-SRA 需要成熟年龄与先验）</summary>
            <div class="form-grid" style="margin-top:10px">
              <div class="field"><label>成熟年龄 <span class="dim">agemat（整数）</span></label>
                <input type="number" id="f_agemat" step="1" placeholder="4"></div>
              <div class="field"><label>末端耗竭率先验 <span class="dim">depletion</span></label>
                <input type="text" id="f_depletion" placeholder="0.2,0.7"></div>
              <div class="field"><label>M 先验（中位数,log sd）</label>
                <input type="text" id="f_m_prior" placeholder="0.055,0.4"></div>
              <div class="field"><label>恢复力档位 <span class="dim">CMSY</span></label>
                <select id="f_resilience">
                  <option value="">不指定</option>
                  <option>High</option><option>Medium</option><option>Low</option><option>Very low</option>
                </select></div>
              <div class="field"><label>起始生物量窗口 B/K</label>
                <input type="text" id="f_startbio" placeholder="0.4,0.8"></div>
              <div class="field"><label>末端生物量窗口 B/K</label>
                <input type="text" id="f_endbio" placeholder="0.2,0.6"></div>
              <div class="field"><label>模拟次数 <span class="dim">DB-SRA</span></label>
                <input type="number" id="f_nsims" placeholder="2000"></div>
              <div class="field"><label>超时（秒）</label>
                <input type="number" id="f_timeout" placeholder="900"></div>
            </div>
            <div class="field" style="margin-top:12px">
              <label>年龄组成 CSV <span class="dim">仅 SS3 需要：year, age, count[, nsamp]</span></label>
              <textarea id="ageCsv" style="min-height:72px" placeholder="year,age,count&#10;1990,1,120&#10;1990,2,86"></textarea>
              <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px">
                <label class="btn sm" style="cursor:pointer">上传年龄组成
                  <input type="file" accept=".csv,.txt" id="ageFile" hidden></label>
              </div>
            </div>
          </details>

          <label class="small dim" style="display:flex;gap:7px;align-items:center">
            <input type="checkbox" id="f_dry">
            只做体检与选型（dry-run），不跑模型
          </label>

          <div style="display:flex;gap:9px;align-items:center">
            <button class="btn primary" id="startRun">
              <svg viewBox="0 0 20 20"><path d="M6 4.5v11l9-5.5z"/></svg>
              开始运行
            </button>
            <span class="hint" id="runHint">上传或粘贴后即可运行</span>
          </div>
        </div>
      </div>

      <div class="card" id="runPanel">
        <div class="card-head"><h2>运行状态</h2><span class="spacer"></span>
          <span id="runBadge"></span></div>
        ${renderRunPanel(run)}
      </div>
    </div>
  `;

  wireRun();
}

function renderRunPanel(run) {
  if (!run) {
    return `<div class="empty">
      <svg viewBox="0 0 20 20"><path d="M6 4.5v11l9-5.5z"/></svg>
      还没有开始。运行会写到 <span class="mono">web/runs/&lt;id&gt;/</span>，不碰仓库里已有的证据文件。</div>`;
  }
  const live = run.status === "running" || run.status === "pending";
  const s = run.summary || {};
  return `<div class="card-pad" style="display:flex;flex-direction:column;gap:14px">
    <div class="run-status">
      ${live ? '<span class="spinner"></span>' : ""}
      <span class="mono small">${esc(run.id)}</span>
      ${statusBadge(run.status)}
      <span class="small dim">${esc(run.stage || run.phase || "")}</span>
      <span class="spacer" style="margin-left:auto"></span>
      ${run.duration_s != null ? `<span class="small dim mono">${fmt(run.duration_s, 1)} s</span>` : ""}
      ${live ? `<button class="btn sm danger" id="cancelRun">取消</button>` : ""}
    </div>

    ${s.model_id ? `<dl class="d-kv">
      <dt>模型</dt><dd class="mono" style="color:var(--accent)">${esc(s.model_id)}</dd>
      <dt>问题</dt><dd>${esc(s.question_label || s.question || "")}</dd>
      <dt>渔获</dt><dd class="mono">${s.catch?.n_years || "—"} 年 ${s.catch?.year_min ? `（${s.catch.year_min}–${s.catch.year_max}）` : ""}</dd>
      ${s.index ? `<dt>指数</dt><dd class="mono">${s.index.n_years} 年</dd>` : ""}
      ${s.environment ? `<dt>R</dt><dd class="small mono">${esc(s.environment)}</dd>` : ""}
    </dl>` : ""}

    ${(s.findings || []).length ? `<div>
      <div class="eyebrow" style="margin-bottom:6px">体检发现</div>
      <ul class="list warn">${s.findings.slice(0, 5).map((f) => `<li class="small">${esc(f)}</li>`).join("")}</ul>
    </div>` : ""}

    ${s.reason ? `<div class="hint" style="color:var(--warn)">${esc(s.reason)}</div>` : ""}

    <div>
      <div class="eyebrow" style="margin-bottom:6px">日志</div>
      <div class="logs" id="runLogs">${esc(run.log_tail || "等待输出…")}</div>
    </div>

    ${run.has_report ? `<div style="display:flex;gap:8px;flex-wrap:wrap">
      <a class="btn primary" href="/report/web/${encodeURIComponent(run.id)}" target="_blank">打开完整报告</a>
      <a class="btn" href="/api/run/${encodeURIComponent(run.id)}" target="_blank">看 run.json</a>
    </div>
    <iframe src="/report/web/${encodeURIComponent(run.id)}" style="width:100%;height:60vh;border:1px solid var(--line);border-radius:12px;background:#fff"></iframe>` : ""}
  </div>`;
}

const MODEL_HINTS = {
  dbsra: "DB-SRA 必须先填成熟年龄、末端耗竭率先验与 M 先验，否则会停在参数检查（那是设计如此，不是故障）。",
  cmsy: "CMSY 需要恢复力档位或 r 区间；渔获序列不能带前置零年（会让它把中期生物量窗口锚错，搜索不终止）。",
  ss3: "SS3 还需要年龄组成（year, age, count），在上面的「模型参数」里上传。",
  spict: "SPiCT 需要渔获 + 丰度指数；只给渔获时它会因缺数据被排除，自动选型会挑别的。",
  aspic: "ASPIC 需要渔获 + 丰度指数；它对 B1/K 极敏感，固定值差一点结论就换个量级。",
  auto: "自动选型按「问题契合度 → 证据等级 → 可运行程度」排序，不是按「谁更准」。",
};

function wireRun() {
  const hint = $("#modelHint");
  const sel = $("#modelSelect");
  const syncHint = () => { if (hint) hint.textContent = MODEL_HINTS[sel.value] || ""; };
  if (sel) { sel.onchange = syncHint; syncHint(); }

  $$("#view [data-ex]").forEach((b) => {
    b.onclick = async () => {
      try {
        const txt = await (await fetch(`/api/example/${b.dataset.ex}`)).text();
        if (b.dataset.ex.includes("index")) $("#indexCsv").value = txt;
        else $("#catchCsv").value = txt;
        toast("示例已填入", "ok");
      } catch { toast("示例读取失败", "bad"); }
    };
  });

  const readFile = (input, target) => {
    if (!input) return;
    input.onchange = () => {
      const f = input.files[0];
      if (!f) return;
      const rd = new FileReader();
      rd.onload = () => { $(target).value = rd.result; toast(`已读入 ${f.name}`, "ok"); };
      rd.readAsText(f, "utf-8");
    };
  };
  readFile($("#catchFile"), "#catchCsv");
  readFile($("#indexFile"), "#indexCsv");
  readFile($("#ageFile"), "#ageCsv");

  $("#startRun").onclick = startRun;
  const cancel = $("#cancelRun");
  if (cancel) cancel.onclick = async () => {
    await api(`/api/run/${encodeURIComponent(state.run.id)}/cancel`, { method: "POST" });
    toast("已请求取消");
  };

  if (state.run) pollRun();
}

async function startRun() {
  const spec = {
    catch: $("#catchCsv").value,
    index: $("#indexCsv").value,
    age_csv: $("#ageCsv") ? $("#ageCsv").value : "",
    model: $("#modelSelect").value,
    question: $("#questionSelect").value,
    agemat: $("#f_agemat").value || null,
    depletion: $("#f_depletion").value || null,
    m_prior: $("#f_m_prior").value || null,
    resilience: $("#f_resilience").value || null,
    startbio: $("#f_startbio").value || null,
    endbio: $("#f_endbio").value || null,
    nsims: $("#f_nsims").value || null,
    timeout: $("#f_timeout").value || null,
    dry_run: $("#f_dry").checked,
  };
  try {
    const meta = await api("/api/run", { method: "POST", body: JSON.stringify(spec) });
    state.run = meta;
    renderRun();
    pollRun();
  } catch (err) {
    toast(err.message, "bad");
  }
}

function pollRun() {
  clearTimeout(state.runTimer);
  if (!state.run) return;
  const id = state.run.id;
  const tick = async () => {
    try {
      const r = await api(`/api/run/${encodeURIComponent(id)}`);
      state.run = r;
      const panel = $("#runPanel");
      if (!panel) return;
      panel.innerHTML = `<div class="card-head"><h2>运行状态</h2><span class="spacer"></span>${statusBadge(r.status)}</div>`
        + renderRunPanel(r);
      const logs = $("#runLogs");
      if (logs) logs.scrollTop = logs.scrollHeight;
      const c = $("#cancelRun");
      if (c) c.onclick = async () => {
        await api(`/api/run/${encodeURIComponent(id)}/cancel`, { method: "POST" });
        toast("已请求取消");
      };
      if (r.status === "running" || r.status === "pending") {
        state.runTimer = setTimeout(tick, 1600);
      } else if (r.status === "ok") {
        toast("运行完成", "ok");
      } else {
        toast(`运行结束：${r.phase || r.status}`, r.status === "skipped" ? "" : "bad");
      }
    } catch (err) {
      state.runTimer = setTimeout(tick, 3000);
    }
  };
  tick();
}

/* ================================================================== 结果 */
async function renderResults(sub) {
  if (sub && sub.includes("/")) {
    const [kind, id] = sub.split("/");
    state.reportKind = kind;
    state.reportId = decodeURIComponent(id);
    return renderReportView();
  }

  const [web, repo, examples] = await Promise.all([
    api("/api/runs").then((d) => d.runs).catch(() => []),
    api("/api/history").then((d) => d.runs).catch(() => []),
    api("/api/examples").then((d) => d.examples).catch(() => []),
  ]);

  $("#view").innerHTML = `
    <div class="page-head">
      <div><h1>结果</h1>
        <div class="sub">网页跑出来的运行，以及仓库里已有的评估记录。</div></div>
      <div class="spacer"></div>
      <button class="btn" onclick="location.hash='#/run'">新建运行</button>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><h2>网页运行</h2><span class="spacer"></span>
        <span class="small dim mono">web/runs/</span></div>
      <div style="padding:0">${runTable(web, true)}</div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><h2>仓库历史</h2><span class="spacer"></span>
        <span class="small dim">只读，来自 out/*/assessment.json</span></div>
      <div style="padding:0">${runTable(repo, true)}</div>
    </div>

    <div class="card">
      <div class="card-head"><h2>内置示例</h2></div>
      <div class="card-pad">
        <div class="list">
          ${examples.map((e) => `<li><b style="color:var(--fg)">${esc(e.name)}</b>
            <span class="dim small"> · ${e.rows} 行</span>
            <div class="code" style="margin-top:5px">${esc(e.preview)}</div></li>`).join("")
            || '<li class="dim">web/examples/ 下没有 CSV</li>'}
        </div>
      </div>
    </div>
  `;
}

function renderReportView() {
  const { reportKind, reportId } = state;
  const url = `/report/${reportKind}/${encodeURIComponent(reportId)}`;
  $("#view").innerHTML = `
    <div class="page-head">
      <div><h1>报告</h1>
        <div class="sub mono">${esc(reportId)} <span class="tag" style="margin-left:6px">${reportKind === "repo" ? "仓库历史" : "网页运行"}</span></div></div>
      <div class="spacer"></div>
      <a class="btn" href="#/results">返回列表</a>
      <a class="btn primary" href="${url}" target="_blank">新标签打开</a>
    </div>
    <iframe src="${url}" style="width:100%;height:calc(100vh - 180px);border:1px solid var(--line);border-radius:12px;background:#fff"></iframe>
  `;
}

/* ------------------------------------------------------------------ go */
document.addEventListener("DOMContentLoaded", boot);
