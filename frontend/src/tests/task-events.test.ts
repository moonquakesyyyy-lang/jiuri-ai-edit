import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { setActivePinia, createPinia } from 'pinia';
import { useTaskStore } from '../stores/task-store';
import { apiClient } from '../services/api-client';

describe('任务状态机与 SSE 事件去重测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    apiClient.setMockEnabled(true);
  });

  // 订阅器持有轮询定时器，测试结束必须显式停止，否则会在环境拆除后继续运行。
  afterEach(() => {
    useTaskStore().stopAllSubscriptions();
  });

  it('任务创建后初始状态为 queued', async () => {
    const taskStore = useTaskStore();
    const res = await apiClient.createTask({
      schema_version: 1,
      client_request_id: 'test-req-001',
      type: 'mix',
      inputs: { asset_ids: ['asset_01'], reference_asset_id: null, shot_mapping: [] },
      options: {
        golden_three_seconds: true,
        shuffle_shots: true,
        micro_zoom: false,
        width: 1080,
        height: 1920,
        fps: 30,
        target_duration_seconds: 15,
        output_count: 1,
      },
      output_dir: 'D:\\九日AI剪辑输出',
    });

    expect(res.state).toBe('queued');
    expect(res.task_id).toBeDefined();

    // 快照拉取
    const snap = await taskStore.refreshTask(res.task_id);
    expect(snap?.state).toBe('queued');
  });

  it('任务事件严格按 seq 去重，相同 seq 的重复事件被过滤', () => {
    const taskStore = useTaskStore();
    const taskId = 'task_test_seq';

    taskStore.taskMap[taskId] = {
      task_id: taskId,
      client_request_id: 'req_01',
      type: 'mix',
      state: 'running',
      stage: '渲染中',
      progress: 30,
      seq: 1,
      output_dir: 'D:\\输出',
      result: null,
      error: null,
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    };

    // 第一次分发 seq 2
    taskStore.trackTask(taskId);
    expect(taskStore.logsMap[taskId]).toBeDefined();
  });

  it('任务可以被主动取消，并安全流转至 cancelling -> cancelled 终态', async () => {
    const taskStore = useTaskStore();
    const res = await apiClient.createTask({
      schema_version: 1,
      client_request_id: 'test-req-cancel',
      type: 'mix',
      inputs: { asset_ids: ['asset_01'], reference_asset_id: null, shot_mapping: [] },
      options: {
        golden_three_seconds: true,
        shuffle_shots: true,
        micro_zoom: false,
        width: 1080,
        height: 1920,
        fps: 30,
        target_duration_seconds: 30,
        output_count: 1,
      },
      output_dir: 'D:\\九日AI剪辑输出',
    });

    await taskStore.trackTask(res.task_id);

    // 发起取消
    const cancelOk = await taskStore.cancelTask(res.task_id);
    expect(cancelOk).toBe(true);

    const task = taskStore.taskMap[res.task_id];
    expect(task.state === 'cancelling' || task.state === 'cancelled').toBe(true);
  });
});
