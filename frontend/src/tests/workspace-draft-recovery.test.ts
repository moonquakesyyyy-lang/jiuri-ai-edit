// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, type VueWrapper } from '@vue/test-utils';
import { nextTick } from 'vue';
import WorkspaceDraftRecovery from '../components/agent/WorkspaceDraftRecovery.vue';
import {
  WORKSPACE_DRAFTS_BACKUP_KEY,
  WORKSPACE_DRAFTS_KEY,
  writeWorkspaceDraft,
} from '../utils/workspace-drafts';

const wrappers: VueWrapper[] = [];
let blobs: string[] = [];
let downloads: string[] = [];

function render(notice: string, document = 'precut') {
  const wrapper = mount(WorkspaceDraftRecovery, {
    props: { scope: 'S1', document, notice },
  });
  wrappers.push(wrapper);
  return wrapper;
}

function storedRecord(scope: string, document: string, content: unknown) {
  writeWorkspaceDraft({
    scope,
    document,
    baseRevision: 0,
    baseline: '',
    content,
  });
}

beforeEach(() => {
  localStorage.clear();
  blobs = [];
  downloads = [];
  vi.stubGlobal('Blob', class {
    constructor(parts: unknown[]) {
      blobs.push(String(parts[0]));
    }
  });
  vi.stubGlobal('URL', {
    createObjectURL: vi.fn(() => 'blob:workspace-drafts'),
    revokeObjectURL: vi.fn(),
  });
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    downloads.push(this.download);
  });
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('草稿存储恢复入口', () => {
  it('没有 notice 时不渲染任何入口', () => {
    const wrapper = render('');
    expect(wrapper.find('[data-testid="precut-draft-recovery"]').exists()).toBe(false);
  });

  it('notice 存在时提供重试保存，不展示无人写入的冲突副本入口', async () => {
    const wrapper = render('本地保存失败');
    expect(wrapper.get('[data-testid="precut-storage-notice"]').text()).toBe('本地保存失败');
    expect(wrapper.find('[data-testid="precut-restore-conflict"]').exists()).toBe(false);
    expect(wrapper.text()).not.toContain('冲突草稿副本');
    await wrapper.get('[data-testid="precut-storage-retry"]').trigger('click');
    expect(wrapper.emitted('retry')).toEqual([[]]);
  });

  it('单条内容异常但 envelope 合法时不清空其他记录，可导出全部记录', async () => {
    storedRecord('S1', 'precut', { schema_version: 1, draft: { bad: true } });
    storedRecord('S1', 'sentence', { schema_version: 1, documents: [] });
    localStorage.setItem(WORKSPACE_DRAFTS_BACKUP_KEY, '{"old":"backup"}');
    const wrapper = render('本地精剪草稿格式无法读取，原记录已保留。');
    expect(wrapper.find('[data-testid="precut-storage-recover"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="precut-storage-export"]').exists()).toBe(true);
    await wrapper.get('[data-testid="precut-storage-export"]').trigger('click');
    await nextTick();
    expect(downloads).toEqual(['workspace-drafts-records.json']);
    const exported = JSON.parse(blobs[0]);
    expect(Object.keys(exported.records)).toHaveLength(2);
    const current = JSON.parse(localStorage.getItem(WORKSPACE_DRAFTS_KEY) ?? '{}');
    expect(Object.keys(current.records)).toHaveLength(2);
    expect(wrapper.find('[data-testid="precut-storage-recovery-error"]').exists()).toBe(false);
  });

  it('全局存储 parse 损坏时先备份再清空，成功后才触发重试保存', async () => {
    localStorage.setItem(WORKSPACE_DRAFTS_KEY, '{broken');
    const wrapper = render('草稿存储格式无法读取，已保留当前输入。');
    expect(wrapper.find('[data-testid="precut-storage-recover"]').exists()).toBe(true);
    await wrapper.get('[data-testid="precut-storage-recover"]').trigger('click');
    expect(localStorage.getItem(WORKSPACE_DRAFTS_KEY)).toBeNull();
    expect(localStorage.getItem(WORKSPACE_DRAFTS_BACKUP_KEY)).toBe('{broken');
    expect(wrapper.emitted('retry')).toEqual([[]]);
    expect(wrapper.find('[data-testid="precut-storage-retry"]').exists()).toBe(true);
    await wrapper.get('[data-testid="precut-storage-export"]').trigger('click');
    await nextTick();
    expect(downloads).toEqual(['workspace-drafts-backup.json']);
    expect(blobs[0]).toBe('{broken');
  });

  it('全局损坏且已有旧备份时，导出优先当前损坏主记录', async () => {
    localStorage.setItem(WORKSPACE_DRAFTS_KEY, '{current-broken');
    localStorage.setItem(WORKSPACE_DRAFTS_BACKUP_KEY, '{"old":true}');
    const wrapper = render('草稿存储格式无法读取，已保留当前输入。');
    await wrapper.get('[data-testid="precut-storage-export"]').trigger('click');
    await nextTick();
    expect(downloads).toEqual(['workspace-drafts-backup.json']);
    expect(blobs[0]).toBe('{current-broken');
    expect(localStorage.getItem(WORKSPACE_DRAFTS_KEY)).toBe('{current-broken');
  });

  it('存储不可用时不清空已有记录，恢复入口保持隐藏', () => {
    localStorage.setItem(WORKSPACE_DRAFTS_KEY, '{"version":1,"records":{}}');
    const wrapper = render('本地存储不可用，当前输入仅保留在窗口。');
    expect(wrapper.find('[data-testid="precut-storage-recover"]').exists()).toBe(false);
    expect(localStorage.getItem(WORKSPACE_DRAFTS_KEY)).toBe('{"version":1,"records":{}}');
  });
});
