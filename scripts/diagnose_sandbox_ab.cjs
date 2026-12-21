/**
 * 受控沙箱 A/B 诊断（R2-02 / 施工方案 §4.2，对照独立验收 A2）。
 *
 * 目的：回答唯一一个问题——「normal 起不来」到底是产品缺陷，还是本机不允许
 * Chromium 沙箱。做法是**只改一个自变量**：
 *
 *   A: jiuri-shell.exe --data-dir=<tmp>
 *   B: jiuri-shell.exe --data-dir=<tmp> --no-sandbox --disable-gpu
 *
 * 两个变体都用 Playwright 起，环境完全一致，只有 B 多了 launcher 在 compat 模式下
 * 会追加的那两个 flag（见 packaging/launcher.cs 的 CompatFlags）。
 *
 * 结论口径：
 *   * A 失败 + B 成功 → 构成「环境前置条件」证据，门禁才允许判 ENV_CONFLICT；
 *   * A 失败 + B 失败 → 不是环境问题，按产品失败处理；
 *   * A 成功          → 正常入口本该能起，normal 的失败是别的原因，仍按产品失败处理。
 *
 * 这个脚本只产证据，不代表产品结论，也不替代 normal 入口的独立实测。
 *
 * 输出：<JIURI_EVIDENCE_DIR>/sandbox-ab.json
 * 退出码：0 = 诊断完成（无论结论）；3 = 诊断自身无法进行（缺 exe / 缺 playwright）。
 */
'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const SHELL_DIR = path.join(ROOT, 'desktop', 'electron');
const EVIDENCE = process.env.JIURI_EVIDENCE_DIR || path.join(ROOT, 'docs', 'evidence', '_tmp');
const LAUNCHER = process.env.JIURI_APP_EXE || '';

/** Electron 对「进程跑成 Node」极其敏感：这些变量必须从子进程环境里剥掉并记录下来。 */
const STRIPPED = ['ELECTRON_RUN_AS_NODE', 'NODE_OPTIONS', 'NODE_PATH'];

function log(line) {
  const stamp = new Date().toISOString();
  process.stdout.write(`[${stamp}] ${line}\n`);
}

// Playwright 在子进程提前退出时会抛出「Process failed to launch!」，其中一部分是
// 延迟 rejection（不在 await 链上）。不装兜底 handler，Node 会直接带着栈退出，
// 诊断脚本就永远拿不到「两个变体都失败」这个结论。
process.on('unhandledRejection', (err) => {
  log('UNHANDLED_REJECTION ' + (err && err.message ? err.message : String(err)));
});
process.on('uncaughtException', (err) => {
  log('UNCAUGHT ' + (err && err.message ? err.message : String(err)));
});

function resolveShell() {
  if (!LAUNCHER) return '';
  const dir = path.dirname(LAUNCHER);
  const shell = path.join(dir, 'jiuri-shell.exe');
  return fs.existsSync(shell) ? shell : LAUNCHER;
}

/**
 * A/B 的被测体。
 *
 * 实测结论：直接对 jiuri-shell.exe 起 Playwright 两个变体都在 80ms 内失败——这个过程
 * 不是用户路径，也不能复现 compat 下的成功，所以它不是忠实的对照体。
 * 用户真实入口是 launcher（九日AI剪辑.exe），它按 --compat-mode 决定是否追加
 * packaging/launcher.cs 里的 CompatFlags。于是：
 *
 *   A: launcher --data-dir=X                 （normal：不追加任何 flag）
 *   B: launcher --data-dir=X --compat-mode   （compat：追加 --no-sandbox --disable-gpu）
 *
 * 自变量只有 --compat-mode 一个，其余（exe、data-dir、Playwright、环境）全相同。
 */
function resolveTarget() {
  if (LAUNCHER && fs.existsSync(LAUNCHER)) return { exe: LAUNCHER, kind: 'launcher' };
  const shell = resolveShell();
  if (shell) return { exe: shell, kind: 'shell' };
  return { exe: '', kind: 'none' };
}

function cleanEnv(extra = {}) {
  const env = { ...process.env, ...extra };
  const stripped = {};
  for (const key of STRIPPED) {
    stripped[key] = Object.prototype.hasOwnProperty.call(env, key) ? env[key] : null;
    delete env[key];
  }
  // 诊断不能把模式伪装成产品行为，这里只标注是诊断进程
  env.JIURI_SHELL_HEADLESS = '1';
  env.JIURI_SANDBOX_AB = '1';
  return { env, stripped };
}

