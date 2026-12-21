import { computed, getCurrentScope, onScopeDispose, ref, type ComputedRef, type Ref } from 'vue';
import { ApiError, apiClient } from '@/services/api-client';
import { creationCanvasApi } from '@/services/creation-canvas-api';
import { CREATION_CANVAS_ACTIONS, parseCreationCanvasDocument, parseCreationCanvasFlow } from '@/types/creation-canvas';
import type { CreationCanvasDocument, CreationCanvasEdge, CreationCanvasNode } from '@/types/creation-canvas';
import type { CreationCanvasAction, CreationCanvasExecutionResponse, CreationCanvasFlow, CreationCanvasRequest } from '@/types/creation-canvas';

const STORAGE_KEY = 'jiuri_creation_canvas_drafts_v1';
/** 停手 3 秒自动防抖落盘；连续频繁编辑最长 30 秒强制封顶落盘一次。 */
const SAVE_IDLE_MS = 3000;
const SAVE_MAX_WAIT_MS = 30000;

type CanvasState = 'loading' | 'ready' | 'dirty' | 'saving' | 'conflict' | 'error';
type CachedDraft = { session_id: string; canvas_id: string; document: CreationCanvasDocument };

const REJECTED_WITHOUT_EXECUTION = new Set([
  'E_CANVAS_EXECUTION_ARGS', 'E_CANVAS_NOT_FOUND', 'E_CANVAS_REVISION_CONFLICT',
  'E_CANVAS_NODE_NOT_FOUND', 'E_CANVAS_NODE_REVISION_CONFLICT', 'E_CANVAS_NODE_ACTION',
  'E_CANVAS_ACTION_STALE', 'E_CREATION_STALE', 'E_CREATION_BLOCKED', 'E_SESSION_BUSY',
]);

function isRevisionConflict(cause: ApiError) {
  return ['E_CANVAS_REVISION_CONFLICT', 'E_CANVAS_NODE_REVISION_CONFLICT', 'E_CANVAS_NODE_NOT_FOUND'].includes(cause.code ?? '');
}

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function storage(): Storage | null {
  try { return typeof window === 'undefined' ? null : window.localStorage; } catch { return null; }
}

function readCached(sessionId: string, canvasId: string): CreationCanvasDocument | null {
  try {
    const raw = storage()?.getItem(STORAGE_KEY);
    if (!raw || raw.length > 20_000_000) return null;
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return null;
    const item = parsed.find((candidate): candidate is CachedDraft => {
      if (!candidate || typeof candidate !== 'object') return false;
      const draft = candidate as CachedDraft;
      return draft.session_id === sessionId && draft.canvas_id === canvasId
        && validateDraft(draft.document, sessionId, canvasId);
    });
    return item ? clone(item.document) : null;
  } catch { return null; }
}

function validateDraft(value: unknown, sessionId: string, canvasId: string): value is CreationCanvasDocument {
  return parseCreationCanvasDocument(value, sessionId, canvasId) !== null;
}

