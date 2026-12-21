'use strict';

const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const root = path.resolve(__dirname, '..');
const evidenceRoot = path.join(root, 'artifacts/creation-workbench-p2-20261120');
const purposes = ['agent', 'chat', 'image', 'video_t2v', 'video_i2v', 'video_r2v'];
const viewports = [
  { width: 1920, height: 1080 }, { width: 1440, height: 900 },
  { width: 1366, height: 768 }, { width: 1024, height: 768 }, { width: 390, height: 844 },
];
const pendingHooks = {
  panel: 'creation-generation-panel', model: 'generation-model', output: 'generation-output',
  confirm: 'generation-fee-confirmed', submit: 'generation-confirm',
  result: { chat: 'generation-reply', image: 'generation-task', video_t2v: 'generation-task',
    video_i2v: 'generation-task', video_r2v: 'generation-task' },
  size: 'generation-size', count: 'generation-count', duration: 'generation-duration',
  resolution: 'generation-resolution', aspect: 'generation-aspect', reference: 'generation-reference',
  settings: 'generation-settings', modelOptions: {
    chat: JSON.stringify(['fixture-openai', 'fixture-chat']),
    image: JSON.stringify(['fixture-openai', 'fixture-image']),
    video_t2v: JSON.stringify(['fixture-video', 'MiniMax-H3']),
    video_i2v: JSON.stringify(['fixture-video', 'MiniMax-H3']),
    video_r2v: JSON.stringify(['fixture-video', 'MiniMax-H3']),
  },
};
const selectionFields = ['use', 'provider_id', 'model_id', 'resolution'];
const identityFields = ['use', 'provider_id', 'model_id', 'provider_signature'];
const admissionFields = ['provider_signature', 'capability_token', 'confirmed', 'prompt'];
const submitFields = [...selectionFields, ...admissionFields, 'output', 'client_request_id',
  'size', 'count', 'duration', 'aspect', 'reference'];
const chatFields = [...selectionFields, ...admissionFields, 'system', 'max_tokens', 'client_request_id'];

function sha(value) {
  return crypto.createHash('sha256').update(JSON.stringify(value)).digest('hex');
}

function fault(status, code, message) {
  const error = new Error(message);
  error.status = status;
  error.code = `E_CREATION_${code}`;
  throw error;
}

function requireValue(condition, status, code, message) {
  if (!condition) fault(status, code, message);
}

function strictFields(body, allowed) {
  requireValue(body && typeof body === 'object' && !Array.isArray(body),
    422, 'VALIDATION', '请求须为 JSON 对象');
  requireValue(Object.keys(body).every(field => allowed.includes(field)),
    422, 'VALIDATION', '请求包含合同外字段');
}

function stringField(body, field, min, max) {
  requireValue(typeof body[field] === 'string' && body[field].length >= min && body[field].length <= max,
    422, 'VALIDATION', `${field} 格式无效`);
}

function optionalString(body, field, max) {
  if (Object.hasOwn(body, field)) stringField(body, field, 0, max);
}

function integerField(body, field, fallback, low, high) {
  const value = Object.hasOwn(body, field) ? body[field] : fallback;
  requireValue(Number.isInteger(value) && value >= low && value <= high,
    422, 'VALIDATION', `${field} 格式无效`);
  return value;
}

function mediaPath(value, extensions) {
  requireValue(typeof value === 'string' && /^[A-Za-z]:[\\/]/.test(value)
    && !value.includes('\0') && !value.split(/[\\/]/).includes('..')
    && !value.slice(3).includes(':') && extensions.includes(path.win32.extname(value).toLowerCase()),
  422, 'PATH', '请提供有效的本地媒体绝对路径');
}

function makeModelHub() {
  return {
    providers: [
      { id: 'fixture-openai', name: '本地验收图文通道', base_url: 'https://fixture.invalid/v1',
        protocol: 'openai', api_key_set: true, models: [
          { id: 'fixture-chat', kinds: ['chat'] }, { id: 'fixture-chat-alt', kinds: ['chat'] },
          { id: 'fixture-image', kinds: ['image'] }, { id: 'fixture-image-alt', kinds: ['image'] },
        ] },
      { id: 'fixture-video', name: '本地验收视频通道', base_url: 'https://fixture.invalid/v2',
        protocol: 'minimax_v2', api_key_set: true, models: [
          { id: 'MiniMax-H3', kinds: purposes.filter(use => use.startsWith('video_')) },
          { id: 'MiniMax-H3-Max', kinds: purposes.filter(use => use.startsWith('video_')) },
        ] },
    ],
    assignments: Object.fromEntries(purposes.filter(use => use !== 'agent').map(use => [use,
      { provider: use.startsWith('video_') ? 'fixture-video' : 'fixture-openai',
        model: use.startsWith('video_') ? 'MiniMax-H3' : `fixture-${use}` }])),
    uses: [
      { id: 'chat', label: '对话' }, { id: 'vision', label: '看图' }, { id: 'image', label: '生图' },
      { id: 'video_t2v', label: '文生视频' }, { id: 'video_i2v', label: '图生视频' },
      { id: 'video_r2v', label: '参考生视频' }, { id: 'tts', label: '配音' },
    ],
    protocols: [
      { id: 'openai', label: 'OpenAI 兼容', uses: ['chat', 'vision', 'image'],
        hint: '', list_models: false, base_example: '' },
      { id: 'minimax_v2', label: 'MiniMax 视频 V2', uses: ['video_t2v', 'video_i2v', 'video_r2v'],
        hint: '', list_models: false, base_example: '' },
    ], presets: {},
  };
}

