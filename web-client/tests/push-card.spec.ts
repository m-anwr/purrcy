import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import PushNotificationsCard from '../app/components/PushNotificationsCard.vue'
import type { AuthorizedFetch } from '../app/utils/pushNotifications'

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
  template: '<div><slot name="header" /><slot /></div>',
})
const UInputStub = defineComponent({
  name: 'UInput',
  props: { modelValue: { type: [String, Number], default: '' } },
  emits: ['update:modelValue'],
  template: '<input :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)">',
})
const USwitchStub = defineComponent({
  name: 'USwitch',
  props: { modelValue: { type: Boolean, default: false } },
  emits: ['update:modelValue'],
  template:
    '<button type="button" role="switch" :aria-checked="modelValue" @click="$emit(\'update:modelValue\', !modelValue)"><slot /></button>',
})
const USelectStub = defineComponent({
  name: 'USelect',
  props: {
    modelValue: { type: String, default: '' },
    items: { type: Array, default: () => [] },
  },
  emits: ['update:modelValue'],
  template:
    '<select :value="modelValue" @change="$emit(\'update:modelValue\', $event.target.value)"><option v-for="item in items" :key="item.value" :value="item.value">{{ item.label }}</option></select>',
})

const STUBS = {
  UButton: UButtonStub,
  UBadge: UBadgeStub,
  UAlert: UAlertStub,
  UCard: UCardStub,
  UInput: UInputStub,
  USwitch: USwitchStub,
  USelect: USelectStub,
}

const DEFAULT_PUSH_SETTINGS = {
  quiet_hours_start: '22:00',
  quiet_hours_end: '08:00',
  rate_limit_per_hour: 6,
  detail: 'full',
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status })
}

function fakeRegistration(withSubscription: boolean) {
  let sub: unknown = withSubscription
    ? { endpoint: 'https://push.example.com/sub', toJSON: () => ({}), unsubscribe: vi.fn(async () => true) }
    : null
  return {
    pushManager: {
      getSubscription: vi.fn(async () => sub),
      subscribe: vi.fn(async () => {
        sub = {
          endpoint: 'https://push.example.com/sub',
          toJSON: () => ({
            endpoint: 'https://push.example.com/sub',
            keys: { p256dh: 'k', auth: 'a' },
          }),
          unsubscribe: vi.fn(async () => true),
        }
        return sub
      }),
    },
    getNotifications: vi.fn(async () => []),
  }
}

function stubPushApis(options: {
  permission: NotificationPermission
  registration: ReturnType<typeof fakeRegistration> | null
}) {
  const notificationStub = {
    permission: options.permission,
    requestPermission: vi.fn(async () => {
      notificationStub.permission = 'granted'
      return 'granted' as NotificationPermission
    }),
  }
  vi.stubGlobal('Notification', notificationStub)
  vi.stubGlobal('PushManager', {})
  Object.defineProperty(window.navigator, 'serviceWorker', {
    configurable: true,
    value: {
      getRegistration: vi.fn(async () => options.registration),
      ready: Promise.resolve(options.registration),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    },
  })
  return notificationStub
}

function mountCard(authorizedFetch: AuthorizedFetch) {
  return mount(PushNotificationsCard, {
    props: { activeHostUrl: 'https://host.example', authorizedFetch },
    global: { stubs: STUBS },
  })
}

const ORIGINAL_USER_AGENT = window.navigator.userAgent

afterEach(() => {
  vi.unstubAllGlobals()
  delete (window.navigator as { serviceWorker?: unknown }).serviceWorker
  Object.defineProperty(window.navigator, 'userAgent', {
    configurable: true,
    value: ORIGINAL_USER_AGENT,
  })
})

