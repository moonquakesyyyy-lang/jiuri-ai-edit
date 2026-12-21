'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../main.cjs'), 'utf8');
const start = source.indexOf('async function fetchJson(');
const end = source.indexOf('\nfunction maybeShow()', start);
assert.ok(start >= 0 && end > start);
const fetchJson = vm.runInNewContext(source.slice(start, end) + '\nfetchJson', {fetch, AbortSignal});

test('cold startup readiness tolerates a delayed local response with one request', {timeout: 20000}, async () => {
  let calls = 0;
  const server = http.createServer((request, response) => {
    calls += 1;
    assert.equal(request.headers.authorization, 'Bearer local-startup-verification');
    setTimeout(() => {
      response.setHeader('Content-Type', 'application/json');
      response.end(JSON.stringify({app: {version: '2.4.0'}}));
    }, 11000);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    const ready = await fetchJson(`http://127.0.0.1:${server.address().port}/api/v1/ready`, 'local-startup-verification');
    assert.equal(ready.app.version, '2.4.0');
    assert.equal(calls, 1);
  } finally {
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
});

test('startup authentication rejection returns immediately', async () => {
  const server = http.createServer((_request, response) => {
    response.writeHead(401).end();
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    await assert.rejects(fetchJson(`http://127.0.0.1:${server.address().port}/api/v1/ready`, ''), /HTTP 401/);
  } finally {
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
});
