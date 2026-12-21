'use strict';
const {_electron} = require('../desktop/electron/node_modules/playwright');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const requiredPath = name => {
  assert.ok(process.env[name], name + ' is required');
  return path.resolve(process.env[name]);
};
const lab = requiredPath('JIURI_VERIFY_LAB');
const previous = requiredPath('JIURI_VERIFY_PREVIOUS');
const executablePath = requiredPath('JIURI_APP_EXE');
const verifyRecovery = process.env.JIURI_VERIFY_RECOVERY === '1';
const baseline = JSON.parse(fs.readFileSync(path.join(previous, 'package-flow.json'), 'utf8'));
assert.equal(baseline.ok, true);
assert.equal(baseline.paidCalls, 0);
assert.ok(fs.statSync(executablePath).isFile());
assert.ok(!fs.existsSync(lab), 'Use a new evidence directory');
assert.ok(lab !== previous && !lab.startsWith(previous + path.sep) && !previous.startsWith(lab + path.sep),
  'Use an evidence directory separate from the original flow');
const providerFile = verifyRecovery ? requiredPath('JIURI_VERIFY_PROVIDER') : null;
const provider = providerFile ? JSON.parse(fs.readFileSync(providerFile, 'utf8')) : null;
if (provider) {
  assert.match(provider.base, /^http:\/\/127\.0\.0\.1:\d+$/);
  assert.equal(provider.paidCalls, 0);
}
fs.mkdirSync(lab, {recursive: true});
const dataDir = path.join(lab, 'data');
const report = {ok: false, paidCalls: 0, executablePath, previous, dataDir,
  recoveryRequested: verifyRecovery, errors: [], network: [], desktopActions: [], screenshots: []};
let app;
let page;

async function poll(check, label, timeout = 120000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await check()) return;
    await new Promise(resolve => setTimeout(resolve, 250));
  }
  throw new Error('Timed out: ' + label);
}

const real = file => fs.realpathSync.native(file);
const samePath = (left, right) => real(left).toLowerCase() === real(right).toLowerCase();
const sha256 = file => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const providerHits = () => JSON.parse(fs.readFileSync(path.join(path.dirname(providerFile), 'provider-hits.json'), 'utf8'));
const videoSubmissions = () => providerHits().filter(hit => hit.method === 'POST' && hit.path === '/video_generation');

async function api(route) {
  return page.evaluate(async route => {
    const bootstrap = window.__JIURI_BOOTSTRAP__;
    const response = await fetch(bootstrap.apiBaseUrl + '/api/v1' + route,
      {headers: {Authorization: 'Bearer ' + bootstrap.sessionToken}});
    if (!response.ok) throw new Error(route + ': ' + response.status);
    return response.json();
  }, route);
}

async function captureAction(label, expected, kind, button) {
  const before = await app.evaluate(() => globalThis.__JIURI_VERIFY_SHELL_ACTIONS__.length);
  await button.click();
  await poll(async () => (await app.evaluate(() => globalThis.__JIURI_VERIFY_SHELL_ACTIONS__.length)) > before,
    'desktop shell action ' + label, 15000);
  const calls = await app.evaluate(() => globalThis.__JIURI_VERIFY_SHELL_ACTIONS__);
  const call = calls[before];
  assert.equal(calls.length, before + 1, 'One shell operation per action');
  assert.equal(call.method, 'openPath');
  assert.ok(samePath(call.path, expected), label + ': wrong IPC target');
  const stat = fs.statSync(call.path);
  assert.equal(kind === 'file' ? stat.isFile() : stat.isDirectory(), true);
  report.desktopActions.push({label, ...call, expected: real(expected), exists: true, kind,
    ...(kind === 'file' ? {bytes: stat.size, sha256: sha256(call.path)} : {})});
}

