import { apiClient } from './api-client';
import type { SkillCatalogResponse, SkillContent, SkillEntry, SkillRunBinding } from '../types/skill-catalog';

export const skillCatalogApi = {
  list: () => apiClient.requestLegacy<SkillCatalogResponse>('/agent/skills'),
  listRuns: (sessionId: string) => apiClient.requestLegacy<{ runs: SkillRunBinding[] }>(
    `/agent/sessions/${encodeURIComponent(sessionId)}/skills/runs`),
  read: (id: string, revision: number) => apiClient.requestLegacy<SkillContent>(
    `/agent/skills/${encodeURIComponent(id)}/versions/${revision}`),
  save: (id: string | null, title: string, content: string, baseRevision: number) =>
    apiClient.requestLegacy<SkillEntry>(id ? `/agent/skills/${encodeURIComponent(id)}/versions` : '/agent/skills', {
      method: 'POST', body: JSON.stringify({ title, content, base_revision: baseRevision }),
    }),
  state: (entry: SkillEntry, patch: { enabled?: boolean; active_revision?: number }) =>
    apiClient.requestLegacy<SkillEntry>(`/agent/skills/${encodeURIComponent(entry.skill_id)}/state`, {
      method: 'PUT', body: JSON.stringify({ ...patch, expected_state_revision: entry.state_revision }),
    }),
};
