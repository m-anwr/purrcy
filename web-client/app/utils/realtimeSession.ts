import type {
  BackgroundTaskListResponse,
  ClientEvent,
  MiniAppDeletedEvent,
  MiniAppUpdatedEvent,
  ReminderDeletedEvent,
  ReminderFiredEvent,
  ReminderRecord,
  ReminderUpdatedEvent,
  ServerEvent,
  SessionSnapshotEvent,
  TimelineResponse,
} from '../types/generated/types.gen'
import { TimelineController, type TimelineStateSnapshot } from './timeline'

export const PING_INTERVAL_MS = 5_000
export const WATCHDOG_SOFT_MS = 15_000
export const WATCHDOG_HARD_MS = 35_000
export const RECONNECT_BACKOFF_BASE_MS = [1_000, 2_000, 4_000, 8_000, 15_000] as const

export type WsConnectionStatus = 'disconnected' | 'connecting' | 'connected' | 'reconnecting'

export interface WebSocketLike {
  readonly readyState: number
  onopen: ((ev: Event) => void) | null
  onmessage: ((ev: MessageEvent) => void) | null
  onclose: ((ev: CloseEvent) => void) | null
  onerror: ((ev: Event) => void) | null
  send(data: string): void
  close(code?: number, reason?: string): void
}

export interface RealtimeSessionSnapshot {
  connectionStatus: WsConnectionStatus
  isOffline: boolean
  loadingHistory: boolean
  hasMoreHistory: boolean
  timeline: TimelineStateSnapshot
}

export interface RealtimeSessionOptions {
  getHostUrl: () => string
  getAccessToken: () => string | null
  resolveAccessToken?: () => Promise<string | null>
  refreshAccessToken: () => Promise<boolean>
  authorizedFetch: (hostUrl: string, path: string, init?: RequestInit) => Promise<Response>
  createWebSocket?: (url: string) => WebSocketLike
  onStateChange?: (snapshot: RealtimeSessionSnapshot) => void
  onRestoreComposerDraft?: (text: string) => void
  onClearRestoredDraft?: (expectedText: string) => void
  onSettingsUpdated?: (scope: 'providers' | 'model' | 'autonomy' | 'push' | 'timezone') => void
  onReminderEvent?: (event: ReminderUpdatedEvent | ReminderDeletedEvent | ReminderFiredEvent) => void
  onDueRemindersSnapshot?: (reminders: ReminderRecord[]) => void
  onMiniAppEvent?: (event: MiniAppUpdatedEvent | MiniAppDeletedEvent) => void
  random?: () => number
  generateId?: () => string
  timers?: {
    pingIntervalMs?: number
    watchdogSoftMs?: number
    watchdogHardMs?: number
  }
}

interface PendingPrompt {
  clientMsgId: string
  text: string
  attachmentIds: string[]
}

const WS_OPEN_STATE = 1

export function buildWsUrl(hostUrl: string): string {
  const normalized = hostUrl.trim().replace(/\/+$/, '')
  const wsBase = normalized.replace(/^http:\/\//i, 'ws://').replace(/^https:\/\//i, 'wss://')
  return `${wsBase}/ws/agent`
}

export function computeReconnectDelayMs(attempt: number, random: () => number = Math.random): number {
  const clamped = Math.min(Math.max(0, attempt), RECONNECT_BACKOFF_BASE_MS.length - 1)
  const base = RECONNECT_BACKOFF_BASE_MS[clamped]!
  const factor = 0.8 + random() * 0.4
  return Math.min(15_000, Math.round(base * factor))
}

function defaultGenerateClientMsgId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `msg_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`
}

/**
 * Pure WebSocket transport and connection resilience controller.
 * Owns 5s ping keepalives, 15s/35s active-Turn watchdog (paused during Approval Gates),
 * exponential backoff with jitter, online/visibility recovery, and smart idempotent retry.
 */
