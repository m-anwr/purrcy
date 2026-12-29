<script setup lang="ts">
import {
  clearComposerDraft,
  loadComposerDraft,
  saveComposerDraft,
} from '~/utils/composerDraft'
import { MASCOT_POOLS } from '~/utils/mascot'
import {
  isComposerBlockedByProvider,
  shouldShowMissingProviderGuard,
} from '~/utils/providersClient'
import {
  fetchBackgroundTaskTrace,
  fetchTraceScreenshot,
  fetchTurnTrace,
} from '~/utils/tracesClient'
import { MAX_ATTACHMENTS } from '~/utils/attachmentsClient'
import {
  clearStaleNotifications,
  getStoredPushHost,
  retryPendingPushRegistration,
} from '~/utils/pushNotifications'
import { getNativeBridge } from '~/utils/nativeBridge'
import { isOverlayModeQuery, resolveEffectiveAppMode } from '~/utils/overlayMode'
import { canUseServiceWorkerPush } from '~/utils/pwaGuard'
import { canMoveTurnToBackground, getInspectableAssistantSeqs } from '~/utils/timeline'
import type {
  AttachmentLibraryItem,
  AttachmentLibraryResponse,
  MiniAppSummary,
  ReminderCardItem,
  ReminderRecord,
} from '~/types/generated/types.gen'
import MessageComposer from '~/components/MessageComposer.vue'
import CompanionView from '~/components/CompanionView.vue'
import MiniAppsDrawer from '~/components/MiniAppsDrawer.vue'
import MiniAppViewer from '~/components/MiniAppViewer.vue'
import ReminderAlertBanner from '~/components/ReminderAlertBanner.vue'
import RemindersDrawer from '~/components/RemindersDrawer.vue'
import type { SettingsTab } from '~/components/SettingsDrawer.vue'

const { $pwa } = useNuxtApp()
const { client, activeHostUrl, pairedDevice } = useAuth()
const { layout: stageLayout } = useStageLayout()
const { mode: appMode, setMode: setAppMode } = useAppMode()
const {
  hasConfiguredProvider,
  providersLoaded,
  refreshProviders,
  refreshModelSettings,
  refreshAll: refreshProvidersAndModels,
} = useProviders()
const { preference: speechPreference, speak: speakReply } = useSpeech()

const settingsOpen = ref(false)
const settingsTab = ref<SettingsTab>('appearance')
const remindersDrawerOpen = ref(false)
const focusedReminderId = ref<string | null>(null)
const miniAppsDrawerOpen = ref(false)
const isWideViewport = ref(false)
const companionComposerRef = ref<InstanceType<typeof MessageComposer> | null>(null)
const chatComposerRef = ref<InstanceType<typeof MessageComposer> | null>(null)
const route = useRoute()
const isOverlayMode = computed(() =>
  isOverlayModeQuery(route.query as Record<string, string | null | undefined | Array<string | null | undefined>>),
)
const effectiveAppMode = computed(() => resolveEffectiveAppMode(appMode.value, isOverlayMode.value))

const {
  pinnedApps: pinnedMiniApps,
  unpinnedApps: unpinnedMiniApps,
  activeApp: activeMiniApp,
  loading: miniAppsLoading,
  savingState: miniAppSavingState,
  error: miniAppsError,
  refresh: refreshMiniApps,
  openApp: openMiniApp,
  closeApp: closeMiniApp,
  togglePin: toggleMiniAppPin,
  renameApp: renameMiniApp,
  saveState: saveMiniAppState,
  undoApp: undoMiniApp,
  deleteApp: deleteMiniApp,
  applyServerEvent: applyMiniAppServerEvent,
  reset: resetMiniApps,
} = useMiniApps({
  authorizedFetch: (path, init) => client.authorizedFetch(activeHostUrl.value, path, init),
  enabled: () => Boolean(pairedDevice.value),
})

const showMiniAppSplitPane = computed(
  () => Boolean(activeMiniApp.value) && effectiveAppMode.value === 'chat' && isWideViewport.value,
)
const showMiniAppSheet = computed(
  () => Boolean(activeMiniApp.value) && !showMiniAppSplitPane.value,
)

function handleEditMiniAppWithPurrcy(app: MiniAppSummary): void {
  miniAppsDrawerOpen.value = false
  if (!showMiniAppSplitPane.value) {
    closeMiniApp()
  }
  draft.value = `Update my Mini-App "${app.title}" (${app.id}): `
  void nextTick(() => {
    if (effectiveAppMode.value === 'companion') {
      companionComposerRef.value?.focus()
    } else {
      chatComposerRef.value?.focus()
    }
  })
}

async function handleSaveMiniAppState(
  appId: string,
  state: unknown,
  resolve: (ok: boolean, saved?: unknown) => void,
): Promise<void> {
  const saved = await saveMiniAppState(appId, state)
  resolve(Boolean(saved), saved?.state)
}

