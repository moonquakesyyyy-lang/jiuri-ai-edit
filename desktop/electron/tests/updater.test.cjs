'use strict';
const test = require('node:test');
const assert = require('node:assert');
const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');

const {
  createUpdater, compareVersions, parseManifest, resolveSource, listRollbackDirs, MANIFEST_SCHEMA,
} = require('../updater.cjs');

const BLOB = crypto.randomBytes(1024 * 1024 + 4321);
const SHA = crypto.createHash('sha256').update(BLOB).digest('hex');

function manifest(over = {}) {
  return { schema: MANIFEST_SCHEMA, version: '2.2.5', buildId: 'b', asset: 'JiuriAIEdit_Setup_2.2.5.exe',
    sha256: SHA, size: BLOB.length, notes: '修了点东西', ...over };
}

function tmp() { return fs.mkdtempSync(path.join(os.tmpdir(), 'jiuri-upd-')); }

/** 按 URL 表回放的假 fetch：记录每次请求的 url 与授权头，支持跳转链。 */
function chainedFetch(seen, map) {
  return async (url, init = {}) => {
    const key = String(url);
    seen.push({ url: key, auth: (init.headers && init.headers.Authorization) || '' });
    const spec = map[key];
    if (!spec) throw new Error(`未预期的请求: ${key}`);
    if (spec.redirect) {
      return new Response(null, { status: spec.status || 302, headers: { location: spec.redirect } });
    }
    return new Response(spec.body, { status: spec.status || 200 });
  };
}