export class RealtimeSession {
  readonly controller: TimelineController
  private readonly options: RealtimeSessionOptions
  private readonly createWebSocket: (url: string) => WebSocketLike
  private readonly random: () => number
  private readonly generateId: () => string
  private readonly pingIntervalMs: number
  private readonly watchdogSoftMs: number
  private readonly watchdogHardMs: number

  private socket: WebSocketLike | null = null
  private connectionStatus: WsConnectionStatus = 'disconnected'
  private isOffline: boolean
  private loadingHistory = false
  private hasMoreHistory = false
  private disposed = false
  private manualDisconnect = false
  private awaitingManualRetry = false
  private reconcilingRetry = false
  private reconnectAttempt = 0

  private pendingPrompt: PendingPrompt | null = null
  private watchdogActive = false
  private watchdogPausedForApproval = false

  private pingTimer: ReturnType<typeof setInterval> | null = null
  private softWatchdogTimer: ReturnType<typeof setTimeout> | null = null
  private hardWatchdogTimer: ReturnType<typeof setTimeout> | null = null
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null

  constructor(options: RealtimeSessionOptions) {
    this.options = options
    this.controller = new TimelineController({
      onChange: () => {
        this.emitState()
      },
    })
    this.createWebSocket = options.createWebSocket ?? ((url: string) => new WebSocket(url))
    this.random = options.random ?? Math.random
    this.generateId = options.generateId ?? defaultGenerateClientMsgId
    this.pingIntervalMs = options.timers?.pingIntervalMs ?? PING_INTERVAL_MS
    this.watchdogSoftMs = options.timers?.watchdogSoftMs ?? WATCHDOG_SOFT_MS
    this.watchdogHardMs = options.timers?.watchdogHardMs ?? WATCHDOG_HARD_MS
    this.isOffline = typeof navigator !== 'undefined' && navigator.onLine === false
  }

  getState(): RealtimeSessionSnapshot {
    return {
      connectionStatus: this.connectionStatus,
      isOffline: this.isOffline,
      loadingHistory: this.loadingHistory,
      hasMoreHistory: this.hasMoreHistory,
      timeline: this.controller.getState(),
    }
  }

  connect(): void {
    if (this.disposed) {
      return
    }
    this.manualDisconnect = false
    this.clearReconnectTimer()
    this.teardownSocket()

    const token = this.options.getAccessToken()
    const hostUrl = this.options.getHostUrl()
    if (!token || !hostUrl) {
      this.connectionStatus = 'disconnected'
      this.emitState()
      return
    }

    this.connectionStatus = 'connecting'
    this.emitState()

    let ws: WebSocketLike
    try {
      ws = this.createWebSocket(buildWsUrl(hostUrl))
    } catch {
      this.scheduleReconnect()
      return
    }
    this.socket = ws

    ws.onopen = () => {
      if (this.socket !== ws) return
      const sendHello = (token: string | null) => {
        if (this.socket !== ws) return
        if (!token) {
          this.disconnect()
          return
        }
        const hello: ClientEvent = { type: 'auth.hello', token }
        ws.send(JSON.stringify(hello))
      }
      if (this.options.resolveAccessToken) {
        void this.options.resolveAccessToken().then(sendHello, () => sendHello(null))
        return
      }
      sendHello(this.options.getAccessToken())
    }

    ws.onmessage = (event: MessageEvent) => {
      if (this.socket !== ws) return
      let parsed: ServerEvent
      try {
        parsed = JSON.parse(String(event.data)) as ServerEvent
      } catch {
        return
      }
      this.handleServerEvent(ws, parsed)
    }

    ws.onclose = (ev: CloseEvent) => {
      if (this.socket !== ws) return
      this.clearPingTimer()
      this.socket = null

      if (this.manualDisconnect || this.disposed) {
        this.connectionStatus = 'disconnected'
        this.emitState()
        return
      }

      if (this.awaitingManualRetry) {
        this.connectionStatus = 'disconnected'
        this.emitState()
        return
      }

      if (ev.code === 4401) {
        this.connectionStatus = 'reconnecting'
        this.emitState()
        void this.options.refreshAccessToken().then((refreshed) => {
          if (this.disposed || this.manualDisconnect) return
          if (refreshed) {
            this.reconnectAttempt = 0
            this.connect()
          } else if (this.options.getAccessToken()) {
            this.scheduleReconnect()
          } else {
            this.connectionStatus = 'disconnected'
            this.emitState()
          }
        })
        return
      }

      this.scheduleReconnect()
    }

    ws.onerror = () => {
      if (this.socket !== ws) return
      // Close event will follow and drive reconnect scheduling
    }
  }

