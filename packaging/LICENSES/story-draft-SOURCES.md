# Story draft structure sources

核查日期：2026-11-11。
适配文件：`backend/jiuri/story_draft_schema.py`。

本模块参考以下项目的内容结构设计，以本项目已依赖的 Pydantic 编写类型、约束和校验。
本次适配未复制上游实现或提示词文本。

| 项目 | 固定提交 | 文件 | 许可 | 实际适配点 |
| --- | --- | --- | --- | --- |
| JerrIsTheBesta/AI-Short-Drama-Studio | `5520676d99d75bbb2dde5601df43b59ff58c1780` | `src/types/project.ts` | MIT，Copyright (c) 2026 AI Cut contributors | 章节、角色、场景、分镜及素材 ID 关联；画面词、视频词、连续性与时长分开表达 |
| JerrIsTheBesta/AI-Short-Drama-Studio | 同上 | `src/types/scriptLib.ts` | MIT | 章节顺序和正文结构 |
| JerrIsTheBesta/AI-Short-Drama-Studio | 同上 | `src/services/ai/storyboard.ts` | MIT | 结构化分镜结果与角色/场景引用的设计参考 |
| Hao0321/ai-short-drama | `a1a00d3949fedd74edb6830a79d189a2c76920db` | `scripts/production_pack.schema.json` | MIT，Copyright (c) 2026 Hao0321 and ai-short-drama contributors | 章节、固定实体 ID、人物/地点/镜头之间的结构关系 |
| Hao0321/ai-short-drama | 同上 | `scripts/studio_plan.schema.json` | MIT | 镜头时长、角色与参考素材关联的结构参考 |

固定来源：

- [Jerr project types](https://github.com/JerrIsTheBesta/AI-Short-Drama-Studio/blob/5520676d99d75bbb2dde5601df43b59ff58c1780/src/types/project.ts)
- [Jerr script library types](https://github.com/JerrIsTheBesta/AI-Short-Drama-Studio/blob/5520676d99d75bbb2dde5601df43b59ff58c1780/src/types/scriptLib.ts)
- [Jerr storyboard](https://github.com/JerrIsTheBesta/AI-Short-Drama-Studio/blob/5520676d99d75bbb2dde5601df43b59ff58c1780/src/services/ai/storyboard.ts)
- [Jerr LICENSE](https://github.com/JerrIsTheBesta/AI-Short-Drama-Studio/blob/5520676d99d75bbb2dde5601df43b59ff58c1780/LICENSE)
- [Hao production pack schema](https://github.com/Hao0321/ai-short-drama/blob/a1a00d3949fedd74edb6830a79d189a2c76920db/scripts/production_pack.schema.json)
- [Hao Studio Plan schema](https://github.com/Hao0321/ai-short-drama/blob/a1a00d3949fedd74edb6830a79d189a2c76920db/scripts/studio_plan.schema.json)
- [Hao LICENSE](https://github.com/Hao0321/ai-short-drama/blob/a1a00d3949fedd74edb6830a79d189a2c76920db/LICENSE)

若后续复制任一上游代码片段或提示词，应同步保留对应 MIT 版权声明及完整许可文本，并更新本表中的实际复用范围。
