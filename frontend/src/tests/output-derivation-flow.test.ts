import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import TaskMonitorView from '../views/TaskMonitorView.vue';
import TaskDetailView from '../components/tasks/TaskDetailView.vue';
import { useTaskStore } from '../stores/task-store';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { useAppStore } from '../stores/app-state';
import { useCreationHandoffStore } from '../stores/creation-handoff-store';
import { useProjectSpaceStore } from '../stores/project-space-store';
import { OUTPUT_DERIVATIONS_STORAGE_KEY, useOutputDerivationStore } from '../stores/output-derivation-store';
import { ApiError } from '../services/api-client';
import { outputDerivationApi, type OutputDerivationResult } from '../services/output-derivation-api';
import type { AgentSessionSnapshot } from '../services/agent-session-api';
import type { TaskSnapshot } from '../types/task';

const summary = { parent_task_id: 'parent', output_index: 1, shots: 3, duration: 6,
  width: 320, height: 568, fps: 25, output_sha256: 'a'.repeat(64) };
const preparation = () => ({ source_version: '{"digest":"source","media":{"device":5670842020527125151,"mtime_ns":1794919770495454100}}', summary: { ...summary } });
const result = (revision = 1): OutputDerivationResult => ({ ready: true,
  plan: { session_id: 'S1', revision, plan_id: 'plan-1' }, summary, validation: { ok: true } });
const snapshot = (revision = 0, sessionId = 'S1') => ({
  session: { session_id: sessionId, plan_revision: revision },
  plan: revision ? { session_id: sessionId, revision, plan_id: 'plan-1', mode: 'shots', shots: [] } : null,
} as unknown as AgentSessionSnapshot);
const wrappers: VueWrapper[] = [];
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (cause: Error) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}
beforeEach(() => {
  localStorage.removeItem(OUTPUT_DERIVATIONS_STORAGE_KEY);
  setActivePinia(createPinia());
  useAppStore().currentView = 'tasks';
  useCreationHandoffStore().conversationOpen = false;
  const sessions = useAgentSessionStore(); sessions.sessionId = 'S1'; sessions.snapshot = snapshot();
  const tasks = useTaskStore();
  tasks.taskMap.parent = { task_id: 'parent', type: 'mix', state: 'succeeded', result: { output_files: ['one.mp4', 'two.mp4'] },
    projects: [{ session_id: 'S1', title: '复制作品', archived: false }, { session_id: 'S2', title: '原作品', archived: false }] } as TaskSnapshot;
  tasks.activeTaskId = 'parent';
  vi.spyOn(outputDerivationApi, 'prepare').mockResolvedValue(preparation());
  vi.spyOn(outputDerivationApi, 'plan').mockResolvedValue(result());
  vi.spyOn(sessions, 'refresh').mockImplementation(async () => { sessions.snapshot = snapshot(1); });
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unexpected network')));
});
afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  localStorage.removeItem(OUTPUT_DERIVATIONS_STORAGE_KEY);
  expect(fetch).not.toHaveBeenCalled(); vi.restoreAllMocks(); vi.unstubAllGlobals();
});
async function open(wrapper?: VueWrapper) {
  if (!wrapper) {
    wrapper = mount(TaskMonitorView, { global: { stubs: { TaskListView: true, TaskDetailView: true, VideoPreviewModal: true } } });
    wrappers.push(wrapper);
  }
  wrapper.getComponent(TaskDetailView).vm.$emit('derive-output-plan', 'parent', 1);
  await flushPromises(); return wrapper;
}
async function prepare(wrapper: VueWrapper) {
  await wrapper.get('[data-testid="derive-prepare-confirm"]').trigger('click'); await flushPromises();
}
async function submit(wrapper: VueWrapper) {
  await wrapper.get('[data-testid="derive-plan-confirm"]').trigger('click'); await flushPromises();
}

