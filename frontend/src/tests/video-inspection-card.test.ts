import { afterEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import VideoInspectionCard from '../components/agent/VideoInspectionCard.vue';
import { apiClient } from '../services/api-client';

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
function result() {
  return { asset: { asset_id: 'A1', name: '图书.mp4', duration: 8, width: 320, height: 240 },
    shots: [{ start: 0, end: 4 }, { start: 4, end: 8 }], frames: [
      { asset_id: 'A1', seconds: 2, preview_url: '/api/v1/assets/A1/frames/aaaaaaaaaaaaaaaaaaaaaaaa?exp=1&sig=test' },
      { asset_id: 'A1', seconds: 4, preview_url: 'https://external.example/frame.jpg' },
    ], frame_errors: [{ seconds: 5, code: 'E_VIDEO_FRAME' }] };
}
describe('视频检查结果', () => {
  it('按需加载受信任关键帧，时码定位原片，保留部分失败提示', async () => {
    vi.spyOn(apiClient, 'getBootstrap').mockReturnValue({ apiBaseUrl: 'http://127.0.0.1:8760' } as never);
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new Blob(['image']), { headers: { 'content-type': 'image/jpeg' } })));
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:inspection');
    const revoke = vi.spyOn(URL, 'revokeObjectURL');
    const wrapper = mount(VideoInspectionCard, { props: { result: result(), assetIds: ['A1'] } });
    expect(wrapper.findAll('img')).toHaveLength(0);
    await wrapper.get('[data-testid="video-inspection-shot-1"]').trigger('click');
    expect(wrapper.emitted('preview-position')).toEqual([['A1', 4]]);
    await wrapper.get('[data-testid="video-inspection-frames"]').trigger('click');
    await flushPromises();
    expect(wrapper.findAll('img')).toHaveLength(1);
    expect(wrapper.text()).toContain('1 张关键帧未能读取');
    await wrapper.get('img').trigger('error');
    expect(wrapper.text()).toContain('关键帧已失效');
    wrapper.unmount();
    expect(revoke).toHaveBeenCalledWith('blob:inspection');
  });
  it('其他会话素材不展示结果或图片', () => {
    const wrapper = mount(VideoInspectionCard, { props: { result: result(), assetIds: ['A2'] } });
    expect(wrapper.find('[data-testid="video-inspection-card"]').exists()).toBe(false);
    expect(wrapper.find('img').exists()).toBe(false);
    wrapper.unmount();
  });
});
