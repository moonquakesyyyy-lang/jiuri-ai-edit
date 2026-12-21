'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { chromium } = require('../desktop/electron/node_modules/playwright');
const { pathToFileURL } = require('node:url');

const root = path.resolve(__dirname, '..');
const evidenceRoot = path.resolve(root, process.env.JIURI_CREATION_P1_EVIDENCE
  || 'artifacts/creation-workbench-p1-20261119');
fs.mkdirSync(evidenceRoot, { recursive: true });
const runDir = fs.mkdtempSync(path.join(evidenceRoot, 'browser-'));
const activeId = 'S-p1-books';
const nextId = 'S-p1-read-aloud';
const emptyId = 'S-p1-materials';
const sessions = {
  [activeId]: {
    session: { session_id: activeId, workspace: 'agent', state: 'idle', material_root: '',
      output_dir: 'D:/fixture/output', plan_revision: 3, asset_manifest_revision: 1,
      last_run_id: '', title: '三年级阅读场景' },
    manifest: { revision: 1, assets: [
      { asset_id: 'A-book', name: '图书讲解.mp4', path: 'D:/fixture/books/图书讲解.mp4', duration: 44 },
      { asset_id: 'A-reference', name: '参考讲解.MOV', path: 'D:/fixture/books/参考讲解.MOV', duration: 30 },
      { asset_id: 'A-cover', name: '图书封面.mp4', path: 'D:/fixture/books/图书封面.jpg' },
      { asset_id: 'A-audio', name: '朗读.wav', path: 'D:/fixture/books/朗读.wav' },
    ], errors: [] },
    plan: { plan_id: 'P-books', session_id: activeId, revision: 3, mode: 'shots', options: {},
      shots: [{ index: 0, asset_id: 'A-book', source_start_seconds: 0, source_end_seconds: 18,
        timeline_start_seconds: 0, timeline_end_seconds: 18 }], unsupported: [] },
    pending_confirmations: [], active_run_id: '', watching_tasks: [], tools: [], events_seq: 0,
  },
  [nextId]: {
    session: { session_id: nextId, workspace: 'agent', state: 'idle', material_root: '',
      output_dir: 'D:/fixture/output', plan_revision: 0, asset_manifest_revision: 0,
      last_run_id: '', title: '真人讲书精剪' },
    manifest: { revision: 0, assets: [], errors: [] }, plan: null,
    pending_confirmations: [], active_run_id: '', watching_tasks: [], tools: [], events_seq: 0,
  },
};
const messages = {
  [activeId]: [{ message_id: 'M-book', role: 'user', text: '做一个图书阅读场景视频', run_id: '', ts: '2026-11-19T00:00:00Z' }],
  [nextId]: [{ message_id: 'M-read-aloud', role: 'user', text: '精剪真人讲书', run_id: '', ts: '2026-11-19T00:00:00Z' }],
};
function emptyBriefContent() {
  const typescript = require('../frontend/node_modules/typescript');
  const contractPath = path.join(root, 'frontend/src/services/creation-project-api.ts');
  const source = typescript.createSourceFile(contractPath, fs.readFileSync(contractPath, 'utf8'),
    typescript.ScriptTarget.Latest, true);
  const factory = source.statements.find(statement => typescript.isFunctionDeclaration(statement)
    && statement.name?.text === 'emptyBriefContent');
  assert.ok(factory, 'emptyBriefContent contract 必须存在');
  const compiled = typescript.transpileModule(factory.getText(source), { compilerOptions: {
    module: typescript.ModuleKind.CommonJS, target: typescript.ScriptTarget.ES2022,
  } });
  return JSON.parse(JSON.stringify(vm.runInNewContext(`${compiled.outputText}\nexports.emptyBriefContent()`,
    { exports: {} }, { timeout: 1000 })));
}
const briefTemplate = emptyBriefContent();
const briefs = Object.fromEntries(Object.keys(sessions).map(sessionId => [sessionId, {
  session_id: sessionId, brief_id: `B-${sessionId}`, revision: 0, content: { ...briefTemplate },
  created_at: '2026-11-20T00:00:00Z', updated_at: '2026-11-20T00:00:00Z',
}]));
const briefReceipts = new Map();
const modelHub = { providers: [{ id: 'fixture', name: '本地验收通道', base_url: 'https://fixture.invalid',
    protocol: 'openai', api_key_set: true,
    models: [{ id: 'fixture-chat', kinds: ['chat'] }, { id: 'fixture-chat-updated', kinds: ['chat'] }] }],
  assignments: { chat: { provider: 'fixture', model: 'fixture-chat' } },
  uses: [{ id: 'chat', label: '对话' }, { id: 'vision', label: '看图' }, { id: 'tts', label: '配音' },
    { id: 'video_t2v', label: '文生视频' }, { id: 'video_i2v', label: '图生视频' },
    { id: 'video_r2v', label: '参考生视频' }, { id: 'image', label: '生图' }],
  protocols: [{ id: 'openai', label: 'OpenAI', hint: '', uses: ['chat'], list_models: false, base_example: '' }], presets: {} };
