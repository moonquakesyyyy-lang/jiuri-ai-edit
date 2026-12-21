type WorkspaceFailure = Error & { code?: string; status?: number; detail?: string };

function normalizeFailure(cause: unknown): WorkspaceFailure {
  const value = cause && typeof cause === 'object' ? cause as Record<string, unknown> : {};
  const failure: WorkspaceFailure = new Error(typeof value.message === 'string' && value.message
    ? value.message : typeof cause === 'string' && cause ? cause : '操作未完成，请重试。');
  if (typeof value.code === 'string') failure.code = value.code;
  if (typeof value.status === 'number' && Number.isFinite(value.status)) failure.status = value.status;
  if (typeof value.detail === 'string') failure.detail = value.detail;
  return failure;
}

const sourceMessages: Record<string, string> = {
  E_MEDIA_SOURCE_UNVERIFIED: '旧字幕缺少来源记录。请新建作品重新导入并核对字幕，或使用素材副本重新转写后导入。',
  E_MEDIA_SOURCE_BINDING: '字幕来源记录无效。请新建作品重新导入并核对字幕，或使用素材副本重新转写后导入。',
  E_MEDIA_SOURCE_CHANGED: '素材内容已变化。请新建作品重新导入并核对字幕，或使用素材副本重新转写后导入。',
  E_MEDIA_SOURCE_UNAVAILABLE: '来源媒体无法读取。请检查原文件是否可用；需要更换素材时，请新建作品重新导入并核对字幕。',
  E_MEDIA_SOURCE_TIMEOUT: '来源媒体核验超时。请稍后重试当前操作。',
  E_SUBTITLE_SOURCE_UNVERIFIED: '旧转写缺少有效来源记录。请使用素材副本重新转写后导入。',
  E_PRECUT_SOURCE_UNVERIFIED: '精剪候选缺少来源证据。请点击“检测停顿候选”重新检测，再预览剪辑映射并核对字幕。',
  E_PRECUT_SOURCE_CHANGED: '精剪素材已变化或来源证据失效。请重新检测停顿候选，核对字幕来源后重新预览剪辑映射。',
  E_PRECUT_INPUT_CHANGED: '精剪来源已失效。请重新检测停顿候选，核对字幕来源后重新预览剪辑映射。',
  E_PRECUT_SOURCE: '精剪媒体无法读取。请检查原文件；恢复文件后重新检测停顿候选，再预览剪辑映射。',
  E_SEMANTIC_STALE: '语义分析或来源版本已失效。请重新检测并核对字幕，重新准备语义分析和剪辑映射。',
};

const rejectedSubmissionCodes = new Set([
  'E_SUBTITLE_SUBMIT_REJECTED', 'E_SUBTITLE_EXISTING_SRT', 'E_SUBTITLE_ASSET_SCOPE',
  'E_SUBTITLE_ASSET_MISSING', 'E_SUBTITLE_PATH', 'E_SUBTITLE_MEDIA', 'E_SUBTITLE_NO_AUDIO',
  'E_SUBTITLE_MODEL_DOWNLOAD_CONFIRMATION', 'E_SUBTITLE_LANG', 'E_SUBTITLE_MODEL_SIZE',
  'E_SUBTITLE_CLIENT_REQUEST_ID', 'E_SUBTITLE_IDEMPOTENCY',
  'E_MEDIA_SOURCE_UNAVAILABLE', 'E_MEDIA_SOURCE_TIMEOUT', 'E_MEDIA_SOURCE_CHANGED',
]);

export function toolResult(response: any, fallback: string) {
  if (response?.ok === false) {
    const result = response.result ?? {};
    const error = response.error ?? {};
    const failure: WorkspaceFailure = new Error(error.message || result.message || fallback);
    failure.code = error.code ?? result.code;
    failure.status = error.status ?? result.status ?? response.status;
    failure.detail = error.detail ?? result.detail;
    throw failure;
  }
  return response?.result ?? {};
}

export function isSubmissionUncertain(cause: unknown): boolean {
  const failure = normalizeFailure(cause);
  if (['E_SUBTITLE_SUBMIT_UNKNOWN', 'E_SUBTITLE_SUBMITTING', 'NETWORK_ERROR'].includes(failure.code || '')) return true;
  if (failure.status === 0 || (typeof failure.status === 'number' && failure.status >= 500)) return true;
  if (rejectedSubmissionCodes.has(failure.code || '')) return false;
  return !(typeof failure.status === 'number' && failure.status >= 400 && failure.status < 500);
}

export function sourceRecoveryMessage(cause: unknown): string | undefined {
  const code = normalizeFailure(cause).code || '';
  return Object.prototype.hasOwnProperty.call(sourceMessages, code) ? sourceMessages[code] : undefined;
}

export function workspaceErrorMessage(cause: unknown, workspace?: 'precut'): string {
  const failure = normalizeFailure(cause);
  if (workspace === 'precut' && failure.code === 'E_MEDIA_SOURCE_TIMEOUT') {
    return '来源媒体核验超时，当前映射需重新核验。请稍后重新预览剪辑映射并核对字幕，已编辑文字保留。';
  }
  return sourceRecoveryMessage(failure) || failure.message;
}
