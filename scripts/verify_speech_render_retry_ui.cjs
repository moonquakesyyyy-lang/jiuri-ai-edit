'use strict';

const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const loadedScriptSha256 = crypto.createHash('sha256').update(fs.readFileSync(__filename)).digest('hex');
const labValue = process.env.JIURI_SPEECH_RENDER_LAB;
assert.ok(labValue, '请指定 JIURI_SPEECH_RENDER_LAB');
const lab = path.resolve(labValue);
assert.ok(fs.existsSync(lab) && fs.statSync(lab).isDirectory(), '验收 lab 不存在');
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const base = String(config.base || '').replace(/\/+$/, '');
const token = String(config.token || 'speech-render-local-only');
const baseUrl = new URL(base);
assert.equal(baseUrl.protocol, 'http:');
assert.ok(['127.0.0.1', 'localhost'].includes(baseUrl.hostname), 'base 必须是 loopback');
assert.equal(config.retryMode, true);
assert.ok(config.sessionId && config.speechId && config.speechRevision, '缺少会话或口播文稿');
assert.ok(config.videoAssetId && config.interruptedTaskId && config.interruptedRequest, '缺少中断任务');
assert.ok(Array.isArray(config.audioAssetIds) && config.audioAssetIds.length === 2, '缺少两段音轨');
assert.ok(config.outputs && fs.existsSync(config.outputs), 'outputs 不存在');
assert.ok(config.sourcePath && fs.existsSync(config.sourcePath), 'sourcePath 不存在');

const report = {
  ok: false,
  mode: 'local-controlled-speech-render-retry',
  startedAt: new Date().toISOString(),
  script: __filename,
  scriptSha256: loadedScriptSha256,
  lab,
  base,
  sessionId: config.sessionId,
  paidCalls: 0,
  checks: [],
  requests: [],
  failedResponses: [],
  externalRequests: [],
  pageErrors: [],
  consoleErrors: [],
  screenshots: [],
  layouts: [],
  media: [],
};
let browser;
let page;

function writeJson(name, value) {
  const filename = path.join(lab, name);
  fs.writeFileSync(filename, `${JSON.stringify(value, null, 2)}\n`, 'utf8');
  return filename;
}

function writeReport() {
  return writeJson('speech-render-retry-ui-report.json', report);
}

function writeEvidence() {
  return writeJson('speech-render-retry-ui-evidence.json', {
    sessionId: config.sessionId,
    scriptSha256: loadedScriptSha256,
    sourceTaskId: config.interruptedTaskId,
    retry: report.retry,
    child: report.child,
    media: report.media,
    environment: report.environment,
    paidCalls: 0,
  });
}

