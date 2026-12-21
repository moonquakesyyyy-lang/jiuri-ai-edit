'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { spawn } = require('node:child_process');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const root = path.resolve(__dirname, '..');
const mediaPath = path.resolve(process.env.JIURI_MEDIA_BENCHMARK_MP4
  || path.join(root, 'artifacts/canvas-adoption-20261118-live02/materials/图书工作区验收.mp4'));
const chrome = process.env.JIURI_CHROME || [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
].find(candidate => fs.existsSync(candidate));

if (!fs.existsSync(mediaPath) || !fs.statSync(mediaPath).isFile()) throw new Error(`Video fixture missing: ${mediaPath}`);
if (!chrome) throw new Error('Chrome executable not found. Set JIURI_CHROME.');

const mediaRequests = { range: 0, partial: 0, full: 0, bytes: 0 };
const server = http.createServer((request, response) => {
  const url = new URL(request.url, 'http://127.0.0.1');
  if (url.pathname === '/benchmark') {
    response.writeHead(200, { 'content-type': 'text/html' }).end('<html><body></body></html>');
    return;
  }
  if (server.viteOrigin && url.pathname !== '/fixture.mp4') {
    const target = new URL(request.url, server.viteOrigin);
    http.get(target, upstream => { response.writeHead(upstream.statusCode, upstream.headers); upstream.pipe(response); })
      .on('error', () => response.writeHead(502).end());
    return;
  }
  if (url.pathname === '/fixture.mp4') {
    response.setHeader('access-control-allow-origin', '*');
    response.setHeader('access-control-allow-headers', 'authorization,content-type,range');
    if (request.method === 'OPTIONS') return response.writeHead(204).end();
    response.setHeader('access-control-expose-headers', 'content-range,accept-ranges');
    const size = fs.statSync(mediaPath).size;
    const range = /^bytes=(\d+)-(\d*)$/.exec(request.headers.range || '');
    if (range) {
      const start = Number(range[1]);
      const end = Math.min(range[2] ? Number(range[2]) : size - 1, size - 1);
      if (start >= size || start > end) return response.writeHead(416, { 'content-range': `bytes */${size}` }).end();
      mediaRequests.range += 1;
      mediaRequests.partial += Number(start > 0 || end < size - 1);
      mediaRequests.bytes += end - start + 1;
      response.writeHead(206, { 'content-type': 'video/mp4', 'accept-ranges': 'bytes',
        'content-range': `bytes ${start}-${end}/${size}`, 'content-length': end - start + 1 });
      return fs.createReadStream(mediaPath, { start, end }).pipe(response);
    }
    mediaRequests.full += 1;
    mediaRequests.bytes += size;
    response.writeHead(200, { 'content-type': 'video/mp4', 'accept-ranges': 'bytes', 'content-length': size });
    return fs.createReadStream(mediaPath).pipe(response);
  }
  response.writeHead(404).end();
});

