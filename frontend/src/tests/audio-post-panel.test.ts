import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import { mount, flushPromises } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import AudioPostPanel from '../components/remix/AudioPostPanel.vue';
import { apiClient } from '../services/api-client';
import { legacyApi } from '../services/legacy-api';
import { useTaskStore } from '../stores/task-store';

beforeEach(() => {
  setActivePinia(createPinia());
  vi.spyOn(legacyApi, 'audioProfiles').mockResolvedValue({ presets: [] } as any);
});
afterEach(() => vi.restoreAllMocks());
const snapshot = (id: string) => ({task_id: id, state: 'succeeded',
  result: { output_files: [`D:/${id}.mp4`] }} as any);

it('固定指定任务；切换全局任务不改变待处理成片；点击后才提交', async () => {
  const store = useTaskStore();
  vi.spyOn(store, 'refreshTask').mockImplementation(async id => snapshot(id));
  const request = vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({
    done: 1, total: 1, failed: [], processed: [], output_dir: 'D:/audio', source: 'task' });
  const wrapper = mount(AudioPostPanel, {props: {taskId: 'selected', initialPreset: 'original'}});
  await flushPromises();
  store.activeTaskId = 'other';
  await flushPromises();
  expect(wrapper.text()).toContain('selected.mp4');
  expect(wrapper.text()).not.toContain('other.mp4');
  expect(request).not.toHaveBeenCalled();
  await wrapper.get('.run-btn').trigger('click');
  await flushPromises();
  const options = request.mock.calls[0][1] as any;
  expect(JSON.parse(options.body)).toMatchObject({source: 'task', task_id: 'selected', preset: 'original'});
  expect(wrapper.text()).toContain('完成 1 / 1');
  wrapper.unmount();
});

it('指定任务读取失败时禁止处理并提供重试', async () => {
  const store = useTaskStore();
  store.taskMap.other = snapshot('other');
  const refresh = vi.spyOn(store, 'refreshTask').mockResolvedValue(null);
  const wrapper = mount(AudioPostPanel, {props: {taskId: 'selected'}});
  await flushPromises();
  expect(wrapper.get('.run-btn').attributes('disabled')).toBeDefined();
  expect(wrapper.text()).toContain('selected 读取失败');
  expect(wrapper.text()).not.toContain('other.mp4');
  refresh.mockResolvedValue(snapshot('selected'));
  await wrapper.findAll('button').find(b => b.text() === '重新读取成片')!.trigger('click');
  await flushPromises();
  expect(wrapper.get('.run-btn').attributes('disabled')).toBeUndefined();
  wrapper.unmount();
});

it('异步读取旧任务回包不会覆盖新任务', async () => {
  const store = useTaskStore();
  let finish!: (value: any) => void;
  vi.spyOn(store, 'refreshTask').mockImplementation(id => id === 'old'
    ? new Promise(resolve => { finish = resolve; }) : Promise.resolve(snapshot(id)));
  const wrapper = mount(AudioPostPanel, {props: {taskId: 'old'}});
  await wrapper.setProps({taskId: 'new'});
  await flushPromises();
  finish(snapshot('old'));
  await flushPromises();
  expect(wrapper.text()).toContain('new.mp4');
  expect(wrapper.text()).not.toContain('old.mp4');
  wrapper.unmount();
});
