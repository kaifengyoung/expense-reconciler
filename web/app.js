/* 费用核对 · 前端 */
const VERSION = "V3.21";
const S = { data: null, tab: "recon", filter: "all", q: "", cellKey: null, batch: null, bills: [], sheetToken: null, previewId: null, alloc: null, pickQ: "", libPick: new Set() };
const CATS_DEFAULT = ["机票", "早餐", "午餐", "晚餐", "打车", "护理用品", "住院费", "交通"];
let CATS = CATS_DEFAULT.slice();

function applyCategories(data) {
  if (data && Array.isArray(data.categories) && data.categories.length) {
    CATS = data.categories.slice();
  }
}

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const isInt = (v) => Math.abs(v - Math.round(v)) < 0.005;
const num = (v) => Number(v || 0).toLocaleString("zh-CN", {
  minimumFractionDigits: isInt(v) ? 0 : 2, maximumFractionDigits: 2
});
const money = (v) => "¥" + num(v);
const thumb = (rel) => "/thumb?p=" + encodeURIComponent(rel);

function weekday(d) {
  const w = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
  try { return w[new Date(d + "T00:00:00").getDay()]; } catch (e) { return ""; }
}
function dateFull(d) {
  if (!d) return "未分类";
  const p = d.split("-");
  return `${p[0]}年${+p[1]}月${+p[2]}日`;
}
function dateShort(d) {
  if (!d) return "未分类";
  const p = d.split("-");
  return `${+p[1]}月${+p[2]}日`;
}
function dateMonth(d) {
  if (!d) return "未分类";
  const p = d.split("-");
  return `${p[0]}年${+p[1]}月`;
}
function receiptById(id) { return S.data.receipts.find(r => r.id === id); }
function allocInfo(id) { return (S.data.analysis.alloc || {})[id] || null; }
function usedMap() {
  const m = {};
  for (const [key, c] of Object.entries(S.data.analysis.cells)) {
    for (const id of c.ids) if (!(id in m)) m[id] = key;
  }
  return m;
}
function catOfKey(key) { return key.split("|")[1]; }
function dateOfKey(key) { return key.split("|")[0]; }

/* ---------------------------------------------------------------- 载入 */
async function load(force) {
  const res = await fetch("/api/data" + (force ? "?t=" + Date.now() : ""));
  S.data = await res.json();
  applyCategories(S.data);
  $("#baseName").textContent = S.data.base.split("\\").slice(-1)[0] + " 文件夹";
  $("#baseName").title = S.data.base;
  $("#scanTime").textContent = "· 扫描于 " + S.data.scanned_at;
  const ver = $("#appVer");
  if (ver) ver.textContent = "· " + VERSION;
  renderAll();
  renderBills();

  const params = new URLSearchParams(location.search);
  if (params.get("tab")) setTab(params.get("tab"));
  if (params.get("cell")) setTimeout(() => openDrawer(params.get("cell")), 60);
}

function renderAll() {
  renderListBar(); renderVerdict(); renderKpis(); renderTable(); renderLibrary(); renderIssues(); renderCounts();
  if (S.cellKey) renderDrawer();
}

function renderListBar() {
  const meta = S.data.lists || { active: S.data.list.id, lists: [{ id: S.data.list.id, name: S.data.list.name }] };
  const active = meta.active || S.data.list.id;
  const lists = (meta.lists || []).slice();
  if (!lists.some(x => x.id === active)) lists.unshift({ id: active, name: S.data.list.name || "当前清单" });
  $("#listSelect").innerHTML = lists.map(x => `<option value="${esc(x.id)}" ${x.id === active ? "selected" : ""}>${esc(x.name)}</option>`).join("");
  $("#listSelect").value = active;
  const del = $("#btnDelList");
  if (del) {
    del.disabled = lists.length <= 1;
    del.title = lists.length <= 1 ? "至少保留一份清单" : "删除当前清单（删除前会备份）";
  }
}

function setTab(name) {
  S.tab = name;
  document.querySelectorAll(".tab").forEach(x => x.classList.toggle("active", x.dataset.tab === name));
  $("#tab-recon").style.display = name === "recon" ? "" : "none";
  $("#tab-library").style.display = name === "library" ? "" : "none";
  $("#tab-issues").style.display = name === "issues" ? "" : "none";
  $("#tab-entry").style.display = name === "entry" ? "" : "none";
}

/* ---------------------------------------------------------------- 概览 */
function renderVerdict() {
  const s = S.data.analysis.summary;
  const cls = s.missing_count ? "var(--warn)" : "var(--ok)";
  $("#verdict").innerHTML = `
    <span class="bar" style="background:${cls}"></span>
    <span>清单 <b>${s.cell_count}</b> 项有金额，其中 <b>${s.ok_count}</b> 项票据金额完全一致；
    <b>${s.missing_count}</b> 项未找到票据，涉及 <b>${money(s.missing_amount)}</b>；
    另有 <b>${s.unlinked_count}</b> 笔票据（<b>${money(s.unlinked_amount)}</b>）在清单中没有对应记录。
    ${s.pending_confirm ? `还有 <b>${s.pending_confirm}</b> 项待人工确认。` : ""}
    ${s.partial_count ? `还有 <b>${s.partial_count}</b> 张跨天发票未分摊完，剩余 <b>${money(s.partial_amount)}</b>。` : ""}</span>`;
}

function renderKpis() {
  const s = S.data.analysis.summary;
  $("#kpis").innerHTML = `
    <div class="kpi tone-brand clickable" data-kpi="list" role="button" tabindex="0" title="查看全部对账明细">
      <div class="lbl">清单合计</div>
      <div class="val">${money(s.list_total)}</div>
      <div class="meta">共 ${s.cell_count} 个费用项</div>
    </div>
    <div class="kpi tone-ok clickable" data-kpi="linked" role="button" tabindex="0" title="查看已关联票据">
      <div class="lbl">有票据支持</div>
      <div class="val">${money(s.matched_total)}</div>
      <div class="meta">覆盖率 ${s.coverage}% · ${s.ok_count} 项完全一致</div>
    </div>
    <div class="kpi tone-bad clickable" data-kpi="missing" role="button" tabindex="0" title="查看缺票明细">
      <div class="lbl">缺票金额</div>
      <div class="val">${money(s.missing_amount)}</div>
      <div class="meta">${s.missing_count} 项无对应票据</div>
    </div>
    <div class="kpi tone-warn clickable" data-kpi="unlinked" role="button" tabindex="0" title="查看未入账票据">
      <div class="lbl">未入账票据</div>
      <div class="val">${money(s.unlinked_amount)}</div>
      <div class="meta">${s.unlinked_count} 笔 · 清单中没有对应金额</div>
    </div>
    <div class="kpi clickable" data-kpi="receipts" role="button" tabindex="0" title="查看全部票据">
      <div class="lbl">票据总量</div>
      <div class="val">${s.receipt_count}<small>张</small></div>
      <div class="meta">含发票 / 行程单 / 支付截图</div>
    </div>`;
}

function openKpi(kind) {
  if (kind === "list") {
    setTab("recon");
    return;
  }
  if (kind === "missing") {
    setTab("issues");
    return;
  }
  const filter = kind === "linked" ? "linked" : (kind === "unlinked" ? "unlinked" : "all");
  S.filter = filter;
  document.querySelectorAll("#tab-library .chip[data-filter]").forEach(x =>
    x.classList.toggle("on", x.dataset.filter === filter));
  renderLibrary();
  setTab("library");
}

/* ---------------------------------------------------------------- 对账表 */
function renderReconHead() {
  const head = $("#reconHead");
  if (!head) return;
  head.innerHTML = `<th>日期</th>${CATS.map(c => `<th>${esc(c)}</th>`).join("")}` +
    `<th>清单小计</th><th>票据小计</th><th>差额</th>`;
}

function renderTable() {
  renderReconHead();
  const rows = S.data.analysis.dates;
  const tbody = $("#reconBody");
  let html = "";
  let monthShown = "";
  for (const d of rows) {
    const mo = d.month || dateMonth(d.date);
    if (mo !== monthShown) {
      monthShown = mo;
      html += `<tr class="month-row"><td colspan="${CATS.length + 4}"><span class="mo">${esc(mo)}</span></td></tr>`;
    }
    const isNote = !!d.note;
    const usedElsewhere = "";
    let tds = "";
    for (const cat of CATS) {
      const c = S.data.analysis.cells[`${d.date}|${cat}`] || { status: "empty", ids: [], listed: 0, matched: 0, diff: 0 };
      const has = Math.abs(c.listed || 0) > 0.005 || c.ids.length > 0;
      const crossPending = c.cross && !c.confirmed;
      const cl = ["cell", has ? "can" : "", c.status, c.source === "manual" ? "manual" : "", crossPending ? "review" : "", c.confirmed ? "confirmed" : ""].join(" ");
      let amtHtml, tag = "";
      if (!has) {
        amtHtml = `<div class="amt dim">—</div>`;
      } else {
        amtHtml = `<div class="amt">${num(c.listed || c.matched)}</div>`;
        const shared = (c.ids || []).some(id => { const ai = allocInfo(id); return ai && ai.parts.length > 1; });
        if (c.status === "ok") {
          if (c.cross) tag = `${c.ids.length}张 ${c.confirmed ? "已确认" : "待确认"}`;
          else tag = `· ${shared ? "跨天合计" : (c.ids.length > 1 ? c.ids.length + "张" : "一致")}`;
        }
        else if (c.status === "diff") tag = `差 ${c.diff > 0 ? "+" : ""}${num(c.diff)}`;
        else if (c.status === "missing") tag = "无票据";
        else if (c.status === "adjust") tag = "调整";
      }
      tds += `<td class="${cl}" data-key="${d.date}|${cat}">${amtHtml}<div class="tag">${tag}</div>${c.note ? `<div class="cnote" title="${esc(c.note)}">${esc(c.note)}</div>` : ""}</td>`;
    }
    const noteChip = isNote ? `<span class="n">${esc(d.note)}</span>` : "";
    const unlChip = d.unlinked.length ? `<span class="n">${d.unlinked.length} 笔未入账</span>` : "";
    const diffCls = d.listed_total === 0 ? "" : (d.diff < -0.005 ? "neg" : (d.diff > 0.005 ? "pos" : ""));
    html += `<tr class="${isNote ? "note-row" : ""}">
      <td class="date-col"><div class="d" data-editday="${esc(d.date)}" title="点击编辑/删除这一天 · ${esc(d.label || dateFull(d.date))}">${esc(d.short || dateShort(d.date))}</div>${noteChip}${unlChip}</td>
      ${tds}
      <td class="num-col strong">${num(d.listed_total)}</td>
      <td class="num-col">${num(d.matched_total)}</td>
      <td class="num-col ${diffCls}">${d.listed_total ? (d.diff > 0 ? "+" : "") + num(d.diff) : "—"}</td>
    </tr>`;
  }
  if (!rows.length) {
    html = `<tr><td colspan="${CATS.length + 4}" class="empty-row">这份清单还是空的。点右上角「＋ 添加日期」逐天录入，或到「录入核对」页导入 Excel 清单。</td></tr>`;
  }
  const s = S.data.analysis.summary;
  const catTotals = Object.fromEntries(CATS.map(c => [c, 0]));
  for (const d of rows) {
    for (const cat of CATS) {
      const c = S.data.analysis.cells[`${d.date}|${cat}`];
      catTotals[cat] += (c && c.listed) || 0;
    }
  }
  html += `<tr class="foot">
    <td class="date-col" title="按科目合计清单金额；覆盖率 ${s.coverage}% · ${s.missing_count} 项缺票">合计</td>
    ${CATS.map(cat => `<td class="num-col strong" title="${cat}清单合计">${num(catTotals[cat])}</td>`).join("")}
    <td class="num-col">${num(s.list_total)}</td>
    <td class="num-col">${num(s.matched_total)}</td>
    <td class="num-col neg">${num(s.matched_total - s.list_total)}</td>
  </tr>`;
  tbody.innerHTML = html;
}

/* ---------------------------------------------------------------- 抽屉 */
function openDrawer(key) {
  S.cellKey = key;
  S.pickQ = "";
  $("#drawer").classList.add("on");
  $("#backdrop").classList.add("on");
  renderDrawer();
}
function closeDrawer() {
  S.cellKey = null;
  $("#drawer").classList.remove("on");
  $("#backdrop").classList.remove("on");
}

