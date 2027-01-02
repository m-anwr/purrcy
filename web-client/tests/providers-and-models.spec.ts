import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { defineComponent, h, ref, watch } from 'vue'
import FloatingStatusStage from '../app/components/FloatingStatusStage.vue'
import ModelsProvidersSettings from '../app/components/ModelsProvidersSettings.vue'
import type {
  ModelSettingsResponse,
  ProviderInfo,
  ProviderListResponse,
  ProviderModelsResponse,
  ProviderTypeInfo,
  ProviderVerifyResponse,
} from '../app/types/generated/types.gen'
import {
  ProvidersClient,
  inferProviderFromModelId,
  isComposerBlockedByProvider,
  shouldShowMissingProviderGuard,
} from '../app/utils/providersClient'
import { RealtimeSession, type WebSocketLike } from '../app/utils/realtimeSession'

const UButtonStub = defineComponent({
  name: 'UButton',
  props: {
    disabled: { type: Boolean, default: false },
    loading: { type: Boolean, default: false },
    type: { type: String, default: 'button' },
  },
  emits: ['click'],
  template:
    '<button :type="type" :disabled="disabled || loading" @click="$emit(\'click\', $event)"><slot /></button>',
})

const UBadgeStub = defineComponent({
  name: 'UBadge',
  template: '<span><slot /></span>',
})

const UCardStub = defineComponent({
  name: 'UCard',
  setup(_, { slots }) {
    return () => h('div', [slots.header?.(), slots.default?.(), slots.footer?.()])
  },
})

const UCollapsibleStub = defineComponent({
  name: 'UCollapsible',
  props: { open: { type: Boolean, default: false } },
  emits: ['update:open'],
  setup(props, { emit, slots }) {
    const internal = ref(props.open)
    watch(() => props.open, (v) => { internal.value = v })
    return () =>
      h('div', [
        h('div', { onClick: () => { internal.value = !internal.value; emit('update:open', internal.value) } }, slots.default?.()),
        internal.value ? h('div', slots.content?.()) : null,
      ])
  },
})

const USelectStub = defineComponent({
  name: 'USelect',
  props: {
    modelValue: { type: String, default: '' },
    items: { type: Array as () => Array<{ label: string, value: string }>, default: () => [] },
  },
  emits: ['update:modelValue'],
  template:
    '<select :value="modelValue" @change="$emit(\'update:modelValue\', $event.target.value)"><option v-for="i in items" :key="i.value" :value="i.value">{{ i.label }}</option></select>',
})

const UModalStub = defineComponent({
  name: 'UModal',
  props: { open: { type: Boolean, default: false }, title: { type: String, default: '' } },
  emits: ['update:open'],
  template: '<div v-if="open"><slot name="body" /><slot name="footer" /></div>',
})

const UFormFieldStub = defineComponent({
  name: 'UFormField',
  props: { label: { type: String, default: '' } },
  template: '<div><label>{{ label }}</label><slot name="hint" /><slot /><slot name="help" /></div>',
})

const UInputStub = defineComponent({
  name: 'UInput',
  props: { modelValue: { type: String, default: '' } },
  emits: ['update:modelValue'],
  template: '<input :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)">',
})

const UAlertStub = defineComponent({
  name: 'UAlert',
  props: { description: { type: String, default: '' } },
  template: '<div role="alert">{{ description }}</div>',
})

const UEmptyStub = defineComponent({
  name: 'UEmpty',
  props: { title: { type: String, default: '' }, description: { type: String, default: '' } },
  template: '<div><p>{{ title }}</p><p>{{ description }}</p></div>',
})

const USeparatorStub = defineComponent({ name: 'USeparator', template: '<hr>' })
const UIconStub = defineComponent({ name: 'UIcon', template: '<span />' })

const MODELS_STUBS = {
  UButton: UButtonStub,
  UBadge: UBadgeStub,
  UCard: UCardStub,
  UCollapsible: UCollapsibleStub,
  USelect: USelectStub,
  USelectMenu: USelectStub,
  UModal: UModalStub,
  UFormField: UFormFieldStub,
  UInput: UInputStub,
  UAlert: UAlertStub,
  UEmpty: UEmptyStub,
  USeparator: USeparatorStub,
  UIcon: UIconStub,
}

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const SAMPLE_PROVIDER_TYPES: ProviderTypeInfo[] = [
  { id: 'openai', name: 'OpenAI', wire_format: 'openai_compatible', requires_api_key: true, default_base_url: null },
  { id: 'anthropic', name: 'Anthropic', wire_format: 'anthropic', requires_api_key: true, default_base_url: null },
  { id: 'gemini', name: 'Google Gemini', wire_format: 'gemini', requires_api_key: true, default_base_url: null },
  { id: 'openrouter', name: 'OpenRouter', wire_format: 'openrouter', requires_api_key: true, default_base_url: null },
  {
    id: 'ollama',
    name: 'Ollama (Local)',
    wire_format: 'ollama',
    requires_api_key: false,
    default_base_url: 'http://127.0.0.1:11434',
    is_local: true,
  },
]

