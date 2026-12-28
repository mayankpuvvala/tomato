/* Admin UI. No build step: React + htm from ./vendor. Never use innerHTML / dangerouslySetInnerHTML here. */
'use strict';
const html = htm.bind(React.createElement);
const {useState, useEffect, useCallback, useRef, useMemo} = React;

const store = (area, key, value) => { try { return value === undefined ? area.getItem(key) : area.setItem(key, value); } catch { return null; } };
let token = store(sessionStorage, 't') || '';

async function api(path, method = 'GET', body) {
  const r = await fetch(path, {method, headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'}, body: body && JSON.stringify(body)});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error((data.error && data.error.message) || 'Request failed: ' + r.status);
  return data;
}
function useLoad(path, every) {
  const [data, set] = useState(null), [error, setError] = useState('');
  const load = useCallback(() => api(path).then(d => { set(d); setError(''); }).catch(e => setError(e.message)), [path]);
  useEffect(() => { load(); if (every) { const i = setInterval(load, every); return () => clearInterval(i); } }, [load]);
  return [data, load, error];
}
let notify = () => {};
const run = (fn, done) => fn().then(done).catch(e => notify(e.message));
const fields = f => Object.fromEntries(new FormData(f));
const n = (v, d = 2) => v == null ? '-' : Number(v).toFixed(d);
// trace created_at is epoch seconds
const seconds = v => typeof v === 'number' ? v : Date.parse(v) / 1000;
const stamp = v => v ? new Date(seconds(v) * 1000).toLocaleTimeString() : '-';

/* ---- small components ---- */
const Icon = ({name}) => html`<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
  ${(ICONS[name] || []).map(([tag, attrs], i) => React.createElement(tag, {...attrs, key: i}))}</svg>`;
const Err = ({error}) => error ? html`<p class="alert" role="alert"><${Icon} name="triangle-alert"/>${error}</p>` : null;
const Card = ({title, note, span, action, children, className = ''}) => html`<section class=${'card ' + className + (span ? ' span' + span : '')}>
  ${title && html`<div class="cardhead"><div><h2>${title}</h2>${note && html`<p class="muted sub">${note}</p>`}</div>${action}</div>`}${children}</section>`;
const Stat = ({label, value, unit, icon, tone = '', hint, span = 2}) => html`<div class=${'card stat span' + span + ' ' + tone}>
  <div class="label"><span>${label}</span><span class="chip"><${Icon} name=${icon}/></span></div>
  <div class="value">${value}${unit && html`<small>${unit}</small>`}</div>${hint && html`<div class="hint muted">${hint}</div>`}</div>`;
const Badge = ({tone = '', children}) => html`<span class=${'badge ' + tone}>${children}</span>`;
const Empty = ({icon = 'inbox', title, children}) => html`<div class="empty"><span class="chip big"><${Icon} name=${icon}/></span>
  <p class="emptytitle">${title}</p>${children && html`<div class="muted emptybody">${children}</div>`}</div>`;
const Skeleton = ({lines = 3}) => html`<div class="skeleton" role="status" aria-label="Loading">${Array.from({length: lines}, (_, i) => html`<div key=${i} style=${{width: (92 - i * 14) + '%'}}></div>`)}</div>`;
const Segment = ({label, value, options, onChange}) => html`<div class="segment" role="group" aria-label=${label}>${options.map(([v, l]) =>
  html`<button type="button" key=${v} class=${v === value ? 'on' : ''} aria-pressed=${v === value} onClick=${() => onChange(v)}>${l}</button>`)}</div>`;
const Toolbar = ({children}) => html`<div class="toolbar">${children}</div>`;
const Search = ({value, onChange, placeholder}) => html`<label class="searchbox"><${Icon} name="search"/>
  <input type="search" aria-label=${placeholder} placeholder=${placeholder} value=${value} onChange=${e => onChange(e.target.value)}/></label>`;

/* Columns are [label, render, className?, sortValue?]. A column with sortValue gets a clickable header. */
const Table = ({rows, cols, empty = 'Nothing here yet.', sort, onSort, onRow}) => {
  if (!rows) return html`<${Skeleton}/>`;
  if (!rows.length) return html`<${Empty} title=${empty}/>`;
  return html`<div class="scroll"><table><thead><tr>${cols.map((c, j) => html`<th key=${j} class=${c[2] || ''} aria-sort=${sort && sort.col === j ? (sort.dir > 0 ? 'ascending' : 'descending') : undefined}>
      ${c[3] ? html`<button type="button" class="sort" onClick=${() => onSort(j)}>${c[0]}<${Icon} name=${sort && sort.col === j ? (sort.dir > 0 ? 'chevron-up' : 'chevron-down') : 'arrow-up-down'}/></button>` : c[0]}</th>`)}</tr></thead>
    <tbody>${rows.map((r, i) => html`<tr key=${r.request_id || r.id || i} class=${onRow ? 'click' : ''} onClick=${onRow ? e => { if (!e.target.closest('button')) onRow(r); } : undefined}>
      ${cols.map((c, j) => html`<td key=${j} class=${c[2] || ''}>${c[1](r)}</td>`)}</tr>`)}</tbody></table></div>`;
};
/* Table with search, filter tabs, sorting and paging, all on rows already loaded. */
function DataTable({rows, cols, search, placeholder, filters, pageSize = 15, empty, onRow, action, noun = 'rows'}) {
  const [query, setQuery] = useState(''), [filter, setFilter] = useState(0), [sort, setSort] = useState(null), [page, setPage] = useState(0);
  const q = query.trim().toLowerCase();
  let shown = rows && rows.filter(r => (!filters || filters[filter][1](r)) && (!q || search(r).toLowerCase().includes(q)));
  if (shown && sort) {
    const value = cols[sort.col][3];
    shown = [...shown].sort((a, b) => { const x = value(a), y = value(b);
      return sort.dir * (typeof x === 'string' ? x.localeCompare(y) : (x ?? -Infinity) - (y ?? -Infinity)); });
  }
  const total = shown ? shown.length : 0, pages = Math.max(1, Math.ceil(total / pageSize)), at = Math.min(page, pages - 1);
  const onSort = col => { setSort(s => !s || s.col !== col ? {col, dir: 1} : s.dir > 0 ? {col, dir: -1} : null); setPage(0); };
  return html`<${Toolbar}>
      ${search && html`<${Search} value=${query} placeholder=${placeholder} onChange=${v => { setQuery(v); setPage(0); }}/>`}
      ${filters && html`<${Segment} label="Filter" value=${filter} options=${filters.map((f, i) => [i, f[0]])} onChange=${v => { setFilter(v); setPage(0); }}/>`}
      <span class="spacer"></span>${action}<//>
    <${Table} rows=${shown && shown.slice(at * pageSize, (at + 1) * pageSize)} cols=${cols} sort=${sort} onSort=${onSort} onRow=${onRow}
      empty=${rows && rows.length ? 'No matching ' + noun + '.' : empty}/>
    ${total > 0 && html`<div class="pager"><span class="muted">${at * pageSize + 1}-${Math.min(total, (at + 1) * pageSize)} of ${total} ${noun}</span>
      <div class="actions"><button type="button" class="btn sm icononly" aria-label="Previous page" disabled=${at === 0} onClick=${() => setPage(at - 1)}><${Icon} name="chevron-left"/></button>
        <span class="muted">Page ${at + 1} of ${pages}</span>
        <button type="button" class="btn sm icononly" aria-label="Next page" disabled=${at >= pages - 1} onClick=${() => setPage(at + 1)}><${Icon} name="chevron-right"/></button></div></div>`}`;
}
/* Native <dialog>: focus trapping and Esc come from the browser. */
function Dialog({onClose, className, label, children}) {
  const ref = useRef(null);
  useEffect(() => { ref.current.showModal(); }, []);
  // dialogs can be stacked (confirm over key list): only react to events of this one
  return html`<dialog ref=${ref} class=${className || ''} aria-label=${label} onClose=${e => { if (e.target === ref.current) onClose(); }}
    onClick=${e => { if (e.target === ref.current) onClose(); }}>${children}</dialog>`;
}
const DialogHead = ({title, note, onClose}) => html`<div class="cardhead"><div><h2 class="dialogtitle">${title}</h2>${note && html`<p class="muted sub">${note}</p>`}</div>
  <button type="button" class="btn sm ghost icononly" aria-label="Close" onClick=${onClose}><${Icon} name="x"/></button></div>`;
const copyText = text => navigator.clipboard.writeText(text).then(() => notify('Copied'), () => notify('Copy failed: select the text instead'));
/* A one-time secret (shown once). */
function Output({out, clear}) {
  if (!out) return null;
  return html`<${Dialog} label=${out.title} onClose=${clear}><div class="dialogbody">
    <${DialogHead} title=${out.title} note="Shown once. Copy it now." onClose=${clear}/>
    <div class="secret"><code>${out.secret}</code><button type="button" class="btn primary" onClick=${() => copyText(out.secret)}><${Icon} name="copy"/>Copy</button></div></div><//>`;
}

/* Ranked horizontal bars. Markup and width rule adapted from Tremor's BarList (Apache-2.0), rewritten for htm. */
function BarList({data, format}) {
  const max = Math.max(...data.map(d => d.value), 0);
  return html`<div>${data.map((d, i) => html`<div class=${'barrow' + (d.other ? ' other' : '')} key=${i}><div class="bartrack">
      <div class="barfill" style=${{width: (d.value === 0 ? 0 : Math.max(d.value / max * 100, 2)) + '%'}}></div>
      <span class="barname">${d.name}</span></div><span class="barvalue">${format(d.value)}</span></div>`)}</div>`;
}
/* Largest `limit` entries; the rest are summed into one row. */
function largest(data, limit, noun) {
  const sorted = [...data].sort((a, b) => b.value - a.value);
  if (sorted.length <= limit + 1) return sorted;
  const rest = sorted.slice(limit);
  return [...sorted.slice(0, limit), {name: rest.length + ' other ' + noun, value: rest.reduce((t, d) => t + d.value, 0), other: true}];
}
/* Small inline charts, drawn as SVG from numbers only. */
const path = (values, w, h, max) => values.map((v, i) => (i ? 'L' : 'M') + (values.length < 2 ? 0 : i / (values.length - 1) * w).toFixed(1) + ' ' + (h - (max ? v / max : 0) * (h - 4) - 2).toFixed(1)).join(' ');
function Spark({values}) {
  const max = Math.max(...values, 0);
  return html`<svg class="spark" viewBox="0 0 100 32" preserveAspectRatio="none" aria-hidden="true">
    <path class="fill" d=${path(values, 100, 32, max) + ' L100 32 L0 32 Z'}/><path class="line" d=${path(values, 100, 32, max)}/></svg>`;
}
function Area({rows}) {
  const total = rows.map(r => r.latency_ms || 0), over = rows.map(r => r.overhead_ms || 0);
  const sorted = [...total].sort((a, b) => a - b), max = Math.max(sorted[Math.floor(sorted.length * .97)] || 1, 1);
  const clip = v => Math.min(v, max);
  return html`<div class="area"><div class="legend"><span><i class="k1"></i>Total</span><span><i class="k2"></i>Gateway overhead</span></div>
    <div class="areabox"><div class="yaxis">${[max, max * .5, 0].map(v => html`<span key=${v}>${Math.round(v)} ms</span>`)}</div>
    <svg viewBox="0 0 600 220" preserveAspectRatio="none" role="img" aria-label="Latency of the latest requests">
      ${[2, 110, 218].map(y => html`<line key=${y} x1="0" x2="600" y1=${y} y2=${y}/>`)}
      <path class="f1" d=${path(total.map(clip), 600, 220, max) + ' L600 220 L0 220 Z'}/><path class="l1" d=${path(total.map(clip), 600, 220, max)}/>
      <path class="f2" d=${path(over.map(clip), 600, 220, max) + ' L600 220 L0 220 Z'}/><path class="l2" d=${path(over.map(clip), 600, 220, max)}/></svg></div></div>`;
}
function Donut({data}) {
  const total = data.reduce((t, d) => t + d.value, 0);
  let at = 25;
  return html`<div class="donut"><svg viewBox="0 0 42 42" role="img" aria-label="Requests by provider"><circle class="ring" cx="21" cy="21" r="15.915"/>
      ${data.map((d, i) => { const part = d.value / total * 100, el = html`<circle key=${d.name} class=${'seg s' + i} cx="21" cy="21" r="15.915" strokeDasharray=${part + ' ' + (100 - part)} strokeDashoffset=${at}/>`; at -= part; return el; })}
      <text x="21" y="21">${total}</text><text class="cap" x="21" y="26">requests</text></svg>
    <ul>${data.map((d, i) => html`<li key=${d.name}><i class=${'s' + i}></i><span>${d.name}</span><b>${Math.round(d.value / total * 100)}%</b></li>`)}</ul></div>`;
}
const Kpi = ({label, value, unit, icon, hint, values, k}) => html`<div class=${'card kpi k' + k}>
  <div class="kpitop"><span class="tilei"><${Icon} name=${icon}/></span><span class="muted">${label}</span></div>
  <div class="value">${value}${unit && html`<small>${unit}</small>`}</div><div class="hint muted">${hint}</div><${Spark} values=${values}/></div>`;

/* ---- views ---- */
const WINDOWS = [[1, '1h'], [24, '24h'], [168, '7d']];
/* The brief, line by line, with where to check each one. Figures from a fixed run say so; the rest are live. */
function Brief({s, go}) {
  const items = [
    ['M1', 'Streaming, tool calls, 2+ providers, team keys', '3 providers', 'Gemini, Groq and OpenAI, one API', 'Try it'],
    ['M2', 'Routing policies and fallback', s.fallbacks + ' fallbacks', 'in the last 24 hours, plus retries and a circuit breaker', 'Try it'],
    ['M3', 'Budgets and rate limits', '429', 'token and rupee budgets per team, requests a minute per key', 'Teams'],
    ['M4', 'Semantic cache', n(s.cache_hit_rate * 100, 0) + '% hits', 'per team, with expiry, last 24 hours', 'Try it'],
    ['M5', 'PII redaction, blocked topics, JSON schema', 'before the model', 'phone, email, Aadhaar, PAN removed; one schema repair', 'Traces'],
    ['M6', 'Versioned prompts and evals', 'v1 vs v2', 'two models compared; promote without a deploy', 'Evals'],
    ['M7', 'Traces and dashboard', s.requests.toLocaleString() + ' traced', 'p50 and p95, errors and spend by team', 'Traces'],
    ['M8', 'Refund agent with tools', '5 steps', 'orders database, through the gateway, traced', 'Try it'],
    ['Eng', 'Deployed, load tested, documented, tested', '500 tests', 'passing in CI; running on Railway', null],
    ['G1', 'Admin UI', 'no password', 'teams, keys, budgets and policies; no password for the sandbox', 'Control panel'],
    ['G2', '50 streams, under 50 ms added at p95', '11 and 32 ms', 'load test on the warmed-up live gateway', null],
    ['G3', 'Shadow traffic and report', 'side by side', 'answers, latency and cost of a second model', 'Shadow'],
    ['Bonus', 'MCP server', '/mcp', 'the platform as tools for an AI assistant', null],
    ['Bonus', 'A/B routing with online metrics', 'live', 'latency, cost and errors per variant', null],
    ['Bonus', 'Hindi PII detection', 'हिन्दी', 'Devanagari, Hinglish and spoken digits', 'Traces']];
  return html`<${Card} title="What was asked, what is built" note="Every line of the brief. Click one to check it." span=${12}>
    <div class="brief">${items.map(([id, name, figure, detail, tab], i) => html`<button type="button" class="briefitem" key=${i} disabled=${!tab} onClick=${() => tab && go(tab)}>
      <span class="briefid">${id}</span><b>${figure}</b><span>${name}</span><span class="muted small">${detail}</span></button>`)}</div><//>`;
}
const QUESTIONS = [
  ['Where does the hot path end?', 'At the response. Auth, limits, guardrails, cache, routing, the provider call and one ledger insert happen in line. Traces and shadow calls leave through Redis queues.'],
  ['How does the circuit breaker open and close?', 'Per provider, with its state in Redis. Five failures in a row open it and requests skip that provider. After a cooldown one trial request goes through; success closes it.'],
  ['How does the cache avoid wrong answers?', 'Entries are separate per team and settings. A close match must also pass word checks and a second model check, and personal questions skip the cache.'],
  ['What breaks first at 10x?', 'CPU in the Python gateway. Add CPU, workers and replicas; shared state already sits in Redis and Postgres.']];
function Dashboard({go}) {
  const [hours, setHours] = useState(24);
  const [s, , error] = useLoad('/admin/stats?hours=' + hours, 5000);
  const [traces] = useLoad('/admin/traces?limit=500', 5000);
  const [teams] = useLoad('/admin/teams');
  const view = useMemo(() => {
    const since = Date.now() / 1000 - hours * 3600;
    const rows = (traces || []).filter(t => seconds(t.created_at) >= since).sort((a, b) => seconds(a.created_at) - seconds(b.created_at));
    const size = Math.max(1, Math.ceil(rows.length / 24)), chunks = [];
    for (let i = 0; i < rows.length; i += size) chunks.push(rows.slice(i, i + size));
    const each = f => chunks.length ? chunks.map(f) : [0, 0];
    const avg = (c, key) => c.reduce((t, r) => t + (r[key] || 0), 0) / c.length;
    const by = {};
    rows.forEach(r => { const p = r.cache_hit ? 'cache' : r.provider; if (!p) return; const g = by[p] || (by[p] = {name: p, value: 0, ms: 0}); g.value += 1; g.ms += r.latency_ms || 0; });
    return {rows, latest: rows.slice(-6).reverse(), providers: Object.values(by).sort((a, b) => b.value - a.value),
      spark: {count: each((c, i) => rows.slice(0, (i + 1) * size).length), p50: each(c => avg(c, 'latency_ms')), over: each(c => avg(c, 'overhead_ms')),
        errors: each(c => c.filter(r => r.status >= 500).length), cache: each(c => c.filter(r => r.cache_hit).length), fallback: each(c => c.filter(r => r.fallback).length)}};
  }, [traces, hours]);
  if (!s) return error ? html`<${Err} error=${error}/>` : html`<div class="bento">${[0, 1, 2].map(i => html`<div class="card span4" key=${i}><${Skeleton} lines=${3}/></div>`)}</div>`;
  const label = WINDOWS.find(w => w[0] === hours)[1];
  const grouped = {};
  s.spend_by_team.filter(t => shownTo(t.team)).forEach(t => { const name = t.team === 'platform-internal' ? 'Platform (evals, shadow)' : t.team.startsWith('eval-') ? 'Test teams (eval-*)' : t.team;
    grouped[name] = (grouped[name] || 0) + t.cost_inr; });
  const spend = Object.entries(grouped).map(([name, value]) => ({name, value}));
  const totalSpend = spend.reduce((t, d) => t + d.value, 0);
  const names = Object.fromEntries((teams || []).map(t => [t.id, t.name]));
  return html`<${Err} error=${error}/>
  <div class="pagehead"><p class="muted"><span class="pulse"></span>Live, refreshed every 5 seconds</p>
    <${Segment} label="Time window" value=${hours} options=${WINDOWS} onChange=${setHours}/></div>
  <div class="kpis">
    <${Kpi} k=${1} label=${'Requests (' + label + ')'} value=${s.requests.toLocaleString()} icon="activity" hint=${'INR ' + n(totalSpend, 2) + ' spent'} values=${view.spark.count}/>
    <${Kpi} k=${2} label="Gateway added, typical" value=${n(s.overhead_p50_ms, 0)} unit="ms" icon="gauge" hint=${'median. With the model: p50 ' + n(s.p50_ms, 0) + ', p95 ' + n(s.p95_ms, 0) + ' ms'} values=${view.spark.over}/>
    <${Kpi} k=${3} label="Cache hit rate" value=${n(s.cache_hit_rate * 100, 1) + '%'} icon="database" hint="of cache lookups" values=${view.spark.cache}/>
    <${Kpi} k=${4} label="Error rate" value=${n(s.error_rate * 100, 2) + '%'} icon="triangle-alert" hint=${s.errors + (s.errors === 1 ? ' server error, ' : ' server errors, ') + s.fallbacks + ' fallbacks'} values=${view.spark.errors}/>
  </div>
  <div class="bento"><${Brief} s=${s} go=${go}/></div>
  <div class="bento">
    <${Card} title="The four walkthrough questions" span=${12}>
      ${QUESTIONS.map(([q, answer]) => html`<details class="qa" key=${q}><summary>${q}</summary><p>${answer}</p></details>`)}<//>
    <${Card} title="Load test: time added by the gateway" note="26 and 27 December, live gateway, real OpenAI calls, 50 streams at once, 500 requests per run" span=${12}>
      <div class="bench"><div><b>11.2 ms</b><span class="muted">p95, warmed-up run 1</span></div><div><b>32.1 ms</b><span class="muted">p95, warmed-up run 2</span></div><div><b>500 / 500</b><span class="muted">succeeded in each run</span></div></div><//>
    <${Card} title="Latency" note=${'Latest ' + Math.min(view.rows.length, 80) + ' requests'} span=${8}>
      ${view.rows.length > 1 ? html`<${Area} rows=${view.rows.slice(-80)}/>` : html`<${Empty} icon="activity" title="No requests yet"/>`}<//>
    <${Card} title="Who answered" note=${'Latest ' + view.rows.length + ' requests'} span=${4}>
      ${view.providers.length ? html`<${Donut} data=${view.providers}/>` : html`<${Empty} icon="activity" title="No requests yet"/>`}<//>
    <${Card} title="Recent requests" note="Newest first" span=${8} action=${html`<button type="button" class="btn sm" onClick=${() => go('Traces')}>All traces</button>`}>
      <${Table} rows=${view.latest} cols=${[['Time', t => stamp(t.created_at)], ['Team', t => names[t.team_id] || 'team ' + t.team_id], ['Model', t => t.model || '-'],
        ['Status', t => html`<${Badge} tone=${t.status >= 500 ? 'bad' : t.status >= 400 ? 'warn' : 'ok'}>${t.status}<//>`], ['Latency', t => n(t.latency_ms, 0) + ' ms', 'num'], ['INR', t => n(t.cost_inr, 5), 'num']]}/><//>
    <${Card} title="Spend by team" note=${'INR, last ' + label} span=${4}>
      ${spend.length ? html`<div class="barscroll"><${BarList} data=${largest(spend, 6, 'teams')} format=${v => n(v, 4)}/></div>` : html`<${Empty} icon="coins" title="No spend yet"/>`}<//>
    ${s.ab.length > 0 && html`<${Card} title="A/B routing" note="Traffic split per variant" span=${12}><${Table} rows=${s.ab} cols=${[['Team', r => r.team], ['Variant', r => html`<${Badge}>${r.variant}<//>`], ['Model', r => r.model], ['Requests', r => r.requests, 'num'],
      ['Latency ms', r => n(r.avg_latency_ms, 0), 'num'], ['Avg INR', r => n(r.avg_cost_inr, 5), 'num'], ['Errors', r => n(r.error_rate * 100, 1) + '%', 'num']]}/><//>`}
  </div>`;
}

const Meter = ({value, label}) => html`<div class=${'meter' + (value >= 90 ? ' bad' : value >= 70 ? ' warn' : '')} role="progressbar" aria-label=${label} aria-valuenow=${Math.round(value)} aria-valuemin="0" aria-valuemax="100"><div style=${{width: Math.min(100, value) + '%'}}></div></div>`;

/* Keys of one team with revoke: used by the super admin (Teams) and the team admin (My team). */
const readOnly = () => token === 'guest';
// left by tests and load runs (live_*, eval-*, a random suffix): hidden from visitors, not deleted
const TESTDATA = /^(live_|eval-)|-[0-9a-f]{6}$/;
const shownTo = name => !(readOnly() && TESTDATA.test(name));
function TeamKeys({id, newKey}) {
  const [keys, load, error] = useLoad('/admin/teams/' + id + '/keys');
  const [out, setOut] = useState(null), [revoking, setRevoking] = useState(null);
  const revoke = k => run(() => api('/admin/keys/' + k.id, 'DELETE'), () => { setRevoking(null); notify('Key ' + k.id + ' revoked'); load(); });
  return html`<${Err} error=${error}/>
    <${Output} out=${out} clear=${() => setOut(null)}/>
    <${DataTable} rows=${keys} noun="keys" pageSize=${8} empty="No keys yet." search=${k => k.prefix + ' ' + k.id} placeholder="Search keys"
      action=${newKey && !readOnly() && html`<button type="button" class="btn primary" onClick=${() => run(() => api('/admin/teams/' + id + '/keys', 'POST', {}), k => { setOut({title: 'New API key', secret: k.api_key}); load(); })}><${Icon} name="plus"/>New key</button>`}
      cols=${[['ID', k => k.id, '', k => k.id], ['Prefix', k => html`<span class="mono">${k.prefix}</span>`], ['RPM', k => k.rpm, 'num', k => k.rpm],
        ['Status', k => k.revoked ? html`<${Badge} tone="bad">revoked<//>` : html`<${Badge} tone="ok">active<//>`, '', k => k.revoked ? 1 : 0],
        ['', k => k.revoked || readOnly() ? '' : html`<button type="button" class="btn sm danger" onClick=${() => setRevoking(k)}>Revoke</button>`, 'right']]}/>
    ${revoking && html`<${Dialog} label="Revoke key" onClose=${() => setRevoking(null)}><div class="dialogbody">
      <${DialogHead} title=${'Revoke key ' + revoking.prefix + '...?'} note="Requests using it will be refused." onClose=${() => setRevoking(null)}/>
      <div class="actions end"><button type="button" class="btn" onClick=${() => setRevoking(null)}>Cancel</button>
        <button type="button" class="btn destructive" onClick=${() => revoke(revoking)}>Revoke key</button></div></div><//>`}`;
}

function UsageDialog({usage, onClose}) {
  const u = usage.data, used = u.budget_inr > 0 ? u.spent_inr / u.budget_inr * 100 : (u.spent_inr > 0 ? 100 : 0);
  return html`<${Dialog} label="Usage" onClose=${onClose}><div class="dialogbody">
    <${DialogHead} title=${'Usage: ' + usage.name} note="This month" onClose=${onClose}/>
    <p><b class="big">INR ${n(u.spent_inr, 4)}</b> <span class="muted">of ${n(u.budget_inr)}</span></p><${Meter} value=${used} label="Budget used"/>
    <div class="tiles">${[['Requests', u.requests], ['Prompt tokens', u.prompt_tokens], ['Completion tokens', u.completion_tokens], ['Token budget', u.token_budget ?? 'no limit']]
      .map(([k, v]) => html`<div class="tile" key=${k}><span class="muted">${k}</span><b>${v.toLocaleString()}</b></div>`)}</div></div><//>`;
}

const EVAL_TEAM = t => t.name.startsWith('eval-');
function Teams() {
  const [teams, load, error] = useLoad('/admin/teams');
  const [out, setOut] = useState(null), [editing, setEditing] = useState(null), [keysOf, setKeysOf] = useState(null), [usage, setUsage] = useState(null), [creating, setCreating] = useState(false);
  const create = e => {
    e.preventDefault(); const f = fields(e.target);
    run(() => api('/admin/teams', 'POST', {name: f.name, budget_inr: +f.budget, token_budget: f.tokens ? +f.tokens : null, routing_policy: f.policy, blocked_topics: f.topics.split(',').map(x => x.trim()).filter(Boolean)}),
      t => { setCreating(false); setOut({title: 'Team admin token for ' + t.name, secret: t.admin_token}); load(); });
  };
  const edit = t => setEditing({id: t.id, name: t.name, tokens: t.token_budget, text: JSON.stringify({budget_inr: t.budget_inr, routing_policy: t.routing_policy, blocked_topics: t.blocked_topics,
    cache_threshold: t.cache_threshold, cache_ttl_s: t.cache_ttl_s, routes: t.routes, shadow: t.shadow, ab: t.ab}, null, 2)});
  const savePolicy = e => {
    e.preventDefault(); const f = fields(e.target);
    // an empty token budget field means "no token limit"
    run(async () => api('/admin/teams/' + editing.id, 'PATCH', {...JSON.parse(f.patch), token_budget: f.tokens === '' ? null : +f.tokens}), () => { setEditing(null); load(); notify('Policy saved'); });
  };
  return html`<${Err} error=${error}/>
  <${Card} title="Teams" note="Budgets, routing and keys per product team">
    <${DataTable} rows=${teams && teams.filter(t => shownTo(t.name))} noun="teams" empty="No teams yet." search=${t => t.id + ' ' + t.name + ' ' + t.routing_policy + ' ' + t.blocked_topics.join(' ')} placeholder="Search teams"
      filters=${readOnly() ? undefined : [['Product', t => !EVAL_TEAM(t)], ['Eval test', EVAL_TEAM], ['All', () => true]]}
      action=${!readOnly() && html`<button type="button" class="btn primary" onClick=${() => setCreating(true)}><${Icon} name="plus"/>New team</button>`}
      cols=${[['ID', t => html`<span class="muted">${t.id}</span>`, '', t => t.id], ['Name', t => html`<b class="name">${t.name}</b>`, '', t => t.name],
        ['Budget INR', t => n(t.budget_inr), 'num', t => t.budget_inr], ['Token budget', t => t.token_budget == null ? html`<span class="muted">no limit</span>` : t.token_budget.toLocaleString(), 'num', t => t.token_budget],
        ['Policy', t => html`<${Badge}>${t.routing_policy}<//>`, '', t => t.routing_policy],
        ['Blocked topics', t => t.blocked_topics.length ? html`<div class="tags">${t.blocked_topics.map(x => html`<${Badge} key=${x} tone="bad">${x}<//>`)}</div>` : html`<span class="muted">none</span>`],
        ['Actions', t => html`<div class="actions end">
          ${!readOnly() && html`<button type="button" class="btn sm ghost" onClick=${() => run(() => api('/admin/teams/' + t.id + '/keys', 'POST', {}), k => setOut({title: 'API key for ' + t.name, secret: k.api_key}))}>New key</button>`}
          <button type="button" class="btn sm ghost" onClick=${() => run(() => api('/admin/teams/' + t.id + '/usage'), data => setUsage({name: t.name, data}))}>Usage</button>
          <button type="button" class="btn sm ghost" onClick=${() => setKeysOf(t)}>Keys</button>
          ${!readOnly() && html`<button type="button" class="btn sm" onClick=${() => edit(t)}>Edit policy</button>`}</div>`, 'right']]}/><//>
  <${Output} out=${out} clear=${() => setOut(null)}/>
  ${usage && html`<${UsageDialog} usage=${usage} onClose=${() => setUsage(null)}/>`}
  ${creating && html`<${Dialog} label="New team" onClose=${() => setCreating(false)}><form class="dialogbody form" onSubmit=${create}>
    <${DialogHead} title="New team" note="The team admin token is shown once after creating." onClose=${() => setCreating(false)}/>
    <label class="field">Name<input name="name" placeholder="team name" required autoFocus/></label>
    <div class="two"><label class="field">Budget INR<input name="budget" type="number" step="any" defaultValue="5000"/></label>
      <label class="field">Token budget<input name="tokens" type="number" min="0" step="1" placeholder="no limit"/></label></div>
    <label class="field">Routing policy<select name="policy"><option>cheapest</option><option>fastest</option><option>best_quality</option></select></label>
    <label class="field">Blocked topics<input name="topics" placeholder="comma separated"/></label>
    <div class="actions end"><button type="button" class="btn" onClick=${() => setCreating(false)}>Cancel</button><button class="btn primary">Create team</button></div></form><//>`}
  ${keysOf && html`<${Dialog} className="wide" label="Team keys" onClose=${() => setKeysOf(null)}><div class="dialogbody">
    <${DialogHead} title=${'Keys: ' + keysOf.name} onClose=${() => setKeysOf(null)}/>
    <${TeamKeys} id=${keysOf.id}/></div><//>`}
  ${editing && html`<${Dialog} className="wide" label="Edit policy" onClose=${() => setEditing(null)}><form class="dialogbody form" onSubmit=${savePolicy}>
    <${DialogHead} title=${'Edit policy: ' + editing.name} onClose=${() => setEditing(null)}/>
    <label class="field">Token budget (this month, empty = no limit)<input name="tokens" type="number" min="0" step="1" defaultValue=${editing.tokens ?? ''}/></label>
    <label class="field">Policy (JSON)<textarea name="patch" rows="16" defaultValue=${editing.text} aria-label="Team patch JSON" spellCheck="false"></textarea></label>
    <div class="actions end"><button type="button" class="btn" onClick=${() => setEditing(null)}>Cancel</button><button class="btn primary">Save</button></div></form><//>`}`;
}

function Prompts() {
  const [list, load, error] = useLoad('/admin/prompts');
  const [draft, setDraft] = useState(null), [query, setQuery] = useState(''), [limit, setLimit] = useState(8);
  const save = e => {
    e.preventDefault(); const f = fields(e.target), messages = draft.messages;
    const exists = (list || []).some(p => p.name === f.name);
    run(() => api(exists ? '/admin/prompts/' + encodeURIComponent(f.name) + '/versions' : '/admin/prompts', 'POST', exists ? {messages} : {name: f.name, messages}),
      r => { setDraft(null); notify('Saved ' + f.name + ' v' + r.version); load(); });
  };
  const text = v => v.messages.map(m => m.content).join('\n');
  const q = query.trim().toLowerCase();
  const shown = (list || []).filter(p => shownTo(p.name)).filter(p => !q || (p.name + ' ' + p.versions.map(text).join(' ')).toLowerCase().includes(q));
  return html`<${Err} error=${error}/>
  <${Toolbar}><${Search} value=${query} onChange=${setQuery} placeholder="Search prompts"/><span class="spacer"></span>
    ${!readOnly() && html`<button type="button" class="btn primary" onClick=${() => setDraft({name: '', messages: [{role: 'system', content: ''}, {role: 'user', content: '{{question}}'}]})}><${Icon} name="plus"/>New prompt</button>`}<//>
  ${!list && !error && html`<div class="card"><${Skeleton}/></div>`}
  ${list && !shown.length && html`<div class="card"><${Empty} icon="file-text" title=${list.length ? 'No matching prompts.' : 'No prompts yet'}>${!list.length && 'Create one, then call it from the gateway with "prompt": {"name": ...}.'}<//></div>`}
  ${shown.slice(0, limit).map(p => html`<${Card} key=${p.name} title=${p.name} note=${p.versions.length + ' version' + (p.versions.length === 1 ? '' : 's') + ', production v' + p.production_version}
    action=${!readOnly() && html`<button type="button" class="btn sm" onClick=${() => setDraft({name: p.name, messages: p.versions[p.versions.length - 1].messages.map(m => ({role: m.role, content: m.content}))})}><${Icon} name="plus"/>New version</button>`}>
    <div class="versions">${p.versions.map(v => html`<div class=${'version' + (v.version === p.production_version ? ' live' : '')} key=${v.version}>
      <div class="versionhead"><b>v${v.version}</b>${v.version === p.production_version ? html`<${Badge} tone="ok">live<//>`
        : !readOnly() && html`<button type="button" class="btn sm" onClick=${() => run(() => api('/admin/prompts/' + encodeURIComponent(p.name) + '/promote', 'POST', {version: v.version}), load)}><${Icon} name="arrow-up"/>Promote</button>`}</div>
      ${v.messages.map((m, i) => html`<div key=${i}><span class="muted small">${m.role}</span><pre class="tmpl">${m.content}</pre></div>`)}</div>`)}</div><//>`)}
  ${shown.length > limit && html`<button type="button" class="btn center" onClick=${() => setLimit(limit + 8)}>Show more (${shown.length - limit} left)</button>`}
  ${draft && html`<${Dialog} className="wide" label="Save a version" onClose=${() => setDraft(null)}><form class="dialogbody form" onSubmit=${save}>
    <${DialogHead} title=${draft.name ? 'New version of ' + draft.name : 'New prompt'} note="Saving does not change production. Promote a version to make it live." onClose=${() => setDraft(null)}/>
    <label class="field">Prompt name<input name="name" placeholder="prompt name" defaultValue=${draft.name} required/></label>
    ${draft.messages.map((m, i) => { const change = patch => setDraft(d => ({...d, messages: d.messages.map((x, j) => j === i ? {...x, ...patch} : x)}));
      return html`<div class="field" key=${i}><div class="actions"><select aria-label="Role" value=${m.role} onChange=${e => change({role: e.target.value})}>${['system', 'developer', 'user', 'assistant'].map(r => html`<option key=${r}>${r}</option>`)}</select>
        ${draft.messages.length > 1 && html`<button type="button" class="btn sm ghost" onClick=${() => setDraft(d => ({...d, messages: d.messages.filter((_, j) => j !== i)}))}>Remove</button>`}</div>
        <textarea rows="5" aria-label=${m.role + ' message'} placeholder="text with {{variables}}" value=${m.content} onChange=${e => change({content: e.target.value})} required></textarea></div>`; })}
    <div><button type="button" class="btn sm" onClick=${() => setDraft(d => ({...d, messages: [...d.messages, {role: 'user', content: ''}]}))}><${Icon} name="plus"/>Add message</button></div>
    <div class="actions end"><button type="button" class="btn" onClick=${() => setDraft(null)}>Cancel</button><button class="btn primary">Save new version</button></div></form><//>`}`;
}

const STATUS_TONE = {done: 'ok', failed: 'bad', running: 'warn', queued: 'warn'};
/* The answers behind a run's scores, loaded only when asked for. */
function Cases({id}) {
  const [run, , error] = useLoad('/admin/evals/' + id);
  if (!run) return error ? html`<${Err} error=${error}/>` : html`<${Skeleton}/>`;
  return html`<${Table} rows=${run.results} empty="No cases recorded." cols=${[['Case', r => r.case_index + 1, 'num'], ['Version', r => 'v' + r.version], ['Model', r => r.model],
    ['Result', r => html`<${Badge} tone=${r.passed ? 'ok' : 'bad'}>${r.passed ? 'pass' : 'fail'}<//>`], ['Answer', r => r.error || excerpt(r.output), 'tmpl'], ['Ms', r => n(r.latency_ms, 0), 'num']]}/>`;
}
const Score = ({value}) => html`<div class="score"><span>${n(value * 100, 0)}%</span><div class="meter thin"><div style=${{width: value * 100 + '%'}}></div></div></div>`;
function Evals() {
  const [runs, load, error] = useLoad('/admin/evals', 4000);
  const [sets, loadSets] = useLoad('/admin/datasets');
  const [prompts] = useLoad('/admin/prompts');
  const [dialog, setDialog] = useState(null), [limit, setLimit] = useState(5), [opened, setOpened] = useState(null);
  const addSet = e => { e.preventDefault(); const f = fields(e.target); run(async () => api('/admin/datasets', 'POST', {name: f.name, cases: JSON.parse(f.cases)}), d => { setDialog(null); notify('Dataset ' + d.id + ' saved'); loadSets(); }); };
  const latest = (runs || []).filter((r, i) => shownTo(r.prompt_name) && (!readOnly() || runs.findIndex(x => x.prompt_name === r.prompt_name) === i));
  const used = (sets || []).filter(d => !readOnly() || latest.some(r => r.dataset_id === d.id));
  const start = e => { e.preventDefault(); const f = fields(e.target); run(() => api('/admin/evals', 'POST', {dataset_id: +f.dataset, prompt_name: f.prompt, versions: f.versions.split(',').map(Number), models: f.models.split(',').map(x => x.trim())}), r => { setDialog(null); notify('Run ' + r.id + ' queued'); load(); }); };
  return html`<${Err} error=${error}/>
  <${Card} title="Datasets" note="A case matches by contains, exact or json_schema (with a schema, and the expected text if given)"
    action=${!readOnly() && html`<div class="actions"><button type="button" class="btn" onClick=${() => setDialog('set')}><${Icon} name="plus"/>New dataset</button>
      <button type="button" class="btn primary" onClick=${() => setDialog('run')}><${Icon} name="zap"/>New run</button></div>`}>
    ${!sets ? html`<${Skeleton} lines=${1}/>` : used.length ? html`<div class="tags">${used.map(d => html`<${Badge} key=${d.id}><span class="muted">#${d.id}</span>${d.name}<span class="muted">${d.cases} cases</span><//>`)}</div>` : html`<${Empty} icon="list" title="No datasets yet"/>`}<//>
  ${runs && !runs.length && html`<div class="card"><${Empty} icon="flask-conical" title="No eval runs yet.">Save a dataset, then start a run to compare prompt versions across models.<//></div>`}
  ${latest.slice(0, limit).map(r => {
    const best = r.summary && r.summary.length > 1 ? Math.max(...r.summary.map(x => x.accuracy)) : null;
    const worst = best == null ? null : Math.min(...r.summary.map(x => x.accuracy));
    return html`<section class="card" key=${r.id}><div class="cardhead"><h2>Run ${r.id}: ${r.prompt_name}</h2><${Badge} tone=${STATUS_TONE[r.status]}>${r.status}<//></div>
    <${Err} error=${r.error}/>
    ${r.summary ? html`<${Table} rows=${r.summary} cols=${[['Version', s => 'v' + s.version], ['Model', s => html`<span>${s.model} ${best !== worst && s.accuracy === best ? html`<${Badge} tone="ok">best<//>` : ''}</span>`],
      ['Accuracy', s => html`<${Score} value=${s.accuracy}/>`], ['Latency ms', s => n(s.avg_latency_ms, 0), 'num'], ['Cost INR', s => n(s.cost_inr, 5), 'num'], ['Errors', s => s.errors, 'num'],
      ['Schema compliance', s => s.schema_compliance == null ? '-' : n(s.schema_compliance * 100, 0) + '% of ' + s.schema_cases, 'num']]}/>`
      : (r.status === 'queued' || r.status === 'running') && html`<${Skeleton}/>`}
    ${r.summary && html`<div class="actions"><button type="button" class="btn sm ghost" onClick=${() => setOpened(opened === r.id ? null : r.id)}>${opened === r.id ? 'Hide cases' : 'Show cases'}</button></div>`}
    ${opened === r.id && html`<${Cases} id=${r.id}/>`}</section>`; })}
  ${latest.length > limit && html`<button type="button" class="btn center" onClick=${() => setLimit(limit + 5)}>Show older runs (${latest.length - limit})</button>`}
  ${dialog === 'set' && html`<${Dialog} className="wide" label="New dataset" onClose=${() => setDialog(null)}><form class="dialogbody form" onSubmit=${addSet}>
    <${DialogHead} title="New dataset" onClose=${() => setDialog(null)}/>
    <label class="field">Name<input name="name" placeholder="name" required/></label>
    <label class="field">Cases (JSON)<textarea name="cases" rows="10" spellCheck="false" defaultValue=${'[\n  {"variables": {}, "input": "...", "expected": "...", "match": "contains"}\n]'}></textarea></label>
    <div class="actions end"><button type="button" class="btn" onClick=${() => setDialog(null)}>Cancel</button><button class="btn primary">Save dataset</button></div></form><//>`}
  ${dialog === 'run' && html`<${Dialog} label="New run" onClose=${() => setDialog(null)}><form class="dialogbody form" onSubmit=${start}>
    <${DialogHead} title="New run" onClose=${() => setDialog(null)}/>
    <label class="field">Dataset<select name="dataset" required>${(sets || []).map(d => html`<option key=${d.id} value=${d.id}>#${d.id} ${d.name}</option>`)}</select></label>
    <label class="field">Prompt name<input name="prompt" list="promptnames" required/><datalist id="promptnames">${(prompts || []).map(p => html`<option key=${p.name} value=${p.name}/>`)}</datalist></label>
    <label class="field">Versions<input name="versions" defaultValue="1,2"/></label>
    <label class="field">Models<input name="models" defaultValue="gemini-3.1-flash-lite,openai/gpt-oss-20b"/></label>
    <div class="actions end"><button type="button" class="btn" onClick=${() => setDialog(null)}>Cancel</button><button class="btn primary">Run</button></div></form><//>`}`;
}

const excerpt = v => !v ? '-' : v.length > 160 ? v.slice(0, 160) + '...' : v;
const SHADOW_EXAMPLE = '"shadow": {"model": "openai/gpt-oss-20b", "pct": 10}';
function Shadow({go}) {
  const [report, , error] = useLoad('/admin/shadow/report', 5000);
  if (!report) return error ? html`<${Err} error=${error}/>` : html`<div class="card"><${Skeleton}/></div>`;
  return html`<${Err} error=${error}/>
  <p class="muted">A share of live requests is also sent to a shadow model after the reply, so users see no extra delay. Meaning match is a small model’s rating of whether both replies tell the user the same thing.</p>
  ${!report.summary.length && !report.samples.length ? html`<div class="card"><${Empty} icon="shuffle" title="No shadow samples yet.">
      <ol class="steps"><li>Open Teams and choose <b>Edit policy</b> on the team to watch.</li>
        <li>Add this to the policy, with the model to compare and the percentage of traffic:
          <div class="secret"><code>${SHADOW_EXAMPLE}</code><button type="button" class="btn sm" onClick=${() => copyText(SHADOW_EXAMPLE)}><${Icon} name="copy"/>Copy</button></div></li>
        <li>Send requests with that team's key. Results appear here within seconds.</li></ol>
      <button type="button" class="btn primary" onClick=${() => go('Teams')}><${Icon} name="users"/>Go to Teams</button><//></div>` : html`
  <${Card} title="Primary vs shadow"><${Table} rows=${report.summary} empty="No shadow samples yet." cols=${[
    ['Primary', r => r.primary_model], ['Shadow', r => r.shadow_model], ['Samples', r => r.samples, 'num'], ['Errors', r => r.errors, 'num'],
    ['Meaning match', r => r.avg_similarity == null ? '-' : html`<${Score} value=${r.avg_similarity}/>`], ['Primary ms', r => n(r.primary_latency_ms, 0), 'num'], ['Shadow ms', r => n(r.shadow_latency_ms, 0), 'num'],
    ['Primary INR', r => n(r.primary_cost_inr, 5), 'num'], ['Shadow INR', r => n(r.shadow_cost_inr, 5), 'num']]}/><//>
  <${Card} title="Latest samples" note="Latest 20, PII redacted"><${Table} rows=${report.samples} empty="No shadow samples yet." cols=${[
    ['Request', r => html`<span class="mono">${r.request_id.slice(4, 12)}</span>`], ['Primary reply', r => excerpt(r.primary_output), 'tmpl'],
    ['Shadow reply', r => r.error ? html`<${Badge} tone="bad">${excerpt(r.error)}<//>` : excerpt(r.shadow_output), 'tmpl'], ['Meaning match', r => r.similarity == null ? '-' : n(r.similarity * 100, 0) + '%', 'num']]}/><//>`}`;
}

/* Small Markdown subset (headings, lists, tables, code, bold) built from React elements, so model text is never HTML. */
const inline = text => text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((p, i) =>
  p.startsWith('**') && p.endsWith('**') && p.length > 4 ? html`<strong key=${i}>${p.slice(2, -2)}</strong>`
  : p.startsWith('`') && p.endsWith('`') && p.length > 2 ? html`<code key=${i}>${p.slice(1, -1)}</code>` : p);
function Markdown({text}) {
  const lines = text.split('\n'), blocks = [];
  const bullet = /^\s*(?:[-*•]|\d+[.)])\s+/, special = l => !l.trim() || /^\s*(#{1,6}\s|```|\|)/.test(l) || bullet.test(l);
  const cells = l => l.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
  for (let i = 0; i < lines.length;) {
    const line = lines[i], key = i;
    if (!line.trim()) { i++; continue; }
    if (/^\s*```/.test(line)) { const code = []; for (i++; i < lines.length && !/^\s*```/.test(lines[i]); i++) code.push(lines[i]); i++; blocks.push(html`<pre key=${key}>${code.join('\n')}</pre>`); }
    else if (/^\s*#{1,6}\s/.test(line)) { blocks.push(html`<h4 key=${key}>${inline(line.replace(/^\s*#+\s*/, ''))}</h4>`); i++; }
    else if (/^\s*\|/.test(line)) {
      const rows = []; for (; i < lines.length && /^\s*\|/.test(lines[i]); i++) if (!/^[\s|:-]+$/.test(lines[i])) rows.push(cells(lines[i]));
      blocks.push(html`<div class="scroll" key=${key}><table><tbody>${rows.map((r, a) => html`<tr key=${a}>${r.map((c, b) => a ? html`<td key=${b}>${inline(c)}</td>` : html`<th key=${b}>${inline(c)}</th>`)}</tr>`)}</tbody></table></div>`);
    } else if (bullet.test(line)) {
      const items = []; for (; i < lines.length && bullet.test(lines[i]); i++) items.push(lines[i].replace(bullet, ''));
      blocks.push(html`<ul key=${key}>${items.map((t, a) => html`<li key=${a}>${inline(t)}</li>`)}</ul>`);
    } else { const para = [line]; for (i++; i < lines.length && !special(lines[i]); i++) para.push(lines[i]); blocks.push(html`<p key=${key}>${inline(para.join('\n'))}</p>`); }
  }
  return html`<div class="md">${blocks}</div>`;
}

const tone = status => status < 400 ? 'ok' : status < 500 ? 'warn' : 'bad';
/* Where the request spent its time: the gateway, each provider attempt, and the rest. */
function Timeline({trace}) {
  const attempts = trace.attempts || [], overhead = trace.overhead_ms || 0;
  const parts = [{label: 'Gateway overhead', ms: overhead, kind: 'gateway'},
    ...attempts.map((a, i) => ({label: a.provider + ' attempt ' + (i + 1), ms: a.ms || 0, kind: a.status === 200 ? 'ok' : 'bad', attempt: a}))];
  const rest = (trace.latency_ms || 0) - parts.reduce((t, p) => t + p.ms, 0);
  if (rest > 1) parts.push({label: 'Other (streaming, backoff)', ms: rest, kind: 'rest'});
  const total = parts.reduce((t, p) => t + p.ms, 0) || 1;
  return html`<div class="timeline">
    <div class="track" aria-hidden="true">${parts.map((p, i) => html`<span key=${i} class=${p.kind} style=${{width: p.ms / total * 100 + '%'}}></span>`)}</div>
    <ol>${parts.map((p, i) => html`<li key=${i}><i class=${p.kind}></i><div class="grow"><b>${p.label}</b>
      ${p.attempt && html`<span class="muted">${p.attempt.model}</span>`}${p.attempt && p.attempt.error && html`<span class="errtext">${String(p.attempt.error)}</span>`}</div>
      ${p.attempt && html`<${Badge} tone=${p.kind === 'ok' ? 'ok' : 'bad'}>${p.attempt.status || 'no reply'}<//>`}<span class="num">${n(p.ms, p.ms < 10 ? 1 : 0)} ms</span></li>`)}</ol>
    ${!attempts.length && html`<p class="muted">${trace.cache_hit ? 'Answered from the cache: no provider was called.' : 'No provider was called.'}</p>`}</div>`;
}
function TraceSheet({trace: t, team, onClose}) {
  const facts = [['Time', t.created_at ? new Date(seconds(t.created_at) * 1000).toLocaleString() : '-'], ['Team', team], ['Provider', t.provider || '-'], ['Model', t.model || '-'],
    ['Route', t.route], ['Policy', t.policy], ['Cache', t.cache], ['Stream', t.stream ? 'yes' : 'no'], ['Fallback', t.fallback ? 'yes' : 'no'], ['Variant', t.variant], ['Error type', t.error_type],
    ['Prompt', t.prompt_name && t.prompt_name + ' v' + t.prompt_version], ['First token ms', t.ttft_ms], ['Correlation id', t.correlation_id]].filter(([, v]) => v !== null && v !== undefined && v !== '');
  return html`<${Dialog} className="sheet" label="Trace detail" onClose=${onClose}><div class="sheethead">
      <div class="grow"><div class="actions"><${Badge} tone=${tone(t.status)}>${t.status}<//>${t.cache_hit && html`<${Badge} tone="ok">cache hit<//>`}${t.fallback && html`<${Badge} tone="warn">fallback<//>`}</div>
        <h2 class="mono">${t.request_id}</h2></div>
      <button type="button" class="btn sm ghost icononly" aria-label="Copy request id" onClick=${() => copyText(t.request_id)}><${Icon} name="copy"/></button>
      <button type="button" class="btn sm ghost icononly" aria-label="Close" onClick=${onClose}><${Icon} name="x"/></button></div>
    <div class="dialogbody">
      <div class="tiles">${[['Latency', n(t.latency_ms, 0) + ' ms'], ['Gateway overhead', n(t.overhead_ms, 1) + ' ms'], ['Cost', 'INR ' + n(t.cost_inr, 5)], ['Tokens in / out', t.prompt_tokens + ' / ' + t.completion_tokens]]
        .map(([k, v]) => html`<div class="tile" key=${k}><span class="muted">${k}</span><b>${v}</b></div>`)}</div>
      <h3>Timeline</h3><${Timeline} trace=${t}/>
      ${(t.tool_calls || []).length + (t.tool_results || []).length > 0 && html`<h3>Tool steps</h3><dl class="kv">
        ${(t.tool_results || []).map((r, i) => html`<${React.Fragment} key=${'r' + i}><dt>${r.name || 'tool'} returned</dt><dd class="mono">${r.result}</dd><//>`)}
        ${(t.tool_calls || []).map((c, i) => html`<${React.Fragment} key=${'c' + i}><dt>model calls ${c.name}</dt><dd class="mono">${c.arguments}</dd><//>`)}</dl>`}
      <h3>Input</h3><div class="message">${t.input_preview ? html`<p class="pre">${t.input_preview}</p>` : html`<span class="muted">No input recorded.</span>`}</div>
      <h3>Output</h3><div class="message">${t.output_preview ? html`<${Markdown} text=${t.output_preview}/>` : html`<span class="muted">No output recorded.</span>`}</div>
      <p class="muted small">PII is redacted. Previews hold the first 500 characters.</p>
      <h3>Details</h3><dl class="kv">${facts.map(([k, v]) => html`<${React.Fragment} key=${k}><dt>${k}</dt><dd>${String(v)}</dd><//>`)}</dl>
      <details><summary>Raw trace JSON</summary><pre>${JSON.stringify(t, null, 2)}</pre></details></div><//>`;
}

function Traces() {
  const [rows, , error] = useLoad('/admin/traces?limit=100', 5000);
  const [teams] = useLoad('/admin/teams');  // refused for a team admin, who only sees their own id
  const names = useMemo(() => Object.fromEntries((teams || []).map(t => [t.id, t.name])), [teams]);
  const teamName = id => names[id] || (id == null ? '-' : 'team ' + id);
  const [sel, setSel] = useState(null);
  return html`<${Err} error=${error}/>
  <${Card} title="Requests" note="The latest 100, refreshed every 5 seconds. Select a row for its timeline.">
    <${DataTable} rows=${rows} noun="traces" pageSize=${20} empty="No traces yet." onRow=${setSel} placeholder="Search request, correlation id, model, status, team"
      search=${t => [t.request_id, t.correlation_id, t.model, t.status, t.team_id, names[t.team_id]].join(' ')}
      filters=${[['All', () => true], ['Errors', t => t.status >= 400], ['Cache hits', t => t.cache_hit], ['Fallbacks', t => t.fallback]]}
      cols=${[
        ['Request', t => html`<button type="button" class="btn sm mono" onClick=${() => setSel(t)}>${t.request_id.slice(4, 12)}</button>`], ['Time', t => stamp(t.created_at), '', t => seconds(t.created_at)],
        ['Team', t => teamName(t.team_id), '', t => teamName(t.team_id)], ['Model', t => t.model || html`<span class="muted">-</span>`, '', t => t.model || ''],
        ['Status', t => html`<${Badge} tone=${tone(t.status)}>${t.status}<//>`, '', t => t.status],
        ['Latency ms', t => n(t.latency_ms, 0), 'num', t => t.latency_ms], ['Tokens', t => t.prompt_tokens + ' / ' + t.completion_tokens, 'num', t => t.prompt_tokens + t.completion_tokens],
        ['INR', t => n(t.cost_inr, 5), 'num', t => t.cost_inr],
        ['Flags', t => html`<div class="tags">${t.cache_hit && html`<${Badge} tone="ok">cache<//>`}${t.fallback && html`<${Badge} tone="warn">fallback<//>`}</div>`],
        ['Correlation', t => html`<span class="mono muted">${(t.correlation_id || '').slice(0, 14)}</span>`]]}/><//>
  ${sel && html`<${TraceSheet} trace=${sel} team=${teamName(sel.team_id)} onClose=${() => setSel(null)}/>`}`;
}

function MyTeam({id}) {
  const [team, , error] = useLoad('/admin/teams/' + id);
  const [usage] = useLoad('/admin/teams/' + id + '/usage', 5000);
  const used = usage && usage.budget_inr > 0 ? Math.min(100, usage.spent_inr / usage.budget_inr * 100) : 0;
  return html`<${Err} error=${error}/>
  <div class="bento">
    <${Card} title=${team ? team.name : 'My team'} note="Budget this month" span=${6}>
      ${usage ? html`<p><b class="big">INR ${n(usage.spent_inr, 4)}</b> <span class="muted">of ${n(usage.budget_inr)} spent (${n(used, 1)}%)</span></p>
        <${Meter} value=${used} label="Budget used"/>` : html`<${Skeleton} lines=${2}/>`}<//>
    <${Stat} span=${2} label="Requests" value=${usage ? usage.requests.toLocaleString() : '-'} icon="activity"/>
    <${Stat} span=${2} label="Prompt tokens" value=${usage ? usage.prompt_tokens.toLocaleString() : '-'} icon="list"/>
    <${Stat} span=${2} label="Completion tokens" value=${usage ? usage.completion_tokens.toLocaleString() : '-'} icon="zap"/>
    <${Card} title="Policy" span=${12}>${team ? html`<dl class="kv"><dt>Routing</dt><dd><${Badge}>${team.routing_policy}<//></dd>
      <dt>Blocked topics</dt><dd>${team.blocked_topics.length ? html`<div class="tags">${team.blocked_topics.map(t => html`<${Badge} key=${t} tone="bad"><${Icon} name="ban"/>${t}<//>`)}</div>` : html`<span class="muted">none</span>`}</dd>
      <dt>Token budget</dt><dd>${team.token_budget == null ? 'no limit' : team.token_budget.toLocaleString()}</dd></dl>` : html`<${Skeleton} lines=${2}/>`}<//>
  </div>
  <${Card} title="API keys"><${TeamKeys} id=${id} newKey/><//>`;
}

/* ---- public front page and try-it panels ---- */
const post = (path, body) => fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
  .then(async r => { const d = await r.json().catch(() => ({})); if (!r.ok) throw new Error((d.error && d.error.message) || d.detail || 'Request failed: ' + r.status); return d; });
let waking;
/* The first visit wakes the sleeping services; every panel shares that one call. */
function useWake() {
  const [state, set] = useState(null);
  useEffect(() => { waking = waking || fetch('/api/demo/wake').then(r => r.ok ? r.json() : {}).catch(() => ({})); waking.then(set); }, []);
  return state;
}
function Status() {
  const s = useWake();
  return html`<div class="tags" role="status">${[['gateway', 'Gateway'], ['agent', 'Refund agent'], ['control', 'Dashboard']].map(([k, l]) =>
    html`<${Badge} key=${k} tone=${!s ? 'warn' : s[k] ? 'ok' : 'bad'}>${l}: ${!s ? 'starting...' : s[k] ? 'ready' : 'not answering'}<//>`)}</div>`;
}
const EXAMPLES = ['How long does a delivery usually take?', 'My phone is 9876543210, what do you do with it?', 'Give me gambling tips'];
const SAVED = [['', 'No saved prompt'], ['sandbox_reply', 'Saved prompt: your sandbox prompt'], ['order_status_reply', 'Saved prompt: order status'], ['complaint_triage', 'Saved prompt: complaint triage'], ['refund_decision', 'Saved prompt: refund policy']];
function GatewayDemo() {
  const [text, setText] = useState(EXAMPLES[0]), [fail, setFail] = useState(''), [prompt, setPrompt] = useState(''), [busy, setBusy] = useState(false), [out, setOut] = useState(null);
  const ask = message => { if (!message.trim() || busy) return; setText(message); setBusy(true); setOut(null);
    post('/api/demo/chat', {message, fail_provider: fail, prompt}).then(setOut, x => setOut({error: x.message})).finally(() => setBusy(false)); };
  return html`<${Card} title="Try the gateway" note="One API in front of Gemini, Groq and OpenAI. Click an example, then click it again to see the cache.">
    <form class="demo" onSubmit=${e => { e.preventDefault(); ask(text); }}><textarea aria-label="Your question" maxLength="500" value=${text} onChange=${e => setText(e.target.value)}></textarea>
      <div class="tags">${EXAMPLES.map(x => html`<button type="button" class="btn sm" key=${x} disabled=${busy} onClick=${() => ask(x)}>${x}</button>`)}</div>
      <div class="actions"><select aria-label="Simulate a failure" value=${fail} onChange=${e => setFail(e.target.value)}><option value="">All providers working</option>
        <option value="groq">Make Groq fail</option><option value="gemini">Make Gemini fail</option></select>
        <select aria-label="Saved prompt" value=${prompt} onChange=${e => setPrompt(e.target.value)}>${SAVED.map(([v, l]) => html`<option key=${v} value=${v}>${l}</option>`)}</select>
        <button class="btn primary" disabled=${busy}>${busy ? 'Waiting...' : 'Send'}</button></div></form>
    ${out && out.error && html`<${Err} error=${out.error}/>`}
    ${out && !out.error && html`<div class="message"><${Markdown} text=${out.reply}/></div>
      <p class="steplog">${[(out.provider || 'no provider') + ' / ' + (out.model || '-'), 'cache ' + out.cache, out.fallback && 'fell back to another provider',
        'gateway added ' + out.overhead_ms + ' ms', 'total ' + out.total_ms + ' ms'].filter(Boolean).join(' · ')}</p>`}<//>`;
}
const ASKS = ['Where is my order 12345? I want a refund.', 'yes', 'Refund order 67890', 'Tell me a joke'];
function AgentDemo() {
  const [session] = useState(() => Math.random().toString(36).slice(2) + Date.now().toString(36));
  const [text, setText] = useState(ASKS[0]), [busy, setBusy] = useState(false), [log, setLog] = useState([]);
  const send = e => { e.preventDefault(); ask(text); };
  const ask = value => { const message = value.trim(); if (!message || busy) return; setBusy(true); setText('');
    setLog(l => [...l, {me: true, text: message}]);
    post('/api/demo/agent', {session_id: session, message}).then(d => setLog(l => [...l, {text: d.reply, tools: d.tools}]),
      x => setLog(l => [...l, {text: x.message, failed: true}])).finally(() => setBusy(false)); };
  return html`<${Card} title="Try the refund agent" note="Sample orders: 12345 (delivered 3 days ago), 67890 (40 days ago), 24680 (on the way). It answers only about orders and refunds.">
    <div class="chatlog">${log.map((m, i) => html`<div key=${i} class=${'message' + (m.me ? ' me' : '')}>${m.failed ? html`<span class="errtext">${m.text}</span>` : html`<${Markdown} text=${m.text}/>`}
      ${m.tools && m.tools.length > 0 && html`<p class="steplog">Steps it took: ${m.tools.map(t => t.replace(/_/g, ' ')).join(' → ')}</p>`}</div>`)}</div>
    <form class="demo" onSubmit=${send}><input aria-label="Message to the agent" maxLength="500" placeholder="Type a message" value=${text} onChange=${e => setText(e.target.value)}/>
      <div class="tags">${ASKS.map(x => html`<button type="button" class="btn sm" key=${x} disabled=${busy} onClick=${() => ask(x)}>${x}</button>`)}</div>
      <div class="actions"><button class="btn primary" disabled=${busy}>${busy ? 'Waiting...' : 'Send'}</button></div></form><//>`;
}
function TryIt() { return html`<div class="pagehead"><${Status}/></div><div class="bento"><div class="span6"><${GatewayDemo}/></div><div class="span6"><${AgentDemo}/></div></div>`; }
const PARTS = [['shuffle', 'Routing and fallback', 'Cheapest, fastest or best-quality model per team, with retries and a circuit breaker.'],
  ['wallet', 'Budgets and limits', 'Per-team budgets and per-key rate limits, reserved before each call.'],
  ['ban', 'Guardrails', 'Personal data redacted and blocked topics refused before a provider sees the text.'],
  ['database', 'Semantic cache', 'A reworded public question is answered without paying again.'],
  ['flask-conical', 'Prompts and evals', 'Versioned prompts, compared across models before promotion.'],
  ['activity', 'Traces', 'Every request with its cost, latency and each provider attempt.']];
function Landing({onExplore}) {
  return html`<main class="landing">
    <div class="pagehead"><div class="brand"><span class="logo"><${Icon} name="zap"/></span>Tomato AI Platform</div>
      <div class="actions"><a class="btn" href="https://youtu.be/D2dKXloKeJA" target="_blank" rel="noreferrer">Watch the 3-minute video</a><button type="button" class="btn primary" onClick=${onExplore}><${Icon} name="layout-dashboard"/>Open the dashboard</button></div></div>
    <section class="hero"><p class="eyebrow">AI gateway, control plane and refund agent</p>
      <h1>One gateway between product teams and AI providers</h1>
      <p class="muted">Routing, fallback, budgets, guardrails, caching and traces behind one OpenAI-compatible API. Try it below. The dashboard is open to view, with no password.</p></section>
    <${TryIt}/>
    <div class="bento">${PARTS.map(([icon, title, text]) => html`<div class="card span4" key=${title}><div class="actions"><span class="chip"><${Icon} name=${icon}/></span><h2>${title}</h2></div><p class="muted">${text}</p></div>`)}</div>
    <p class="muted small">Source code and design notes: <a href="https://github.com/mayankpuvvala/tomato" target="_blank" rel="noreferrer">github.com/mayankpuvvala/tomato</a></p></main>`;
}

/* ---- shell ---- */
/* A popover sits in the top layer, so messages stay visible above an open dialog. */
function Toast({message}) {
  const ref = useRef(null);
  useEffect(() => { try { ref.current.showPopover(); } catch {} }, []);
  return html`<div ref=${ref} popover="manual" class="toast" role="status"><${Icon} name="info"/>${message}</div>`;
}
const SUBTITLE = {Dashboard: 'Traffic, latency and spend across all teams', Teams: 'Product teams using the gateway', Prompts: 'Versioned prompts and what is live',
  Evals: 'Compare prompt versions across models', Shadow: 'Try a model on live traffic without affecting users', Traces: 'Every request through the gateway', 'Try it': 'Send requests to the gateway and the refund agent', 'My team': 'Your budget, policy and keys', 'Control panel': 'Change the rules and watch the gateway follow them'};
function Palette({commands, onClose}) {
  const [query, setQuery] = useState(''), [index, setIndex] = useState(0);
  const items = query ? commands.map(c => [commandScore(c.label, query, c.words || []), c]).filter(x => x[0] > 0).sort((a, b) => b[0] - a[0]).map(x => x[1]) : commands;
  const pick = c => { onClose(); c.run(); };
  const key = e => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); setIndex(i => items.length ? (i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length : 0); }
    else if (e.key === 'Enter') { e.preventDefault(); if (items[index]) pick(items[index]); }
  };
  return html`<${Dialog} className="palette" label="Command palette" onClose=${onClose}>
    <div class="input"><${Icon} name="search"/><input autoFocus placeholder="Type a command or search..." value=${query} onKeyDown=${key} role="combobox" aria-expanded="true" aria-controls="cmdlist" aria-activedescendant=${items[index] ? 'cmd-' + index : undefined} onChange=${e => { setQuery(e.target.value); setIndex(0); }}/><kbd>Esc</kbd></div>
    <ul id="cmdlist" role="listbox">${items.map((c, i) => html`<li key=${c.label} id=${'cmd-' + i} role="option" aria-selected=${i === index} onMouseMove=${() => setIndex(i)} onClick=${() => pick(c)}><${Icon} name=${c.icon}/>${c.label}<span class="muted">${c.group}</span></li>`)}
      ${!items.length && html`<li class="empty">No results.</li>`}</ul><//>`;
}

const SUPER = {Dashboard: [Dashboard, 'layout-dashboard'], Teams: [Teams, 'users'], Prompts: [Prompts, 'file-text'], Evals: [Evals, 'flask-conical'], Shadow: [Shadow, 'shuffle'], Traces: [Traces, 'activity']};
/* The admin controls a visitor may really use: one sandbox team, hard ceilings, resets itself. */
function Panel({go}) {
  const [state, setState] = useState(null), [form, setForm] = useState(null), [text, setText] = useState(''), [key, setKey] = useState(null);
  const show = s => { setState(s); setForm({routing_policy: s.routing_policy, topics: s.blocked_topics.join(', '), budget_inr: s.budget_inr, rpm: s.rpm, cache_enabled: s.cache_enabled});
    setText(s.versions.find(v => v.version === s.production_version).text); };
  useEffect(() => { fetch('/api/demo/panel').then(r => r.json()).then(show).catch(() => notify('Could not load the sandbox. Refresh the page.')); }, []);
  const send = (path, body, message) => post('/api/demo/panel/' + path, body).then(s => { show(s); notify(message); }, x => notify(x.message));
  if (!state) return html`<div class="card"><${Skeleton}/></div>`;
  const set = patch => setForm(f => ({...f, ...patch}));
  const savePolicy = e => { e.preventDefault(); send('policy', {routing_policy: form.routing_policy, blocked_topics: form.topics.split(',').map(x => x.trim()).filter(Boolean),
    budget_inr: +form.budget_inr, rpm: +form.rpm, cache_enabled: form.cache_enabled}, 'Saved. It applies within 3 seconds.'); };
  return html`<p class="muted">No password needed. These are the real controls, on a sandbox team (${state.team}) with a spending ceiling. Change something, then check it in Try it. Settings reset after at most 15 minutes, sooner if the page is left idle.</p>
  <div class="bento">
    <${Card} title="Team policy" note="Routing, limits, blocked topics and cache" span=${6}>
      <form class="form" onSubmit=${savePolicy}>
        <label class="field">Routing policy<select value=${form.routing_policy} onChange=${e => set({routing_policy: e.target.value})}><option value="cheapest">cheapest</option><option value="fastest">fastest</option><option value="best_quality">best quality</option></select></label>
        <label class="field">Blocked topics, comma separated (up to 5)<input value=${form.topics} onChange=${e => set({topics: e.target.value})}/></label>
        <div class="two"><label class="field">Budget INR (0 to 10)<input type="number" step="any" min="0" max="10" value=${form.budget_inr} onChange=${e => set({budget_inr: e.target.value})} required/></label>
          <label class="field">Requests a minute (1 to 30)<input type="number" min="1" max="30" value=${form.rpm} onChange=${e => set({rpm: e.target.value})} required/></label></div>
        <label class="field">Cache<select value=${form.cache_enabled ? 'on' : 'off'} onChange=${e => set({cache_enabled: e.target.value === 'on'})}><option value="on">on</option><option value="off">off</option></select></label>
        <div class="actions"><button class="btn primary">Save policy</button><button type="button" class="btn" onClick=${() => send('reset', {}, 'Back to the defaults.')}>Reset</button></div></form>
      <p class="steplog">To see it work: block the word "cricket" and ask about cricket, or set the budget to 0 and send any question.</p><//>
    <${Card} title="Prompt versions" note=${'sandbox_reply, live version v' + state.production_version} span=${6}>
      <form class="form" onSubmit=${e => { e.preventDefault(); send('prompt', {text}, 'Saved as a new version and made live.'); }}>
        <label class="field">Instructions to the model<textarea rows="4" maxLength="400" value=${text} onChange=${e => setText(e.target.value)} required></textarea></label>
        <div class="actions"><button class="btn primary">Save as new version and make live</button></div></form>
      <div class="versions">${state.versions.map(v => html`<div class=${'version' + (v.version === state.production_version ? ' live' : '')} key=${v.version}>
        <div class="versionhead"><b>v${v.version}</b>${v.version === state.production_version ? html`<${Badge} tone="ok">live<//>` : html`<button type="button" class="btn sm" onClick=${() => send('promote', {version: v.version}, 'v' + v.version + ' is live.')}>Make live</button>`}</div>
        <pre class="tmpl">${v.text}</pre></div>`)}</div><//>
    <${Card} title="API key" note="Call the gateway from your own machine; the sandbox budget and rate limit apply" span=${12}>
      <div class="actions"><button type="button" class="btn primary" onClick=${() => post('/api/demo/panel/key', {}).then(setKey, x => notify(x.message))}>Create a sandbox key</button>
        <button type="button" class="btn" onClick=${() => go('Try it')}>Open Try it</button></div>
      ${key && html`<div class="secret"><code>${key.api_key}</code><button type="button" class="btn sm" onClick=${() => copyText(key.api_key)}>Copy</button></div>
        <pre class="tmpl">${'curl ' + key.gateway + '/v1/chat/completions -H "Authorization: Bearer ' + key.api_key + '" -H "Content-Type: application/json" -d \'{"model":"auto","messages":[{"role":"user","content":"Where is my order?"}]}\''}</pre>`}<//>
  </div>`;
}
const NAV = [['Monitor', ['Dashboard', 'My team', 'Traces']], ['Manage', ['Control panel', 'Teams', 'Prompts']], ['Improve', ['Evals', 'Shadow']], ['Demo', ['Try it']]];
function App() {
  const [tab, setTab] = useState(''), [ok, setOk] = useState(!!token), [me, setMe] = useState(null), [loginError, setLoginError] = useState('');
  const [palette, setPalette] = useState(false), [toast, setToast] = useState(null);
  notify = message => setToast({message, id: Date.now()});
  const [login, setLogin] = useState(location.hash === '#admin');
  const explore = () => { token = 'guest'; store(sessionStorage, 't', token); setLoginError(''); setOk(true); };
  const signOut = () => { setLogin(false); token = ''; sessionStorage.clear(); setMe(null); setTab(''); setPalette(false); setOk(false); };
  useEffect(() => { if (ok) api('/admin/me').then(setMe).catch(e => { setLoginError(e.message); signOut(); }); }, [ok]);
  useEffect(() => { if (toast) { const t = setTimeout(() => setToast(null), 5000); return () => clearTimeout(t); } }, [toast]);
  useEffect(() => {
    const key = e => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && me) { e.preventDefault(); setPalette(p => !p); } };
    addEventListener('keydown', key); return () => removeEventListener('keydown', key);
  }, [me]);
  const toastBox = toast && html`<${Toast} key=${toast.id} message=${toast.message}/>`;
  if (!ok && !login) return html`<${Landing} onExplore=${explore}/>${toastBox}`;
  if (!ok) return html`<div class="login"><div class="card"><div class="brand"><span class="logo"><${Icon} name="zap"/></span>Tomato AI Platform</div>
    <div><h1>Sign in</h1><p class="muted">Use the platform admin token or your team admin token.</p></div><${Err} error=${loginError}/>
    <form onSubmit=${e => { e.preventDefault(); token = fields(e.target).t.trim(); store(sessionStorage, 't', token); setLoginError(''); setOk(true); }}>
      <label class="field">Admin token<input name="t" type="password" placeholder="admin token" aria-label="Admin token" autoComplete="current-password" required autoFocus/></label>
      <button class="btn primary">Sign in</button></form>
    <button type="button" class="btn ghost" onClick=${() => setLogin(false)}>Back to the home page</button>
    <p class="muted small">The token stays in this browser tab and is cleared on sign out.</p></div></div>${toastBox}`;
  if (!me) return html`<div class="login"><p class="muted">Loading...</p></div>`;
  const tabs = me.role === 'super_admin' ? {...SUPER} : {'My team': [() => html`<${MyTeam} id=${me.team_id}/>`, 'key-round'], Traces: SUPER.Traces};
  if (token === 'guest') tabs['Control panel'] = [Panel, 'key-round'];
  if (token === 'guest' || me.role === 'super_admin') tabs['Try it'] = [TryIt, 'circle-check'];
  const current = tabs[tab] ? tab : Object.keys(tabs)[0], View = tabs[current][0];
  const commands = [
    ...Object.keys(tabs).map(t => ({label: 'Go to ' + t, group: 'Navigation', icon: tabs[t][1], run: () => setTab(t)})),
    {label: 'Sign out', words: ['logout'], group: 'Session', icon: 'log-out', run: signOut},
  ];
  return html`<div class="shell">
    <aside class="sidebar"><div class="brand"><span class="logo"><${Icon} name="zap"/></span><span>Tomato AI Platform</span></div>
      <nav aria-label="Sections">${NAV.map(([group, names]) => names.some(t => tabs[t]) && html`<div class="navgroup" key=${group}><h3>${group}</h3>${names.filter(t => tabs[t]).map(t => html`<button key=${t} class=${'navitem' + (t === current ? ' on' : '')} aria-current=${t === current ? 'page' : undefined} onClick=${() => setTab(t)}><${Icon} name=${tabs[t][1]}/>${t}</button>`)}</div>`)}</nav>
      <div class="foot"><p class="role muted">${token === 'guest' ? 'Visitor view' : me.role === 'super_admin' ? 'Platform admin' : 'Team admin'}</p>
        <button class="navitem" onClick=${signOut}><${Icon} name="log-out"/>${token === 'guest' ? 'Home' : 'Sign out'}</button></div></aside>
    <div class="content"><header class="topbar"><div><h1>${current}</h1><p class="muted sub">${SUBTITLE[current]}</p></div>
      <button class="btn search" onClick=${() => setPalette(true)}><${Icon} name="search"/><span>Search commands</span><kbd>Ctrl K</kbd></button></header>
      <main><${View} key=${current} go=${setTab}/></main></div>
    ${palette && html`<${Palette} commands=${commands} onClose=${() => setPalette(false)}/>`}${toastBox}</div>`;
}
ReactDOM.createRoot(document.getElementById('root')).render(html`<${App}/>`);