async function main() {
  const vite = spawn(process.execPath, [path.join(root, 'frontend/node_modules/vite/bin/vite.js'),
    '--host', '127.0.0.1', '--port', '0'], { cwd: path.join(root, 'frontend'), stdio: ['ignore', 'pipe', 'pipe'] });
  let viteLog = '';
  vite.stdout.on('data', chunk => { viteLog += chunk.toString(); });
  vite.stderr.on('data', chunk => { viteLog += chunk.toString(); });
  const viteOrigin = await new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error(`Vite startup timed out: ${viteLog}`)), 20000);
    const poll = setInterval(() => {
      const match = /Local:\s+(http:\/\/127\.0\.0\.1:\d+\/)/.exec(viteLog);
      if (match) { clearInterval(poll); clearTimeout(timeout); resolve(match[1]); }
      if (vite.exitCode !== null) { clearInterval(poll); clearTimeout(timeout); reject(new Error(viteLog)); }
    }, 100);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  server.viteOrigin = viteOrigin;
  const browser = await chromium.launch({ executablePath: chrome, headless: true });
  const report = { ok: false, product: 'StoryShotGenerationPanel and ReferencePlayer Vue components',
    sourceSha256: Object.fromEntries(['frontend/src/components/agent/StoryShotGenerationPanel.vue',
      'frontend/src/components/replicate/ReferencePlayer.vue', 'frontend/src/stores/video-generation-store.ts',
      'frontend/src/views/ToolsView.vue'].map(file => [file, createHash('sha256').update(fs.readFileSync(path.join(root, file))).digest('hex')])),
    fixture: { path: mediaPath, bytes: fs.statSync(mediaPath).size,
      sha256: createHash('sha256').update(fs.readFileSync(mediaPath)).digest('hex') }, historyCount: 100, cacheLimit: 4,
    metrics: { rangeRequests: 0, partialRangeRequests: 0, mediaBytes: 0, loadLatencyMs: [], cacheSizes: [],
      revokeCount: 0, playingSurvivedEviction: null } };
  try {
    const page = await browser.newPage();
    await page.addInitScript(origin => { window.__fixtureOrigin = origin; }, `http://127.0.0.1:${server.address().port}`);
    const errors = [];
    const diagnostics = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => { if (message.type() === 'error') diagnostics.push(message.text()); });
    page.on('requestfailed', request => diagnostics.push(`${request.url()}: ${request.failure()?.errorText}`));
    await page.goto(`http://127.0.0.1:${server.address().port}/benchmark`);
    await page.evaluate(async () => {
      await import('/src/styles/variables.css');
      const panel = await import('/src/components/agent/StoryShotGenerationPanel.vue');
      const { createApp, h, reactive, nextTick } = await import('/node_modules/.vite/deps/vue.js');
      const { createPinia } = await import('/node_modules/.vite/deps/pinia.js');
      const { apiClient } = await import('/src/services/api-client.ts');
      window.__JIURI_BOOTSTRAP__ = { apiBaseUrl: window.__fixtureOrigin, sessionToken: 'media-history-local-only',
        desktop: false, frontendMode: 'dev', appVersion: 'benchmark' };
      const { useAgentSessionStore } = await import('/src/stores/agent-session-store.ts');
      const pinia = createPinia();
      const session = useAgentSessionStore(pinia);
      session.sessionId = 'BENCH-SESSION';
      session.callTool = async () => ({ ok: true, result: {} });
      const revoked = [];
      const live = new Set();
      let peak = 0;
      const create = URL.createObjectURL.bind(URL);
      const revoke = URL.revokeObjectURL.bind(URL);
      URL.createObjectURL = blob => { const url = create(blob); live.add(url); peak = Math.max(peak, live.size); return url; };
      URL.revokeObjectURL = url => { revoked.push(url); live.delete(url); revoke(url); };
      const outputs = Array.from({ length: 100 }, (_, index) => ({ index: 0, name: `本地结果 ${index + 1}`,
        media_kind: 'video', available: true, media_url: `${window.__fixtureOrigin}/fixture.mp4?id=${index}`, duration: 3 }));
      const generations = Array.from({ length: 100 }, (_, index) => ({ generation_id: `BENCH-${index + 1}`,
        session_id: 'BENCH-SESSION', story_id: 'BENCH-STORY', story_revision: 4,
        shot_id: `SH${index + 1}`, shot_digest: 'bench-shot', draft_digest: `draft-${index + 1}`,
        kind: 't2v', stage: 'video', artifact_role: 'shot_video', provider: 'local-fixture', model: 'fixture',
        provider_signature: 'local-only', reference_assets: [], options: { duration: 3, aspect: '9:16', resolution: '720p' },
        estimate: { amount: null, currency: null, source: 'unavailable', status: 'unavailable' },
        fee_confirmation: { required: true, reason: 'fixture' }, status: 'succeeded', request_state: 'resolved',
        job_id: `JOB-${index + 1}`, client_request_id: `REQ-${index + 1}`, outputs: [{ ...outputs[index] }],
        updated_at: new Date(1700000000000 + index * 1000).toISOString() }));
      const shots = generations.map((item, index) => ({ shot_id: item.shot_id, episode_id: 'E1', order: index + 1,
        character_ids: [], scene_id: '', duration_seconds: 3, visual_prompt: '', video_prompt: '', dialogue: '',
        voiceover: '', continuity: '', source_asset_ids: [] }));
      const fixtureRoot = document.createElement('section');
      fixtureRoot.dataset.testid = 'actual-media-benchmark';
      document.body.append(fixtureRoot);
      const props = reactive({ sessionId: 'BENCH-SESSION', storyId: 'BENCH-STORY',
        storyRevision: 4, shots, dirty: false, generations });
      const app = createApp({ render: () => h(panel.default, props) }).use(pinia);
      app.mount(fixtureRoot);
      window.__benchmarkUnmount = () => app.unmount();
      window.__benchmarkHistoryCount = generations.length;
      window.__benchmarkRevoked = revoked;
      window.__benchmarkLive = live;
      window.__benchmarkPeak = () => peak;
      window.__benchmarkSameShot = async () => {
        props.shots = [shots[0]];
        props.generations = generations.map(generation => ({ ...generation, shot_id: 'SH1' }));
        await nextTick();
      };
      window.__benchmarkReference = async () => {
        const { default: ReferencePlayer } = await import('/src/components/replicate/ReferencePlayer.vue');
        const { useReplicateStore } = await import('/src/stores/replicate-store.ts');
        const { useAssetStore } = await import('/src/stores/asset-store.ts');
        useAssetStore(pinia).assets = [apiClient.normalizeAsset({ asset_id: 'BENCH-REF', path: 'fixture.mp4',
          duration: 3, width: 320, height: 240, fps: 25, media_url: `${window.__fixtureOrigin}/fixture.mp4?reference=1` })];
        useReplicateStore(pinia).referenceAssetId = 'BENCH-REF';
        const element = document.createElement('div');
        element.dataset.testid = 'reference-benchmark';
        document.body.append(element);
        const referenceApp = createApp(ReferencePlayer).use(pinia);
        referenceApp.mount(element);
        window.__benchmarkReferenceUnmount = () => referenceApp.unmount();
      };
    });
    const panel = page.getByTestId('actual-media-benchmark');
    await panel.waitFor();
    report.metrics.mediaRequestsBeforePreview = mediaRequests.full;
    assert.equal(mediaRequests.full, 0);
    for (let index = 1; index <= 4; index += 1) {
      const started = Date.now();
      await panel.getByTestId(`story-generation-view-BENCH-${index}-0`).click();
      await page.locator(`[data-preview-key="BENCH-${index}:0"]`).waitFor({ timeout: 10000 }).catch(async error => {
        report.metrics.debug = { pageErrors: errors, diagnostics, panelText: (await panel.textContent()).slice(0, 1000) };
        throw error;
      });
      report.metrics.loadLatencyMs.push(Date.now() - started);
      report.metrics.cacheSizes.push(await panel.locator('video').count());
    }
    const firstVideo = panel.locator('[data-preview-key="BENCH-1:0"]');
    await firstVideo.evaluate(async video => { video.muted = true; video.loop = true; await video.play(); });
    await page.waitForFunction(() => document.querySelector('[data-preview-key="BENCH-1:0"]').currentTime > 0.05);
    const playbackStart = await firstVideo.evaluate(video => video.currentTime);
    await panel.getByTestId('story-generation-view-BENCH-5-0').click();
    await page.locator('[data-preview-key="BENCH-5:0"]').waitFor();
    report.metrics.playingSurvivedEviction = await firstVideo.evaluate(video => !video.paused && video.readyState >= 2);
    report.metrics.playbackStartSeconds = playbackStart;
    report.metrics.playbackAfterEvictionSeconds = await firstVideo.evaluate(video => video.currentTime);
    await firstVideo.evaluate(video => video.pause());
    await panel.getByTestId('story-generation-view-BENCH-6-0').click();
    await page.locator('[data-preview-key="BENCH-6:0"]').waitFor();
    report.metrics.pausedPreviewEvicted = await firstVideo.count() === 0;
    await page.evaluate(() => window.__benchmarkSameShot());
    report.metrics.sameShotRenderedRecords = await panel.locator('.generation-card').count();
    assert.equal(report.metrics.sameShotRenderedRecords, 10);
    const pageControl = panel.getByTestId('story-history-pages-SH1');
    const pageStarted = Date.now();
    await pageControl.getByText('下一页').click();
    await panel.getByTestId('story-generation-draft-BENCH-90').waitFor();
    report.metrics.historyPageLatencyMs = Date.now() - pageStarted;
    report.metrics.inputLatencyMs = await panel.getByTestId('story-generation-resolution-SH1').evaluate(async element => {
      const samples = [];
      for (const value of ['720p', '1080p', '720p']) {
        const started = performance.now();
        element.value = value;
        element.dispatchEvent(new Event('input', { bubbles: true }));
        await new Promise(requestAnimationFrame);
        samples.push(performance.now() - started);
      }
      return samples;
    });
    const reportPath = path.resolve(process.env.JIURI_MEDIA_BENCHMARK_REPORT || 'media-history-benchmark.json');
    report.screenshot = reportPath.replace(/\.json$/, '-components.png');
    await page.screenshot({ path: report.screenshot, fullPage: true });
    await page.evaluate(() => window.__benchmarkUnmount());
    report.metrics.mountedPreviewsAfterUnmount = await panel.locator('video').count();
    report.metrics.historyRecords = await page.evaluate(() => window.__benchmarkHistoryCount);
    report.metrics.revokeCount = await page.evaluate(() => window.__benchmarkRevoked.length);
    report.metrics.liveBlobsAfterUnmount = await page.evaluate(() => window.__benchmarkLive.size);
    report.metrics.peakLiveBlobs = await page.evaluate(() => window.__benchmarkPeak());
    const blobRequests = { ...mediaRequests };
    const beforeReference = { ...mediaRequests };
    await page.evaluate(() => window.__benchmarkReference());
    report.metrics.referenceRequestsBeforePlay = mediaRequests.full + mediaRequests.range - beforeReference.full - beforeReference.range;
    await page.getByTestId('reference-benchmark').locator('video').evaluate(async element => {
      element.muted = true;
      await element.play();
    });
    await page.waitForFunction(() => document.querySelector('[data-testid="reference-benchmark"] video').currentTime > 0.05);
    report.metrics.referencePlayback = await page.getByTestId('reference-benchmark').locator('video').evaluate(element => ({
      currentTime: element.currentTime, readyState: element.readyState, paused: element.paused,
    }));
    await page.evaluate(() => window.__benchmarkReferenceUnmount());
    report.metrics.mediaRequests = mediaRequests;
    report.metrics.blobPreviewRequests = blobRequests;
    report.metrics.rangeRequests = mediaRequests.range;
    report.metrics.partialRangeRequests = mediaRequests.partial;
    report.metrics.mediaBytes = mediaRequests.bytes;
    report.metrics.consoleErrors = errors;
    assert.equal(report.metrics.historyRecords, 100);
    assert.ok(report.metrics.cacheSizes.every(size => size <= 4));
    assert.ok(report.metrics.revokeCount >= 3);
    assert.equal(report.metrics.mountedPreviewsAfterUnmount, 0);
    assert.equal(report.metrics.liveBlobsAfterUnmount, 0);
    assert.ok(report.metrics.peakLiveBlobs <= 4);
    assert.equal(report.metrics.playingSurvivedEviction, true);
    assert.equal(report.metrics.pausedPreviewEvicted, true);
    assert.equal(report.metrics.mediaRequests.full, 6);
    assert.ok(report.metrics.mediaRequests.range > 0);
    assert.equal(report.metrics.referenceRequestsBeforePlay, 0);
    assert.equal(errors.length, 0);
    report.ok = true;
  } finally {
    report.metrics.mediaRequests = mediaRequests;
    fs.writeFileSync(path.resolve(process.env.JIURI_MEDIA_BENCHMARK_REPORT || 'media-history-benchmark.json'),
      JSON.stringify(report, null, 2));
    await browser.close();
    await new Promise(resolve => server.close(resolve));
    vite.kill();
  }
  console.log(JSON.stringify(report, null, 2));
}

main().catch(error => { console.error(error); process.exitCode = 1; });