function renderDrawerAmount(c) {
  const el = $("#drawerAmount");
  if (!el) return;
  const txt = c.listed ? money(c.listed) : (c.matched ? money(c.matched) : "—");
  el.innerHTML = `<span class="amt-val">${txt}</span><button class="amt-edit" id="btnEditAmount" type="button" title="编辑金额">编辑</button>`;
  el.onclick = (e) => {
    if (e.target.closest("#btnEditAmount") || e.target.closest(".amt-val")) beginDrawerAmountEdit();
  };
}

function beginDrawerAmountEdit() {
  const key = S.cellKey;
  if (!key) return;
  const date = dateOfKey(key), cat = catOfKey(key);
  const c = S.data.analysis.cells[key] || { listed: 0, matched: 0 };
  const cur = Number(c.listed || 0);
  const el = $("#drawerAmount");
  if (!el) return;
  el.onclick = null;
  el.innerHTML = `<div class="amt-edit-row">
      <span class="amt-cur">¥</span>
      <input id="drawerAmountInput" class="drawer-amount-input" type="number" step="0.01" inputmode="decimal" value="${cur.toFixed(2)}">
      <button class="mini confirmOk" id="amountSave" type="button">保存</button>
      <button class="mini confirmNo" id="amountCancel" type="button">取消</button>
    </div>
    <div class="amt-edit-tip">可直接输入负数；Enter 保存，Esc 取消</div>`;
  const input = $("#drawerAmountInput");
  input.focus();
  input.select();
  input.onkeydown = (e) => {
    if (e.key === "Enter") { e.preventDefault(); saveDrawerAmount(date, cat); }
    if (e.key === "Escape") { e.preventDefault(); renderDrawer(); }
  };
  $("#amountSave").onclick = () => saveDrawerAmount(date, cat);
  $("#amountCancel").onclick = () => renderDrawer();
}

async function saveDrawerAmount(date, cat) {
  const input = $("#drawerAmountInput");
  if (!input) return;
  const raw = input.value.trim();
  if (raw === "") { toast("请输入金额"); input.focus(); return; }
  const amount = Number(raw);
  if (!Number.isFinite(amount)) { toast("金额格式不正确"); input.focus(); return; }
  try {
    const res = await fetch("/api/cell/amount", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ date, cat, amount })
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "保存失败");
    S.data = j.data;
    renderAll();
    toast("金额已保存");
  } catch (err) {
    toast("保存失败：" + err.message);
  }
}

function receiptCard(r, mode, usedKey, cellAmt) {
  const used = usedKey && usedKey !== S.cellKey;
  const ai = allocInfo(r.id);
  const parts = ai ? ai.parts.length : 0;
  const shared = parts > 1;
  let note = "";
  if (mode === "linked" && cellAmt != null && r.amount && Math.abs(cellAmt - r.amount) > 0.005) {
    note = `<div class="alloc-note">本格分摊 ${money(cellAmt)} · 票面 ${money(r.amount)}${shared ? ` · 共 ${parts} 天` : ""}</div>`;
  } else if (shared && mode === "linked") {
    note = `<div class="alloc-note">跨 ${parts} 天合计 · 本格 ${money(cellAmt || 0)}</div>`;
  } else if (shared) {
    note = `<div class="alloc-note">已拆到 ${parts} 天 · 票面 ${money(r.amount)}</div>`;
  }
  // 一张票可能由多份文件组成（发票 + 行程单 / 支付截图），要全部列出来
  const files = (r.files && r.files.length ? r.files : [r.rel]).filter(Boolean);
  const srcNames = r.sources || [];
  const extraThumbs = files.slice(1, 4).map((f, i) =>
    `<div class="thumb sm"><img loading="lazy" src="${thumb(f)}" alt="" title="${esc(f)}"><span>${esc(srcNames[i + 1] || "附件")}</span></div>`).join("");
  const fileLines = files.map((f, i) => `<div class="file" title="${esc(f)}">
      <span class="ftag">${esc(srcNames[i] || (files.length > 1 ? "附件" : (r.doc_type || "票据")))}</span>
      <span class="fname">${esc(f.split("\\").pop())}</span>
      <button class="mini view" data-view="${r.id}" data-rel="${esc(f)}">查看</button>
    </div>`).join("");
  return `<div class="rc">
    <div class="thumbs"><div class="thumb"><img loading="lazy" src="${thumb(files[0])}" alt=""></div>${extraThumbs}</div>
    <div class="body">
      <div class="row1"><span class="amt">${r.amount ? money(r.amount) : "—"}</span>
        <span class="type">${esc(r.doc_type || "")}</span>
        ${files.length > 1 ? `<span class="type">共 ${files.length} 份</span>` : ""}
        ${r.amount && r.ocr_score < 60 ? '<span class="type" style="color:var(--warn);border-color:#f0d9a8">待核对</span>' : ""}
      </div>
      <div class="meta">${[r.time, r.vendor].filter(Boolean).map(esc).join(" · ") || "&nbsp;"}</div>
      <div class="filelist">${fileLines}</div>
      ${note}
      <div class="ops">
        ${files.length > 1 ? "" : `<button class="mini view" data-view="${r.id}">查看</button>`}
        <button class="mini alloc" data-alloc="${r.id}">${shared ? "编辑分摊" : "多天分摊"}</button>
        ${mode === "linked" ? `<button class="mini unlink" data-unlink="${r.id}">${shared ? "移出本格" : "取消关联"}</button>` : ""}
        ${mode === "other" && !used ? `<button class="mini link" data-link="${r.id}">关联到此项</button>` : ""}
        ${mode === "other" && used ? `<span class="mini" style="border:0;color:var(--muted);padding-left:0">已用于 ${esc(catOfKey(usedKey))}</span>` : ""}
      </div>
    </div>
  </div>`;
}

function pickRowsForCell(key) {
  const date = dateOfKey(key), cat = catOfKey(key);
  const c = S.data.analysis.cells[key] || { ids: [], listed: 0 };
  const byDate = new Set(S.data.receipts.filter(r => r.date === date).map(r => r.id));
  const pool = (S.data.analysis.unlinked || []).map(receiptById).filter(Boolean)
    .filter(r => !c.ids.includes(r.id) && !byDate.has(r.id));
  const listed = Number(c.listed || 0);
  pool.sort((a, b) => {
    const da = a.date === date ? 0 : 1, db = b.date === date ? 0 : 1;
    if (da !== db) return da - db;
    const xa = listed > 0 ? Math.abs((a.amount || 0) - listed) : 0;
    const xb = listed > 0 ? Math.abs((b.amount || 0) - listed) : 0;
    if (Math.abs(xa - xb) > 0.005) return xa - xb;
    return (a.date || "").localeCompare(b.date || "");
  });
  return pool;
}

function pickRowHtml(r, c) {
  const listed = Number(c.listed || 0);
  const diff = Math.round(((r.amount || 0) - listed) * 100) / 100;
  const diffTxt = listed > 0 && Math.abs(diff) > 0.005 ? `<span class="pdiff">差 ${diff > 0 ? "+" : ""}${num(diff)}</span>` : "";
  return `<div class="pick-row">
    <img src="${thumb(r.rel)}" alt="" loading="lazy">
    <div class="pi">
      <div class="pl1"><b>${r.amount ? money(r.amount) : "—"}</b><span class="pdate">${esc(r.date ? dateFull(r.date) : "未分类")}</span><span class="ptype">${esc(r.doc_type || "")}</span>${diffTxt}</div>
      <div class="pf" title="${esc(r.rel)}">${esc([r.vendor, r.rel.split("\\").pop()].filter(Boolean).join(" · "))}</div>
    </div>
    <button class="mini link" data-link="${r.id}">关联到此项</button>
    <button class="mini alloc" data-alloc="${r.id}">多天</button>
  </div>`;
}

function renderPickList() {
  const key = S.cellKey;
  const box = $("#pickList");
  if (!key || !box) return;
  const c = S.data.analysis.cells[key] || { ids: [], listed: 0 };
  const rows = pickRowsForCell(key);
  const q = S.pickQ.trim().toLowerCase();
  const list = rows.filter(r => !q || [r.date, String(r.amount), r.vendor, r.doc_type, r.rel].join(" ").toLowerCase().includes(q));
  box.innerHTML = list.length ? list.slice(0, 40).map(r => pickRowHtml(r, c)).join("")
    : `<div class="empty-hint" style="text-align:left">${rows.length ? "没有匹配的票据" : "没有其他日期的未入账票据。"}</div>`;
  const cnt = $("#pickCount");
  if (cnt) cnt.textContent = rows.length;
  const more = $("#pickMore");
  if (more) more.textContent = list.length > 40 ? `匹配 ${list.length} 张，只展示前 40 张，请用搜索缩小范围。` : "";
}


function renderDrawer() {
  const key = S.cellKey;
  if (!key) return;
  const date = dateOfKey(key), cat = catOfKey(key);
  const c = S.data.analysis.cells[key] || { ids: [], listed: 0, matched: 0, status: "empty", source: "auto", diff: 0, confirmed: false };
  const row = S.data.analysis.dates.find(d => d.date === date);
  const linked = c.ids.map(receiptById).filter(Boolean);
  const sharedN = linked.filter(r => { const ai = allocInfo(r.id); return ai && ai.parts.length > 1; }).length;

  $("#drawerEyebrow").textContent = `${dateFull(date)} ${weekday(date)} · 费用清单`;
  $("#drawerTitle").textContent = cat;
  renderDrawerAmount(c);
  const st = { ok: ["ok", "票据金额一致"], diff: ["diff", "金额不符"], missing: ["missing", "未找到票据"], empty: ["", "无记录"] }[c.status];
  $("#drawerPills").innerHTML = `
    <span class="status-pill ${st[0]}">${st[1]}</span>
    ${c.cross ? `<span class="status-pill ${c.confirmed ? "ok" : "diff"}">含跨类票据 · ${c.confirmed ? "已确认" : "待确认"}</span>` : ""}
    ${c.source === "manual" ? '<span class="status-pill" style="background:#eef4ff;color:#2563eb">手动关联</span>' : (c.ids.length ? '<span class="status-pill" style="background:#f2f5fa;color:#6b7a90">系统自动匹配</span>' : "")}
    ${c.ids.length ? `<span class="status-pill" style="background:#f2f5fa;color:#6b7a90">${c.ids.length} 张票据 · 合计 ${money(c.matched)}${c.paired ? "（行程单+发票按一笔算）" : ""}</span>` : ""}
    ${sharedN ? `<span class="status-pill" style="background:#eef4ff;color:#2563eb">其中 ${sharedN} 张为跨天合计</span>` : ""}`;

  const byDate = S.data.receipts.filter(r => r.date === date);
  const used = usedMap();
  const others = byDate.filter(r => !c.ids.includes(r.id));
  const cellAllocs = {};
  for (const a of (c.allocs || [])) cellAllocs[a.id] = a.amount;

  let html = "";
  html += `<div class="sect note-sect">
    <h4>这一项备注</h4>
    <textarea id="cellNoteInput" class="note-input" maxlength="200" rows="2"
      placeholder="写给自己看的说明，例如：客户临时改行程、这笔含 3 人早餐">${esc(c.note || "")}</textarea>
    <div class="note-actions">
      <button class="mini" id="btnSaveNote" type="button">保存备注</button>
      <button class="mini" id="btnClearNote" type="button">清除</button>
      <span class="note-tip" id="noteTip">备注只写在这一个格子，显示在表格金额下方</span>
    </div>
  </div>`;
  html += `<div class="sect" style="margin-top:12px">
    <h4>上传票据到这一项</h4>
    <div class="upload-drop" id="drawerDrop">
      <div class="upload-ic">＋</div>
      <div class="upload-copy">
        <b>点击或把票据拖到这里</b>
        <span>支持照片 / PDF / ZIP，上传后自动归到 ${esc(dateFull(date))} · ${esc(cat)}，并直接关联本格</span>
      </div>
      <input type="file" id="drawerFile" accept="image/*,.pdf,.zip" multiple hidden>
    </div>
    <div class="upload-status" id="drawerUpStatus"></div>
  </div>`;
  html += `<div class="sect"><h4>已关联票据 <span class="b">${linked.length}</span></h4>`;
  html += linked.length ? linked.map(r => receiptCard(r, "linked", used[r.id], cellAllocs[r.id])).join("")
    : `<div class="empty-hint">这一项还没有对应票据。可以从下方当天票据中手动关联。</div>`;
  html += `</div>`;

  if (c.status === "missing") {
    html += `<div class="miss-banner">这一项还没有票据。可以从下方「其他日期的未入账票据」里挑一张手动关联，金额对不上也没关系，会显示差额。</div>`;
  }

  if (c.status === "ok" && c.cross) {
    html += `<div class="confirm-bar ${c.confirmed ? "done" : ""}">
      <b>${c.confirmed ? "已人工确认无误" : "这笔金额对上了，但票据类别/时段不完全一致"}</b>
      <div>${c.confirmed ? "表格里这一格已显示「已确认」，不再提示待确认。" : "请先看上面的已关联票据，确认它确实是这一笔费用，再选择："}</div>
      <div class="confirm-actions">
        ${c.confirmed
          ? `<button class="mini confirmNo" id="btnUnconfirmCell">撤销确认</button>`
          : `<button class="mini confirmOk" id="btnConfirmCell">确认无误</button>
             <button class="mini confirmNo" id="btnKeepPending">暂不确认</button>`}
      </div>
    </div>`;
  }

  if (c.source === "manual") {
    html += `<div style="margin-top:8px"><button class="mini" id="btnAuto">恢复系统自动匹配</button></div>`;
  }

  html += `<div class="sect"><h4>当日其他票据 <span class="b">${others.length}</span></h4>`;
  html += others.length ? others.map(r => receiptCard(r, "other", used[r.id])).join("")
    : `<div class="empty-hint">当天没有其他票据。</div>`;
  html += `</div>`;

  const pickN = pickRowsForCell(key).length;
  html += `<div class="sect picker">
    <h4>其他日期的未入账票据 <span class="b" id="pickCount">${pickN}</span></h4>
    <div class="pick-search"><input id="pickSearch" placeholder="搜索金额 / 日期 / 商家 / 文件名"> <span id="pickMore" class="pick-more"></span></div>
    <div id="pickList" class="pick-list"></div>
  </div>`;

  if (row && row.unlinked_amount > 0) {
    html += `<div class="sect"><h4>当日未入账合计</h4>
      <div class="empty-hint" style="text-align:left;color:var(--warn)">当天有 ${row.unlinked.length} 笔票据未挂到任何费用项，共 ${money(row.unlinked_amount)}。</div></div>`;
  }

  $("#drawerBody").innerHTML = html;

  const btnAuto = $("#btnAuto");
  if (btnAuto) btnAuto.onclick = () => clearCell(key);
  const btnConfirmCell = $("#btnConfirmCell");
  if (btnConfirmCell) btnConfirmCell.onclick = () => setCellConfirm(key, true);
  const btnKeepPending = $("#btnKeepPending");
  if (btnKeepPending) btnKeepPending.onclick = () => setCellConfirm(key, false);
  const btnUnconfirmCell = $("#btnUnconfirmCell");
  if (btnUnconfirmCell) btnUnconfirmCell.onclick = () => setCellConfirm(key, false);
  const pickSearch = $("#pickSearch");
  if (pickSearch) {
    pickSearch.value = S.pickQ;
    pickSearch.addEventListener("input", (e) => { S.pickQ = e.target.value; renderPickList(); });
  }
  setupDrawerUpload(key, date, cat);
  setupDrawerNote(key);
  renderPickList();
}

