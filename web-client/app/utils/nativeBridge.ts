/**
 * Typed request-response wrapper over the origin-restricted Android WebView
 * `WebViewCompat.addWebMessageListener("purrcyNative", ...)` bridge (ADR-0019).
 */

export interface PurrcyNativePort {
  postMessage: (message: string) => void
  onmessage: ((event: MessageEvent) => void) | null
  addEventListener?: (type: 'message', listener: (event: MessageEvent) => void) => void
  removeEventListener?: (type: 'message', listener: (event: MessageEvent) => void) => void
}

declare global {
  interface Window {
    purrcyNative?: PurrcyNativePort
  }
}

export interface NativeAuthState {
  paired: boolean
  hostUrl: string | null
  deviceId: string | null
  deviceName: string | null
  accessToken: string | null
  expiresAt: number | null
}

export interface NativeTokenResult {
  hostUrl: string
  deviceId: string
  deviceName: string
  accessToken: string
  expiresAt: number
}

export type NativePairResult =
  | { ok: true; tokens: NativeTokenResult }
  | { ok: false; status: number; error?: string }

export interface NativeQrScanResult {
  cancelled?: boolean
  raw?: string | null
  hostUrl?: string | null
  code?: string | null
}

export type CompanionConnectionStatus = 'connected' | 'connecting' | 'disconnected' | 'paused'

export interface CompanionStatus {
  backgroundSyncEnabled: boolean
  connectionStatus: CompanionConnectionStatus
  notificationPermissionGranted: boolean
  notificationListenerEnabled: boolean
  batteryOptimizationIgnored: boolean
  floatingBubbleEnabled?: boolean
  overlayPermissionGranted?: boolean
  isMiui?: boolean
  calendarReadGranted?: boolean
  calendarWriteGranted?: boolean
  contactsReadGranted?: boolean
  phoneStateGranted?: boolean
  callLogReadGranted?: boolean
  smsReadGranted?: boolean
  smsSendGranted?: boolean
  callPhoneGranted?: boolean
  locationGranted?: boolean
  backgroundLocationGranted?: boolean
  activityRecognitionGranted?: boolean
  bluetoothConnectGranted?: boolean
}

export interface InstalledAppInfo {
  packageName: string
  label: string
}

export type DeviceToolSwitches = Record<string, boolean>

export class NativeBridgeError extends Error {
  readonly status?: number

  constructor(message: string, status?: number) {
    super(message)
    this.name = 'NativeBridgeError'
    this.status = status
  }
}

export interface NativeBridgeOptions {
  port: PurrcyNativePort
  timeoutMs?: number
}

interface PendingRequest {
  resolve: (value: unknown) => void
  reject: (reason: Error) => void
  timer: ReturnType<typeof setTimeout>
}

interface BridgeResponseFrame {
  id?: unknown
  ok?: unknown
  result?: unknown
  error?: unknown
  status?: unknown
  event?: unknown
  ref?: unknown
}

const DEFAULT_TIMEOUT_MS = 15_000
const INTERACTIVE_TIMEOUT_MS = 120_000

export function isAndroidNative(win?: Window): boolean {
  const target = win ?? (typeof window !== 'undefined' ? window : undefined)
  return Boolean(target?.purrcyNative && typeof target.purrcyNative.postMessage === 'function')
}

export class NativeBridge {
  private readonly port: PurrcyNativePort
  private readonly timeoutMs: number
  private readonly hasCustomTimeout: boolean
  private readonly pending = new Map<string, PendingRequest>()
  private readonly navigateListeners = new Set<(ref: string) => void>()
  private readonly messageHandler: (event: MessageEvent) => void
  private seq = 0
  private disposed = false

  constructor(options: NativeBridgeOptions) {
    this.port = options.port
    this.hasCustomTimeout = options.timeoutMs !== undefined
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS
    this.messageHandler = (event: MessageEvent) => this.handleMessage(event)

    if (typeof this.port.addEventListener === 'function') {
      this.port.addEventListener('message', this.messageHandler)
    } else {
      this.port.onmessage = this.messageHandler
    }
  }

  private handleMessage(event: MessageEvent): void {
    let frame: BridgeResponseFrame
    try {
      frame = typeof event.data === 'string'
        ? (JSON.parse(event.data) as BridgeResponseFrame)
        : (event.data as BridgeResponseFrame)
    } catch {
      return
    }
    if (!frame || typeof frame !== 'object') return

    if (frame.event === 'navigateToRef' && typeof frame.ref === 'string' && frame.ref.length > 0) {
      for (const listener of this.navigateListeners) {
        listener(frame.ref)
      }
      return
    }

    if (typeof frame.id !== 'string') return
    const entry = this.pending.get(frame.id)
    if (!entry) return

    this.pending.delete(frame.id)
    clearTimeout(entry.timer)

    if (frame.ok === true) {
      entry.resolve(frame.result)
    } else {
      const message = typeof frame.error === 'string' && frame.error.trim()
        ? frame.error
        : 'Android bridge call failed'
      const status = typeof frame.status === 'number' ? frame.status : undefined
      entry.reject(new NativeBridgeError(message, status))
    }
  }

