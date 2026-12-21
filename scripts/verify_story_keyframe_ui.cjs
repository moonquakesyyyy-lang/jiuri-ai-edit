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
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const base = String(config.base || '').replace(/\/+$/, '');
const token = String(config.token || 'story-video-local-only');
const baseUrl = new URL(base);
assert.equal(baseUrl.protocol, 'http:');
assert.ok(['127.0.0.1', 'localhost'].includes(baseUrl.hostname), 'base 必须是 loopback');
assert.equal(config.imageMode, true, 'server.json imageMode 必须为 true');
assert.equal(config.storyRevision, 1);
assert.deepEqual(config.shotIds, ['story-shot-1', 'story-shot-2', 'story-shot-3']);
for (const key of ['sessionId', 'storyId', 'materials', 'outputs', 'originalAssetId']) {
  assert.ok(config[key], `server.json 缺少 ${key}`);
}
assert.ok(fs.existsSync(config.materials), '素材目录不存在');
assert.ok(fs.existsSync(config.outputs), '输出目录不存在');

const report = {
  ok: false,
  mode: 'local-controlled-keyframe-i2v',
  startedAt: new Date().toISOString(),
  script: __filename,
  scriptSha256: loadedScriptSha256,
  lab,
  base,
  imageMode: true,
  sessionId: config.sessionId,
  storyId: config.storyId,
  storyRevision: config.storyRevision,
  shotIds: config.shotIds,
  paidCalls: 0,
  providerRequests: { image: [], video: [] },
  checks: [],
  flows: {},
  requests: [],
  externalRequests: [],
  failedResponses: [],
  pageErrors: [],
  consoleErrors: [],
  screenshots: [],
  layouts: [],
  previews: [],
  media: [],
  tasks: {},
  source: {},
};
let browser;
let page;

function writeReport() {
  const filename = path.join(lab, 'story-keyframe-ui-report.json');
  fs.writeFileSync(filename, JSON.stringify(report, null, 2) + '\n', 'utf8');
  return filename;
}

