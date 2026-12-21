'use strict';
/**
 * 自动更新：从 GitHub Releases 拉取新版安装包，校验后静默覆盖安装。
 *
 * 流程：
 *   1. 取 https://github.com/<repo>/releases/latest/download/latest.json（发布脚本生成）；
 *   2. 版本比当前新 → 在后台下载 releases/download/v<版本>/<asset>，支持断点续传；
 *   3. 大小 + SHA256 与 latest.json 一致才算下载完成；
 *   4. 用户点「重启并更新」→ 记下 pending.json，带 /JIURIWAITPID 拉起安装器，壳正常退出；
 *      安装器等本进程退出后安装，装完（或失败回滚后）把程序重新打开；
 *   5. 下次启动读 pending.json，告诉用户更新成没成，并清掉多余的旧版回滚目录。
 *
 * 信任边界：
 *   - 只从配置的 repo 取；安装包 URL 由 repo + 版本 + 文件名拼出，不信任清单里给的任意 URL；
 *   - 文件名只允许 ASCII（安装器在中文路径下会直接退出 1，实测过）；
 *   - 没有代码签名，完整性靠 GitHub 账号 + latest.json 里的 SHA256。
 *   - JIURI_UPDATE_BASE 只接受回环地址，仅供本机验收模拟发布源。
 *
 * 本模块不 require('electron')：fetch / spawn / 时钟全部注入，便于 node --test。
 */
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const MANIFEST_SCHEMA = 'jiuri-update/1';
const CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000;
const FIRST_CHECK_DELAY_MS = 20 * 1000;
const PRUNE_DELAY_MS = 60 * 1000;
const MANIFEST_TIMEOUT_MS = 20 * 1000;
/** 两次数据块之间最长等待：网速再慢也该在 60s 内来一块 */
const STALL_TIMEOUT_MS = 60 * 1000;
const PROGRESS_INTERVAL_MS = 500;
const KEEP_ROLLBACKS = 1;
const DEFAULT_MANIFEST_RETRY_DELAYS_MS = [2000, 4000];
const DEFAULT_DOWNLOAD_RETRY_DELAYS_MS = [3000, 6000, 12000, 20000];
const RETRYABLE_HTTP_STATUS = new Set([408, 429, 500, 502, 503, 504]);

function nonRetryable(message) {
  const err = new Error(message);
  err.retryable = false;
  return err;
}

const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const VERSION_RE = /^\d+\.\d+\.\d+$/;
const ASSET_RE = /^[A-Za-z0-9._-]+\.exe$/;
const SHA_RE = /^[0-9a-f]{64}$/;

function compareVersions(a, b) {
  const pa = String(a).split('.').map((n) => parseInt(n, 10) || 0);
  const pb = String(b).split('.').map((n) => parseInt(n, 10) || 0);
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const d = (pa[i] || 0) - (pb[i] || 0);
    if (d) return d > 0 ? 1 : -1;
  }
  return 0;
}

/** 校验 latest.json；不合格直接抛错，不做「尽量用」。 */
function parseManifest(raw) {
  let m = raw;
  if (typeof raw === 'string') {
    try { m = JSON.parse(raw); } catch { throw new Error('更新清单不是合法 JSON'); }
  }
  if (!m || typeof m !== 'object') throw new Error('更新清单为空');
  if (m.schema !== MANIFEST_SCHEMA) throw new Error(`更新清单格式不认识：${String(m.schema).slice(0, 40)}`);
  if (!VERSION_RE.test(m.version || '')) throw new Error('更新清单版本号不合法');
  if (!ASSET_RE.test(m.asset || '')) throw new Error('更新清单安装包文件名不合法');
  if (!SHA_RE.test(m.sha256 || '')) throw new Error('更新清单 SHA256 不合法');
  if (!Number.isSafeInteger(m.size) || m.size < 1024 * 1024 || m.size > 4 * 1024 ** 3) {
    throw new Error('更新清单安装包大小不合法');
  }
  return {
    version: m.version,
    buildId: typeof m.buildId === 'string' ? m.buildId.slice(0, 80) : '',
    asset: m.asset,
    sha256: m.sha256,
    size: m.size,
    notes: typeof m.notes === 'string' ? m.notes.slice(0, 4000) : '',
    publishedAt: typeof m.publishedAt === 'string' ? m.publishedAt.slice(0, 40) : '',
  };
}

