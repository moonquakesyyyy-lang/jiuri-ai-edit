'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { createErrorTracker } = require('./electron_gui_acceptance.cjs');

function response(status, url, headers = {}, method = 'GET') {
  return { status: () => status, url: () => url,
    request: () => ({ headers: () => headers, method: () => method }) };
}
function consoleError(text, url) {
  return { type: () => 'error', text: () => text,
    location: () => ({ url, lineNumber: 0, columnNumber: 0 }) };
}
const health = 'http://127.0.0.1:1234/api/v1/health';
const marker = { 'x-jiuri-acceptance-negative': 'anonymous-health-401' };

test('only explicitly marked 401 in negative health phase is expected', () => {
  let phase = '页面内 API 鉴权生效';
  const tracker = createErrorTracker(() => phase);
  tracker.response(response(401, health, marker));
  tracker.console(consoleError('Failed to load resource: the server responded with a status of 401 (Unauthorized)', health));
  tracker.response(response(401, health));
  tracker.response(response(503, health, marker));
  phase = '其他阶段';
  tracker.response(response(401, health, marker));
  tracker.response(response(401, 'http://127.0.0.1:1234/api/other', marker));
  const result = tracker.summarize();
  assert.deepEqual(result.httpErrors.map((x) => x.expected), [true, false, false, false, false]);
  assert.equal(result.consoleDetails[0].expected, true);
  assert.equal(result.httpErrors[1].url, health);
  assert.equal(result.httpErrors[2].status, 503);
  assert.equal(result.httpErrors[3].phase, '其他阶段');
});

test('unattributable console errors and failed requests remain unexpected', () => {
  const tracker = createErrorTracker(() => '加载');
  tracker.console(consoleError('Failed to load resource: the server responded with a status of 401', ''));
  tracker.console(consoleError('custom error 503', 'http://localhost/api'));
  tracker.requestFailed({ url: () => 'http://localhost/api', method: () => 'GET',
    failure: () => ({ errorText: 'net::ERR_FAILED' }) });
  const result = tracker.summarize();
  assert.deepEqual(result.consoleDetails.map((x) => x.expected), [false, false]);
  assert.deepEqual(result.requestFailures[0], { url: 'http://localhost/api', method: 'GET',
    phase: '加载', error: 'net::ERR_FAILED' });
});

const agentTasks = 'http://127.0.0.1:51988/api/v1/agent/tasks?limit=100';

test('only cancellation of an established Agent SSE stream is expected', () => {
  const tracker = createErrorTracker(() => '外链导航被拦截');
  const request = { url: () => 'http://127.0.0.1:1234/api/v1/agent/sessions/S1/events/stream?after_seq=1',
    method: () => 'GET', failure: () => ({ errorText: 'net::ERR_ABORTED' }) };
  tracker.response({ status: () => 200, url: request.url, request: () => request,
    headers: () => ({ 'content-type': 'text/event-stream; charset=utf-8' }) });
  tracker.requestFailed(request);
  tracker.requestFailed({ ...request });
  tracker.requestFailed({ ...request, url: () => health });
  assert.deepEqual(tracker.summarize().requestFailures.map(item => item.expected === true), [true, false, false]);
});

test('cold-start 503 from the local API is expected only while legacy is warming up', () => {
  let cold = true;
  const tracker = createErrorTracker(() => '原引擎兼容层就绪', { coldStart: () => cold });
  tracker.response(response(503, agentTasks));
  tracker.console(consoleError(
    'Failed to load resource: the server responded with a status of 503 (Service Unavailable)', agentTasks));
  const during = tracker.summarize();
  assert.equal(during.httpErrors[0].expectedWarmup, true);
  assert.equal(during.consoleDetails[0].expected, true);

  // 引擎就绪之后同样的 503 必须算故障，不能永久洗白
  cold = false;
  const after = createErrorTracker(() => '业务操作', { coldStart: () => cold });
  after.response(response(503, agentTasks));
  const late = after.summarize();
  assert.equal(late.httpErrors[0].expectedWarmup, false);
  assert.equal(late.httpErrors[0].expected, false);
});

test('cold-start allowance never covers non-loopback or non-API 503', () => {
  const tracker = createErrorTracker(() => '原引擎兼容层就绪', { coldStart: () => true });
  tracker.response(response(503, 'https://example.com/api/v1/agent/tasks'));
  tracker.response(response(503, 'http://127.0.0.1:51988/other'));
  tracker.response(response(503, 'http://10.0.0.5:51988/api/v1/agent/tasks'));
  const result = tracker.summarize();
  assert.deepEqual(result.httpErrors.map((x) => x.expectedWarmup), [false, false, false]);
});

test('cold-start allowance excludes 500 and 401', () => {
  const tracker = createErrorTracker(() => '原引擎兼容层就绪', { coldStart: () => true });
  tracker.response(response(500, agentTasks));
  tracker.response(response(401, agentTasks));
  const result = tracker.summarize();
  assert.deepEqual(result.httpErrors.map((x) => x.expectedWarmup), [false, false]);
  assert.deepEqual(result.httpErrors.map((x) => x.expected), [false, false]);
});
