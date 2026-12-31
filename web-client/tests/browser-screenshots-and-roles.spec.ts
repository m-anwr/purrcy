import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, ref, watch } from 'vue'
import BackgroundTaskTraceDrawer from '../app/components/BackgroundTaskTraceDrawer.vue'
import ModelsProvidersSettings from '../app/components/ModelsProvidersSettings.vue'
import TurnTraceDrawer from '../app/components/TurnTraceDrawer.vue'
import type {
  BackgroundTaskTraceResponse,
  ModelSettingsResponse,
  ProviderInfo,
  ProviderTypeInfo,
  TurnTraceResponse,
} from '../app/types/generated/types.gen'

const USlideoverStub = defineComponent({
  name: 'USlideover',
  props: {
    open: { type: Boolean, default: false },
    title: { type: String, default: '' },
    description: { type: String, default: '' },
  },
  emits: ['update:open'],
  template: `
    <div v-if="open" data-testid="trace-slideover">
      <h2>{{ title }}</h2>
      <p>{{ description }}</p>
      <slot name="body" />
    </div>
  `,
})

const UBadgeStub = defineComponent({
  name: 'UBadge',
  template: '<span data-testid="badge"><slot /></span>',
})

const UButtonStub = defineComponent({
  name: 'UButton',
  props: {
    loading: { type: Boolean, default: false },
  },
  emits: ['click'],
  template: '<button type="button" @click="$emit(\'click\', $event)"><slot /></button>',
})

