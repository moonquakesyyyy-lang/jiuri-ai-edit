'use strict';
/**
 * Electron 主进程侧的私有控制协议客户端。
 *
 * 只做三件事：拉起 guardian、按 JSONL 收发、把 worker 事件转成 EventEmitter 事件。
 * 不解析业务、不落盘、不打印 secret。
 */
const { spawn } = require('node:child_process');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const path = require('node:path');

function withBundledCa(env, base) {
  const result = {...env};
  const bundle = path.join(base || '', '_internal', 'certifi', 'cacert.pem');
  if (!result.SSL_CERT_FILE && !result.SSL_CERT_DIR && fs.existsSync(bundle)) {
    result.SSL_CERT_FILE = bundle;
  }
  return result;
}

const PROTOCOL_VERSION = 1;
const MAX_LINE_BYTES = 64 * 1024;
const DEFAULT_TIMEOUTS = {
  INIT: 30000,
  START: 35000,
  APP_INFO: 5000,
  LEGACY_INFO: 5000,
  LEGACY_HEALTH: 5000,
  LEGACY_INVENTORY: 95000,
  LEGACY_RESTART: 95000,
  STOP: 20000,
};

class BackendClient extends EventEmitter {
  constructor({ exe, args = [], cwd, env, log = () => {} }) {
    super();
    this.exe = exe;
    this.args = args;
    this.cwd = cwd;
    this.env = withBundledCa(env, cwd);
    this.log = log;
    this.child = null;
    this.pending = new Map();
    this.seq = 0;
    this.buffer = '';
    this.exited = false;
    this.exitInfo = null;
    this.eventWaiters = new Map();
    this.stopping = false;
  }

  get pid() {
    return this.child ? this.child.pid : 0;
  }

  start(initArgs, { readyTimeout = 45000 } = {}) {
    if (this.child) throw new Error('backend 已启动');
    this.child = spawn(this.exe, this.args, {
      cwd: this.cwd,
      env: this.env,
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
      shell: false,
    });
    this.child.stdout.setEncoding('utf8');
    this.child.stderr.setEncoding('utf8');
    this.child.stdout.on('data', (chunk) => this._onStdout(chunk));
    this.child.stderr.on('data', (chunk) => {
      for (const line of String(chunk).split(/\r?\n/)) {
        if (line.trim()) this.log('[backend] ' + line);
      }
    });
    this.child.on('error', (err) => {
      this.log('[backend] spawn 失败: ' + err.message);
      this._failAll(new Error('backend 进程启动失败: ' + err.message));
    });
    this.child.on('exit', (code, signal) => {
      this.exited = true;
      this.exitInfo = { code, signal };
      this._failAll(new Error(`backend 进程已退出 (code=${code})`));
      this.emit('exit', this.exitInfo);
    });

    return (async () => {
      const init = await this.request('INIT', initArgs, DEFAULT_TIMEOUTS.INIT);
      const ready = await this.waitEvent('READY', readyTimeout);
      return { init, ready };
    })();
  }

  _onStdout(chunk) {
    this.buffer += chunk;
    for (;;) {
      const index = this.buffer.indexOf('\n');
      if (index < 0) break;
      const line = this.buffer.slice(0, index).replace(/\r$/, '');
      this.buffer = this.buffer.slice(index + 1);
      if (!line) continue;
      if (Buffer.byteLength(line, 'utf8') > MAX_LINE_BYTES) {
        this.log('[backend] 协议行超长，丢弃');
        continue;
      }
      let message;
      try {
        message = JSON.parse(line);
      } catch {
        this.log('[backend] 非 JSON 输出被丢弃');
        continue;
      }
      this._dispatch(message);
    }
    if (Buffer.byteLength(this.buffer, 'utf8') > MAX_LINE_BYTES) {
      this.buffer = '';
      this.log('[backend] 未成行缓冲超长，丢弃');
    }
  }