  disconnect(): void {
    this.manualDisconnect = true
    this.awaitingManualRetry = false
    this.reconcilingRetry = false
    this.clearReconnectTimer()
    this.disarmWatchdog()
    this.teardownSocket()
    this.connectionStatus = 'disconnected'
    this.emitState()
  }

  async fetchTimeline(
    params: { afterSeq?: number; beforeSeq?: number; limit?: number } = {},
  ): Promise<boolean> {
    const token = this.options.getAccessToken()
    const hostUrl = this.options.getHostUrl()
    if (!token || !hostUrl) {
      return false
    }
    this.loadingHistory = true
    this.emitState()
    try {
      const search = new URLSearchParams()
      if (params.afterSeq !== undefined) {
        search.set('after_seq', String(params.afterSeq))
      }
      if (params.beforeSeq !== undefined) {
        search.set('before_seq', String(params.beforeSeq))
      }
      search.set('limit', String(params.limit ?? 50))
      const query = search.toString()
      const resp = await this.options.authorizedFetch(
        hostUrl,
        `/api/timeline${query ? `?${query}` : ''}`,
        { method: 'GET' },
      )
      if (!resp.ok) {
        return false
      }
      const data = (await resp.json()) as TimelineResponse
      this.controller.mergeHistory(data.messages)
      if (params.afterSeq === undefined) {
        this.hasMoreHistory = data.has_more
      }
      return true
    } catch {
      return false
    } finally {
      this.loadingHistory = false
      this.emitState()
    }
  }

  async reconcileBackgroundTasks(): Promise<boolean> {
    const token = this.options.getAccessToken()
    const hostUrl = this.options.getHostUrl()
    if (!token || !hostUrl) {
      return false
    }
    try {
      const resp = await this.options.authorizedFetch(
        hostUrl,
        '/api/background-tasks?active_only=true&limit=100',
        { method: 'GET' },
      )
      if (!resp.ok) {
        return false
      }
      const data = (await resp.json()) as BackgroundTaskListResponse
      this.controller.reconcileBackgroundTasks(data.tasks ?? [])
      return true
    } catch {
      return false
    }
  }

  async loadOlder(): Promise<void> {
    const first = this.controller.getState().messages[0]
    if (!first || !this.hasMoreHistory || this.loadingHistory) {
      return
    }
    await this.fetchTimeline({ beforeSeq: first.seq, limit: 50 })
  }

  removeAttachment(attachmentId: string): void {
    this.controller.removeAttachment(attachmentId)
  }

  sendPrompt(text: string, attachmentIds: string[] = []): boolean {
    const trimmed = text.trim()
    if (!trimmed && attachmentIds.length === 0) {
      return false
    }
    const clientMsgId = this.generateId()
    const sent = this.sendWsEvent({
      type: 'prompt.send',
      client_msg_id: clientMsgId,
      text: trimmed,
      ...(attachmentIds.length ? { attachment_ids: attachmentIds } : {}),
    })
    if (!sent) {
      return false
    }
    this.pendingPrompt = { clientMsgId, text: trimmed, attachmentIds }
    this.awaitingManualRetry = false
    this.reconcilingRetry = false
    this.controller.clearRetryState()
    this.armWatchdog()
    return true
  }