/** 本机模拟发布源：/latest.json + 安装包，支持 Range。 */
async function server({ m = manifest(), blob = BLOB, ranges = true, cutAt = 0 } = {}) {
  const hits = [];
  const srv = http.createServer((req, res) => {
    const url = req.url.split('?')[0];
    hits.push({ url, range: req.headers.range || '' });
    if (url === '/latest.json') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      return res.end(JSON.stringify(m));
    }
    if (url === `/${m.asset}`) {
      const r = /bytes=(\d+)-/.exec(req.headers.range || '');
      if (r && ranges) {
        const start = Number(r[1]);
        res.writeHead(206, { 'Content-Length': blob.length - start });
        return res.end(blob.subarray(start));
      }
      if (cutAt) { // 模拟断网：发一部分就断
        res.writeHead(200, { 'Content-Length': blob.length });
        res.write(blob.subarray(0, cutAt));
        return setTimeout(() => res.destroy(), 20);
      }
      res.writeHead(200, { 'Content-Length': blob.length });
      return res.end(blob);
    }
    res.writeHead(404); res.end();
  });
  await new Promise((r) => srv.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${srv.address().port}`;
  return { base, hits, close: () => new Promise((r) => srv.close(r)) };
}

function installRoot() {
  const root = path.join(tmp(), 'J2');
  fs.mkdirSync(root);
  fs.writeFileSync(path.join(root, 'unins000.exe'), 'x');
  return root;
}

// 用独立密钥模拟 OS 加密接口，不触碰本机真实凭据。
const credentialKey = crypto.randomBytes(32);
const credentialStorage = {
  isEncryptionAvailable: () => true,
  encryptString(value) {
    const iv = crypto.randomBytes(12);
    const cipher = crypto.createCipheriv('aes-256-gcm', credentialKey, iv);
    const data = Buffer.concat([cipher.update(value, 'utf8'), cipher.final()]);
    return Buffer.concat([iv, cipher.getAuthTag(), data]);
  },
  decryptString(data) {
    const decipher = crypto.createDecipheriv('aes-256-gcm', credentialKey, data.subarray(0, 12));
    decipher.setAuthTag(data.subarray(12, 28));
    return Buffer.concat([decipher.update(data.subarray(28)), decipher.final()]).toString('utf8');
  },
};
const upgradeHooks = {
  prepareUpgrade: async () => ({backup_id: 'fixture-backup-0001', manifest_sha256: 'a'.repeat(64), verified: true}),
  cancelUpgrade: async () => {},
};

test('更新令牌加密保存、重启读取、清除，状态与文件不泄露明文', () => {
  const opts = { currentVersion: '2.2.4', repo: 'a/b', dataRoot: tmp(), credentialStorage };
  const u = createUpdater(opts);
  const secret = 'github_pat_test_secret';
  const states = [];
  u.onChange((s) => states.push(s));
  assert.equal(u.setGithubToken(secret).tokenConfigured, true);
  const file = path.join(opts.dataRoot, 'update', 'github-token.bin');
  assert.equal(fs.readFileSync(file).includes(Buffer.from(secret)), false);
  assert.equal(JSON.stringify(states).includes(secret), false);
  const restarted = createUpdater(opts);
  assert.equal(restarted.getState().tokenConfigured, true);
  assert.equal(restarted.setGithubToken('').tokenConfigured, false);
  assert.equal(fs.existsSync(file), false);
  assert.equal(createUpdater(opts).getState().tokenConfigured, false);
  for (const invalid of [null, {}, 'Bearer abc', 'abc\nsecret', 'x'.repeat(1025)]) {
    assert.throws(() => u.setGithubToken(invalid), /格式/);
  }
});

test('加密不可用拒绝明文回退，损坏凭据不阻止启动', () => {
  const dataRoot = tmp();
  const opts = { currentVersion: '2.2.4', repo: 'a/b', dataRoot };
  assert.throws(() => createUpdater(opts).setGithubToken('ghp_test'), /加密存储/);
  fs.mkdirSync(path.join(dataRoot, 'update'), { recursive: true });
  fs.writeFileSync(path.join(dataRoot, 'update', 'github-token.bin'), 'broken');
  const state = createUpdater({ ...opts, credentialStorage }).getState();
  assert.equal(state.tokenConfigured, false);
  assert.match(state.tokenMessage, /重新填写/);
});

test('私有 GitHub 发布：清单和安装包均鉴权，跳转去掉令牌，最终校验成功', async () => {
  const hits = [];
  const secret = 'github_pat_private_test';
  const fetchImpl = async (url, init) => {
    hits.push({ url, init });
    if (url.startsWith('https://api.github.com/')) {
      assert.equal(init.headers.Authorization, `Bearer ${secret}`);
      assert.equal(init.redirect, 'manual');
      if (url.endsWith('/latest')) return Response.json({ assets: [{ name: 'latest.json', id: 1 }] });
      if (url.endsWith('/tags/v2.2.5')) return Response.json({ assets: [{ name: manifest().asset, id: 2 }] });
      if (url.endsWith('/assets/1')) return new Response(null, { status: 302, headers: { location: 'https://release-assets.githubusercontent.com/manifest' } });
      if (url.endsWith('/assets/2')) return new Response(null, { status: 302, headers: { location: 'https://release-assets.githubusercontent.com/installer' } });
    }
    assert.equal(init.headers?.Authorization, undefined);
    // 跳转后仍用 manual 自己跟，才能逐跳校验主机名（旧实现写死 'error'，第二跳就断）
    assert.equal(init.redirect, 'manual');
    if (url.endsWith('/manifest')) return Response.json(manifest());
    if (url.endsWith('/installer')) return new Response(BLOB);
    throw new Error('unexpected request');
  };
  const u = createUpdater({ currentVersion: '2.2.4', repo: 'a/b', dataRoot: tmp(),
    installDir: installRoot(), isPackaged: true, credentialStorage, fetchImpl });
  u.setGithubToken(secret);
  assert.equal((await u.check({ manual: true })).status, 'ready');
  assert.equal(hits.length, 6);
  assert.equal(JSON.stringify(u.getState()).includes(secret), false);
});

for (const status of [401, 403, 404]) {
  test(`无效或无权限令牌 HTTP ${status} 给出明确提示`, async () => {
    const u = createUpdater({ currentVersion: '2.2.4', repo: 'a/b', dataRoot: tmp(),
      isPackaged: true, credentialStorage, fetchImpl: async () => new Response(null, { status }) });
    u.setGithubToken('ghp_test');
    const st = await u.check({ manual: true });
    assert.equal(st.status, 'error');
    assert.match(st.message, /令牌/);
    assert.equal(st.message.includes('ghp_test'), false);
  });
}

test('HTTP 404 要把「仓库没发过版本」也说出来，别只怪令牌', async () => {
  // GitHub 对「私有仓库看不见」和「一个正式 Release 都没有」都回 404。
  // 只提令牌会让用户反复重配凭据，而真正的原因可能是仓库压根没发布过。
  const u = createUpdater({ currentVersion: '2.2.4', repo: 'a/b', dataRoot: tmp(),
    isPackaged: true, credentialStorage, fetchImpl: async () => new Response(null, { status: 404 }) });
  u.setGithubToken('ghp_test');
  const st = await u.check({ manual: true });
  assert.equal(st.status, 'error');
  assert.match(st.message, /还没有发布过正式 Release/);
  assert.match(st.message, /令牌/);
});

test('多跳重定向要跟到底（回归 2.2.5 的「重定向已取消」）', async () => {
  // 真实链路是 api.github.com → release-assets.githubusercontent.com →
  // objects.githubusercontent.com。老实现第二跳用 redirect:'error'，一遇到第二跳就抛
  // "Redirect was cancelled"，用户只看到「重定向已取消」，永远拉不到更新。
  const seen = [];
  const fetchImpl = chainedFetch(seen, {
    'https://api.github.com/repos/a/b/releases/latest': { body: JSON.stringify({ assets: [{ name: 'latest.json', id: 1 }] }) },
    'https://api.github.com/repos/a/b/releases/assets/1': { redirect: 'https://release-assets.githubusercontent.com/hop1' },
    'https://release-assets.githubusercontent.com/hop1': { redirect: 'https://objects.githubusercontent.com/hop2', status: 307 },
    'https://objects.githubusercontent.com/hop2': { body: JSON.stringify(manifest()) },
  });
  const u = createUpdater({ currentVersion: '2.2.5', repo: 'a/b', dataRoot: tmp(),
    isPackaged: true, credentialStorage, fetchImpl });
  u.setGithubToken('ghp_test');
  const st = await u.check({ manual: true });
  assert.equal(st.status, 'up-to-date');
  assert.equal(seen.length, 4, '两跳跳转都要跟完');
  assert.match(seen[0].auth, /^Bearer /, '第一跳（api.github.com）要带令牌');
  assert.match(seen[1].auth, /^Bearer /, '取资产也要带令牌（还是 api.github.com）');
  assert.equal(seen[2].auth, '', '跳转后不带授权头');
  assert.equal(seen[3].auth, '', '第三跳也不带授权头');
});

test('跳数封顶，不会跟着无尽头跳转跑下去', async () => {
  let n = 0;
  const u = createUpdater({ currentVersion: '2.2.4', repo: 'a/b', dataRoot: tmp(),
    isPackaged: true, credentialStorage, fetchImpl: async (url) => {
      if (String(url).includes('/releases/latest')) {
        return new Response(JSON.stringify({ assets: [{ name: 'latest.json', id: 1 }] }), { status: 200 });
      }
      n += 1;
      return new Response(null, { status: 302, headers: { location: `https://cdn${n}.githubusercontent.com/x` } });
    } });
  u.setGithubToken('ghp_test');
  const st = await u.check({ manual: true });
  assert.equal(st.status, 'error');
  assert.match(st.message, /跳转次数过多/);
  assert.ok(n <= 6, `跳数应有上限，实际跳了 ${n} 次`);
});

