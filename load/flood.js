// The last minutes of a popular auction: many watchers, more and more bids, and a spike that
// is more than the platform can handle. Start it with load/flood.sh.
import http from 'k6/http';
import { WebSocket } from 'k6/websockets';
import { check } from 'k6';
import { SharedArray } from 'k6/data';
import { Counter, Rate, Trend } from 'k6/metrics';

const data = new SharedArray('data', () => [JSON.parse(open('/data/data.json'))])[0];
const API = __ENV.API;
const LIVE = __ENV.LIVE.split(',');
const WATCHERS = Number(__ENV.WATCHERS || 5000);
const SOCKETS = 10; // for each virtual user
const SECONDS = Math.round(Number(__ENV.MINUTES || 5) * 60);
const PEAK = Number(__ENV.PEAK || 200);
const SPIKE = Number(__ENV.SPIKE || 1500);
const SPIKE_SECONDS = Math.min(20, Math.round(SECONDS / 4));

const bidLatency = new Trend('bid_latency', true);
const spikeAnswered = new Trend('spike_answered', true); // a real answer during the spike
const spikeRefused = new Trend('spike_refused', true); // 503 during the spike
const accepted = new Counter('bids_accepted');
const tooLow = new Counter('bids_too_low');
const limited = new Counter('bids_rate_limited');
const refused = new Counter('bids_refused_503');
const broken = new Rate('bids_without_answer'); // a timeout or any other error
const delay = new Trend('broadcast_delay', true);
const updates = new Counter('live_updates');
const opened = new Counter('watchers_opened');
const sawClose = new Counter('watchers_saw_close');
const lost = new Counter('watchers_lost');
const finalPrice = new Trend('final_price');

const quarter = Math.round((SECONDS - SPIKE_SECONDS) / 4);
export const options = {
  scenarios: {
    watchers: {
      executor: 'per-vu-iterations',
      exec: 'watch',
      vus: WATCHERS / SOCKETS,
      iterations: 1,
      maxDuration: `${SECONDS + 120}s`,
    },
    flood: {
      executor: 'ramping-arrival-rate',
      exec: 'flood',
      preAllocatedVUs: 200,
      maxVUs: 600,
      startRate: Math.round(PEAK / 10),
      stages: [
        { duration: `${quarter}s`, target: Math.round(PEAK / 10) },
        { duration: `${2 * quarter}s`, target: Math.round(PEAK / 2) },
        { duration: `${quarter}s`, target: PEAK },
      ],
    },
    spike: {
      executor: 'constant-arrival-rate',
      exec: 'spike',
      startTime: `${4 * quarter}s`,
      duration: `${SPIKE_SECONDS}s`,
      rate: SPIKE,
      preAllocatedVUs: 800,
      maxVUs: 1500,
    },
  },
  thresholds: {
    bids_without_answer: ['rate==0'],
    watchers_lost: ['count==0'],
    watchers_saw_close: [`count==${WATCHERS}`],
    spike_refused: ['p(95)<1000'],
    checks: ['rate==1'],
  },
  summaryTrendStats: ['min', 'avg', 'med', 'p(95)', 'p(99)', 'max'],
};

let next = 1000; // what this virtual user believes to be the lowest possible bid

function bid() {
  const token = data.tokens[Math.floor(Math.random() * data.tokens.length)];
  const amount = next + 100 * Math.floor(Math.random() * 3);
  const reply = http.post(`${API}/auctions/${data.auction}/bids`, JSON.stringify({ amount }), {
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    timeout: '10s',
  });
  broken.add(![201, 409, 429, 503].includes(reply.status));
  if (reply.status === 201) {
    accepted.add(1);
    next = amount + 100;
  } else if (reply.status === 409) {
    const body = reply.json();
    if (body.minimum) {
      tooLow.add(1);
      next = body.minimum;
    }
  } else if (reply.status === 429) {
    limited.add(1);
  } else if (reply.status === 503) {
    refused.add(1);
    check(reply, { '503 has Retry-After': (r) => r.headers['Retry-After'] !== undefined });
  }
  return reply;
}

export function flood() {
  // A first bid is often too low, because others were faster. People then bid again at once.
  for (let attempt = 0; attempt < 3; attempt++) {
    const reply = bid();
    if (reply.status === 201 || reply.status === 409) bidLatency.add(reply.timings.duration);
    if (reply.status !== 409) return;
  }
}

export function spike() {
  const reply = bid();
  if (reply.status === 503) spikeRefused.add(reply.timings.duration);
  if (reply.status === 201 || reply.status === 409) spikeAnswered.add(reply.timings.duration);
}

export function watch() {
  for (let n = 0; n < SOCKETS; n++) {
    // Arrive over a tenth of the test, like people do.
    setTimeout(() => open_(n), Math.random() * SECONDS * 100);
  }
}

function open_(n) {
  const base = LIVE[(__VU + n) % LIVE.length];
  const socket = new WebSocket(`${base}/auctions/${data.auction}/live`);
  let closed = false;
  socket.onopen = () => opened.add(1);
  socket.onmessage = (event) => {
    updates.add(1);
    if (n === 0) {
      // One socket in ten is measured. Reading all of them would mostly measure k6.
      const update = JSON.parse(event.data);
      delay.add(Date.now() - update.sent_at * 1000);
    }
    if (event.data.includes('"status":"closed"')) {
      closed = true;
      sawClose.add(1);
      finalPrice.add(JSON.parse(event.data).price);
      socket.close();
    }
  };
  socket.onclose = () => {
    if (!closed) lost.add(1);
  };
  socket.onerror = () => {};
}

export function handleSummary(summary) {
  const line = (name) => {
    const metric = summary.metrics[name];
    return metric ? Object.assign({}, metric.values, { thresholds: metric.thresholds }) : null;
  };
  const names = [
    'bid_latency', 'spike_answered', 'spike_refused', 'bids_accepted', 'bids_too_low',
    'bids_rate_limited', 'bids_refused_503', 'bids_without_answer', 'broadcast_delay',
    'live_updates', 'watchers_opened', 'watchers_saw_close', 'watchers_lost', 'final_price',
    'checks', 'dropped_iterations',
  ];
  const result = {
    settings: { WATCHERS, SECONDS, PEAK, SPIKE, SPIKE_SECONDS },
    metrics: Object.fromEntries(names.map((name) => [name, line(name)])),
  };
  return { '/data/summary.json': JSON.stringify(result, null, 2) };
}
