import type {
  MiniAppDeletedEvent,
  MiniAppUpdatedEvent,
  ReminderDeletedEvent,
  ReminderFiredEvent,
  ReminderRecord,
  ReminderUpdatedEvent,
} from '~/types/generated/types.gen'
import { preloadMascotAssets } from '~/utils/mascot'
import {
  RealtimeSession,
  type RealtimeSessionSnapshot,
} from '~/utils/realtimeSession'

export interface UseTimelineOptions {
  onRestoreComposerDraft?: (text: string) => void
  onClearRestoredDraft?: (expectedText: string) => void
  onSettingsUpdated?: (scope: 'providers' | 'model' | 'autonomy' | 'push' | 'timezone') => void
  onReminderEvent?: (event: ReminderUpdatedEvent | ReminderDeletedEvent | ReminderFiredEvent) => void
  onDueRemindersSnapshot?: (reminders: ReminderRecord[]) => void
  onMiniAppEvent?: (event: MiniAppUpdatedEvent | MiniAppDeletedEvent) => void
}

interface PurrcyWindowOverrides extends Window {
  __PURRCY_WATCHDOG_MS__?: {
    pingIntervalMs?: number
    watchdogSoftMs?: number
    watchdogHardMs?: number
  }
}

export function useTimeline(options: UseTimelineOptions = {}) {
  const { client, activeHostUrl, pairedDevice } = useAuth()

  const elapsedSeconds = ref(0)
  let elapsedTimer: ReturnType<typeof setInterval> | null = null
  let backgroundReconcileTimer: ReturnType<typeof setInterval> | null = null

  const testTimers =
    typeof window !== 'undefined'
      ? (window as PurrcyWindowOverrides).__PURRCY_WATCHDOG_MS__
      : undefined

  const session = new RealtimeSession({
    getHostUrl: () => activeHostUrl.value,
    getAccessToken: () => client.getTokens(activeHostUrl.value)?.accessToken ?? null,
    resolveAccessToken: () => client.getAccessToken(activeHostUrl.value),
    refreshAccessToken: async () => Boolean(await client.refreshSingleFlight(activeHostUrl.value)),
    authorizedFetch: (hostUrl, path, init) => client.authorizedFetch(hostUrl, path, init),
    onStateChange: (next) => {
      snapshot.value = next
    },
    onRestoreComposerDraft: options.onRestoreComposerDraft,
    onClearRestoredDraft: options.onClearRestoredDraft,
    onSettingsUpdated: options.onSettingsUpdated,
    onReminderEvent: options.onReminderEvent,
    onDueRemindersSnapshot: options.onDueRemindersSnapshot,
    onMiniAppEvent: options.onMiniAppEvent,
    timers: testTimers,
  })

  const snapshot = ref<RealtimeSessionSnapshot>(session.getState())

  const elapsedLabel = computed(() => {
    if (!snapshot.value.timeline.activeTurnId) {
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
    () => [snapshot.value.timeline.startedAt, snapshot.value.timeline.activeTurnId] as const,
    ([startedAt, turnId]) => {
      syncElapsedTicker(startedAt, turnId)
    },
  )

  function stopBackgroundReconcile(): void {
    if (backgroundReconcileTimer !== null) {
      clearInterval(backgroundReconcileTimer)
      backgroundReconcileTimer = null
    }
  }

  watch(
    () => snapshot.value.timeline.activeBackgroundTasks.length,
    (count) => {
      if (count === 0) {
        stopBackgroundReconcile()
        return
      }
      if (backgroundReconcileTimer !== null) {
        return
      }
      void session.reconcileBackgroundTasks()
      backgroundReconcileTimer = setInterval(() => {
        void session.reconcileBackgroundTasks()
      }, 5000)
    },
  )

  const onWindowOnline = () => session.handleOnline()
  const onWindowOffline = () => session.handleOffline()
  const onVisibilityChange = () => {
    if (typeof document !== 'undefined') {
      session.handleVisibilityChange(document.visibilityState === 'visible')
    }
  }

  onMounted(() => {
    preloadMascotAssets()
    if (typeof window !== 'undefined') {
      window.addEventListener('online', onWindowOnline)
      window.addEventListener('offline', onWindowOffline)
    }
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVisibilityChange)
    }
    if (pairedDevice.value) {
      void session.fetchTimeline()
      session.connect()
    }
  })

  watch(
    () => [activeHostUrl.value, pairedDevice.value?.deviceId ?? null] as const,
    ([, deviceId]) => {
      session.reset()
      if (deviceId) {
        void session.fetchTimeline()
        session.connect()
      } else {
        session.disconnect()
      }
    },
  )

  onBeforeUnmount(() => {
    if (typeof window !== 'undefined') {
      window.removeEventListener('online', onWindowOnline)
      window.removeEventListener('offline', onWindowOffline)
    }
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
    if (elapsedTimer !== null) {
      clearInterval(elapsedTimer)
      elapsedTimer = null
    }
    stopBackgroundReconcile()
    session.dispose()
  })

  return {
    messages: computed(() => snapshot.value.timeline.messages),
    latestSeq: computed(() => snapshot.value.timeline.latestSeq),
    activeTurnId: computed(() => snapshot.value.timeline.activeTurnId),
    streamingText: computed(() => snapshot.value.timeline.streamingText),
    mascotState: computed(() => snapshot.value.timeline.mascotState),
    stageText: computed(() => snapshot.value.timeline.stageText),
    stageVisible: computed(() => snapshot.value.timeline.stageVisible),
    activeSpriteUrl: computed(() => snapshot.value.timeline.activeSpriteUrl),
    lastError: computed(() => snapshot.value.timeline.lastError),
    watchdogSlow: computed(() => snapshot.value.timeline.watchdogSlow),
    retryAvailable: computed(() => snapshot.value.timeline.retryAvailable),
    pendingApprovals: computed(() => snapshot.value.timeline.pendingApprovals),
    pendingApproval: computed(() => snapshot.value.timeline.pendingApproval),
    activeBackgroundTasks: computed(() => snapshot.value.timeline.activeBackgroundTasks),
    connectionStatus: computed(() => snapshot.value.connectionStatus),
    isOffline: computed(() => snapshot.value.isOffline),
    loadingHistory: computed(() => snapshot.value.loadingHistory),
    hasMoreHistory: computed(() => snapshot.value.hasMoreHistory),
    elapsedLabel,
    sendPrompt: (text: string, attachmentIds: string[] = []) =>
      session.sendPrompt(text, attachmentIds),
    removeAttachment: (attachmentId: string) => session.removeAttachment(attachmentId),
    cancelTurn: () => session.cancelTurn(),
    backgroundTurn: () => session.backgroundTurn(),
    cancelBackgroundTask: (taskId: string) => session.cancelBackgroundTask(taskId),
    respondApproval: (
      approvalId: string,
      decision: 'approve' | 'approve_site_task' | 'approve_standing' | 'approve_task' | 'reject',
    ) => session.respondApproval(approvalId, decision),
    sendHandoffAction: (
      approvalId: string,
      action: 'open_workstation' | 'resume' | 'cancel',
    ) => session.sendHandoffAction(approvalId, action),
    retryStalledTurn: () => session.retryStalledTurn(),
    manualRetry: () => session.manualRetry(),
    loadOlder: () => session.loadOlder(),
    connect: () => session.connect(),
    disconnect: () => session.disconnect(),
  }
}
