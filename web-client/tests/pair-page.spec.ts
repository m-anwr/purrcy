import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, defineComponent, onMounted, ref } from 'vue'
import PairPage from '../app/pages/pair.vue'
import { resetNativeBridgeForTests, type PurrcyNativePort } from '../app/utils/nativeBridge'

const UCardStub = defineComponent({
  name: 'UCard',
  template: '<div><slot name="header" /><slot /><slot name="footer" /></div>',
})
const UFormFieldStub = defineComponent({
  name: 'UFormField',
  props: { label: { type: String, default: '' }, name: { type: String, default: '' } },
  template: '<label :data-field="name"><slot /></label>',
})
const UInputStub = defineComponent({
  name: 'UInput',
  props: {
    modelValue: { type: String, default: '' },
    placeholder: { type: String, default: '' },
  },
  emits: ['update:modelValue'],
  template:
    '<input :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)">',
})
const UButtonStub = defineComponent({
  name: 'UButton',
  props: {
    type: { type: String, default: 'button' },
    disabled: { type: Boolean, default: false },
    loading: { type: Boolean, default: false },
  },
  emits: ['click'],
  template:
    '<button :type="type" :disabled="disabled || loading" @click="$emit(\'click\', $event)"><slot /></button>',
})
const UAlertStub = defineComponent({
  name: 'UAlert',
  props: {
    title: { type: String, default: '' },
    description: { type: String, default: '' },
  },
  template: '<div role="alert"><strong>{{ title }}</strong><span>{{ description }}</span></div>',
})
const UCheckboxStub = defineComponent({
  name: 'UCheckbox',
  props: {
    modelValue: { type: Boolean, default: false },
    label: { type: String, default: '' },
  },
  emits: ['update:modelValue'],
  template:
    '<label><input type="checkbox" :checked="modelValue" @change="$emit(\'update:modelValue\', $event.target.checked)"><span>{{ label }}</span></label>',
})
const ThemeToggleButtonStub = defineComponent({
  name: 'ThemeToggleButton',
  template: '<span />',
})

const STUBS = {
  UCard: UCardStub,
  UFormField: UFormFieldStub,
  UInput: UInputStub,
  UButton: UButtonStub,
  UAlert: UAlertStub,
  UCheckbox: UCheckboxStub,
  ThemeToggleButton: ThemeToggleButtonStub,
}

function createFakeNativePort(handlers: Record<string, (params?: Record<string, unknown>) => unknown | Promise<unknown>>) {
  const listeners = new Set<(event: MessageEvent) => void>()
  const sentMethods: string[] = []

  const port: PurrcyNativePort = {
    onmessage: null,
    postMessage: vi.fn((raw: string) => {
      const req = JSON.parse(raw) as { id: string; method: string; params?: Record<string, unknown> }
      sentMethods.push(req.method)
      const handler = handlers[req.method]
      void Promise.resolve(handler ? handler(req.params) : null).then((result) => {
        const event = { data: JSON.stringify({ id: req.id, ok: true, result }) } as MessageEvent
        for (const listener of listeners) {
          listener(event)
        }
      })
    }),
    addEventListener: vi.fn((_type: 'message', listener: (event: MessageEvent) => void) => {
      listeners.add(listener)
    }),
    removeEventListener: vi.fn((_type: 'message', listener: (event: MessageEvent) => void) => {
      listeners.delete(listener)
    }),
  }

  return { port, sentMethods }
}

