import { beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import SkillCatalogPanel from '../components/settings/SkillCatalogPanel.vue';
import { skillCatalogApi } from '../services/skill-catalog-api';
import type { SkillEntry } from '../types/skill-catalog';

vi.mock('../services/skill-catalog-api', () => ({ skillCatalogApi: {
  list: vi.fn(), listRuns: vi.fn(), read: vi.fn(), save: vi.fn(), state: vi.fn(),
} }));

function fixture(): SkillEntry {
  return { skill_id: 'text:one', kind: 'text', enabled: true, state_revision: 3,
    active_revision: 2, latest_revision: 2,
    active: { skill_id: 'text:one', revision: 2, title: '风格指引', content: '新版指引', content_sha: 'sha2', created_at: 'stamp' },
    versions: [2, 1].map(revision => ({ revision, title: '风格指引', content_sha: `sha${revision}`, created_at: 'stamp' })),
  };
}

async function clickText(wrapper: ReturnType<typeof mount>, text: string) {
  const button = wrapper.findAll('button').find(item => item.text() === text);
  expect(button).toBeDefined();
  await button!.trigger('click');
  await flushPromises();
}

describe('技能版本面板', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(skillCatalogApi.list).mockResolvedValue({ catalog: { catalog_version: 1, registry_digest: 'digest' }, skills: [fixture()] });
    vi.mocked(skillCatalogApi.read).mockResolvedValue({ ...fixture().active, revision: 1, content: '旧版指引', content_sha: 'sha1' });
    vi.mocked(skillCatalogApi.state).mockResolvedValue(fixture());
    vi.mocked(skillCatalogApi.save).mockResolvedValue(fixture());
    vi.mocked(skillCatalogApi.listRuns).mockResolvedValue({ runs: [{ run_id: 'run-current', created_at: 'stamp',
      catalog_version: 1, registry_digest: 'digest', skills: [{ skill_id: 'text:one', revision: 1,
        title: '风格指引', content_sha: 'sha1' }] }] });
  });

  it('读取历史版本并通过状态版本锁回滚', async () => {
    const wrapper = mount(SkillCatalogPanel);
    await flushPromises();
    await wrapper.get('[data-testid="skill-entry"]').trigger('click');
    expect(wrapper.text()).toContain('生效 v2');
    await wrapper.get('select').setValue('1');
    await flushPromises();
    expect(skillCatalogApi.read).toHaveBeenCalledWith('text:one', 1);
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('旧版指引');
    vi.mocked(skillCatalogApi.state).mockResolvedValueOnce({ ...fixture(), active_revision: 1, latest_revision: 2,
      active: { ...fixture().active, revision: 1, content: '旧版指引', content_sha: 'sha1' } });
    await clickText(wrapper, '回滚到此版本');
    expect(skillCatalogApi.state).toHaveBeenCalledWith(expect.objectContaining({ state_revision: 3 }), { active_revision: 1 });
    expect(skillCatalogApi.read).toHaveBeenLastCalledWith('text:one', 1);
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('旧版指引');
    expect(wrapper.get('[role="status"]').text()).toContain('当前运行保留固定版本');
  });

  it('显式停用且保存新版不自动生效', async () => {
    const wrapper = mount(SkillCatalogPanel);
    await flushPromises();
    await wrapper.get('[data-testid="skill-entry"]').trigger('click');
    await clickText(wrapper, '停用技能');
    expect(skillCatalogApi.state).toHaveBeenCalledWith(expect.anything(), { enabled: false });
    vi.mocked(skillCatalogApi.state).mockClear();
    await wrapper.get('input[aria-label="技能名称"]').setValue('风格指引');
    await wrapper.get('textarea').setValue('下一版本');
    await clickText(wrapper, '保存新版本');
    expect(skillCatalogApi.save).toHaveBeenCalledWith('text:one', '风格指引', '下一版本', 2);
    expect(skillCatalogApi.state).not.toHaveBeenCalled();
    expect(wrapper.get('[role="status"]').text()).toContain('版本已保存');
  });

  it('新建用户技能并显示保存失败', async () => {
    const wrapper = mount(SkillCatalogPanel);
    await flushPromises();
    await wrapper.get('[data-testid="skill-create"]').trigger('click');
    await flushPromises();
    await wrapper.get('input[aria-label="技能名称"]').setValue('我的技能');
    await wrapper.get('textarea').setValue('优先素材原声');
    vi.mocked(skillCatalogApi.save).mockRejectedValueOnce(new Error('技能版本已更新'));
    await clickText(wrapper, '保存新版本');
    expect(skillCatalogApi.save).toHaveBeenCalledWith(null, '我的技能', '优先素材原声', 0);
    expect(wrapper.get('[role="alert"]').text()).toContain('技能版本已更新');
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('优先素材原声');
  });

  it('保存冲突时保留草稿并允许刷新基准后重试', async () => {
    const wrapper = mount(SkillCatalogPanel);
    await flushPromises();
    await wrapper.get('[data-testid="skill-entry"]').trigger('click');
    await wrapper.get('textarea').setValue('并发编辑草稿');
    vi.mocked(skillCatalogApi.save).mockRejectedValueOnce(new Error('技能版本已更新，请刷新后保存'));
    await clickText(wrapper, '保存新版本');
    expect(wrapper.findAll('[data-testid="skill-conflict-refresh"]')).toHaveLength(1);
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('并发编辑草稿');

    const refreshed = { ...fixture(), latest_revision: 3,
      versions: [...fixture().versions, { revision: 3, title: '协作更新', content_sha: 'sha3', created_at: 'stamp' }] };
    vi.mocked(skillCatalogApi.list).mockResolvedValueOnce({ catalog: { catalog_version: 1, registry_digest: 'digest' }, skills: [refreshed] });
    await clickText(wrapper, '刷新版本基准并保留编辑');
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('并发编辑草稿');
    await clickText(wrapper, '保存新版本');
    expect(skillCatalogApi.save).toHaveBeenLastCalledWith('text:one', '风格指引', '并发编辑草稿', 3);
  });

  it('拒绝新建或切换时保留未保存输入', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const wrapper = mount(SkillCatalogPanel);
    await flushPromises();
    await wrapper.get('[data-testid="skill-entry"]').trigger('click');
    await wrapper.get('textarea').setValue('尚未保存');
    await wrapper.get('[data-testid="skill-entry"]').trigger('click');
    await clickText(wrapper, '新建文本技能');
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('尚未保存');
    expect(confirm).toHaveBeenCalledTimes(2);
    confirm.mockRestore();
  });

  it('拒绝状态变更确认时保留编辑草稿', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const wrapper = mount(SkillCatalogPanel);
    await flushPromises();
    await wrapper.get('[data-testid="skill-entry"]').trigger('click');
    await wrapper.get('textarea').setValue('待保存指引');
    await clickText(wrapper, '停用技能');
    expect(skillCatalogApi.state).not.toHaveBeenCalled();
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('待保存指引');
    confirm.mockRestore();
  });

  it('保存成功后列表读取失败仍保留已保存版本和编辑内容', async () => {
    const wrapper = mount(SkillCatalogPanel);
    await flushPromises();
    await wrapper.get('[data-testid="skill-entry"]').trigger('click');
    await wrapper.get('input[aria-label="技能名称"]').setValue('风格指引');
    await wrapper.get('textarea').setValue('已保存内容');
    vi.mocked(skillCatalogApi.save).mockResolvedValueOnce({ ...fixture(), latest_revision: 3,
      active: { ...fixture().active, content: '已保存内容', revision: 3 } });
    vi.mocked(skillCatalogApi.list).mockRejectedValueOnce(new Error('列表读取失败'));
    await clickText(wrapper, '保存新版本');
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('已保存内容');
    expect(wrapper.get('[role="alert"]').text()).toContain('版本已保存');
    expect(wrapper.get('[data-testid="skill-saved-content"]').text()).toContain('已保存内容');
  });

  it('读取历史版本失败后可重试', async () => {
    const wrapper = mount(SkillCatalogPanel);
    await flushPromises();
    await wrapper.get('[data-testid="skill-entry"]').trigger('click');
    vi.mocked(skillCatalogApi.read).mockRejectedValueOnce(new Error('网络不可用'));
    await wrapper.get('select').setValue('1');
    await flushPromises();
    expect(wrapper.get('[data-testid="skill-read-retry"]').text()).toBe('重试读取技能');
    await clickText(wrapper, '重试读取技能');
    expect(skillCatalogApi.read).toHaveBeenLastCalledWith('text:one', 1);
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('旧版指引');
  });

  it('内置说明支持启停与版本选择，正文由软件维护', async () => {
    vi.mocked(skillCatalogApi.list).mockResolvedValue({ catalog: { catalog_version: 1, registry_digest: 'digest' },
      skills: [{ ...fixture(), kind: 'builtin', enabled: false }] });
    const wrapper = mount(SkillCatalogPanel);
    await flushPromises();
    await wrapper.get('[data-testid="skill-entry"]').trigger('click');
    expect(wrapper.get('textarea').attributes('disabled')).toBeDefined();
    expect(wrapper.findAll('button').some(item => item.text() === '保存新版本')).toBe(false);
    await clickText(wrapper, '启用技能');
    expect(skillCatalogApi.state).toHaveBeenCalledWith(expect.anything(), { enabled: true });
  });

  it('状态更新后采用列表读回的并发最新值', async () => {
    const wrapper = mount(SkillCatalogPanel);
    await flushPromises();
    await wrapper.get('[data-testid="skill-entry"]').trigger('click');
    const latest = { ...fixture(), active_revision: 1, latest_revision: 3, state_revision: 5,
      active: { ...fixture().active, revision: 1, content: '服务端最新正文' } };
    vi.mocked(skillCatalogApi.state).mockResolvedValueOnce({ ...fixture(), active_revision: 1, latest_revision: 2 });
    vi.mocked(skillCatalogApi.list).mockResolvedValueOnce({ catalog: { catalog_version: 1, registry_digest: 'digest' }, skills: [latest] });
    await clickText(wrapper, '停用技能');
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('服务端最新正文');
    expect(wrapper.text()).toContain('最新 v3');
  });

  it('读取Agent运行快照并展示固定版本号', async () => {
    const wrapper = mount(SkillCatalogPanel);
    await flushPromises();
    await wrapper.get('input[aria-label="运行记录会话编号"]').setValue('session-one');
    await clickText(wrapper, '读取运行版本');
    expect(skillCatalogApi.listRuns).toHaveBeenCalledWith('session-one');
    expect(wrapper.get('[data-testid="skill-run-run-current"]').text()).toContain('风格指引 v1');
  });
});