it('关联的复制作品两步派生；零方案直接保存，刷新后进入既有镜头编辑入口', async () => {
  const parentBefore = JSON.stringify(useTaskStore().taskMap.parent);
  const wrapper = await open();
  expect(outputDerivationApi.prepare).not.toHaveBeenCalled();
  expect(wrapper.get('[data-testid="derive-output-index"]').text()).toBe('第 2 条');
  await prepare(wrapper);
  expect(outputDerivationApi.prepare).toHaveBeenCalledWith('S1', { parent_task_id: 'parent', output_index: 1 });
  expect(wrapper.get('[data-testid="derive-summary"]').text()).toContain('3 镜 / 6 秒');
  expect(wrapper.get('[data-testid="derive-summary"]').text()).toContain('320 × 568 / 25 fps');
  expect(wrapper.find('[data-testid="derive-replace-confirm"]').exists()).toBe(false);
  expect(outputDerivationApi.plan).not.toHaveBeenCalled();
  await submit(wrapper);
  expect(outputDerivationApi.plan).toHaveBeenCalledWith('S1', {
    parent_task_id: 'parent', output_index: 1, source_version: preparation().source_version,
    base_plan_revision: 0, replace_existing_plan: false, client_request_id: expect.any(String),
  });
  expect(useAgentSessionStore().refresh).toHaveBeenCalledTimes(1);
  expect(useAppStore().currentView).toBe('creation-home');
  expect(useCreationHandoffStore().conversationOpen).toBe(true);
  expect(JSON.stringify(useTaskStore().taskMap.parent)).toBe(parentBefore);
});

it('已有方案显式确认替换，提交准备时的CAS版本', async () => {
  useAgentSessionStore().snapshot = snapshot(4);
  vi.mocked(outputDerivationApi.plan).mockResolvedValue(result(5));
  vi.mocked(useAgentSessionStore().refresh).mockImplementation(async () => { useAgentSessionStore().snapshot = snapshot(5); });
  const wrapper = await open(); await prepare(wrapper);
  await submit(wrapper); expect(outputDerivationApi.plan).not.toHaveBeenCalled();
  await wrapper.get('[data-testid="derive-replace-confirm"]').setValue(true); await submit(wrapper);
  expect(outputDerivationApi.plan).toHaveBeenCalledWith('S1', expect.objectContaining({ base_plan_revision: 4, replace_existing_plan: true }));
  expect(useAppStore().currentView).toBe('creation-home');
});

it('未关联作品显示详情动作，显式打开详情保持当前会话', async () => {
  useAgentSessionStore().sessionId = 'other'; useAgentSessionStore().snapshot = snapshot(0, 'other');
  const space = useProjectSpaceStore();
  const detail = vi.spyOn(space, 'open').mockImplementation(async sessionId => { space.selected = { session_id: sessionId } as any; });
  const wrapper = await open(); await prepare(wrapper);
  expect(outputDerivationApi.prepare).not.toHaveBeenCalled(); expect(detail).not.toHaveBeenCalled();
  expect(wrapper.find('[data-testid="derive-replace-confirm"]').exists()).toBe(false);
  await wrapper.get('[data-testid="derive-open-project-S2"]').trigger('click'); await flushPromises();
  expect(detail).toHaveBeenCalledWith('S2'); expect(useAppStore().currentView).toBe('projects');
  expect(useAgentSessionStore().sessionId).toBe('other');
});

it('未知结果重试冻结完整payload及id，关闭重开仍使用原请求', async () => {
  const prepared = preparation(); vi.mocked(outputDerivationApi.prepare).mockResolvedValue(prepared);
  vi.mocked(outputDerivationApi.plan).mockRejectedValueOnce(new ApiError('请求超时', 0));
  const wrapper = await open(); await prepare(wrapper); await submit(wrapper);
  const original = JSON.stringify(vi.mocked(outputDerivationApi.plan).mock.calls[0][1]);
  prepared.source_version = '{"digest":"changed"}';
  useAgentSessionStore().snapshot = snapshot(9);
  await wrapper.get('[aria-label="关闭派生方案"]').trigger('click'); await open(wrapper);
  expect(wrapper.get('[data-testid="derive-plan-confirm"]').text()).toBe('使用原请求重试');
  await submit(wrapper);
  expect(JSON.stringify(vi.mocked(outputDerivationApi.plan).mock.calls[1][1])).toBe(original);
  expect(outputDerivationApi.prepare).toHaveBeenCalledTimes(1);
  expect(useAppStore().currentView).toBe('creation-home');
});

