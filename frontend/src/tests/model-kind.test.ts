import { describe, it, expect } from 'vitest';
import {
  looksLikeVideoGenerator,
  looksLikeVisionChatModel,
  hasVendorPrefix,
  matchesModelChannel,
} from '@/utils/model-kind';

/**
 * 这一组盯的是老大真实踩过的那个坑：
 * 把 seedance-2.5（出片模型）填进「视频大模型（视觉）」→ 404 model_not_found。
 * 界面的责任是在他点测试之前就点出来，而不是等他收到厂商的报错。
 */
describe('模型类型判断：看图 vs 出片', () => {
  it('出片模型名要被认出来（老大填过的那个）', () => {
    expect(looksLikeVideoGenerator('seedance-2.5')).toBe(true);
    expect(looksLikeVideoGenerator('bytedance/seedance2-5-t2v')).toBe(true);
    expect(looksLikeVideoGenerator('bytedance/seedance2-5-i2v')).toBe(true);
    expect(looksLikeVideoGenerator('kling-v2-t2v')).toBe(true);
    expect(looksLikeVideoGenerator('google/veo3-1-t2v')).toBe(true);
    expect(looksLikeVideoGenerator('wan2.7-t2v')).toBe(true);
    expect(looksLikeVideoGenerator('MiniMax-Hailuo-02')).toBe(true);
  });

  it('参考图生视频（r2v）也是出片模型', () => {
    expect(looksLikeVideoGenerator('bytedance/seedance2-5-r2v')).toBe(true);
  });

  it('厂商名要词边界命中，不能从别的单词里截', () => {
    // 裸 `vidu` 会把 individual 这类名字认成出片模型 —— 界面不该替厂商下这种判断
    expect(looksLikeVideoGenerator('individual-v1')).toBe(false);
    // 反过来：带厂商前缀时不能锚行首，MiniMax-Hailuo-02 前面还有一段
    expect(looksLikeVideoGenerator('MiniMax-Hailuo-02')).toBe(true);
  });

  it('视觉/对话模型不能被误判成出片模型', () => {
    for (const m of [
      'gpt-4o',
      'gpt-6-astra',
      'claude-sonnet-5',
      'gemini-3.8-flash',
      'qwen-vl-max',
      'glm-4v-plus',
      'doubao-seed-2.1-pro',
      'deepseek-v4-flash',
    ]) {
      expect(looksLikeVideoGenerator(m), m).toBe(false);
      expect(looksLikeVisionChatModel(m), m).toBe(true);
    }
  });

  it('老一代对话模型同样不能判成出片', () => {
    // `gpt-4` 短得容易撞词，`claude-3-opus` 是旧代但仍是对话模型
    expect(looksLikeVideoGenerator('gpt-4')).toBe(false);
    expect(looksLikeVideoGenerator('claude-3-opus')).toBe(false);
    // `-audio-preview` 是「能听音频的对话模型」，不是出片
    expect(looksLikeVideoGenerator('gpt-4o-audio-preview')).toBe(false);
  });

  it('两边都空/为 undefined 时都不提示', () => {
    for (const v of ['', '   ', undefined, null]) {
      expect(looksLikeVideoGenerator(v as string)).toBe(false);
      expect(looksLikeVisionChatModel(v as string)).toBe(false);
    }
  });

  it('同时撞到两类特征时两边的提示都不出（宁可漏报，不误报）', () => {
    // 这种名字说不清是哪个能力，界面不该替厂商下判断
    for (const mixed of ['seedance-vision-preview', 'gpt-4o-t2v']) {
      expect(looksLikeVideoGenerator(mixed), mixed).toBe(false);
      expect(looksLikeVisionChatModel(mixed), mixed).toBe(false);
    }
  });

  it('出片那格填了对话模型要反向提示', () => {
    expect(looksLikeVisionChatModel('gpt-4o')).toBe(true);
    expect(looksLikeVideoGenerator('gpt-4o')).toBe(false);
  });

  it('看图模型认得新旧两代写法', () => {
    expect(looksLikeVisionChatModel('gpt-4o')).toBe(true);
    expect(looksLikeVisionChatModel('claude-3.5-sonnet')).toBe(true);
    expect(looksLikeVisionChatModel('qwen-vl-max')).toBe(true);
    // 反过来：出片模型不能被说成「这是对话模型」
    expect(looksLikeVisionChatModel('seedance2-5-t2v')).toBe(false);
  });

  it('厂商前缀判据给聚合站用', () => {
    expect(hasVendorPrefix('bytedance/seedance2-5-t2v')).toBe(true);
    expect(hasVendorPrefix('seedance-2.5')).toBe(false);
    expect(hasVendorPrefix('')).toBe(false);
  });
});

/**
 * 聚合站 /models 拉回来的是全量清单，前端得按当前渠道挑出目标模型。
 * 这一组盯的是「挑错」——挑错比挑不到更糟：用户点一下就收到厂商 404。
 */
