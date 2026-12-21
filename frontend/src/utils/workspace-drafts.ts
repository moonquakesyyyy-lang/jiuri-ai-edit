export const WORKSPACE_DRAFTS_KEY = 'jiuri_workspace_drafts_v1';
export const WORKSPACE_DRAFTS_BACKUP_KEY = `${WORKSPACE_DRAFTS_KEY}_corrupt`;
const MAX_RECORDS = 128;
const MAX_STORAGE_LENGTH = 2_000_000;
const MAX_RECORD_LENGTH = 500_000;

export interface WorkspaceDraft<T = unknown> {
  version: 1;
  scope: string;
  document: string;
  documentId?: string;
  baseRevision: number;
  baseline: string;
  content: T;
  pendingRequest?: { id: string; payload: unknown } | null;
  updatedAt: string;
}

type DraftState = { version: 1; records: Record<string, WorkspaceDraft> };
const recordKey = (scope: string, document: string) => `${scope.length}:${scope}${document}`;

function parse(raw: string | null): DraftState {
  if (!raw) return { version: 1, records: Object.create(null) };
  if (raw.length > MAX_STORAGE_LENGTH) throw new Error('草稿存储已超出容量，已保留当前输入。');
  const value = JSON.parse(raw) as Partial<DraftState> | null;
  if (!value || value.version !== 1 || !value.records || typeof value.records !== 'object' || Array.isArray(value.records)) {
    throw new Error('草稿存储格式无法读取，已保留当前输入。');
  }
  if (Object.keys(value.records).length > MAX_RECORDS) throw new Error('草稿记录超过容量上限。');
  for (const [key, entry] of Object.entries(value.records)) {
    if (!entry || entry.version !== 1 || typeof entry.scope !== 'string' || !entry.scope
      || typeof entry.document !== 'string' || !entry.document || key !== recordKey(entry.scope, entry.document)
      || !Number.isSafeInteger(entry.baseRevision) || entry.baseRevision < 0 || typeof entry.baseline !== 'string'
      || !entry.content || typeof entry.content !== 'object' || Array.isArray(entry.content)
      || (entry.documentId !== undefined && typeof entry.documentId !== 'string')
      || (entry.pendingRequest != null && (typeof entry.pendingRequest.id !== 'string' || !entry.pendingRequest.id
        || !entry.pendingRequest.payload || typeof entry.pendingRequest.payload !== 'object'))
      || JSON.stringify(entry).length > MAX_RECORD_LENGTH) throw new Error('草稿存储记录格式异常。');
  }
  return value as DraftState;
}

function backupCorrupt(target: Storage, raw: string): void {
  const backup = target.getItem(WORKSPACE_DRAFTS_BACKUP_KEY);
  if (backup !== null && backup !== raw) throw new Error('已有另一份损坏草稿备份，请先导出备份。');
  if (backup === null) target.setItem(WORKSPACE_DRAFTS_BACKUP_KEY, raw);
  if (target.getItem(WORKSPACE_DRAFTS_BACKUP_KEY) !== raw) throw new Error('草稿备份回读失败。');
}

export function recoverWorkspaceDraftStorage(storage?: Storage): string {
  try {
    const target = storage ?? window.localStorage;
    const raw = target.getItem(WORKSPACE_DRAFTS_KEY);
    try { parse(raw); return ''; } catch { /* 由用户操作恢复损坏记录 */ }
    if (raw === null) return '';
    backupCorrupt(target, raw);
    target.removeItem(WORKSPACE_DRAFTS_KEY);
    if (target.getItem(WORKSPACE_DRAFTS_KEY) !== null) throw new Error('损坏记录仍未移除。');
    return '';
  } catch (error) {
    return `本地存储恢复失败，当前输入已保留：${error instanceof Error ? error.message : '存储不可用'}`;
  }
}

export function readWorkspaceDraft<T>(scope: string, document: string, storage?: Storage): {
  draft: WorkspaceDraft<T> | null; notice: string;
} {
  let raw: string | null = null;
  try {
    const target = storage ?? (typeof window === 'undefined' ? null : window.localStorage);
    if (!target) return { draft: null, notice: '本地存储不可用，当前输入仅保留在窗口。' };
    raw = target.getItem(WORKSPACE_DRAFTS_KEY);
    const parsed = parse(raw);
    const draft = parsed.records[recordKey(scope, document)];
    if (!draft || draft.scope !== scope || draft.document !== document || draft.version !== 1
      || !Number.isSafeInteger(draft.baseRevision) || draft.baseRevision < 0
      || typeof draft.baseline !== 'string') return { draft: null, notice: '' };
    return { draft: draft as WorkspaceDraft<T>, notice: '' };
  } catch (error) {
    if (typeof raw === 'string') {
      try { backupCorrupt(storage ?? window.localStorage, raw); } catch { /* 保留原记录并停止覆盖 */ }
    }
    return { draft: null, notice: error instanceof Error && /quota|capacity|storage|allocation|limit|超出容量|超过容量|容量上限/i.test(error.message)
      ? '草稿存储容量或配额不可用，当前输入仍保留在窗口。' : '草稿存储格式无法读取，已保留当前输入。' };
  }
}

export function writeWorkspaceDraft<T>(draft: Omit<WorkspaceDraft<T>, 'version' | 'updatedAt'>, storage?: Storage): string {
  try {
    const target = storage ?? (typeof window === 'undefined' ? null : window.localStorage);
    if (!target) return '本地存储不可用，当前输入仅保留在窗口。';
    const state = parse(target.getItem(WORKSPACE_DRAFTS_KEY));
    const key = recordKey(draft.scope, draft.document);
    const value: WorkspaceDraft<T> = { ...draft, version: 1, updatedAt: new Date().toISOString() };
    if (JSON.stringify(value).length > MAX_RECORD_LENGTH) return '草稿超过本地保存容量，当前输入仍保留在窗口。';
    if (!(key in state.records) && Object.keys(state.records).length >= MAX_RECORDS) return '草稿记录已达本地保存上限，当前输入仍保留在窗口。';
    state.records[key] = value;
    const serialized = JSON.stringify(state);
    if (serialized.length > MAX_STORAGE_LENGTH) return '草稿存储已达容量上限，当前输入仍保留在窗口。';
    parse(serialized);
    target.setItem(WORKSPACE_DRAFTS_KEY, serialized);
    if (target.getItem(WORKSPACE_DRAFTS_KEY) !== serialized) return '草稿保存回读不一致，当前输入仍保留在窗口。';
    return '';
  } catch (error) {
    return error instanceof Error ? `草稿保存失败，当前输入仍保留在窗口：${error.message}` : '草稿保存失败，当前输入仍保留在窗口。';
  }
}

export function clearWorkspaceDraft(scope: string, document: string, storage?: Storage): string {
  try {
    const target = storage ?? (typeof window === 'undefined' ? null : window.localStorage);
    if (!target) return '';
    const state = parse(target.getItem(WORKSPACE_DRAFTS_KEY));
    delete state.records[recordKey(scope, document)];
    const serialized = JSON.stringify(state);
    target.setItem(WORKSPACE_DRAFTS_KEY, serialized);
    if (target.getItem(WORKSPACE_DRAFTS_KEY) !== serialized) return '草稿清理回读不一致，当前输入仍保留在窗口。';
    return '';
  } catch (error) {
    return error instanceof Error ? `草稿已保存，但本地记录清理失败：${error.message}` : '草稿已保存，但本地记录清理失败。';
  }
}