it.each(['CAS', 'STALE', 'BUSY', 'SCOPE'])('明确拒绝%s重新准备并创建新请求', async code => {
  vi.mocked(outputDerivationApi.plan).mockRejectedValueOnce(new ApiError('重新核验来源', 409, `E_OUTPUT_DERIVATION_${code}`));
  const wrapper = await open(); await prepare(wrapper); await submit(wrapper);
  expect(wrapper.get('[data-testid="derive-status"]').text()).toContain('重新核验来源');
  const originalId = vi.mocked(outputDerivationApi.plan).mock.calls[0][1].client_request_id;
  await prepare(wrapper); await submit(wrapper);
  expect(vi.mocked(outputDerivationApi.plan).mock.calls[1][1].client_request_id).not.toBe(originalId);
});

it.each(['task', 'session', 'close', 'unmount', 'view'])('准备时%s变化丢弃迟到结果', async mode => {
  const pending = deferred<ReturnType<typeof preparation>>();
  vi.mocked(outputDerivationApi.prepare).mockReturnValue(pending.promise);
  const wrapper = await open(); await prepare(wrapper);
  if (mode === 'task') useTaskStore().activeTaskId = null;
  if (mode === 'session') useAgentSessionStore().sessionId = 'S2';
  if (mode === 'close') await wrapper.get('[aria-label="关闭派生方案"]').trigger('click');
  if (mode === 'unmount') wrapper.unmount();
  if (mode === 'view') useAppStore().currentView = 'projects';
  pending.resolve(preparation()); await flushPromises();
  expect(wrapper.find('[data-testid="derive-summary"]').exists()).toBe(false);
  expect(outputDerivationApi.plan).not.toHaveBeenCalled();
});

it.each(['task', 'session', 'close', 'unmount', 'view'])('提交时%s变化阻止迟到刷新及导航', async mode => {
  const pending = deferred<OutputDerivationResult>(); vi.mocked(outputDerivationApi.plan).mockReturnValue(pending.promise);
  const wrapper = await open(); await prepare(wrapper); await submit(wrapper);
  if (mode === 'task') useTaskStore().activeTaskId = null;
  if (mode === 'session') useAgentSessionStore().sessionId = 'S2';
  if (mode === 'close') await wrapper.get('[aria-label="关闭派生方案"]').trigger('click');
  if (mode === 'unmount') wrapper.unmount();
  if (mode === 'view') useAppStore().currentView = 'projects';
  pending.resolve(result()); await flushPromises();
  expect(useAgentSessionStore().refresh).not.toHaveBeenCalled();
  expect(useAppStore().currentView).toBe(mode === 'view' ? 'projects' : 'tasks');
  expect(useCreationHandoffStore().conversationOpen).toBe(false);
});

it.each(['revision', 'session', 'plan-id', 'refresh-error'])('保存后快照%s不匹配阻止导航，仅重试刷新', async mode => {
  vi.mocked(useAgentSessionStore().refresh).mockImplementationOnce(async () => {
    useAgentSessionStore().snapshot = snapshot(mode === 'revision' ? 2 : 1, mode === 'session' ? 'other' : 'S1');
    if (mode === 'plan-id') useAgentSessionStore().snapshot!.plan!.plan_id = 'other';
    if (mode === 'refresh-error') useAgentSessionStore().error = '作品刷新失败';
  }).mockImplementationOnce(async () => { useAgentSessionStore().error = ''; useAgentSessionStore().snapshot = snapshot(1); });
  const wrapper = await open(); await prepare(wrapper); await submit(wrapper);
  expect(useAppStore().currentView).toBe('tasks');
  expect(wrapper.get('[data-testid="derive-plan-confirm"]').text()).toBe('重试核对方案');
  await submit(wrapper);
  expect(outputDerivationApi.plan).toHaveBeenCalledTimes(1);
  expect(useAppStore().currentView).toBe('creation-home');
});

