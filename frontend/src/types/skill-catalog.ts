export interface SkillVersion {
  revision: number;
  title: string;
  content_sha: string;
  created_at: string;
}

export interface SkillContent extends SkillVersion {
  skill_id: string;
  content: string;
}

export interface SkillEntry {
  skill_id: string;
  kind: 'builtin' | 'text';
  enabled: boolean;
  state_revision: number;
  active_revision: number;
  latest_revision: number;
  versions: SkillVersion[];
  active: SkillContent;
}

export interface SkillCatalogResponse {
  catalog: { catalog_version: number; registry_digest: string };
  skills: SkillEntry[];
}

export interface SkillRunBinding {
  run_id: string;
  created_at: string;
  catalog_version: number;
  registry_digest: string;
  skills: Pick<SkillContent, 'skill_id' | 'revision' | 'title' | 'content_sha'>[];
}
