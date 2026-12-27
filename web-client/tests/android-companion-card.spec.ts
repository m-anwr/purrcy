import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import AndroidCompanionCard from '../app/components/AndroidCompanionCard.vue'
import DevicesHostSettings from '../app/components/DevicesHostSettings.vue'
import type { CompanionStatus, NativeBridge } from '../app/utils/nativeBridge'

const UButtonStub = defineComponent({
  name: 'UButton',
  props: {
    loading: { type: Boolean, default: false },
    disabled: { type: Boolean, default: false },
  },
  emits: ['click'],
  template:
    '<button type="button" :disabled="disabled || loading" @click="$emit(\'click\', $event)"><slot /></button>',
})
const UBadgeStub = defineComponent({
  name: 'UBadge',
  template: '<span><slot /></span>',
})
const UAlertStub = defineComponent({
  name: 'UAlert',
  props: { description: { type: String, default: '' } },
  template: '<div data-testid="alert">{{ description }}</div>',
})
const UCardStub = defineComponent({
  name: 'UCard',
  template: '<div><slot name="header" /><slot /><slot name="footer" /></div>',
})
const UInputStub = defineComponent({
  name: 'UInput',
  props: { modelValue: { type: [String, Number], default: '' } },
  emits: ['update:modelValue'],
  template: '<input :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)">',
})
const USwitchStub = defineComponent({
  name: 'USwitch',
  props: {
    modelValue: { type: Boolean, default: false },
    disabled: { type: Boolean, default: false },
  },
  emits: ['update:modelValue'],
  template:
    '<button type="button" role="switch" :disabled="disabled" :aria-checked="modelValue" @click="$emit(\'update:modelValue\', !modelValue)"><slot /></button>',
})
const UIconStub = defineComponent({
  name: 'UIcon',
  template: '<span />',
})
const UCollapsibleStub = defineComponent({
  name: 'UCollapsible',
  template: '<div><slot /><slot name="content" /></div>',
})

const STUBS = {
  UButton: UButtonStub,
  UBadge: UBadgeStub,
  UAlert: UAlertStub,
  UCard: UCardStub,
  UInput: UInputStub,
  USwitch: USwitchStub,
  UIcon: UIconStub,
  UCollapsible: UCollapsibleStub,
}

function createMockBridge(overrides: Partial<CompanionStatus> = {}) {
  let status: CompanionStatus = {
    backgroundSyncEnabled: true,
    connectionStatus: 'connected',
    notificationPermissionGranted: false,
    notificationListenerEnabled: false,
    batteryOptimizationIgnored: false,
    floatingBubbleEnabled: false,
    overlayPermissionGranted: false,
    isMiui: true,
    ...overrides,
  }
  let allowlist = ['com.whatsapp']
  let switches: Record<string, boolean> = {
    android_device_status: true,
    android_set_alarm: true,
    android_open_url: false,
  }

  return {
    getCompanionStatus: vi.fn(async () => ({ ...status })),
    setBackgroundSync: vi.fn(async (enabled: boolean) => {
      status = {
        ...status,
        backgroundSyncEnabled: enabled,
        connectionStatus: enabled ? 'connecting' : 'paused',
      }
      return { ...status }
    }),
    openBatterySettings: vi.fn(async () => {}),
    setFloatingBubbleEnabled: vi.fn(async (enabled: boolean) => {
      status = { ...status, floatingBubbleEnabled: enabled }
      return { ...status }
    }),
    openOverlayPermissionSettings: vi.fn(async () => {}),
    requestNotificationPermission: vi.fn(async () => {
      status = { ...status, notificationPermissionGranted: true }
      return { granted: true }
    }),
    openNotificationChannels: vi.fn(async () => {}),
    openNotificationListenerSettings: vi.fn(async () => {}),
    getInstalledApps: vi.fn(async () => [
      { packageName: 'com.whatsapp', label: 'WhatsApp' },
      { packageName: 'org.telegram.messenger', label: 'Telegram' },
      { packageName: 'com.google.android.gm', label: 'Gmail' },
    ]),
    getNotificationAllowlist: vi.fn(async () => [...allowlist]),
    setNotificationAllowlist: vi.fn(async (packages: string[]) => {
      allowlist = [...packages]
      return [...allowlist]
    }),
    getDeviceToolSwitches: vi.fn(async () => ({ ...switches })),
    setDeviceToolSwitch: vi.fn(async (toolName: string, enabled: boolean) => {
      switches = { ...switches, [toolName]: enabled }
      return { ...switches }
    }),
  } as unknown as NativeBridge
}