function writeCached(sessionId: string, canvasId: string, draft: CreationCanvasDocument | null): boolean {
  const target = storage();
  if (!target) return !draft;
  try {
    const raw = target.getItem(STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    const cache: CachedDraft[] = Array.isArray(parsed) ? parsed.filter((item: CachedDraft) =>
      item?.session_id !== sessionId || item?.canvas_id !== canvasId) : [];
    if (draft) {
      cache.push({ session_id: sessionId, canvas_id: canvasId, document: clone(draft) });
      while (cache.length > 100) cache.shift();
    }
    target.setItem(STORAGE_KEY, JSON.stringify(cache));
    return true;
  } catch { return false; }
}

export function useCreationCanvasDraft(sessionId: string, canvasId: string) {
  const document: Ref<CreationCanvasDocument | null> = ref(null);
  const flow: Ref<CreationCanvasFlow | null> = ref(null);
  const originalRequest = ref<CreationCanvasRequest | null>(null);
  const receipt = ref<CreationCanvasExecutionResponse | null>(null);
  const state = ref<CanvasState>('loading');
  const error = ref('');
  const executionError = ref('');
  const executionBusy = ref(false);
  const flowLoading = ref(false);
  const awaitingReceipt = computed(() => Boolean(originalRequest.value && receipt.value?.receipt_state !== 'done'));
  const isDirty: ComputedRef<boolean> = computed(() => state.value === 'dirty' || state.value === 'saving');
  const requestKey = `jiuri_creation_canvas_request_v1:${encodeURIComponent(sessionId)}:${encodeURIComponent(canvasId)}`;
  let mounted = true;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let maxWaitTimer: ReturnType<typeof setTimeout> | undefined;
  let inflight: Promise<boolean> | null = null;
  let editVersion = 0;
  let instanceToken = 0;
  let initialized = false;
  let flowRead = 0;

  function serializeDocument(value: CreationCanvasDocument): CreationCanvasDocument {
    return JSON.parse(JSON.stringify(value)) as CreationCanvasDocument;
  }

  const matches = (token: number) => mounted && token === instanceToken;
  const cacheDraft = () => document.value ? writeCached(sessionId, canvasId, document.value) : false;

  function readRequest(): CreationCanvasRequest | null {
    const raw = storage()?.getItem(requestKey);
    if (!raw) return null;
    const request = JSON.parse(raw) as CreationCanvasRequest;
    if (!request || !/^[A-Za-z0-9_-]{1,96}$/.test(request.client_request_id)
        || typeof request.node_id !== 'string' || !request.node_id
        || !Number.isSafeInteger(request.canvas_revision) || request.canvas_revision < 1
        || !Number.isSafeInteger(request.node_revision) || request.node_revision < 1
        || !Object.values(CREATION_CANVAS_ACTIONS).some(actions => actions.includes(request.action))) {
      throw new Error('本地请求记录无法读取，请回作品查看执行状态。');
    }
    return request;
  }

  function keepRequest(request: CreationCanvasRequest) {
    const target = storage();
    if (!target) throw new Error('无法保存原请求编号，请恢复本地存储后再继续。');
    target.setItem(requestKey, JSON.stringify(request));
    originalRequest.value = request;
    receipt.value = null;
  }

  async function refreshFlow(token = instanceToken) {
    const read = ++flowRead;
    flowLoading.value = true;
    try {
      const current = parseCreationCanvasFlow(await creationCanvasApi.flow(sessionId), sessionId);
      if (matches(token) && read === flowRead) flow.value = current;
    } catch {
      if (matches(token) && read === flowRead) flow.value = null;
    } finally {
      if (matches(token) && read === flowRead) flowLoading.value = false;
    }
  }

  async function load(initial: CreationCanvasDocument): Promise<boolean> {
    const token = ++instanceToken;
    state.value = 'loading';
    error.value = '';
    document.value = clone(initial);
    try {
      const [remote] = await Promise.all([creationCanvasApi.get(sessionId, canvasId), refreshFlow(token)]);
      if (!matches(token)) return false;
      if (remote) {
        const parsedRemote = parseCreationCanvasDocument(remote, sessionId, canvasId);
        if (!parsedRemote) throw new Error('服务器画布文档未通过结构校验');
        document.value = clone(parsedRemote);
        initialized = true;
        state.value = 'ready';
        const cached = readCached(sessionId, canvasId);
        if (cached && (cached.revision !== remote.revision
            || JSON.stringify(cached.nodes) !== JSON.stringify(remote.nodes)
            || JSON.stringify(cached.edges) !== JSON.stringify(remote.edges))) {
          document.value = cached;
          state.value = cached.revision === remote.revision ? 'dirty' : 'conflict';
          if (state.value === 'conflict') error.value = '本地草稿基于其他服务器修订；选择读取服务器版本后继续编辑。';
          if (state.value === 'dirty' && !apiClient.isMockEnabled()) scheduleSave();
        } else {
          writeCached(sessionId, canvasId, null);
        }
      } else {
        document.value = clone(initial);
        document.value.revision = 0;
        initialized = true;
        state.value = 'dirty';
        if (!apiClient.isMockEnabled()) scheduleSave();
      }
      return true;
    } catch (cause) {
      if (!matches(token)) return false;
      const cached = readCached(sessionId, canvasId);
      if (cached) {
        document.value = cached;
        state.value = 'conflict';
        initialized = false;
        error.value = '本地画布草稿已恢复，服务器连接失败；读取服务器版本后再保存。';
      } else {
        state.value = 'error';
        error.value = (cause as Error)?.message || '读取画布失败';
      }
      return false;
    } finally {
      if (matches(token)) {
        try {
          originalRequest.value = readRequest();
          if (originalRequest.value) await checkOriginalRequest(false);
        } catch (cause) {
          executionError.value = (cause as Error).message || '读取原请求编号失败。';
        }
      }
    }
  }

  function cancelSaveTimer() {
    if (timer !== undefined) clearTimeout(timer);
    if (maxWaitTimer !== undefined) clearTimeout(maxWaitTimer);
    timer = undefined;
    maxWaitTimer = undefined;
  }

  function dispose() {
    mounted = false;
    instanceToken += 1;
    cancelSaveTimer();
  }

  function scheduleSave() {
    if (timer !== undefined) {
      clearTimeout(timer);
      timer = undefined;
    }
    if (state.value === 'conflict' || state.value === 'error' || !document.value) return;
    state.value = 'dirty';
    const token = instanceToken;
    timer = setTimeout(() => {
      timer = undefined;
      if (matches(token)) void flush();
    }, SAVE_IDLE_MS);
    if (maxWaitTimer === undefined) {
      maxWaitTimer = setTimeout(() => {
        maxWaitTimer = undefined;
        if (matches(token) && state.value === 'dirty') void flush();
      }, SAVE_MAX_WAIT_MS);
    }
  }

  function replaceGraph(nodes: CreationCanvasNode[], edges: CreationCanvasEdge[]): boolean {
    const current = document.value;
    if (!current || !initialized || state.value === 'conflict' || state.value === 'error') return false;
    const candidate = serializeDocument({ ...current, nodes: clone(nodes), edges: clone(edges) });
    if (!validateDraft(candidate, sessionId, canvasId)) {
      error.value = '画布节点或连线未通过校验。';
      return false;
    }
    document.value = candidate;
    editVersion += 1;
    if (!cacheDraft()) error.value = '本地草稿存储空间不足，当前窗口的修改仍保留。';
    scheduleSave();
    return true;
  }

  async function flush(): Promise<boolean> {
    cancelSaveTimer();
    if (!mounted || !initialized || state.value === 'loading' || state.value === 'conflict' || !document.value) return false;
    if (inflight) return inflight.then(saved => saved && state.value === 'dirty' ? flush() : saved);
    if (state.value === 'error') return false;
    if (apiClient.isMockEnabled()) {
      state.value = 'ready';
      if (document.value) writeCached(sessionId, canvasId, null);
      return true;
    }
    if (state.value === 'ready') return true;
    const token = instanceToken;
    const version = editVersion;
    const draft = serializeDocument(document.value);
    const baseRevision = draft.revision;
    state.value = 'saving';
    const request = creationCanvasApi.save(draft, baseRevision).then(saved => {
      if (!matches(token)) return false;
      const parsedSaved = parseCreationCanvasDocument(saved, sessionId, canvasId);
      if (!parsedSaved || parsedSaved.revision !== baseRevision + 1) {
        throw new Error('画布保存结果与目标修订不一致');
      }
      if (editVersion === version) {
        document.value = clone(parsedSaved);
        state.value = 'ready';
        writeCached(sessionId, canvasId, null);
      } else {
        document.value = { ...document.value!, revision: saved.revision };
        state.value = 'dirty';
        cacheDraft();
      }
      error.value = '';
      return true;
    }).catch(cause => {
      if (!matches(token)) return false;
      const statusCode = cause instanceof ApiError ? cause.status : 0;
      if (statusCode === 409) {
        state.value = 'conflict';
        error.value = (cause as Error).message || '其他窗口已保存较新的画布修订；本地草稿已保留。';
      } else {
        state.value = 'error';
        error.value = (cause as Error).message || '保存画布失败';
      }
      cacheDraft();
      return false;
    });
    let completion: Promise<boolean>;
    completion = request.finally(() => {
      if (inflight === completion) inflight = null;
    }).then(saved => saved && state.value === 'dirty' ? flush() : saved);
    inflight = completion;
    return completion;
  }

  async function reload(): Promise<boolean> {
    if (executionBusy.value) return false;
    if (inflight) await inflight;
    if (!mounted || executionBusy.value) return false;
    cancelSaveTimer();
    const token = ++instanceToken;
    state.value = 'loading';
    error.value = '';
    try {
      const [remote] = await Promise.all([creationCanvasApi.get(sessionId, canvasId), refreshFlow(token)]);
      if (!matches(token)) return false;
      const parsedRemote = remote ? parseCreationCanvasDocument(remote, sessionId, canvasId) : null;
      if (remote && !parsedRemote) throw new Error('服务器画布文档未通过结构校验');
      document.value = parsedRemote ? clone(parsedRemote) : { ...clone(document.value!), revision: 0 };
      initialized = true;
      writeCached(sessionId, canvasId, null);
      state.value = remote ? 'ready' : 'dirty';
      editVersion += 1;
      if (state.value === 'dirty' && !apiClient.isMockEnabled()) scheduleSave();
      return true;
    } catch (cause) {
      if (!matches(token)) return false;
      state.value = 'conflict';
      error.value = (cause as Error)?.message || '读取服务器修订失败';
      return false;
    }
  }

  function actionForNode(nodeId: string): CreationCanvasAction | null {
    const node = document.value?.nodes.find(item => item.id === nodeId);
    const action = flow.value?.next_action;
    if (!node || !action?.enabled) return null;
    return CREATION_CANVAS_ACTIONS[node.type].includes(action.kind as CreationCanvasAction)
      ? action.kind as CreationCanvasAction : null;
  }

  const canExecute = computed(() => initialized && !apiClient.isMockEnabled() && !executionBusy.value
    && !awaitingReceipt.value && !flowLoading.value && ['ready', 'dirty', 'saving'].includes(state.value));

  function applyReceipt(request: CreationCanvasRequest, response: CreationCanvasExecutionResponse) {
    const responseFlow = parseCreationCanvasFlow(response?.flow, sessionId);
    const validResult = response?.receipt_state === 'pending' ? response.result === null
      : response?.receipt_state === 'done' && response.result?.action === request.action
        && typeof response.result.result?.ok === 'boolean' && typeof response.result.result.tool === 'string'
        && Boolean(response.result.result.result) && typeof response.result.result.result === 'object';
    if (response?.canvas_id !== canvasId || !responseFlow || !validResult || typeof response.run_id !== 'string'
        || response.canvas_revision !== request.canvas_revision || response.node_id !== request.node_id
        || response.node_revision !== request.node_revision || response.action !== request.action
        || response.client_request_id !== request.client_request_id) {
      throw new Error('回执与原请求不一致，请核查原请求。');
    }
    receipt.value = response;
    flowRead += 1;
    flowLoading.value = false;
    flow.value = responseFlow;
  }

  async function checkOriginalRequest(recover = true) {
    const request = originalRequest.value;
    if (!mounted || !request || executionBusy.value || apiClient.isMockEnabled()) return;
    const token = instanceToken;
    executionBusy.value = true;
    executionError.value = '';
    try {
      const read = recover ? creationCanvasApi.recoverExecution : creationCanvasApi.getExecution;
      const response = await read(sessionId, canvasId, request.client_request_id);
      if (matches(token)) applyReceipt(request, response);
    } catch (cause) {
      if (matches(token)) executionError.value = (cause as Error).message || '暂未读到原请求回执。';
    } finally {
      if (matches(token)) executionBusy.value = false;
    }
  }

  async function executeNode(nodeId: string, clientRequestId: string) {
    const action = actionForNode(nodeId);
    const sourceVersion = flow.value?.source_version;
    if (!mounted || !canExecute.value || !action || !sourceVersion || !/^[A-Za-z0-9_-]{1,96}$/.test(clientRequestId)) return;
    const version = editVersion;
    const token = instanceToken;
    executionBusy.value = true;
    executionError.value = '';
    let submitted = false;
    try {
      if (!await flush() || !matches(token) || state.value !== 'ready') return;
      if (editVersion !== version || flow.value?.source_version !== sourceVersion || actionForNode(nodeId) !== action) {
        executionError.value = '画布或创作流程已更新，请核对当前步骤后继续。';
        return;
      }
      const cached = readRequest();
      if (cached && cached.client_request_id !== receipt.value?.client_request_id) {
        originalRequest.value = cached;
        receipt.value = null;
        executionError.value = '请先核查原请求。';
        return;
      }
      const current = document.value;
      const node = current?.nodes.find(item => item.id === nodeId);
      if (!current || current.revision < 1 || !node) return;
      const request = { canvas_revision: current.revision, node_id: nodeId, node_revision: node.data.revision,
        action, client_request_id: clientRequestId };
      keepRequest(request);
      submitted = true;
      const response = await creationCanvasApi.execute(sessionId, canvasId, request, sourceVersion);
      if (matches(token)) applyReceipt(request, response);
    } catch (cause) {
      if (!matches(token)) return;
      executionError.value = (cause as Error).message || '暂未读到执行回执。';
      if (submitted && cause instanceof ApiError && REJECTED_WITHOUT_EXECUTION.has(cause.code ?? '')) {
        if (storage()?.getItem(requestKey) === JSON.stringify(originalRequest.value)) {
          storage()?.removeItem(requestKey);
        }
        originalRequest.value = null;
        if (isRevisionConflict(cause)) {
          state.value = 'conflict';
          error.value = cause.message;
        } else {
          await refreshFlow(token);
        }
      }
    } finally {
      if (matches(token)) executionBusy.value = false;
    }
  }

  if (getCurrentScope()) onScopeDispose(dispose);

  return { sessionId, canvasId, document, flow, state, error, isDirty, executionBusy, executionError,
    canExecute, flowLoading, originalRequest, receipt, awaitingReceipt,
    load, replaceGraph, flush, reload, actionForNode, executeNode, checkOriginalRequest, refreshFlow, dispose };
}
