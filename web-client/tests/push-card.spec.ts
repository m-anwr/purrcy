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

const STUBS = {
  UButton: UButtonStub,
  UBadge: UBadgeStub,
  UAlert: UAlertStub,
  UCard: UCardStub,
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
})