const UAlertStub = defineComponent({
  name: 'UAlert',
  props: {
    title: { type: String, default: '' },
    description: { type: String, default: '' },
  },
  template: '<div data-testid="alert"><strong>{{ title }}</strong><span>{{ description }}</span></div>',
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

const TURN_TRACE_WITH_SCREENSHOT: TurnTraceResponse = {
  turn_id: 'turn_ss_1',
  status: 'completed',
  started_at: '2026-12-16T10:00:00Z',
  completed_at: '2026-12-16T10:00:01Z',
  model_provider: 'openai',
  model_id: 'openai/gpt-4o',
  fallback_used: false,
  prompt_tokens: 120,
  completion_tokens: 30,
  latency_ms: 900,
  error_code: null,
  error_message: null,
  memory_trace: null,
  tool_runs: [
    {
      tool_run_id: 'tr_ss_avail',
      ordinal: 1,
      tool_name: 'browser_take_screenshot',
      args_json: '{}',
      approval_status: 'auto',
      approval_id: null,
      exit_code: 0,
      duration_ms: 140,
      output_text: 'Captured viewport JPEG screenshot (1280x720, 42 KB).',
      truncated: false,
      created_at: '2026-12-16T10:00:00.500Z',
      browser_meta: {
        redacted_url: 'https://github.com/org/repo',
        page_title: 'Repo · GitHub',
        action_label: 'Capturing screenshot of github.com…',
      },
      screenshot: {
        path_id: 'tr_ss_avail',
        width: 1280,
        height: 720,
        byte_size: 43008,
        available: true,
      },
    },
    {
      tool_run_id: 'tr_ss_expired',
      ordinal: 2,
      tool_name: 'browser_take_screenshot',
      args_json: '{}',
      approval_status: 'auto',
      approval_id: null,
      exit_code: 0,
      duration_ms: 110,
      output_text: 'Captured viewport JPEG screenshot (1280x720, 40 KB).',
      truncated: false,
      created_at: '2026-12-16T10:00:00.800Z',
      browser_meta: {
        redacted_url: 'https://example.com/old',
        page_title: 'Old Page',
        action_label: 'Capturing screenshot of example.com…',
      },
      screenshot: {
        path_id: 'tr_ss_expired',
        width: 1280,
        height: 720,
        byte_size: 40960,
        available: false,
      },
    },
  ],
}

const BG_TRACE_WITH_SCREENSHOT: BackgroundTaskTraceResponse = {
  task_id: 'bg_ss_1',
  kind: 'agent',
  title: 'Inspect chart visually',
  status: 'completed',
  origin_turn_id: 'turn_origin_1',
  brief_or_command: 'Take a screenshot of the dashboard',
  working_dir: null,
  timeout_seconds: null,
  model_used: 'anthropic/claude-sonnet-4-20250514',
  progress_preview: 'Capturing screenshot of example.com…',
  result_summary: 'Chart inspected.',
  output_text: 'Chart inspected.',
  exit_code: 0,
  error_message: null,
  created_at: '2026-12-16T10:00:00Z',
  started_at: '2026-12-16T10:00:00Z',
  completed_at: '2026-12-16T10:00:02Z',
  tool_runs: [
    {
      tool_run_id: 'tr_bg_ss_1',
      ordinal: 1,
      tool_name: 'browser_take_screenshot',
      args_json: '{}',
      approval_status: 'auto',
      approval_id: null,
      exit_code: 0,
      duration_ms: 120,
      output_text: 'Captured viewport JPEG screenshot.',
      truncated: false,
      created_at: '2026-12-16T10:00:01Z',
      browser_meta: {
        redacted_url: 'https://example.com/chart',
        page_title: 'Chart',
        action_label: 'Capturing screenshot of example.com…',
      },
      screenshot: {
        path_id: 'tr_bg_ss_1',
        width: 1280,
        height: 720,
        byte_size: 32000,
        available: true,
      },
    },
  ],
}

describe('Browser & Vision role pickers in ModelsProvidersSettings', () => {
  it('exposes optional browser and vision pickers under Advanced Role Overrides & saves them', async () => {
    const providers: ProviderInfo[] = [
      {
        id: 'prov_openai',
        provider_type: 'openai',
        name: 'OpenAI',
        requires_api_key: true,
        configured: true,
        masked_suffix: '1234',
        base_url: null,
      },
    ]
    const providerTypes: ProviderTypeInfo[] = [
      { id: 'openai', name: 'OpenAI', requires_api_key: true, default_base_url: null },
    ]
    const modelSettings: ModelSettingsResponse = {
      roles: {
        chat: 'openai/gpt-4o-mini',
        utility: null,
        summarization: null,
        memory_extraction: null,
        browser: 'openai/gpt-4o',
        vision: 'openai/gpt-4o',
      },
      role_providers: {
        chat: 'prov_openai',
        browser: 'prov_openai',
        vision: 'prov_openai',
      },
      effective_roles: {
        chat: 'openai/gpt-4o-mini',
        utility: 'openai/gpt-4o-mini',
        summarization: 'openai/gpt-4o-mini',
        memory_extraction: 'openai/gpt-4o-mini',
        browser: 'openai/gpt-4o',
        vision: 'openai/gpt-4o',
      },
      fallback_models: [],
      fallback_providers: [],
      updated_at: null,
    }
    const onSaveModelSettings = vi.fn().mockResolvedValue(undefined)

    const wrapper = mount(ModelsProvidersSettings, {
      global: {
        stubs: {
          UButton: UButtonStub,
          UBadge: UBadgeStub,
          UAlert: UAlertStub,
          UCard: UCardStub,
          UCollapsible: UCollapsibleStub,
          USelect: USelectStub,
        },
      },
      props: {
        providers,
        providerTypes,
        modelSettings,
        modelsCache: {
          prov_openai: {
            source: 'registry',
            models: [
              { id: 'openai/gpt-4o-mini', label: 'GPT-4o Mini', provider_id: 'prov_openai' },
              { id: 'openai/gpt-4o', label: 'GPT-4o', provider_id: 'prov_openai' },
            ],
            warning: null,
          },
        },
        loadingModels: false,
        onCreateProvider: vi.fn(),
        onSaveKey: vi.fn(),
        onDeleteKey: vi.fn(),
        onVerifyDraft: vi.fn(),
        onVerify: vi.fn(),
        onLoadModels: vi.fn(),
        onSaveModelSettings,
      },
    })

    await wrapper.find('[data-testid="toggle-advanced-routing"]').trigger('click')
    expect(wrapper.find('[data-testid="role-override-browser"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="role-override-vision"]').exists()).toBe(true)

    await wrapper.find('[data-testid="save-model-settings"]').trigger('click')
    await flushPromises()

    expect(onSaveModelSettings).toHaveBeenCalledTimes(1)
    const saved = onSaveModelSettings.mock.calls[0]?.[0]
    expect(saved.roles.browser).toBe('openai/gpt-4o')
    expect(saved.roles.vision).toBe('openai/gpt-4o')
    expect(saved.role_providers.browser).toBe('prov_openai')
    expect(saved.role_providers.vision).toBe('prov_openai')
  })
})

describe('Lazy authenticated Blob screenshot previews in Trace Drawers', () => {
  let createObjectURLSpy: ReturnType<typeof vi.spyOn>
  let revokeObjectURLSpy: ReturnType<typeof vi.spyOn>
  let blobCounter = 0

  beforeEach(() => {
    blobCounter = 0
    createObjectURLSpy = vi.spyOn(URL, 'createObjectURL').mockImplementation(() => {
      blobCounter += 1
      return `blob:mock-${blobCounter}`
    })
    revokeObjectURLSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  })

  afterEach(() => {
    createObjectURLSpy.mockRestore()
    revokeObjectURLSpy.mockRestore()
  })

  it('shows camera badge, lazy-fetches only on expand, opens lightbox, shows expired placeholder, and revokes Object URLs on close', async () => {
    const fetchTrace = vi.fn().mockResolvedValue(TURN_TRACE_WITH_SCREENSHOT)
    const fetchScreenshot = vi.fn().mockResolvedValue({
      status: 'ok' as const,
      blob: new Blob(['fake-jpeg'], { type: 'image/jpeg' }),
    })

    const wrapper = mount(TurnTraceDrawer, {
      props: {
        open: true,
        turnId: 'turn_ss_1',
        fetchTrace,
        fetchScreenshot,
      },
      global: {
        stubs: {
          USlideover: USlideoverStub,
          UBadge: UBadgeStub,
          UButton: UButtonStub,
          UAlert: UAlertStub,
          Teleport: true,
        },
      },
    })

    await flushPromises()

    // Camera badges shown on collapsed rows, and NO screenshot fetch yet
    const badges = wrapper.findAll('[data-testid="tool-run-screenshot-badge"]')
    expect(badges).toHaveLength(2)
    expect(fetchScreenshot).not.toHaveBeenCalled()

    // Expand first row (available=true) -> lazy fetches Blob and creates Object URL
    const toggles = wrapper.findAll('[data-testid="tool-run-toggle"]')
    await toggles[0]!.trigger('click')
    await flushPromises()

    expect(fetchScreenshot).toHaveBeenCalledTimes(1)
    expect(fetchScreenshot).toHaveBeenCalledWith('tr_ss_avail')
    expect(createObjectURLSpy).toHaveBeenCalledTimes(1)

    const thumb = wrapper.find('[data-testid="tool-run-screenshot-thumb"]')
    expect(thumb.exists()).toBe(true)
    expect(thumb.attributes('src')).toBe('blob:mock-1')

    // Click thumbnail -> opens full-size lightbox
    await wrapper.find('[data-testid="tool-run-screenshot-thumb-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="image-lightbox"]').exists()).toBe(true)
    await wrapper.find('[data-testid="image-lightbox-close"]').trigger('click')
    expect(wrapper.find('[data-testid="image-lightbox"]').exists()).toBe(false)

    // Expand second row (available=false) -> shows muted "Screenshot expired" placeholder without fetching
    await toggles[1]!.trigger('click')
    await flushPromises()
    expect(fetchScreenshot).toHaveBeenCalledTimes(1)
    const expired = wrapper.find('[data-testid="tool-run-screenshot-expired"]')
    expect(expired.exists()).toBe(true)
    expect(expired.text()).toContain('Screenshot expired')

    // Close drawer -> revokes all Object URLs
    await wrapper.setProps({ open: false })
    await flushPromises()
    expect(revokeObjectURLSpy).toHaveBeenCalledWith('blob:mock-1')
  })

  it('lazy-fetches in BackgroundTaskTraceDrawer and revokes Object URLs on unmount', async () => {
    const fetchTrace = vi.fn().mockResolvedValue(BG_TRACE_WITH_SCREENSHOT)
    const fetchScreenshot = vi.fn().mockResolvedValue({
      status: 'ok' as const,
      blob: new Blob(['fake-jpeg'], { type: 'image/jpeg' }),
    })

    const wrapper = mount(BackgroundTaskTraceDrawer, {
      props: {
        open: true,
        taskId: 'bg_ss_1',
        fetchTrace,
        fetchScreenshot,
      },
      global: {
        stubs: {
          USlideover: USlideoverStub,
          UBadge: UBadgeStub,
          UButton: UButtonStub,
          UAlert: UAlertStub,
          Teleport: true,
        },
      },
    })

    await flushPromises()
    expect(wrapper.find('[data-testid="tool-run-screenshot-badge"]').exists()).toBe(true)
    expect(fetchScreenshot).not.toHaveBeenCalled()

    await wrapper.find('[data-testid="bg-tool-run-toggle"]').trigger('click')
    await flushPromises()
    expect(fetchScreenshot).toHaveBeenCalledWith('tr_bg_ss_1')
    expect(wrapper.find('[data-testid="tool-run-screenshot-thumb"]').attributes('src')).toBe(
      'blob:mock-1',
    )

    wrapper.unmount()
    expect(revokeObjectURLSpy).toHaveBeenCalledWith('blob:mock-1')
  })
})
