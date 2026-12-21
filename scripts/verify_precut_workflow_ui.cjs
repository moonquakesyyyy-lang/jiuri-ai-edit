'use strict';

const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { chromium } = require('../desktop/electron/node_modules/playwright');

assert.ok(process.env.JIURI_PRECUT_LAB, '请指定 JIURI_PRECUT_LAB');
const lab = path.resolve(process.env.JIURI_PRECUT_LAB);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
assert.match(config.base, /^http:\/\/127\.0\.0\.1:\d+$/);
const token = config.token;
const sessionId = config.sessionId;
const assetId = config.assetId;
assert.ok(token && sessionId && assetId, '隔离服务缺少鉴权、会话或素材');
const report = {
  ok: false,
  base: config.base,
  startedAt: new Date().toISOString(),
  checks: [],
  screenshots: [],
  layouts: [],
  requests: [],
  errors: [],
  externalRequests: [],
  media: [],
  paidCalls: 0,
};
let browser;
let page;

async function api(endpoint, body, method = body === undefined ? 'GET' : 'POST') {
  const response = await fetch(`${config.base}/api/v1${endpoint}`, {
    method,
    headers: {
      Authorization: `Bearer ${config.token}`,
      'Content-Type': 'application/json',
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const value = await response.json();
  assert.ok(
    response.ok,
    `${endpoint}: HTTP ${response.status} ${value.error?.message || value.detail?.message || ''}`,
  );
  return value;
}

async function poll(action, timeout = 60000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await action();
    if (value) return value;
    await page.waitForTimeout(150);
  }
  throw new Error('等待精剪工作流状态超时');
}

async function check(name, action) {
  try {
    const detail = await action();
    report.checks.push({
      name,
      ok: true,
      ...(detail === undefined ? {} : { detail }),
    });
  } catch (error) {
    report.checks.push({ name, ok: false, error: error.message });
    throw error;
  }
}

function sha256(filename) {
  return crypto.createHash('sha256').update(fs.readFileSync(filename)).digest('hex').toUpperCase();
}

function rawFrame(filename, seconds) {
  const result = spawnSync(
    config.ffmpeg,
    [
      '-v', 'error',
      '-ss', String(seconds),
      '-i', filename,
      '-frames:v', '1',
      '-f', 'rawvideo',
      '-pix_fmt', 'rgb24',
      '-',
    ],
    { encoding: null, timeout: 30000, windowsHide: true, maxBuffer: 16 * 1024 * 1024 },
  );
  assert.equal(result.status, 0, result.stderr?.toString() || 'ffmpeg frame failed');
  return result.stdout;
}

function frameDifference(sourceFile, sourceTime, outputFile, outputTime, height) {
  const sourceFrame = rawFrame(sourceFile, sourceTime);
  const outputFrame = rawFrame(outputFile, outputTime);
  assert.equal(sourceFrame.length, outputFrame.length);
  const width = sourceFrame.length / height / 3;
  const start = width * Math.floor(height * 0.65) * 3;
  let difference = 0;
  for (let index = start; index < outputFrame.length; index += 1) {
    difference += Math.abs(sourceFrame[index] - outputFrame[index]);
  }
  return difference / (outputFrame.length - start);
}

async function run() {
  try {
    const chrome = [
      'C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
      config.browser,
    ].find(value => value && fs.existsSync(value));
    assert.ok(chrome, '找不到系统 Chrome');
    browser = await chromium.launch({ executablePath: chrome, headless: true });
    report.browser = browser.version();
    const context = await browser.newContext({
      viewport: { width: 1340, height: 954 },
      serviceWorkers: 'block',
    });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (
        ['http:', 'https:'].includes(url.protocol)
        && !['127.0.0.1', 'localhost', '::1'].includes(url.hostname)
      ) {
        report.externalRequests.push({ origin: url.origin, pathname: url.pathname });
        return route.abort('blockedbyclient');
      }
      return route.continue();
    });
    page = await context.newPage();
    page.setDefaultTimeout(30000);
    page.on('pageerror', error => report.errors.push(error.message));
    page.on('request', request => {
      const url = new URL(request.url());
      if (url.pathname.startsWith('/api/')) {
        report.requests.push({ method: request.method(), pathname: url.pathname });
      }
    });

    const workspace = () => page.getByTestId('precut-workspace');
    const toolResponse = name => page.waitForResponse(response => (
      response.request().method() === 'POST'
      && response.url().endsWith(`/tools/${name}`)
    ));
    const toolPostCount = name => report.requests.filter(item => (
      item.method === 'POST' && item.pathname.endsWith(`/tools/${name}`)
    )).length;
    const capture = async name => {
      await page.screenshot({ path: path.join(lab, name), fullPage: true });
      report.screenshots.push(name);
    };
    async function openPrecut() {
      await page.goto(config.base, { waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      if (await page.getByTestId('workflow-refine').isVisible()) {
        await page.getByTestId('workflow-refine').click();
        await page.getByTestId('open-precut-workspace').click();
      } else {
        await page.getByTestId('show-precut-workspace').click();
      }
      await workspace().waitFor();
    }
    async function selectSession(nextSessionId) {
      const selected = await api('/agent/selection/agent');
      await api('/agent/selection/agent', {
        session_id: nextSessionId,
        expected_revision: selected.revision,
      }, 'PUT');
      await openPrecut();
    }
    async function successfulTool(name, click) {
      const pending = toolResponse(name);
      await click();
      const response = await pending;
      const body = await response.json();
      assert.equal(response.status(), 200);
      assert.equal(body.ok, true, body.result?.message || body.error?.message || name);
      return body.result;
    }
    async function decide(action, candidateId, expectedRevision) {
      const result = await successfulTool(
        'decide_precut_candidates',
        () => page.getByTestId(`precut-${action}-${candidateId}`).click(),
      );
      assert.equal(result.precut_draft.revision, expectedRevision);
      await page.waitForTimeout(80);
      return result.precut_draft;
    }

    await check('首页精剪入口、seed会话与显式输出目录', async () => {
      await openPrecut();
      const snapshot = await api(`/agent/sessions/${sessionId}`);
      assert.equal(snapshot.session.output_dir, config.outputDir);
      assert.equal(snapshot.workspace_context.output_dir, config.outputDir);
      assert.equal((await api('/agent/selection/agent')).session_id, sessionId);
      await page.getByTestId('precut-asset').selectOption(assetId);
      assert.equal(await page.getByTestId('precut-noise').inputValue(), '-35');
      assert.equal(await page.getByTestId('precut-min-silence').inputValue(), '0.4');
      assert.equal(await page.getByTestId('precut-padding').inputValue(), '0.1');
      const state = {
        sessionOutputDir: snapshot.session.output_dir,
        sourceDuration: config.sourceDuration,
        subtitleRevision: snapshot.subtitle_draft.revision,
      };
      report.seeded = state;
      await capture('precut-ui-entry.png');
      return state;
    });

    await check('负值由UI前置拦截后有效检测出两个候选', async () => {
      const inspectPostsBefore = toolPostCount('inspect_silence_candidates');
      await page.getByTestId('precut-min-silence').fill('-0.1');
      await page.getByTestId('precut-detect').click();
      await page.getByTestId('precut-error').filter({ hasText: '有效检测参数' }).waitFor();
      assert.equal(toolPostCount('inspect_silence_candidates'), inspectPostsBefore);

      await page.getByTestId('precut-noise').fill('-35');
      await page.getByTestId('precut-min-silence').fill('0.4');
      await page.getByTestId('precut-padding').fill('0.1');
      const detected = await successfulTool(
        'inspect_silence_candidates',
        () => page.getByTestId('precut-detect').click(),
      );
      await poll(async () => await page.getByTestId('precut-candidate').count() === 2);
      const document = detected.precut_draft;
      assert.equal(document.revision, 1);
      assert.equal(document.candidates.length, 2);
      assert.deepEqual(
        document.candidates.map(item => [item.start, item.end]),
        [[1.6, 2.4], [4.1, 4.5]],
      );
      report.detected = document;
      await capture('precut-ui-detected.png');
      return {
        revision: document.revision,
        candidates: document.candidates.length,
        invalidInspectPosts: 0,
      };
    });

    await check('采纳、拒绝、撤销、再采纳形成v5决策链', async () => {
      const initial = (await api(`/agent/sessions/${sessionId}`)).precut_draft;
      const [first, second] = initial.candidates;
      await decide('accept', first.candidate_id, 2);
      await decide('reject', second.candidate_id, 3);
      await decide('undo', first.candidate_id, 4);
      const final = await decide('accept', first.candidate_id, 5);
      assert.deepEqual(
        final.candidates.map(item => item.decision),
        ['accept', 'reject'],
      );
      report.decisionVersions = [1, 2, 3, 4, 5];
      report.candidateIds = final.candidates.map(item => item.candidate_id);
      await capture('precut-ui-decisions.png');
      return { revision: final.revision, decisions: final.candidates.map(item => item.decision) };
    });

    await check('映射预览为5.2秒且跨切字幕拆成两段', async () => {
      assert.equal(await page.getByTestId('precut-prepare').isDisabled(), true);
      const mapping = await successfulTool(
        'preview_precut_mapping',
        () => page.getByTestId('precut-preview-mapping').click(),
      );
      assert.equal(mapping.duration_seconds, 5.2);
      assert.equal(mapping.keep_ranges.length, 2);
      assert.equal(mapping.cut_ranges.length, 1);
      assert.deepEqual(mapping.removed_cue_ids, []);
      const reviewCues = mapping.subtitle_review.cues;
      assert.equal(reviewCues.length, 3);
      const fragments = reviewCues.filter(item => item.original_cue_id === 'reading-cross-cut');
      assert.equal(fragments.length, 2);
      assert.ok(fragments.every(item => item.needs_review && item.text === '家长和孩子一起阅读'));
      const whole = reviewCues.find(item => item.original_cue_id === 'reading-whole');
      assert.equal(whole.needs_review, false);
      await poll(async () => await page.locator('[data-testid^="precut-cue-text-"]').count() === 3);
      assert.equal(await page.locator('[data-testid^="precut-cue-check-"]').count(), 2);
      assert.equal(await page.getByTestId('precut-confirm-removed-cues').count(), 0);
      assert.equal(await page.getByTestId('precut-prepare').isDisabled(), true);
      report.mapping = mapping;
      await capture('precut-ui-mapping.png');
      return {
        duration: mapping.duration_seconds,
        keeps: mapping.keep_ranges.length,
        cueCount: reviewCues.length,
        removedConfirm: 0,
      };
    });

    await check('两段字幕分别填写、逐项核对后放开生成按钮', async () => {
      const textFields = page.locator('[data-testid^="precut-cue-text-"]');
      await textFields.nth(0).fill('家长和孩子');
      await textFields.nth(1).fill('一起阅读');
      const checks = page.locator('[data-testid^="precut-cue-check-"]');
      assert.equal(await checks.count(), 2);
      await checks.nth(0).check();
      await checks.nth(1).check();
      await page.waitForFunction(() => (
        document.querySelector('[data-testid="precut-prepare"]')?.disabled === false
      ));
      report.reviewedTexts = [
        await textFields.nth(0).inputValue(),
        await textFields.nth(1).inputValue(),
        await textFields.nth(2).inputValue(),
      ];
      await capture('precut-ui-reviewed.png');
      return report.reviewedTexts;
    });

    await check('生成方案并绑定候选v5与三条映射字幕', async () => {
      const prepared = await successfulTool(
        'prepare_precut_plan',
        () => page.getByTestId('precut-prepare').click(),
      );
      assert.equal(prepared.ready, true);
      const snapshot = await api(`/agent/sessions/${sessionId}`);
      const binding = snapshot.plan.source.precut_binding;
      assert.equal(binding.revision, 5);
      assert.equal(binding.keep_ranges.length, 2);
      assert.equal(binding.subtitle_cues.length, 3);
      assert.equal(binding.subtitle_cues[0].text, '家长和孩子');
      assert.equal(binding.subtitle_cues[1].text, '一起阅读');
      assert.equal(snapshot.plan.mode, 'shots');
      await page.getByTestId('agent-plan-workspace').waitFor({ state: 'visible' });
      await page.getByTestId('precut-plan-provenance').waitFor();
      report.plan = {
        revision: snapshot.plan.revision,
        bindingRevision: binding.revision,
        keeps: binding.keep_ranges.length,
        cues: binding.subtitle_cues.length,
      };
      await capture('precut-ui-plan.png');
      return report.plan;
    });

    await check('显式预览后按服务端confirmation_id确认precut_render任务', async () => {
      const beforePreviewTasks = (await api('/tasks')).tasks;
      assert.equal(beforePreviewTasks.length, 0);
      const planWorkspace = page.getByTestId('agent-plan-workspace');
      const previewButton = planWorkspace.locator('.plan-actions .ghost-btn').nth(1);
      const previewStarted = await successfulTool('render_preview', () => previewButton.click());
      assert.ok(previewStarted.task_id);
      const previewTask = await poll(async () => {
        const tasks = (await api('/tasks')).tasks;
        const current = tasks.find(item => item.task_id === previewStarted.task_id);
        if (current && ['failed', 'cancelled'].includes(current.state)) {
          throw new Error(`精剪预览失败：${current.error?.message || current.state}`);
        }
        return current?.state === 'succeeded' ? current : null;
      }, 180000);
      const previewDetail = await api(`/tasks/${previewTask.task_id}`);
      assert.equal(previewDetail.request.type, 'precut_render');
      assert.match(previewDetail.request.client_request_id, /:preview:10s$/);
      assert.equal((await api('/tasks')).tasks.length, 1);
      await page.locator(
        `[data-testid="execution-result"][data-task-id="${previewTask.task_id}"]`,
      ).waitFor();

      const beforeRenderTasks = (await api('/tasks')).tasks;
      assert.equal(beforeRenderTasks.length, 1);
      const startButton = planWorkspace.locator('.plan-actions .primary-btn');
      const started = await successfulTool('start_render', () => startButton.click());
      assert.equal(started.requires_confirmation, true);
      const confirmationId = started.confirmation.confirmation_id;
      assert.match(confirmationId, /^cfm_/);
      assert.equal((await api('/tasks')).tasks.length, beforeRenderTasks.length);
      const confirmation = page.locator(
        `[data-testid="execution-confirmation"][data-confirmation-id="${confirmationId}"]`,
      );
      await confirmation.waitFor();
      await confirmation.getByTestId('confirm-execution').click();
      const task = await poll(async () => {
        const tasks = (await api('/tasks')).tasks;
        const current = tasks.find(item => (
          !beforeRenderTasks.some(prior => prior.task_id === item.task_id)
        ));
        if (current && ['failed', 'cancelled'].includes(current.state)) {
          throw new Error(`精剪任务失败：${current.error?.message || current.state}`);
        }
        return current?.state === 'succeeded' ? current : null;
      }, 180000);
      const detail = await api(`/tasks/${task.task_id}`);
      assert.equal(detail.request.type, 'precut_render');
      assert.match(detail.request.client_request_id, /:render$/);
      assert.equal((await api('/tasks')).tasks.length, 2);
      await page.locator(`[data-testid="execution-result"][data-task-id="${task.task_id}"]`).waitFor();
      report.confirmationId = confirmationId;
      report.previewTask = previewDetail;
      report.previewTaskKind = 'preview';
      report.task = detail;
      report.taskKind = 'render';
      await capture('precut-ui-result.png');
      return {
        previewTaskId: previewDetail.task_id,
        previewKind: 'preview',
        renderTaskId: detail.task_id,
        renderKind: 'render',
        taskCount: 2,
      };
    });

    await check('预览与成片分别解码、双字幕区间有像素且源素材未变', async () => {
      const runs = [
        { kind: 'preview', detail: report.previewTask },
        { kind: 'render', detail: report.task },
      ];
      const results = [];
      for (const run of runs) {
        assert.equal(run.detail.result.output_files.length, 1);
        const output = path.resolve(run.detail.result.output_files[0]);
        assert.ok(output.startsWith(path.join(config.outputDir, path.sep)));
        const probe = spawnSync(
          config.ffprobe,
          ['-v', 'error', '-show_format', '-show_streams', '-of', 'json', output],
          { encoding: 'utf8', timeout: 30000, windowsHide: true },
        );
        assert.equal(probe.status, 0, probe.stderr);
        const media = JSON.parse(probe.stdout);
        const duration = Number(media.format.duration);
        assert.ok(Math.abs(duration - 5.2) <= 0.15, `${run.kind} duration=${duration}`);
        assert.ok(media.streams.some(stream => stream.codec_type === 'audio'));
        const video = media.streams.find(stream => stream.codec_type === 'video');
        assert.deepEqual([video.width, video.height], [640, 360]);
        const decoded = spawnSync(
          config.ffmpeg,
          ['-hide_banner', '-v', 'error', '-i', output, '-f', 'null', '-'],
          { encoding: 'utf8', timeout: 60000, windowsHide: true },
        );
        assert.equal(decoded.status, 0, decoded.stderr);
        const frameDiffs = [
          frameDifference(config.sourcePath, 1.2, output, 1.2, 360),
          frameDifference(config.sourcePath, 2.6, output, 1.8, 360),
        ];
        assert.ok(frameDiffs.every(value => value > 1), JSON.stringify(frameDiffs));
        assert.equal(run.detail.result.summary.cue_count, 3);
        assert.equal(run.detail.result.summary.keeps.length, 2);
        report.media.push({
          kind: run.kind,
          taskId: run.detail.task_id,
          path: output,
          duration,
          frameDiffs,
          decoded: true,
        });
        results.push({
          kind: run.kind,
          taskId: run.detail.task_id,
          duration,
          audio: true,
          size: [video.width, video.height],
          frameDiffs,
        });
      }
      assert.equal(sha256(config.sourcePath), config.sourceSha256);
      assert.equal(report.media.length, 2);
      report.sourceSha256 = sha256(config.sourcePath);
      return { media: results, sourceSha: report.sourceSha256 };
    });

    await check('刷新恢复v5候选、v5方案绑定与v1字幕', async () => {
      await openPrecut();
      const snapshot = await api(`/agent/sessions/${sessionId}`);
      assert.equal(snapshot.precut_draft.revision, 5);
      assert.deepEqual(
        snapshot.precut_draft.candidates.map(item => item.decision),
        ['accept', 'reject'],
      );
      assert.equal(snapshot.plan.source.precut_binding.revision, 5);
      assert.equal(snapshot.plan.source.precut_binding.subtitle_revision, config.subtitleRevision);
      assert.equal(snapshot.subtitle_draft.revision, config.subtitleRevision);
      assert.deepEqual(snapshot.subtitle_draft.cues, config.subtitleCues);
      await poll(async () => await page.getByTestId('precut-candidate').count() === 2);
      report.refreshed = {
        precutRevision: snapshot.precut_draft.revision,
        planBindingRevision: snapshot.plan.source.precut_binding.revision,
        subtitleRevision: snapshot.subtitle_draft.revision,
      };
      await capture('precut-ui-refreshed.png');
      return report.refreshed;
    });

    await check('切换会话后精剪、方案与字幕隔离并可恢复', async () => {
      const created = await api('/agent/sessions', { workspace: 'agent' });
      const otherSessionId = created.session.session_id;
      await selectSession(otherSessionId);
      const other = await api(`/agent/sessions/${otherSessionId}`);
      assert.equal(other.precut_draft ?? null, null);
      assert.equal(other.plan ?? null, null);
      assert.equal(other.subtitle_draft ?? null, null);
      assert.equal(await page.getByTestId('precut-candidate').count(), 0);
      await selectSession(sessionId);
      const restored = await api(`/agent/sessions/${sessionId}`);
      assert.equal(restored.precut_draft.revision, 5);
      assert.equal(restored.subtitle_draft.revision, config.subtitleRevision);
      await poll(async () => await page.getByTestId('precut-candidate').count() === 2);
      report.otherSessionId = otherSessionId;
      return { otherSessionId, restoredRevision: restored.precut_draft.revision };
    });

    for (const viewport of [{ width: 1340, height: 954 }, { width: 683, height: 512 }]) {
      await check(`${viewport.width}x${viewport.height}精剪布局与操作可达`, async () => {
        await page.setViewportSize(viewport);
        await workspace().scrollIntoViewIfNeeded();
        const geometry = await workspace().evaluate(element => {
          const content = document.querySelector('.content-viewport');
          return {
            width: element.getBoundingClientRect().width,
            clientWidth: element.clientWidth,
            scrollWidth: element.scrollWidth,
            contentClient: content.clientWidth,
            contentScroll: content.scrollWidth,
            documentClient: document.documentElement.clientWidth,
            documentScroll: document.documentElement.scrollWidth,
          };
        });
        assert.ok(geometry.width > 0);
        assert.ok(geometry.scrollWidth <= geometry.clientWidth + 1);
        assert.ok(geometry.contentScroll <= geometry.contentClient + 1);
        assert.ok(geometry.documentScroll <= geometry.documentClient + 1);
        await page.getByTestId('precut-asset').click({ trial: true });
        await page.getByTestId('precut-detect').click({ trial: true });
        await page.getByTestId('precut-preview-mapping').click({ trial: true });
        report.layouts.push({ viewport, ...geometry });
        await capture(`precut-ui-${viewport.width}x${viewport.height}.png`);
        return geometry;
      });
    }

    assert.equal(report.checks.length, 12, `expected 12 checks, got ${report.checks.length}`);
    assert.ok(report.checks.every(item => item.ok));
    assert.deepEqual(report.errors, []);
    assert.deepEqual(report.externalRequests, []);
    const tasks = (await api('/tasks')).tasks;
    assert.equal(tasks.length, 2);
    assert.equal(tasks.filter(item => item.request?.type === 'precut_render').length, 2);
    assert.equal(report.media.length, 2);
    const modelAttempts = JSON.parse(fs.readFileSync(path.join(lab, 'model-load-attempts.json'), 'utf8'));
    assert.deepEqual(modelAttempts, []);
    report.taskCount = tasks.length;
    report.checkCount = report.checks.length;
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    process.exitCode = 1;
    if (page) {
      await page.screenshot({
        path: path.join(lab, 'precut-ui-failure.png'),
        fullPage: true,
      }).catch(() => {});
    }
  } finally {
    if (browser) await browser.close().catch(() => {});
    report.finishedAt = new Date().toISOString();
    const filename = path.join(lab, 'precut-ui-report.json');
    fs.writeFileSync(filename, `${JSON.stringify(report, null, 2)}\n`);
    fs.writeFileSync(config.stopFile, 'ui-finished\n');
    console.log(JSON.stringify({
      ok: report.ok,
      checks: report.checks.length,
      report: filename,
      screenshots: report.screenshots,
      media: report.media,
    }));
    if (report.error) console.error(report.error);
  }
}

run().catch(error => {
  console.error(error.stack || error.message);
  process.exitCode = 1;
});
