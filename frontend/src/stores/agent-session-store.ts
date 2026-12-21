/**
 * 透明 Agent 会话 store：所有状态来自服务端（事件 + 快照），本地不编造进度。
 *
 * 关键约定：
 *  - 事件是唯一增量来源（seq 单调、可重放）；刷新快照只是补齐视图。
 *  - 事件回补和 SSE 是同一份权威序列的两条通道：任何一次刷新都要按 lastSeq 补齐，
 *    不能只更新快照——否则断线/切页回来界面停在旧状态（FIX-06）。
 *  - 发消息用 client_message_id 幂等：双击/重发不会产生两轮。
 *  - 有副作用的动作（开始制作）必须等服务端确认摘要，前端不能自己跳过。
 */
import { defineStore } from 'pinia';
import { computed, ref } from 'vue';
import {
  agentSessionApi,
  type AgentEvent,
  type AgentPlan,
  type AgentSessionMessage,
  type AgentSessionSnapshot,
  type AgentToolSpec,
} from '../services/agent-session-api';
import { createSseParser } from '../services/sse-frames';
import { ApiError } from '../services/api-client';
import { summarizeAgentActivity } from '../utils/agent-activity';

/** 本地只留最近这么多条事件；更早的靠 lastSeq 回补，不做假缓存。 */
const EVENTS_WINDOW = 400;
/** 一次回补最多翻这么多页，防止服务端异常时死循环。 */
const MAX_BACKFILL_PAGES = 20;
/** 断线重连：只在「这一轮还在跑」时退避重连，且有上限。 */
const RECONNECT_DELAYS_MS = [400, 800, 1600, 3200, 6400];
const MAX_RECONNECT_ATTEMPTS = RECONNECT_DELAYS_MS.length;
/** 这些事件代表状态变化，需要回查快照；tool_* 已经由事件自己渲染。 */
const STATE_EVENTS = new Set([
  'plan_proposed', 'plan_diff', 'execution_state', 'confirmation_required',
  'confirmation_decided', 'run_finished', 'run_failed', 'artifact_verified',
  'session_created', 'execution_result',
  'story_draft_updated',
  'subtitle_draft_updated',
  'precut_draft_updated',
]);

/** 出片结束后服务端写回对话的结果（P1-4）。 */
export interface ExecutionResultFile {
  index: number;
  path: string;
  name: string;
  exists: boolean;
  size_bytes: number;
}
export interface ExecutionResult {
  seq: number;
  task_id: string;
  kind: string;
  state: 'succeeded' | 'failed' | 'cancelled' | string;
  files: ExecutionResultFile[];
  output_dir: string;
  text: string;
  error?: { code?: string; message?: string; detail?: string } | null;
}

const TERMINAL_EVENTS = new Set(['run_finished', 'run_failed']);

export type ToolCardStatus = 'running' | 'ok' | 'failed' | 'unknown';

export interface ToolCard {
  /** Vue key：一次工具调用一个稳定 id，重复渲染不会错位。 */
  key: string;
  id: string;
  tool: string;
  label: string;
  args: Record<string, unknown>;
  status: ToolCardStatus;
  result?: Record<string, unknown>;
  error?: string;
  elapsedMs?: number;
  /** 结果补出来的卡（started 已被窗口裁掉），标出来便于排查，不伪装成完整调用。 */
  orphan?: boolean;
  seq: number;
}

export interface EnsureSessionOptions {
  createIfMissing?: boolean;
  forceSelectionRead?: boolean;
}

