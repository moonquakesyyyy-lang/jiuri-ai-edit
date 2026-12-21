'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawnSync } = require('node:child_process');
const { _electron } = require('../desktop/electron/node_modules/playwright');

for (const key of ['JIURI_APP_EXE', 'JIURI_VERIFY_LAB', 'JIURI_VERIFY_PROVIDER', 'JIURI_PACKAGE_MATERIALS']) assert.ok(process.env[key], `Missing ${key}`);
const executablePath = path.resolve(process.env.JIURI_APP_EXE);
const lab = path.resolve(process.env.JIURI_VERIFY_LAB);
const materials = path.resolve(process.env.JIURI_PACKAGE_MATERIALS);
const appData = path.resolve(process.env.JIURI_PACKAGE_DATA_DIR || path.join(lab, 'data'));
const providerFile = path.resolve(process.env.JIURI_VERIFY_PROVIDER);
const provider = JSON.parse(fs.readFileSync(providerFile, 'utf8'));
const hitsFile = path.join(path.dirname(providerFile), 'provider-hits.json');
const providerHitsBefore = fs.existsSync(hitsFile) ? JSON.parse(fs.readFileSync(hitsFile, 'utf8')).length : 0;
assert.match(provider.base, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.equal(provider.paidCalls, 0, 'Provider must be the local zero-cost fixture');
assert.ok(fs.existsSync(executablePath));
assert.ok(!fs.existsSync(lab), 'JIURI_VERIFY_LAB must be a new directory');
assert.ok(fs.statSync(materials).isDirectory());
fs.mkdirSync(lab, { recursive: true });
const outputs = path.join(lab, 'outputs');
fs.mkdirSync(outputs);
const sha = file => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex').toUpperCase();
const loadedScriptSha256 = sha(__filename);
const report = { ok: false, startedAt: new Date().toISOString(), executablePath, executableSha256: sha(executablePath),
  mode: 'normal', lab, materials, checks: [], requests: [], pageErrors: [], externalRequests: [], screenshots: [], tasks: [], media: [], scriptArtifactQA: [], paidCalls: 0 };
const sourceFiles = fs.readdirSync(materials).filter(name => /\.(mp4|mov|mkv|webm)$/i.test(name)).map(name => path.join(materials, name));
assert.ok(sourceFiles.length, 'Material directory must contain the six-second tone/silence fixture');
report.sourceBefore = sourceFiles.map(file => ({ path: file, bytes: fs.statSync(file).size, sha256: sha(file) }));
let app;
let page;
let api;
let prefix;
let ffmpeg;
let ffprobe;
let asset;
let sid;
const requestId = label => `package_${label}_${crypto.randomUUID()}`;
async function poll(action, timeout = 180000) {
  const until = Date.now() + timeout;
  while (Date.now() < until) { const value = await action(); if (value) return value; await new Promise(resolve => setTimeout(resolve, 200)); }
  throw new Error('Timed out waiting for package state');
}
async function check(name, action) {
  try { const detail = await action(); report.checks.push({ name, ok: true, detail }); }
  catch (error) { report.checks.push({ name, ok: false, error: error.message }); throw error; }
}
async function capture(name) { await page.screenshot({ path: path.join(lab, `${name}.png`), fullPage: true }); report.screenshots.push(`${name}.png`); }
async function tool(name, args = {}) {
  const response = await api(`${prefix}/tools/${name}`, { args });
  assert.equal(response.ok, true, JSON.stringify(response));
  return response.result;
}
function outputPaths(task) { return (task.result?.output_files || []).map(item => typeof item === 'string' ? item : item.path); }
function rawFrame(file, seconds) {
  const result = spawnSync(ffmpeg, ['-v', 'error', '-ss', String(seconds), '-i', file, '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
    { timeout: 30000, windowsHide: true, maxBuffer: 16 * 1024 * 1024 });
  assert.equal(result.status, 0, result.stderr?.toString()); return result.stdout;
}
async function waitTask(id, layer) {
  assert.ok(id, 'Missing task id');
  const task = await poll(async () => {
    const value = await api(`/tasks/${id}`);
    if (['failed', 'cancelled', 'interrupted'].includes(value.state)) throw new Error(`${layer} task ${id}: ${JSON.stringify(value.error || value)}`);
    return value.state === 'succeeded' ? value : null;
  });
  assert.ok(outputPaths(task).length, 'Completed task must register outputs');
  report.tasks.push({ layer, ...task });
  for (const file of outputPaths(task)) {
    const absolute = path.resolve(file);
    assert.ok(absolute.startsWith(outputs + path.sep), `Output escaped lab/outputs: ${absolute}`);
    assert.ok(fs.statSync(absolute).size > 0);
    const media = { layer, taskId: id, path: absolute, bytes: fs.statSync(absolute).size, sha256: sha(absolute) };
    if (/\.srt$/i.test(absolute)) {
      const text = fs.readFileSync(absolute, 'utf8'); assert.match(text, /-->/); assert.match(text, /阅读|共读/); media.srt = text;
    } else {
      const decoded = spawnSync(ffmpeg, ['-hide_banner', '-v', 'error', '-i', absolute, '-f', 'null', '-'], { encoding: 'utf8', timeout: 90000, windowsHide: true });
      assert.equal(decoded.status, 0, decoded.stderr || decoded.error?.message);
      const probe = spawnSync(ffprobe, ['-v', 'error', '-show_streams', '-show_format', '-of', 'json', absolute], { encoding: 'utf8', timeout: 30000, windowsHide: true });
      assert.equal(probe.status, 0, probe.stderr); media.decoded = true; media.probe = JSON.parse(probe.stdout);
      const video = media.probe.streams.find(stream => stream.codec_type === 'video'); assert.ok(video);
      const expected = layer.startsWith('home-') ? { duration: 2, width: 1920, height: 1080 }
        : { duration: layer.startsWith('precut-') ? report.precut.mapping.duration_seconds : 6, width: 640, height: 360 };
      assert.ok(Math.abs(Number(media.probe.format.duration) - expected.duration) <= .15, `${layer} duration differs from the accepted plan`);
      assert.equal(video.width, expected.width, `${layer} width`); assert.equal(video.height, expected.height, `${layer} height`);
      media.acceptedParameters = expected;
      if (layer.startsWith('precut-')) {
        for (const time of [1.2, 1.8]) {
          const keep = report.precut.mapping.keep_ranges.find(range => time >= range.timeline_start_seconds && time < range.timeline_end_seconds);
          assert.ok(keep, 'Subtitle QA time must be within a kept range');
          const sourceTime = keep.source_start_seconds + time - keep.timeline_start_seconds;
          const original = rawFrame(asset.path, sourceTime); const burned = rawFrame(absolute, time); assert.equal(original.length, burned.length);
          const lowerStart = video.width * Math.floor(video.height * .65) * 3; let difference = 0;
          for (let index = lowerStart; index < original.length; index++) difference += Math.abs(original[index] - burned[index]);
          const averageDifference = difference / (original.length - lowerStart); assert.ok(averageDifference > .1, `${layer} subtitle pixels missing at ${time}s`);
          const png = path.join(lab, `${layer}-subtitle-${String(time).replace('.', '-')}.png`);
          const extracted = spawnSync(ffmpeg, ['-v', 'error', '-ss', String(time), '-i', absolute, '-frames:v', '1', '-y', png], { encoding: 'utf8', timeout: 30000, windowsHide: true });
          assert.equal(extracted.status, 0, extracted.stderr); assert.ok(fs.statSync(png).size > 0);
          const sourcePng = path.join(lab, `${layer}-source-${String(time).replace('.', '-')}.png`);
          const sourceExtracted = spawnSync(ffmpeg, ['-v', 'error', '-ss', String(sourceTime), '-i', asset.path, '-frames:v', '1', '-y', sourcePng], { encoding: 'utf8', timeout: 30000, windowsHide: true });
          assert.equal(sourceExtracted.status, 0, sourceExtracted.stderr);
          report.scriptArtifactQA.push({ layer, taskId: id, outputTime: time, sourceTime, averageDifference, png, sourcePng, sha256: sha(png), sourceSha256: sha(sourcePng) });
        }
      }
    }
    report.media.push(media);
  }
  return task;
}
async function confirmPrepared(prepared, layer) {
  assert.equal(prepared.requires_confirmation, true, JSON.stringify(prepared));
  const confirmation = prepared.confirmation;
  assert.ok(confirmation?.confirmation_id && confirmation.digest);
  const before = (await api('/tasks')).tasks.length;
  const response = await api(`${prefix}/confirmations/${confirmation.confirmation_id}`, { decision: 'approve', digest: confirmation.digest });
  assert.notEqual(response.ok, false, JSON.stringify(response));
  const id = response.task_id || response.result?.task_id || await poll(async () => {
    const tasks = (await api('/tasks')).tasks;
    return tasks.length > before ? tasks.find(task => !report.tasks.some(prior => prior.task_id === task.task_id))?.task_id : null;
  });
  return waitTask(id, layer);
}
async function planPair(layer, type) {
  const before = (await api('/tasks')).tasks.length;
  const preview = await tool('render_preview', { seconds: 10, explicit: true });
  const previewTask = preview.requires_confirmation ? await confirmPrepared(preview, `${layer}-preview`) : await waitTask(preview.task_id, `${layer}-preview`);
  if (type) assert.equal(previewTask.request.type, type);
  const prepared = await tool('start_render');
  assert.equal((await api('/tasks')).tasks.length, before + 1, 'Render task must wait for confirmation');
  const rendered = await confirmPrepared(prepared, `${layer}-render`);
  if (type) assert.equal(rendered.request.type, type);
  await page.reload({ waitUntil: 'domcontentloaded' }); await openAgent();
  const row = page.locator(`[data-testid="execution-result"][data-task-id="${rendered.task_id}"]`);
  await row.waitFor(); await row.getByTestId('result-preview').click();
  await page.waitForFunction(() => [...document.querySelectorAll('video')].some(video => video.readyState >= 2 && video.videoWidth > 0));
  await capture(`${layer}-playback`); await page.keyboard.press('Escape');
  return { preview: previewTask.task_id, render: rendered.task_id };
}
async function openAgent() {
  await page.locator('.sidebar [data-view="creation-home"]').click();
  await page.getByTestId('creation-workbench').waitFor();
  if (!(await page.getByTestId('creation-conversation').isVisible())) await page.getByTestId('continue-session').click();
  await page.getByTestId('agent-message-input').waitFor();
}
async function home() {
  await page.locator('.sidebar [data-view="creation-home"]').click();
  await page.getByTestId('creation-workbench').waitFor();
  if (await page.getByTestId('creation-conversation').isVisible()) await page.getByTestId('back-to-creation-start').click();
}

(async () => {
  try {
    const env = { ...process.env, JIURI_UPDATE_DISABLE: '1', JIURI_SHELL_HEADLESS: '1', ELECTRON_DISABLE_CRASH_REPORTER: '1' };
    delete env.ELECTRON_RUN_AS_NODE; delete env.JIURI_NO_LEGACY;
  app = await _electron.launch({ executablePath, args: ['--data-dir=' + appData], cwd: path.dirname(executablePath), env, timeout: 120000 });
    page = await app.firstWindow({ timeout: 120000 }); page.setDefaultTimeout(45000);
    page.on('pageerror', error => report.pageErrors.push(error.message));
    page.on('request', request => { try { const url = new URL(request.url()); if (url.pathname.startsWith('/api/')) report.requests.push({ method: request.method(), path: url.pathname }); } catch {} });
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol) && !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) {
        report.externalRequests.push({ origin: url.origin, path: url.pathname }); return route.abort();
      }
      return route.continue();
    });
    await page.waitForFunction(() => window.__JIURI_BOOTSTRAP__?.sessionToken);
    report.bootstrap = await page.evaluate(() => ({ ...window.__JIURI_BOOTSTRAP__, sessionToken: '<redacted>' }));
    api = (endpoint, body, method = body === undefined ? 'GET' : 'POST') => page.evaluate(async ({ endpoint, body, method }) => {
      const b = window.__JIURI_BOOTSTRAP__;
      const response = await fetch(`${b.apiBaseUrl}/api/v1${endpoint}`, { method, headers: { Authorization: `Bearer ${b.sessionToken}`, 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
      const value = await response.json(); if (!response.ok) throw new Error(`${endpoint} HTTP ${response.status}: ${JSON.stringify(value)}`); return value;
    }, { endpoint, body, method });
    const priorTasks = await api('/tasks');
    const priorSessions = await api('/agent/sessions?limit=200');
    const priorSelection = await api('/agent/selection/agent');
    const priorSessionStates = await Promise.all((priorSessions.sessions || []).map(async session => {
      const snapshot = await api(`/agent/sessions/${encodeURIComponent(session.session_id)}`);
      const messages = await api(`/agent/sessions/${encodeURIComponent(session.session_id)}/messages`);
      return { sessionId: session.session_id, messageCount: (messages.messages || []).length,
        planRevision: snapshot.plan?.revision ?? 0, subtitleRevision: snapshot.subtitle_draft?.revision ?? 0,
        precutRevision: snapshot.precut_draft?.revision ?? 0 };
    }));
    report.priorData = {
      dataRoot: appData,
      taskIds: (priorTasks.tasks || []).map(task => task.task_id),
      sessionIds: (priorSessions.sessions || []).map(session => session.session_id),
      sessionStates: priorSessionStates,
      selection: priorSelection.session_id || '',
    };
    if (priorSelection.session_id) {
      const cleared = await api('/agent/selection/agent/clear', { expected_revision: priorSelection.revision });
      assert.equal(cleared.session_id, '');
      const original = await api(`/agent/sessions/${encodeURIComponent(priorSelection.session_id)}`);
      assert.equal(original.session.session_id, priorSelection.session_id);
      report.priorData.unselectedSessionStillReadable = true;
    }
    await check('包启动、引擎就绪与隔离输出目录', async () => {
      await poll(() => page.evaluate(async () => { const info = await window.jiuriDesktop.legacyInfo(); return info.ready && info.state === 'ready'; }));
      report.legacy = await api('/legacy/status'); assert.equal(report.legacy.ready, true);
      const settings = await api('/settings', { output_dir: outputs }, 'PUT'); assert.equal(settings.output_dir, outputs);
      const health = await api('/health'); ffmpeg = process.env.JIURI_VERIFY_FFMPEG || health.engine?.ffmpeg; ffprobe = process.env.JIURI_VERIFY_FFPROBE || health.engine?.ffprobe;
      if (!ffmpeg || !ffprobe) {
        const diagnostic = await api('/system/info'); ffmpeg ||= diagnostic.engine?.ffmpeg; ffprobe ||= diagnostic.engine?.ffprobe;
      }
      assert.ok(ffmpeg && ffprobe, 'Package diagnostics must expose ffmpeg/ffprobe or set explicit env paths');
      report.tools = { ffmpeg, ffprobe }; return { output_dir: settings.output_dir, ready: true };
    });
    await check('模型中心配置本机受控对话服务', async () => {
      await page.locator('.sidebar [data-view="settings"]').click(); await page.getByTestId('hub-uses').waitFor();
      await page.getByTestId('hub-add-provider').click(); const id = await page.getByTestId('hub-field-id').inputValue();
      await page.getByTestId('hub-field-name').fill('本机安装包验收'); await page.getByTestId('hub-field-protocol').selectOption('openai');
      await page.getByTestId('hub-field-base').fill(provider.base + '/v1'); await page.getByTestId('hub-field-key').fill('local-package-verification');
      await page.getByTestId('hub-nav-uses').click(); await page.getByTestId('hub-use-chat').getByTestId('hub-use-provider').selectOption(id);
      await page.getByTestId('hub-use-chat').getByTestId('hub-use-model').fill('package-local-chat');
      const saved = page.waitForResponse(response => response.request().method() === 'PUT' && response.url().endsWith('/settings/models'));
      await page.getByTestId('hub-save').click(); assert.equal((await saved).status(), 200);
      await page.getByTestId('hub-message').filter({ hasText: '已保存，并已写入剪辑引擎' }).waitFor(); return { base: provider.base, model: 'package-local-chat' };
    });
    await check('首页一次发送自动读取素材并生成两秒方案', async () => {
      await home(); assert.equal(await page.locator('.sidebar [data-view="agent-chat"]').count(), 0);
      assert.equal((await api('/agent/selection/agent')).session_id, '');
      await page.getByTestId('creation-material-root').fill(materials); await page.getByTestId('creation-aspect-ratio').selectOption('16:9'); await page.getByTestId('creation-target-duration').fill('2');
      await page.getByTestId('creation-research').uncheck(); await page.getByTestId('creation-prompt').fill('选清晰的素材，生成2秒逐镜方案');
      const sent = page.waitForResponse(response => response.request().method() === 'POST' && /\/agent\/sessions\/[^/]+\/messages$/.test(new URL(response.url()).pathname));
      await page.getByTestId('start-creation').click(); assert.equal((await sent).status(), 200);
      sid = await poll(async () => (await api('/agent/selection/agent')).session_id); prefix = `/agent/sessions/${sid}`;
      const snapshot = await poll(async () => { const value = await api(prefix); return value.plan && value.session.state !== 'running' ? value : null; });
      assert.equal(snapshot.plan.generated_by, 'model'); assert.equal(snapshot.session.output_dir, outputs);
      assert.equal(snapshot.plan.options.target_duration_seconds, 2);
      const messages = report.requests.filter(item => item.method === 'POST' && item.path === `/api/v1${prefix}/messages`);
      const inspect = report.requests.filter(item => item.method === 'POST' && item.path.endsWith('/tools/inspect_materials'));
      assert.equal(messages.length, 1); assert.equal(inspect.length, 1);
      assert.ok(report.requests.indexOf(inspect[0]) < report.requests.indexOf(messages[0]));
      assert.equal(snapshot.manifest.assets.length, 1, 'Package fixture requires one source asset');
      asset = snapshot.manifest.assets[0]; assert.ok(asset.duration >= 5.9 && asset.duration <= 6.1, 'Six-second fixture missing');
      assert.ok(path.resolve(asset.path).startsWith(materials + path.sep), 'Source asset must belong to the fixture material directory');
      assert.equal(sha(asset.path), report.sourceBefore.find(item => path.resolve(item.path) === path.resolve(asset.path))?.sha256);
      assert.equal(snapshot.session.material_root, materials); report.sessionId = sid; report.initial = snapshot; await capture('home-plan');
      return { sessionId: sid, messagePosts: messages.length, inspectPosts: inspect.length, assetId: asset.asset_id };
    });
    await check('首页方案真实预览与确认成片、媒体播放', () => planPair('home'));
    await check('专业页面往返与刷新恢复同一作品', async () => {
      const before = await api(prefix);
      for (const mode of ['mix', 'replicate']) { await home(); await page.getByTestId(`workflow-${mode}`).click(); await page.getByRole('heading', { name: mode === 'mix' ? '批量混剪' : '爆款复刻', exact: true }).waitFor(); }
      await openAgent(); await page.reload({ waitUntil: 'domcontentloaded' }); await openAgent();
      const after = await api(prefix); assert.equal((await api('/agent/selection/agent')).session_id, sid); assert.equal(after.plan.revision, before.plan.revision);
      assert.equal(report.requests.filter(item => item.method === 'POST' && /\/messages$/.test(item.path)).length, 1); await capture('home-recovered');
      return { revision: after.plan.revision, taskCount: report.tasks.length };
    });
    await check('字幕导入、SRT与烧录视频确认导出', async () => {
      const srt = '1\n00:00:01,000 --> 00:00:03,000\n家长和孩子一起阅读\n\n2\n00:00:04,700 --> 00:00:05,500\n每天留出亲子共读时间\n';
      fs.writeFileSync(path.join(lab, 'input-subtitle.srt'), srt);
      const imported = await tool('import_subtitle_text', { asset_id: asset.asset_id, text: srt, base_revision: 0, client_request_id: requestId('subtitle') });
      assert.equal(imported.subtitle_draft.cues.length, 2); report.subtitle = imported.subtitle_draft;
      for (const format of ['srt', 'video']) {
        const before = (await api('/tasks')).tasks.length;
        const prepared = await tool('export_subtitle', { revision: imported.subtitle_draft.revision, format, client_request_id: requestId(format) });
        assert.equal((await api('/tasks')).tasks.length, before);
        await confirmPrepared(prepared, `subtitle-${format}`);
      }
      await page.reload({ waitUntil: 'domcontentloaded' }); await openAgent(); await page.getByTestId('show-subtitle-workspace').click();
      await page.getByTestId('subtitle-cue').first().waitFor(); await capture('subtitle-restored');
      const videoTask = report.tasks.find(item => item.layer === 'subtitle-video');
      const sourceFrame = rawFrame(asset.path, 1.2);
      const burnedFrame = rawFrame(outputPaths(videoTask)[0], 1.2);
      assert.equal(sourceFrame.length, burnedFrame.length);
      const lowerStart = Math.floor(sourceFrame.length * .65); let difference = 0;
      for (let index = lowerStart; index < sourceFrame.length; index++) difference += Math.abs(sourceFrame[index] - burnedFrame[index]);
      report.subtitleFrameDifference = difference / (sourceFrame.length - lowerStart);
      assert.ok(report.subtitleFrameDifference > .1, 'Burned subtitle frame must differ visibly from the source');
      await page.getByTestId('show-agent-plan').click();
      const row = page.locator(`[data-testid="execution-result"][data-task-id="${videoTask.task_id}"]`); await row.waitFor(); await row.getByTestId('result-preview').click();
      await page.waitForFunction(() => [...document.querySelectorAll('video')].some(video => video.readyState >= 2 && video.videoWidth > 0)); await capture('subtitle-playback'); await page.keyboard.press('Escape');
      return { revision: imported.subtitle_draft.revision, exported: ['srt', 'video'] };
    });
    await check('静音检测、采纳候选、核对分段字幕并准备精剪方案', async () => {
      const found = await tool('inspect_silence_candidates', { asset_id: asset.asset_id, noise_db: -35, min_silence: .4, padding_seconds: .1, base_revision: 0, client_request_id: requestId('silence') });
      assert.ok(found.precut_draft.candidates.length > 0);
      const candidate = found.precut_draft.candidates.find(item => item.start < 3 && item.end > 1); assert.ok(candidate, 'Cross-subtitle silence candidate missing');
      const decisions = await tool('decide_precut_candidates', { base_revision: found.precut_draft.revision, decisions: [{ candidate_id: candidate.candidate_id, decision: 'accept' }], client_request_id: requestId('accept') });
      const mapping = await tool('preview_precut_mapping', { revision: decisions.precut_draft.revision, subtitle_revision: report.subtitle.revision });
      assert.ok(mapping.cut_ranges.length); assert.equal(mapping.subtitle_review.review_required, true);
      const fragments = mapping.subtitle_review.cues.filter(cue => cue.needs_review); assert.ok(fragments.length >= 2);
      const reviewed = mapping.subtitle_review.cues.map(cue => ({ cue_id: cue.cue_id, start: cue.start, end: cue.end, text: cue.needs_review ? (fragments.indexOf(cue) === 0 ? '家长和孩子' : '一起阅读') : cue.text }));
      const current = await api(prefix);
      const prepared = await tool('prepare_precut_plan', { base_revision: decisions.precut_draft.revision, base_plan_revision: current.plan.revision, subtitle_revision: report.subtitle.revision,
        replace_existing_plan: true, confirm_subtitle_review: true, reviewed_cues: reviewed, client_request_id: requestId('precut-plan') });
      assert.equal(prepared.ready, true); assert.equal(prepared.plan.source.precut_binding.subtitle_cues.length, reviewed.length);
      report.precut = { document: decisions.precut_draft, mapping, reviewed, plan: prepared.plan };
      await page.reload({ waitUntil: 'domcontentloaded' }); await openAgent(); await page.getByTestId('show-precut-workspace').click(); await page.getByTestId('precut-candidate').first().waitFor(); await capture('precut-restored'); await page.getByTestId('show-agent-plan').click();
      return { revision: decisions.precut_draft.revision, duration: mapping.duration_seconds, reviewedCues: reviewed.length };
    });
    await check('包内精剪引擎真实预览与成片、媒体播放', () => planPair('precut', 'precut_render'));
    await check('源素材、请求计数与隔离结果最终读回', async () => {
      report.sourceAfter = sourceFiles.map(file => ({ path: file, bytes: fs.statSync(file).size, sha256: sha(file) })); assert.deepEqual(report.sourceAfter, report.sourceBefore);
      assert.equal(report.tasks.length, 6); assert.equal(report.media.length, 6); assert.equal(report.media.filter(item => item.decoded).length, 5);
      assert.deepEqual(report.pageErrors, []); assert.deepEqual(report.externalRequests, []);
      const finalTasks = await api('/tasks');
      const finalTaskIds = new Set((finalTasks.tasks || []).map(task => task.task_id));
      assert.ok(report.priorData.taskIds.every(id => finalTaskIds.has(id)), 'Existing task history disappeared during this run');
      report.priorData.taskHistoryPreserved = true;
      const finalSessions = await api('/agent/sessions?limit=200');
      const finalSessionIds = new Set((finalSessions.sessions || []).map(session => session.session_id));
      assert.ok(report.priorData.sessionIds.every(id => finalSessionIds.has(id)), 'Existing session history disappeared during this run');
      for (const previous of report.priorData.sessionStates) {
        const snapshot = await api(`/agent/sessions/${encodeURIComponent(previous.sessionId)}`);
        const messages = await api(`/agent/sessions/${encodeURIComponent(previous.sessionId)}/messages`);
        assert.ok((messages.messages || []).length >= previous.messageCount, 'Existing messages disappeared during this run');
        assert.ok((snapshot.plan?.revision ?? 0) >= previous.planRevision, 'Existing plan revision disappeared during this run');
        assert.ok((snapshot.subtitle_draft?.revision ?? 0) >= previous.subtitleRevision, 'Existing subtitle revision disappeared during this run');
        assert.ok((snapshot.precut_draft?.revision ?? 0) >= previous.precutRevision, 'Existing precut revision disappeared during this run');
      }
      report.priorData.sessionHistoryPreserved = true;
      assert.ok(fs.existsSync(hitsFile), 'Local fixture request evidence missing');
      const allHits = JSON.parse(fs.readFileSync(hitsFile, 'utf8')); assert.ok(allHits.length >= providerHitsBefore, 'Provider request history reset during verification');
      report.providerHitsBefore = providerHitsBefore; report.providerHits = allHits.slice(providerHitsBefore); assert.ok(report.providerHits.some(hit => hit.path === '/v1/chat/completions'));
      assert.ok(!report.providerHits.some(hit => hit.path === '/video_generation'), 'This package journey must not create paid generation requests');
      report.requestCounts = Object.fromEntries([...new Set(report.requests.map(item => `${item.method} ${item.path}`))].map(key => [key, report.requests.filter(item => `${item.method} ${item.path}` === key).length]));
      report.scriptSha256 = loadedScriptSha256; fs.writeFileSync(path.join(lab, 'file-hashes.json'), JSON.stringify({ executable: report.executableSha256, script: report.scriptSha256, sources: report.sourceAfter, outputs: report.media.map(({ path, sha256 }) => ({ path, sha256 })) }, null, 2));
      return { tasks: report.tasks.length, media: report.media.length, decodedVideos: 5, paidCalls: 0, sourceUnchanged: true };
    });
    report.ok = true;
  } catch (error) {
    report.error = error.stack; process.exitCode = 1;
    if (page) { report.body = await page.locator('body').innerText().catch(() => ''); await capture('package-failure').catch(() => {}); }
  } finally {
    if (app) await app.close().catch(error => { report.closeError = error.message; });
    report.finishedAt = new Date().toISOString(); fs.writeFileSync(path.join(lab, 'creation-package-report.json'), JSON.stringify(report, null, 2) + '\n');
    console.log(JSON.stringify({ ok: report.ok, checks: report.checks.length, media: report.media.length, report: path.join(lab, 'creation-package-report.json') }));
    if (report.error) console.error(report.error);
  }
})();
