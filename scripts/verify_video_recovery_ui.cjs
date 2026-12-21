'use strict';
const {chromium} = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const lab = process.env.JIURI_VERIFY_LAB;
const verifyImportBinding = process.env.JIURI_VERIFY_IMPORT_BINDING === '1';
assert.ok(lab);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const report = {ok: false, errors: [], browserSubmissions: [], paidCalls: 0};
let browser;
(async () => {
  try {
    browser = await chromium.launch({executablePath: config.browser, headless: true});
    const page = await browser.newPage({viewport: {width: 960, height: 768}});
    page.on('pageerror', error => report.errors.push(error.message));
    await page.route('**/*', route => {
      const host = new URL(route.request().url()).hostname;
      assert.ok(['127.0.0.1', 'localhost'].includes(host), host);
      return route.continue();
    });
    await page.addInitScript(({reference}) => {
      window.jiuriDesktop = {host: 'electron', protocol: 1, pickFiles: async () => [reference],
        pickDirectory: async () => null, notifyReady: async () => true,
        onNativeDrop: () => () => {}, takeDroppedFiles: () => [], appInfo: async () => ({}),
        legacyInfo: async () => ({ready: true}), openPath: async p => p};
    }, config);
    await page.goto(config.base);
    await page.locator('[data-view="replicate"]').click();
    await page.getByTestId('hypit-import-reference').click();
    await page.getByTestId('hypit-open-shot-workflow').click();
    await page.waitForFunction(() => !document.querySelector('[data-testid="auto-split-shots"]')?.disabled);
    report.draft = await page.evaluate(() => JSON.parse(localStorage.getItem('jiuri_replicate_draft_v1')));
    assert.equal(report.draft.shots.length, 2);
    await page.getByTestId('generate-shot-shot_001').click();
    await page.locator('textarea').fill('彩色测试图案，连续镜头');
    if (config.resolutionConstraints) {
      await page.getByTestId('video-resolution').selectOption('1080P');
      await page.getByTestId('video-duration').fill('10');
      await page.getByTestId('video-duration-error').waitFor();
      assert.equal(await page.getByTestId('video-submit').isDisabled(), true);
      await page.getByTestId('video-use-supported-duration').click();
      assert.equal(await page.getByTestId('video-duration').inputValue(), '6');
      assert.equal(await page.getByTestId('video-fee-confirm').isChecked(), false);
      for (const width of [748, 1024, 1340]) {
        await page.setViewportSize({width, height: 800});
        await page.getByTestId('video-resolution').scrollIntoViewIfNeeded();
        const box = await page.getByTestId('video-resolution').boundingBox();
        assert.ok(box && box.width >= 100 && box.x >= 0 && box.x + box.width <= width);
        await page.screenshot({path: path.join(lab, `resolution-${width}.png`)});
      }
      report.resolutionExplicitlySelected = true;
    }
    if (config.durationConstraints) {
      await page.getByTestId('video-duration-error').waitFor();
      assert.equal(await page.getByTestId('video-submit').isDisabled(), true);
      await page.getByTestId('video-use-supported-duration').click();
      assert.equal(await page.getByTestId('video-duration').inputValue(), '6');
      assert.equal(await page.getByTestId('video-fee-confirm').isChecked(), false);
      report.durationExplicitlySelected = true;
    }
    await page.getByTestId('video-fee-confirm').check();
    await page.reload();
    await page.locator('[data-view="replicate"]').click();
    assert.equal(await page.getByTestId('replicate-resume-video').innerText(), '继续本镜生成');
    await page.getByTestId('replicate-resume-video').click();
    assert.equal(await page.locator('textarea').inputValue(), '彩色测试图案，连续镜头');
    if (config.resolutionConstraints) assert.equal(await page.getByTestId('video-resolution').inputValue(), '1080P');
    assert.equal(await page.getByTestId('video-fee-confirm').isChecked(), false);
    await page.getByTestId('video-fee-confirm').check();
    await page.route('**/api/v1/video/gen', async route => {
      report.browserSubmissions.push(route.request().postDataJSON());
      const response = await route.fetch();
      report.original = await response.json();
      assert.equal(response.status(), 200);
      await route.abort('connectionreset');
    }, {times: 1});
    await page.getByTestId('video-submit').click();
    await page.getByTestId('video-recover-submit').waitFor();
    await page.waitForFunction(() => document.querySelector('[data-testid="video-recover-submit"]')?.disabled === false);
    report.pending = await page.evaluate(() => JSON.parse(localStorage.getItem('jiuri_video_generation_pending')));
    assert.ok(report.pending.payload.client_request_id);
    await page.reload();
    await page.locator('[data-view="replicate"]').click();
    assert.equal(await page.getByTestId('replicate-resume-video').innerText(), '恢复视频生成提交');
    await page.getByTestId('replicate-resume-video').click();
    assert.match(await page.getByTestId('video-shot-target').innerText(), /shot_001/);
    assert.equal(await page.getByTestId('video-submit').isDisabled(), true);
    const recoveredPromise = page.waitForResponse(res => res.url().endsWith('/api/v1/video/gen') && res.request().method() === 'POST');
    await page.getByTestId('video-recover-submit').click();
    const recovered = await recoveredPromise;
    report.browserSubmissions.push(recovered.request().postDataJSON());
    report.recovered = await recovered.json();
    assert.equal(report.recovered.job_id, report.original.job_id);
    assert.equal(report.recovered.duplicate, true);
    assert.deepEqual(report.browserSubmissions[1], report.browserSubmissions[0]);
    if (config.resolutionConstraints) {
      assert.equal(report.browserSubmissions[0].resolution, '1080P');
      assert.equal(report.browserSubmissions[0].duration, 6);
    }
    await page.getByTestId('video-output').waitFor({timeout: 45000});
    await page.reload();
    await page.locator('[data-view="replicate"]').click();
    await page.getByTestId('replicate-resume-video').click();
    await page.getByTestId('video-output').waitFor({timeout: 45000});
    let appliedDuringImportCheck = false;
    if (verifyImportBinding) {
      let releaseImport;
      let markImportStarted;
      const importStarted = new Promise(resolve => { markImportStarted = resolve; });
      const importGate = new Promise(resolve => { releaseImport = resolve; });
      await page.route('**/api/v1/assets/import', async route => {
        const response = await route.fetch();
        assert.equal(response.status(), 200);
        markImportStarted();
        await importGate;
        await route.fulfill({response});
      }, {times: 1});
      const beforeImport = await page.evaluate(() => ({
        target: JSON.parse(localStorage.getItem('jiuri_video_generation_target_v1')),
        job: localStorage.getItem('jiuri_video_generation_job'),
      }));
      try {
        await page.getByTestId('video-apply-shot').click();
        await importStarted;
        await page.locator('[data-view="replicate"]').click();
        await page.getByTestId('generate-shot-shot_002').waitFor();
        assert.equal(await page.getByTestId('generate-shot-shot_002').isDisabled(), true);
        const duringImport = await page.evaluate(() => ({
          target: JSON.parse(localStorage.getItem('jiuri_video_generation_target_v1')),
          job: localStorage.getItem('jiuri_video_generation_job'),
          draft: JSON.parse(localStorage.getItem('jiuri_replicate_draft_v1')),
        }));
        assert.deepEqual(duringImport.target, beforeImport.target);
        assert.equal(duringImport.job, beforeImport.job);
        assert.ok(duringImport.draft.shots.every(shot => !shot.source_asset_id));
        await page.screenshot({path: path.join(lab, 'import-pending-original-target.png')});
        report.importBinding = {beforeImport, duringImport, nextShotDisabled: true};
      } finally {
        releaseImport();
      }
      await page.waitForFunction(() => {
        const draft = JSON.parse(localStorage.getItem('jiuri_replicate_draft_v1') || 'null');
        return draft?.shots[0].source_asset_id && !draft.shots[1].source_asset_id;
      });
      assert.equal(await page.getByTestId('generate-shot-shot_002').isEnabled(), true);
      assert.equal(await page.evaluate(() => localStorage.getItem('jiuri_video_generation_target_v1')), null);
      report.importBinding.afterImport = await page.evaluate(() =>
        JSON.parse(localStorage.getItem('jiuri_replicate_draft_v1')));
      report.importBinding.nextShotEnabledAfterImport = true;
      report.importBinding.originalTargetClearedAfterApply = true;
      appliedDuringImportCheck = true;
      await page.screenshot({path: path.join(lab, 'import-completed-original-mapping.png')});
      await page.getByTestId('replicate-resume-video').click();
    }
    await page.getByRole('button', {name: '导入素材库并预览', exact: true}).click();
    await page.waitForFunction(() => document.querySelector('[data-testid="video-output"] video')?.readyState >= 2);
    assert.equal(await page.evaluate(() => localStorage.getItem('jiuri_video_generation_pending')), null);
    assert.equal(report.errors.length, 0);
    await page.screenshot({path: path.join(lab, 'recovered-preview.png')});
    if (appliedDuringImportCheck) await page.locator('[data-view="replicate"]').click();
    else await page.getByTestId('video-apply-shot').click();
    await page.getByTestId('replicate-quick-mode').waitFor();
    const rows = page.locator('.shot-row');
    assert.equal(await rows.count(), report.draft.shots.length);
    const generatedId = await rows.first().locator('.source-section select').inputValue();
    assert.ok(generatedId);
    for (let index = 1; index < await rows.count(); index++) {
      await rows.nth(index).locator('.source-section select').selectOption(generatedId);
    }
    await page.reload();
    await page.locator('[data-view="replicate"]').click();
    await page.waitForFunction(() => [...document.querySelectorAll('.shot-row .source-section select')]
      .every(select => select.value && select.selectedOptions[0]?.textContent.trim() !== ''));
    const restored = await page.evaluate(() => JSON.parse(localStorage.getItem('jiuri_replicate_draft_v1')));
    report.restoredDraft = restored;
    assert.deepEqual(restored.shots.map(shot => [shot.reference_start_seconds, shot.reference_end_seconds]),
      report.draft.shots.map(shot => [shot.reference_start_seconds, shot.reference_end_seconds]));
    assert.ok(restored.shots.every(shot => shot.source_asset_id === generatedId));
    const rendered = page.waitForResponse(response => response.url().endsWith('/api/v1/tasks') && response.request().method() === 'POST');
    await page.getByRole('button', {name: '提交逐镜复刻渲染', exact: true}).click();
    const response = await rendered;
    assert.equal(response.status(), 201);
    report.replicateTask = (await response.json()).task_id;
    await page.getByRole('button', {name: '播放预览', exact: true}).first().waitFor({timeout: 45000});
    await page.getByRole('button', {name: '播放预览', exact: true}).first().click();
    await page.waitForFunction(() => [...document.querySelectorAll('video')].some(video => video.readyState >= 2));
    report.replicate = await page.evaluate(async id => {
      const response = await fetch('/api/v1/tasks/' + id, {headers: {
        Authorization: 'Bearer ' + window.__JIURI_BOOTSTRAP__.sessionToken}});
      if (!response.ok) throw new Error('Render result: ' + response.status);
      return response.json();
    }, report.replicateTask);
    assert.equal(report.replicate.state, 'succeeded');
    const hits = JSON.parse(fs.readFileSync(path.join(lab, 'provider-hits.json'), 'utf8'));
    report.modelSubmissions = hits.filter(hit => hit.method === 'POST' && hit.path === '/video_generation').length;
    assert.equal(report.modelSubmissions, 1);
    if (config.resolutionConstraints) {
      const submit = hits.find(hit => hit.method === 'POST' && hit.path === '/video_generation');
      assert.equal(submit.body.resolution, '1080P');
      assert.equal(submit.body.duration, 6);
      report.providerResolution = submit.body.resolution;
    }
    assert.equal(report.errors.length, 0);
    await page.screenshot({path: path.join(lab, 'recovered-render-preview.png')});
    report.ok = true;
  } finally {
    fs.writeFileSync(path.join(lab, 'recovery-ui.json'), JSON.stringify(report, null, 2));
    if (browser) await browser.close();
  }
})().then(() => console.log(JSON.stringify({ok: true, job: report.recovered.job_id})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