const {
  openReminders,
  recentCompleted: recentCompletedReminders,
  firingAlerts: firingReminderAlerts,
  loading: remindersLoading,
  error: remindersError,
  dueCount: dueReminderCount,
  bumpClock: bumpRemindersClock,
  refresh: refreshReminders,
  applyDueSnapshot: applyDueRemindersSnapshot,
  applyServerEvent: applyReminderServerEvent,
  dismissAlert: dismissReminderAlert,
  createReminder,
  updateReminder,
  completeReminder,
  snoozeReminder,
  reopenReminder,
  deleteReminder,
  reset: resetReminders,
} = useReminders({
  authorizedFetch: (path, init) => client.authorizedFetch(activeHostUrl.value, path, init),
  enabled: () => Boolean(pairedDevice.value),
})

function openRemindersDrawer(focusId: string | null = null): void {
  focusedReminderId.value = focusId
  remindersDrawerOpen.value = true
}

function handleDiscussReminder(reminder: ReminderRecord): void {
  remindersDrawerOpen.value = false
  dismissReminderAlert(reminder.id)
  draft.value = `About my reminder: ${reminder.title} — `
  void nextTick(() => {
    if (effectiveAppMode.value === 'companion') {
      companionComposerRef.value?.focus()
    } else {
      chatComposerRef.value?.focus()
    }
  })
}

async function handleAcceptReminderOffer(card: ReminderCardItem): Promise<void> {
  await createReminder({
    title: card.title,
    notes: card.notes ?? '',
    remind_at: card.remind_at ?? null,
    recurrence: card.recurrence ?? null,
    priority: card.priority ?? 'urgent',
    source: 'assistant',
  })
}

async function loadAttachmentsLibrary(
  role: 'assistant' | 'all',
): Promise<AttachmentLibraryItem[]> {
  if (!pairedDevice.value) return []
  const resp = await client.authorizedFetch(
    activeHostUrl.value,
    `/api/attachments?role=${encodeURIComponent(role)}&limit=100`,
  )
  if (!resp.ok) {
    throw new Error(`HTTP ${resp.status}`)
  }
  const data = (await resp.json()) as AttachmentLibraryResponse
  return data.attachments ?? []
}

function handleJumpToSeq(seq: number): void {
  handleNotificationRef(String(seq))
}

function openSettings(tab: SettingsTab = 'appearance'): void {
  settingsTab.value = tab
  settingsOpen.value = true
}
const traceDrawerOpen = ref(false)
const inspectedTurnId = ref<string | null>(null)
const bgTraceDrawerOpen = ref(false)
const inspectedBackgroundTaskId = ref<string | null>(null)
const draft = ref(loadComposerDraft())
const timelineScrollEl = ref<HTMLElement | null>(null)

const authFetch = (hostUrl: string, path: string, init?: RequestInit) =>
  client.authorizedFetch(hostUrl, path, init)

function openTurnTrace(turnId: string): void {
  inspectedTurnId.value = turnId
  traceDrawerOpen.value = true
}

function loadTurnTrace(turnId: string) {
  return fetchTurnTrace(
    (hostUrl, path, init) => client.authorizedFetch(hostUrl, path, init),
    activeHostUrl.value,
    turnId,
  )
}

function openBackgroundTaskTrace(taskId: string): void {
  inspectedBackgroundTaskId.value = taskId
  bgTraceDrawerOpen.value = true
}

function loadBackgroundTaskTrace(taskId: string) {
  return fetchBackgroundTaskTrace(
    (hostUrl, path, init) => client.authorizedFetch(hostUrl, path, init),
    activeHostUrl.value,
    taskId,
  )
}

function loadTraceScreenshot(toolRunId: string) {
  return fetchTraceScreenshot(
    (hostUrl, path, init) => client.authorizedFetch(hostUrl, path, init),
    activeHostUrl.value,
    toolRunId,
  )
}

const showMissingProviderStage = computed(() =>
  shouldShowMissingProviderGuard({
    isPaired: Boolean(pairedDevice.value),
    providersLoaded: providersLoaded.value,
    hasConfiguredProvider: hasConfiguredProvider.value,
  }),
)

const composerBlockedByMissingProvider = computed(() =>
  isComposerBlockedByProvider({
    isPaired: Boolean(pairedDevice.value),
    hasConfiguredProvider: hasConfiguredProvider.value,
  }),
)

let unsubscribeNativeNavigate: (() => void) | null = null

onMounted(() => {
  if (pairedDevice.value) {
    void refreshProvidersAndModels()
    if (canUseServiceWorkerPush()) {
      void retryPendingPushRegistration({
        hostUrl: activeHostUrl.value,
        authorizedFetch: authFetch,
      })
    }
  }
  const initialRef = typeof route.query.ref === 'string' ? route.query.ref : null
  const refHostId = typeof route.query.host_id === 'string' ? route.query.host_id : null
  const storedHost = typeof localStorage !== 'undefined' ? getStoredPushHost(localStorage) : null
  // Ignore deep links minted for a different Host Node than this browser's push host.
  if (initialRef && (!refHostId || !storedHost || refHostId === storedHost.hostId)) {
    handleNotificationRef(initialRef)
  }
  const nativeBridge = getNativeBridge()
  if (nativeBridge) {
    unsubscribeNativeNavigate = nativeBridge.onNavigateToRef((ref) => {
      handleNotificationRef(ref)
    })
  }
  if (canUseServiceWorkerPush()) {
    navigator.serviceWorker.addEventListener('message', onServiceWorkerMessage)
    void clearStalePushNotifications()
  }
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', onPageVisibilityChange)
  }
})

