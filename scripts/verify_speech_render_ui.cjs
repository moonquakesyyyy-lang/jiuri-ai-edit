'use strict';

const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const loadedScriptSha256 = crypto.createHash('sha256').update(fs.readFileSync(__filename)).digest('hex');
const root = path.resolve(__dirname, '..');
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
assert.ok(config.sessionId, 'server.json 缺少 sessionId');
assert.ok(config.videoAssetId && config.shortVideoAssetId, 'server.json 缺少视频');
assert.ok(config.speechId && config.speechRevision, 'server.json 缺少口播文稿');
assert.ok(Array.isArray(config.audioAssetIds) && config.audioAssetIds.length === 2, 'server.json 缺少两段音轨');
assert.ok(config.outputs && fs.existsSync(config.outputs), 'outputs 不存在');
assert.ok(config.sourcePath && fs.existsSync(config.sourcePath), 'sourcePath 不存在');

const report = {
  ok: false,
  mode: 'local-controlled-speech-render',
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
  return writeJson('speech-render-ui-report.json', report);
}

function writeEvidence() {
  return writeJson('speech-render-ui-evidence.json', {
    sessionId: config.sessionId,
    scriptSha256: loadedScriptSha256,
    speech: report.speech,
    prepare: report.prepare,
    recovery: report.recovery,
    media: report.media,
    source: report.source,
    providerPosts: report.providerPosts,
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

function renderRecord(value, clientRequestId) {
  return (value.speech_renders || []).find(item => item.client_request_id === clientRequestId);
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
  let clientRequestId = '';
  let taskId = '';
  let confirmationId = '';
  try {
    const initial = await snapshot();
    assert.equal(initial.session.session_id, config.sessionId);
    assert.equal(initial.speech_draft.speech_id, config.speechId);
    assert.equal(initial.speech_draft.revision, config.speechRevision);
    assert.equal(initial.speech_audio_assets.length, 2);
    assert.deepEqual((initial.speech_renders || []).map(item => item.client_request_id), []);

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
    const capture = async name => {
      await page.screenshot({ path: path.join(lab, name), fullPage: true, animations: 'disabled' });
      report.screenshots.push(name);
    };
    const waitTool = tool => page.waitForResponse(response =>
      response.request().method() === 'POST' && response.url().endsWith(`/tools/${tool}`));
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

    await check('首页口播工作区显示当前两段文稿与已采纳音轨', async () => {
      await page.goto(base, { waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await normalizeCreationStart();
      await openSpeech();
      assert.equal(await page.getByTestId('speech-segment').count(), 2);
      assert.equal(await page.getByTestId('speech-render-audio').count(), 2);
      assert.equal(await page.getByTestId(`speech-render-audio-${initial.speech_draft.segments[0].segment_id}`).inputValue(),
        config.audioAssetIds[0]);
      assert.equal(await page.getByTestId(`speech-render-audio-${initial.speech_draft.segments[1].segment_id}`).inputValue(),
        config.audioAssetIds[1]);
      await capture('speech-render-ready.png');
      report.speech = {
        speechId: initial.speech_draft.speech_id,
        revision: initial.speech_draft.revision,
        segmentIds: initial.speech_draft.segments.map(item => item.segment_id),
        audioAssetIds: config.audioAssetIds,
      };
      return report.speech;
    });

    await check('短视频在准备阶段被拒绝且不生成确认单', async () => {
      await page.getByTestId('speech-render-video').selectOption(config.shortVideoAssetId);
      const responsePromise = waitTool('prepare_speech_render');
      await page.getByTestId('speech-render-prepare').click();
      const response = await responsePromise;
      const payload = await response.json();
      assert.equal(response.status(), 422);
      assert.equal(errorCode(payload), 'E_SPEECH_RENDER_TOO_LONG');
      await page.getByTestId('speech-render-error').waitFor({ state: 'visible' });
      assert.match(await page.getByTestId('speech-render-error').innerText(), /更长的视频|更长视频|短于/);
      assert.equal(await page.getByTestId('speech-render-summary').count(), 0);
      const current = await snapshot();
      assert.deepEqual(current.pending_confirmations.filter(item => item.action === 'speech_render'), []);
      return { status: response.status(), code: errorCode(payload) };
    });

    await check('六秒视频准备返回 4 秒配音、两 cues 与本地零费用确认单', async () => {
      await page.getByTestId('speech-render-video').selectOption(config.videoAssetId);
      await page.getByTestId('speech-render-burn-subtitles').check();
      const responsePromise = waitTool('prepare_speech_render');
      await page.getByTestId('speech-render-prepare').click();
      const response = await responsePromise;
      assert.equal(response.status(), 200);
      const result = (await response.json()).result;
      const args = result.confirmation.args;
      clientRequestId = args.client_request_id;
      confirmationId = result.confirmation.confirmation_id;
      assert.equal(result.requires_confirmation, true);
      assert.equal(result.confirmation.action, 'speech_render');
      assert.equal(args.type, 'speech_render');
      assert.equal(args.base_revision, config.speechRevision);
      assert.equal(args.video_asset_id, config.videoAssetId);
      assert.deepEqual([...args.audio_asset_ids].sort(), [...config.audioAssetIds].sort());
      assert.equal(args.burn_subtitles, true);
      assert.ok(Math.abs(result.summary.total_audio_duration - 4) <= 0.15);
      assert.ok(Math.abs(result.summary.video_duration - 6) <= 0.15);
      assert.equal(result.summary.segment_count, 2);
      assert.equal(result.summary.cues.length, 2);
      assert.equal(result.summary.estimated_cost.amount, 0);
      assert.equal(result.summary.estimated_cost.source, 'local');
      const request = response.request().postDataJSON().args;
      assert.deepEqual(request.audio_asset_ids, config.audioAssetIds);
      await page.getByTestId('speech-render-summary').waitFor({ state: 'visible' });
      assert.equal(await page.getByTestId('speech-render-cue').count(), 2);
      assert.match(await page.getByTestId('speech-render-summary').innerText(), /4\.00 秒/);
      await capture('speech-render-summary.png');
      report.prepare = {
        clientRequestId,
        confirmationId,
        summary: result.summary,
      };
      return report.prepare;
    });

    await check('确认返回 409 未知，但首次真实 task 已记录且可由 snapshot 找回', async () => {
      const card = page.locator(
        `[data-testid="execution-confirmation"][data-render-request-id="${clientRequestId}"]`,
      );
      await card.waitFor({ state: 'visible' });
      const summary = card.getByTestId('speech-render-confirmation-summary');
      assert.match(await summary.innerText(), /费用：0 元/);
      assert.equal(await card.getByTestId('confirm-execution').innerText(), '确认制作');
      const decidePromise = page.waitForResponse(response =>
        response.request().method() === 'POST'
        && response.url().includes(`/confirmations/${confirmationId}`));
      await card.getByTestId('confirm-execution').click();
      const decide = await decidePromise;
      const decideBody = await decide.json();
      assert.equal(decide.status(), 409);
      assert.equal(errorCode(decideBody), 'E_EXECUTION_UNKNOWN');
      const lost = readJson('render-lost-response.json', null);
      assert.ok(lost?.task_id, '未记录首次真实 created task');
      assert.ok(lost.client_request_id, '未记录 TaskManager 内部请求编号');
      taskId = lost.task_id;
      const recovered = await poll(async () => {
        const value = renderRecord(await snapshot(), clientRequestId);
        return value?.task_id === taskId && ['unknown', 'approved'].includes(value.state)
          ? value : null;
      }, 30000, 200, 'speech_render snapshot recovery');
      assert.equal(recovered.task?.task_id || recovered.task_id, taskId);
      const task = await api('GET', `/tasks/${taskId}`);
      assert.equal(task.request.client_request_id, lost.client_request_id);
      const records = readJson('render-requests.json', []);
      assert.equal(records.length, 1);
      assert.equal(records[0].client_request_id, lost.client_request_id);
      assert.equal(records[0].task_id, taskId);
      await capture('speech-render-recovered-snapshot.png');
      return {
        confirmationStatus: decide.status(),
        confirmationCode: errorCode(decideBody),
        state: recovered.state,
        taskState: recovered.task?.state || '',
        taskId,
      };
    });

    await check('observe_speech_render 恢复同一已创建 task，未重新创建', async () => {
      await openSpeech();
      const observe = page.getByTestId(`speech-render-observe-${clientRequestId}`);
      await observe.waitFor({ state: 'visible' });
      const responsePromise = waitTool('observe_speech_render');
      await observe.click();
      const response = await responsePromise;
      assert.equal(response.status(), 200);
      const recovered = (await response.json()).result.speech_render;
      assert.equal(recovered.client_request_id, clientRequestId);
      assert.equal(recovered.task_id, taskId);
      const records = readJson('render-requests.json', []);
      assert.equal(records.length, 1);
      assert.equal(records[0].client_request_id,
        readJson('render-lost-response.json', {}).client_request_id);
      assert.equal(records[0].task_id, taskId);
      report.recovery = { clientRequestId, taskId, renderRequestCount: records.length };
      return report.recovery;
    });

    await check('TaskManager 观察到同一任务完成并写入 speech_render execution_result', async () => {
      let state = '';
      for (let attempt = 0; attempt < 80; attempt += 1) {
        const record = renderRecord(await snapshot(), clientRequestId);
        state = String(record?.task?.state || record?.state || state);
        if (await page.getByTestId('speech-render-result').isVisible().catch(() => false)) break;
        const observe = page.getByTestId(`speech-render-observe-${clientRequestId}`);
        if (await observe.isVisible().catch(() => false) && await observe.isEnabled().catch(() => false)) {
          const responsePromise = waitTool('observe_speech_render');
          await observe.click();
          await responsePromise;
        }
        await page.waitForTimeout(250);
      }
      assert.equal(state, 'succeeded');
      await page.getByTestId('speech-render-result').waitFor({ state: 'visible' });
      assert.match(await page.getByTestId('speech-render-result').innerText(), /已完成/);
      const records = readJson('render-requests.json', []);
      assert.equal(records.length, 1);
      const current = await snapshot();
      return { state, taskId, renderRequestCount: records.length, updatedAt: current.session.updated_at || '' };
    });

    await check('结果 MP4 可播放，SRT 可下载读取', async () => {
      const mediaPromise = page.waitForResponse(response => response.request().method() === 'GET'
        && response.url().includes(`/tasks/${taskId}/outputs/0/media`));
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
      assert.match(mediaResponse.headers()['content-type'] || '', /video\/mp4/i);

      const downloadPromise = page.waitForEvent('download');
      await page.getByTestId('speech-render-srt-download').click();
      const download = await downloadPromise;
      assert.match(download.suggestedFilename(), /\.srt$/i);
      const filename = await download.path();
      assert.ok(filename, 'SRT download path missing');
      const srt = fs.readFileSync(filename, 'utf8');
      assert.match(srt, /-->/);
      assert.match(srt, /一起翻开绘本|每天共读十分钟/);
      assert.equal(await page.getByTestId('speech-render-srt-open').isEnabled(), true);
      await capture('speech-render-result.png');
      report.media = [{
        index: 0,
        kind: 'video',
        ...playback,
        srtFilename: download.suggestedFilename(),
        srtBytes: Buffer.byteLength(srt, 'utf8'),
      }];
      return report.media[0];
    });

    await check('刷新恢复 speech_renders、确认摘要与制作结果', async () => {
      await page.goto(base, { waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await normalizeCreationStart();
      await openSpeech();
      await page.getByTestId(`speech-render-job-${clientRequestId}`).waitFor({ state: 'visible' });
      await page.getByTestId('speech-render-summary').waitFor({ state: 'visible' });
      await page.getByTestId('speech-render-result').waitFor({ state: 'visible' });
      const current = await snapshot();
      const record = renderRecord(current, clientRequestId);
      assert.equal(record.task_id, taskId);
      assert.equal(record.summary.cues.length, 2);
      await capture('speech-render-refreshed.png');
      return { taskId, state: record.task?.state || record.state, cues: record.summary.cues.length };
    });

    await check('1340x954 与 683x512 口播成片区域无横向溢出且控件可达', async () => {
      for (const viewport of [{ width: 1340, height: 954 }, { width: 683, height: 512 }]) {
        await page.setViewportSize(viewport);
        await renderPanel().scrollIntoViewIfNeeded();
        const geometry = await renderPanel().evaluate(element => {
          const rect = element.getBoundingClientRect();
          const content = document.querySelector('.content-viewport');
          return {
            width: rect.width,
            clientWidth: element.clientWidth,
            scrollWidth: element.scrollWidth,
            contentClientWidth: content?.clientWidth ?? 0,
            contentScrollWidth: content?.scrollWidth ?? 0,
            documentClientWidth: document.documentElement.clientWidth,
            documentScrollWidth: document.documentElement.scrollWidth,
          };
        });
        assert.ok(geometry.width > 0 && geometry.contentClientWidth > 0);
        assert.ok(geometry.scrollWidth <= geometry.clientWidth + 1);
        assert.ok(geometry.contentScrollWidth <= geometry.contentClientWidth + 1);
        assert.ok(geometry.documentScrollWidth <= geometry.documentClientWidth + 1);
        for (const id of ['speech-render-video', 'speech-render-burn-subtitles',
          'speech-render-prepare', 'speech-render-result-video',
          'speech-render-srt-download', 'speech-render-srt-open']) {
          const control = page.getByTestId(id);
          await control.scrollIntoViewIfNeeded();
          await control.click({ trial: true });
        }
        report.layouts.push({ viewport, ...geometry });
        await capture(`speech-render-ui-${viewport.width}x${viewport.height}.png`);
      }
      return report.layouts;
    });

    await check('源视频、零付费、provider 次数与 loopback 边界保持', async () => {
      const sourceHash = hashFile(config.sourcePath);
      assert.equal(sourceHash, config.sourceSha256);
      const providerPosts = readJson('provider-hits.json', []);
      assert.equal(providerPosts.length, config.ttsSeedProviderPosts);
      assert.equal(config.paidCalls, 0);
      assert.deepEqual(readJson('network-blocks.json', []), []);
      assert.deepEqual(report.externalRequests, []);
      assert.deepEqual(report.pageErrors, []);
      const unexpectedFailures = report.failedResponses.filter(item =>
        !(item.method === 'POST'
          && item.pathname.endsWith('/tools/prepare_speech_render')
          && item.status === 422)
        && !(item.method === 'POST'
          && item.pathname.endsWith(`/confirmations/${confirmationId}`)
          && item.status === 409));
      assert.deepEqual(unexpectedFailures, []);
      const nonLoopback = report.requests.filter(item =>
        !['127.0.0.1', 'localhost'].includes(new URL(item.origin).hostname));
      assert.deepEqual(nonLoopback, []);
      report.source = {
        path: config.sourcePath,
        sha256: sourceHash,
        providerPosts: providerPosts.length,
        paidCalls: 0,
      };
      report.providerPosts = providerPosts.length;
      return report.source;
    });

    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    process.exitCode = 1;
    if (page) {
      await page.screenshot({
        path: path.join(lab, 'speech-render-ui-failure.png'),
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
      media: report.media.length,
      paidCalls: 0,
      report: filename,
    }));
    if (report.error) console.error(report.error);
  }
}

run().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
