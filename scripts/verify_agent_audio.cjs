'use strict';
const {chromium} = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const assert = require('node:assert/strict');
const lab = process.env.JIURI_VERIFY_LAB;
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const report = {ok: false, errors: [], externalRequests: [], paidCalls: 0};
let browser;
(async () => {
  browser = await chromium.launch({executablePath: config.browser, headless: true});
  const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  page.on('pageerror', error => report.errors.push(error.message));
  await page.route('**/*', route => {
    if (!['127.0.0.1', 'localhost'].includes(new URL(route.request().url()).hostname)) {
      report.externalRequests.push(route.request().url());
      return route.abort();
    }
    return route.continue();
  });
  await page.addInitScript(() => {
    window.__audioOpens = [];
    window.jiuriDesktop = {host: 'electron', protocol: 1, notifyReady: async () => true,
      openPath: async value => { window.__audioOpens.push(value); return true; }};
  });
  const api = (route, body) => page.evaluate(async ({route, body}) => {
    const boot = window.__JIURI_BOOTSTRAP__;
    const r = await fetch(boot.apiBaseUrl + '/api/v1' + route, {method: body ? 'POST' : 'GET',
      headers: {Authorization: 'Bearer ' + boot.sessionToken, 'Content-Type': 'application/json'},
      body: body ? JSON.stringify(body) : undefined});
    if (!r.ok) throw Error(route + ': ' + r.status + ' ' + await r.text());
    return r.json();
  }, {route, body});
  const poll = async check => {
    const end = Date.now() + 90000;
    while (Date.now() < end) { const value = await check(); if (value) return value; await page.waitForTimeout(100); }
    throw Error('Audio journey timed out');
  };
  try {
    await page.goto(config.base);
    await page.getByTestId('agent-message-input').waitFor();
    const prefix = '/agent/sessions/' + config.sessionId;
    const pending = await api(prefix + '/tools/start_render', {args: {}});
    const confirmation = pending.result.confirmation;
    await api(prefix + '/confirmations/' + confirmation.confirmation_id,
      {decision: 'approve', digest: confirmation.digest});
    const task = await poll(async () => {
      const tasks = (await api('/tasks')).tasks;
      assert.ok(!tasks.some(t => t.state === 'failed'), JSON.stringify(tasks));
      return tasks.find(t => t.state === 'succeeded');
    });
    report.taskId = task.task_id;
    report.sourceHashes = Object.fromEntries(task.result.output_files.map(p =>
      [p, crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex')]));
    await page.getByTestId('execution-result').waitFor();
    await page.getByTestId('result-audio').click();
    const panel = page.getByTestId('audio-post-panel');
    await panel.getByTestId('audio-task-hint').filter({hasText: task.task_id}).waitFor();
    assert.ok((await panel.innerText()).includes(path.basename(task.result.output_files[0])));
    assert.equal(await page.locator('[data-view="agent-chat"]').getAttribute('class').then(s => s.includes('active')), true);
    await page.getByTestId('show-agent-plan').click();
    await page.getByTestId('agent-message-input').fill('统一成片响度，采用原声保留预设');
    const posted = page.waitForResponse(r => r.url().endsWith('/messages') && r.request().method() === 'POST');
    await page.getByRole('button', {name: '发送', exact: true}).click();
    const run = await (await posted).json();
    await poll(async () => (await api(prefix + '/events')).events.some(e =>
      e.run_id === run.run_id && e.type === 'run_finished'));
    await page.getByTestId('open-audio-draft').last().click();
    await panel.getByTestId('audio-task-hint').filter({hasText: task.task_id}).waitFor();
    await panel.locator('.preset-chip.active').filter({hasText: '原声保留'}).waitFor();
    let processCalls = 0;
    page.on('request', request => { if (request.url().endsWith('/remix/audio/process')) processCalls++; });
    assert.equal(processCalls, 0);
    const response = page.waitForResponse(r => r.url().endsWith('/remix/audio/process'));
    await panel.getByRole('button', {name: /^开始处理/}).click();
    await page.getByTestId('agent-message-input').fill('处理期间继续编辑');
    assert.equal(await page.getByTestId('agent-message-input').inputValue(), '处理期间继续编辑');
    const processed = await response;
    assert.equal(processed.status(), 200);
    report.request = processed.request().postDataJSON();
    report.response = await processed.json();
    assert.equal(report.request.task_id, task.task_id);
    assert.equal(report.request.preset, 'original');
    assert.equal(processCalls, 1);
    await panel.getByText('完成 1 / 1').waitFor();
    await panel.getByTestId('audio-open-output').click();
    report.opened = await page.evaluate(() => window.__audioOpens);
    assert.ok(report.opened.includes(report.response.processed[0].output));
    await page.screenshot({path: path.join(lab, 'audio-result.png')});
    await page.reload();
    await page.getByTestId('open-audio-draft').last().click();
    await page.getByTestId('audio-task-hint').filter({hasText: task.task_id}).waitFor();
    report.reloadedDraft = true;
    assert.equal(processCalls, 1);
    assert.deepEqual(report.errors, []);
    assert.deepEqual(report.externalRequests, []);
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    report.body = await page.locator('body').innerText();
    await page.screenshot({path: path.join(lab, 'failure.png')});
    throw error;
  } finally {
    await browser.close();
    fs.writeFileSync(path.join(lab, 'audio-ui.json'), JSON.stringify(report, null, 2));
  }
})().catch(error => {console.error(error.stack); process.exitCode = 1;});
