import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest';
import { setActivePinia, createPinia } from 'pinia';
import { useAssetStore } from '../stores/asset-store';
import { useRemixStore } from '../stores/remix-store';
import { useAppStore } from '../stores/app-state';
import { apiClient } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';
import type { CreateTaskPayload } from '../types/task';

// 验收真实数据 Fixture (来自 D:\JiuriAcceptance_20261025_1455\desktop-e2e.json 与后端第三轮签名输出)
const REAL_ASSET_IMPORT_RESPONSE = {
  ok: true,
  assets: [
    {
      asset_id: 'asset_83a332e8a9d3',
      path: 'D:\\JiuriAcceptance_20261025_1455\\data-selftest\\work\\selftest\\自检 素材1.mp4',
      name: '自检 素材1.mp4',
      duration: 3,
      width: 640,
      height: 360,
      fps: 30,
      has_audio: true,
      video_codec: 'h264',
      size_bytes: 109434,
      thumbnail: 'D:\\JiuriAcceptance_20261025_1455\\data-ui\\work\\thumbs\\asset_83a332e8a9d3.jpg',
      thumbnail_url: '/api/v1/assets/asset_83a332e8a9d3/thumbnail?exp=1792933193&sig=sig_thumb_001',
      media_url: '/api/v1/assets/asset_83a332e8a9d3/media?exp=1792933193&sig=sig_media_001',
      created_at: '2026-10-25T14:59:53+08:00',
    },
    {
      asset_id: 'asset_0e2db8700327',
      path: 'D:\\JiuriAcceptance_20261025_1455\\data-selftest\\work\\selftest\\自检 素材2.mp4',
      name: '自检 素材2.mp4',
      duration: 3,
      width: 640,
      height: 360,
      fps: 30,
      has_audio: true,
      video_codec: 'h264',
      size_bytes: 44459,
      thumbnail: 'D:\\JiuriAcceptance_20261025_1455\\data-ui\\work\\thumbs\\asset_0e2db8700327.jpg',
      thumbnail_url: '/api/v1/assets/asset_0e2db8700327/thumbnail?exp=1792933193&sig=sig_thumb_002',
      media_url: '/api/v1/assets/asset_0e2db8700327/media?exp=1792933193&sig=sig_media_002',
      created_at: '2026-10-25T14:59:53+08:00',
    },
  ],
  errors: [],
};

// 验收真实健康响应 Fixture (来自 D:\JiuriAcceptance_20261025_1455\runtime-health.json)
const REAL_HEALTH_RESPONSE = {
  app: {
    name: '九日AI剪辑',
    version: '2.0.0',
    api_version: 1,
    schema_version: 1,
  },
  status: 'ok',
  started_at: '2026-10-25T14:55:56.962+08:00',
  time: '2026-10-25T14:55:58.661+08:00',
  engine: {
    ffmpeg: 'D:\\JiuriAcceptance_20261025_1455\\_internal\\tools\\ffmpeg\\ffmpeg.exe',
    ffprobe: 'D:\\JiuriAcceptance_20261025_1455\\_internal\\tools\\ffmpeg\\ffprobe.exe',
    ffmpeg_available: true,
    ffprobe_available: true,
    ffmpeg_version: 'ffmpeg version 7.1.1',
    ffprobe_version: 'ffprobe version 7.1.1',
  },
  capabilities: {
    mix: {
      available: true,
      reason: '',
    },
    replicate: {
      available: true,
      reason: '',
    },
    agent_plan: {
      available: true,
      reason: '未配置模型 API Key，仅本地规则规划可用',
      modes: ['local_rules'],
      default_mode: 'local_rules',
      remote_configured: false,
      model: 'deepseek-chat',
    },
  },
  paths: {
    app_root: 'D:\\JiuriAcceptance_20261025_1455',
    frontend_dist: 'D:\\JiuriAcceptance_20261025_1455\\_internal\\frontend\\dist',
    frontend_built: true,
  },
};

