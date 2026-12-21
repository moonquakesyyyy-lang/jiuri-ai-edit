'use strict';
const fs = require('node:fs');
const path = require('node:path');
const net = require('node:net');
const assert = require('node:assert/strict');
const { pathToFileURL } = require('node:url');
const { chromium } = require('../desktop/electron/node_modules/playwright');
const root = path.resolve(__dirname, '..');
const args = {};
for (let index = 2; index < process.argv.length; index += 2) {
  assert.ok(['--lab', '--exe'].includes(process.argv[index]) && process.argv[index + 1]);
  args[process.argv[index].slice(2)] = process.argv[index + 1];
}
const lab = path.resolve(args.lab || path.join(root, 'artifacts/sentence-save-recovery-ui'), String(Date.now()));
fs.mkdirSync(lab, { recursive: true });
const report = { ok: false, mode: 'real-chrome-http-isolated-store', supplierCalls: 0,
  checks: [], requests: [], errors: [], blocked: [], screenshots: [] };
let server;
let browser;
let page;
let revision = 2;
let mode = 'unknown';
let failGet = false;
let releaseSave;
const document = (assetId, version, text) => ({ asset_id: assetId, revision: version,
  cues: [{ cue_id: assetId === 'A1' ? 'a1' : 'b1', start: 0, end: 2, text }],
  source_fingerprint: { path: `/fixture/${assetId}.mp4`, size: 100, mtime_ns: 1 } });
