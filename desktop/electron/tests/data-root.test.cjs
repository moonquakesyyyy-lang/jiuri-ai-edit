'use strict';
/**
 * 数据根决策单测（R1）。
 *
 * 覆盖方案 §3.3 的固定优先级，以及上一轮的真实缺陷：
 * 「exe 旁 data 可写就用它」「临时目录兜底」都必须失败。
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const {
  resolveDataRoot, readArg, PORTABLE_MARKER, APP_DIR_NAME,
  SOURCE_CLI, SOURCE_ENV, SOURCE_PORTABLE, SOURCE_LOCALAPPDATA,
} = require('../data-root.cjs');

function tempDir(prefix) {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix));
}

test('readArg 支持 --name=value 与 --name value', () => {
  assert.equal(readArg(['--data-dir=C:\\a b'], 'data-dir'), 'C:\\a b');
  assert.equal(readArg(['--data-dir', 'C:\\x'], 'data-dir'), 'C:\\x');
  assert.equal(readArg(['--other=1'], 'data-dir'), '');
  assert.equal(readArg([], 'data-dir'), '');
  // 缺值时不能把下一个开关当成值
  assert.equal(readArg(['--data-dir', '--compat-mode'], 'data-dir'), '');
});

test('CLI 优先于环境变量与 portable 标记', () => {
  const cli = tempDir('jiuri-cli-');
  const envDir = tempDir('jiuri-env-');
  const launcher = tempDir('jiuri-launcher-');
  fs.writeFileSync(path.join(launcher, PORTABLE_MARKER), '');
  const result = resolveDataRoot({
    argv: [`--data-dir=${cli}`],
    env: { JIURI_DATA_DIR: envDir, LOCALAPPDATA: tempDir('jiuri-local-') },
    launcherDir: launcher,
  });
  assert.equal(result.source, SOURCE_CLI);
  assert.equal(result.root, path.resolve(cli));
  assert.equal(result.error, '');
});

test('环境变量优先于 portable 标记', () => {
  const envDir = tempDir('jiuri-env-');
  const launcher = tempDir('jiuri-launcher-');
  fs.writeFileSync(path.join(launcher, PORTABLE_MARKER), '');
  const result = resolveDataRoot({
    argv: [],
    env: { JIURI_DATA_DIR: envDir, LOCALAPPDATA: tempDir('jiuri-local-') },
    launcherDir: launcher,
  });
  assert.equal(result.source, SOURCE_ENV);
  assert.equal(result.root, path.resolve(envDir));
});

test('portable 标记只认外层 exe 目录', () => {
  const launcher = tempDir('jiuri-launcher-');
  fs.writeFileSync(path.join(launcher, PORTABLE_MARKER), '');
  const result = resolveDataRoot({
    argv: [],
    env: { LOCALAPPDATA: tempDir('jiuri-local-') },
    launcherDir: launcher,
    exeDir: tempDir('jiuri-shell-'),
  });
  assert.equal(result.source, SOURCE_PORTABLE);
  assert.equal(result.root, path.join(launcher, 'data'));
});

test('无标记时落到 LOCALAPPDATA，即使 exe 旁 data 可写', () => {
  const shellDir = tempDir('jiuri-shell-');
  const exeSideData = path.join(shellDir, 'data');
  fs.mkdirSync(exeSideData, { recursive: true });
  fs.writeFileSync(path.join(exeSideData, 'marker-from-old-run'), '');
  const local = tempDir('jiuri-local-');
  const result = resolveDataRoot({
    argv: [],
    env: { LOCALAPPDATA: local },
    launcherDir: shellDir,
    exeDir: shellDir,
  });
  assert.equal(result.source, SOURCE_LOCALAPPDATA);
  assert.equal(result.root, path.join(local, APP_DIR_NAME));
  assert.notEqual(result.root, exeSideData);
});

test('永不回落到临时目录', () => {
  const local = tempDir('jiuri-local-');
  const result = resolveDataRoot({
    argv: [],
    env: { LOCALAPPDATA: local },
    launcherDir: tempDir('jiuri-launcher-'),
    exeDir: tempDir('jiuri-shell-'),
  });
  assert.equal(result.root, path.join(local, APP_DIR_NAME));
  // 上一轮的兜底是 os.tmpdir()/JiuriAIEdit：这里必须不是它
  assert.notEqual(result.root, path.join(os.tmpdir(), APP_DIR_NAME));
  assert.ok(!result.root.includes(`${path.sep}Temp${path.sep}${APP_DIR_NAME}`),
    `数据根不得是临时目录兜底: ${result.root}`);
});

test('选中的位置不可写就报错，不换根', () => {
  const blocker = tempDir('jiuri-block-');
  const filePath = path.join(blocker, 'not-a-dir');
  fs.writeFileSync(filePath, 'x');
  const broken = path.join(filePath, 'data');
  const local = tempDir('jiuri-local-');
  const result = resolveDataRoot({
    argv: [`--data-dir=${broken}`],
    env: { LOCALAPPDATA: local },
  });
  assert.equal(result.source, SOURCE_CLI);
  assert.equal(result.root, path.resolve(broken));
  assert.notEqual(result.error, '');
  assert.ok(!result.root.startsWith(local), '不可写时不得改到 LOCALAPPDATA');
});

test('LOCALAPPDATA 缺失时报错而不是用临时目录', () => {
  const result = resolveDataRoot({
    argv: [],
    env: {},
    launcherDir: tempDir('jiuri-launcher-'),
    appData: '',
  });
  assert.equal(result.root, '');
  assert.notEqual(result.error, '');
});

test('相对 --data-dir 解析成绝对路径', () => {
  const result = resolveDataRoot({
    argv: ['--data-dir', 'relative-data'],
    env: { LOCALAPPDATA: tempDir('jiuri-local-') },
    probe: false,
  });
  assert.equal(result.source, SOURCE_CLI);
  assert.ok(path.isAbsolute(result.root));
  assert.equal(result.root, path.resolve('relative-data'));
});
