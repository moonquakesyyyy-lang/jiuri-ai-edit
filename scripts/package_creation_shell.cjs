'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const root = path.resolve(__dirname, '..');
const asar = require(require.resolve('@electron/asar', { paths: [path.join(root, 'desktop/electron')] }));

async function main() {
  const source = path.resolve(process.argv[2]);
  const destination = path.resolve(process.argv[3]);
  assert.ok(fs.existsSync(source));
  assert.ok(!fs.existsSync(destination), 'Preserve the existing shell stage');
  fs.mkdirSync(destination, { recursive: true });
  const tree = path.join(destination, 'contents');
  asar.extractAll(source, tree);
  const before = asar.listPackage(source).filter(name => !asar.statFile(source, name.replace(/^[/\\]/, '')).files);
  fs.copyFileSync(path.join(root, 'desktop/electron/build-meta.json'), path.join(tree, 'build-meta.json'));
  const archive = path.join(destination, 'app.asar');
  await asar.createPackage(tree, archive);
  for (const filename of before) {
    const relative = filename.replace(/^[/\\]/, '');
    if (relative === 'build-meta.json') continue;
    assert.deepEqual(asar.extractFile(archive, relative), asar.extractFile(source, relative), relative);
  }
  const meta = JSON.parse(asar.extractFile(archive, 'build-meta.json').toString());
  const report = { archive, buildId: meta.buildId, preservedFiles: before.length - 1,
    sha256: crypto.createHash('sha256').update(fs.readFileSync(archive)).digest('hex') };
  fs.writeFileSync(path.join(destination, 'verification.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report));
}

main().catch(error => { console.error(error.message); process.exitCode = 1; });