it('准备后方案变更重新核验，刷新中切换会话阻止导航', async () => {
  const wrapper = await open(); await prepare(wrapper);
  useAgentSessionStore().snapshot = snapshot(2); await flushPromises();
  expect(wrapper.find('[data-testid="derive-summary"]').exists()).toBe(false);
  await prepare(wrapper); await wrapper.get('[data-testid="derive-replace-confirm"]').setValue(true);
  vi.mocked(outputDerivationApi.plan).mockResolvedValue(result(3));
  const refresh = deferred<void>(); vi.mocked(useAgentSessionStore().refresh).mockReturnValue(refresh.promise);
  await submit(wrapper); useAgentSessionStore().sessionId = 'S2'; refresh.resolve(); await flushPromises();
  expect(useAppStore().currentView).toBe('tasks'); expect(useCreationHandoffStore().conversationOpen).toBe(false);
});

it.each([0, 408, 429, 503])('提交状态%s后切页重挂载仍显式恢复原请求，其他作品不接管请求', async status => {
  vi.mocked(outputDerivationApi.plan).mockRejectedValueOnce(new ApiError('请求待核对', status));
  const first = await open(); await prepare(first); await submit(first);
  const original = JSON.stringify(vi.mocked(outputDerivationApi.plan).mock.calls[0][1]);
  first.unmount();
  useAgentSessionStore().sessionId = 'S2'; useAgentSessionStore().snapshot = snapshot(0, 'S2');
  const other = await open();
  expect(other.find('[data-testid="derive-prepare-confirm"]').exists()).toBe(true);
  expect(outputDerivationApi.plan).toHaveBeenCalledTimes(1);
  other.unmount();
  useAgentSessionStore().sessionId = 'S1'; useAgentSessionStore().snapshot = snapshot();
  const restored = await open();
  expect(restored.get('[data-testid="derive-plan-confirm"]').text()).toBe('使用原请求重试');
  expect(outputDerivationApi.plan).toHaveBeenCalledTimes(1);
  await submit(restored);
  expect(JSON.stringify(vi.mocked(outputDerivationApi.plan).mock.calls[1][1])).toBe(original);
  expect(outputDerivationApi.prepare).toHaveBeenCalledTimes(1);
  expect(useAppStore().currentView).toBe('creation-home');
});

it.each([0, 408, 429, 503])('提交状态%s后重建Pinia仍恢复相同请求正文', async status => {
  vi.mocked(outputDerivationApi.plan).mockRejectedValueOnce(new ApiError('请求待核对', status));
  const first = await open(); await prepare(first); await submit(first);
  const originalBytes = localStorage.getItem(OUTPUT_DERIVATIONS_STORAGE_KEY);
  expect(originalBytes).toBeTruthy();
  const stored = JSON.parse(originalBytes!);
  expect(stored.version).toBe(1);
  expect(stored.records[0].result).toBeUndefined();
  const originalBody = stored.records[0].body;
  first.unmount();
  setActivePinia(createPinia());
  useAppStore().currentView = 'tasks';
  useCreationHandoffStore().conversationOpen = false;
  const sessions = useAgentSessionStore(); sessions.sessionId = 'S1'; sessions.snapshot = snapshot();
  const tasks = useTaskStore();
  tasks.taskMap.parent = { task_id: 'parent', type: 'mix', state: 'succeeded',
    result: { output_files: ['one.mp4', 'two.mp4'] },
    projects: [{ session_id: 'S1', title: '复制作品', archived: false }] } as TaskSnapshot;
  tasks.activeTaskId = 'parent';
  vi.spyOn(sessions, 'refresh').mockImplementation(async () => { sessions.snapshot = snapshot(1); });
  const restored = await open();
  expect(restored.get('[data-testid="derive-plan-confirm"]').text()).toBe('使用原请求重试');
  await submit(restored);
  expect(JSON.stringify(vi.mocked(outputDerivationApi.plan).mock.calls[1][1])).toBe(originalBody);
  expect(useOutputDerivationStore().get(JSON.stringify(['S1', 'parent', 1]))).toBeUndefined();
  expect(JSON.parse(localStorage.getItem(OUTPUT_DERIVATIONS_STORAGE_KEY)!).records).toEqual([]);
  expect(useAppStore().currentView).toBe('creation-home');
});