/** 更新源：优先回环测试覆盖（仅验收用），其次自建 HTTPS 源，最后回退 GitHub repo。 */
function resolveSource({ repo, baseUrl = '', env = {} }) {
  const override = env.JIURI_UPDATE_BASE;
  if (override) {
    let u;
    try { u = new URL(override); } catch { return { error: 'JIURI_UPDATE_BASE 不是合法地址' }; }
    if (!['http:', 'https:'].includes(u.protocol) || !['127.0.0.1', 'localhost', '[::1]'].includes(u.hostname)) {
      return { error: 'JIURI_UPDATE_BASE 只允许本机回环地址' };
    }
    const base = override.replace(/\/+$/, '');
    return {
      kind: 'local-override',
      origin: u.origin,
      label: base,
      manifestUrl: `${base}/latest.json`,
      assetUrl: (m) => `${base}/${m.asset}`,
      pageUrl: '',
    };
  }
  const cleanBase = typeof baseUrl === 'string' ? baseUrl.trim() : '';
  if (cleanBase) {
    let u;
    try { u = new URL(cleanBase); } catch { return { error: '自建更新源地址不合法' }; }
    if (u.protocol !== 'https:' || u.username || u.password || u.search || u.hash) {
      return { error: '自建更新源必须为合法 HTTPS 地址' };
    }
    const base = cleanBase.replace(/\/+$/, '');
    const pathname = u.pathname.replace(/\/+$/, '');
    return {
      kind: 'http-base',
      origin: u.origin,
      label: `${u.host}${pathname}`,
      manifestUrl: `${base}/latest.json`,
      assetUrl: (m) => `${base}/${m.asset}`,
      pageUrl: '',
    };
  }
  if (!repo || !REPO_RE.test(repo)) return { error: '没有配置更新源' };
  return {
    kind: 'github',
    origin: 'https://github.com',
    label: `github.com/${repo}`,
    manifestUrl: `https://github.com/${repo}/releases/latest/download/latest.json`,
    assetUrl: (m) => `https://github.com/${repo}/releases/download/v${m.version}/${m.asset}`,
    pageUrl: `https://github.com/${repo}/releases/latest`,
  };
}

function readJson(file) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); } catch { return null; }
}

function writeJson(file, value) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(value, null, 2), 'utf8');
  fs.renameSync(tmp, file);
}

async function hashFile(file) {
  const h = crypto.createHash('sha256');
  await new Promise((resolve, reject) => {
    fs.createReadStream(file).on('data', (c) => h.update(c)).on('end', resolve).on('error', reject);
  });
  return h;
}

/**
 * 删目录必须用 original-fs：Electron 打过补丁的 fs 把 .asar 文件当目录，
 * rm 递归删到 resources/app.asar 时去 rmdir 它，报 EBUSY，留下只剩 app.asar 的半截目录（实测）。
 * 纯 node（单测）里没有 original-fs，退回 node:fs。
 */
const rawFs = (() => { try { return require('original-fs'); } catch { return fs; } })();

/** child 是否就是 parent 或在它里面（Windows 下不分大小写）。 */
function isInside(child, parent) {
  if (!child || !parent) return false;
  const norm = (p) => (process.platform === 'win32' ? path.resolve(p).toLowerCase() : path.resolve(p));
  const rel = path.relative(norm(parent), norm(child));
  return rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel));
}

/**
 * 只删本程序安装器留下的 `<安装目录>.rollback-<12位hex>`：
 * complete = 有 jiuri-shell.exe 的完整旧版；partial = 上次没删干净、只剩 resources/app.asar 的半截目录。
 */
function listRollbackDirs(installDir) {
  const parent = path.dirname(installDir);
  const prefix = `${path.basename(installDir)}.rollback-`;
  let entries = [];
  try { entries = rawFs.readdirSync(parent, { withFileTypes: true }); } catch { return []; }
  const out = [];
  for (const d of entries) {
    if (!d.isDirectory() || d.isSymbolicLink()) continue;
    if (!d.name.startsWith(prefix) || !/^[0-9a-f]{12}$/.test(d.name.slice(prefix.length))) continue;
    const full = path.join(parent, d.name);
    const complete = rawFs.existsSync(path.join(full, 'jiuri-shell.exe'));
    if (!complete && !rawFs.existsSync(path.join(full, 'resources', 'app.asar'))) continue;
    let mtime = 0;
    try { mtime = rawFs.statSync(full).mtimeMs; } catch { continue; }
    out.push({ path: full, mtime, complete });
  }
  // 完整的排前面（按新旧），半截的永远在保留名额之外
  return out.sort((a, b) => (b.complete - a.complete) || (b.mtime - a.mtime));
}

