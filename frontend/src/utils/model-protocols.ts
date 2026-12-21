import type { HubProtocol, ModelUse } from '@/types/api';

export const MODEL_CATEGORIES: { id: string; label: string; uses: ModelUse[] }[] = [
  { id: 'chat', label: '对话模型协议', uses: ['chat'] },
  { id: 'video', label: '视频生成（文生视频 / 图生视频）', uses: ['video_t2v', 'video_i2v', 'video_r2v'] },
  { id: 'vision', label: '看图理解（分析图片 / 参考片）', uses: ['vision'] },
  { id: 'tts', label: 'TTS 模型协议', uses: ['tts'] },
  { id: 'image', label: '生图模型协议', uses: ['image'] },
];

export function categoryFor(kinds: ModelUse[], protocol?: HubProtocol): string {
  const uses = kinds.length ? kinds : protocol?.uses || [];
  return MODEL_CATEGORIES.find((category) => category.uses.some((use) => uses.includes(use)))?.id || 'chat';
}

export function protocolsForCategory(protocols: HubProtocol[], categoryId: string): HubProtocol[] {
  const category = MODEL_CATEGORIES.find((item) => item.id === categoryId);
  return protocols.filter((protocol) => category?.uses.some((use) => protocol.uses.includes(use)));
}

export function interfaceLabel(protocol: HubProtocol, categoryId: string): string {
  const labels: Record<string, string> = {
    openai: categoryId === 'image' ? '同步图片 · /images/generations（OpenAI 兼容）'
      : categoryId === 'tts' ? '同步语音 · /audio/speech（OpenAI 兼容）'
        : '聊天补全 · /chat/completions（OpenAI 兼容）',
    crun: '异步任务 · CreateTask / TaskInfo（Crun 格式）',
    minimax: categoryId === 'tts' ? '语音合成 · /t2a_v2（MiniMax 格式）'
      : '生成 / 查询 / 下载（MiniMax 格式）',
    minimax_v2: '视频生成 · /v2/video_generation（MiniMax V2 格式）',
    dashscope: '异步任务 · services / tasks（DashScope 格式）',
    siliconflow: '提交 / 查询 · /video/submit /video/status（SiliconFlow 格式）',
    ali_nls: '语音合成 · NLS（Token + AppKey）',
    tc3: '语音合成 · TC3 签名',
    sapi: '本机语音 · Windows SAPI',
  };
  return labels[protocol.id] || protocol.label;
}

export function modelListLabel(protocol: HubProtocol): string {
  return `GET /models${protocol.id === 'siliconflow' ? '?type=video' : ''} · ${protocol.list_header === 'x-api-key' || protocol.id === 'crun' ? 'x-api-key' : 'Bearer'}`;
}

export function taskEndpointBase(address: string): string | null {
  try {
    const url = new URL(address);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return null;
    const suffix = /\/api\/v1\/client\/job\/(CreateTask|TaskInfo)\/?$/i;
    if (!suffix.test(url.pathname)) return null;
    return url.origin + url.pathname.replace(suffix, '').replace(/\/$/, '');
  } catch {
    return null;
  }
}
