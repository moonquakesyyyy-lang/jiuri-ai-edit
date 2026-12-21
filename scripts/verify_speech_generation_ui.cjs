'use strict';

const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const loadedScriptSha256 = crypto.createHash('sha256').update(fs.readFileSync(__filename)).digest('hex');
const root = path.resolve(__dirname, '..');
const labValue = process.env.JIURI_SPEECH_LAB;
assert.ok(labValue, '请指定 JIURI_SPEECH_LAB');
const lab = path.resolve(labValue);
assert.ok(fs.existsSync(lab) && fs.statSync(lab).isDirectory(), '验收 lab 不存在');
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const base = String(config.base || '').replace(/\/+$/, '');
const token = String(config.token || 'speech-local-only');
const baseUrl = new URL(base);
assert.equal(baseUrl.protocol, 'http:');
assert.ok(['127.0.0.1', 'localhost'].includes(baseUrl.hostname), 'base 必须是 loopback');
assert.ok(config.sessionId, 'server.json 缺少 sessionId');
assert.ok(config.outputs && fs.existsSync(config.outputs), 'outputs 不存在');

const report = {
  ok: false,
  mode: 'local-controlled-speech',
  startedAt: new Date().toISOString(),
  script: __filename,
  scriptSha256: loadedScriptSha256,
  lab,
  base,
  sessionId: config.sessionId,
  paidCalls: 0,
  providerPosts: [],
  ttsRequests: [],
  checks: [],
  requests: [],
  externalRequests: [],
  failedResponses: [],
  pageErrors: [],
  consoleErrors: [],
  screenshots: [],
  audio: [],
  layouts: [],
};
let browser;
let page;

function writeReport() {
  const filename = path.join(lab, 'speech-generation-ui-report.json');
  fs.writeFileSync(filename, JSON.stringify(report, null, 2) + '\n', 'utf8');
  return filename;
}

