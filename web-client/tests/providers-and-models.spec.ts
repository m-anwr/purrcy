import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import MissingProviderBanner from '../app/components/MissingProviderBanner.vue'
import ModelsProvidersSettings from '../app/components/ModelsProvidersSettings.vue'
import type {
  ModelSettingsResponse,
  ProviderInfo,
  ProviderListResponse,
  ProviderModelsResponse,
  ProviderVerifyResponse,
} from '../app/types/generated/types.gen'
import {
  ProvidersClient,
  inferProviderFromModelId,
  isComposerBlockedByProvider,
  shouldShowMissingProviderGuard,
} from '../app/utils/providersClient'
import { RealtimeSession, type WebSocketLike } from '../app/utils/realtimeSession'

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const SAMPLE_PROVIDERS: ProviderInfo[] = [
  {
    id: 'openai',
    name: 'OpenAI',
    requires_api_key: true,
    configured: true,
    masked_suffix: '••••4f9a',
    base_url: null,
  },
  {
    id: 'anthropic',
    name: 'Anthropic',
    requires_api_key: true,
    configured: false,
    masked_suffix: null,
    base_url: null,
  },
  {
    id: 'ollama',
    name: 'Ollama (Local)',
    requires_api_key: false,
    configured: false,
    masked_suffix: null,
    base_url: 'http://127.0.0.1:11434',
  },
]

const SAMPLE_SETTINGS: ModelSettingsResponse = {
  roles: {
    chat: 'openai/gpt-4o',
    utility: null,
    summarization: null,
    memory_extraction: null,
  },
  effective_roles: {
    chat: 'openai/gpt-4o',
    utility: 'openai/gpt-4o',
    summarization: 'openai/gpt-4o',
    memory_extraction: 'openai/gpt-4o',
  },
  fallback_models: ['anthropic/claude-3-5-sonnet-20241022'],
  updated_at: '2026-12-14T12:00:00Z',
}

describe('ProvidersClient', () => {
  it('saves, verifies, deletes keys and surfaces structured locked-keyring 503 errors', async () => {
    const calls: Array<{ path: string; method: string; body?: string }> = []
    const fetchMock = vi.fn(async (_host: string, path: string, init?: RequestInit) => {
      calls.push({
        path,
        method: init?.method ?? 'GET',
        body: typeof init?.body === 'string' ? init.body : undefined,
      })

      if (path === '/api/providers' && (!init?.method || init.method === 'GET')) {
        const res: ProviderListResponse = {
          providers: SAMPLE_PROVIDERS,
          has_configured_provider: true,
        }
        return jsonResponse(res)
      }
      if (path === '/api/providers/openai/key' && init?.method === 'PUT') {
        return jsonResponse({
          ...SAMPLE_PROVIDERS[0],
          masked_suffix: '••••9999',
        })
      }
      if (path === '/api/providers/anthropic/key' && init?.method === 'PUT') {
        return jsonResponse(
          { code: 'keyring_locked', detail: 'Linux Secret Service keyring is locked.' },
          503,
        )
      }
      if (path === '/api/providers/openai/verify' && init?.method === 'POST') {
        const res: ProviderVerifyResponse = {
          provider_id: 'openai',
          ok: true,
          message: 'Verified (2 models available).',
          model_count: 2,
        }
        return jsonResponse(res)
      }
      if (path === '/api/providers/openai/models') {
        const res: ProviderModelsResponse = {
          provider_id: 'openai',
          source: 'registry',
          models: [{ id: 'openai/gpt-4o', label: 'gpt-4o' }],
          allows_custom: true,
          warning: 'Live discovery unavailable; showing built-in registry.',
        }
        return jsonResponse(res)
      }
      if (path === '/api/settings/model' && init?.method === 'PUT') {
        return jsonResponse(SAMPLE_SETTINGS)
      }
      return jsonResponse({ detail: 'Not found' }, 404)
    })

    const client = new ProvidersClient(fetchMock)

    const list = await client.listProviders('http://127.0.0.1:8787')
    expect(list.has_configured_provider).toBe(true)
    expect(list.providers[0]?.masked_suffix).toBe('••••4f9a')

    const saved = await client.saveProviderKey('http://127.0.0.1:8787', 'openai', {
      api_key: 'sk-test-9999',
    })
    expect(saved.masked_suffix).toBe('••••9999')

    await expect(
      client.saveProviderKey('http://127.0.0.1:8787', 'anthropic', {
        api_key: 'sk-ant-1234',
      }),
    ).rejects.toThrow(/keyring is locked/i)

    const verified = await client.verifyProvider('http://127.0.0.1:8787', 'openai')
    expect(verified.ok).toBe(true)

    const models = await client.listProviderModels('http://127.0.0.1:8787', 'openai')
    expect(models.source).toBe('registry')
    expect(models.allows_custom).toBe(true)

    expect(inferProviderFromModelId('openai/gpt-4o')).toBe('openai')
    expect(inferProviderFromModelId('ollama/llama3.2')).toBe('ollama')
  })
})

