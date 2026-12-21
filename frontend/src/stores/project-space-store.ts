import { defineStore } from 'pinia';
import { ref } from 'vue';
import { projectSpaceApi, type ProjectSpaceDetailRecord } from '@/services/project-space-api';
import type { ProjectSpaceRecord } from '@/services/agent-session-api';

export interface CopyDraft {
  sourceSessionId: string;
  baseRevision: number;
  sourceVersion: string;
  clientRequestId: string;
  title: string;
}

function isBusy(value: boolean | number | undefined) {
  return Boolean(value);
}

function newRequestId() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (char) => {
    const random = Math.floor(Math.random() * 16);
    return (char === 'x' ? random : (random & 3) | 8).toString(16);
  });
}

export const useProjectSpaceStore = defineStore('projectSpace', () => {
  const projects = ref<ProjectSpaceRecord[]>([]);
  const archived = ref<ProjectSpaceRecord[]>([]);
  const selected = ref<ProjectSpaceRecord | null>(null);
  const query = ref('');
  const loading = ref(false);
  const listLoading = ref(false);
  const copying = ref(false);
  const copyNotice = ref('');
  const error = ref('');
  let listGeneration = 0;
  let detailGeneration = 0;
  let copyDraft: CopyDraft | null = null;
  let copyPending: {
    draft: CopyDraft;
    promise: Promise<ProjectSpaceRecord>;
  } | null = null;
  let copyGeneration = 0;

  async function load() {
    const token = ++listGeneration; listLoading.value = true; error.value = '';
    try {
      const [active, history] = await Promise.all([projectSpaceApi.list(query.value), projectSpaceApi.list('', true)]);
      if (token !== listGeneration) return;
      projects.value = active.projects; archived.value = history.projects;
    } catch (cause) { if (token === listGeneration) error.value = (cause as Error).message; }
    finally { if (token === listGeneration) listLoading.value = false; }
  }
  async function open(sessionId: string) {
    const token = ++detailGeneration; loading.value = true; error.value = '';
    try {
      const item = await projectSpaceApi.detail(sessionId);
      if (token === detailGeneration) selected.value = item;
    } catch (cause) { if (token === detailGeneration) error.value = (cause as Error).message; }
    finally { if (token === detailGeneration) loading.value = false; }
  }
  async function rename(sessionId: string, title: string, revision: number) {
    const result = await projectSpaceApi.rename(sessionId, title, revision);
    selected.value = result; await load(); return result;
  }
  async function copy(source: ProjectSpaceRecord | ProjectSpaceDetailRecord) {
    if (copying.value && copyPending) return copyPending.promise;
    if (source.archived) throw new Error('请先恢复已归档作品，再复制。');
    if (isBusy(source.busy)) throw new Error('作品正在执行，请在任务结束后复制。');
    if (!Object.prototype.hasOwnProperty.call(source, 'source_version')) {
      const detail = await projectSpaceApi.detail(source.session_id);
      return copy(detail);
    }
    const sourceVersion = 'source_version' in source && typeof source.source_version === 'string'
      ? source.source_version : '';
    if (!sourceVersion) throw new Error('作品版本尚未就绪，请刷新后重试。');
    const sameSource = Boolean(copyDraft && copyDraft.sourceSessionId === source.session_id
      && copyDraft.baseRevision === source.index_revision
      && copyDraft.sourceVersion === sourceVersion);
    if (copyDraft && (copyDraft.sourceSessionId !== source.session_id
      || copyDraft.baseRevision !== source.index_revision
      || copyDraft.sourceVersion !== sourceVersion)) copyDraft = null;
    if (!copyDraft) {
      copyDraft = {
        sourceSessionId: source.session_id,
        baseRevision: source.index_revision,
        sourceVersion,
        clientRequestId: newRequestId(),
        title: `${source.title} 副本`,
      };
      copyPending = null;
    }

    const draft = copyDraft;
    const replay = sameSource && copyPending?.draft === draft;
    copyNotice.value = ''; error.value = '';
    if (!replay) copying.value = true;
    if (!replay) {
      copyPending = {
        draft,
        promise: projectSpaceApi.copy(draft.sourceSessionId, {
          baseRevision: draft.baseRevision,
          sourceVersion: draft.sourceVersion,
          clientRequestId: draft.clientRequestId,
          title: draft.title,
        }),
      };
    }
    if (!copyPending) throw new Error('复制请求未创建。');
    const pending = copyPending;
    const generation = ++copyGeneration;
    detailGeneration += 1; loading.value = false;
    try {
      const result = await pending.promise;
      if (copyPending !== pending) return result;
      copyPending = null;
      copyDraft = null;
      selected.value = result;
      copyNotice.value = '已复制。可以继续创作。';
      await load();
      return result;
    } catch (cause) {
      if (copyPending === pending) copyPending = null;
      error.value = (cause as Error).message;
      throw cause;
    } finally {
      if (copyGeneration === generation) copying.value = false;
    }
  }
  async function setArchived(sessionId: string, value: boolean, revision: number) {
    const result = await projectSpaceApi.archive(sessionId, value, revision);
    selected.value = result; await load(); return result;
  }
  async function move(source: ProjectSpaceRecord, workspace: string) {
    const result = await projectSpaceApi.move(source.session_id, workspace, source.index_revision, newRequestId());
    selected.value = result; await load(); return result;
  }
  async function remove(source: ProjectSpaceRecord, clientRequestId = newRequestId()) {
    const result = await projectSpaceApi.remove(source.session_id, source.index_revision, clientRequestId);
    selected.value = null; await load(); return result;
  }
  function resetSelection() {
    detailGeneration += 1; loading.value = false; selected.value = null; copyNotice.value = '';
    copyDraft = null; copyPending = null;
  }
  return { projects, archived, selected, query, loading, listLoading, copying, copyNotice, error,
    load, open, rename, copy, setArchived, move, remove, resetSelection };
});
