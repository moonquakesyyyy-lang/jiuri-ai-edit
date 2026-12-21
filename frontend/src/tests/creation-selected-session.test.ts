// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { ApiError } from '../services/api-client';
import {
  agentSessionApi,
  type AgentEvent,
  type AgentSessionSnapshot,
} from '../services/agent-session-api';
import {
  restoreSelectedSession,
  useAgentSessionStore,
} from '../stores/agent-session-store';

let saved = '';
let revision = 0;
let createdCount = 0;
let stores: Array<ReturnType<typeof useAgentSessionStore>> = [];

function snap(id: string, workspace = 'agent'): AgentSessionSnapshot {
  return {
    session: {
      session_id: id,
      workspace,
      state: 'idle',
      material_root: '',
      output_dir: '',
      plan_revision: 2,
      asset_manifest_revision: 3,
      last_run_id: '',
    },
    manifest: {
      revision: 3,
      assets: [{ asset_id: `asset-${id}`, name: `${id} 素材`, path: `${id}.mp4` }],
      errors: [],
    },
    plan: {
      plan_id: `plan-${id}`,
      session_id: id,
      revision: 2,
      mode: 'shots',
      options: {},
      shots: [],
      unsupported: [],
    },
    pending_confirmations: [],
    active_run_id: '',
    tools: [],
    events_seq: 0,
    watching_tasks: [],
  };
}

function eventRange(
  sessionId: string,
  start: number,
  end: number,
  terminalType = 'tool_result',
): AgentEvent[] {
  return Array.from({ length: end - start + 1 }, (_, offset) => {
    const seq = start + offset;
    return {
      session_id: sessionId,
      run_id: '',
      seq,
      timestamp: '',
      type: seq === end ? terminalType : 'tool_result',
      payload: {},
    };
  });
}

function freshStore() {
  setActivePinia(createPinia());
  const store = useAgentSessionStore();
  stores.push(store);
  return store;
}

function invalidSelectionError(sessionId: string): ApiError {
  return new ApiError(
    '已选择的会话不可用',
    409,
    'E_SELECTED_SESSION_INVALID',
    JSON.stringify({ session_id: sessionId, revision }),
  );
}

beforeEach(() => {
  saved = '';
  revision = 0;
  createdCount = 0;
  stores = [];
  vi.spyOn(agentSessionApi, 'getSelection').mockImplementation(
    async () => ({ session_id: saved, revision }),
  );
  vi.spyOn(agentSessionApi, 'setSelection').mockImplementation(
    async (_workspace, sessionId, expectedRevision) => {
      if (expectedRevision !== revision) throw new Error('选择版本冲突');
      saved = sessionId;
      revision += 1;
      return { session_id: saved, revision };
    },
  );
  vi.spyOn(agentSessionApi, 'clearSelection').mockImplementation(
    async (_workspace, expectedRevision) => {
      if (expectedRevision !== revision) throw new Error('选择版本冲突');
      saved = '';
      revision += 1;
      return { session_id: '', revision };
    },
  );
  vi.spyOn(agentSessionApi, 'createSession').mockImplementation(async () => {
    createdCount += 1;
    return snap(`S${createdCount}`);
  });
  vi.spyOn(agentSessionApi, 'getSession').mockImplementation(
    async (sessionId) => snap(sessionId),
  );
  vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({
    events: [],
    latest_seq: 0,
  });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
  vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
});

