'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { BackendClient, withBundledCa } = require('../backend-client.cjs');

test('包内 CA 可用于搜索并保留用户证书配置', () => {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), 'jiuri-ca-'));
  const caDir = path.join(base, '_internal', 'certifi');
  fs.mkdirSync(caDir, {recursive: true});
  const bundle = path.join(caDir, 'cacert.pem');
  fs.writeFileSync(bundle, 'certificate');
  assert.equal(withBundledCa({}, base).SSL_CERT_FILE, bundle);
  assert.equal(withBundledCa({SSL_CERT_FILE: 'custom.pem'}, base).SSL_CERT_FILE, 'custom.pem');
  assert.equal(withBundledCa({SSL_CERT_DIR: 'custom'}, base).SSL_CERT_FILE, undefined);
  assert.equal(withBundledCa({}, path.join(base, 'missing')).SSL_CERT_FILE, undefined);
});

const FAKE = String.raw`
'use strict';
let buffer = '';
function send(obj) { process.stdout.write(JSON.stringify(obj) + '\n'); }
function handle(msg) {
  if (msg.op === 'INIT') {
    send({ protocol: 1, id: msg.id, ok: true, result: { workerPid: process.pid, jobAssigned: true, protocol: 1 } });
    send({ protocol: 1, event: 'READY', baseUrl: 'http://127.0.0.1:1/', sessionToken: 'tok',
           appVersion: '2.2.2', buildId: 'r16.electron.20261028', pid: process.pid,
           legacy: { state: 'disabled' } });
    return;
  }
  if (msg.op === 'APP_INFO') { send({ protocol: 1, id: msg.id, ok: true, result: { pid: process.pid, buildId: 'r16.electron.20261028' } }); return; }
  if (msg.op === 'STOP') { send({ protocol: 1, id: msg.id, ok: true, result: { stopping: true } }); setTimeout(() => process.exit(0), 60); return; }
  if (msg.op === 'SLOW') return;
  if (msg.op === 'NOISE') { process.stdout.write('this is not json\n'); send({ protocol: 1, id: msg.id, ok: true, result: { clean: true } }); return; }
  if (msg.op === 'HUGE') { process.stdout.write('x'.repeat(70000) + '\n'); send({ protocol: 1, id: msg.id, ok: true, result: { clean: true } }); return; }
  if (msg.op === 'CRASH') { process.exit(7); }
  send({ protocol: 1, id: msg.id, ok: false, error: { code: 'E_UNKNOWN_OP', message: '未知 op' } });
}
process.stdin.on('data', (chunk) => {
  buffer += chunk.toString('utf8');
  for (;;) {
    const index = buffer.indexOf('\n');
    if (index < 0) break;
    const line = buffer.slice(0, index);
    buffer = buffer.slice(index + 1);
    if (line.trim()) handle(JSON.parse(line));
  }
});
process.stdin.on('end', () => process.exit(0));
`;

function fakeBackend() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'jiuri-fake-backend-'));
  const file = path.join(dir, 'fake-backend.cjs');
  fs.writeFileSync(file, FAKE, 'utf8');
  return file;
}

function makeClient() {
  const file = fakeBackend();
  return new BackendClient({
    exe: process.execPath,
    args: [file],
    cwd: path.dirname(file),
    env: { ...process.env },
    log: () => {},
  });
}

test('INIT/READY 握手 + 请求响应 + STOP 干净退出', async () => {
  const client = makeClient();
  const { init, ready } = await client.start({
    secret: 's'.repeat(48), bootstrapSecret: 'b'.repeat(48), dataDir: os.tmpdir(),
    shellGate: true, legacyEnabled: false,
  }, { readyTimeout: 5000 });
  assert.equal(init.jobAssigned, true);
  assert.equal(ready.appVersion, '2.2.2');
  assert.equal(ready.buildId, 'r16.electron.20261028');

  const info = await client.request('APP_INFO', {}, 3000);
  assert.equal(info.buildId, 'r16.electron.20261028');

  await client.stop(3000);
  assert.equal(client.exited, true);
});

test('未知 op 返回明确错误码', async () => {
  const client = makeClient();
  await client.start({ secret: 's', bootstrapSecret: 'b', dataDir: os.tmpdir() }, { readyTimeout: 5000 });
  await assert.rejects(client.request('DROP_TABLE', {}, 3000), (err) => err.code === 'E_UNKNOWN_OP');
  await client.stop(3000);
});

test('请求超时不会挂死，且 pending 被清理', async () => {
  const client = makeClient();
  await client.start({ secret: 's', bootstrapSecret: 'b', dataDir: os.tmpdir() }, { readyTimeout: 5000 });
  await assert.rejects(client.request('SLOW', {}, 300), (err) => err.code === 'E_TIMEOUT');
  assert.equal(client.pending.size, 0);
  await client.stop(3000);
});

test('stdout 噪声与超长行被丢弃，协议仍可用', async () => {
  const client = makeClient();
  await client.start({ secret: 's', bootstrapSecret: 'b', dataDir: os.tmpdir() }, { readyTimeout: 5000 });
  const noise = await client.request('NOISE', {}, 3000);
  assert.equal(noise.clean, true);
  const huge = await client.request('HUGE', {}, 3000);
  assert.equal(huge.clean, true);
  await client.stop(3000);
});

test('后端崩溃时 pending 立即失败并广播 exit', async () => {
  const client = makeClient();
  await client.start({ secret: 's', bootstrapSecret: 'b', dataDir: os.tmpdir() }, { readyTimeout: 5000 });
  const exitPromise = new Promise((resolve) => client.once('exit', resolve));
  await assert.rejects(client.request('CRASH', {}, 5000), /已退出/);
  const info = await exitPromise;
  assert.equal(info.code, 7);
});

test('未启动时请求直接失败，不产生僵尸子进程', async () => {
  const client = makeClient();
  await assert.rejects(client.request('APP_INFO', {}, 1000), /未运行/);
  assert.equal(client.pid, 0);
});
