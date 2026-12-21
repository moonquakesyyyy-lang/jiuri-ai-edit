'use strict';
/**
 * 协议插件静态预检器与 QuickJS/Wasm 执行器（常驻 JSONL 协议）。
 *
 * 契约对齐 apiVersion: 1：
 * - 无网络、无文件系统、无定时器、无 require、无 process；
 * - inspect 仅使用 Acorn 解析 AST，从不执行插件代码；
 * - invoke/load 使用独立 QuickJS/Wasm runtime，不向插件暴露宿主对象；
 * - 单次编译与钩子调用硬超时 200ms，runtime 内存上限 32MB；
 * - 仅注入契约规定的纯同步 utils（带 256KB 单输入限额防阻塞）。
 */
const crypto = require('node:crypto');
const readline = require('node:readline');
const { acorn, initQuickJS } = require('./plugin_runtime_vendor.cjs');

const MAX_PLUGIN_BYTES = 512 * 1024;
const MAX_META_BYTES = 64 * 1024;
const MAX_UTIL_INPUT_BYTES = 256 * 1024;
const MAX_LOGS_PER_CALL = 50;
const MAX_LOG_LEN = 1024;
const HOOK_TIMEOUT_MS = 200;
const RUNTIME_MEMORY_BYTES = 32 * 1024 * 1024;
const RUNTIME_STACK_BYTES = 512 * 1024;

const KEY_RE = /^[a-z0-9][a-z0-9-]{0,29}$/;
const VENDOR_RE = /^[a-z0-9][a-z0-9-]{0,63}$/;
const SETTING_KEY_RE = /^[A-Za-z_][A-Za-z0-9_]{0,31}$/;
const HEADER_NAME_RE = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
const VALID_KINDS = new Set(['text', 'video', 'image', 'audio']);
const VALID_AUTH_TYPES = new Set(['none', 'bearer', 'header', 'query', 'custom']);
const VALID_HTTP_METHODS = new Set(['GET', 'POST', 'PUT', 'PATCH', 'DELETE']);
const KNOWN_HOOKS = new Set([
  'buildPrepareRequests',
  'parsePrepareResponses',
  'buildSubmitRequest',
  'parseSubmitResponse',
  'buildQueryRequest',
  'parseQueryResponse',
  'buildCancelRequest',
  'classifyError',
  'buildCheckRequest',
  'buildImportRequest',
  'parseImportResponse',
]);
const qjsPromise = initQuickJS();

function checkInputSize(value, name) {
  const str = String(value ?? '');
  if (Buffer.byteLength(str, 'utf8') > MAX_UTIL_INPUT_BYTES) {
    throw new Error(`utils.${name} 输入超过 256KB 上限`);
  }
  return str;
}

function toBase64Url(buf) {
  return buf.toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
}

