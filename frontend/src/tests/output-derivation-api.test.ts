import { afterEach, expect, it, vi } from 'vitest';
import { ApiError, apiClient } from '../services/api-client';
import { outputDerivationApi } from '../services/output-derivation-api';

const selection = { parent_task_id: 'parent', output_index: 1 };
const summary = { ...selection, shots: 3, duration: 6, width: 320, height: 568, fps: 25, output_sha256: 'a'.repeat(64) };
const source_version = '{"digest":"digest","protected_outputs":{"1":{"media":{"device":5670842020527125151,"mtime_ns":1794919770495454100}}}}';
const body = { ...selection, source_version, base_plan_revision: 2, replace_existing_plan: true, client_request_id: 'fixed-id' };
const result = () => ({ ready: true, plan: { session_id: 's/1', revision: 3 }, summary, validation: { ok: true } });
afterEach(() => vi.restoreAllMocks());

it('准备接口使用120秒只读核验契约并保留完整来源版本', async () => {
  const request = vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({ source_version, summary });
  expect(await outputDerivationApi.prepare('s/1', selection)).toEqual({ source_version, summary });
  expect(request).toHaveBeenCalledTimes(1);
  expect(request).toHaveBeenCalledWith('/agent/sessions/s%2F1/output-derivation/prepare', {
    method: 'POST', body: JSON.stringify(selection), timeoutMs: 120_000,
  });
});

it('写入接口发送完整CAS和幂等参数', async () => {
  const request = vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue(result());
  expect(await outputDerivationApi.plan('s/1', body)).toEqual(result());
  expect(request).toHaveBeenCalledTimes(1);
  expect(request).toHaveBeenCalledWith('/agent/sessions/s%2F1/output-derivation/plan', {
    method: 'POST', body: JSON.stringify(body),
  });
});

it.each([
  { source_version: null, summary }, { source_version: [], summary }, { source_version: {}, summary },
  { source_version: '', summary }, { source_version: '   ', summary },
  { source_version: 'a'.repeat(128 * 1024 + 1), summary },
  { source_version: '中'.repeat(44 * 1024), summary },
  { source_version, summary: { ...summary, output_index: 0 } },
  { source_version, summary: { ...summary, parent_task_id: 'other' } },
  { source_version, summary: { ...summary, shots: 0 } },
  { source_version, summary: { ...summary, duration: Infinity } },
  { source_version, summary: { ...summary, output_sha256: '' } },
])('拒绝不完整或错配的准备结果 %#', async raw => {
  vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue(raw);
  await expect(outputDerivationApi.prepare('s/1', selection)).rejects.toMatchObject({ code: 'E_OUTPUT_DERIVATION_RESPONSE' });
});

it.each([
  { ready: false }, { plan: null }, { plan: { session_id: 'other', revision: 3 } },
  { plan: { session_id: 's/1', revision: 2 } }, { plan: { session_id: 's/1', revision: 4 } },
  { validation: { ok: false } }, { summary: { ...summary, output_index: 0 } },
])('拒绝未就绪或错配的保存回执 %#', async changes => {
  vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({ ...result(), ...changes });
  await expect(outputDerivationApi.plan('s/1', body)).rejects.toBeInstanceOf(ApiError);
});

it('保留服务端具体拒绝原因', async () => {
  const failure = new ApiError('来源内容已变化，请重新准备', 409, 'E_OUTPUT_DERIVATION_STALE');
  vi.spyOn(apiClient, 'requestLegacy').mockRejectedValue(failure);
  await expect(outputDerivationApi.plan('s/1', body)).rejects.toBe(failure);
});

it('来源版本按不透明字符串逐字传回，保留大整数及空白', async () => {
  const opaque = `  ${source_version}\n`;
  const request = vi.spyOn(apiClient, 'requestLegacy').mockResolvedValueOnce({ source_version: opaque, summary })
    .mockResolvedValueOnce(result());
  const prepared = await outputDerivationApi.prepare('s/1', selection);
  await outputDerivationApi.plan('s/1', { ...body, source_version: prepared.source_version });
  const transmitted = JSON.parse(request.mock.calls[1][1]!.body as string);
  expect(transmitted.source_version).toBe(opaque);
  expect(transmitted.source_version).toContain('5670842020527125151');
  expect(transmitted.source_version).toContain('1794919770495454100');
});

it('接受128KiB边界的不透明内容，提交前拒绝超限来源', async () => {
  const boundary = 'a'.repeat(128 * 1024);
  const request = vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({ source_version: boundary, summary });
  expect((await outputDerivationApi.prepare('s/1', selection)).source_version).toBe(boundary);
  request.mockClear();
  await expect(outputDerivationApi.plan('s/1', { ...body, source_version: boundary + 'a' })).rejects.toBeInstanceOf(ApiError);
  expect(request).not.toHaveBeenCalled();
});
