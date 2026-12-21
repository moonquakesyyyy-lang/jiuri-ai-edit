import type { TaskEventEnvelope, TaskSnapshot } from '../types/task';
import { apiClient } from './api-client';
import { mockBackend } from './mock-server';

export type EventCallback = (event: TaskEventEnvelope) => void;
export type SnapshotCallback = (snapshot: TaskSnapshot) => void;
export type ErrorCallback = (err: Error) => void;

export interface SubscriptionHandlers {
  onEvent?: EventCallback;
  onSnapshot?: SnapshotCallback;
  onError?: ErrorCallback;
  onComplete?: (finalState: string) => void;
}

export class TaskEventSubscriber {
  private taskId: string;
  private handlers: SubscriptionHandlers;
  private abortController: AbortController | null = null;
  private isDestroyed = false;
  private completed = false;
  private lastSeq = -1;
  private seenSeqs = new Set<number>();
  private reconnectAttempts = 0;
  private maxReconnectAttempts = 5;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private mockTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(taskId: string, handlers: SubscriptionHandlers) {
    this.taskId = taskId;
    this.handlers = handlers;
  }

  public async start(): Promise<void> {
    this.isDestroyed = false;

    // 1. 先获取快照
    try {
      const snapshot = await apiClient.getTaskSnapshot(this.taskId);
      if (this.handlers.onSnapshot) {
        this.handlers.onSnapshot(snapshot);
      }
      this.lastSeq = Math.max(this.lastSeq, snapshot.seq ?? -1);

      if (['succeeded', 'failed', 'cancelled'].includes(snapshot.state)) {
        this.emitComplete(snapshot.state);
        return;
      }
    } catch (err) {
      console.warn(`[SSE] 初始化获取任务快照失败 (${this.taskId})`, err);
    }

    // 2. 建立连接（Mock 模式或真实 SSE 流）
    if (apiClient.isMockEnabled()) {
      this.startMockSubscription();
    } else {
      this.connect();
    }
  }

  private startMockSubscription(): void {
    const pollInterval = 200;
    const poll = () => {
      this.mockTimer = null;
      if (this.isDestroyed) return;

      const events = mockBackend.getEvents(this.taskId, this.lastSeq);
      for (const ev of events) {
        this.handleIncomingEvent(ev);
        if (['succeeded', 'failed', 'cancelled'].includes(ev.state)) {
          return;
        }
      }

      // 轮询定时器只依赖宿主全局对象：测试环境拆除后不再引用 window。
      this.mockTimer = globalThis.setTimeout(poll, pollInterval);
    };

    this.mockTimer = globalThis.setTimeout(poll, 100);
  }

