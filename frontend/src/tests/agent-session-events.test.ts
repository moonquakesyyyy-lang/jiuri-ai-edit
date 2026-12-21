/**
 * 会话事件通道（FIX-06 / FIX-07）。
 *
 * 三条纪律：
 *  1. 事件回补按 lastSeq 分页补齐，SSE 只是快通道；同一 seq 只算一次。
 *  2. 工具卡按唯一 tool_call_id 配对，两轮同名工具不会互相覆盖。
 *  3. 流的生命周期按「会话 + 代号」管理：旧流的结束不许关掉新流。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { agentSessionApi, type AgentEvent } from '../services/agent-session-api';
import { useAgentSessionStore } from '../stores/agent-session-store';

function ev(seq: number, type: string, payload: Record<string, unknown> = {}): AgentEvent {
  return {
    session_id: 'S1',
    run_id: 'r1',
    seq,
    timestamp: '2026-10-29T12:00:00+08:00',
    type,
    payload,
  };
}

function snapshotBody(eventsSeq = 0) {
  return {
    session: {
      session_id: 'S1',
      workspace: 'agent',
      state: 'idle',
      material_root: '',
      output_dir: '',
      created_at: '2026-10-29T12:00:00+08:00',
      updated_at: '2026-10-29T12:00:00+08:00',
      plan_revision: 0,
      asset_manifest_revision: 0,
    },
    plan: null,
    manifest: { revision: 0, assets: [], errors: [] },
    pending_confirmations: [],
    tools: [],
    messages: [],
    events_seq: eventsSeq,
  } as unknown as Awaited<ReturnType<typeof agentSessionApi.getSession>>;
}

describe('会话事件通道', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.restoreAllMocks();
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshotBody());
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('回补按 lastSeq 分页补齐，并把窗口排好序', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    const listEvents = vi.spyOn(agentSessionApi, 'listEvents')
      .mockResolvedValueOnce({
        events: [ev(1, 'tool_started', { tool_call_id: 'a', tool: 'inspect_materials' }),
          ev(2, 'tool_result', { tool_call_id: 'a', ok: true })],
        latest_seq: 4,
      })
      .mockResolvedValueOnce({
        events: [ev(3, 'tool_started', { tool_call_id: 'b', tool: 'propose_plan' }),
          ev(4, 'tool_result', { tool_call_id: 'b', ok: true })],
        latest_seq: 4,
      });

    await store.backfill();

    expect(listEvents).toHaveBeenNthCalledWith(1, 'S1', 0);
    expect(listEvents).toHaveBeenNthCalledWith(2, 'S1', 2);
    expect(store.lastSeq).toBe(4);
    expect(store.events.map((item) => item.seq)).toEqual([1, 2, 3, 4]);
  });

  it('同一 seq 重复投递只算一次', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    const repeated = ev(7, 'tool_started', { tool_call_id: 'a', tool: 'propose_plan' });
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({
      events: [repeated],
      latest_seq: 7,
    });

    await store.backfill();
    await store.backfill();

    expect(store.events.filter((item) => item.seq === 7)).toHaveLength(1);
    expect(store.toolCards).toHaveLength(1);
  });

  it('两轮同名工具按唯一 id 配对，不会互相覆盖', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({
      events: [
        ev(1, 'tool_started', { tool_call_id: 'tc_model_aaa', tool: 'parse_intent' }),
        ev(2, 'tool_result', { tool_call_id: 'tc_model_aaa', tool: 'parse_intent', ok: true }),
        ev(3, 'tool_started', { tool_call_id: 'tc_model_bbb', tool: 'parse_intent' }),
        ev(4, 'tool_result', { tool_call_id: 'tc_model_bbb', tool: 'parse_intent', ok: true }),
      ],
      latest_seq: 4,
    });

    await store.backfill();

    const cards = store.toolCards;
    expect(cards).toHaveLength(2);
    expect(cards.map((card) => card.id)).toEqual(['tc_model_aaa', 'tc_model_bbb']);
    expect(cards.every((card) => card.status === 'ok')).toBe(true);
    expect(new Set(cards.map((card) => card.key)).size).toBe(2);
  });

  it('started 被窗口裁掉时用结果补卡，不丢掉真实调用', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({
      events: [
        ev(11, 'tool_result', {
          tool_call_id: 'tc_lost', tool: 'render_preview', ok: false,
          error: { code: 'E_PLAN_INVALID', message: '方案未通过校验' },
        }),
      ],
      latest_seq: 11,
    });

    await store.backfill();

    const [card] = store.toolCards;
    expect(card.id).toBe('tc_lost');
    expect(card.status).toBe('failed');
    expect(card.orphan).toBe(true);
    expect(card.error).toContain('方案未通过校验');
  });

  it('这一轮结束仍没结果：标成未收到，不许永远转圈', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({
      events: [
        ev(1, 'tool_started', { tool_call_id: 'tc_late', tool: 'render_preview' }),
        ev(2, 'run_finished', { ok: true, status: 'done' }),
      ],
      latest_seq: 2,
    });

    await store.backfill();

    expect(store.toolCards[0].status).toBe('unknown');
  });

  it('三轮同名模型调用各自独立配对', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    const events: AgentEvent[] = [];
    for (let round = 1; round <= 3; round += 1) {
      const id = `tc_model_round${round}`;
      events.push(ev(round * 2 - 1, 'tool_started', { tool_call_id: id, tool: 'parse_intent' }));
      events.push(ev(round * 2, 'tool_result', {
        tool_call_id: id, tool: 'parse_intent', ok: true, elapsed_ms: round * 10,
      }));
    }
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events, latest_seq: 6 });

    await store.backfill();

    const cards = store.toolCards;
    expect(cards).toHaveLength(3);
    expect(cards.map((card) => card.status)).toEqual(['ok', 'ok', 'ok']);
    expect(cards.map((card) => card.elapsedMs)).toEqual([10, 20, 30]);
  });

  it('活动摘要汇总工具、任务和待确认状态', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue({
      ...snapshotBody(4),
      watching_tasks: ['TASK-WATCH'],
      pending_confirmations: [{ confirmation_id: 'C1' }],
    } as never);
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({
      events: [
        ev(1, 'tool_started', { tool_call_id: 'ok-1', tool: 'inspect_materials', label: '读取素材' }),
        ev(2, 'tool_result', { tool_call_id: 'ok-1', tool: 'inspect_materials', ok: true }),
        ev(3, 'tool_started', { tool_call_id: 'running-1', tool: 'render_preview', label: '生成预览' }),
        ev(4, 'execution_result', { task_id: 'TASK-DONE', kind: 'preview', state: 'succeeded' }),
      ],
      latest_seq: 4,
    });

    await store.backfill();

    expect(store.activitySummary).toMatchObject({
      completedTools: 1,
      pendingTools: 1,
      taskCount: 2,
      pendingConfirmations: 1,
      currentLabel: '有 1 项等待确认',
      currentStatus: 'waiting',
    });
  });

  it('空闲后操作也会回补事件', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    vi.spyOn(agentSessionApi, 'callTool').mockResolvedValue({
      tool_call_id: 'tc_1', ok: true, result: {},
    });
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({
      events: [ev(1, 'tool_started', { tool_call_id: 'tc_1', tool: 'render_preview' }),
        ev(2, 'tool_result', { tool_call_id: 'tc_1', tool: 'render_preview', ok: true })],
      latest_seq: 2,
    });

    await store.callTool('render_preview', { explicit: true });

    expect(store.events).toHaveLength(2);
    expect(store.toolCards[0].status).toBe('ok');
    expect(store.lastSeq).toBe(2);
  });

  it('callTool 失败也会回补事件（界面不能停在旧状态）', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    vi.spyOn(agentSessionApi, 'callTool').mockRejectedValue(new Error('422 方案未通过校验'));
    const getSession = vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshotBody());
    const listEvents = vi.spyOn(agentSessionApi, 'listEvents')
      .mockResolvedValue({ events: [], latest_seq: 0 });

    await expect(store.callTool('render_preview', { explicit: true })).rejects.toThrow();

    expect(getSession).toHaveBeenCalled();
    expect(listEvents).toHaveBeenCalled();
  });

  it('旧流的结束不会关掉新会话的流', async () => {
    const store = useAgentSessionStore();
    const first = fakeStream();
    const second = fakeStream();
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: true, body: { getReader: () => first.reader } })
      .mockResolvedValueOnce({ ok: true, body: { getReader: () => second.reader } });
    vi.stubGlobal('fetch', fetchMock);
    vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('http://127.0.0.1/stream');
    vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});

    store.sessionId = 'S1';
    const firstRun = store.startEventStream();
    await flush();
    expect(store.streaming).toBe(true);

    store.sessionId = 'S2';
    const secondRun = store.startEventStream();
    await flush();
    expect(store.streaming).toBe(true);

    // 旧流此刻才收尾：它不许把新流标记成「已停止」
    first.close();
    await flush();
    expect(store.streaming).toBe(true);
    expect(store.sessionId).toBe('S2');

    second.close();
    await firstRun;
    await secondRun;
    expect(store.streaming).toBe(false);
  });
});

function flush(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

/** 可控的流：push 推一帧，close 结束。 */
function fakeStream() {
  let pending: ((chunk: { value?: Uint8Array; done: boolean }) => void) | null = null;
  const reader = {
    read: () => new Promise<{ value?: Uint8Array; done: boolean }>((resolve) => {
      pending = resolve;
    }),
    cancel: async () => undefined,
  };
  const settle = (chunk: { value?: Uint8Array; done: boolean }) => {
    const resolve = pending;
    pending = null;
    if (resolve) resolve(chunk);
  };
  return {
    reader,
    push(text: string) {
      settle({ value: new TextEncoder().encode(text), done: false });
    },
    close() {
      settle({ value: undefined, done: true });
    },
  };
}