it('本地恢复记录损坏时丢弃记录并允许发起新派生', async () => {
  localStorage.setItem(OUTPUT_DERIVATIONS_STORAGE_KEY, '{broken');
  setActivePinia(createPinia());
  useAppStore().currentView = 'tasks';
  const sessions = useAgentSessionStore(); sessions.sessionId = 'S1'; sessions.snapshot = snapshot();
  const tasks = useTaskStore();
  tasks.taskMap.parent = { task_id: 'parent', type: 'mix', state: 'succeeded',
    result: { output_files: ['one.mp4', 'two.mp4'] },
    projects: [{ session_id: 'S1', title: '复制作品', archived: false }] } as TaskSnapshot;
  tasks.activeTaskId = 'parent';
  const wrapper = await open();
  expect(wrapper.find('[data-testid="derive-prepare-confirm"]').exists()).toBe(true);
  expect(localStorage.getItem(OUTPUT_DERIVATIONS_STORAGE_KEY)).toBeNull();
});

it('浏览器存储写入失败时保留内存恢复请求', async () => {
  const wrapper = await open(); await prepare(wrapper);
  const setItem = Storage.prototype.setItem;
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
    if (key === OUTPUT_DERIVATIONS_STORAGE_KEY) throw new DOMException('quota', 'QuotaExceededError');
    return setItem.call(this, key, value);
  });
  vi.mocked(outputDerivationApi.plan).mockRejectedValueOnce(new ApiError('请求待核对', 408));
  await submit(wrapper);
  await wrapper.get('[aria-label="关闭派生方案"]').trigger('click');
  await open(wrapper);
  expect(wrapper.get('[data-testid="derive-plan-confirm"]').text()).toBe('使用原请求重试');
});

it('已保存但刷新失败时重挂载仅核对快照，不再次保存', async () => {
  vi.mocked(useAgentSessionStore().refresh).mockRejectedValueOnce(new Error('读取失败'));
  const first = await open(); await prepare(first); await submit(first); first.unmount();
  const restored = await open();
  expect(restored.get('[data-testid="derive-plan-confirm"]').text()).toBe('重试核对方案');
  await submit(restored);
  expect(outputDerivationApi.plan).toHaveBeenCalledTimes(1);
  expect(useAgentSessionStore().refresh).toHaveBeenCalledTimes(2);
  expect(useAppStore().currentView).toBe('creation-home');
});

it('请求在途重挂载后恢复共用在途请求，迟到页面不刷新或导航', async () => {
  const response = deferred<OutputDerivationResult>();
  vi.mocked(outputDerivationApi.plan).mockReturnValue(response.promise);
  const first = await open(); await prepare(first); await submit(first); first.unmount();
  const restored = await open();
  expect(restored.get('[data-testid="derive-plan-confirm"]').text()).toBe('使用原请求重试');
  await submit(restored);
  expect(outputDerivationApi.plan).toHaveBeenCalledTimes(1);
  expect(useAgentSessionStore().refresh).not.toHaveBeenCalled();
  response.resolve(result()); await flushPromises();
  expect(useAgentSessionStore().refresh).toHaveBeenCalledTimes(1);
  expect(useAppStore().currentView).toBe('creation-home');
});
