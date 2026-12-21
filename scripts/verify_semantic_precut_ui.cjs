'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawnSync } = require('node:child_process');
const { chromium } = require('../desktop/electron/node_modules/playwright');
const scriptSha256 = crypto.createHash('sha256').update(fs.readFileSync(__filename)).digest('hex');
assert.ok(process.env.JIURI_SEMANTIC_LAB, 'Specify JIURI_SEMANTIC_LAB');
const lab = path.resolve(process.env.JIURI_SEMANTIC_LAB);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
assert.match(config.base, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.match(config.providerBase, /^http:\/\/127\.0\.0\.1:\d+$/);
const sid = config.sessionId;
const prefix = `/agent/sessions/${sid}`;
const report = { ok: false, startedAt: new Date().toISOString(), scriptSha256, lab,
  sessionId: sid, paidCalls: null, checks: [], screenshots: [], layouts: [], media: [],
  pageErrors: [], externalRequests: [], failedResponses: [] };
let browser, page;
const hash = filename => crypto.createHash('sha256').update(fs.readFileSync(filename)).digest('hex');
const write = () => fs.writeFileSync(path.join(lab, 'semantic-ui-report.json'), JSON.stringify(report, null, 2));
async function raw(endpoint, body, method = body === undefined ? 'GET' : 'POST') {
  const response = await fetch(`${config.base}/api/v1${endpoint}`, { method,
    signal: AbortSignal.timeout(30000), headers: { Authorization: `Bearer ${config.token}`,
      'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
  return { status: response.status, value: await response.json() };
}
async function api(endpoint, body, method) {
  const result = await raw(endpoint, body, method);
  assert.ok(result.status < 400, `${endpoint}: ${result.status} ${JSON.stringify(result.value)}`);
  return result.value;
}
const snapshot = () => api(prefix);
const tool = (name, args) => api(`${prefix}/tools/${name}`, { args });
const code = value => value?.detail?.code || value?.result?.code || value?.code;
async function poll(action, label, timeout = 55000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) { const result = await action(); if (result) return result;
    await new Promise(resolve => setTimeout(resolve, 200)); }
  throw new Error(`Timeout: ${label}`);
}
async function check(name, action) {
  try { const detail = await action(); report.checks.push({ name, ok: true, detail }); write(); return detail; }
  catch (error) { report.checks.push({ name, ok: false, error: error.message }); write(); throw error; }
}
async function capture(name) {
  await page.screenshot({ path: path.join(lab, name), fullPage: true, animations: 'disabled' });
  report.screenshots.push(name);
}
async function uiTool(name, action) {
  const wait = page.waitForResponse(response => response.request().method() === 'POST'
    && response.url().endsWith(`/tools/${name}`));
  const [response] = await Promise.all([wait, action()]); const value = await response.json();
  assert.equal(response.status(), 200, JSON.stringify(value)); return value.result;
}
async function openPrecut() {
  await page.goto(config.base, { waitUntil: 'domcontentloaded' });
  await page.getByTestId('creation-workbench').waitFor();
  const back = page.getByTestId('back-to-creation-start');
  if (await back.isVisible()) await back.click();
  await page.getByTestId('workflow-refine').click();
  await page.getByTestId('open-precut-workspace').click();
  await page.getByTestId('precut-workspace').waitFor({ state: 'visible' });
}
async function decide(candidate, decision) {
  const label = { accept: '采纳', reject: '保留', pending: '撤销' }[decision];
  return uiTool('decide_precut_candidates', () => page.getByTestId(`semantic-candidate-${candidate.candidate_id}`)
    .getByRole('button', { name: label, exact: true }).click());
}
async function taskDone(taskId) {
  return poll(async () => { const value = await api(`/tasks/${taskId}`);
    if (['failed', 'cancelled'].includes(value.state)) throw new Error(JSON.stringify(value.error));
    return value.state === 'succeeded' ? value : null; }, taskId);
}
async function run() {
  try {
    const initial = await snapshot();
    assert.equal(initial.subtitle_draft.revision, 1);
    assert.equal(initial.precut_draft.revision, 2);
    assert.equal((initial.semantic_reviews || []).length, 0, 'Use a fresh lab');
    const silenceDecisions = initial.precut_draft.candidates.map(item => [item.candidate_id, item.decision]);
    const sourceHash = hash(config.sourcePath);
    assert.equal(sourceHash.toUpperCase(), config.sourceSha256.toUpperCase());
    browser = await chromium.launch({ executablePath: config.browser, headless: true });
    const context = await browser.newContext({ viewport: { width: 1340, height: 954 }, serviceWorkers: 'block' });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol) && !['127.0.0.1', 'localhost'].includes(url.hostname)) {
        report.externalRequests.push(url.origin + url.pathname); return route.abort();
      }
      return route.continue();
    });
    page = await context.newPage(); page.setDefaultTimeout(20000);
    page.on('pageerror', error => report.pageErrors.push(error.message));
    page.on('response', response => { if (response.status() >= 400)
      report.failedResponses.push({ status: response.status(), url: response.url() }); });
    let reviewId, confirmationId;
    await check('首页准备与单次费用确认', async () => {
      await openPrecut();
      const prepared = await uiTool('prepare_semantic_review', () => page.getByTestId('semantic-prepare').click());
      reviewId = prepared.semantic_review.review_id;
      confirmationId = prepared.confirmation.confirmation_id;
      assert.equal(JSON.parse(fs.readFileSync(path.join(lab, 'provider-hits.json'))).length, 0);
      const card = page.locator(`[data-confirmation-id="${confirmationId}"][data-testid="execution-confirmation"]`);
      await card.waitFor({ state: 'visible' });
      assert.equal(await card.getByTestId('confirm-execution').isDisabled(), true);
      const denied = await raw(`${prefix}/confirmations/${confirmationId}`, {
        decision: 'approve', digest: prepared.confirmation.digest });
      assert.equal(denied.status, 409); report.feeNegative = { status: denied.status, code: code(denied.value) };
      assert.equal(JSON.parse(fs.readFileSync(path.join(lab, 'provider-hits.json'))).length, 0);
      await capture('semantic-fee-confirmation.png');
      await card.getByTestId(`semantic-confirm-fee-${confirmationId}`).check();
      const pending = page.waitForResponse(r => r.request().method() === 'POST'
        && r.url().endsWith(`/confirmations/${confirmationId}`));
      await card.getByTestId('confirm-execution').click();
      const response = await pending;
      assert.equal(response.status(), 200);
      assert.equal(response.request().postDataJSON().cost_confirmed, true);
      return { reviewId, confirmationId, feeNegative: report.feeNegative };
    });
    let semantic;
    await check('候选原文与保留证据恢复', async () => {
      await poll(async () => {
        const value = await snapshot(); const review = value.semantic_reviews.find(item => item.review_id === reviewId);
        if (['failed', 'interrupted'].includes(review.state)) throw new Error(JSON.stringify(review));
        return review.state === 'succeeded' ? value : null;
      }, 'semantic review');
      await page.getByTestId('show-precut-workspace').click();
      await poll(async () => {
        if (await page.getByTestId('semantic-observe').isVisible()) await page.getByTestId('semantic-observe').click();
        return await page.locator('[data-testid^="semantic-candidate-"]').count() === 3;
      }, 'semantic candidate UI');
      const value = await snapshot(); semantic = value.precut_draft.candidates.filter(item => item.source === 'semantic');
      assert.equal(semantic.length, 3);
      assert.deepEqual(value.precut_draft.candidates.filter(item => item.source !== 'semantic')
        .map(item => [item.candidate_id, item.decision]), silenceDecisions);
      assert.ok(await page.getByTestId(`semantic-candidate-${semantic.find(item => item.category === 'false_start').candidate_id}`)
        .textContent().then(text => text.includes('保留证据：不，读十分钟')));
      await capture('semantic-candidates.png');
      return { count: 3, silenceDecisions };
    });
    await check('逐项采纳保留撤销与5.1秒映射', async () => {
      const filler = semantic.find(item => item.category === 'filler');
      await decide(filler, 'accept');
      await decide(semantic.find(item => item.category === 'repetition'), 'accept');
      await decide(semantic.find(item => item.category === 'false_start'), 'reject');
      await decide(filler, 'pending'); await decide(filler, 'accept');
      const value = await snapshot();
      assert.equal(value.precut_draft.candidates.filter(item => item.decision === 'accept').length, 2);
      const mapped = await uiTool('preview_precut_mapping', () => page.getByTestId('precut-preview-mapping').click());
      assert.ok(Math.abs(mapped.duration_seconds - 5.1) < .0001);
      await page.getByTestId('precut-mapping').waitFor({ state: 'visible' });
      await page.getByTestId('precut-spinner').waitFor({ state: 'hidden' });
      report.mapping = mapped; await capture('semantic-mapping.png');
      return { revision: value.precut_draft.revision, duration: mapped.duration_seconds };
    });
    await check('核对字幕后生成精剪方案', async () => {
      for (const checkbox of await page.locator('[data-testid^="precut-cue-check-"]').all()) await checkbox.check();
      const removed = page.getByTestId('precut-confirm-removed-cues');
      if (await removed.isVisible()) await removed.check();
      const prepared = await uiTool('prepare_precut_plan', () => page.getByTestId('precut-prepare').click());
      assert.equal(prepared.ready, true);
      await page.getByTestId('agent-plan-workspace').waitFor({ state: 'visible' });
      const value = await snapshot(); report.planRevision = value.plan.revision;
      assert.ok(Math.abs(value.plan.options.target_duration_seconds - 5.1) < .0001);
      await capture('semantic-plan.png'); return { revision: value.plan.revision };
    });
    await check('预览与确认成片使用既有任务链', async () => {
      const plan = page.getByTestId('agent-plan-workspace');
      const preview = await uiTool('render_preview', () => plan.getByRole('button', { name: '渲染前 10 秒预览' }).click());
      const previewTask = await taskDone(preview.task_id);
      const started = await uiTool('start_render', () => plan.getByRole('button', { name: '开始制作（需确认）' }).click());
      assert.equal((await api('/tasks')).tasks.length, 1);
      const id = started.confirmation.confirmation_id;
      const card = page.locator(`[data-testid="execution-confirmation"][data-confirmation-id="${id}"]`);
      const pending = page.waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith(`/confirmations/${id}`));
      await card.getByTestId('confirm-execution').click();
      const response = await pending; assert.equal(response.status(), 200);
      const result = await response.json(); const renderTask = await taskDone(result.result.task_id);
      for (const [kind, task] of [['preview', previewTask], ['render', renderTask]]) {
        assert.equal(task.request.type, 'precut_render');
        const output = task.result.output_files[0];
        const probed = spawnSync(config.ffprobe, ['-v', 'error', '-show_format', '-show_streams', '-of', 'json', output],
          { encoding: 'utf8', timeout: 30000, windowsHide: true });
        assert.equal(probed.status, 0, probed.stderr); const media = JSON.parse(probed.stdout);
        assert.ok(Math.abs(Number(media.format.duration) - 5.1) < .08);
        assert.ok(media.streams.some(item => item.codec_type === 'audio'));
        const decoded = spawnSync(config.ffmpeg, ['-v', 'error', '-i', output, '-f', 'null', '-'],
          { encoding: 'utf8', timeout: 30000, windowsHide: true });
        assert.equal(decoded.status, 0, decoded.stderr);
        report.media.push({ kind, taskId: task.task_id, path: output, duration: Number(media.format.duration),
          bytes: fs.statSync(output).size, sha256: hash(output), decoded: true });
      }
      const resultCard = page.locator(`[data-testid="execution-result"][data-task-id="${renderTask.task_id}"]`).last();
      await resultCard.getByTestId('result-preview').click();
      const video = page.locator('video.video-player');
      await video.waitFor({ state: 'visible' });
      await poll(async () => video.evaluate(element => element.readyState >= 2 && element.videoWidth > 0), 'video metadata');
      await video.evaluate(async element => { element.muted = true; element.currentTime = 0; await element.play(); });
      await poll(async () => video.evaluate(element => element.currentTime > .1), 'video playback');
      report.playback = await video.evaluate(element => ({ readyState: element.readyState,
        currentTime: element.currentTime, width: element.videoWidth, height: element.videoHeight, error: element.error?.code ?? null }));
      await capture('semantic-playback.png');
      await page.getByRole('button', { name: '关闭预览', exact: true }).click();
      await capture('semantic-results.png'); return report.media;
    });
    await check('刷新与双视口恢复候选', async () => {
      for (const viewport of [{ width: 1340, height: 954 }, { width: 683, height: 512 }]) {
        await page.setViewportSize(viewport); await openPrecut();
        assert.equal(await page.locator('[data-testid^="semantic-candidate-"]').count(), 3);
        const button = page.getByTestId('precut-preview-mapping');
        await button.scrollIntoViewIfNeeded(); await button.click({ trial: true });
        report.layouts.push({ ...viewport, candidateCount: 3, mappingButtonReachable: true });
        await capture(`semantic-layout-${viewport.width}.png`);
      }
      return report.layouts;
    });
    await check('字幕更新阻止旧采纳映射和制作', async () => {
      let value = await snapshot();
      await tool('save_subtitle_draft', { asset_id: config.assetId, base_revision: value.subtitle_draft.revision,
        cues: value.subtitle_draft.cues.map((item, index) => index === 0 ? { ...item, text: '嗯，开始。' } : item),
        client_request_id: `stale-${Date.now()}` });
      await openPrecut();
      await page.getByTestId('semantic-stale').waitFor();
      const accepted = value.precut_draft.candidates.find(item => item.source === 'semantic' && item.decision === 'accept');
      const card = page.getByTestId(`semantic-candidate-${accepted.candidate_id}`);
      assert.equal(await card.getByRole('button', { name: '采纳', exact: true }).isDisabled(), true);
      assert.equal(await card.getByRole('button', { name: '撤销', exact: true }).isDisabled(), false);
      const results = [];
      for (const [name, args] of [
        ['decide_precut_candidates', { base_revision: value.precut_draft.revision, decisions: [{ candidate_id: accepted.candidate_id,
          decision: 'accept' }], client_request_id: `stale-decision-${Date.now()}` }],
        ['preview_precut_mapping', { revision: value.precut_draft.revision, subtitle_revision: 2 }],
        ['render_preview', { plan_revision: report.planRevision, seconds: 10, explicit: true }],
      ]) {
        const denied = await raw(`${prefix}/tools/${name}`, { args });
        assert.equal(denied.status, 422, JSON.stringify(denied.value));
        assert.match(code(denied.value), /SEMANTIC|SUBTITLE/);
        results.push({ name, status: denied.status, code: code(denied.value) });
      }
      await capture('semantic-stale.png'); report.stale = results; return results;
    });
    const hits = JSON.parse(fs.readFileSync(path.join(lab, 'provider-hits.json'), 'utf8'));
    report.providerPosts = hits.length; assert.equal(hits.length, 1);
    const networkAudit = JSON.parse(fs.readFileSync(path.join(lab, 'provider-state.json'), 'utf8'));
    assert.deepEqual(networkAudit.networkBlocks, []);
    assert.deepEqual(networkAudit.modelLoadAttempts, []);
    assert.equal(networkAudit.paidCalls, 0);
    report.paidCalls = networkAudit.paidCalls;
    report.requestEvidence = { providerBase: config.providerBase, providerMode: config.providerMode,
      modelPosts: hits.length, transport: 'loopback HTTP fixture', auditFile: 'provider-state.json', networkBlocks: 0 };
    report.sourcePreserved = hash(config.sourcePath) === sourceHash; assert.equal(report.sourcePreserved, true);
    assert.deepEqual(report.pageErrors, []); assert.deepEqual(report.externalRequests, []);
    assert.deepEqual(report.failedResponses, []);
    report.ok = true;
  } catch (error) {
    report.error = error.stack || error.message;
    if (page) { await capture('semantic-failure.png').catch(() => {});
      fs.writeFileSync(path.join(lab, 'semantic-failure.txt'), await page.locator('body').innerText().catch(() => '')); }
    process.exitCode = 1;
  } finally {
    report.finishedAt = new Date().toISOString(); write();
    if (browser) await browser.close();
    console.log(JSON.stringify({ ok: report.ok, checks: report.checks.map(({ name, ok, error }) => ({ name, ok, error })),
      mediaCount: report.media.length, error: report.error?.split('\n')[0] }));
  }
}
run();
