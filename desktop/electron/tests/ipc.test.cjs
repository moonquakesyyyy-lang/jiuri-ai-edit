'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { assertOpenable, isPlainAbsolute } = require('../ipc.cjs');

function sandbox() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'jiuri-ipc-'));
  fs.mkdirSync(path.join(dir, 'sub'));
  fs.writeFileSync(path.join(dir, 'clip.mp4'), 'x');
  fs.writeFileSync(path.join(dir, 'notes.txt'), 'x');
  fs.writeFileSync(path.join(dir, 'evil.exe'), 'MZ');
  fs.writeFileSync(path.join(dir, 'run.bat'), 'echo');
  return dir;
}

test('空串定位数据根', () => {
  const dir = sandbox();
  assert.equal(assertOpenable('', dir), dir);
});

test('拒绝相对路径 / URL / UNC / 设备路径', () => {
  const dir = sandbox();
  for (const bad of ['clip.mp4', 'file:///C:/Windows/win.ini', 'http://127.0.0.1/x',
    '\\\\server\\share\\a.mp4', '\\\\?\\C:\\Windows\\win.ini', 'C:\\a\0b.mp4']) {
    assert.equal(isPlainAbsolute(bad), false, bad);
    assert.throws(() => assertOpenable(bad, dir), bad);
  }
});

test('拒绝不存在的路径与可执行/脚本类型', () => {
  const dir = sandbox();
  assert.throws(() => assertOpenable(path.join(dir, 'missing.mp4'), dir), /ENOENT|no such/i);
  assert.throws(() => assertOpenable(path.join(dir, 'evil.exe'), dir), /可执行/);
  assert.throws(() => assertOpenable(path.join(dir, 'run.bat'), dir), /可执行/);
});

test('允许目录与媒体文件，媒体模式下拒绝文档', () => {
  const dir = sandbox();
  assert.equal(assertOpenable(path.join(dir, 'sub'), dir), path.join(dir, 'sub'));
  assert.equal(assertOpenable(path.join(dir, 'clip.mp4'), dir), path.join(dir, 'clip.mp4'));
  assert.equal(assertOpenable(path.join(dir, 'clip.mp4'), dir, { mediaOnly: true }),
    path.join(dir, 'clip.mp4'));
  assert.throws(() => assertOpenable(path.join(dir, 'notes.txt'), dir, { mediaOnly: true }), /不支持/);
  assert.equal(assertOpenable(path.join(dir, 'notes.txt'), dir), path.join(dir, 'notes.txt'));
});