  cancelTurn(): boolean {
    const turnId = this.controller.getState().activeTurnId
    if (!turnId) {
      return false
    }
    return this.sendWsEvent({
      type: 'turn.cancel',
      turn_id: turnId,
    })
  }

  backgroundTurn(): boolean {
    const state = this.controller.getState()
    if (
      !state.activeTurnId
      || state.streamingText.length > 0
      || state.activeBackgroundTasks.some(
        (task) => task.origin_turn_id === state.activeTurnId,
      )
    ) {
      return false
    }
    return this.sendWsEvent({
      type: 'turn.background',
      turn_id: state.activeTurnId,
    })
  }

  respondApproval(
    approvalId: string,
    decision: 'approve' | 'approve_site_task' | 'approve_standing' | 'approve_task' | 'reject',
  ): boolean {
    if (!approvalId) {
      return false
    }
    return this.sendWsEvent({
      type: 'approval.respond',
      approval_id: approvalId,
      decision,
    })
  }

  sendHandoffAction(
    approvalId: string,
    action: 'open_workstation' | 'resume' | 'cancel',
  ): boolean {
    if (!approvalId) {
      return false
    }
    return this.sendWsEvent({
      type: 'handoff.action',
      approval_id: approvalId,
      action,
    })
  }

  cancelBackgroundTask(taskId: string): boolean {
    if (!taskId) {
      return false
    }
    return this.sendWsEvent({
      type: 'background.cancel',
      task_id: taskId,
    })
  }

  retryStalledTurn(): void {
    this.awaitingManualRetry = false
    this.reconcilingRetry = true
    this.reconnectAttempt = 0
    this.connect()
  }

  manualRetry(): void {
    if (this.awaitingManualRetry || this.controller.getState().retryAvailable) {
      this.retryStalledTurn()
      return
    }
    this.reconnectAttempt = 0
    this.connect()
  }

  handleOnline(): void {
    this.isOffline = false
    this.emitState()
    if (this.canAutoReconnect()) {
      this.clearReconnectTimer()
      this.reconnectAttempt = 0
      this.connect()
    }
  }

  handleOffline(): void {
    this.isOffline = true
    this.emitState()
  }

  handleVisibilityChange(visible: boolean): void {
    if (this.connectionStatus === 'connected') {
      this.sendPresence(visible)
    }
    if (visible) {
      void this.reconcileBackgroundTasks()
    }
    if (visible && this.canAutoReconnect()) {
      this.clearReconnectTimer()
      this.connect()
    }
  }

  private sendPresence(visible: boolean): void {
    this.sendWsEvent({ type: 'client.presence', state: visible ? 'visible' : 'hidden' })
  }

  private canAutoReconnect(): boolean {
    return (
      !this.disposed
      && !this.manualDisconnect
      && !this.awaitingManualRetry
      && this.connectionStatus !== 'connected'
      && Boolean(this.options.getAccessToken())
    )
  }

  reset(): void {
    this.pendingPrompt = null
    this.awaitingManualRetry = false
    this.reconcilingRetry = false
    this.hasMoreHistory = false
    this.disarmWatchdog()
    this.controller.reset()
    this.emitState()
  }

  dispose(): void {
    this.disposed = true
    this.disconnect()
    this.controller.dispose()
  }