function setupDrawerNote(key) {
  const input = $("#cellNoteInput");
  const save = $("#btnSaveNote");
  const clear = $("#btnClearNote");
  if (!input) return;
  const original = input.value;
  const doSave = async (text, tip) => {
    try {
      const res = await fetch("/api/cell/note", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key, note: text })
      });
      const j = await res.json();
      if (!j.ok) throw new Error(j.error || "保存失败");
      S.data = j.data;
      renderAll();
      toast(tip || (text ? "备注已保存" : "备注已清除"));
    } catch (err) {
      toast("备注保存失败：" + err.message);
    }
  };
  if (save) save.onclick = () => doSave(input.value);
  if (clear) clear.onclick = () => doSave("", "备注已清除");
  input.onkeydown = (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); doSave(input.value); }
  };
  input.onblur = () => {
    if (input.value !== original) doSave(input.value);
  };
}

function drawerUpStatus(msg, cls) {
  const el = $("#drawerUpStatus");
  if (!el) return;
  el.className = "upload-status" + (cls ? " " + cls : "");
  el.textContent = msg || "";
}

function setupDrawerUpload(key, date, cat) {
  const drop = $("#drawerDrop");
  const input = $("#drawerFile");
  if (!drop || !input) return;
  drop.onclick = () => input.click();
  input.onchange = () => {
    const files = input.files;
    uploadHere(files, key, date, cat);
    input.value = "";
  };
  ["dragenter", "dragover"].forEach(ev => drop.addEventListener(ev, (e) => {
    e.preventDefault();
    drop.classList.add("drag");
  }));
  ["dragleave", "drop"].forEach(ev => drop.addEventListener(ev, (e) => {
    e.preventDefault();
    drop.classList.remove("drag");
  }));
  drop.addEventListener("drop", (e) => {
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
      uploadHere(e.dataTransfer.files, key, date, cat);
    }
  });
}

async function uploadHere(fileList, key, date, cat) {
  const files = Array.from(fileList || []);
  if (!files.length) return;
  drawerUpStatus(`正在识别并上传 ${files.length} 个文件…`);
  const fd = new FormData();
  files.forEach(f => fd.append("files", f, f.name));
  let up;
  try {
    const res = await fetch("/api/upload", { method: "POST", body: fd });
    up = await res.json();
  } catch (e) {
    drawerUpStatus("上传失败：" + e.message, "err");
    return;
  }
  if (!up.ok) {
    drawerUpStatus("上传失败：" + (up.error || "未知错误"), "err");
    return;
  }
  const items = up.items || [];
  const valid = items.filter(it => !/不支持|超过/.test(it.error || ""));
  if (!valid.length) {
    drawerUpStatus("没有可用的票据：" + (items.map(it => it.error).filter(Boolean).join("；") || "文件无效"), "err");
    return;
  }
  drawerUpStatus(`识别完成，正在归档 ${valid.length} 张票据…`);
  const rows = valid.map(it => ({
    key: it.key, date: date, cat: cat,
    amount: it.amount == null ? "" : it.amount, as_expense: false
  }));
  let cf;
  try {
    const res = await fetch("/api/confirm_upload", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ batch: up.batch, rows: rows })
    });
    cf = await res.json();
  } catch (e) {
    drawerUpStatus("归档失败：" + e.message, "err");
    return;
  }
  if (!cf.ok) {
    drawerUpStatus("归档失败：" + (cf.error || "未知错误"), "err");
    return;
  }
  S.data = cf.data;
  const added = cf.added || [];
  if (added.length) {
    const cellNow = (S.data.analysis.cells || {})[key] || {};
    const existing = (cellNow.allocs && cellNow.allocs.length)
      ? cellNow.allocs.map(a => ({ id: a.id, amount: a.amount }))
      : (cellNow.ids || []).map(id => ({ id }));
    const entries = existing.concat(added.map(a => ({ id: a.id })))
      .filter((e, i, arr) => arr.findIndex(x => x.id === e.id) === i);
    const res = await fetch("/api/link", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key: key, entries: entries })
    });
    const lj = await res.json();
    if (!lj.ok) {
      drawerUpStatus("票据已归档，但自动关联失败：" + (lj.error || ""), "err");
      renderAll();
      return;
    }
    S.data.analysis = lj.analysis;
    S.data.links = lj.links;
  }
  renderAll();
  const noAmt = added.filter(a => !a.amount).length;
  const errs = (cf.errors || []).length ? `；${cf.errors.length} 个文件跳过` : "";
  toast(`已上传 ${added.length} 张票据并关联到 ${dateFull(date)} · ${cat}${noAmt ? `，其中 ${noAmt} 张未识别金额` : ""}${errs}`);
}


async function setCellConfirm(key, confirmed) {
  const res = await fetch("/api/cell/confirm", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ key: key, confirmed: !!confirmed })
  });
  const j = await res.json();
  if (!j.ok) return toast("保存确认状态失败：" + (j.error || ""));
  S.data = j.data;
  renderAll();
  toast(confirmed ? "已确认这笔费用" : "已撤销确认，保持待确认");
}

async function postCell(key, entries, msg) {
  const res = await fetch("/api/link", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ key, entries })
  });
  const j = await res.json();
  if (!j.ok) return toast("保存失败：" + (j.error || ""));
  S.data.analysis = j.analysis;
  S.data.links = j.links;
  renderAll();
  toast(msg || "已保存关联");
}

async function postUnlink(key, id) {
  const res = await fetch("/api/unlink", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ key, id })
  });
  const j = await res.json();
  if (!j.ok) return toast("取消失败：" + (j.error || ""));
  S.data = j.data;
  renderAll();
  toast("已取消关联，这张票不会再自动挂到本格");
}

async function postRevive(id) {
  const res = await fetch("/api/receipts/revive", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id })
  });
  const j = await res.json();
  if (!j.ok) return toast("恢复失败：" + (j.error || ""));
  S.data = j.data;
  renderAll();
  closeStat();
  toast("已恢复匹配，这张票重新参与自动核对");
}

async function clearCell(key) {
  const res = await fetch("/api/cell/clear", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ key })
  });
  const j = await res.json();
  if (!j.ok) return toast("保存失败：" + (j.error || ""));
  S.data = j.data;
  renderAll();
  toast("已恢复系统自动匹配");
}

async function postAllocations(id, allocations, msg) {
  const res = await fetch("/api/allocate", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ receipt_id: id, allocations })
  });
  const j = await res.json();
  if (!j.ok) return toast("保存失败：" + (j.error || ""));
  S.data = j.data;
  closeAllocModal();
  renderAll();
  toast(msg || `已分摊 ${money(j.allocated)}`);
}

function cellEntries(key, excludeId) {
  const c = S.data.analysis.cells[key] || { allocs: [] };
  return (c.allocs || []).filter(a => a.id !== excludeId)
    .map(a => ({ id: a.id, amount: a.amount }));
}

/* ---------------------------------------------------------------- 票据库 */
function renderLibrary() {
  const used = usedMap();
  const q = S.q.trim().toLowerCase();
  const list = S.data.receipts.filter(r => {
    const isLinked = !!used[r.id];
    if (S.filter === "linked" && !isLinked) return false;
    if (S.filter === "unlinked" && isLinked) return false;
    if (!q) return true;
    return [r.vendor, r.rel, r.doc_type, String(r.amount), r.date].join(" ").toLowerCase().includes(q);
  });

  const groups = {};
  for (const r of list) (groups[r.date || "未分类"] ||= []).push(r);

  let html = "";
  for (const [date, items] of Object.entries(groups)) {
    const total = items.reduce((a, b) => a + (b.amount || 0), 0);
    const un = items.filter(r => !used[r.id]).length;
    html += `<div class="day-group">
      <div class="day-head">
        <span class="d">${esc(date ? dateFull(date) : "未分类")}</span>
        <span class="t">${date ? weekday(date) : ""} · ${items.length} 张</span>
        ${un ? `<span class="t" style="color:var(--warn)">${un} 张未入账</span>` : ""}
        <span class="s">${money(total)}</span>
      </div>
      <div class="grid">
        ${items.map(r => {
          const ai = allocInfo(r.id);
          const badge = ai && ai.parts.length > 1 ? `${ai.parts.length} 天合计` : (used[r.id] ? esc(catOfKey(used[r.id])) : "未入账");
          return `<div class="gcard" data-view="${r.id}">
          <label class="pick" title="勾选后可批量删除"><input type="checkbox" data-pick="${r.id}" ${S.libPick.has(r.id) ? "checked" : ""}></label>
          <div class="pic">
            <img loading="lazy" src="${thumb(r.rel)}" alt="">
            <span class="badge ${used[r.id] ? "" : "un"}">${badge}</span>
          </div>
          <div class="info">
            <div class="amt">${r.amount ? money(r.amount) : "—"}</div>
            <div class="sub">${[r.time, r.vendor || r.doc_type].filter(Boolean).map(esc).join(" · ") || "&nbsp;"}</div>
            <div class="file">${esc(r.rel.split("\\").pop())}</div>
            <button class="mini del" data-delbill="${r.id}" title="只删当前清单票据库里的这一份，uploads 原件不动">删除这张票</button>
          </div>
        </div>`;
        }).join("")}
      </div>
    </div>`;
  }
  $("#libBody").innerHTML = html || `<div class="empty-hint" style="margin:18px 0">没有符合条件的票据</div>`;
  S.libPick = new Set([...S.libPick].filter(id => S.data.receipts.some(r => r.id === id)));
  syncPickBtn();
}

