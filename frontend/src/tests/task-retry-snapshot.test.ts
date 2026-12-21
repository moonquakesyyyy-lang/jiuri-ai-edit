// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { useTaskStore } from '../stores/task-store';
import { apiClient, ApiError } from '../services/api-client';

describe('服务端任务重试', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.spyOn(apiClient, 'getTaskSnapshot').mockResolvedValue({
      task_id: 'child', state: 'succeeded', stage: 'done', seq: 1,
      created_at: new Date().toISOString(), result: null,
    } as any);
  });
  afterEach(() => {
    useTaskStore().stopAllSubscriptions();
    vi.restoreAllMocks();
  });
  const response = { task_id: 'child', client_request_id: 'server-id', state: 'queued' as const, created_at: '' };

  it('只发送parent和请求号，不自行复制请求', async () => {
    const retry = vi.spyOn(apiClient, 'retryTask').mockResolvedValue(response);
    const create = vi.spyOn(apiClient, 'createTask');
    await expect(useTaskStore().retryTask('parent')).resolves.toBe('child');
    expect(retry).toHaveBeenCalledWith('parent', expect.any(String));
    expect(create).not.toHaveBeenCalled();
    await useTaskStore().retryTask('parent');
    expect(retry.mock.calls[0][1]).not.toBe(retry.mock.calls[1][1]);
  });

  it.each([0, 500, 503, 408])('状态%s后沿用原请求号', async status => {
    const retry = vi.spyOn(apiClient, 'retryTask')
      .mockRejectedValueOnce(new ApiError('response unknown', status, 'NETWORK_ERROR'))
      .mockResolvedValue(response);
    await expect(useTaskStore().retryTask('parent')).rejects.toThrow();
    await useTaskStore().retryTask('parent');
    expect(retry.mock.calls[0][1]).toBe(retry.mock.calls[1][1]);
  });

  it('项目409提示透传，确定拒绝后可换请求号', async () => {
    const retry = vi.spyOn(apiClient, 'retryTask')
      .mockRejectedValueOnce(new ApiError('请回到作品核对后确认', 409, 'E_TASK_PROJECT_RETRY_REQUIRED'))
      .mockResolvedValue(response);
    await expect(useTaskStore().retryTask('parent')).rejects.toThrow('请回到作品');
    await useTaskStore().retryTask('parent');
    expect(retry.mock.calls[0][1]).not.toBe(retry.mock.calls[1][1]);
  });

  it('并发点击共享请求', async () => {
    let resolve!: (value: typeof response) => void;
    const retry = vi.spyOn(apiClient, 'retryTask').mockImplementation(() => new Promise(done => { resolve = done; }));
    const first = useTaskStore().retryTask('parent');
    const second = useTaskStore().retryTask('parent');
    expect(retry).toHaveBeenCalledTimes(1);
    resolve(response);
    expect(await Promise.all([first, second])).toEqual(['child', 'child']);
  });
});
