'use strict';
const {chromium} = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const lab = path.resolve(process.env.JIURI_VERIFY_LAB);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
assert.equal(config.agentResponseLoss, true);
const report = {ok: false, paidCalls: 0, errors: [], requests: []};
let browser;
let page;
async function poll(check, timeout = 45000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await check()) return;
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  throw new Error('Agent recovery verification timed out');
}
(async () => {
  try {
    browser = await chromium.launch({executablePath: config.browser, headless: true});
    page = await browser.newPage({viewport: {width: 1340, height: 954}});
    page.on('pageerror', error => report.errors.push(error.message));
    await page.route('**/*', route => {
      const host = new URL(route.request().url()).hostname;
      assert.ok(['127.0.0.1', 'localhost'].includes(host), host);
      return route.continue();
    });
    await page.addInitScript(() => {
      window.__openedPaths = [];
      window.jiuriDesktop = {host: 'electron', protocol: 1, notifyReady: async () => true,
        onNativeDrop: () => () => {}, takeDroppedFiles: () => [], appInfo: async () => ({}),
        legacyInfo: async () => ({ready: true}), openPath: async value => {
          window.__openedPaths.push(value);
          return value;
        }};
    });
    await page.goto(config.base);
    await page.waitForFunction(() => window.__JIURI_BOOTSTRAP__?.sessionToken);
    const api = (route, body) => page.evaluate(async ({route, body}) => {
      const response = await fetch('/api/v1' + route, {method: body ? 'POST' : 'GET', headers: {
        Authorization: 'Bearer ' + window.__JIURI_BOOTSTRAP__.sessionToken,
        'Content-Type': 'application/json'}, ...(body ? {body: JSON.stringify(body)} : {})});
      const result = await response.json();
      if (!response.ok) throw new Error(route + ': ' + JSON.stringify(result));
      return result;
    }, {route, body});
    await page.locator('[data-view="agent-chat"]').click();
    await page.getByTestId('new-session').click();
    await page.getByPlaceholder('素材目录（真实路径）').fill(config.materials);
    await page.getByRole('button', {name: '读取素材', exact: true}).click();
    await poll(() => page.locator('.material-row').innerText().then(text => text.includes('2 个素材')));
    await page.getByTestId('agent-message-input').fill('选清晰的素材，避开黑场，生成2秒方案');
    const message = page.waitForResponse(response => /agent\/sessions\/[^/]+\/messages$/.test(response.url()) &&
      response.request().method() === 'POST');
    await page.getByRole('button', {name: '发送', exact: true}).click();
    report.sessionId = new URL((await message).url()).pathname.split('/')[5];
    await page.locator('.shots tbody tr').waitFor();
    const row = page.locator('.shots tbody tr').first();
    await row.locator('input').nth(0).fill('0.5');
    await row.locator('input').nth(1).fill('2.5');
    await row.getByRole('button', {name: '应用', exact: true}).click();
    await poll(async () => (await api('/agent/sessions/' + report.sessionId)).plan.revision === 2);
    await page.getByRole('button', {name: '渲染前 10 秒预览', exact: true}).click();
    await page.getByTestId('execution-result').waitFor();
    assert.equal(await page.getByTestId('execution-result').count(), 1);
    await page.getByRole('button', {name: '开始制作（需确认）', exact: true}).click();
    const confirmation = page.waitForResponse(response => /\/confirmations\//.test(response.url()) &&
      response.request().method() === 'POST');
    await page.getByRole('button', {name: '确认执行', exact: true}).click();
    const lostResponse = await confirmation;
    report.confirmationResponse = {status: lostResponse.status(), body: await lostResponse.json()};
    assert.equal(report.confirmationResponse.body.detail.code, 'E_EXECUTION_UNKNOWN');
    report.lost = JSON.parse(fs.readFileSync(path.join(lab, 'agent-lost-response.json'), 'utf8'));
    assert.equal(report.lost.created, true);
    const observation = page.waitForResponse(response => /\/tools\/observe_execution$/.test(response.url()) &&
      response.request().method() === 'POST');
    await page.getByTestId('observe-execution').click();
    const observedResponse = await observation;
    assert.equal(observedResponse.status(), 200);
    report.observed = await observedResponse.json();
    assert.equal(report.observed.result.task_id, report.lost.task_id);
    assert.equal(report.observed.result.observed, 'recovered');
    await poll(() => page.getByTestId('execution-result').count().then(count => count === 2));
    const results = page.getByTestId('execution-result');
    assert.match(await results.last().innerText(), /成片/);
    await results.last().scrollIntoViewIfNeeded();
    await page.screenshot({path: path.join(lab, 'agent-recovered-result-card.png')});
    await results.last().getByTestId('result-preview').click();
    await page.waitForFunction(() => [...document.querySelectorAll('video')].some(video => video.readyState >= 2));
    await page.screenshot({path: path.join(lab, 'agent-recovered-output.png')});
    report.task = await api('/tasks/' + report.lost.task_id);
    assert.equal(report.task.state, 'succeeded');
    const events = (await api('/agent/sessions/' + report.sessionId + '/events?after_seq=0')).events;
    report.resultEvents = events.filter(event => event.type === 'execution_result');
    assert.equal(report.resultEvents.filter(event => event.payload.task_id === report.lost.task_id).length, 1);
    report.tasksWithRequest = (await api('/tasks')).tasks.filter(task => task.client_request_id === report.lost.client_request_id);
    assert.equal(report.tasksWithRequest.length, 1);
    await page.getByRole('button', {name: '关闭预览', exact: true}).click();
    const repeated = page.waitForResponse(response => /\/tools\/observe_execution$/.test(response.url()) &&
      response.request().method() === 'POST');
    await page.getByTestId('observe-execution').click();
    report.repeatedObservation = await (await repeated).json();
    assert.equal(report.repeatedObservation.result.task_id, report.lost.task_id);
    assert.equal(report.repeatedObservation.result.observed, 'binding');
    await page.reload();
    await page.locator('[data-view="agent-chat"]').click();
    await poll(() => page.getByTestId('execution-result').count().then(count => count === 2));
    await page.getByTestId('execution-result').last().getByTestId('result-preview').click();
    await page.waitForFunction(() => [...document.querySelectorAll('video')].some(video => video.readyState >= 2));
    report.playback = await page.locator('[role="dialog"] video').evaluate(video => ({
      width: video.videoWidth, height: video.videoHeight, duration: video.duration}));
    await page.getByRole('button', {name: '用系统播放器打开', exact: true}).click();
    await page.getByRole('button', {name: '打开所在文件夹', exact: true}).click();
    report.nativeOpenedPaths = await page.evaluate(() => window.__openedPaths);
    const output = report.task.result.output_files[0];
    assert.deepEqual(report.nativeOpenedPaths, [output, path.dirname(output)]);
    const finalEvents = (await api('/agent/sessions/' + report.sessionId + '/events?after_seq=0')).events;
    assert.equal(finalEvents.filter(event => event.type === 'execution_result' &&
      event.payload.task_id === report.lost.task_id).length, 1);
    await page.screenshot({path: path.join(lab, 'agent-recovered-after-reload.png')});
    await page.getByRole('button', {name: '关闭预览', exact: true}).click();
    report.layouts = [];
    for (const width of [748, 1024, 1340]) {
      await page.setViewportSize({width, height: 954});
      const box = await page.getByTestId('observe-execution').boundingBox();
      assert.ok(box && box.x >= 0 && box.x + box.width <= width, JSON.stringify({width, box}));
      report.layouts.push({width, recoveryButton: box});
    }
    await page.screenshot({path: path.join(lab, 'agent-query-action.png')});
    assert.deepEqual(report.errors, []);
    report.reloadRecovered = true;
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    if (page) {
      report.body = await page.locator('body').innerText().catch(() => '');
      await page.screenshot({path: path.join(lab, 'agent-recovery-failure.png')}).catch(() => {});
    }
    throw error;
  } finally {
    fs.writeFileSync(path.join(lab, 'agent-recovery-ui.json'), JSON.stringify(report, null, 2));
    if (browser) await browser.close();
  }
})().then(() => console.log(JSON.stringify({ok: true, recoveredTask: report.lost.task_id, paidCalls: 0})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