function createUtils(logs) {
  return Object.freeze({
    uuid() {
      return crypto.randomUUID();
    },
    unixNow() {
      return Math.floor(Date.now() / 1000);
    },
    base64(s) {
      const str = checkInputSize(s, 'base64');
      return Buffer.from(str, 'utf8').toString('base64');
    },
    base64Decode(s) {
      const str = checkInputSize(s, 'base64Decode');
      return Buffer.from(str, 'base64').toString('utf8');
    },
    base64URL(s) {
      const str = checkInputSize(s, 'base64URL');
      return toBase64Url(Buffer.from(str, 'utf8'));
    },
    sha256(s) {
      const str = checkInputSize(s, 'sha256');
      return crypto.createHash('sha256').update(str, 'utf8').digest('hex');
    },
    hmacSHA256(key, msg) {
      const k = checkInputSize(key, 'hmacSHA256(key)');
      const m = checkInputSize(msg, 'hmacSHA256(msg)');
      return crypto.createHmac('sha256', Buffer.from(k, 'utf8')).update(m, 'utf8').digest('hex');
    },
    hmacSHA256Hex(hexKey, msg) {
      const hk = checkInputSize(hexKey, 'hmacSHA256Hex(hexKey)');
      const m = checkInputSize(msg, 'hmacSHA256Hex(msg)');
      if (!/^[0-9a-fA-F]*$/.test(hk) || hk.length % 2 !== 0) {
        throw new Error('hmacSHA256Hex 的 hexKey 必须是合法偶数位十六进制字符串');
      }
      return crypto.createHmac('sha256', Buffer.from(hk, 'hex')).update(m, 'utf8').digest('hex');
    },
    jwtSignHS256(claims, secret) {
      const payload = checkInputSize(typeof claims === 'string' ? claims : JSON.stringify(claims ?? {}), 'jwtSignHS256(claims)');
      const key = checkInputSize(secret, 'jwtSignHS256(secret)');
      const header = toBase64Url(Buffer.from('{"alg":"HS256","typ":"JWT"}', 'utf8'));
      const body = toBase64Url(Buffer.from(payload, 'utf8'));
      const sig = toBase64Url(crypto.createHmac('sha256', key).update(`${header}.${body}`, 'utf8').digest());
      return `${header}.${body}.${sig}`;
    },
    jwtSignRS256(claims, pem) {
      const payload = checkInputSize(typeof claims === 'string' ? claims : JSON.stringify(claims ?? {}), 'jwtSignRS256(claims)');
      const key = checkInputSize(pem, 'jwtSignRS256(pem)');
      const header = toBase64Url(Buffer.from('{"alg":"RS256","typ":"JWT"}', 'utf8'));
      const body = toBase64Url(Buffer.from(payload, 'utf8'));
      const signer = crypto.createSign('RSA-SHA256');
      signer.update(`${header}.${body}`, 'utf8');
      signer.end();
      const sig = toBase64Url(signer.sign(key));
      return `${header}.${body}.${sig}`;
    },
    log(msg) {
      if (logs.length >= MAX_LOGS_PER_CALL) return;
      logs.push(String(msg ?? '').slice(0, MAX_LOG_LEN));
    },
  });
}

function assertCode(code) {
  if (typeof code !== 'string' || !code.trim()) throw new Error('插件代码为空');
  if (Buffer.byteLength(code, 'utf8') > MAX_PLUGIN_BYTES) throw new Error('插件文件超过 512KB 上限');
}

function propertyName(node) {
  if (!node.computed && node.key.type === 'Identifier') return node.key.name;
  if (node.key.type === 'Literal' && (typeof node.key.value === 'string' || typeof node.key.value === 'number')) return String(node.key.value);
  throw new Error('对象属性名必须是静态字面量');
}

function isFunctionNode(node) {
  return node && (node.type === 'FunctionExpression' || node.type === 'ArrowFunctionExpression');
}

function staticValue(node, constants) {
  if (!node) throw new Error('缺少静态值');
  if (node.type === 'Literal') {
    if (node.regex) throw new Error('正则表达式不是静态清单值');
    return node.value;
  }
  if (node.type === 'Identifier' && Object.prototype.hasOwnProperty.call(constants, node.name)) return constants[node.name];
  if (node.type === 'UnaryExpression' && ['+', '-'].includes(node.operator)) {
    const value = staticValue(node.argument, constants);
    if (typeof value === 'number') return node.operator === '-' ? -value : value;
  }
  if (node.type === 'TemplateLiteral' && node.expressions.length === 0) return node.quasis.map((q) => q.value.cooked).join('');
  if (node.type === 'ArrayExpression') return node.elements.map((item) => {
    if (!item || item.type === 'SpreadElement') throw new Error('数组清单不支持空项或展开语法');
    return staticValue(item, constants);
  });
  if (node.type === 'ObjectExpression') {
    const out = {};
    for (const prop of node.properties) {
      if (prop.type !== 'Property' || prop.kind !== 'init' || prop.method || prop.shorthand) throw new Error('对象清单不支持 getter、setter、方法或展开语法');
      const key = propertyName(prop);
      if (key === '__proto__' || key === 'constructor' || key === 'prototype') throw new Error(`清单属性名不允许使用 ${key}`);
      out[key] = staticValue(prop.value, constants);
    }
    return out;
  }
  throw new Error(`meta 含动态值（${node.type}），静态预检拒绝`);
}