test('拒绝把授权信息发送至不受信任的下载跳转', async () => {
  let requests = 0;
  const u = createUpdater({ currentVersion: '2.2.4', repo: 'a/b', dataRoot: tmp(),
    isPackaged: true, credentialStorage, fetchImpl: async () => {
      requests++;
      return new Response(null, { status: 302, headers: { location: 'https://evil.example/download' } });
    } });
  u.setGithubToken('ghp_test');
  assert.match((await u.check({ manual: true })).message, /不受信任/);
  assert.equal(requests, 1);
});

test('版本比较', () => {
  assert.equal(compareVersions('2.2.4', '2.2.3'), 1);
  assert.equal(compareVersions('2.10.0', '2.9.9'), 1);
  assert.equal(compareVersions('2.2.3', '2.2.3'), 0);
  assert.equal(compareVersions('2.2.3', '2.3.0'), -1);
});

test('清单校验：文件名、哈希、大小、版本都要合法', () => {
  assert.equal(parseManifest(JSON.stringify(manifest())).version, '2.2.5');
  for (const bad of [
    { schema: 'x' }, { version: '2.2' }, { asset: '../evil.exe' }, { asset: '九日.exe' },
    { asset: 'a.bat' }, { sha256: 'abc' }, { size: 10 }, { size: '1' },
  ]) assert.throws(() => parseManifest(manifest(bad)), JSON.stringify(bad));
  assert.throws(() => parseManifest('not json'), /JSON/);
});