async function apiRaw(method, endpoint, body, timeout = 60000) {
  const response = await fetch(`${base}/api/v1${endpoint}`, {
    method,
    signal: AbortSignal.timeout(timeout),
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: 'application/json',
      ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const raw = await response.text();
  let payload = {};
  if (raw) {
    try { payload = JSON.parse(raw); }
    catch { payload = {}; }
  }
  return { status: response.status, ok: response.ok, payload };
}

async function api(method, endpoint, body, timeout) {
  const response = await apiRaw(method, endpoint, body, timeout);
  assert.ok(response.ok, `${method} ${endpoint}: HTTP ${response.status}`);
  return response.payload;
}

function errorCode(payload) {
  return payload?.detail?.code || payload?.error?.code || payload?.result?.code || payload?.code || '';
}

async function snapshot() {
  return api('GET', `/agent/sessions/${config.sessionId}`);
}

async function task(taskId) {
  return api('GET', `/tasks/${taskId}`);
}

async function speechTasks() {
  const value = await api('GET', '/tasks?limit=200');
  return (value.tasks || []).filter(item => item.type === 'speech_render');
}

function pendingRetries(value, sourceTaskId) {
  return (value.pending_confirmations || []).filter(item =>
    item.action === 'speech_render' && item.args?.source_task_id === sourceTaskId);
}

function withoutClientRequestId(value) {
  if (Array.isArray(value)) return value.map(withoutClientRequestId);
  if (!value || typeof value !== 'object') return value;
  const copy = {};
  for (const [key, item] of Object.entries(value)) {
    if (key !== 'client_request_id') copy[key] = withoutClientRequestId(item);
  }
  return copy;
}

async function poll(action, timeout = 60000, interval = 200, label = '状态') {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await action();
    if (value) return value;
    await new Promise(resolve => setTimeout(resolve, interval));
  }
  throw new Error(`等待${label}超时`);
}

async function check(name, action) {
  try {
    const detail = await action();
    report.checks.push({ name, ok: true, ...(detail === undefined ? {} : { detail }) });
    return detail;
  } catch (error) {
    report.checks.push({ name, ok: false, error: error.message });
    throw error;
  }
}

function readJson(name, fallback) {
  const filename = path.join(lab, name);
  if (!fs.existsSync(filename)) return fallback;
  try { return JSON.parse(fs.readFileSync(filename, 'utf8')); }
  catch { return fallback; }
}

function hashFile(filename) {
  return crypto.createHash('sha256').update(fs.readFileSync(filename)).digest('hex');
}

async function run() {
  let sourcePublicClientId = '';
  let retryPublicClientId = '';
  let retryConfirmationId = '';
  let childTaskId = '';
  try {
    const originalTask = await task(config.interruptedTaskId);
    assert.equal(originalTask.state, 'failed');
    assert.equal(errorCode(originalTask), 'E_INTERRUPTED');
    assert.deepEqual(withoutClientRequestId(originalTask.request),
      withoutClientRequestId(config.interruptedRequest));
    const initial = await snapshot();
    assert.equal(initial.speech_draft.speech_id, config.speechId);
    assert.equal(initial.speech_draft.revision, config.speechRevision);
    assert.equal(initial.speech_audio_assets.length, 2);
    const sourceRecord = (initial.speech_renders || []).find(item =>
      item.task_id === config.interruptedTaskId);
    assert.ok(sourceRecord?.client_request_id, 'snapshot 缺少原失败口播请求');
    sourcePublicClientId = sourceRecord.client_request_id;
    assert.equal((await speechTasks()).length, 1);

    const chrome = [
      process.env.JIURI_BROWSER,
      'C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
      config.browser,
    ].filter(Boolean).find(candidate => fs.existsSync(candidate));
    assert.ok(chrome, '找不到浏览器');
    browser = await chromium.launch({ executablePath: chrome, headless: true });
    report.browser = browser.version();
    const context = await browser.newContext({
      viewport: { width: 1340, height: 954 },
      serviceWorkers: 'block',
      acceptDownloads: true,
    });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol)
        && !['127.0.0.1', 'localhost'].includes(url.hostname)) {
        report.externalRequests.push({
          method: route.request().method(),
          origin: url.origin,
          pathname: url.pathname,
        });
        return route.abort('blockedbyclient');
      }
      return route.continue();
    });
    page = await context.newPage();
    page.setDefaultTimeout(30000);
    page.on('pageerror', error => report.pageErrors.push(error.message));
    page.on('console', message => {
      if (message.type() === 'error') report.consoleErrors.push(message.text());
    });
    page.on('request', request => {
      const url = new URL(request.url());
      if (url.pathname.startsWith('/api/')) {
        report.requests.push({ method: request.method(), origin: url.origin, pathname: url.pathname });
      }
    });
    page.on('response', response => {
      const url = new URL(response.url());
      if (url.pathname.startsWith('/api/') && response.status() >= 400) {
        report.failedResponses.push({
          status: response.status(),
          method: response.request().method(),
          pathname: url.pathname,
        });
      }
    });

    const workspace = () => page.getByTestId('speech-draft-workspace');
    const renderPanel = () => page.getByTestId('speech-render-panel');
    const waitTool = tool => page.waitForResponse(response =>
      response.request().method() === 'POST' && response.url().endsWith(`/tools/${tool}`));
    const capture = async name => {
      await page.screenshot({ path: path.join(lab, name), fullPage: true, animations: 'disabled' });
      report.screenshots.push(name);
    };
    const normalizeCreationStart = async () => {
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('creation-workbench').waitFor();
      const back = page.getByTestId('back-to-creation-start');
      if (await back.isVisible().catch(() => false)) await back.click();
      await page.getByTestId('creation-start').waitFor({ state: 'visible' });
      await page.getByTestId('current-session-id').filter({ hasText: config.sessionId }).waitFor();
    };
    const openSpeech = async () => {
      await normalizeCreationStart();
      const avatar = page.getByTestId('workflow-avatar');
      const openButton = page.getByTestId('open-speech-workspace');
      if (!(await openButton.isVisible().catch(() => false))) {
        if (await avatar.getAttribute('aria-expanded') !== 'true') await avatar.click();
      }
      await openButton.waitFor({ state: 'visible' });
      await openButton.click();
      await page.getByTestId('creation-conversation').waitFor({ state: 'visible' });
      await workspace().waitFor({ state: 'visible' });
      await renderPanel().waitFor({ state: 'visible' });
    };

    await check('首页口播工作区显示 E_INTERRUPTED 原失败与原配置重试入口', async () => {
      await page.goto(base, { waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await normalizeCreationStart();
      await openSpeech();
      const result = page.locator(
        `[data-testid="speech-render-result"][data-task-id="${config.interruptedTaskId}"]`,
      );
      await result.waitFor({ state: 'visible' });
      assert.match(await result.innerText(), /服务重启导致任务中断|E_INTERRUPTED|制作失败/);
      assert.equal(await page.getByTestId('speech-render-retry').isVisible(), true);
      const job = page.getByTestId(`speech-render-job-${sourcePublicClientId}`);
      assert.match(await job.innerText(), /制作失败/);
      assert.match(await job.innerText(), /E_INTERRUPTED/);
      await capture('speech-render-retry-source-failed.png');
      return { sourceTaskId: config.interruptedTaskId, sourcePublicClientId };
    });

    await check('面板发起重试只准备新确认，不创建第二个 task', async () => {
      const responsePromise = waitTool('retry_speech_render');
      await page.getByTestId('speech-render-retry').click();
      const response = await responsePromise;
      assert.equal(response.status(), 200);
      const result = (await response.json()).result;
      const confirmation = result.confirmation;
      retryPublicClientId = String(confirmation.args.client_request_id);
      retryConfirmationId = String(confirmation.confirmation_id);
      assert.equal(result.requires_confirmation, true);
      assert.equal(result.source_task_id, config.interruptedTaskId);
      assert.equal(confirmation.action, 'speech_render');
      assert.equal(confirmation.args.type, 'speech_render');
      assert.equal(confirmation.args.source_task_id, config.interruptedTaskId);
      assert.equal(confirmation.args.base_revision, config.speechRevision);
      assert.equal(confirmation.args.video_asset_id, config.videoAssetId);
      assert.deepEqual([...confirmation.args.audio_asset_ids].sort(), [...config.audioAssetIds].sort());
      assert.equal(result.summary.source_task_id, config.interruptedTaskId);
      assert.equal((await speechTasks()).length, 1);
      const current = await snapshot();
      assert.equal(pendingRetries(current, config.interruptedTaskId).length, 1);
      const request = response.request().postDataJSON().args;
      assert.equal(request.source_task_id, config.interruptedTaskId);
      assert.ok(request.client_request_id);
      const card = page.locator(
        `[data-testid="execution-confirmation"][data-render-request-id="${retryPublicClientId}"]`,
      );
      await card.waitFor({ state: 'visible' });
      assert.match(await card.innerText(), /确认按原配置重试口播成片/);
      assert.equal(await card.getByTestId('confirm-execution').innerText(), '确认重试');
      await capture('speech-render-retry-confirmation.png');
      report.retry = {
        sourceTaskId: config.interruptedTaskId,
        publicClientRequestId: retryPublicClientId,
        confirmationId: retryConfirmationId,
        requestedClientRequestId: request.client_request_id,
      };
      return report.retry;
    });

    await check('通用结果卡再次重试汇聚同一确认，pending 仍只有 1', async () => {
      const genericRetry = page.getByTestId('retry-speech-render');
      await genericRetry.waitFor({ state: 'visible' });
      const responsePromise = waitTool('retry_speech_render');
      await genericRetry.click();
      const response = await responsePromise;
      assert.equal(response.status(), 200);
      const result = (await response.json()).result;
      assert.equal(result.confirmation.confirmation_id, retryConfirmationId);
      assert.equal(result.confirmation.args.client_request_id, retryPublicClientId);
      const current = await snapshot();
      const pending = pendingRetries(current, config.interruptedTaskId);
      assert.equal(pending.length, 1);
      assert.equal(pending[0].confirmation_id, retryConfirmationId);
      assert.equal((await speechTasks()).length, 1);
      return { confirmationId: retryConfirmationId, pending: pending.length };
    });

    await check('approve 后只新增一个 child task，原失败 task 保持不变', async () => {
      const card = page.locator(
        `[data-testid="execution-confirmation"][data-render-request-id="${retryPublicClientId}"]`,
      );
      const before = await speechTasks();
      assert.equal(before.length, 1);
      const decidePromise = page.waitForResponse(response =>
        response.request().method() === 'POST'
        && response.url().includes(`/confirmations/${retryConfirmationId}`));
      await card.getByTestId('confirm-execution').click();
      const decide = await decidePromise;
      assert.ok([200, 201, 202].includes(decide.status()));
      const created = await poll(async () => {
        const tasks = await speechTasks();
        return tasks.length === 2 ? tasks : null;
      }, 30000, 200, '唯一 child task');
      assert.equal(created.filter(item => item.task_id === config.interruptedTaskId).length, 1);
      const child = created.find(item => item.task_id !== config.interruptedTaskId);
      assert.ok(child?.task_id);
      childTaskId = child.task_id;
      const original = await task(config.interruptedTaskId);
      assert.equal(original.state, 'failed');
      assert.equal(errorCode(original), 'E_INTERRUPTED');
      assert.equal(pendingRetries(await snapshot(), config.interruptedTaskId).length, 0);
      return { childTaskId, taskCount: created.length, originalState: original.state };
    });

    await check('child task 成功且 request 仅移除内部 client 后与原中断 task 完全一致', async () => {
      const succeeded = await poll(async () => {
        const value = await task(childTaskId);
        return value.state === 'succeeded' ? value : null;
      }, 90000, 250, 'child speech_render');
      assert.equal(succeeded.type, 'speech_render');
      assert.deepEqual(withoutClientRequestId(succeeded.request),
        withoutClientRequestId(config.interruptedRequest));
      const original = await task(config.interruptedTaskId);
      assert.equal(original.state, 'failed');
      assert.equal(errorCode(original), 'E_INTERRUPTED');
      const tasks = await speechTasks();
      assert.equal(tasks.length, 2);
      assert.equal(tasks.filter(item => item.state === 'succeeded').length, 1);
      assert.equal(tasks.filter(item => item.state === 'failed').length, 1);
      await openSpeech();
      const childResult = page.locator(
        `[data-testid="speech-render-result"][data-task-id="${childTaskId}"]`,
      );
      if (!(await childResult.isVisible().catch(() => false))) {
        const observe = page.getByTestId(`speech-render-observe-${retryPublicClientId}`);
        if (await observe.isVisible().catch(() => false)) {
          const responsePromise = waitTool('observe_speech_render');
          await observe.click();
          await responsePromise;
        }
      }
      await childResult.waitFor({ state: 'visible' });
      const sourceJob = page.getByTestId(`speech-render-job-${sourcePublicClientId}`);
      assert.match(await sourceJob.innerText(), /制作失败/);
      const childJob = page.getByTestId(`speech-render-job-${retryPublicClientId}`);
      assert.match(await childJob.innerText(), /制作完成/);
      assert.match(await childJob.innerText(), new RegExp(config.interruptedTaskId));
      await capture('speech-render-retry-child-complete.png');
      report.child = {
        taskId: childTaskId,
        state: succeeded.state,
        requestEqualAfterClientIdRemoval: true,
        originalState: original.state,
      };
      return report.child;
    });

    await check('child 结果 MP4 可播放，SRT 可下载读取', async () => {
      const mediaPromise = page.waitForResponse(response => response.request().method() === 'GET'
        && response.url().includes(`/tasks/${childTaskId}/outputs/0/media`));
      await page.getByTestId('speech-render-result-video').click();
      const mediaResponse = await mediaPromise;
      assert.ok([200, 206].includes(mediaResponse.status()));
      const video = page.getByTestId('speech-render-player');
      await video.waitFor({ state: 'visible' });
      const playback = await video.evaluate(async element => {
        element.muted = true;
        if (element.readyState < 1) {
          await new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(new Error('video metadata timeout')), 15000);
            element.addEventListener('loadedmetadata', () => { clearTimeout(timer); resolve(undefined); }, { once: true });
            element.addEventListener('error', () => { clearTimeout(timer); reject(new Error('video load failed')); }, { once: true });
          });
        }
        await element.play();
        const deadline = performance.now() + 15000;
        while (element.currentTime < 0.1 && performance.now() < deadline) {
          await new Promise(resolve => requestAnimationFrame(resolve));
        }
        return {
          duration: element.duration,
          currentTime: element.currentTime,
          readyState: element.readyState,
          currentSrc: element.currentSrc,
        };
      });
      assert.ok(playback.currentTime >= 0.1);
      assert.ok(Math.abs(playback.duration - 6) <= 0.3);
      const downloadPromise = page.waitForEvent('download');
      await page.getByTestId('speech-render-srt-download').click();
      const download = await downloadPromise;
      assert.match(download.suggestedFilename(), /\.srt$/i);
      const filename = await download.path();
      assert.ok(filename);
      const srt = fs.readFileSync(filename, 'utf8');
      assert.match(srt, /-->/);
      assert.match(srt, /一起翻开绘本|每天共读十分钟/);
      assert.equal(await page.getByTestId('speech-render-srt-open').isEnabled(), true);
      await capture('speech-render-retry-result.png');
      report.media = [{
        taskId: childTaskId,
        ...playback,
        srtFilename: download.suggestedFilename(),
        srtBytes: Buffer.byteLength(srt, 'utf8'),
      }];
      return report.media[0];
    });

    await check('刷新后保留原失败 task、唯一 child 与成功结果', async () => {
      await page.goto(base, { waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await normalizeCreationStart();
      await openSpeech();
      const childResult = page.locator(
        `[data-testid="speech-render-result"][data-task-id="${childTaskId}"]`,
      );
      await childResult.waitFor({ state: 'visible' });
      const sourceJob = page.getByTestId(`speech-render-job-${sourcePublicClientId}`);
      assert.match(await sourceJob.innerText(), /制作失败/);
      const childJob = page.getByTestId(`speech-render-job-${retryPublicClientId}`);
      assert.match(await childJob.innerText(), /制作完成/);
      const current = await snapshot();
      assert.ok((current.speech_renders || []).some(item => item.task_id === childTaskId));
      assert.equal((await task(config.interruptedTaskId)).state, 'failed');
      assert.equal((await task(childTaskId)).state, 'succeeded');
      await capture('speech-render-retry-refreshed.png');
      return { childTaskId, sourceTaskState: 'failed', childTaskState: 'succeeded' };
    });

    await check('1340x954 与 683x512 重试入口和结果控件可达', async () => {
      for (const viewport of [{ width: 1340, height: 954 }, { width: 683, height: 512 }]) {
        await page.setViewportSize(viewport);
        await renderPanel().scrollIntoViewIfNeeded();
        const geometry = await renderPanel().evaluate(element => ({
          width: element.getBoundingClientRect().width,
          clientWidth: element.clientWidth,
          scrollWidth: element.scrollWidth,
          documentClientWidth: document.documentElement.clientWidth,
          documentScrollWidth: document.documentElement.scrollWidth,
        }));
        assert.ok(geometry.width > 0);
        assert.ok(geometry.scrollWidth <= geometry.clientWidth + 1);
        assert.ok(geometry.documentScrollWidth <= geometry.documentClientWidth + 1);
        for (const id of ['speech-render-result-video', 'speech-render-srt-download', 'speech-render-srt-open']) {
          const control = page.getByTestId(id);
          await control.scrollIntoViewIfNeeded();
          await control.click({ trial: true });
        }
        report.layouts.push({ viewport, ...geometry });
        await capture(`speech-render-retry-ui-${viewport.width}x${viewport.height}.png`);
      }
      return report.layouts;
    });

    await check('source、零付费、provider POST 次数与 loopback 边界保持', async () => {
      const sourceHash = hashFile(config.sourcePath);
      assert.equal(sourceHash, config.sourceSha256);
      const providerPosts = readJson('provider-hits.json', []);
      assert.equal(providerPosts.length, config.ttsSeedProviderPosts);
      assert.equal(config.paidCalls, 0);
      assert.deepEqual(readJson('network-blocks.json', []), []);
      assert.deepEqual(report.externalRequests, []);
      assert.deepEqual(report.pageErrors, []);
      assert.deepEqual(report.failedResponses, []);
      const nonLoopback = report.requests.filter(item =>
        !['127.0.0.1', 'localhost'].includes(new URL(item.origin).hostname));
      assert.deepEqual(nonLoopback, []);
      report.environment = {
        sourceSha256: sourceHash,
        providerPosts: providerPosts.length,
        paidCalls: 0,
      };
      return report.environment;
    });

    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    process.exitCode = 1;
    if (page) {
      await page.screenshot({
        path: path.join(lab, 'speech-render-retry-ui-failure.png'),
        fullPage: true,
      }).catch(() => {});
    }
  } finally {
    if (browser) await browser.close().catch(() => {});
    report.finishedAt = new Date().toISOString();
    const filename = writeReport();
    if (report.ok) report.evidence = writeEvidence();
    console.log(JSON.stringify({
      ok: report.ok,
      checks: report.checks.length,
      childTaskId,
      report: filename,
      paidCalls: 0,
    }));
    if (report.error) console.error(report.error);
  }
}

run().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
