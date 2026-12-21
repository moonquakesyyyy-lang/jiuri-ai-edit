import { afterEach, describe, expect, it, vi } from 'vitest';
import { legacyApi } from '../services/legacy-api';
import { ApiError, apiClient } from '../services/api-client';

/**
 * 冷启动探路合并回归。
 *
 * 引擎就绪是全局状态：三个只读端点各自退避，只会在本机多刷一堆注定失败的 503。
 * 约定是「一个探针 + 其余等待同一结果」，但探针自己失败时必须让等待者接力，
 * 否则任何一个端点先坏掉就会把全站拖住。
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

function pathOf(input: unknown): string {
  try {
    return new URL(String(input), 'http://127.0.0.1').pathname;
  } catch {
    return String(input);
  }
}

/** 把冷启动退避压成 0，别让测试真等 800+1600+3200 毫秒。 */
function accelerateBackoff() {
  const original = globalThis.setTimeout;
  vi.spyOn(globalThis, 'setTimeout').mockImplementation(((
    fn: TimerHandler, ms?: number, ...args: unknown[]
  ) => {
    if (typeof ms === 'number' && ms >= 800 && ms <= 5000) {
      return original(fn, 0, ...args);
    }
    return original(fn, ms, ...args);
  }) as typeof globalThis.setTimeout);
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('冷启动探路合并', () => {
  it('三个只读请求同时遇冷启动 503 时只保留一个探针', async () => {
    accelerateBackoff();
    let engineReady = false;
    let probeCalls = 0;
    const callsByPath = new Map<string, number>();
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = pathOf(input);
      callsByPath.set(path, (callsByPath.get(path) || 0) + 1);
      if (engineReady) return jsonResponse(modulesPayload);
      if (path.endsWith('/modules')) {
        probeCalls += 1;
        if (probeCalls >= 4) {
          engineReady = true;
          return jsonResponse(modulesPayload);
        }
      }
      return engineNotReady();
    });

    await Promise.all([
      legacyApi.listModules(),
      apiClient.requestLegacy<{ ok: boolean }>('/legacy/jobs?limit=5'),
      apiClient.requestLegacy<{ ok: boolean }>('/agent/status'),
    ]);

    // 探针重试到第 4 次成功；另外两个各只在加入前发过一次 503，随后各试一次。
    expect(callsByPath.get('/api/v1/modules')).toBe(4);
    expect(callsByPath.get('/api/v1/legacy/jobs')).toBe(2);
    expect(callsByPath.get('/api/v1/agent/status')).toBe(2);
  });

  it('等待探针的请求被取消时立刻退出，不再发请求', async () => {
    let modulesCalls = 0;
    let jobsCalls = 0;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = pathOf(input);
      if (path.endsWith('/modules')) {
        modulesCalls += 1;
        return modulesCalls === 1 ? engineNotReady() : jsonResponse(modulesPayload);
      }
      jobsCalls += 1;
      return engineNotReady();
    });

    const controller = new AbortController();
    const probe = legacyApi.listModules();
    const waiter = apiClient.requestLegacy('/legacy/jobs', { signal: controller.signal });
    // 探针第一次退避 800ms，取消必须发生在这段等待之内、且不被退避拖住。
    await new Promise((resolve) => setTimeout(resolve, 100));
    controller.abort();

    await expect(waiter).rejects.toBeInstanceOf(ApiError);
    await expect(waiter).rejects.toMatchObject({ status: 503 });
    await expect(probe).resolves.toMatchObject({ modules: [{ id: 'split' }] });
    expect(jobsCalls).toBe(1);
    expect(modulesCalls).toBe(2);
  });

  it('探针自己失败时等待者接手探路并成功', async () => {
    accelerateBackoff();
    let modulesCalls = 0;
    let jobsCalls = 0;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = pathOf(input);
      if (path.endsWith('/modules')) {
        modulesCalls += 1;
        if (modulesCalls === 1) return engineNotReady();
        return jsonResponse({ error: { code: 'E_MODULES', message: '模块清单损坏' } }, 500);
      }
      jobsCalls += 1;
      return jobsCalls === 1 ? engineNotReady() : jsonResponse({ ok: true });
    });

    const probe = legacyApi.listModules();
    const waiter = apiClient.requestLegacy<{ ok: boolean }>('/legacy/jobs');

    await expect(probe).rejects.toMatchObject({ status: 500 });
    await expect(waiter).resolves.toEqual({ ok: true });
    expect(modulesCalls).toBe(2);
    expect(jobsCalls).toBe(2);
  });
});
