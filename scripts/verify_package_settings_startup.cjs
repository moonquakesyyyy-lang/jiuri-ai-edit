'use strict';
const {_electron} = require('../desktop/electron/node_modules/playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const lab = process.env.JIURI_VERIFY_LAB;
const executablePath = process.env.JIURI_APP_EXE;
const provider = JSON.parse(fs.readFileSync(process.env.JIURI_VERIFY_PROVIDER, 'utf8'));
assert.ok(lab && executablePath && /^http:\/\/127\.0\.0\.1:\d+$/.test(provider.base));
assert.ok(!fs.existsSync(lab), 'Use a new evidence directory');
fs.mkdirSync(lab, {recursive: true});
const report = {ok: false, paidCalls: 0, executablePath, errors: [], network: [], requests: []};
let app;
(async () => {
  try {
    const env = {...process.env, JIURI_UPDATE_DISABLE: '1', JIURI_SHELL_HEADLESS: '1'};
    delete env.ELECTRON_RUN_AS_NODE;
    delete env.JIURI_NO_LEGACY;
    app = await _electron.launch({executablePath, args: ['--data-dir=' + path.join(lab, 'data')],
      cwd: path.dirname(executablePath), env, timeout: 90000});
    const page = await app.firstWindow({timeout: 90000});
    page.on('request', request => {
      if (request.url().endsWith('/api/v1/settings/models')) {
        report.requests.push({method: request.method(), at: new Date().toISOString()});
      }
    });
    page.on('pageerror', error => report.errors.push(error.message));
    await page.route('**/*', route => {
      const host = new URL(route.request().url()).hostname;
      if (['127.0.0.1', 'localhost'].includes(host)) return route.continue();
      report.network.push(host);
      return route.abort();
    });
    await page.locator('[data-view="settings"]').click();
    await page.getByTestId('hub-add-provider').click();
    const id = await page.getByTestId('hub-field-id').inputValue();
    await page.getByTestId('hub-field-name').fill('本机启动验收');
    await page.getByTestId('hub-field-base').fill(provider.base + '/v1');
    await page.getByTestId('hub-field-key').fill('local-package-verification');
    await page.getByTestId('hub-nav-uses').click();
    await page.getByTestId('hub-use-chat').getByTestId('hub-use-provider').selectOption(id);
    await page.getByTestId('hub-use-chat').getByTestId('hub-use-model').fill('package-local-chat');
    const info = await page.evaluate(() => window.jiuriDesktop.legacyInfo());
    report.beforeSave = {ready: info.ready, state: info.state};
    const response = page.waitForResponse(item => item.request().method() === 'PUT' &&
      item.url().endsWith('/api/v1/settings/models'), {timeout: 135000});
    const started = Date.now();
    await page.getByTestId('hub-save').click();
    report.saveInteractionLocked = await page.getByTestId('hub-use-chat').getByTestId('hub-use-model').isDisabled();
    assert.equal(report.saveInteractionLocked, true);
    await page.screenshot({path: path.join(lab, 'settings-saving.png')});
    const saved = await response;
    report.elapsedMs = Date.now() - started;
    report.saveStatus = saved.status();
    const body = await saved.json();
    assert.equal(saved.status(), 200, JSON.stringify(body));
    assert.equal(body.attached, true);
    assert.ok(body.written.includes('chat'));
    await page.getByTestId('hub-message').filter({hasText: '已保存，并已写入剪辑引擎'}).waitFor();
    await page.reload();
    await page.locator('[data-view="settings"]').click();
    await page.getByTestId('hub-use-chat').getByTestId('hub-use-provider').waitFor();
    assert.equal(await page.getByTestId('hub-use-chat').getByTestId('hub-use-provider').inputValue(), id);
    assert.equal(await page.getByTestId('hub-use-chat').getByTestId('hub-use-model').inputValue(), 'package-local-chat');
    assert.equal(await page.getByTestId('hub-use-chat').getByTestId('hub-use-model').isDisabled(), false);
    report.editingRecovered = true;
    await page.screenshot({path: path.join(lab, 'settings-recovered.png')});
    report.layouts = [];
    for (const [width, height] of [[748, 730], [1024, 640], [1340, 900]]) {
      await page.setViewportSize({width, height});
      const save = page.getByTestId('hub-save');
      await save.scrollIntoViewIfNeeded();
      const rect = await save.boundingBox();
      assert.ok(rect && rect.width > 0 && rect.height > 0 && rect.x >= 0 && rect.y >= 0 &&
        rect.x + rect.width <= width && rect.y + rect.height <= height);
      const modelField = page.getByTestId('hub-use-chat').getByTestId('hub-use-model');
      await modelField.scrollIntoViewIfNeeded();
      const fieldRect = await modelField.boundingBox();
      assert.ok(fieldRect && fieldRect.width >= 120 && fieldRect.x >= 0 &&
        fieldRect.x + fieldRect.width <= width, JSON.stringify({width, fieldRect}));
      report.layouts.push({width, save: rect, modelField: fieldRect});
      await page.screenshot({path: path.join(lab, `settings-${width}.png`)});
    }
    report.recovered = true;
    assert.deepEqual(report.errors, []);
    assert.deepEqual(report.network, []);
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    if (app) {
      const page = (await app.windows())[0];
      if (page) {
        report.body = await page.locator('body').innerText().catch(() => '');
        const info = await page.evaluate(() => window.jiuriDesktop.legacyInfo()).catch(() => null);
        if (info) report.atFailure = {ready: info.ready, state: info.state, error: info.error};
        await page.screenshot({path: path.join(lab, 'failure.png')}).catch(() => {});
      }
    }
    throw error;
  } finally {
    if (app) await app.close().catch(() => {});
    fs.writeFileSync(path.join(lab, 'settings-startup.json'), JSON.stringify(report, null, 2));
  }
})().then(() => console.log(JSON.stringify(report)))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
