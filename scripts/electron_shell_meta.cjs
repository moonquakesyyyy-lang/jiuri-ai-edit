'use strict';
/**
 * 生成壳元数据 desktop/electron/build-meta.json。
 *
 * 唯一版本来源仍是 backend/jiuri/version.py：本脚本只做「读取 + 派生」，
 * 不定义第二个版本号。输出是确定性的（不含时间戳），因此不会造成来源漂移。
 *
 * 用法：
 *   node scripts/electron_shell_meta.cjs            # 写入并打印
 *   node scripts/electron_shell_meta.cjs --check    # 只校验现有文件是否与单源一致
 *
 * 退出码：0 一致/已写入；1 不一致（--check）；2 读取失败。
 */
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const VERSION_FILE = path.join(ROOT, 'backend', 'jiuri', 'version.py');
const TARGET = path.join(ROOT, 'desktop', 'electron', 'build-meta.json');
const SCHEMA = 'jiuri-shell-build-meta/1';

const APP_VERSION_RE = /^APP_VERSION\s*=\s*"([^"]+)"/m;
const BUILD_ID_RE = /^BUILD_ID\s*=\s*"([^"]+)"/m;
const UPDATE_BASE_URL_RE = /^UPDATE_BASE_URL\s*=\s*"([^"]*)"/m;
const UPDATE_REPO_RE = /^UPDATE_REPO\s*=\s*"([^"]*)"/m;

function readSingleSource() {
  const raw = fs.readFileSync(VERSION_FILE, 'utf8');
  const version = APP_VERSION_RE.exec(raw);
  const build = BUILD_ID_RE.exec(raw);
  if (!version) throw new Error('version.py 缺少 APP_VERSION');
  if (!build) throw new Error('version.py 缺少 BUILD_ID');
  const baseUrl = UPDATE_BASE_URL_RE.exec(raw);
  const repo = UPDATE_REPO_RE.exec(raw);
  return {
    appVersion: version[1],
    buildId: build[1],
    updateBaseUrl: baseUrl ? baseUrl[1] : '',
    updateRepo: repo ? repo[1] : '',
    sourceSha256: crypto.createHash('sha256').update(raw, 'utf8').digest('hex'),
  };
}

function buildMeta() {
  const source = readSingleSource();
  return {
    schema: SCHEMA,
    appVersion: source.appVersion,
    buildId: source.buildId,
    updateBaseUrl: source.updateBaseUrl,
    updateRepo: source.updateRepo,
    source: 'backend/jiuri/version.py',
    sourceSha256: source.sourceSha256,
  };
}

function serialise(meta) {
  return JSON.stringify(meta, null, 2) + '\n';
}

function main(argv) {
  const check = argv.includes('--check');
  let meta;
  try {
    meta = buildMeta();
  } catch (err) {
    process.stderr.write('读取版本单源失败: ' + err.message + '\n');
    return 2;
  }
  const text = serialise(meta);

  if (check) {
    let current = '';
    try {
      current = fs.readFileSync(TARGET, 'utf8');
    } catch {
      process.stderr.write('缺少 build-meta.json，请先运行 node scripts/electron_shell_meta.cjs\n');
      return 1;
    }
    if (current !== text) {
      process.stderr.write('build-meta.json 与版本单源不一致\n');
      return 1;
    }
    process.stdout.write(JSON.stringify({ ok: true, ...meta }) + '\n');
    return 0;
  }

  fs.writeFileSync(TARGET, text, 'utf8');
  process.stdout.write(JSON.stringify({ ok: true, target: TARGET, ...meta }) + '\n');
  return 0;
}

if (require.main === module) {
  process.exitCode = main(process.argv.slice(2));
}

module.exports = { buildMeta, serialise, readSingleSource, TARGET, SCHEMA };