const report = { ok: false, mode: 'local-fixture', runDir, requests: [], writes: [], blockedExternal: [],
  unexpected: [], rejectedWrites: [], guardRejections: [], fixtureErrors: [], pageErrors: [], failedResponses: [],
  layouts: [], screenshots: [], checks: [], coverage: {
    briefContract: 'frontend/src/services/creation-project-api.ts#emptyBriefContent',
    saveRecovery: '断网及409草稿恢复由组件单测承担；本脚本验证成功保存后的服务端刷新读回',
  } };
let selectedSessionId = '';
let selectionRevision = 0;
let openRequests = 0;
let server;
let browser;

function project(sessionId) {
  const snapshot = sessions[sessionId];
  const message = messages[sessionId].find(item => item.role === 'user');
  const title = snapshot.session.title || message?.text || '新作品';
  const summary = {
    kind: sessionId === activeId ? '批量混剪' : '真人精剪',
    asset_count: snapshot.manifest.assets.length,
    task_count: 0,
    asset_names: snapshot.manifest.assets.map(item => item.name),
    story_title: '',
    speech_title: '',
    task_types: [],
    excerpt: message?.text || '',
    plan_revision: snapshot.session.plan_revision,
    workspace: 'agent',
    state: 'idle',
  };
  return { ...snapshot.session, state: 'idle', title, custom_title: '', archived: 0,
    index_revision: 1, busy: snapshot.project_busy === true, summary };
}

