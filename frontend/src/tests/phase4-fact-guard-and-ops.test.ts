// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import ProductFactGuardPanel from '@/components/replicate/ProductFactGuardPanel.vue';
import LocalOpsView from '@/views/LocalOpsView.vue';
import { replicateFactApi } from '@/services/replicate-fact-api';
import { localOpsApi } from '@/services/local-ops-api';
import { useAppStore } from '@/stores/app-state';
import { useGenerationComposerStore } from '@/stores/generation-composer-store';

describe('Phase 4 爆款复刻事实闸与运维成本/失败分类看板', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it('商品事实卡提取、脚本标红校验与 VideoFormatter 一键带入快速生成', async () => {
    vi.spyOn(replicateFactApi, 'listFormatters').mockResolvedValue({
      formatters: [
        { id: 'seedance', name: '豆包 Seedance', hint: '' },
        { id: 'kling', name: '可灵 Kling', hint: '' },
      ],
    });
    vi.spyOn(replicateFactApi, 'extractCard').mockResolvedValue({
      fact_card: {
        schema_version: 1,
        product_name: '九日小学古诗词',
        brand: '九日图书',
        price_spec: '39.9元',
        audience: '小学生',
        selling_points: ['大字注音'],
        evidences: [],
        custom_forbidden: ['保过'],
        source_brands: ['星光教育'],
        source_claims: [],
      },
    });
    vi.spyOn(replicateFactApi, 'auditScript').mockResolvedValue({
      passed: false,
      score: 56,
      summary: { total: 2, high: 2, medium: 0, brand_leak: 1, prohibited_word: 1, unsupported_claim: 0 },
      issues: [
        { kind: 'brand_leak', severity: 'high', matched: '星光教育', start: 0, end: 4, suggestion: '替换为九日图书' },
        { kind: 'prohibited_word', severity: 'high', matched: '全网第一', start: 5, end: 9, suggestion: '改为人气热销' },
      ],
    });
    vi.spyOn(replicateFactApi, 'formatVideoPrompt').mockResolvedValue({
      formatter_id: 'kling',
      prompt: '【主体】九日图书九日小学古诗词。镜头平稳推进展示彩页。',
      negative_prompt: '水印',
      recommended_params: { ratio: '9:16', duration: 5, resolution: '1080P' },
    });

    const wrapper = mount(ProductFactGuardPanel);
    await flushPromises();
    await wrapper.get('[data-testid="fg-toggle-btn"]').trigger('click');

    await wrapper.get('[data-testid="fg-product-input"]').setValue('商品名：九日小学古诗词');
    await wrapper.get('[data-testid="fg-extract-btn"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="fg-card-summary"]').text()).toContain('九日小学古诗词');

    await wrapper.get('[data-testid="fg-script-input"]').setValue('星光教育，全网第一好用');
    await wrapper.get('[data-testid="fg-audit-btn"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="fg-audit-badge"]').text()).toContain('命中 2 处风险');
    expect(wrapper.findAll('mark.fg-mark')).toHaveLength(2);

    await wrapper.get('[data-testid="fg-formatter-select"]').setValue('kling');
    await wrapper.get('[data-testid="fg-format-btn"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="fg-formatted-output"]').text()).toContain('九日小学古诗词');

    await wrapper.get('[data-testid="fg-send-direct-gen"]').trigger('click');
    expect(useAppStore().currentView).toBe('direct-gen');
    expect(useGenerationComposerStore().prompt).toContain('九日小学古诗词');
  });

  it('LocalOpsView 展示插件直出成本账本与 11 类失败分类打标', async () => {
    vi.spyOn(localOpsApi, 'getOverview').mockResolvedValue({
      scope: 'single-user-local',
      generated_at: '2026-11-26T21:00:00Z',
      runtime: { app_version: '2.5.4', api_version: 'v1', db_schema_version: 26, db_ok: true },
      tasks: { total: 0, queued: 0, running: 0, cancelling: 0, succeeded: 0, failed: 0, cancelled: 0, interrupted: 0 },
      pending: { confirmations: 0, unknown_submissions: 0 },
      models: { total_providers: 1, configured_uses: 1, unconfigured_uses: 0, uses: [] },
      usage: { ledger_available: false, total_cost_cny: null, total_tokens: null, note: '' },
      generation_ledger: {
        record_count: 3,
        total_estimated_cost: 4.5,
        currency: 'CNY',
        by_model: [
          { model_key: 'sora-2', model_label: 'Sora 2', channel_key: 'gw-1', kind: 'video', calls: 3, slots: 3, estimated_cost: 4.5, currency: 'CNY' },
        ],
        job_stats: { succeeded: 2, failed: 1, submit_unknown: 0, active: 0 },
      },
    });
    vi.spyOn(localOpsApi, 'getTasks').mockResolvedValue({ total: 0, items: [] });
    vi.spyOn(localOpsApi, 'getAudit').mockResolvedValue({ total: 0, events: [], usage_note: '' });
    vi.spyOn(localOpsApi, 'getFailureTaxonomy').mockResolvedValue({
      categories: [
        { code: 'misread_intent', label: '误解意图', group: '理解', hint: '', count: 0 },
        { code: 'hallucinated_fact', label: '虚构商品/素材事实', group: '事实', hint: '', count: 1 },
      ],
      total_annotations: 1,
      annotations: [],
    });
    const addSpy = vi.spyOn(localOpsApi, 'addFailureAnnotation').mockResolvedValue({
      categories: [
        { code: 'misread_intent', label: '误解意图', group: '理解', hint: '', count: 1 },
        { code: 'hallucinated_fact', label: '虚构商品/素材事实', group: '事实', hint: '', count: 1 },
      ],
      total_annotations: 2,
      annotations: [
        {
          annotation_id: 'fail_1',
          category: 'misread_intent',
          target_type: 'agent_session',
          target_id: 'sess_1',
          summary: '把横屏理解成竖屏',
          note: '',
          created_at: '2026-11-26T21:00:00Z',
        },
      ],
    });

    const wrapper = mount(LocalOpsView);
    await flushPromises();
    await wrapper.get('[data-testid="ops-tab-cost-taxonomy"]').trigger('click');

    expect(wrapper.get('[data-testid="ops-gen-ledger-total"]').text()).toContain('¥4.50');
    expect(wrapper.get('[data-testid="ops-taxonomy-total"]').text()).toContain('1 条');

    await wrapper.get('[data-testid="ops-fail-summary-input"]').setValue('把横屏理解成竖屏');
    await wrapper.get('[data-testid="ops-fail-submit-btn"]').trigger('submit');
    await flushPromises();

    expect(addSpy).toHaveBeenCalledTimes(1);
    expect(wrapper.get('[data-testid="ops-taxonomy-total"]').text()).toContain('2 条');
    expect(wrapper.get('[data-testid="ops-annotations-list"]').text()).toContain('把横屏理解成竖屏');
  });
});
