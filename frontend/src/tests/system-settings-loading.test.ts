import { afterEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { flushPromises, mount } from '@vue/test-utils';
import SettingsView from '../views/SettingsView.vue';
import { apiClient } from '../services/api-client';
import { useAppStore } from '../stores/app-state';
import type { AppSettings } from '../types/api';

afterEach(() => vi.restoreAllMocks());

describe('系统设置加载', () => {
  it('读取完成前保持字段与保存禁用，旧深色配置归一为浅色后保存', async () => {
    setActivePinia(createPinia());
    let resolve!: (value: AppSettings) => void;
    vi.spyOn(apiClient, 'getSettings').mockReturnValue(new Promise(done => { resolve = done; }));
    const saved = { output_dir: 'D:\\验收输出', theme: 'light', llm: {} } as AppSettings;
    const save = vi.spyOn(apiClient, 'updateSettings').mockResolvedValue(saved);
    vi.spyOn(useAppStore(), 'checkHealth').mockResolvedValue(undefined);
    const wrapper = mount(SettingsView, {
      global: { stubs: { ModelHubPanel: true, ChannelHubPanel: true, HypitPaidStatus: true } },
    });
    await flushPromises();
    expect(wrapper.get('[data-testid="system-loading"]').text()).toContain('正在读取');
    expect(wrapper.get('fieldset').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="system-save"]').attributes('disabled')).toBeDefined();
    resolve({ output_dir: 'D:\\原目录', theme: 'dark', llm: {} } as AppSettings);
    await flushPromises();
    expect(wrapper.get('fieldset').attributes('disabled')).toBeUndefined();
    expect(wrapper.find('input[type="radio"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="theme-fixed-light"]').text()).toContain('浅色');
    await wrapper.get('input[type="text"]').setValue(saved.output_dir);
    await wrapper.get('[data-testid="system-save"]').trigger('click');
    await flushPromises();
    expect(save).toHaveBeenCalledWith({ output_dir: saved.output_dir, theme: 'light' });
    wrapper.unmount();
  });
});