function bodyFor(url) {
  const endpoint = url.pathname.replace(/^\/api(?:\/v1)?/, '');
  const sessionMatch = /^\/agent\/sessions\/([^/]+)(?:\/(.*))?$/.exec(endpoint);
  if (endpoint === '/health') return {
    status: 'ok', desktop: false, app: { version: '2.5.1', api_version: '1' },
    ffmpeg_available: true, ffprobe_available: true,
    capabilities: { mix: { available: true }, replicate: { available: true }, agent_plan: { available: true } },
  };
  if (endpoint === '/legacy/status') return { ready: true, available: true, status: 'running', version: 'fixture' };
  if (endpoint === '/agent/status') return { ready: true, configured: true, reason: '' };
  if (endpoint === '/agent/selection/agent') return {
    session_id: selectedSessionId,
    revision: selectionRevision,
  };
  if (endpoint === '/agent/sessions') return { sessions: Object.keys(sessions).map(id => ({
    session_id: id, workspace: 'agent', state: 'idle', created_at: '2026-11-19T00:00:00Z',
    updated_at: '2026-11-19T00:01:00Z', plan_revision: sessions[id].session.plan_revision,
  })), count: Object.keys(sessions).length };
  if (sessionMatch) {
    const sessionId = decodeURIComponent(sessionMatch[1]);
    const resource = sessionMatch[2] || '';
    if (!sessions[sessionId]) return undefined;
    if (!resource) return sessions[sessionId];
    if (resource === 'messages') return { messages: messages[sessionId] };
    if (resource === 'events') return { events: [], latest_seq: 0 };
    if (resource === 'events/stream') return null;
    if (resource === 'creation') return { brief: briefs[sessionId], flow: null };
    if (resource === 'creation/brief') return { brief: briefs[sessionId] };
    if (resource === 'knowledge') return { items: [], count: 0, revision: 0 };
    return undefined;
  }
  if (endpoint === '/projects') {
    const rows = Object.keys(sessions).map(project);
    const limit = Number(url.searchParams.get('limit') || rows.length);
    return { projects: rows.slice(0, limit), count: rows.length };
  }
  if (endpoint === `/projects/${activeId}` || endpoint === `/projects/${nextId}`) {
    const item = project(endpoint.slice('/projects/'.length));
    const snapshot = sessions[item.session_id];
    return { ...item, source_version: 'fixture-v1', available_source_version: 'fixture-v1',
      snapshot: { session: snapshot.session, manifest: snapshot.manifest, plan: snapshot.plan,
        project_busy: snapshot.project_busy === true,
        story_draft: null, speech_draft: null, subtitle_draft: null, precut_draft: null },
      resources: snapshot.manifest.assets.map(asset => ({ ...asset, label: asset.name, media_kind: 'video' })),
      lineage: { has_data: true, assets: snapshot.manifest.assets, plan: snapshot.plan
        ? { revision: snapshot.plan.revision, mode: snapshot.plan.mode, shot_count: snapshot.plan.shots.length,
          generated_by: '', derivation: null } : null, generations: [], tasks: [], outputs: [] }, tasks: [] };
  }
  const canvasRunsMatch = /^\/projects\/([^/]+)\/canvases\/([^/]+)\/runs$/.exec(endpoint);
  if (canvasRunsMatch && Object.hasOwn(sessions, canvasRunsMatch[1])) {
    const [, sid, cid] = canvasRunsMatch;
    return { canvas_id: cid, project_id: sid, session_id: sid, canvas_revision: 1, nodes: [] };
  }
  const canvasMatch = /^\/projects\/([^/]+)\/canvases\/([^/]+)$/.exec(endpoint);
  if (canvasMatch && Object.hasOwn(sessions, canvasMatch[1])) {
    const [, sid, cid] = canvasMatch;
    const snap = sessions[sid];
    const nodes = snap.manifest.assets.slice(0, 2).map((asset, idx) => ({
      id: `asset-${asset.asset_id}`,
      type: 'asset',
      position: { x: 48, y: 64 + idx * 206 },
      data: { title: asset.name, description: '当前作品素材', revision: 1, status: 'ready', refs: [asset.asset_id] },
    }));
    const edges = [];
    if (snap.plan) {
      const planNodeId = `storyboard-${snap.plan.plan_id || snap.plan.revision}`;
      nodes.push({
        id: planNodeId,
        type: 'storyboard',
        position: { x: 340, y: 100 },
        data: { title: `${snap.session.title} · 创作方案`, description: `${snap.plan.shots.length} 个镜头`, revision: 1, status: 'ready', refs: [snap.plan.plan_id || `plan-${snap.plan.revision}`] },
      });
      for (const n of nodes.filter(item => item.type === 'asset')) {
        edges.push({ id: `edge-${n.id}-plan`, source: n.id, target: planNodeId, type: 'smoothstep', label: '引用素材' });
      }
    }
    if (!nodes.length) {
      nodes.push({ id: 'storyboard-fixture', type: 'storyboard', position: { x: 48, y: 100 },
        data: { title: snap.session.title || '新创作作品', description: '待整理创作方案', revision: 1, status: 'ready', refs: [] } });
    }
    return {
      schema_version: 1,
      canvas_id: cid,
      project_id: sid,
      session_id: sid,
      revision: 1,
      owner_scope: 'single-user-local',
      nodes,
      edges,
    };
  }
  if (endpoint === '/tasks') return { tasks: [] };
  if (endpoint === '/task-categories') return { categories: [], projects: [], total: 0 };
  if (endpoint === '/analysis/status' || endpoint === '/analyses?limit=200') return { analyses: [] };
  if (endpoint === '/settings') return { schema_version: 1, output_dir: 'D:/fixture/output',
    ffmpeg_dir: '', theme: 'light', llm: { base_url: '', model: '', api_key_set: false,
      api_key_masked: '', timeout_seconds: 30 } };
  if (endpoint === '/settings/models') return modelHub;
  if (endpoint === '/hypit/health' || endpoint === '/hypit/status') return {
    ok: false, enabled: false, available: false, reason: 'Fixture 环境', code: 'E_FIXTURE',
  };
  if (endpoint === '/hypit/templates' || endpoint === '/hypit/providers') return { templates: [], providers: [] };
  if (endpoint === '/hypit/cost/estimate') return { items: [], total: 0, billable: false };
  if (endpoint === '/remix/audio/profiles') return { presets: [] };
  return undefined;
}

async function check(name, action) {
  try {
    const detail = await action();
    report.checks.push({ name, ok: true, ...(detail === undefined ? {} : { detail }) });
  } catch (error) {
    report.checks.push({ name, ok: false, error: error.message });
    throw error;
  }
}

function jsonResponse(response, status, result) {
  response.writeHead(status, { 'content-type': 'application/json' });
  response.end(JSON.stringify(result));
}

