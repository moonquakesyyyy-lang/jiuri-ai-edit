'use strict';

const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const loadedScriptSha256 = crypto.createHash('sha256').update(fs.readFileSync(__filename)).digest('hex');

const root = path.resolve(__dirname, '..');
const labValue = process.env.JIURI_STORY_VIDEO_LAB;
assert.ok(labValue, '请指定 JIURI_STORY_VIDEO_LAB');
const lab = path.resolve(labValue);
assert.ok(fs.existsSync(lab) && fs.statSync(lab).isDirectory(), '验收 lab 不存在');
const serverFile = path.join(lab, 'server.json');
assert.ok(fs.existsSync(serverFile), `缺少 ${serverFile}`);
const config = JSON.parse(fs.readFileSync(serverFile, 'utf8'));
const base = String(config.base || '').replace(/\/+$/, '');
const token = String(config.token || 'story-video-local-only');
const loopback = new URL(base);
assert.equal(loopback.protocol, 'http:');
assert.ok(['127.0.0.1', 'localhost'].includes(loopback.hostname), 'server.json base 必须是 loopback');
for (const key of ['sessionId', 'storyId', 'materials', 'outputs', 'originalAssetId']) {
  assert.ok(config[key], `server.json 缺少 ${key}`);
}
assert.equal(config.storyRevision, 1);
assert.deepEqual(config.shotIds, ['story-shot-1', 'story-shot-2', 'story-shot-3']);
assert.ok(fs.existsSync(config.materials), '素材目录不存在');
assert.ok(fs.existsSync(config.outputs), '输出目录不存在');

const report = {
  ok: false,
  mode: 'local-controlled',
  startedAt: new Date().toISOString(),
  script: __filename,
  scriptSha256: loadedScriptSha256,
  lab,
  base,
  sessionId: config.sessionId,
  storyId: config.storyId,
  storyRevision: config.storyRevision,
  shotIds: config.shotIds,
  paidCalls: 0,
  providerRequests: [],
  checks: [],
  flows: {},
  requests: [],
  externalRequests: [],
  failedResponses: [],
  pageErrors: [],
  consoleErrors: [],
  screenshots: [],
  layouts: [],
  media: [],
  previews: [],
  tasks: [],
  source: {},
};
let browser;
let page;

function writeReport() {
  const filename = path.join(lab, 'story-generation-ui-report.json');
  fs.writeFileSync(filename, JSON.stringify(report, null, 2) + '\n', 'utf8');
  return filename;
}