function syncPickBtn() {
  const btn = $("#btnDelPicked");
  if (!btn) return;
  const n = S.libPick ? S.libPick.size : 0;
  btn.style.display = n ? "" : "none";
  btn.textContent = `删除选中 (${n})`;
}

async function deleteReceipts(ids) {
  if (!ids || !ids.length) return;
  const res = await fetch("/api/receipts/delete", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ids })
  });
  const j = await res.json();
  if (!j.ok) return toast("删除失败：" + (j.error || ""));
  S.data = j.data;
  S.libPick = new Set();
  renderAll();
  toast(`已删除 ${ids.length} 张票`);
}

/* ---------------------------------------------------------------- 差异 */
function renderIssues() {
  const a = S.data.analysis, s = a.summary;
  const missRows = a.missing.map(m => `<tr>
      <td>${esc(dateFull(m.date))}</td><td>${m.cat}</td>
      <td class="r">${money(m.amount)}</td>
      <td class="r"><button class="mini view" data-cell="${m.date}|${m.cat}">查看当天票据</button></td>
    </tr>`).join("");
  const diffRows = a.diff.map(x => `<tr>
      <td>${esc(dateFull(x.date))}</td><td>${x.cat}</td>
      <td class="r">${money(x.listed)}</td><td class="r">${money(x.matched)}</td>
      <td class="r" style="color:var(--warn)">${x.diff > 0 ? "+" : ""}${num(x.diff)}</td>
      <td class="r"><button class="mini view" data-cell="${x.key}">查看</button></td>
    </tr>`).join("");
  const unlRows = a.unlinked.map(id => {
    const r = receiptById(id); if (!r) return "";
    return `<tr>
      <td>${esc(r.date ? dateFull(r.date) : "")}</td><td>${esc(r.doc_type || "")}</td>
      <td class="r">${money(r.amount || 0)}</td>
      <td class="file" title="${esc(r.rel)}">${esc(r.rel)}</td>
      <td class="r"><button class="mini view" data-view="${r.id}">查看</button></td>
    </tr>`;
  }).join("");
  const partRows = Object.entries(a.alloc || {}).filter(([, x]) => x.status === "partial").map(([id, x]) => {
    const r = receiptById(id); if (!r) return "";
    return `<tr>
      <td>${esc(r.date ? dateFull(r.date) : "")}</td><td>${esc(r.doc_type || "")}</td>
      <td class="r">${money(x.amount)}</td><td class="r">${money(x.allocated)}</td>
      <td class="r" style="color:var(--warn)">${money(x.remaining)}</td>
      <td class="r"><button class="mini alloc" data-alloc="${id}">继续分摊</button></td>
    </tr>`;
  }).join("");

  $("#issueBody").innerHTML = `
    <div class="issue-cards">
      <div class="issue-card a clickable" data-stat="missing" role="button" tabindex="0" title="点击查看缺票明细">
        <div class="l">清单有、票据缺</div><div class="v">${money(s.missing_amount)}</div>
        <div class="s">${s.missing_count} 个费用项没有对应票据</div><span class="go">查看明细 ›</span></div>
      <div class="issue-card b clickable" data-stat="unlinked" role="button" tabindex="0" title="点击查看未入账票据">
        <div class="l">票据有、清单无</div><div class="v">${money(s.unlinked_amount)}</div>
        <div class="s">${s.unlinked_count} 笔票据未挂到清单</div><span class="go">查看明细 ›</span></div>
      <div class="issue-card c clickable" data-stat="ok" role="button" tabindex="0" title="点击查看完全一致的项">
        <div class="l">完全一致</div><div class="v">${s.ok_count}</div>
        <div class="s">项票据金额与清单完全一致</div><span class="go">查看明细 ›</span></div>
    </div>

    <h2 style="font-size:13px;margin:22px 0 2px;border-left:3px solid var(--bad);padding-left:8px">缺票明细</h2>
    <table class="itable"><thead><tr><th style="width:230px">日期</th><th>科目</th><th class="r" style="width:150px">清单金额</th><th class="r" style="width:170px">操作</th></tr></thead>
      <tbody>${missRows || '<tr><td colspan="4">无</td></tr>'}</tbody></table>

    ${diffRows ? `<h2 style="font-size:13px;margin:22px 0 2px;border-left:3px solid var(--warn);padding-left:8px">金额不符</h2>
    <table class="itable"><thead><tr><th>日期</th><th>科目</th><th class="r">清单</th><th class="r">票据</th><th class="r">差额</th><th class="r">操作</th></tr></thead>
      <tbody>${diffRows}</tbody></table>` : ""}

    <h2 style="font-size:13px;margin:22px 0 2px;border-left:3px solid var(--warn);padding-left:8px">未入账票据</h2>
    <table class="itable"><thead><tr><th style="width:230px">日期</th><th style="width:150px">类型</th><th class="r" style="width:150px">金额</th><th>文件</th><th class="r" style="width:110px">操作</th></tr></thead>
      <tbody>${unlRows || '<tr><td colspan="5">无</td></tr>'}</tbody></table>

    ${partRows ? `<h2 style="font-size:13px;margin:22px 0 2px;border-left:3px solid var(--blue);padding-left:8px">跨天发票未分摊完</h2>
    <table class="itable"><thead><tr><th style="width:230px">票据日期</th><th style="width:150px">类型</th><th class="r">票面金额</th><th class="r">已分摊</th><th class="r">剩余</th><th class="r" style="width:130px">操作</th></tr></thead>
      <tbody>${partRows}</tbody></table>` : ""}`;
}

function openStat(kind) {
  const a = S.data.analysis, s = a.summary;
  let title = "", meta = "", rows = "", head = "";
  if (kind === "missing") {
    title = "清单有、票据缺";
    meta = `${s.missing_count} 个费用项 · 合计 ${money(s.missing_amount)}`;
    head = `<th style="width:220px">日期</th><th>科目</th><th class="r" style="width:150px">清单金额</th><th class="r" style="width:150px">操作</th>`;
    rows = (a.missing || []).map(m => `<tr>
      <td>${esc(dateFull(m.date))}</td><td>${esc(m.cat)}</td>
      <td class="r">${money(m.amount)}</td>
      <td class="r"><button class="mini view" data-cell="${m.date}|${m.cat}">查看当天票据</button></td></tr>`).join("");
    if (!rows) rows = `<tr><td colspan="4"><div class="stat-empty">没有缺票的费用项</div></td></tr>`;
  } else if (kind === "unlinked") {
    title = "票据有、清单无";
    meta = `${s.unlinked_count} 笔 · 合计 ${money(s.unlinked_amount)}`;
    head = `<th style="width:200px">日期</th><th style="width:140px">类型</th><th class="r" style="width:130px">金额</th><th>文件</th><th class="r" style="width:190px">操作</th>`;
    rows = (a.unlinked || []).map(id => {
      const r = receiptById(id);
      if (!r) return "";
      return `<tr><td>${esc(r.date ? dateFull(r.date) : "")}</td><td>${esc(r.doc_type || "")}</td>
        <td class="r">${money(r.amount || 0)}</td>
        <td class="file" title="${esc(r.rel)}">${esc((r.rel || "").split("\\").pop())}</td>
        <td class="r"><button class="mini view" data-view="${r.id}">查看</button>
        <button class="mini" data-revive="${r.id}" title="清掉这张票之前被「取消关联」的记忆，重新参与匹配">恢复匹配</button></td></tr>`;
    }).join("");
    if (!rows) rows = `<tr><td colspan="5"><div class="stat-empty">没有未入账的票据</div></td></tr>`;
  } else {
    title = "完全一致";
    meta = `${s.ok_count} 个费用项票据金额与清单一致`;
    head = `<th style="width:210px">日期</th><th>科目</th><th class="r" style="width:140px">清单金额</th><th class="r" style="width:140px">票据金额</th><th class="r" style="width:90px">票数</th><th class="r" style="width:90px">操作</th>`;
    const items = Object.entries(a.cells || {})
      .filter(([, c]) => c.status === "ok")
      .map(([k, c]) => ({ key: k, date: k.split("|")[0], cat: k.split("|")[1], c }))
      .sort((x, y) => x.date.localeCompare(y.date) || x.cat.localeCompare(y.cat));
    rows = items.map(it => `<tr>
      <td>${esc(dateFull(it.date))}</td><td>${esc(it.cat)}</td>
      <td class="r">${money(it.c.listed || 0)}</td><td class="r">${money(it.c.matched || 0)}</td>
      <td class="r">${(it.c.ids || []).length}</td>
      <td class="r"><button class="mini view" data-cell="${it.key}">查看</button></td></tr>`).join("");
    if (!rows) rows = `<tr><td colspan="6"><div class="stat-empty">还没有金额完全一致的项</div></td></tr>`;
  }
  $("#statTitle").textContent = title;
  $("#statMeta").textContent = meta;
  $("#statBody").innerHTML = `<table class="itable"><thead><tr>${head}</tr></thead><tbody>${rows}</tbody></table>`;
  $("#statModal").classList.add("on");
}
function closeStat() { $("#statModal").classList.remove("on"); }

function renderCounts() {
  $("#cntLib").textContent = S.data.receipts.length;
  $("#cntIssues").textContent = S.data.analysis.summary.missing_count + S.data.analysis.summary.diff_count + S.data.analysis.summary.unlinked_count + (S.data.analysis.summary.partial_count || 0);
}

/* ---------------------------------------------------------------- 预览 */
function openReceipt(id, rel) {
  const r = receiptById(id); if (!r) return;
  S.previewId = id;
  const files = (r.files && r.files.length ? r.files : [r.rel]).filter(Boolean);
  const current = rel && files.includes(rel) ? rel : files[0];
  const srcNames = r.sources || [];
  $("#modalTitle").textContent = `${r.amount ? money(r.amount) : "金额待确认"} · ${r.doc_type || ""}`;
  $("#modalMeta").textContent = [r.date ? dateFull(r.date) : "", r.time, r.vendor].filter(Boolean).join(" · ");
  $("#modalPath").textContent = current;
  $("#modalPath").title = current;
  const ai = allocInfo(id);
  $("#modalAlloc").textContent = ai && ai.parts.length > 1 ? "编辑多天分摊" : "关联到多天";
  $("#modalAlloc").onclick = () => { if (!r.amount) return toast("这张票没有识别出金额，无法分摊"); closeModal(); openAllocModal(id); };
  const rsBtn = $("#modalReassign");
  if (rsBtn) {
    const hasParts = ai && ai.parts && ai.parts.length;
    rsBtn.style.display = hasParts ? "" : "none";
    rsBtn.onclick = () => { closeModal(); openReassignModal(id); };
  }
  const body = $("#modalBody");
  body.innerHTML = "";
  if (files.length > 1) {
    const tabs = files.map((f, i) => `<button class="ftab${f === current ? " on" : ""}" data-filetab="${esc(f)}">
        ${esc(srcNames[i] || ("附件 " + (i + 1)))}<span>${esc(f.split("\\").pop())}</span></button>`).join("");
    body.insertAdjacentHTML("beforeend", `<div class="ftabs">${tabs}</div>`);
    body.querySelectorAll("[data-filetab]").forEach(btn => {
      btn.onclick = () => openReceipt(id, btn.dataset.filetab);
    });
  }
  const holder = document.createElement("div");
  holder.className = "fpreview";
  holder.innerHTML = /\.pdf$/i.test(current)
    ? `<iframe src="/file?p=${encodeURIComponent(current)}" title="pdf"></iframe>`
    : `<img src="/file?p=${encodeURIComponent(current)}" alt="">`;
  body.appendChild(holder);
  $("#modal").classList.add("on");
  $("#modalOpen").onclick = () => fetch("/api/open?p=" + encodeURIComponent(current));
  $("#modalReveal").onclick = () => fetch("/api/reveal?p=" + encodeURIComponent(current));
  const gotoBtn = $("#modalGoto");
  if (gotoBtn) {
    const cells = S.data.analysis.cells || {};
    const keys = Object.keys(cells).filter(k => (cells[k].ids || []).includes(id));
    const key = keys.find(k => k.split("|")[0] === r.date) || keys[0];
    gotoBtn.style.display = key ? "" : "none";
    gotoBtn.title = key ? "跳到对账明细里这张票关联的金额格子" : "";
    gotoBtn.onclick = () => {
      if (!key) return;
      closeModal();
      setTab("recon");
      const td = document.querySelector(`td.cell[data-key="${key}"]`);
      if (!td) return toast("这个金额在对账表里是隐藏的空行，先点「＋添加日期」或编辑日期显示");
      td.scrollIntoView({ block: "center", behavior: "smooth" });
      td.classList.add("flash");
      setTimeout(() => td.classList.remove("flash"), 1600);
      setTimeout(() => openDrawer(key), 320);
    };
  }
}
function closeModal() { $("#modal").classList.remove("on"); $("#modalBody").innerHTML = ""; }

