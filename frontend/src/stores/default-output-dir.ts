import type { Ref } from 'vue';
import { apiClient } from '../services/api-client';

/**
 * 默认输出目录唯一来源 = 设置页「输出目录」(GET /api/v1/settings 的 output_dir)。
 * 后端返回的是生效目录：用户填过就是用户的值，留空则是后端默认。
 *
 * 返回一个 loadDefaultOutputDir()：只在 outputDir 为空时从 settings 取值填入；
 * 用户在页面里手动改过（非空）就不覆盖。读取失败静默，保持空值交给表单校验提示。
 */
export function createDefaultOutputDirLoader(outputDir: Ref<string>) {
  let pending: Promise<void> | null = null;

  async function load(): Promise<void> {
    try {
      const settings = await apiClient.getSettings();
      const dir = typeof settings?.output_dir === 'string' ? settings.output_dir.trim() : '';
      // 请求期间用户可能已经手动填了，再判一次
      if (dir && !outputDir.value.trim()) {
        outputDir.value = dir;
      }
    } catch (err) {
      console.warn('[OutputDir] 读取设置中的默认输出目录失败:', err);
    } finally {
      pending = null;
    }
  }

  return function loadDefaultOutputDir(): Promise<void> {
    if (outputDir.value.trim()) return Promise.resolve();
    if (!pending) pending = load();
    return pending;
  };
}