  private async connect(): Promise<void> {
    if (this.isDestroyed) return;

    this.abortController = new AbortController();
    const bootstrap = apiClient.getBootstrap();
    const base = bootstrap.apiBaseUrl.replace(/\/+$/, '');
    const query = this.lastSeq >= 0 ? `?after_seq=${this.lastSeq}` : '';
    const url = `${base}/api/v1/tasks/${this.taskId}/events${query}`;

    const headers: Record<string, string> = {
      Accept: 'text/event-stream',
    };
    if (bootstrap.sessionToken) {
      headers.Authorization = `Bearer ${bootstrap.sessionToken}`;
    }

    try {
      const response = await fetch(url, {
        headers,
        signal: this.abortController.signal,
      });

      if (!response.ok) {
        throw new Error(`SSE 连接失败: HTTP ${response.status}`);
      }

      if (!response.body) {
        throw new Error('SSE 响应体为空');
      }

      this.reconnectAttempts = 0;

      const reader = response.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';

      while (!this.isDestroyed) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        let idx: number;
        // 严格按照 SSE 规范与后端约定的 \n\n 分帧
        while (!this.isDestroyed && (idx = buffer.indexOf('\n\n')) >= 0) {
          const frame = buffer.slice(0, idx);
          buffer = buffer.slice(idx + 2);

          const lines = frame.split('\n');
          const dataLines: string[] = [];
          for (const line of lines) {
            const trimmed = line.trim();
            if (trimmed.startsWith('data:')) {
              dataLines.push(trimmed.slice(5).trim());
            }
          }

          const dataStr = dataLines.join('');
          if (dataStr) {
            try {
              const event: TaskEventEnvelope = JSON.parse(dataStr);
              this.handleIncomingEvent(event);
            } catch (jsonErr) {
              console.warn('[SSE] 解析事件数据失败:', dataStr, jsonErr);
            }
          }
        }
      }
    } catch (err) {
      if (this.isDestroyed) return;

      if ((err as Error).name === 'AbortError') {
        return;
      }

      console.warn(`[SSE] 连接中断 (${this.taskId})，准备重连...`, err);
      if (this.handlers.onError) {
        this.handlers.onError(err as Error);
      }
      this.scheduleReconnect();
    }
  }

  private handleIncomingEvent(event: TaskEventEnvelope): void {
    // 1. 处理 resync 协议：后端发出的全量快照重置
    if ((event as any).event_type === 'resync' && event.result) {
      const snapshot = event.result as unknown as TaskSnapshot;
      if (this.handlers.onSnapshot) {
        this.handlers.onSnapshot(snapshot);
      }
      this.lastSeq = Math.max(this.lastSeq, snapshot.seq ?? event.seq);
      return;
    }

    // 2. 严格按 seq 去重
    if (this.seenSeqs.has(event.seq)) {
      return;
    }
    this.seenSeqs.add(event.seq);

    // 3. 检查是否有较大断层
    if (this.lastSeq >= 0 && event.seq > this.lastSeq + 1) {
      this.syncSnapshot();
    }

    this.lastSeq = Math.max(this.lastSeq, event.seq);

    if (this.handlers.onEvent) {
      this.handlers.onEvent(event);
    }

    // 4. 终态处理
    if (['succeeded', 'failed', 'cancelled'].includes(event.state)) {
      this.unsubscribe();
      this.emitComplete(event.state);
    }
  }

  /** 一个订阅器只报一次终态：同一块数据里的多个终态帧、快照与事件同时报终态都不会重复回调。 */
  private emitComplete(state: string): void {
    if (this.completed) return;
    this.completed = true;
    this.handlers.onComplete?.(state);
  }

  private async syncSnapshot(): Promise<void> {
    try {
      const snapshot = await apiClient.getTaskSnapshot(this.taskId);
      if (this.handlers.onSnapshot) {
        this.handlers.onSnapshot(snapshot);
      }
      this.lastSeq = Math.max(this.lastSeq, snapshot.seq ?? this.lastSeq);
    } catch (err) {
      console.warn('[SSE] 补偿同步快照失败', err);
    }
  }

  private scheduleReconnect(): void {
    if (this.isDestroyed) return;

    if (this.reconnectAttempts >= this.maxReconnectAttempts) {
      console.error(`[SSE] 达到最大重连次数 (${this.maxReconnectAttempts})，终止重连`);
      this.syncSnapshot();
      return;
    }

    this.reconnectAttempts++;
    const delay = Math.min(1000 * Math.pow(2, this.reconnectAttempts - 1), 10000);

    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
    }

    this.reconnectTimer = globalThis.setTimeout(async () => {
      this.reconnectTimer = null;
      if (this.isDestroyed) return;
      await this.syncSnapshot();
      this.connect();
    }, delay);
  }

  public unsubscribe(): void {
    this.isDestroyed = true;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.mockTimer) {
      clearTimeout(this.mockTimer);
      this.mockTimer = null;
    }
    if (this.abortController) {
      this.abortController.abort();
      this.abortController = null;
    }
  }

  public stop(): void {
    this.unsubscribe();
  }
}
