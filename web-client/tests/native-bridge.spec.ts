import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  isAndroidNative,
  NativeBridge,
  NativeBridgeError,
  type PurrcyNativePort,
} from '../app/utils/nativeBridge'

function createMockPort() {
  const listeners = new Set<(event: MessageEvent) => void>()
  const sent: Array<{ id: string; method: string; params?: Record<string, unknown> }> = []

  const port: PurrcyNativePort = {
    onmessage: null,
    postMessage: vi.fn((raw: string) => {
      sent.push(JSON.parse(raw))
    }),
    addEventListener: vi.fn((_type: 'message', listener: (event: MessageEvent) => void) => {
      listeners.add(listener)
    }),
    removeEventListener: vi.fn((_type: 'message', listener: (event: MessageEvent) => void) => {
      listeners.delete(listener)
    }),
  }

  function emit(payload: unknown) {
    const event = { data: typeof payload === 'string' ? payload : JSON.stringify(payload) } as MessageEvent
    if (listeners.size > 0) {
      for (const listener of listeners) {
        listener(event)
      }
    } else if (port.onmessage) {
      port.onmessage(event)
    }
  }

  return { port, sent, emit, listeners }
}

describe('isAndroidNative', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('returns false when window.purrcyNative is absent', () => {
    expect(isAndroidNative({} as Window)).toBe(false)
  })

  it('returns true when window.purrcyNative exposes postMessage', () => {
    const { port } = createMockPort()
    expect(isAndroidNative({ purrcyNative: port } as unknown as Window)).toBe(true)
  })
})

describe('NativeBridge', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('correlates concurrent request/response calls by id and returns typed results', async () => {
    const { port, sent, emit } = createMockPort()
    const bridge = new NativeBridge({ port })

    const authPromise = bridge.getAuthState()
    const appsPromise = bridge.getInstalledApps()

    expect(sent).toHaveLength(2)
    expect(sent[0]!.method).toBe('getAuthState')
    expect(sent[1]!.method).toBe('getInstalledApps')
    expect(sent[0]!.id).not.toBe(sent[1]!.id)

    // Reply out of order to verify correlation ID matching
    emit({
      id: sent[1]!.id,
      ok: true,
      result: [{ packageName: 'com.whatsapp', label: 'WhatsApp' }],
    })
    emit({
      id: sent[0]!.id,
      ok: true,
      result: {
        paired: true,
        hostUrl: 'https://host.example',
        deviceId: 'dev_android_1',
        deviceName: 'Pixel',
        accessToken: 'jwt_1',
        expiresAt: 1_900_000_000_000,
      },
    })

    await expect(appsPromise).resolves.toEqual([
      { packageName: 'com.whatsapp', label: 'WhatsApp' },
    ])
    await expect(authPromise).resolves.toMatchObject({
      paired: true,
      deviceId: 'dev_android_1',
      accessToken: 'jwt_1',
    })
    bridge.dispose()
  })

  it('rejects with NativeBridgeError when native replies with ok: false', async () => {
    const { port, sent, emit } = createMockPort()
    const bridge = new NativeBridge({ port })

    const promise = bridge.setBackgroundSync(true)
    emit({
      id: sent[0]!.id,
      ok: false,
      error: 'Foreground service permission denied',
      status: 403,
    })

    await expect(promise).rejects.toBeInstanceOf(NativeBridgeError)
    await expect(promise).rejects.toMatchObject({
      message: 'Foreground service permission denied',
      status: 403,
    })
    bridge.dispose()
  })

  it('times out hanging requests after timeoutMs', async () => {
    vi.useFakeTimers()
    const { port } = createMockPort()
    const bridge = new NativeBridge({ port, timeoutMs: 250 })

    const promise = bridge.getCompanionStatus()
    const rejection = expect(promise).rejects.toThrow(/timed out/i)
    await vi.advanceTimersByTimeAsync(250)
    await rejection
    bridge.dispose()
  })

  it('dispatches inbound navigateToRef events and unsubscribes cleanly', () => {
    const { port, emit } = createMockPort()
    const bridge = new NativeBridge({ port })
    const refs: string[] = []

    const unsubscribe = bridge.onNavigateToRef((ref) => refs.push(ref))
    emit({ event: 'navigateToRef', ref: 'rem_42' })
    emit({ event: 'navigateToRef', ref: '128' })
    unsubscribe()
    emit({ event: 'navigateToRef', ref: 'apr_99' })

    expect(refs).toEqual(['rem_42', '128'])
    bridge.dispose()
  })

  it('sends expected method names and params for auth, pairing, and companion settings', async () => {
    const { port, sent, emit } = createMockPort()
    const bridge = new NativeBridge({ port })

    const calls = [
      bridge.getAccessToken(),
      bridge.refreshTokens(),
      bridge.pair('https://host.example', 'ABCD-EFGH', 'Phone'),
      bridge.disconnect(),
      bridge.getDeviceName(),
      bridge.scanQrCode(),
      bridge.openBatterySettings(),
      bridge.requestNotificationPermission(),
      bridge.openNotificationChannels(),
      bridge.openNotificationListenerSettings(),
      bridge.getNotificationAllowlist(),
      bridge.setNotificationAllowlist(['com.whatsapp']),
      bridge.getDeviceToolSwitches(),
      bridge.setDeviceToolSwitch('android_set_alarm', false),
    ]

    for (const req of sent) {
      emit({ id: req.id, ok: true, result: null })
    }
    await Promise.all(calls)

    expect(sent.map((r) => r.method)).toEqual([
      'getAccessToken',
      'refreshTokens',
      'pair',
      'disconnect',
      'getDeviceName',
      'scanQrCode',
      'openBatterySettings',
      'requestNotificationPermission',
      'openNotificationChannels',
      'openNotificationListenerSettings',
      'getNotificationAllowlist',
      'setNotificationAllowlist',
      'getDeviceToolSwitches',
      'setDeviceToolSwitch',
    ])
    expect(sent[2]!.params).toEqual({
      hostUrl: 'https://host.example',
      code: 'ABCD-EFGH',
      deviceName: 'Phone',
    })
    expect(sent[11]!.params).toEqual({ packages: ['com.whatsapp'] })
    expect(sent[13]!.params).toEqual({ toolName: 'android_set_alarm', enabled: false })
    bridge.dispose()
  })
})
