/* Admin UI. No build step: React + htm from ./vendor. Never use innerHTML / dangerouslySetInnerHTML here. */
'use strict';
const html = htm.bind(React.createElement);
const {useState, useEffect, useCallback, useRef, useMemo} = React;

const store = (area, key, value) => { try { return value === undefined ? area.getItem(key) : area.setItem(key, value); } catch { return null; } };
let token = store(sessionStorage, 't') || '';
let theme = store(localStorage, 'theme') === 'light' ? 'light' : 'dark';
document.documentElement.dataset.theme = theme;

async function api(path, method = 'GET', body) {
  const r = await fetch(path, {method, headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'}, body: body && JSON.stringify(body)});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || r.status));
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
const Err = ({error}) => error ? html`<p class="alert" role="alert">${error}</p>` : null;
const Card = ({title, note, span, children}) => html`<section class=${'card' + (span ? ' span' + span : '')}>
  ${title && html`<div class="cardhead"><h2>${title}</h2>${note && html`<span class="muted">${note}</span>`}</div>`}${children}</section>`;
const Stat = ({label, value, unit, icon, bad, span = 2}) => html`<div class=${'card stat span' + span + (bad ? ' bad' : '')}>
  <div class="label"><span>${label}</span><${Icon} name=${icon}/></div><div class="value">${value}${unit && html`<small>${unit}</small>`}</div></div>`;
const Badge = ({tone = '', children}) => html`<span class=${'badge ' + tone}>${children}</span>`;
const Table = ({rows, cols, empty = 'Nothing here yet.'}) => {
  if (!rows) return html`<p class="empty">Loading...</p>`;
  if (!rows.length) return html`<p class="empty">${empty}</p>`;
  return html`<div class="scroll"><table><thead><tr>${cols.map((c, j) => html`<th key=${j}>${c[0]}</th>`)}</tr></thead>
    <tbody>${rows.map((r, i) => html`<tr key=${i}>${cols.map((c, j) => html`<td key=${j} class=${c[2] || ''}>${c[1](r)}</td>`)}</tr>`)}</tbody></table></div>`;
};
/* A one-time secret (shown once) or a JSON result. */
function Output({out, clear}) {
  if (!out) return null;
  const copy = () => navigator.clipboard.writeText(out.secret).then(() => notify('Copied'), () => notify('Copy failed: select the text instead'));
  return html`<section class="card output"><div class="cardhead"><h2>${out.title}</h2>
      <button class="btn sm ghost" onClick=${clear} aria-label="Close"><${Icon} name="x"/></button></div>
    ${out.secret ? html`<p class="muted">Shown once. Copy it now.</p><div class="secret"><code>${out.secret}</code>
      <button class="btn sm" onClick=${copy}><${Icon} name="copy"/>Copy</button></div>` : html`<pre>${out.json}</pre>`}</section>`;
}
/* Ranked horizontal bars. Markup and width rule adapted from Tremor's BarList (Apache-2.0), rewritten for htm. */
function BarList({data, format}) {
  const sorted = [...data].sort((a, b) => b.value - a.value), max = Math.max(...sorted.map(d => d.value), 0);
  return html`<div>${sorted.map((d, i) => html`<div class="barrow" key=${i}><div class="bartrack">
      <div class="barfill" style=${{width: (d.value === 0 ? 0 : Math.max(d.value / max * 100, 2)) + '%'}}></div>
      <span class="barname">${d.name}</span></div><span class="barvalue">${format(d.value)}</span></div>`)}</div>`;
}
/* uPlot wrapper (uPlot builds its own DOM; we pass it numbers and fixed labels only). */
function Chart({data, series, bars, themeName}) {
  const box = useRef(null), plot = useRef(null), latest = useRef(data);
  latest.current = data;
  useEffect(() => {
    const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
    const axis = {stroke: css('--muted-foreground'), grid: {stroke: css('--border'), width: 1}, ticks: {show: false}, font: '11px system-ui'};
    const u = new uPlot({
      width: box.current.clientWidth || 600, height: 200, legend: {live: false}, cursor: {y: false},
      scales: {y: {range: (_, min, max) => [0, max > 0 ? max * 1.15 : 1]}},
      axes: [{...axis, space: 80, values: (_, ticks) => ticks.map(t => new Date(t * 1000).toLocaleTimeString([], {hour12: false}))}, {...axis, size: 48}],
      series: [{}, ...series.map(s => ({label: s.label, stroke: css(s.color), width: bars ? 0 : 2, points: {show: !bars, size: 5},
        ...(bars ? {paths: uPlot.paths.bars({size: [0.7, 24]}), fill: css(s.color)} : {})}))],
    }, latest.current, box.current);
    plot.current = u;
    const resize = new ResizeObserver(() => box.current && u.setSize({width: box.current.clientWidth, height: 200}));
    resize.observe(box.current);
    return () => { resize.disconnect(); u.destroy(); plot.current = null; };
  }, [themeName]);
  useEffect(() => { if (plot.current) plot.current.setData(data); }, [data]);
  return html`<div class="chart" ref=${box}></div>`;
}
/* Native <dialog>: focus trapping and Esc come from the browser. */
function Dialog({onClose, className, label, children}) {
  const ref = useRef(null);
  useEffect(() => { ref.current.showModal(); }, []);
  return html`<dialog ref=${ref} class=${className || ''} aria-label=${label} onClose=${onClose}
    onClick=${e => { if (e.target === ref.current) onClose(); }}>${children}</dialog>`;
}

/* ---- views ---- */
const WINDOWS = [[1, '1h'], [24, '24h'], [168, '7d']];
function Dashboard({themeName}) {
  const [hours, setHours] = useState(24);
  const [s, , error] = useLoad('/admin/stats?hours=' + hours, 5000);
  const [traces] = useLoad('/admin/traces?limit=500', 5000);
  const series = useMemo(() => {
    const rows = (traces || []).map(t => ({...t, ts: seconds(t.created_at)})).filter(t => t.ts).sort((a, b) => a.ts - b.ts);
    if (!rows.length) return null;
    const first = rows[0].ts, size = Math.max(60, Math.ceil((rows[rows.length - 1].ts - first) / 24));
    // at least 12 buckets: with fewer points uPlot stretches the time axis over years
    const end = Math.floor(rows[rows.length - 1].ts / size) * size, count = Math.max(12, (end - Math.floor(first / size) * size) / size + 1);
    const start = end - (count - 1) * size;
    const x = Array.from({length: count}, (_, i) => start + i * size), y = x.map(() => 0);
    rows.forEach(r => { y[Math.floor((r.ts - start) / size)] += 1; });
    return {total: rows.length, volume: [x, y], latency: [rows.map(r => r.ts), rows.map(r => r.latency_ms ?? null), rows.map(r => r.overhead_ms ?? null)]};
  }, [traces]);
  if (!s) return html`<${Err} error=${error}/>${!error && html`<p class="muted">Loading...</p>`}`;
  const label = WINDOWS.find(w => w[0] === hours)[1];
  const failures = Object.entries(s.provider_failures);
  return html`<${Err} error=${error}/>
  <div class="cardhead"><p class="muted">Live, refreshed every 5 seconds.</p>
    <div class="segment" role="group" aria-label="Time window">${WINDOWS.map(([h, l]) => html`<button key=${h} class=${h === hours ? 'on' : ''} aria-pressed=${h === hours} onClick=${() => setHours(h)}>${l}</button>`)}</div></div>
  <div class="bento">
    <${Stat} label=${'Requests (' + label + ')'} value=${s.requests} icon="activity"/>
    <${Stat} label="p50 latency" value=${n(s.p50_ms, 0)} unit="ms" icon="timer"/>
    <${Stat} label="p95 latency" value=${n(s.p95_ms, 0)} unit="ms" icon="gauge"/>
    <${Stat} label="Error rate" value=${n(s.error_rate * 100, 1) + '%'} icon="triangle-alert" bad=${s.errors > 0}/>
    <${Stat} label="Cache hit rate" value=${n(s.cache_hit_rate * 100, 1) + '%'} icon="database"/>
    <${Stat} label="Fallbacks" value=${s.fallbacks} icon="shuffle"/>
    <${Card} title="Latency per request" note=${series ? 'last ' + series.total + ' traces, ms' : ''} span=${8}>
      ${series ? html`<${Chart} themeName=${themeName} data=${series.latency} series=${[{label: 'Total', color: '--chart-1'}, {label: 'Gateway overhead', color: '--chart-2'}]}/>` : html`<p class="empty">No requests yet.</p>`}<//>
    <${Card} title="Spend by team" note=${'INR, ' + label} span=${4}>
      ${s.spend_by_team.length ? html`<${BarList} data=${s.spend_by_team.map(t => ({name: t.team, value: t.cost_inr}))} format=${v => n(v, 4)}/>` : html`<p class="empty">No spend yet.</p>`}<//>
    <${Card} title="Request volume" note=${series ? 'from the same traces' : ''} span=${8}>
      ${series ? html`<${Chart} bars themeName=${themeName} data=${series.volume} series=${[{label: 'Requests', color: '--chart-2'}]}/>` : html`<p class="empty">No requests yet.</p>`}<//>
    <${Card} title="Provider failures" note=${label} span=${4}>
      ${failures.length ? html`<${BarList} data=${failures.map(([name, value]) => ({name, value}))} format=${v => v}/>` : html`<p class="empty">No provider failures.</p>`}<//>
    ${s.ab.length > 0 && html`<${Card} title="A/B routing" span=${12}><${Table} rows=${s.ab} cols=${[['Variant', r => r.variant], ['Model', r => r.model], ['Requests', r => r.requests],
      ['Latency ms', r => n(r.avg_latency_ms, 0)], ['Avg INR', r => n(r.avg_cost_inr, 5)], ['Errors', r => n(r.error_rate * 100, 1) + '%']]}/><//>`}
  </div>`;
}

/* Keys of one team with revoke: used by the super admin (Teams) and the team admin (My team). */
function TeamKeys({id, newKey}) {
  const [keys, load, error] = useLoad('/admin/teams/' + id + '/keys');
  const [out, setOut] = useState(null);
  const revoke = k => { if (window.confirm('Revoke key ' + k.prefix + '...? Requests using it will be refused.'))
    run(() => api('/admin/keys/' + k.id, 'DELETE'), () => { notify('Key ' + k.id + ' revoked'); load(); }); };
  return html`<${Err} error=${error}/>
    ${newKey && html`<${Output} out=${out} clear=${() => setOut(null)}/>
    <button class="btn primary" style=${{marginBottom: 12}} onClick=${() => run(() => api('/admin/teams/' + id + '/keys', 'POST', {}), k => { setOut({title: 'New API key', secret: k.api_key}); load(); })}><${Icon} name="plus"/>New key</button>`}
    <${Table} rows=${keys} empty="No keys yet." cols=${[['ID', k => k.id], ['Prefix', k => html`<span class="mono">${k.prefix}</span>`], ['RPM', k => k.rpm],
      ['Status', k => k.revoked ? html`<${Badge} tone="bad">revoked<//>` : html`<${Badge} tone="ok">active<//>`],
      ['', k => k.revoked ? '' : html`<button class="btn sm danger" onClick=${() => revoke(k)}>Revoke</button>`]]}/>`;
}

function Teams() {
  const [teams, load, error] = useLoad('/admin/teams');
  const [out, setOut] = useState(null), [editing, setEditing] = useState(null), [keysOf, setKeysOf] = useState(null);
  const create = e => {
    e.preventDefault(); const f = fields(e.target);
    run(() => api('/admin/teams', 'POST', {name: f.name, budget_inr: +f.budget, token_budget: f.tokens ? +f.tokens : null, routing_policy: f.policy, blocked_topics: f.topics.split(',').map(x => x.trim()).filter(Boolean)}),
      t => { setOut({title: 'Team admin token for ' + t.name, secret: t.admin_token}); load(); });
  };
  const edit = t => setEditing({id: t.id, name: t.name, tokens: t.token_budget, text: JSON.stringify({budget_inr: t.budget_inr, routing_policy: t.routing_policy, blocked_topics: t.blocked_topics,
    cache_threshold: t.cache_threshold, cache_ttl_s: t.cache_ttl_s, routes: t.routes, shadow: t.shadow, ab: t.ab}, null, 2)});
  const savePolicy = e => {
    e.preventDefault(); const f = fields(e.target);
    // an empty token budget field means "no token limit"
    run(async () => api('/admin/teams/' + editing.id, 'PATCH', {...JSON.parse(f.patch), token_budget: f.tokens === '' ? null : +f.tokens}), () => { setEditing(null); load(); notify('Policy saved'); });
  };
  return html`<${Err} error=${error}/>
  <${Card} title="New team"><form class="row" onSubmit=${create}>
    <label class="field grow">Name<input name="name" placeholder="team name" required/></label>
    <label class="field">Budget INR<input name="budget" type="number" step="any" defaultValue="5000"/></label>
    <label class="field">Token budget<input name="tokens" type="number" min="0" step="1" placeholder="no limit"/></label>
    <label class="field">Routing policy<select name="policy"><option>cheapest</option><option>fastest</option><option>best_quality</option></select></label>
    <label class="field grow">Blocked topics<input name="topics" placeholder="comma separated"/></label>
    <button class="btn primary"><${Icon} name="plus"/>Create team</button></form><//>
  <${Output} out=${out} clear=${() => setOut(null)}/>
  <${Card} title="Teams"><${Table} rows=${teams} empty="No teams yet." cols=${[['ID', t => t.id], ['Name', t => t.name], ['Budget INR', t => n(t.budget_inr)], ['Token budget', t => t.token_budget ?? '-'],
    ['Policy', t => html`<${Badge}>${t.routing_policy}<//>`], ['Blocked', t => t.blocked_topics.join(', ') || '-'],
    ['Actions', t => html`<div class="actions">
      <button class="btn sm" onClick=${() => run(() => api('/admin/teams/' + t.id + '/keys', 'POST', {}), k => setOut({title: 'API key for ' + t.name, secret: k.api_key}))}>New key</button>
      <button class="btn sm" onClick=${() => run(() => api('/admin/teams/' + t.id + '/usage'), u => setOut({title: 'Usage: ' + t.name, json: JSON.stringify(u, null, 1)}))}>Usage</button>
      <button class="btn sm" onClick=${() => setKeysOf(t)}>Keys</button>
      <button class="btn sm" onClick=${() => edit(t)}>Edit policy</button></div>`]]}/><//>
  ${keysOf && html`<${Dialog} label="Team keys" onClose=${() => setKeysOf(null)}><div class="dialogbody">
    <div class="cardhead"><h2>Keys: ${keysOf.name}</h2><button class="btn sm ghost" aria-label="Close" onClick=${() => setKeysOf(null)}><${Icon} name="x"/></button></div>
    <${TeamKeys} id=${keysOf.id}/></div><//>`}
  ${editing && html`<${Dialog} label="Edit policy" onClose=${() => setEditing(null)}><form class="dialogbody" onSubmit=${savePolicy}>
    <h2>Edit policy: ${editing.name}</h2>
    <label class="field">Token budget (this month, empty = no limit)<input name="tokens" type="number" min="0" step="1" defaultValue=${editing.tokens ?? ''}/></label><textarea name="patch" rows="16" defaultValue=${editing.text} aria-label="Team patch JSON" spellCheck="false"></textarea>
    <div class="actions"><button class="btn primary">Save</button><button type="button" class="btn" onClick=${() => setEditing(null)}>Cancel</button></div></form><//>`}`;
}

function Prompts() {
  const [list, load, error] = useLoad('/admin/prompts');
  const save = e => {
    e.preventDefault(); const f = fields(e.target), messages = [{role: 'system', content: f.content}];
    const exists = (list || []).some(p => p.name === f.name);
    run(() => api(exists ? '/admin/prompts/' + encodeURIComponent(f.name) + '/versions' : '/admin/prompts', 'POST', exists ? {messages} : {name: f.name, messages}),
      r => { notify('Saved ' + f.name + ' v' + r.version); load(); });
  };
  return html`<${Err} error=${error}/>
  <${Card} title="Save a version"><form class="row" onSubmit=${save}>
    <label class="field grow">Prompt name<input name="name" placeholder="prompt name" required/></label>
    <label class="field wide">Template<textarea name="content" placeholder="template with {{variables}}" required></textarea></label>
    <button class="btn primary">Save new version</button></form><//>
  ${list && !list.length && html`<p class="empty">No prompts yet.</p>`}
  ${(list || []).map(p => html`<${Card} key=${p.name} title=${p.name} note=${'production v' + p.production_version}>
    <${Table} rows=${p.versions} cols=${[['Version', v => 'v' + v.version], ['Template', v => v.messages.map(m => m.content).join('\n'), 'tmpl'],
      ['', v => v.version === p.production_version ? html`<${Badge} tone="ok">live<//>`
        : html`<button class="btn sm" onClick=${() => run(() => api('/admin/prompts/' + encodeURIComponent(p.name) + '/promote', 'POST', {version: v.version}), load)}><${Icon} name="arrow-up"/>Promote</button>`]]}/><//>`)}`;
}

const STATUS_TONE = {done: 'ok', failed: 'bad', running: 'warn', queued: 'warn'};
function Evals() {
  const [runs, load, error] = useLoad('/admin/evals', 4000);
  const [sets, loadSets] = useLoad('/admin/datasets');
  const addSet = e => { e.preventDefault(); const f = fields(e.target); run(async () => api('/admin/datasets', 'POST', {name: f.name, cases: JSON.parse(f.cases)}), d => { notify('Dataset ' + d.id + ' saved'); loadSets(); }); };
  const start = e => { e.preventDefault(); const f = fields(e.target); run(() => api('/admin/evals', 'POST', {dataset_id: +f.dataset, prompt_name: f.prompt, versions: f.versions.split(',').map(Number), models: f.models.split(',').map(x => x.trim())}), r => { notify('Run ' + r.id + ' queued'); load(); }); };
  return html`<${Err} error=${error}/>
  <div class="bento">
    <${Card} title="New dataset" note="match: contains, exact or json_schema (with a schema)" span=${6}><form class="row" onSubmit=${addSet}>
      <label class="field grow">Name<input name="name" placeholder="name" required/></label>
      <label class="field wide">Cases (JSON)<textarea name="cases" spellCheck="false" defaultValue='[{"variables":{},"input":"...","expected":"...","match":"contains"}]'></textarea></label>
      <button class="btn primary">Save dataset</button></form>
      <div class="actions" style=${{marginTop: 12}}>${(sets || []).map(d => html`<${Badge} key=${d.id}>${d.id}: ${d.name} (${d.cases} cases)<//>`)}</div><//>
    <${Card} title="New run" span=${6}><form class="row" onSubmit=${start}>
      <label class="field">Dataset id<input name="dataset" type="number" required/></label>
      <label class="field grow">Prompt name<input name="prompt" required/></label>
      <label class="field">Versions<input name="versions" defaultValue="1,2"/></label>
      <label class="field wide">Models<input name="models" defaultValue="gemini-3.1-flash-lite,openai/gpt-oss-20b"/></label>
      <button class="btn primary">Run</button></form><//>
  </div>
  ${runs && !runs.length && html`<p class="empty">No eval runs yet.</p>`}
  ${(runs || []).map(r => html`<section class="card" key=${r.id}><div class="cardhead"><h2>Run ${r.id}: ${r.prompt_name}</h2><${Badge} tone=${STATUS_TONE[r.status]}>${r.status}<//></div>
    ${r.error && html`<${Err} error=${r.error}/>`}
    ${r.summary && html`<${Table} rows=${r.summary} cols=${[['Version', s => 'v' + s.version], ['Model', s => s.model], ['Accuracy', s => n(s.accuracy * 100, 0) + '%'],
      ['Latency ms', s => n(s.avg_latency_ms, 0)], ['Cost INR', s => n(s.cost_inr, 5)], ['Errors', s => s.errors],
      ['Schema compliance', s => s.schema_compliance == null ? '-' : n(s.schema_compliance * 100, 0) + '% of ' + s.schema_cases]]}/>`}</section>`)}`;
}

const excerpt = v => !v ? '-' : v.length > 160 ? v.slice(0, 160) + '...' : v;
function Shadow() {
  const [report, , error] = useLoad('/admin/shadow/report', 5000);
  return html`<${Err} error=${error}/>
  <p class="muted">A share of live requests is also sent to a shadow model after the reply. Turn it on per team: Teams, Edit policy, "shadow": {"model": "...", "pct": 10}. Similarity is word overlap, 0 to 1.</p>
  <${Card} title="Primary vs shadow"><${Table} rows=${report && report.summary} empty="No shadow samples yet." cols=${[
    ['Primary', r => r.primary_model], ['Shadow', r => r.shadow_model], ['Samples', r => r.samples], ['Errors', r => r.errors],
    ['Similarity', r => n(r.avg_similarity)], ['Primary ms', r => n(r.primary_latency_ms, 0)], ['Shadow ms', r => n(r.shadow_latency_ms, 0)],
    ['Primary INR', r => n(r.primary_cost_inr, 5)], ['Shadow INR', r => n(r.shadow_cost_inr, 5)]]}/><//>
  <${Card} title="Latest samples" note="latest 20, PII redacted"><${Table} rows=${report && report.samples} empty="No shadow samples yet." cols=${[
    ['Request', r => html`<span class="mono">${r.request_id.slice(4, 12)}</span>`], ['Primary reply', r => excerpt(r.primary_output), 'tmpl'],
    ['Shadow reply', r => r.error ? html`<${Badge} tone="bad">${excerpt(r.error)}<//>` : excerpt(r.shadow_output), 'tmpl'], ['Similarity', r => n(r.similarity)]]}/><//>`;
}

function Traces() {
  const [rows, , error] = useLoad('/admin/traces?limit=100', 5000);
  const [sel, setSel] = useState(null), [query, setQuery] = useState('');
  const q = query.trim().toLowerCase();
  const shown = rows && rows.filter(t => !q || [t.request_id, t.correlation_id, t.model, t.status, t.team_id].join(' ').toLowerCase().includes(q));
  return html`<${Err} error=${error}/>
  <${Card} title="Requests" note="latest 100"><input aria-label="Filter traces" placeholder="Filter by request, correlation id, model, status, team" value=${query} onChange=${e => setQuery(e.target.value)} style=${{width: '100%', marginBottom: 12}}/>
  <${Table} rows=${shown} empty="No matching traces." cols=${[
    ['Request', t => html`<button class="btn sm mono" onClick=${() => setSel(t)}>${t.request_id.slice(4, 12)}</button>`], ['Time', t => stamp(t.created_at)],
    ['Team', t => t.team_id], ['Model', t => t.model || '-'], ['Status', t => html`<${Badge} tone=${t.status < 400 ? 'ok' : t.status < 500 ? 'warn' : 'bad'}>${t.status}<//>`],
    ['Latency ms', t => n(t.latency_ms, 0)], ['Tokens', t => t.prompt_tokens + '/' + t.completion_tokens], ['INR', t => n(t.cost_inr, 5)],
    ['Cache', t => t.cache_hit ? html`<${Badge} tone="ok">hit<//>` : ''], ['Fallback', t => t.fallback ? html`<${Badge} tone="warn">yes<//>` : ''],
    ['Correlation', t => html`<span class="mono">${(t.correlation_id || '').slice(0, 14)}</span>`]]}/><//>
  ${sel && html`<${Dialog} className="sheet" label="Trace detail" onClose=${() => setSel(null)}><div class="dialogbody">
    <div class="cardhead"><h2 class="mono">${sel.request_id}</h2><button class="btn sm ghost" aria-label="Close" onClick=${() => setSel(null)}><${Icon} name="x"/></button></div>
    <dl class="kv">${[['Status', sel.status], ['Provider', sel.provider || '-'], ['Model', sel.model || '-'], ['Latency ms', n(sel.latency_ms, 0)], ['Overhead ms', n(sel.overhead_ms, 1)], ['Input', sel.input_preview || '-'], ['Output', sel.output_preview || '-']]
      .map(([k, v]) => html`<${React.Fragment} key=${k}><dt>${k}</dt><dd>${String(v)}</dd><//>`)}</dl>
    <h2>Full trace</h2><pre>${JSON.stringify(sel, null, 2)}</pre></div><//>`}`;
}

function MyTeam({id}) {
  const [team, , error] = useLoad('/admin/teams/' + id);
  const [usage] = useLoad('/admin/teams/' + id + '/usage', 5000);
  const used = usage && usage.budget_inr > 0 ? Math.min(100, usage.spent_inr / usage.budget_inr * 100) : 0;
  return html`<${Err} error=${error}/>
  <div class="bento">
    <${Card} title=${team ? team.name : 'My team'} note="this month" span=${6}>
      ${usage ? html`<p><b>${n(usage.spent_inr, 4)}</b> <span class="muted">of ${n(usage.budget_inr)} INR spent</span></p>
        <div class="meter" role="progressbar" aria-label="Budget used" aria-valuenow=${Math.round(used)} aria-valuemin="0" aria-valuemax="100"><div style=${{width: used + '%'}}></div></div>` : html`<p class="muted">Loading...</p>`}<//>
    <${Stat} span=${2} label="Requests" value=${usage ? usage.requests : '-'} icon="activity"/>
    <${Stat} span=${2} label="Prompt tokens" value=${usage ? usage.prompt_tokens : '-'} icon="list"/>
    <${Stat} span=${2} label="Completion tokens" value=${usage ? usage.completion_tokens : '-'} icon="zap"/>
    <${Card} title="Policy" span=${12}>${team ? html`<div class="actions"><${Badge}>routing: ${team.routing_policy}<//>
      ${team.blocked_topics.map(t => html`<${Badge} key=${t} tone="bad"><${Icon} name="ban"/>${t}<//>`)}
      ${!team.blocked_topics.length && html`<span class="muted">No blocked topics.</span>`}</div>` : null}<//>
  </div>
  <${Card} title="API keys"><${TeamKeys} id=${id} newKey/><//>`;
}

/* ---- shell ---- */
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
function App() {
  const [tab, setTab] = useState(''), [ok, setOk] = useState(!!token), [me, setMe] = useState(null), [loginError, setLoginError] = useState('');
  const [palette, setPalette] = useState(false), [themeName, setTheme] = useState(theme), [toast, setToast] = useState(null);
  notify = message => setToast({message});
  const signOut = () => { token = ''; sessionStorage.clear(); setMe(null); setTab(''); setPalette(false); setOk(false); };
  const flipTheme = () => { const next = themeName === 'dark' ? 'light' : 'dark'; document.documentElement.dataset.theme = next; store(localStorage, 'theme', next); setTheme(next); };
  useEffect(() => { if (ok) api('/admin/me').then(setMe).catch(e => { setLoginError(e.message); signOut(); }); }, [ok]);
  useEffect(() => { if (toast) { const t = setTimeout(() => setToast(null), 5000); return () => clearTimeout(t); } }, [toast]);
  useEffect(() => {
    const key = e => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && me) { e.preventDefault(); setPalette(p => !p); } };
    addEventListener('keydown', key); return () => removeEventListener('keydown', key);
  }, [me]);
  const toastBox = toast && html`<div class="card toast" role="status">${toast.message}</div>`;
  if (!ok) return html`<div class="login"><div class="card"><div class="brand"><span class="dot"></span>Tomato AI Platform</div>
    <p class="muted">Sign in with the platform admin token or your team admin token.</p><${Err} error=${loginError}/>
    <form onSubmit=${e => { e.preventDefault(); token = fields(e.target).t.trim(); store(sessionStorage, 't', token); setLoginError(''); setOk(true); }}>
      <input name="t" type="password" placeholder="admin token" aria-label="Admin token" required autoFocus/><button class="btn primary">Sign in</button></form></div></div>`;
  if (!me) return html`<div class="login"><p class="muted">Loading...</p></div>`;
  const tabs = me.role === 'super_admin' ? SUPER : {'My team': [() => html`<${MyTeam} id=${me.team_id}/>`, 'key-round'], Traces: SUPER.Traces};
  const current = tabs[tab] ? tab : Object.keys(tabs)[0], View = tabs[current][0];
  const commands = [
    ...Object.keys(tabs).map(t => ({label: 'Go to ' + t, group: 'Navigation', icon: tabs[t][1], run: () => setTab(t)})),
    {label: themeName === 'dark' ? 'Switch to light theme' : 'Switch to dark theme', words: ['theme', 'appearance'], group: 'Preferences', icon: themeName === 'dark' ? 'sun' : 'moon', run: flipTheme},
    {label: 'Sign out', words: ['logout'], group: 'Session', icon: 'log-out', run: signOut},
  ];
  return html`<div class="shell">
    <aside class="sidebar"><div class="brand"><span class="dot"></span>Tomato AI Platform</div>
      <nav style=${{display: 'contents'}}>${Object.keys(tabs).map(t => html`<button key=${t} class=${'navitem' + (t === current ? ' on' : '')} aria-current=${t === current ? 'page' : undefined} onClick=${() => setTab(t)}><${Icon} name=${tabs[t][1]}/>${t}</button>`)}</nav>
      <div class="foot"><button class="navitem" onClick=${flipTheme}><${Icon} name=${themeName === 'dark' ? 'sun' : 'moon'}/>${themeName === 'dark' ? 'Light' : 'Dark'} theme</button>
        <button class="navitem" onClick=${signOut}><${Icon} name="log-out"/>Sign out</button></div></aside>
    <div style=${{minWidth: 0}}><header class="topbar"><h1>${current}</h1>
      <button class="btn search" onClick=${() => setPalette(true)}><${Icon} name="search"/>Search commands<kbd>Ctrl K</kbd></button></header>
      <main><${View} key=${current} themeName=${themeName}/></main></div>
    ${palette && html`<${Palette} commands=${commands} onClose=${() => setPalette(false)}/>`}${toastBox}</div>`;
}
ReactDOM.createRoot(document.getElementById('root')).render(html`<${App}/>`);
