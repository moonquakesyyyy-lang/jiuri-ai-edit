/**
 * 原引擎任务列表的实时订阅。
 *
 * 原引擎没有事件总线，v2 后端把「轮询快照」适配成 SSE（`/legacy/jobs/stream`）。
 * 这里负责：
 * 1. 用 fetch + ReadableStream 消费 SSE（EventSource 无法携带 Authorization 头）；
 * 2. 断线指数退避重连；
 * 3. 连续失败后**降级为前端轮询**，保证弱网/代理环境下监视器仍然可用。
 */
import { apiClient } from './api-client';
import { legacyApi } from './legacy-api';
import type { LegacyJob } from '../types/legacy';

export type StreamMode = 'connecting' | 'sse' | 'polling' | 'stopped';

export interface LegacyJobsStreamHandlers {
  onJobs: (jobs: LegacyJob[]) => void;
  onError?: (message: string) => void;
  onModeChange?: (mode: StreamMode) => void;
}

const MAX_SSE_ATTEMPTS = 3;
const POLL_INTERVAL_MS = 2000;

export class LegacyJobsStream {
  private handlers: LegacyJobsStreamHandlers;
  private abortController: AbortController | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pollTimer: ReturnType<typeof setInterval> | null = null;
  private attempts = 0;
  private destroyed = false;
  private mode: StreamMode = 'stopped';

  constructor(handlers: LegacyJobsStreamHandlers) {
    this.handlers = handlers;
  }

  public start(): void {
    this.destroyed = false;
    this.attempts = 0;
    this.setMode('connecting');
    void this.connect();
  }

  public stop(): void {
    this.destroyed = true;
    this.setMode('stopped');
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.pollTimer) {
      clearInterval(this.pollTimer);
      this.pollTimer = null;
    }
    if (this.abortController) {
      this.abortController.abort();
      this.abortController = null;
    }
  }

  private setMode(mode: StreamMode): void {
    if (this.mode === mode) return;
    this.mode = mode;
    this.handlers.onModeChange?.(mode);
  }

  private async connect(): Promise<void> {
    if (this.destroyed) return;

    this.abortController = new AbortController();
    const bootstrap = apiClient.getBootstrap();
    const headers: Record<string, string> = { Accept: 'text/event-stream' };
    if (bootstrap.sessionToken) {
      headers.Authorization = `Bearer ${bootstrap.sessionToken}`;
    }

    try {
      const response = await fetch(legacyApi.jobStreamUrl(), {
        headers,
        signal: this.abortController.signal,
      });
      if (!response.ok) {
        throw new Error(`SSE 连接失败: HTTP ${response.status}`);
      }
      if (!response.body) {
        throw new Error('SSE 响应体为空');
      }

      this.attempts = 0;
      this.setMode('sse');

      const reader = response.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';

      while (!this.destroyed) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        let idx: number;
        while ((idx = buffer.indexOf('\n\n')) >= 0) {
          const frame = buffer.slice(0, idx);
          buffer = buffer.slice(idx + 2);
          this.handleFrame(frame);
        }
      }
      if (!this.destroyed) {
        throw new Error('SSE 流已结束');
      }
    } catch (err) {
      if (this.destroyed || (err as Error).name === 'AbortError') return;
      this.attempts += 1;
      this.handlers.onError?.((err as Error).message);
      if (this.attempts >= MAX_SSE_ATTEMPTS) {
        this.startPolling();
        return;
      }
      const delay = Math.min(1000 * Math.pow(2, this.attempts - 1), 8000);
      this.reconnectTimer = globalThis.setTimeout(() => {
        this.reconnectTimer = null;
        void this.connect();
      }, delay);
    }
  }

  private handleFrame(frame: string): void {
    let eventName = 'message';
    const dataLines: string[] = [];
    for (const rawLine of frame.split('\n')) {
      const line = rawLine.trim();
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (eventName === 'error') {
      this.handlers.onError?.(dataLines.join('') || '上游返回错误');
      return;
    }
    if (eventName !== 'snapshot') return;

    const payload = dataLines.join('');
    if (!payload) return;
    try {
      const parsed = JSON.parse(payload) as { jobs?: LegacyJob[] };
      if (Array.isArray(parsed.jobs)) {
        this.handlers.onJobs(parsed.jobs);
      }
    } catch {
      // 单帧解析失败不影响后续帧
    }
  }

  private startPolling(): void {
    if (this.destroyed || this.pollTimer) return;
    this.setMode('polling');
    const tick = async () => {
      if (this.destroyed) return;
      try {
        const res = await legacyApi.listJobs();
        this.handlers.onJobs(res.jobs ?? []);
      } catch (err) {
        this.handlers.onError?.((err as Error).message);
      }
    };
    void tick();
    this.pollTimer = setInterval(() => {
      void tick();
    }, POLL_INTERVAL_MS);
  }
}
