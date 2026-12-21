// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { effectScope } from 'vue';
import { ApiError, apiClient } from '../services/api-client';
import { creationCanvasApi } from '../services/creation-canvas-api';
import { useCreationCanvasDraft } from '../stores/creation-canvas-store';
import { freshCreationCanvasGraph } from '../types/creation-canvas';
import type { CreationCanvasDocument } from '../types/creation-canvas';

const SESSION_A = 'sess_canvas_store_A';
const SESSION_B = 'sess_canvas_store_B';
const CANVAS_ID = 'canvas-main-workflow';
const scopes: ReturnType<typeof effectScope>[] = [];

function createStore(sessionId: string) {
  const scope = effectScope();
  scopes.push(scope);
  return scope.run(() => useCreationCanvasDraft(sessionId, CANVAS_ID))!;
}

function makeDocument(sessionId = SESSION_A): CreationCanvasDocument {
  return freshCreationCanvasGraph(sessionId, CANVAS_ID, '图书作品');
}

function editDocument(document: CreationCanvasDocument, title: string): CreationCanvasDocument {
  const nodes = JSON.parse(JSON.stringify(document.nodes)) as CreationCanvasDocument['nodes'];
  const index = nodes.length - 1;
  nodes[index] = { ...nodes[index], data: { ...nodes[index].data, title } };
  return { ...document, nodes };
}

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  vi.spyOn(apiClient, 'isMockEnabled').mockReturnValue(false);
  vi.spyOn(creationCanvasApi, 'get').mockResolvedValue(null);
  vi.spyOn(creationCanvasApi, 'save').mockImplementation(async (document, revision) => ({
    ...JSON.parse(JSON.stringify(document)), revision: revision + 1,
  }));
});

afterEach(() => {
  scopes.splice(0).forEach(scope => scope.stop());
  vi.restoreAllMocks();
  vi.useRealTimers();
  localStorage.clear();
});

describe('creation canvas draft store', () => {
  it('creates an initial CAS revision and accepts only the server revision', async () => {
    const store = createStore(SESSION_A);
    expect(await store.load(makeDocument())).toBe(true);
    expect(store.state.value).toBe('dirty');
    expect(await store.flush()).toBe(true);
    expect(store.state.value).toBe('ready');
    expect(store.document.value?.revision).toBe(1);
    expect(creationCanvasApi.save).toHaveBeenCalledWith(expect.objectContaining({ session_id: SESSION_A }), 0);
  });

  it('keeps local pending drafts separate for sessions sharing a canvas id', async () => {
    const first = createStore(SESSION_A);
    const second = createStore(SESSION_B);
    await first.load(makeDocument(SESSION_A));
    await second.load(makeDocument(SESSION_B));
    first.replaceGraph(editDocument(first.document.value!, 'Session A').nodes, first.document.value!.edges);
    second.replaceGraph(editDocument(second.document.value!, 'Session B').nodes, second.document.value!.edges);
    const cache = JSON.parse(localStorage.getItem('jiuri_creation_canvas_drafts_v1') || '[]');
    expect(cache.map((item: { session_id: string }) => item.session_id)).toEqual([SESSION_A, SESSION_B]);
    expect(first.document.value?.nodes.at(-1)?.data.title).toBe('Session A');
    expect(second.document.value?.nodes.at(-1)?.data.title).toBe('Session B');
  });

  it('preserves local content after a 409 and requires an explicit reload', async () => {
    vi.mocked(creationCanvasApi.get).mockResolvedValueOnce(null).mockResolvedValueOnce({
      ...makeDocument(), revision: 2,
    });
    vi.mocked(creationCanvasApi.save).mockRejectedValueOnce(
      new ApiError('revision conflict', 409, 'E_CANVAS_REVISION_CONFLICT'));
    const store = createStore(SESSION_A);
    await store.load(makeDocument());
    const edited = editDocument(store.document.value!, 'Local draft');
    store.replaceGraph(edited.nodes, edited.edges);
    expect(await store.flush()).toBe(false);
    expect(store.state.value).toBe('conflict');
    expect(store.document.value?.nodes.at(-1)?.data.title).toBe('Local draft');
    expect(creationCanvasApi.save).toHaveBeenCalledTimes(1);
    expect(await store.flush()).toBe(false);
    expect(creationCanvasApi.save).toHaveBeenCalledTimes(1);
    expect(await store.reload()).toBe(true);
    expect(store.document.value?.revision).toBe(2);
    expect(store.document.value?.nodes.at(-1)?.data.title).not.toBe('Local draft');
  });

  it('serializes an edit made while the previous revision is saving', async () => {
    let completeFirst!: (saved: CreationCanvasDocument) => void;
    vi.mocked(creationCanvasApi.save).mockImplementationOnce(() => new Promise(resolve => {
      completeFirst = resolve;
    }));
    const store = createStore(SESSION_A);
    await store.load(makeDocument());
    const first = editDocument(store.document.value!, 'First edit');
    store.replaceGraph(first.nodes, first.edges);
    const saving = store.flush();
    const second = editDocument(store.document.value!, 'Second edit');
    store.replaceGraph(second.nodes, second.edges);
    completeFirst({ ...makeDocument(), nodes: first.nodes, revision: 1 });
    expect(await saving).toBe(true);
    expect(creationCanvasApi.save).toHaveBeenCalledTimes(2);
    expect(creationCanvasApi.save).toHaveBeenLastCalledWith(expect.objectContaining({
      revision: 1, nodes: expect.arrayContaining([expect.objectContaining({
        data: expect.objectContaining({ title: 'Second edit' }),
      })]),
    }), 1);
    expect(store.document.value?.revision).toBe(2);
    expect(store.state.value).toBe('ready');
  });

  it('ignores the response after the caller leaves the session', async () => {
    let resolveGet!: (result: CreationCanvasDocument | null) => void;
    vi.mocked(creationCanvasApi.get).mockImplementationOnce(() => new Promise(resolve => { resolveGet = resolve; }));
    const store = createStore(SESSION_A);
    const loaded = store.load(makeDocument());
    store.dispose();
    resolveGet(null);
    expect(await loaded).toBe(false);
    expect(store.document.value?.session_id).toBe(SESSION_A);
  });
});
