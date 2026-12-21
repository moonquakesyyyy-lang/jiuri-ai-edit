import { afterEach, describe, expect, it, vi } from 'vitest';
import { legacyApi } from '../services/legacy-api';
import { ApiError, apiClient } from '../services/api-client';

/**
 * 冷启动竞态回归：窗口先于原引擎就绪加载时，后端返回 503 / E_LEGACY_API。
 * 客户端必须有界退避重试，而不是把「引擎尚未就绪」当成硬失败抛给用户。
 *
 * 实测时间线（D:\JiuriAIEdit_v2 冷启动）：
 *   08:02:17 窗口已加载 → 08:02:21 原引擎就绪（模块 21）
 * 修复前：工作台停在「模块清单加载失败 · 共 0 个模块」，必须手点重试。
 */

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function engineNotReady(): Response {
  return jsonResponse(
    { error: { code: 'E_LEGACY_API', message: '包内原引擎尚未就绪' } },
    503
  );
}

const modulesPayload = {
  modules: [
    { id: 'split', name: '视频分割', desc: '', cat: 'cut', icon: '', order: 1, oneof: '', tags: [], group_count: 0, field_count: 0, groups: [] },
  ],
};

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('引擎冷启动重试', () => {
  it.each([40000, 80000])('模型保存等待 %i ms 后成功，保持单次提交', async (delay) => {
    vi.useFakeTimers();
    const spy = vi.spyOn(globalThis, 'fetch').mockImplementation((_url, options) =>
      new Promise<Response>((resolve, reject) => {
        options?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
        setTimeout(() => resolve(jsonResponse({ providers: [], assignments: {} })), delay);
      }));
    const pending = apiClient.saveModelHub({ providers: [], assignments: {} });
    const outcome = expect(pending).resolves.toMatchObject({ providers: [] });
    await vi.advanceTimersByTimeAsync(delay);
    await outcome;
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it('引擎未就绪时自动重试，就绪后正常返回模块清单', async () => {
    let call = 0;
    const spy = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      call += 1;
      if (call <= 2) return engineNotReady();
      return jsonResponse(modulesPayload);
    });

    const res = await legacyApi.listModules();

    expect(res.modules).toHaveLength(1);
    expect(res.modules[0].id).toBe('split');
    expect(spy).toHaveBeenCalledTimes(3);
  });

  it('冷启动重试按指数退避，不再每 800ms 固定刷一次', async () => {
    const delays: number[] = [];
    const original = globalThis.setTimeout;
    let call = 0;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      call += 1;
      if (call <= 4) return engineNotReady();
      return jsonResponse(modulesPayload);
    });
    vi.spyOn(globalThis, 'setTimeout').mockImplementation(((
      fn: TimerHandler, ms?: number, ...args: unknown[]
    ) => {
      // 只加速冷启动退避，别动请求自身的 30s 超时定时器
      if (typeof ms === 'number' && ms >= 800 && ms <= 5000) {
        delays.push(ms);
        return original(fn, 0, ...args);
      }
      return original(fn, ms, ...args);
    }) as typeof globalThis.setTimeout);

    const res = await legacyApi.listModules();

    expect(res.modules).toHaveLength(1);
    expect(delays).toEqual([800, 1600, 3200, 5000]);
  });

  it('写操作遇到 503 不自动重试，避免重复创建或产生副作用', async () => {
    const spy = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => engineNotReady());
    await expect(apiClient.requestLegacy('/agent/sessions', { method: 'POST', body: '{}' }))
      .rejects.toBeInstanceOf(ApiError);
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it('非引擎未就绪的 503 不重试，立即抛出', async () => {
    const spy = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async () => jsonResponse({ error: { code: 'E_OTHER', message: '别的问题' } }, 503));

    await expect(legacyApi.listModules()).rejects.toBeInstanceOf(ApiError);
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it('4xx 业务错误不重试，立即抛出', async () => {
    const spy = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async () => jsonResponse({ error: { code: 'E_BAD', message: '参数错误' } }, 400));

    await expect(legacyApi.listModules()).rejects.toMatchObject({ status: 400 });
    expect(spy).toHaveBeenCalledTimes(1);
  });
});