  private call<T>(
    method: string,
    params?: Record<string, unknown>,
    overrideTimeoutMs?: number,
  ): Promise<T> {
    if (this.disposed) {
      return Promise.reject(new NativeBridgeError('Android bridge has been disposed'))
    }
    const id = `nb_${++this.seq}_${Date.now()}`
    const effectiveTimeout = this.hasCustomTimeout
      ? this.timeoutMs
      : (overrideTimeoutMs ?? this.timeoutMs)

    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id)
        reject(new NativeBridgeError(`Android bridge call '${method}' timed out after ${effectiveTimeout}ms`))
      }, effectiveTimeout)

      this.pending.set(id, {
        resolve: (value) => resolve(value as T),
        reject,
        timer,
      })

      const payload = params ? { id, method, params } : { id, method }
      try {
        this.port.postMessage(JSON.stringify(payload))
      } catch (err) {
        this.pending.delete(id)
        clearTimeout(timer)
        reject(new NativeBridgeError(err instanceof Error ? err.message : 'Failed to post native message'))
      }
    })
  }

  // Auth
  getAuthState(): Promise<NativeAuthState> {
    return this.call<NativeAuthState>('getAuthState')
  }

  getAccessToken(): Promise<string | null> {
    return this.call<string | null>('getAccessToken')
  }

  refreshTokens(): Promise<NativeTokenResult | null> {
    return this.call<NativeTokenResult | null>('refreshTokens')
  }

  pair(hostUrl: string, code: string, deviceName: string): Promise<NativePairResult> {
    return this.call<NativePairResult>('pair', { hostUrl, code, deviceName })
  }

  async disconnect(): Promise<void> {
    await this.call<unknown>('disconnect')
  }

  // Pairing & navigation
  getDeviceName(): Promise<string> {
    return this.call<string>('getDeviceName')
  }

  scanQrCode(): Promise<NativeQrScanResult> {
    return this.call<NativeQrScanResult>('scanQrCode', undefined, INTERACTIVE_TIMEOUT_MS)
  }

  onNavigateToRef(listener: (ref: string) => void): () => void {
    this.navigateListeners.add(listener)
    return () => {
      this.navigateListeners.delete(listener)
    }
  }

  // Companion settings
  getCompanionStatus(): Promise<CompanionStatus> {
    return this.call<CompanionStatus>('getCompanionStatus')
  }

  setBackgroundSync(enabled: boolean): Promise<CompanionStatus> {
    return this.call<CompanionStatus>('setBackgroundSync', { enabled })
  }

  async openBatterySettings(): Promise<void> {
    await this.call<unknown>('openBatterySettings')
  }

  setFloatingBubbleEnabled(enabled: boolean): Promise<CompanionStatus> {
    return this.call<CompanionStatus>('setFloatingBubbleEnabled', { enabled })
  }

  async openOverlayPermissionSettings(): Promise<void> {
    await this.call<unknown>('openOverlayPermissionSettings')
  }

  requestNotificationPermission(): Promise<{ granted: boolean }> {
    return this.call<{ granted: boolean }>(
      'requestNotificationPermission',
      undefined,
      INTERACTIVE_TIMEOUT_MS,
    )
  }

  requestPermissions(permissions: string[]): Promise<Record<string, boolean>> {
    return this.call<Record<string, boolean>>(
      'requestPermissions',
      { permissions },
      INTERACTIVE_TIMEOUT_MS,
    )
  }

  async openNotificationChannels(): Promise<void> {
    await this.call<unknown>('openNotificationChannels')
  }

  async openNotificationListenerSettings(): Promise<void> {
    await this.call<unknown>('openNotificationListenerSettings')
  }

  getInstalledApps(): Promise<InstalledAppInfo[]> {
    return this.call<InstalledAppInfo[]>('getInstalledApps')
  }

  getNotificationAllowlist(): Promise<string[]> {
    return this.call<string[]>('getNotificationAllowlist')
  }

  setNotificationAllowlist(packages: string[]): Promise<string[]> {
    return this.call<string[]>('setNotificationAllowlist', { packages })
  }

  getDeviceToolSwitches(): Promise<DeviceToolSwitches> {
    return this.call<DeviceToolSwitches>('getDeviceToolSwitches')
  }

  setDeviceToolSwitch(toolName: string, enabled: boolean): Promise<DeviceToolSwitches> {
    return this.call<DeviceToolSwitches>('setDeviceToolSwitch', { toolName, enabled })
  }

  async saveTextFile(filename: string, content: string, mimeType = 'text/html'): Promise<boolean> {
    const res = await this.call<{ saved?: boolean }>(
      'saveTextFile',
      { filename, mimeType, content },
      INTERACTIVE_TIMEOUT_MS,
    )
    return Boolean(res?.saved)
  }

  dispose(): void {
    if (this.disposed) return
    this.disposed = true
    if (typeof this.port.removeEventListener === 'function') {
      this.port.removeEventListener('message', this.messageHandler)
    } else if (this.port.onmessage === this.messageHandler) {
      this.port.onmessage = null
    }
    for (const [id, entry] of this.pending) {
      clearTimeout(entry.timer)
      entry.reject(new NativeBridgeError('Android bridge disposed'))
      this.pending.delete(id)
    }
    this.navigateListeners.clear()
  }
}

let singletonBridge: NativeBridge | null = null
let singletonPort: PurrcyNativePort | null = null

export function getNativeBridge(): NativeBridge | null {
  if (!isAndroidNative()) {
    return null
  }
  const port = window.purrcyNative!
  if (!singletonBridge || singletonPort !== port) {
    singletonBridge?.dispose()
    singletonPort = port
    singletonBridge = new NativeBridge({ port })
  }
  return singletonBridge
}

export function resetNativeBridgeForTests(): void {
  singletonBridge?.dispose()
  singletonBridge = null
  singletonPort = null
}
