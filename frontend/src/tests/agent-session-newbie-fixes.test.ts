/**
 * 小白验收 P1-3 / P1-4（前端）：
 *  - 刷新进行中来的 run_finished 不能丢，页头不能一直停在「正在处理这一轮…」；
 *  - 只靠回补补到的状态事件也要刷新快照；
 *  - 出片结果事件变成结果卡数据（路径、目录、失败原因）。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { agentSessionApi, type AgentEvent } from '../services/agent-session-api';
import { useAgentSessionStore } from '../stores/agent-session-store';

function ev(seq: number, type: string, payload: Record<string, unknown> = {}): AgentEvent {
  return { session_id: 'S1', run_id: 'r1', seq, timestamp: '2026-10-31T09:00:00+08:00', type, payload };
}

function snap(state: 'running' | 'idle') {
  return {
    session: {
      session_id: 'S1', workspace: 'agent', state, material_root: '', output_dir: '',
      created_at: '', updated_at: '', plan_revision: 0, asset_manifest_revision: 0,
    },
    plan: null,
    manifest: { revision: 0, assets: [], errors: [] },
    pending_confirmations: [],
    tools: [],
    messages: [],
    events_seq: 0,
  } as unknown as Awaited<ReturnType<typeof agentSessionApi.getSession>>;
}

describe('Agent 小白验收回修', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.restoreAllMocks();
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
  });

  it('刷新进行中到达的状态事件会补一次刷新，最终不再显示 running', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => { release = resolve; });
    const getSession = vi.spyOn(agentSessionApi, 'getSession')
      .mockImplementationOnce(async () => { await gate; return snap('running'); })
      .mockResolvedValue(snap('idle'));
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });

    const first = store.refresh();
    // 第一次刷新还没回来时，又来了一次刷新请求（run_finished 触发）
    const second = store.refresh();
    release();
    await first;
    await second;

    expect(getSession).toHaveBeenCalledTimes(2);
    expect(store.session?.state).toBe('idle');
    expect(store.running).toBe(false);
  });

  it('轮次结束但出片/预览还在跑时，「停止等待」仍可用（taskActive）', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    const getSession = vi.spyOn(agentSessionApi, 'getSession')
      .mockResolvedValueOnce({ ...snap('idle'), watching_tasks: ['t1'] } as ReturnType<typeof snap>)
      .mockResolvedValue(snap('idle'));
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });

    await store.refresh();
    expect(store.running).toBe(false);
    expect(store.taskActive).toBe(true);

    await store.refresh();
    expect(getSession).toHaveBeenCalledTimes(2);
    expect(store.taskActive).toBe(false);
  });

  it('只靠回补补到的 run_finished 也会刷新快照', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    const getSession = vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snap('idle'));
    vi.spyOn(agentSessionApi, 'listEvents')
      .mockResolvedValueOnce({ events: [ev(1, 'run_finished', { ok: true })], latest_seq: 1 })
      .mockResolvedValue({ events: [], latest_seq: 1 });

    await store.backfill();

    expect(getSession).toHaveBeenCalled();
    expect(store.session?.state).toBe('idle');
  });

  it('execution_result 事件转成结果卡数据', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snap('idle'));
    vi.spyOn(agentSessionApi, 'listEvents')
      .mockResolvedValueOnce({
        events: [
          ev(1, 'execution_result', {
            task_id: 't1', kind: 'render', state: 'succeeded', output_dir: 'D:\\out',
            files: [{ index: 0, path: 'D:\\out\\a.mp4', name: 'a.mp4', exists: true, size_bytes: 10 }],
            text: '已完成：1 条成片已生成。',
          }),
          ev(2, 'execution_result', {
            task_id: 't2', kind: 'render', state: 'failed', files: [], output_dir: '',
            text: '成片任务失败：编码失败', error: { code: 'E_FFMPEG', message: '编码失败' },
          }),
        ],
        latest_seq: 2,
      })
      .mockResolvedValue({ events: [], latest_seq: 2 });

    await store.backfill();

    expect(store.executionResults).toHaveLength(2);
    const [ok, failed] = store.executionResults;
    expect(ok.state).toBe('succeeded');
    expect(ok.files[0].path).toBe('D:\\out\\a.mp4');
    expect(ok.output_dir).toBe('D:\\out');
    expect(failed.state).toBe('failed');
    expect(failed.error?.message).toBe('编码失败');
  });

  it('P1-7：空闲但有任务在等结果时，流断了会重连，结果卡和消息不用再发一句就出现', async () => {
    const store = useAgentSessionStore();
    store.sessionId = 'S1';
    const watching = { ...snap('idle'), watching_tasks: ['t1'] } as ReturnType<typeof snap>;
    const done = snap('idle');
    let reported = false;
    vi.spyOn(agentSessionApi, 'getSession').mockImplementation(async () => (reported ? done : watching));
    vi.spyOn(agentSessionApi, 'listMessages').mockImplementation(async () => ({
      messages: reported
        ? [{ message_id: 'm1', role: 'assistant', text: '已完成：1 条成片已生成。', ts: '' }]
        : [],
    }) as unknown as Awaited<ReturnType<typeof agentSessionApi.listMessages>>);
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
    vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
    vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
    const first = fakeStream();
    const second = fakeStream();
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: true, body: { getReader: () => first.reader } })
      .mockResolvedValueOnce({ ok: true, body: { getReader: () => second.reader } });
    vi.stubGlobal('fetch', fetchMock);

    await store.refresh();
    void store.startEventStream();
    await flush();
    // 服务端在结果写出之前收了流（旧行为 / 网络抖动）
    first.close();
    await waitFor(() => fetchMock.mock.calls.length === 2);

    reported = true;
    second.push(`id: 1\ndata: ${JSON.stringify(ev(1, 'execution_result', {
      task_id: 't1', kind: 'render', state: 'succeeded', output_dir: 'D:\\out',
      files: [{ index: 0, path: 'D:\\out\\a.mp4', name: 'a.mp4', exists: true, size_bytes: 1 }],
      text: '已完成：1 条成片已生成。',
    }))}\n\n`);
    await waitFor(() => store.messages.length === 1);

    expect(store.executionResults).toHaveLength(1);
    expect(store.messages[0].text).toContain('已完成');
    second.close();
    await new Promise((resolve) => setTimeout(resolve, 600));
    // 已经没有在等的任务：不再重连
    expect(fetchMock).toHaveBeenCalledTimes(2);
    vi.unstubAllGlobals();
  });
});

function flush(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

async function waitFor(check: () => boolean, timeoutMs = 3000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (!check()) {
    if (Date.now() > deadline) throw new Error('waitFor 超时');
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
}

function fakeStream() {
  let pending: ((chunk: { value?: Uint8Array; done: boolean }) => void) | null = null;
  const queued: { value?: Uint8Array; done: boolean }[] = [];
  const reader = {
    read: () => new Promise<{ value?: Uint8Array; done: boolean }>((resolve) => {
      const next = queued.shift();
      if (next) resolve(next); else pending = resolve;
    }),
    cancel: async () => undefined,
  };
  const settle = (chunk: { value?: Uint8Array; done: boolean }) => {
    const resolve = pending;
    pending = null;
    if (resolve) resolve(chunk); else queued.push(chunk);
  };
  return {
    reader,
    push: (text: string) => settle({ value: new TextEncoder().encode(text), done: false }),
    close: () => settle({ value: undefined, done: true }),
  };
}