function showNotice(title, text) {
  $("#noticeTitle").textContent = title || "提示";
  $("#noticeBody").textContent = text || "";
  $("#noticeModal").classList.add("on");
}

/* ---------------------------------------------------------------- 交互 */
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg; t.classList.add("on");
  clearTimeout(t._timer); t._timer = setTimeout(() => t.classList.remove("on"), 1800);
}

document.addEventListener("click", (e) => {
  const tab = e.target.closest(".tab");
  if (tab) { setTab(tab.dataset.tab); return; }

  const cell = e.target.closest(".cell.can");
  if (cell) { openDrawer(cell.dataset.key); return; }

  const allocBtn = e.target.closest("[data-alloc]");
  if (allocBtn) { openAllocModal(allocBtn.dataset.alloc, S.cellKey); return; }

  const pickBox = e.target.closest("[data-pick]");
  if (pickBox) {
    return;
  }
  const delBill = e.target.closest("[data-delbill]");
  if (delBill) {
    const r = receiptById(delBill.dataset.delbill);
    if (confirm(`删除这张票？\n\n${r ? dateFull(r.date) + " · " + money(r.amount) + " · " + (r.doc_type || "") : ""}\n只删当前清单票据库里的这一份副本，uploads 里的原件不动，删掉后不可恢复。`)) {
      deleteReceipts([delBill.dataset.delbill]);
    }
    return;
  }
  const view = e.target.closest("[data-view]");
  if (view) { openReceipt(view.dataset.view, view.dataset.rel); return; }

  const cellBtn = e.target.closest("[data-cell]");
  if (cellBtn) { closeStat(); openDrawer(cellBtn.dataset.cell); return; }

  const link = e.target.closest("[data-link]");
  if (link && S.cellKey) {
    const r = receiptById(link.dataset.link);
    if (!r) return;
    postCell(S.cellKey, [...cellEntries(S.cellKey), { id: r.id, amount: r.amount }], "已关联到此项");
    return;
  }
  const revive = e.target.closest("[data-revive]");
  if (revive) {
    postRevive(revive.dataset.revive);
    return;
  }
  const unlink = e.target.closest("[data-unlink]");
  if (unlink && S.cellKey) {
    const id = unlink.dataset.unlink;
    const info = allocInfo(id);
    if (info && info.parts && info.parts.length > 1) {
      // 跨多天分摊：只摘掉本格这一份，其他日期保留
      const rest = info.parts.filter(p => p.key !== S.cellKey)
        .map(p => ({ date: p.date, cat: p.cat, amount: p.amount }));
      postAllocations(id, rest, "已从本格移出，其他分摊保留");
    } else {
      postUnlink(S.cellKey, id);
    }
    return;
  }

  const chip = e.target.closest(".chip");
  if (chip) {
    document.querySelectorAll(".chip").forEach(x => x.classList.remove("on"));
    chip.classList.add("on");
    S.filter = chip.dataset.filter;
    renderLibrary();
  }
});

$("#drawerClose").onclick = closeDrawer;
$("#backdrop").onclick = closeDrawer;
$("#modalClose").onclick = closeModal;
$("#reassignClose").onclick = closeReassignModal;
$("#reassignModal").onclick = (e) => { if (e.target.id === "reassignModal") closeReassignModal(); };
$("#modal").onclick = (e) => { if (e.target.id === "modal") closeModal(); };
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeModal(); closeDrawer(); closeDayModal(); closeAllocModal(); closeListModal(); closeReassignModal(); } });

$("#libSearch").addEventListener("input", (e) => { S.q = e.target.value; renderLibrary(); });

// 导出报告：一个按钮，点开选格式
const reportWrap = $("#btnReport").closest(".dropwrap");
$("#btnReport").onclick = (e) => { e.stopPropagation(); reportWrap.classList.toggle("open"); };
document.addEventListener("click", (e) => {
  if (!e.target.closest(".dropwrap")) reportWrap.classList.remove("open");
});
$("#reportMenu").querySelectorAll("button").forEach((btn) => {
  btn.onclick = async () => {
    const fmt = btn.dataset.fmt;
    reportWrap.classList.remove("open");
    if (fmt === "print") { window.open("/report", "_blank"); return; }
    const label = { pdf: "PDF", xlsx: "Excel", csv: "CSV" }[fmt] || fmt.toUpperCase();
    btn.disabled = true;
    toast(`正在生成 ${label}…`);
    try {
      const res = await fetch(`/export.${fmt}`);
      if (!res.ok) throw new Error((await res.text()) || "生成失败");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = decodeURIComponent((res.headers.get("Content-Disposition") || "").match(/filename\*=UTF-8''([^;]+)/)?.[1] || `费用核对报告.${fmt}`);
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 4000);
      toast(`${label} 已生成，清单的「导出」文件夹里也存了一份`);
    } catch (err) {
      toast(`生成失败：${err.message || err}`);
    } finally {
      btn.disabled = false;
    }
  };
});

$("#btnRescan").onclick = async () => {
  $("#loadingTxt").textContent = "正在扫描当前清单的票据库…";
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/rescan", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "扫描失败");
    if (j.empty) {
      showNotice("票据库是空的",
        "当前清单票据库为空，请上传票据。\n\n上传方式：\n" +
        "· 顶部「录入核对」标签页里的「上传票据」区域，可批量拖入发票 / 行程单 / 支付截图；\n" +
        "· 也可以直接拖到对账表里要核对的那一格。\n\n" +
        "上传后票据会存进当前清单的 票据库\\，再点「重新扫描」就能入账。");
      return;
    }
    S.data = j.data;
    $("#scanTime").textContent = "· 扫描于 " + S.data.scanned_at;
    renderAll();
    toast("扫描完成（只扫当前清单的票据库）");
  } catch (err) {
    toast("扫描失败：" + err.message);
  } finally {
    $("#loading").classList.remove("on");
  }
};

$("#btnQuit").onclick = async () => {
  if (!confirm("关闭后台运行的核对工具？\n\n所有数据已实时保存，下次双击 exe 再打开即可。")) return;
  try {
    await fetch("/api/quit", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
  } catch (e) { /* 进程退出时连接会被断开，属正常 */ }
  $("#bye").classList.add("on");
};

/* ---------------------------------------------------------------- 录入核对 */
function bindDrop(dropSel, inputSel, handler) {
  const drop = $(dropSel), input = $(inputSel);
  if (!drop || !input) return;
  drop.onclick = () => input.click();
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => {
    e.preventDefault(); drop.classList.remove("over");
    if (e.dataTransfer.files && e.dataTransfer.files.length) handler(e.dataTransfer.files);
  });
  input.addEventListener("change", (e) => {
    if (e.target.files && e.target.files.length) handler(e.target.files);
    e.target.value = "";
  });
}

function billMatch(it) {
  if (!it.amount) return { cls: "bad", text: "金额为空，请填写或核对原件" };
  if (!it.date) return { cls: "warn", text: "日期未识别，请选择" };
  if (!it.cat) return { cls: "warn", text: "请选择科目" };
  const row = (S.data.list.rows || []).find(r => r.date === it.date);
  const v = row ? Number((row.values || {})[it.cat] || 0) : 0;
  if (v > 0 && Math.abs(v - it.amount) < 0.005) return { cls: "ok", text: "清单已有同额记录，入库后自动对上" };
  if (v > 0) return { cls: "warn", text: `清单该科目已有 ${money(v)}，入库后作为票据挂接（差 ${num(it.amount - v)}）` };
  return { cls: "ok", text: "清单中无对应记录 → 存入票据库（不写入清单）" };
}

function updateBillRow(it, tr) {
  const m = billMatch(it);
  const el = tr.querySelector(".match-note");
  if (!el) return;
  el.className = "match-note " + m.cls;
  el.textContent = m.text;
}

function updateBillSum() {
  const total = S.bills.reduce((a, b) => a + (Number(b.amount) || 0), 0);
  const box = $("#billSum");
  if (box) box.textContent = "票据合计 " + money(total);
  const btn = $("#btnConfirm");
  if (btn) btn.disabled = !S.bills.length;
}

function renderBills() {
  const wrap = $("#billList");
  if (!wrap) return;
  if (!S.bills.length) {
    wrap.innerHTML = `<div class="empty-hint" style="text-align:left;margin:10px 0">上传后在这里核对：每张票据会自动识别日期、金额和科目，可手动改正。</div>`;
    updateBillSum();
    return;
  }
  let html = `<table class="bill-table"><thead><tr>
    <th>文件</th><th style="width:118px">日期</th><th style="width:90px">金额</th>
    <th style="width:104px">科目</th><th>匹配情况</th><th style="width:26px"></th></tr></thead><tbody>`;
  for (const it of S.bills) {
    const m = billMatch(it);
    const opts = `<option value="">请选择</option>` + CATS.map(c => `<option ${it.cat === c ? "selected" : ""} value="${c}">${c}</option>`).join("");
    html += `<tr data-key="${esc(it.key)}">
      <td><div class="fname" title="${esc((it.zip ? it.zip + " / " : "") + it.name)}">${esc((it.zip ? it.zip + " / " : "") + it.name)}</div>
        <div class="ftype">${esc(it.doc_type || "")}${it.ocr_score && it.ocr_score < 60 ? " · 待核对" : ""}
          ${it.pv ? `<button class="btn mini view" data-pv="${esc(it.pv)}" title="打开原图核对金额">查看</button>` : ""}
        </div></td>
      <td><input type="date" class="e-date" value="${esc(it.date || "")}"></td>
      <td><input type="number" class="e-amount" step="0.01" min="0" value="${it.amount == null ? "" : it.amount}" placeholder="0.00"></td>
      <td><select class="e-cat">${opts}</select></td>
      <td><div class="match-note ${m.cls}">${esc(m.text)}</div></td>
      <td><button class="del" data-del="${esc(it.key)}" title="移除">✕</button></td>
    </tr>`;
  }
  html += `</tbody></table>`;
  wrap.innerHTML = html;
  wrap.querySelectorAll("tr[data-key]").forEach(tr => {
    const it = S.bills.find(x => x.key === tr.dataset.key);
    if (!it) return;
    tr.querySelector(".e-date").addEventListener("change", (e) => { it.date = e.target.value; updateBillRow(it, tr); updateBillSum(); });
    tr.querySelector(".e-amount").addEventListener("input", (e) => {
      it.amount = e.target.value === "" ? null : parseFloat(e.target.value);
      updateBillRow(it, tr); updateBillSum();
    });
    tr.querySelector(".e-cat").addEventListener("change", (e) => { it.cat = e.target.value; updateBillRow(it, tr); });
    const pvBtn = tr.querySelector("[data-pv]");
    if (pvBtn) pvBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      window.open("/pending?p=" + encodeURIComponent(pvBtn.dataset.pv), "_blank");
    });
  });
  updateBillSum();
}

async function uploadBills(files) {
  const fd = new FormData();
  for (const f of files) fd.append("files", f);
  $("#loadingTxt").textContent = `正在识别 ${files.length} 个文件…`;
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/upload", { method: "POST", body: fd });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "上传失败");
    S.batch = j.batch;
    S.bills = j.items.map(x => Object.assign({}, x));
    renderBills();
    if ($("#checkAmount").value) checkAmount();
    const okN = S.bills.filter(x => x.amount).length;
    toast(`识别完成：${okN}/${S.bills.length} 个有金额，请核对后入库`);
  } catch (err) {
    toast("识别失败：" + err.message);
  } finally {
    $("#loading").classList.remove("on");
  }
}

async function confirmBills() {
  if (!S.batch || !S.bills.length) return;
  const bad = S.bills.filter(it => !it.amount || !it.cat);
  if (bad.length) { toast("还有票据缺金额或科目，请补全"); return; }
  if (!S.bills.every(it => it.date)) { toast("还有票据没有日期，请选择"); return; }
  const rows = S.bills.map(it => ({
    key: it.key, date: it.date, cat: it.cat, amount: Number(it.amount),
    as_expense: $("#autoExpense").checked
  }));
  $("#loadingTxt").textContent = "正在入库并重新核对…";
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/confirm_upload", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ batch: S.batch, rows })
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "入库失败");
    S.data = j.data;
    S.batch = null; S.bills = [];
    renderBills(); renderAll();
    $("#scanTime").textContent = "· 扫描于 " + S.data.scanned_at;
    toast(j.created
      ? `已存入票据库 ${j.moved} 张，另外补记清单费用 ${j.created} 笔`
      : `已存入票据库 ${j.moved} 张；清单里没对应记录的，先留在票据库，可随时手动关联`);
  } catch (err) {
    toast("入库失败：" + err.message);
  } finally {
    $("#loading").classList.remove("on");
  }
}