  private handleServerEvent(ws: WebSocketLike, event: ServerEvent): void {
    switch (event.type) {
      case 'session.snapshot': {
        this.connectionStatus = 'connected'
        this.reconnectAttempt = 0
        this.clearReconnectTimer()
        this.startPingTimer()
        this.controller.applyServerEvent(event)
        this.options.onDueRemindersSnapshot?.(event.due_reminders ?? [])

        const hasForegroundApproval = (event.pending_approvals ?? []).some(
          (item) => (item.source ?? 'turn') === 'turn',
        )
        if (event.turn_id) {
          if (event.mascot_state === 'alert' || hasForegroundApproval) {
            this.pauseWatchdogForApproval()
          } else {
            this.armWatchdog()
          }
        } else {
          this.disarmWatchdog()
        }

        const localLatest = this.controller.getState().latestSeq
        const needsReconcile = this.reconcilingRetry || this.pendingPrompt !== null
        if (needsReconcile) {
          void this.reconcileRetryAfterSnapshot(ws, event, localLatest)
        } else if (event.latest_seq > localLatest) {
          void this.fetchTimeline(localLatest > 0 ? { afterSeq: localLatest } : {})
        }
        this.sendPresence(typeof document === 'undefined' || document.visibilityState === 'visible')
        this.emitState()
        return
      }

      case 'status.update': {
        this.controller.applyServerEvent(event)
        if (event.mascot_state === 'alert') {
          this.pauseWatchdogForApproval()
        } else {
          this.watchdogPausedForApproval = false
          this.armWatchdog()
        }
        return
      }

      case 'token.delta': {
        this.controller.applyServerEvent(event)
        this.watchdogPausedForApproval = false
        this.armWatchdog()
        return
      }

      case 'pong': {
        if (this.watchdogActive && !this.watchdogPausedForApproval) {
          this.controller.clearWatchdogSlow()
          this.armWatchdog()
        }
        return
      }

      case 'approval.request': {
        this.controller.applyServerEvent(event)
        if ((event.source ?? 'turn') === 'turn') {
          this.pauseWatchdogForApproval()
        }
        return
      }

      case 'approval.resolved': {
        this.controller.applyServerEvent(event)
        const hasForegroundApproval = this.controller
          .getState()
          .pendingApprovals.some((item) => (item.source ?? 'turn') === 'turn')
        if (this.watchdogPausedForApproval && !hasForegroundApproval) {
          this.watchdogPausedForApproval = false
          this.armWatchdog()
        }
        return
      }

      case 'timeline.message': {
        this.controller.applyServerEvent(event)
        if (event.role === 'assistant' && event.is_final !== false) {
          this.pendingPrompt = null
          this.disarmWatchdog()
        }
        return
      }

      case 'turn.error': {
        this.controller.applyServerEvent(event)
        if (event.code !== 'turn_in_progress') {
          this.pendingPrompt = null
          this.disarmWatchdog()
        }
        return
      }

      case 'background.updated': {
        this.controller.applyServerEvent(event)
        return
      }

      case 'settings.updated': {
        this.options.onSettingsUpdated?.(event.scope)
        return
      }

      case 'reminder.updated':
      case 'reminder.deleted':
      case 'reminder.fired': {
        this.options.onReminderEvent?.(event)
        return
      }

      case 'mini_app.updated':
      case 'mini_app.deleted': {
        this.options.onMiniAppEvent?.(event)
        return
      }
    }
  }

  private async reconcileRetryAfterSnapshot(
    ws: WebSocketLike,
    snapshot: SessionSnapshotEvent,
    localLatest: number,
  ): Promise<void> {
    const ok = await this.fetchTimeline(localLatest > 0 ? { afterSeq: localLatest } : {})
    if (this.socket !== ws || this.disposed) {
      return
    }
    const pending = this.pendingPrompt
    this.reconcilingRetry = false
    if (!ok) {
      return
    }
    if (!pending) {
      this.controller.clearRetryState(!snapshot.turn_id)
      return
    }

    // Case 1: Turn is still in-flight on Host Node -> snapshot already hydrated it
    if (snapshot.turn_id) {
      this.pendingPrompt = null
      this.controller.clearRetryState(false)
      this.options.onClearRestoredDraft?.(pending.text)
      return
    }

    // Case 2: Host Node already received (and persisted/completed) this client_msg_id
    if (this.controller.hasMessageWithClientMsgId(pending.clientMsgId)) {
      this.pendingPrompt = null
      this.controller.clearRetryState(true)
      this.options.onClearRestoredDraft?.(pending.text)
      return
    }

    // Case 3: Host Node never received the prompt -> re-send with exact same client_msg_id
    const resent = this.sendWsEvent({
      type: 'prompt.send',
      client_msg_id: pending.clientMsgId,
      text: pending.text,
      ...(pending.attachmentIds.length ? { attachment_ids: pending.attachmentIds } : {}),
    })
    if (resent) {
      this.controller.clearRetryState(false)
      this.armWatchdog()
      this.options.onClearRestoredDraft?.(pending.text)
    }
  }

