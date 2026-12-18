import crypto from 'k6/crypto';
import encoding from 'k6/encoding';
import exec from 'k6/execution';
import http from 'k6/http';
import { check } from 'k6';

const mode = __ENV.MODE || 'create';
const baseUrl = __ENV.BASE_URL || 'http://127.0.0.1:8000';
const replayVUs = 20;
const expectedCreated = http.expectedStatuses(201);

if (!/^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/.test(baseUrl)) {
  throw new Error('BASE_URL must be an explicit loopback HTTP port');
}
if (mode !== 'create' && mode !== 'replay') {
  throw new Error('MODE must be create or replay');
}

export const options = {
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(95)', 'p(99)'],
  scenarios: mode === 'create' ? {
    create_ramp: {
      executor: 'ramping-arrival-rate',
      exec: 'create',
      startRate: 0,
      timeUnit: '1s',
      preAllocatedVUs: 150,
      stages: [{ duration: '60s', target: 500 }],
    },
    create_hold: {
      executor: 'constant-arrival-rate',
      exec: 'create',
      startTime: '60s',
      rate: 500,
      timeUnit: '1s',
      duration: '120s',
      preAllocatedVUs: 200,
    },
  } : {
    replay: {
      executor: 'constant-arrival-rate',
      exec: 'replay',
      rate: 100,
      timeUnit: '1s',
      duration: '30s',
      preAllocatedVUs: replayVUs,
    },
  },
  // The 12 Dec 2026 native loopback run is the threshold-passing reference.
  // The Docker Desktop Compose run is informational. See docs/load_test_results.md.
  thresholds: mode === 'create' ? {
    'http_req_duration': ['p(95)<200'],
    'http_req_duration{scenario:create_hold}': ['p(95)<200'],
    'http_req_failed': ['rate<0.01'],
    'http_req_failed{scenario:create_hold}': ['rate<0.01'],
    'http_reqs{scenario:create_hold}': ['count==60000'],
    'dropped_iterations': ['count==0'],
  } : {
    'http_req_duration{scenario:replay}': ['p(99)>=0'],
    'http_req_failed{scenario:replay}': ['rate<0.01'],
    'checks{scenario:replay}': ['rate==1'],
    'http_reqs{scenario:replay}': ['count==3000'],
    'dropped_iterations': ['count==0'],
  },
};

function postOrder(runId, key, binary = false) {
  return http.post(baseUrl + '/orders', JSON.stringify({
    amount_paise: 1299, currency: 'INR', customer_id: runId,
  }), {
    headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key },
    redirects: 0,
    responseCallback: expectedCreated,
    responseType: binary ? 'binary' : 'none',
    timeout: '5s',
  });
}

export function setup() {
  const runId = 'm6-' + encoding.b64encode(crypto.randomBytes(16), 'rawurl');
  console.info('Run ID ' + runId);
  const cached = [];
  if (mode === 'replay') {
    for (let vu = 1; vu <= replayVUs; vu++) {
      const response = postOrder(runId, runId + '-replay-' + vu, true);
      if (response.status !== 201) {
        throw new Error('Replay warmup failed for VU ' + vu + ' with HTTP ' + response.status);
      }
      cached.push(encoding.b64encode(response.body));
    }
  }
  return { runId, cached };
}

export function create({ runId }) {
  const key = [runId, exec.scenario.name, exec.scenario.iterationInTest].join('-');
  postOrder(runId, key);
}

export function replay({ runId, cached }) {
  const vu = exec.vu.idInTest;
  const response = postOrder(runId, runId + '-replay-' + vu, true);
  check(response, {
    'replay returns 201': (r) => r.status === 201,
    'replay matches warmup bytes': (r) =>
      r.status === 201 && encoding.b64encode(r.body) === cached[vu - 1],
  });
}