const SAMPLE_PROVIDERS: ProviderInfo[] = [
  {
    id: 'prov_or1',
    provider_type: 'openrouter',
    wire_format: 'openrouter',
    name: 'OpenRouter 1',
    requires_api_key: true,
    configured: true,
    masked_suffix: '••••4f9a',
    base_url: null,
  },
  {
    id: 'prov_or2',
    provider_type: 'openrouter',
    wire_format: 'openrouter',
    name: 'OpenRouter 2',
    requires_api_key: true,
    configured: true,
    masked_suffix: '••••9999',
    base_url: null,
  },
]

const SAMPLE_SETTINGS: ModelSettingsResponse = {
  roles: {
    chat: 'openrouter/deepseek/deepseek-v4.1-flash',
    utility: null,
    summarization: null,
    memory_extraction: null,
  },
  role_providers: {
    chat: 'prov_or1',
  },
  effective_roles: {
    chat: 'openrouter/deepseek/deepseek-v4.1-flash',
    utility: 'openrouter/deepseek/deepseek-v4.1-flash',
    summarization: 'openrouter/deepseek/deepseek-v4.1-flash',
    memory_extraction: 'openrouter/deepseek/deepseek-v4.1-flash',
  },
  fallback_models: ['openrouter/anthropic/claude-3.5-sonnet'],
  fallback_providers: ['prov_or2'],
  updated_at: '2026-12-14T12:00:00Z',
}

describe('ProvidersClient', () => {
  it('creates named provider instances, verifies drafts, and surfaces locked-keyring 503 errors', async () => {
    const fetchMock = vi.fn(async (_host: string, path: string, init?: RequestInit) => {
      if (path === '/api/providers' && (!init?.method || init.method === 'GET')) {
        const res: ProviderListResponse = {
          providers: SAMPLE_PROVIDERS,
          provider_types: SAMPLE_PROVIDER_TYPES,
          has_configured_provider: true,
        }
        return jsonResponse(res)
      }
      if (path === '/api/providers' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as { name: string }
        if (body.name === 'Locked Keyring') {
          return jsonResponse(
            { code: 'keyring_locked', detail: 'Linux Secret Service keyring is locked.' },
            503,
          )
        }
        return jsonResponse(SAMPLE_PROVIDERS[0])
      }
      if (path === '/api/providers/verify' && init?.method === 'POST') {
        const res: ProviderVerifyResponse = {
          provider_id: 'openrouter',
          ok: true,
          message: 'Verified (437 models available).',
          model_count: 437,
        }
        return jsonResponse(res)
      }
      if (path === '/api/providers/prov_or1/models') {
        const res: ProviderModelsResponse = {
          provider_id: 'prov_or1',
          provider_type: 'openrouter',
          source: 'live',
          models: [
            {
              id: 'openrouter/deepseek/deepseek-v4.1-flash',
              label: 'deepseek/deepseek-v4.1-flash',
              provider_id: 'prov_or1',
              provider_name: 'OpenRouter 1',
            },
          ],
          allows_custom: true,
        }
        return jsonResponse(res)
      }
      return jsonResponse({ detail: 'Not found' }, 404)
    })

    const client = new ProvidersClient(fetchMock)

    const list = await client.listProviders('http://127.0.0.1:8787')
    expect(list.has_configured_provider).toBe(true)
    expect(list.providers).toHaveLength(2)
    expect(list.provider_types).toHaveLength(5)

    const verified = await client.verifyProviderDraft('http://127.0.0.1:8787', {
      provider_type: 'openrouter',
      api_key: 'sk-or-test',
    })
    expect(verified.ok).toBe(true)

    await expect(
      client.createProvider('http://127.0.0.1:8787', {
        provider_type: 'anthropic',
        name: 'Locked Keyring',
        api_key: 'sk-ant-1234',
      }),
    ).rejects.toThrow(/keyring is locked/i)

    const models = await client.listProviderModels('http://127.0.0.1:8787', 'prov_or1')
    expect(models.source).toBe('live')
    expect(models.allows_custom).toBe(true)

    expect(inferProviderFromModelId('openai/gpt-4o')).toBe('openai')
    expect(inferProviderFromModelId('ollama/llama3.2')).toBe('ollama')
  })
})