describe('PushNotificationsCard', () => {
  it('shows the unsupported state without an opt-in button', async () => {
    const wrapper = mountCard(vi.fn<AuthorizedFetch>())
    await flushPromises()
    expect(wrapper.get('[data-testid="push-state"]').text()).toBe('Unavailable')
    expect(wrapper.find('[data-testid="push-enable"]').exists()).toBe(false)
  })

  it('offers explicit opt-in when push is available but not enabled', async () => {
    stubPushApis({ permission: 'default', registration: fakeRegistration(false) })
    const wrapper = mountCard(vi.fn<AuthorizedFetch>())
    await flushPromises()
    expect(wrapper.get('[data-testid="push-state"]').text()).toBe('Off')
    expect(wrapper.get('[data-testid="push-enable"]').text()).toContain('Enable notifications')
  })

  it('shows Add to Home Screen guidance on iOS outside standalone mode', async () => {
    stubPushApis({ permission: 'default', registration: fakeRegistration(false) })
    Object.defineProperty(window.navigator, 'userAgent', {
      configurable: true,
      value: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)',
    })
    const wrapper = mountCard(vi.fn<AuthorizedFetch>())
    await flushPromises()
    expect(wrapper.get('[data-testid="push-state"]').text()).toBe('Install required')
    expect(wrapper.text()).toContain('Add to Home Screen')
    expect(wrapper.find('[data-testid="push-enable"]').exists()).toBe(false)
  })

  it('shows browser-settings help when permission is denied', async () => {
    stubPushApis({ permission: 'denied', registration: fakeRegistration(false) })
    const wrapper = mountCard(vi.fn<AuthorizedFetch>())
    await flushPromises()
    expect(wrapper.get('[data-testid="push-state"]').text()).toBe('Blocked')
    expect(wrapper.text()).toContain('site settings')
  })

  it('enables push on click and offers test/disable once enabled', async () => {
    const registration = fakeRegistration(false)
    stubPushApis({ permission: 'default', registration })
    const authorizedFetch = vi.fn<AuthorizedFetch>(async (_host, path) => {
      if (path === '/api/push/vapid-key') {
        return new Response(JSON.stringify({ public_key: 'BAAB', host_id: 'host_abc' }), {
          status: 200,
        })
      }
      return new Response(JSON.stringify({ device_id: 'dev_1', registered: true }), { status: 200 })
    })
    const wrapper = mountCard(authorizedFetch)
    await flushPromises()
    await wrapper.get('[data-testid="push-enable"]').trigger('click')
    await flushPromises()
    expect(registration.pushManager.subscribe).toHaveBeenCalled()
    expect(wrapper.get('[data-testid="push-state"]').text()).toBe('On')
    expect(wrapper.find('[data-testid="push-test"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="push-disable"]').exists()).toBe(true)
  })

  it('shows the enabled state when a subscription already exists', async () => {
    stubPushApis({ permission: 'granted', registration: fakeRegistration(true) })
    const wrapper = mountCard(vi.fn<AuthorizedFetch>())
    await flushPromises()
    expect(wrapper.get('[data-testid="push-state"]').text()).toBe('On')
  })

  it('loads push delivery settings and saves edits', async () => {
    stubPushApis({ permission: 'granted', registration: fakeRegistration(true) })
    let saved: Record<string, unknown> | null = null
    const authorizedFetch = vi.fn<AuthorizedFetch>(async (_host, path, init) => {
      if (path === '/api/push/settings' && init?.method === 'PUT') {
        saved = JSON.parse(String(init.body)) as Record<string, unknown>
        return jsonResponse({ ...DEFAULT_PUSH_SETTINGS, ...saved })
      }
      if (path === '/api/push/settings') {
        return jsonResponse(DEFAULT_PUSH_SETTINGS)
      }
      return jsonResponse({})
    })
    const wrapper = mountCard(authorizedFetch)
    await flushPromises()

    expect(wrapper.get('[data-testid="push-quiet-hours"]').attributes('aria-checked')).toBe('true')
    expect((wrapper.get('[data-testid="push-quiet-start"]').element as HTMLInputElement).value)
      .toBe('22:00')
    expect((wrapper.get('[data-testid="push-quiet-end"]').element as HTMLInputElement).value)
      .toBe('08:00')

    await wrapper.get('[data-testid="push-quiet-start"]').setValue('23:30')
    await wrapper.get('[data-testid="push-quiet-end"]').setValue('06:15')
    await wrapper.get('[data-testid="push-rate-limit"]').setValue('10')
    await wrapper.get('[data-testid="push-detail"]').setValue('private')
    await wrapper.get('[data-testid="push-settings-save"]').trigger('click')
    await flushPromises()

    expect(saved).toEqual({
      quiet_hours_start: '23:30',
      quiet_hours_end: '06:15',
      rate_limit_per_hour: 10,
      detail: 'private',
    })
    expect(wrapper.get('[data-testid="push-settings-notice"]').text()).toContain('saved')
  })

  it('disables quiet hours by saving equal start and end times', async () => {
    stubPushApis({ permission: 'granted', registration: fakeRegistration(true) })
    let saved: Record<string, unknown> | null = null
    const authorizedFetch = vi.fn<AuthorizedFetch>(async (_host, path, init) => {
      if (path === '/api/push/settings' && init?.method === 'PUT') {
        saved = JSON.parse(String(init.body)) as Record<string, unknown>
        return jsonResponse(saved)
      }
      if (path === '/api/push/settings') {
        return jsonResponse(DEFAULT_PUSH_SETTINGS)
      }
      return jsonResponse({})
    })
    const wrapper = mountCard(authorizedFetch)
    await flushPromises()

    await wrapper.get('[data-testid="push-quiet-hours"]').trigger('click')
    expect(wrapper.find('[data-testid="push-quiet-times"]').exists()).toBe(false)
    await wrapper.get('[data-testid="push-settings-save"]').trigger('click')
    await flushPromises()

    expect(saved).toMatchObject({ quiet_hours_start: '00:00', quiet_hours_end: '00:00' })
  })

  it('shows quiet hours off when stored times are equal', async () => {
    stubPushApis({ permission: 'granted', registration: fakeRegistration(true) })
    const authorizedFetch = vi.fn<AuthorizedFetch>(async (_host, path) => {
      if (path === '/api/push/settings') {
        return jsonResponse({ ...DEFAULT_PUSH_SETTINGS, quiet_hours_start: '00:00', quiet_hours_end: '00:00' })
      }
      return jsonResponse({})
    })
    const wrapper = mountCard(authorizedFetch)
    await flushPromises()

    expect(wrapper.get('[data-testid="push-quiet-hours"]').attributes('aria-checked')).toBe('false')
    expect(wrapper.find('[data-testid="push-quiet-times"]').exists()).toBe(false)

    await wrapper.get('[data-testid="push-quiet-hours"]').trigger('click')
    expect((wrapper.get('[data-testid="push-quiet-start"]').element as HTMLInputElement).value)
      .toBe('22:00')
    expect((wrapper.get('[data-testid="push-quiet-end"]').element as HTMLInputElement).value)
      .toBe('08:00')
  })
})