const json = (response, value, status = 200) => {
  response.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
  response.end(JSON.stringify(value));
};
async function fixture(request, response) {
  const pathname = new URL(request.url, 'http://localhost').pathname;
  if (request.method === 'GET' && /\/sentences$/.test(pathname)) {
    if (failGet) return json(response, { detail: { code: 'TEST_REFRESH', message: '受控刷新失败' } }, 503);
    return json(response, { selection_version: `selection-${revision}`, documents: [
      document('A1', revision, revision === 2 ? '原始正文' : '远端新正文'), document('A2', 1, '其他素材'),
    ] });
  }
  if (request.method === 'PUT' && /\/sentences\/A1$/.test(pathname)) {
    const chunks = []; for await (const chunk of request) chunks.push(chunk);
    const payload = JSON.parse(Buffer.concat(chunks).toString());
    report.requests.push({ pathname, payload });
    if (mode === 'unknown') return json(response, { detail: { code: 'TEST_UNKNOWN', message: '受控响应不确定' } }, 503);
    if (mode === 'late') {
      await new Promise(resolve => { releaseSave = resolve; });
      return json(response, document('A1', 99, '迟到保存内容'));
    }
    if (payload.base_revision !== revision) return json(response, { detail: { code: 'E_SENTENCE_REVISION', message: '版本冲突' } }, 409);
    revision++;
    failGet = true;
    return json(response, document('A1', revision, '已保存正文'));
  }
  report.blocked.push(pathname); return json(response, {}, 403);
}
const entry = `
import { createApp,h,reactive } from 'vue';
import { createPinia } from 'pinia';
import Workspace from '/src/components/agent/SentenceEditWorkspace.vue';
window.__JIURI_BOOTSTRAP__={apiBaseUrl:location.origin,sessionToken:'',desktop:false};
const snapshot=sid=>({session:{session_id:sid,plan_revision:0},manifest:{assets:[{asset_id:'A1',name:'素材一.mp4'},{asset_id:'A2',name:'素材二.mp4'}]},plan:null});
window.__saveStore=reactive({sessionId:'S1',snapshot:snapshot('S1'),refresh:async()=>{},backfill:async()=>{}});
const switchTo=sid=>{window.__saveStore.sessionId=sid;window.__saveStore.snapshot=snapshot(sid);};
createApp({render:()=>h('main',[h('nav',[h('button',{'data-testid':'lab-s1',onClick:()=>switchTo('S1')},'会话S1'),h('button',{'data-testid':'lab-s2',onClick:()=>switchTo('S2')},'会话S2')]),h(Workspace)])}).use(createPinia()).mount('#app');
`;
async function capture(name) {
  await page.screenshot({ path: path.join(lab, name + '.png'), fullPage: true }); report.screenshots.push(name + '.png');
}
async function check(name, action) {
  await action(); report.checks.push({ name, ok: true });
}
async function run() {
  try {
    const { createServer } = await import(pathToFileURL(path.join(root, 'frontend/node_modules/vite/dist/node/index.js')).href);
    const port = await new Promise((resolve, reject) => {
      const probe = net.createServer(); probe.on('error', reject);
      probe.listen(0, '127.0.0.1', () => { const value = probe.address().port; probe.close(() => resolve(value)); });
    });
    server = await createServer({ root: path.join(root, 'frontend'), configFile: path.join(root, 'frontend/vite.config.ts'),
      cacheDir: path.join(lab, 'vite-cache'), optimizeDeps: { noDiscovery: true, include: [], entries: [] },
      server: { host: '127.0.0.1', port, strictPort: true, proxy: {}, hmr: false },
      plugins: [{ name: 'sentence-save-fixture', enforce: 'pre',
        resolveId(id) {
          if (id.endsWith('stores/agent-session-store') || id.endsWith('stores/agent-session-store.ts')) return '\0save-store';
          if (id === '/save-entry.js') return '\0save-entry';
        },
        load(id) {
          if (id === '\0save-store') return 'export const useAgentSessionStore=()=>window.__saveStore;';
          if (id === '\0save-entry') return entry;
        },
        configureServer(vite) { vite.middlewares.use((request, response, next) => {
          if (request.url.startsWith('/api/')) { fixture(request, response).catch(error => { report.errors.push(error.message); json(response, {}, 500); }); return; }
          if (request.url !== '/save.html') return next();
          response.setHeader('Content-Type', 'text/html; charset=utf-8');
          response.end('<!doctype html><html><head><meta charset="UTF-8"><style>body{font-family:Arial;margin:24px;--text-body:#222;--text-muted:#555;--border:#ccc;--surface-card:white}main{max-width:1000px;margin:auto}</style></head><body><div id="app"></div><script type="module" src="/save-entry.js"></script></body></html>');
        }); },
      }] });
    await server.listen();
    const origin = `http://127.0.0.1:${port}`;
    browser = await chromium.launch({ executablePath: args.exe || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
    report.browser = browser.version();
    const context = await browser.newContext({ viewport: { width: 1340, height: 954 }, serviceWorkers: 'block' });
    await context.route('**/*', route => {
      if (new URL(route.request().url()).origin !== origin) { report.blocked.push('external'); return route.abort(); }
      return route.continue();
    });
    page = await context.newPage(); page.setDefaultTimeout(15000);
    page.on('pageerror', error => report.errors.push(error.message));
    await page.goto(origin + '/save.html');
    const input = page.getByTestId('sentence-srt-text');
    const save = page.getByTestId('sentence-save');
    const text = '1\n00:00:00,000 --> 00:00:02,000\n本地未保存编辑';
    const waitIdle = () => page.waitForFunction(() => !document.querySelector('.sentence-fields').disabled);
    await waitIdle();
    await check('响应未知跨会话原payload重试，新输入新id仍用v2', async () => {
      await input.fill(text); await save.click();
      await page.getByTestId('sentence-error').filter({ hasText: '响应不确定' }).waitFor();
      const first = report.requests.at(-1).payload;
      await page.getByTestId('lab-s2').click(); await waitIdle();
      revision = 3; mode = 'conflict';
      await page.getByTestId('lab-s1').click(); await waitIdle();
      assert.equal(await input.inputValue(), text);
      await page.getByTestId('sentence-save-conflict').waitFor();
      await save.click(); await page.getByTestId('sentence-error').filter({ hasText: '保存版本冲突' }).waitFor();
      assert.deepEqual(report.requests.at(-1).payload, first);
      await input.fill(text + '再次修改'); await save.click();
      await page.getByTestId('sentence-error').filter({ hasText: '保存版本冲突' }).waitFor();
      assert.equal(report.requests.at(-1).payload.base_revision, 2);
      assert.notEqual(report.requests.at(-1).payload.client_request_id, first.client_request_id);
      await capture('conflict-preserved');
    });
    await check('取消重载保留输入，确认重载后基于v3恢复编辑', async () => {
      page.once('dialog', dialog => dialog.dismiss());
      await page.getByTestId('sentence-reload').click();
      assert.equal(await input.inputValue(), text + '再次修改');
      page.once('dialog', dialog => dialog.accept());
      await page.getByTestId('sentence-reload').click(); await waitIdle();
      assert.ok((await input.inputValue()).includes('远端新正文'));
      assert.equal(await page.getByTestId('sentence-save-conflict').count(), 0);
      await capture('reload-recovered');
    });
    await check('保存成功刷新失败禁用生成，刷新恢复后启用', async () => {
      await page.getByTestId('sentence-cue-check-A2-b1').check();
      await input.fill(text + '已核对'); mode = 'success'; await save.click();
      await page.getByTestId('sentence-status').filter({ hasText: '选择版本刷新失败' }).waitFor();
      assert.equal(report.requests.at(-1).payload.base_revision, 3);
      assert.ok(await page.getByTestId('sentence-plan').isDisabled());
      assert.equal(await page.getByTestId('sentence-selected-item').count(), 1);
      await capture('refresh-failed-plan-disabled');
      failGet = false; await page.getByTestId('sentence-reload').click(); await waitIdle();
      assert.ok(!(await page.getByTestId('sentence-plan').isDisabled()));
    });
    await check('保存迟到响应丢弃，切回恢复原脏稿', async () => {
      await input.fill(text + '迟到验证'); mode = 'late'; await save.click();
      await page.getByTestId('lab-s2').click(); await waitIdle();
      assert.ok(releaseSave, '延迟保存请求已抵达fixture');
      const response = page.waitForResponse(value => value.request().method() === 'PUT');
      releaseSave(); await response;
      await page.getByTestId('lab-s1').click(); await waitIdle();
      assert.equal(await input.inputValue(), text + '迟到验证');
      assert.ok(!(await page.getByTestId('sentence-documents').innerText()).includes('迟到保存内容'));
      assert.ok(!(await save.isDisabled())); await capture('late-response-buffer');
    });
    assert.deepEqual(report.errors, []); assert.deepEqual(report.blocked, []); report.ok = true;
  } catch (error) { report.error = error.stack; if (page) await capture('failure').catch(() => {}); }
  finally {
    if (releaseSave) releaseSave();
    if (browser) await browser.close(); if (server) await server.close();
    fs.writeFileSync(path.join(lab, 'report.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify({ ok: report.ok, browser: report.browser, checks: report.checks, report: path.join(lab, 'report.json'), error: report.error }, null, 2));
    if (!report.ok) process.exitCode = 1;
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