function writeEvidence() {
  const filename = path.join(lab, 'story-generation-ui-evidence.json');
  fs.writeFileSync(filename, JSON.stringify({
    sessionId: config.sessionId,
    storyId: config.storyId,
    scriptSha256: loadedScriptSha256,
    originalAssetId: config.originalAssetId,
    flows: report.flows,
    source: report.source,
    tasks: report.tasks,
    media: report.media,
    previews: report.previews,
    providerRequests: report.providerRequests,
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
  const text = await response.text();
  let payload = {};
  if (text) {
    try { payload = JSON.parse(text); }
    catch { payload = { raw: text }; }
  }
  return { status: response.status, ok: response.ok, payload };
}

async function api(method, endpoint, body, timeout) {
  const response = await apiRaw(method, endpoint, body, timeout);
  assert.ok(response.ok, `${method} ${endpoint}: HTTP ${response.status} ${JSON.stringify(response.payload).slice(0, 1200)}`);
  return response.payload;
}

async function callTool(sessionId, tool, args) {
  const payload = await api('POST', `/agent/sessions/${sessionId}/tools/${tool}`, { args });
  if (payload.ok === false) throw new Error(`${tool}: ${JSON.stringify(payload.result || payload.error)}`);
  return payload.result;
}

function errorCode(payload) {
  return payload?.detail?.code || payload?.error?.code || payload?.result?.code
    || payload?.code || '';
}

async function poll(action, timeout = 60000, interval = 150, label = '状态') {
  const deadline = Date.now() + timeout;
  let last;
  while (Date.now() < deadline) {
    last = await action();
    if (last) return last;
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

function executable(candidates, command) {
  const found = candidates.filter(Boolean).find(candidate => {
    if (candidate === command) return true;
    return fs.existsSync(candidate);
  });
  if (found && found !== command) return found;
  const locator = process.platform === 'win32' ? 'where.exe' : 'which';
  const resolved = spawnSync(locator, [command], { encoding: 'utf8', windowsHide: true });
  if (resolved.status === 0) return String(resolved.stdout || '').trim().split(/\r?\n/)[0];
  return '';
}

const ffmpeg = executable([
  process.env.FFMPEG_PATH,
  path.join(root, 'tools', 'ffmpeg', 'ffmpeg.exe'),
  path.join(root, 'legacy', 'tools', 'ffmpeg', 'ffmpeg.exe'),
  'ffmpeg',
], 'ffmpeg');
const ffprobe = executable([
  process.env.FFPROBE_PATH,
  path.join(root, 'tools', 'ffmpeg', 'ffprobe.exe'),
  path.join(root, 'legacy', 'tools', 'ffmpeg', 'ffprobe.exe'),
  'ffprobe',
], 'ffprobe');
assert.ok(ffmpeg, '找不到 ffmpeg');
assert.ok(ffprobe, '找不到 ffprobe');
report.tools = { ffmpeg, ffprobe };

function sha256(filename) {
  return crypto.createHash('sha256').update(fs.readFileSync(filename)).digest('hex');
}

function mediaPath(value) {
  assert.ok(value, '媒体路径为空');
  const candidate = path.isAbsolute(value) ? value : path.resolve(value);
  assert.ok(fs.existsSync(candidate), `媒体不存在：${candidate}`);
  assert.ok(candidate.startsWith(lab + path.sep), `媒体不在 lab 内：${candidate}`);
  return candidate;
}

function probeMedia(filename) {
  const resolved = mediaPath(filename);
  const result = spawnSync(ffprobe, [
    '-v', 'error', '-select_streams', 'v:0',
    '-show_entries', 'stream=width,height,avg_frame_rate,duration',
    '-show_entries', 'format=duration', '-of', 'json', resolved,
  ], { encoding: 'utf8', timeout: 30000, windowsHide: true });
  assert.equal(result.status, 0, result.stderr || `ffprobe failed: ${resolved}`);
  const value = JSON.parse(result.stdout || '{}');
  const stream = value.streams?.[0] || {};
  const duration = Number(stream.duration ?? value.format?.duration);
  const fpsRaw = String(stream.avg_frame_rate || '');
  const [fpsNumerator, fpsDenominator = '1'] = fpsRaw.split('/').map(Number);
  return {
    path: resolved,
    width: Number(stream.width),
    height: Number(stream.height),
    duration,
    fps: Number.isFinite(fpsNumerator) && Number(fpsDenominator)
      ? fpsNumerator / fpsDenominator : null,
  };
}

function decodeMedia(filename) {
  const resolved = mediaPath(filename);
  const result = spawnSync(ffmpeg, [
    '-hide_banner', '-v', 'error', '-i', resolved, '-f', 'null', '-',
  ], { encoding: 'utf8', timeout: 120000, windowsHide: true });
  assert.equal(result.status, 0, result.stderr || `ffmpeg decode failed: ${resolved}`);
  assert.equal(String(result.stderr || '').trim(), '', `ffmpeg decode stderr: ${result.stderr}`);
  return { ...probeMedia(resolved), bytes: fs.statSync(resolved).size, decodeExit: 0 };
}

function generation(snapshot, generationId) {
  return (snapshot.story_generations || []).find(item => item.generation_id === generationId);
}

async function snapshot() {
  return api('GET', `/agent/sessions/${config.sessionId}`);
}

async function waitGeneration(generationId, predicate, timeout = 60000, label = '镜头状态') {
  return poll(async () => {
    const value = await snapshot();
    const item = generation(value, generationId);
    return item && predicate(item, value) ? { snapshot: value, generation: item } : null;
  }, timeout, 200, label);
}

function providerHits() {
  const filename = path.join(lab, 'provider-hits.json');
  if (!fs.existsSync(filename)) return [];
  try { return JSON.parse(fs.readFileSync(filename, 'utf8')); }
  catch { return []; }
}

function providerSubmissions() {
  return providerHits().filter(hit => hit.method === 'POST'
    && /(?:video_generation|\/video\/gen)$/i.test(String(hit.path || '')));
}

function taskList(value) {
  return Array.isArray(value?.tasks) ? value.tasks : [];
}

async function executionEvents(sessionId) {
  return (await api('GET', `/agent/sessions/${sessionId}/events?after_seq=0`)).events || [];
}

function resultFiles(events, kind) {
  return events
    .filter(event => event.type === 'execution_result'
      && event.payload?.kind === kind
      && ['succeeded', 'done'].includes(event.payload?.state))
    .flatMap(event => event.payload?.files || []);
}

async function waitExecutionKind(sessionId, kind, timeout = 180000) {
  return poll(async () => {
    const events = await executionEvents(sessionId);
    const event = [...events].reverse().find(item => item.type === 'execution_result'
      && item.payload?.kind === kind);
    return event && ['succeeded', 'done'].includes(event.payload?.state) ? event : null;
  }, timeout, 250, `${kind} 成片`);
}

async function run() {
  let originalPath = '';
  let originalSha = '';
  let adoptedShot1 = '';
  let adoptedShot2 = '';
  let generation1 = '';
  let generation2 = '';
  let plan = null;
  let tasksBefore = [];
  try {
    const seeded = await api('GET', `/agent/sessions/${config.sessionId}`);
    assert.equal(seeded.session.session_id, config.sessionId);
    assert.equal(seeded.story_draft.story_id, config.storyId);
    assert.equal(seeded.story_draft.revision, config.storyRevision);
    assert.deepEqual(seeded.story_draft.content.shots.map(item => item.shot_id), config.shotIds);
    assert.deepEqual(seeded.story_draft.content.shots.map(item => item.duration_seconds), [2, 2, 2]);
    const original = (seeded.manifest.assets || []).find(item => item.asset_id === config.originalAssetId);
    assert.ok(original, 'manifest 缺少 originalAssetId');
    originalPath = path.isAbsolute(original.path)
      ? original.path
      : [
        path.resolve(config.materials, original.path),
        path.resolve(lab, original.path),
        path.resolve(root, original.path),
      ].find(candidate => fs.existsSync(candidate)) || path.resolve(config.materials, original.path);
    assert.ok(fs.existsSync(originalPath), `原素材不存在：${originalPath}`);
    originalSha = sha256(originalPath);
    const originalInfo = probeMedia(originalPath);
    assert.ok(Math.abs(originalInfo.duration - 6) <= 0.2, `原素材时长应为 6 秒，实际 ${originalInfo.duration}`);
    assert.ok(seeded.story_draft.content.shots[2].source_asset_ids.includes(config.originalAssetId));
    report.source = {
      assetId: config.originalAssetId,
      path: originalPath,
      sha256Before: originalSha,
      initialVideo: originalInfo,
    };

    const chrome = [
      process.env.JIURI_BROWSER,
      'C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
      config.browser,
    ].filter(Boolean).find(candidate => fs.existsSync(candidate));
    assert.ok(chrome, '找不到可用浏览器');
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

    const workspace = () => page.getByTestId('story-draft-workspace');
    const capture = async name => {
      await page.screenshot({ path: path.join(lab, name), fullPage: true, animations: 'disabled' });
      report.screenshots.push(name);
    };
    const waitTool = tool => page.waitForResponse(response =>
      response.request().method() === 'POST' && response.url().endsWith(`/tools/${tool}`));
    const showStory = async () => {
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('creation-workbench').waitFor();
      const back = page.getByTestId('back-to-creation-start');
      if (await back.isVisible().catch(() => false)) await back.click();
      await page.getByTestId('creation-start').waitFor({ state: 'visible' });
      await page.getByTestId('current-session-id').filter({ hasText: config.sessionId }).waitFor();
      await page.getByTestId('continue-session').click();
      await page.getByTestId('creation-conversation').waitFor({ state: 'visible' });
      await page.getByTestId('agent-message-input').waitFor();
      await page.getByTestId('show-story-draft').click();
      await workspace().waitFor({ state: 'visible' });
    };
    const openHomeStory = async () => {
      await page.goto(base, { waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      const back = page.getByTestId('back-to-creation-start');
      if (await back.isVisible().catch(() => false)) await back.click();
      await page.getByTestId('creation-start').waitFor({ state: 'visible' });
      await page.getByTestId('current-session-id').filter({ hasText: config.sessionId }).waitFor();
      await page.getByTestId('workflow-drama').click();
      await page.getByTestId('open-story-workspace').click();
      await workspace().waitFor({ state: 'visible' });
    };

    await check('首页 drama 入口打开已选三镜故事', async () => {
      await openHomeStory();
      await page.getByTestId('story-tab-shots').click();
      assert.equal(await page.getByTestId('story-shot').count(), 3);
      assert.match(await workspace().locator('.story-meta').innerText(), /v1/);
      await page.getByTestId('story-shot-generation-panel').waitFor();
      await capture('story-generation-home-three-shots.png');
      return { sessionId: config.sessionId, storyId: config.storyId, revision: 1 };
    });

    const prepareAndConfirm = async (shotIndex, expectedRevision) => {
      const shotId = config.shotIds[shotIndex];
      await showStory();
      const prepareResponsePromise = waitTool('prepare_story_shot_generation');
      await page.getByTestId(`story-generation-prepare-${shotId}`).click();
      const prepareResponse = await prepareResponsePromise;
      assert.equal(prepareResponse.status(), 200);
      const preparePayload = await prepareResponse.json();
      const prepareResult = preparePayload.result;
      assert.equal(prepareResult.ready, true, JSON.stringify(prepareResult.requirements));
      const draft = prepareResult.generation_draft;
      assert.equal(draft.session_id, config.sessionId);
      assert.equal(draft.story_id, config.storyId);
      assert.equal(draft.story_revision, expectedRevision);
      assert.equal(draft.shot_id, shotId);
      assert.equal(draft.kind, 't2v');
      assert.equal(draft.status, 'draft');
      assert.equal(draft.job_id, '');
      assert.equal(draft.estimate?.amount, null);
      assert.equal(draft.options?.duration, 2);
      assert.ok(draft.provider, '生成草稿缺少视频 provider');
      assert.ok(draft.model, '生成草稿缺少视频 model');
      const requestArgs = prepareResponse.request().postDataJSON().args;
      assert.equal(requestArgs.base_story_revision, expectedRevision);
      assert.equal(requestArgs.shot_id, shotId);
      await page.getByTestId(`story-generation-draft-${draft.generation_id}`).waitFor();
      assert.match(
        await page.getByTestId(`story-generation-fee-${draft.generation_id}`).innerText(),
        /服务商页面核对实际费用/,
      );
      await page.getByTestId(`story-generation-fee-check-${draft.generation_id}`).check();
      const confirmResponsePromise = waitTool('confirm_story_shot_generation');
      await page.getByTestId(`story-generation-submit-${draft.generation_id}`).click();
      const confirmResponse = await confirmResponsePromise;
      assert.equal(confirmResponse.status(), 200);
      const confirmResult = (await confirmResponse.json()).result;
      assert.equal(confirmResult.requires_confirmation, true);
      assert.equal(confirmResult.confirmation.action, 'story_shot_generation');
      assert.equal(confirmResult.confirmation.payload.generation_id, draft.generation_id);
      await page.getByTestId(`story-generation-focus-confirmation-${draft.generation_id}`).click();
      const card = page.locator(`[data-testid="execution-confirmation"][data-generation-id="${draft.generation_id}"]`);
      await card.waitFor({ state: 'visible' });
      assert.match(await card.innerText(), /确认生成短剧镜头/);
      assert.match(await card.innerText(), /服务商页面核对实际费用/);
      const decideResponsePromise = page.waitForResponse(response =>
        response.request().method() === 'POST'
        && response.url().includes(`/confirmations/${confirmResult.confirmation.confirmation_id}`));
      await card.getByTestId('confirm-execution').click();
      const decideResponse = await decideResponsePromise;
      assert.equal(decideResponse.status(), 200);
      report.flows[`shot${shotIndex + 1}`] = {
        shotId,
        generationId: draft.generation_id,
        clientRequestId: draft.client_request_id,
        preparedRevision: draft.story_revision,
        confirmationId: confirmResult.confirmation.confirmation_id,
        provider: draft.provider,
        model: draft.model,
        providerSignature: draft.provider_signature,
        options: draft.options,
        estimate: draft.estimate,
      };
      return draft;
    };

    await check('第一镜 UI 准备、费用确认、AgentChat 确认提交', async () => {
      const draft = await prepareAndConfirm(0, 1);
      generation1 = draft.generation_id;
      const ready = await waitGeneration(generation1,
        item => ['queued', 'running', 'done', 'succeeded'].includes(item.status), 60000, '第一镜提交');
      assert.equal(ready.snapshot.story_draft.revision, 1);
      await capture('story-generation-shot1-confirmed.png');
      return ready.generation;
    });

    const queryToSuccess = async generationId => {
      await showStory();
      for (let attempt = 0; attempt < 40; attempt += 1) {
        const normal = page.getByTestId(`story-generation-observe-${generationId}`);
        const unknown = page.getByTestId(`story-generation-observe-unknown-${generationId}`);
        const button = await normal.isVisible().catch(() => false) ? normal : unknown;
        await button.waitFor({ state: 'visible' });
        const responsePromise = waitTool('observe_story_generation');
        await button.click();
        const response = await responsePromise;
        assert.equal(response.status(), 200);
        const item = (await response.json()).result.generation;
        if (['done', 'succeeded'].includes(item.status)) {
          const card = page.getByTestId(`story-generation-draft-${generationId}`);
          await poll(async () => (await card.innerText()).includes('视频已生成'), 10000, 100, '镜头完成文案');
          return item;
        }
        await page.waitForTimeout(250);
      }
      throw new Error(`镜头 ${generationId} 查询未完成`);
    };

    const previewAndAdopt = async (generationId, expectedRevision, expectedShotId) => {
      await showStory();
      const done = await queryToSuccess(generationId);
      const output = done.outputs?.find(item => item.available);
      assert.ok(output, '完成镜头缺少可预览输出');
      const mediaResponsePromise = page.waitForResponse(response =>
        response.request().method() === 'GET'
        && response.url().includes(`/story-generations/${generationId}/outputs/${output.index}/media`));
      await page.getByTestId(`story-generation-view-${generationId}-${output.index}`).click();
      const mediaResponse = await mediaResponsePromise;
      assert.equal(mediaResponse.status(), 200);
      const draftCard = page.getByTestId(`story-generation-draft-${generationId}`);
      await draftCard.locator('video').waitFor({ state: 'visible' });
      const playback = await draftCard.locator('video').evaluate(async video => {
        video.muted = true;
        if (video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) {
          await new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(new Error('视频 loadeddata 超时')), 10000);
            video.addEventListener('loadeddata', () => {
              clearTimeout(timer);
              resolve(undefined);
            }, { once: true });
            video.addEventListener('error', () => {
              clearTimeout(timer);
              reject(new Error('视频加载失败'));
            }, { once: true });
          });
        }
        await video.play();
        const deadline = performance.now() + 10000;
        while (video.currentTime < 0.1 && performance.now() < deadline) {
          await new Promise(resolve => requestAnimationFrame(resolve));
        }
        const presented = await new Promise(resolve => {
          if (typeof video.requestVideoFrameCallback === 'function') {
            video.requestVideoFrameCallback((_now, metadata) => resolve({
              mediaTime: metadata.mediaTime,
              presentedFrames: metadata.presentedFrames,
            }));
          } else {
            resolve({ mediaTime: video.currentTime, presentedFrames: 0 });
          }
        });
        const playbackQuality = typeof video.getVideoPlaybackQuality === 'function'
          ? video.getVideoPlaybackQuality()
          : null;
        return {
          readyState: video.readyState,
          currentTime: video.currentTime,
          duration: video.duration,
          width: video.videoWidth,
          height: video.videoHeight,
          mediaTime: presented.mediaTime,
          presentedFrames: presented.presentedFrames,
          totalVideoFrames: playbackQuality?.totalVideoFrames ?? 0,
          droppedVideoFrames: playbackQuality?.droppedVideoFrames ?? 0,
        };
      });
      assert.ok(playback.readyState >= 2, '视频未进入 loadeddata');
      assert.ok(playback.currentTime >= 0.1, `视频未实际播放，currentTime=${playback.currentTime}`);
      assert.ok(playback.mediaTime >= 0.1, `视频帧时间未推进，mediaTime=${playback.mediaTime}`);
      assert.ok(playback.width > 0 && playback.height > 0, '视频可见帧尺寸无效');
      assert.ok(playback.presentedFrames > 0 || playback.totalVideoFrames > 0, '视频没有已呈现帧');
      report.previews.push({ generationId, outputIndex: output.index, ...playback });
      await capture(`story-generation-${generationId}-preview.png`);

      const adoptResponsePromise = waitTool('adopt_story_generation');
      await page.getByTestId(`story-generation-adopt-${generationId}-${output.index}`).click();
      const adoptResponse = await adoptResponsePromise;
      assert.equal(adoptResponse.status(), 200);
      const result = (await adoptResponse.json()).result;
      assert.equal(result.story_draft.session_id, config.sessionId);
      assert.equal(result.story_draft.revision, expectedRevision);
      assert.equal(result.binding.shot_id, expectedShotId);
      assert.ok(result.asset?.asset_id);
      const reloadResponsePromise = waitTool('get_story_draft');
      await page.getByTestId('story-reload').click();
      const reloadResponse = await reloadResponsePromise;
      assert.equal(reloadResponse.status(), 200);
      const reloaded = (await reloadResponse.json()).result.story_draft;
      assert.equal(reloaded.revision, expectedRevision);
      assert.equal(reloaded.story_id, config.storyId);
      await poll(async () => (await workspace().locator('.story-meta').innerText()).includes(`v${expectedRevision}`),
        15000, 150, `故事 v${expectedRevision}`);
      return {
        generationId,
        revision: result.story_draft.revision,
        assetId: result.asset.asset_id,
        output,
        reloadedRevision: reloaded.revision,
      };
    };

    await check('第一镜 UI 查询 done、认证 Blob 预览并采纳 v2', async () => {
      const adopted = await previewAndAdopt(generation1, 2, config.shotIds[0]);
      adoptedShot1 = adopted.assetId;
      report.flows.shot1.adopted = adopted;
      return adopted;
    });

    await check('第二镜基于 v2 准备，提交 unknown 后显式恢复原请求', async () => {
      const draft = await prepareAndConfirm(1, 2);
      generation2 = draft.generation_id;
      const unknown = await waitGeneration(generation2,
        item => item.status === 'unknown', 60000, '第二镜 unknown');
      assert.equal(unknown.snapshot.story_draft.revision, 2);
      const beforeResumeHits = await poll(() => {
        const values = providerSubmissions();
        return values.length >= 2 ? values : null;
      }, 15000, 200, 'unknown 提交的 provider 请求');
      assert.equal(beforeResumeHits.length, 2, `恢复前 provider 请求应为 2，实际 ${beforeResumeHits.length}`);
      await showStory();
      await page.getByTestId(`story-generation-resume-${generation2}`).waitFor({ state: 'visible' });
      await capture('story-generation-shot2-unknown.png');
      const resumeResponsePromise = waitTool('resume_story_generation');
      await page.getByTestId(`story-generation-resume-${generation2}`).click();
      const resumeResponse = await resumeResponsePromise;
      assert.equal(resumeResponse.status(), 200);
      const resumeBody = await resumeResponse.json();
      const resumed = resumeBody.result.generation;
      assert.equal(resumeResponse.request().postDataJSON().args.client_request_id, draft.client_request_id);
      assert.ok(['queued', 'running', 'done', 'succeeded'].includes(resumed.status));
      await poll(() => providerSubmissions().length === 2, 10000, 150, 'provider 请求数稳定');
      report.flows.shot2.unknown = unknown.generation;
      report.flows.shot2.resumed = resumed;
      return { beforeResumeProviderRequests: beforeResumeHits.length, resumed };
    });

    await check('第二镜 UI 查询 done 并采纳 v3', async () => {
      const adopted = await previewAndAdopt(generation2, 3, config.shotIds[1]);
      adoptedShot2 = adopted.assetId;
      report.flows.shot2.adopted = adopted;
      return adopted;
    });

    await check('三镜绑定生成镜头与 0-2 秒原素材区间，生成 6 秒方案', async () => {
      await showStory();
      await page.getByTestId('story-tab-shots').click();
      const bindings = [
        [config.shotIds[0], adoptedShot1],
        [config.shotIds[1], adoptedShot2],
        [config.shotIds[2], config.originalAssetId],
      ];
      for (const [shotId, assetId] of bindings) {
        await page.getByTestId(`story-edit-asset-${shotId}`).selectOption(assetId);
        await page.getByTestId(`story-edit-start-${shotId}`).fill('0');
        await page.getByTestId(`story-edit-end-${shotId}`).fill('2');
      }
      const responsePromise = waitTool('prepare_story_edit_plan');
      await page.getByTestId('story-prepare-plan').click();
      const response = await responsePromise;
      assert.equal(response.status(), 200);
      const result = (await response.json()).result;
      assert.equal(result.ready, true, JSON.stringify(result.requirements));
      const current = await snapshot();
      plan = current.plan;
      assert.ok(plan, '方案未写入快照');
      assert.equal(plan.shots.length, 3);
      assert.equal(Number(plan.options.target_duration_seconds), 6);
      assert.deepEqual(plan.shots.map(item => [
        item.asset_id,
        Number(item.source_start_seconds),
        Number(item.source_end_seconds),
        Number(item.timeline_start_seconds),
        Number(item.timeline_end_seconds),
      ]), [
        [adoptedShot1, 0, 2, 0, 2],
        [adoptedShot2, 0, 2, 2, 4],
        [config.originalAssetId, 0, 2, 4, 6],
      ]);
      assert.equal(plan.source.story_binding.story_revision, 3);
      report.plan = {
        revision: plan.revision,
        options: plan.options,
        shots: plan.shots,
        storyBinding: plan.source.story_binding,
      };
      await capture('story-generation-plan-six-seconds.png');
      return { revision: plan.revision, options: plan.options };
    });

    await check('UI 生成 preview 与 server confirmation render 两条任务并完整解码', async () => {
      tasksBefore = taskList(await api('GET', '/tasks'));
      await page.getByRole('button', { name: '剪辑方案', exact: true }).click();
      await page.getByTestId('agent-plan-workspace').waitFor();
      await page.getByRole('button', { name: /渲染前 10 秒预览/ }).click();
      const previewEvent = await waitExecutionKind(config.sessionId, 'preview');

      const startResponsePromise = waitTool('start_render');
      await page.getByRole('button', { name: '开始制作（需确认）', exact: true }).click();
      const startResponse = await startResponsePromise;
      assert.equal(startResponse.status(), 200);
      const pending = await poll(async () => {
        const value = await snapshot();
        return (value.pending_confirmations || []).find(item => item.action === 'start_render') || null;
      }, 30000, 150, '制作确认单');
      const card = page.locator(`[data-testid="execution-confirmation"][data-confirmation-id="${pending.confirmation_id}"]`);
      await card.waitFor({ state: 'visible' });
      const decideResponsePromise = page.waitForResponse(response =>
        response.request().method() === 'POST'
        && response.url().includes(`/confirmations/${pending.confirmation_id}`));
      await card.getByTestId('confirm-execution').click();
      assert.equal((await decideResponsePromise).status(), 200);
      const renderEvent = await waitExecutionKind(config.sessionId, 'render');

      const previewFiles = resultFiles([previewEvent], 'preview');
      const renderFiles = resultFiles([renderEvent], 'render');
      assert.ok(previewFiles.length >= 1, '预览任务没有输出');
      assert.ok(renderFiles.length >= 1, '制作任务没有输出');
      report.media = [
        { kind: 'preview', taskId: previewEvent.payload.task_id, ...decodeMedia(previewFiles[0].path) },
        { kind: 'render', taskId: renderEvent.payload.task_id, ...decodeMedia(renderFiles[0].path) },
      ];
      const expectedWidth = Number(plan.options.width);
      const expectedHeight = Number(plan.options.height);
      assert.ok(expectedWidth > 0 && expectedHeight > 0, '方案缺少精确宽度或高度');
      for (const item of report.media) {
        assert.equal(item.width, expectedWidth, `${item.kind} 宽度与方案不一致`);
        assert.equal(item.height, expectedHeight, `${item.kind} 高度与方案不一致`);
        assert.ok(Math.abs(item.duration - 6) <= 0.2, `${item.kind} 时长应约 6 秒`);
      }
      const tasksAfter = taskList(await api('GET', '/tasks'));
      assert.equal(tasksAfter.length - tasksBefore.length, 2,
        `预览与制作应新增 2 个任务，实际新增 ${tasksAfter.length - tasksBefore.length}`);
      report.tasks = {
        before: tasksBefore.map(task => task.task_id),
        after: tasksAfter.map(task => task.task_id),
        created: tasksAfter.filter(task => !tasksBefore.some(before => before.task_id === task.task_id)),
      };
      await capture('story-generation-two-decoded-tasks.png');
      return {
        taskCount: report.tasks.created.length,
        expectedSize: [expectedWidth, expectedHeight],
        media: report.media.map(item => ({
          kind: item.kind, width: item.width, height: item.height, duration: item.duration,
        })),
      };
    });

    await check('刷新后恢复生成归属、素材清单与六秒方案绑定', async () => {
      await openHomeStory();
      await page.getByTestId('story-tab-shots').click();
      const firstOwnership = await page.getByTestId(`story-generation-shot-${config.shotIds[0]}`).innerText();
      const secondOwnership = await page.getByTestId(`story-generation-shot-${config.shotIds[1]}`).innerText();
      assert.match(firstOwnership, /生成自草稿 v1/);
      assert.match(firstOwnership, /当前 v3/);
      assert.match(secondOwnership, /生成自草稿 v2/);
      assert.match(secondOwnership, /当前 v3/);
      assert.equal(await page.getByTestId(`story-edit-asset-${config.shotIds[0]}`).inputValue(), adoptedShot1);
      assert.equal(await page.getByTestId(`story-edit-asset-${config.shotIds[1]}`).inputValue(), adoptedShot2);
      assert.equal(await page.getByTestId(`story-edit-asset-${config.shotIds[2]}`).inputValue(), config.originalAssetId);
      const current = await snapshot();
      assert.equal(current.story_draft.revision, 3);
      assert.ok((current.manifest.assets || []).some(item => item.asset_id === config.originalAssetId));
      assert.ok((current.manifest.assets || []).some(item => item.asset_id === adoptedShot1));
      assert.ok((current.manifest.assets || []).some(item => item.asset_id === adoptedShot2));
      const afterSha = sha256(originalPath);
      assert.equal(afterSha, originalSha, '原素材 SHA 已变化');
      report.source.sha256After = afterSha;
      report.source.manifestPreserved = true;
      await capture('story-generation-refreshed-provenance.png');
      return { revision: 3, originalAssetPresent: true, sourceShaUnchanged: true };
    });

    await check('1340x954 与 683x512 布局可滚动点击', async () => {
      for (const viewport of [{ width: 1340, height: 954 }, { width: 683, height: 512 }]) {
        await page.setViewportSize(viewport);
        await page.getByTestId('story-shot-generation-panel').scrollIntoViewIfNeeded();
        const geometry = await page.getByTestId('story-shot-generation-panel').evaluate(element => {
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
        assert.ok(geometry.width > 0);
        assert.ok(geometry.contentClientWidth > 0, '找不到主内容视口');
        assert.ok(geometry.scrollWidth <= geometry.clientWidth + 1, '生成面板横向溢出');
        assert.ok(geometry.contentScrollWidth <= geometry.contentClientWidth + 1, '主内容横向溢出');
        assert.ok(geometry.documentScrollWidth <= geometry.documentClientWidth + 1, '页面横向溢出');
        for (const generationId of [generation1, generation2]) {
          const button = page.getByTestId(`story-generation-observe-${generationId}`);
          await button.scrollIntoViewIfNeeded();
          await button.click({ trial: true });
        }
        const prepare = page.getByTestId(`story-generation-prepare-${config.shotIds[0]}`);
        await prepare.scrollIntoViewIfNeeded();
        await prepare.click({ trial: true });
        await page.getByTestId('story-prepare-plan').scrollIntoViewIfNeeded();
        await page.getByTestId('story-prepare-plan').click({ trial: true });
        report.layouts.push({ viewport, ...geometry });
        await capture(`story-generation-ui-${viewport.width}x${viewport.height}.png`);
      }
      return report.layouts;
    });

    await check('API 独立检查跨会话与修改后目标冲突', async () => {
      const other = await api('POST', '/agent/sessions', {
        workspace: 'agent',
        material_root: config.materials,
        output_dir: config.outputs,
      });
      const otherSessionId = other.session.session_id;
      const crossSession = await apiRaw(
        'POST',
        `/agent/sessions/${otherSessionId}/tools/observe_story_generation`,
        { args: { generation_id: generation1 } },
      );
      assert.equal(crossSession.status, 422);
      assert.equal(errorCode(crossSession.payload), 'E_STORY_GENERATION_NOT_FOUND');

      const providerBefore = providerSubmissions().length;
      const prepared = await callTool(config.sessionId, 'prepare_story_shot_generation', {
        base_story_revision: 3,
        shot_id: config.shotIds[2],
        kind: 't2v',
        reference_asset_ids: [],
        options: { duration: 2, aspect: '9:16', resolution: '720p' },
        client_request_id: `story-video-unadopted-${Date.now()}`,
      });
      assert.equal(prepared.ready, true, JSON.stringify(prepared.requirements));
      assert.equal(prepared.generation_draft.status, 'draft');
      assert.equal(prepared.generation_draft.job_id, '');
      assert.equal(prepared.generation_draft.story_revision, 3);
      assert.equal(prepared.generation_draft.shot_id, config.shotIds[2]);
      assert.equal(providerSubmissions().length, providerBefore, '准备草稿不应调用视频供应商');

      const current = await snapshot();
      const content = JSON.parse(JSON.stringify(current.story_draft.content));
      const shot3 = content.shots.find(item => item.shot_id === config.shotIds[2]);
      shot3.visual_prompt += ' · modified target API check';
      const changed = await callTool(config.sessionId, 'update_story_draft', {
        content,
        base_revision: 3,
        client_request_id: `story-video-modified-${Date.now()}`,
        source_text: content.script,
      });
      assert.equal(changed.story_draft.revision, 4);
      const modifiedTarget = await apiRaw(
        'POST',
        `/agent/sessions/${config.sessionId}/tools/confirm_story_shot_generation`,
        {
          args: {
            generation_id: prepared.generation_draft.generation_id,
            draft_digest: prepared.generation_draft.draft_digest,
            cost_confirmed: true,
            client_request_id: `story-video-confirm-changed-${Date.now()}`,
          },
        },
      );
      assert.equal(modifiedTarget.status, 422);
      const modifiedCode = errorCode(modifiedTarget.payload);
      assert.ok([
        'E_STORY_GENERATION_SHOT_CONFLICT',
        'E_STORY_GENERATION_REVISION_CONFLICT',
      ].includes(modifiedCode), `修改后目标应返回冲突，实际 ${modifiedCode}`);
      assert.equal(providerSubmissions().length, providerBefore, '拒绝修改目标时不应提交视频供应商');
      return {
        crossSession: { status: crossSession.status, code: errorCode(crossSession.payload) },
        modifiedTarget: {
          status: modifiedTarget.status,
          code: modifiedCode,
          revision: 4,
          generationId: prepared.generation_draft.generation_id,
          providerSubmissions: providerSubmissions().length,
        },
      };
    });

    await check('loopback、provider 请求、页面错误与零付费证据', async () => {
      const hits = await poll(() => {
        const values = providerSubmissions();
        return values.length >= 2 ? values : null;
      }, 15000, 200, 'provider 请求证据');
      report.providerRequests = hits.map(hit => ({
        method: hit.method,
        path: hit.path,
        client_request_id: hit.client_request_id || hit.body?.client_request_id || '',
      }));
      assert.equal(hits.length, 2, `provider 请求应为 2，实际 ${hits.length}`);
      assert.deepEqual(report.externalRequests, []);
      assert.deepEqual(report.failedResponses, []);
      assert.deepEqual(report.pageErrors, []);
      assert.equal(report.paidCalls, 0);
      const verificationFile = path.join(lab, 'verification.json');
      if (fs.existsSync(verificationFile)) {
        const verification = JSON.parse(fs.readFileSync(verificationFile, 'utf8'));
        assert.equal(verification.paidCalls, 0);
        report.serverVerification = verification;
      }
      const nonLoopback = report.requests.filter(item => !['127.0.0.1', 'localhost'].includes(new URL(item.origin).hostname));
      assert.deepEqual(nonLoopback, []);
      return {
        providerRequests: report.providerRequests.length,
        externalRequests: report.externalRequests.length,
        pageErrors: report.pageErrors.length,
        paidCalls: 0,
      };
    });

    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    process.exitCode = 1;
    if (page) {
      await page.screenshot({
        path: path.join(lab, 'story-generation-ui-failure.png'),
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
      providerRequests: report.providerRequests.length,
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