function writeEvidence() {
  const filename = path.join(lab, 'story-keyframe-ui-evidence.json');
  fs.writeFileSync(filename, JSON.stringify({
    sessionId: config.sessionId,
    storyId: config.storyId,
    scriptSha256: loadedScriptSha256,
    originalAssetId: config.originalAssetId,
    flows: report.flows,
    source: report.source,
    previews: report.previews,
    media: report.media,
    tasks: report.tasks,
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

function executable(candidates, command) {
  const found = candidates.filter(Boolean).find(candidate => candidate === command || fs.existsSync(candidate));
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

function labMediaPath(value) {
  const resolved = path.isAbsolute(value) ? path.resolve(value) : path.resolve(value);
  assert.ok(resolved.startsWith(lab + path.sep), '媒体路径不在 lab 内');
  assert.ok(fs.existsSync(resolved), '媒体文件不存在');
  return resolved;
}

function probeMedia(filename) {
  const resolved = labMediaPath(filename);
  const result = spawnSync(ffprobe, [
    '-v', 'error', '-select_streams', 'v:0',
    '-show_entries', 'stream=width,height,avg_frame_rate,duration',
    '-show_entries', 'format=duration', '-of', 'json', resolved,
  ], { encoding: 'utf8', timeout: 30000, windowsHide: true });
  assert.equal(result.status, 0, 'ffprobe failed');
  const value = JSON.parse(result.stdout || '{}');
  const stream = value.streams?.[0] || {};
  const duration = Number(stream.duration ?? value.format?.duration);
  const [numerator, denominator = 1] = String(stream.avg_frame_rate || '').split('/').map(Number);
  return {
    path: resolved,
    width: Number(stream.width),
    height: Number(stream.height),
    duration,
    fps: Number.isFinite(numerator) && denominator ? numerator / denominator : null,
  };
}

function decodeMedia(filename) {
  const resolved = labMediaPath(filename);
  const result = spawnSync(ffmpeg, [
    '-hide_banner', '-v', 'error', '-i', resolved, '-f', 'null', '-',
  ], { encoding: 'utf8', timeout: 120000, windowsHide: true });
  assert.equal(result.status, 0, 'ffmpeg decode failed');
  assert.equal(String(result.stderr || '').trim(), '', 'ffmpeg decode stderr');
  return { ...probeMedia(resolved), bytes: fs.statSync(resolved).size, decodeExit: 0 };
}

function generation(snapshot, generationId) {
  return (snapshot.story_generations || []).find(item => item.generation_id === generationId);
}

async function snapshot() {
  return api('GET', `/agent/sessions/${config.sessionId}`);
}

async function waitGeneration(generationId, predicate, timeout = 60000, label = '镜头生成') {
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

function providerSubmissions(kind) {
  return providerHits().filter(hit => {
    if (hit.method !== 'POST') return false;
    const value = String(hit.path || '');
    if (kind === 'image') return /(?:\/v1)?\/images\/generations$/i.test(value) || /image_generation$/i.test(value);
    return /video_generation$|\/video\/gen$/i.test(value);
  });
}

function submissionCounts() {
  return {
    image: providerSubmissions('image').length,
    video: providerSubmissions('video').length,
  };
}

function imageFiles(directory) {
  const values = [];
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    const filename = path.join(directory, entry.name);
    if (entry.isDirectory()) values.push(...imageFiles(filename));
    else if (/\.(png|jpe?g)$/i.test(entry.name)) values.push(filename);
  }
  return values;
}

function requestLedger(kind) {
  const filename = path.join(lab, kind === 'image' ? 'image-requests.json' : 'video-requests.json');
  if (!fs.existsSync(filename)) return [];
  try { return JSON.parse(fs.readFileSync(filename, 'utf8')); }
  catch { return []; }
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
  let t2vGeneration = '';
  let t2vAsset = '';
  let imageGenerationId = '';
  let imageAsset = '';
  let imageFile = '';
  let i2vGeneration = '';
  let i2vAsset = '';
  let plan = null;
  let tasksBefore = [];
  try {
    const seeded = await snapshot();
    assert.equal(seeded.story_draft.story_id, config.storyId);
    assert.equal(seeded.story_draft.revision, 1);
    assert.deepEqual(seeded.story_draft.content.shots.map(item => item.shot_id), config.shotIds);
    assert.deepEqual(seeded.story_draft.content.shots.map(item => item.duration_seconds), [2, 2, 2]);
    const original = (seeded.manifest.assets || []).find(item => item.asset_id === config.originalAssetId);
    assert.ok(original, 'manifest 缺少原素材');
    originalPath = path.isAbsolute(original.path)
      ? original.path
      : [
        path.resolve(config.materials, original.path),
        path.resolve(lab, original.path),
        path.resolve(root, original.path),
      ].find(candidate => fs.existsSync(candidate)) || path.resolve(config.materials, original.path);
    originalSha = sha256(originalPath);
    const originalVideo = probeMedia(originalPath);
    assert.ok(Math.abs(originalVideo.duration - 6) <= 0.2, '原素材应为 6 秒');
    report.source = { assetId: config.originalAssetId, path: originalPath,
      sha256Before: originalSha, video: originalVideo };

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
    const normalizeHome = async () => {
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('creation-workbench').waitFor();
      const back = page.getByTestId('back-to-creation-start');
      if (await back.isVisible().catch(() => false)) await back.click();
      await page.getByTestId('creation-start').waitFor({ state: 'visible' });
      await page.getByTestId('current-session-id').filter({ hasText: config.sessionId }).waitFor();
    };
    const showStory = async () => {
      await normalizeHome();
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

    await check('首页 drama 打开三镜故事与 imageMode', async () => {
      await openHomeStory();
      await page.getByTestId('story-tab-shots').click();
      assert.equal(await page.getByTestId('story-shot').count(), 3);
      await page.getByTestId('story-shot-generation-panel').waitFor();
      await capture('story-keyframe-home.png');
      return { revision: 1, imageMode: true };
    });

    const prepareConfirmation = async ({ shotIndex, kind, revision }) => {
      const shotId = config.shotIds[shotIndex];
      await showStory();
      if (kind === 'image') {
        await page.getByTestId(`story-generation-image-size-${shotId}`).selectOption('1024x1536');
      }
      const testId = kind === 'image'
        ? `story-generation-prepare-image-${shotId}`
        : kind === 'i2v'
          ? `story-generation-prepare-i2v-${shotId}`
          : `story-generation-prepare-${shotId}`;
      const prepareResponsePromise = waitTool('prepare_story_shot_generation');
      await page.getByTestId(testId).click();
      const prepareResponse = await prepareResponsePromise;
      assert.equal(prepareResponse.status(), 200);
      const result = (await prepareResponse.json()).result;
      assert.equal(result.ready, true, JSON.stringify(result.requirements));
      const draft = result.generation_draft;
      assert.equal(draft.kind, kind);
      assert.equal(draft.stage, kind === 'image' ? 'keyframe' : 'video');
      assert.equal(draft.artifact_role, kind === 'image' ? 'keyframe' : 'shot_video');
      assert.equal(draft.story_revision, revision);
      assert.equal(draft.shot_id, shotId);
      assert.equal(draft.status, 'draft');
      assert.equal(draft.job_id, '');
      assert.equal(draft.estimate?.amount, null);
      const args = prepareResponse.request().postDataJSON().args;
      assert.equal(args.base_story_revision, revision);
      assert.equal(args.shot_id, shotId);
      if (kind === 'image') {
        assert.deepEqual(args.options, { size: '1024x1536', count: 1 });
        assert.deepEqual(args.reference_asset_ids, []);
      } else {
        assert.equal(args.options.duration, 2);
        if (kind === 'i2v') assert.deepEqual(args.reference_asset_ids, [imageAsset]);
        else assert.deepEqual(args.reference_asset_ids, []);
      }
      await page.getByTestId(`story-generation-draft-${draft.generation_id}`).waitFor();
      await page.getByTestId(`story-generation-fee-check-${draft.generation_id}`).check();
      const countsBefore = submissionCounts();
      const confirmResponsePromise = waitTool('confirm_story_shot_generation');
      await page.getByTestId(`story-generation-submit-${draft.generation_id}`).click();
      const confirmResponse = await confirmResponsePromise;
      assert.equal(confirmResponse.status(), 200);
      const confirmResult = (await confirmResponse.json()).result;
      assert.equal(confirmResult.requires_confirmation, true);
      assert.equal(confirmResult.confirmation.action, 'story_shot_generation');
      assert.equal(confirmResult.confirmation.type, kind === 'image' ? 'image_generation' : 'video_generation');
      assert.deepEqual(submissionCounts(), countsBefore, '费用确认单创建前不应调用供应商');
      await page.getByTestId(`story-generation-focus-confirmation-${draft.generation_id}`).click();
      const card = page.locator(`[data-testid="execution-confirmation"][data-generation-id="${draft.generation_id}"]`);
      await card.waitFor({ state: 'visible' });
      const decideResponsePromise = page.waitForResponse(response =>
        response.request().method() === 'POST'
        && response.url().includes(`/confirmations/${confirmResult.confirmation.confirmation_id}`));
      await card.getByTestId('confirm-execution').click();
      const decideResponse = await decideResponsePromise;
      assert.equal(decideResponse.status(), 200);
      report.flows[`${kind}-${shotIndex + 1}`] = {
        shotId, generationId: draft.generation_id, clientRequestId: draft.client_request_id,
        revision, provider: draft.provider, model: draft.model, options: draft.options,
      };
      return { draft, confirmResult, countsBefore };
    };

    const queryToSuccess = async (generationId, label) => {
      await showStory();
      for (let attempt = 0; attempt < 50; attempt += 1) {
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
          await poll(async () => (await card.innerText()).includes(label), 10000, 100, `${label}文案`);
          return item;
        }
        await page.waitForTimeout(200);
      }
      throw new Error(`生成 ${generationId} 查询未完成`);
    };

    const resumeUnknown = async (generationId, draft, mediaKind) => {
      const unknown = await waitGeneration(generationId, item => item.status === 'unknown',
        60000, `${mediaKind} unknown`);
      const before = submissionCounts();
      await showStory();
      await page.getByTestId(`story-generation-resume-${generationId}`).waitFor({ state: 'visible' });
      const responsePromise = waitTool('resume_story_generation');
      await page.getByTestId(`story-generation-resume-${generationId}`).click();
      const response = await responsePromise;
      assert.equal(response.status(), 200);
      assert.equal(response.request().postDataJSON().args.client_request_id, draft.client_request_id);
      const payload = (await response.json()).result;
      const resumed = payload.generation;
      const ledgerKind = mediaKind === 'image' ? 'image' : 'video';
      const records = await poll(() => {
        const matched = requestLedger(ledgerKind)
          .filter(item => item.client_request_id === draft.client_request_id);
        return matched.some(item => item.duplicate === false)
          && matched.some(item => item.duplicate === true) ? matched : null;
      }, 15000, 150, `${mediaKind} request ledger`);
      const originalRequest = records.find(item => item.duplicate === false);
      const recoveryRequest = records.find(item => item.duplicate === true);
      assert.ok(originalRequest?.job_id, 'request ledger 缺少原 job_id');
      assert.equal(recoveryRequest.job_id, originalRequest.job_id, '恢复未命中原 job');
      assert.equal(resumed.job_id, originalRequest.job_id, 'story generation 未回填原 job');
      assert.deepEqual(submissionCounts(), before, '恢复不应增加供应商 POST');
      report.flows[`${mediaKind}-resume`] = {
        generationId,
        clientRequestId: draft.client_request_id,
        originalJobId: originalRequest.job_id,
        recoveredJobId: recoveryRequest.job_id,
        originalDuplicate: originalRequest.duplicate,
        recoveryDuplicate: recoveryRequest.duplicate,
        counts: submissionCounts(),
      };
      return { unknown: unknown.generation, resumed, originalRequest, recoveryRequest };
    };

    const previewVideo = async generationId => {
      await showStory();
      const responsePromise = page.waitForResponse(response =>
        response.request().method() === 'GET'
        && response.url().includes(`/story-generations/${generationId}/outputs/0/media`));
      await page.getByTestId(`story-generation-view-${generationId}-0`).click();
      assert.equal((await responsePromise).status(), 200);
      const video = page.getByTestId(`story-generation-draft-${generationId}`).locator('video');
      await video.waitFor({ state: 'visible' });
      const playback = await video.evaluate(async element => {
        element.muted = true;
        if (element.readyState < 2) {
          await new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(new Error('loadeddata 超时')), 10000);
            element.addEventListener('loadeddata', () => { clearTimeout(timer); resolve(undefined); }, { once: true });
            element.addEventListener('error', () => { clearTimeout(timer); reject(new Error('视频加载失败')); }, { once: true });
          });
        }
        await element.play();
        const deadline = performance.now() + 10000;
        while (element.currentTime < 0.1 && performance.now() < deadline) {
          await new Promise(resolve => requestAnimationFrame(resolve));
        }
        const metadata = await new Promise(resolve => {
          if (typeof element.requestVideoFrameCallback === 'function') {
            element.requestVideoFrameCallback((_now, value) => resolve(value));
          } else resolve({ mediaTime: element.currentTime, presentedFrames: 0 });
        });
        return {
          readyState: element.readyState, currentTime: element.currentTime, mediaTime: metadata.mediaTime,
          presentedFrames: metadata.presentedFrames, width: element.videoWidth, height: element.videoHeight,
        };
      });
      assert.ok(playback.readyState >= 2 && playback.currentTime >= 0.1 && playback.mediaTime >= 0.1);
      assert.ok(playback.width > 0 && playback.height > 0);
      report.previews.push({ generationId, kind: 'video', ...playback });
      await capture(`story-keyframe-i2v-${generationId}.png`);
      return playback;
    };

    const previewImage = async generationId => {
      await showStory();
      const responsePromise = page.waitForResponse(response =>
        response.request().method() === 'GET'
        && response.url().includes(`/story-generations/${generationId}/outputs/0/media`));
      await page.getByTestId(`story-generation-view-${generationId}-0`).click();
      const response = await responsePromise;
      assert.equal(response.status(), 200);
      assert.match(response.headers()['content-type'] || '', /^image\/png/);
      const image = page.getByTestId(`story-generation-draft-${generationId}`).locator('img');
      await image.waitFor({ state: 'visible' });
      await page.waitForFunction(id => {
        const element = document.querySelector(`[data-testid="story-generation-draft-${id}"] img`);
        return element?.complete && element.naturalWidth >= 1024 && element.naturalHeight >= 1024;
      }, generationId);
      const dimensions = await image.evaluate(element => ({
        naturalWidth: element.naturalWidth,
        naturalHeight: element.naturalHeight,
        currentSrc: element.currentSrc,
      }));
      assert.equal(dimensions.naturalWidth, 1024);
      assert.equal(dimensions.naturalHeight, 1536);
      assert.ok(dimensions.currentSrc.startsWith('blob:'));
      report.previews.push({ generationId, kind: 'image', ...dimensions });
      await capture('story-keyframe-image-preview.png');
      return dimensions;
    };

    const adoptGeneration = async (generationId, expectedRevision, expectedShotId) => {
      const responsePromise = waitTool('adopt_story_generation');
      await page.getByTestId(`story-generation-adopt-${generationId}-0`).click();
      const response = await responsePromise;
      assert.equal(response.status(), 200);
      const result = (await response.json()).result;
      assert.equal(result.story_draft.revision, expectedRevision);
      assert.equal(result.binding.shot_id, expectedShotId);
      assert.ok(result.asset?.asset_id);
      return result;
    };

    await check('第一镜 T2V 完成播放并采纳 v2', async () => {
      const prepared = await prepareConfirmation({ shotIndex: 0, kind: 't2v', revision: 1 });
      t2vGeneration = prepared.draft.generation_id;
      await waitGeneration(t2vGeneration,
        item => ['queued', 'running', 'done', 'succeeded'].includes(item.status), 60000, 'T2V提交');
      await poll(() => submissionCounts().video === 1, 15000, 150, '第一镜供应商POST');
      await queryToSuccess(t2vGeneration, '视频已生成');
      await previewVideo(t2vGeneration);
      const adopted = await adoptGeneration(t2vGeneration, 2, config.shotIds[0]);
      t2vAsset = adopted.asset.asset_id;
      report.flows.t2vAdopt = { generationId: t2vGeneration, assetId: t2vAsset, revision: 2 };
      return { generationId: t2vGeneration, assetId: t2vAsset };
    });

    await check('第二镜关键帧 unknown→resume 同 job、图片可见并采纳', async () => {
      const prepared = await prepareConfirmation({ shotIndex: 1, kind: 'image', revision: 2 });
      imageGenerationId = prepared.draft.generation_id;
      await poll(() => submissionCounts().image === 1, 15000, 150, '图片供应商POST');
      const resumed = await resumeUnknown(imageGenerationId, prepared.draft, 'image');
      assert.ok(resumed.resumed.job_id, '图片恢复后应返回 job_id');
      await queryToSuccess(imageGenerationId, '关键帧已生成');
      await previewImage(imageGenerationId);
      const adopted = await adoptGeneration(imageGenerationId, 2, config.shotIds[1]);
      imageAsset = adopted.asset.asset_id;
      assert.ok((adopted.story_media_assets || []).some(item => item.asset_id === imageAsset));
      const current = await snapshot();
      assert.equal(current.story_draft.revision, 2);
      assert.ok((current.story_media_assets || []).some(item => item.asset_id === imageAsset));
      assert.ok(!(current.manifest.assets || []).some(item => item.asset_id === imageAsset));
      report.flows.imageAdopt = {
        generationId: imageGenerationId,
        clientRequestId: prepared.draft.client_request_id,
        assetId: imageAsset,
        storyRevision: 2,
        manifestIncludesImage: false,
      };
      await capture('story-keyframe-image-adopted.png');
      return report.flows.imageAdopt;
    });

    await check('同镜关键帧 I2V unknown→resume 同 job、播放并采纳 v3', async () => {
      const prepared = await prepareConfirmation({ shotIndex: 1, kind: 'i2v', revision: 2 });
      i2vGeneration = prepared.draft.generation_id;
      assert.deepEqual(prepared.draft.reference_assets?.map(item => item.asset_id), [imageAsset]);
      await poll(() => submissionCounts().video === 2, 15000, 150, '第二镜视频供应商POST');
      await resumeUnknown(i2vGeneration, prepared.draft, 'i2v');
      await queryToSuccess(i2vGeneration, '视频已生成');
      await previewVideo(i2vGeneration);
      const adopted = await adoptGeneration(i2vGeneration, 3, config.shotIds[1]);
      i2vAsset = adopted.asset.asset_id;
      report.flows.i2vAdopt = {
        generationId: i2vGeneration,
        assetId: i2vAsset,
        referenceAssetId: imageAsset,
        revision: 3,
      };
      return report.flows.i2vAdopt;
    });

    await check('三镜 0-2 秒绑定生成 6 秒方案', async () => {
      await showStory();
      await page.getByTestId('story-tab-shots').click();
      const bindings = [
        [config.shotIds[0], t2vAsset],
        [config.shotIds[1], i2vAsset],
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
      plan = (await snapshot()).plan;
      assert.ok(plan);
      assert.equal(Number(plan.options.target_duration_seconds), 6);
      assert.deepEqual(plan.shots.map(item => item.asset_id), [t2vAsset, i2vAsset, config.originalAssetId]);
      assert.deepEqual(plan.shots.map(item => [item.source_start_seconds, item.source_end_seconds]),
        [[0, 2], [0, 2], [0, 2]]);
      report.plan = { revision: plan.revision, options: plan.options, shots: plan.shots };
      await capture('story-keyframe-six-second-plan.png');
      return report.plan;
    });

    await check('preview 与 server confirmation render 两任务解码并匹配方案尺寸', async () => {
      tasksBefore = taskList(await api('GET', '/tasks'));
      await page.getByRole('button', { name: '剪辑方案', exact: true }).click();
      await page.getByTestId('agent-plan-workspace').waitFor();
      await page.getByRole('button', { name: /渲染前 10 秒预览/ }).click();
      const previewEvent = await waitExecutionKind(config.sessionId, 'preview');
      const startPromise = waitTool('start_render');
      await page.getByRole('button', { name: '开始制作（需确认）', exact: true }).click();
      assert.equal((await startPromise).status(), 200);
      const confirmation = await poll(async () => {
        const value = await snapshot();
        return (value.pending_confirmations || []).find(item => item.action === 'start_render') || null;
      }, 30000, 150, '制作确认单');
      const card = page.locator(`[data-testid="execution-confirmation"][data-confirmation-id="${confirmation.confirmation_id}"]`);
      await card.waitFor({ state: 'visible' });
      const decidePromise = page.waitForResponse(response => response.request().method() === 'POST'
        && response.url().includes(`/confirmations/${confirmation.confirmation_id}`));
      await card.getByTestId('confirm-execution').click();
      assert.equal((await decidePromise).status(), 200);
      const renderEvent = await waitExecutionKind(config.sessionId, 'render');
      const previewFiles = resultFiles([previewEvent], 'preview');
      const renderFiles = resultFiles([renderEvent], 'render');
      assert.ok(previewFiles[0]?.path && renderFiles[0]?.path);
      report.media = [
        { kind: 'preview', taskId: previewEvent.payload.task_id, ...decodeMedia(previewFiles[0].path) },
        { kind: 'render', taskId: renderEvent.payload.task_id, ...decodeMedia(renderFiles[0].path) },
      ];
      const expectedWidth = Number(plan.options.width);
      const expectedHeight = Number(plan.options.height);
      for (const item of report.media) {
        assert.equal(item.width, expectedWidth);
        assert.equal(item.height, expectedHeight);
        assert.ok(Math.abs(item.duration - 6) <= 0.2);
      }
      const tasksAfter = taskList(await api('GET', '/tasks'));
      const created = tasksAfter.filter(task => !tasksBefore.some(before => before.task_id === task.task_id));
      assert.equal(created.length, 2);
      report.tasks = { before: tasksBefore, after: tasksAfter, created };
      await capture('story-keyframe-two-decoded-tasks.png');
      return { taskCount: 2, size: [expectedWidth, expectedHeight] };
    });

    await check('刷新恢复关键帧、I2V 引用、媒体历史与源 SHA', async () => {
      await openHomeStory();
      await page.getByTestId('story-tab-shots').click();
      assert.ok(await page.getByTestId(`story-generation-draft-${t2vGeneration}`).count());
      assert.ok(await page.getByTestId(`story-generation-draft-${imageGenerationId}`).count());
      assert.ok(await page.getByTestId(`story-generation-draft-${i2vGeneration}`).count());
      assert.match(await page.getByTestId(`story-generation-media-binding-${imageGenerationId}`).innerText(), new RegExp(imageAsset));
      assert.match(await page.getByTestId(`story-generation-reference-${i2vGeneration}`).innerText(), new RegExp(imageAsset));
      assert.match(await page.getByTestId(`story-generation-keyframe-ref-${config.shotIds[1]}`).innerText(), new RegExp(imageAsset));
      const current = await snapshot();
      assert.equal(current.story_draft.revision, 3);
      assert.ok((current.story_media_assets || []).some(item => item.asset_id === imageAsset
        && item.source_generation_id === imageGenerationId));
      assert.ok((current.manifest.assets || []).some(item => item.asset_id === config.originalAssetId));
      assert.ok(!(current.manifest.assets || []).some(item => item.asset_id === imageAsset));
      const afterSha = sha256(originalPath);
      assert.equal(afterSha, originalSha);
      report.source.sha256After = afterSha;
      await capture('story-keyframe-refreshed-provenance.png');
      return current;
    });

    await check('1340x954 与 683x512 关键帧/I2V 按钮可达', async () => {
      for (const viewport of [{ width: 1340, height: 954 }, { width: 683, height: 512 }]) {
        await page.setViewportSize(viewport);
        await page.getByTestId('story-shot-generation-panel').scrollIntoViewIfNeeded();
        const geometry = await page.getByTestId('story-shot-generation-panel').evaluate(element => {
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
        for (const id of [`story-generation-view-${imageGenerationId}-0`,
          `story-generation-view-${i2vGeneration}-0`,
          `story-generation-prepare-image-${config.shotIds[1]}`,
          `story-generation-prepare-i2v-${config.shotIds[1]}`]) {
          const button = page.getByTestId(id);
          await button.scrollIntoViewIfNeeded();
          await button.click({ trial: true });
        }
        report.layouts.push({ viewport, ...geometry });
        await capture(`story-keyframe-ui-${viewport.width}x${viewport.height}.png`);
      }
      return report.layouts;
    });

    await check('API 反例：wrong shot reference 与关键帧文件变化', async () => {
      const wrongShot = await apiRaw(
        'POST',
        `/agent/sessions/${config.sessionId}/tools/prepare_story_shot_generation`,
        {
          args: {
            base_story_revision: 3,
            shot_id: config.shotIds[0],
            kind: 'i2v',
            reference_asset_ids: [imageAsset],
            options: { duration: 2, aspect: '9:16', resolution: '720p' },
            client_request_id: `story-keyframe-wrong-shot-${Date.now()}`,
          },
        },
      );
      assert.equal(wrongShot.status, 422);
      assert.equal(errorCode(wrongShot.payload), 'E_STORY_GENERATION_REFERENCE_SCOPE');

      const imageHit = providerSubmissions('image')[0];
      const imageRequest = requestLedger('image')
        .find(item => item.client_request_id === report.flows.imageAdopt?.clientRequestId)
        || requestLedger('image')[0];
      const outputValue = imageRequest?.output
        || imageHit?.body?.out || imageHit?.body?.output_path || imageHit?.body?.output;
      imageFile = outputValue
        ? path.isAbsolute(outputValue) ? outputValue : path.resolve(config.outputs, outputValue)
        : imageFiles(config.outputs)
          .sort((left, right) => fs.statSync(right).mtimeMs - fs.statSync(left).mtimeMs)[0];
      assert.ok(imageFile && fs.existsSync(imageFile), '找不到关键帧本地文件');
      imageFile = labMediaPath(imageFile);
      const imageBytes = fs.readFileSync(imageFile);
      assert.ok(imageBytes.length > 1024, '关键帧 PNG 过小');
      assert.equal(imageBytes.subarray(0, 8).toString('hex'), '89504e470d0a1a0a', '关键帧不是 PNG');
      report.source.image = { path: imageFile, sha256: sha256(imageFile), bytes: imageBytes.length };

      const changedDraft = await callTool(config.sessionId, 'prepare_story_shot_generation', {
        base_story_revision: 3,
        shot_id: config.shotIds[1],
        kind: 'i2v',
        reference_asset_ids: [imageAsset],
        options: { duration: 2, aspect: '9:16', resolution: '720p' },
        client_request_id: `story-keyframe-file-change-${Date.now()}`,
      });
      assert.equal(changedDraft.ready, true);
      const before = submissionCounts();
      fs.writeFileSync(imageFile, Buffer.concat([imageBytes, Buffer.from([0])]));
      let changed;
      try {
        changed = await apiRaw(
          'POST',
          `/agent/sessions/${config.sessionId}/tools/confirm_story_shot_generation`,
          {
            args: {
              generation_id: changedDraft.generation_draft.generation_id,
              draft_digest: changedDraft.generation_draft.draft_digest,
              cost_confirmed: true,
              client_request_id: `story-keyframe-file-confirm-${Date.now()}`,
            },
          },
        );
      } finally {
        fs.writeFileSync(imageFile, imageBytes);
      }
      assert.equal(sha256(imageFile), report.source.image.sha256);
      assert.equal(changed.status, 422);
      assert.equal(errorCode(changed.payload), 'E_STORY_GENERATION_REFERENCE_CHANGED');
      assert.deepEqual(submissionCounts(), before);
      return {
        wrongShot: { status: wrongShot.status, code: errorCode(wrongShot.payload) },
        changedImage: { status: changed.status, code: errorCode(changed.payload), restored: true },
      };
    });

    await check('供应商计数、loopback、页面错误与零付费', async () => {
      const images = providerSubmissions('image');
      const videos = providerSubmissions('video');
      assert.equal(images.length, 1, `图片供应商 POST 应为 1，实际 ${images.length}`);
      assert.equal(videos.length, 2, `视频供应商 POST 应为 2，实际 ${videos.length}`);
      assert.ok(images.every(hit => /\/v1\/images\/generations$/i.test(String(hit.path || ''))));
      report.providerRequests = {
        image: images.map(hit => ({ method: hit.method, path: hit.path,
          client_request_id: hit.body?.client_request_id || '' })),
        video: videos.map(hit => ({ method: hit.method, path: hit.path,
          client_request_id: hit.body?.client_request_id || '' })),
      };
      assert.deepEqual(report.externalRequests, []);
      assert.deepEqual(report.failedResponses, []);
      assert.deepEqual(report.pageErrors, []);
      assert.equal(report.paidCalls, 0);
      const nonLoopback = report.requests.filter(item =>
        !['127.0.0.1', 'localhost'].includes(new URL(item.origin).hostname));
      assert.deepEqual(nonLoopback, []);
      const verificationFile = path.join(lab, 'verification.json');
      if (fs.existsSync(verificationFile)) {
        const verification = JSON.parse(fs.readFileSync(verificationFile, 'utf8'));
        assert.equal(verification.paidCalls, 0);
        report.serverVerification = verification;
      }
      assert.equal(sha256(originalPath), originalSha, '原视频 SHA 已变化');
      return { image: 1, video: 2, paidCalls: 0 };
    });

    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    process.exitCode = 1;
    if (page) {
      await page.screenshot({
        path: path.join(lab, 'story-keyframe-ui-failure.png'),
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
      imageProviderPosts: report.providerRequests.image.length,
      videoProviderPosts: report.providerRequests.video.length,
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