describe('pair.vue', () => {
  let pairMock: ReturnType<typeof vi.fn>
  let navigateToMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    resetNativeBridgeForTests()
    delete (window as { purrcyNative?: PurrcyNativePort }).purrcyNative
    window.history.replaceState(null, '', '/pair')

    pairMock = vi.fn(async () => ({ ok: true }))
    navigateToMock = vi.fn(async () => {})

    vi.stubGlobal('ref', ref)
    vi.stubGlobal('computed', computed)
    vi.stubGlobal('onMounted', onMounted)
    vi.stubGlobal('useRoute', () => ({ query: {} }))
    vi.stubGlobal('navigateTo', navigateToMock)
    vi.stubGlobal('useAuth', () => ({
      client: { pair: pairMock },
      activeHostUrl: ref(''),
      pairedDevice: ref(null),
    }))
  })

  afterEach(() => {
    resetNativeBridgeForTests()
    delete (window as { purrcyNative?: PurrcyNativePort }).purrcyNative
    vi.unstubAllGlobals()
  })

  it('prefills deviceName from Android native bridge getDeviceName instead of Chrome on Android', async () => {
    const { port, sentMethods } = createFakeNativePort({
      getDeviceName: () => "Anwer's Pixel 9",
      getAuthState: () => ({
        paired: false,
        hostUrl: null,
        deviceId: null,
        deviceName: null,
        accessToken: null,
        expiresAt: null,
      }),
    })
    window.purrcyNative = port

    const wrapper = mount(PairPage, { global: { stubs: STUBS } })
    await flushPromises()

    expect(sentMethods).toContain('getDeviceName')
    const deviceInput = wrapper.find('[data-field="deviceName"] input').element as HTMLInputElement
    expect(deviceInput.value).toBe("Anwer's Pixel 9")
  })

  it('falls back cleanly to suggestDeviceName on standard web without native bridge', async () => {
    const wrapper = mount(PairPage, { global: { stubs: STUBS } })
    await flushPromises()

    const deviceInput = wrapper.find('[data-field="deviceName"] input').element as HTMLInputElement
    expect(deviceInput.value.length).toBeGreaterThan(0)
    expect(wrapper.find('[data-testid="pair-scan-qr"]').exists()).toBe(false)
  })

  it('shows explicit confirmation naming currently paired host before overwriting credentials in native shell', async () => {
    window.history.replaceState(
      null,
      '',
      '/pair#host=https%3A%2F%2Fnew-host.example&code=NEW-5678',
    )

    const { port } = createFakeNativePort({
      getDeviceName: () => 'Pixel 9',
      getAuthState: () => ({
        paired: true,
        hostUrl: 'https://old-host.example',
        deviceId: 'dev_old',
        deviceName: 'Pixel 9',
        accessToken: 'tok_old',
        expiresAt: Date.now() + 60_000,
      }),
    })
    window.purrcyNative = port

    const wrapper = mount(PairPage, { global: { stubs: STUBS } })
    await flushPromises()

    const warning = wrapper.find('[data-testid="pair-replace-warning"]')
    expect(warning.exists()).toBe(true)
    expect(warning.text()).toContain('https://old-host.example')

    // Submitting without explicit confirmation must not overwrite credentials
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(pairMock).not.toHaveBeenCalled()

    // Confirm replacement and submit
    const checkbox = wrapper.find('[data-testid="pair-confirm-replace"] input[type="checkbox"]')
    expect(checkbox.exists()).toBe(true)
    await checkbox.setValue(true)
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(pairMock).toHaveBeenCalledWith(
      'https://new-host.example',
      'NEW-5678',
      'Pixel 9',
      'android',
    )
    expect(navigateToMock).toHaveBeenCalledWith('/')
  })

  it('pre-satisfies replace confirmation when Android native dialog already confirmed via confirmed=1', async () => {
    window.history.replaceState(
      null,
      '',
      '/pair#host=https%3A%2F%2Fnew-host.example&code=NEW-5678&confirmed=1',
    )

    const { port } = createFakeNativePort({
      getDeviceName: () => 'Pixel 9',
      getAuthState: () => ({
        paired: true,
        hostUrl: 'https://old-host.example',
        deviceId: 'dev_old',
        deviceName: 'Pixel 9',
        accessToken: 'tok_old',
        expiresAt: Date.now() + 60_000,
      }),
    })
    window.purrcyNative = port

    const wrapper = mount(PairPage, { global: { stubs: STUBS } })
    await flushPromises()

    const checkbox = wrapper.find('[data-testid="pair-confirm-replace"] input[type="checkbox"]').element as HTMLInputElement
    expect(checkbox.checked).toBe(true)

    // Submitting succeeds immediately without requiring a second confirmation click
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(pairMock).toHaveBeenCalledWith(
      'https://new-host.example',
      'NEW-5678',
      'Pixel 9',
      'android',
    )
    expect(navigateToMock).toHaveBeenCalledWith('/')
  })
})