watch(draft, (value) => {
  saveComposerDraft(value)
})

const {
  messages,
  latestSeq,
  activeTurnId,
  streamingText,
  mascotState,
  stageText,
  stageVisible,
  activeSpriteUrl,
  retryAvailable,
  pendingApprovals,
  activeBackgroundTasks,
  connectionStatus,
  isOffline,
  loadingHistory,
  hasMoreHistory,
  elapsedLabel,
  sendPrompt,
  removeAttachment,
  cancelTurn,
  backgroundTurn,
  cancelBackgroundTask,
  respondApproval,
  sendHandoffAction,
  manualRetry,
  loadOlder,
} = useTimeline({
  onRestoreComposerDraft: (text) => {
    if (!draft.value.trim()) {
      draft.value = text
    }
  },
  onClearRestoredDraft: (expectedText) => {
    if (draft.value.trim() === expectedText.trim()) {
      draft.value = ''
      clearComposerDraft()
    }
  },
  onSettingsUpdated: (scope) => {
    if (scope === 'providers') {
      void refreshProviders()
    } else if (scope === 'model') {
      void refreshModelSettings()
    }
    // 'autonomy': the Autonomy settings card reloads when opened.
  },
  onReminderEvent: (event) => {
    applyReminderServerEvent(event)
  },
  onDueRemindersSnapshot: (due) => {
    applyDueRemindersSnapshot(due)
  },
  onMiniAppEvent: (event) => {
    applyMiniAppServerEvent(event)
  },
})

let reminderClockTimer: ReturnType<typeof setInterval> | null = null
let wideViewportQuery: MediaQueryList | null = null
function syncWideViewport(): void {
  isWideViewport.value = Boolean(wideViewportQuery?.matches)
}
watch(
  () => [activeHostUrl.value, pairedDevice.value?.deviceId ?? null] as const,
  ([, deviceId]) => {
    if (deviceId) {
      void refreshReminders()
      void refreshMiniApps()
    } else {
      resetReminders()
      resetMiniApps()
    }
  },
  { immediate: true },
)
onMounted(() => {
  reminderClockTimer = setInterval(() => {
    bumpRemindersClock()
  }, 60_000)
  if (typeof window !== 'undefined' && window.matchMedia) {
    wideViewportQuery = window.matchMedia('(min-width: 1024px)')
    syncWideViewport()
    wideViewportQuery.addEventListener?.('change', syncWideViewport)
  }
})
onBeforeUnmount(() => {
  if (reminderClockTimer !== null) {
    clearInterval(reminderClockTimer)
    reminderClockTimer = null
  }
  wideViewportQuery?.removeEventListener?.('change', syncWideViewport)
})

const pendingDeepLinkRef = ref<string | null>(null)

function handleNotificationRef(ref: string | null): void {
  if (!ref) return
  if (/^\d+$/.test(ref)) {
    pendingDeepLinkRef.value = ref
    setAppMode('chat')
    void nextTick(() => scrollToDeepLink())
  } else if (ref.startsWith('bg_')) {
    openBackgroundTaskTrace(ref)
  } else if (ref.startsWith('rem_')) {
    openRemindersDrawer(ref)
  }
  // apr_ refs need no routing: Approval Gates surface via session.snapshot.
}

function scrollToDeepLink(): void {
  const ref = pendingDeepLinkRef.value
  if (!ref) return
  const el = timelineScrollEl.value?.querySelector(`[data-seq="${ref}"]`)
  if (el) {
    el.scrollIntoView({ block: 'center' })
    pendingDeepLinkRef.value = null
  }
}

function onServiceWorkerMessage(event: MessageEvent): void {
  const data = event.data as { type?: string, ref?: string | null } | null
  if (data?.type === 'purrcy:notification-click') {
    handleNotificationRef(data.ref ?? null)
  }
}

function isPageVisible(): boolean {
  return typeof document === 'undefined' || document.visibilityState === 'visible'
}

async function clearStalePushNotifications(): Promise<void> {
  // Only clear what the user has actually seen: a hidden-but-alive PWA still
  // receives Timeline frames over WS and must not close a notification it just showed.
  if (!isPageVisible()) return
  if (!canUseServiceWorkerPush()) return
  try {
    const registration = await navigator.serviceWorker.ready
    await clearStaleNotifications(
      registration,
      latestSeq.value,
      new Set(pendingApprovals.value.map((item) => item.approval_id)),
    )
  } catch {
    // No active service worker (dev mode); nothing to clean up.
  }
}

function onPageVisibilityChange(): void {
  if (isPageVisible()) {
    void clearStalePushNotifications()
  }
}

watch(
  () =>
    [latestSeq.value, pendingApprovals.value.map((item) => item.approval_id).join(',')] as const,
  () => {
    void clearStalePushNotifications()
  },
)

watch(
  () => [messages.value.length, pendingDeepLinkRef.value] as const,
  () => {
    if (pendingDeepLinkRef.value) {
      void nextTick(() => scrollToDeepLink())
    }
  },
  { flush: 'post' },
)

