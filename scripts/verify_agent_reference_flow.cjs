'use strict';
const {chromium, _electron} = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const lab = process.env.JIURI_VERIFY_LAB;
const packaged = Boolean(process.env.JIURI_APP_EXE);
const visionBase = process.env.JIURI_VERIFY_VISION_BASE;
if (visionBase) assert.match(visionBase, /^http:\/\/127\.0\.0\.1:\d+\/v1$/);
if (packaged) { assert.ok(!fs.existsSync(lab)); fs.mkdirSync(lab, {recursive: true}); }
const config = packaged ? {
  reference: path.resolve(__dirname, '../docs/evidence/optimization-20261110/frozen-flow/参考 视频.mp4'),
  manualPrompt: '书本翻页，镜头推进',
} : JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
if (process.env.JIURI_VERIFY_REFERENCE) config.reference = process.env.JIURI_VERIFY_REFERENCE;
const report = {ok: false, paidCalls: 0, errors: [], requests: [], screenshots: []};
let browser;
let page;
let app;

(async () => {
  try {
    if (packaged) {
      const executablePath = process.env.JIURI_APP_EXE;
      const env = {...process.env, JIURI_UPDATE_DISABLE: '1', JIURI_SHELL_HEADLESS: '1'};
      delete env.ELECTRON_RUN_AS_NODE;
      delete env.JIURI_NO_LEGACY;
      app = await _electron.launch({executablePath, cwd: path.dirname(executablePath),
        args: ['--data-dir=' + path.join(lab, 'data')], env, timeout: 90000});
      page = await app.firstWindow({timeout: 90000});
      await page.setViewportSize({width: 1440, height: 1000});
      report.mode = 'normal';
    } else {
      browser = await chromium.launch({executablePath: config.browser, headless: true});
      page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    }
    page.on('pageerror', error => report.errors.push(error.message));
    await page.route('**/*', route => {
      const host = new URL(route.request().url()).hostname;
      if (!['127.0.0.1', 'localhost'].includes(host)) {
        report.errors.push('External browser request: ' + host);
        return route.abort();
      }
      return route.continue();
    });
    if (!packaged) await page.goto(config.base);
    await page.getByTestId('agent-message-input').waitFor();
    const api = (route, body, method) => page.evaluate(async ({route, body, method}) => {
      const response = await fetch('/api/v1' + route, {
        method: method || (body === undefined ? 'GET' : 'POST'),
        headers: {Authorization: 'Bearer ' + window.__JIURI_BOOTSTRAP__.sessionToken,
          'Content-Type': 'application/json'}, body: body === undefined ? undefined : JSON.stringify(body)});
      if (!response.ok) throw Error(route + ': ' + response.status + ' ' + await response.text());
      return response.json();
    }, {route, body, method});
    if (packaged) {
      const provider = JSON.parse(fs.readFileSync(process.env.JIURI_VERIFY_PROVIDER, 'utf8'));
      const engineDeadline = Date.now() + 120000;
      let engineReady = false;
      while (Date.now() < engineDeadline) {
        const info = await page.evaluate(() => window.jiuriDesktop.legacyInfo());
        if (info.ready === true && info.state === 'ready') { engineReady = true; break; }
        assert.ok(!['degraded', 'disabled'].includes(info.state), JSON.stringify(info));
        await page.waitForTimeout(250);
      }
      assert.ok(engineReady, 'Engine startup timeout');
      report.legacy = await api('/legacy/status');
      report.desktopLegacy = await page.evaluate(() => window.jiuriDesktop.legacyInfo());
      report.desktopApp = await page.evaluate(() => window.jiuriDesktop.appInfo());
      report.pageUrl = page.url();
      assert.equal(report.legacy.ready, true, JSON.stringify({legacy: report.legacy,
        desktopLegacy: report.desktopLegacy, desktopApp: report.desktopApp, pageUrl: report.pageUrl}));
      report.bootstrap = await page.evaluate(() => ({...window.__JIURI_BOOTSTRAP__, sessionToken: '<redacted>'}));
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
      const chat = await addProvider('本机对话验收', 'openai', provider.base + '/v1');
      const video = await addProvider('本机视频验收', 'minimax', provider.base);
      const visual = process.env.JIURI_VERIFY_VISUAL_ONLY === '1'
        ? await addProvider('本机视觉验收', 'openai', visionBase || provider.base + '/visual') : null;
      await page.getByTestId('hub-nav-uses').click();
      for (const [use, id, model] of [['chat', chat, 'package-local-chat'],
        ...['video_t2v', 'video_i2v', 'video_r2v'].map(use => [use, video, 'package-local-video']),
        ...(visual ? [['vision', visual, process.env.JIURI_VERIFY_VISION_MODEL || 'package-local-vision']] : [])]) {
        await page.getByTestId('hub-use-' + use).getByTestId('hub-use-provider').selectOption(id);
        await page.getByTestId('hub-use-' + use).getByTestId('hub-use-model').fill(model);
      }
      const save = page.waitForResponse(response => response.request().method() === 'PUT' && response.url().endsWith('/api/v1/settings/models'));
      await page.getByTestId('hub-save').click();
      assert.equal((await save).status(), 200);
      await page.getByTestId('hub-message').filter({hasText: '已保存，并已写入剪辑引擎'}).waitFor();
      if (visual) await api('/settings', { vlm: { media: 'frames' } }, 'PUT');
      await page.locator('[data-view="agent-chat"]').click();
    }
    await page.waitForFunction(() => !document.querySelector('.chat-head p')?.textContent.includes('未创建'));
    const selection = await api('/agent/selection/agent');
    const sid = selection.session_id;
    assert.ok(sid);
    if (packaged) await api('/settings', {output_dir: path.join(lab, 'outputs')}, 'PUT');
    const sendTool = async (tool, args) => {
      const previous = (await api('/agent/sessions/' + sid + '/events')).latest_seq;
      const text = tool === 'analyze_reference' ? `请拆解参考片 ${args.reference_asset_id}`
        : `为参考片 ${args.analysis_id} 的 ${args.shot_id} 准备生成草稿，提示词：${args.prompt}`;
      await page.getByTestId('agent-message-input').fill(text);
      const reply = page.waitForResponse(response => response.url().endsWith('/messages') && response.request().method() === 'POST');
      await page.getByRole('button', {name: '发送', exact: true}).click();
      const run = await (await reply).json();
      let events;
      const deadline = Date.now() + 45000;
      do {
        events = (await api('/agent/sessions/' + sid + '/events?after_seq=' + previous)).events;
        if (events.some(event => event.run_id === run.run_id && ['run_finished', 'run_failed'].includes(event.type))) break;
        await page.waitForTimeout(100);
      } while (Date.now() < deadline);
      const current = events.filter(event => event.run_id === run.run_id);
      report.lastRun = current;
      assert.ok(current.some(event => event.type === 'agent_runtime' && event.payload.framework === 'smolagents'));
      assert.ok(!current.some(event => event.type === 'run_failed'), JSON.stringify(current));
      const result = current.find(event => event.type === 'tool_result' && event.payload.tool === tool);
      assert.ok(result?.payload.ok, JSON.stringify(current));
      return result.payload.result;
    };
    await api('/agent/sessions/' + sid + '/tools/inspect_materials', {args: {root: path.dirname(config.reference)}});
    const session = await api('/agent/sessions/' + sid);
    const reference = session.manifest.assets.find(item => item.name === path.basename(config.reference));
    assert.ok(reference);
    const started = await sendTool('analyze_reference', {reference_asset_id: reference.asset_id});
    report.analysisId = started.analysis.analysis_id;
    await page.getByTestId('open-reference-inline').last().click();
    const workspace = page.getByTestId('agent-reference-workspace');
    await workspace.waitFor();
    await workspace.getByTestId('analysis-select-pending').waitFor({timeout: 120000});
    if (process.env.JIURI_VERIFY_VISUAL_ONLY === '1') {
      await workspace.getByTestId('analysis-offline-only').uncheck();
      await workspace.getByTestId('analysis-vlm-toggle').check();
      assert.equal(await workspace.getByTestId('analysis-visual-fee-confirm').isChecked(), false);
      await workspace.getByTestId('analysis-visual-fee-confirm').check();
      const created = page.waitForResponse(r => r.url().endsWith('/api/v1/analyses') && r.request().method() === 'POST');
      await workspace.getByTestId('analysis-start').click();
      const response = await created;
      assert.equal(response.status(), 200);
      report.visualRequest = response.request().postDataJSON();
      const id = (await response.json()).analysis.analysis_id;
      let result;
      const deadline = Date.now() + (visionBase ? 720000 : 120000);
      while (Date.now() < deadline) {
        const meta = (await api('/analyses/' + id)).analysis;
        if (['succeeded', 'partial', 'failed'].includes(meta.state)) { result = await api('/analyses/' + id + '/result'); break; }
        await page.waitForTimeout(250);
      }
      assert.ok(result);
      report.analysisId = id;
      report.analysis = result;
      const count = process.env.JIURI_VERIFY_LOCAL_VLM_PARTIAL === '1' ? 1 : 2;
      assert.equal(result.analyzer.visual_coverage.observed_shots, count);
      assert.equal(result.analyzer.visual_coverage.total_shots, 2);
      assert.equal(result.shots.filter(s => s.confirmation_reasons.includes('no_visual_model')).length, 2-count);
      await page.waitForFunction(count => document.querySelector('[data-testid="analysis-visual-coverage"]')?.textContent.includes(`逐镜看图 ${count} / 2`), count);
      await workspace.getByTestId('sync-reference-to-agent').click();
      await page.waitForTimeout(500);
      const events = (await api('/agent/sessions/' + sid + '/events')).events;
      const observed = events.filter(e => e.type === 'tool_result' && e.payload.tool === 'observe_reference' && e.payload.result?.analysis?.analysis_id === id).at(-1);
      assert.ok(observed?.payload.ok, JSON.stringify(events));
      report.observed = observed.payload.result;
      assert.equal(report.observed.reference_summary.visual_coverage.observed_shots, count);
      if (process.env.JIURI_VERIFY_VLM_TEMPLATE_ECHO === '1') {
        for (const shot of result.shots) {
          assert.equal(shot.description, '');
          assert.ok(shot.needs_confirmation);
          assert.ok(shot.confirmation_reasons.includes('visual_text_incomplete'));
          assert.equal(shot.replication_hint.video_prompt, undefined);
        }
        assert.equal(result.analyzer.visual_coverage.described_shots, 0);
        assert.ok(report.observed.reference_shots.every(s => !s.description && !s.video_prompt));
        assert.ok((await workspace.innerText()).includes('看图结果缺少具体描述'));
        await page.screenshot({path: path.join(lab, 'visual-description-pending.png')});
        await page.reload();
        await page.getByTestId('show-agent-reference').click();
        await workspace.getByTestId('analysis-visual-coverage').waitFor();
        assert.ok((await workspace.innerText()).includes('看图结果缺少具体描述'));
        report.restored = true;
        report.templateEchoRejected = true;
        report.ok = true;
        return;
      }
      assert.ok(report.observed.reference_shots.some(s => s.description && s.video_prompt));
      await workspace.getByTestId('analysis-select-pending').click();
      await workspace.getByTestId('analysis-confirm').click();
      await workspace.getByTestId('analysis-adopt').click();
      await workspace.getByTestId('analysis-undo-adopt').waitFor();
      const observedShot = report.observed.reference_shots.find(s => s.visual_evidence.observed);
      const draft = await sendTool('prepare_reference_shot', {analysis_id: id, shot_id: observedShot.shot_id, prompt: observedShot.video_prompt});
      assert.equal(draft.generation_draft.prompt, observedShot.video_prompt);
      await page.getByTestId('prepare-reference-generation').last().click();
      await workspace.getByTestId('video-reference-frame').waitFor();
      assert.equal(await workspace.locator('textarea').inputValue(), observedShot.video_prompt);
      assert.equal(await workspace.getByTestId('video-fee-confirm').isChecked(), false);
      await page.screenshot({path: path.join(lab, 'visual-to-generation-draft.png')});
      await page.reload();
      await page.getByTestId('show-agent-reference').click();
      await workspace.getByTestId('analysis-visual-coverage').waitFor();
      assert.match(await workspace.getByTestId('analysis-visual-coverage').innerText(), new RegExp(`逐镜看图 ${count} / 2`));
      await page.screenshot({path: path.join(lab, 'visual-restored.png')});
      report.restored = true;
      report.ok = true;
      return;
    }
    if (process.env.JIURI_VERIFY_OCR_ONLY === '1') {
      report.analysis = await api('/analyses/' + report.analysisId + '/result');
      assert.ok(!report.analysis.degradations.some(item => item.code === 'OCR_UNAVAILABLE'));
      const timeline = workspace.getByTestId('analysis-text-timeline');
      await timeline.locator('summary').click();
      const expected = ['每天读书十分钟', '让孩子爱上阅读'];
      const cues = report.analysis.packaging.text_cues;
      for (const [index, text] of expected.entries()) {
        const cue = cues.find(item => item.text === text);
        assert.ok(cue, JSON.stringify(cues));
        assert.ok(Math.abs(cue.start - index * 2) <= .55);
        assert.ok(Math.abs(cue.end - (index + 1) * 2) <= .55);
        await timeline.getByText(text, {exact: true}).waitFor();
      }
      const observed = await api('/agent/sessions/' + sid + '/tools/observe_reference', {args: {analysis_id: report.analysisId}});
      report.observed = observed;
      assert.ok(JSON.stringify(observed).includes(expected[0]));
      assert.ok(JSON.stringify(observed).includes(expected[1]));
      await page.screenshot({path: path.join(lab, 'agent-ocr-timeline.png')});
      await page.reload();
      await page.getByTestId('show-agent-reference').click();
      await workspace.getByTestId('analysis-text-timeline').waitFor();
      await workspace.getByTestId('analysis-text-timeline').locator('summary').click();
      for (const text of expected) await workspace.getByText(text, {exact: true}).waitFor();
      await page.screenshot({path: path.join(lab, 'agent-ocr-restored.png')});
      report.restored = true;
      report.ok = true;
      return;
    }
    await workspace.getByTestId('analysis-select-pending').click();
    await workspace.getByTestId('analysis-confirm').click();
    await workspace.getByTestId('analysis-adopt').click();
    await workspace.getByTestId('analysis-undo-adopt').waitFor();
    report.analysis = await api('/analyses/' + report.analysisId + '/result');
    assert.equal(report.analysis.shots.length, 2);
    const mappingIds = [];
    for (const [index, shot] of report.analysis.shots.entries()) {
      const draft = await sendTool('prepare_reference_shot', {analysis_id: report.analysisId,
        shot_id: shot.shot_id, prompt: config.manualPrompt + '，分镜' + (index + 1)});
      assert.equal(draft.submitted, false);
      await page.waitForFunction(count => document.querySelectorAll('[data-testid="prepare-reference-generation"]').length === count,
        index + 1);
      await page.getByTestId('prepare-reference-generation').last().click();
      await workspace.getByTestId('video-reference-frame').waitFor();
      await page.waitForFunction(shotId => document.querySelector('[data-testid="video-shot-target"]')?.textContent.includes(shotId), shot.shot_id);
      assert.match(await workspace.locator('textarea').inputValue(), new RegExp('分镜' + (index + 1)));
      assert.ok(await page.locator('[data-view="agent-chat"]').getAttribute('aria-current'));
      assert.equal(await workspace.getByTestId('video-fee-confirm').isChecked(), false);
      await workspace.getByTestId('video-reference-frame').click();
      await page.waitForFunction(() => document.querySelector('[data-testid="video-frame-preview"]')?.naturalWidth > 0);
      await workspace.getByTestId('video-duration').fill('6');
      await workspace.getByTestId('video-fee-confirm').check();
      const submitted = page.waitForResponse(response => response.url().endsWith('/api/v1/video/gen') && response.request().method() === 'POST');
      await workspace.getByTestId('video-submit').click();
      const response = await submitted;
      assert.equal(response.status(), 200);
      report.requests.push(response.request().postDataJSON());
      await page.getByTestId('agent-message-input').fill('继续核对下一镜的动作与运镜');
      assert.equal(await page.getByTestId('agent-message-input').inputValue(), '继续核对下一镜的动作与运镜');
      await page.getByTestId('agent-message-input').fill('');
      report.inputAvailableDuringGeneration = true;
      await workspace.getByTestId('video-output').waitFor({timeout: 45000});
      await page.screenshot({path: path.join(lab, 'agent-shot-' + (index + 1) + '.png')});
      report.screenshots.push('agent-shot-' + (index + 1) + '.png');
      await workspace.getByTestId('video-apply-shot').click();
      await page.waitForFunction(() => !document.querySelector('[data-testid="video-apply-shot"]'));
      mappingIds.push(await workspace.locator('.shot-row').nth(index).locator('.source-section select').inputValue());
      assert.ok(mappingIds[index]);
      await page.reload();
      await page.getByTestId('show-agent-reference').click();
      await workspace.waitFor();
      await page.waitForFunction(({index, id}) => document.querySelectorAll('.shot-row .source-section select')[index]?.value === id,
        {index, id: mappingIds[index]});
    }
    assert.notEqual(mappingIds[0], mappingIds[1]);
    report.generatedAssets = mappingIds;
    const created = page.waitForResponse(response => response.url().endsWith('/api/v1/tasks') && response.request().method() === 'POST');
    await workspace.getByRole('button', {name: '提交逐镜复刻渲染', exact: true}).click();
    const response = await created;
    assert.equal(response.status(), 201);
    report.taskRequest = response.request().postDataJSON();
    const taskId = (await response.json()).task_id;
    await page.getByRole('button', {name: '播放预览', exact: true}).first().waitFor({timeout: 60000});
    report.task = await api('/tasks/' + taskId);
    assert.equal(report.task.state, 'succeeded');
    assert.equal(await page.locator('[data-view="agent-chat"]').getAttribute('aria-current'), 'page');
    await page.getByRole('button', {name: '播放预览', exact: true}).first().click();
    const playback = page.getByRole('dialog').locator('video');
    await playback.waitFor();
    await page.waitForFunction(() => {
      const video = document.querySelector('[role="dialog"] video');
      return video?.readyState >= 2 && video.videoWidth > 0;
    });
    report.playback = await playback.evaluate(video => ({width: video.videoWidth, height: video.videoHeight, duration: video.duration}));
    await page.screenshot({path: path.join(lab, 'agent-reference-export.png')});
    report.screenshots.push('agent-reference-export.png');
    assert.deepEqual(report.errors, []);
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    if (page) {
      report.failureText = (await page.locator('body').innerText()).slice(-15000);
      await page.screenshot({path: path.join(lab, 'failure.png')});
    }
    throw error;
  } finally {
    fs.writeFileSync(path.join(lab, 'agent-reference-flow.json'), JSON.stringify(report, null, 2));
    if (browser) await browser.close();
    if (app) await app.close();
  }
})().then(() => console.log(JSON.stringify({ok: true, ocrOnly: process.env.JIURI_VERIFY_OCR_ONLY === '1', paidCalls: 0})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