async function desktopActions() {
  await page.locator('[data-view="agent-chat"]').click();
  await page.getByTestId('execution-result').last().waitFor({timeout: 60000});
  const selected = await api('/agent/selection/agent');
  assert.equal(selected.session_id, baseline.agent.session.session_id);
  const snapshot = await api('/agent/sessions/' + selected.session_id);
  assert.equal(snapshot.plan.revision, baseline.agent.plan.revision);
  assert.equal(snapshot.plan.generated_by, baseline.agent.plan.generated_by);
  report.session = {id: selected.session_id, revision: snapshot.plan.revision,
    generatedBy: snapshot.plan.generated_by};
  const result = page.getByTestId('execution-result').last();
  const output = await result.locator('.result-path').first().getAttribute('title');
  assert.ok(output && baseline.agentTasks.some(task => task.result.output_files.includes(output)));
  const expectedDirectory = path.dirname(output);
  await captureAction('Agent 成片卡打开文件夹', expectedDirectory, 'directory',
    result.getByRole('button', {name: '打开文件夹', exact: true}));
  await result.getByTestId('result-preview').first().click();
  const dialog = page.getByRole('dialog');
  await dialog.waitFor();
  await poll(() => dialog.locator('video').evaluate(video => video.readyState >= 2 && video.videoWidth > 0),
    'reopened result playback');
  report.playback = await dialog.locator('video').evaluate(video => ({width: video.videoWidth,
    height: video.videoHeight, duration: video.duration}));
  await captureAction('预览弹窗用系统播放器打开', output, 'file',
    dialog.getByRole('button', {name: '用系统播放器打开', exact: true}));
  await captureAction('预览弹窗打开所在文件夹', expectedDirectory, 'directory',
    dialog.getByRole('button', {name: '打开所在文件夹', exact: true}));
  await page.screenshot({path: path.join(lab, 'desktop-result-actions.png')});
  report.screenshots.push('desktop-result-actions.png');
  await dialog.getByRole('button', {name: '关闭预览', exact: true}).click();
  report.desktopActionsVerified = true;
}