watch(
  () => [activeHostUrl.value, pairedDevice.value?.deviceId ?? null] as const,
  ([, deviceId]) => {
    if (deviceId) {
      void refreshProvidersAndModels()
    }
  },
)


const {
  composerImages,
  composerNotice,
  lightboxImage,
  deletingAttachmentIds,
  attachmentDeleteErrors,
  imagesUploading,
  readyAttachmentIds,
  addImageFiles,
  removeComposerImage,
  clearComposerImages,
  loadAttachmentBlob,
  openImage,
  handleDeleteAttachment,
} = useAttachments({
  authorizedFetch: authFetch,
  hostUrl: () => activeHostUrl.value,
  onAttachmentRemoved: removeAttachment,
})

const inspectableAssistantSeqs = computed(() =>
  getInspectableAssistantSeqs(messages.value, activeTurnId.value),
)

const canMoveToBackground = computed(() =>
  canMoveTurnToBackground(
    messages.value,
    activeTurnId.value,
    streamingText.value,
    activeBackgroundTasks.value,
  ),
)

const timelineContentEl = ref<HTMLElement | null>(null)
let stickToBottom = true
let lastScrollTop = 0

function handleTimelineScroll(): void {
  const el = timelineScrollEl.value
  if (!el) {
    return
  }
  // Only scrolling up releases the pin; async content growth can leave a
  // transient gap even while pinned, so a gap alone must not release it.
  if (el.scrollTop < lastScrollTop - 1) {
    stickToBottom = false
  }
  else if (el.scrollHeight - el.clientHeight - el.scrollTop <= 4) {
    stickToBottom = true
  }
  lastScrollTop = el.scrollTop
}

function scrollToBottom(): void {
  nextTick(() => {
    const el = timelineScrollEl.value
    if (el) {
      stickToBottom = true
      el.scrollTop = el.scrollHeight
      lastScrollTop = el.scrollTop
    }
  })
}

// Markdown and attachment thumbs settle async; stay pinned while at the bottom.
const contentObserver = typeof ResizeObserver !== 'undefined'
  ? new ResizeObserver(() => {
      const el = timelineScrollEl.value
      if (el && stickToBottom) {
        el.scrollTop = el.scrollHeight
      }
    })
  : null

watch(timelineContentEl, (el) => {
  contentObserver?.disconnect()
  if (el) {
    contentObserver?.observe(el)
  }
}, { immediate: true })

onBeforeUnmount(() => {
  contentObserver?.disconnect()
  unsubscribeNativeNavigate?.()
  unsubscribeNativeNavigate = null
  if (canUseServiceWorkerPush()) {
    navigator.serviceWorker.removeEventListener('message', onServiceWorkerMessage)
  }
  if (typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', onPageVisibilityChange)
  }
})

watch(
  () => [messages.value.length, streamingText.value.length] as const,
  () => {
    scrollToBottom()
  },
)

// Switching to chat mode mounts a fresh Timeline scroller; land on the latest message.
watch(effectiveAppMode, (mode) => {
  if (mode === 'chat') {
    scrollToBottom()
  }
})

// Auto-speak only the final assistant reply of a Turn, once the Turn ends.
// Historical messages, streaming chunks, and user bubbles never trigger speech.
let sawActiveTurn = false
let lastAutoSpokenSeq: number | null = null
watch(
  activeTurnId,
  (next) => {
    if (next) {
      sawActiveTurn = true
    }
  },
  { flush: 'sync' },
)
watch(
  () => [
    activeTurnId.value,
    streamingText.value,
    messages.value.length,
    messages.value.at(-1)?.seq ?? null,
    messages.value.at(-1)?.role ?? null,
  ] as const,
  () => {
    if (activeTurnId.value) {
      return
    }
    if (!sawActiveTurn || streamingText.value) {
      return
    }
    sawActiveTurn = false
    const last = messages.value.at(-1)
    if (!last || last.role !== 'assistant' || last.seq === lastAutoSpokenSeq) {
      return
    }
    lastAutoSpokenSeq = last.seq
    const preference = speechPreference.value
    if (!preference.enabled || !preference.autoSpeak) {
      return
    }
    speakReply(last.content)
  },
  { flush: 'post' },
)

function handleFilesPicked(files: File[]): void {
  void addImageFiles(files)
}

const composerPlaceholder = computed(() => {
  if (!pairedDevice.value) {
    return 'Pair this device to send a prompt…'
  }
  if (composerBlockedByMissingProvider.value) {
    return 'Configure an LLM provider in Settings to start chatting…'
  }
  if (activeTurnId.value) {
    return 'Purrcy is working on your Turn…'
  }
  if (connectionStatus.value !== 'connected') {
    return 'Draft saved locally while offline…'
  }
  return 'Message Purrcy…'
})

const canSendComposer = computed(
  () =>
    Boolean(pairedDevice.value)
    && !composerBlockedByMissingProvider.value
    && connectionStatus.value === 'connected'
    && !activeTurnId.value
    && (draft.value.trim().length > 0 || readyAttachmentIds.value.length > 0)
    && !imagesUploading.value,
)

