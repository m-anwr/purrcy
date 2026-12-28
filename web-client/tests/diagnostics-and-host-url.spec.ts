import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { defineComponent, h, ref, watch } from 'vue'
import DevicesHostSettings from '../app/components/DevicesHostSettings.vue'
import type { DiagnosticsResponse } from '../app/types/generated/types.gen'
import { AuthClient } from '../app/utils/authClient'
import { fetchDiagnostics, updateHostUrlWithValidation } from '../app/utils/diagnosticsClient'

const UButtonStub = defineComponent({
  name: 'UButton',
  props: {
    type: { type: String, default: 'button' },
    loading: { type: Boolean, default: false },
    disabled: { type: Boolean, default: false },
  },
  emits: ['click'],
  template:
    '<button :type="type" :disabled="disabled || loading" @click="$emit(\'click\', $event)"><slot /></button>',
})

const UBadgeStub = defineComponent({
  name: 'UBadge',
  template: '<span><slot /></span>',
})

const UAlertStub = defineComponent({
  name: 'UAlert',
  props: {
    description: { type: String, default: '' },
  },
  template: '<div role="alert">{{ description }}</div>',
})

const UInputStub = defineComponent({
  name: 'UInput',
  props: {
    modelValue: { type: String, default: '' },
  },
  emits: ['update:modelValue'],
  template:
    '<input :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />',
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

function createMemoryStorage(): Storage {
  const store = new Map<string, string>()
  return {
    get length() {
      return store.size
    },
    clear: () => store.clear(),
    getItem: (key: string) => store.get(key) ?? null,
    key: (index: number) => Array.from(store.keys())[index] ?? null,
    removeItem: (key: string) => {
      store.delete(key)
    },
    setItem: (key: string, value: string) => {
      store.set(key, value)
    },
  }
}

const SAMPLE_DIAGNOSTICS: DiagnosticsResponse = {
  status: 'ok',
  version: '0.1.0',
  protocol_version: 1,
  uptime_seconds: 42,
  ingress: {
    bind_host: '127.0.0.1',
    bind_port: 8787,
    public_url: null,
    tailscale_status: 'funneling',
    tailscale_dns_name: 'mybox.tailnet.ts.net',
    endpoints: [
      {
        url: 'https://mybox.tailnet.ts.net',
        label: 'Tailscale Funnel (public)',
        source: 'tailscale_funnel',
        scope: 'public',
      },
      {
        url: 'http://127.0.0.1:8787',
        label: 'Localhost (this machine only)',
        source: 'local',
        scope: 'local',
      },
    ],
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
  model: {
    active_provider: 'openai',
    active_model: 'gpt-4o-mini',
    has_configured_provider: true,
  },
  memory_queue: {
    extraction_queue_depth: 0,
    summarization_pending: false,
  },
  browser: {
    status: 'not_installed',
    channel: 'chromium',
    install_hint: "Run 'purrcy browser install' to install @playwright/mcp and Chromium.",
    active_lease_owner: null,
    allowed_origins: ['https://docs.python.org'],
    blocked_origins: ['https://blocked.example'],
  },
}

function seedPairedClient(fetchFn: typeof fetch): AuthClient {
  const storage = createMemoryStorage()
  const client = new AuthClient({ storage, fetchFn })
  client.saveTokens('https://old-cat.trycloudflare.com', {
    device_id: 'dev-123',
    device_name: 'Linux Laptop',
    access_token: 'jwt-access-1',
    refresh_token: 'refresh-tok-1',
    token_type: 'Bearer',
    expires_in: 900,
  })
  return client
}

describe('diagnosticsClient and Quick Tunnel Update Host URL flow', () => {
  it('fetches live GET /api/diagnostics via authorizedFetch', async () => {
    const fetchFn = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(JSON.stringify(SAMPLE_DIAGNOSTICS), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    const client = seedPairedClient(fetchFn)

    const diag = await fetchDiagnostics(
      (host, path, init) => client.authorizedFetch(host, path, init),
      'https://old-cat.trycloudflare.com',
    )

    expect(diag.status).toBe('ok')
    expect(diag.ingress.tailscale_status).toBe('funneling')
    expect(diag.ingress.endpoints[0]?.url).toBe('https://mybox.tailnet.ts.net')
    expect(fetchFn).toHaveBeenCalledWith(
      'https://old-cat.trycloudflare.com/api/diagnostics',
      expect.objectContaining({
        headers: expect.any(Headers),
      }),
    )
  })

  it('validates GET /api/health and authenticated GET /api/diagnostics before migrating tokens', async () => {
    const calls: string[] = []
    const fetchFn = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input)
      calls.push(url)
      if (url === 'https://new-cat.trycloudflare.com/api/health') {
        return new Response(
          JSON.stringify({ status: 'ok', version: '0.1.0', protocol_version: 1 }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url === 'https://new-cat.trycloudflare.com/api/diagnostics') {
        return new Response(JSON.stringify(SAMPLE_DIAGNOSTICS), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return new Response('Not found', { status: 404 })
    })

    const client = seedPairedClient(fetchFn)
    const result = await updateHostUrlWithValidation({
      client,
      currentHostUrl: 'https://old-cat.trycloudflare.com',
      nextHostUrl: 'https://new-cat.trycloudflare.com/',
      fetchFn,
    })

    expect(result.ok).toBe(true)
    if (result.ok) {
      expect(result.hostUrl).toBe('https://new-cat.trycloudflare.com')
      expect(result.diagnostics.ingress.tailscale_status).toBe('funneling')
    }
    expect(calls).toEqual([
      'https://new-cat.trycloudflare.com/api/health',
      'https://new-cat.trycloudflare.com/api/diagnostics',
    ])

    // Tokens migrated cleanly without re-pairing
    expect(client.getActiveHostUrl()).toBe('https://new-cat.trycloudflare.com')
    expect(client.getTokens('https://old-cat.trycloudflare.com')).toBeNull()
    const migrated = client.getTokens('https://new-cat.trycloudflare.com')
    expect(migrated?.deviceId).toBe('dev-123')
    expect(migrated?.accessToken).toBe('jwt-access-1')
    expect(migrated?.refreshToken).toBe('refresh-tok-1')
  })

  it('rejects unreachable or unauthorized new Host URL without clobbering existing tokens', async () => {
    const fetchFn = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input)
      if (url.endsWith('/api/health')) {
        return new Response(
          JSON.stringify({ status: 'ok', version: '0.1.0', protocol_version: 1 }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify({ detail: 'Unauthorized' }), { status: 401 })
    })

    const client = seedPairedClient(fetchFn)
    const result = await updateHostUrlWithValidation({
      client,
      currentHostUrl: 'https://old-cat.trycloudflare.com',
      nextHostUrl: 'https://wrong-host.trycloudflare.com',
      fetchFn,
    })

    expect(result.ok).toBe(false)
    // Existing tokens remain intact
    expect(client.getActiveHostUrl()).toBe('https://old-cat.trycloudflare.com')
    expect(client.getTokens('https://old-cat.trycloudflare.com')?.deviceId).toBe('dev-123')
    expect(client.getTokens('https://wrong-host.trycloudflare.com')).toBeNull()
  })
})

describe('DevicesHostSettings component', () => {
  it('renders live diagnostics readouts, submits Update Host URL, and triggers Disconnect', async () => {
    const onUpdateHostUrl = vi.fn().mockResolvedValue({ ok: true })
    const onDisconnectHost = vi.fn()
    const wrapper = mount(DevicesHostSettings, {
      props: {
        activeHostUrl: 'https://old-cat.trycloudflare.com',
        currentDeviceId: 'dev-123',
        diagnostics: SAMPLE_DIAGNOSTICS,
        loadingDiagnostics: false,
        diagnosticsError: null,
        devices: [
          {
            device_id: 'dev-123',
            device_name: 'Linux Laptop',
            created_at: '2026-12-14T10:00:00Z',
            last_seen_at: '2026-12-14T18:00:00Z',
            revoked_at: null,
          },
        ],
        loadingDevices: false,
        revokingId: null,
        devicesError: null,
        onRefresh: vi.fn(),
        onRevokeDevice: vi.fn(),
        onUpdateHostUrl,
        onDisconnectHost,
      },
      global: {
        stubs: {
          UButton: UButtonStub,
          UBadge: UBadgeStub,
          UAlert: UAlertStub,
          UInput: UInputStub,
          UCard: UCardStub,
          UCollapsible: UCollapsibleStub,
        },
      },
    })

    expect(wrapper.text()).toContain('Healthy')
    expect(wrapper.text()).toContain('Tailscale: funneling')
    expect(wrapper.text()).toContain('https://mybox.tailnet.ts.net')
    expect(wrapper.text()).toContain('SQLite v2')
    expect(wrapper.text()).toContain('BAAI/bge-small-en-v1.5')
    expect(wrapper.text()).toContain('gpt-4o-mini')
    expect(wrapper.text()).toContain('keyring')

    // Open Update Host URL form and submit a new URL
    const updateBtn = wrapper
      .findAll('button')
      .find((b) => b.text().includes('Update Host URL'))
    expect(updateBtn).toBeDefined()
    await updateBtn!.trigger('click')

    const input = wrapper.find('input')
    await input.setValue('https://rotated-cat.trycloudflare.com')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(onUpdateHostUrl).toHaveBeenCalledWith('https://rotated-cat.trycloudflare.com')
    expect(wrapper.text()).toContain('Host Node URL updated and reconnected.')

    // Trigger Disconnect / Switch Host Node
    const disconnectBtn = wrapper
      .findAll('button')
      .find((b) => b.text().includes('Disconnect / Switch Host Node'))
    expect(disconnectBtn).toBeDefined()
    await disconnectBtn!.trigger('click')
    expect(onDisconnectHost).toHaveBeenCalledTimes(1)
  })

  it('tucks revoked devices into a collapsed disclosure and triggers Clear revoked', async () => {
    const onPruneRevoked = vi.fn().mockResolvedValue(undefined)
    const wrapper = mount(DevicesHostSettings, {
      props: {
        activeHostUrl: 'https://old-cat.trycloudflare.com',
        currentDeviceId: 'dev-active',
        diagnostics: SAMPLE_DIAGNOSTICS,
        loadingDiagnostics: false,
        diagnosticsError: null,
        devices: [
          {
            device_id: 'dev-active',
            device_name: 'Linux Laptop',
            created_at: '2026-12-14T10:00:00Z',
            last_seen_at: '2026-12-14T18:00:00Z',
            revoked_at: null,
          },
          {
            device_id: 'dev-old-1',
            device_name: 'Old Phone',
            created_at: '2026-12-10T10:00:00Z',
            last_seen_at: '2026-12-11T10:00:00Z',
            revoked_at: '2026-12-12T10:00:00Z',
          },
          {
            device_id: 'dev-old-2',
            device_name: 'Old Tablet',
            created_at: '2026-12-09T10:00:00Z',
            last_seen_at: '2026-12-10T10:00:00Z',
            revoked_at: '2026-12-12T11:00:00Z',
          },
        ],
        loadingDevices: false,
        revokingId: null,
        pruningRevoked: false,
        devicesError: null,
        onRefresh: vi.fn(),
        onRevokeDevice: vi.fn(),
        onPruneRevoked,
        onUpdateHostUrl: vi.fn().mockResolvedValue({ ok: true }),
        onDisconnectHost: vi.fn(),
      },
      global: {
        stubs: {
          UButton: UButtonStub,
          UBadge: UBadgeStub,
          UAlert: UAlertStub,
          UInput: UInputStub,
          UCard: UCardStub,
          UCollapsible: UCollapsibleStub,
        },
      },
    })

    // Revoked devices live in a collapsed UCollapsible; expand it to reach Clear revoked.
    const disclosure = wrapper.find('[data-testid="revoked-devices-disclosure"]')
    expect(disclosure.exists()).toBe(true)
    const trigger = disclosure
      .findAll('button')
      .find((b) => b.text().includes('Revoked devices (2)'))
    expect(trigger).toBeDefined()
    expect(disclosure.findAll('button').some((b) => b.text().includes('Clear revoked'))).toBe(false)

    await trigger!.trigger('click')
    const clearBtn = disclosure
      .findAll('button')
      .find((b) => b.text().includes('Clear revoked'))
    expect(clearBtn).toBeDefined()
    await clearBtn!.trigger('click')
    expect(onPruneRevoked).toHaveBeenCalledTimes(1)
  })

  it('renders Browser Automation diagnostics card with status, channel, install hint, and origin policy disclosure', async () => {
    const wrapper = mount(DevicesHostSettings, {
      props: {
        activeHostUrl: 'https://old-cat.trycloudflare.com',
        currentDeviceId: 'dev-active',
        diagnostics: SAMPLE_DIAGNOSTICS,
        loadingDiagnostics: false,
        diagnosticsError: null,
        devices: [],
        loadingDevices: false,
        revokingId: null,
        devicesError: null,
        onRefresh: vi.fn(),
        onRevokeDevice: vi.fn(),
        onUpdateHostUrl: vi.fn().mockResolvedValue({ ok: true }),
        onDisconnectHost: vi.fn(),
      },
      global: {
        stubs: {
          UButton: UButtonStub,
          UBadge: UBadgeStub,
          UAlert: UAlertStub,
          UInput: UInputStub,
          UCard: UCardStub,
          UCollapsible: UCollapsibleStub,
        },
      },
    })

    const browserCard = wrapper.find('[data-testid="browser-diagnostics-card"]')
    expect(browserCard.exists()).toBe(true)
    expect(browserCard.text()).toContain('Browser Automation')
    expect(browserCard.text()).toContain('not_installed')
    expect(browserCard.text()).toContain('chromium')
    expect(browserCard.text()).toContain('purrcy browser install')

    const originsDisclosure = browserCard.find('[data-testid="browser-origins-disclosure"]')
    expect(originsDisclosure.exists()).toBe(true)
    const originsTrigger = originsDisclosure
      .findAll('button')
      .find((b) => b.text().includes('Origin policy'))
    expect(originsTrigger).toBeDefined()
    // Collapsed by default: origin lists are not rendered until expanded.
    expect(originsDisclosure.text()).not.toContain('https://docs.python.org')

    await originsTrigger!.trigger('click')
    expect(originsDisclosure.text()).toContain('https://docs.python.org')
    expect(originsDisclosure.text()).toContain('https://blocked.example')
    expect(originsDisclosure.text()).toContain('config.toml')
  })
})
