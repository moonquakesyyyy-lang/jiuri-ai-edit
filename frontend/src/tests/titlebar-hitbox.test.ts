import { describe, expect, it, vi } from 'vitest';
import { mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import TitleBar from '../components/common/TitleBar.vue';
import source from '../components/common/TitleBar.vue?raw';

const bridge = vi.hoisted(() => ({
  getHost: vi.fn(() => 'electron'), minimize: vi.fn(),
  toggleMaximize: vi.fn(), close: vi.fn(), dragWindow: vi.fn(),
  isAvailable: vi.fn(() => true), onReadyChange: vi.fn(),
}));
vi.mock('../services/desktop-bridge', () => ({ desktopBridge: bridge }));

function css(selector: string) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = source.match(new RegExp(`${escaped}\\s*\\{([^}]*)\\}`));
  expect(match, `missing CSS rule ${selector}`).not.toBeNull();
  return match![1];
}

describe('TitleBar 实体点击区域', () => {
  it('窗口按钮为 Windows 尺寸（46px 宽、不收缩），命中区不小于 24px，按钮之间不重叠', () => {
    const button = css('.win-btn');
    expect(button).toMatch(/width:\s*46px/);
    expect(button).toMatch(/flex:\s*0\s+0\s+46px/);
    expect(button).toMatch(/min-width:\s*24px/);
    expect(button).toMatch(/min-height:\s*24px/);
    expect(css('.window-controls')).toMatch(/gap:\s*0/);
    expect(css('.win-close:hover')).toMatch(/background:/);
    for (const selector of ['.version-tag', '.about-close']) {
      expect(css(selector)).toMatch(/min-width:\s*24px/);
      expect(css(selector)).toMatch(/min-height:\s*24px/);
    }
    expect(source).toMatch(/\.titlebar\.electron-drag button[\s\S]*?-webkit-app-region:\s*no-drag/);
  });

  it('窗口按钮按 Windows 顺序排列（最小化 / 最大化 / 关闭）并调用对应桥接操作', async () => {
    setActivePinia(createPinia());
    const wrapper = mount(TitleBar);
    const buttons = wrapper.findAll('button.win-btn');
    expect(buttons.map(button => button.attributes('title'))).toEqual(['最小化', '最大化/还原', '关闭窗口']);
    expect(wrapper.find('.window-controls').classes()).toContain('no-drag');
    for (const button of buttons) {
      expect(button.find('svg').exists()).toBe(true);
      await button.trigger('click');
    }
    expect(bridge.close).toHaveBeenCalledOnce();
    expect(bridge.minimize).toHaveBeenCalledOnce();
    expect(bridge.toggleMaximize).toHaveBeenCalledOnce();
    wrapper.unmount();
  });
});