function writeEvidence() {
  const filename = path.join(lab, 'speech-generation-ui-evidence.json');
  fs.writeFileSync(filename, JSON.stringify({
    sessionId: config.sessionId,
    scriptSha256: loadedScriptSha256,
    speech: report.speech,
    generation: report.generation,
    audio: report.audio,
    providerPosts: report.providerPosts,
    ttsRequests: report.ttsRequests,
    paidCalls: 0,
  }, null, 2) + '\n', 'utf8');
  return filename;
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

async function callTool(sessionId, tool, args) {
  const payload = await api('POST', `/agent/sessions/${sessionId}/tools/${tool}`, { args });
  if (payload.ok === false) throw new Error(`${tool} failed`);
  return payload.result;
}

function errorCode(payload) {
  return payload?.detail?.code || payload?.error?.code || payload?.result?.code || payload?.code || '';
}

async function poll(action, timeout = 60000, interval = 150, label = '状态') {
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

function providerPosts() {
  return readJson('provider-hits.json', []).filter(hit =>
    hit.method === 'POST' && /\/v1\/audio\/speech$/i.test(String(hit.path || '')));
}

function ttsRequests() {
  return readJson('tts-requests.json', []);
}

function generation(snapshot, generationId) {
  return (snapshot.speech_generations || []).find(item => item.generation_id === generationId);
}

async function snapshot() {
  return api('GET', `/agent/sessions/${config.sessionId}`);
}

async function waitGeneration(generationId, predicate, timeout = 60000, label = '配音状态') {
  return poll(async () => {
    const value = await snapshot();
    const item = generation(value, generationId);
    return item && predicate(item, value) ? { snapshot: value, generation: item } : null;
  }, timeout, 200, label);
}

async function run() {
  let speechDocument = null;
  let generationId = '';
  let generationDraft = null;
  try {
    const initial = await snapshot();
    assert.equal(initial.session.session_id, config.sessionId);
    assert.equal(initial.speech_draft, null);
    assert.deepEqual(initial.speech_generations || [], []);
    assert.deepEqual(initial.speech_audio_assets || [], []);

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
    });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol)
        && !['127.0.0.1', 'localhost'].includes(url.hostname)) {
        report.externalRequests.push({ method: route.request().method(), origin: url.origin, pathname: url.pathname });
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
        report.failedResponses.push({ status: response.status(), method: response.request().method(), pathname: url.pathname });
      }
    });

    const workspace = () => page.getByTestId('speech-draft-workspace');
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
    };

    await check('首页创建两段口播文稿并保存 v1', async () => {
      await page.goto(base, { waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await normalizeCreationStart();
      await openSpeech();
      await page.getByTestId('speech-draft-title').fill('家庭阅读口播');
      await page.getByTestId('speech-draft-script').fill(
        '第一段：一起翻开这本适合亲子共读的图画书。\n\n第二段：今晚陪孩子读十分钟，让阅读成为家庭习惯。',
      );
      await page.getByTestId('speech-draft-split').click();
      assert.equal(await page.getByTestId('speech-segment').count(), 2);
      const saveResponsePromise = waitTool('prepare_speech_draft');
      await page.getByTestId('speech-draft-save').click();
      const response = await saveResponsePromise;
      assert.equal(response.status(), 200);
      const result = (await response.json()).result;
      speechDocument = result.speech_draft;
      assert.equal(speechDocument.revision, 1);
      assert.equal(speechDocument.segments.length, 2);
      await page.getByTestId('speech-generation-panel').waitFor();
      await capture('speech-draft-saved-v1.png');
      report.speech = {
        speechId: speechDocument.speech_id,
        revision: speechDocument.revision,
        segmentIds: speechDocument.segments.map(item => item.segment_id),
      };
      return report.speech;
    });

    await check('配音确认前 provider POST 为 0，approve 后进入 unknown', async () => {
      assert.equal(providerPosts().length, 0);
      const prepareResponsePromise = waitTool('prepare_speech_generation');
      await page.getByTestId('speech-generation-prepare').click();
      const prepareResponse = await prepareResponsePromise;
      assert.equal(prepareResponse.status(), 200);
      const prepareResult = (await prepareResponse.json()).result;
      assert.equal(prepareResult.ready, true);
      generationDraft = prepareResult.generation_draft;
      generationId = generationDraft.generation_id;
      assert.equal(generationDraft.draft_revision, 1);
      assert.deepEqual(generationDraft.segment_ids, report.speech.segmentIds);
      const prepareArgs = prepareResponse.request().postDataJSON().args;
      assert.equal(prepareArgs.scope, 'whole_script');
      assert.equal(prepareArgs.voice, undefined);
      assert.equal(prepareArgs.rate, undefined);
      assert.equal(prepareArgs.pitch, undefined);
      assert.equal(prepareArgs.format, undefined);
      await page.getByTestId(`speech-generation-fee-check-${generationId}`).check();
      const confirmResponsePromise = waitTool('confirm_speech_generation');
      await page.getByTestId(`speech-generation-confirm-${generationId}`).click();
      const confirmResponse = await confirmResponsePromise;
      assert.equal(confirmResponse.status(), 200);
      const confirmResult = (await confirmResponse.json()).result;
      assert.equal(confirmResult.confirmation.action, 'speech_tts_generation');
      assert.equal(confirmResult.confirmation.type, 'tts_generation');
      assert.equal(providerPosts().length, 0, '确认单创建前不应调用 TTS 供应商');
      await page.getByTestId(`speech-generation-focus-confirmation-${generationId}`).click();
      const card = page.locator(`[data-testid="execution-confirmation"][data-generation-id="${generationId}"]`);
      await card.waitFor({ state: 'visible' });
      const decidePromise = page.waitForResponse(response => response.request().method() === 'POST'
        && response.url().includes(`/confirmations/${confirmResult.confirmation.confirmation_id}`));
      await card.getByTestId('confirm-execution').click();
      assert.equal((await decidePromise).status(), 200);
      await waitGeneration(generationId, item => item.status === 'unknown', 60000, 'TTS unknown');
      assert.equal((await poll(() => providerPosts().length === 2 ? providerPosts() : null,
        15000, 150, 'TTS provider POST')).length, 2);
      await capture('speech-generation-unknown.png');
      report.generation = {
        generationId,
        clientRequestId: generationDraft.client_request_id,
        profile: generationDraft.profile,
        provider: generationDraft.provider,
        model: generationDraft.model,
        voice: generationDraft.voice,
      };
      return report.generation;
    });

    await check('显式 resume 沿原 client id 命中同 job，查询得到两段音频', async () => {
      await openSpeech();
      const resumePromise = waitTool('resume_speech_generation');
      await page.getByTestId(`speech-generation-resume-${generationId}`).click();
      const resumeResponse = await resumePromise;
      assert.equal(resumeResponse.status(), 200);
      assert.equal(resumeResponse.request().postDataJSON().args.client_request_id,
        generationDraft.client_request_id);
      const resumed = (await resumeResponse.json()).result.generation;
      const records = await poll(() => {
        const matched = ttsRequests().filter(item =>
          item.client_request_id === generationDraft.client_request_id);
        return matched.some(item => item.duplicate === false)
          && matched.some(item => item.duplicate === true) ? matched : null;
      }, 15000, 150, 'TTS request ledger');
      const original = records.find(item => item.duplicate === false);
      const recovery = records.find(item => item.duplicate === true);
      assert.equal(original.job_id, recovery.job_id);
      assert.equal(resumed.job_id, original.job_id);
      assert.equal(providerPosts().length, 2);
      report.ttsRequests = records.map(item => ({
        client_request_id: item.client_request_id,
        job_id: item.job_id,
        duplicate: item.duplicate,
      }));

      for (let attempt = 0; attempt < 40; attempt += 1) {
        const observePromise = waitTool('observe_speech_generation');
        await page.getByTestId(`speech-generation-observe-${generationId}`).click();
        const output = (await (await observePromise).json()).result.generation;
        if (['done', 'succeeded'].includes(output.status)) {
          assert.equal(output.outputs.length, 2);
          assert.deepEqual(output.outputs.map(item => item.segment_id), report.speech.segmentIds);
          return output;
        }
        await page.waitForTimeout(200);
      }
      throw new Error('TTS 查询未完成');
    });

    await check('两段音频通过 strict Blob 试听并可连续采纳', async () => {
      await openSpeech();
      for (let index = 0; index < 2; index += 1) {
        const mediaPromise = page.waitForResponse(response => response.request().method() === 'GET'
          && response.url().includes(`/speech-generations/${generationId}/outputs/${index}/media`));
        await page.getByTestId(`speech-generation-listen-${generationId}-${index}`).click();
        const mediaResponse = await mediaPromise;
        assert.equal(mediaResponse.status(), 200);
        const item = page.locator(`[data-testid="speech-generation-draft-${generationId}"] .speech-audio-item`).nth(index);
        const audio = item.locator('audio');
        await audio.waitFor({ state: 'visible' });
        const playback = await audio.evaluate(async element => {
          element.muted = true;
          if (element.readyState < 1) {
            await new Promise((resolve, reject) => {
              const timer = setTimeout(() => reject(new Error('audio metadata timeout')), 10000);
              element.addEventListener('loadedmetadata', () => { clearTimeout(timer); resolve(undefined); }, { once: true });
              element.addEventListener('error', () => { clearTimeout(timer); reject(new Error('audio load failed')); }, { once: true });
            });
          }
          await element.play();
          const deadline = performance.now() + 10000;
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
        assert.ok(Math.abs(playback.duration - 2) <= 0.2);
        assert.ok(playback.currentSrc.startsWith('blob:'));
        report.audio.push({ index, ...playback });
      }
      await capture('speech-generation-two-audio.png');

      for (let index = 0; index < 2; index += 1) {
        await poll(async () => page.getByTestId(`speech-generation-adopt-${generationId}-${index}`)
          .isEnabled().catch(() => false), 10000, 100, `第${index + 1}段采纳入口`);
        const adoptPromise = waitTool('adopt_speech_generation');
        await page.getByTestId(`speech-generation-adopt-${generationId}-${index}`).click();
        const response = await adoptPromise;
        assert.equal(response.status(), 200);
        const result = (await response.json()).result;
        assert.equal(result.speech_draft.revision, 1);
        assert.equal(result.binding.segment_id, report.speech.segmentIds[index]);
      }
      const current = await snapshot();
      assert.equal(current.speech_draft.revision, 1);
      assert.equal(current.speech_audio_assets.length, 2);
      assert.ok(!(current.manifest.assets || []).some(item =>
        String(item.asset_id).startsWith('speech_audio_')));
      report.speech.adoptedAssets = current.speech_audio_assets.map(item => item.asset_id);
      return current.speech_audio_assets;
    });

    await check('刷新恢复文稿、配音历史与两段采纳资产', async () => {
      await page.goto(base, { waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await normalizeCreationStart();
      await openSpeech();
      assert.equal(await page.getByTestId('speech-draft-title').inputValue(), '家庭阅读口播');
      assert.equal(await page.getByTestId('speech-segment').count(), 2);
      await page.getByTestId(`speech-generation-draft-${generationId}`).waitFor();
      assert.equal(await page.getByTestId(`speech-generation-asset-${generationId}-0`).count(), 1);
      assert.equal(await page.getByTestId(`speech-generation-asset-${generationId}-1`).count(), 1);
      const current = await snapshot();
      assert.equal(current.speech_audio_assets.length, 2);
      assert.equal(current.speech_draft.revision, 1);
      await capture('speech-generation-refreshed.png');
      return current;
    });

    await check('1340x954 与 683x512 口播按钮可达', async () => {
      for (const viewport of [{ width: 1340, height: 954 }, { width: 683, height: 512 }]) {
        await page.setViewportSize(viewport);
        await page.getByTestId('speech-generation-panel').scrollIntoViewIfNeeded();
        const geometry = await page.getByTestId('speech-generation-panel').evaluate(element => {
          const rect = element.getBoundingClientRect();
          const content = document.querySelector('.content-viewport');
          return {
            width: rect.width, clientWidth: element.clientWidth, scrollWidth: element.scrollWidth,
            contentClientWidth: content?.clientWidth ?? 0, contentScrollWidth: content?.scrollWidth ?? 0,
            documentClientWidth: document.documentElement.clientWidth,
            documentScrollWidth: document.documentElement.scrollWidth,
          };
        });
        assert.ok(geometry.width > 0 && geometry.contentClientWidth > 0);
        assert.ok(geometry.scrollWidth <= geometry.clientWidth + 1);
        assert.ok(geometry.contentScrollWidth <= geometry.contentClientWidth + 1);
        assert.ok(geometry.documentScrollWidth <= geometry.documentClientWidth + 1);
        for (const id of [`speech-generation-listen-${generationId}-0`,
          `speech-generation-listen-${generationId}-1`, 'speech-generation-prepare',
          'speech-draft-reload']) {
          const button = page.getByTestId(id);
          await button.scrollIntoViewIfNeeded();
          await button.click({ trial: true });
        }
        report.layouts.push({ viewport, ...geometry });
        await capture(`speech-generation-ui-${viewport.width}x${viewport.height}.png`);
      }
      return report.layouts;
    });

    await check('API 检查会话作用域与草稿 CAS', async () => {
      const other = await api('POST', '/agent/sessions', { workspace: 'agent', output_dir: config.outputs });
      const cross = await apiRaw(
        'POST',
        `/agent/sessions/${other.session.session_id}/tools/observe_speech_generation`,
        { args: { generation_id: generationId } },
      );
      assert.equal(cross.status, 422);
      assert.equal(errorCode(cross.payload), 'E_SPEECH_GENERATION_SCOPE');

      const current = await snapshot();
      const content = {
        schema_version: 1,
        title: current.speech_draft.title,
        script: `${current.speech_draft.script}\n\n第三段：补充版本核对。`,
        character_source: current.speech_draft.character_source || '',
        segments: [
          ...current.speech_draft.segments,
          { segment_id: 'seg-3', order: 2, text: '第三段：补充版本核对。' },
        ],
      };
      const updated = await callTool(config.sessionId, 'update_speech_draft', {
        content,
        base_revision: 1,
        client_request_id: `speech-cas-${Date.now()}`,
        source_text: content.script,
      });
      assert.equal(updated.speech_draft.revision, 2);
      const stale = await apiRaw(
        'POST',
        `/agent/sessions/${config.sessionId}/tools/adopt_speech_generation`,
        {
          args: {
            generation_id: generationId,
            output_index: 0,
            base_revision: 1,
            segment_id: report.speech.segmentIds[0],
            client_request_id: `speech-stale-${Date.now()}`,
          },
        },
      );
      assert.equal(stale.status, 422);
      assert.equal(errorCode(stale.payload), 'E_SPEECH_REVISION_CONFLICT');
      return {
        sessionScope: { status: cross.status, code: errorCode(cross.payload) },
        draftCas: { status: stale.status, code: errorCode(stale.payload) },
      };
    });

    await check('provider 计数、loopback、页面错误与零付费', async () => {
      const posts = providerPosts();
      assert.equal(posts.length, 2);
      report.providerPosts = posts.map(item => ({
        method: item.method, path: item.path, model: item.model, voice: item.voice,
        bytes: item.bytes, format: item.format,
      }));
      assert.deepEqual(report.externalRequests, []);
      assert.deepEqual(report.failedResponses, []);
      assert.deepEqual(report.pageErrors, []);
      assert.equal(report.paidCalls, 0);
      const nonLoopback = report.requests.filter(item =>
        !['127.0.0.1', 'localhost'].includes(new URL(item.origin).hostname));
      assert.deepEqual(nonLoopback, []);
      const verification = path.join(lab, 'verification.json');
      if (fs.existsSync(verification)) {
        const value = JSON.parse(fs.readFileSync(verification, 'utf8'));
        assert.equal(value.paidCalls, 0);
      }
      return { providerPosts: 2, paidCalls: 0 };
    });

    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    process.exitCode = 1;
    if (page) {
      await page.screenshot({ path: path.join(lab, 'speech-generation-ui-failure.png'), fullPage: true }).catch(() => {});
    }
  } finally {
    if (browser) await browser.close().catch(() => {});
    report.finishedAt = new Date().toISOString();
    const filename = writeReport();
    if (report.ok) report.evidence = writeEvidence();
    console.log(JSON.stringify({
      ok: report.ok,
      checks: report.checks.length,
      providerPosts: report.providerPosts.length,
      audio: report.audio.length,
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
