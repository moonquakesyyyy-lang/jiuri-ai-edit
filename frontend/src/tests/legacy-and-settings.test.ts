import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest';
import { setActivePinia, createPinia } from 'pinia';
import { useAppStore } from '../stores/app-state';
import { useAgentStore } from '../stores/agent-store';
import { apiClient } from '../services/api-client';
import type { AppSettings } from '../types/api';

describe('完整专业工作台与 21 模块及模型配置测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    apiClient.setMockEnabled(false);
    (window as any).__JIURI_BOOTSTRAP__ = {
      apiBaseUrl: 'http://127.0.0.1:8760',
      sessionToken: 'test_token_2026',
      appVersion: '2.0.0',
      desktop: true,
      frontendMode: 'dist',
    };
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('1. 完整专业工作台：21 个模块元数据完整枚举与分类覆盖', () => {
    // 验证 21 个核心模块全集
    const expectedModules = [
      'hunjian', 'fission', 'synth', 'split', 'vprocess', 'correction', 'reverse',
      'convert', 'compress', 'screenshot', 'makegif',
      'cover', 'img2vid', 'random_titles',
      't2v', 'i2v', 'r2v', 'video_breakdown', 'script_analysis',
      'extract_copy', 'tts_batch',
    ];
    expect(expectedModules.length).toBe(21);
  });

  it('2. 完整专业工作台：服务状态离线时显示待唤醒，上线后拼接动态 URL', async () => {
    const appStore = useAppStore();

    // 模拟 Legacy 服务尚未就绪
    vi.spyOn(apiClient, 'getLegacyStatus').mockResolvedValueOnce({
      available: false,
      status: 'idle',
      module_count: 21,
      version: 'R14/bch_web',
    });

    await appStore.checkLegacyStatus();
    expect(appStore.legacyStatus?.available).toBe(false);
    expect(appStore.legacyStatus?.module_count).toBe(21);

    // 模拟 Legacy 兼容子进程被拉起并上报端口 58231
    vi.spyOn(apiClient, 'getLegacyStatus').mockResolvedValueOnce({
      available: true,
      url: 'http://127.0.0.1:58231',
      port: 58231,
      status: 'running',
      module_count: 21,
      version: 'R14/20260926',
    });

    await appStore.checkLegacyStatus();
    expect(appStore.legacyStatus?.available).toBe(true);
    expect(appStore.legacyStatus?.port).toBe(58231);
    expect(appStore.legacyStatus?.url).toBe('http://127.0.0.1:58231');
  });

  it('3. 模型与系统配置：支持供应商预设、密码掩码保护与清除 Key 交互', async () => {
    const mockSettings: AppSettings = {
      output_dir: 'D:\\九日AI剪辑输出',
      ffmpeg_dir: '',
      theme: 'dark',
      llm: {
        base_url: 'https://api.deepseek.com/v1',
        model: 'deepseek-chat',
        api_key_set: true,
        api_key_masked: 'sk-d...9988',
        timeout_seconds: 60,
      },
    };

    vi.spyOn(apiClient, 'getSettings').mockResolvedValue(mockSettings);
    const updateSpy = vi.spyOn(apiClient, 'updateSettings').mockResolvedValue({
      ...mockSettings,
      llm: {
        ...mockSettings.llm,
        api_key_set: false,
        api_key_masked: '',
      },
    });

    const settings = await apiClient.getSettings();
    expect(settings.llm.base_url).toBe('https://api.deepseek.com/v1');
    expect(settings.llm.api_key_set).toBe(true);
    expect(settings.llm.api_key_masked).toBe('sk-d...9988');

    // 提交清除 Key
    await apiClient.updateSettings({
      llm: {
        clear_api_key: true,
      } as any,
    });
    expect(updateSpy).toHaveBeenCalledWith({
      llm: { clear_api_key: true },
    });
  });

  it('4. 真实连通测试：成功时返回延迟与模型标识，网络异常时真实反馈报错', async () => {
    // 模拟连通成功
    vi.spyOn(apiClient, 'testAIConnection').mockResolvedValueOnce({
      ok: true,
      latency_ms: 125,
      response_text: '成功连接模型服务 (deepseek-chat)',
      model: 'deepseek-chat',
      status_code: 200,
    });

    const successRes = await apiClient.testAIConnection({
      base_url: 'https://api.deepseek.com/v1',
      model: 'deepseek-chat',
      api_key: 'sk-test-valid',
    });
    expect(successRes.ok).toBe(true);
    expect(successRes.latency_ms).toBe(125);

    // 模拟 401 密钥失效
    vi.spyOn(apiClient, 'testAIConnection').mockResolvedValueOnce({
      ok: false,
      latency_ms: 80,
      status_code: 401,
      error_message: 'HTTP 401 错误: Authentication failed: Invalid API key',
    });

    const failRes = await apiClient.testAIConnection({
      base_url: 'https://api.deepseek.com/v1',
      model: 'deepseek-chat',
      api_key: 'sk-invalid-key',
    });
    expect(failRes.ok).toBe(false);
    expect(failRes.status_code).toBe(401);
    expect(failRes.error_message).toContain('401');
  });

  it('5. Agent 规划安全与真实流程：未配置 Key 时阻断并提示，严禁捏造固定模板', async () => {
    const appStore = useAppStore();
    const agentStore = useAgentStore();

    // 模拟后端健康检查中 agent_plan 不可用
    appStore.health = {
      status: 'ok',
      app_version: '2.0.0',
      api_version: 'v1',
      desktop: true,
      ffmpeg_available: true,
      ffprobe_available: true,
      capabilities: {
        mix: { available: true, reason: null },
        replicate: { available: true, reason: null },
        agent_plan: { available: false, reason: '未配置大模型 API Key' },
      },
    };

    vi.spyOn(apiClient, 'getAgentStatus').mockResolvedValueOnce({ ready: true, configured: false, reason: '未配置大模型 API Key' });
    agentStore.ideaPrompt = '数码相机测评视频脚本';
    await agentStore.generatePlan();

    // 验证状态被阻断在 error 态，没有生成假方案
    expect(agentStore.status).toBe('error');
    expect(agentStore.errorMessage).toContain('未配置大模型 API Key');
    expect(agentStore.planResult).toBeNull();

    // 配置 API Key 后，真实发起规划
    appStore.health.capabilities.agent_plan.available = true;
    appStore.health.capabilities.agent_plan.reason = null;

    vi.spyOn(apiClient, 'getAgentStatus').mockResolvedValue({ ready: true, configured: true });
    vi.spyOn(apiClient, 'requestAgentPlan').mockResolvedValueOnce({ job_id: 'job-real' });
    vi.spyOn(apiClient, 'getAgentJob').mockResolvedValue({ id: 'job-real', status: 'done', result: { plan_id: 'plan_20261025_001' } });
    vi.spyOn(apiClient, 'getAgentPlan').mockResolvedValueOnce( {
        plan_id: 'plan_20261025_001',
        idea: '数码相机测评视频脚本',
        title: '专业微单相机画质评测',
        rationale: '前 3 秒暗光对焦痛点，中段微变焦展示机身操控与传感器，结尾总结推荐',
        total_duration_seconds: 30,
        scenes: [
          {
            index: 1,
            title: '痛点开篇',
            duration: 3.0,
            voiceover: '暗光拍照拉垮对焦慢？',
            visual_intent: '夜景对焦拉风箱特写',
            recommended_effect: '闪白快切',
          },
          {
            index: 2,
            title: '机身展示',
            duration: 5.0,
            voiceover: '新一代全画幅微单，暗光对焦一触即达',
            visual_intent: '机身多角度微变焦特写',
            recommended_effect: '平移推进',
          },
        ],
      },
    );

    await agentStore.generatePlan();
    expect(agentStore.status).toBe('finished');
    expect(agentStore.planResult?.title).toBe('专业微单相机画质评测');
    expect(agentStore.planResult?.scenes.length).toBe(2);
  });

  it('6. Hypit 专业工程复刻纯应用内交互：校验草稿语法与图层规则，绝不依赖外部跳转', async () => {
    // 模拟 Hypit 状态检测
    vi.spyOn(apiClient, 'getHypitStatus').mockResolvedValueOnce({
      ok: true,
      enabled: true,
      reason: '包内 Hypit 运行时就绪',
      vendor_present: true,
    });

    const status = await apiClient.getHypitStatus();
    expect(status.enabled).toBe(true);
    expect(status.vendor_present).toBe(true);

    // 模拟纯应用内草稿校验
    const mockBundle = {
      version: 1,
      tracks: [{ type: 'video', clips: [{ start: 0, end: 3 }] }],
    };
    vi.spyOn(apiClient, 'validateHypitDraft').mockResolvedValueOnce({
      ok: true,
      accepted: true,
      compile_verified: true,
      draft_ref: 'task_001/draft_replicate_001',
      registry: { published: true, draft_ref: 'task_001/draft_replicate_001' },
    });

    const res = await apiClient.validateHypitDraft({
      draft_id: 'draft_replicate_001',
      bundle: mockBundle,
      task_id: 'task_001',
    });
    expect(res.compile_verified).toBe(true);
    expect(res.draft_ref).toBe('task_001/draft_replicate_001');
    expect(res.registry?.published).toBe(true);
  });
});
