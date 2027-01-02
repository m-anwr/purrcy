import type {
  CatalogRefreshResponse,
  ModelOption,
  ModelSettingsResponse,
  ModelSettingsUpdateRequest,
  ProviderCreateRequest,
  ProviderInfo,
  ProviderKeyUpdateRequest,
  ProviderTypeInfo,
  ProviderVerifyRequest,
  ProviderVerifyResponse,
} from '~/types/generated/types.gen'
import { ProvidersClient, type ProviderId } from '~/utils/providersClient'

export interface ProviderModelsEntry {
  models: ModelOption[]
  source: 'live' | 'catalog' | 'registry' | 'cache'
  warning: string | null
}

export function useProviders() {
  const { client: authClient, activeHostUrl, pairedDevice } = useAuth()

  const providers = useState<ProviderInfo[]>('purrcy.providers.list', () => [])
  const providerTypes = useState<ProviderTypeInfo[]>('purrcy.providers.types', () => [])
  const catalogSource = useState<'bundled' | 'cache' | 'live'>(
    'purrcy.providers.catalogSource',
    () => 'bundled',
  )
  const catalogUpdatedAt = useState<string | null>('purrcy.providers.catalogUpdatedAt', () => null)
  const hasConfiguredProvider = useState<boolean>('purrcy.providers.hasConfigured', () => false)
  const providersLoaded = useState<boolean>('purrcy.providers.loaded', () => false)
  const modelSettings = useState<ModelSettingsResponse | null>(
    'purrcy.providers.modelSettings',
    () => null,
  )
  const modelsCache = useState<Record<string, ProviderModelsEntry>>(
    'purrcy.providers.modelsCache',
    () => ({}),
  )
  const loadingModels = useState<boolean>('purrcy.providers.loadingModels', () => false)
  const errorMessage = useState<string | null>('purrcy.providers.error', () => null)

  const api = new ProvidersClient((hostUrl, path, init) =>
    authClient.authorizedFetch(hostUrl, path, init),
  )

  async function refreshProviders(): Promise<void> {
    if (!pairedDevice.value) {
      providers.value = []
      providerTypes.value = []
      hasConfiguredProvider.value = false
      providersLoaded.value = false
      return
    }
    try {
      const res = await api.listProviders(activeHostUrl.value)
      providers.value = res.providers
      providerTypes.value = res.provider_types
      catalogSource.value = res.catalog_source ?? 'bundled'
      catalogUpdatedAt.value = res.catalog_updated_at ?? null
      hasConfiguredProvider.value = res.has_configured_provider
      providersLoaded.value = true
      errorMessage.value = null
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : 'Failed to load LLM providers'
    }
  }

  async function refreshModelSettings(): Promise<void> {
    if (!pairedDevice.value) {
      modelSettings.value = null
      return
    }
    try {
      modelSettings.value = await api.getModelSettings(activeHostUrl.value)
      errorMessage.value = null
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : 'Failed to load model settings'
    }
  }

  async function refreshAll(): Promise<void> {
    await Promise.all([refreshProviders(), refreshModelSettings()])
  }

  async function loadModels(providerId: ProviderId, refresh = false): Promise<void> {
    if (!pairedDevice.value) {
      return
    }
    loadingModels.value = true
    try {
      const res = await api.listProviderModels(activeHostUrl.value, providerId, refresh)
      modelsCache.value = {
        ...modelsCache.value,
        [providerId]: {
          models: res.models,
          source: res.source,
          warning: res.warning ?? null,
        },
      }
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : 'Failed to discover models'
    } finally {
      loadingModels.value = false
    }
  }

  async function loadAllConfiguredModels(refresh = false): Promise<void> {
    const configured = providers.value.filter((p) => p.configured)
    await Promise.all(configured.map((p) => loadModels(p.id, refresh)))
  }

  async function createProvider(payload: ProviderCreateRequest): Promise<ProviderInfo> {
    errorMessage.value = null
    const created = await api.createProvider(activeHostUrl.value, payload)
    await refreshProviders()
    void loadModels(created.id, true)
    return created
  }

  async function saveKey(
    providerId: ProviderId,
    payload: ProviderKeyUpdateRequest,
  ): Promise<ProviderInfo> {
    errorMessage.value = null
    const updated = await api.saveProviderKey(activeHostUrl.value, providerId, payload)
    await refreshProviders()
    void loadModels(updated.id, true)
    return updated
  }

  async function deleteKey(providerId: ProviderId): Promise<void> {
    errorMessage.value = null
    await api.deleteProviderKey(activeHostUrl.value, providerId)
    const nextCache = { ...modelsCache.value }
    Reflect.deleteProperty(nextCache, providerId)
    modelsCache.value = nextCache
    await refreshProviders()
  }

  async function verifyDraft(payload: ProviderVerifyRequest): Promise<ProviderVerifyResponse> {
    errorMessage.value = null
    return await api.verifyProviderDraft(activeHostUrl.value, payload)
  }

  async function verify(
    providerId: ProviderId,
    payload: ProviderVerifyRequest = {},
  ): Promise<ProviderVerifyResponse> {
    errorMessage.value = null
    return await api.verifyProvider(activeHostUrl.value, providerId, payload)
  }

  async function refreshCatalog(): Promise<CatalogRefreshResponse> {
    errorMessage.value = null
    const res = await api.refreshCatalog(activeHostUrl.value)
    if (res.ok) {
      modelsCache.value = {}
      await refreshProviders()
    }
    return res
  }

  async function saveModelSettings(payload: ModelSettingsUpdateRequest): Promise<void> {
    errorMessage.value = null
    modelSettings.value = await api.updateModelSettings(activeHostUrl.value, payload)
  }

  return {
    providers,
    providerTypes,
    catalogSource,
    catalogUpdatedAt,
    hasConfiguredProvider,
    providersLoaded,
    modelSettings,
    modelsCache,
    loadingModels,
    errorMessage,
    refreshProviders,
    refreshCatalog,
    refreshModelSettings,
    refreshAll,
    loadModels,
    loadAllConfiguredModels,
    createProvider,
    saveKey,
    deleteKey,
    verifyDraft,
    verify,
    saveModelSettings,
  }
}