async function recovery() {
  const hitsBefore = videoSubmissions();
  await poll(() => page.evaluate(async () => {
    const info = await window.jiuriDesktop.legacyInfo();
    return info.ready === true && info.state === 'ready';
  }), 'bundled engine readiness', 180000);

  await page.locator('[data-view="settings"]').click();
  await page.getByTestId('hub-uses').waitFor();
  await page.getByTestId('hub-add-provider').click();
  const localId = await page.getByTestId('hub-field-id').inputValue();
  await page.getByTestId('hub-field-name').fill('本机恢复验收视频');
  await page.getByTestId('hub-field-protocol').selectOption('minimax');
  await page.getByTestId('hub-field-base').fill(provider.base);
  await page.getByTestId('hub-field-key').fill('local-package-verification');
  await page.getByTestId('hub-nav-uses').click();
  const use = page.getByTestId('hub-use-video_i2v');
  await use.getByTestId('hub-use-provider').selectOption(localId);
  await use.getByTestId('hub-use-model').fill('package-local-video');
  const savedPromise = page.waitForResponse(response => response.request().method() === 'PUT' &&
    response.url().endsWith('/api/v1/settings/models'), {timeout: 135000});
  await page.getByTestId('hub-save').click();
  const saved = await savedPromise;
  assert.equal(saved.status(), 200, 'Local recovery provider must be saved');
  await page.getByTestId('hub-message').filter({hasText: '已保存，并已写入剪辑引擎'}).waitFor();
  const hub = await api('/settings/models');
  const assigned = hub.providers.find(item => item.id === hub.assignments.video_i2v.provider);
  assert.equal(assigned.base_url.replace(/\/+$/, ''), provider.base);
  assert.equal(assigned.protocol, 'minimax');
  assert.equal(hub.assignments.video_i2v.model, 'package-local-video');
  report.recoveryProvider = {base: provider.base, protocol: assigned.protocol,
    model: hub.assignments.video_i2v.model, hitsBefore: hitsBefore.length};

  const request = baseline.completedTask.request;
  const seeded = await page.evaluate(({request, outputDir}) => {
    const existing = JSON.parse(localStorage.getItem('jiuri_replicate_draft_v1') || 'null');
    const draft = existing?.referenceAssetId === request.inputs.reference_asset_id && existing.shots?.length
      ? existing : {version: 1, referenceAssetId: request.inputs.reference_asset_id,
        shots: request.inputs.shot_mapping, options: request.options, outputDir,
        subMode: 'quick', shotSources: {}};
    draft.outputDir = outputDir;
    draft.subMode = 'quick';
    localStorage.setItem('jiuri_replicate_draft_v1', JSON.stringify(draft));
    for (const key of ['jiuri_video_generation_job', 'jiuri_video_generation_pending',
      'jiuri_video_generation_form_v1', 'jiuri_video_generation_target_v1']) localStorage.removeItem(key);
    return {source: draft === existing ? 'existing-copied-profile' : 'baseline-completed-task', draft};
  }, {request, outputDir: path.join(lab, 'outputs')});
  report.recoveryDraft = seeded;
  await page.reload();
  await page.locator('[data-view="replicate"]').click();
  await page.getByTestId('generate-shot-shot_001').waitFor();
  await page.getByTestId('generate-shot-shot_001').click();
  await page.getByTestId('video-reference-frame').click();
  await poll(() => page.getByTestId('video-frame-preview').evaluate(image => image.naturalWidth > 0),
    'reference first frame');
  const prompt = '包内响应恢复验收 ' + crypto.randomUUID();
  await page.locator('textarea').fill(prompt);
  await page.getByTestId('video-output-path').fill(path.join(lab, 'recovered-generated.mp4'));
  await page.getByTestId('video-resolution').fill('1080P');
  await page.getByTestId('video-duration').fill('6');
  await poll(() => page.getByTestId('video-fee-confirm').isEnabled(), 'video capability after resolution change');
  await page.getByTestId('video-fee-confirm').check();
  await page.reload();
  await page.locator('[data-view="replicate"]').click();
  await page.getByTestId('replicate-resume-video').click();
  assert.equal(await page.locator('textarea').inputValue(), prompt);
  assert.equal(await page.getByTestId('video-resolution').inputValue(), '1080P');
  assert.equal(await page.getByTestId('video-duration').inputValue(), '6');
  assert.equal(await page.getByTestId('video-fee-confirm').isChecked(), false);
  await poll(() => page.getByTestId('video-fee-confirm').isEnabled(), 'restored video capability');
  await page.getByTestId('video-fee-confirm').check();

  const submissions = [];
  let original;
  let interceptionError;
  await page.route('**/api/v1/video/gen', async route => {
    try {
      submissions.push(route.request().postDataJSON());
      const response = await route.fetch();
      original = await response.json();
      assert.equal(response.status(), 200);
      assert.ok(original.job_id);
    } catch (error) {
      interceptionError = error;
    } finally {
      await route.abort('connectionreset');
    }
  }, {times: 1});
  await page.getByTestId('video-submit').click();
  await page.getByTestId('video-recover-submit').waitFor();
  if (interceptionError) throw interceptionError;
  await poll(() => page.getByTestId('video-recover-submit').isEnabled(), 'recoverable lost response');
  assert.equal(submissions.length, 1);
  assert.equal(submissions[0].resolution, '1080P');
  assert.equal(submissions[0].duration, 6);
  assert.match(submissions[0].provider_signature, /^[a-f0-9]{64}$/);
  assert.ok(original?.job_id);
  const pending = await page.evaluate(() => JSON.parse(localStorage.getItem('jiuri_video_generation_pending')));
  assert.equal(pending.recoverable, true);
  assert.deepEqual(pending.payload, submissions[0]);
  await page.reload();
  await page.locator('[data-view="replicate"]').click();
  assert.equal(await page.getByTestId('replicate-resume-video').innerText(), '恢复视频生成提交');
  await page.getByTestId('replicate-resume-video').click();
  assert.match(await page.getByTestId('video-shot-target').innerText(), /shot_001/);
  assert.equal(await page.getByTestId('video-submit').isDisabled(), true);
  const recoveredPromise = page.waitForResponse(response => response.request().method() === 'POST' &&
    response.url().endsWith('/api/v1/video/gen'));
  await page.getByTestId('video-recover-submit').click();
  const response = await recoveredPromise;
  assert.equal(response.status(), 200);
  submissions.push(response.request().postDataJSON());
  const recovered = await response.json();
  assert.equal(recovered.job_id, original.job_id);
  assert.equal(recovered.duplicate, true);
  assert.deepEqual(submissions[1], submissions[0]);
  await page.getByTestId('video-output').waitFor({timeout: 90000});
  await page.reload();
  await page.locator('[data-view="replicate"]').click();
  await page.getByTestId('replicate-resume-video').click();
  await page.getByTestId('video-output').waitFor({timeout: 90000});
  await page.getByRole('button', {name: '导入素材库并预览', exact: true}).click();
  await poll(() => page.getByTestId('video-output').locator('video').evaluate(video => video.readyState >= 2),
    'recovered video playback');
  assert.equal(await page.evaluate(() => localStorage.getItem('jiuri_video_generation_pending')), null);
  const output = path.join(lab, 'recovered-generated.mp4');
  assert.ok(fs.statSync(output).isFile());
  await page.screenshot({path: path.join(lab, 'recovered-generated-preview.png')});
  report.screenshots.push('recovered-generated-preview.png');
  await page.getByTestId('video-apply-shot').click();
  await page.getByTestId('replicate-quick-mode').waitFor();
  const generatedAssetId = await page.locator('.shot-row .source-section select').first().inputValue();
  assert.ok(generatedAssetId && generatedAssetId !== seeded.draft.shots[0].source_asset_id);
  await page.reload();
  await page.locator('[data-view="replicate"]').click();
  await poll(async () => (await page.locator('.shot-row .source-section select').first().inputValue()) === generatedAssetId,
    'recovered shot mapping after refresh');
  const restored = await page.evaluate(() => JSON.parse(localStorage.getItem('jiuri_replicate_draft_v1')));
  assert.equal(restored.shots[0].source_asset_id, generatedAssetId);
  assert.deepEqual(restored.shots.map(shot => [shot.reference_start_seconds, shot.reference_end_seconds]),
    seeded.draft.shots.map(shot => [shot.reference_start_seconds, shot.reference_end_seconds]));
  await poll(() => {
    try { return videoSubmissions().filter(hit => hit.prompt === prompt).length === 1; }
    catch { return false; }
  }, 'provider submission evidence', 15000);
  const hitsAfter = videoSubmissions();
  assert.equal(hitsAfter.length - hitsBefore.length, 1);
  const actual = hitsAfter.find(hit => hit.prompt === prompt);
  assert.equal(actual.resolution, '1080P');
  assert.equal(actual.duration, 6);
  report.recovery = {ok: true, browserSubmissions: submissions, original, recovered,
    modelSubmissions: 1, providerSubmissionsBefore: hitsBefore.length,
    providerSubmissionsAfter: hitsAfter.length, pendingCleared: true, generatedAssetId,
    mappingRecovered: true, output: {path: output, bytes: fs.statSync(output).size, sha256: sha256(output)}};
  await page.screenshot({path: path.join(lab, 'recovered-shot-mapping.png')});
  report.screenshots.push('recovered-shot-mapping.png');
}

