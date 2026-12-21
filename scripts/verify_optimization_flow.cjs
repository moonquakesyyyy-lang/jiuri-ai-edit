'use strict';
const {chromium} = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const lab = process.env.JIURI_VERIFY_LAB || path.join(root, 'docs/evidence/optimization-20261110');
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const report = {ok: false, modelMode: 'local-controlled',
  analysisMode: config.localVlm ? 'real-runner-local-vlm' : config.realAnalysis ? 'real-offline' : 'local-controlled',
  screenshots: [], requests: [], errors: []};
let browser;

(async () => {
  try {
    browser = await chromium.launch({executablePath: config.browser, headless: true});
    const page = await browser.newPage({viewport: {width: 1340, height: 954}});
    page.on('pageerror', error => report.errors.push(error.message));
    await page.route('**/*', route => {
      const host = new URL(route.request().url()).hostname;
      if (!['127.0.0.1', 'localhost'].includes(host)) {
        report.errors.push('External browser request: ' + host);
        return route.abort();
      }
      return route.continue();
    });
    await page.addInitScript(({reference}) => {
      window.jiuriDesktop = {
        host: 'electron', protocol: 1, pickFiles: async () => [reference],
        pickDirectory: async () => null, notifyReady: async () => true,
        onNativeDrop: () => () => {}, takeDroppedFiles: () => [],
        appInfo: async () => ({}), legacyInfo: async () => ({ready: true}),
        openPath: async p => p, minimize: async () => true,
        toggleMaximize: async () => true, close: async () => true,
      };
    }, config);
    await page.goto(config.base);
    await page.waitForFunction(() => window.__JIURI_BOOTSTRAP__?.sessionToken);
    const api = async route => page.evaluate(async route => {
      const res = await fetch('/api/v1' + route, {headers: {Authorization: 'Bearer ' + window.__JIURI_BOOTSTRAP__.sessionToken}});
      if (!res.ok) throw new Error(route + ': ' + res.status);
      return res.json();
    }, route);
    const shot = page.locator('.shot-row').first();
    const screenshot = async name => {
      await page.screenshot({path: path.join(lab, name + '.png')});
      report.screenshots.push(name + '.png');
    };
    const reachable = async locator => {
      await locator.scrollIntoViewIfNeeded();
      await locator.click({trial: true});
      const box = await locator.boundingBox();
      assert.ok(box && box.x >= 0 && box.x + box.width <= page.viewportSize().width + 1, JSON.stringify(box));
    };
    await page.locator('button.nav-item').filter({hasText: '爆款复刻'}).click();
    await page.getByTestId('hypit-import-reference').click();
    await page.getByTestId('hypit-open-shot-workflow').waitFor();
    await page.getByTestId('hypit-open-shot-workflow').click();
    await page.getByTestId('replicate-quick-mode').waitFor();
    await page.getByTestId('generate-shot-shot_001').waitFor();
    const detecting = page.getByTestId('auto-split-shots');
    await detecting.waitFor();
    await page.waitForFunction(() => !document.querySelector('[data-testid="auto-split-shots"]')?.disabled);
    await page.getByTestId('analysis-entry').click();
    if (config.localVlm) {
      await page.getByTestId('analysis-offline-only').uncheck();
      await page.getByTestId('analysis-vlm-toggle').check();
      await page.getByTestId('analysis-visual-fee-confirm').check();
    }
    await page.getByTestId('analysis-start').click();
    await page.getByTestId('analysis-select-pending').waitFor();
    if (config.vlmPrompts) {
      assert.match(await page.getByTestId('analysis-shot-description').first().innerText(), /桌面上的书本缓慢翻页/);
      await page.getByTestId('analysis-shot-video-prompt').first().locator('summary').click();
      assert.match(await page.getByTestId('analysis-shot-video-prompt').first().innerText(), /镜头缓慢推进/);
      await screenshot('analysis-prompts');
    }
    if (config.realAnalysis) {
      const analyses = (await api('/analyses')).analyses;
      report.analysis = await api('/analyses/' + analyses[0].analysis_id + '/result');
      report.analysisLog = await api('/analyses/' + analyses[0].analysis_id + '/log');
      assert.equal(report.analysis.shots.length, 2);
      assert.ok(report.analysis.shots.every(item => item.preview?.urls?.first));
      assert.ok(report.analysis.degradations.some(item => item.code === 'FACE_MODEL_UNAVAILABLE'));
      assert.ok(!report.analysis.degradations.some(item => item.code === 'FACE_MODEL_DOWNLOADED'));
      assert.match(report.analysisLog.log, config.localVlm
        ? /Local verification: external network blocked/ : /Offline analysis: network access disabled/);
    }
    await page.getByTestId('analysis-select-pending').click();
    await page.getByTestId('analysis-confirm').click();
    await page.getByTestId('analysis-adopt').click();
    await page.getByTestId('analysis-undo-adopt').waitFor();
    await page.getByTestId('generate-shot-shot_001').click();
    await page.getByTestId('video-draft-note').waitFor();
    if (config.localVlm) {
      assert.match(await page.locator('textarea').inputValue(), /彩色测试图案缓慢移动/);
      assert.match(await page.getByTestId('video-draft-note').innerText(), /本镜复刻提示词/);
    } else if (config.realAnalysis) {
      assert.equal(await page.locator('textarea').inputValue(), '');
      assert.match(await page.getByTestId('video-draft-note').innerText(), /未提供主体与动作/);
      await page.getByTestId('video-fee-confirm').check();
      assert.equal(await page.getByTestId('video-submit').isDisabled(), true);
      await page.locator('textarea').fill(config.manualPrompt);
    } else {
      assert.match(await page.locator('textarea').inputValue(), /桌面上的书本缓慢翻页/);
    }
    await page.getByTestId('video-reference-frame').click();
    await page.waitForFunction(() => document.querySelector('select.field-select')?.value === 'i2v');
    if (config.generateAllShots) {
      await page.waitForFunction(() => document.querySelector('[data-testid="video-frame-preview"]')?.naturalWidth > 0);
      assert.equal(await page.getByTestId('video-aspect').inputValue(), '');
      await screenshot('reference-frame-preview');
    }
    for (const width of [748, 960, 1340]) {
      await page.setViewportSize({width, height: 768});
      await reachable(page.getByTestId('video-reference-frame'));
      await page.getByTestId('video-fee-confirm').check();
      await reachable(page.getByTestId('video-submit'));
      await screenshot('video-generation-' + width);
    }
    const generationRequest = page.waitForResponse(res => res.url().endsWith('/api/v1/video/gen') && res.request().method() === 'POST');
    await page.getByTestId('video-submit').click();
    const genResponse = await generationRequest;
    report.requests.push(genResponse.request().postDataJSON());
    assert.equal(genResponse.status(), 200);
    report.videoJob = (await genResponse.json()).job_id;
    await page.getByTestId('video-output').waitFor({timeout: 45000});
    await page.getByRole('button', {name: '导入素材库并预览', exact: true}).click();
    await page.locator('[data-testid="video-output"] video').waitFor();
    await page.waitForFunction(() => document.querySelector('[data-testid="video-output"] video')?.readyState >= 2);
    report.generatedVideo = await page.locator('[data-testid="video-output"] video').evaluate(v => ({duration: v.duration, width: v.videoWidth, height: v.videoHeight}));
    await page.getByTestId('video-apply-shot').click();
    await page.getByTestId('replicate-quick-mode').waitFor();
    assert.ok(await shot.locator('.source-section select').inputValue());
    const rows = page.locator('.shot-row');
    const generatedId = await shot.locator('.source-section select').inputValue();
    report.generatedAssets = [generatedId];
    if (config.generateAllShots) {
      const count = await rows.count();
      for (let index = 1; index < count; index++) {
        await rows.nth(index).getByRole('button', {name: '生成本镜素材', exact: true}).click();
        await page.getByTestId('video-draft-note').waitFor();
        assert.equal(await page.getByTestId('video-fee-confirm').isChecked(), false);
        await page.getByTestId('video-reference-frame').click();
        await page.waitForFunction(() => document.querySelector('[data-testid="video-frame-preview"]')?.naturalWidth > 0);
        await page.locator('textarea').fill(config.manualPrompt + '，分镜' + (index + 1));
        await page.getByTestId('video-fee-confirm').check();
        const responsePromise = page.waitForResponse(res => res.url().endsWith('/api/v1/video/gen') && res.request().method() === 'POST');
        await page.getByTestId('video-submit').click();
        const nextResponse = await responsePromise;
        assert.equal(nextResponse.status(), 200);
        report.requests.push(nextResponse.request().postDataJSON());
        await page.getByTestId('video-output').waitFor({timeout: 45000});
        await page.getByTestId('video-apply-shot').click();
        await page.getByTestId('replicate-quick-mode').waitFor();
        const assetId = await rows.nth(index).locator('.source-section select').inputValue();
        assert.ok(assetId && !report.generatedAssets.includes(assetId));
        report.generatedAssets.push(assetId);
        assert.equal(await rows.first().locator('.source-section select').inputValue(), generatedId);
      }
    } else {
      for (let index = 1; index < await rows.count(); index++) {
        await rows.nth(index).locator('.source-section select').selectOption(generatedId);
      }
    }
    for (const width of [748, 960]) {
      await page.setViewportSize({width, height: 768});
      await reachable(page.getByTestId('generate-shot-shot_001'));
      await reachable(page.getByRole('button', {name: '提交逐镜复刻渲染', exact: true}));
      await screenshot('replicate-ready-' + width);
    }
    const taskCreated = page.waitForResponse(res => res.url().endsWith('/api/v1/tasks') && res.request().method() === 'POST');
    await page.getByRole('button', {name: '提交逐镜复刻渲染', exact: true}).click();
    const response = await taskCreated;
    assert.equal(response.status(), 201);
    report.requests.push(response.request().postDataJSON());
    report.replicateTask = (await response.json()).task_id;
    await page.getByRole('button', {name: '播放预览', exact: true}).first().waitFor({timeout: 60000});
    await page.getByRole('button', {name: '播放预览', exact: true}).first().click();
    await page.waitForFunction(() => [...document.querySelectorAll('video')].some(v => v.readyState >= 2 && v.videoWidth > 0));
    report.replicate = await api('/tasks/' + report.replicateTask);
    assert.equal(report.replicate.state, 'succeeded');
    await screenshot('replicate-export-preview');
    await page.keyboard.press('Escape');
    await page.setViewportSize({width: 1340, height: 954});
    await page.locator('button.nav-item').filter({hasText: 'Agent 对话'}).click();
    await page.getByTestId('new-session').click();
    await page.getByPlaceholder('素材目录（真实路径）').fill(config.materials);
    await page.getByRole('button', {name: '读取素材', exact: true}).click();
    await page.waitForFunction(() => document.querySelector('.material-row')?.textContent.includes('2 个素材') ||
      [...document.querySelectorAll('.hint')].some(el => el.textContent.includes('2 个素材')));
    await page.getByTestId('agent-message-input').fill('选清晰的素材，避开黑场，生成2秒方案');
    const messageSent = page.waitForResponse(res => /agent\/sessions\/[^/]+\/messages$/.test(res.url()) && res.request().method() === 'POST');
    await page.getByRole('button', {name: '发送', exact: true}).click();
    const sent = await messageSent;
    report.agentSession = new URL(sent.url()).pathname.split('/')[5];
    await page.locator('.shots tbody tr').waitFor({timeout: 30000});
    assert.match(await page.locator('.tool-card').allTextContents().then(items => items.join(' ')), /画质/);
    const row = page.locator('.shots tbody tr').first();
    await row.locator('input').nth(0).fill('0.5');
    await row.locator('input').nth(1).fill('2.5');
    await row.getByRole('button', {name: '应用', exact: true}).click();
    for (const width of [748, 960, 1340]) {
      await page.setViewportSize({width, height: 768});
      await reachable(page.getByRole('button', {name: '渲染前 10 秒预览', exact: true}));
      await reachable(page.getByRole('button', {name: '开始制作（需确认）', exact: true}));
      await screenshot('agent-plan-' + width);
    }
    await page.getByRole('button', {name: '渲染前 10 秒预览', exact: true}).click();
    await page.getByTestId('execution-result').first().waitFor({timeout: 45000});
    await page.getByRole('button', {name: '开始制作（需确认）', exact: true}).click();
    await page.getByRole('button', {name: '确认执行', exact: true}).click();
    await page.waitForFunction(() => [...document.querySelectorAll('[data-testid="execution-result"]')].some(el => el.textContent.includes('成片')),
      {timeout: 45000});
    const results = page.getByTestId('execution-result');
    assert.equal(await results.count(), 2);
    await results.last().getByTestId('result-preview').click();
    await page.waitForFunction(() => [...document.querySelectorAll('video')].some(v => v.readyState >= 2 && v.videoWidth > 0));
    report.agent = await api('/agent/sessions/' + report.agentSession);
    const events = (await api('/agent/sessions/' + report.agentSession + '/events?after_seq=0')).events;
    report.agentEvents = events;
    const taskIds = new Set(events.filter(event => event.type === 'execution_result').map(event => event.payload.task_id));
    report.agentTasks = (await api('/tasks')).tasks.filter(task => taskIds.has(task.task_id));
    assert.equal(report.agentTasks.length, 2);
    await screenshot('agent-export-preview');
    await page.keyboard.press('Escape');
    await page.reload();
    await page.locator('button.nav-item').filter({hasText: 'Agent 对话'}).click();
    await page.locator('.shots tbody tr').waitFor({timeout: 30000});
    await page.waitForFunction(() => document.querySelectorAll('[data-testid="execution-result"]').length === 2);
    const recoveredRow = page.locator('.shots tbody tr').first();
    assert.equal(await recoveredRow.locator('input').nth(0).inputValue(), '0.5');
    assert.equal(await recoveredRow.locator('input').nth(1).inputValue(), '2.5');
    assert.match(await page.locator('.chat-head').innerText(), new RegExp(report.agentSession));
    await page.getByTestId('execution-result').last().getByTestId('result-preview').click();
    await page.waitForFunction(() => [...document.querySelectorAll('video')].some(video => video.readyState >= 2));
    report.agentRecovered = true;
    await screenshot('agent-recovered-preview');
    assert.equal(report.errors.length, 0, report.errors.join('\n'));
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    if (browser) {
      const pages = browser.contexts().flatMap(context => context.pages());
      if (pages[0]) {
        await pages[0].screenshot({path: path.join(lab, 'failure.png')}).catch(() => {});
        report.body = await pages[0].locator('body').innerText().catch(() => '');
      }
    }
    throw error;
  } finally {
    fs.writeFileSync(path.join(lab, 'ui-flow.json'), JSON.stringify(report, null, 2));
    if (browser) await browser.close();
  }
})().then(() => console.log(JSON.stringify({ok: true, replicateTask: report.replicateTask, agentSession: report.agentSession})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