afterEach(() => {
  for (const store of stores) store.stopEventStream();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('首页只读恢复已选择会话', () => {
  it('冷启动选择为空时返回 false，且不创建、不写选择、不清选择', async () => {
    const store = freshStore();

    await expect(restoreSelectedSession()).resolves.toBe(false);

    expect(store.sessionId).toBe('');
    expect(agentSessionApi.getSelection).toHaveBeenCalledTimes(1);
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });

  it('恢复 S1 的快照、方案和素材，不产生选择写操作', async () => {
    saved = 'S1';
    revision = 3;
    const store = freshStore();

    await expect(restoreSelectedSession()).resolves.toBe(true);

    expect(store.sessionId).toBe('S1');
    expect(store.snapshot?.session.session_id).toBe('S1');
    expect(store.plan?.plan_id).toBe('plan-S1');
    expect(store.manifest.assets[0]?.name).toBe('S1 素材');
    expect(agentSessionApi.getSelection).toHaveBeenCalledTimes(1);
    expect(agentSessionApi.getSession).toHaveBeenCalledTimes(1);
    expect(agentSessionApi.listMessages).toHaveBeenCalledTimes(1);
    expect(agentSessionApi.listEvents).toHaveBeenCalledTimes(1);
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });

  it('预读事件按实际 seq 分三页追平 520，并只保留末 400 条', async () => {
    saved = 'S1';
    revision = 1;
    vi.mocked(agentSessionApi.listEvents).mockImplementation(async (_sessionId, afterSeq) => {
      if (afterSeq === 0) {
        return { events: eventRange('S1', 1, 200), latest_seq: 520 };
      }
      if (afterSeq === 200) {
        return { events: eventRange('S1', 201, 400), latest_seq: 520 };
      }
      if (afterSeq === 400) {
        return {
          events: eventRange('S1', 401, 520, 'execution_result'),
          latest_seq: 520,
        };
      }
      throw new Error(`unexpected afterSeq: ${afterSeq}`);
    });
    const store = freshStore();

    await expect(restoreSelectedSession()).resolves.toBe(true);

    expect(agentSessionApi.getSelection).toHaveBeenCalledTimes(1);
    expect(agentSessionApi.listEvents).toHaveBeenCalledTimes(3);
    expect(vi.mocked(agentSessionApi.listEvents).mock.calls.map((call) => call[1]))
      .toEqual([0, 200, 400]);
    expect(store.lastSeq).toBe(520);
    expect(store.events).toHaveLength(400);
    expect(store.events[0]?.seq).toBe(121);
    expect(store.events.at(-1)?.seq).toBe(520);
    expect(store.executionResults.some((result) => result.seq === 520)).toBe(true);
  });

  it('强制读取发现服务端已选择 S2 时恢复 S2，不沿用缓存 S1', async () => {
    saved = 'S1';
    revision = 1;
    const store = freshStore();
    await expect(restoreSelectedSession()).resolves.toBe(true);

    saved = 'S2';
    revision = 2;
    await expect(restoreSelectedSession()).resolves.toBe(true);

    expect(store.sessionId).toBe('S2');
    expect(store.snapshot?.session.session_id).toBe('S2');
    expect(agentSessionApi.getSelection).toHaveBeenCalledTimes(2);
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });

  it('getSelection 失败时保留原会话、快照和选择数据库', async () => {
    saved = 'S1';
    revision = 1;
    const store = freshStore();
    await expect(restoreSelectedSession()).resolves.toBe(true);
    vi.mocked(agentSessionApi.getSelection).mockRejectedValueOnce(new Error('读取失败'));

    await expect(restoreSelectedSession()).resolves.toBe(false);

    expect(store.sessionId).toBe('S1');
    expect(store.snapshot?.session.session_id).toBe('S1');
    expect(store.manifest.assets[0]?.name).toBe('S1 素材');
    expect(store.error).toBe('读取失败');
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });

  it('invalid selection 与空选择都保留当前会话且不覆盖服务器选择', async () => {
    saved = 'S1';
    revision = 1;
    const store = freshStore();
    await expect(restoreSelectedSession()).resolves.toBe(true);

    revision = 2;
    vi.mocked(agentSessionApi.getSelection).mockRejectedValueOnce(
      invalidSelectionError('broken'),
    );
    await expect(restoreSelectedSession()).resolves.toBe(false);
    expect(store.sessionId).toBe('S1');
    expect(store.invalidSelection).toBe('broken');
    expect(saved).toBe('S1');

    saved = '';
    revision = 3;
    await expect(restoreSelectedSession()).resolves.toBe(false);
    expect(store.sessionId).toBe('S1');
    expect(store.snapshot?.session.session_id).toBe('S1');
    expect(saved).toBe('');
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
    await store.reset();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });

  it('force 读取到指向 S2 的 invalid selection 时只提示 S2，reset 不清选择', async () => {
    saved = 'S1';
    revision = 1;
    const store = freshStore();
    await expect(restoreSelectedSession()).resolves.toBe(true);

    revision = 2;
    vi.mocked(agentSessionApi.getSelection).mockRejectedValueOnce(
      invalidSelectionError('S2'),
    );
    await expect(restoreSelectedSession()).resolves.toBe(false);

    expect(store.sessionId).toBe('S1');
    expect(store.invalidSelection).toBe('S2');
    await store.reset();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });

  it('快照读取失败返回 false、保留选择记录并暴露错误', async () => {
    saved = 'S1';
    revision = 1;
    const store = freshStore();
    vi.mocked(agentSessionApi.getSession).mockRejectedValueOnce(
      new ApiError('会话快照失败', 500),
    );

    await expect(restoreSelectedSession()).resolves.toBe(false);

    expect(store.sessionId).toBe('');
    expect(store.snapshot).toBeNull();
    expect(store.error).toBe('会话快照失败');
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });

  it('缓存 S1 切 S2 时快照失败，仍保留 S1 的快照、消息、事件与错误', async () => {
    saved = 'S1';
    revision = 1;
    const store = freshStore();
    vi.mocked(agentSessionApi.listMessages).mockResolvedValue({
      messages: [{
        message_id: 'message-S1',
        role: 'user',
        text: 'S1 消息',
        run_id: '',
        ts: '',
      }],
    });
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({
      events: [{
        session_id: 'S1',
        run_id: '',
        seq: 5,
        timestamp: '',
        type: 'tool_result',
        payload: {},
      }],
      latest_seq: 5,
    });
    await expect(restoreSelectedSession()).resolves.toBe(true);

    saved = 'S2';
    revision = 2;
    vi.mocked(agentSessionApi.listEvents).mockResolvedValueOnce({
      events: [],
      latest_seq: 0,
    });
    vi.mocked(agentSessionApi.listMessages).mockResolvedValueOnce({ messages: [] });
    vi.mocked(agentSessionApi.getSession).mockRejectedValueOnce(
      new ApiError('S2 快照失败', 500),
    );
    await expect(restoreSelectedSession()).resolves.toBe(false);

    expect(store.sessionId).toBe('S1');
    expect(store.snapshot?.session.session_id).toBe('S1');
    expect(store.plan?.plan_id).toBe('plan-S1');
    expect(store.messages[0]?.text).toBe('S1 消息');
    expect(store.events[0]?.seq).toBe(5);
    expect(store.error).toBe('S2 快照失败');
    expect(agentSessionApi.getSelection).toHaveBeenCalledTimes(2);
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });

  it('候选快照首次失败后重试成功，提交 S2 并清空旧错误', async () => {
    saved = 'S1';
    revision = 1;
    const store = freshStore();
    await expect(restoreSelectedSession()).resolves.toBe(true);

    saved = 'S2';
    revision = 2;
    vi.mocked(agentSessionApi.getSession).mockRejectedValueOnce(
      new ApiError('S2 首次失败', 500),
    );
    await expect(restoreSelectedSession()).resolves.toBe(false);
    expect(store.sessionId).toBe('S1');
    expect(store.error).toBe('S2 首次失败');

    await expect(restoreSelectedSession()).resolves.toBe(true);

    expect(store.sessionId).toBe('S2');
    expect(store.snapshot?.session.session_id).toBe('S2');
    expect(store.error).toBe('');
    expect(agentSessionApi.getSelection).toHaveBeenCalledTimes(3);
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });

  it('候选快照等待期间旧 S1 开始 pendingOps 时拒绝提交，reset 不清 S2', async () => {
    saved = 'S1';
    revision = 1;
    const store = freshStore();
    await expect(restoreSelectedSession()).resolves.toBe(true);

    saved = 'S2';
    revision = 2;
    let resolveCandidate!: (value: AgentSessionSnapshot) => void;
    vi.mocked(agentSessionApi.getSession).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveCandidate = resolve;
      }),
    );
    const restoring = restoreSelectedSession();
    await vi.waitFor(() => expect(agentSessionApi.getSession).toHaveBeenCalledTimes(2));
    store.pendingOps = 1;
    resolveCandidate(snap('S2'));

    await expect(restoring).resolves.toBe(false);

    expect(store.sessionId).toBe('S1');
    expect(store.snapshot?.session.session_id).toBe('S1');
    expect(store.plan?.plan_id).toBe('plan-S1');
    expect(store.error).toBe('当前会话仍有任务或待完成操作，已保留当前会话');
    store.pendingOps = 0;
    await store.reset();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });

  it('候选事件中间页失败时保留 S1 方案、消息与事件', async () => {
    saved = 'S1';
    revision = 1;
    vi.mocked(agentSessionApi.listMessages).mockResolvedValue({
      messages: [{
        message_id: 'message-S1',
        role: 'user',
        text: 'S1 消息',
        run_id: '',
        ts: '',
      }],
    });
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({
      events: eventRange('S1', 1, 1),
      latest_seq: 1,
    });
    const store = freshStore();
    await expect(restoreSelectedSession()).resolves.toBe(true);

    saved = 'S2';
    revision = 2;
    vi.mocked(agentSessionApi.listEvents).mockImplementation(async (_sessionId, afterSeq) => {
      if (afterSeq === 0) {
        return { events: eventRange('S2', 1, 200), latest_seq: 520 };
      }
      if (afterSeq === 200) throw new Error('第二页失败');
      throw new Error(`unexpected afterSeq: ${afterSeq}`);
    });
    await expect(restoreSelectedSession()).resolves.toBe(false);

    expect(store.sessionId).toBe('S1');
    expect(store.plan?.plan_id).toBe('plan-S1');
    expect(store.messages[0]?.text).toBe('S1 消息');
    expect(store.events.map((event) => event.seq)).toEqual([1]);
    expect(store.error).toBe('第二页失败');
    await store.reset();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });

  it('候选事件超过 20 页仍未追平时拒绝恢复', async () => {
    saved = 'S1';
    revision = 1;
    vi.mocked(agentSessionApi.listEvents).mockImplementation(async (_sessionId, afterSeq) => {
      const cursor = afterSeq ?? 0;
      return {
        events: eventRange('S1', cursor + 1, cursor + 1),
        latest_seq: 21,
      };
    });
    const store = freshStore();

    await expect(restoreSelectedSession()).resolves.toBe(false);

    expect(agentSessionApi.listEvents).toHaveBeenCalledTimes(20);
    expect(store.sessionId).toBe('');
    expect(store.lastSeq).toBe(0);
    expect(store.error).toBe('事件记录暂未补齐，请重试');
  });

  it.each([
    ['session_id 不匹配', () => snap('S3')],
    ['workspace 不匹配', () => snap('S2', 'mix')],
  ])('%s 的候选快照会被拒绝并保留 S1', async (_label, makeSnapshot) => {
    saved = 'S1';
    revision = 1;
    const store = freshStore();
    await expect(restoreSelectedSession()).resolves.toBe(true);

    saved = 'S2';
    revision = 2;
    vi.mocked(agentSessionApi.listEvents).mockResolvedValueOnce({
      events: [],
      latest_seq: 0,
    });
    vi.mocked(agentSessionApi.listMessages).mockResolvedValueOnce({ messages: [] });
    vi.mocked(agentSessionApi.getSession).mockResolvedValueOnce(makeSnapshot());
    await expect(restoreSelectedSession()).resolves.toBe(false);

    expect(store.sessionId).toBe('S1');
    expect(store.snapshot?.session.session_id).toBe('S1');
    expect(store.error).toContain('快照与当前选择不一致');
    expect(agentSessionApi.getSelection).toHaveBeenCalledTimes(2);
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });

  it('并发恢复共享同一个 inflight，且每次操作只读一次服务端选择', async () => {
    let resolveSelection!: (value: { session_id: string; revision: number }) => void;
    vi.mocked(agentSessionApi.getSelection).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveSelection = resolve;
      }),
    );
    const store = freshStore();

    const first = store.ensureSession('agent', '', {
      createIfMissing: false,
      forceSelectionRead: true,
    });
    const second = store.ensureSession('agent', '', {
      createIfMissing: false,
      forceSelectionRead: true,
    });
    await vi.waitFor(() => expect(agentSessionApi.getSelection).toHaveBeenCalledTimes(1));
    resolveSelection({ session_id: 'S1', revision: 1 });
    saved = 'S1';
    revision = 1;

    await expect(Promise.all([first, second])).resolves.toEqual([true, true]);
    expect(agentSessionApi.getSelection).toHaveBeenCalledTimes(1);
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
  });

  it('首页 no-create 与 Agent 默认 ensure 共享空结果，后续默认调用再创建', async () => {
    const store = freshStore();

    const homepage = restoreSelectedSession();
    const agent = store.ensureSession();
    await expect(Promise.all([homepage, agent])).resolves.toEqual([false, false]);

    expect(agentSessionApi.getSelection).toHaveBeenCalledTimes(1);
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();

    await expect(store.ensureSession()).resolves.toBe(true);
    expect(agentSessionApi.createSession).toHaveBeenCalledTimes(1);
    expect(agentSessionApi.setSelection).toHaveBeenCalledTimes(1);
    expect(store.sessionId).toBe('S1');
  });

  it('强制切到不同会话时，活动 pendingOps 会阻止切换并明确报错', async () => {
    saved = 'S1';
    revision = 1;
    const store = freshStore();
    await expect(restoreSelectedSession()).resolves.toBe(true);
    store.pendingOps = 1;
    saved = 'S2';
    revision = 2;

    await expect(restoreSelectedSession()).resolves.toBe(false);

    expect(store.sessionId).toBe('S1');
    expect(store.snapshot?.session.session_id).toBe('S1');
    expect(store.error).toBe('当前会话仍有任务或待完成操作，已保留当前会话');
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
    await store.reset();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
  });
});
