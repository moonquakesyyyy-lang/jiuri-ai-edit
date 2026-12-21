/**
 * P1-5：默认输出目录只有一个来源 = 设置页「输出目录」(GET /api/v1/settings 的 output_dir)。
 * remix / replicate store 初始为空，首次使用从 settings 取；用户改过就不覆盖。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { useRemixStore } from '../stores/remix-store';
import { useReplicateStore } from '../stores/replicate-store';
import { apiClient } from '../services/api-client';
import type { AppSettings } from '../types/api';

function settingsWith(outputDir: string): AppSettings {
  return {
    schema_version: 1,
    output_dir: outputDir,
    ffmpeg_dir: '',
    theme: 'dark',
    llm: { base_url: '', model: '', api_key_set: false, api_key_masked: '', timeout_seconds: 60 },
  } as AppSettings;
}

const stores = [
  ['remix-store', () => useRemixStore()],
  ['replicate-store', () => useReplicateStore()],
] as const;

describe.each(stores)('%s 默认输出目录', (_name, useStore) => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });
  afterEach(() => vi.restoreAllMocks());

  it('初始为空，不再硬编码目录', () => {
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue(settingsWith('E:\\设置里的目录'));
    const store = useStore();
    expect(store.outputDir).toBe('');
  });

  it('首次使用时从 settings.output_dir 填入', async () => {
    const spy = vi.spyOn(apiClient, 'getSettings').mockResolvedValue(settingsWith('E:\\设置里的目录'));
    const store = useStore();
    await store.loadDefaultOutputDir();
    expect(spy).toHaveBeenCalledTimes(1);
    expect(store.outputDir).toBe('E:\\设置里的目录');
  });

  it('用户手动改过后不被覆盖（加载前已填）', async () => {
    const spy = vi.spyOn(apiClient, 'getSettings').mockResolvedValue(settingsWith('E:\\设置里的目录'));
    const store = useStore();
    store.outputDir = 'F:\\我自己选的';
    await store.loadDefaultOutputDir();
    expect(spy).not.toHaveBeenCalled();
    expect(store.outputDir).toBe('F:\\我自己选的');
  });

  it('用户在请求返回前改了，也不被覆盖', async () => {
    let resolve!: (s: AppSettings) => void;
    vi.spyOn(apiClient, 'getSettings').mockReturnValue(new Promise((r) => (resolve = r)));
    const store = useStore();
    const p = store.loadDefaultOutputDir();
    store.outputDir = 'F:\\我自己选的';
    resolve(settingsWith('E:\\设置里的目录'));
    await p;
    expect(store.outputDir).toBe('F:\\我自己选的');
  });

  it('已填入默认后再次加载不重复请求、不覆盖用户修改', async () => {
    const spy = vi.spyOn(apiClient, 'getSettings').mockResolvedValue(settingsWith('E:\\设置里的目录'));
    const store = useStore();
    await store.loadDefaultOutputDir();
    store.outputDir = 'F:\\我自己选的';
    await store.loadDefaultOutputDir();
    expect(spy).toHaveBeenCalledTimes(1);
    expect(store.outputDir).toBe('F:\\我自己选的');
  });

  it('settings 读取失败时保持空值，交给表单校验提示', async () => {
    vi.spyOn(apiClient, 'getSettings').mockRejectedValue(new Error('network'));
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const store = useStore();
    await store.loadDefaultOutputDir();
    expect(store.outputDir).toBe('');
  });
});