describe('AndroidCompanionCard', () => {
  it('loads companion status, toggles Background Sync, and triggers battery/notification/listener shortcuts', async () => {
    const bridge = createMockBridge()
    const wrapper = mount(AndroidCompanionCard, {
      props: { bridge },
      global: { stubs: STUBS },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="android-connection-status"]').text()).toContain('Connected')

    await wrapper.get('[data-testid="android-background-sync-toggle"]').trigger('click')
    await flushPromises()
    expect(bridge.setBackgroundSync).toHaveBeenCalledWith(false)
    expect(wrapper.get('[data-testid="android-connection-status"]').text()).toContain('Paused')

    await wrapper.get('[data-testid="android-battery-settings"]').trigger('click')
    expect(bridge.openBatterySettings).toHaveBeenCalledTimes(1)

    await wrapper.get('[data-testid="android-request-notifications"]').trigger('click')
    await flushPromises()
    expect(bridge.requestNotificationPermission).toHaveBeenCalledTimes(1)

    await wrapper.get('[data-testid="android-notification-channels"]').trigger('click')
    expect(bridge.openNotificationChannels).toHaveBeenCalledTimes(1)

    await wrapper.get('[data-testid="android-listener-settings"]').trigger('click')
    expect(bridge.openNotificationListenerSettings).toHaveBeenCalledTimes(1)
  })

  it('filters installed apps by search query and persists per-app allowlist toggles', async () => {
    const bridge = createMockBridge()
    const wrapper = mount(AndroidCompanionCard, {
      props: { bridge },
      global: { stubs: STUBS },
    })
    await flushPromises()

    expect(wrapper.findAll('[data-testid^="android-app-row-"]')).toHaveLength(3)

    const searchInput = wrapper.get('[data-testid="android-app-search"]')
    await searchInput.setValue('tele')
    expect(wrapper.findAll('[data-testid^="android-app-row-"]')).toHaveLength(1)
    expect(wrapper.text()).toContain('Telegram')

    await wrapper.get('[data-testid="android-app-toggle-org.telegram.messenger"]').trigger('click')
    await flushPromises()

    expect(bridge.setNotificationAllowlist).toHaveBeenCalledWith([
      'com.whatsapp',
      'org.telegram.messenger',
    ])
  })

  it('toggles per-tool local kill-switches via nativeBridge', async () => {
    const bridge = createMockBridge()
    const wrapper = mount(AndroidCompanionCard, {
      props: { bridge },
      global: { stubs: STUBS },
    })
    await flushPromises()

    await wrapper.get('[data-testid="android-tool-toggle-android_set_alarm"]').trigger('click')
    await flushPromises()

    expect(bridge.setDeviceToolSwitch).toHaveBeenCalledWith('android_set_alarm', false)
  })

  it('toggles Floating Bubble and opens Android overlay permission settings', async () => {
    const bridge = createMockBridge({
      floatingBubbleEnabled: false,
      overlayPermissionGranted: false,
    })
    const wrapper = mount(AndroidCompanionCard, {
      props: { bridge },
      global: { stubs: STUBS },
    })
    await flushPromises()

    await wrapper.get('[data-testid="android-floating-bubble-toggle"]').trigger('click')
    await flushPromises()
    expect(bridge.setFloatingBubbleEnabled).toHaveBeenCalledWith(true)

    await wrapper.get('[data-testid="android-overlay-permission-settings"]').trigger('click')
    await flushPromises()
    expect(bridge.openOverlayPermissionSettings).toHaveBeenCalledTimes(1)
  })
})

describe('DevicesHostSettings Android platform badge', () => {
  it('renders an Android badge next to Android Paired Devices only', () => {
    const wrapper = mount(DevicesHostSettings, {
      props: {
        activeHostUrl: 'https://host.example',
        currentDeviceId: 'dev_android',
        diagnostics: null,
        loadingDiagnostics: false,
        diagnosticsError: null,
        devices: [
          {
            device_id: 'dev_android',
            device_name: 'Pixel 9',
            platform: 'android',
            created_at: '2026-01-01T00:00:00Z',
            last_seen_at: '2026-01-01T00:00:00Z',
            revoked_at: null,
          },
          {
            device_id: 'dev_web',
            device_name: 'Chrome on Linux',
            platform: 'web',
            created_at: '2026-01-01T00:00:00Z',
            last_seen_at: '2026-01-01T00:00:00Z',
            revoked_at: null,
          },
        ],
        loadingDevices: false,
        revokingId: null,
        devicesError: null,
        onRefresh: () => {},
        onRevokeDevice: async () => {},
        onUpdateHostUrl: async () => ({ ok: true }),
        onDisconnectHost: () => {},
      },
      global: { stubs: STUBS },
    })

    const badges = wrapper.findAll('[data-testid="device-platform-android"]')
    expect(badges).toHaveLength(1)
    expect(badges[0]!.text()).toContain('Android')
  })
})
