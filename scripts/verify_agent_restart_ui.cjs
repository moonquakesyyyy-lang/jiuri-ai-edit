'use strict';
const {chromium} = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const lab = path.resolve(process.env.JIURI_VERIFY_LAB);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
assert.equal(config.agentRestart, true);
const report = {ok: false, paidCalls: 0, errors: [], observedRequests: 0};
let browser;
let page;
async function poll(check, timeout = 45000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await check()) return;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error('Agent startup verification timed out');
}
(async () => {
  try {
    browser = await chromium.launch({executablePath: config.browser, headless: true});
    page = await browser.newPage({viewport: {width: 1340, height: 954}});
    page.on('pageerror', error => report.errors.push(error.message));
    page.on('request', request => {
      if (request.url().includes('/tools/observe_execution')) report.observedRequests += 1;
    });
    await page.route('**/*', route => {
      assert.ok(['127.0.0.1', 'localhost'].includes(new URL(route.request().url()).hostname));
      return route.continue();
    });
    await page.addInitScript(() => {
      window.jiuriDesktop = {host: 'electron', protocol: 1, notifyReady: async () => true,
        onNativeDrop: () => () => {}, takeDroppedFiles: () => [], appInfo: async () => ({}),
        legacyInfo: async () => ({ready: true}), openPath: async value => value};
    });
    await page.goto(config.base);
    await page.waitForFunction(() => window.__JIURI_BOOTSTRAP__?.sessionToken);
    const api = route => page.evaluate(async route => {
      const response = await fetch('/api/v1' + route, {headers: {
        Authorization: 'Bearer ' + window.__JIURI_BOOTSTRAP__.sessionToken}});
      const result = await response.json();
      if (!response.ok) throw new Error(route + ': ' + JSON.stringify(result));
      return result;
    }, route);
    await page.locator('[data-view="agent-chat"]').click();
    await page.getByTestId('new-session').click();
    await page.getByPlaceholder('素材目录（真实路径）').fill(config.materials);
    await page.getByRole('button', {name: '读取素材', exact: true}).click();
    await poll(() => page.locator('.material-row').innerText().then(text => text.includes('2 个素材')));
    await page.getByTestId('agent-message-input').fill('选清晰的素材，避开黑场，生成2秒方案');
    const sent = page.waitForResponse(response => /agent\/sessions\/[^/]+\/messages$/.test(response.url()) &&
      response.request().method() === 'POST');
    await page.getByRole('button', {name: '发送', exact: true}).click();
    report.sessionId = new URL((await sent).url()).pathname.split('/')[5];
    await page.locator('.shots tbody tr').waitFor();
    await page.getByRole('button', {name: '渲染前 10 秒预览', exact: true}).click();
    await poll(async () => (await api('/tasks')).tasks.some(task => task.state === 'succeeded'));
    await page.getByRole('button', {name: '开始制作（需确认）', exact: true}).click();
    await page.getByRole('button', {name: '确认执行', exact: true}).click();
    await poll(async () => (await api('/tasks')).tasks.filter(task => task.state === 'succeeded').length === 2);
    report.before = {tasks: (await api('/tasks')).tasks,
      events: (await api('/agent/sessions/' + report.sessionId + '/events?after_seq=0')).events};
    assert.equal(report.before.events.filter(event => event.type === 'execution_result').length, 0);
    const expectedTaskIds = report.before.tasks.map(task => task.task_id).sort();
    for (const generation of [1, 2]) {
      fs.writeFileSync(path.join(lab, 'restart-request.json'), JSON.stringify({generation}));
      await poll(async () => {
        const file = path.join(lab, 'restart-complete.json');
        return fs.existsSync(file) && JSON.parse(fs.readFileSync(file, 'utf8')).generation === generation;
      });
      await page.reload();
      await page.locator('[data-view="agent-chat"]').click();
      await poll(() => page.getByTestId('execution-result').count().then(count => count === 2));
      const events = (await api('/agent/sessions/' + report.sessionId + '/events?after_seq=0')).events;
      const results = events.filter(event => event.type === 'execution_result');
      assert.deepEqual(results.map(event => event.payload.task_id).sort(), expectedTaskIds);
      assert.deepEqual(results.map(event => event.payload.kind).sort(), ['preview', 'render']);
      assert.deepEqual((await api('/tasks')).tasks.map(task => task.task_id).sort(), expectedTaskIds);
      const messages = (await api('/agent/sessions/' + report.sessionId + '/messages')).messages;
      for (const event of results) {
        assert.equal(messages.filter(message => message.text === event.payload.text).length, 1);
      }
      report['restart' + generation] = {results, messages,
        state: JSON.parse(fs.readFileSync(path.join(lab, 'restart-complete.json'), 'utf8'))};
    }
    await page.getByTestId('execution-result').last().getByTestId('result-preview').click();
    await page.waitForFunction(() => [...document.querySelectorAll('[role="dialog"] video')]
      .some(video => video.readyState >= 2));
    report.playback = await page.locator('[role="dialog"] video').evaluate(video => ({
      width: video.videoWidth, height: video.videoHeight, duration: video.duration}));
    assert.equal(report.playback.width, 320);
    assert.equal(report.playback.height, 256);
    assert.ok(Math.abs(report.playback.duration - 2) < 0.15);
    await page.screenshot({path: path.join(lab, 'agent-after-two-restarts.png')});
    assert.equal(report.observedRequests, 0);
    assert.deepEqual(report.errors, []);
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    if (page) {
      report.body = await page.locator('body').innerText().catch(() => '');
      await page.screenshot({path: path.join(lab, 'agent-startup-failure.png')}).catch(() => {});
    }
    throw error;
  } finally {
    fs.writeFileSync(path.join(lab, 'agent-restart-ui.json'), JSON.stringify(report, null, 2));
    if (browser) await browser.close();
  }
})().then(() => console.log(JSON.stringify({ok: true, tasks: 2, restarts: 2, paidCalls: 0})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