(async () => {
  try {
    const sourceData = path.join(previous, 'data');
    assert.ok(fs.statSync(sourceData).isDirectory());
    fs.cpSync(sourceData, dataDir, {recursive: true, errorOnExist: true, force: false,
      filter: source => !['SingletonLock', 'SingletonCookie', 'SingletonSocket', 'lockfile']
        .includes(path.basename(source))});
    report.dataCopy = {source: sourceData, destination: dataDir};
    const env = {...process.env, JIURI_UPDATE_DISABLE: '1', JIURI_SHELL_HEADLESS: '1'};
    delete env.ELECTRON_RUN_AS_NODE;
    delete env.JIURI_NO_LEGACY;
    app = await _electron.launch({executablePath, args: ['--data-dir=' + dataDir],
      cwd: path.dirname(executablePath), env, timeout: 90000});
    await app.evaluate(({shell}) => {
      globalThis.__JIURI_VERIFY_SHELL_ACTIONS__ = [];
      shell.openPath = async target => {
        globalThis.__JIURI_VERIFY_SHELL_ACTIONS__.push({method: 'openPath', path: target});
        return '';
      };
      shell.showItemInFolder = target => {
        globalThis.__JIURI_VERIFY_SHELL_ACTIONS__.push({method: 'showItemInFolder', path: target});
      };
    });
    page = await app.firstWindow({timeout: 90000});
    page.on('pageerror', error => report.errors.push(error.message));
    await page.route('**/*', route => {
      const host = new URL(route.request().url()).hostname;
      if (['127.0.0.1', 'localhost'].includes(host)) return route.continue();
      report.network.push(host);
      return route.abort();
    });
    await page.waitForFunction(() => window.__JIURI_BOOTSTRAP__?.sessionToken);
    await desktopActions();
    if (verifyRecovery) await recovery();
    assert.deepEqual(report.errors, []);
    assert.deepEqual(report.network, []);
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    if (page && !page.isClosed()) {
      report.body = await page.locator('body').innerText().catch(() => '');
      await page.screenshot({path: path.join(lab, 'failure.png')}).catch(() => {});
    }
    throw error;
  } finally {
    if (app) await app.close().catch(() => {});
    fs.writeFileSync(path.join(lab, 'recovery-actions.json'), JSON.stringify(report, null, 2));
  }
})().then(() => console.log(JSON.stringify({ok: true, desktopActions: report.desktopActions.length,
  recovery: Boolean(report.recovery?.ok), paidCalls: 0})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
