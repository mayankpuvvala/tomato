// 50 concurrent streaming requests against the gateway with MOCK providers, so provider time is known.
// Needs a gateway with ENABLE_EVAL_HOOKS=true (to mint a throwaway team) and the mock provider.
//
//   k6 run -e GATEWAY_URL=http://localhost:8000 -e MOCK_URL=http://localhost:8100 scripts/k6.js
//
// Settings (-e NAME=value): VUS (50), REQUESTS (500), DELAY_MS (100, mock provider delay),
// OVERHEAD_P95_MS (50), OUT (k6-summary.json).
//
// Thresholds (k6 exits non-zero when one fails):
//   http_req_failed      rate == 0        no request fails
//   checks               rate == 1        every reply is 200 and the stream ends with "data: [DONE]"
//   gateway_overhead_ms  p(95) < OVERHEAD_P95_MS
//       The gateway's own x-tomato-overhead-ms: time to response headers minus time waiting on the provider.
//       The brief's target is 50 ms, the default. CI passes a higher ceiling (shared 2-CPU runner that also
//       runs Postgres, Redis, the mock and k6), so a green CI run does NOT mean the 50 ms target was met:
//       the summary states that separately.
// added_ttfb_ms (time to first byte minus DELAY_MS) is reported without a threshold. k6 reads the whole SSE body,
// so it cannot time individual chunks.
import http from 'k6/http';
import { check } from 'k6';
import exec from 'k6/execution';
import { Trend } from 'k6/metrics';

const GATEWAY = __ENV.GATEWAY_URL || 'http://localhost:8000';
const MOCK = __ENV.MOCK_URL || 'http://localhost:8100';
const VUS = Number(__ENV.VUS || 50);
const DELAY_MS = Number(__ENV.DELAY_MS || 100);
const LIMIT_MS = Number(__ENV.OVERHEAD_P95_MS || 50);
const TARGET_MS = 50;

const overhead = new Trend('gateway_overhead_ms', true);
const addedTtfb = new Trend('added_ttfb_ms', true);

export const options = {
  scenarios: {
    streams: { executor: 'shared-iterations', vus: VUS, iterations: Number(__ENV.REQUESTS || 500), maxDuration: '3m' },
  },
  summaryTrendStats: ['avg', 'med', 'p(95)', 'p(99)', 'max'],
  thresholds: {
    http_req_failed: ['rate==0'],
    checks: ['rate==1'],
    gateway_overhead_ms: [`p(95)<${LIMIT_MS}`],
  },
};

const JSON_HEADERS = { 'Content-Type': 'application/json' };

export function setup() {
  const mock = http.post(`${MOCK}/__control`, JSON.stringify({ provider: 'groq', delay_ms: DELAY_MS }),
    { headers: JSON_HEADERS });
  const team = http.post(`${GATEWAY}/api/eval/team`, JSON.stringify({ rpm: 100000 }), { headers: JSON_HEADERS });
  if (mock.status !== 200 || team.status !== 200) {
    exec.test.abort(`setup failed: mock ${mock.status}, eval team ${team.status}`);
  }
  return { key: team.json('api_key') };
}

export default function (data) {
  const body = {
    model: 'openai/gpt-oss-20b', stream: true,
    messages: [{ role: 'user', content: `k6 request ${exec.scenario.iterationInTest} ` + 'word '.repeat(20) }],
  };
  const response = http.post(`${GATEWAY}/v1/chat/completions`, JSON.stringify(body), {
    headers: { ...JSON_HEADERS, Authorization: `Bearer ${data.key}`, 'X-Tomato-Cache': 'off' },
    tags: { name: 'chat_stream' },
  });
  const ok = check(response, {
    'status 200': (r) => r.status === 200,
    'stream finished': (r) => typeof r.body === 'string' && r.body.includes('data: [DONE]'),
  });
  if (ok) {
    overhead.add(Number(response.headers['X-Tomato-Overhead-Ms']));
    addedTtfb.add(response.timings.waiting - DELAY_MS);
  }
}

export function teardown() {
  http.post(`${MOCK}/__reset`);
}

export function handleSummary(data) {
  // Only metrics are written: the full k6 data also holds setup()'s API key.
  const value = (metric, stat) => data.metrics[metric] && data.metrics[metric].values[stat];
  const ms = (v) => (v === undefined ? 'n/a' : `${v.toFixed(1)} ms`);
  const p95 = value('gateway_overhead_ms', 'p(95)');
  const report = {
    concurrency: VUS, provider_delay_ms: DELAY_MS, overhead_p95_limit_ms: LIMIT_MS,
    target_50ms_met: p95 !== undefined && p95 < TARGET_MS, metrics: data.metrics,
  };
  const text = [
    `requests ${value('http_reqs{name:chat_stream}', 'count') || value('iterations', 'count')} at ${VUS} concurrent streams`,
    `failed rate ${value('http_req_failed', 'rate')}, checks passed rate ${value('checks', 'rate')}`,
    `gateway overhead p50 ${ms(value('gateway_overhead_ms', 'med'))}, p95 ${ms(p95)}, p99 ${ms(value('gateway_overhead_ms', 'p(99)'))}`,
    `added time to first byte p95 ${ms(value('added_ttfb_ms', 'p(95)'))}`,
    `target p95 < ${TARGET_MS} ms: ${report.target_50ms_met ? 'met' : 'NOT met'} (threshold used: ${LIMIT_MS} ms)`,
  ].join('\n');
  return { stdout: text + '\n', [__ENV.OUT || 'k6-summary.json']: JSON.stringify(report, null, 2) };
}