test('更新源：GitHub 拼地址；测试覆盖只允许回环', () => {
  const s = resolveSource({ repo: 'a/b' });
  assert.equal(s.manifestUrl, 'https://github.com/a/b/releases/latest/download/latest.json');
  assert.equal(s.assetUrl(manifest()), 'https://github.com/a/b/releases/download/v2.2.5/JiuriAIEdit_Setup_2.2.5.exe');
  assert.ok(resolveSource({ repo: '' }).error);
  assert.ok(resolveSource({ repo: 'a/b;rm' }).error);
  assert.ok(resolveSource({ repo: 'a/b', env: { JIURI_UPDATE_BASE: 'http://evil.com' } }).error);
  assert.equal(resolveSource({ env: { JIURI_UPDATE_BASE: 'http://127.0.0.1:9/x/' } }).manifestUrl,
    'http://127.0.0.1:9/x/latest.json');
});

test('开发模式（未打包、无覆盖源）不检查', async () => {
  const u = createUpdater({ currentVersion: '2.2.4', repo: 'a/b', dataRoot: tmp(), isPackaged: false });
  assert.equal(u.getState().status, 'disabled');
  assert.equal((await u.check()).status, 'disabled');
});

test('有新版：下载、校验、ready；再查不重复下载', async () => {
  const s = await server();
  try {
    const dataRoot = tmp();
    const u = createUpdater({ currentVersion: '2.2.4', dataRoot, installDir: installRoot(),
      env: { JIURI_UPDATE_BASE: s.base } });
    const seen = [];
    u.onChange((st) => seen.push(st.status));
    const st = await u.check({ manual: true });
    assert.equal(st.status, 'ready', st.message);
    assert.equal(st.latest.version, '2.2.5');
    const file = path.join(dataRoot, 'update', 'JiuriAIEdit_Setup_2.2.5.exe');
    assert.deepEqual(fs.readFileSync(file), BLOB);
    assert.ok(seen.includes('downloading'));
    assert.ok(fs.existsSync(path.join(dataRoot, 'update', 'state.json')));
    const before = s.hits.length;
    await u.check();
    assert.equal(s.hits.length, before); // ready 之后不再请求
  } finally { await s.close(); }
});

test('已是最新版', async () => {
  const s = await server({ m: manifest({ version: '2.2.4' }) });
  try {
    const u = createUpdater({ currentVersion: '2.2.4', dataRoot: tmp(), installDir: installRoot(),
      env: { JIURI_UPDATE_BASE: s.base } });
    const st = await u.check({ manual: true });
    assert.equal(st.status, 'up-to-date');
    assert.match(st.message, /已经是最新版/);
  } finally { await s.close(); }
});

test('哈希不对：报错并删掉坏文件', async () => {
  const s = await server({ m: manifest({ sha256: 'a'.repeat(64) }) });
  try {
    const dataRoot = tmp();
    const u = createUpdater({ currentVersion: '2.2.4', dataRoot, installDir: installRoot(),
      env: { JIURI_UPDATE_BASE: s.base } });
    const st = await u.check();
    assert.equal(st.status, 'error');
    assert.match(st.message, /SHA256/);
    assert.deepEqual(fs.readdirSync(path.join(dataRoot, 'update')).filter((n) => /exe/.test(n)), []);
  } finally { await s.close(); }
});

