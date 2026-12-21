import type { HubModel, HubProvider, HubProtocol, ModelHub, ModelUse } from '@/types/api';

export interface CreationModelOption {
  providerId: string;
  providerName: string;
  modelId: string;
  protocol: string;
  configured: boolean;
  reason: string;
}

export interface CreationModelCapabilities {
  use: ModelUse;
  configured: boolean;
  reason: string;
  assignment: Omit<CreationModelOption, 'configured' | 'reason'> | null;
  options: CreationModelOption[];
}

interface ResolvedModel {
  provider: HubProvider;
  modelId: string;
  model: HubModel | undefined;
  protocol: HubProtocol | undefined;
}

function resolveModel(provider: HubProvider, modelId: string, protocols: HubProtocol[]): ResolvedModel {
  const model = provider.models.find((entry) => entry.id === modelId);
  const protocolId = model?.protocol || provider.protocol;
  return { provider, modelId, model, protocol: protocols.find((entry) => entry.id === protocolId) };
}

function supportsUse(resolved: ResolvedModel, use: ModelUse): boolean {
  return Boolean(resolved.protocol?.uses.includes(use)
    && (!resolved.model || resolved.model.kinds.includes(use)));
}

function hasCredential(provider: HubProvider, field: 'api_key' | 'api_key2'): boolean {
  const clearing = field === 'api_key' ? provider.clear_api_key : provider.clear_api_key2;
  const saved = field === 'api_key' ? provider.api_key_set : provider.api_key2_set;
  return Boolean(provider[field]?.trim()) || (clearing !== true && saved === true);
}

function configurationState(resolved: ResolvedModel, modelId: string, needsModel: boolean): { configured: boolean; reason: string } {
  const { provider, protocol } = resolved;
  if (!protocol) return { configured: false, reason: '协议未配置' };
  if (protocol.needs_base !== false && !provider.base_url?.trim()) {
    return { configured: false, reason: '服务地址未配置' };
  }
  if (needsModel && !modelId.trim()) return { configured: false, reason: '模型未配置' };
  if (protocol.needs_key !== false && !hasCredential(provider, 'api_key')) {
    return { configured: false, reason: protocol.key2_label ? '主密钥未配置' : '密钥未配置' };
  }
  if (['ali_nls', 'tc3'].includes(protocol.id)
    && !hasCredential(provider, 'api_key2')) {
    return { configured: false, reason: '第二密钥未配置' };
  }
  return { configured: true, reason: protocol.needs_key === false ? '配置齐全，无需密钥' : '配置齐全' };
}

function candidateOption(resolved: ResolvedModel, use: ModelUse): CreationModelOption {
  const { provider, model, protocol } = resolved;
  const modelId = resolved.modelId;
  const compatible = supportsUse(resolved, use);
  const state = configurationState(resolved, modelId, protocol?.needs_model !== false);
  const configured = compatible && state.configured;
  return {
    providerId: provider.id,
    providerName: provider.name || provider.id,
    modelId,
    protocol: protocol?.id || model?.protocol || provider.protocol,
    configured,
    reason: compatible ? state.reason : '协议或模型用途不兼容',
  };
}

export function deriveCreationModelCapabilities(hub: ModelHub | null, use: ModelUse): CreationModelCapabilities {
  if (!hub) return { use, configured: false, reason: '模型配置未加载', assignment: null, options: [] };

  const providers = Array.isArray(hub.providers) ? hub.providers : [];
  const protocols = Array.isArray(hub.protocols) ? hub.protocols : [];
  const assignment = hub.assignments?.[use];
  const assignedProvider = providers.find((provider) => provider.id === assignment?.provider);
  const assignedModelId = assignment?.model?.trim() || '';
  const assignedResolved = assignedProvider ? resolveModel(assignedProvider, assignedModelId, protocols) : undefined;
  const assignedProtocol = assignedResolved?.protocol;
  const assignedNeedsModel = assignedProtocol?.needs_model !== false;
  const assignmentValid = Boolean(assignedProvider && assignedResolved && supportsUse(assignedResolved, use)
    && (!assignedNeedsModel || assignedModelId));

  const options = providers.flatMap((provider) => {
    const providerProtocol = protocols.find((protocol) => protocol.id === provider.protocol);
    const supportsWithoutModel = providerProtocol?.needs_model === false && providerProtocol.uses.includes(use);
    const models = provider.models.filter((model) => supportsUse(resolveModel(provider, model.id, protocols), use));
    if (supportsWithoutModel) models.unshift({ id: '', kinds: [], protocol: provider.protocol });
    return models.map((model) => candidateOption(resolveModel(provider, model.id, protocols), use));
  });

  if (assignmentValid && assignedResolved) {
    const option = candidateOption({ ...assignedResolved, modelId: assignedModelId }, use);
    if (!options.some(item => item.providerId === option.providerId
      && item.modelId === option.modelId && item.protocol === option.protocol)) options.unshift(option);
    const resolvedAssignment = {
      providerId: option.providerId,
      providerName: option.providerName,
      modelId: option.modelId,
      protocol: option.protocol,
    };
    return {
      use,
      configured: option.configured,
      reason: option.reason,
      assignment: resolvedAssignment,
      options,
    };
  }

  let reason = '用途未绑定';
  if (assignment?.provider) {
    if (!assignedProvider) reason = '已绑定服务商不存在';
    else if (!assignedResolved || !assignedProtocol) reason = '已绑定协议未配置';
    else if (!assignedModelId && assignedNeedsModel) reason = '已绑定模型未配置';
    else reason = '已绑定配置与用途不兼容';
  }
  return { use, configured: false, reason, assignment: null, options };
}
