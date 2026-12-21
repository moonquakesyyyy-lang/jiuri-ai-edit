'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const {spawn} = require('node:child_process');
const root = path.resolve(__dirname, '..');
const lab = path.resolve(process.env.JIURI_VERIFY_LAB);
const target = path.resolve(process.env.JIURI_INSTALL_TARGET);
const payloadRoot = path.resolve(process.env.JIURI_PAYLOAD_ROOT);
const provider = path.resolve(process.env.JIURI_VERIFY_PROVIDER);
assert.match(target, /^D:\\jopt\d{2}i$/i, 'Use a dedicated numbered installation directory');
assert.ok(!fs.existsSync(target), 'Use a new installation directory');
assert.ok(!fs.existsSync(lab), 'Use a new evidence directory');
fs.mkdirSync(lab, {recursive: true});
const hash = file => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const helper = path.join(root, 'packaging/extras/installer-payload.cjs');
const manifestPath = path.join(payloadRoot, 'payload-manifest.json');
const payload = path.join(payloadRoot, 'payload.bin');
const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
const node = process.env.JIURI_PAYLOAD_NODE || path.join(payloadRoot, 'node.exe');
const report = {ok: false, target, payloadRoot, paidCalls: 0, steps: []};
function run(exe, args, label, env = process.env) {
  return new Promise((resolve, reject) => {
    const output = fs.openSync(path.join(lab, label + '.log'), 'wx');
    const child = spawn(exe, args, {cwd: root, env, windowsHide: true, stdio: ['ignore', output, output]});
    child.on('error', error => {fs.closeSync(output); reject(error);});
    child.on('exit', code => {
      fs.closeSync(output);
      report.steps.push({label, exitCode: code});
      console.log(JSON.stringify({step: label, exitCode: code}));
      if (code === 0) resolve(); else reject(new Error(label + ': exit ' + code));
    });
  });
}
(async () => {
  try {
    assert.equal(manifest.standalone, true);
    assert.equal(hash(node), hash(path.join(payloadRoot, 'node.exe')));
    report.bootstrapNode = {path: node, sha256: hash(node)};
    report.fileCount = manifest.fileCount;
    report.totalBytes = manifest.totalBytes;
    report.payloadSha256 = await new Promise((resolve, reject) => {
      const digest = crypto.createHash('sha256');
      const stream = fs.createReadStream(payload);
      stream.on('data', chunk => digest.update(chunk));
      stream.on('end', () => resolve(digest.digest('hex')));
      stream.on('error', reject);
    });
    assert.equal(report.payloadSha256, manifest.binSha256);
    const basic = ['--root', target, '--manifest', manifestPath];
    await run(node, [helper, 'preflight', ...basic, '--temp-root', payloadRoot,
      '--result', path.join(lab, 'preflight.json')], 'preflight');
    await run(node, [helper, 'install', ...basic, '--payload', payload,
      '--result', path.join(lab, 'install.json')], 'install');
    await run(node, [helper, 'verify', ...basic, '--result', path.join(lab, 'verify.json')], 'verify');
    const verified = JSON.parse(fs.readFileSync(path.join(lab, 'verify.json'), 'utf8'));
    assert.equal(verified.files, manifest.fileCount);
    report.startupFiles = [];
    for (const rel of ['九日AI剪辑.exe', 'jiuri-shell.exe', 'resources/app.asar',
      'resources/backend/jiuri-backend.exe']) {
      const expected = manifest.files.find(file => file.path === rel);
      const actual = hash(path.join(target, rel));
      assert.equal(actual, expected.sha256);
      report.startupFiles.push({path: rel, sha256: actual});
    }
    const flow = path.join(lab, 'user-flow');
    const env = {...process.env, JIURI_VERIFY_LAB: flow, JIURI_VERIFY_PROVIDER: provider,
      JIURI_APP_EXE: path.join(target, '九日AI剪辑.exe'), JIURI_COMPAT_MODE: '0', PYTHONUTF8: '1'};
    await run(process.execPath, [path.join(__dirname, 'verify_optimization_package.cjs')], 'user-flow', env);
    await run('python', [path.join(__dirname, 'verify_optimization_package_artifacts.py')], 'artifacts', env);
    const userFile = path.join(target, 'data', '用户素材验证.txt');
    fs.mkdirSync(path.dirname(userFile), {recursive: true});
    fs.writeFileSync(userFile, '验收用户素材，保留此文件。\n', {encoding: 'utf8', flag: 'wx'});
    const userHash = hash(userFile);
    const db = path.join(flow, 'data', 'tasks.db');
    const dbHash = hash(db);
    await run(node, [helper, 'remove', '--root', target, '--result', path.join(lab, 'remove.json')], 'remove');
    const removed = JSON.parse(fs.readFileSync(path.join(lab, 'remove.json'), 'utf8'));
    assert.equal(removed.ok, true);
    assert.deepEqual(removed.blocked, []);
    const left = manifest.files.filter(file => fs.existsSync(path.toNamespacedPath(path.join(target, file.path))));
    const mutable = ['legacy/config.ini', 'legacy/data/', 'legacy/素材/', 'legacy/输出/',
      'resources/backend/legacy/config.ini', 'resources/backend/legacy/data/',
      'resources/backend/legacy/素材/', 'resources/backend/legacy/输出/'];
    assert.ok(left.every(file => mutable.some(prefix => prefix.endsWith('/')
      ? file.path.startsWith(prefix) : file.path === prefix)));
    report.retainedDefaults = left.map(file => file.path);
    assert.equal(hash(userFile), userHash);
    assert.equal(hash(db), dbHash);
    report.removedFiles = removed.removed;
    report.userFile = {path: userFile, sha256: userHash, retained: true};
    report.taskDatabasePreserved = true;
    report.remainingProgramFiles = 0;
    report.remainingMutableDefaults = left.length;
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    throw error;
  } finally {
    fs.writeFileSync(path.join(lab, 'lifecycle.json'), JSON.stringify(report, null, 2));
  }
})().then(() => console.log(JSON.stringify({ok: true, fileCount: report.fileCount,
  removedFiles: report.removedFiles, paidCalls: 0})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