async function clearCurrentList() {
  const rows = (S.data && S.data.list && S.data.list.rows) || [];
  if (!rows.length) { toast("当前清单已经是空的"); return; }
  const total = rows.reduce((a, r) => a + Object.values(r.values || {}).reduce((x, y) => x + (Number(y) || 0), 0), 0);
  if (!confirm(`清空当前清单？\n\n会清掉 ${rows.length} 天的 ${money(total)} 清单记录和所有关联；\n票据仍然留在票据库，变成「未入账」，随时能重新关联或重新导入清单。\n（清空前会自动备份到 data\\list.backup.json）`)) return;
  $("#loadingTxt").textContent = "正在清空清单…";
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/list/clear", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "清空失败");
    S.data = j.data;
    renderAll();
    toast(`清单已清空（${j.cleared} 天），${j.receipts} 张票据仍在票据库`);
  } catch (err) {
    toast("清空失败：" + err.message);
  } finally {
    $("#loading").classList.remove("on");
  }
}

async function checkAmount() {
  const v = parseFloat($("#checkAmount").value);
  if (!v || v <= 0) { toast("请输入大于 0 的金额"); return; }
  try {
    const res = await fetch("/api/check", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ amount: v })
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "核对失败");
    let html = `<div class="vr ${j.level}"><div><b>${esc(j.verdict)}</b>`;
    if (j.list.length) {
      html += `<div class="hit">清单里：` + j.list.map(h => `${esc(h.label)} · ${esc(h.cat)} · ${money(h.amount)}`).join("；") + `</div>`;
    }
    if (j.receipts.length) {
      html += `<div class="hit">票据里：` + j.receipts.map(r =>
        `${esc(r.date ? dateFull(r.date) : "")} · ${esc(r.doc_type)} · ${money(r.amount)} <button class="mini view" data-view="${esc(r.id)}">查看</button>`
      ).join("；") + `</div>`;
    }
    const upSum = S.bills.reduce((a, b) => a + (Number(b.amount) || 0), 0);
    if (upSum > 0) {
      const d = upSum - v;
      html += `<div class="hit">本次上传 ${S.bills.length} 张，合计 ${money(upSum)}，` +
        (Math.abs(d) < 0.005 ? "与输入金额一致 ✓" : `与输入差 ${d > 0 ? "+" : ""}${money(d)}`) + `</div>`;
    }
    html += `</div></div>`;
    $("#checkResult").innerHTML = html;
  } catch (err) {
    toast("核对失败：" + err.message);
  }
}

/* ---------------- Excel 导入 ---------------- */
async function importSheet(file) {
  const fd = new FormData();
  fd.append("files", file);
  $("#loadingTxt").textContent = "正在解析表格…";
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/import_sheet", { method: "POST", body: fd });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "解析失败");
    S.sheetToken = j.token;
    renderSheet(j);
    $("#btnApplyXls").disabled = false;
    toast("表格解析完成，请预览后导入");
  } catch (err) {
    $("#xlsPreview").innerHTML = `<div class="empty-hint" style="text-align:left;color:var(--bad)">${esc(err.message)}</div>`;
    $("#btnApplyXls").disabled = true;
    toast("解析失败：" + err.message);
  } finally {
    $("#loading").classList.remove("on");
  }
}

function renderSheet(j) {
  const rows = (j.preview || []).map(r => {
    const parts = CATS.filter(c => Math.abs(Number((r.values || {})[c] || 0)) > 0.005)
      .map(c => `${c} ${num(r.values[c])}`);
    const total = CATS.reduce((a, c) => a + Number((r.values || {})[c] || 0), 0);
    return `<tr><td>${esc(r.label || r.date)}</td><td>${esc(parts.join(" / "))}</td><td class="r">${num(total)}</td></tr>`;
  }).join("");
  const dtotal = Number(j.declared_total || 0);
  const warnTotal = dtotal > 0 && Math.abs(dtotal - j.totals["合计"]) > 0.01;
  const warns = (j.warnings || []).map(w => `<div>· ${esc(w)}</div>`).join("");
  $("#xlsPreview").innerHTML = `
    <div class="xls-head">
      <span class="pill">${esc(j.format)}</span>
      <span class="pill">${j.item_count} 条明细 · ${j.rows.length} 天</span>
    </div>
    <table class="xls-table"><thead><tr><th>日期</th><th>科目明细</th><th class="r" style="width:80px">小计</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="3">没有可用数据</td></tr>'}</tbody></table>
    ${j.rows.length > 10 ? `<div class="tip">只预览前 10 天，共 ${j.rows.length} 天。</div>` : ""}
    <div class="xls-total">识别合计 <b>${money(j.totals["合计"])}</b>${dtotal ? ` · 表内合计 ${money(dtotal)}${warnTotal ? "（不一致，请检查）" : ""}` : ""}</div>
    ${warns ? `<div class="xls-warn">${warns}</div>` : ""}`;
}

async function applySheet() {
  if (!S.sheetToken) return;
  const mode = $("#xlsMode").value;
  $("#loadingTxt").textContent = "正在导入费用清单…";
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/apply_sheet", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: S.sheetToken, mode })
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "导入失败");
    S.data = j.data;
    S.sheetToken = null;
    renderAll();
    $("#scanTime").textContent = "· 扫描于 " + S.data.scanned_at;
    $("#btnApplyXls").disabled = true;
    $("#xlsPreview").innerHTML = `<div class="empty-hint" style="text-align:left;color:var(--ok)">已导入 ${j.dates} 天的费用，${mode === "replace" ? "原清单已替换" : "已追加合并"}（原清单备份在 data/list.backup.json）。</div>`;
    toast(`已导入 ${j.dates} 天费用`);
  } catch (err) {
    toast("导入失败：" + err.message);
  } finally {
    $("#loading").classList.remove("on");
  }
}

/* ---------------- 新建 / 切换清单 ---------------- */
function openListModal() {
  const d = new Date();
  $("#listName").value = `新清单 · ${d.getMonth() + 1}月${d.getDate()}日`;
  const blank = document.querySelector('input[name="listMode"][value="blank"]');
  if (blank) blank.checked = true;
  $("#listModal").classList.add("on");
  setTimeout(() => $("#listName").focus(), 30);
}

function closeListModal() {
  $("#listModal").classList.remove("on");
}

async function createNewList() {
  const name = $("#listName").value.trim();
  if (!name) return toast("请填写清单名称");
  const mode = (document.querySelector('input[name="listMode"]:checked') || {}).value || "blank";
  $("#loadingTxt").textContent = "正在创建清单…";
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/list/create", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, mode })
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "创建失败");
    S.data = j.data;
    S.sheetToken = null;
    $("#btnApplyXls").disabled = true;
    $("#xlsPreview").innerHTML = `<div class="empty-hint">还没有导入表格。导入后会先预览识别结果，再确认写入。</div>`;
    closeListModal(); closeDrawer(); renderAll();
    $("#scanTime").textContent = "· 扫描于 " + S.data.scanned_at;
    toast(`已新建「${name}」`);
  } catch (err) {
    toast("创建失败：" + err.message);
  } finally {
    $("#loading").classList.remove("on");
  }
}

async function switchList(id) {
  if (!id || (S.data.list && id === S.data.list.id)) return;
  $("#loadingTxt").textContent = "正在切换清单…";
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/list/switch", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id })
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "切换失败");
    S.data = j.data;
    S.sheetToken = null;
    $("#btnApplyXls").disabled = true;
    $("#xlsPreview").innerHTML = `<div class="empty-hint">还没有导入表格。导入后会先预览识别结果，再确认写入。</div>`;
    closeDrawer(); renderAll();
    $("#scanTime").textContent = "· 扫描于 " + S.data.scanned_at;
    toast(`已切换到「${S.data.list.name}」`);
  } catch (err) {
    toast("切换失败：" + err.message);
    renderListBar();
  } finally {
    $("#loading").classList.remove("on");
  }
}

async function renameCurrentList() {
  const old = (S.data.list && S.data.list.name) || "";
  const name = prompt("修改清单名称：", old);
  if (name === null) return;
  const clean = name.trim();
  if (!clean) return toast("清单名称不能为空");
  if (clean === old) return;
  $("#loadingTxt").textContent = "正在修改清单名称…";
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/list/rename", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: clean })
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "重命名失败");
    S.data = j.data;
    renderAll();
    toast(`已改名为「${S.data.list.name}」`);
  } catch (err) {
    toast("重命名失败：" + err.message);
  } finally {
    $("#loading").classList.remove("on");
  }
}

async function openListFolder() {
  try {
    const res = await fetch("/api/list/folder", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}"
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "清单文件夹不存在");
    toast(`已打开「${j.name || "清单文件夹"}」`);
  } catch (err) {
    toast("打开清单文件夹失败：" + err.message);
  }
}

async function deleteCurrentList() {
  const lists = (S.data.lists && S.data.lists.lists) || [];
  if (lists.length <= 1) return toast("至少要保留一份清单");
  const id = S.data.list.id;
  const name = S.data.list.name;
  const rows = (S.data.list.rows || []).length;
  if (!confirm(`确定删除清单「${name}」吗？\n\n这份清单有 ${rows} 个日期。删除前会自动备份到 data/deleted/，票据和源文件夹不受影响。`)) return;
  $("#loadingTxt").textContent = "正在删除清单…";
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/list/delete", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id })
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "删除失败");
    S.data = j.data;
    S.sheetToken = null;
    $("#btnApplyXls").disabled = true;
    $("#xlsPreview").innerHTML = `<div class="empty-hint">还没有导入表格。导入后会先预览识别结果，再确认写入。</div>`;
    closeDrawer(); renderAll();
    $("#scanTime").textContent = "· 扫描于 " + S.data.scanned_at;
    toast(`已删除「${name}」，当前是「${S.data.list.name}」`);
  } catch (err) {
    toast("删除失败：" + err.message);
  } finally {
    $("#loading").classList.remove("on");
  }
}

async function clearAllLibraries() {
  const raw = (S.data && S.data.lists) || [];
  const n = Array.isArray(raw) ? raw.length : Object.keys(raw).length;
  if (!confirm(`清空所有清单（共 ${n} 份）的票据库？\n\n会删掉 uploads 里所有上传的票据文件，以及每份清单文件夹 票据库\\ 里的副本，并解除全部关联和确认。\n清空后界面会变成全部缺票，需要重新上传。\n\n清空前会自动把 uploads 复制一份到 data\\backup_clear_日期时间\\uploads\\，万一删错了能从那里找回。\n确定要继续吗？`)) return;
  $("#loadingTxt").textContent = "正在清空所有清单票据库…";
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/libraries/clear_all", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: "{}"
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "清空失败");
    S.data = j.data;
    closeDrawer(); renderAll();
    $("#scanTime").textContent = "· 扫描于 " + S.data.scanned_at;
    toast(`已清空 ${j.lists || 0} 份清单的票据库，uploads 里删掉 ${j.uploads || 0} 个上传件（备份在 ${String(j.backup || "").split("\\").pop() || "data 目录"}）`);
  } catch (err) {
    toast("清空失败：" + err.message);
  } finally {
    $("#loading").classList.remove("on");
  }
}

async function clearBills() {
  const name = (S.data && S.data.list && S.data.list.name) || "当前清单";
  if (!confirm(`清空「${name}」的票据库？\n\n只清空这份清单文件夹下 票据库\\ 里的副本和它自己的关联，不动 uploads 里的原件，也不影响别的清单。\n清空后可以重新上传，或点右上角「重新扫描」按票据库重建。`)) return;
  $("#loadingTxt").textContent = "正在清空票据库…";
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/receipts/clear", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: "{}"
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "清空失败");
    S.data = j.data;
    closeDrawer(); renderAll();
    $("#scanTime").textContent = "· 扫描于 " + S.data.scanned_at;
    toast(`「${name}」的票据库已清空（移除 ${j.removed || 0} 个副本），uploads 里的原件没动`);
  } catch (err) {
    toast("清空失败：" + err.message);
  } finally {
    $("#loading").classList.remove("on");
  }
}

