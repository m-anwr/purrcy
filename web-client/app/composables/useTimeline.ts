import type {
  ClientEvent,
  ServerEvent,
  TimelineResponse,
} from '~/types/generated/types.gen'
import { preloadMascotAssets } from '~/utils/mascot'
import { TimelineController, type TimelineStateSnapshot } from '~/utils/timeline'

export type WsConnectionStatus = 'disconnected' | 'connecting' | 'connected'

function buildWsUrl(hostUrl: string): string {
  const normalized = hostUrl.trim().replace(/\/+$/, '')
  const wsBase = normalized.replace(/^http:\/\//i, 'ws://').replace(/^https:\/\//i, 'wss://')
  return `${wsBase}/ws/agent`
}

function generateClientMsgId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `msg_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`
}

export function useTimeline() {
  const { client, activeHostUrl, pairedDevice } = useAuth()

  const connectionStatus = ref<WsConnectionStatus>('disconnected')
  const loadingHistory = ref(false)
  const hasMoreHistory = ref(false)
  const elapsedSeconds = ref(0)

  const controller = new TimelineController({
    onChange: (next) => {
      state.value = next
    },
  })
  const state = ref<TimelineStateSnapshot>(controller.getState())

  let socket: WebSocket | null = null
  let elapsedTimer: ReturnType<typeof setInterval> | null = null
  let pingTimer: ReturnType<typeof setInterval> | null = null

  const elapsedLabel = computed(() => {
    if (!state.value.activeTurnId) {
      return ''
    }
    const secs = elapsedSeconds.value
    if (secs < 60) {
      return `${secs}s`
    }
    const mins = Math.floor(secs / 60)
    const rem = secs % 60
    return `${mins}m ${rem}s`
  })

  function syncElapsedTicker(startedAt: string | null, activeTurnId: string | null): void {
    if (elapsedTimer !== null) {
      clearInterval(elapsedTimer)
      elapsedTimer = null
    }
    if (!activeTurnId || !startedAt) {
      elapsedSeconds.value = 0
      return
    }
    const startMs = Date.parse(startedAt)
    const update = () => {
      if (Number.isNaN(startMs)) {
        elapsedSeconds.value = 0
        return
      }
      elapsedSeconds.value = Math.max(0, Math.floor((Date.now() - startMs) / 1000))
    }
    update()
    elapsedTimer = setInterval(update, 1000)
  }

  watch(
    () => [state.value.startedAt, state.value.activeTurnId] as const,
    ([startedAt, turnId]) => {
      syncElapsedTicker(startedAt, turnId)
    },
  )

  function clearPingTimer(): void {
    if (pingTimer !== null) {
      clearInterval(pingTimer)
      pingTimer = null
    }
  }

  function disconnect(): void {
    clearPingTimer()
    if (socket !== null) {
      socket.onopen = null
      socket.onmessage = null
      socket.onclose = null
      socket.onerror = null
      socket.close()
      socket = null
    }
    connectionStatus.value = 'disconnected'
  }

  async function fetchTimeline(params: { afterSeq?: number; beforeSeq?: number; limit?: number } = {}): Promise<void> {
    if (!pairedDevice.value) {
      return
    }
    loadingHistory.value = true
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
      const resp = await client.authorizedFetch(
        activeHostUrl.value,
        `/api/timeline${query ? `?${query}` : ''}`,
        { method: 'GET' },
      )
      if (!resp.ok) {
        return
      }
      const data = (await resp.json()) as TimelineResponse
      controller.mergeHistory(data.messages)
      if (params.afterSeq === undefined) {
        hasMoreHistory.value = data.has_more
      }
    } finally {
      loadingHistory.value = false
    }
  }

  async function loadOlder(): Promise<void> {
    const first = state.value.messages[0]
    if (!first || !hasMoreHistory.value || loadingHistory.value) {
      return
    }
    await fetchTimeline({ beforeSeq: first.seq, limit: 50 })
  }

  function sendWsEvent(event: ClientEvent): boolean {
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      return false
    }
    socket.send(JSON.stringify(event))
    return true
  }

  async function connect(): Promise<void> {
    disconnect()
    preloadMascotAssets()

    const tokens = client.getTokens(activeHostUrl.value)
    if (!tokens) {
      return
    }

    connectionStatus.value = 'connecting'
    const wsUrl = buildWsUrl(activeHostUrl.value)
    const ws = new WebSocket(wsUrl)
    socket = ws

    ws.onopen = () => {
      if (socket !== ws) return
      const freshTokens = client.getTokens(activeHostUrl.value)
      if (!freshTokens) {
        disconnect()
        return
      }
      const hello: ClientEvent = { type: 'auth.hello', token: freshTokens.accessToken }
      ws.send(JSON.stringify(hello))
    }

    ws.onmessage = (event: MessageEvent) => {
      if (socket !== ws) return
      try {
        const parsed = JSON.parse(String(event.data)) as ServerEvent
        if (parsed.type === 'session.snapshot') {
          connectionStatus.value = 'connected'
          clearPingTimer()
          pingTimer = setInterval(() => {
            sendWsEvent({ type: 'ping', ts: Date.now() })
          }, 5000)
          const localLatest = state.value.latestSeq
          if (parsed.latest_seq > localLatest) {
            void fetchTimeline(localLatest > 0 ? { afterSeq: localLatest } : {})
          }
        }
        controller.applyServerEvent(parsed)
      } catch {
        // Ignore malformed frames
      }
    }

    ws.onclose = (ev: CloseEvent) => {
      if (socket !== ws) return
      clearPingTimer()
      socket = null
      connectionStatus.value = 'disconnected'
      if (ev.code === 4401) {
        void client.refreshSingleFlight(activeHostUrl.value).then((refreshed) => {
          if (refreshed) {
            void connect()
          }
        })
      }
    }

    ws.onerror = () => {
      if (socket !== ws) return
      connectionStatus.value = 'disconnected'
    }
  }

  function sendPrompt(text: string): boolean {
    const trimmed = text.trim()
    if (!trimmed) {
      return false
    }
    return sendWsEvent({
      type: 'prompt.send',
      client_msg_id: generateClientMsgId(),
      text: trimmed,
    })
  }

  function cancelTurn(): boolean {
    const turnId = state.value.activeTurnId
    if (!turnId) {
      return false
    }
    return sendWsEvent({
      type: 'turn.cancel',
      turn_id: turnId,
    })
  }

  onMounted(() => {
    preloadMascotAssets()
    if (pairedDevice.value) {
      void fetchTimeline()
      void connect()
    }
  })

  watch(
    () => [activeHostUrl.value, pairedDevice.value?.deviceId ?? null] as const,
    ([, deviceId]) => {
      controller.reset()
      if (deviceId) {
        void fetchTimeline()
        void connect()
      } else {
        disconnect()
      }
    },
  )

  onBeforeUnmount(() => {
    disconnect()
    if (elapsedTimer !== null) {
      clearInterval(elapsedTimer)
      elapsedTimer = null
    }
    controller.dispose()
  })

  return {
    messages: computed(() => state.value.messages),
    latestSeq: computed(() => state.value.latestSeq),
    activeTurnId: computed(() => state.value.activeTurnId),
    streamingText: computed(() => state.value.streamingText),
    mascotState: computed(() => state.value.mascotState),
    stageText: computed(() => state.value.stageText),
    stageVisible: computed(() => state.value.stageVisible),
    activeSpriteUrl: computed(() => state.value.activeSpriteUrl),
    lastError: computed(() => state.value.lastError),
    connectionStatus,
    loadingHistory,
    hasMoreHistory,
    elapsedLabel,
    sendPrompt,
    cancelTurn,
    loadOlder,
    connect,
    disconnect,
  }
}
