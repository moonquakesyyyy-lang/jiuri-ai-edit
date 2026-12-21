import { describe, it, expect, beforeEach, vi } from 'vitest';
import { setActivePinia, createPinia } from 'pinia';
import { useAppStore } from '../stores/app-state';

describe('固定浅色主题契约', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    localStorage.clear();
    document.body.className = '';
  });

  it('初始默认为浅色模式', () => {
    const store = useAppStore();
    expect(store.theme).toBe('light');
    expect(store.isDark).toBe(false);
  });

  it('切换请求始终保持浅色并持久化 light', () => {
    const store = useAppStore();
    store.toggleTheme();
    expect(store.theme).toBe('light');
    expect(store.isDark).toBe(false);
    expect(localStorage.getItem('jiuri_theme')).toBe('light');
  });

  it('旧配置中的 dark 归一为 light，且不残留 theme-dark', () => {
    localStorage.setItem('jiuri_theme', 'dark');
    const store = useAppStore();
    expect(store.theme).toBe('light');
    expect(store.isDark).toBe(false);
    expect(localStorage.getItem('jiuri_theme')).toBe('light');

    document.body.classList.add('theme-dark');
    store.applyTheme();
    expect(document.body.classList.contains('theme-dark')).toBe(false);
    expect(document.body.classList.contains('theme-light')).toBe(true);
  });

  it('setTheme 传入 dark 也归一为 light', () => {
    const store = useAppStore();
    store.setTheme('dark');
    expect(store.theme).toBe('light');
    expect(localStorage.getItem('jiuri_theme')).toBe('light');
    expect(document.body.classList.contains('theme-dark')).toBe(false);
  });

  it('存储不可写仍能启动浅色界面', () => {
    const write = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('quota'); });
    try {
      const store = useAppStore();
      expect(store.theme).toBe('light');
      expect(document.body.classList.contains('theme-light')).toBe(true);
    } finally { write.mockRestore(); }
  });
});
