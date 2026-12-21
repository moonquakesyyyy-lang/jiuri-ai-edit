import { describe, expect, it } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

const SRC_ROOT = path.resolve(__dirname, '..');

function walkSourceFiles(dir: string): string[] {
  const out: string[] = [];
  if (!fs.existsSync(dir)) return out;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === 'tests' || entry.name === '__tests__') continue;
      out.push(...walkSourceFiles(full));
    } else if (/\.(vue|ts)$/.test(entry.name)) {
      out.push(full);
    }
  }
  return out;
}

describe('前端架构与任务网关静态守卫', () => {
  it('业务视图与组件不得绕过 taskGateway 直接调用 createRecord / retryJob / cancelJob 或裸 fetch 生成接口', () => {
    const targets = [
      ...walkSourceFiles(path.join(SRC_ROOT, 'views')),
      ...walkSourceFiles(path.join(SRC_ROOT, 'components')),
    ];
    const violations: string[] = [];
    for (const file of targets) {
      const code = fs.readFileSync(file, 'utf-8');
      const rel = path.relative(SRC_ROOT, file).replace(/\\/g, '/');
      if (/generationStreamApi\.(createRecord|retryJob|cancelJob)\s*\(/.test(code)) {
        violations.push(`${rel}: 直接绕过 taskGateway 调用 generationStreamApi 提交/重试/取消`);
      }
      if (/fetch\s*\(\s*[`'"].*\/api\/v1\/generation-stream\/conversations\//.test(code)) {
        violations.push(`${rel}: 视图层禁止裸 fetch 对话生成提交接口`);
      }
    }
    expect(violations).toEqual([]);
  });

  it('前端源码严禁硬编码真实第三方 API 密钥或把明文密钥渲染到页面', () => {
    const targets = [
      ...walkSourceFiles(path.join(SRC_ROOT, 'views')),
      ...walkSourceFiles(path.join(SRC_ROOT, 'components')),
      ...walkSourceFiles(path.join(SRC_ROOT, 'services')),
    ];
    const leaks: string[] = [];
    for (const file of targets) {
      const code = fs.readFileSync(file, 'utf-8');
      const rel = path.relative(SRC_ROOT, file).replace(/\\/g, '/');
      if (/\bsk-[A-Za-z0-9]{24,}\b/.test(code)) {
        leaks.push(`${rel}: 疑似硬编码真实 sk- 密钥`);
      }
    }
    expect(leaks).toEqual([]);
  });
});