const canAttachComposer = computed(
  () =>
    Boolean(pairedDevice.value)
    && !activeTurnId.value
    && composerImages.value.length < MAX_ATTACHMENTS,
)

function handleSubmit(): void {
  if (
    !pairedDevice.value
    || composerBlockedByMissingProvider.value
    || activeTurnId.value
    || connectionStatus.value !== 'connected'
  ) {
    return
  }
  const text = draft.value.trim()
  if ((!text && readyAttachmentIds.value.length === 0) || imagesUploading.value) {
    return
  }
  if (composerImages.value.some(i => i.status === 'error')) {
    composerNotice.value = 'Remove the failed attachment before sending.'
    return
  }
  if (sendPrompt(text, readyAttachmentIds.value)) {
    draft.value = ''
    clearComposerDraft()
    clearComposerImages()
  }
}

const connectionBadgeColor = computed(() => {
  if (!pairedDevice.value) return 'error'
  if (isOffline.value || connectionStatus.value === 'connecting' || connectionStatus.value === 'reconnecting') {
    return 'warning'
  }
  if (connectionStatus.value === 'connected') return 'success'
  return 'error'
})

const connectionBadgeLabel = computed(() => {
  if (!pairedDevice.value) return 'Not paired'
  if (isOffline.value) return 'Offline'
  if (connectionStatus.value === 'connected') return 'Connected'
  if (connectionStatus.value === 'reconnecting') return 'Reconnecting…'
  if (connectionStatus.value === 'connecting') return 'Connecting…'
  return 'Disconnected'
})

const isDisconnected = computed(
  () =>
    Boolean(pairedDevice.value)
    && (isOffline.value
      || connectionStatus.value === 'disconnected'
      || connectionStatus.value === 'reconnecting'),
)

const disconnectStageText = computed(() => {
  if (isOffline.value) {
    return 'You are offline. Unsent drafts are saved locally.'
  }
  if (connectionStatus.value === 'reconnecting') {
    return 'Host Node unreachable — reconnecting automatically…'
  }
  return 'Disconnected from Host Node.'
})

const effectiveStageVisible = computed(() => {
  if (!pairedDevice.value) return false
  if (isDisconnected.value) return true
  if (showMissingProviderStage.value) return true
  if (composerBlockedByMissingProvider.value) return false
  return stageVisible.value
})

const effectiveMascotState = computed(() => {
  if (isDisconnected.value && !retryAvailable.value) return 'embarrassed'
  if (showMissingProviderStage.value) return 'alert'
  return mascotState.value
})

const effectiveStageText = computed(() => {
  if (isDisconnected.value && !retryAvailable.value) return disconnectStageText.value
  if (showMissingProviderStage.value) {
    return 'Add an LLM provider in Settings to start chatting.'
  }
  return stageText.value
})

const effectiveSpriteUrl = computed(() => {
  if (isDisconnected.value && !retryAvailable.value) {
    return MASCOT_POOLS.embarrassed[0] ?? activeSpriteUrl.value
  }
  if (showMissingProviderStage.value) {
    return MASCOT_POOLS.alert[0] ?? activeSpriteUrl.value
  }
  return activeSpriteUrl.value
})

const effectiveRetryAvailable = computed(() =>
  retryAvailable.value || isDisconnected.value,
)

const effectiveStageActionLabel = computed(() =>
  !isDisconnected.value && showMissingProviderStage.value ? 'Configure provider' : '',
)

const effectivePendingApprovals = computed(() =>
  !isDisconnected.value && !showMissingProviderStage.value ? pendingApprovals.value : [],
)

const effectiveActiveBackgroundTasks = computed(() =>
  !isDisconnected.value && !showMissingProviderStage.value ? activeBackgroundTasks.value : [],
)
</script>

