import type {
  ModelSettingsResponse,
  ModelSettingsUpdateRequest,
  ProviderInfo,
  ProviderKeyUpdateRequest,
  ProviderListResponse,
  ProviderModelsResponse,
  ProviderVerifyRequest,
  ProviderVerifyResponse,
} from '../types/generated/types.gen'
import { normalizeHostUrl } from './authClient'

export type ProviderId = ProviderInfo['id']

export type AuthorizedFetchFn = (
  hostUrl: string,
  path: string,
  init?: RequestInit,
) => Promise<Response>

const KNOWN_PROVIDERS: ReadonlySet<ProviderId> = new Set([
  'openai',
  'anthropic',
  'gemini',
  'openrouter',
  'ollama',
])

export function inferProviderFromModelId(modelId: string | null | undefined): ProviderId | null {
  if (!modelId) {
    return null
  }
  const trimmed = modelId.trim()
  if (trimmed.includes('/')) {
    const prefix = trimmed.split('/', 1)[0]?.toLowerCase() ?? ''
    if (KNOWN_PROVIDERS.has(prefix as ProviderId)) {
      return prefix as ProviderId
    }
    if (prefix === 'ollama_chat') {
      return 'ollama'
    }
  }
  const lowered = trimmed.toLowerCase()
  if (lowered.startsWith('gpt-') || lowered.startsWith('o1') || lowered.startsWith('o3')) {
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

  async listProviders(hostUrl: string): Promise<ProviderListResponse> {
    const response = await this.authorizedFetch(normalizeHostUrl(hostUrl), '/api/providers', {
      method: 'GET',
    })
    if (!response.ok) {
      throw new Error(await readErrorMessage(response, 'Failed to load LLM providers'))
    }
    return (await response.json()) as ProviderListResponse
  }

  async saveProviderKey(
    hostUrl: string,
    providerId: ProviderId,
    payload: ProviderKeyUpdateRequest,
  ): Promise<ProviderInfo> {
    const response = await this.authorizedFetch(
      normalizeHostUrl(hostUrl),
      `/api/providers/${encodeURIComponent(providerId)}/key`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    )
    if (!response.ok) {
      throw new Error(await readErrorMessage(response, 'Failed to save provider credentials'))
    }
    return (await response.json()) as ProviderInfo
  }

  async deleteProviderKey(hostUrl: string, providerId: ProviderId): Promise<ProviderInfo> {
    const response = await this.authorizedFetch(
      normalizeHostUrl(hostUrl),
      `/api/providers/${encodeURIComponent(providerId)}/key`,
      { method: 'DELETE' },
    )
    if (!response.ok) {
      throw new Error(await readErrorMessage(response, 'Failed to remove provider credentials'))
    }
    return (await response.json()) as ProviderInfo
  }

  async verifyProvider(
    hostUrl: string,
    providerId: ProviderId,
    payload: ProviderVerifyRequest = {},
  ): Promise<ProviderVerifyResponse> {
    const response = await this.authorizedFetch(
      normalizeHostUrl(hostUrl),
      `/api/providers/${encodeURIComponent(providerId)}/verify`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    )
    if (!response.ok) {
      throw new Error(await readErrorMessage(response, 'Failed to verify provider credentials'))
    }
    return (await response.json()) as ProviderVerifyResponse
  }

  async listProviderModels(
    hostUrl: string,
    providerId: ProviderId,
    refresh = false,
  ): Promise<ProviderModelsResponse> {
    const query = refresh ? '?refresh=true' : ''
    const response = await this.authorizedFetch(
      normalizeHostUrl(hostUrl),
      `/api/providers/${encodeURIComponent(providerId)}/models${query}`,
      { method: 'GET' },
    )
    if (!response.ok) {
      throw new Error(await readErrorMessage(response, 'Failed to load provider models'))
    }
    return (await response.json()) as ProviderModelsResponse
  }

  async getModelSettings(hostUrl: string): Promise<ModelSettingsResponse> {
    const response = await this.authorizedFetch(normalizeHostUrl(hostUrl), '/api/settings/model', {
      method: 'GET',
    })
    if (!response.ok) {
      throw new Error(await readErrorMessage(response, 'Failed to load model settings'))
    }
    return (await response.json()) as ModelSettingsResponse
  }

  async updateModelSettings(
    hostUrl: string,
    payload: ModelSettingsUpdateRequest,
  ): Promise<ModelSettingsResponse> {
    const response = await this.authorizedFetch(normalizeHostUrl(hostUrl), '/api/settings/model', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    if (!response.ok) {
      throw new Error(await readErrorMessage(response, 'Failed to save model settings'))
    }
    return (await response.json()) as ModelSettingsResponse
  }
}