describe('ModelsProvidersSettings component', () => {
  it('opens Configure provider modal to add named instances and uses searchable dropdowns for all model inputs', async () => {
    const onCreateProvider = vi.fn(async () => SAMPLE_PROVIDERS[1]!)
    const onSaveKey = vi.fn(async () => SAMPLE_PROVIDERS[0]!)
    const onDeleteKey = vi.fn(async () => {})
    const onVerifyDraft = vi.fn(async (): Promise<ProviderVerifyResponse> => ({
      provider_id: 'openrouter',
      ok: true,
      message: 'Verified (2 models available).',
      model_count: 2,
    }))
    const onVerify = vi.fn(async (): Promise<ProviderVerifyResponse> => ({
      provider_id: 'prov_or1',
      ok: true,
      message: 'Verified.',
      model_count: 2,
    }))
    const onLoadModels = vi.fn(async () => {})
    const onSaveModelSettings = vi.fn(async () => {})

    const wrapper = mount(ModelsProvidersSettings, {
      global: { stubs: MODELS_STUBS },
      props: {
        providers: SAMPLE_PROVIDERS,
        providerTypes: SAMPLE_PROVIDER_TYPES,
        modelSettings: SAMPLE_SETTINGS,
        modelsCache: {
          prov_or1: {
            source: 'live',
            warning: null,
            models: [
              {
                id: 'openrouter/deepseek/deepseek-v4.1-flash',
                label: 'deepseek/deepseek-v4.1-flash',
                provider_id: 'prov_or1',
                provider_name: 'OpenRouter 1',
              },
              {
                id: 'openrouter/openai/gpt-4o-mini',
                label: 'openai/gpt-4o-mini',
                provider_id: 'prov_or1',
                provider_name: 'OpenRouter 1',
              },
            ],
          },
          prov_or2: {
            source: 'live',
            warning: null,
            models: [
              {
                id: 'openrouter/anthropic/claude-3.5-sonnet',
                label: 'anthropic/claude-3.5-sonnet',
                provider_id: 'prov_or2',
                provider_name: 'OpenRouter 2',
              },
            ],
          },
        },
        loadingModels: false,
        onCreateProvider,
        onSaveKey,
        onDeleteKey,
        onVerifyDraft,
        onVerify,
        onLoadModels,
        onSaveModelSettings,
      },
    })

    // Displays named instances with masked suffixes (no inline raw password inputs)
    expect(wrapper.text()).toContain('OpenRouter 1')
    expect(wrapper.text()).toContain('OpenRouter 2')
    expect(wrapper.text()).toContain('••••4f9a')
    expect(wrapper.find('input[type="password"]').exists()).toBe(false)

    // Open Configure provider modal, pick provider type, name it, verify, and submit
    await wrapper.get('[data-testid="open-configure-provider-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="provider-config-modal"]').exists()).toBe(true)

    await wrapper.get('[data-testid="modal-provider-type-select"]').setValue('gemini')
    await wrapper.get('[data-testid="modal-provider-name-input"]').setValue('Google Dev')
    await wrapper.get('[data-testid="modal-provider-key-input"]').setValue('AIza-test-secret')
    await wrapper.get('[data-testid="modal-provider-verify-btn"]').trigger('click')
    expect(onVerifyDraft).toHaveBeenCalledWith({
      provider_type: 'gemini',
      api_key: 'AIza-test-secret',
      base_url: null,
      custom_headers: null,
    })

    await wrapper.get('form').trigger('submit')
    expect(onCreateProvider).toHaveBeenCalledWith({
      provider_type: 'gemini',
      name: 'Google Dev',
      api_key: 'AIza-test-secret',
      base_url: null,
      custom_headers: null,
    })

    // Searchable dropdown for Active Chat Model filters models and supports custom model IDs
    await wrapper.get('[data-testid="chat-model-select-trigger"]').trigger('click')
    await wrapper.get('[data-testid="chat-model-select-search"]').setValue('openrouter/custom-model')
    await wrapper.get('[data-testid="chat-model-select-custom-option"]').trigger('click')

    // Expand Advanced: Role Overrides & Fallbacks — all model selectors are searchable dropdowns
    await wrapper.get('[data-testid="toggle-advanced-routing"]').trigger('click')
    await wrapper.get('[data-testid="role-override-utility-trigger"]').trigger('click')
    await wrapper.get('[data-testid="role-override-utility-search"]').setValue('gpt-4o-mini')
    const utilityOptions = wrapper.findAll('[data-testid="role-override-utility-dropdown"] [role="option"]')
    expect(utilityOptions).toHaveLength(1)
    await utilityOptions[0]!.trigger('click')

    await wrapper.get('[data-testid="save-model-settings"]').trigger('click')
    expect(onSaveModelSettings).toHaveBeenCalledWith({
      roles: {
        chat: 'openrouter/custom-model',
        utility: 'openrouter/openai/gpt-4o-mini',
        summarization: null,
        memory_extraction: null,
        browser: null,
        vision: null,
        approval_judge: null,
      },
      role_providers: {
        chat: 'prov_or1',
        utility: 'prov_or1',
      },
      fallback_models: ['openrouter/anthropic/claude-3.5-sonnet'],
      fallback_providers: ['prov_or2'],
    })
  })

  it('marks vision-capable models in the model dropdown', async () => {
    const wrapper = mount(ModelsProvidersSettings, {
      global: { stubs: MODELS_STUBS },
      props: {
        providers: SAMPLE_PROVIDERS,
        providerTypes: SAMPLE_PROVIDER_TYPES,
        modelSettings: SAMPLE_SETTINGS,
        modelsCache: {
          prov_or1: {
            source: 'live',
            warning: null,
            models: [
              {
                id: 'openrouter/deepseek/deepseek-v4.1-flash',
                label: 'deepseek/deepseek-v4.1-flash',
                provider_id: 'prov_or1',
                provider_name: 'OpenRouter 1',
                supports_vision: true,
              },
              {
                id: 'openrouter/vendor/text-only',
                label: 'vendor/text-only',
                provider_id: 'prov_or1',
                provider_name: 'OpenRouter 1',
                supports_vision: false,
              },
            ],
          },
        },
        loadingModels: false,
        onCreateProvider: vi.fn(async () => SAMPLE_PROVIDERS[0]!),
        onSaveKey: vi.fn(async () => SAMPLE_PROVIDERS[0]!),
        onDeleteKey: vi.fn(async () => {}),
        onVerifyDraft: vi.fn(async () => ({ ok: true, message: '', model_count: 0 })),
        onVerify: vi.fn(async () => ({ ok: true, message: '', model_count: 0 })),
        onLoadModels: vi.fn(async () => {}),
        onSaveModelSettings: vi.fn(async () => {}),
      },
    })

    await wrapper.get('[data-testid="chat-model-select-trigger"]').trigger('click')
    const options = wrapper.findAll('[data-testid="chat-model-select-dropdown"] [role="option"]')
    const visionOption = options.find((opt) => opt.text().includes('deepseek-v4.1-flash'))
    const textOnlyOption = options.find((opt) => opt.text().includes('vendor/text-only'))
    expect(visionOption?.text()).toContain('vision')
    expect(textOnlyOption?.text()).not.toContain('vision')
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

    expect(
      isComposerBlockedByProvider({ isPaired: true, hasConfiguredProvider: false }),
    ).toBe(true)
    expect(
      isComposerBlockedByProvider({ isPaired: true, hasConfiguredProvider: true }),
    ).toBe(false)
    expect(
      isComposerBlockedByProvider({ isPaired: false, hasConfiguredProvider: false }),
    ).toBe(false)

    const wrapper = mount(FloatingStatusStage, {
      props: {
        layout: 'center',
        visible: true,
        mascotState: 'alert',
        stageText: 'Add an LLM provider in Settings to start chatting.',
        spriteUrl: '/mascot/alert.webp',
        activeTurnId: null,
        actionLabel: 'Configure provider',
      },
    })
    expect(wrapper.text()).toContain('Add an LLM provider in Settings to start chatting.')
    expect(wrapper.get('[data-stage-layout="center"]').attributes('data-stage-compact')).toBe('true')
    await wrapper.get('[data-testid="stage-action-btn"]').trigger('click')
    expect(wrapper.emitted('action')).toHaveLength(1)
  })
})
