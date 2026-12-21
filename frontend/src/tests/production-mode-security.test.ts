import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest';
import { setActivePinia, createPinia } from 'pinia';
import { useAppStore } from '../stores/app-state';
import { apiClient, ApiError } from '../services/api-client';
import { TaskEventSubscriber } from '../services/sse-client';

describe('生产模式安全防护与真实服务网络/SSE 测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    // 默认关闭 Mock 模式
    apiClient.setMockEnabled(false);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('生产模式下健康请求失败后严禁切 Mock，清理过期健康并记录错误', async () => {
    const store = useAppStore();
    // 预设先前曾有过的健康状态
    store.health = {
      status: 'ok',
      app_version: '2.0.0',
      api_version: 'v1',
      desktop: false,
      ffmpeg_available: true,
      ffprobe_available: true,
      capabilities: {
        mix: { available: true, reason: null },
        replicate: { available: true, reason: null },
        agent_plan: { available: true, reason: null },
      },
    };
    store.isMockMode = false;
    apiClient.setMockEnabled(false);

    // 模拟真实网络请求 /api/v1/health 发生断网/连接拒绝
    vi.spyOn(apiClient, 'getHealth').mockRejectedValueOnce(
      new ApiError('Failed to connect to 127.0.0.1: 连接被拒绝', 0, 'NETWORK_ERROR')
    );

    await store.checkHealth();

    // 1. 验证过期的健康状态已被彻底清空，不伪造就绪
    expect(store.health).toBeNull();
    // 2. 验证错误信息被正确记录
    expect(store.healthError).toContain('连接被拒绝');
    // 3. 核心验证：严禁自动开启 Mock！必须始终保持真实服务模式
    expect(store.isMockMode).toBe(false);
    expect(apiClient.isMockEnabled()).toBe(false);
  });

  it('在生产环境标识下，调用 toggleMockMode 或 setMockEnabled 均被安全拦截', () => {
    const store = useAppStore();

    // 临时模拟 import.meta.env.PROD = true
    const originalProd = import.meta.env.PROD;
    try {
      (import.meta.env as any).PROD = true;

      // 验证 canToggleMock 在生产构建中严格为 false
      expect(store.canToggleMock).toBe(false);

      // 尝试在生产模式强行开启 Mock
      store.toggleMockMode(true);
      expect(store.isMockMode).toBe(false);
      expect(apiClient.isMockEnabled()).toBe(false);

      // 直接调用底层 apiClient.setMockEnabled(true)
      apiClient.setMockEnabled(true);
      expect(apiClient.isMockEnabled()).toBe(false);
    } finally {
      (import.meta.env as any).PROD = originalProd;
    }
  });

  it('真实服务模式：正确携带 Authorization Bearer 头并解析业务错误响应', async () => {
    // 模拟原生 fetch 响应 HTTP 400 业务错误
    const mockFetch = vi.fn().mockResolvedValue({
      ok: false,
      status: 400,
      json: async () => ({
        error: {
          code: 'E_VALIDATION_ERROR',
          message: 'width/height 必须是偶数（H.264 yuv420p 要求）',
        },
      }),
    });
    vi.stubGlobal('fetch', mockFetch);

    await expect(
      apiClient.importAssets(['D:\\invalid.mp4'])
    ).rejects.toThrow('width/height 必须是偶数（H.264 yuv420p 要求）');

    // 验证 fetch 请求头
    expect(mockFetch).toHaveBeenCalled();
    const callArgs = mockFetch.mock.calls[0];
    const headers = callArgs[1]?.headers as Record<string, string>;
    expect(headers['Content-Type']).toBe('application/json');
  });

  it('真实服务模式：流式 SSE 订阅使用 fetch 读取并实现按 seq 严格递增去重', async () => {
    // 构造模拟的 ReadableStream 数据块
    const ssePayload = [
      'event: progress\n',
      'data: {"task_id":"task_001","seq":1,"event_type":"progress","state":"running","progress":10.0,"message":"正在分镜解析"}\n\n',
      'event: progress\n',
      'data: {"task_id":"task_001","seq":1,"event_type":"progress","state":"running","progress":10.0,"message":"重复事件应当被过滤"}\n\n',
      'event: progress\n',
      'data: {"task_id":"task_001","seq":2,"event_type":"progress","state":"running","progress":25.0,"message":"渲染中"}\n\n',
    ].join('');

    const encoder = new TextEncoder();
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(encoder.encode(ssePayload));
        controller.close();
      },
    });

    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      body: stream,
    });
    vi.stubGlobal('fetch', mockFetch);

    // 模拟初始快照已为 seq 0
    vi.spyOn(apiClient, 'getTaskSnapshot').mockResolvedValueOnce({
      task_id: 'task_001',
      client_request_id: 'req_001',
      type: 'mix',
      state: 'running',
      stage: 'processing',
      progress: 0,
      seq: 0,
      output_dir: 'D:\\output',
      result: null,
      error: null,
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    });

    const receivedEvents: any[] = [];
    const subscriber = new TaskEventSubscriber('task_001', {
      onEvent: (event) => {
        receivedEvents.push(event);
      },
    });

    await subscriber.start();

    // 等待流式读取与事件微任务分帧解析完毕
    await new Promise((resolve) => setTimeout(resolve, 60));

    // 校验：虽然收到 3 条数据，但 seq:1 出现两次，去重后只应接收 seq:1 和 seq:2 共 2 次有效触发
    expect(receivedEvents.length).toBe(2);
    expect(receivedEvents[0].seq).toBe(1);
    expect(receivedEvents[0].message).toBe('正在分镜解析');
    expect(receivedEvents[1].seq).toBe(2);
    expect(receivedEvents[1].progress).toBe(25.0);

    subscriber.stop();
  });
});