  private sendWsEvent(event: ClientEvent): boolean {
    if (!this.socket || this.socket.readyState !== WS_OPEN_STATE) {
      return false
    }
    this.socket.send(JSON.stringify(event))
    return true
  }

  private startPingTimer(): void {
    this.clearPingTimer()
    this.pingTimer = setInterval(() => {
      this.sendWsEvent({ type: 'ping', ts: Date.now() })
    }, this.pingIntervalMs)
  }

  private clearPingTimer(): void {
    if (this.pingTimer !== null) {
      clearInterval(this.pingTimer)
      this.pingTimer = null
    }
  }

  private armWatchdog(): void {
    this.clearWatchdogTimers()
    this.watchdogActive = true
    this.watchdogPausedForApproval = false

    this.softWatchdogTimer = setTimeout(() => {
      this.softWatchdogTimer = null
      if (!this.watchdogActive || this.watchdogPausedForApproval) {
        return
      }
      this.controller.markWatchdogSlow()
    }, this.watchdogSoftMs)

    this.hardWatchdogTimer = setTimeout(() => {
      this.hardWatchdogTimer = null
      if (!this.watchdogActive || this.watchdogPausedForApproval) {
        return
      }
      this.handleWatchdogHardTimeout()
    }, this.watchdogHardMs)
  }

  private pauseWatchdogForApproval(): void {
    this.clearWatchdogTimers()
    this.watchdogActive = true
    this.watchdogPausedForApproval = true
  }

  private disarmWatchdog(): void {
    this.clearWatchdogTimers()
    this.watchdogActive = false
    this.watchdogPausedForApproval = false
  }

  private clearWatchdogTimers(): void {
    if (this.softWatchdogTimer !== null) {
      clearTimeout(this.softWatchdogTimer)
      this.softWatchdogTimer = null
    }
    if (this.hardWatchdogTimer !== null) {
      clearTimeout(this.hardWatchdogTimer)
      this.hardWatchdogTimer = null
    }
  }

  private handleWatchdogHardTimeout(): void {
    this.disarmWatchdog()
    this.awaitingManualRetry = true
    this.clearReconnectTimer()
    this.teardownSocket()
    this.connectionStatus = 'disconnected'
    this.controller.markWatchdogTimedOut()
    if (this.pendingPrompt) {
      this.options.onRestoreComposerDraft?.(this.pendingPrompt.text)
    }
    this.emitState()
  }

  private scheduleReconnect(): void {
    if (this.disposed || this.manualDisconnect || this.awaitingManualRetry) {
      return
    }
    if (!this.options.getAccessToken()) {
      this.connectionStatus = 'disconnected'
      this.emitState()
      return
    }
    this.clearReconnectTimer()
    this.connectionStatus = 'reconnecting'
    const delay = computeReconnectDelayMs(this.reconnectAttempt, this.random)
    this.reconnectAttempt += 1
    this.emitState()
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null
      this.connect()
    }, delay)
  }

  private clearReconnectTimer(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
  }

  private teardownSocket(): void {
    this.clearPingTimer()
    if (this.socket !== null) {
      const ws = this.socket
      this.socket = null
      ws.onopen = null
      ws.onmessage = null
      ws.onclose = null
      ws.onerror = null
      ws.close(4000, 'Client closing socket')
    }
  }

  private emitState(): void {
    this.options.onStateChange?.(this.getState())
  }
}
