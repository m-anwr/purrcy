import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, defineComponent, h, ref, watch } from 'vue'
import SettingsDrawer from '../app/components/SettingsDrawer.vue'
import type { DiagnosticsResponse } from '../app/types/generated/types.gen'

// The drawer is a presentational shell: it must never create, close or message the
// WebSocket. The socket lives in pages/index.vue via useTimeline. These tests mount
// the drawer with the Nuxt composables mocked and assert that opening, switching
// tabs and closing produce zero socket activity, while the Host URL update path
// still migrates tokens (which is what triggers the reconnect in the real app).

const SAMPLE_DIAGNOSTICS: DiagnosticsResponse = {
  status: 'ok',
  version: '0.1.0',
  protocol_version: 1,
  uptime_seconds: 42,
  tunnel: {
    provider: 'cloudflared_quick',
    status: 'ready',
    ready: true,
    public_url: 'https://old-cat.trycloudflare.com',
    startup_latency_ms: 1200,
    restart_count: 0,
    error: null,
  },
  sqlite: { ready: true, schema_version: 2, error: null },
  qdrant: { ready: true, error: null },
  embedder: {
    ready: true,
    provider: 'fastembed',
    model_name: 'BAAI/bge-small-en-v1.5',
    dimension: 384,
    error: null,
  },
  secret_store: { backend: 'keyring', ready: true, error: null },
  model: { active_provider: 'openai', active_model: 'gpt-4o-mini', has_configured_provider: true },
  memory_queue: { extraction_queue_depth: 0, summarization_pending: false },
  browser: null,
}

const OLD_HOST = 'https://old-cat.trycloudflare.com'
const NEW_HOST = 'https://new-cat.trycloudflare.com'

const UTabsStub = defineComponent({
  name: 'UTabs',
  props: {
    items: { type: Array as () => Array<{ label: string, value: string, slot: string }>, default: () => [] },
    modelValue: { type: [String, Number], default: '0' },
    unmountOnHide: { type: Boolean, default: true },
    content: { type: Boolean, default: true },
  },
  emits: ['update:modelValue'],
  setup(props, { emit, slots }) {
    return () =>
      h('div', [
        h(
          'div',
          { role: 'tablist' },
          props.items.map((item) =>
            h(
              'button',
              {
                role: 'tab',
                type: 'button',
                'data-testid': `settings-tab-${item.value}`,
                'aria-selected': String(props.modelValue === item.value),
                onClick: () => emit('update:modelValue', item.value),
              },
              item.label,
            ),
          ),
        ),
        props.content
          ? props.items.map((item) => {
              const active = props.modelValue === item.value
              return h(
                'div',
                {
                  role: 'tabpanel',
                  'data-testid': `settings-panel-${item.value}`,
                  style: !props.unmountOnHide && !active ? 'display:none' : undefined,
                },
                slots[item.slot]?.(),
              )
            })
          : null,
      ])
  },
})