describe('按渠道筛选模型清单', () => {
  it('配音渠道认得 TTS 的各种写法', () => {
    expect(matchesModelChannel('qwen3-tts/speech-synthesis', 'tts')).toBe(true);
    expect(matchesModelChannel('tts-1', 'tts')).toBe(true);
    expect(matchesModelChannel('tts-1-hd', 'tts')).toBe(true);
    expect(matchesModelChannel('gpt-4o-mini-tts', 'tts')).toBe(true);
  });

  it('「能听音频」的对话模型不能被挑进配音渠道', () => {
    // 真缺陷：`audio` 原来是裸子串，gpt-4o-audio-preview 被排到配音清单第一位
    expect(matchesModelChannel('gpt-4o-audio-preview', 'tts')).toBe(false);
    // 窄排除不能把真配音模型一起误杀
    expect(matchesModelChannel('gpt-4o-mini-tts', 'tts')).toBe(true);
  });

  it('对话模型不进配音渠道', () => {
    for (const m of ['gpt-4o', 'gpt-4.1', 'claude-sonnet-4-5', 'gemini-3.8-flash', 'deepseek-v4-pro']) {
      expect(matchesModelChannel(m, 'tts'), m).toBe(false);
    }
  });

  it('出片渠道认得 t2v，不认对话模型', () => {
    expect(matchesModelChannel('seedance2-5-t2v', 'video')).toBe(true);
    expect(matchesModelChannel('gpt-4o', 'video')).toBe(false);
  });

  it('空值一律不匹配', () => {
    for (const v of ['', '   ', undefined, null]) {
      expect(matchesModelChannel(v as string, 'tts')).toBe(false);
      expect(matchesModelChannel(v as string, 'video')).toBe(false);
    }
  });

  it('对话 / 看图格不推荐配音、转写、向量、重排、出片模型（它们不走 /chat/completions）', () => {
    for (const m of [
      'gpt-4o-mini-tts',
      'qwen3-tts-flash',
      'tts-1',
      'gpt-4o-transcribe',
      'whisper-1',
      'qwen3-embedding-8b',
      'text-embedding-3-large',
      'qwen3-reranker-8b',
      'omni-moderation-latest',
      'seedance-vision-preview',
      'doubao-seedance-1-0-pro',
    ]) {
      expect(matchesModelChannel(m, 'llm'), `llm:${m}`).toBe(false);
      expect(matchesModelChannel(m, 'vision'), `vision:${m}`).toBe(false);
    }
  });

  it('收紧后真对话 / 看图模型照样推荐', () => {
    for (const m of ['gpt-4o', 'gpt-4.1', 'claude-sonnet-4-5', 'qwen-vl-max', 'gemini-3.8-flash']) {
      expect(matchesModelChannel(m, 'llm'), m).toBe(true);
    }
    for (const m of ['gpt-4o', 'qwen-vl-max', 'glm-4v-plus', 'doubao-seed-2.1-pro']) {
      expect(matchesModelChannel(m, 'vision'), m).toBe(true);
    }
  });

  it('2026 图像生成模型不进对话 / 看图格（它们走 images 接口）', () => {
    // 聚合站实测会把图片模型和对话模型混在同一份 /models 里；
    // qwen-image / doubao-seedream 带家族前缀，不排除就会被推荐进对话格。
    for (const m of [
      'gpt-image-2',
      'doubao-seedream-5-0',
      'qwen-image-3',
      'flux-2-pro',
      'imagen-4.0',
      'nano-banana-pro',
      'gemini-3-pro-image-preview',
      'wanx2.1-t2i-turbo',
      'sdxl',
    ]) {
      expect(matchesModelChannel(m, 'llm'), `llm:${m}`).toBe(false);
      expect(matchesModelChannel(m, 'vision'), `vision:${m}`).toBe(false);
    }
  });

  it('图像生成模型不被说成「对话模型」', () => {
    expect(looksLikeVisionChatModel('qwen-image-3')).toBe(false);
    expect(looksLikeVisionChatModel('doubao-seedream-5-0')).toBe(false);
    expect(looksLikeVisionChatModel('gpt-image-2')).toBe(false);
    // 真看图模型不受影响
    expect(looksLikeVisionChatModel('qwen-vl-max')).toBe(true);
    expect(looksLikeVisionChatModel('doubao-seed-2.1-pro')).toBe(true);
  });

  it('2026 出片模型认得新厂商名', () => {
    for (const m of ['ltx-video-0.9', 'cogvideox-5b', 'hunyuan-video', 'pika-2.0', 'luma-ray-2', 'wanx2.1-t2v-turbo']) {
      expect(matchesModelChannel(m, 'video'), `video:${m}`).toBe(true);
      expect(matchesModelChannel(m, 'llm'), `llm:${m}`).toBe(false);
    }
    // 混元对话模型不能因为 hunyuan 被当成出片
    expect(looksLikeVideoGenerator('hunyuan-lite')).toBe(false);
  });

  it('gpt-audio 系是对话模型，不进配音格；真配音模型不受影响', () => {
    for (const m of ['gpt-audio', 'gpt-audio-mini', 'gpt-4o-audio']) {
      expect(matchesModelChannel(m, 'tts'), m).toBe(false);
    }
    for (const m of ['gpt-4o-mini-tts', 'tts-1-hd', 'fish-audio-s1', 'cosyvoice-v2']) {
      expect(matchesModelChannel(m, 'tts'), m).toBe(true);
    }
  });
});