test('下载中断后续传，最终文件完整', async () => {
  const cut = await server({ cutAt: 300 * 1024 });
  const dataRoot = tmp();
  const root = installRoot();
  try {
    const u = createUpdater({ currentVersion: '2.2.4', dataRoot, installDir: root,
      env: { JIURI_UPDATE_BASE: cut.base }, downloadRetryDelaysMs: [] });
    const st = await u.check();
    assert.equal(st.status, 'error');
  } finally { await cut.close(); }
  const part = path.join(dataRoot, 'update', 'JiuriAIEdit_Setup_2.2.5.exe.part');
  assert.ok(fs.statSync(part).size > 0);
  const s = await server();
  try {
    const u = createUpdater({ currentVersion: '2.2.4', dataRoot, installDir: root,
      env: { JIURI_UPDATE_BASE: s.base }, downloadRetryDelaysMs: [] });
    const st = await u.check();
    assert.equal(st.status, 'ready', st.message);
    assert.ok(s.hits.some((h) => h.range.startsWith('bytes=')));
    assert.deepEqual(fs.readFileSync(path.join(dataRoot, 'update', 'JiuriAIEdit_Setup_2.2.5.exe')), BLOB);
  } finally { await s.close(); }
});

test('自建 HTTPS 更新源：优先于 repo、免令牌直连、拒绝非 HTTPS 与跨源跳转', async () => {
  const s = resolveSource({ repo: 'a/b', baseUrl: 'https://updates.example.com/' });
  assert.equal(s.kind, 'http-base');
  assert.equal(s.label, 'updates.example.com');
  assert.equal(s.manifestUrl, 'https://updates.example.com/latest.json');
  assert.equal(s.assetUrl(manifest()), 'https://updates.example.com/JiuriAIEdit_Setup_2.2.5.exe');
  assert.equal(s.pageUrl, '');
  assert.ok(resolveSource({ baseUrl: 'http://updates.example.com' }).error);
  assert.ok(resolveSource({ baseUrl: 'https://user:pass@updates.example.com' }).error);

  // 同源下载成功，且不要求 GitHub 令牌
  const seen = [];
  const u = createUpdater({
    currentVersion: '2.2.4',
    repo: 'a/b',
    baseUrl: 'https://updates.example.com',
    dataRoot: tmp(),
    installDir: installRoot(),
    isPackaged: true,
    credentialStorage,
    fetchImpl: async (url, init = {}) => {
      seen.push({ url: String(url), auth: init.headers?.Authorization || '' });
      if (String(url).startsWith('https://updates.example.com/latest.json')) {
        return Response.json(manifest());
      }
      if (String(url) === 'https://updates.example.com/JiuriAIEdit_Setup_2.2.5.exe') {
        return new Response(BLOB, { status: 200 });
      }
      throw new Error(`unexpected ${url}`);
    },
  });
  assert.equal(u.getState().requiresToken, false);
  u.setGithubToken('ghp_should_not_be_sent');
  const st = await u.check({ manual: true });
  assert.equal(st.status, 'ready', st.message);
  assert.equal(seen.length, 2);
  assert.equal(seen.every((h) => h.auth === ''), true);

  // 跨源跳转必须被拒绝
  const evil = createUpdater({
    currentVersion: '2.2.4',
    baseUrl: 'https://updates.example.com',
    dataRoot: tmp(),
    installDir: installRoot(),
    isPackaged: true,
    manifestRetryDelaysMs: [],
    fetchImpl: async () => new Response(null, { status: 302, headers: { location: 'https://evil.example/latest.json' } }),
  });
  const bad = await evil.check({ manual: true });
  assert.equal(bad.status, 'error');
  assert.match(bad.message, /不受信任/);
});

test('断流自动退避续传：中途多次断开后自动 Range 续传并最终校验通过', async () => {
  const cut = await server({ cutAt: 300 * 1024 });
  const dataRoot = tmp();
  const root = installRoot();
  const sleeps = [];
  const messages = [];
  try {
    const u = createUpdater({
      currentVersion: '2.2.4',
      dataRoot,
      installDir: root,
      env: { JIURI_UPDATE_BASE: cut.base },
      downloadRetryDelaysMs: [1000, 2000],
      sleepImpl: async (ms) => { sleeps.push(ms); },
    });
    u.onChange((st) => { if (st.message) messages.push(st.message); });
    const st = await u.check({ manual: true });
    assert.equal(st.status, 'ready', st.message);
    assert.deepEqual(sleeps, [1000]);
    assert.ok(messages.some((msg) => /断点续传/.test(msg)));
    assert.ok(cut.hits.some((h) => h.range.startsWith('bytes=')));
    assert.deepEqual(fs.readFileSync(path.join(dataRoot, 'update', 'JiuriAIEdit_Setup_2.2.5.exe')), BLOB);
  } finally { await cut.close(); }
});

