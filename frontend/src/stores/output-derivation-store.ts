import { defineStore } from 'pinia';
import { outputDerivationApi, type OutputDerivationResult } from '../services/output-derivation-api';

export const OUTPUT_DERIVATIONS_STORAGE_KEY = 'jiuri_output_derivations_v1';
const MAX_PENDING = 32;
const MAX_BODY_LENGTH = 160 * 1024;
const MAX_STORAGE_LENGTH = 5_500_000;

export interface PendingOutputDerivation {
  body: string;
  result?: OutputDerivationResult;
  inFlight?: Promise<OutputDerivationResult>;
}

export const useOutputDerivationStore = defineStore('outputDerivation', () => {
  const pending = new Map<string, PendingOutputDerivation>();

  function persist() {
    try {
      const records = [...pending.entries()].slice(-MAX_PENDING).map(([key, value]) => ({
        key,
        body: value.body,
        ...(value.result ? { result: value.result } : {}),
      }));
      const serialized = JSON.stringify({ version: 1, records });
      if (serialized.length > MAX_STORAGE_LENGTH) return false;
      localStorage.setItem(OUTPUT_DERIVATIONS_STORAGE_KEY, serialized);
      return true;
    } catch {
      return false;
    }
  }

  function restore() {
    try {
      const raw = localStorage.getItem(OUTPUT_DERIVATIONS_STORAGE_KEY);
      if (!raw || raw.length > MAX_STORAGE_LENGTH) return;
      const value: unknown = JSON.parse(raw);
      if (!value || typeof value !== 'object' || Array.isArray(value)) return;
      const envelope = value as Record<string, unknown>;
      if (envelope.version !== 1 || !Array.isArray(envelope.records)) return;
      for (const item of envelope.records.slice(-MAX_PENDING)) {
        if (!item || typeof item !== 'object' || Array.isArray(item)) continue;
        const record = item as Record<string, unknown>;
        if (typeof record.key !== 'string' || typeof record.body !== 'string'
          || record.body.length > MAX_BODY_LENGTH || pending.has(record.key)) continue;
        const key: unknown = JSON.parse(record.key);
        const body: unknown = JSON.parse(record.body);
        if (!Array.isArray(key) || key.length !== 3 || typeof key[0] !== 'string' || !key[0]
          || typeof key[1] !== 'string' || !key[1] || typeof key[2] !== 'number'
          || !Number.isSafeInteger(key[2]) || key[2] < 0
          || !body || typeof body !== 'object' || Array.isArray(body)) continue;
        const request = body as Record<string, unknown>;
        if (request.parent_task_id !== key[1] || request.output_index !== key[2]
          || typeof request.source_version !== 'string' || !request.source_version
          || typeof request.client_request_id !== 'string' || !request.client_request_id) continue;
        pending.set(record.key, { body: record.body });
      }
    } catch {
      pending.clear();
      try { localStorage.removeItem(OUTPUT_DERIVATIONS_STORAGE_KEY); } catch { /* 浏览器存储可能不可写 */ }
    }
  }

  restore();

  function get(key: string) {
    return pending.get(key);
  }

  function remember(key: string, body: string) {
    const existing = pending.get(key);
    if (existing) return existing;
    const request = { body };
    pending.set(key, request);
    if (pending.size > MAX_PENDING) pending.delete(pending.keys().next().value!);
    persist();
    return request;
  }

  function forget(key: string, request: PendingOutputDerivation) {
    if (pending.get(key) === request) {
      pending.delete(key);
      persist();
    }
  }

  async function submit(sessionId: string, request: PendingOutputDerivation) {
    if (request.result) return request.result;
    if (!request.inFlight) {
      request.inFlight = outputDerivationApi.plan(sessionId, JSON.parse(request.body))
        .then(result => {
          request.result = result;
          persist();
          return result;
        }).finally(() => { request.inFlight = undefined; });
    }
    return request.inFlight;
  }

  return { get, remember, forget, submit };
});
