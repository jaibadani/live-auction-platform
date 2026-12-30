// Normal traffic, held against the goals in docs/slo.md: many auctions at once, people who
// watch, bid and browse. The test fails if a goal is missed. Start it with load/final.sh.
import http from 'k6/http';
import { WebSocket } from 'k6/websockets';
import { SharedArray } from 'k6/data';
import { Counter, Rate, Trend } from 'k6/metrics';

const data = new SharedArray('data', () => [JSON.parse(open('/data/data.json'))])[0];
const API = __ENV.API;
const LIVE = __ENV.LIVE;
const WATCHERS = Number(__ENV.WATCHERS || 2000);
const BIDS = Number(__ENV.BIDS || 40); // bidders per second; each may try up to three times
const READS = Number(__ENV.READS || 50); // pages per second
const SECONDS = Math.round(Number(__ENV.MINUTES || 3) * 60);
const SOCKETS = 10; // for each virtual user

const bidLatency = new Trend('bid_latency', true);
const accepted = new Counter('bids_accepted');
const tooLow = new Counter('bids_too_low');
const limited = new Counter('bids_rate_limited');
const failed = new Rate('bids_failed'); // 5xx, a timeout or a broken connection
const readLatency = new Trend('read_latency', true);
const readFailed = new Rate('reads_failed');
const delay = new Trend('broadcast_delay', true);
const updates = new Counter('live_updates');
const sawClose = new Counter('watchers_saw_close');
const lost = new Counter('watchers_lost');

const steady = { executor: 'constant-arrival-rate', startTime: '10s', duration: `${SECONDS - 15}s` };
export const options = {
  scenarios: {
    watch: {
      executor: 'per-vu-iterations',
      exec: 'watch',
      vus: WATCHERS / SOCKETS,
      iterations: 1,
      maxDuration: `${SECONDS + 120}s`,
    },
    bid: Object.assign({ exec: 'bid', rate: BIDS, preAllocatedVUs: 100, maxVUs: 400 }, steady),
    read: Object.assign({ exec: 'read', rate: READS, preAllocatedVUs: 50, maxVUs: 200 }, steady),
  },
  thresholds: {
    bid_latency: ['p(99)<200'],
    bids_failed: ['rate<0.001'],
    broadcast_delay: ['p(99)<1000'],
    reads_failed: ['rate<0.001'],
    watchers_lost: ['count==0'],
    watchers_saw_close: [`count==${WATCHERS}`],
  },
  summaryTrendStats: ['min', 'avg', 'med', 'p(95)', 'p(99)', 'max'],
};

const pick = (list) => list[Math.floor(Math.random() * list.length)];
const lowest = {}; // what this virtual user believes about each auction

export function bid() {
  const auction = pick(data.auctions);
  const headers = {
    Authorization: `Bearer ${pick(data.tokens)}`,
    'Content-Type': 'application/json',
  };
  // A first bid is often too low, because others were faster. People then bid again at once.
  for (let attempt = 0; attempt < 3; attempt++) {
    const amount = lowest[auction] || 1000;
    const reply = http.post(`${API}/auctions/${auction}/bids`, JSON.stringify({ amount }), {
      headers,
      timeout: '10s',
    });
    failed.add(![201, 409, 429].includes(reply.status));
    if (reply.status === 201 || reply.status === 409) bidLatency.add(reply.timings.duration);
    if (reply.status === 429) limited.add(1);
    if (reply.status === 201) {
      accepted.add(1);
      lowest[auction] = amount + 100;
    }
    if (reply.status !== 409) return;
    tooLow.add(1);
    lowest[auction] = reply.json().minimum || lowest[auction];
  }
}

export function read() {
  const auction = pick(data.auctions);
  const path = pick([`/auctions/${auction}`, `/auctions/${auction}/bids`, '/auctions?category=load']);
  const reply = http.get(`${API}${path}`, { tags: { name: 'read' } });
  readLatency.add(reply.timings.duration);
  readFailed.add(reply.status !== 200);
}

export function watch() {
  for (let n = 0; n < SOCKETS; n++) setTimeout(() => connect(n), Math.random() * 10000);
}

function connect(n) {
  const auction = data.auctions[(__VU * SOCKETS + n) % data.auctions.length];
  const socket = new WebSocket(`${LIVE}/auctions/${auction}/live`);
  let closed = false;
  let first = true;
  socket.onmessage = (event) => {
    updates.add(1);
    const update = JSON.parse(event.data);
    // The first message is the state on arrival, not a change.
    if (!first) delay.add(Date.now() - update.sent_at * 1000);
    first = false;
    // Not only 'closed': the payment can be so quick that the newest state is already 'paid'.
    if (!['live', 'extended'].includes(update.status)) {
      closed = true;
      sawClose.add(1);
      socket.close();
    }
  };
  socket.onclose = () => {
    if (!closed) lost.add(1);
  };
  socket.onerror = () => {};
}

export function handleSummary(summary) {
  const names = [
    'bid_latency', 'bids_accepted', 'bids_too_low', 'bids_rate_limited', 'bids_failed',
    'read_latency', 'reads_failed', 'broadcast_delay', 'live_updates', 'watchers_saw_close',
    'watchers_lost', 'dropped_iterations',
  ];
  const line = (metric) =>
    metric ? Object.assign({}, metric.values, { thresholds: metric.thresholds }) : null;
  const result = {
    settings: { AUCTIONS: data.auctions.length, WATCHERS, BIDS, READS, SECONDS },
    metrics: Object.fromEntries(names.map((name) => [name, line(summary.metrics[name])])),
  };
  return { '/data/summary.json': JSON.stringify(result, null, 2) };
}
