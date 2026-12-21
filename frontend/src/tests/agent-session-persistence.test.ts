// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { ApiError } from '../services/api-client';
import { agentSessionApi, type AgentSessionSnapshot } from '../services/agent-session-api';
import { useAgentSessionStore } from '../stores/agent-session-store';

function snap(id: string): AgentSessionSnapshot {
  return { session: { session_id: id, workspace: 'agent', state: 'idle', material_root: '', output_dir: '', plan_revision: 0, asset_manifest_revision: 0, last_run_id: '' }, manifest: { revision: 0, assets: [], errors: [] }, plan: null, pending_confirmations: [], active_run_id: '', tools: [], events_seq: 0 };
}
/**
 * 假服务端：会话选择指针 + 单调 revision。
 * 写入必须带当前 revision，否则 409 —— 这就是防止窗口互相覆盖的 CAS。
 */
let saved = '';
let revision = 0;
let createdCount = 0;

function conflict(): ApiError {
  return new ApiError('选择已被更新', 409, 'E_SELECTION_CONFLICT',
    JSON.stringify({ session_id: saved, revision }));
}
/** 模拟「另一个窗口刚改了选择」：版本和值都变，旧窗口手里的版本立刻作废。 */
function otherWindowSelects(id: string): void {
  saved = id;
  revision += 1;
}

beforeEach(() => {
  saved = ''; revision = 0; createdCount = 0;
  setActivePinia(createPinia());
  vi.spyOn(agentSessionApi, 'getSelection').mockImplementation(async () => ({ session_id: saved, revision }));
  vi.spyOn(agentSessionApi, 'setSelection').mockImplementation(async (_ws, id, expected) => {
    if (expected !== revision) throw conflict();
    saved = id; revision += 1;
    return { session_id: saved, revision };
  });
  vi.spyOn(agentSessionApi, 'clearSelection').mockImplementation(async (_ws, expected) => {
    if (expected !== revision) throw conflict();
    saved = ''; revision += 1;
    return { session_id: '', revision };
  });
  vi.spyOn(agentSessionApi, 'createSession').mockImplementation(async () => {
    createdCount += 1;
    return snap('S' + createdCount);
  });
  vi.spyOn(agentSessionApi, 'getSession').mockImplementation(async (id: string) => snap(id));
  vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
  vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
});
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe('数据根会话选择', () => {
  it('新建后跨 store 恢复，不依赖 localStorage', async () => {
    const first = useAgentSessionStore(); await first.ensureSession();
    expect(saved).toBe('S1'); expect(revision).toBe(1); first.stopEventStream();
    setActivePinia(createPinia()); const restored = useAgentSessionStore();
    await restored.ensureSession();
    expect(agentSessionApi.createSession).toHaveBeenCalledTimes(1);
    expect(restored.snapshot?.session.session_id).toBe('S1'); restored.stopEventStream();
  });
  it('读取错误不创建新会话', async () => {
    vi.mocked(agentSessionApi.getSelection).mockRejectedValue(new Error('读取失败'));
    await expect(useAgentSessionStore().ensureSession()).rejects.toThrow('读取失败');
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
  });
  it('保存失败显式报错，重试时不得静默重复创建', async () => {
    vi.mocked(agentSessionApi.setSelection).mockRejectedValueOnce(new Error('写入失败'));
    const store = useAgentSessionStore();
    await expect(store.ensureSession()).rejects.toThrow('写入失败');
    // 会话已经建出来但没选上：不能假装没发生，也不能再建一个
    await expect(store.ensureSession()).rejects.toThrow('未被选中');
    expect(agentSessionApi.createSession).toHaveBeenCalledTimes(1);
    expect(saved).toBe('');
    // 用户明确确认清除后，才允许重新开始
    await store.reset();
    await store.ensureSession();
    expect(agentSessionApi.createSession).toHaveBeenCalledTimes(2);
    expect(store.sessionId).toBe('S2'); store.stopEventStream();
  });
  it('迟到的创建不会复活，清除不覆盖其他窗口的新选择', async () => {
    let resolve!: (value: AgentSessionSnapshot) => void;
    vi.mocked(agentSessionApi.createSession).mockReturnValue(new Promise(r => { resolve = r; }));
    const store = useAgentSessionStore(); const pending = store.ensureSession();
    await vi.waitFor(() => expect(agentSessionApi.createSession).toHaveBeenCalled());
    const clearing = store.reset(); otherWindowSelects('other'); resolve(snap('S1'));
    await pending;
    // 本窗口手上是版本 0，对方已到版本 1：清除必须被拒，对方的选择原样保留
    await expect(clearing).rejects.toThrow('选择已被更新');
    expect(store.sessionId).toBe('');
    expect(saved).toBe('other');
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
  });
  it('清除失败显式报错且保留当前会话', async () => {
    const store = useAgentSessionStore(); await store.ensureSession();
    vi.mocked(agentSessionApi.clearSelection).mockRejectedValueOnce(new Error('清除失败'));
    await expect(store.reset()).rejects.toThrow('清除失败'); expect(store.sessionId).toBe('S1');
    await store.reset(); expect(saved).toBe(''); store.stopEventStream();
  });
  it('别的窗口抢先改了选择时，旧版本清除被拒且对方选择保留', async () => {
    const store = useAgentSessionStore(); await store.ensureSession();
    expect(saved).toBe('S1');
    otherWindowSelects('S2');            // 另一个窗口把选择换成了 S2，版本前进
    await expect(store.reset()).rejects.toThrow();
    expect(saved).toBe('S2');            // 旧窗口不能把 S2 抹掉
    expect(store.sessionId).toBe('S1');  // 本地视图保持不变，由界面提示用户
    store.stopEventStream();
  });
});