/* ---------------- 按天添加 / 编辑 / 删除 ---------------- */
function renderDayCats(row, draft) {
  $("#dayCats").innerHTML = CATS.map(c => {
    const fallback = row && row.values && row.values[c] ? row.values[c] : "";
    const v = draft && draft[c] !== undefined && draft[c] !== "" ? draft[c] : fallback;
    return `<label class="day-cat"><span>${esc(c)}</span><input type="number" step="0.01" data-cat="${esc(c)}" value="${v}" placeholder="0"></label>`;
  }).join("");
}

function openDayModal(date) {
  S.dayDate = date || null;
  const row = date ? ((S.data.list.rows || []).find(r => r.date === date) || null) : null;
  $("#dayTitle").textContent = date ? `编辑 ${dateFull(date)}` : "添加日期";
  $("#dayMeta").textContent = date ? "改完保存，立即重新核对" : "填好后保存，立即重新核对；金额留空按 0 处理";
  $("#dayDate").value = date || "";
  $("#dayDate").disabled = false;
  $("#dayDate").title = date ? "日期填错了可以直接改，保存后金额、备注、关联票据都会跟着走" : "";
  $("#dayMeta").textContent = date ? "改日期或金额后保存，立即重新核对" : "填好后保存，立即重新核对；金额留空按 0 处理";
  $("#dayNote").value = row ? (row.note || "") : "";
  renderDayCats(row);
  $("#dayDelete").style.display = date ? "" : "none";
  $("#dayModal").classList.add("on");
}

async function addCategory() {
  const name = prompt("新增费用项目名称（所有日期、所有清单都会增加这一列）：", "");
  if (name === null) return;
  const clean = name.trim();
  if (!clean) return toast("项目名称不能为空");
  const wasOpen = $("#dayModal").classList.contains("on");
  let draft = null;
  if (wasOpen) {
    const values = {};
    document.querySelectorAll("#dayCats input").forEach(i => { values[i.dataset.cat] = i.value; });
    draft = { values, note: $("#dayNote").value, date: $("#dayDate").value };
  }
  $("#loadingTxt").textContent = "正在新增费用项目…";
  $("#loading").classList.add("on");
  try {
    const res = await fetch("/api/cat/add", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: clean })
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "新增失败");
    S.data = j.data;
    applyCategories(S.data);
    renderAll();
    if (wasOpen) {
      const row = draft.date ? ((S.data.list.rows || []).find(r => r.date === draft.date) || null) : null;
      renderDayCats(row, draft.values);
      $("#dayNote").value = draft.note;
    }
    toast(`已新增项目「${clean}」`);
  } catch (err) {
    toast("新增项目失败：" + err.message);
  } finally {
    $("#loading").classList.remove("on");
  }
}

function closeDayModal() {
  $("#dayModal").classList.remove("on");
  S.dayDate = null;
}

/* ---------------------------------------------------------------- 编辑科目 */
async function catApi(path, payload) {
  const res = await fetch(path, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
  const j = await res.json();
  if (!j.ok) throw new Error(j.error || "操作失败");
  S.data = j.data;
  applyCategories(S.data);
  renderAll();
  renderCatList();
  return j;
}

function openCatModal() {
  $("#catModal").classList.add("on");
  renderCatList();
}

function closeCatModal() {
  $("#catModal").classList.remove("on");
}

function renderCatList() {
  const box = $("#catList");
  if (!box) return;
  const cells = (S.data && S.data.analysis && S.data.analysis.cells) || {};
  const totals = {};
  for (const k in cells) {
    const tail = k.slice(k.indexOf("|") + 1);
    totals[tail] = (totals[tail] || 0) + (cells[k].listed || 0);
  }
  box.innerHTML = CATS.map((c, i) => `
    <div class="cat-row">
      <span class="cat-idx">${i + 1}</span>
      <span class="cat-name">${esc(c)}</span>
      <span class="cat-amt" title="这一列在当前清单里的合计">${totals[c] ? money(totals[c]) : "—"}</span>
      <div class="cat-acts">
        <button class="btn mini" data-mv="${esc(c)}" data-delta="-1" ${i === 0 ? "disabled" : ""} title="左移">←</button>
        <button class="btn mini" data-mv="${esc(c)}" data-delta="1" ${i === CATS.length - 1 ? "disabled" : ""} title="右移">→</button>
        <button class="btn mini" data-ren="${esc(c)}">改名</button>
        <button class="btn mini danger" data-del="${esc(c)}">删除</button>
      </div>
    </div>`).join("");
}

async function catListClick(e) {
  const b = e.target.closest("button");
  if (!b) return;
  const mv = b.dataset.mv, ren = b.dataset.ren, del = b.dataset.del;
  try {
    if (mv) {
      await catApi("/api/cat/move", { name: mv, delta: Number(b.dataset.delta) });
      return;
    }
    if (ren) {
      const nn = prompt(`把科目「${ren}」改成：`, ren);
      if (nn === null) return;
      if (!nn.trim()) return toast("名称不能为空");
      await catApi("/api/cat/rename", { old: ren, new: nn.trim() });
      toast(`已改名为「${nn.trim()}」`);
      return;
    }
    if (del) {
      if (CATS.length <= 1) return toast("至少要保留一个科目");
      try {
        await catApi("/api/cat/delete", { name: del });
        toast(`已删除科目「${del}」`);
      } catch (err) {
        const msg = String(err.message || "");
        if (!msg.includes("还有")) throw err;
        if (!confirm(`「${del}」${msg.replace(`「${del}」`, "")}\n\n确定删除吗？这一列的金额和已关联的票据会一起清掉，票据本身仍留在票据库。`)) return;
        await catApi("/api/cat/delete", { name: del, force: true });
        toast(`已删除科目「${del}」`);
      }
    }
  } catch (err) {
    toast("操作失败：" + err.message);
  }
}

async function saveDay() {
  const date = $("#dayDate").value;
  if (!date) { toast("请选择日期"); return; }
  const values = {};
  document.querySelectorAll("#dayCats input").forEach(i => { values[i.dataset.cat] = i.value; });
  const note = $("#dayNote").value;
  const oldDate = S.dayDate;
  try {
    if (oldDate && date !== oldDate) {
      const r1 = await fetch("/api/day/date", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ old: oldDate, new: date })
      });
      const j1 = await r1.json();
      if (!j1.ok) throw new Error(j1.error || "改日期失败");
      S.data = j1.data;
    }
    const res = await fetch("/api/day/save", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ date, values, note })
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "保存失败");
    S.data = j.data;
    closeDayModal(); closeDrawer(); renderAll();
    $("#scanTime").textContent = "· 扫描于 " + S.data.scanned_at;
    toast(oldDate && date !== oldDate ? `已把 ${dateFull(oldDate)} 改成 ${dateFull(date)}` : (j.created ? `已添加 ${dateFull(date)}` : `已更新 ${dateFull(date)}`));
  } catch (err) {
    toast("保存失败：" + err.message);
  }
}

async function deleteDay() {
  const date = S.dayDate;
  if (!date) return;
  if (!confirm(`确定删除 ${dateFull(date)} 这一天的清单记录？\n\n票据不会被删除，会变成「未入账」。`)) return;
  try {
    const res = await fetch("/api/day/delete", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ date })
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "删除失败");
    S.data = j.data;
    closeDayModal(); closeDrawer(); renderAll();
    $("#scanTime").textContent = "· 扫描于 " + S.data.scanned_at;
    toast(`已删除 ${dateFull(date)}，票据已保留`);
  } catch (err) {
    toast("删除失败：" + err.message);
  }
}

/* ---------------- 分摊改挂（选错票时一键换到对的票） ---------------- */
function openReassignModal(id) {
  const r = receiptById(id);
  if (!r) return;
  const ai = allocInfo(id);
  if (!ai || !ai.parts || !ai.parts.length) { toast("这张票还没有分摊，无需改挂"); return; }
  S.reassign = { id, q: "" };
  $("#reassignTitle").textContent = `把 ${money(r.amount)} 的分摊改挂到别的票`;
  $("#reassignMeta").textContent = `原票：${[r.vendor, r.rel.split("\\").pop()].filter(Boolean).join(" · ")} · 只列票面金额同样是 ${money(r.amount)} 的票`;
  const box = $("#reassignSearch");
  box.value = "";
  box.oninput = () => { S.reassign.q = box.value.trim().toLowerCase(); renderReassignList(); };
  $("#reassignModal").classList.add("on");
  renderReassignList();
}

function closeReassignModal() {
  $("#reassignModal").classList.remove("on");
  S.reassign = null;
}

function renderReassignList() {
  if (!S.reassign) return;
  const src = receiptById(S.reassign.id);
  const box = $("#reassignList");
  if (!src || !box) return;
  const amt = Number(src.amount || 0);
  const q = S.reassign.q;
  const pool = (S.data.receipts || []).filter(r => r.id !== src.id).map(r => {
    const same = r.amount && Math.abs(Number(r.amount) - amt) < 0.006;
    return { r, same, diff: Math.abs(Number(r.amount || 0) - amt) };
  }).filter(x => x.same);
  let list = pool.filter(x => !q || [x.r.date, String(x.r.amount), x.r.vendor, x.r.doc_type, x.r.rel].join(" ").toLowerCase().includes(q));
  list.sort((a, b) => (a.r.date || "").localeCompare(b.r.date || ""));
  if (!list.length) {
    box.innerHTML = `<div class="empty-hint" style="text-align:left">没有票面金额同样是 ${money(amt)} 的票。<br>如果只是这张票的分摊金额要调整，用「编辑多天分摊」改；如果是选错了票，需要先有一张金额相同的票。</div>`;
    return;
  }
  box.innerHTML = list.slice(0, 30).map(({ r }) => {
    const used = allocInfo(r.id);
    const tag = used && used.parts.length ? `<span class="rtag">已用于 ${used.parts.length} 处</span>` : "";
    return `<div class="rpick" data-to="${r.id}">
      <span class="ra">${r.amount ? money(r.amount) : "—"}</span>
      <span class="rd">${esc(r.date ? dateFull(r.date) : "未分类")}</span>
      <span class="rf" title="${esc(r.rel)}">${esc([r.vendor, r.doc_type, r.rel.split("\\").pop()].filter(Boolean).join(" · "))}</span>
      ${tag}
    </div>`;
  }).join("");
  box.querySelectorAll(".rpick").forEach(el => {
    el.onclick = () => {
      const to = el.dataset.to;
      if (!to) return;
      if (!confirm("把这张票的全部分摊改挂到这张票上？分摊金额和日期都不变。")) return;
      doReassign(S.reassign.id, to);
    };
  });
}

async function doReassign(from, to) {
  try {
    const res = await fetch("/api/receipt/reassign", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ from, to })
    });
    const j = await res.json();
    if (!j.ok) throw new Error(j.error || "改挂失败");
    S.data = j.data;
    closeReassignModal();
    renderAll();
    toast("已改挂到新的票，分摊金额不变");
  } catch (err) {
    toast("改挂失败：" + err.message);
  }
}

/* ---------------- 多日期分摊 ---------------- */
function listDateOptions() {
  return (S.data.list.rows || []).slice().sort((a, b) => a.date.localeCompare(b.date))
    .map(r => ({ date: r.date, label: r.label || dateFull(r.date) }));
}

function listedAmount(date, cat) {
  const row = (S.data.list.rows || []).find(r => r.date === date);
  return Number(((row || {}).values || {})[cat] || 0);
}

const allocAmtOk = (v) => v !== "" && v !== null && v !== undefined
  && Number.isFinite(Number(v)) && Math.abs(Number(v)) >= 0.005;

function nextAllocDate(cat, rows) {
  const opts = listDateOptions();
  const used = new Set(rows.map(r => r.date));
  const avail = opts.filter(o => !used.has(o.date) && (cat ? listedAmount(o.date, cat) > 0 : true));
  const last = rows.length ? rows[rows.length - 1].date : "";
  if (last) {
    const after = avail.find(o => o.date > last);
    if (after) return after.date;
  }
  return (avail[0] || opts[0] || {}).date || "";
}