  _dispatch(message) {
    if (message.protocol !== PROTOCOL_VERSION) {
      this.log('[backend] 协议版本不匹配，丢弃');
      return;
    }
    if (typeof message.id === 'string' && this.pending.has(message.id)) {
      const entry = this.pending.get(message.id);
      this.pending.delete(message.id);
      clearTimeout(entry.timer);
      if (message.ok) entry.resolve(message.result || {});
      else {
        const err = new Error(message.error?.message || 'backend 返回错误');
        err.code = message.error?.code || 'E_INTERNAL';
        err.detail = message.error?.detail || '';
        entry.reject(err);
      }
      return;
    }
    if (typeof message.event === 'string') {
      const waiters = this.eventWaiters.get(message.event);
      if (waiters && waiters.length) {
        const waiter = waiters.shift();
        clearTimeout(waiter.timer);
        waiter.resolve(message);
      }
      this.emit('event', message);
      this.emit(message.event, message);
    }
  }

  waitEvent(name, timeoutMs) {
    return new Promise((resolve, reject) => {
      const waiter = {
        resolve,
        timer: setTimeout(() => {
          const list = this.eventWaiters.get(name) || [];
          const index = list.indexOf(waiter);
          if (index >= 0) list.splice(index, 1);
          reject(new Error(`等待 ${name} 事件超时`));
        }, timeoutMs),
      };
      const list = this.eventWaiters.get(name) || [];
      list.push(waiter);
      this.eventWaiters.set(name, list);
    });
  }

  request(op, args = {}, timeoutMs) {
    if (!this.child || this.exited) {
      return Promise.reject(new Error('backend 未运行'));
    }
    const id = `m${++this.seq}`;
    const limit = timeoutMs || DEFAULT_TIMEOUTS[op] || 30000;
    const payload = { protocol: PROTOCOL_VERSION, id, op, args };
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        const err = new Error(`${op} 超时 (${limit}ms)`);
        err.code = 'E_TIMEOUT';
        reject(err);
      }, limit);
      this.pending.set(id, { resolve, reject, timer, op });
      try {
        this._write(payload);
      } catch (err) {
        clearTimeout(timer);
        this.pending.delete(id);
        reject(err);
      }
    });
  }

  _write(payload) {
    const line = JSON.stringify(payload) + '\n';
    if (Buffer.byteLength(line, 'utf8') > MAX_LINE_BYTES) {
      throw new Error('控制消息超过 64 KiB');
    }
    this.child.stdin.write(line, 'utf8');
  }

  _failAll(error) {
    for (const [, entry] of this.pending) {
      clearTimeout(entry.timer);
      entry.reject(error);
    }
    this.pending.clear();
    for (const [, waiters] of this.eventWaiters) {
      for (const waiter of waiters) {
        clearTimeout(waiter.timer);
        waiter.reject(error);
      }
    }
    this.eventWaiters.clear();
  }

  /**
   * 停止后端：STOP 回应与等待退出**共享**同一个期限，不各等一次。
   * 上一版先等 20s 回应再等 20s 退出，正常关闭最坏 40s，超出方案 §3.4 的 20s 总期限。
   */
  async stop(timeoutMs = DEFAULT_TIMEOUTS.STOP) {
    if (!this.child || this.exited) return;
    this.stopping = true;
    const deadline = Date.now() + Math.max(0, timeoutMs);
    const remaining = () => Math.max(0, deadline - Date.now());
    try {
      await this.request('STOP', {}, Math.max(1, remaining()));
    } catch (err) {
      this.log('[backend] STOP 请求失败: ' + err.message);
    }
    const exited = await this._waitExit(remaining());
    if (!exited) {
      this.log('[backend] 停止超时，强制结束 guardian');
      this.kill();
      await this._waitExit(2000);
    }
  }

  _waitExit(timeoutMs) {
    if (this.exited) return Promise.resolve(true);
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        this.removeListener('exit', onExit);
        resolve(false);
      }, timeoutMs);
      const onExit = () => {
        clearTimeout(timer);
        resolve(true);
      };
      this.once('exit', onExit);
    });
  }

  kill() {
    if (!this.child || this.exited) return;
    try {
      this.child.kill();
    } catch {
      /* 已退出 */
    }
  }
}

module.exports = { BackendClient, withBundledCa, PROTOCOL_VERSION, MAX_LINE_BYTES, DEFAULT_TIMEOUTS };