test('持续断流耗尽重试次数：报错且保留 .part 供下次续传', async () => {
  const dataRoot = tmp();
  const root = installRoot();
  let assetCalls = 0;
  const sleeps = [];
  const u = createUpdater({
    currentVersion: '2.2.4',
    baseUrl: 'https://updates.example.com',
    dataRoot,
    installDir: root,
    isPackaged: true,
    downloadRetryDelaysMs: [1000, 2000],
    sleepImpl: async (ms) => { sleeps.push(ms); },
    fetchImpl: async (url) => {
      if (String(url).includes('/latest.json')) return Response.json(manifest());
      assetCalls += 1;
      // 每次只发 64KB 就提前结束，模拟线路反复断流
      return new Response(BLOB.subarray(0, 64 * 1024), { status: assetCalls === 1 ? 200 : 206 });
    },
  });
  const st = await u.check({ manual: true });
  assert.equal(st.status, 'error');
  assert.equal(assetCalls, 3);
  assert.deepEqual(sleeps, [1000, 2000]);
  const part = path.join(dataRoot, 'update', 'JiuriAIEdit_Setup_2.2.5.exe.part');
  assert.ok(fs.existsSync(part));
  assert.ok(fs.statSync(part).size > 0);
});

test('不是安装版（没有 unins000.exe）：只提示去发布页，不下载', async () => {
  const s = await server();
  try {
    const dir = path.join(tmp(), 'portable');
    fs.mkdirSync(dir);
    const u = createUpdater({ currentVersion: '2.2.4', dataRoot: tmp(), installDir: dir,
      env: { JIURI_UPDATE_BASE: s.base } });
    const st = await u.check();
    assert.equal(st.status, 'available');
    assert.equal(st.canInstall, false);
    assert.ok(!s.hits.some((h) => h.url.endsWith('.exe')));
  } finally { await s.close(); }
});

test('安装：参数正确、记下 pending；下次启动按版本判断成没成', async () => {
  const s = await server();
  try {
    const dataRoot = tmp();
    const root = installRoot();
    const calls = [];
    const opts = { dataRoot, installDir: root, env: { JIURI_UPDATE_BASE: s.base }, pid: 4242, ...upgradeHooks,
      prepareUpgrade: async () => ({ backup_id: 'fixture-backup', manifest_sha256: 'a'.repeat(64), verified: true }),
      spawnImpl: (file, args, o) => { calls.push({ file, args, o }); return { unref() {} }; } };
    const u = createUpdater({ currentVersion: '2.2.4', ...opts });
    await assert.rejects(() => u.launchInstaller(), /还没下载好/);
    await u.check();
    await u.launchInstaller();
    assert.ok(!calls[0].args.some((a) => a.startsWith('/JIURIDATADIR=')));
    assert.equal(calls.length, 1);
    assert.ok(calls[0].file.endsWith('JiuriAIEdit_Setup_2.2.5.exe'));
    for (const a of ['/SILENT', '/SUPPRESSMSGBOXES', '/NORESTART', `/DIR=${root}`, '/JIURIWAITPID=4242', '/JIURIRELAUNCH=1']) {
      assert.ok(calls[0].args.includes(a), a);
    }
    assert.equal(calls[0].o.detached, true);
    // 安装器的当前目录不能落在安装目录里，否则改名安装目录会 EBUSY
    assert.equal(calls[0].o.cwd, path.join(dataRoot, 'update'));
    assert.ok(path.relative(root, calls[0].o.cwd).startsWith('..'));

    // 失败：重启后还是旧版本
    const failed = createUpdater({ currentVersion: '2.2.4', ...opts }).consumePendingResult();
    assert.equal(failed.ok, false);
    assert.match(failed.message, /没有装上/);
    assert.equal(createUpdater({ currentVersion: '2.2.4', ...opts }).consumePendingResult(), null);

    // 成功：版本到了，安装包删掉
    await u.check();
    await u.launchInstaller();
    const ok = createUpdater({ currentVersion: '2.2.5', ...opts }).consumePendingResult();
    assert.equal(ok.ok, true);
    assert.ok(!fs.existsSync(path.join(dataRoot, 'update', 'JiuriAIEdit_Setup_2.2.5.exe')));
  } finally { await s.close(); }
});