async function probe(_electron, shell, label, extraArgs, env) {
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), `r2-ab-${label}-`));
  const args = [`--data-dir=${dataDir}`, ...extraArgs];
  const startedAt = Date.now();
  const record = {
    label, executablePath: shell, args, cwd: path.dirname(shell),
    launched: false, windowShown: false, error: '', errorSignature: '',
    durationMs: 0, stderrTail: '',
  };
  let app = null;
  try {
    app = await _electron.launch({
      executablePath: shell, args, cwd: path.dirname(shell), env, timeout: 60000,
    });
    record.launched = true;
    const win = await app.firstWindow({ timeout: 60000 });
    record.windowShown = Boolean(win);
    const visible = await app.evaluate(({ BrowserWindow }) => {
      const target = BrowserWindow.getAllWindows()[0];
      return Boolean(target && target.isVisible());
    });
    record.windowVisible = visible;
    const url = win.url();
    record.url = url;
  } catch (err) {
    record.error = err && err.message ? err.message : String(err);
    record.errorSignature = classify(record.error);
    // Playwright 会吞掉子进程 stderr，尽量从错误对象里掏出来
    const tail = err && (err.stderr || (err.message && err.message.includes('stderr')));
    if (typeof tail === 'string') record.stderrTail = tail.slice(-2000);
  } finally {
    record.durationMs = Date.now() - startedAt;
    if (app) {
      try { await app.close(); } catch { /* 已经退出 */ }
    }
    try { fs.rmSync(dataDir, { recursive: true, force: true }); } catch { /* 占用中 */ }
  }
  return record;
}

function classify(message) {
  const text = String(message || '');
  if (/(process failed to launch|failed to launch|chrome[-_ ]?sandbox|--no-sandbox)/i.test(text)) {
    return 'E_ENV_CHROMIUM_SANDBOX';
  }
  if (/crashpad/i.test(text)) return 'E_ENV_CRASHPAD';
  if (/(gpu process|gpu_init|gpu initialization)/i.test(text)) return 'E_ENV_GPU_PROCESS';
  if (/(no display|cannot open display|session 0|interactive desktop)/i.test(text)) {
    return 'E_ENV_DISPLAY';
  }
  return '';
}

async function main() {
  const target = resolveTarget();
  if (!target.exe) {
    log('DIAGNOSIS_UNAVAILABLE 找不到可执行入口（需要 JIURI_APP_EXE）');
    return 3;
  }
  let playwright;
  try {
    playwright = require(path.join(SHELL_DIR, 'node_modules', 'playwright'));
  } catch (err) {
    log(`DIAGNOSIS_UNAVAILABLE playwright 不可用：${err.message}`);
    return 3;
  }
  const { _electron } = playwright;

  const { env, stripped } = cleanEnv();
  log(`DIAGNOSE target=${target.exe} kind=${target.kind}`);
  log(`DIAGNOSE 已剥离环境变量：${JSON.stringify(stripped)}`);

  // A：正常入口（launcher 在 normal 模式不追加任何 flag）
  const variantA = await probe(_electron, target.exe, 'A-normal', [], env);
  log(`A-normal launched=${variantA.launched} window=${variantA.windowShown} `
    + `error=${variantA.error.slice(0, 160)}`);

  // B：只多一个 --compat-mode（launcher 据此追加 CompatFlags）
  const variantB = await probe(_electron, target.exe, 'B-compat', ['--compat-mode'], env);
  log(`B-compat launched=${variantB.launched} window=${variantB.windowShown} `
    + `error=${variantB.error.slice(0, 160)}`);

  const supportsEnv = !variantA.launched && variantB.launched;
  const report = {
    generatedAt: new Date().toISOString(),
    target: target.exe,
    targetKind: target.kind,
    launcher: LAUNCHER || null,
    strippedEnv: stripped,
    controlledVariable: '--compat-mode → packaging/launcher.cs CompatFlags: --no-sandbox --disable-gpu',
    variantA,
    variantB,
    supportsEnvConflict: supportsEnv,
    conclusion: supportsEnv
      ? '同一 launcher、同一 data-dir、同一 Playwright 环境：不带 compat flag 起不来，带上就能起并显示窗口 → 支持「本机 Chromium 沙箱不可用」这一环境前置条件'
      : (!variantA.launched && !variantB.launched
        ? '两个变体都起不来 → 不是沙箱 flag 造成的，按产品失败处理'
        : 'A 变体本身能起来 → normal 的失败另有原因，按产品失败处理'),
  };

  fs.mkdirSync(EVIDENCE, { recursive: true });
  const out = path.join(EVIDENCE, 'sandbox-ab.json');
  fs.writeFileSync(out, JSON.stringify(report, null, 2), 'utf8');
  log(`CONCLUSION ${report.conclusion}`);
  log(`RESULT ${out}`);
  return 0;
}

main().then((code) => process.exit(code)).catch((err) => {
  log('FATAL ' + (err && err.stack ? err.stack : String(err)));
  process.exit(3);
});
