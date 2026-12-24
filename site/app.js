// Browse site for the 10b5-1 plans dataset.
// Reads data/releases.json, then queries the latest release's Parquet files in the
// browser with DuckDB-WASM. No server: GitHub Pages serves the files, and DuckDB
// fetches only the byte ranges each query needs.

import * as duckdb from "https://cdn.jsdelivr.net/npm/@duckdb/duckdb-wasm@1.30.0/+esm";

const PAGE = 50;
const TABLES = ["plans", "trades", "plan_trade_links", "filings", "insiders", "insider_companies", "footnote_plans"];
// Every Form 4 trade with no sign of a plan. Too large for this site, which only links to it.
const OPTIONAL_TABLE = "other_trades";
const TABLE_NOTE = {
  trades: "Plan trades: linked to a plan, with a footnote about one, or on a Form 4 with the 10b5-1 box ticked.",
  other_trades: "Optional: every other Form 4 trade, with the same columns. Needed only to compare plan trades with the rest.",
};
const ACTION_LABEL = { adopt: "Adopted", terminate: "Terminated", modify: "Modified" };
const TYPE_LABEL = { rule10b5_1: "Rule 10b5-1", non_rule10b5_1: "Non-Rule", unknown: "Type unknown" };
const METHOD_LABEL = { xbrl: "XBRL", form4_xml: "Form 4", llm: "LLM", manual: "Corrected" };

const $ = (id) => document.getElementById(id);
const state = { conn: null, release: null, index: null, offset: 0, total: 0 };

// ------------------------------------------------------------------ helpers

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
function fmtNum(v) {
  if (v === null || v === undefined || v === "") return "";
  const n = Number(v);
  return Number.isFinite(n) ? n.toLocaleString("en-US", { maximumFractionDigits: 2 }) : esc(v);
}
function setStatus(msg, isError = false) {
  const el = $("status");
  el.textContent = msg || "";
  el.classList.toggle("error", isError);
}
function rowsOf(result) {
  // Arrow rows to plain objects; BIGINT arrives as BigInt.
  return result.toArray().map((r) => {
    const o = r.toJSON();
    for (const k in o) if (typeof o[k] === "bigint") o[k] = Number(o[k]);
    return o;
  });
}
async function query(sql, params = []) {
  if (!params.length) return rowsOf(await state.conn.query(sql));
  const stmt = await state.conn.prepare(sql);
  try {
    return rowsOf(await stmt.query(...params));
  } finally {
    await stmt.close();
  }
}
function repoUrl() {
  return (state.index && state.index.repo_url) || "https://github.com/Selbl/10b5_1_data";
}
function reportLink(table, key, release) {
  const p = new URLSearchParams({ template: "correction.yml", title: `[Correction] ${table} ${key}`, release, table, key });
  return `${repoUrl()}/issues/new?${p}`;
}
function methodBadge(r) {
  const m = r.extraction_method;
  const title = m === "llm" ? `Read by ${r.llm_model || "a language model"}` : m === "xbrl" && r.llm_filled_fields ? `XBRL tags; ${r.llm_filled_fields} from the LLM` : "";
  return `<span class="badge ${esc(m)}" title="${esc(title)}">${esc(METHOD_LABEL[m] || m)}</span>`;
}
function reviewFlag(r) {
  if (!r.needs_review) return "";
  const why = r.xbrl_llm_agree === false ? "XBRL and LLM readings differ" : "Failed a check";
  return ` <span class="flag" title="${esc(why)}">review</span>`;
}

// ------------------------------------------------------------------ setup

async function initDuckDB() {
  const bundle = await duckdb.selectBundle(duckdb.getJsDelivrBundles());
  const workerUrl = URL.createObjectURL(new Blob([`importScripts("${bundle.mainWorker}");`], { type: "text/javascript" }));
  const db = new duckdb.AsyncDuckDB(new duckdb.ConsoleLogger(duckdb.LogLevel.WARNING), new Worker(workerUrl));
  await db.instantiate(bundle.mainModule, bundle.pthreadWorker);
  URL.revokeObjectURL(workerUrl);
  return db;
}