test('安装器起不来（被拦截）：报错、不留 pending、仍可重试；--data-dir 透传给重开', async () => {
  const { EventEmitter } = require('node:events');
  const s = await server();
  try {
    const dataRoot = tmp();
    let mode = 'fail';
    const calls = [];
    const u = createUpdater({ currentVersion: '2.2.4', dataRoot, installDir: installRoot(), relaunchDataDir: 'E:\\我的 数据',
      env: { JIURI_UPDATE_BASE: s.base }, ...upgradeHooks,
      prepareUpgrade: async () => ({ backup_id: 'fixture-backup', manifest_sha256: 'b'.repeat(64), verified: true }),
      spawnImpl: (file, args) => {
        calls.push(args);
        const child = new EventEmitter();
        child.unref = () => {};
        setImmediate(() => (mode === 'fail' ? child.emit('error', new Error('spawn EACCES')) : child.emit('spawn')));
        return child;
      } });
    await u.check();
    await assert.rejects(() => u.launchInstaller(), /安装程序没能启动：spawn EACCES/);
    assert.ok(!fs.existsSync(path.join(dataRoot, 'upgrade-pending.json')));
    assert.equal(u.getState().status, 'ready');
    assert.ok(!fs.existsSync(path.join(dataRoot, 'update', 'pending.json')));
    mode = 'ok';
    assert.equal(await u.launchInstaller(), true);
    assert.equal(u.getState().status, 'installing');
    assert.ok(calls[1].includes('/JIURIDATADIR=E:\\我的 数据'));
  } finally { await s.close(); }
});

test('数据目录在安装目录里：安装包、日志、当前目录都挪到安装目录外', async () => {
  const s = await server();
  try {
    const root = installRoot();
    const dataRoot = path.join(root, 'data');
    const stagingDir = path.join(tmp(), 'staging');
    const calls = [];
    const u = createUpdater({ currentVersion: '2.2.4', dataRoot, installDir: root, stagingDir,
      env: { JIURI_UPDATE_BASE: s.base },
      ...upgradeHooks,
      prepareUpgrade: async () => ({ backup_id: 'fixture-backup', manifest_sha256: 'c'.repeat(64), verified: true }),
      spawnImpl: (file, args, o) => { calls.push({ file, args, o }); return null; } });
    await u.check();
    await u.launchInstaller();
    const { file, args, o } = calls[0];
    for (const p of [file, o.cwd, args.find((a) => a.startsWith('/LOG=')).slice(5)]) {
      assert.ok(path.relative(root, p).startsWith('..'), `${p} 在安装目录里`);
    }
    assert.ok(fs.existsSync(file));
    // 下次启动（失败）：外面那份副本删掉，数据目录里的原件留着以便重试
    const pending = JSON.parse(fs.readFileSync(path.join(dataRoot, 'update', 'pending.json'), 'utf8'));
    assert.equal(pending.installer, file);
    const u2 = createUpdater({ currentVersion: '2.2.4', dataRoot, installDir: root, stagingDir, env: { JIURI_UPDATE_BASE: s.base }, ...upgradeHooks });
    const r = u2.consumePendingResult();
    assert.equal(r.ok, false);
    assert.ok(r.message.includes(path.join(stagingDir, 'install.log')));
    assert.ok(!fs.existsSync(file));
    assert.ok(fs.readdirSync(path.join(dataRoot, 'update')).some((n) => n.endsWith('.exe')));
  } finally { await s.close(); }
});

