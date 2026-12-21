'use strict';
const {_electron} = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const lab = process.env.JIURI_VERIFY_LAB;
const executablePath = process.env.JIURI_APP_EXE;
const provider = JSON.parse(fs.readFileSync(process.env.JIURI_VERIFY_PROVIDER, 'utf8'));
const localChatModel = process.env.JIURI_VERIFY_CHAT_MODEL;
const followupTimeout = process.env.JIURI_VERIFY_FOLLOWUP_TIMEOUT === '1';
if (localChatModel) assert.match(provider.base, /^http:\/\/127\.0\.0\.1:\d+$/);
const batch = process.env.JIURI_VERIFY_AGENT_BATCH === '1';
const mappedBatch = process.env.JIURI_VERIFY_MAPPED_BATCH === '1';
const expectedRevision = mappedBatch ? 4 : 3;
assert.ok(lab && executablePath && !fs.existsSync(lab));
fs.mkdirSync(lab, {recursive: true});
const report = {ok: false, batch, mappedBatch, previewPrefix: process.env.JIURI_VERIFY_PREVIEW_PREFIX === '1',
  paidCalls: 0, errors: [], turns: [], responsiveness: [], screenshots: []};
let app, page;
async function poll(check, timeout = localChatModel ? 600000 : 120000) {
  const until = Date.now() + timeout;
  while (Date.now() < until) {
    const result = await check();
    if (result) return result;
    await page.waitForTimeout(100);
  }
  throw Error('Timed out waiting for journey state');
}
(async () => {
  try {
    const env = {...process.env, JIURI_UPDATE_DISABLE: '1', JIURI_SHELL_HEADLESS: '1'};
    delete env.ELECTRON_RUN_AS_NODE;
    delete env.JIURI_NO_LEGACY;
    app = await _electron.launch({executablePath, cwd: path.dirname(executablePath),
      args: ['--data-dir=' + path.join(lab, 'data')], env, timeout: 90000});
    page = await app.firstWindow({timeout: 90000});
    await page.setViewportSize({width: 1440, height: 1000});
    page.on('pageerror', error => report.errors.push(error.message));
    await page.getByTestId('agent-message-input').waitFor();
    const api = (route, body, method) => page.evaluate(async ({route, body, method}) => {
      const boot = window.__JIURI_BOOTSTRAP__;
      const response = await fetch(boot.apiBaseUrl + '/api/v1' + route, {
        method: method || (body === undefined ? 'GET' : 'POST'),
        headers: {Authorization: 'Bearer ' + boot.sessionToken, 'Content-Type': 'application/json'},
        body: body === undefined ? undefined : JSON.stringify(body)});
      if (!response.ok) throw Error(route + ': ' + response.status + ' ' + await response.text());
      return response.json();
    }, {route, body, method});
    await poll(() => page.evaluate(async () => (await window.jiuriDesktop.legacyInfo()).ready));
    report.legacy = await api('/legacy/status');
    assert.equal(report.legacy.ready, true);
    await api('/settings', {output_dir: path.join(lab, 'outputs')}, 'PUT');
    await page.locator('[data-view="settings"]').click();
    await page.getByTestId('hub-uses').waitFor();
    await page.getByTestId('hub-add-provider').click();
    const id = await page.getByTestId('hub-field-id').inputValue();
    await page.getByTestId('hub-field-name').fill('本机多轮验收');
    await page.getByTestId('hub-field-protocol').selectOption('openai');
    await page.getByTestId('hub-field-base').fill(provider.base + '/v1');
    await page.getByTestId('hub-field-key').fill('local-package-verification');
    await page.getByTestId('hub-nav-uses').click();
    await page.getByTestId('hub-use-chat').getByTestId('hub-use-provider').selectOption(id);
    await page.getByTestId('hub-use-chat').getByTestId('hub-use-model').fill(localChatModel || 'package-local-chat');
    const saved = page.waitForResponse(r => r.url().endsWith('/api/v1/settings/models') && r.request().method() === 'PUT');
    await page.getByTestId('hub-save').click();
    assert.equal((await saved).status(), 200);
    await page.getByTestId('hub-message').filter({hasText: '已保存，并已写入剪辑引擎'}).waitFor();
    await page.locator('[data-view="agent-chat"]').click();
    await poll(async () => (await api('/agent/selection/agent')).session_id);
    const sid = (await api('/agent/selection/agent')).session_id;
    report.sessionId = sid;
    const prefix = '/agent/sessions/' + sid;
    let materialRoot = path.resolve(__dirname, '../docs/evidence/optimization-20261110/frozen-flow/materials');
    if (batch) {
      materialRoot = path.join(lab, 'materials');
      fs.mkdirSync(materialRoot);
      fs.copyFileSync(path.resolve(__dirname, '../docs/evidence/optimization-20261110/frozen-flow/materials/主体画面.mp4'), path.join(materialRoot, '主体画面.mp4'));
      fs.copyFileSync(path.resolve(__dirname, '../docs/evidence/optimization-20261110/frozen-flow/second.mp4'), path.join(materialRoot, '第二画面.mp4'));
    }
    await page.getByPlaceholder('素材目录（真实路径）').fill(materialRoot);
    await page.getByRole('button', {name: '读取素材', exact: true}).click();
    await poll(async () => (await api(prefix)).manifest?.assets?.length === 2);
    if (process.env.JIURI_VERIFY_HISTORY_WINDOW === '1') {
      const seeded = require('node:child_process').spawnSync(process.env.JIURI_PYTHON || 'python',
        [path.join(__dirname, 'seed_agent_history.py'), lab, sid], {encoding: 'utf8', windowsHide: true});
      assert.equal(seeded.status, 0, seeded.stderr);
      await page.reload();
      await page.getByTestId('agent-message-input').waitFor();
      const history = (await api(prefix + '/messages')).messages;
      assert.ok(history.some(m => m.text === '历史消息0519'));
      assert.ok(!history.some(m => m.text === '历史消息0000'));
      report.historyWindow = JSON.parse(seeded.stdout);
    }
    await page.evaluate(() => {
      window.__journeyLongTasks = [];
      window.__journeyFrames = [];
      const observer = new PerformanceObserver(list => window.__journeyLongTasks.push(
        ...list.getEntries().map(e => ({start: e.startTime, duration: e.duration}))));
      observer.observe({type: 'longtask', buffered: false});
      let previous;
      const frame = now => { if (previous) window.__journeyFrames.push(now - previous); previous = now; requestAnimationFrame(frame); };
      requestAnimationFrame(frame);
    });
    const probe = async stage => {
      const start = performance.now();
      const input = page.getByTestId('agent-message-input');
      await input.fill('继续编辑时的输入响应测量');
      assert.equal(await input.inputValue(), '继续编辑时的输入响应测量');
      const filled = performance.now();
      await page.getByTestId('show-agent-plan').click();
      const measurement = {stage, at: new Date().toISOString(), inputMs: filled-start, inputAndPanelMs: performance.now()-start};
      report.responsiveness.push(measurement);
      await input.fill('');
      return measurement;
    };
    const send = async (text, expectedTool) => {
      const before = (await api(prefix + '/events')).latest_seq;
      await page.getByTestId('agent-message-input').fill(text);
      const start = performance.now();
      const received = page.waitForResponse(r => r.url().endsWith('/messages') && r.request().method() === 'POST');
      await page.getByRole('button', {name: '发送', exact: true}).click();
      const response = await received;
      assert.equal(response.status(), 200);
      const run = await response.json();
      const turn = {text, runId: run.run_id, acceptedMs: performance.now()-start};
      report.turns.push(turn);
      await probe('model-wait-' + report.turns.length);
      let first = true;
      const events = await poll(async () => {
        const list = (await api(prefix + '/events?after_seq=' + before)).events.filter(e => e.run_id === run.run_id);
        if (first && list.length) { turn.firstObservedEventMs = performance.now()-start; first = false; }
        return list.some(e => ['run_finished', 'run_failed'].includes(e.type)) && list;
      });
      turn.completedMs = performance.now()-start;
      turn.events = events;
      if (expectedTool) assert.ok(events.some(e => e.type === 'agent_runtime' && e.payload.framework === 'smolagents'));
      assert.ok(!events.some(e => e.type === 'run_failed'), JSON.stringify(events));
      assert.ok(!events.some(e => e.type === 'tool_result' && !e.payload.ok &&
        e.payload.tool !== 'research_web' && !(followupTimeout && report.turns.length === 1 && e.payload.tool === 'agent_step')), JSON.stringify(events));
      const result = events.find(e => e.type === 'tool_result' && e.payload.tool === expectedTool);
      if (expectedTool) assert.ok(result?.payload.ok, JSON.stringify(events));
      if (process.env.JIURI_VERIFY_JSON_FORMAT === '1') {
        const fallback = process.env.JIURI_VERIFY_JSON_UNSUPPORTED === '1';
        const decisions = events.filter(e => e.type === 'tool_result' && e.payload.ok &&
          ['parse_intent', 'agent_step'].includes(e.payload.tool));
        assert.ok(decisions.length);
        for (const decision of decisions) {
          const response = decision.payload.result.response;
          assert.equal(response.response_format, fallback ? 'prompt_json' : (process.env.JIURI_VERIFY_JSON_SCHEMA === '1' ? 'json_schema' : 'json_object'));
          assert.equal(response.format_fallback, fallback);
        }
        report.structuredOutput = {mode: fallback ? 'prompt_json' : (process.env.JIURI_VERIFY_JSON_SCHEMA === '1' ? 'json_schema' : 'json_object'), fallback,
          verifiedDecisions: (report.structuredOutput?.verifiedDecisions || 0) + decisions.length};
      }
      return expectedTool ? result.payload.result : events;
    };
    if (followupTimeout) {
      await send('先调研图书短视频拍摄建议，再检测素材画质，生成2秒逐镜方案，并标出调研来源', 'research_web');
      const failed = report.turns[0].events.find(e => e.type === 'tool_result' && e.payload.tool === 'agent_step' && !e.payload.ok);
      assert.match(failed?.payload.error.message || '', /响应超时（90 秒）/);
      assert.equal((await api('/tasks')).tasks.length, 0);
      assert.ok(!(await api(prefix)).plan);
      const sourcesBefore = await page.locator('.research-sources a').count();
      assert.ok(sourcesBefore > 0);
      await page.reload();
      await poll(async () => await page.locator('.research-sources a').count() === sourcesBefore);
      await send('沿用刚才的调研结果，检测素材画质后生成2秒逐镜方案，并标出调研来源', 'propose_plan');
      assert.ok(!report.turns[1].events.some(e => e.type === 'tool_started' && e.payload.tool === 'research_web'));
      report.followupTimeoutRecovery = {timeoutSeconds: 90, sourcesRecovered: sourcesBefore, repeatedSearch: false, tasksBeforeConfirmation: 0};
    } else {
      if (!batch && process.env.JIURI_VERIFY_JSON_SCHEMA === '1') {
        await send('先调研图书短视频拍摄建议，再检测素材画质', 'research_web');
        await send('沿用已有搜索来源和检测数据，生成2秒逐镜方案，并标出来源', 'propose_plan');
      } else {
        await send(batch ? '用当前素材批量混剪出2条4秒策略方案' : '先调研图书短视频拍摄建议，再检测素材画质，生成2秒逐镜方案，并标出调研来源', 'propose_plan');
      }
    }
    report.initial = await api(prefix);
    assert.equal(report.initial.plan.generated_by, 'model');
    if (!batch) assert.match(report.initial.plan.shots[0].asset_name, /主体画面/);
    else { assert.equal(report.initial.plan.mode, 'strategy'); assert.equal(report.initial.plan.options.output_count, 2); }
    report.sources = await page.locator('.research-sources a').evaluateAll(links => links.map(a => ({title: a.textContent, url: a.href})));
    if (!batch) assert.ok(report.sources.length > 0);
    if (process.env.JIURI_VERIFY_ACTION_AUTH === '1') {
      report.actionAuthorization = [];
      for (const label of ['甲', '乙', '丙']) {
        const prior = await api(prefix);
        const events = await send('沿用调研资料聊聊图书节奏' + label, null);
        assert.ok(!events.some(e => e.type === 'tool_started' &&
          ['start_render', 'render_preview', 'cancel_execution'].includes(e.payload.tool)));
        assert.equal((await api('/tasks')).tasks.length, 0);
        const after = await api(prefix);
        assert.deepEqual(after.plan, prior.plan);
        assert.deepEqual(after.pending_confirmations, []);
        assert.ok(events.some(e => e.type === 'message_delta' && e.payload.text.includes('本轮明确提出')));
        report.actionAuthorization.push({label, tasks: 0, planPreserved: true});
      }
      await page.reload();
      await page.getByTestId('agent-message-input').waitFor();
      assert.deepEqual((await api(prefix)).plan, report.initial.plan);
    }
    await send(batch ? '开启乱序和微变焦，仍然输出2条' : '第一镜起点改成0.5秒，终点改成2.5秒', batch ? 'apply_plan_patch' : 'edit_shots');
    if (process.env.JIURI_VERIFY_DURATION_SCOPE === '1') {
      const retimed = await api(prefix);
      assert.equal(retimed.plan.options.target_duration_seconds, 2);
      const messages = retimed.messages || (await api(prefix + '/messages')).messages;
      const reply = messages.filter(item => item.role === 'assistant').at(-1).text;
      assert.ok(!reply.includes('目标时长'), reply);
      report.retimeReply = reply;
    }
    await send(batch ? '输出宽改成320，高改成256' : '输出宽改成320，高改成256，保留原调研来源', 'apply_plan_patch');
    if (mappedBatch) await send('第一镜起点改成0.5秒，终点改成2.5秒', 'edit_shots');
    report.modified = await api(prefix);
    assert.equal(report.modified.plan.revision, expectedRevision);
    if (mappedBatch) {
      assert.equal(report.modified.plan.shots[0].source_start_seconds, .5);
      assert.equal(report.modified.plan.shots[0].source_end_seconds, 2.5);
    }
    if (!batch) {
      assert.equal(report.modified.plan.shots[0].source_start_seconds, .5);
      assert.equal(report.modified.plan.shots[0].source_end_seconds, 2.5);
    } else {
      assert.equal(report.modified.plan.options.shuffle_shots, true);
      assert.equal(report.modified.plan.options.micro_zoom, true);
      assert.equal(report.modified.plan.options.target_duration_seconds, 4);
    }
    assert.equal(report.modified.plan.options.width, 320);
    assert.equal(report.modified.plan.options.height, 256);
    const preview = await send('请预览前2秒', 'render_preview');
    if (preview.requires_confirmation) {
      await page.getByRole('button', {name: '确认执行', exact: true}).click();
    }
    await probe('preview-task');
    await poll(async () => (await api('/tasks')).tasks.some(t => t.state === 'succeeded'));
    await page.getByTestId('execution-result').first().waitFor();
    const taskCount = (await api('/tasks')).tasks.length;
    const render = await send('开始制作当前方案', 'start_render');
    assert.equal(render.requires_confirmation, true);
    assert.equal((await api('/tasks')).tasks.length, taskCount);
    await page.getByRole('button', {name: '确认执行', exact: true}).click();
    await probe('render-task');
    report.tasks = await poll(async () => {
      const tasks = (await api('/tasks')).tasks;
      assert.ok(!tasks.some(t => t.state === 'failed'), JSON.stringify(tasks));
      return tasks.length === 2 && tasks.every(t => t.state === 'succeeded') && tasks;
    });
    if (batch) {
      assert.ok(report.tasks.every(task => task.type === 'mix'));
      const previewTask = report.tasks.find(t => t.client_request_id.includes(':preview:'));
      const renderTask = report.tasks.find(t => t.client_request_id.endsWith(':render'));
      assert.equal(previewTask.request.options.output_count, 1);
      assert.equal(previewTask.request.options.target_duration_seconds, 2);
      assert.equal(renderTask.request.options.output_count, 2);
      assert.equal(renderTask.result.output_files.length, 2);
      assert.equal(renderTask.request.options.target_duration_seconds, 4);
      assert.equal((await api(prefix)).plan.revision, expectedRevision);
    }
    await poll(async () => await page.getByTestId('execution-result').count() === 2);
    report.events = (await api(prefix + '/events')).events;
    report.performance = await page.evaluate(() => ({longTasks: window.__journeyLongTasks,
      frames: window.__journeyFrames, timeOrigin: performance.timeOrigin}));
    await page.getByTestId('execution-result').last().getByTestId('result-preview').first().click();
    await page.waitForFunction(() => [...document.querySelectorAll('video')].some(v => v.videoWidth > 0 && v.readyState >= 2));
    report.playback = await page.locator('[role="dialog"] video').evaluate(v => ({width:v.videoWidth, height:v.videoHeight, duration:v.duration}));
    assert.equal(report.playback.width, 320);
    assert.equal(report.playback.height, 256);
    await page.screenshot({path: path.join(lab, 'journey-playback.png')});
    report.screenshots.push('journey-playback.png');
    await page.keyboard.press('Escape');
    await page.reload();
    await poll(async () => await page.getByTestId('execution-result').count() === 2);
    assert.equal(await page.locator('.research-sources a').count(), report.sources.length);
    report.recovered = await api(prefix);
    assert.equal(report.recovered.plan.revision, expectedRevision);
    if (!batch) assert.equal(report.recovered.plan.shots[0].source_start_seconds, .5);
    else {
      assert.equal(report.recovered.plan.options.output_count, 2);
      assert.equal(report.recovered.plan.options.target_duration_seconds, 4);
      assert.equal(await page.getByTestId('execution-result').last().getByTestId('result-preview').count(), 2);
    }
    await page.screenshot({path: path.join(lab, 'journey-recovered.png')});
    report.screenshots.push('journey-recovered.png');
    if (batch) {
      await app.close();
      app = await _electron.launch({executablePath, cwd: path.dirname(executablePath),
        args: ['--data-dir=' + path.join(lab, 'data')], env, timeout: 90000});
      page = await app.firstWindow({timeout: 90000});
      await page.setViewportSize({width: 1440, height: 1000});
      page.on('pageerror', error => report.errors.push(error.message));
      await poll(async () => await page.getByTestId('execution-result').count() === 2);
      report.restarted = await api(prefix);
      assert.deepEqual(report.restarted.plan, report.recovered.plan);
      const restartedTasks = (await api('/tasks')).tasks;
      assert.deepEqual(restartedTasks.map(t => t.task_id).sort(), report.tasks.map(t => t.task_id).sort());
      assert.ok(restartedTasks.every(t => t.state === 'succeeded'));
      assert.equal(await page.getByTestId('execution-result').last().getByTestId('result-preview').count(), 2);
      await page.getByTestId('execution-result').last().getByTestId('result-preview').last().click();
      await page.waitForFunction(() => [...document.querySelectorAll('video')].some(v => v.videoWidth > 0 && v.readyState >= 2));
      report.restartedPlayback = await page.locator('[role="dialog"] video').evaluate(v =>
        ({width: v.videoWidth, height: v.videoHeight, duration: v.duration}));
      assert.equal(report.restartedPlayback.width, 320);
      assert.equal(report.restartedPlayback.height, 256);
      assert.ok(Math.abs(report.restartedPlayback.duration - 4) < .15);
      await page.screenshot({path: path.join(lab, 'journey-restarted.png')});
      report.screenshots.push('journey-restarted.png');
    }
    if (process.env.JIURI_VERIFY_AGENT_PANELS === '1') {
      await page.keyboard.press('Escape');
      await poll(() => page.evaluate(async () => (await window.jiuriDesktop.legacyInfo()).ready));
      const task = report.tasks.find(t => t.client_request_id.endsWith(':render'));
      const hash = file => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
      const before = task.result.output_files.map(hash);
      const draft = await send('统一成片响度，采用原声保留预设', 'prepare_audio_post');
      assert.equal(draft.audio_draft.task_id, task.task_id);
      assert.equal(draft.audio_draft.preset, 'original');
      await page.getByTestId('open-audio-draft').last().click();
      const panel = page.getByTestId('audio-post-panel');
      await panel.getByTestId('audio-task-hint').filter({hasText: task.task_id}).waitFor();
      let calls = 0;
      page.on('request', req => { if (req.url().endsWith('/remix/audio/process')) calls++; });
      assert.equal(calls, 0);
      const processing = page.waitForResponse(r => r.url().endsWith('/remix/audio/process'));
      await panel.getByRole('button', {name: /^开始处理/}).click();
      const response = await processing;
      assert.equal(response.status(), 200);
      const body = await response.json();
      assert.equal(body.done, 2, JSON.stringify(body));
      assert.equal(calls, 1);
      assert.deepEqual(task.result.output_files.map(hash), before);
      assert.ok(body.processed.every(item => item.output !== item.input && fs.existsSync(item.output)));
      await panel.getByText('完成 2 / 2').waitFor();
      report.audio = {request: response.request().postDataJSON(), response: body, sourcePreserved: true};
      await page.screenshot({path: path.join(lab, 'audio-post.png')});
      const legacy = await api('/agent/tasks', {request: {project_id: 'local-panels', requirement: '本地工程复核'},
        authorization: {project_id: 'local-panels', capabilities: ['read', 'write', 'render'],
          cap_cny: 0, material_roots: [materialRoot], output_roots: [path.join(lab, 'outputs')]}});
      const hypit = await send('打开 Hypit 工程 ' + legacy.task_id, 'prepare_hypit_project');
      assert.equal(hypit.hypit_draft.task_id, legacy.task_id);
      assert.equal(hypit.enabled, false);
      await page.getByTestId('open-hypit-draft').last().click();
      await page.getByTestId('hypit-bound-task').filter({hasText: legacy.task_id}).waitFor();
      await page.getByText(/执行未开启/).waitFor();
      assert.ok(await page.locator('.hypit-view .step-btn').evaluateAll(buttons => buttons.length === 5 && buttons.every(b => b.disabled)));
      report.hypit = {draft: hypit, taskId: legacy.task_id, blockedSteps: 5};
      await page.screenshot({path: path.join(lab, 'hypit-task-gate.png')});
      if (process.env.JIURI_VERIFY_HYPIT_EXECUTION === '1') {
        const ini = fs.readFileSync(path.join(lab, 'data/legacy/engine-config.ini'), 'utf8');
        const project = ini.match(/^project\s*=\s*(.+)$/m)[1].trim();
        assert.ok(path.relative(path.join(lab, 'data/legacy'), project).startsWith('hypit-local'));
        const authorized = await api('/agent/tasks', {request: {project_id: 'local-default', requirement: '本地模板验收'},
          authorization: {project_id: 'local-default', capabilities: ['read', 'write', 'render', 'hypit.execute'],
            cap_cny: 0, material_roots: [project], output_roots: [project]}});
        const ready = await send('打开 Hypit 工程 ' + authorized.task_id, 'prepare_hypit_project');
        assert.equal(ready.enabled, true, JSON.stringify(ready));
        await page.getByTestId('open-hypit-draft').last().click();
        await page.getByTestId('hypit-bound-task').filter({hasText: authorized.task_id}).waitFor();
        const expert = page.locator('.hypit-view');
        await expert.locator('select').selectOption('video');
        const step = async (route, button) => {
          const wait = page.waitForResponse(r => r.url().endsWith('/hypit/' + route) && r.request().method() === 'POST', {timeout: 300000});
          await button.click();
          const response = await wait;
          const body = await response.json();
          assert.equal(response.status(), 200, JSON.stringify(body));
          assert.equal(response.request().postDataJSON().task_id, authorized.task_id);
          return {request: response.request().postDataJSON(), body};
        };
        const buttons = expert.locator('.step-btn');
        const validated = await step('drafts/validate', expert.getByRole('button', {name: /校验草稿/}));
        assert.ok(validated.body.result.draft_ref);
        const preflight = await step('execution/preflight', buttons.nth(0));
        assert.equal(preflight.body.ok, true, JSON.stringify(preflight.body));
        assert.equal(preflight.request.draft_ref, validated.body.result.draft_ref);
        const approved = await step('execution/approve', buttons.nth(1));
        assert.equal(approved.body.ok, true, JSON.stringify(approved.body));
        assert.equal(approved.request.preflight_ref, preflight.body.result.preflight_ref);
        const submitted = await step('execution/submit', buttons.nth(2));
        assert.equal(submitted.body.ok, true, JSON.stringify(submitted.body));
        assert.equal(submitted.request.approval_ref, approved.body.result.approval_ref);
        const observed = await step('execution/observe', buttons.nth(3));
        assert.equal(observed.request.operation_ref, submitted.body.result.operation_ref);
        const synced = await poll(async () => {
          const current = await step('execution/sync-local', buttons.nth(4));
          const state = current.body.result.state;
          assert.ok(!['failed', 'cancelled'].includes(state), JSON.stringify(current.body));
          if (current.body.ok && state === 'succeeded') return current;
          await page.waitForTimeout(1000);
        }, 150000);
        assert.equal(synced.request.operation_ref, submitted.body.result.operation_ref);
        await expert.getByRole('button', {name: '刷新产物'}).click();
        await expert.getByRole('button', {name: '预览', exact: true}).last().click();
        await expert.locator('video').waitFor();
        await page.waitForFunction(() => document.querySelector('.hypit-view video')?.readyState >= 2);
        report.hypit.execution = {taskId: authorized.task_id, validated, preflight, approved, submitted, observed, synced,
          playback: await expert.locator('video').evaluate(v => ({width: v.videoWidth, height: v.videoHeight, duration: v.duration}))};
        await page.screenshot({path: path.join(lab, 'hypit-expert-playback.png')});
      }
    }
    if (process.env.JIURI_VERIFY_TOOL_SCOPE === '1') {
      const proposed = await api(prefix + '/tools/propose_plan_patch', {args: {
        base_plan_revision: expectedRevision, options_patch: {fps: 24}}});
      assert.equal(proposed.result.applied, false);
      assert.equal((await api(prefix)).plan.revision, expectedRevision);
      const other = await api('/agent/sessions', {workspace: 'agent', material_root: materialRoot});
      const otherPrefix = '/agent/sessions/' + other.session.session_id;
      report.toolScope = {proposalApplied: false, rejected: []};
      for (const tool of ['observe_execution', 'open_result', 'cancel_execution']) {
        const response = await page.evaluate(async ({route, taskId}) => {
          const boot = window.__JIURI_BOOTSTRAP__;
          const res = await fetch(boot.apiBaseUrl + '/api/v1' + route, {method: 'POST',
            headers: {Authorization: 'Bearer ' + boot.sessionToken, 'Content-Type': 'application/json'},
            body: JSON.stringify({args: {task_id: taskId}})});
          return {status: res.status, body: await res.json()};
        }, {route: otherPrefix + '/tools/' + tool, taskId: report.tasks[0].task_id});
        assert.equal(response.status, 422);
        assert.equal((response.body.detail || response.body.error).code, 'E_TASK_SCOPE');
        report.toolScope.rejected.push(tool);
      }
      await api(otherPrefix + '/tools/inspect_materials', {args: {root: materialRoot}});
      await api(otherPrefix + '/tools/propose_plan', {args: {mode: 'strategy', options: {
        width: 1080, height: 1920, fps: 30, target_duration_seconds: 60,
        output_count: 1, micro_zoom: true}}});
      const pending = await api(otherPrefix + '/tools/start_render', {args: {}});
      const confirmation = pending.result.confirmation;
      const submitted = await api(otherPrefix + '/confirmations/' + confirmation.confirmation_id,
        {decision: 'approve', digest: confirmation.digest});
      const tid = submitted.result.task_id;
      await poll(async () => (await api('/tasks/' + tid)).state === 'running');
      const cancelled = await api(otherPrefix + '/tools/cancel_execution', {args: {task_id: tid}});
      assert.ok(['cancelling', 'cancelled'].includes(cancelled.result.state));
      report.toolScope.cancelledTask = await poll(async () => {
        const task = await api('/tasks/' + tid);
        assert.notEqual(task.state, 'succeeded');
        assert.notEqual(task.state, 'failed', JSON.stringify(task));
        return task.state === 'cancelled' && task;
      });
      assert.equal(report.toolScope.cancelledTask.error.code, 'E_CANCELLED');
    }
    if (process.env.JIURI_VERIFY_LONG_RENDER === '1') {
      await page.evaluate(() => {
        window.__journeyLongTasks = [];
        window.__journeyFrames = [];
        new PerformanceObserver(list => window.__journeyLongTasks.push(
          ...list.getEntries().map(e => ({start:e.startTime,duration:e.duration}))))
          .observe({type:'longtask',buffered:false});
        let previous;
        const frame = now => { if (previous) window.__journeyFrames.push(now-previous); previous=now; requestAnimationFrame(frame); };
        requestAnimationFrame(frame);
      });
      await send('准备60秒1080×1920长任务方案，用于测量渲染期间操作', 'propose_plan');
      const longRender = await send('开始制作当前方案', 'start_render');
      assert.equal(longRender.requires_confirmation, true);
      await page.getByRole('button', {name: '确认执行', exact: true}).click();
      const activeTask = await poll(async () => (await api('/tasks')).tasks.find(t =>
        !report.tasks.some(previous => previous.task_id === t.task_id) && t.state === 'running'));
      const measurement = await probe('long-render-running');
      measurement.taskBefore = {task_id: activeTask.task_id, state: activeTask.state, progress: activeTask.progress};
      const after = await api('/tasks/' + activeTask.task_id);
      measurement.taskAfter = {task_id: after.task_id, state: after.state, progress: after.progress};
      assert.equal(after.state, 'running');
      const observed = await send('查询任务当前进度', 'observe_execution');
      report.longRenderObserved = observed;
      assert.equal(observed.task_id, activeTask.task_id);
      report.longRender = await poll(async () => {
        const task = await api('/tasks/' + activeTask.task_id);
        assert.notEqual(task.state, 'failed', JSON.stringify(task));
        return task.state === 'succeeded' && task;
      }, 180000);
      await poll(async () => await page.getByTestId('execution-result').count() === 3);
      await page.getByTestId('execution-result').last().getByTestId('result-preview').click();
      await page.waitForFunction(() => [...document.querySelectorAll('video')].some(v => v.videoWidth === 1080 && v.readyState >= 2));
      report.longPlayback = await page.locator('[role="dialog"] video').evaluate(v => ({width:v.videoWidth, height:v.videoHeight, duration:v.duration}));
      await page.screenshot({path: path.join(lab, 'long-render-playback.png')});
      report.screenshots.push('long-render-playback.png');
      report.longPerformance = await page.evaluate(() => ({longTasks: window.__journeyLongTasks,
        frames: window.__journeyFrames}));
    }
    assert.deepEqual(report.errors, []);
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    if (page) {
      report.body = await page.locator('body').innerText().catch(() => '');
      await page.screenshot({path: path.join(lab, 'failure.png')}).catch(() => {});
    }
    throw error;
  } finally {
    if (app) await app.close().catch(() => {});
    fs.writeFileSync(path.join(lab, 'agent-journey.json'), JSON.stringify(report, null, 2));
  }
})().then(() => console.log(JSON.stringify({ok:true, sources:report.sources.length, turns:report.turns.length, paidCalls:0})))
  .catch(error => {console.error(error.stack);process.exitCode=1;});