async function loadRelease() {
  const res = await fetch("data/releases.json", { cache: "no-cache" });
  if (!res.ok) throw new Error("No release has been published to the site yet.");
  state.index = await res.json();
  state.release = state.index.releases.find((r) => r.version === state.index.latest);
  const base = new URL(`data/${state.release.version}/`, location.href);
  const db = await initDuckDB();
  for (const t of TABLES) {
    for (const f of [`${t}.parquet`, `${t}.csv.gz`]) {
      await db.registerFileURL(f, new URL(f, base).href, duckdb.DuckDBDataProtocol.HTTP, false);
    }
  }
  state.conn = await db.connect();
  const forceCsv = new URLSearchParams(location.search).get("format") === "csv";
  try {
    if (forceCsv) throw new Error("CSV requested");
    // Parquet needs DuckDB's parquet extension, which the engine fetches from extensions.duckdb.org.
    for (const t of TABLES) await state.conn.query(`CREATE OR REPLACE VIEW ${t} AS SELECT * FROM read_parquet('${t}.parquet')`);
    await state.conn.query("SELECT 1 FROM plans LIMIT 1");
    state.format = "parquet";
  } catch (e) {
    // Fallback for networks that block extensions.duckdb.org: the gzipped CSVs (downloaded whole).
    console.warn("Parquet unavailable, using CSV:", e.message);
    for (const t of TABLES) {
      await state.conn.query(`CREATE OR REPLACE TABLE ${t} AS SELECT * FROM read_csv('${t}.csv.gz', header = true)`);
    }
    state.format = "csv";
  }
}

function renderReleaseLine() {
  const r = state.release;
  const doi = r.doi ? ` · DOI <a href="https://doi.org/${esc(r.doi)}">${esc(r.doi)}</a>` : "";
  const rows = r.rows || {};
  $("release-line").innerHTML =
    `Release <strong>${esc(r.version)}</strong>, published ${esc(r.released)}${doi} · ` +
    `${fmtNum(rows.plans)} plan events, ${fmtNum(rows.trades)} plan trades` +
    `${rows[OPTIONAL_TABLE] ? ` (${fmtNum(rows[OPTIONAL_TABLE])} other Form 4 trades in a separate file)` : ""}. ` +
    `<a href="#/download">Download and cite</a>`;
  $("footer-release").textContent = `Release ${r.version}, schema ${r.schema_version}.`;
  $("nav-repo").href = repoUrl();
  // Releases from schema 3 on have Rule 10b5-1 plans only.
  if (parseInt(r.schema_version, 10) >= 3) $("f-type").querySelector('[value="non_rule10b5_1"]')?.remove();
  $("nav-methodology").href = `${repoUrl()}/blob/main/docs/methodology.md`;
  $("correction-link").href = `${repoUrl()}/issues/new?template=correction.yml`;
}

// ------------------------------------------------------------------ browse

function filterSql() {
  const where = [];
  const params = [];
  const q = $("f-q").value.trim();
  if (q) {
    const like = `%${q.toLowerCase()}%`;
    where.push(`(lower(coalesce(issuer_name, '')) LIKE ? OR lower(coalesce(ticker, '')) = ? OR CAST(issuer_cik AS VARCHAR) = ?
                 OR lower(insider_name) LIKE ?)`);
    params.push(like, q.toLowerCase(), q.replace(/^0+/, ""), like);
  }
  if ($("f-action").value) { where.push("action = ?"); params.push($("f-action").value); }
  if ($("f-type").value) { where.push("arrangement_type = ?"); params.push($("f-type").value); }
  if ($("f-from").value) { where.push("filing_date >= CAST(? AS DATE)"); params.push($("f-from").value); }
  if ($("f-to").value) { where.push("filing_date <= CAST(? AS DATE)"); params.push($("f-to").value); }
  if ($("f-nollm").checked) where.push("NOT is_llm_extracted");
  if ($("f-review").checked) where.push("needs_review");
  return { clause: where.length ? `WHERE ${where.join(" AND ")}` : "", params };
}

const PLAN_COLS = `plan_event_id, plan_id, issuer_cik, issuer_name, ticker, insider_id, insider_name, insider_title,
  action, arrangement_type, CAST(action_date AS VARCHAR) action_date, CAST(plan_end_date AS VARCHAR) plan_end_date,
  duration_text, aggregate_shares, CAST(filing_date AS VARCHAR) filing_date, filing_form, source_url,
  extraction_method, llm_model, llm_filled_fields, needs_review, xbrl_llm_agree, n_trades_linked`;