function makeFixture(report) {
  const hub = makeModelHub();
  const signingKey = crypto.randomBytes(32);
  const jobs = new Map();
  const receipts = new Map();
  const chatReceipts = new Map();
  const hmac = value => crypto.createHmac('sha256', signingKey).update(value).digest('hex');
  let revision = 0;
  let selectedSession = '';

  function selection(body) {
    requireValue(purposes.includes(body.use) && body.use !== 'agent', 422, 'VALIDATION', '用途无效');
    stringField(body, 'provider_id', 1, 40);
    requireValue(/^[a-z][a-z0-9-]{0,39}$/.test(body.provider_id), 422, 'VALIDATION', '服务商编号无效');
    stringField(body, 'model_id', 1, 200);
    optionalString(body, 'resolution', 30);
    const provider = hub.providers.find(item => item.id === body.provider_id);
    requireValue(provider, 409, 'PROVIDER', '所选服务商未保存或已改变');
    const model = provider.models.find(item => item.id === body.model_id);
    requireValue(model?.kinds.includes(body.use), 422, 'MODEL_USE', '模型不支持当前用途与协议');
    requireValue(provider.api_key_set === true, 409, 'CREDENTIALS', '所选模型缺少可用凭据');
    return provider;
  }

  function limitsFor(body) {
    if (body.use === 'chat') return { count_min: 1, count_max: 1 };
    if (body.use === 'image') return { sizes: ['1024x1536', '1536x1024', '1024x1024'],
      count_min: 1, count_max: 8, count_mode: 'batch' };
    const maxModel = body.model_id === 'MiniMax-H3-Max';
    const resolutions = maxModel ? ['480P', '768P'] : ['768P', '2K'];
    requireValue(!body.resolution || resolutions.includes(body.resolution.toUpperCase()),
      409, 'CAPABILITY', '所选模型不支持该分辨率');
    return { count_min: 1, count_max: 1, resolution_values: resolutions,
      default_resolution: '768P', duration_min: maxModel ? 5 : 4, duration_max: 15,
      aspect_values: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'] };
  }

  function snapshotFingerprint(body) {
    const provider = selection(body);
    return hmac(JSON.stringify({ provider, model_id: body.model_id, use: body.use }));
  }

  function capability(body) {
    strictFields(body, selectionFields);
    const provider = selection(body);
    const limits = limitsFor(body);
    const signature = sha({ provider_id: body.provider_id, model_id: body.model_id,
      use: body.use, protocol: provider.protocol, base: provider.base_url });
    const expires = Math.floor(Date.now() / 1000) + 600;
    const claims = { version: 1, use: body.use, provider_id: body.provider_id, model_id: body.model_id,
      provider_signature: signature, expires_at: expires,
      snapshot_fingerprint: snapshotFingerprint(body), limits };
    const encoded = Buffer.from(JSON.stringify(claims)).toString('base64url');
    const result = { ready: true, reason: '', use: body.use, provider_id: body.provider_id,
      model_id: body.model_id, protocol: provider.protocol, provider_signature: signature,
      ...limits, capability_token: `${encoded}.${hmac(`creation-capability:${encoded}`)}`, expires_at: expires };
    assert.ok(!/"(?:api_key|ai_key|key|endpoint_snapshot)"\s*:/.test(JSON.stringify(result)));
    report.capabilities.push({ ...body, provider_signature: signature, limits });
    return result;
  }

  function admission(body, allowed) {
    strictFields(body, allowed);
    stringField(body, 'provider_signature', 64, 64);
    requireValue(/^[0-9a-f]{64}$/.test(body.provider_signature), 422, 'VALIDATION', '签名格式无效');
    stringField(body, 'capability_token', 1, 16000);
    stringField(body, 'prompt', 1, 16000);
    requireValue(typeof body.confirmed === 'boolean', 422, 'VALIDATION', '确认字段须为布尔值');
    requireValue(body.confirmed && body.prompt.trim(), 422, 'CONFIRMATION', '请填写提示词并明确确认');
    const [encoded, signature, extra] = body.capability_token.split('.');
    requireValue(encoded && signature && !extra && signature === hmac(`creation-capability:${encoded}`),
      409, 'SIGNATURE', '模型确认签名无效');
    let claims;
    try { claims = JSON.parse(Buffer.from(encoded, 'base64url').toString('utf8')); }
    catch { fault(409, 'SIGNATURE', '模型确认签名无效'); }
    requireValue(claims.version === 1 && identityFields.every(field => claims[field] === body[field]),
      409, 'SIGNATURE', '模型确认用途或身份不匹配');
    return claims;
  }

  function current(body, claims) {
    requireValue(claims.expires_at > Math.floor(Date.now() / 1000), 409, 'EXPIRED', '模型确认已过期');
    requireValue(claims.snapshot_fingerprint === snapshotFingerprint(body),
      409, 'MODEL_CHANGED', '所选模型配置已改变');
    requireValue(JSON.stringify(limitsFor(body)) === JSON.stringify(claims.limits),
      409, 'CAPABILITY_CHANGED', '所选模型能力已改变');
  }

  function submit(body) {
    const claims = admission(body, submitFields);
    requireValue(body.use !== 'chat', 422, 'USE', '对话请使用单次对话接口');
    stringField(body, 'output', 1, 4096);
    stringField(body, 'client_request_id', 1, 100);
    requireValue(/^[A-Za-z0-9_-]{1,100}$/.test(body.client_request_id),
      422, 'VALIDATION', '请求编号格式无效');
    const count = integerField(body, 'count', 1, 1, 8);
    const duration = integerField(body, 'duration', 6, 1, 30);
    optionalString(body, 'aspect', 20);
    optionalString(body, 'reference', 4096);
    if (Object.hasOwn(body, 'size')) stringField(body, 'size', 0, 16000);
    mediaPath(body.output, body.use === 'image' ? ['.png', '.jpg', '.jpeg'] : ['.mp4']);
    if (body.use === 'image') {
      requireValue(!['duration', 'resolution', 'aspect', 'reference'].some(field => Object.hasOwn(body, field)),
        422, 'FIELDS', '图片请求包含视频参数');
      requireValue(claims.limits.sizes.includes(body.size || '1024x1536'), 422, 'SIZE', '图片尺寸无效');
      requireValue(count <= claims.limits.count_max, 422, 'COUNT', '图片数量超限');
    } else {
      requireValue(!Object.hasOwn(body, 'size') && count === 1, 422, 'COUNT', '视频每次生成一条');
      requireValue(duration >= claims.limits.duration_min && duration <= claims.limits.duration_max,
        422, 'DURATION', '视频时长无效');
      requireValue(!body.resolution || claims.limits.resolution_values.includes(body.resolution.toUpperCase()),
        422, 'RESOLUTION', '视频分辨率无效');
      requireValue(!body.aspect || claims.limits.aspect_values.includes(body.aspect), 422, 'ASPECT', '视频比例无效');
      requireValue(body.use === 'video_t2v' ? !body.reference : Boolean(body.reference),
        422, 'REFERENCE', '请按视频用途提供首帧图或参考图');
      if (body.reference) mediaPath(body.reference, ['.png', '.jpg', '.jpeg']);
    }
    const digest = sha(Object.fromEntries(Object.entries(body).filter(([field]) => field !== 'capability_token')));
    const receipt = receipts.get(body.client_request_id);
    if (receipt) {
      requireValue(receipt.digest === digest, 409, 'REQUEST_CONFLICT', '原请求参数已改变');
      return { job_id: receipt.job_id, duplicate: true };
    }
    current(body, claims);
    const jobId = `J-p2-${jobs.size + 1}`;
    const moduleId = body.use === 'image' ? 'image_gen' : 'video_gen';
    jobs.set(jobId, { id: jobId, job_id: jobId, module: moduleId, module_id: moduleId,
      name: '本地生成验收', started_at: '', interrupted: false, log_tail: [],
      client_request_id: body.client_request_id, provider_signature: body.provider_signature,
      status: 'done', state: 'done', progress: 100, message: '本地验收产物已登记', error: '',
      outputs: [body.output], result: { outputs: [body.output], path: body.output },
      created_at: '2026-11-20T00:00:00Z', finished_at: '2026-11-20T00:00:01Z' });
    receipts.set(body.client_request_id, { job_id: jobId, digest });
    report.submissions.push({ ...body, job_id: jobId });
    return { job_id: jobId, duplicate: false };
  }

  function read(endpoint, url) {
    if (endpoint === '/health') return { status: 'ok', desktop: false,
      app: { version: '2.5.1', api_version: '1' }, ffmpeg_available: true, ffprobe_available: true,
      capabilities: { mix: { available: true }, replicate: { available: true }, agent_plan: { available: true } } };
    if (endpoint === '/settings/models') return structuredClone(hub);
    if (endpoint === '/settings') return { schema_version: 1, output_dir: 'D:/fixture/output',
      ffmpeg_dir: '', theme: 'light', llm: { base_url: '', model: '', api_key_set: false,
        api_key_masked: '', timeout_seconds: 30 } };
    if (endpoint === '/agent/selection/agent') return { session_id: selectedSession, revision };
    if (endpoint === '/agent/sessions') return { sessions: [], count: 0 };
    if (endpoint === '/projects') return { projects: [], count: 0 };
    if (/^\/projects\/[^/]+\/canvases\/[^/]+\/runs$/.test(endpoint)) {
      const [, sid, cid] = /^\/projects\/([^/]+)\/canvases\/([^/]+)\/runs$/.exec(endpoint);
      return { canvas_id: cid, project_id: sid, session_id: sid, canvas_revision: 1, nodes: [] };
    }
    if (/^\/projects\/[^/]+\/canvases\/[^/]+$/.test(endpoint)) {
      const [, sid, cid] = /^\/projects\/([^/]+)\/canvases\/([^/]+)$/.exec(endpoint);
      return {
        schema_version: 1,
        canvas_id: cid,
        project_id: sid,
        session_id: sid,
        revision: 1,
        owner_scope: 'single-user-local',
        nodes: [
          { id: 'storyboard-p2', type: 'storyboard', position: { x: 48, y: 100 },
            data: { title: '创作方案', description: '待整理分镜', revision: 1, status: 'ready', refs: [] } },
        ],
        edges: [],
      };
    }
    if (endpoint === '/tasks') return { tasks: [] };
    if (endpoint === '/task-categories') return { categories: [], projects: [], total: 0 };
    if (endpoint === '/legacy/status') return { ready: true, available: true, status: 'running', version: 'fixture' };
    if (endpoint === '/agent/status') return { ready: true, configured: true, reason: '' };
    if (endpoint === '/analysis/status' || endpoint === '/analyses') return { analyses: [] };
    if (['/hypit/health', '/hypit/status'].includes(endpoint)) return {
      ok: false, enabled: false, available: false, reason: 'Fixture 环境', code: 'E_FIXTURE' };
    if (endpoint === '/hypit/templates' || endpoint === '/hypit/providers') return { templates: [], providers: [] };
    if (endpoint === '/hypit/cost/estimate') return { items: [], total: 0, billable: false };
    if (endpoint === '/remix/audio/profiles') return { presets: [] };
    const creationLookup = /^\/creation\/generation\/requests\/([^/]+)$/.exec(endpoint);
    if (creationLookup) {
      const use = url.searchParams.get('use');
      requireValue(purposes.includes(use) && use !== 'agent', 422, 'VALIDATION', '恢复用途无效');
      if (use === 'chat') return { client_request_id: decodeURIComponent(creationLookup[1]), state: 'unknown' };
      return read(`/${use === 'image' ? 'image' : 'video'}/requests/${creationLookup[1]}`, url);
    }
    const lookup = /^\/(image|video)\/requests\/([^/]+)$/.exec(endpoint);
    if (lookup) {
      const requestId = decodeURIComponent(lookup[2]);
      const receipt = receipts.get(requestId);
      if (!receipt) return { client_request_id: requestId, state: 'unknown' };
      const job = jobs.get(receipt.job_id);
      requireValue(job.module === `${lookup[1]}_gen`, 409, 'REQUEST_CONFLICT', '请求用途不匹配');
      return { client_request_id: requestId, state: 'known', job_id: receipt.job_id, job };
    }
    const jobMatch = /^\/(?:legacy|image)\/jobs\/([^/]+)(\/log)?$/.exec(endpoint);
    if (jobMatch) {
      const job = jobs.get(decodeURIComponent(jobMatch[1]));
      requireValue(job, 404, 'JOB_MISSING', '任务不存在');
      return jobMatch[2] ? { lines: [], next: Number(url.searchParams.get('after') || 0) } : job;
    }
    return undefined;
  }

  function write(endpoint, method, body) {
    if (method === 'POST' && endpoint === '/creation/generation/capability') return capability(body);
    if (method === 'POST' && endpoint === '/creation/generation/submit') return submit(body);
    if (method === 'POST' && endpoint === '/creation/generation/chat') {
      const claims = admission(body, chatFields);
      requireValue(body.use === 'chat', 422, 'VALIDATION', '对话用途无效');
      stringField(body, 'client_request_id', 1, 100);
      requireValue(/^[A-Za-z0-9_-]{1,100}$/.test(body.client_request_id), 422, 'VALIDATION', '请求编号无效');
      optionalString(body, 'system', 16000);
      integerField(body, 'max_tokens', 2048, 1, 16384);
      const prior = chatReceipts.get(body.client_request_id);
      if (prior) return { ...prior, duplicate: true };
      current(body, claims);
      report.chats.push({ ...body });
      const response = { ok: true, reply: '本地验收回复：按阅读场景组织图书介绍。',
        provider_id: body.provider_id, model_id: body.model_id };
      chatReceipts.set(body.client_request_id, response);
      return response;
    }
    if (method === 'PUT' && endpoint === '/agent/selection/agent') {
      strictFields(body, ['session_id', 'expected_revision']);
      requireValue(body.expected_revision === revision && body.session_id === '',
        409, 'SELECTION', '会话选择修订号不匹配');
      selectedSession = body.session_id;
      revision += 1;
      return { session_id: selectedSession, revision };
    }
    fault(403, 'FIXTURE_WRITE', '写入超出 fixture 白名单');
  }
  return { hub, read, write };
}

async function run(hooks) {
  for (const field of Object.keys(pendingHooks)) {
    assert.ok(hooks[field], `P2 hook 待确认：${field}`);
  }
  for (const use of purposes.filter(item => item !== 'agent')) {
    assert.equal(typeof hooks.modelOptions[use], 'string', `P2 模型 option 待确认：${use}`);
  }
  const { chromium } = require('../desktop/electron/node_modules/playwright');
  fs.mkdirSync(evidenceRoot, { recursive: true });
  const stamp = new Date().toISOString().replace(/[:.]/g, '-');
  const runDir = fs.mkdtempSync(path.join(evidenceRoot, `${stamp}-`));
  const report = { ok: false, mode: 'local_fixture', paidCalls: 0, runDir,
    sourceHashes: Object.fromEntries(['scripts/verify_creation_workbench_p2.cjs',
      'scripts/verify_creation_workbench_p1.cjs', 'frontend/src/views/CreationWorkbenchView.vue',
      'frontend/src/components/agent/CreationGenerationPanel.vue', 'backend/jiuri/creation_generation_api.py']
      .map(filename => [filename, crypto.createHash('sha256').update(fs.readFileSync(path.join(root, filename))).digest('hex')])),
    startedAt: new Date().toISOString(), requests: [], capabilities: [], submissions: [], chats: [],
    checks: [], layouts: [], screenshots: [], blockedExternal: [], unexpected: [], fixtureErrors: [],
    pageErrors: [], failedResponses: [], httpErrors: [], expectedRejections: [], injectedResponses: [],
    contracts: { backend: 'backend/jiuri/creation_generation_api.py',
      startup: 'scripts/verify_creation_workbench_p1.cjs', hooks } };
  const fixture = makeFixture(report);
  const behavior = { nextSubmitUnknown: false, holdRecovery: false };
  let server;
  let browser;
  let page;
  const jsonResponse = (response, status, body) => {
    response.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
    response.end(JSON.stringify(body));
  };
  async function check(name, action) {
    try {
      const detail = await action();
      report.checks.push({ name, ok: true, ...(detail === undefined ? {} : { detail }) });
    } catch (error) {
      report.checks.push({ name, ok: false, error: error.message });
      throw error;
    }
  }
  try {
    const { createServer } = await import(pathToFileURL(
      path.join(root, 'frontend/node_modules/vite/dist/node/index.js')).href);
    server = await createServer({
      root: path.join(root, 'frontend'), configFile: path.join(root, 'frontend/vite.config.ts'),
      cacheDir: path.join(runDir, 'vite-cache'),
      optimizeDeps: { noDiscovery: true, include: [], entries: [] },
      server: { host: '127.0.0.1', port: 0, strictPort: false, open: false, proxy: {}, hmr: false },
      plugins: [{ name: 'creation-workbench-p2-fixture', configureServer(vite) {
        vite.middlewares.use(async (request, response, next) => {
          const url = new URL(request.url || '/', 'http://127.0.0.1');
          if (!/^\/api(?:\/|$)/.test(url.pathname)) return next();
          const method = String(request.method || 'GET').toUpperCase();
          const endpoint = url.pathname.replace(/^\/api(?:\/v1)?/, '');
          report.requests.push({ method, pathname: url.pathname, endpoint });
          try {
            if (method === 'GET' && endpoint.endsWith('/events/stream')) {
              response.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' });
              response.write(': fixture\n\n');
              return;
            }
            let result;
            const media = /^\/image\/jobs\/([^/]+)\/media\/0$/.exec(endpoint);
            if (method === 'GET' && media) {
              const job = fixture.read(`/image/jobs/${media[1]}`, url);
              assert.equal(job.module_id, 'image_gen');
              response.writeHead(200, { 'content-type': 'image/png', 'cache-control': 'no-store' });
              response.end(Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jr1sAAAAASUVORK5CYII=', 'base64'));
              return;
            }
            if (method === 'GET') {
              result = fixture.read(endpoint, url);
              if (behavior.holdRecovery && endpoint.startsWith('/creation/generation/requests/')) {
                result = { client_request_id: decodeURIComponent(endpoint.split('/').at(-1)), state: 'unknown' };
              }
            }
            else {
              let raw = '';
              for await (const chunk of request) {
                raw += chunk;
                requireValue(Buffer.byteLength(raw) <= 131072, 413, 'VALIDATION', '请求体超过上限');
              }
              let body;
              try { body = JSON.parse(raw); } catch { fault(422, 'VALIDATION', 'JSON 格式无效'); }
              result = fixture.write(endpoint, method, body);
              if (behavior.nextSubmitUnknown && endpoint === '/creation/generation/submit') {
                behavior.nextSubmitUnknown = false;
                report.injectedResponses.push({ method, endpoint, status: 504,
                  client_request_id: body.client_request_id, job_id: result.job_id });
                jsonResponse(response, 504, { detail: { code: 'E_CREATION_ENGINE_TIMEOUT',
                  message: '原请求提交状态待核对，请查询原请求', state: 'unknown' } });
                return;
              }
            }
            if (result === undefined) {
              report.unexpected.push({ method, endpoint });
              fault(404, 'FIXTURE_UNKNOWN', 'Fixture path missing');
            }
            jsonResponse(response, 200, result);
          } catch (error) {
            const rejection = { method, endpoint, code: error.code, status: error.status || 500, message: error.message };
            if (request.headers['x-p2-contract-probe'] === '1') report.expectedRejections.push(rejection);
            else report.fixtureErrors.push(rejection);
            jsonResponse(response, rejection.status, { detail: { code: error.code || 'E_FIXTURE_ASSERTION',
              message: error.message } });
          }
        });
      } }],
    });
    await server.listen();
    const origin = `http://127.0.0.1:${server.httpServer.address().port}`;
    report.origin = origin;
    const executablePath = ['C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe'].find(file => fs.existsSync(file));
    assert.ok(executablePath, '找不到系统 Chrome');
    browser = await chromium.launch({ executablePath, headless: true,
      args: ['--disable-background-networking', '--disable-component-update'] });
    const context = await browser.newContext({ viewport: viewports[1], serviceWorkers: 'block' });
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
        buildId: 'local-fixture-p2', desktop: false, frontendMode: 'dev' };
      localStorage.setItem('jiuri_creation_conversation_v1', 'false');
      localStorage.setItem('jiuri_active_workspace_v1', 'agent');
    }, { apiBaseUrl: origin });
    page = await context.newPage();
    page.setDefaultTimeout(20000);
    page.on('pageerror', error => report.pageErrors.push(error.message));
    page.on('response', response => {
      if (response.status() < 400) return;
      const endpoint = new URL(response.url()).pathname.replace(/^\/api(?:\/v1)?/, '');
      if (!report.injectedResponses.some(item => item.endpoint === endpoint && item.status === response.status())) {
        report.httpErrors.push({ endpoint, status: response.status() });
      }
    });
    page.on('requestfailed', request => {
      const error = request.failure()?.errorText;
      if (!(error === 'net::ERR_ABORTED' && /\/events\/stream/.test(request.url()))) {
        report.failedResponses.push({ url: request.url(), error });
      }
    });
    const control = name => page.getByTestId(hooks[name]);
    const purpose = page.getByTestId('creation-purpose');
    const prompt = page.getByTestId('creation-prompt');
    async function capture(name) {
      const filename = path.join(runDir, name);
      await page.screenshot({ path: filename, fullPage: true });
      report.screenshots.push(filename);
    }
    async function choose(use) {
      await purpose.selectOption(use);
      if (use !== 'agent') {
        await control('panel').waitFor();
        if (await control('model').isEnabled()) await control('model').selectOption(hooks.modelOptions[use]);
        else assert.equal(await control('model').inputValue(), hooks.modelOptions[use]);
        await page.waitForFunction(({ selector }) => {
          const element = document.querySelector(selector);
          return element && !element.disabled;
        }, { selector: '[data-testid="generation-capability"]' });
      }
    }
    await check('fixture 严格字段、签名、确认、参数与原请求恢复合同', async () => {
      async function request(endpoint, body, expectedStatus = 200) {
        const response = await fetch(`${origin}/api/v1${endpoint}`, body === undefined ? {} : {
          method: 'POST', headers: { 'content-type': 'application/json', 'x-p2-contract-probe': '1' },
          body: JSON.stringify(body),
        });
        const result = await response.json();
        assert.equal(response.status, expectedStatus, JSON.stringify(result));
        return result;
      }
      const selected = { use: 'image', provider_id: 'fixture-openai', model_id: 'fixture-image' };
      const cap = await request('/creation/generation/capability', selected);
      const claims = JSON.parse(Buffer.from(cap.capability_token.split('.')[0], 'base64url').toString('utf8'));
      assert.equal(typeof claims.snapshot_fingerprint, 'string');
      assert.equal(claims.snapshot_fingerprint.length, 64);
      assert.ok(!/"(?:api_key|ai_key|key|endpoint_snapshot)"\s*:/.test(JSON.stringify({ cap, claims })));
      const submitted = { ...selected, provider_signature: cap.provider_signature,
        capability_token: cap.capability_token, confirmed: true, prompt: 'fixture contract probe',
        output: 'D:/fixture/output/contract.png', client_request_id: 'p2_contract_image',
        size: '1024x1536', count: 1 };
      await request('/creation/generation/capability', { ...selected, endpoint_snapshot: {} }, 422);
      await request('/creation/generation/capability', { ...selected, use: 'video_i2v' }, 422);
      await request('/creation/generation/submit', { ...submitted, confirmed: false }, 422);
      await request('/creation/generation/submit', { ...submitted, count: '1' }, 422);
      await request('/creation/generation/submit', { ...submitted, duration: 6 }, 422);
      await request('/creation/generation/submit', { ...submitted, capability_token: 'invalid' }, 409);
      await request('/creation/generation/submit', { ...submitted, model_id: 'fixture-image-alt' }, 409);
      const unknown = await request('/image/requests/p2_contract_image');
      assert.equal(unknown.state, 'unknown');
      const first = await request('/creation/generation/submit', submitted);
      assert.equal(first.duplicate, false);
      const known = await request('/image/requests/p2_contract_image');
      assert.equal(known.state, 'known');
      assert.equal(known.job_id, first.job_id);
      assert.equal(known.job.module, 'image_gen');
      const job = await request(`/legacy/jobs/${first.job_id}`);
      assert.deepEqual(job.outputs, [submitted.output]);
      assert.deepEqual(await request('/creation/generation/submit', submitted), { ...first, duplicate: true });
      await request('/creation/generation/submit', { ...submitted, prompt: 'changed' }, 409);
      const videoSelection = { use: 'video_t2v', provider_id: 'fixture-video', model_id: 'MiniMax-H3-Max' };
      const videoCap = await request('/creation/generation/capability', videoSelection);
      const videoSubmit = { ...videoSelection, provider_signature: videoCap.provider_signature,
        capability_token: videoCap.capability_token, confirmed: true, prompt: 'fixture video probe',
        output: 'D:/fixture/output/contract.mp4', client_request_id: 'p2_contract_video', duration: 6 };
      await request('/creation/generation/submit', { ...videoSubmit, size: '1024x1536' }, 422);
      await request('/creation/generation/submit', { ...videoSubmit, duration: 4 }, 422);
      await request('/creation/generation/submit', { ...videoSubmit, resolution: '2K' }, 422);
      await request('/creation/generation/submit', { ...videoSubmit, use: 'video_r2v' }, 409);
      const chatSelection = { use: 'chat', provider_id: 'fixture-openai', model_id: 'fixture-chat' };
      const chatCap = await request('/creation/generation/capability', chatSelection);
      const chatSubmit = { ...chatSelection, provider_signature: chatCap.provider_signature,
        capability_token: chatCap.capability_token, confirmed: true, prompt: 'fixture chat',
        client_request_id: 'p2_contract_chat' };
      await request('/creation/generation/chat', chatSubmit);
      const chatCount = report.chats.length;
      await request('/creation/generation/chat', chatSubmit);
      assert.equal(report.chats.length, chatCount);
      assert.equal((await request('/creation/generation/requests/p2_contract_chat?use=chat')).state, 'unknown');
      return { expectedRejections: report.expectedRejections.length, lookup: ['unknown', 'known'],
        duplicate: true, job_id: first.job_id };
    });
    await check('真实应用路由、默认用途与单一提示词', async () => {
      await page.goto(origin, { waitUntil: 'load' });
      await purpose.waitFor();
      assert.equal(await page.locator('.sidebar [aria-current="page"]').getAttribute('data-view'), 'creation-home');
      assert.equal(await purpose.evaluate(element => element.tagName), 'SELECT');
      assert.equal(await purpose.inputValue(), 'agent');
      assert.deepEqual(await purpose.locator('option').evaluateAll(elements => elements.map(element => element.value)), purposes);
      assert.equal(await prompt.count(), 1);
      assert.equal(await control('panel').count(), 0);
    });
    const draft = '按图书阅读场景创作，保留封面与书名。';
    await prompt.fill(draft);
    for (const use of purposes.filter(item => item !== 'agent')) {
      await check(`${use} 模型、参数和确认提交`, async () => {
        await choose(use);
        await prompt.fill(draft);
        assert.equal(await prompt.count(), 1);
        assert.equal(await prompt.inputValue(), draft);
        const before = use === 'chat' ? report.chats.length : report.submissions.length;
        if (use !== 'chat') {
          await control('output').fill(`D:/fixture/output/p2-${use}.${use === 'image' ? 'png' : 'mp4'}`);
          if (use === 'image') {
            await control('size').selectOption('1024x1536');
            await control('count').fill('2');
          } else {
            await control('resolution').selectOption('768P');
            await control('duration').fill('6');
            await control('aspect').selectOption('9:16');
            if (use !== 'video_t2v') await control('reference').fill('D:/fixture/reference.png');
          }
        }
        await page.getByTestId('generation-loading').waitFor({ state: 'hidden' });
        await page.getByTestId('start-creation').click();
        await page.getByTestId('generation-confirmation').waitFor();
        assert.equal(await control('submit').isDisabled(), true);
        await control('confirm').check();
        const responsePromise = page.waitForResponse(response => response.request().method() === 'POST'
          && new URL(response.url()).pathname === `/api/v1/creation/generation/${use === 'chat' ? 'chat' : 'submit'}`);
        await control('submit').click();
        assert.equal((await responsePromise).status(), 200);
        await page.waitForFunction(({ selector }) => {
          const element = document.querySelector(selector);
          return Boolean(element?.textContent?.trim());
        }, { selector: `[data-testid="${typeof hooks.result === 'string' ? hooks.result : hooks.result[use]}"]` });
        const submitted = use === 'chat' ? report.chats : report.submissions;
        assert.equal(submitted.length, before + 1);
        const body = submitted.at(-1);
        assert.equal(body.use, use);
        assert.equal(body.prompt, draft);
        assert.equal(body.confirmed, true);
        assert.ok(body.capability_token);
        if (use === 'image') assert.equal(body.count, 2);
        if (use === 'chat') {
          assert.match(body.client_request_id, /^[A-Za-z0-9_-]{1,100}$/);
          assert.equal(body.max_tokens, 2048);
        }
        if (use.startsWith('video_')) {
          assert.equal(body.duration, 6);
          assert.equal(body.resolution, '768P');
          assert.equal(body.aspect, '9:16');
        }
        await capture(`${use}-result-1440x900.png`);
        assert.equal(await prompt.inputValue(), '');
        if (use !== 'chat') {
          await page.getByTestId('generation-new').waitFor();
          await page.getByTestId('generation-new').click();
        }
        return { use, model_id: body.model_id, provider_id: body.provider_id, paidCalls: 0 };
      });
    }
    await check('504 后刷新并通过 GET 恢复原任务及图片预览', async () => {
      await choose('image');
      await prompt.fill(draft);
      await control('output').fill('D:/fixture/output/p2-recovery.png');
      await page.getByTestId('start-creation').click();
      await page.getByTestId('generation-confirmation').waitFor();
      await control('confirm').check();
      const submitCount = () => report.requests.filter(item => item.method === 'POST'
        && item.endpoint === '/creation/generation/submit').length;
      const before = submitCount();
      behavior.nextSubmitUnknown = true;
      behavior.holdRecovery = true;
      const pendingResponse = page.waitForResponse(response => response.status() === 504
        && new URL(response.url()).pathname.endsWith('/creation/generation/submit'));
      await control('submit').click();
      await pendingResponse;
      await page.getByTestId('generation-error').waitFor();
      assert.match(await page.getByTestId('generation-task').innerText(), /待核对/);
      const original = report.injectedResponses.at(-1);
      await capture('image-unknown-1440x900.png');
      await page.reload({ waitUntil: 'load' });
      await choose('image');
      behavior.holdRecovery = false;
      await page.getByTestId('generation-recover').click();
      await page.getByTestId('generation-new').waitFor();
      assert.match(await page.getByTestId('generation-task').innerText(), /已完成/);
      assert.ok((await page.getByTestId('generation-task').innerText()).includes(original.job_id));
      assert.equal(submitCount(), before + 1);
      const jobResponse = await fetch(`${origin}/api/v1/legacy/jobs/${original.job_id}`);
      assert.equal(jobResponse.status, 200);
      assert.equal((await jobResponse.json()).client_request_id, original.client_request_id);
      await page.getByTestId('generation-error').waitFor({ state: 'hidden' });
      await page.getByTestId('generation-preview-0').click();
      await page.getByTestId('generation-image-preview').waitFor();
      await page.waitForFunction(() => {
        const image = document.querySelector('[data-testid="generation-image-preview"]');
        return image?.complete && image.naturalWidth > 0;
      });
      await page.getByTestId('generation-image-preview').scrollIntoViewIfNeeded();
      await capture('image-recovered-preview-1440x900.png');
      await page.getByTestId('generation-new').click();
      return { job_id: original.job_id, client_request_id: original.client_request_id,
        submissionPosts: submitCount() - before, restoredBy: 'GET', preview: 'authenticated blob' };
    });
    await check('设置页回跳与提示词保留', async () => {
      await prompt.fill(draft);
      await page.getByTestId('open-model-settings').click();
      await page.getByTestId('model-hub').waitFor();
      await capture('model-settings-1440x900.png');
      await page.locator('.sidebar [data-view="creation-home"]').click();
      assert.equal(await prompt.inputValue(), draft);
    });
    for (const viewport of viewports) {
      await page.setViewportSize(viewport);
      for (const use of purposes) {
        await check(`${use} ${viewport.width}x${viewport.height} 布局`, async () => {
          await choose(use);
          const layout = await page.evaluate(() => {
            const metrics = selector => {
              const element = document.querySelector(selector);
              assertElement(element, selector);
              return { width: element.clientWidth, scrollWidth: element.scrollWidth };
            };
            function assertElement(element, selector) {
              if (!element) throw new Error(`布局节点缺失：${selector}`);
            }
            return { viewport: { width: innerWidth, height: innerHeight },
              document: metrics('html'), content: metrics('.content-viewport'),
              workbench: metrics('[data-testid="creation-workbench"]') };
          });
          for (const region of ['document', 'content', 'workbench']) {
            assert.ok(layout[region].scrollWidth <= layout[region].width + 1, `${region} 横向溢出`);
          }
          report.layouts.push({ use, ...layout });
          await capture(`${use}-${viewport.width}x${viewport.height}.png`);
        });
      }
    }
    assert.deepEqual(report.pageErrors, []);
    assert.deepEqual(report.failedResponses, []);
    assert.deepEqual(report.httpErrors, []);
    assert.deepEqual(report.blockedExternal, []);
    assert.deepEqual(report.unexpected, []);
    assert.deepEqual(report.fixtureErrors, []);
    assert.equal(report.paidCalls, 0);
    report.ok = true;
  } catch (error) {
    report.error = error.stack || error.message;
    if (page) {
      const filename = path.join(runDir, 'failure.png');
      await page.screenshot({ path: filename, fullPage: true }).then(() => report.screenshots.push(filename)).catch(() => {});
    }
  } finally {
    if (browser) await browser.close().catch(() => {});
    if (server) await server.close().catch(() => {});
    report.finishedAt = new Date().toISOString();
    const reportPath = path.join(runDir, 'creation-workbench-p2-report.json');
    fs.writeFileSync(reportPath, `${JSON.stringify(report, null, 2)}\n`);
    console.log(JSON.stringify({ ok: report.ok, mode: report.mode, paidCalls: report.paidCalls,
      checks: report.checks.length, layouts: report.layouts.length, screenshots: report.screenshots.length, report: reportPath }));
    if (report.error) console.error(report.error);
  }
  if (!report.ok) process.exitCode = 1;
}

if (require.main === module) {
  const hooks = { ...pendingHooks, ...JSON.parse(process.env.JIURI_CREATION_P2_HOOKS || '{}') };
  run(hooks).catch(error => { console.error(error.stack || error); process.exitCode = 1; });
}

module.exports = { makeFixture, pendingHooks, purposes, run, viewports };
