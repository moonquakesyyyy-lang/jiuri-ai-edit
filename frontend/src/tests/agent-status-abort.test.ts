/**
 * 冷启动时的 Agent 状态读取失败文案。
 *
 * 实测由来：原引擎冷启动约 20 秒，initialize 的 15 秒超时会中断状态请求，
 * 浏览器抛出的 "signal is aborted without reason" 直接进了卡片提示。
 * 中断只能是「还没起来」，不能把英文内部文案给用户看；真错误仍要原样透出。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { apiClient } from '../services/api-client';
import { useAgentStore } from '../stores/agent-store';

beforeEach(() => {
  setActivePinia(createPinia());
  vi.restoreAllMocks();
});

describe('refreshAgentStatus 失败文案', () => {
  it('请求被超时中断时给中文提示，不透出 AbortError 原文', async () => {
    const abortError = new Error('signal is aborted without reason');
    abortError.name = 'AbortError';
    vi.spyOn(apiClient, 'getAgentStatus').mockRejectedValue(abortError);

    const store = useAgentStore();
    await store.refreshAgentStatus();

    expect(store.agentStatus).toEqual({
      ready: false,
      configured: false,
      reason: '原引擎启动中，就绪后会自动复查',
    });
    expect(store.isAiConfigured).toBe(false);
  });

  it('signal 已中断但抛的是普通错误，也按中断处理', async () => {
    vi.spyOn(apiClient, 'getAgentStatus').mockRejectedValue(new Error('boom'));
    const controller = new AbortController();
    controller.abort();

    const store = useAgentStore();
    await store.refreshAgentStatus(controller.signal);

    expect(store.aiMissingReason).toBe('原引擎启动中，就绪后会自动复查');
  });

  it('真实失败原因原样保留', async () => {
    vi.spyOn(apiClient, 'getAgentStatus').mockRejectedValue(new Error('未配置模型密钥'));

    const store = useAgentStore();
    await store.refreshAgentStatus();

    expect(store.aiMissingReason).toBe('未配置模型密钥');
  });
});