function analyzeStatic(code) {
  assertCode(code);
  const ast = acorn.parse(code, { ecmaVersion: 'latest', sourceType: 'script', allowHashBang: true });
  const constants = Object.create(null);
  for (const stmt of ast.body) {
    if (stmt.type !== 'VariableDeclaration') continue;
    for (const decl of stmt.declarations) {
      if (decl.id.type === 'Identifier' && decl.init && decl.init.type === 'Literal') constants[decl.id.name] = decl.init.value;
    }
  }
  let exportNode = null;
  for (const stmt of ast.body) {
    if (stmt.type === 'ExpressionStatement' && stmt.expression.type === 'AssignmentExpression') {
      const left = stmt.expression.left;
      if (left.type === 'MemberExpression' && !left.computed && left.object.type === 'Identifier' && left.object.name === 'module' && left.property.name === 'exports') exportNode = stmt.expression.right;
      if (left.type === 'MemberExpression' && left.object.type === 'Identifier' && left.object.name === 'exports' && left.property.type === 'Identifier') {
        if (!exportNode) exportNode = null;
      }
    }
  }
  if (!exportNode || exportNode.type !== 'ObjectExpression') throw new Error('静态预检无法解析 module.exports 对象');
  const entries = new Map();
  for (const prop of exportNode.properties) {
    if (prop.type !== 'Property' || prop.kind !== 'init' || prop.method || prop.shorthand) throw new Error('导出对象必须使用静态属性声明');
    entries.set(propertyName(prop), prop.value);
  }
  const metaNode = entries.get('meta');
  if (!metaNode || metaNode.type !== 'ObjectExpression') throw new Error('静态预检无法解析导出的 meta 对象');
  const meta = staticValue(metaNode, constants);
  const hooks = [];
  for (const [key, value] of entries) if (key !== 'meta' && isFunctionNode(value)) hooks.push(key);
  const exported = { meta };
  for (const key of hooks) exported[key] = function staticHookMarker() {};
  const report = validateMetaAndHooks(exported);
  return report;
}

