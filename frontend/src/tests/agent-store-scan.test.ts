/**
 * 素材目录扫描状态机（UX-02 / T04）。
 *
 * 关键纪律：切换目录后，旧目录的返回**不许**覆盖新目录的结果；
 * 目录来源必须显式（user/library/none），不能靠"留空就猜"。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { apiClient, type MaterialScanResponse } from '../services/api-client';
import { useAgentStore } from '../stores/agent-store';

type ScanResult = MaterialScanResponse;

/**
 * 有明确泛型的 deferred。
 *
 * 直接用 `let resolve: ((v: T) => void) | null = null` 会在严格模式下被收窄成
 * `never`：赋值发生在 Promise executor 闭包里，控制流分析看不到，所以可选调用
 * 处只有 `null` 一支。这里用确定赋值的 resolver 把类型固定成 T。
 */
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function scanBody(root: string, extra: Partial<ScanResult> = {}): ScanResult {
  return {
    state: 'ready',
    root,
    normalized_root: root,
    scanned: 2,
    valid: 2,
    failed: 0,
    total_duration: 6,
    files: [],
    errors: [],
    truncated: false,
    analysis: { metadata_only: true, visual_semantics: false, note: '仅元数据' },
    ...extra,
  };
}

describe('素材扫描状态机', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.restoreAllMocks();
  });

  it('切到 B 后，A 的迟到结果不会覆盖 B', async () => {
    const store = useAgentStore();
    const slowA = deferred<ScanResult>();

    vi.spyOn(apiClient, 'scanAssets')
      .mockImplementationOnce(() => slowA.promise)
      .mockImplementationOnce(async () => scanBody('D:/B'));

    const pendingA = store.scanMaterials('D:/A');
    const pendingB = store.scanMaterials('D:/B');
    await pendingB;

    expect(store.materialScan?.root).toBe('D:/B');
    expect(store.materialScanState).toBe('ready');

    slowA.resolve(scanBody('D:/A'));
    await pendingA;

    expect(store.materialScan?.root).toBe('D:/B');
    expect(store.materialDirectory).toBe('D:/B');
  });

  it('部分可用时保留失败文件与状态', async () => {
    const store = useAgentStore();
    vi.spyOn(apiClient, 'scanAssets').mockResolvedValueOnce(
      scanBody('D:/C', {
        state: 'partial',
        valid: 3,
        failed: 1,
        errors: [{ path: 'D:/C/坏素材.mp4', code: 'E_PROBE_FAILED', message: '无法读取时长' }],
      })
    );

    await store.scanMaterials('D:/C');

    expect(store.materialScanState).toBe('partial');
    expect(store.materialScan?.errors?.[0]?.path).toContain('坏素材');
    expect(store.materialScanError).toBeNull();
  });

  it('目录不可用时给真实错误，不假装成功', async () => {
    const store = useAgentStore();
    vi.spyOn(apiClient, 'scanAssets').mockRejectedValueOnce(new Error('E_SCAN_DENIED'));

    await store.scanMaterials('D:/D');

    expect(store.materialScanState).toBe('error');
    expect(store.materialScanError).toContain('E_SCAN_DENIED');
  });

  it('空目录不进入 ready', async () => {
    const store = useAgentStore();
    vi.spyOn(apiClient, 'scanAssets').mockResolvedValueOnce(
      scanBody('D:/E', { state: 'empty', scanned: 0, valid: 0 })
    );

    await store.scanMaterials('D:/E');

    expect(store.materialScanState).toBe('empty');
    expect(store.scanRunning).toBe(false);
  });

  it('目录来源显式：未选目录且无素材库时为 none', () => {
    const store = useAgentStore();
    store.materialDirectory = '';
    expect(store.materialDirSource).toBe('none');
    expect(store.resolvedMaterialDir).toBe('');

    store.materialDirectory = 'D:/F';
    expect(store.materialDirSource).toBe('user');
    expect(store.resolvedMaterialDir).toBe('D:/F');
  });

  it('空目录输入直接报错，不发请求', async () => {
    const store = useAgentStore();
    const spy = vi.spyOn(apiClient, 'scanAssets');

    const result = await store.scanMaterials('   ');

    expect(result).toBeNull();
    expect(spy).not.toHaveBeenCalled();
    expect(store.materialScanState).toBe('error');
  });
});
