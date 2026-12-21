'use strict';
/**
 * 数据根决策：一处决策，后端显式接收。
 *
 * 固定优先级（方案 §3.3）：
 *   1. CLI `--data-dir=<path>`（也接受 `--data-dir <path>`）
 *   2. 显式环境变量 JIURI_DATA_DIR
 *   3. 外层 exe（launcher）旁存在 portable 标记 → <launcherDir>/data
 *   4. %LOCALAPPDATA%/JiuriAIEdit
 *
 * 不做的事（都是上一轮的实际缺陷）：
 *   - 不探测「exe 旁 data 是否可写」来决定数据位置（写权限不能决定数据根）；
 *   - 不回落到 os.tmpdir()；
 *   - 不回落到 resources/backend/data；
 *   - 选中的位置不可写就报错，不擅自换根。
 *
 * 本模块是纯函数，不依赖 electron，便于单测。
 */
const fs = require('node:fs');
const path = require('node:path');

const PORTABLE_MARKER = 'portable.flag';
const APP_DIR_NAME = 'JiuriAIEdit';

const SOURCE_CLI = 'cli';
const SOURCE_ENV = 'env';
const SOURCE_PORTABLE = 'portable';
const SOURCE_LOCALAPPDATA = 'localappdata';

/** 从 argv 里取 `--name=value` 或 `--name value`；取不到返回 ''。 */
function readArg(argv, name) {
  const list = Array.isArray(argv) ? argv : [];
  const prefix = `--${name}=`;
  for (let index = 0; index < list.length; index += 1) {
    const item = String(list[index] ?? '');
    if (item.startsWith(prefix)) {
      return item.slice(prefix.length);
    }
    if (item === `--${name}`) {
      const next = list[index + 1];
      if (typeof next === 'string' && next && !next.startsWith('--')) return next;
    }
  }
  return '';
}

function isWritable(dir) {
  try {
    fs.mkdirSync(dir, { recursive: true });
    const probe = path.join(dir, `.write-probe-${process.pid}`);
    fs.writeFileSync(probe, '');
    fs.unlinkSync(probe);
    return true;
  } catch {
    return false;
  }
}

/**
 * @param {object} options
 * @param {string[]} [options.argv]        进程 argv（含 --data-dir）
 * @param {object}   [options.env]         环境变量表
 * @param {string}   [options.launcherDir] 外层 exe 目录（launcher 传入）
 * @param {string}   [options.exeDir]      Electron 壳所在目录（无 launcher 时的兜底）
 * @param {string}   [options.appData]     app.getPath('appData')
 * @param {boolean}  [options.probe]       是否做可写探测（默认 true）
 * @returns {{root: string, source: string, error: string}}
 */
function resolveDataRoot(options = {}) {
  const argv = options.argv || [];
  const env = options.env || {};
  const launcherDir = options.launcherDir || '';
  const exeDir = options.exeDir || '';
  const appData = options.appData || '';
  const probe = options.probe !== false;

  let root = '';
  let source = '';

  const fromCli = readArg(argv, 'data-dir');
  if (fromCli) {
    root = path.resolve(fromCli);
    source = SOURCE_CLI;
  } else if (env.JIURI_DATA_DIR) {
    root = path.resolve(env.JIURI_DATA_DIR);
    source = SOURCE_ENV;
  } else {
    const markerDir = launcherDir || exeDir;
    if (markerDir && fs.existsSync(path.join(markerDir, PORTABLE_MARKER))) {
      root = path.join(markerDir, 'data');
      source = SOURCE_PORTABLE;
    } else {
      const base = env.LOCALAPPDATA || appData;
      if (!base) {
        return { root: '', source: '', error: '无法确定用户数据目录：LOCALAPPDATA 未设置' };
      }
      root = path.join(base, APP_DIR_NAME);
      source = SOURCE_LOCALAPPDATA;
    }
  }

  if (!root) {
    return { root: '', source: '', error: '数据根解析为空' };
  }

  if (probe && !isWritable(root)) {
    return { root, source, error: `数据目录不可写：${root}` };
  }

  return { root, source, error: '' };
}

module.exports = {
  resolveDataRoot,
  readArg,
  isWritable,
  PORTABLE_MARKER,
  APP_DIR_NAME,
  SOURCE_CLI,
  SOURCE_ENV,
  SOURCE_PORTABLE,
  SOURCE_LOCALAPPDATA,
};
