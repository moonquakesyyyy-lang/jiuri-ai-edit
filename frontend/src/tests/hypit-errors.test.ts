// @vitest-environment happy-dom
/**
 * P5-4：`E_HYPIT_*` → 小白能懂的中文文案映射。
 *
 * 判据：每个契约 §2.3 的失败码都有「结论 + 为什么 + 怎么办」，
 * 标题里不出现英文码/工程词，`E_HYPIT_BROWSER_ACL` 必须给出「装到 D:\JiuriAIEdit」这句。
 */
import { describe, expect, it } from 'vitest';
import {
  HYPIT_ERROR_CODES,
  HYPIT_ERROR_COPY,
  describeHypitError,
  hypitErrorLine,
  isHypitErrorCode,
  matchHypitErrorCode,
} from '../components/replicate/hypit-errors';

/** 工程词：标题里出现这些词说明文案还在说「管理员话术」 */
const JARGON = ['task_id', 'preflight', 'SVML', 'ref', 'manifest', 'ACL', 'E_HYPIT'];

describe('P5-4 Hypit 错误码中文文案', () => {
  it('契约 §2.3 的十个码一个不少，且每节都有结论/原因/办法', () => {
    expect(HYPIT_ERROR_CODES).toEqual([
      'E_HYPIT_RUNTIME_MISSING',
      'E_HYPIT_BROWSER_ACL',
      'E_HYPIT_DISABLED',
      'E_HYPIT_DRAFT_INVALID',
      'E_HYPIT_PREFLIGHT',
      'E_HYPIT_CONTEXT',
      'E_HYPIT_SUBMIT',
      'E_HYPIT_OBSERVE',
      'E_HYPIT_SYNC',
      'E_HYPIT_ARTIFACT',
    ]);
    for (const code of HYPIT_ERROR_CODES) {
      const copy = HYPIT_ERROR_COPY[code];
      expect(copy.code).toBe(code);
      expect(copy.title.length).toBeGreaterThan(4);
      expect(copy.detail.length).toBeGreaterThan(8);
      expect(copy.action.length).toBeGreaterThan(8);
      // 标题是给小白看的一句话，不能塞错误码和工程词
      for (const word of JARGON) {
        expect(copy.title).not.toContain(word);
      }
      // 「怎么办」必须是可执行动作
      expect(copy.action).toMatch(/重装|安装|设置|开关|点|切|看|改|发给|试/);
    }
  });

  it('E_HYPIT_BROWSER_ACL 必须写清「装到 D:\\JiuriAIEdit 这类新建目录」', () => {
    const copy = HYPIT_ERROR_COPY.E_HYPIT_BROWSER_ACL;
    expect(copy.action).toContain('D:\\JiuriAIEdit');
    expect(copy.action).toContain('新建目录');
    // 顺带解释现象：否则用户以为软件崩了
    expect(copy.detail).toContain('0x80000003');
    expect(copy.suggestQuickMode).toBe(true);
  });

  it('建议切快速模式的码：缺运行时 / ACL / 开关关 / 稿子不过 / 提交失败 / 渲染失败', () => {
    const yes = [
      'E_HYPIT_RUNTIME_MISSING',
      'E_HYPIT_BROWSER_ACL',
      'E_HYPIT_DISABLED',
      'E_HYPIT_DRAFT_INVALID',
      'E_HYPIT_SUBMIT',
      'E_HYPIT_OBSERVE',
    ] as const;
    for (const code of yes) expect(HYPIT_ERROR_COPY[code].suggestQuickMode).toBe(true);
    // 只是「账没记上」「导出失败」，片子或环境其实没问题，不引导用户降级
    expect(HYPIT_ERROR_COPY.E_HYPIT_PREFLIGHT.suggestQuickMode).toBe(false);
    expect(HYPIT_ERROR_COPY.E_HYPIT_SYNC.suggestQuickMode).toBe(false);
    expect(HYPIT_ERROR_COPY.E_HYPIT_ARTIFACT.suggestQuickMode).toBe(false);
  });

  it('能从任意错误文案里抠出码（后端常把码塞进 message/detail）', () => {
    expect(matchHypitErrorCode('E_HYPIT_RUNTIME_MISSING')).toBe('E_HYPIT_RUNTIME_MISSING');
    expect(matchHypitErrorCode('hypit_replicate 失败: E_HYPIT_SUBMIT (build submit 500)')).toBe('E_HYPIT_SUBMIT');
    expect(matchHypitErrorCode('（E_HYPIT_SYNC）sync-local failed')).toBe('E_HYPIT_SYNC');
    expect(matchHypitErrorCode('HTTP 500')).toBeNull();
    expect(matchHypitErrorCode('')).toBeNull();
    expect(matchHypitErrorCode(null)).toBeNull();
  });

  it('describeHypitError：已知码给中文，未知码给 null（调用方自己兜底）', () => {
    expect(describeHypitError('E_HYPIT_DISABLED')?.title).toContain('执行开关');
    expect(describeHypitError('task 422: E_HYPIT_DRAFT_INVALID')?.title).toContain('稿子');
    expect(describeHypitError('E_NOT_A_HYPIT_CODE')).toBeNull();
    expect(describeHypitError(undefined)).toBeNull();
  });

  it('isHypitErrorCode 只认十个交付码', () => {
    expect(isHypitErrorCode('E_HYPIT_ARTIFACT')).toBe(true);
    expect(isHypitErrorCode('E_HYPIT_UNKNOWN')).toBe(false);
    expect(isHypitErrorCode(null)).toBe(false);
  });

  it('hypitErrorLine 一行式提示＝结论＋怎么办', () => {
    const line = hypitErrorLine('E_HYPIT_ARTIFACT');
    expect(line).toContain('导出');
    expect(line).toContain('输出目录');
    expect(hypitErrorLine('啥也不是')).toBe('');
  });
});