async function fixtureWrite(request, response, method, pathname) {
  const createSession = method === 'POST' && pathname === '/agent/sessions';
  const openMatch = /^\/projects\/([^/]+)\/open$/.exec(pathname);
  const briefMatch = /^\/agent\/sessions\/([^/]+)\/creation\/brief$/.exec(pathname);
  const targetId = openMatch?.[1] || briefMatch?.[1];
  if ((!createSession && (method !== 'PUT' || (pathname !== '/agent/selection/agent' && !openMatch && !briefMatch)))
      || (targetId && !Object.hasOwn(sessions, targetId))) {
    report.rejectedWrites.push({ method, pathname });
    return jsonResponse(response, 403, { error: { code: 'E_FIXTURE_WRITE', message: '写入超出 fixture 白名单' } });
  }
  let body = '';
  for await (const chunk of request) {
    body += chunk;
    assert.ok(body.length <= 65536, 'fixture 请求体超过上限');
  }
  const payload = JSON.parse(body);
  if (createSession) {
    assert.equal(payload.workspace, 'agent');
    assert.ok(!sessions[emptyId], '一次进入素材入口只能建立一个会话');
    sessions[emptyId] = structuredClone(sessions[nextId]);
    sessions[emptyId].session.session_id = emptyId;
    sessions[emptyId].session.title = '素材准备';
    messages[emptyId] = [];
    briefs[emptyId] = { ...structuredClone(briefs[nextId]), session_id: emptyId, brief_id: `B-${emptyId}` };
    report.writes.push({ method, pathname, session_id: emptyId });
    return jsonResponse(response, 200, { ok: true, ...sessions[emptyId] });
  }
  if (briefMatch) {
    assert.equal(targetId, selectedSessionId, '档案写入必须属于当前已选会话');
    const snapshot = sessions[targetId];
    assert.ok(!snapshot.project_busy && !snapshot.active_run_id && !snapshot.pending_confirmations.length,
      '忙状态不得保存档案');
    assert.equal(typeof payload.client_request_id, 'string');
    assert.ok(payload.client_request_id.trim().length >= 8, '档案保存必须携带 client_request_id');
    const receiptKey = `${targetId}:${payload.client_request_id}`;
    const digest = JSON.stringify(payload);
    const receipt = briefReceipts.get(receiptKey);
    if (receipt) {
      assert.equal(receipt.digest, digest, '同一请求 ID 不得变更保存内容');
      return jsonResponse(response, 200, { brief: receipt.brief });
    }
    const previous = briefs[targetId];
    assert.equal(payload.base_revision, previous.revision, '档案保存必须使用当前 base_revision');
    assert.deepEqual(Object.keys(payload.content).sort(), Object.keys(briefTemplate).sort());
    assert.equal(payload.content.schema_version, 1);
    assert.ok(payload.content.objective.trim(), '保存档案必须填写创作目标');
    const referenceId = payload.content.reference_asset_id;
    if (referenceId) {
      assert.equal(payload.content.workflow, 'replicate');
      assert.ok(snapshot.manifest.assets.some(asset => asset.asset_id === referenceId
        && /\.(mp4|mov|mkv|flv|avi|webm|m4v|ts|mts|m2ts|wmv|3gp)$/i.test(asset.path || asset.name)),
      '参考片必须属于当前视频素材');
    }
    const saved = { ...previous, revision: previous.revision + 1, content: payload.content,
      updated_at: new Date().toISOString() };
    briefs[targetId] = saved;
    briefReceipts.set(receiptKey, { digest, brief: saved });
    report.writes.push({ method, pathname, ...payload, revision: saved.revision });
    return jsonResponse(response, 200, { brief: saved });
  }
  const currentRevision = selectionRevision;
  assert.equal(payload.expected_revision, currentRevision, '会话切换必须使用当前选择修订号');
  const sessionId = openMatch ? targetId : payload.session_id;
  assert.ok(Object.hasOwn(sessions, sessionId), '选择必须属于 fixture 会话');
  if (openMatch) assert.equal(payload.current_session_id || '', selectedSessionId, '当前会话必须与选择一致');
  const blockedSession = sessions[selectedSessionId];
  if (openMatch && selectedSessionId && selectedSessionId !== sessionId && (blockedSession.project_busy
      || blockedSession.active_run_id || blockedSession.pending_confirmations.length)) {
    report.guardRejections.push({ method, pathname, current_session_id: selectedSessionId, target_session_id: sessionId });
    return jsonResponse(response, 409, { detail: { code: 'E_PROJECT_BUSY', message: '当前创作有待完成操作，请处理后再切换。' } });
  }
  report.writes.push({ method, pathname, ...payload });
  if (openMatch) openRequests += 1;
  selectionRevision += 1;
  selectedSessionId = sessionId;
  return jsonResponse(response, 200, { session_id: selectedSessionId, revision: selectionRevision });
}

