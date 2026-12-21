'use strict';
const {chromium} = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const lab = path.resolve(process.env.JIURI_VERIFY_LAB);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const verifyStorageFailure = process.env.JIURI_VERIFY_STORAGE_FAILURE === '1';
const report = {ok: false, errors: [], paidCalls: 0, submissions: []};
let browser;
let page;
async function poll(check, timeout = 45000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await check()) return;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error('Video resubmit verification timed out');
}
(async () => {
  try {
    browser = await chromium.launch({executablePath: config.browser, headless: true});
    page = await browser.newPage({viewport: {width: 1340, height: 954}});
    page.on('pageerror', error => report.errors.push(error.message));
    await page.route('**/*', route => {
      assert.ok(['127.0.0.1', 'localhost'].includes(new URL(route.request().url()).hostname));
      return route.continue();
    });
    await page.addInitScript(config => {
      window.jiuriDesktop = {host: 'electron', protocol: 1, pickFiles: async () => [config.reference],
        pickDirectory: async () => null, notifyReady: async () => true,
        onNativeDrop: () => () => {}, takeDroppedFiles: () => [], appInfo: async () => ({}),
        legacyInfo: async () => ({ready: true}), openPath: async value => value};
    }, config);
    await page.goto(config.base);
    await page.locator('[data-view="replicate"]').click();
    await page.getByTestId('hypit-import-reference').click();
    await page.getByTestId('hypit-open-shot-workflow').click();
    await page.waitForFunction(() => !document.querySelector('[data-testid="auto-split-shots"]')?.disabled);
    await page.getByTestId('generate-shot-shot_001').click();
    await page.locator('textarea').fill('彩色测试图案，初次生成');
    await page.getByTestId('video-output-path').fill(path.join(lab, 'first-output.mp4'));
    await page.getByTestId('video-fee-confirm').check();
    const firstSubmit = page.waitForResponse(response => response.request().method() === 'POST' &&
      response.url().endsWith('/api/v1/video/gen'));
    await page.getByTestId('video-submit').click();
    const firstResponse = await firstSubmit;
    assert.equal(firstResponse.status(), 200);
    report.first = await firstResponse.json();
    report.submissions.push(firstResponse.request().postDataJSON());
    await page.getByTestId('video-output').waitFor({timeout: 45000});
    await page.locator('textarea').fill('彩色测试图案，再次生成');
    await page.getByTestId('video-output-path').fill(path.join(lab, 'second-output.mp4'));
    await page.getByTestId('video-fee-confirm').check();
    const savedState = () => page.evaluate(() => ({
      target: JSON.parse(localStorage.getItem('jiuri_video_generation_target_v1')),
      job: localStorage.getItem('jiuri_video_generation_job'),
      draft: JSON.parse(localStorage.getItem('jiuri_replicate_draft_v1')),
    }));
    report.before = await savedState();
    if (verifyStorageFailure) {
      await page.evaluate(() => {
        const set = Storage.prototype.setItem;
        const remove = Storage.prototype.removeItem;
        Storage.prototype.setItem = function(key, value) {
          if (key === 'jiuri_video_generation_job') throw new DOMException('Storage full', 'QuotaExceededError');
          return set.call(this, key, value);
        };
        Storage.prototype.removeItem = function(key) {
          if (key === 'jiuri_video_generation_pending') throw new DOMException('Storage unavailable', 'SecurityError');
          return remove.call(this, key);
        };
      });
    }
    let releaseCapability;
    let started = false;
    let routeError;
    const gate = new Promise(resolve => { releaseCapability = resolve; });
    await page.route('**/api/v1/video/capability**', async route => {
      try {
        const response = await route.fetch();
        assert.equal(response.status(), 200);
        started = true;
        await gate;
        await route.fulfill({response});
      } catch (error) { routeError = error; await route.abort().catch(() => {}); }
    }, {times: 1});
    const nextSubmit = page.waitForResponse(response => response.request().method() === 'POST' &&
      response.url().endsWith('/api/v1/video/gen'));
    try {
      await page.getByTestId('video-submit').click();
      await poll(() => { if (routeError) throw routeError; return started; });
      const apply = page.getByTestId('video-apply-shot');
      const importButton = page.getByRole('button', {name: '导入素材库并预览', exact: true});
      assert.equal(await apply.isDisabled(), true);
      assert.equal(await importButton.isDisabled(), true);
      report.during = await savedState();
      assert.deepEqual(report.during, report.before);
      await apply.scrollIntoViewIfNeeded();
      await page.screenshot({path: path.join(lab, 'video-resubmit-pending.png')});
    } finally { releaseCapability(); }
    const nextResponse = await nextSubmit;
    assert.equal(nextResponse.status(), 200);
    report.second = await nextResponse.json();
    report.submissions.push(nextResponse.request().postDataJSON());
    if (verifyStorageFailure) {
      await page.locator('.toast-warning').waitFor();
      report.storageWarning = await page.locator('.toast-warning').innerText();
      assert.match(report.storageWarning, /保存|恢复/);
    }
    assert.notEqual(report.first.job_id, report.second.job_id);
    assert.notEqual(report.submissions[0].client_request_id, report.submissions[1].client_request_id);
    await page.getByTestId('video-output').waitFor({timeout: 45000});
    await poll(() => page.getByTestId('video-output').innerText().then(text => text.includes('second-output.mp4')));
    report.afterSubmit = await savedState();
    if (verifyStorageFailure) {
      report.storageFailure = await page.evaluate(() => ({
        savedJob: localStorage.getItem('jiuri_video_generation_job'),
        savedPending: JSON.parse(localStorage.getItem('jiuri_video_generation_pending')),
        text: document.body.innerText,
      }));
      assert.equal(report.storageFailure.savedJob, null);
      assert.equal(report.storageFailure.savedPending, null);
      assert.match(report.storageFailure.text, /本地|保存/);
      assert.ok(!report.storageFailure.text.includes('提交结果待核查'));
    }
    assert.deepEqual(report.afterSubmit.target, report.before.target);
    assert.ok(report.afterSubmit.draft.shots.every(shot => !shot.source_asset_id));
    await page.getByTestId('video-apply-shot').click();
    await page.getByTestId('replicate-quick-mode').waitFor();
    report.afterApply = await savedState();
    assert.ok(report.afterApply.draft.shots[0].source_asset_id);
    assert.equal(report.afterApply.draft.shots[1].source_asset_id, '');
    assert.equal(report.afterApply.target, null);
    report.generatedAsset = await page.evaluate(async id => {
      const response = await fetch('/api/v1/assets/' + id, {headers: {
        Authorization: 'Bearer ' + window.__JIURI_BOOTSTRAP__.sessionToken}});
      if (!response.ok) throw new Error('Generated asset: ' + response.status);
      return response.json();
    }, report.afterApply.draft.shots[0].source_asset_id);
    assert.equal(report.generatedAsset.path, path.join(lab, 'second-output.mp4'));
    await page.screenshot({path: path.join(lab, 'video-resubmit-original-shot-filled.png')});
    assert.deepEqual(report.errors, []);
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    if (page) {
      report.body = await page.locator('body').innerText().catch(() => '');
      await page.screenshot({path: path.join(lab, 'video-resubmit-failure.png')}).catch(() => {});
    }
    throw error;
  } finally {
    fs.writeFileSync(path.join(lab, 'video-resubmit-ui.json'), JSON.stringify(report, null, 2));
    if (browser) await browser.close();
  }
})().then(() => console.log(JSON.stringify({ok: true, modelTasks: 2, paidCalls: 0})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