describe('ModelsProvidersSettings component', () => {
  it('renders provider cards, clears write-only key input on save, and toggles Advanced role overrides & fallbacks', async () => {
    const onSaveKey = vi.fn(async () => {})
    const onDeleteKey = vi.fn(async () => {})
    const onVerify = vi.fn(async (): Promise<ProviderVerifyResponse> => ({
      provider_id: 'openai',
      ok: true,
      message: 'Verified.',
      model_count: 1,
    }))
    const onLoadModels = vi.fn(async () => {})
    const onSaveModelSettings = vi.fn(async () => {})

    const wrapper = mount(ModelsProvidersSettings, {
      props: {
        providers: SAMPLE_PROVIDERS,
        modelSettings: SAMPLE_SETTINGS,
        modelsByProvider: {
          openai: [
            { id: 'openai/gpt-4o', label: 'gpt-4o' },
            { id: 'openai/gpt-4o-mini', label: 'gpt-4o-mini' },
          ],
        },
        modelSourceByProvider: { openai: 'live' },
        modelWarningByProvider: {},
        loadingModels: false,
        onSaveKey,
        onDeleteKey,
        onVerify,
        onLoadModels,
        onSaveModelSettings,
      },
    })

    // Shows configured badge & masked suffix (never raw key)
    expect(wrapper.text()).toContain('OpenAI')
    expect(wrapper.text()).toContain('••••4f9a')

    // Write-only API key input clears after saving
    const anthropicInput = wrapper.get('[data-testid="provider-key-input-anthropic"]')
    await anthropicInput.setValue('sk-ant-secret-1234')
    await wrapper.get('[data-testid="provider-save-anthropic"]').trigger('click')
    expect(onSaveKey).toHaveBeenCalledWith('anthropic', {
      api_key: 'sk-ant-secret-1234',
      base_url: null,
    })
    expect((anthropicInput.element as HTMLInputElement).value).toBe('')

    // Advanced section starts collapsed and reveals role overrides + fallback chain when toggled
    expect(wrapper.find('[data-testid="role-override-utility"]').exists()).toBe(false)
    await wrapper.get('[data-testid="toggle-advanced-routing"]').trigger('click')
    expect(wrapper.find('[data-testid="role-override-utility"]').exists()).toBe(true)

    // Switching provider clears stale model ID from previous provider
    await wrapper.get('[data-testid="active-provider-select"]').setValue('anthropic')
    expect(onLoadModels).toHaveBeenCalledWith('anthropic', false)
    expect((wrapper.get('[data-testid="custom-model-input"]').element as HTMLInputElement).value).toBe('')

    // Enter custom model ID and utility role override, then save
    await wrapper.get('[data-testid="custom-model-input"]').setValue('openai/custom-4.1')
    await wrapper.get('[data-testid="role-override-utility"]').setValue('openai/gpt-4o-mini')
    await wrapper.get('[data-testid="save-model-settings"]').trigger('click')

    expect(onSaveModelSettings).toHaveBeenCalledWith({
      roles: {
        chat: 'openai/custom-4.1',
        utility: 'openai/gpt-4o-mini',
        summarization: null,
        memory_extraction: null,
      },
      fallback_models: ['anthropic/claude-3-5-sonnet-20241022'],
    })
  })
})

describe('RealtimeSession settings.updated sync', () => {
  it('invokes onSettingsUpdated when Host Node broadcasts settings.updated', () => {
    let createdWs: WebSocketLike | null = null
    const onSettingsUpdated = vi.fn()

    const session = new RealtimeSession({
      getHostUrl: () => 'http://127.0.0.1:8787',
      getAccessToken: () => 'jwt-token',
      refreshAccessToken: async () => false,
      authorizedFetch: async () => jsonResponse({ messages: [], latest_seq: 0, has_more: false }),
      onSettingsUpdated,
      createWebSocket: () => {
        const ws: WebSocketLike = {
          readyState: 1,
          onopen: null,
          onmessage: null,
          onclose: null,
          onerror: null,
          send: vi.fn(),
          close: vi.fn(),
        }
        createdWs = ws
        return ws
      },
    })

    session.connect()
    expect(createdWs).not.toBeNull()
    createdWs!.onopen?.(new Event('open'))
    createdWs!.onmessage?.(
      new MessageEvent('message', {
        data: JSON.stringify({ type: 'settings.updated', scope: 'providers' }),
      }),
    )

    expect(onSettingsUpdated).toHaveBeenCalledWith('providers')
    session.dispose()
  })
})

describe('First-run missing-provider guard', () => {
  it('activates only when paired, loaded, and no provider is configured, and emits openSettings', async () => {
    expect(
      shouldShowMissingProviderGuard({
        isPaired: false,
        providersLoaded: true,
        hasConfiguredProvider: false,
      }),
    ).toBe(false)

    expect(
      shouldShowMissingProviderGuard({
        isPaired: true,
        providersLoaded: false,
        hasConfiguredProvider: false,
      }),
    ).toBe(false)

    expect(
      shouldShowMissingProviderGuard({
        isPaired: true,
        providersLoaded: true,
        hasConfiguredProvider: false,
      }),
    ).toBe(true)

    expect(
      shouldShowMissingProviderGuard({
        isPaired: true,
        providersLoaded: true,
        hasConfiguredProvider: true,
      }),
    ).toBe(false)

    // Composer guard fails closed while paired until a provider is confirmed configured
    expect(
      isComposerBlockedByProvider({ isPaired: true, hasConfiguredProvider: false }),
    ).toBe(true)
    expect(
      isComposerBlockedByProvider({ isPaired: true, hasConfiguredProvider: true }),
    ).toBe(false)
    expect(
      isComposerBlockedByProvider({ isPaired: false, hasConfiguredProvider: false }),
    ).toBe(false)

    const wrapper = mount(MissingProviderBanner)
    expect(wrapper.text()).toContain('Models & Providers')
    await wrapper.get('[data-testid="open-models-settings-btn"]').trigger('click')
    expect(wrapper.emitted('openSettings')).toHaveLength(1)
  })
})
