import type {
  CatalogRefreshResponse,
  ModelSettingsResponse,
  ModelSettingsUpdateRequest,
  ProviderCreateRequest,
  ProviderInfo,
  ProviderKeyUpdateRequest,
  ProviderListResponse,
  ProviderModelsResponse,
  ProviderTypeInfo,
  ProviderVerifyRequest,
  ProviderVerifyResponse,
} from '../types/generated/types.gen'
import { normalizeHostUrl } from './authClient'
import type { AuthorizedFetchFn } from './hostHttpClient'
export type ProviderType = ProviderTypeInfo['id']
export type ProviderId = string

const KNOWN_PROVIDER_TYPES: ReadonlySet<ProviderType> = new Set([
  'openai',
  'anthropic',
  'gemini',
  'openrouter',
  'ollama',
])

export function inferProviderFromModelId(modelId: string | null | undefined): ProviderType | null {
  if (!modelId) {
    return null
  }
  const trimmed = modelId.trim()
  if (trimmed.includes('/')) {
    const prefix = trimmed.split('/', 1)[0]?.toLowerCase() ?? ''
    if (KNOWN_PROVIDER_TYPES.has(prefix as ProviderType)) {
      return prefix as ProviderType
    }
    if (prefix === 'ollama_chat') {
      return 'ollama'
    }
  }
  const lowered = trimmed.toLowerCase()
  if (
    lowered.startsWith('gpt-')
    || lowered.startsWith('o1')
    || lowered.startsWith('o3')
    || lowered.startsWith('o4')
    || lowered.startsWith('chatgpt-')
  ) {
    return 'openai'
  }
  if (lowered.startsWith('claude-')) {
    return 'anthropic'
  }
  if (lowered.startsWith('gemini-')) {
    return 'gemini'
  }
  return null
}

export function shouldShowMissingProviderGuard(params: {
  isPaired: boolean
  providersLoaded: boolean
  hasConfiguredProvider: boolean
}): boolean {
  return params.isPaired && params.providersLoaded && !params.hasConfiguredProvider
}

export function isComposerBlockedByProvider(params: {
  isPaired: boolean
  hasConfiguredProvider: boolean
}): boolean {
  return params.isPaired && !params.hasConfiguredProvider
}

async function readErrorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown; code?: unknown }
    if (typeof body.detail === 'string' && body.detail.trim()) {
      return body.detail
    }
  } catch {
    // Ignore JSON parse errors on non-JSON error responses
  }
  return `${fallback} (HTTP ${response.status})`
}

export class ProvidersClient {
  private readonly authorizedFetch: AuthorizedFetchFn

  constructor(authorizedFetch: AuthorizedFetchFn) {
    this.authorizedFetch = authorizedFetch
  }

  private async requestJson<T>(
    hostUrl: string,
    path: string,
    fallbackError: string,
    init: RequestInit = { method: 'GET' },
  ): Promise<T> {
    const response = await this.authorizedFetch(normalizeHostUrl(hostUrl), path, init)
    if (!response.ok) {
      throw new Error(await readErrorMessage(response, fallbackError))
    }
    return (await response.json()) as T
  }

  private jsonBodyInit(method: 'PUT' | 'POST', payload: unknown): RequestInit {
    return {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  }

  listProviders(hostUrl: string): Promise<ProviderListResponse> {
    return this.requestJson(hostUrl, '/api/providers', 'Failed to load LLM providers')
  }

  refreshCatalog(hostUrl: string): Promise<CatalogRefreshResponse> {
    return this.requestJson(
      hostUrl,
      '/api/providers/catalog/refresh',
      'Failed to refresh provider catalog',
      { method: 'POST' },
    )
  }

  createProvider(hostUrl: string, payload: ProviderCreateRequest): Promise<ProviderInfo> {
    return this.requestJson(
      hostUrl,
      '/api/providers',
      'Failed to configure provider',
      this.jsonBodyInit('POST', payload),
    )
  }

  saveProviderKey(
    hostUrl: string,
    providerId: ProviderId,
    payload: ProviderKeyUpdateRequest,
  ): Promise<ProviderInfo> {
    return this.requestJson(
      hostUrl,
      `/api/providers/${encodeURIComponent(providerId)}/key`,
      'Failed to update provider credentials',
      this.jsonBodyInit('PUT', payload),
    )
  }

  deleteProviderKey(hostUrl: string, providerId: ProviderId): Promise<ProviderInfo> {
    return this.requestJson(
      hostUrl,
      `/api/providers/${encodeURIComponent(providerId)}/key`,
      'Failed to remove provider',
      { method: 'DELETE' },
    )
  }

  verifyProviderDraft(
    hostUrl: string,
    payload: ProviderVerifyRequest,
  ): Promise<ProviderVerifyResponse> {
    return this.requestJson(
      hostUrl,
      '/api/providers/verify',
      'Failed to verify provider credentials',
      this.jsonBodyInit('POST', payload),
    )
  }

  verifyProvider(
    hostUrl: string,
    providerId: ProviderId,
    payload: ProviderVerifyRequest = {},
  ): Promise<ProviderVerifyResponse> {
    return this.requestJson(
      hostUrl,
      `/api/providers/${encodeURIComponent(providerId)}/verify`,
      'Failed to verify provider credentials',
      this.jsonBodyInit('POST', payload),
    )
  }

  listProviderModels(
    hostUrl: string,
    providerId: ProviderId,
    refresh = false,
  ): Promise<ProviderModelsResponse> {
    const query = refresh ? '?refresh=true' : ''
    return this.requestJson(
      hostUrl,
      `/api/providers/${encodeURIComponent(providerId)}/models${query}`,
      'Failed to load provider models',
    )
  }

  getModelSettings(hostUrl: string): Promise<ModelSettingsResponse> {
    return this.requestJson(hostUrl, '/api/settings/model', 'Failed to load model settings')
  }

  updateModelSettings(
    hostUrl: string,
    payload: ModelSettingsUpdateRequest,
  ): Promise<ModelSettingsResponse> {
    return this.requestJson(
      hostUrl,
      '/api/settings/model',
      'Failed to save model settings',
      this.jsonBodyInit('PUT', payload),
    )
  }
}