function planDates(r) {
  return {
    date: esc(r.action_date || ""),
    ends: r.plan_end_date ? esc(r.plan_end_date) : r.duration_text ? `<span class="sub">${esc(r.duration_text)}</span>` : "",
  };
}

async function renderBrowse() {
  const { clause, params } = filterSql();
  setStatus("Querying…");
  const [{ n }] = await query(`SELECT count(*) AS n FROM plans ${clause}`, params);
  state.total = n;
  if (state.offset >= n) state.offset = 0;
  const rows = await query(
    `SELECT ${PLAN_COLS} FROM plans ${clause} ORDER BY filing_date DESC, plan_event_id LIMIT ${PAGE} OFFSET ${state.offset}`,
    params,
  );
  const body = $("plans-table").querySelector("tbody");
  body.innerHTML = rows.length ? rows.map((r) => {
    const d = planDates(r);
    return `<tr>
      <td>${esc(r.filing_date)}<span class="sub">${esc(r.filing_form || "")}</span></td>
      <td class="wrap-cell"><a href="#/company/${r.issuer_cik}">${esc(r.issuer_name || `CIK ${r.issuer_cik}`)}</a>
        <span class="sub">${r.ticker ? `${esc(r.ticker)} · ` : ""}CIK ${r.issuer_cik}</span></td>
      <td class="wrap-cell"><a href="#/insider/${encodeURIComponent(r.insider_id)}">${esc(r.insider_name)}</a>
        <span class="sub">${esc(r.insider_title || "")}</span></td>
      <td>${esc(ACTION_LABEL[r.action] || r.action)}<span class="sub">${esc(TYPE_LABEL[r.arrangement_type] || "")}</span></td>
      <td>${d.date}</td><td>${d.ends}</td>
      <td class="num">${fmtNum(r.aggregate_shares)}</td>
      <td><a href="${esc(r.source_url)}" rel="noopener" target="_blank">EDGAR</a>${methodBadge(r)}${reviewFlag(r)}</td>
      <td><a class="sub" href="${esc(reportLink("plans", r.plan_event_id, state.release.version))}" target="_blank" rel="noopener">Report</a></td>
    </tr>`;
  }).join("") : `<tr><td colspan="9" class="empty">No plan disclosures match these filters.</td></tr>`;

  const end = Math.min(state.offset + PAGE, n);
  $("page-info").textContent = n ? `${(state.offset + 1).toLocaleString()}–${end.toLocaleString()} of ${n.toLocaleString()}` : "";
  $("prev").disabled = state.offset === 0;
  $("next").disabled = end >= n;
  const [s] = await query(
    `SELECT count(*) FILTER (WHERE action = 'adopt') a, count(*) FILTER (WHERE action = 'terminate') t,
            count(*) FILTER (WHERE is_llm_extracted) l, count(*) FILTER (WHERE needs_review) r,
            count(DISTINCT issuer_cik) c FROM plans ${clause}`, params);
  $("summary").textContent = `${fmtNum(n)} events at ${fmtNum(s.c)} companies: ${fmtNum(s.a)} adoptions, ` +
    `${fmtNum(s.t)} terminations. ${fmtNum(s.l)} extracted by a language model, ${fmtNum(s.r)} flagged for review.`;
  setStatus("");
}

// ------------------------------------------------------------------ company and insider pages