<template>
  <main class="fixed inset-0 flex h-dvh w-full flex-col overflow-hidden bg-muted text-highlighted">
    <ReminderAlertBanner
      :alerts="firingReminderAlerts"
      @done="(id) => void completeReminder(id, 'done')"
      @snooze="(id, mins) => void snoozeReminder(id, { minutes: mins })"
      @discuss="handleDiscussReminder"
      @dismiss="dismissReminderAlert"
    />
    <CompanionView
      v-if="effectiveAppMode === 'companion'"
      class="min-h-0 flex-1"
      :paired="Boolean(pairedDevice)"
      :connection-status="connectionStatus"
      :is-offline="isOffline"
      :is-disconnected="isDisconnected"
      :missing-provider="showMissingProviderStage"
      :status-text="effectiveStageText"
      :mascot-state="effectiveMascotState"
      :active-turn-id="activeTurnId"
      :elapsed-label="elapsedLabel"
      :can-move-to-background="canMoveToBackground"
      :retry-available="effectiveRetryAvailable"
      :action-label="effectiveStageActionLabel"
      :pending-approvals="effectivePendingApprovals"
      :active-background-tasks="effectiveActiveBackgroundTasks"
      :messages="messages"
      :inspectable-assistant-seqs="inspectableAssistantSeqs"
      :load-attachment="loadAttachmentBlob"
      :deleting-attachment-ids="deletingAttachmentIds"
      :attachment-delete-errors="attachmentDeleteErrors"
      :due-reminder-count="dueReminderCount"
      :pinned-mini-app-count="pinnedMiniApps.length"
      @switch-mode="setAppMode('chat')"
      @open-settings="openSettings()"
      @open-reminders="openRemindersDrawer()"
      @open-mini-apps="miniAppsDrawerOpen = true"
      @open-mini-app="(appId) => void openMiniApp(appId)"
      @stop="cancelTurn"
      @move-to-background="backgroundTurn"
      @cancel-background-task="cancelBackgroundTask"
      @inspect-background-task="openBackgroundTaskTrace"
      @retry="manualRetry"
      @action="openSettings('models')"
      @approve="(id) => respondApproval(id, 'approve')"
      @approve-site-task="(id) => respondApproval(id, 'approve_site_task')"
      @approve-standing="(id) => respondApproval(id, 'approve_standing')"
      @approve-task="(id) => respondApproval(id, 'approve_task')"
      @reject="(id) => respondApproval(id, 'reject')"
      @handoff-action="(id, action) => sendHandoffAction(id, action)"
      @open-image="openImage"
      @delete-attachment="handleDeleteAttachment"
      @inspect-trace="openTurnTrace"
    >
      <template #composer>
        <MessageComposer
          ref="companionComposerRef"
          v-model="draft"
          :placeholder="composerPlaceholder"
          :disabled="!pairedDevice || composerBlockedByMissingProvider || Boolean(activeTurnId)"
          :can-send="canSendComposer"
          :can-attach="canAttachComposer"
          :active-turn-id="activeTurnId"
          :composer-images="composerImages"
          :composer-notice="composerNotice"
          @submit="handleSubmit"
          @stop="cancelTurn"
          @files-picked="handleFilesPicked"
          @remove-image="removeComposerImage"
        />
      </template>
    </CompanionView>

    <template v-else>
    <!-- Top bar -->
    <header
      v-if="!isOverlayMode"
      class="flex shrink-0 items-center justify-between gap-2 border-b border-default/80 bg-default/90 px-3 py-3 backdrop-blur-md"
      style="padding-top: max(0.75rem, env(safe-area-inset-top))"
    >
      <div class="flex min-w-0 items-center gap-2.5">
        <img
          src="/icons/app-icon-64.png"
          alt="Purrcy"
          width="36"
          height="36"
          class="size-9 shrink-0 rounded-full"
        >
        <div class="min-w-0">
          <h1 class="truncate text-sm font-semibold leading-tight text-highlighted">
            Purrcy
          </h1>
          <div class="mt-0.5 flex items-center gap-1.5">
            <span
              class="size-2 shrink-0 rounded-full"
              :class="
                connectionBadgeColor === 'success'
                  ? 'bg-success'
                  : connectionBadgeColor === 'warning'
                    ? 'bg-warning'
                    : 'bg-error'
              "
            />
            <span class="truncate text-[11px] font-medium text-muted">
              {{ connectionBadgeLabel }}
            </span>
          </div>
        </div>
      </div>

      <div class="flex shrink-0 items-center gap-1">
        <UButton
          v-if="$pwa?.showInstallPrompt && !$pwa?.isPWAInstalled"
          size="xs"
          color="primary"
          variant="soft"
          icon="i-lucide-download"
          data-testid="pwa-install-button"
          @click="$pwa?.install()"
        >
          Install
        </UButton>
        <UButton
          v-if="!pairedDevice && (messages.length > 0 || Boolean(streamingText))"
          to="/pair"
          size="xs"
          color="primary"
        >
          Pair device
        </UButton>
        <button
          type="button"
          class="relative flex size-9 items-center justify-center rounded-full text-muted transition hover:bg-elevated hover:text-highlighted"
          aria-label="Mini-Apps"
          data-testid="chat-mini-apps-button"
          @click="miniAppsDrawerOpen = true"
        >
          <UIcon
            name="i-lucide-layout-grid"
            class="size-5"
          />
        </button>
        <button
          type="button"
          class="relative flex size-9 items-center justify-center rounded-full text-muted transition hover:bg-elevated hover:text-highlighted"
          aria-label="Reminders"
          data-testid="chat-reminders-button"
          @click="openRemindersDrawer()"
        >
          <UIcon
            name="i-lucide-bell"
            class="size-5"
          />
          <span
            v-if="dueReminderCount > 0"
            data-testid="chat-reminders-badge"
            class="absolute -top-0.5 -right-0.5 flex min-w-4 items-center justify-center rounded-full bg-error px-1 text-[10px] font-bold leading-4 text-white"
          >
            {{ dueReminderCount > 99 ? '99+' : dueReminderCount }}
          </span>
        </button>
        <button
          type="button"
          class="flex size-9 items-center justify-center rounded-full text-muted transition hover:bg-elevated hover:text-highlighted"
          aria-label="Switch to companion mode"
          data-testid="switch-to-companion-button"
          @click="setAppMode('companion')"
        >
          <UIcon
            name="i-lucide-sparkles"
            class="size-5"
          />
        </button>
        <button
          type="button"
          class="flex size-9 items-center justify-center rounded-full text-muted transition hover:bg-elevated hover:text-highlighted"
          aria-label="Settings"
          data-testid="chat-settings-button"
          @click="openSettings()"
        >
          <UIcon
            name="i-lucide-settings"
            class="size-5"
          />
        </button>
      </div>
    </header>

    <!-- Chat body: side-by-side split pane on wide desktop when a Mini-App is open -->
    <div class="flex min-h-0 flex-1 overflow-hidden">
      <div class="flex min-h-0 min-w-0 flex-1 flex-col">
    <!-- Single-thread Timeline; overflow-anchor:none keeps scroll anchoring from fighting the bottom pin -->
    <section
      ref="timelineScrollEl"
      class="min-h-0 flex-1 overflow-y-auto px-4 py-5 [overflow-anchor:none]"
      aria-label="Timeline"
      @scroll="handleTimelineScroll"
    >
      <div
        ref="timelineContentEl"
        class="mx-auto flex w-full max-w-3xl flex-col gap-3"
      >
        <div
          v-if="hasMoreHistory"
          class="flex justify-center pb-2"
        >
          <UButton
            size="xs"
            color="neutral"
            variant="soft"
            :loading="loadingHistory"
            @click="loadOlder"
          >
            Load earlier messages
          </UButton>
        </div>

        <div
          v-if="messages.length === 0 && !streamingText"
          class="my-auto flex flex-col items-center justify-center py-16 text-center text-muted"
        >
          <p class="text-sm font-medium text-default">
            {{
              !pairedDevice
                ? 'Connect this device to your Host Node.'
                : composerBlockedByMissingProvider
                  ? 'Add an LLM provider to get started.'
                  : 'Your single continuous Timeline is ready.'
            }}
          </p>
          <p class="mt-1 max-w-sm text-xs text-muted">
            {{
              !pairedDevice
                ? 'Run `purrcy pair` on your workstation and scan the QR code or enter the Pairing Code.'
                : composerBlockedByMissingProvider
                  ? 'Open Settings → Models & Providers to add an API key or enable local Ollama.'
                  : 'Send a prompt below to start a Turn. Completed replies stay clean and clutter-free.'
            }}
          </p>
          <UButton
            v-if="!pairedDevice"
            to="/pair"
            class="mt-4"
            size="sm"
          >
            Pair this device
          </UButton>
        </div>

        <TimelineBubble
          v-for="msg in messages"
          :key="msg.seq"
          :seq="msg.seq"
          :role="msg.role"
          :content="msg.content"
          :created-at="msg.created_at"
          :turn-id="msg.turn_id"
          :attachments="msg.attachments ?? []"
          :reminder-cards="msg.reminder_cards ?? []"
          :mini-app-cards="msg.mini_app_cards ?? []"
          :load-attachment="loadAttachmentBlob"
          :can-delete-attachment="true"
          :deleting-attachment-ids="deletingAttachmentIds"
          :attachment-delete-errors="attachmentDeleteErrors"
          :show-inspect-trace="inspectableAssistantSeqs.has(msg.seq)"
          @inspect-trace="openTurnTrace"
          @open-image="openImage"
          @delete-attachment="handleDeleteAttachment"
          @accept-reminder-offer="handleAcceptReminderOffer"
          @undo-reminder="(id) => void deleteReminder(id)"
          @edit-reminder="(id) => openRemindersDrawer(id)"
          @open-mini-app="(appId) => void openMiniApp(appId)"
        />

        <!-- Live streaming assistant bubble -->
        <TimelineBubble
          v-if="streamingText"
          role="assistant"
          :content="streamingText"
          :created-at="new Date().toISOString()"
        />
      </div>
    </section>

    <!-- Floating Status Stage anchored directly above composer bar -->
    <div class="shrink-0">
      <FloatingStatusStage
        :layout="stageLayout"
        :visible="effectiveStageVisible"
        :mascot-state="effectiveMascotState"
        :stage-text="effectiveStageText"
        :sprite-url="effectiveSpriteUrl"
        :active-turn-id="activeTurnId"
        :can-move-to-background="canMoveToBackground"
        :elapsed-label="elapsedLabel"
        :retry-available="effectiveRetryAvailable"
        :action-label="effectiveStageActionLabel"
        :pending-approvals="effectivePendingApprovals"
        :active-background-tasks="effectiveActiveBackgroundTasks"
        @cancel="cancelTurn"
        @move-to-background="backgroundTurn"
        @cancel-background-task="cancelBackgroundTask"
        @inspect-background-task="openBackgroundTaskTrace"
        @retry="manualRetry"
        @action="openSettings('models')"
        @approve="(id) => respondApproval(id, 'approve')"
        @approve-site-task="(id) => respondApproval(id, 'approve_site_task')"
        @approve-standing="(id) => respondApproval(id, 'approve_standing')"
        @approve-task="(id) => respondApproval(id, 'approve_task')"
        @reject="(id) => respondApproval(id, 'reject')"
        @handoff-action="(id, action) => sendHandoffAction(id, action)"
      />
    </div>

    <!-- Composer bar respecting safe-area insets -->
    <footer
      class="shrink-0 border-t border-default/80 bg-default/95 px-4 pt-3 backdrop-blur-md"
      style="
        padding-bottom: max(0.75rem, env(safe-area-inset-bottom));
        padding-left: max(1rem, env(safe-area-inset-left));
        padding-right: max(1rem, env(safe-area-inset-right));
      "
    >
      <div class="mx-auto w-full max-w-3xl">
        <MessageComposer
          ref="chatComposerRef"
          v-model="draft"
          :placeholder="composerPlaceholder"
          :disabled="!pairedDevice || composerBlockedByMissingProvider || Boolean(activeTurnId)"
          :can-send="canSendComposer"
          :can-attach="canAttachComposer"
          :active-turn-id="activeTurnId"
          :composer-images="composerImages"
          :composer-notice="composerNotice"
          @submit="handleSubmit"
          @stop="cancelTurn"
          @files-picked="handleFilesPicked"
          @remove-image="removeComposerImage"
        />
      </div>
    </footer>
      </div>

      <MiniAppViewer
        v-if="showMiniAppSplitPane && activeMiniApp"
        :app="activeMiniApp"
        :saving-state="miniAppSavingState"
        mode="split"
        class="w-1/2 max-w-2xl shrink-0"
        @close="closeMiniApp"
        @toggle-pin="(id, pinned) => void toggleMiniAppPin(id, pinned)"
        @undo="(id) => void undoMiniApp(id)"
        @edit-with-purrcy="handleEditMiniAppWithPurrcy"
        @save-state="handleSaveMiniAppState"
      />
    </div>
    </template>

    <MiniAppViewer
      v-if="showMiniAppSheet && activeMiniApp"
      :app="activeMiniApp"
      :saving-state="miniAppSavingState"
      mode="sheet"
      @close="closeMiniApp"
      @toggle-pin="(id, pinned) => void toggleMiniAppPin(id, pinned)"
      @undo="(id) => void undoMiniApp(id)"
      @edit-with-purrcy="handleEditMiniAppWithPurrcy"
      @save-state="handleSaveMiniAppState"
    />

    <ImageLightbox
      :lightbox="lightboxImage"
      :can-delete="Boolean(lightboxImage?.attachmentId)"
      :deleting="Boolean(lightboxImage?.attachmentId && deletingAttachmentIds.includes(lightboxImage.attachmentId))"
      :error="lightboxImage?.attachmentId ? (attachmentDeleteErrors[lightboxImage.attachmentId] ?? null) : null"
      @close="lightboxImage = null"
      @delete="lightboxImage?.attachmentId && handleDeleteAttachment(lightboxImage.attachmentId)"
    />

    <!-- Overlay Settings & Turn Trace drawers (keep live Timeline & WebSocket mounted) -->
    <SettingsDrawer v-if="!isOverlayMode" v-model:open="settingsOpen" v-model:tab="settingsTab" />
    <RemindersDrawer
      v-if="!isOverlayMode"
      v-model:open="remindersDrawerOpen"
      :open-reminders="openReminders"
      :recent-completed="recentCompletedReminders"
      :loading="remindersLoading"
      :error="remindersError"
      :focus-reminder-id="focusedReminderId"
      @create="(payload) => void createReminder(payload)"
      @update="(id, payload) => void updateReminder(id, payload)"
      @complete="(id, status) => void completeReminder(id, status)"
      @snooze="(id, payload) => void snoozeReminder(id, payload)"
      @reopen="(id) => void reopenReminder(id)"
      @delete="(id) => void deleteReminder(id)"
      @discuss="handleDiscussReminder"
      @refresh="() => void refreshReminders()"
    />
    <MiniAppsDrawer
      v-if="!isOverlayMode"
      v-model:open="miniAppsDrawerOpen"
      :pinned-apps="pinnedMiniApps"
      :unpinned-apps="unpinnedMiniApps"
      :loading="miniAppsLoading"
      :error="miniAppsError"
      :load-attachments="loadAttachmentsLibrary"
      :load-attachment-blob="loadAttachmentBlob"
      :deleting-attachment-ids="deletingAttachmentIds"
      @open-app="(id) => void openMiniApp(id)"
      @toggle-pin="(id, pinned) => void toggleMiniAppPin(id, pinned)"
      @rename="(id, title) => void renameMiniApp(id, title)"
      @edit-with-purrcy="handleEditMiniAppWithPurrcy"
      @delete="(id) => void deleteMiniApp(id)"
      @refresh="() => void refreshMiniApps()"
      @open-image="openImage"
      @delete-attachment="handleDeleteAttachment"
      @jump-to-seq="handleJumpToSeq"
    />
    <TurnTraceDrawer
      v-model:open="traceDrawerOpen"
      :turn-id="inspectedTurnId"
      :fetch-trace="loadTurnTrace"
      :fetch-screenshot="loadTraceScreenshot"
    />
    <BackgroundTaskTraceDrawer
      v-model:open="bgTraceDrawerOpen"
      :task-id="inspectedBackgroundTaskId"
      :fetch-trace="loadBackgroundTaskTrace"
      :fetch-screenshot="loadTraceScreenshot"
      @cancel-task="cancelBackgroundTask"
    />
  </main>
</template>