async function evaluateQuickJS(code, hookName = '', args = [], logs = []) {
  const QuickJS = await qjsPromise;
  const runtime = QuickJS.newRuntime();
  runtime.setMemoryLimit(RUNTIME_MEMORY_BYTES);
  runtime.setMaxStackSize(RUNTIME_STACK_BYTES);
  const deadline = Date.now() + HOOK_TIMEOUT_MS;
  runtime.setInterruptHandler(() => Date.now() > deadline);
  const context = runtime.newContext();
  const handles = [];
  const keep = (handle) => {
    if (handle && typeof handle.dispose === 'function') handles.push(handle);
    return handle;
  };
  try {
    const hostUtils = createUtils(logs);
    const bridge = context.newFunction('__hostUtils', (nameHandle, argsHandle) => {
      const name = context.getString(nameHandle);
      if (!Object.prototype.hasOwnProperty.call(hostUtils, name) || typeof hostUtils[name] !== 'function') {
        throw new Error(`不允许的 utils 方法: ${name}`);
      }
      let callArgs;
      try { callArgs = JSON.parse(context.getString(argsHandle)); }
      catch { throw new Error('utils 参数 JSON 无效'); }
      if (!Array.isArray(callArgs)) throw new Error('utils 参数必须为数组');
      const result = hostUtils[name](...callArgs);
      return context.newString(JSON.stringify(result === undefined ? null : result));
    });
    keep(bridge);
    context.setProp(context.global, '__hostUtils', bridge);
    const setup = context.evalCode(`
      (function(){
        var bridge=globalThis.__hostUtils;
        delete globalThis.__hostUtils;
        var names=${JSON.stringify(Object.keys(hostUtils))};
        var out={};
        names.forEach(function(name){out[name]=function(){return JSON.parse(bridge(name,JSON.stringify(Array.prototype.slice.call(arguments))))}});
        out.log=function(message){bridge('log',JSON.stringify([message]));};
        globalThis.utils=Object.freeze(out);
        globalThis.module={exports:{}};
        globalThis.exports=module.exports;
      })();`);
    keep(context.unwrapResult(setup));
    const wrapped = `(function(module,exports,utils){\n"use strict";\n${code}\n})(module,exports,utils);`;
    keep(context.unwrapResult(context.evalCode(wrapped, 'plugin.js')));
    const exportsHandle = keep(context.getProp(keep(context.getProp(context.global, 'module')), 'exports'));
    const keysHandle = keep(context.getOwnPropertyNames(exportsHandle, { strings: true, numbersAsStrings: true }).unwrap());
    const hookNames = [];
    for (const keyHandle of keysHandle) {
      keep(keyHandle);
      const key = context.dump(keyHandle);
      if (key === 'meta') continue;
      const value = keep(context.getProp(exportsHandle, key));
      if (context.typeof(value) === 'function') hookNames.push(String(key));
    }
    const metaJsonHandle = context.evalCode(`JSON.stringify(module.exports.meta)`);
    const metaJsonValue = keep(context.unwrapResult(metaJsonHandle));
    const metaJson = context.dump(metaJsonValue);
    if (hookName) {
      if (!KNOWN_HOOKS.has(hookName)) throw new Error(`不允许调用未知钩子: ${hookName}`);
      const fn = keep(context.getProp(exportsHandle, hookName));
      if (context.typeof(fn) !== 'function') throw new Error(`插件未实现钩子: ${hookName}`);
      const call = context.evalCode(`(function(){var a=${JSON.stringify(Array.isArray(args) ? args : [])};return module.exports[${JSON.stringify(hookName)}].apply(null,a)})()`);
      const callValue = keep(context.unwrapResult(call));
      const result = cloneJsonValue(context.dump(callValue), `${hookName} 返回值`);
      return { meta: JSON.parse(metaJson || 'null'), hooks: hookNames, result };
    }
    return { meta: JSON.parse(metaJson || 'null'), hooks: hookNames };
  } catch (err) {
    if (Date.now() > deadline || /interrupted/i.test(err && err.message ? err.message : String(err))) {
      throw new Error(`QuickJS execution timed out after ${HOOK_TIMEOUT_MS}ms`);
    }
    throw err;
  } finally {
    for (let index = handles.length - 1; index >= 0; index -= 1) {
      try { handles[index].dispose(); } catch { /* QuickJS cleanup continues for remaining handles. */ }
    }
    context.dispose();
    runtime.dispose();
  }
}

function cloneJsonValue(value, label) {
  try {
    const serialized = JSON.stringify(value);
    if (serialized === undefined) return null;
    return JSON.parse(serialized);
  } catch (err) {
    throw new Error(`${label} 包含不可 JSON 序列化的值: ${err.message}`);
  }
}