async function renderEntity(kind, id) {
  setStatus("Querying…");
  const isCompany = kind === "company";
  const where = isCompany ? "issuer_cik = CAST(? AS BIGINT)" : "insider_id = ?";
  const plans = await query(`SELECT ${PLAN_COLS} FROM plans WHERE ${where} ORDER BY filing_date DESC, plan_event_id`, [id]);
  if (isCompany) {
    const [f] = await query("SELECT any_value(issuer_name) n, any_value(ticker) t, count(*) FILTER (WHERE form LIKE '10-%') k FROM filings WHERE issuer_cik = CAST(? AS BIGINT)", [id]);
    $("entity-title").textContent = (f && f.n) || (plans[0] && plans[0].issuer_name) || `CIK ${id}`;
    $("entity-sub").innerHTML = `${f && f.t ? `${esc(f.t)} · ` : ""}CIK ${esc(id)} · ${fmtNum(f ? f.k : 0)} 10-K/10-Q filings screened · ` +
      `<a href="https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=${encodeURIComponent(id)}" target="_blank" rel="noopener">EDGAR filings</a>`;
  } else {
    const [i] = await query("SELECT insider_name, insider_cik, latest_title, issuer_ciks FROM insiders WHERE insider_id = ?", [id]);
    $("entity-title").textContent = (i && i.insider_name) || (plans[0] && plans[0].insider_name) || id;
    $("entity-sub").textContent = [i && i.latest_title, i && i.insider_cik ? `CIK ${i.insider_cik}` : "Not matched to a Form 4 CIK"].filter(Boolean).join(" · ");
  }
  const showInsider = isCompany;
  $("entity-plans").querySelector("thead tr").children[1].textContent = showInsider ? "Insider" : "Company";
  $("entity-plans").querySelector("tbody").innerHTML = plans.length ? plans.map((r) => {
    const d = planDates(r);
    const who = showInsider
      ? `<a href="#/insider/${encodeURIComponent(r.insider_id)}">${esc(r.insider_name)}</a><span class="sub">${esc(r.insider_title || "")}</span>`
      : `<a href="#/company/${r.issuer_cik}">${esc(r.issuer_name || r.issuer_cik)}</a><span class="sub">${esc(r.insider_title || "")}</span>`;
    return `<tr><td>${esc(r.filing_date)}<span class="sub">${esc(r.filing_form || "")}</span></td>
      <td class="wrap-cell">${who}</td>
      <td>${esc(ACTION_LABEL[r.action] || r.action)}<span class="sub">${esc(TYPE_LABEL[r.arrangement_type] || "")}</span></td>
      <td>${d.date}</td><td>${d.ends}</td><td class="num">${fmtNum(r.aggregate_shares)}</td>
      <td class="num">${r.n_trades_linked ?? ""}</td>
      <td><a href="${esc(r.source_url)}" target="_blank" rel="noopener">EDGAR</a>${methodBadge(r)}${reviewFlag(r)}</td>
      <td><a class="sub" href="${esc(reportLink("plans", r.plan_event_id, state.release.version))}" target="_blank" rel="noopener">Report</a></td></tr>`;
  }).join("") : `<tr><td colspan="9" class="empty">No plan disclosures in this release.</td></tr>`;

  const trades = await query(
    `SELECT CAST(t.transaction_date AS VARCHAR) d, t.insider_name, t.transaction_code, t.shares, t.price, t.source_url,
            l.link_method, l.link_confidence, t.trade_id
     FROM plan_trade_links l JOIN trades t USING (trade_id)
     WHERE l.plan_id IN (SELECT plan_id FROM plans WHERE ${where})
     ORDER BY t.transaction_date DESC, t.trade_id LIMIT 500`, [id]);
  $("entity-trades").querySelector("tbody").innerHTML = trades.length ? trades.map((t) => `<tr>
      <td>${esc(t.d)}</td><td>${esc(t.insider_name)}</td><td>${esc(t.transaction_code)}</td>
      <td class="num">${fmtNum(t.shares)}</td><td class="num">${fmtNum(t.price)}</td>
      <td>${t.link_method === "footnote_date" ? "Footnote" : "Checkbox and dates"}<span class="sub">confidence ${fmtNum(t.link_confidence)}</span></td>
      <td><a href="${esc(t.source_url)}" target="_blank" rel="noopener">Form 4</a></td></tr>`).join("")
    : `<tr><td colspan="7" class="empty">No linked trades.</td></tr>`;
  setStatus("");
}

// ------------------------------------------------------------------ download page