function openAllocModal(id, key) {
  const r = receiptById(id);
  if (!r) return;
  if (!r.amount) { toast("这张票没有识别出金额，无法分摊"); return; }
  const dates = listDateOptions();
  if (!dates.length) { toast("清单里还没有日期，请先添加日期"); return; }
  const info = allocInfo(id);
  let rows = [];
  if (info && info.parts.length) {
    rows = info.parts.map(p => ({ date: p.date, cat: p.cat, amount: p.amount }));
  } else if (key && S.data.analysis.cells[key]) {
    const c = S.data.analysis.cells[key];
    const d = dateOfKey(key), ct = catOfKey(key);
    rows = [{ date: d, cat: ct, amount: Number(c.listed || 0) > 0 ? c.listed : r.amount }];
  } else {
    const d = r.date && dates.some(x => x.date === r.date) ? r.date : dates[0].date;
    const ct = CATS.includes(r.cat) ? r.cat : (CATS.includes(r.hint) ? r.hint : "");
    rows = [{ date: d, cat: ct, amount: r.amount }];
  }
  S.alloc = { id, key: key || null, rows };
  $("#allocModal").classList.add("on");
  renderAlloc();
}

function closeAllocModal() {
  $("#allocModal").classList.remove("on");
  S.alloc = null;
}

function refreshAllocRow(el, row) {
  const listed = listedAmount(row.date, row.cat);
  const amt = Number(row.amount || 0);
  const diff = Math.round((amt - listed) * 100) / 100;
  const note = el.querySelector(".a-list");
  if (!note) return;
  if (Math.abs(listed) >= 0.005) {
    const off = Math.abs(diff) > 0.005;
    note.className = "a-list" + (off ? " off" : " ok");
    note.textContent = `清单 ${money(listed)}` + (off ? ` · 差 ${diff > 0 ? "+" : ""}${num(diff)}` : " · 一致");
  } else {
    note.className = "a-list";
    note.textContent = "清单此项为 0";
  }
}

function renderAlloc() {
  if (!S.alloc) return;
  const r = receiptById(S.alloc.id); if (!r) return;
  const info = allocInfo(r.id);
  $("#allocTitle").textContent = `多日期分摊 · ${r.doc_type || "票据"}`;
  $("#allocMeta").textContent = `票面 ${money(r.amount)} · ${r.date ? dateFull(r.date) : "日期未识别"} · ${r.rel.split("\\").pop()}`;
  $("#allocClear").style.display = info && info.parts.length ? "" : "none";

  const dates = listDateOptions();
  let html = "";
  for (let i = 0; i < S.alloc.rows.length; i++) {
    const row = S.alloc.rows[i];
    const dOpts = dates.map(o => `<option value="${o.date}" ${row.date === o.date ? "selected" : ""}>${esc(o.label)} · ${o.date}</option>`).join("");
    const cOpts = `<option value="">请选择</option>` + CATS.map(c => `<option value="${c}" ${row.cat === c ? "selected" : ""}>${c}</option>`).join("");
    const listed = listedAmount(row.date, row.cat);
    const diff = Math.round((Number(row.amount || 0) - listed) * 100) / 100;
    const hasListed = Math.abs(listed) >= 0.005;
    const listCls = !hasListed ? "" : (Math.abs(diff) > 0.005 ? " off" : " ok");
    const listTxt = hasListed
      ? `清单 ${money(listed)}${Math.abs(diff) > 0.005 ? ` · 差 ${diff > 0 ? "+" : ""}${num(diff)}` : " · 一致"}`
      : "清单此项为 0";
    html += `<div class="alloc-row" data-i="${i}">
      <select class="a-date">${dOpts}</select>
      <select class="a-cat">${cOpts}</select>
      <div class="a-amt">
        <input type="number" class="a-num" step="0.01" value="${row.amount == null || row.amount === "" ? "" : row.amount}" placeholder="0.00">
        <div class="a-list${listCls}">${listTxt}</div>
      </div>
      <button class="a-del" data-delrow="${i}" title="删除这一行">✕</button>
    </div>`;
  }
  $("#allocRows").innerHTML = html;

  $("#allocRows").querySelectorAll(".alloc-row").forEach(el => {
    const i = Number(el.dataset.i);
    const row = S.alloc.rows[i];
    el.querySelector(".a-date").addEventListener("change", e => { row.date = e.target.value; refreshAllocRow(el, row); updateAllocSummary(); });
    el.querySelector(".a-cat").addEventListener("change", e => { row.cat = e.target.value; refreshAllocRow(el, row); updateAllocSummary(); });
    el.querySelector(".a-num").addEventListener("input", e => {
      row.amount = e.target.value === "" ? "" : parseFloat(e.target.value);
      refreshAllocRow(el, row); updateAllocSummary();
    });
    el.querySelector(".a-del").addEventListener("click", () => {
      S.alloc.rows.splice(i, 1);
      renderAlloc();
    });
  });
  updateAllocSummary();
}

function updateAllocSummary() {
  if (!S.alloc) return;
  const r = receiptById(S.alloc.id); if (!r) return;
  const rows = S.alloc.rows;
  const total = Math.round(rows.reduce((a, b) => a + (Number(b.amount) || 0), 0) * 100) / 100;
  const diff = Math.round((total - r.amount) * 100) / 100;
  const keys = rows.map(x => `${x.date}|${x.cat}`);
  const dup = keys.some((k, i) => k !== "|" && keys.indexOf(k) !== i);
  const incomplete = !rows.length || rows.some(x => !x.date || !x.cat || !allocAmtOk(x.amount));
  $("#allocSummary").innerHTML = `<span>票面金额 <b>${money(r.amount)}</b></span><span>已分摊 <b>${money(total)}</b></span><span>${rows.length} 天</span>`;
  const el = $("#allocDiff");
  if (dup) { el.className = "alloc-diff bad"; el.textContent = "有重复的日期 + 科目"; }
  else if (incomplete) { el.className = "alloc-diff bad"; el.textContent = "请补全每行的日期、科目和金额"; }
  else if (Math.abs(diff) < 0.005) { el.className = "alloc-diff ok"; el.textContent = "合计与票面一致 ✓"; }
  else if (diff < 0) { el.className = "alloc-diff bad"; el.textContent = `还差 ${money(-diff)}`; }
  else { el.className = "alloc-diff bad"; el.textContent = `超出 ${money(diff)}`; }
  $("#allocSave").disabled = dup || incomplete || Math.abs(diff) > 0.005;
}

function addAllocRow() {
  if (!S.alloc) return;
  const r = receiptById(S.alloc.id);
  const rows = S.alloc.rows;
  const last = rows[rows.length - 1];
  const cat = last ? last.cat : "";
  const date = nextAllocDate(cat, rows);
  const listed = date && cat ? listedAmount(date, cat) : 0;
  const remaining = Math.max(0, Math.round((r.amount - rows.reduce((a, b) => a + (Number(b.amount) || 0), 0)) * 100) / 100);
  rows.push({ date, cat, amount: Math.abs(listed) >= 0.005 ? listed : (remaining > 0 ? remaining : "") });
  renderAlloc();
}

async function saveAlloc() {
  if (!S.alloc) return;
  const r = receiptById(S.alloc.id); if (!r) return;
  const rows = S.alloc.rows;
  if (!rows.length) return toast("至少保留一行分摊");
  if (rows.some(x => !x.date || !x.cat || !allocAmtOk(x.amount))) return toast("请补全每行的日期、科目和金额（负数也可以）");
  const keys = rows.map(x => `${x.date}|${x.cat}`);
  if (keys.some((k, i) => keys.indexOf(k) !== i)) return toast("有重复的日期 + 科目，请合并");
  const total = Math.round(rows.reduce((a, b) => a + (Number(b.amount) || 0), 0) * 100) / 100;
  if (Math.abs(total - r.amount) > 0.005) return toast(`分摊合计 ${money(total)}，与票面 ${money(r.amount)} 不一致`);
  const allocations = rows.map(x => ({ date: x.date, cat: x.cat, amount: Number(x.amount) }));
  await postAllocations(r.id, allocations, `已分摊 ${money(total)}`);
}

function clearAllAlloc() {
  if (!S.alloc) return;
  const id = S.alloc.id;
  const info = allocInfo(id);
  if (!info || !info.parts.length) return;
  if (!confirm("取消这张票的全部分摊？票据会恢复为未入账，清单金额不变。")) return;
  postAllocations(id, [], "已取消全部分摊，票据恢复未入账");
}

$("#btnAddDay").onclick = () => openDayModal(null);
if ($("#btnAddCat")) $("#btnAddCat").onclick = addCategory;
$("#dayAddCat").onclick = addCategory;
$("#btnEditCats").onclick = openCatModal;
$("#btnClearList").onclick = clearCurrentList;
$("#catClose").onclick = closeCatModal;
$("#catDone").onclick = closeCatModal;
$("#catModal").onclick = (e) => { if (e.target.id === "catModal") closeCatModal(); };
$("#catList").addEventListener("click", catListClick);
$("#catAddBtn").onclick = async () => { await addCategory(); renderCatList(); };
$("#dayClose").onclick = closeDayModal;
$("#dayCancel").onclick = closeDayModal;
$("#daySave").onclick = saveDay;
$("#dayDelete").onclick = deleteDay;
$("#dayModal").onclick = (e) => { if (e.target.id === "dayModal") closeDayModal(); };
$("#allocClose").onclick = closeAllocModal;
$("#allocCancel").onclick = closeAllocModal;
$("#allocSave").onclick = saveAlloc;
$("#allocClear").onclick = clearAllAlloc;
$("#allocAdd").onclick = addAllocRow;
$("#allocModal").onclick = (e) => { if (e.target.id === "allocModal") closeAllocModal(); };
$("#btnNewList").onclick = openListModal;
$("#btnRenameList").onclick = renameCurrentList;
$("#btnReveal").onclick = openListFolder;
$("#btnDelList").onclick = deleteCurrentList;
$("#kpis").addEventListener("click", (e) => {
  const card = e.target.closest("[data-kpi]");
  if (card) openKpi(card.dataset.kpi);
});
$("#kpis").addEventListener("keydown", (e) => {
  const card = e.target.closest("[data-kpi]");
  if (card && (e.key === "Enter" || e.key === " ")) {
    e.preventDefault();
    openKpi(card.dataset.kpi);
  }
});
$("#noticeClose").onclick = () => $("#noticeModal").classList.remove("on");
$("#noticeOk").onclick = () => $("#noticeModal").classList.remove("on");
$("#noticeModal").onclick = (e) => { if (e.target.id === "noticeModal") $("#noticeModal").classList.remove("on"); };
$("#btnClearAllLib").onclick = clearAllLibraries;
$("#btnClearBills").onclick = clearBills;
$("#btnDelPicked").onclick = () => {
  const ids = [...S.libPick];
  if (!ids.length) return;
  if (confirm(`删除选中的 ${ids.length} 张票？\n\n只删当前清单票据库里的这些副本，uploads 里的原件不动，删掉后不可恢复。`)) deleteReceipts(ids);
};
$("#issueBody").addEventListener("click", (e) => {
  const card = e.target.closest("[data-stat]");
  if (card) openStat(card.dataset.stat);
});
$("#issueBody").addEventListener("keydown", (e) => {
  const card = e.target.closest("[data-stat]");
  if (card && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openStat(card.dataset.stat); }
});
$("#statClose").onclick = closeStat;
$("#statModal").onclick = (e) => { if (e.target.id === "statModal") closeStat(); };
$("#listClose").onclick = closeListModal;
$("#listCancel").onclick = closeListModal;
$("#listCreate").onclick = createNewList;
$("#listModal").onclick = (e) => { if (e.target.id === "listModal") closeListModal(); };
$("#listSelect").addEventListener("change", (e) => switchList(e.target.value));
document.addEventListener("click", (e) => {
  const d = e.target.closest("[data-editday]");
  if (d) openDayModal(d.dataset.editday);
});

document.addEventListener("change", (e) => {
  const p = e.target.closest("[data-pick]");
  if (!p) return;
  const id = p.dataset.pick;
  if (p.checked) S.libPick.add(id); else S.libPick.delete(id);
  syncPickBtn();
});

bindDrop("#dropBill", "#fileBill", uploadBills);
bindDrop("#dropXls", "#fileXls", (files) => importSheet(files[0]));

$("#btnCheck").onclick = checkAmount;
$("#checkAmount").addEventListener("keydown", (e) => { if (e.key === "Enter") checkAmount(); });
$("#btnConfirm").onclick = confirmBills;
$("#btnApplyXls").onclick = applySheet;

document.addEventListener("click", (e) => {
  const del = e.target.closest("[data-del]");
  if (del) {
    S.bills = S.bills.filter(x => x.key !== del.dataset.del);
    renderBills();
  }
});

load().then(() => {
  const h = (location.hash || "").replace("#", "");
  if (["recon", "library", "issues", "entry"].includes(h)) setTab(h);
});