function validateMetaAndHooks(exported) {
  const issues = [];
  const warnings = [];
  const pushIssue = (path, message) => issues.push({ path, message });

  const rawMeta = exported.meta;
  if (!rawMeta || typeof rawMeta !== 'object' || Array.isArray(rawMeta)) {
    pushIssue('meta', '缺少 meta 元数据对象');
    return { ok: false, meta: null, hooks: [], issues, warnings };
  }

  let meta;
  try {
    const encoded = JSON.stringify(rawMeta);
    if (Buffer.byteLength(encoded, 'utf8') > MAX_META_BYTES) {
      pushIssue('meta', 'meta 编码后超过 64KB 上限');
    }
    meta = JSON.parse(encoded);
  } catch (err) {
    pushIssue('meta', `meta 无法序列化为 JSON: ${err.message}`);
    return { ok: false, meta: null, hooks: [], issues, warnings };
  }

  if (meta.apiVersion !== 1) {
    pushIssue('meta.apiVersion', 'apiVersion 必须为 1');
  }
  if (typeof meta.key !== 'string' || !KEY_RE.test(meta.key)) {
    pushIssue('meta.key', 'key 必须为小写字母/数字/连字符，1-30 位');
  }
  if (typeof meta.name !== 'string' || !meta.name.trim()) {
    pushIssue('meta.name', 'name 不能为空');
  }
  if (meta.vendor !== undefined && meta.vendor !== '' && (typeof meta.vendor !== 'string' || !VENDOR_RE.test(meta.vendor))) {
    pushIssue('meta.vendor', 'vendor 必须为小写字母/数字/连字符，最多 64 位');
  }

  if (!meta.auth || typeof meta.auth !== 'object') {
    pushIssue('meta.auth', '缺少 auth 配置');
  } else if (!VALID_AUTH_TYPES.has(meta.auth.type)) {
    pushIssue('meta.auth.type', 'auth.type 仅支持 none / bearer / header / query / custom');
  } else if (meta.auth.type === 'header') {
    if (typeof meta.auth.name !== 'string' || !HEADER_NAME_RE.test(meta.auth.name)) {
      pushIssue('meta.auth.name', 'header 鉴权必须提供合法请求头名称');
    }
  } else if (meta.auth.type === 'query') {
    if (typeof meta.auth.name !== 'string' || !meta.auth.name.trim()) {
      pushIssue('meta.auth.name', 'query 鉴权必须提供非空参数名');
    }
  }

  const hooks = Object.keys(exported).filter((k) => k !== 'meta' && typeof exported[k] === 'function');
  const hookSet = new Set(hooks);
  for (const h of hooks) {
    if (!KNOWN_HOOKS.has(h)) {
      warnings.push({ path: h, message: `未识别的导出函数 ${h}（不影响运行）` });
    }
  }

  let endpointKind = '';
  let endpointMode = '';
  if (!meta.endpoints || typeof meta.endpoints !== 'object' || Array.isArray(meta.endpoints)) {
    pushIssue('meta.endpoints', '缺少 endpoints 声明');
  } else {
    const entries = Object.entries(meta.endpoints);
    if (entries.length !== 1) {
      pushIssue('meta.endpoints', '每个插件只能声明恰好一个能力类型（text / image / video / audio）');
    } else {
      const [kind, ep] = entries[0];
      endpointKind = kind;
      if (!VALID_KINDS.has(kind)) {
        pushIssue(`meta.endpoints.${kind}`, '能力类型必须是 text / image / video / audio');
      }
      if (!ep || typeof ep !== 'object') {
        pushIssue(`meta.endpoints.${kind}`, 'endpoint 配置必须为对象');
      } else {
        endpointMode = ep.mode;
        if (ep.mode !== 'sync' && ep.mode !== 'async') {
          pushIssue(`meta.endpoints.${kind}.mode`, 'mode 必须为 sync 或 async');
        }
        if (ep.method !== undefined && !VALID_HTTP_METHODS.has(String(ep.method).toUpperCase())) {
          pushIssue(`meta.endpoints.${kind}.method`, 'method 仅支持 GET/POST/PUT/PATCH/DELETE');
        }
        if (ep.path !== undefined && (typeof ep.path !== 'string' || !ep.path.startsWith('/') || ep.path.length > 200)) {
          pushIssue(`meta.endpoints.${kind}.path`, 'path 必须以 / 开头且不超过 200 字符');
        }
      }
    }
  }

  if (!hookSet.has('buildSubmitRequest')) pushIssue('buildSubmitRequest', '必须实现 buildSubmitRequest(ctx)');
  if (!hookSet.has('parseSubmitResponse')) pushIssue('parseSubmitResponse', '必须实现 parseSubmitResponse(ctx, resp)');
  if (endpointMode === 'async') {
    if (!hookSet.has('buildQueryRequest')) pushIssue('buildQueryRequest', 'async 协议必须实现 buildQueryRequest(ctx)');
    if (!hookSet.has('parseQueryResponse')) pushIssue('parseQueryResponse', 'async 协议必须实现 parseQueryResponse(ctx, resp)');
  }
  if (hookSet.has('buildPrepareRequests') !== hookSet.has('parsePrepareResponses')) {
    pushIssue('buildPrepareRequests', 'buildPrepareRequests 与 parsePrepareResponses 必须成对实现');
  }

  if (meta.channelSettings !== undefined) {
    if (!meta.channelSettings || typeof meta.channelSettings !== 'object' || Array.isArray(meta.channelSettings)) {
      pushIssue('meta.channelSettings', 'channelSettings 必须为对象');
    } else {
      for (const [k, s] of Object.entries(meta.channelSettings)) {
        if (!SETTING_KEY_RE.test(k)) {
          pushIssue(`meta.channelSettings.${k}`, '设置项键名不合法');
          continue;
        }
        if (!s || typeof s !== 'object') {
          pushIssue(`meta.channelSettings.${k}`, '设置项定义必须为对象');
          continue;
        }
        if (!['string', 'number', 'boolean', 'enum'].includes(s.type)) {
          pushIssue(`meta.channelSettings.${k}.type`, 'type 必须为 string/number/boolean/enum');
        }
        if (typeof s.label !== 'string' || !s.label.trim()) {
          pushIssue(`meta.channelSettings.${k}.label`, 'label 不能为空');
        }
        if (s.type === 'enum' && (!Array.isArray(s.options) || s.options.length === 0)) {
          pushIssue(`meta.channelSettings.${k}.options`, 'enum 类型必须提供非空 options');
        }
      }
    }
  }

  if (meta.poll !== undefined) {
    const p = meta.poll;
    if (!p || typeof p !== 'object') {
      pushIssue('meta.poll', 'poll 必须为对象');
    } else {
      for (const f of ['firstDelay', 'interval', 'maxInterval']) {
        if (p[f] !== undefined && (typeof p[f] !== 'number' || p[f] < 0)) {
          pushIssue(`meta.poll.${f}`, `${f} 必须为非负数字`);
        }
      }
      if (p.jitter !== undefined && (typeof p.jitter !== 'number' || p.jitter < 0 || p.jitter > 1)) {
        pushIssue('meta.poll.jitter', 'jitter 必须在 0 到 1 之间');
      }
    }
  }

  return {
    ok: issues.length === 0,
    meta,
    kind: endpointKind,
    mode: endpointMode,
    hooks,
    issues,
    warnings,
  };
}