test('升级备份失败时不启动安装器、不写恢复标记', async () => {
  const s = await server();
  try {
    const dataRoot = tmp();
    const calls = [];
    const u = createUpdater({ currentVersion: '2.2.4', dataRoot, installDir: installRoot(),
      env: { JIURI_UPDATE_BASE: s.base }, ...upgradeHooks,
      prepareUpgrade: async () => { throw new Error('受控备份失败'); },
      spawnImpl: (...args) => { calls.push(args); return null; } });
    await u.check();
    await assert.rejects(() => u.launchInstaller(), /受控备份失败/);
    assert.equal(calls.length, 0);
    assert.ok(!fs.existsSync(path.join(dataRoot, 'upgrade-pending.json')));
    assert.equal(u.getState().status, 'ready');
  } finally { await s.close(); }
});

test('安装包暂存复制失败：取消升级准备、清掉恢复标记并允许重试', async () => {
  const s = await server();
  try {
    const root = installRoot();
    const dataRoot = path.join(root, 'data');
    const stagingDir = path.join(tmp(), 'staging-is-a-file');
    fs.writeFileSync(stagingDir, 'not a directory');
    let cancelled = 0;
    const u = createUpdater({
      currentVersion: '2.2.4', dataRoot, installDir: root, stagingDir,
      env: { JIURI_UPDATE_BASE: s.base },
      prepareUpgrade: async () => ({
        backup_id: 'fixture-backup-staging', manifest_sha256: 'd'.repeat(64), verified: true,
      }),
      cancelUpgrade: async () => { cancelled += 1; },
      spawnImpl: () => { throw new Error('暂存失败时不应启动安装器'); },
    });
    await u.check();
    await assert.rejects(() => u.launchInstaller(), /EEXIST|ENOTDIR/);
    assert.equal(cancelled, 1);
    assert.ok(!fs.existsSync(path.join(dataRoot, 'upgrade-pending.json')));
    assert.ok(!fs.existsSync(path.join(dataRoot, 'update', 'pending.json')));
    assert.equal(u.getState().status, 'ready');
  } finally { await s.close(); }
});

test('恢复标记按 Windows 路径大小写归一读取', () => {
  const dataRoot = tmp();
  fs.writeFileSync(path.join(dataRoot, 'upgrade-pending.json'), JSON.stringify({
    backup_id: 'fixture-backup', manifest_sha256: 'a'.repeat(64),
    data_root: dataRoot.toUpperCase(), from: '2.2.4', to: '2.2.5', attempted: false,
  }));
  const u = createUpdater({ currentVersion: '2.2.4', repo: 'a/b', dataRoot });
  assert.deepEqual(u.recoveryInfo(), { backupId: 'fixture-backup', targetVersion: '2.2.5' });
});

test('回滚目录：只删本程序留下的、保留最新一份', async () => {
  const root = installRoot();
  const parent = path.dirname(root);
  const mk = (name, withExe, ageMs) => {
    const d = path.join(parent, name);
    fs.mkdirSync(d);
    if (withExe) fs.writeFileSync(path.join(d, 'jiuri-shell.exe'), 'x');
    const t = new Date(Date.now() - ageMs);
    fs.utimesSync(d, t, t);
    return d;
  };
  const newest = mk('J2.rollback-aaaaaaaaaaaa', true, 1000);
  const older = mk('J2.rollback-bbbbbbbbbbbb', true, 5000);
  const foreign = mk('J2.rollback-cccccccccccc', false, 9000); // 没有我们的 exe：不动
  const odd = mk('J2.rollback-xyz', true, 9000); // 名字不对：不动
  const saved = mk('J2.saved-dddddddddddd', true, 9000); // 失败保留树：不动
  // 上次没删干净、只剩 resources/app.asar 的半截目录：哪怕最新也要删
  const partial = mk('J2.rollback-eeeeeeeeeeee', false, 10);
  fs.mkdirSync(path.join(partial, 'resources'));
  fs.writeFileSync(path.join(partial, 'resources', 'app.asar'), 'x');
  assert.deepEqual(listRollbackDirs(root).map((d) => d.path), [newest, older, partial]);
  const u = createUpdater({ currentVersion: '2.2.4', dataRoot: tmp(), installDir: root, isPackaged: true, repo: 'a/b' });
  assert.deepEqual(await u.pruneRollbacks(), [older, partial]);
  for (const d of [newest, foreign, odd, saved]) assert.ok(fs.existsSync(d), d);
  assert.ok(!fs.existsSync(older));
  assert.ok(!fs.existsSync(partial));
});