function createUpdater(opts) {
  const {
    currentVersion, repo = '', baseUrl = '', dataRoot, installDir = '', isPackaged = false,
    env = {}, pid = process.pid, relaunchDataDir = '', credentialStorage = null,
    prepareUpgrade = null,
    cancelUpgrade = null,
    stagingDir = path.join(require('node:os').tmpdir(), 'JiuriAIEdit-update'),
    fetchImpl = (...a) => fetch(...a),
    spawnImpl = (...a) => require('node:child_process').spawn(...a),
    log = () => {},
    setTimer = setTimeout, setRepeat = setInterval, now = () => Date.now(),
    manifestRetryDelaysMs = DEFAULT_MANIFEST_RETRY_DELAYS_MS,
    downloadRetryDelaysMs = DEFAULT_DOWNLOAD_RETRY_DELAYS_MS,
    sleepImpl = null,
  } = opts;

  const sleep = sleepImpl || ((ms) => new Promise((resolve) => {
    const t = setTimer(resolve, ms);
    if (t && typeof t.unref === 'function') t.unref();
  }));

  const dir = path.join(dataRoot, 'update');
  const statePath = path.join(dir, 'state.json');
  const pendingPath = path.join(dir, 'pending.json');
  const installLogPath = path.join(dir, 'install.log');
  const source = resolveSource({ repo, baseUrl, env });
  const canInstall = !!(installDir && (isPackaged || env.JIURI_UPDATE_BASE)
    && fs.existsSync(path.join(installDir, 'unins000.exe')));
  const disabled = env.JIURI_UPDATE_DISABLE === '1' || !!source.error
    || (!isPackaged && !env.JIURI_UPDATE_BASE);

  const tokenPath = path.join(dir, 'github-token.bin');
  let githubToken = '';
  let tokenMessage = '';
  try {
    if (fs.existsSync(tokenPath)) {
      if (!credentialStorage?.isEncryptionAvailable()) throw new Error('locked');
      githubToken = credentialStorage.decryptString(fs.readFileSync(tokenPath));
    }
  } catch { tokenMessage = '本机保存的令牌无法解密，请重新填写'; }

  const listeners = new Set();
  let state = {
    status: disabled ? 'disabled' : 'idle',
    current: currentVersion,
    source: source.label || '',
    requiresToken: source.kind === 'github',
    canInstall,
    pageAvailable: !!source.pageUrl,
    latest: null,
    received: 0,
    total: 0,
    message: disabled ? (source.error || (env.JIURI_UPDATE_DISABLE === '1' ? '已关闭自动更新' : '开发模式不检查更新')) : '',
    checkedAt: (readJson(statePath) || {}).lastCheckAt || 0,
    lastResult: null,
    tokenConfigured: !!githubToken,
    tokenStorageAvailable: !!credentialStorage?.isEncryptionAvailable(),
    tokenMessage,
  };
  let busy = null;
  let lastProgressEmit = 0;

  function set(patch) {
    state = { ...state, ...patch };
    for (const cb of listeners) {
      try { cb(getState()); } catch { /* 监听方异常不影响更新 */ }
    }
  }
  function getState() { return { ...state, latest: state.latest ? { ...state.latest } : null }; }
  function installerPath(m) { return path.join(dir, m.asset); }

  function setGithubToken(value) {
    if (busy) throw new Error('正在检查或下载更新，请稍后再修改令牌');
    if (typeof value !== 'string' || value.length > 1024) throw new Error('令牌格式不正确');
    const next = value.trim();
    if (next && !/^[A-Za-z0-9_]+$/.test(next)) throw new Error('令牌格式不正确，请只粘贴令牌本身');
    if (next) {
      if (!credentialStorage?.isEncryptionAvailable()) throw new Error('本机加密存储不可用，未保存令牌');
      fs.mkdirSync(dir, { recursive: true });
      const temporary = `${tokenPath}.tmp`;
      fs.writeFileSync(temporary, credentialStorage.encryptString(next));
      fs.renameSync(temporary, tokenPath);
    } else {
      fs.rmSync(tokenPath, { force: true });
    }
    githubToken = next;
    set({ tokenConfigured: !!next, tokenMessage: '' });
    return getState();
  }

  // 令牌只发给固定 GitHub API；跳转后的下载不带任何授权头，且每一跳都必须落在
  // GitHub 的下载域上。
  //
  // 跳转可能是**多跳**（api.github.com → release-assets.githubusercontent.com →
  // objects.githubusercontent.com …），只跟一跳就会在第二跳上直接失败。实测 2.2.5
  // 里客户端就卡在这里：`redirect: 'error'` 的第二跳一遇到重定向就抛
  // "Redirect was cancelled"，检查更新报「重定向已取消」。所以这里自己按跳走，
  // 每跳都重新校验主机名，跳数封顶。
  const MAX_REDIRECTS = 5;
  const REDIRECT_STATUS = new Set([301, 302, 303, 307, 308]);
  async function githubRequest(url, init = {}, binary = false) {
    let target = url;
    for (let hop = 0; hop <= MAX_REDIRECTS; hop += 1) {
      const headers = hop === 0
        ? {
          ...init.headers,
          Accept: binary ? 'application/octet-stream' : 'application/vnd.github+json',
          Authorization: `Bearer ${githubToken}`, 'X-GitHub-Api-Version': '2022-11-28',
        }
        // 第二跳开始只去 GitHub 的下载域，不许带授权头
        : { ...init.headers };
      const res = await fetchImpl(target, { ...init, redirect: 'manual', headers });
      if (res.status === 401 || res.status === 403) throw nonRetryable('GitHub 令牌无效、已过期或没有更新仓库的读取权限');
      // GitHub 对「私有仓库看不见」和「仓库里没有任何正式 Release」都回 404，光说令牌会
      // 把人带偏：仓库一个版本都没发过时，令牌再对也永远是 404。两种原因一起说。
      if (res.status === 404) throw nonRetryable(
        '找不到更新版本：更新仓库里还没有发布过正式 Release，或令牌看不到这个仓库');
      if (!REDIRECT_STATUS.has(res.status)) return res;
      const location = res.headers.get('location');
      if (!location) throw nonRetryable('GitHub 下载跳转缺少目标地址');
      const next = new URL(location, target);
      if (next.protocol !== 'https:' || next.username || next.password
          || !next.hostname.endsWith('.githubusercontent.com')) {
        throw nonRetryable('GitHub 下载跳转地址不受信任');
      }
      if (res.body) { try { await res.body.cancel(); } catch { /* 跳转响应体无所谓 */ } }
      target = next.href;
    }
    throw nonRetryable('更新下载跳转次数过多');
  }

  function useGithubApi() {
    return source.kind === 'github' && !!githubToken;
  }

  /** 自建 HTTPS 源直连请求：同源跳转校验，防止清单或下载被重定向至非信任域。 */
  async function directRequest(url, init = {}) {
    if (source.kind !== 'http-base') {
      return fetchImpl(url, init);
    }
    let target = url;
    for (let hop = 0; hop <= MAX_REDIRECTS; hop += 1) {
      const res = await fetchImpl(target, { ...init, redirect: 'manual' });
      if (!REDIRECT_STATUS.has(res.status)) return res;
      const location = res.headers.get('location');
      if (!location) throw nonRetryable('更新源跳转缺少目标地址');
      const next = new URL(location, target);
      if (next.protocol !== 'https:' || next.username || next.password || next.origin !== source.origin) {
        throw nonRetryable('更新源跳转地址不受信任');
      }
      if (res.body) { try { await res.body.cancel(); } catch { /* 跳转响应体无所谓 */ } }
      target = next.href;
    }
    throw nonRetryable('更新源跳转次数过多');
  }

  async function githubAsset(version, name, init = {}) {
    const endpoint = `https://api.github.com/repos/${repo}/releases/${version ? `tags/v${version}` : 'latest'}`;
    const release = await githubRequest(endpoint, { signal: init.signal });
    if (!release.ok) {
      const err = new Error(`读取 GitHub 发布信息失败 HTTP ${release.status}`);
      err.retryable = RETRYABLE_HTTP_STATUS.has(release.status);
      throw err;
    }
    const data = await release.json();
    const asset = data.assets?.find((item) => item.name === name && Number.isSafeInteger(item.id) && item.id > 0);
    if (!asset) throw nonRetryable('GitHub 发布中没有所需的更新文件');
    return githubRequest(`https://api.github.com/repos/${repo}/releases/assets/${asset.id}`, init, true);
  }

  async function fetchManifestOnce() {
    if (useGithubApi()) {
      const res = await githubAsset('', 'latest.json', { signal: AbortSignal.timeout(MANIFEST_TIMEOUT_MS) });
      if (!res.ok) {
        const err = new Error(`读取更新清单失败 HTTP ${res.status}`);
        err.retryable = RETRYABLE_HTTP_STATUS.has(res.status);
        throw err;
      }
      try { return parseManifest(await res.text()); } catch (err) { err.retryable = false; throw err; }
    }
    const res = await directRequest(`${source.manifestUrl}?t=${now()}`, {
      signal: AbortSignal.timeout(MANIFEST_TIMEOUT_MS),
      headers: { 'Cache-Control': 'no-cache' },
    });
    if (res.status === 404) throw nonRetryable('更新源上还没有发布版本');
    if (!res.ok) {
      const err = new Error(`读取更新清单失败 HTTP ${res.status}`);
      err.retryable = RETRYABLE_HTTP_STATUS.has(res.status);
      throw err;
    }
    try { return parseManifest(await res.text()); } catch (err) { err.retryable = false; throw err; }
  }

  async function fetchManifest() {
    const delays = Array.isArray(manifestRetryDelaysMs) ? manifestRetryDelaysMs : [];
    for (let attempt = 0; ; attempt += 1) {
      try {
        return await fetchManifestOnce();
      } catch (err) {
        if (err && err.retryable === false) throw err;
        if (attempt >= delays.length) throw err;
        const delay = delays[attempt];
        log(`[update] 读取更新清单遇到网络波动，${delay}ms 后第 ${attempt + 1}/${delays.length} 次重试: ${err.message || err}`);
        await sleep(delay);
      }
    }
  }

  /** 单次下载尝试：从已有 <asset>.part 续传；网络中断保留 .part 以便外层自动重试。 */
  async function downloadOnce(m, final, part) {
    let offset = 0;
    try { offset = fs.statSync(part).size; } catch { offset = 0; }
    if (offset >= m.size) { fs.rmSync(part, { force: true }); offset = 0; }

    const controller = new AbortController();
    let stall = null;
    const kick = () => {
      if (stall) clearTimeout(stall);
      stall = setTimeout(() => controller.abort(), STALL_TIMEOUT_MS);
      if (typeof stall.unref === 'function') stall.unref();
    };
    kick();
    const headers = offset > 0 ? { Range: `bytes=${offset}-` } : {};
    let res;
    try {
      res = useGithubApi()
        ? await githubAsset(m.version, m.asset, { headers, signal: controller.signal })
        : await directRequest(source.assetUrl(m), { headers, signal: controller.signal });
    } catch (err) {
      clearTimeout(stall);
      throw err;
    }
    if (offset > 0 && res.status === 416) {
      clearTimeout(stall);
      fs.rmSync(part, { force: true });
      throw new Error('续传偏移与服务器不一致，准备重新下载');
    }
    if (offset > 0 && res.status === 200) offset = 0; // 服务器不支持续传：从头来
    else if (offset > 0 && res.status !== 206) {
      clearTimeout(stall);
      const err = new Error(`下载安装包失败 HTTP ${res.status}`);
      err.retryable = RETRYABLE_HTTP_STATUS.has(res.status);
      throw err;
    }
    if (offset === 0 && res.status !== 200) {
      clearTimeout(stall);
      const err = new Error(`下载安装包失败 HTTP ${res.status}`);
      err.retryable = RETRYABLE_HTTP_STATUS.has(res.status);
      throw err;
    }

    const hash = offset > 0 ? await hashFile(part) : crypto.createHash('sha256');
    const out = fs.openSync(part, offset > 0 ? 'a' : 'w');
    let received = offset;
    set({ status: 'downloading', received, total: m.size, message: '' });
    try {
      const reader = res.body.getReader();
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        kick();
        const buf = Buffer.from(value.buffer, value.byteOffset, value.byteLength);
        fs.writeSync(out, buf);
        hash.update(buf);
        received += buf.length;
        if (received > m.size) {
          fs.rmSync(part, { force: true });
          throw nonRetryable('下载的安装包比清单写的大');
        }
        if (now() - lastProgressEmit >= PROGRESS_INTERVAL_MS) {
          lastProgressEmit = now();
          set({ received });
        }
      }
    } finally {
      clearTimeout(stall);
      fs.closeSync(out);
    }
    if (received !== m.size) throw new Error(`安装包没下载完整（${received}/${m.size} 字节），下次会接着下`);
    if (hash.digest('hex') !== m.sha256) {
      fs.rmSync(part, { force: true });
      throw nonRetryable('安装包校验不通过（SHA256 不一致），已删除，下次重新下载');
    }
    fs.renameSync(part, final);
    return final;
  }

  /** 下载到 <asset>.part，断点续传 + 断流自动退避重试；大小和 SHA256 都对才改名成正式文件。 */
  async function download(m) {
    const final = installerPath(m);
    if (fs.existsSync(final)) {
      const h = await hashFile(final);
      if (h.digest('hex') === m.sha256) return final;
      fs.rmSync(final, { force: true });
    }
    fs.mkdirSync(dir, { recursive: true });
    // 只留当前要装的这一个，别的旧安装包删掉
    for (const name of fs.readdirSync(dir)) {
      if (/\.exe(\.part)?$/i.test(name) && name !== m.asset && name !== `${m.asset}.part`) {
        fs.rmSync(path.join(dir, name), { force: true });
      }
    }
    const part = `${final}.part`;
    const delays = Array.isArray(downloadRetryDelaysMs) ? downloadRetryDelaysMs : [];
    for (let attempt = 0; ; attempt += 1) {
      try {
        return await downloadOnce(m, final, part);
      } catch (err) {
        if (err && err.retryable === false) throw err;
        if (attempt >= delays.length) throw err;
        const delay = delays[attempt];
        let partSize = 0;
        try { partSize = fs.statSync(part).size; } catch { partSize = 0; }
        const sec = Math.max(1, Math.round(delay / 1000));
        const reason = err && err.name === 'AbortError' ? '连接超时' : (err && err.message) || String(err);
        log(`[update] 下载中断（${reason}），已保存 ${partSize}/${m.size} 字节，${delay}ms 后第 ${attempt + 1}/${delays.length} 次断点续传`);
        set({
          status: 'downloading',
          received: partSize,
          total: m.size,
          message: `网络波动，${sec} 秒后第 ${attempt + 1}/${delays.length} 次断点续传…`,
        });
        await sleep(delay);
      }
    }
  }

  async function runCheck({ manual }) {
    set({ status: 'checking', message: '' });
    const m = await fetchManifest();
    const checkedAt = now();
    try { writeJson(statePath, { lastCheckAt: checkedAt }); } catch { /* 记不下次数不影响 */ }
    if (compareVersions(m.version, currentVersion) <= 0) {
      set({ status: 'up-to-date', latest: m, checkedAt, message: manual ? `已经是最新版（${currentVersion}）` : '' });
      return getState();
    }
    log(`[update] 发现新版本 ${m.version}（当前 ${currentVersion}）`);
    if (!canInstall) {
      set({ status: 'available', latest: m, checkedAt,
        message: '这份程序不是用安装包装的，没法自动更新，请到发布页下载新版安装包' });
      return getState();
    }
    set({ status: 'available', latest: m, checkedAt, received: 0, total: m.size });
    await download(m);
    log(`[update] 新版本 ${m.version} 已下载并校验`);
    set({ status: 'ready', received: m.size, total: m.size, message: '' });
    return getState();
  }

  /** 检查（并在能装时下载）。并发调用合并成一次。 */
  function check({ manual = false } = {}) {
    if (state.status === 'disabled') return Promise.resolve(getState());
    if (state.status === 'ready') return Promise.resolve(getState());
    if (busy) return busy;
    busy = runCheck({ manual })
      .catch((err) => {
        const message = err && err.name === 'AbortError' ? '连接更新源超时，请检查网络' : (err && err.message) || String(err);
        log(`[update] 失败: ${message}`);
        set({ status: 'error', message });
        return getState();
      })
      .finally(() => { busy = null; });
    return busy;
  }

  /**
   * 拉起安装器（不退出进程，退出由调用方做）。安装器带 /JIURIWAITPID 等本进程退出，
   * 装完或失败回滚后由 /JIURIRELAUNCH 把程序重新打开。
   */
  async function launchInstaller() {
    if (state.status !== 'ready' || !state.latest) throw new Error('新版本还没下载好');
    if (!canInstall) throw new Error('这份程序没法自动更新');
    let file = installerPath(state.latest);
    if (!fs.existsSync(file)) throw new Error('安装包不见了，请重新检查更新');
    if (typeof prepareUpgrade !== 'function') throw new Error('升级备份服务不可用，已停止升级');
    set({ status: 'preparing-upgrade', message: '正在停止后台写入并验证升级备份' });
    let backup;
    try {
      backup = await prepareUpgrade();
      if (!backup || backup.verified !== true || !/^[A-Za-z0-9_-]{1,80}$/.test(backup.backup_id || '')
          || !/^[a-f0-9]{64}$/.test(backup.manifest_sha256 || '')) {
        throw new Error('升级备份完整性回执无效');
      }
      writeJson(path.join(dataRoot, 'upgrade-pending.json'), {
        backup_id: backup.backup_id, manifest_sha256: backup.manifest_sha256,
        data_root: path.resolve(dataRoot), from: currentVersion, to: state.latest.version,
        legacy_config_path: backup.legacy_config_path || '',
        attempted: false,
      });
    } catch (err) {
      if (typeof cancelUpgrade === 'function') {
        try { await cancelUpgrade(backup?.backup_id || ''); } catch (cancelError) {
          log(`[update] 取消升级准备失败: ${cancelError.message}`);
        }
      }
      set({ status: 'ready', message: `升级备份失败，未启动安装：${err.message}` });
      throw err;
    }
    // 数据目录在安装目录里（--data-dir=<安装目录>\data）时，安装器本体、日志、当前目录都会落在
    // 要整体改名的树里，打开的句柄让改名失败。这种情况先把安装包挪到安装目录外再跑。
    let runDir = dir;
    let logPath = installLogPath;
    let stagedCopy = '';
    const recoveryPath = path.join(dataRoot, 'upgrade-pending.json');
    try {
      if (isInside(dir, installDir)) {
        runDir = stagingDir;
        fs.mkdirSync(runDir, { recursive: true });
        const staged = path.join(runDir, path.basename(file));
        stagedCopy = staged;
        fs.copyFileSync(file, staged);
        file = staged;
        logPath = path.join(runDir, 'install.log');
      }
      writeJson(pendingPath, { from: currentVersion, to: state.latest.version, installer: file, log: logPath,
        backup_id: backup.backup_id, at: new Date(now()).toISOString() });
      const args = ['/SILENT', '/SUPPRESSMSGBOXES', '/NORESTART', `/DIR=${installDir}`,
        `/JIURIWAITPID=${pid}`, '/JIURIRELAUNCH=1', `/LOG=${logPath}`];
      if (relaunchDataDir) args.push(`/JIURIDATADIR=${relaunchDataDir}`);
      log(`[update] 启动安装器 ${file} ${args.join(' ')}`);
      await new Promise((resolve, reject) => {
        const child = spawnImpl(file, args, { detached: true, stdio: 'ignore', windowsHide: false, cwd: runDir });
        if (!child || typeof child.once !== 'function') return resolve();
        child.once('error', reject);
        child.once('spawn', () => {
          child.removeListener('error', reject);
          if (typeof child.unref === 'function') child.unref();
          resolve();
        });
      });
    } catch (err) {
      if (typeof cancelUpgrade === 'function') {
        try { await cancelUpgrade(backup.backup_id); } catch (cancelError) {
          log(`[update] 取消升级准备失败: ${cancelError.message}`);
        }
      }
      if (stagedCopy) {
        try { fs.rmSync(stagedCopy, { force: true }); } catch { /* 暂存副本清不掉不影响重试 */ }
      }
      try { fs.rmSync(pendingPath, { force: true }); } catch { /* 无 pending 则下次启动不误报 */ }
      try { fs.rmSync(recoveryPath, { force: true }); } catch { /* 恢复标记不可残留 */ }
      const message = `安装程序没能启动：${(err && err.message) || err}`;
      log(`[update] ${message}`);
      set({ status: 'ready', message, upgradeBackup: null });
      throw new Error(message);
    }
    set({ status: 'installing', message: '' });
    return true;
  }

  /** 启动时调用：上一次更新的结果。成功就删掉已用过的安装包。 */
  function consumePendingResult() {
    const p = readJson(pendingPath);
    if (!p) return null;
    try { fs.rmSync(pendingPath, { force: true }); } catch { /* 下次再删 */ }
    const ok = compareVersions(currentVersion, p.to) >= 0;
    const result = ok
      ? { ok: true, from: p.from, to: currentVersion, message: `已更新到 ${currentVersion}` }
      : { ok: false, from: p.from, to: p.to,
          message: `更新到 ${p.to} 没有装上，已继续使用 ${currentVersion}。安装日志：${p.log || installLogPath}` };
    log(`[update] 上次更新结果: ${result.message}`);
    if (p.installer) {
      const where = path.dirname(p.installer);
      // 挪到外面跑的那份副本用完就删；数据目录里的原件只在成功时删（失败还能重试）
      if ((ok && where === dir) || where === stagingDir) {
        try { fs.rmSync(p.installer, { force: true }); } catch { /* 下次再清 */ }
      }
    }
    set({ lastResult: result });
    return result;
  }

  function recoveryInfo() {
    const marker = readJson(path.join(dataRoot, 'upgrade-pending.json'));
    const normalize = (value) => {
      const resolved = path.resolve(String(value || ''));
      return process.platform === 'win32' ? resolved.toLowerCase() : resolved;
    };
    return marker && normalize(marker.data_root) === normalize(dataRoot)
      ? { backupId: marker.backup_id || '', targetVersion: marker.to || '' }
      : null;
  }

  /**
   * 进程内删不掉时（Electron 里对 .asar 的特殊处理、杀软短暂占用）交给系统 rmdir 删一次。
   * 路径来自 listRollbackDirs（名字严格匹配），这里再按白名单字符校验后才交给 cmd。
   */
  async function removeTree(target) {
    try {
      await rawFs.promises.rm(target, { recursive: true, force: true, maxRetries: 3, retryDelay: 500 });
      return;
    } catch (err) {
      if (process.platform !== 'win32' || !/^[A-Za-z]:\\[A-Za-z0-9 _.\-\\]+$/.test(target)) throw err;
      log(`[update] 进程内删除失败（${err.code || err.message}），改用系统 rmdir: ${target}`);
    }
    await new Promise((resolve, reject) => {
      const child = spawnImpl(process.env.ComSpec || 'cmd.exe', ['/d', '/c', 'rmdir', '/s', '/q', `"${target}"`],
        { stdio: 'ignore', windowsHide: true, windowsVerbatimArguments: true, cwd: path.dirname(target) });
      if (!child || typeof child.once !== 'function') return resolve();
      child.once('error', reject);
      child.once('exit', () => resolve());
    });
    if (rawFs.existsSync(target)) throw new Error('系统 rmdir 后目录仍在');
  }

  /** 每次安装都会留一份约 3GB 的旧版回滚目录，只保留最新的 KEEP_ROLLBACKS 份。 */
  async function pruneRollbacks() {
    if (!canInstall) return [];
    const removed = [];
    const dirs = listRollbackDirs(installDir);
    const keep = new Set(dirs.filter((d) => d.complete).slice(0, KEEP_ROLLBACKS).map((d) => d.path));
    for (const d of dirs.filter((x) => !keep.has(x.path))) {
      try {
        await removeTree(d.path);
        removed.push(d.path);
        log(`[update] 已删除旧版回滚目录 ${d.path}`);
      } catch (err) {
        log(`[update] 删除旧版回滚目录失败 ${d.path}: ${err.message}`);
      }
    }
    return removed;
  }

  function start() {
    const prune = setTimer(() => { pruneRollbacks().catch(() => {}); }, PRUNE_DELAY_MS);
    if (prune && typeof prune.unref === 'function') prune.unref();
    if (state.status === 'disabled') return;
    const due = Math.max(FIRST_CHECK_DELAY_MS, (state.checkedAt || 0) + CHECK_INTERVAL_MS - now());
    const first = setTimer(() => { check(); }, Math.min(due, CHECK_INTERVAL_MS));
    if (first && typeof first.unref === 'function') first.unref();
    const repeat = setRepeat(() => { check(); }, CHECK_INTERVAL_MS);
    if (repeat && typeof repeat.unref === 'function') repeat.unref();
  }

  return {
    getState, setGithubToken, check, launchInstaller, consumePendingResult, recoveryInfo, pruneRollbacks, start,
    pageUrl: source.pageUrl,
    onChange(cb) { listeners.add(cb); return () => listeners.delete(cb); },
    _paths: { dir, statePath, pendingPath, installLogPath },
  };
}

module.exports = {
  createUpdater, compareVersions, parseManifest, resolveSource, listRollbackDirs, MANIFEST_SCHEMA,
};
