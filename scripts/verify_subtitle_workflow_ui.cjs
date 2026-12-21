'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { chromium } = require('../desktop/electron/node_modules/playwright');

assert.ok(process.env.JIURI_SUBTITLE_LAB, '请指定 JIURI_SUBTITLE_LAB');
const lab = path.resolve(process.env.JIURI_SUBTITLE_LAB);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
assert.match(config.base, /^http:\/\/127\.0\.0\.1:\d+$/);
const token = config.token || config.sessionToken;
assert.ok(token, '隔离服务缺少鉴权信息');
const assetId = config.asset_id || config.assetId;
const seededSession = config.session_id || config.sessionId;
assert.ok(assetId && seededSession, '隔离服务须提供素材与会话标识');
const report = { ok: false, base: config.base, startedAt: new Date().toISOString(), checks: [],
  screenshots: [], layouts: [], requests: [], errors: [], externalRequests: [], paidCalls: 0, media: [] };
let browser;
let page;
async function api(endpoint, body, method = body === undefined ? 'GET' : 'POST') {
  const response = await fetch(`${config.base}/api/v1${endpoint}`, { method,
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body) });
  const value = await response.json();
  assert.ok(response.ok, `${endpoint}: HTTP ${response.status} ${value.detail?.message || value.error?.message || ''}`);
  return value;
}
async function poll(action, timeout = 60000) {
  const until = Date.now() + timeout;
  while (Date.now() < until) { const value = await action(); if (value) return value; await page.waitForTimeout(150); }
  throw new Error('等待字幕工作流状态超时');
}
async function check(name, action) {
  try { const detail = await action(); report.checks.push({ name, ok: true, ...(detail === undefined ? {} : { detail }) }); }
  catch (error) { report.checks.push({ name, ok: false, error: error.message }); throw error; }
}
async function run() {
  try {
    const chrome = ['C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe', config.browser].find(value => value && fs.existsSync(value));
    assert.ok(chrome, '找不到浏览器');
    browser = await chromium.launch({ executablePath: chrome, headless: true });
    report.browser = browser.version();
    const context = await browser.newContext({ viewport: { width: 1340, height: 954 }, serviceWorkers: 'block' });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol) && !['127.0.0.1', 'localhost'].includes(url.hostname)) {
        report.externalRequests.push({ origin: url.origin, pathname: url.pathname }); return route.abort('blockedbyclient');
      }
      return route.continue();
    });
    page = await context.newPage(); page.setDefaultTimeout(20000);
    page.on('pageerror', error => report.errors.push(error.message));
    page.on('request', request => {
      const url = new URL(request.url());
      if (url.pathname.startsWith('/api/')) report.requests.push({ method: request.method(), pathname: url.pathname });
    });
    const workspace = () => page.getByTestId('subtitle-workspace');
    const prefix = `/agent/sessions/${seededSession}`;
    const capture = async name => { await page.screenshot({ path: path.join(lab, name), fullPage: true }); report.screenshots.push(name); };
    const open = async () => {
      await page.getByTestId('creation-workbench').waitFor();
      if (await page.getByTestId('continue-session').isVisible()) await page.getByTestId('continue-session').click();
      await page.getByTestId('agent-message-input').waitFor();
      await page.getByTestId('show-subtitle-workspace').click(); await workspace().waitFor();
    };
    const toolResponse = name => page.waitForResponse(response => response.request().method() === 'POST' && response.url().endsWith(`/tools/${name}`));
    const waitText = expected => page.waitForFunction(text => document.querySelector('[data-testid="subtitle-cue-text"]')?.value === text, expected);
    async function selectSession(sid) {
      const selected = await api('/agent/selection/agent');
      await api('/agent/selection/agent', { session_id: sid, expected_revision: selected.revision }, 'PUT');
      await page.reload({ waitUntil: 'domcontentloaded' }); await page.getByTestId('creation-workbench').waitFor(); await open();
    }
    async function exportAndConfirm(format) {
      const beforeTasks = (await api('/tasks')).tasks;
      await page.getByTestId('show-subtitle-workspace').click();
      const prepared = toolResponse('export_subtitle');
      await page.getByTestId(`subtitle-export-${format}`).click();
      const preparedResponse = await prepared; assert.equal(preparedResponse.status(), 200);
      const summary = (await preparedResponse.json()).result;
      assert.equal(summary.requires_confirmation, true);
      assert.equal((await api('/tasks')).tasks.length, beforeTasks.length, '确认前不应创建导出任务');
      assert.ok(summary.confirmation?.confirmation_id, '导出摘要缺少确认标识');
      const exactConfirmation = page.locator(`[data-testid="execution-confirmation"][data-confirmation-id="${summary.confirmation.confirmation_id}"]`);
      await exactConfirmation.waitFor();
      await exactConfirmation.getByTestId('subtitle-confirmation-summary').waitFor();
      await exactConfirmation.getByTestId('confirm-execution').click();
      const task = await poll(async () => {
        const tasks = (await api('/tasks')).tasks.filter(value => !beforeTasks.some(prior => prior.task_id === value.task_id));
        const current = tasks[0];
        if (current && ['failed', 'cancelled'].includes(current.state)) throw new Error(`字幕导出失败：${current.error?.message || current.state}`);
        return current?.state === 'succeeded' ? current : null;
      });
      const detail = await api(`/tasks/${task.task_id}`);
      assert.equal(detail.state, 'succeeded'); assert.equal(detail.result.output_files.length, 1);
      return detail;
    }
    let jobId;
    await check('首页精剪入口进入当前会话字幕工作区', async () => {
      await page.goto(config.base, { waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await page.getByTestId('workflow-refine').click(); await page.getByTestId('open-subtitle-workspace').click();
      await workspace().waitFor();
      assert.equal((await api('/agent/selection/agent')).session_id, seededSession);
      await page.getByTestId('subtitle-asset').selectOption(assetId);
      assert.equal(await page.getByTestId('subtitle-allow-download').isChecked(), false);
      assert.equal(await page.getByTestId('subtitle-transcribe').isDisabled(), true);
    });
    await check('本地识别作业查询并导入两条中文字幕', async () => {
      await page.getByTestId('subtitle-allow-download').check();
      const started = toolResponse('start_subtitle_transcription'); await page.getByTestId('subtitle-transcribe').click();
      const response = await started; assert.equal(response.status(), 200); jobId = (await response.json()).result.job_id;
      assert.ok(jobId); report.jobId = jobId;
      await poll(async () => {
        const state = await api(`${prefix}/tools/observe_subtitle_transcription`, { args: { job_id: jobId } });
        if (state.result.state === 'failed') throw new Error(state.result.error?.message || '字幕识别失败');
        return ['succeeded', 'completed'].includes(state.result.state) ? state.result : null;
      });
      await page.getByTestId('subtitle-observe').click();
      await poll(async () => !(await page.getByTestId('subtitle-import-job').isDisabled()));
      const imported = toolResponse('import_subtitle_transcription'); await page.getByTestId('subtitle-import-job').click();
      assert.equal((await imported).status(), 200);
      await page.getByTestId('subtitle-cue').nth(1).waitFor(); assert.equal(await page.getByTestId('subtitle-cue').count(), 2);
      const document = (await api(prefix)).subtitle_draft;
      assert.equal(document.revision, 1); assert.equal(document.cues[0].start, 0.5); assert.equal(document.cues[1].end, 4.8);
      assert.match(document.cues.map(cue => cue.text).join(''), /[\u4e00-\u9fff]/);
      report.imported = document; await capture('subtitle-ui-imported.png');
    });
    const edited = '一起读书，发现更大的世界';
    await check('时间文字编辑与撤销后保存v2', async () => {
      const input = page.getByTestId('subtitle-cue-text').first();
      const original = await input.inputValue(); await input.fill('准备撤销的编辑');
      await page.getByTestId('subtitle-undo').click(); assert.equal(await input.inputValue(), original);
      await input.fill(edited); await page.getByTestId('subtitle-cue-start').first().fill('0.6');
      const saved = toolResponse('save_subtitle_draft'); await page.getByTestId('subtitle-save').click();
      assert.equal((await saved).status(), 200); await page.getByTestId('subtitle-status').filter({ hasText: 'v2' }).waitFor();
      const document = (await api(prefix)).subtitle_draft;
      assert.equal(document.revision, 2); assert.equal(document.cues[0].text, edited); assert.equal(document.cues[0].start, 0.6);
      report.saved = document;
    });
    await check('定位原视频对应字幕时间', async () => {
      await page.getByTestId('subtitle-locate').first().click();
      await page.getByRole('dialog').waitFor();
      await page.waitForFunction(() => [...document.querySelectorAll('video')].some(video => video.readyState >= 2 && video.currentTime > 0.4));
      report.seek = await page.locator('video').evaluate(video => ({ currentTime: video.currentTime, duration: video.duration, width: video.videoWidth }));
      assert.ok(report.seek.width > 0); await capture('subtitle-ui-source-seek.png'); await page.keyboard.press('Escape');
    });
    await check('确认导出SRT任务与鉴权文本读取', async () => {
      const task = await exportAndConfirm('srt'); report.srtTask = task;
      const response = await fetch(`${config.base}/api/v1/tasks/${task.task_id}/outputs/0/media`, { headers: { Authorization: `Bearer ${token}` } });
      assert.ok(response.ok); const text = await response.text(); assert.match(text, /-->/); assert.ok(text.includes(edited));
      report.srt = { taskId: task.task_id, characters: text.length, editedTextPresent: true };
      await poll(async () => await page.getByTestId('result-open-subtitle').count() > 0);
      await capture('subtitle-ui-srt-result.png');
    });
    await check('确认字幕视频导出并完整FFmpeg解码', async () => {
      const task = await exportAndConfirm('video'); report.videoTask = task;
      const filename = path.resolve(task.result.output_files[0]); assert.ok(filename.startsWith(lab + path.sep));
      const decoded = spawnSync('ffmpeg', ['-hide_banner', '-v', 'error', '-i', filename, '-f', 'null', '-'], { encoding: 'utf8', timeout: 60000, windowsHide: true });
      assert.equal(decoded.status, 0, decoded.stderr); report.media.push({ path: filename, bytes: fs.statSync(filename).size, decoded: true });
      const result = page.locator(`[data-testid="execution-result"][data-task-id="${task.task_id}"]`);
      await result.getByTestId('result-preview').click();
      await page.waitForFunction(() => [...document.querySelectorAll('video')].some(video => video.readyState >= 2 && video.videoWidth > 0));
      await capture('subtitle-ui-render-playback.png'); await page.keyboard.press('Escape');
    });
    await check('刷新恢复字幕版本与识别作业标识', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' }); await page.getByTestId('creation-workbench').waitFor(); await open();
      await waitText(edited); assert.match(await workspace().locator('.subtitle-meta').innerText(), /v2/);
      assert.match(await page.getByTestId('subtitle-job').innerText(), new RegExp(jobId));
      assert.equal((await api(prefix)).subtitle_draft.revision, 2);
      await capture('subtitle-ui-recovered.png');
    });
    await check('脏稿冲突保留与无效字幕区间拒绝', async () => {
      const localText = '本窗口未保存字幕'; await page.getByTestId('subtitle-cue-text').first().fill(localText);
      const current = (await api(prefix)).subtitle_draft; const cues = JSON.parse(JSON.stringify(current.cues)); cues[0].text = '后台版本3';
      await api(`${prefix}/tools/save_subtitle_draft`, { args: { asset_id: assetId, cues, base_revision: 2, client_request_id: `subtitle-bg-${Date.now()}` } });
      const failed = toolResponse('save_subtitle_draft'); await page.getByTestId('subtitle-save').click();
      assert.ok((await failed).status() >= 400); await page.getByTestId('subtitle-error').waitFor();
      assert.equal(await page.getByTestId('subtitle-cue-text').first().inputValue(), localText);
      report.conflict = await page.getByTestId('subtitle-error').innerText();
      await page.getByTestId('subtitle-reload').click(); await waitText('后台版本3');
      const requestCount = report.requests.filter(item => item.pathname.endsWith('/tools/save_subtitle_draft')).length;
      await page.getByTestId('subtitle-cue-end').first().fill('0.1'); await page.getByTestId('subtitle-save').click();
      await page.getByTestId('subtitle-error').filter({ hasText: '有效字幕区间' }).waitFor();
      assert.equal(report.requests.filter(item => item.pathname.endsWith('/tools/save_subtitle_draft')).length, requestCount);
      assert.equal((await api(prefix)).subtitle_draft.revision, 3); await capture('subtitle-ui-conflict-invalid.png');
      await page.getByTestId('subtitle-reload').click(); await waitText('后台版本3');
    });
    await check('会话切换字幕内容隔离', async () => {
      const created = await api('/agent/sessions', { workspace: 'agent' }); const other = created.session.session_id;
      await selectSession(other); assert.equal(await page.getByTestId('subtitle-cue').count(), 0);
      assert.equal((await api(`/agent/sessions/${other}`)).subtitle_draft ?? null, null);
      await selectSession(seededSession); await waitText('后台版本3'); assert.equal(await page.getByTestId('subtitle-cue').count(), 2);
      report.otherSessionId = other;
    });
    for (const viewport of [{ width: 1340, height: 954 }, { width: 683, height: 512 }]) {
      await check(`${viewport.width}x${viewport.height}字幕布局与操作可达`, async () => {
        await page.setViewportSize(viewport); await page.getByTestId('subtitle-cue-text').first().scrollIntoViewIfNeeded();
        const geometry = await workspace().evaluate(element => {
          const content = document.querySelector('.content-viewport');
          return { width: element.getBoundingClientRect().width, clientWidth: element.clientWidth, scrollWidth: element.scrollWidth,
            contentClient: content.clientWidth, contentScroll: content.scrollWidth,
            documentClient: document.documentElement.clientWidth, documentScroll: document.documentElement.scrollWidth };
        });
        assert.ok(geometry.width > 0); assert.ok(geometry.scrollWidth <= geometry.clientWidth + 1);
        assert.ok(geometry.contentScroll <= geometry.contentClient + 1); assert.ok(geometry.documentScroll <= geometry.documentClient + 1);
        await page.getByTestId('subtitle-cue-text').first().click({ trial: true });
        await page.getByTestId('subtitle-reload').click({ trial: true }); report.layouts.push({ viewport, ...geometry });
        await capture(`subtitle-ui-${viewport.width}x${viewport.height}.png`);
      });
    }
    await check('请求与输出状态读回', async () => {
      assert.deepEqual(report.errors, []); assert.deepEqual(report.externalRequests, []);
      assert.equal(report.media.length, 1); assert.equal((await api('/tasks')).tasks.length, 2);
      const hits = path.join(lab, 'provider-hits.json');
      if (fs.existsSync(hits)) assert.deepEqual(JSON.parse(fs.readFileSync(hits, 'utf8')), []);
    });
    report.ok = true;
  } catch (error) {
    report.error = error.stack; process.exitCode = 1;
    if (page) await page.screenshot({ path: path.join(lab, 'subtitle-ui-failure.png'), fullPage: true }).catch(() => {});
  } finally {
    if (browser) await browser.close().catch(() => {});
    report.finishedAt = new Date().toISOString(); const filename = path.join(lab, 'subtitle-ui-report.json');
    fs.writeFileSync(filename, JSON.stringify(report, null, 2) + '\n');
    console.log(JSON.stringify({ ok: report.ok, checks: report.checks.length, report: filename, screenshots: report.screenshots, media: report.media }));
    if (report.error) console.error(report.error);
  }
}
run().catch(error => { console.error(error.message); process.exitCode = 1; });