function renderDownload() {
  const r = state.release;
  const base = `data/${r.version}/`;
  const ghRelease = `${repoUrl()}/releases/tag/${r.version}`;
  const ghFiles = `${repoUrl()}/releases/download/${r.version}/`;
  const tableNote = (t) => (TABLE_NOTE[t] ? `<span class="sub">${esc(TABLE_NOTE[t])}</span>` : "");
  $("downloads").innerHTML = `<div class="table-wrap"><table class="data downloads"><thead><tr>
      <th>Table</th><th class="num">Rows</th><th>Parquet</th><th>CSV</th></tr></thead><tbody>` +
    TABLES.map((t) => `<tr><td class="wrap-cell"><code>${t}</code>${tableNote(t)}</td><td class="num">${fmtNum((r.rows || {})[t])}</td>
      <td><a href="${base}${t}.parquet" download>${t}.parquet</a></td>
      <td><a href="${base}${t}.csv.gz" download>${t}.csv.gz</a></td></tr>`).join("") +
    ((r.rows || {})[OPTIONAL_TABLE] ? `<tr><td class="wrap-cell"><code>${OPTIONAL_TABLE}</code>${tableNote(OPTIONAL_TABLE)}</td>
      <td class="num">${fmtNum(r.rows[OPTIONAL_TABLE])}</td>
      <td><a href="${ghFiles}${OPTIONAL_TABLE}.parquet">${OPTIONAL_TABLE}.parquet</a></td>
      <td><a href="${ghFiles}${OPTIONAL_TABLE}.csv.gz">${OPTIONAL_TABLE}.csv.gz</a></td></tr>` : "") +
    `</tbody></table></div>
    <p>Also in this release: <a href="${base}DATA_DICTIONARY.md">data dictionary</a>,
      <a href="${base}RELEASE_NOTES.md">release notes</a>, <a href="${base}datapackage.json">datapackage.json</a>,
      <a href="${base}manifest.json">checksums</a>. All files are also on the
      <a href="${ghRelease}">GitHub release</a>${r.doi ? ` and <a href="https://doi.org/${esc(r.doi)}">Zenodo</a>` : ""}.</p>`;
  const year = (r.released || "").slice(0, 4);
  $("citation").textContent =
    `10b5-1 Plans Dataset: Rule 10b5-1 Plan Disclosures and Insider Trades (EDGAR), release ${r.version} (${year}). ` +
    `Data set. ${r.doi ? `https://doi.org/${r.doi}` : ghRelease}. Licensed CC BY 4.0.\n\n` +
    "See CITATION.cff in the repository for authors and the dissertation to cite alongside it.";
  $("snippet").textContent =
    `# Python (DuckDB)\nimport duckdb\nplans = duckdb.sql("SELECT * FROM '${new URL(base, location.href).href}plans.parquet'").df()\n\n` +
    `* Stata\nimport delimited using "plans.csv.gz", clear\n\n` +
    `# R\nplans <- arrow::read_parquet("plans.parquet")`;
}

// ------------------------------------------------------------------ routing

function show(view) {
  for (const v of ["browse", "entity", "download"]) $(`view-${v}`).hidden = v !== view;
}

async function route() {
  const [, kind, id] = (location.hash || "#/").slice(1).split("/");
  try {
    if (kind === "company" || kind === "insider") {
      show("entity");
      await renderEntity(kind, decodeURIComponent(id || ""));
    } else if (kind === "download") {
      show("download");
      renderDownload();
    } else {
      show("browse");
      await renderBrowse();
    }
  } catch (e) {
    console.error(e);
    setStatus(`Query failed: ${e.message}`, true);
  }
}

let timer = null;
function onFilter() {
  clearTimeout(timer);
  timer = setTimeout(() => { state.offset = 0; route(); }, 200);
}

async function main() {
  setStatus("Loading the database engine…");
  try {
    await loadRelease();
  } catch (e) {
    console.error(e);
    $("release-line").textContent = "";
    setStatus(e.message || "Could not load the data.", true);
    return;
  }
  renderReleaseLine();
  $("filters").addEventListener("input", onFilter);
  $("filters").addEventListener("submit", (e) => e.preventDefault());
  $("prev").addEventListener("click", () => { state.offset = Math.max(0, state.offset - PAGE); route(); });
  $("next").addEventListener("click", () => { state.offset += PAGE; route(); });
  $("copy-citation").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("citation").textContent); setStatus("Citation copied."); } catch { setStatus("Select the text to copy it."); }
  });
  window.addEventListener("hashchange", route);
  await route();
}

main();