export const useAgentSessionStore = defineStore('agentSession', () => {
  const sessionId = ref('');
  const snapshot = ref<AgentSessionSnapshot | null>(null);
  const messages = ref<AgentSessionMessage[]>([]);
  const events = ref<AgentEvent[]>([]);
  const lastSeq = ref(0);
  const streaming = ref(false);
  const sending = ref(false);
  const error = ref('');
  const invalidSelection = ref<string | null>(null);

  let streamController: AbortController | null = null;
  let streamGeneration = 0;
  let streamForSession = '';
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let reconnectAttempt = 0;
  let refreshing = false;
  let refreshQueued = false;
  let refreshInFlight: Promise<void> | null = null;
  let sessionGeneration = 0;
  let ensuring: Promise<boolean> | null = null;
  let resetting: Promise<void> | null = null;
  const workspaceKey = 'jiuri_active_workspace_v1';
  let savedWorkspace = 'agent';
  try { savedWorkspace = localStorage.getItem(workspaceKey) || 'agent'; } catch {}
  let selectedWorkspace = (['agent', 'mix', 'replicate', 'hypit'].includes(savedWorkspace) ? savedWorkspace : 'agent') as 'agent' | 'mix' | 'replicate' | 'hypit';
  let selectionRevision: number | null = null;
  let selectionNeedsRead = true;
  let createdUnselected = '';
  function validRevision(value: unknown): value is number {
    return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
  }
  function validateSelection(value: { session_id: string; revision: number }) {
    if (!value || typeof value.session_id !== 'string' || !validRevision(value.revision)) {
      throw new Error('服务端会话选择版本无效，请重新读取');
    }
    return value;
  }
  function forgetView() {
    stopEventStream();
    sessionId.value = '';
    snapshot.value = null;
    messages.value = [];
    events.value = [];
    lastSeq.value = 0;
    sending.value = false;
  }

  const session = computed(() => snapshot.value?.session ?? null);
  const workspace = computed(() => snapshot.value?.session.workspace || selectedWorkspace);
  const plan = computed<AgentPlan | null>(() => snapshot.value?.plan ?? null);
  const manifest = computed(
    () => snapshot.value?.manifest ?? { revision: 0, assets: [], errors: [] }
  );
  const pendingConfirmations = computed(() => snapshot.value?.pending_confirmations ?? []);
  const tools = computed<AgentToolSpec[]>(() => snapshot.value?.tools ?? []);
  const running = computed(
    () => sending.value || snapshot.value?.session?.state === 'running'
  );
  /** 轮次已结束，但出片/预览任务还在跑（watching_tasks 非空）：「停止等待」要能取消它。 */
  const taskActive = computed(() => (snapshot.value?.watching_tasks?.length ?? 0) > 0);

  /**
   * 工具卡：只展示真实发生过的工具调用（started → result 按 tool_call_id 配对）。
   *
   * FIX-07：
   *  - 配对用唯一 id，不再用固定字符串（否则两轮模型解析互相覆盖，后一轮永远「执行中」）；
   *  - 同一 seq 重复投递只算一次；
   *  - started 被窗口裁掉时用结果补卡，不能把真实调用整条丢掉；
   *  - 这一轮已经结束却没收到的结果，标成「未知」，不许永远转圈，也不许说成失败。
   */
  const toolCards = computed<ToolCard[]>(() => {
    const byId = new Map<string, ToolCard>();
    const order: string[] = [];
    const resolved = new Set<string>();
    let lastTerminalSeq = 0;
    for (const event of events.value) {
      if (TERMINAL_EVENTS.has(event.type)) lastTerminalSeq = event.seq;
    }
    for (const event of events.value) {
      const payload = (event.payload || {}) as Record<string, unknown>;
      const id = String(payload.tool_call_id ?? '');
      if (event.type === 'tool_started') {
        if (!id || byId.has(id)) continue;
        byId.set(id, {
          key: id,
          id,
          tool: String(payload.tool || ''),
          label: String(payload.label || payload.tool || ''),
          args: (payload.args as Record<string, unknown>) || {},
          status: 'running',
          seq: event.seq,
        });
        order.push(id);
      } else if (event.type === 'tool_result') {
        // 同一 id 的第二条结果不覆盖第一条（重放/重复投递）
        if (!id || resolved.has(id)) continue;
        resolved.add(id);
        const failure = payload.error as Record<string, unknown> | null;
        const ok = Boolean(payload.ok);
        const existing = byId.get(id);
        if (existing) {
          existing.status = ok ? 'ok' : 'failed';
          existing.result = (payload.result as Record<string, unknown>) || {};
          existing.error = failure ? String(failure.message || failure.code || '') : '';
          existing.elapsedMs = Number(payload.elapsed_ms || 0);
        } else {
          byId.set(id, {
            key: id,
            id,
            tool: String(payload.tool || ''),
            label: String(payload.tool || ''),
            args: {},
            status: ok ? 'ok' : 'failed',
            result: (payload.result as Record<string, unknown>) || {},
            error: failure ? String(failure.message || failure.code || '') : '',
            elapsedMs: Number(payload.elapsed_ms || 0),
            orphan: true,
            seq: event.seq,
          });
          order.push(id);
        }
      }
    }
    const cards = order.map((id) => byId.get(id) as ToolCard);
    for (const card of cards) {
      if (card.status === 'running' && lastTerminalSeq > card.seq) {
        card.status = 'unknown';
      }
    }
    return cards;
  });

  const executionResults = computed<ExecutionResult[]>(() =>
    events.value
      .filter((event) => event.type === 'execution_result')
      .map((event) => {
        const p = (event.payload || {}) as Record<string, unknown>;
        return {
          seq: event.seq,
          task_id: String(p.task_id || ''),
          kind: String(p.kind || ''),
          state: String(p.state || ''),
          files: Array.isArray(p.files) ? (p.files as ExecutionResultFile[]) : [],
          output_dir: String(p.output_dir || ''),
          text: String(p.text || ''),
          error: (p.error as ExecutionResult['error']) ?? null,
        };
      })
  );

  const activitySummary = computed(() => summarizeAgentActivity(sessionId.value, events.value, toolCards.value, snapshot.value));

  /** 同一 seq 只算一次；窗口内按 seq 有序，配对才不会错行。 */
  function ingest(event: AgentEvent, autoRefresh = true): boolean {
    if (!event || typeof event.seq !== 'number' || !Number.isFinite(event.seq)) return false;
    if (events.value.some((item) => item.seq === event.seq)) return false;
    events.value = [...events.value, event]
      .sort((a, b) => a.seq - b.seq)
      .slice(-EVENTS_WINDOW);
    if (event.seq > lastSeq.value) lastSeq.value = event.seq;
    if (autoRefresh && STATE_EVENTS.has(event.type)) void refresh();
    return true;
  }

  /**
   * 按 lastSeq 分页回补事件（FIX-06）。
   *
   * SSE 只是「快通道」；回补才是保证不丢事件的那条路。翻页直到追上 latest_seq，
   * 或者服务端没有更多事件为止；会话中途被切换就立刻放弃，避免把别人的事件写进来。
   */
  /** 回补；返回是否补到了状态类事件（补到就需要再刷一次快照）。 */
  async function backfillEvents(): Promise<boolean> {
    const sid = sessionId.value;
    const generation = sessionGeneration;
    let sawState = false;
    if (!sid) return false;
    for (let page = 0; page < MAX_BACKFILL_PAGES; page += 1) {
      let body: { events: AgentEvent[]; latest_seq: number };
      try {
        body = await agentSessionApi.listEvents(sid, lastSeq.value);
      } catch (err) {
        if (sid === sessionId.value && generation === sessionGeneration) error.value = (err as Error).message;
        return sawState;
      }
      if (sid !== sessionId.value || generation !== sessionGeneration) return false;
      const list = body.events || [];
      for (const event of list) {
        if (ingest(event, false) && STATE_EVENTS.has(event.type)) sawState = true;
      }
      const latest = Number(body.latest_seq || 0);
      if (list.length === 0 || lastSeq.value >= latest) return sawState;
    }
    return sawState;
  }

  async function backfill(): Promise<void> {
    // 只靠回补补到的 run_finished 也要刷新快照，否则页头一直停在「正在处理这一轮…」
    if (await backfillEvents()) await refresh();
  }

  /**
   * 快照 + 消息 + 事件三者一起刷新：只刷快照会让界面停在旧状态。
   *
   * 刷新进行中又来了状态事件（典型：run_finished 紧跟 plan_proposed）不能直接丢掉，
   * 记一笔，当前这次结束后再刷一次；否则快照停在 running，页头永远「正在处理」。
   */
  async function refresh(): Promise<void> {
    if (!sessionId.value) return;
    if (refreshing) {
      // 排队，并等到正在进行的这次（含它接着补的那次）结束：
      // 调用方（如 tracked）要的是「刷新完」，不能拿到一个立即返回的空承诺
      refreshQueued = true;
      if (refreshInFlight) await refreshInFlight;
      return;
    }
    const run = runRefresh();
    refreshInFlight = run;
    try {
      await run;
    } finally {
      if (refreshInFlight === run) refreshInFlight = null;
    }
  }

  async function runRefresh(): Promise<void> {
    const sid = sessionId.value;
    if (!sid) return;
    refreshing = true;
    refreshQueued = false;
    const generation = sessionGeneration;
    try {
      const nextSnapshot = await agentSessionApi.getSession(sid);
      if (sid !== sessionId.value || generation !== sessionGeneration) return;
      const nextMessages = await agentSessionApi.listMessages(sid);
      if (sid !== sessionId.value || generation !== sessionGeneration) return;
      snapshot.value = nextSnapshot;
      messages.value = nextMessages.messages;
      error.value = '';
    } catch (err) {
      if (sid === sessionId.value && generation === sessionGeneration) error.value = (err as Error).message;
    } finally {
      refreshing = false;
    }
    if (generation !== sessionGeneration || sid !== sessionId.value) return;
    if (await backfillEvents()) refreshQueued = true;
    if (refreshQueued && generation === sessionGeneration && sid === sessionId.value) {
      refreshQueued = false;
      await refresh();
    }
  }

  function shouldReconnect(): boolean {
    if (!sessionId.value || streamForSession !== sessionId.value) return false;
    if (reconnectAttempt >= MAX_RECONNECT_ATTEMPTS) return false;
    // 「这一轮还没结束」或「还有出片/预览任务在等结果」时重连（P1-7）：
    // 结果事件是任务结束后才写的，这时候轮次早就结束了，不重连就要等用户再发一句
    return sending.value || snapshot.value?.session.state === 'running'
      || (snapshot.value?.watching_tasks?.length ?? 0) > 0;
  }

  function scheduleReconnect(): void {
    if (reconnectTimer || !shouldReconnect()) return;
    const delay = RECONNECT_DELAYS_MS[Math.min(reconnectAttempt, RECONNECT_DELAYS_MS.length - 1)];
    reconnectAttempt += 1;
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      void startEventStream();
    }, delay);
  }

  async function startEventStream(): Promise<void> {
    const sid = sessionId.value;
    if (!sid) return;
    if (streaming.value && streamForSession === sid) return;
    streamController?.abort();
    const generation = streamGeneration + 1;
    streamGeneration = generation;
    streamForSession = sid;
    const controller = new AbortController();
    streamController = controller;
    streaming.value = true;

    const parser = createSseParser((frame) => {
      try {
        ingest(JSON.parse(frame.data) as AgentEvent);
      } catch {
        /* keep-alive / 非 JSON 帧：忽略 */
      }
    });
    try {
      const response = await fetch(
        agentSessionApi.eventStreamUrl(sid, lastSeq.value),
        { headers: agentSessionApi.authHeaders(), signal: controller.signal }
      );
      if (!response.ok || !response.body) {
        throw new Error(`事件流不可用：HTTP ${response.status}`);
      }
      reconnectAttempt = 0;
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        if (generation !== streamGeneration || sid !== sessionId.value) break;
        parser(decoder.decode(value, { stream: true }));
      }
    } catch (err) {
      if (!controller.signal.aborted) error.value = (err as Error).message;
    } finally {
      // 只有「当前这一代」的流能清理状态：旧流的 finally 不许关掉新流/重置状态
      if (generation === streamGeneration) {
        streaming.value = false;
        streamController = null;
        void (async () => {
          await backfill();
          // 快照里还挂着「在等的任务」时先刷一次：服务端可能已经报完结果才收流，
          // 用旧快照判断会一直重连（每次连上就被收掉）
          if (generation === streamGeneration && (snapshot.value?.watching_tasks?.length ?? 0) > 0) {
            await refresh();
          }
          if (generation === streamGeneration) scheduleReconnect();
        })();
      }
    }
  }

  function stopEventStream(): void {
    streamGeneration += 1;
    streamController?.abort();
    streamController = null;
    streamForSession = '';
    streaming.value = false;
    reconnectAttempt = 0;
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  }

  function hasActiveCurrentWork(): boolean {
    return sending.value || pendingOps.value > 0
      || snapshot.value?.session.state === 'running'
      || Boolean(snapshot.value?.active_run_id)
      || (snapshot.value?.watching_tasks?.length ?? 0) > 0
      || (snapshot.value?.pending_confirmations?.length ?? 0) > 0
      || Boolean(snapshot.value?.subtitle_transcription_pending)
      || snapshot.value?.project_busy === true;
  }

  async function prefetchSelectedSession(
    sessionId: string,
    workspace: 'agent' | 'mix' | 'replicate' | 'hypit',
    generation: number,
  ): Promise<{
    snapshot: AgentSessionSnapshot;
    messages: AgentSessionMessage[];
    events: AgentEvent[];
    lastSeq: number;
  } | null> {
    try {
      let afterSeq = 0;
      let latestSeq = 0;
      let prefetchedEvents: AgentEvent[] = [];
      for (let page = 0; page < MAX_BACKFILL_PAGES; page += 1) {
        const eventBody = await agentSessionApi.listEvents(sessionId, afterSeq);
        if (generation !== sessionGeneration) return null;
        if (eventBody.events.some((event) => event.session_id !== sessionId)) {
          throw new Error('服务端会话事件与当前选择不一致，已保留当前会话');
        }

        const pageMaxSeq = eventBody.events.reduce(
          (max, event) => Math.max(max, event.seq),
          afterSeq,
        );
        const reportedLatest = Number.isSafeInteger(eventBody.latest_seq)
          && eventBody.latest_seq >= 0
          ? eventBody.latest_seq
          : 0;
        latestSeq = Math.max(latestSeq, reportedLatest, pageMaxSeq);
        prefetchedEvents = [...prefetchedEvents, ...eventBody.events]
          .sort((a, b) => a.seq - b.seq)
          .slice(-EVENTS_WINDOW);

        if (latestSeq <= afterSeq) break;
        if (pageMaxSeq <= afterSeq) {
          throw new Error('事件记录暂未补齐，请重试');
        }
        afterSeq = pageMaxSeq;
        if (afterSeq >= latestSeq) break;
        if (page === MAX_BACKFILL_PAGES - 1) {
          throw new Error('事件记录暂未补齐，请重试');
        }
      }
      const messageBody = await agentSessionApi.listMessages(sessionId);
      if (generation !== sessionGeneration) return null;
      const nextSnapshot = await agentSessionApi.getSession(sessionId);
      if (generation !== sessionGeneration) return null;
      if (
        nextSnapshot.session.session_id !== sessionId ||
        nextSnapshot.session.workspace !== workspace
      ) {
        throw new Error('服务端会话快照与当前选择不一致，已保留当前会话');
      }
      return {
        snapshot: nextSnapshot,
        messages: messageBody.messages,
        events: prefetchedEvents,
        lastSeq: afterSeq,
      };
    } catch (err) {
      if (generation === sessionGeneration) {
        invalidSelection.value = null;
        selectionRevision = null;
        selectionNeedsRead = true;
        error.value = (err as Error).message;
      }
      return null;
    }
  }

  async function ensureSession(
    workspace: 'agent' | 'mix' | 'replicate' | 'hypit' = selectedWorkspace,
    materialRoot = '',
    options: EnsureSessionOptions = {},
  ): Promise<boolean> {
    const createIfMissing = options.createIfMissing ?? true;
    const forceSelectionRead = options.forceSelectionRead ?? false;
    if (resetting) await resetting;
    if (ensuring) return ensuring;
    if (sessionId.value && selectedWorkspace !== workspace) {
      throw new Error('请先清除当前工作区的会话选择');
    }
    selectedWorkspace = workspace;
    try { localStorage.setItem(workspaceKey, workspace); } catch {}
    const generation = sessionGeneration;
    const operation = (async (): Promise<boolean> => {
      let prefetchedView: {
        snapshot: AgentSessionSnapshot;
        messages: AgentSessionMessage[];
        events: AgentEvent[];
        lastSeq: number;
      } | null = null;
      if (forceSelectionRead || selectionNeedsRead || !sessionId.value) {
        let saved: { session_id: string; revision: number };
        try {
          saved = validateSelection(await agentSessionApi.getSelection(workspace));
        } catch (err) {
          if (generation === sessionGeneration) {
            invalidSelection.value = null;
            selectionRevision = null;
            if (err instanceof ApiError && err.status === 409 && err.code === 'E_SELECTED_SESSION_INVALID') {
              try {
                const detail = validateSelection(JSON.parse(err.detail || ''));
                if (detail.session_id) {
                  invalidSelection.value = detail.session_id;
                  if (forceSelectionRead) {
                    selectionRevision = null;
                    selectionNeedsRead = true;
                  } else {
                    selectionRevision = detail.revision;
                    selectionNeedsRead = false;
                  }
                }
              } catch { /* 不完整的错误不能作为清除依据 */ }
            }
          }
          throw err;
        }
        if (generation !== sessionGeneration) return false;
        if (saved.session_id) {
          if (
            forceSelectionRead &&
            sessionId.value &&
            saved.session_id !== sessionId.value &&
            hasActiveCurrentWork()
          ) {
            invalidSelection.value = null;
            error.value = '当前会话仍有任务或待完成操作，已保留当前会话';
            selectionRevision = null;
            selectionNeedsRead = true;
            return false;
          }
          if (
            forceSelectionRead &&
            !createIfMissing &&
            saved.session_id !== sessionId.value
          ) {
            const initialSessionId = sessionId.value;
            const initialSnapshot = snapshot.value;
            const initialLastSeq = lastSeq.value;
            prefetchedView = await prefetchSelectedSession(
              saved.session_id,
              workspace,
              generation,
            );
            if (generation !== sessionGeneration || !prefetchedView) return false;
            if (sessionId.value !== initialSessionId) {
              invalidSelection.value = null;
              selectionRevision = null;
              selectionNeedsRead = true;
              error.value = '当前会话已切换，已保留最新会话';
              return false;
            }
            if (
              hasActiveCurrentWork() ||
              snapshot.value !== initialSnapshot ||
              lastSeq.value !== initialLastSeq
            ) {
              invalidSelection.value = null;
              selectionRevision = null;
              selectionNeedsRead = true;
              error.value = '当前会话仍有任务或待完成操作，已保留当前会话';
              return false;
            }
            error.value = '';
            forgetView();
            sessionId.value = saved.session_id;
            snapshot.value = prefetchedView.snapshot;
            messages.value = prefetchedView.messages;
            events.value = prefetchedView.events;
            lastSeq.value = prefetchedView.lastSeq;
            createdUnselected = '';
          } else if (saved.session_id !== sessionId.value) {
            forgetView();
            sessionId.value = saved.session_id;
            createdUnselected = '';
          }
          invalidSelection.value = null;
          selectionRevision = saved.revision;
          selectionNeedsRead = false;
        } else {
          invalidSelection.value = null;
          if (!createIfMissing) {
            selectionRevision = null;
            selectionNeedsRead = true;
            return false;
          }
          selectionRevision = saved.revision;
          selectionNeedsRead = false;
          if (createdUnselected) throw new Error(`之前创建的会话 ${createdUnselected} 未被选中；请确认清除后再建立会话，历史不会删除`);
          let snap: AgentSessionSnapshot;
          try {
            snap = await agentSessionApi.createSession({ workspace, material_root: materialRoot });
          } catch (err) {
            createdUnselected = '状态未知';
            selectionNeedsRead = true;
            throw new Error(`创建会话结果未知，请先恢复选择；不要重复创建：${(err as Error).message}`);
          }
          createdUnselected = snap.session.session_id;
          if (generation !== sessionGeneration) return false;
          try {
            const selected = validateSelection(await agentSessionApi.setSelection(workspace, createdUnselected, saved.revision));
            if (selected.session_id !== createdUnselected || selected.revision <= saved.revision) throw new Error('服务端选择写入响应无效');
            selectionRevision = selected.revision;
            createdUnselected = '';
            if (generation !== sessionGeneration) return false;
            sessionId.value = selected.session_id;
            snapshot.value = snap;
            lastSeq.value = snap.events_seq;
          } catch (err) {
            selectionRevision = null;
            selectionNeedsRead = true;
            throw new Error(`会话 ${createdUnselected} 已创建，但选择写入失败或结果未知；请重新读取选择，历史不会删除：${(err as Error).message}`);
          }
        }
      }
      const sid = sessionId.value;
      if (!sid) return false;
      if (!prefetchedView) await refresh();
      if (generation !== sessionGeneration || sid !== sessionId.value || error.value) return false;
      void startEventStream();
      return true;
    })();
    ensuring = operation;
    try {
      return await operation;
    } finally {
      if (ensuring === operation) ensuring = null;
    }
  }

  async function send(text: string): Promise<boolean> {
    const body = text.trim();
    if (!body || !sessionId.value || sending.value) return false;
    const sid = sessionId.value;
    sending.value = true;
    error.value = '';
    let accepted = false;
    let messageError = '';
    try {
      const clientMessageId = `mc_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
      await agentSessionApi.postMessage(sid, body, clientMessageId);
      accepted = true;
    } catch (err) {
      messageError = (err as Error).message;
      if (sid === sessionId.value) error.value = messageError;
    } finally {
      sending.value = false;
      // 成功或失败都要补齐：消息可能已经落库，界面不能停在旧状态
      await refresh();
      if (!streaming.value) void startEventStream();
      if (messageError && sid === sessionId.value) error.value = messageError;
    }
    return accepted;
  }

  /**
   * 还没回来的写操作（工具调用 / 确认 / 取消），计到快照刷新完为止。
   * 这期间不许切会话：比如「渲染前预览」还在提交，切走后它的进度、结果和取消入口都会从对话里消失。
   */
  const pendingOps = ref(0);
  async function tracked<T>(op: () => Promise<T>): Promise<T> {
    pendingOps.value += 1;
    try {
      return await op();
    } finally {
      try {
        await refresh();
        if (!streaming.value) void startEventStream();
      } finally {
        pendingOps.value -= 1;
      }
    }
  }

  async function callTool(tool: string, args: Record<string, unknown> = {}) {
    if (!sessionId.value) throw new Error('还没有会话');
    // 失败也要回补：工具可能已经产生副作用（确认单/任务），界面必须看得见
    return tracked(() => agentSessionApi.callTool(sessionId.value, tool, args));
  }

  async function openProject(targetId: string, targetWorkspace: 'agent' | 'mix' | 'replicate' | 'hypit') {
    if ((targetId !== sessionId.value && hasActiveCurrentWork()) || pendingOps.value > 0 || ensuring || refreshing) throw new Error('当前创作有待完成操作，请处理后再切换。');
    const sid = sessionId.value;
    const token = sessionGeneration;
    pendingOps.value += 1;
    try {
      const prepared = await prefetchSelectedSession(targetId, targetWorkspace, token);
      if (!prepared || token !== sessionGeneration || sid !== sessionId.value) throw new Error(error.value || '作品读取未完成');
      const selection = validateSelection(await agentSessionApi.getSelection(targetWorkspace));
      const selected = validateSelection(await agentSessionApi.openProject(targetId, selection.revision, sid));
      if (token !== sessionGeneration || sid !== sessionId.value) throw new Error('会话选择发生变化，请重新打开作品。');
      if (selected.session_id !== targetId) throw new Error('服务端作品选择不一致');
      stopEventStream(); sessionGeneration += 1; forgetView();
      selectedWorkspace = targetWorkspace;
      try { localStorage.setItem(workspaceKey, targetWorkspace); } catch {}
      selectionRevision = selected.revision; selectionNeedsRead = false; createdUnselected = '';
      sessionId.value = targetId; snapshot.value = prepared.snapshot; messages.value = prepared.messages;
      events.value = prepared.events; lastSeq.value = prepared.lastSeq; error.value = '';
      void startEventStream();
      return true;
    } finally { pendingOps.value -= 1; }
  }

  async function detachArchivedProject(targetId: string) {
    if (sessionId.value !== targetId) return;
    if (hasActiveCurrentWork()) throw new Error('作品仍有待完成操作，请刷新后核对。');
    const selected = validateSelection(await agentSessionApi.getSelection(selectedWorkspace));
    if (selected.session_id === targetId) throw new Error('作品选择尚未解除，请刷新后核对归档状态。');
    sessionGeneration += 1; forgetView(); selectionRevision = selected.revision; selectionNeedsRead = true;
  }

  async function decide(confirmationId: string, digest: string,
                        decision: 'approve' | 'reject', costConfirmed = false) {
    return tracked(() => agentSessionApi.decide(sessionId.value, confirmationId, decision, digest, costConfirmed));
  }

  async function cancel(taskId = '') {
    return tracked(() => agentSessionApi.cancel(sessionId.value, taskId));
  }

  /**
   * 清除本工作区的会话选择：只动「选择」这一个指针，不动历史会话。
   *
   * 两条安全规则：
   *  1. 只有本窗口确实持有一个可证明的版本号时才去写服务端；版本未知时只丢本地视图，
   *     绝不盲删——否则会把另一个窗口刚建立的选择抹掉。
   *  2. 写入必带版本（CAS）；版本过期就失败退出并保留对方的选择，由界面提示用户。
   */
  async function reset(): Promise<void> {
    if (resetting) return resetting;
    sessionGeneration += 1;
    const pending = ensuring;
    const workspace = selectedWorkspace;
    stopEventStream();
    const operation = (async () => {
      if (pending) {
        try { await pending; } catch { /* 清除仍要尝试：用户明确要求重开 */ }
      }
      const revision = selectionRevision;
      if (revision !== null) {
        const cleared = validateSelection(await agentSessionApi.clearSelection(workspace, revision));
        if (cleared.revision <= revision) {
          throw new Error('服务端清除响应版本未递增，选择可能没有被真正清除');
        }
        selectionRevision = cleared.revision;
      }
      invalidSelection.value = null;
      createdUnselected = '';
      selectionNeedsRead = false;
      forgetView();
      error.value = '';
    })();
    resetting = operation;
    try { await operation; } finally { if (resetting === operation) resetting = null; }
  }

  return {
    sessionId, snapshot, messages, events, lastSeq, streaming, sending, error, invalidSelection, pendingOps,
    session, workspace, plan, manifest, pendingConfirmations, tools, running, taskActive, toolCards, executionResults, activitySummary,
    ensureSession, openProject, detachArchivedProject, refresh, backfill, send, callTool, decide, cancel, reset,
    startEventStream, stopEventStream,
  };
});

export async function restoreSelectedSession(): Promise<boolean> {
  const store = useAgentSessionStore();
  try {
    return await store.ensureSession(store.workspace as 'agent' | 'mix' | 'replicate' | 'hypit', '', {
      createIfMissing: false,
      forceSelectionRead: true,
    });
  } catch (err) {
    store.error = (err as Error).message;
    return false;
  }
}
