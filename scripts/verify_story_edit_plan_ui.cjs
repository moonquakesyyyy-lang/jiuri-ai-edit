'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const root = path.resolve(__dirname, '..');
const lab = path.resolve(process.env.JIURI_VERIFY_LAB || '');
assert.ok(process.env.JIURI_VERIFY_LAB, '请指定 JIURI_VERIFY_LAB');
assert.ok(lab.startsWith(path.join(root, 'artifacts') + path.sep),
  '验收数据目录须位于项目 artifacts 内');
const serverFile = path.join(lab, 'server.json');
assert.ok(fs.existsSync(serverFile), '请先运行 scripts/verify_optimization_server.py');
const config = JSON.parse(fs.readFileSync(serverFile, 'utf8'));
assert.match(config.base, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.ok(config.materials && fs.existsSync(config.materials), 'lab 缺少素材目录');

const token = config.token || 'optimization-local-only';
const report = {
  ok: false,
  startedAt: new Date().toISOString(),
  lab,
  base: config.base,
  paidCalls: 0,
  providerHits: [],
  checks: [],
  requests: [],
  errors: [],
  screenshots: [],
  media: [],
};
let browser;
let page;

function writeReport() {
  const filename = path.join(lab, 'story-edit-plan-report.json');
  fs.writeFileSync(filename, JSON.stringify(report, null, 2) + '\n', 'utf8');
  return filename;
}

async function apiRequest(method, endpoint, body, timeout = 60000) {
  const response = await fetch(`${config.base}/api/v1${endpoint}`, {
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
  const payload = text ? JSON.parse(text) : {};
  if (!response.ok) {
    throw new Error(`${method} ${endpoint}: HTTP ${response.status} ${text.slice(0, 1000)}`);
  }
  return payload;
}

async function callTool(sessionId, tool, args) {
  const result = await apiRequest(
    'POST',
    `/agent/sessions/${sessionId}/tools/${tool}`,
    { args },
  );
  if (!result.ok) {
    throw new Error(`${tool} 失败：${JSON.stringify(result.result || result.error)}`);
  }
  return result.result;
}

async function poll(action, timeout = 60000, interval = 150) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await action();
    if (value) return value;
    await new Promise(resolve => setTimeout(resolve, interval));
  }
  throw new Error('等待真实 HTTP 状态超时');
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

function storyContent(assetId) {
  const shots = [
    { id: 'story-shot-1', start: 0, end: 1, visual: '孩子翻开家庭阅读绘本' },
    { id: 'story-shot-2', start: 1, end: 2, visual: '家人在灯下共同阅读' },
    { id: 'story-shot-3', start: 2, end: 3, visual: '合上绘本并相视微笑' },
  ];
  return {
    schema_version: 1,
    title: '家庭阅读三镜',
    synopsis: '用三个一秒镜头表现家庭阅读。',
    audience: '家庭观众',
    purpose: '短剧编辑计划验收',
    style: '温暖写实',
    script: '第一镜翻开绘本，第二镜共读，第三镜合书微笑。',
    episodes: [{
      episode_id: 'story-episode-1',
      order: 0,
      title: '家庭阅读时刻',
      content: '一家人完成翻开、共读、合书三个动作。',
      synopsis: '三镜家庭阅读。',
    }],
    characters: [{
      character_id: 'story-character-1',
      name: '阅读中的家人',
      appearance: '日常居家服装',
      role: '共同阅读者',
      reference_asset_ids: [assetId],
    }],
    scenes: [{
      scene_id: 'story-scene-1',
      name: '家庭阅读角',
      description: '书架和暖色台灯',
      lighting: '暖光',
      reference_asset_ids: [assetId],
    }],
    shots: shots.map((shot, order) => ({
      shot_id: shot.id,
      episode_id: 'story-episode-1',
      order,
      character_ids: ['story-character-1'],
      scene_id: 'story-scene-1',
      duration_seconds: 1,
      visual_prompt: shot.visual,
      video_prompt: '稳定镜头，保持同一家庭阅读场景',
      dialogue: '',
      voiceover: '',
      continuity: '同一人物、服装、绘本与阅读角',
      source_asset_ids: [assetId],
    })),
  };
}

function ffmpegExecutable() {
  const candidates = [
    process.env.FFMPEG_PATH,
    path.join(root, 'tools', 'ffmpeg', 'ffmpeg.exe'),
  ].filter(Boolean);
  return candidates.find(candidate => candidate === 'ffmpeg' || fs.existsSync(candidate)) || 'ffmpeg';
}

function decodeMedia(pathname) {
  const resolved = path.resolve(pathname);
  assert.ok(resolved.startsWith(lab + path.sep), `媒体不在 lab 内：${resolved}`);
  assert.ok(fs.existsSync(resolved), `媒体不存在：${resolved}`);
  const decoded = spawnSync(
    ffmpegExecutable(),
    ['-hide_banner', '-v', 'error', '-i', resolved, '-f', 'null', '-'],
    { encoding: 'utf8', timeout: 30000, windowsHide: true },
  );
  assert.equal(decoded.status, 0, decoded.stderr || `FFmpeg decode failed: ${resolved}`);
  return {
    path: resolved,
    bytes: fs.statSync(resolved).size,
    decoded: true,
  };
}

async function executionEvents(sessionId) {
  return (await apiRequest(
    'GET',
    `/agent/sessions/${sessionId}/events?after_seq=0`,
  )).events || [];
}

function resultFiles(events, kind) {
  return events
    .filter(event => event.type === 'execution_result'
      && event.payload?.kind === kind
      && event.payload?.state === 'succeeded')
    .flatMap(event => event.payload?.files || []);
}

async function waitExecutionKind(sessionId, kind, timeout = 120000) {
  return poll(async () => {
    const events = await executionEvents(sessionId);
    const event = [...events].reverse().find(item => item.type === 'execution_result'
      && item.payload?.kind === kind);
    return event?.payload?.state === 'succeeded' ? event : null;
  }, timeout);
}

function planShotSignature(plan) {
  return (plan?.shots || []).map(shot => ({
    index: shot.index,
    assetId: shot.asset_id,
    start: Number(shot.source_start_seconds),
    end: Number(shot.source_end_seconds),
    timelineStart: Number(shot.timeline_start_seconds),
    timelineEnd: Number(shot.timeline_end_seconds),
  }));
}

function screenshot(name) {
  report.screenshots.push(name);
  return page.screenshot({ path: path.join(lab, name), fullPage: true });
}

async function run() {
  let sessionId = '';
  let story;
  let planBefore;
  try {
    await check('真实 HTTP 创建并选择三镜故事会话', async () => {
      const created = await apiRequest('POST', '/agent/sessions', {
        workspace: 'agent',
        material_root: config.materials,
      });
      sessionId = created.session.session_id;
      await apiRequest('PUT', '/agent/selection/agent', {
        session_id: sessionId,
        expected_revision: 0,
      });
      const inspected = await callTool(sessionId, 'inspect_materials', {
        root: config.materials,
        max_depth: 1,
        max_files: 20,
      });
      const assets = inspected.assets || [];
      const subject = assets.find(asset => String(asset.name).includes('主体画面'));
      assert.ok(subject?.asset_id, `找不到主体画面素材：${JSON.stringify(assets)}`);
      story = await callTool(sessionId, 'prepare_story_draft', {
        content: storyContent(subject.asset_id),
        base_revision: 0,
        client_request_id: 'story-edit-plan-seed-1',
        source_text: '家庭阅读三镜，每镜一秒。',
      });
      assert.equal(story.story_draft.revision, 1);
      assert.equal(story.story_draft.content.shots.length, 3);
      report.sessionId = sessionId;
      report.subjectAssetId = subject.asset_id;
      report.storyId = story.story_draft.story_id;
      return {
        sessionId,
        subjectAssetId: subject.asset_id,
        assets: assets.map(asset => ({ asset_id: asset.asset_id, name: asset.name })),
      };
    });

    const chrome = [
      process.env.JIURI_BROWSER,
      'C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
      config.browser,
    ].filter(Boolean).find(candidate => fs.existsSync(candidate));
    assert.ok(chrome, '找不到可用浏览器');
    browser = await chromium.launch({ executablePath: chrome, headless: true });
    const context = await browser.newContext({
      viewport: { width: 1340, height: 954 },
      serviceWorkers: 'block',
    });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol)
        && !['127.0.0.1', 'localhost'].includes(url.hostname)) {
        report.errors.push(`浏览器外网请求被拦截：${url.origin}${url.pathname}`);
        return route.abort('blockedbyclient');
      }
      return route.continue();
    });
    page = await context.newPage();
    page.setDefaultTimeout(20000);
    page.on('pageerror', error => report.errors.push(error.message));
    page.on('request', request => {
      const url = new URL(request.url());
      if (url.pathname.startsWith('/api/')) {
        report.requests.push({ method: request.method(), pathname: url.pathname });
      }
    });

    await check('当前 dist 打开已选故事并显示三镜', async () => {
      await page.goto(config.base, { waitUntil: 'domcontentloaded' });
      await page.locator('.sidebar [data-view="agent-chat"]').click();
      await page.getByTestId('agent-message-input').waitFor();
      await page.getByTestId('show-story-draft').click();
      await page.getByTestId('story-draft-workspace').waitFor();
      await page.getByTestId('story-tab-shots').click();
      assert.equal(await page.getByTestId('story-shot').count(), 3);
      assert.match(await page.getByTestId('story-title').inputValue(), /家庭阅读三镜/);
      await screenshot('story-edit-plan-story-loaded.png');
    });

    await check('UI 绑定三镜素材与 0-1/1-2/2-3 区间', async () => {
      const ranges = [
        ['story-shot-1', 0, 1],
        ['story-shot-2', 1, 2],
        ['story-shot-3', 2, 3],
      ];
      for (const [shotId, start, end] of ranges) {
        await page.getByTestId(`story-edit-asset-${shotId}`).selectOption(report.subjectAssetId);
        await page.getByTestId(`story-edit-start-${shotId}`).fill(String(start));
        await page.getByTestId(`story-edit-end-${shotId}`).fill(String(end));
      }
      return ranges;
    });

    await check('UI 转换故事为旧剪辑计划', async () => {
      const replaceExisting = page.getByTestId('story-replace-plan');
      if (await replaceExisting.count()) await replaceExisting.check();
      await page.getByTestId('story-prepare-plan').click();
      const snapshot = await poll(async () => {
        const value = await apiRequest('GET', `/agent/sessions/${sessionId}`);
        return value.plan?.shots?.length === 3 ? value : null;
      });
      planBefore = snapshot.plan;
      const shots = planShotSignature(planBefore);
      assert.deepEqual(shots.map(shot => [shot.start, shot.end]), [[0, 1], [1, 2], [2, 3]]);
      assert.ok(shots.every(shot => shot.assetId === report.subjectAssetId));
      report.planBefore = planBefore;
      await page.getByRole('button', { name: '剪辑方案', exact: true }).click();
      await page.getByTestId('agent-plan-workspace').waitFor();
      await screenshot('story-edit-plan-converted.png');
      return { revision: planBefore.revision, shots };
    });

    await check('旧预览与确认制作生成两条真实媒体', async () => {
      await page.getByRole('button', { name: /渲染前 10 秒预览/ }).click();
      await waitExecutionKind(sessionId, 'preview', 120000);
      await page.getByTestId('execution-result').filter({ hasText: '已完成' }).first().waitFor();

      await page.getByRole('button', { name: '开始制作（需确认）', exact: true }).click();
      const confirmation = page.getByTestId('execution-confirmation').last();
      await confirmation.waitFor();
      await confirmation.getByTestId('confirm-execution').click();
      await waitExecutionKind(sessionId, 'render', 180000);

      const events = await executionEvents(sessionId);
      const previewFiles = resultFiles(events, 'preview');
      const renderFiles = resultFiles(events, 'render');
      assert.ok(previewFiles.length >= 1, '预览没有输出文件');
      assert.ok(renderFiles.length >= 1, '成片没有输出文件');
      report.media = [
        { kind: 'preview', ...decodeMedia(previewFiles[0].path) },
        { kind: 'render', ...decodeMedia(renderFiles[0].path) },
      ];
      return report.media;
    });

    await check('刷新后故事绑定和旧计划恢复', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.locator('.sidebar [data-view="agent-chat"]').click();
      await page.getByTestId('agent-message-input').waitFor();
      await page.getByTestId('show-story-draft').click();
      await page.getByTestId('story-draft-workspace').waitFor();
      await page.getByTestId('story-tab-shots').click();
      for (const shotId of ['story-shot-1', 'story-shot-2', 'story-shot-3']) {
        assert.equal(
          await page.getByTestId(`story-edit-asset-${shotId}`).inputValue(),
          report.subjectAssetId,
        );
      }
      assert.equal(await page.getByTestId('story-edit-start-story-shot-2').inputValue(), '1');
      assert.equal(await page.getByTestId('story-edit-end-story-shot-2').inputValue(), '2');
      await page.getByRole('button', { name: '剪辑方案', exact: true }).click();
      const snapshot = await apiRequest('GET', `/agent/sessions/${sessionId}`);
      assert.equal(snapshot.plan.revision, planBefore.revision);
      assert.deepEqual(planShotSignature(snapshot.plan), planShotSignature(planBefore));
      await screenshot('story-edit-plan-recovered.png');
    });

    await check('故事更新新版本后旧计划仍保留原绑定', async () => {
      const updatedContent = JSON.parse(JSON.stringify(story.story_draft.content));
      updatedContent.title = '家庭阅读三镜（新稿）';
      updatedContent.shots[0].visual_prompt = '新稿：孩子打开窗边绘本';
      const updated = await callTool(sessionId, 'update_story_draft', {
        content: updatedContent,
        base_revision: 1,
        client_request_id: 'story-edit-plan-update-2',
        source_text: '新稿只修改故事文本，不改已生成剪辑计划。',
      });
      assert.equal(updated.story_draft.revision, 2);
      const snapshot = await poll(async () => {
        const value = await apiRequest('GET', `/agent/sessions/${sessionId}`);
        return value.story_draft?.revision === 2 ? value : null;
      });
      assert.equal(snapshot.plan.revision, planBefore.revision);
      assert.deepEqual(planShotSignature(snapshot.plan), planShotSignature(planBefore));
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.locator('.sidebar [data-view="agent-chat"]').click();
      await page.getByTestId('agent-message-input').waitFor();
      const provenance = page.getByTestId('story-plan-provenance');
      await provenance.waitFor();
      const provenanceText = await provenance.innerText();
      assert.match(provenanceText, /来自故事 v1/, '计划未显示原故事版本绑定');
      assert.match(provenanceText, /当前故事已有新修订/, '计划未提示故事新修订');
      report.planProvenance = provenanceText;
      report.storyRevisionAfter = snapshot.story_draft.revision;
      report.planAfterStoryUpdate = snapshot.plan;
      await screenshot('story-edit-plan-stale-binding.png');
    });

    assert.deepEqual(report.errors, []);
    assert.equal(report.media.length, 2);
    assert.ok(report.media.every(item => item.decoded));
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    process.exitCode = 1;
    if (page) {
      await page.screenshot({
        path: path.join(lab, 'story-edit-plan-failure.png'),
        fullPage: true,
      }).catch(() => {});
    }
  } finally {
    if (browser) await browser.close().catch(() => {});
    const providerFile = path.join(lab, 'provider-hits.json');
    if (fs.existsSync(providerFile)) {
      try {
        report.providerHits = JSON.parse(fs.readFileSync(providerFile, 'utf8'));
      } catch {
        report.providerHits = [];
      }
    }
    report.finishedAt = new Date().toISOString();
    if (report.ok) {
      report.payloads = writeEvidence();
    }
    const filename = writeReport();
    console.log(JSON.stringify({
      ok: report.ok,
      checks: report.checks.length,
      media: report.media.length,
      report: filename,
    }));
    if (process.env.JIURI_STORY_EDIT_STOP === '1') {
      fs.writeFileSync(path.join(lab, 'stop'), 'story edit plan verification complete\n', 'utf8');
    }
  }
}

function writeEvidence() {
  const evidence = {
    storyId: report.storyId,
    sessionId: report.sessionId,
    subjectAssetId: report.subjectAssetId,
    planBefore: report.planBefore,
    media: report.media,
    storyRevisionAfter: report.storyRevisionAfter,
    planAfterStoryUpdate: report.planAfterStoryUpdate,
  };
  const filename = path.join(lab, 'story-edit-plan-evidence.json');
  fs.writeFileSync(filename, JSON.stringify(evidence, null, 2) + '\n', 'utf8');
  return filename;
}

run().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