async function handleCommand(cmd) {
  const start = Date.now();
  const logs = [];
  try {
    if (!cmd || typeof cmd !== 'object') {
      return { id: null, ok: false, error: '无效命令' };
    }
    const { id, op, code } = cmd;
    if (op === 'ping') {
      return { id, ok: true, nodeVersion: process.version };
    }
    if (op === 'inspect') {
      let report;
      try {
        report = analyzeStatic(code);
      } catch (err) {
        report = {
          ok: false,
          meta: null,
          kind: '',
          mode: '',
          hooks: [],
          issues: [{ path: 'static-analysis', message: err && err.message ? err.message : String(err) }],
          warnings: [],
        };
      }
      return {
        id,
        ok: report.ok,
        meta: report.meta,
        kind: report.kind,
        mode: report.mode,
        hooks: report.hooks,
        issues: report.issues,
        warnings: report.warnings,
        logs,
        durationMs: Date.now() - start,
      };
    }
    if (op === 'load') {
      const loaded = await evaluateQuickJS(code, '', [], logs);
      return { id, ok: true, meta: loaded.meta, hooks: loaded.hooks, logs, durationMs: Date.now() - start };
    }
    if (op === 'invoke') {
      const hookName = String(cmd.hook || '');
      const invoked = await evaluateQuickJS(code, hookName, cmd.args, logs);
      return {
        id,
        ok: true,
        result: invoked.result,
        logs,
        durationMs: Date.now() - start,
      };
    }
    return { id, ok: false, error: `不支持的 op: ${String(op)}` };
  } catch (err) {
    return {
      id: cmd && cmd.id !== undefined ? cmd.id : null,
      ok: false,
      error: err && err.message ? err.message : String(err),
      logs,
      durationMs: Date.now() - start,
    };
  }
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on('line', (line) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  let cmd;
  try {
    cmd = JSON.parse(trimmed);
  } catch (err) {
    process.stdout.write(JSON.stringify({ id: null, ok: false, error: `命令 JSON 解析失败: ${err.message}` }) + '\n');
    return;
  }
  handleCommand(cmd).then((resp) => {
    process.stdout.write(JSON.stringify(resp) + '\n');
  }).catch((err) => {
    process.stdout.write(JSON.stringify({ id: cmd && cmd.id, ok: false, error: err && err.message ? err.message : String(err) }) + '\n');
  });
});
