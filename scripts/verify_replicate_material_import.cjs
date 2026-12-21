'use strict';
const {chromium} = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const lab = process.env.JIURI_VERIFY_LAB;
assert.ok(lab);
assert.ok(!fs.existsSync(lab), 'Use a new evidence directory');
fs.mkdirSync(lab, {recursive: true});
const config = JSON.parse(fs.readFileSync(path.join(root,
  'docs/evidence/optimization-20261110/frozen-flow/server.json'), 'utf8'));
const sourcePath = path.join(config.materials, '主体画面.mp4');
const report = {ok: false, paidCalls: 0, errors: [], network: [], screenshots: []};
let browser;
(async () => {
  try {
    browser = await chromium.launch({executablePath: config.browser, headless: true});
    const page = await browser.newPage({viewport: {width: 1340, height: 954}});
    page.on('pageerror', error => report.errors.push(error.message));
    await page.route('**/*', route => {
      const host = new URL(route.request().url()).hostname;
      if (!['127.0.0.1', 'localhost'].includes(host)) {
        report.network.push(host);
        return route.abort();
      }
      return route.continue();
    });
    await page.addInitScript(({reference, sourcePath}) => {
      window.jiuriDesktop = {
        host: 'electron', protocol: 1, pickFiles: async () =>
          document.querySelector('[data-testid="replicate-quick-mode"]') ? [sourcePath] : [reference],
        pickDirectory: async () => null, notifyReady: async () => true,
        onNativeDrop: () => () => {}, takeDroppedFiles: () => [],
        appInfo: async () => ({}), legacyInfo: async () => ({ready: true}),
        openPath: async p => p, minimize: async () => true,
        toggleMaximize: async () => true, close: async () => true,
      };
    }, {reference: config.reference, sourcePath});
    await page.goto(config.base);
    await page.locator('[data-view="replicate"]').click();
    await page.getByTestId('hypit-import-reference').click();
    await page.getByTestId('hypit-open-shot-workflow').click();
    await page.waitForFunction(() => !document.querySelector('[data-testid="auto-split-shots"]')?.disabled);
    await page.getByTestId('replicate-source-empty').waitFor();
    assert.equal(await page.getByTestId('bulk-source-asset').isDisabled(), true);
    assert.equal(await page.getByTestId('recommend-unmapped-sources').isDisabled(), true);
    for (const width of [748, 960, 1340]) {
      await page.setViewportSize({width, height: 768});
      const button = page.getByTestId('replicate-import-sources');
      await button.scrollIntoViewIfNeeded();
      await button.click({trial: true});
      const box = await button.boundingBox();
      assert.ok(box && box.x >= 0 && box.x + box.width <= width + 1);
      const name = 'import-empty-' + width + '.png';
      await page.screenshot({path: path.join(lab, name)});
      report.screenshots.push(name);
    }
    await page.getByTestId('replicate-import-sources').click();
    await page.waitForFunction(() => document.querySelectorAll('[data-testid="bulk-source-asset"] option').length === 2);
    const source = await page.getByTestId('bulk-source-asset').locator('option').nth(1).getAttribute('value');
    assert.ok(source);
    assert.equal(await page.getByTestId('replicate-source-empty').count(), 0);
    await page.getByTestId('bulk-source-asset').selectOption(source);
    await page.locator('.dir-input').fill(path.join(lab, 'outputs'));
    await page.reload();
    await page.locator('[data-view="replicate"]').click();
    await page.waitForFunction(source => [...document.querySelectorAll('.shot-row .source-section select')]
      .every(select => select.value === source), source);
    assert.equal(await page.locator('.dir-input').inputValue(), path.join(lab, 'outputs'));
    report.source = source;
    const createdPromise = page.waitForResponse(response => response.request().method() === 'POST' &&
      response.url().endsWith('/api/v1/tasks'));
    await page.getByRole('button', {name: '提交逐镜复刻渲染', exact: true}).click();
    const response = await createdPromise;
    assert.equal(response.status(), 201);
    report.task = await response.json();
    await page.getByRole('button', {name: '播放预览', exact: true}).first().waitFor({timeout: 60000});
    report.completedTask = await page.evaluate(async taskId => {
      const bootstrap = window.__JIURI_BOOTSTRAP__;
      return (await fetch(bootstrap.apiBaseUrl + '/api/v1/tasks/' + taskId,
        {headers: {Authorization: 'Bearer ' + bootstrap.sessionToken}})).json();
    }, report.task.task_id);
    assert.equal(report.completedTask.state, 'succeeded');
    await page.getByRole('button', {name: '播放预览', exact: true}).first().click();
    await page.waitForFunction(() => [...document.querySelectorAll('video')]
      .some(video => video.readyState >= 2 && video.videoWidth > 0));
    await page.screenshot({path: path.join(lab, 'import-render-preview.png')});
    report.screenshots.push('import-render-preview.png');
    assert.equal(report.errors.length, 0);
    assert.equal(report.network.length, 0);
    report.ok = true;
  } finally {
    if (browser) await browser.close();
    fs.writeFileSync(path.join(lab, 'material-import.json'), JSON.stringify(report, null, 2));
  }
})().then(() => console.log(JSON.stringify({ok: true, taskId: report.task.task_id, paidCalls: 0})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
