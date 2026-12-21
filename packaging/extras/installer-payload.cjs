'use strict';
// Standalone Node 22 helper: only built-in modules; never consult PATH or npm.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const FORMAT = 'jiuri-payload-v1';
const STATE = '.installer';
const MUTABLE = ['legacy/config.ini', 'legacy/data', 'legacy/素材', 'legacy/输出',
  'resources/backend/legacy/config.ini', 'resources/backend/legacy/data',
  'resources/backend/legacy/素材', 'resources/backend/legacy/输出'];
const sha = b => crypto.createHash('sha256').update(b).digest('hex');
const io = p => process.platform === 'win32' ? path.toNamespacedPath(path.resolve(p)) : p;
function assert(ok, message) { if (!ok) throw new Error(message); }
function safeRel(rel) {
  assert(typeof rel === 'string' && rel.length && !rel.includes('\\') && !rel.startsWith('/'), 'Invalid path');
  for (const part of rel.split('/')) {
    assert(part && part !== '.' && part !== '..' && !/[<>:"|?*\x00-\x1f]/.test(part) && !/[. ]$/.test(part), 'Invalid path: ' + rel);
    assert(!/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(part), 'Device path: ' + rel);
  }
  assert(rel.split('/')[0].toLowerCase() !== STATE, 'Reserved installer path');
  return rel;
}
function loadManifest(file) {
  const raw = fs.readFileSync(io(file));
  assert(raw.length <= 64 * 1024 * 1024, 'Manifest too large');
  const m = JSON.parse(raw.toString('utf8'));
  assert(m.format === FORMAT && Array.isArray(m.files) && Array.isArray(m.directories), 'Unknown payload format');
  let offset = 0;
  const names = new Set();
  for (const entry of [...m.directories.map(p => ({path:p})), ...m.files]) {
    safeRel(entry.path);
    const key = entry.path.toLowerCase();
    assert(!names.has(key), 'Duplicate path: ' + key);
    names.add(key);
  }
  for (const e of m.files) {
    assert(Number.isSafeInteger(e.size) && e.size >= 0 && e.offset === offset && /^[a-f0-9]{64}$/.test(e.sha256), 'Invalid file entry');
    offset += e.size;
    assert(Number.isSafeInteger(offset), 'Payload too large');
  }
  assert(m.fileCount === m.files.length && m.totalBytes === offset, 'Count/size mismatch');
  return {m, raw};
}
function ensureParents(dir) {
  // A user may target D:\Apps\Jiuri before D:\Apps exists; Inno would create it,
  // so mirror that instead of failing preflight with a bare "parent must exist".
  const missing = [];
  let current = path.resolve(dir);
  while (!fs.existsSync(io(current))) {
    missing.push(current);
    const parent = path.dirname(current);
    if (parent === current) break;
    current = parent;
  }
  const created = missing.reverse();
  for (const d of created) fs.mkdirSync(io(d));
  return created;
}
function noLinks(root) {
  let current = path.resolve(root);
  while (true) {
    if (fs.existsSync(io(current))) assert(!fs.lstatSync(io(current)).isSymbolicLink(), 'Linked root/ancestor: ' + current);
    const parent = path.dirname(current);
    if (parent === current) break;
    current = parent;
  }
}
function walk(root, visit, rel = '') {
  for (const d of fs.readdirSync(io(path.join(root, rel)), {withFileTypes:true})) {
    const r = rel ? rel + '/' + d.name : d.name;
    const full = path.join(root, r);
    assert(!fs.lstatSync(io(full)).isSymbolicLink(), 'Linked file: ' + full);
    if (d.isDirectory()) walk(root, visit, r);
    else { assert(d.isFile(), 'Non-regular file: ' + full); visit(r, full); }
  }
}
function hashFile(file) {
  const hash = crypto.createHash('sha256');
  const fd = fs.openSync(io(file), 'r');
  const buf = Buffer.alloc(1024 * 1024);
  try { let n; while ((n = fs.readSync(fd, buf, 0, buf.length, null))) hash.update(buf.subarray(0, n)); }
  finally { fs.closeSync(fd); }
  return hash.digest('hex');
}
function preflight(root, m, fixture = false, tempRoot = null) {
  root = path.resolve(root);
  assert(path.dirname(root) !== root && path.basename(root).length > 0, 'Use an application subdirectory');
  const createdParents = ensureParents(path.dirname(root));
  noLinks(root);
  // Python Path.resolve()/other runtimes can expand an 8.3 alias: validate both.
  const parentPath = path.dirname(root);
  assert(fs.existsSync(io(parentPath)), 'Installation parent could not be created');
  const canonicalRoot = fs.existsSync(io(root)) ? fs.realpathSync.native(io(root)) :
    path.join(fs.realpathSync.native(io(parentPath)), path.basename(root));
  const normalCanonical = canonicalRoot.startsWith('\\\\?\\UNC\\') ? '\\\\' + canonicalRoot.slice(8) :
    canonicalRoot.startsWith('\\\\?\\') ? canonicalRoot.slice(4) : canonicalRoot;
  for (const base of new Set([root, normalCanonical])) {
    for (const e of m.files) assert(path.join(base, e.path).length <= 259, 'File path exceeds 259 UTF-16 units (including canonical path): ' + e.path);
    for (const d of m.directories) assert(path.join(base, d).length <= 247, 'Directory path exceeds 247 UTF-16 units (including canonical path): ' + d);
  }
  if (!fixture) assert(m.standalone === true, 'Fixture payload is not a release');
  if (fs.existsSync(io(root))) {
    assert(fs.statSync(io(root)).isDirectory(), 'Install root is not a directory');
    const names = fs.readdirSync(io(root));
    if (names.length) {
      const receipt = path.join(root, STATE, 'receipt.json');
      assert(fs.existsSync(io(receipt)), 'Non-empty unmanaged directory; choose a new dedicated directory');
      loadManifest(receipt);
    }
  }
  const parent = path.dirname(root);
  assert(fs.existsSync(io(parent)), 'Installation parent could not be created');
  const probe = path.join(parent, '.jiuri-write-' + crypto.randomBytes(6).toString('hex'));
  fs.mkdirSync(io(probe));
  try { fs.writeFileSync(io(path.join(probe, 'probe')), 'ok', {flag:'wx'}); }
  finally { fs.rmSync(io(probe), {recursive:true, force:true}); }
  const stat = fs.statfsSync(io(parent));
  const margin = 128 * 1024 * 1024;
  assert(stat.bavail * stat.bsize >= 2 * m.totalBytes + margin, 'Insufficient target free space (2 x payload + 128 MiB required)');
  if (tempRoot) {
    const temp = fs.statfsSync(io(tempRoot));
    assert(temp.bavail * temp.bsize >= m.totalBytes + margin, 'Insufficient installer temporary space (payload + 128 MiB required)');
    if (fs.statSync(io(parent)).dev === fs.statSync(io(tempRoot)).dev)
      assert(stat.bavail * stat.bsize >= 3 * m.totalBytes + 2 * margin, 'Shared temp/target volume requires 3 x payload + 256 MiB free');
  }
  return {root, createdParents};
}
function verify(root, m, exact = true) {
  let count = 0;
  for (const e of m.files) {
    const file = path.join(root, e.path);
    const s = fs.lstatSync(io(file));
    assert(s.isFile() && !s.isSymbolicLink() && s.size === e.size && hashFile(file) === e.sha256, 'Hash/size mismatch: ' + e.path);
    ++count;
  }
  for (const d of m.directories) assert(fs.statSync(io(path.join(root, d))).isDirectory(), 'Missing directory: ' + d);
  if (exact) {
    let actual = 0;
    walk(root, () => ++actual);
    assert(actual === m.fileCount, 'Extracted file count mismatch');
  }
  return count;
}
function preserve(old, stage) {
  // Keep all unknown files. Conflicting old binaries remain in the rollback tree.
  walk(old, (rel, full) => {
    if (rel === STATE || rel.startsWith(STATE + '/')) return;
    const mutable = MUTABLE.some(p => rel === p || rel.startsWith(p + '/'));
    const dst = path.join(stage, rel);
    if (mutable || !fs.existsSync(io(dst))) {
      fs.mkdirSync(io(path.dirname(dst)), {recursive:true});
      fs.copyFileSync(io(full), io(dst));
    }
  });
}
// Auto-update: the old app has just exited; a child process or AV scan can hold a handle for a few
// seconds. Retry the directory rename on lock errors instead of failing the whole update.
function renameWithRetry(from, to, attempts = 20, delayMs = 1500) {
  for (let i = 1; ; ++i) {
    try { fs.renameSync(from, to); return; }
    catch (e) {
      if (i >= attempts || !['EPERM', 'EBUSY', 'EACCES'].includes(e.code)) throw e;
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, delayMs);
    }
  }
}
function install(root, manifest, payload, fixture = false) {
  const {m, raw} = loadManifest(manifest);
  root = preflight(root, m, fixture).root;
  assert(fs.statSync(io(payload)).size === m.totalBytes, 'Payload size mismatch');
  const token = crypto.randomBytes(6).toString('hex');
  const stage = root + '.stage-' + token;
  const backup = root + '.rollback-' + token;
  const lock = root + '.install-lock';
  const lockFd = fs.openSync(io(lock), 'wx');
  let moved = false, published = false;
  try {
    fs.mkdirSync(io(stage));
    const fd = fs.openSync(io(payload), 'r');
    const buf = Buffer.alloc(1024 * 1024);
    try {
      for (const d of m.directories) fs.mkdirSync(io(path.join(stage, d)), {recursive:true});
      for (const e of m.files) {
        const dest = path.join(stage, e.path);
        fs.mkdirSync(io(path.dirname(dest)), {recursive:true});
        const out = fs.openSync(io(dest), 'wx');
        const h = crypto.createHash('sha256');
        let left = e.size;
        try {
          while (left) {
            const n = fs.readSync(fd, buf, 0, Math.min(buf.length, left), null);
            assert(n > 0, 'Truncated payload: ' + e.path);
            let written = 0;
            while (written < n) written += fs.writeSync(out, buf, written, n - written);
            h.update(buf.subarray(0, n)); left -= n;
          }
        } finally { fs.closeSync(out); }
        assert(h.digest('hex') === e.sha256, 'Payload SHA256 mismatch: ' + e.path);
      }
    } finally { fs.closeSync(fd); }
    verify(stage, m); // second read proves disk contents and exact count before publication
    if (fs.existsSync(io(root))) preserve(root, stage);
    fs.mkdirSync(io(path.join(stage, STATE)), {recursive:true});
    fs.writeFileSync(io(path.join(stage, STATE, 'receipt.json')), raw);
    fs.writeFileSync(io(path.join(stage, STATE, 'transaction.json')), JSON.stringify({root, backup, created:new Date().toISOString(), manifestSha256:sha(raw)}));
    if (fs.existsSync(io(root))) { renameWithRetry(io(root), io(backup)); moved = true; }
    try { fs.renameSync(io(stage), io(root)); published = true; }
    catch (e) { if (moved) { fs.renameSync(io(backup), io(root)); moved = false; } throw e; }
    return {ok:true, root, files:m.fileCount, backup:moved ? backup : null, verifiedBeforePreservation:true};
  } finally {
    if (!published) fs.rmSync(io(stage), {recursive:true, force:true});
    fs.closeSync(lockFd); fs.unlinkSync(io(lock));
  }
}
function pruneEmpty(root) {
  for (const d of fs.readdirSync(io(root), {withFileTypes:true})) {
    if (d.isDirectory() && !d.isSymbolicLink()) pruneEmpty(path.join(root, d.name));
  }
  try { fs.rmdirSync(io(root)); } catch (e) { if (!['ENOTEMPTY','EEXIST','EBUSY'].includes(e.code)) throw e; }
}
function remove(root, pendingPath) {
  root = path.resolve(root); noLinks(root);
  const receipt = path.join(root, STATE, 'receipt.json');
  const {m} = loadManifest(receipt);
  let removed = 0, retained = 0;
  const blocked = [];
  for (const e of m.files) {
    const full = path.join(root, e.path);
    if (!fs.existsSync(io(full))) continue;
    noLinks(full);
    // Mutable paths are always kept, even if byte-identical to the shipped defaults.
    if (MUTABLE.some(p => e.path === p || e.path.startsWith(p + '/'))) { ++retained; continue; }
    if (hashFile(full) !== e.sha256) { ++retained; continue; }
    try { fs.unlinkSync(io(full)); ++removed; }
    catch (err) {
      // 解包器自己就是安装目录里的 node.exe 跑的：正在映射的映像删不掉。
      // 这里绝不能抛，否则从这里往后的文件全部残留（真实发生过：卸载后剩 28,450 个文件）。
      // 记下来，由安装器在本进程退出后再删。
      if (!['EPERM', 'EBUSY', 'EACCES'].includes(err.code)) throw err;
      blocked.push(e.path);
    }
  }
  const dirs = [];
  if (blocked.length) {
    const seen = new Set();
    for (const rel of blocked) {
      let d = path.posix.dirname(rel);
      while (d && d !== '.' && !seen.has(d)) { seen.add(d); dirs.push(d); d = path.posix.dirname(d); }
    }
    dirs.sort((a, b) => b.split('/').length - a.split('/').length);
    if (pendingPath) {
      const lines = blocked.map(p => 'F ' + p).concat(dirs.map(p => 'D ' + p));
      fs.writeFileSync(io(pendingPath), lines.join('\r\n') + '\r\n');
    }
  }
  pruneEmpty(root);
  return {ok:true, removed, retained, blocked, pendingDirs:dirs.length, userData:'preserved', rollbackTrees:'preserved'};
}
function rollback(root, allowFresh = false) {
  root = path.resolve(root); noLinks(root);
  const tx = JSON.parse(fs.readFileSync(io(path.join(root, STATE, 'transaction.json')), 'utf8'));
  assert(tx.root === root && path.dirname(tx.backup) === path.dirname(root) && tx.backup.startsWith(root + '.rollback-'), 'Invalid rollback receipt');
  noLinks(tx.backup);
  const hasBackup = fs.existsSync(io(tx.backup));
  assert(hasBackup || allowFresh, 'Rollback tree missing');
  if (hasBackup) assert(fs.statSync(io(tx.backup)).isDirectory(), 'Rollback tree is not a directory');
  const displaced = root + '.saved-' + crypto.randomBytes(6).toString('hex');
  fs.renameSync(io(root), io(displaced));
  try { if (hasBackup) fs.renameSync(io(tx.backup), io(root)); }
  catch (e) { fs.renameSync(io(displaced), io(root)); throw e; }
  return {ok:true, root, saved:displaced, restoredPrevious:hasBackup};
}
function cli() {
  const [mode, ...args] = process.argv.slice(2);
  const opts = {};
  for (let i=0; i<args.length; i+=2) { assert(args[i].startsWith('--') && args[i+1], 'Expected --name value'); opts[args[i].slice(2)] = args[i+1]; }
  let result;
  try {
    assert(opts.root, '--root required');
    if (mode === 'preflight') { const pre = preflight(opts.root, loadManifest(opts.manifest).m, opts.fixture === 'yes', opts['temp-root']); result = {ok:true, root:pre.root, createdParents:pre.createdParents}; }
    else if (mode === 'install') result = install(opts.root, opts.manifest, opts.payload, opts.fixture === 'yes');
    else if (mode === 'verify') result = {ok:true, files:verify(opts.root, loadManifest(opts.manifest).m, false)};
    else if (mode === 'remove') result = remove(opts.root, opts.pending);
    else if (mode === 'rollback') result = rollback(opts.root);
    else if (mode === 'abort') result = rollback(opts.root, true);
    else throw new Error('Unknown mode');
  } catch (e) { result = {ok:false, error:e.message}; process.exitCode = 1; }
  if (opts.result) fs.writeFileSync(io(opts.result), JSON.stringify(result, null, 2).replace(/[^\x00-\x7f]/g, c => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0')));
  console.log(JSON.stringify(result));
}
if (require.main === module) cli();
module.exports = {loadManifest, preflight, install, verify, remove, rollback, safeRel};