const URadioGroupStub = defineComponent({
  name: 'URadioGroup',
  props: {
    items: { type: Array as () => Array<{ label: string, value: string }>, default: () => [] },
    modelValue: { type: String, default: '' },
    legend: { type: String, default: '' },
  },
  emits: ['update:modelValue'],
  setup(props, { emit }) {
    return () =>
      h(
        'fieldset',
        { 'data-testid': `radiogroup-${props.legend}` },
        props.items.map((item) =>
          h(
            'button',
            {
              type: 'button',
              role: 'radio',
              'aria-checked': String(props.modelValue === item.value),
              'data-testid': `radio-${item.value}`,
              onClick: () => emit('update:modelValue', item.value),
            },
            item.label,
          ),
        ),
      )
  },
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

const UButtonStub = defineComponent({
  name: 'UButton',
  props: { disabled: { type: Boolean, default: false }, loading: { type: Boolean, default: false } },
  emits: ['click'],
  template: '<button type="button" :disabled="disabled || loading" @click="$emit(\'click\', $event)"><slot /></button>',
})

const UBadgeStub = defineComponent({ name: 'UBadge', template: '<span><slot /></span>' })
const UAlertStub = defineComponent({
  name: 'UAlert',
  props: { description: { type: String, default: '' } },
  template: '<div role="alert">{{ description }}</div>',
})
const UInputStub = defineComponent({
  name: 'UInput',
  props: { modelValue: { type: String, default: '' } },
  emits: ['update:modelValue'],
  template: '<input :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />',
})
const USelectStub = defineComponent({
  name: 'USelect',
  props: { modelValue: { type: String, default: '' }, items: { type: Array, default: () => [] } },
  emits: ['update:modelValue'],
  template: '<select :value="modelValue" @change="$emit(\'update:modelValue\', $event.target.value)"><option v-for="i in items" :key="i.value" :value="i.value">{{ i.label }}</option></select>',
})
const USlideoverStub = defineComponent({
  name: 'USlideover',
  props: { open: { type: Boolean, default: false }, title: { type: String, default: '' } },
  emits: ['update:open'],
  template: '<div v-if="open" data-testid="settings-slideover"><h2>{{ title }}</h2><slot name="body" /></div>',
})

const ModelsChildStub = defineComponent({
  name: 'ModelsProvidersSettings',
  template: '<div data-testid="models-child">Models &amp; Providers child</div>',
})
const MemoryChildStub = defineComponent({
  name: 'MemorySettings',
  template: '<div data-testid="memory-child">Memory child</div>',
})
const DevicesChildStub = defineComponent({
  name: 'DevicesHostSettings',
  props: {
    onUpdateHostUrl: { type: Function, required: true },
    onDisconnectHost: { type: Function, required: true },
  },
  template:
    '<div data-testid="devices-child">'
    + '<button type="button" data-testid="trigger-update-host-url" @click="onUpdateHostUrl(\'https://new-cat.trycloudflare.com\')">Update</button>'
    + '<button type="button" data-testid="trigger-disconnect" @click="onDisconnectHost()">Disconnect</button>'
    + '</div>',
})
const ExtensionsChildStub = defineComponent({
  name: 'ExtensionsSettings',
  template: '<div data-testid="extensions-child">Extensions child</div>',
})

function json(payload: unknown): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('SettingsDrawer shell', () => {
  let migrateHostUrl: ReturnType<typeof vi.fn>
  let disconnectHost: ReturnType<typeof vi.fn>
  let setTheme: ReturnType<typeof vi.fn>
  let setAppMode: ReturnType<typeof vi.fn>
  let setStageLayout: ReturnType<typeof vi.fn>
  let WebSocketSpy: ReturnType<typeof vi.fn>

  beforeEach(() => {
    migrateHostUrl = vi.fn()
    disconnectHost = vi.fn()
    setTheme = vi.fn()
    setAppMode = vi.fn()
    setStageLayout = vi.fn()
    WebSocketSpy = vi.fn()

    const authorizedFetch = vi.fn(async (_host: string, path: string) => {
      if (path === '/api/diagnostics') return json(SAMPLE_DIAGNOSTICS)
      if (path === '/api/memory/rolling-summary') return json({ summary_text: '', chunk_count: 0, updated_at: null })
      if (path.startsWith('/api/memory')) return json({ entries: [] })
      if (path === '/api/extensions') return json({ skills: [], mcp_servers: [] })
      return json({})
    })

    const client = {
      authorizedFetch,
      listDevices: vi.fn(async () => []),
      revokeDevice: vi.fn(async () => {}),
      pruneRevokedDevices: vi.fn(async () => {}),
      getTokens: vi.fn(() => ({
        deviceId: 'dev-123',
        deviceName: 'Linux Laptop',
        accessToken: 'jwt-access-1',
        refreshToken: 'refresh-tok-1',
        expiresAt: Date.now() + 900_000,
      })),
      migrateHostUrl,
    }

    vi.stubGlobal('ref', ref)
    vi.stubGlobal('computed', computed)
    vi.stubGlobal('watch', watch)
    vi.stubGlobal('WebSocket', WebSocketSpy)
    vi.stubGlobal('useNuxtApp', () => ({ $pwa: { showInstallPrompt: false, isPWAInstalled: false } }))
    vi.stubGlobal('useAuth', () => ({
      client,
      activeHostUrl: ref(OLD_HOST),
      pairedDevice: ref({ deviceId: 'dev-123', deviceName: 'Linux Laptop', accessToken: 'jwt-access-1', refreshToken: 'refresh-tok-1', expiresAt: Date.now() + 900_000 }),
      disconnectHost,
    }))
    vi.stubGlobal('useProviders', () => ({
      providers: ref([]),
      providerTypes: ref([]),
      modelSettings: ref(null),
      modelsCache: ref({}),
      loadingModels: ref(false),
      refreshAll: vi.fn(async () => {}),
      loadModels: vi.fn(async () => {}),
      loadAllConfiguredModels: vi.fn(async () => {}),
      createProvider: vi.fn(),
      saveKey: vi.fn(),
      deleteKey: vi.fn(),
      verifyDraft: vi.fn(),
      verify: vi.fn(),
      saveModelSettings: vi.fn(),
    }))
    vi.stubGlobal('useThemeMode', () => ({
      preference: computed(() => 'system'),
      systemTheme: ref('light'),
      options: [
        { id: 'system', label: 'System', description: '' },
        { id: 'light', label: 'Light', description: '' },
        { id: 'dark', label: 'Dark', description: '' },
      ],
      setTheme,
    }))
    vi.stubGlobal('useAppMode', () => ({
      mode: ref('companion'),
      options: [
        { id: 'companion', label: 'Companion Mode', description: '' },
        { id: 'chat', label: 'Chat Mode', description: '' },
      ],
      setMode: setAppMode,
    }))
    vi.stubGlobal('useStageLayout', () => ({
      layout: ref('center'),
      options: [
        { id: 'center', label: 'Peeking Center Stage', description: '' },
        { id: 'dock', label: 'Companion Shelf Dock', description: '' },
        { id: 'pill', label: 'Anchored Floating Pill', description: '' },
      ],
      setStageLayout,
    }))

    // Update Host URL validation hits global fetch for /api/health + /api/diagnostics.
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/api/health')) return json({ status: 'ok', version: '0.1.0', protocol_version: 1 })
      if (url.endsWith('/api/diagnostics')) return json(SAMPLE_DIAGNOSTICS)
      return json({})
    }))
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  const STUBS = {
    USlideover: USlideoverStub,
    UTabs: UTabsStub,
    URadioGroup: URadioGroupStub,
    UCard: UCardStub,
    UCollapsible: UCollapsibleStub,
    UButton: UButtonStub,
    UBadge: UBadgeStub,
    UAlert: UAlertStub,
    UInput: UInputStub,
    USelect: USelectStub,
    ModelsProvidersSettings: ModelsChildStub,
    MemorySettings: MemoryChildStub,
    DevicesHostSettings: DevicesChildStub,
    ExtensionsSettings: ExtensionsChildStub,
  }

  function mountDrawer(tab = 'appearance') {
    return mount(SettingsDrawer, {
      props: { open: true, tab },
      global: { stubs: STUBS },
    })
  }

  it('opens on the requested tab and never touches the WebSocket', async () => {
    const wrapper = mountDrawer('appearance')
    await flushPromises()

    expect(wrapper.find('[data-testid="settings-slideover"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="settings-tab-appearance"]').attributes('aria-selected')).toBe('true')
    expect(WebSocketSpy).not.toHaveBeenCalled()
  })

  it('keeps every tab panel mounted when switching tabs (no unmount, no socket activity)', async () => {
    const wrapper = mount(SettingsDrawer, {
      props: { open: true, tab: 'appearance' },
      global: { stubs: STUBS },
    })
    await flushPromises()

    // All five children stay mounted even while hidden (unmount-on-hide=false).
    expect(wrapper.find('[data-testid="models-child"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="memory-child"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="devices-child"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="extensions-child"]').exists()).toBe(true)

    for (const tab of ['models', 'memory', 'devices', 'extensions', 'appearance']) {
      await wrapper.get(`[data-testid="settings-tab-${tab}"]`).trigger('click')
      await flushPromises()
      expect(wrapper.emitted('update:tab')?.at(-1)).toEqual([tab])
      expect(wrapper.find('[data-testid="models-child"]').exists()).toBe(true)
      expect(wrapper.find('[data-testid="memory-child"]').exists()).toBe(true)
      expect(wrapper.find('[data-testid="devices-child"]').exists()).toBe(true)
      expect(wrapper.find('[data-testid="extensions-child"]').exists()).toBe(true)
    }

    expect(WebSocketSpy).not.toHaveBeenCalled()
  })

  it('closing and reopening the drawer creates no socket activity', async () => {
    const wrapper = mount(SettingsDrawer, {
      props: { open: true, tab: 'appearance' },
      global: { stubs: STUBS },
    })
    await flushPromises()

    await wrapper.setProps({ open: false })
    await flushPromises()
    expect(wrapper.find('[data-testid="settings-slideover"]').exists()).toBe(false)

    await wrapper.setProps({ open: true })
    await flushPromises()
    expect(wrapper.find('[data-testid="settings-slideover"]').exists()).toBe(true)

    expect(WebSocketSpy).not.toHaveBeenCalled()
  })

  it('Update Host URL still migrates tokens (the reconnect trigger) without socket calls', async () => {
    const wrapper = mount(SettingsDrawer, {
      props: { open: true, tab: 'devices' },
      global: { stubs: STUBS },
    })
    await flushPromises()

    await wrapper.get('[data-testid="trigger-update-host-url"]').trigger('click')
    await flushPromises()

    expect(migrateHostUrl).toHaveBeenCalledWith(OLD_HOST, NEW_HOST, undefined)
    expect(WebSocketSpy).not.toHaveBeenCalled()
  })

  it('Disconnect closes the drawer and calls disconnectHost', async () => {
    const wrapper = mount(SettingsDrawer, {
      props: { open: true, tab: 'devices' },
      global: { stubs: STUBS },
    })
    await flushPromises()

    await wrapper.get('[data-testid="trigger-disconnect"]').trigger('click')
    await flushPromises()

    expect(disconnectHost).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('update:open')?.at(-1)).toEqual([false])
    expect(WebSocketSpy).not.toHaveBeenCalled()
  })

  it('per-device radio groups call the existing setters', async () => {
    const wrapper = mount(SettingsDrawer, {
      props: { open: true, tab: 'appearance' },
      global: { stubs: STUBS },
    })
    await flushPromises()

    await wrapper.get('[data-testid="radio-dark"]').trigger('click')
    expect(setTheme).toHaveBeenCalledWith('dark')

    await wrapper.get('[data-testid="radio-chat"]').trigger('click')
    expect(setAppMode).toHaveBeenCalledWith('chat')

    await wrapper.get('[data-testid="radio-dock"]').trigger('click')
    expect(setStageLayout).toHaveBeenCalledWith('dock')

    expect(WebSocketSpy).not.toHaveBeenCalled()
  })
})