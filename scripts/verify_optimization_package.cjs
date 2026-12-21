'use strict';
const {_electron} = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const lab = process.env.JIURI_VERIFY_LAB;
const executablePath = process.env.JIURI_APP_EXE;
assert.ok(lab && executablePath);
assert.ok(!fs.existsSync(lab), 'Use a new evidence directory');
fs.mkdirSync(lab, {recursive: true});
const report = {ok: false, executablePath, mode: process.env.JIURI_COMPAT_MODE === '1' ? 'compat' : 'normal',
  paidCalls: 0, errors: [], network: [], screenshots: []};
const reference = path.join(root, 'docs/evidence/optimization-20261110/frozen-flow/参考 视频.mp4');
const sourcePath = path.join(root, 'docs/evidence/optimization-20261110/frozen-flow/materials/主体画面.mp4');
const providerFile = process.env.JIURI_VERIFY_PROVIDER;
const provider = providerFile ? JSON.parse(fs.readFileSync(providerFile, 'utf8')) : null;
const verifyImportBinding = process.env.JIURI_VERIFY_IMPORT_BINDING === '1';
let app;
async function poll(check, timeout = 180000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await check()) return;
    await new Promise(resolve => setTimeout(resolve, 250));
  }
  throw new Error('Timed out waiting for asynchronous product state');
}
(async () => {
  try {
    const env = {...process.env, JIURI_UPDATE_DISABLE: '1', JIURI_SHELL_HEADLESS: '1',
      ELECTRON_DISABLE_CRASH_REPORTER: '1'};
    delete env.ELECTRON_RUN_AS_NODE;
    delete env.JIURI_NO_LEGACY;
    const args = ['--data-dir=' + path.join(lab, 'data')];
    if (report.mode === 'compat') args.push('--compat-mode');
    app = await _electron.launch({executablePath, args, cwd: path.dirname(executablePath), env, timeout: 90000});
    const page = await app.firstWindow({timeout: 90000});
    page.setDefaultTimeout(30000);
    page.on('pageerror', error => report.errors.push(error.message));
    await page.route('**/*', route => {
      const host = new URL(route.request().url()).hostname;
      if (!['127.0.0.1', 'localhost'].includes(host)) {
        report.network.push(host);
        return route.abort();
      }
      return route.continue();
    });
    await page.waitForFunction(() => window.__JIURI_BOOTSTRAP__?.sessionToken);
    const api = route => page.evaluate(async route => {
      const bootstrap = window.__JIURI_BOOTSTRAP__;
      const response = await fetch(bootstrap.apiBaseUrl + '/api/v1' + route,
        {headers: {Authorization: 'Bearer ' + bootstrap.sessionToken}});
      if (!response.ok) throw new Error(route + ': ' + response.status);
      return response.json();
    }, route);
    report.bootstrap = await page.evaluate(() => ({...window.__JIURI_BOOTSTRAP__, sessionToken: '<redacted>'}));
    await app.evaluate(({dialog}, reference) => {
      dialog.showOpenDialog = async () => ({canceled: false, filePaths: [reference]});
    }, reference);
    await poll(() => page.evaluate(async () => {
      const info = await window.jiuriDesktop.legacyInfo();
      return info.ready === true && info.state === 'ready';
    }));
    report.legacyReady = true;
    const summarizeLegacy = info => Object.fromEntries(['ready', 'state', 'engineOrigin', 'baseUrl',
      'sourceVersion', 'moduleCount', 'error'].filter(key => key in info).map(key => [key, info[key]]));
    report.legacyAtReady = summarizeLegacy(await page.evaluate(() => window.jiuriDesktop.legacyInfo()));
    report.legacyApiAtReady = summarizeLegacy(await api('/legacy/status'));
    assert.equal(report.legacyAtReady.ready, true);
    assert.equal(report.legacyApiAtReady.ready, true);
    if (provider) {
      assert.ok(/^http:\/\/127\.0\.0\.1:\d+$/.test(provider.base));
      await page.locator('[data-view="settings"]').click();
      await page.getByTestId('hub-uses').waitFor();
      const addProvider = async (name, protocol, base) => {
        await page.getByTestId('hub-add-provider').click();
        const id = await page.getByTestId('hub-field-id').inputValue();
        await page.getByTestId('hub-field-name').fill(name);
        await page.getByTestId('hub-field-protocol').selectOption(protocol);
        await page.getByTestId('hub-field-base').fill(base);
        await page.getByTestId('hub-field-key').fill('local-package-verification');
        return id;
      };
      const chatProvider = await addProvider('本机验收对话', 'openai', provider.base + '/v1');
      const videoProvider = await addProvider('本机验收视频', 'minimax', provider.base);
      await page.getByTestId('hub-nav-uses').click();
      for (const [use, id, model] of [['chat', chatProvider, 'package-local-chat'],
        ...['video_t2v', 'video_i2v', 'video_r2v'].map(use => [use, videoProvider, 'package-local-video'])]) {
        await page.getByTestId('hub-use-' + use).getByTestId('hub-use-provider').selectOption(id);
        await page.getByTestId('hub-use-' + use).getByTestId('hub-use-model').fill(model);
      }
      report.legacyBeforeSave = summarizeLegacy(await api('/legacy/status'));
      const modelSave = page.waitForResponse(response => response.request().method() === 'PUT' &&
        response.url().endsWith('/api/v1/settings/models'));
      await page.getByTestId('hub-save').click();
      const modelSaved = await modelSave;
      report.modelSave = {status: modelSaved.status(), body: await modelSaved.json()};
      assert.equal(modelSaved.status(), 200, JSON.stringify(report.modelSave.body));
      await page.getByTestId('hub-message').filter({hasText: '已保存，并已写入剪辑引擎'}).waitFor();
      report.modelMode = 'package-local-controlled-http';
    }
    await page.locator('[data-view="replicate"]').click();
    await page.getByTestId('hypit-import-reference').click();
    await page.getByTestId('hypit-open-shot-workflow').click();
    await page.waitForFunction(() => !document.querySelector('[data-testid="auto-split-shots"]')?.disabled);
    await page.getByTestId('analysis-entry').click();
    assert.equal(await page.getByTestId('analysis-offline-only').isChecked(), true);
    const started = page.waitForResponse(response => response.request().method() === 'POST' &&
      /\/api\/v1\/analyses$/.test(response.url()));
    await page.getByTestId('analysis-start').click();
    const analysisResponse = await started;
    assert.equal(analysisResponse.status(), 200);
    report.analysis = await analysisResponse.json();
    await page.getByTestId('analysis-select-pending').waitFor({timeout: 120000});
    await page.getByTestId('analysis-select-pending').click();
    await page.getByTestId('analysis-confirm').click();
    await page.getByTestId('analysis-adopt').click();
    await page.getByTestId('analysis-undo-adopt').waitFor();
    report.shots = await page.locator('.shot-row').count();
    assert.equal(report.shots, 2);
    await page.getByTestId('generate-shot-shot_001').click();
    await page.getByTestId('video-reference-frame').click();
    await page.waitForFunction(() => document.querySelector('[data-testid="video-frame-preview"]')?.naturalWidth > 0);
    await page.locator('textarea').fill('书页翻动，镜头缓慢推进');
    await page.reload();
    await page.locator('[data-view="replicate"]').click();
    await page.getByTestId('replicate-resume-video').click();
    assert.equal(await page.locator('textarea').inputValue(), '书页翻动，镜头缓慢推进');
    assert.equal(await page.getByTestId('video-fee-confirm').isChecked(), false);
    if (provider) {
      report.generatedAssets = [];
      report.videoRequests = [];
      report.explicitResolutionPresent = true;
      report.explicitVideoParameters = [];
      const waitVideoCapability = () => page.waitForFunction(() => {
        const summary = document.querySelector('[data-testid="video-model-summary"]');
        const fee = document.querySelector('[data-testid="video-fee-confirm"]');
        return summary?.textContent.includes('当前模型可用') && fee && !fee.disabled;
      }, null, {timeout: 90000});
      for (let index = 0; index < 2; index++) {
        if (index > 0) {
          await page.getByTestId('generate-shot-shot_002').click();
          await page.getByTestId('video-reference-frame').click();
          await page.waitForFunction(() => document.querySelector('[data-testid="video-frame-preview"]')?.naturalWidth > 0);
          await page.locator('textarea').fill('彩色测试图案缓慢移动，分镜二');
        }
        await page.getByTestId('video-output-path').fill(path.join(lab, 'generated-' + index + '.mp4'));
        await waitVideoCapability();
        const resolution = page.getByTestId('video-resolution');
        const resolutionControl = await resolution.evaluate(element => element.tagName.toLowerCase());
        const resolutionChanged = await resolution.inputValue() !== '1080P';
        const capabilityRefresh = resolutionChanged ? page.waitForResponse(response => {
          const url = new URL(response.url());
          return response.request().method() === 'GET' && url.pathname.endsWith('/video/capability') &&
            url.searchParams.get('kind') === 'i2v' && url.searchParams.get('resolution') === '1080P';
        }) : null;
        if (resolutionControl === 'select') await resolution.selectOption('1080P');
        else await resolution.fill('1080P');
        await page.getByTestId('video-duration').fill('6');
        if (capabilityRefresh) assert.equal((await capabilityRefresh).status(), 200);
        await waitVideoCapability();
        await page.waitForFunction(() =>
          document.querySelector('[data-testid="video-resolution"]')?.value === '1080P' &&
          document.querySelector('[data-testid="video-duration"]')?.value === '6' &&
          !document.querySelector('[data-testid="video-resolution-error"]') &&
          !document.querySelector('[data-testid="video-duration-error"]'));
        const capability = await page.getByTestId('video-model-summary').evaluate(element =>
          JSON.parse(element.closest('.sub-card').querySelector('.json-pre').textContent));
        assert.equal(capability.ready, true);
        assert.equal(capability.model, 'package-local-video');
        assert.match(capability.provider_signature, /^[a-f0-9]{64}$/);
        report.explicitVideoParameters.push({shot_id: 'shot_00' + (index + 1),
          resolution: await resolution.inputValue(),
          duration: Number(await page.getByTestId('video-duration').inputValue()),
          provider_signature: capability.provider_signature, resolution_control: resolutionControl});
        await page.getByTestId('video-fee-confirm').check();
        await page.waitForFunction(() =>
          document.querySelector('[data-testid="video-fee-confirm"]')?.checked &&
          !document.querySelector('[data-testid="video-submit"]')?.disabled);
        const submitted = page.waitForResponse(response => response.request().method() === 'POST' &&
          response.url().endsWith('/api/v1/video/gen'));
        await page.getByTestId('video-submit').click();
        const generated = await submitted;
        assert.equal(generated.status(), 200);
        const request = generated.request().postDataJSON();
        assert.equal(request.resolution, '1080P');
        assert.equal(request.duration, 6);
        assert.equal(request.provider_signature, capability.provider_signature);
        report.videoRequests.push(request);
        await page.getByTestId('video-output').waitFor({timeout: 60000});
        if (verifyImportBinding && index === 0) {
          let releaseImport;
          let importStarted = false;
          let importError;
          const importGate = new Promise(resolve => { releaseImport = resolve; });
          await page.route('**/api/v1/assets/import', async route => {
            try {
              const response = await route.fetch();
              assert.equal(response.status(), 200);
              importStarted = true;
              await importGate;
              await route.fulfill({response});
            } catch (error) {
              importError = error;
              await route.abort().catch(() => {});
            }
          }, {times: 1});
          const beforeImport = await page.evaluate(() => ({
            target: JSON.parse(localStorage.getItem('jiuri_video_generation_target_v1')),
            job: localStorage.getItem('jiuri_video_generation_job'),
          }));
          assert.ok(beforeImport.target);
          assert.ok(beforeImport.job);
          try {
            await page.getByTestId('video-apply-shot').click();
            await poll(() => {
              if (importError) throw importError;
              return importStarted;
            }, 30000);
            await page.locator('[data-view="replicate"]').click();
            const nextShot = page.getByTestId('generate-shot-shot_002');
            await nextShot.waitFor();
            assert.equal(await nextShot.isDisabled(), true);
            const duringImport = await page.evaluate(() => ({
              target: JSON.parse(localStorage.getItem('jiuri_video_generation_target_v1')),
              job: localStorage.getItem('jiuri_video_generation_job'),
              draft: JSON.parse(localStorage.getItem('jiuri_replicate_draft_v1')),
            }));
            assert.deepEqual(duringImport.target, beforeImport.target);
            assert.equal(duringImport.job, beforeImport.job);
            assert.ok(duringImport.draft.shots.every(shot => !shot.source_asset_id));
            report.importBinding = {beforeImport, duringImport, nextShotDisabled: true};
            await nextShot.scrollIntoViewIfNeeded();
            await page.screenshot({path: path.join(lab, 'package-import-pending-original-target.png')});
            report.screenshots.push('package-import-pending-original-target.png');
          } finally {
            releaseImport();
          }
          await page.waitForFunction(() => {
            const draft = JSON.parse(localStorage.getItem('jiuri_replicate_draft_v1') || 'null');
            return draft?.shots[0].source_asset_id && !draft.shots[1].source_asset_id;
          });
          if (importError) throw importError;
          const nextShot = page.getByTestId('generate-shot-shot_002');
          await page.waitForFunction(() =>
            !document.querySelector('[data-testid="generate-shot-shot_002"]')?.disabled);
          assert.equal(await nextShot.isEnabled(), true);
          assert.equal(await page.evaluate(() => localStorage.getItem('jiuri_video_generation_target_v1')), null);
          report.importBinding.afterImport = await page.evaluate(() =>
            JSON.parse(localStorage.getItem('jiuri_replicate_draft_v1')));
          report.importBinding.nextShotEnabledAfterImport = true;
          report.importBinding.originalTargetClearedAfterApply = true;
          await nextShot.scrollIntoViewIfNeeded();
          await page.screenshot({path: path.join(lab, 'package-import-completed-original-mapping.png')});
          report.screenshots.push('package-import-completed-original-mapping.png');
        } else {
          await page.getByTestId('video-apply-shot').click();
        }
        await page.getByTestId('replicate-quick-mode').waitFor();
        const value = await page.locator('.shot-row .source-section select').nth(index).inputValue();
        assert.ok(value && !report.generatedAssets.includes(value));
        report.generatedAssets.push(value);
      }
      for (const key of ['client_request_id', 'image', 'out']) {
        assert.equal(new Set(report.videoRequests.map(request => request[key])).size, 2, key);
      }
    }
    await page.locator('[data-view="replicate"]').click();
    await app.evaluate(({dialog}, sourcePath) => {
      dialog.showOpenDialog = async () => ({canceled: false, filePaths: [sourcePath]});
    }, sourcePath);
    const directImport = await page.getByTestId('replicate-import-sources').count();
    if (directImport) {
      if (!provider) await page.getByTestId('replicate-source-empty').waitFor();
      await page.getByTestId('replicate-import-sources').click();
    } else {
      await page.locator('[data-view="mix"]').click();
      await page.getByTestId('header-import-videos').click();
      await page.locator('[data-view="replicate"]').click();
    }
    report.sourceImport = directImport ? 'mapping-page' : 'mix-page';
    await page.waitForFunction(sourcePath => [...document.querySelectorAll('.shot-row .source-section select option')]
      .some(option => option.textContent.includes(sourcePath)), path.basename(sourcePath, '.mp4'));
    if (!provider) {
      const source = await page.locator('.shot-row .source-section select').first().locator('option').nth(1).getAttribute('value');
      await page.getByTestId('bulk-source-asset').selectOption(source);
    } else {
      report.mappingAfterImport = await page.locator('.shot-row .source-section select')
        .evaluateAll(elements => elements.map(element => element.value));
      assert.deepEqual(report.mappingAfterImport, report.generatedAssets);
    }
    await page.locator('.dir-input').fill(path.join(lab, 'outputs'));
    const task = page.waitForResponse(response => response.url().endsWith('/api/v1/tasks') && response.request().method() === 'POST');
    await page.getByRole('button', {name: '提交逐镜复刻渲染', exact: true}).click();
    const created = await task;
    assert.equal(created.status(), 201);
    report.task = await created.json();
    await poll(async () => {
      const task = await api('/tasks/' + report.task.task_id);
      if (['failed', 'cancelled'].includes(task.state)) throw new Error(JSON.stringify(task.error));
      return task.state === 'succeeded';
    }, 60000);
    await page.getByRole('button', {name: '播放预览', exact: true}).first().waitFor({timeout: 60000});
    await page.getByRole('button', {name: '播放预览', exact: true}).first().click();
    await page.waitForFunction(() => [...document.querySelectorAll('video')].some(video => video.readyState >= 2 && video.videoWidth > 0));
    await page.screenshot({path: path.join(lab, 'package-render-preview.png')});
    report.screenshots.push('package-render-preview.png');
    report.completedTask = await api('/tasks/' + report.task.task_id);
    assert.equal(report.completedTask.state, 'succeeded');
    await page.keyboard.press('Escape');
    await poll(() => page.evaluate(async () => {
      const bootstrap = window.__JIURI_BOOTSTRAP__;
      const response = await fetch(bootstrap.apiBaseUrl + '/api/v1/settings',
        {headers: {Authorization: 'Bearer ' + bootstrap.sessionToken}});
      return response.ok;
    }));
    await page.locator('[data-view="settings"]').click();
    await page.getByPlaceholder('D:\\九日AI剪辑输出 (留空使用默认目录)').fill(path.join(lab, 'agent-outputs'));
    const savedSettings = page.waitForResponse(response => response.request().method() === 'PUT' &&
      response.url().endsWith('/api/v1/settings'));
    await page.getByTestId('system-save').click();
    const savedSystem = await savedSettings;
    assert.equal(savedSystem.status(), 200);
    report.savedSystem = await savedSystem.json();
    assert.equal(report.savedSystem.output_dir, path.join(lab, 'agent-outputs'));
    report.agentOutputSetting = report.savedSystem.output_dir;
    await page.locator('[data-view="agent-chat"]').click();
    await page.getByTestId('new-session').waitFor();
    await page.waitForFunction(() => /sess_/.test(document.querySelector('.chat-head')?.textContent || ''));
    report.agentSession = await page.locator('.chat-head p').innerText();
    await page.getByPlaceholder('素材目录（真实路径）').fill(path.dirname(sourcePath));
    await page.getByRole('button', {name: '读取素材', exact: true}).click();
    await page.waitForFunction(() => document.querySelector('.material-row')?.textContent.includes('2 个素材'));
    await page.getByTestId('agent-message-input').fill(provider
      ? '选清晰的素材，避开黑场，生成2秒逐镜方案' : '请按现有素材生成 2 秒逐镜方案');
    const sentPromise = page.waitForResponse(response => response.request().method() === 'POST' &&
      /agent\/sessions\/[^/]+\/messages$/.test(response.url()));
    await page.getByRole('button', {name: '发送', exact: true}).click();
    const sent = await sentPromise;
    assert.equal(sent.status(), 200);
    const sessionId = new URL(sent.url()).pathname.split('/')[5];
    assert.equal((await api('/agent/sessions/' + sessionId)).session.output_dir,
      report.agentOutputSetting);
    await page.locator('.shots tbody tr').waitFor();
    if (provider) {
      report.modelPlan = (await api('/agent/sessions/' + sessionId)).plan;
      assert.equal(report.modelPlan.generated_by, 'model');
      assert.match(report.modelPlan.shots[0].asset_name, /主体画面/);
    }
    const row = page.locator('.shots tbody tr').first();
    await row.locator('input').nth(0).fill('0.5');
    await row.locator('input').nth(1).fill('2.5');
    const retimedPromise = page.waitForResponse(response => response.request().method() === 'POST' &&
      /agent\/sessions\/[^/]+\/tools\/edit_shots$/.test(response.url()));
    await row.getByRole('button', {name: '应用', exact: true}).click();
    assert.equal((await retimedPromise).status(), 200);
    await page.waitForFunction(() => !document.querySelector('.shots tbody tr button')?.disabled);
    await page.waitForFunction(() => document.querySelector('.plan-head p')?.textContent.includes('v2'));
    const widthField = page.locator('.option-item').filter({has: page.locator('span', {hasText: /^宽$/})}).locator('input');
    const heightField = page.locator('.option-item').filter({has: page.locator('span', {hasText: /^高$/})}).locator('input');
    await widthField.fill('320');
    await heightField.fill('256');
    const patchedPromise = page.waitForResponse(response => response.request().method() === 'POST' &&
      /agent\/sessions\/[^/]+\/tools\/apply_plan_patch$/.test(response.url()));
    await page.getByRole('button', {name: '应用参数修改', exact: true}).click();
    assert.equal((await patchedPromise).status(), 200);
    await page.waitForFunction(() => document.querySelector('.plan-head p')?.textContent.includes('v3'));
    assert.equal((await api('/agent/sessions/' + sessionId)).plan.options.width, 320);
    assert.equal((await api('/agent/sessions/' + sessionId)).plan.options.height, 256);
    await page.getByRole('button', {name: '渲染前 10 秒预览', exact: true}).click();
    await page.getByTestId('execution-result').first().waitFor({timeout: 60000});
    assert.ok(!(await page.getByTestId('execution-result').first().innerText()).includes('失败'),
      await page.getByTestId('execution-result').first().innerText());
    await page.getByRole('button', {name: '开始制作（需确认）', exact: true}).click();
    await page.getByRole('button', {name: '确认执行', exact: true}).click();
    await page.waitForFunction(() => [...document.querySelectorAll('[data-testid="execution-result"]')]
      .some(element => element.textContent.includes('成片')), null, {timeout: 60000});
    await page.getByTestId('execution-result').last().getByTestId('result-preview').click();
    await page.waitForFunction(() => [...document.querySelectorAll('video')]
      .some(video => video.readyState >= 2 && video.videoWidth > 0));
    await page.screenshot({path: path.join(lab, 'package-agent-preview.png')});
    report.screenshots.push('package-agent-preview.png');
    const events = (await api('/agent/sessions/' + sessionId + '/events?after_seq=0')).events;
    report.agentEvents = events;
    const taskIds = new Set(events.filter(event => event.type === 'execution_result').map(event => event.payload.task_id));
    report.agentTasks = (await api('/tasks')).tasks.filter(task => taskIds.has(task.task_id));
    assert.equal(report.agentTasks.length, 2);
    assert.ok(report.agentTasks.every(task => task.state === 'succeeded'));
    report.agent = await api('/agent/sessions/' + sessionId);
    assert.equal(report.agent.plan.shots[0].source_start_seconds, 0.5);
    assert.equal(report.agent.plan.shots[0].source_end_seconds, 2.5);
    await page.keyboard.press('Escape');
    if (verifyImportBinding) {
      const bindingBefore = report.agent.session.task_binding;
      assert.ok(bindingBefore?.task_id);
      assert.equal(events.filter(event => event.type === 'execution_result' &&
        event.payload.task_id === bindingBefore.task_id).length, 1);
      const queryButton = page.getByTestId('observe-execution');
      await page.waitForFunction(() => {
        const button = document.querySelector('[data-testid="observe-execution"]');
        return button && !button.disabled;
      });
      await queryButton.scrollIntoViewIfNeeded();
      const queried = page.waitForResponse(response => response.request().method() === 'POST' &&
        response.url().endsWith('/api/v1/agent/sessions/' + sessionId + '/tools/observe_execution'));
      await queryButton.click();
      const queryResponse = await queried;
      assert.equal(queryResponse.status(), 200);
      const response = await queryResponse.json();
      assert.equal(response.ok, true);
      assert.equal(response.result.task_id, bindingBefore.task_id);
      assert.equal(response.result.observed, 'binding');
      assert.equal(response.result.state, 'succeeded');
      const bindingAfter = (await api('/agent/sessions/' + sessionId)).session.task_binding;
      assert.deepEqual(bindingAfter, bindingBefore);
      const queryEvents = (await api('/agent/sessions/' + sessionId + '/events?after_seq=0')).events;
      const resultEvents = queryEvents.filter(event => event.type === 'execution_result' &&
        event.payload.task_id === bindingBefore.task_id);
      assert.equal(resultEvents.length, 1);
      report.agentQuery = {response, bindingBefore, bindingAfter, resultEventCount: resultEvents.length,
        resultEvents};
      await queryButton.scrollIntoViewIfNeeded();
      await page.screenshot({path: path.join(lab, 'package-agent-query-progress.png')});
      report.screenshots.push('package-agent-query-progress.png');
    }
    await page.reload();
    await page.locator('[data-view="agent-chat"]').click();
    await page.waitForFunction(() => document.querySelectorAll('[data-testid="execution-result"]').length === 2);
    assert.equal(await page.locator('.shots tbody tr').first().locator('input').nth(0).inputValue(), '0.5');
    report.agentRecovered = true;
    if (verifyImportBinding) {
      const resultPreview = page.getByTestId('execution-result').last().getByTestId('result-preview');
      await resultPreview.scrollIntoViewIfNeeded();
      await resultPreview.click();
      await page.waitForFunction(() => [...document.querySelectorAll('[role="dialog"] video')]
        .some(video => video.readyState >= 2 && video.videoWidth > 0));
      report.agentQuery.reloadPlayback = await page.locator('[role="dialog"] video').evaluate(video => ({
        width: video.videoWidth, height: video.videoHeight, duration: video.duration,
      }));
      assert.equal(report.agentQuery.reloadPlayback.width, 320);
      assert.equal(report.agentQuery.reloadPlayback.height, 256);
      assert.ok(Math.abs(report.agentQuery.reloadPlayback.duration - 2) <= 0.15);
      const afterReload = await api('/agent/sessions/' + sessionId);
      assert.deepEqual(afterReload.session.task_binding, report.agentQuery.bindingBefore);
      const reloadEvents = (await api('/agent/sessions/' + sessionId + '/events?after_seq=0')).events;
      const resultEventCount = reloadEvents.filter(event => event.type === 'execution_result' &&
        event.payload.task_id === report.agentQuery.bindingBefore.task_id).length;
      assert.equal(resultEventCount, 1);
      report.agentQuery.reloadBinding = afterReload.session.task_binding;
      report.agentQuery.reloadResultEventCount = resultEventCount;
      await page.screenshot({path: path.join(lab, 'package-agent-reloaded-preview.png')});
      report.screenshots.push('package-agent-reloaded-preview.png');
      await page.keyboard.press('Escape');
    }
    assert.equal(report.errors.length, 0);
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    if (app) {
      const page = (await app.windows())[0];
      if (page) {
        report.body = await page.locator('body').innerText().catch(() => '');
        await page.screenshot({path: path.join(lab, 'failure.png')}).catch(() => {});
      }
    }
    throw error;
  } finally {
    if (app) await app.close().catch(() => {});
    fs.writeFileSync(path.join(lab, 'package-flow.json'), JSON.stringify(report, null, 2));
  }
})().then(() => console.log(JSON.stringify({ok: true, mode: report.mode, paidCalls: 0})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