describe('第二轮验收契约回归：素材 DTO 对齐、健康响应与混剪真实出片端到端', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    apiClient.setMockEnabled(false);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('P0：后端真实素材响应能够被正确归一化，生成合法 id、duration 及 HTTP 缩略图', async () => {
    // 模拟真实的 /api/v1/assets/import 响应
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => REAL_ASSET_IMPORT_RESPONSE,
      })
    );

    const assetStore = useAssetStore();
    const success = await assetStore.importFromPaths([
      'D:\\test1.mp4',
      'D:\\test2.mp4',
    ]);

    expect(success).toBe(true);
    expect(assetStore.assets.length).toBe(2);

    // 验证第一条素材
    const a1 = assetStore.assets[0];
    expect(a1.id).toBe('asset_83a332e8a9d3');
    expect(a1.asset_id).toBe('asset_83a332e8a9d3');
    expect(a1.duration).toBe(3);
    expect(a1.duration_seconds).toBe(3);
    expect(a1.thumbnail_url).toContain('/api/v1/assets/asset_83a332e8a9d3/thumbnail');

    // 验证第二条素材
    const a2 = assetStore.assets[1];
    expect(a2.id).toBe('asset_0e2db8700327');
    expect(a2.asset_id).toBe('asset_0e2db8700327');
    expect(a2.duration).toBe(3);
  });

  it('P0 闭环：真实素材导入 -> 一键全选 -> 校验表单 -> 提交任务，绝不出现 null ID 阻断 (422)', async () => {
    // 1. 模拟素材导入
    vi.spyOn(apiClient, 'importAssets').mockResolvedValueOnce({
      items: [
        apiClient.normalizeAsset(REAL_ASSET_IMPORT_RESPONSE.assets[0]),
        apiClient.normalizeAsset(REAL_ASSET_IMPORT_RESPONSE.assets[1]),
      ],
      errors: [],
    });

    const assetStore = useAssetStore();
    await assetStore.importFromPaths(['D:\\test1.mp4', 'D:\\test2.mp4']);

    // 2. 模拟前端组件「一键添加全部素材库文件」
    const remixStore = useRemixStore();
    const validIds = assetStore.assets
      .map((a) => a.id || a.asset_id)
      .filter((id): id is string => Boolean(id && typeof id === 'string' && id.trim().length > 0));
    remixStore.addAssets(validIds);

    // 验证加入后的混剪素材序列
    expect(remixStore.orderedAssetIds.length).toBe(2);
    expect(remixStore.orderedAssetIds).toEqual([
      'asset_83a332e8a9d3',
      'asset_0e2db8700327',
    ]);
    expect(remixStore.orderedAssetIds.includes(null as any)).toBe(false);
    expect(remixStore.orderedAssetIds.includes(undefined as any)).toBe(false);

    // 3. 配置参数并校验
    remixStore.options.target_duration_seconds = 4;
    remixStore.options.width = 540;
    remixStore.options.height = 960;
    remixStore.options.output_count = 1;
    remixStore.outputDir = 'D:\\JiuriAcceptance_20261025_1455\\mix-output';

    const isValid = remixStore.validateForm();
    expect(isValid).toBe(true);

    // 4. 捕获真实提交任务请求体
    let capturedPayload: CreateTaskPayload | null = null;
    vi.spyOn(apiClient, 'createTask').mockImplementation(async (payload) => {
      capturedPayload = payload;
      return {
        task_id: 'task_real_001',
        client_request_id: payload.client_request_id,
        state: 'queued',
        created_at: new Date().toISOString(),
      };
    });

    const taskId = await remixStore.submitTask();
    expect(taskId).toBe('task_real_001');

    // 核心断言：inputs.asset_ids 绝不为空，绝不含 null，且严格对齐真实素材 ID
    expect(capturedPayload).not.toBeNull();
    expect(capturedPayload!.inputs.asset_ids).toEqual([
      'asset_83a332e8a9d3',
      'asset_0e2db8700327',
    ]);
    expect(capturedPayload!.inputs.asset_ids.includes(null as any)).toBe(false);
  });

  it('P1：后端真实健康响应正确识别为「引擎就绪」，且服务断网与恢复时状态准确流转', async () => {
    const appStore = useAppStore();

    // 1. 成功健康响应
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => REAL_HEALTH_RESPONSE,
      })
    );

    await appStore.checkHealth();

    expect(appStore.health).not.toBeNull();
    expect(appStore.health?.status).toBe('ok');
    // 关键校验：engine.ffmpeg_available 映射成功
    expect(appStore.health?.ffmpeg_available).toBe(true);
    expect(appStore.health?.engine?.ffmpeg_available).toBe(true);
    expect(appStore.health?.capabilities?.mix?.available).toBe(true);
    expect(appStore.healthError).toBeNull();

    // 2. 模拟网络中断
    vi.stubGlobal(
      'fetch',
      vi.fn().mockRejectedValue(new Error('Network offline: Connection refused'))
    );

    await appStore.checkHealth();
    expect(appStore.health).toBeNull();
    expect(appStore.healthError).toContain('Connection refused');
    expect(appStore.isMockMode).toBe(false);

    // 3. 模拟网络恢复
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => REAL_HEALTH_RESPONSE,
      })
    );

    await appStore.checkHealth();
    expect(appStore.health).not.toBeNull();
    expect(appStore.health?.ffmpeg_available).toBe(true);
    expect(appStore.healthError).toBeNull();
  });

  it('P1：桌面原生桥状态具有响应式，pywebviewready 触发后自动识别为就绪', async () => {
    const appStore = useAppStore();

    // 模拟初始桥未注入
    (window as any).pywebview = undefined;
    expect(desktopBridge.checkReady()).toBe(false);
    expect(appStore.isDesktopBridgeReady).toBe(false);

    // 模拟 pywebview 注入并在 window 派发 pywebviewready 事件
    (window as any).pywebview = {
      api: {
        pickFiles: vi.fn().mockResolvedValue(['D:\\sample.mp4']),
        pickDirectory: vi.fn().mockResolvedValue('D:\\output'),
        takeDroppedFiles: vi.fn().mockResolvedValue(['D:\\drop.mp4']),
      },
    };

    window.dispatchEvent(new Event('pywebviewready'));

    // 验证响应式变量自动更新为 true
    expect(appStore.isDesktopBridgeReady).toBe(true);

    // 验证主动拉取拖放队列方法可用
    const dropped = await desktopBridge.takeDroppedFiles();
    expect(dropped).toEqual(['D:\\drop.mp4']);
  });

  it('R3-媒体安全与鉴权：缩略图与媒体流地址携带签名参数，且支持带 Bearer 头认证 Blob 兜底', async () => {
    // 注入会话 Token 以验证认证头携带
    (window as any).__JIURI_BOOTSTRAP__ = {
      apiBaseUrl: 'http://127.0.0.1:8760',
      sessionToken: 'test_session_token_xyz',
      appVersion: '2.0.0',
      desktop: true,
      frontendMode: 'dist',
    };

    const rawAsset = REAL_ASSET_IMPORT_RESPONSE.assets[0];
    const asset = apiClient.normalizeAsset(rawAsset);

    // 验证拼装后包含 apiBaseUrl、签名 sig 与过期时间 exp
    expect(asset.thumbnail_url).toContain('/api/v1/assets/asset_83a332e8a9d3/thumbnail?exp=1792933193&sig=sig_thumb_001');
    expect(asset.media_url).toContain('/api/v1/assets/asset_83a332e8a9d3/media?exp=1792933193&sig=sig_media_001');

    // 验证带 Bearer Token 的认证 Blob 转换兜底机制
    const fakeBlob = new Blob(['image-bytes'], { type: 'image/jpeg' });
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      blob: async () => fakeBlob,
    });
    vi.stubGlobal('fetch', mockFetch);

    // 模拟 URL.createObjectURL 与 revokeObjectURL
    const fakeBlobUrl = 'blob:http://127.0.0.1:8760/mock-uuid-thumb';
    const createObjectUrlSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue(fakeBlobUrl);
    const revokeObjectUrlSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

    const targetUrl = 'http://127.0.0.1:8760/api/v1/assets/asset_83a332e8a9d3/thumbnail';
    const blobResult = await apiClient.getAuthenticatedBlobUrl(targetUrl);

    // 验证成功返回 blob: URL
    expect(blobResult).toBe(fakeBlobUrl);
    expect(mockFetch).toHaveBeenCalledWith(
      targetUrl,
      expect.objectContaining({
        headers: expect.objectContaining({
          Authorization: 'Bearer test_session_token_xyz',
        }),
      })
    );

    // 验证释放逻辑
    apiClient.revokeBlobUrl(targetUrl);
    expect(revokeObjectUrlSpy).toHaveBeenCalledWith(fakeBlobUrl);

    delete (window as any).__JIURI_BOOTSTRAP__;
    createObjectUrlSpy.mockRestore();
    revokeObjectUrlSpy.mockRestore();
  });

  it('R3-内嵌播放器：逐镜复刻工作台使用 media_url 流式通道，杜绝本地 file:// 安全报错', async () => {
    const { useReplicateStore } = await import('../stores/replicate-store');
    const assetStore = useAssetStore();
    const replicateStore = useReplicateStore();

    // 导入包含媒体流签名的素材
    const normalized = apiClient.normalizeAsset(REAL_ASSET_IMPORT_RESPONSE.assets[0]);
    assetStore.assets = [normalized];

    // 设置为参考视频
    replicateStore.setReferenceAsset(normalized.id);

    expect(replicateStore.referenceAsset).not.toBeNull();
    // 验证素材具备可供 video 元素播放的签名 HTTP 媒体通道
    expect(replicateStore.referenceAsset?.media_url).toBeDefined();
    expect(replicateStore.referenceAsset?.media_url).toContain('/api/v1/assets/asset_83a332e8a9d3/media');
    expect(replicateStore.referenceAsset?.media_url).toContain('sig=sig_media_001');

    // 验证播放进度独立管理
    replicateStore.referenceCurrentTime = 1.8;
    expect(replicateStore.referenceCurrentTime).toBe(1.8);
  });
});