async function run() {
  try {
    const { createServer } = await import(pathToFileURL(
      path.join(root, 'frontend/node_modules/vite/dist/node/index.js')).href);
    server = await createServer({
      root: path.join(root, 'frontend'),
      configFile: path.join(root, 'frontend/vite.config.ts'),
      cacheDir: path.join(runDir, 'vite-cache'),
      optimizeDeps: { noDiscovery: true, include: [], entries: [] },
      server: { host: '127.0.0.1', port: 0, strictPort: false, open: false, proxy: {}, hmr: false },
      plugins: [{
        name: 'creation-workbench-p1-fixture',
        configureServer(vite) {
          vite.middlewares.use(async (request, response, next) => {
            const url = new URL(request.url || '/', 'http://127.0.0.1');
            if (!/^\/api(?:\/|$)/.test(url.pathname)) return next();
            const method = String(request.method || 'GET').toUpperCase();
            const pathname = url.pathname.replace(/^\/api(?:\/v1)?/, '');
            report.requests.push({ method, pathname });
            if (method !== 'GET' && method !== 'HEAD' && method !== 'OPTIONS') {
              try { await fixtureWrite(request, response, method, pathname); }
              catch (error) {
                report.fixtureErrors.push({ pathname, message: error.message });
                jsonResponse(response, 500, { error: { code: 'E_FIXTURE_ASSERTION', message: error.message } });
              }
              return;
            }
            if (pathname.endsWith('/events/stream')) {
              response.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' });
              response.write(': fixture\n\n');
              return;
            }
            const result = bodyFor(url);
            if (result === undefined) {
              report.unexpected.push({ method, pathname });
              response.statusCode = 404;
              response.setHeader('content-type', 'application/json');
              response.end(JSON.stringify({ error: { code: 'E_FIXTURE_UNKNOWN', message: 'Fixture path missing' } }));
              return;
            }
            response.statusCode = 200;
            response.setHeader('content-type', 'application/json');
            response.end(JSON.stringify(result));
          });
        },
      }],
    });
    await server.listen();
    const origin = `http://127.0.0.1:${server.httpServer.address().port}`;
    const executablePath = ['C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe'].find(file => fs.existsSync(file));
    assert.ok(executablePath, '找不到系统 Chrome');
    browser = await chromium.launch({ executablePath, headless: true });
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
    await context.route('**/*', route => {
      const target = new URL(route.request().url());
      if (target.origin !== origin) {
        report.blockedExternal.push({ origin: target.origin, pathname: target.pathname });
        return route.abort('blockedbyclient');
      }
      return route.continue();
    });
    await context.addInitScript(({ apiBaseUrl }) => {
      window.__JIURI_BOOTSTRAP__ = { apiBaseUrl, sessionToken: '', appVersion: '2.5.1',
        buildId: 'local-fixture', desktop: false, frontendMode: 'dev' };
    }, { apiBaseUrl: origin });
    await context.addInitScript(({ projectCache }) => {
      localStorage.setItem('jiuri_creation_conversation_v1', 'false');
      localStorage.setItem('jiuri_active_workspace_v1', 'agent');
      if (!localStorage.getItem('jiuri_creation_drafts_v1')) {
        localStorage.setItem('jiuri_creation_drafts_v1', JSON.stringify({
          version: 1, homeDraft: '', prompts: [], agentDrafts: {}, projectCache,
        }));
      }
    }, { projectCache: Object.keys(sessions).map(project) });
    const page = await context.newPage();
    page.setDefaultTimeout(20000);
    page.on('pageerror', error => report.pageErrors.push(error.message));
    page.on('requestfailed', request => {
      const failure = { url: request.url(), error: request.failure()?.errorText };
      if (!(failure.error === 'net::ERR_ABORTED' && /\/events\/stream\?/.test(failure.url))) report.failedResponses.push(failure);
    });
    const image = name => path.join(runDir, name);
    const capture = async (name) => {
      await page.screenshot({ path: image(name), fullPage: true });
      report.screenshots.push(image(name));
    };
    const metrics = () => page.evaluate(() => {
      const workbench = document.querySelector('[data-testid="creation-workbench"]');
      const content = document.querySelector('.content-viewport');
      const sidebar = document.querySelector('.sidebar');
      const primary = document.querySelector('[data-testid="start-creation"]');
      return {
        viewport: { width: innerWidth, height: innerHeight },
        workbench: { width: workbench.clientWidth, scrollWidth: workbench.scrollWidth },
        content: { width: content.clientWidth, scrollWidth: content.scrollWidth },
        sidebar: { width: sidebar.clientWidth, scrollWidth: sidebar.scrollWidth },
        primary: primary ? { top: primary.getBoundingClientRect().top, bottom: primary.getBoundingClientRect().bottom,
          visible: primary.getBoundingClientRect().top >= 36 && primary.getBoundingClientRect().bottom <= innerHeight } : null,
        document: { width: document.documentElement.clientWidth, scrollWidth: document.documentElement.scrollWidth },
      };
    });
    const noHorizontalOverflow = value => {
      assert.ok(value.workbench.scrollWidth <= value.workbench.width + 1, '工作台出现横向溢出');
      assert.ok(value.content.scrollWidth <= value.content.width + 1, '内容区出现横向溢出');
      assert.ok(value.document.scrollWidth <= value.document.width + 1, '页面出现横向溢出');
    };

    async function openConversation(sessionId = selectedSessionId) {
      await page.getByTestId('agent-message-input').waitFor();
      await page.locator('.chat-head').filter({ hasText: sessionId }).waitFor();
      assert.equal(await page.locator('.chat-head').isVisible(), true);
    }

    async function expandSessions() {
      const toggle = page.getByTestId('toggle-session-list');
      if (await toggle.getAttribute('aria-expanded') !== 'true') await toggle.click();
      await page.getByTestId(`sidebar-session-${nextId}`).waitFor();
    }

    await check('首页首屏和空会话不创建会话', async () => {
      await page.goto(origin, { waitUntil: 'load', timeout: 20000 });
      await page.getByTestId('creation-mode-generate').waitFor();
      assert.equal(await page.locator('.sidebar [aria-current="page"]').getAttribute('data-view'), 'creation-home');
      assert.equal(await page.getByTestId('creation-mode-generate').getAttribute('aria-selected'), 'true');
      assert.equal(await page.getByTestId('creation-conversation').isVisible(), false);
      assert.equal(await page.getByTestId('creation-prompt').inputValue(), '');
      assert.equal(await page.getByTestId('current-session-id').count(), 0);
      assert.equal(await page.getByTestId('creation-mode-canvas').isEnabled(), true);
      await page.getByTestId('creation-mode-canvas').focus();
      await page.keyboard.press('Enter');
      assert.equal(await page.getByTestId('creation-mode-canvas').getAttribute('aria-selected'), 'true');
      await page.getByTestId('creation-mode-generate').focus();
      await page.keyboard.press('Enter');
      assert.equal(await page.getByTestId('creation-mode-generate').getAttribute('aria-selected'), 'true');
      assert.equal(report.writes.length, 0);
      return { apiRequests: report.requests.length, openConversation: await page.getByTestId('creation-conversation').isVisible() };
    });
    await check('画布和生成模式刷新恢复并保持草稿', async () => {
      const draft = '验收草稿：保持图书内容来源';
      await page.getByTestId('creation-prompt').fill(draft);
      await page.getByTestId('creation-mode-canvas').click();
      await page.getByTestId('creation-mode-panel-canvas').waitFor();
      await page.getByTestId('canvas-empty-state').waitFor();
      assert.equal(await page.getByTestId('creation-prompt').count(), 0);
      assert.equal(JSON.parse(await page.evaluate(() => localStorage.getItem('jiuri_creation_drafts_v1'))).creationMode, 'canvas');
      await capture('canvas-empty-1440x900.png');
      await page.reload({ waitUntil: 'load' });
      await page.getByTestId('creation-mode-panel-canvas').waitFor();
      await page.getByTestId('canvas-empty-state').waitFor();
      await page.getByTestId('creation-mode-generate').click();
      assert.equal(await page.getByTestId('creation-prompt').inputValue(), draft);
      assert.equal(report.writes.length, 0);
    });
    await check('空会话参考素材入口', async () => {
      await page.getByTestId('creation-reference-slot').waitFor();
      assert.equal(await page.getByTestId('creation-reference-read-materials').isVisible(), true);
      await page.getByTestId('creation-reference-read-materials').click();
      await page.getByTestId('agent-material-root').waitFor();
      await page.locator('.chat-head').filter({ hasText: emptyId }).waitFor();
      await page.waitForFunction(() => document.querySelector('[data-testid="agent-message-input"]')?.disabled === false);
      assert.equal(selectedSessionId, emptyId);
      assert.equal(report.writes.filter(item => item.pathname === '/agent/sessions').length, 1);
      assert.equal(await page.locator('.chat-head').isVisible(), true);
      assert.equal(await page.getByTestId('agent-material-root').evaluate(element => element === document.activeElement), true);
      await page.getByTestId('back-to-creation-start').click();
      await page.locator('.sidebar [data-view="creation-home"]').click();
      return { materialsFocused: true, fixtureWrites: report.writes.length };
    });
    await check('当前作品画布映射真实会话快照', async () => {
      await page.getByTestId('toggle-project-list').click();
      await page.getByTestId(`sidebar-project-${activeId}`).waitFor();
      await page.getByTestId(`sidebar-project-${activeId}`).click();
      await page.getByTestId('canvas-current-project').waitFor();
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('creation-mode-canvas').click();
      await page.getByTestId('canvas-current-project').waitFor();
      assert.equal(openRequests, 1);
      assert.match(await page.getByTestId('canvas-current-project').innerText(), /三年级阅读场景/);
      assert.match(await page.getByTestId('canvas-current-project').innerText(), /4 项素材/);
      assert.match(await page.getByTestId('canvas-current-project').innerText(), /1 个镜头/);
      await capture('canvas-project-1440x900.png');
      await page.getByTestId('creation-mode-canvas').click();
      await page.getByTestId('canvas-open-current-project').click();
      await page.getByTestId('project-space-view').waitFor();
      await page.getByTestId('project-detail').waitFor();
      assert.match(await page.getByTestId('project-detail').innerText(), /图书讲解\.mp4/);
      await page.getByTestId('project-back').click();
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('creation-mode-canvas').click();
      await page.getByTestId('canvas-current-project').waitFor();
      assert.match(await page.getByTestId('canvas-current-project').innerText(), /三年级阅读场景/);
      await page.getByTestId('canvas-stage-open-assets').click();
      assert.equal(await page.locator('.sidebar [aria-current="page"]').getAttribute('data-view'), 'assets');
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('creation-mode-canvas').click();
      await page.getByTestId('canvas-stage-open-plan').click();
      await page.getByTestId('agent-plan-workspace').waitFor();
      assert.equal(await page.locator('.sidebar [aria-current="page"]').getAttribute('data-view'), 'creation-home');
      await page.locator('[data-testid="back-to-creation-start"]').click();
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('creation-mode-canvas').click();
      await page.getByTestId('canvas-stage-open-review').click();
      await page.getByTestId('agent-message-input').waitFor();
      assert.equal(await page.locator('.chat-head').filter({ hasText: activeId }).isVisible(), true);
      assert.equal(await page.locator('[data-testid="execution-confirmation"]').count(), 0);
      await page.getByTestId('back-to-creation-start').click();
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('creation-mode-canvas').click();
      assert.equal(await page.getByTestId('canvas-stage-open-reference').count(), 0);
      await page.getByTestId('creation-mode-generate').click();
      await page.getByTestId('creation-reference-select').selectOption('A-reference');
      assert.equal(await page.locator('.context-panel [data-testid="brief-workflow-replicate"]').isChecked(), true);
      await page.getByTestId('creation-reference-status').waitFor();
      assert.match(await page.getByTestId('creation-reference-status').innerText(), /草稿待保存/);
      await page.getByTestId('creation-reference-edit-brief').click();
      await page.locator('.context-panel [data-testid="brief-editor"]').waitFor();
      await page.locator('.context-panel [data-testid="brief-objective"]').fill('使用指定参考视频复刻图书讲解节奏。');
      await page.locator('.context-panel [data-testid="save-brief"]').click();
      await page.getByText('已保存 v1').waitFor();
      assert.equal(briefs[activeId].revision, 1);
      assert.equal(briefs[activeId].content.reference_asset_id, 'A-reference');
      assert.equal(briefs[activeId].content.workflow, 'replicate');
      await page.reload({ waitUntil: 'load' });
      await page.getByTestId('creation-reference-status').waitFor();
      assert.equal(await page.getByTestId('creation-reference-select').inputValue(), 'A-reference');
      await page.getByTestId('creation-reference-edit-brief').click();
      assert.equal(await page.locator('.context-panel [data-testid="brief-reference"]').inputValue(), 'A-reference');
      assert.equal(await page.locator('.context-panel [data-testid="brief-objective"]').inputValue(), '使用指定参考视频复刻图书讲解节奏。');
      assert.match(await page.getByTestId('creation-reference-status').innerText(), /档案 v1/);
      await capture('reference-saved-1440x900.png');
      sessions[activeId].project_busy = true;
      const guardOpenCount = openRequests;
      await expandSessions();
      await page.getByTestId(`sidebar-session-${nextId}`).click();
      await page.getByTestId('sidebar-action-error').waitFor();
      assert.equal(openRequests, guardOpenCount);
      await page.reload({ waitUntil: 'load' });
      await page.locator('.context-panel [data-testid="creation-brief-summary"]').filter({ hasText: '档案 v1' }).waitFor();
      assert.equal(await page.getByTestId('creation-reference-select').isDisabled(), true);
      assert.equal(await page.getByTestId('creation-reference-select').inputValue(), 'A-reference');
      await capture('reference-busy-1440x900.png');
      sessions[activeId].project_busy = false;
      await page.reload({ waitUntil: 'load' });
      await page.getByTestId('creation-reference-status').waitFor();
      assert.equal(await page.getByTestId('creation-reference-select').isEnabled(), true);
      return { project: activeId, planRevision: sessions[activeId].session.plan_revision,
        selectedAsset: 'A-reference', savedRevision: briefs[activeId].revision,
        busyReferenceBlocked: true, busySwitchBlocked: true, writes: report.writes.length };
    });
    await check('会话切换遵守已有任务与确认守卫', async () => {
      sessions[activeId].project_busy = false;
      await expandSessions();
      const openCount = openRequests;
      await page.getByTestId(`sidebar-session-${nextId}`).click();
      await openConversation(nextId);
      assert.equal(openRequests, openCount + 1);
      await page.locator('[data-testid="back-to-creation-start"]').click();
      await page.getByTestId('creation-reference-select').waitFor();
      assert.equal(await page.getByTestId('creation-reference-select').inputValue(), '');
      assert.equal(await page.getByTestId('creation-reference-status').count(), 0);
      assert.equal(await page.getByTestId('creation-reference-read-materials').isVisible(), true);
      assert.equal(briefs[nextId].revision, 0);
      assert.equal(await page.locator('.sidebar [aria-current="page"]').getAttribute('data-view'), 'creation-home');
      return { selectedSession: nextId, isolatedBriefRevision: briefs[nextId].revision, writes: report.writes.length };
    });

    await check('模型配置展示与设置回跳', async () => {
      assert.match(await page.getByTestId('model-use-chat').innerText(), /fixture-chat.*已配置/s);
      assert.match(await page.getByTestId('model-use-vision').innerText(), /用途未绑定.*待配置/s);
      const writesBefore = report.writes.length;
      const draftBefore = await page.getByTestId('creation-prompt').inputValue();
      await page.getByTestId('open-model-settings').click();
      await page.getByTestId('model-hub').waitFor();
      await capture('model-settings-1440x900.png');
      modelHub.assignments.chat.model = 'fixture-chat-updated';
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('model-use-chat').filter({ hasText: 'fixture-chat-updated' }).waitFor();
      assert.equal(await page.getByTestId('creation-prompt').inputValue(), draftBefore);
      assert.equal(report.writes.length, writesBefore);
      return { configurationSource: '/settings/models', refreshedModel: 'fixture-chat-updated', writes: 0 };
    });

    for (const viewport of [
      { width: 1920, height: 1080 },
      { width: 1440, height: 900 },
      { width: 1366, height: 768 },
      { width: 1024, height: 768 },
      { width: 390, height: 844 },
    ]) {
      for (const mode of ['generate', 'canvas']) {
        await page.setViewportSize(viewport);
        await page.getByTestId(`creation-mode-${mode}`).click();
        assert.equal(await page.getByTestId(`creation-mode-${mode}`).getAttribute('aria-selected'), 'true');
        const layout = await metrics();
        noHorizontalOverflow(layout);
        if (mode === 'generate' && viewport.width === 390) assert.equal(layout.primary.visible, true, '窄屏首屏必须能看到发送按钮');
        report.layouts.push({ mode, ...layout });
        await capture(`${mode}-${viewport.width}x${viewport.height}.png`);
      }
    }

    await check('窄屏侧栏列表可展开、按 Escape 收起并继续当前会话', async () => {
      const writesBefore = report.writes.length;
      await page.getByTestId('creation-mode-generate').click();
      await page.getByTestId('toggle-sidebar-rail').click();
      assert.equal(await page.getByTestId('toggle-sidebar-rail').getAttribute('aria-expanded'), 'true');
      await page.keyboard.press('Escape');
      assert.equal(await page.getByTestId('toggle-sidebar-rail').getAttribute('aria-expanded'), 'false');
      await page.getByTestId('toggle-sidebar-rail').click();
      await expandSessions();
      await page.getByTestId(`sidebar-session-${nextId}`).click();
      await openConversation(nextId);
      assert.equal(await page.getByTestId('toggle-sidebar-rail').getAttribute('aria-expanded'), 'false');
      assert.equal(report.writes.length, writesBefore);
      await page.getByTestId('back-to-creation-start').click();
      return { viewport: '390x844', selectedSession: nextId, extraWrites: 0 };
    });

    await page.setViewportSize({ width: 1440, height: 900 });
    const modelPanel = page.getByTestId('creation-model-status');
    await modelPanel.screenshot({ path: image('model-status-1440x900.png') });
    report.screenshots.push(image('model-status-1440x900.png'));

    assert.deepEqual(report.pageErrors, []);
    assert.deepEqual(report.failedResponses.filter(item => !item.url.includes('/events/stream')), []);
    assert.deepEqual(report.blockedExternal, []);
    assert.deepEqual(report.unexpected, []);
    assert.equal(report.writes.length, 5);
    assert.deepEqual(report.rejectedWrites, []);
    assert.equal(report.guardRejections.length, 1);
    assert.deepEqual(report.fixtureErrors, []);
    report.ok = true;
  } catch (error) {
    report.error = error.stack || error.message;
    const failedPage = browser?.contexts()[0]?.pages()[0];
    if (failedPage) {
      await failedPage.screenshot({ path: path.join(runDir, 'failure.png'), fullPage: true }).catch(() => {});
    }
  } finally {
    if (browser) await browser.close().catch(() => {});
    if (server) await server.close().catch(() => {});
    report.finishedAt = new Date().toISOString();
    fs.writeFileSync(path.join(runDir, 'creation-workbench-p1-report.json'), `${JSON.stringify(report, null, 2)}\n`);
    console.log(JSON.stringify({ ok: report.ok, checks: report.checks, layouts: report.layouts,
      screenshots: report.screenshots, writes: report.writes.length, report: path.join(runDir, 'creation-workbench-p1-report.json') }));
    if (report.error) console.error(report.error);
  }
  if (!report.ok) process.exitCode = 1;
}

run().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
