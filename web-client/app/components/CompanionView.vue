<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type {
  BackgroundTaskSnapshot,
  MascotState,
  PendingApprovalSnapshot,
  TimelineMessageItem,
} from '../types/generated/types.gen'
import { useSpeech } from '../composables/useSpeech'
import { startMeowScheduler, stopMeowScheduler } from '../utils/catSounds'
import { CHAT_MARKDOWN_OPTIONS, CHAT_MARKDOWN_PLUGINS } from '../utils/chatMarkdown'
import { POSE_URLS, mascotStateLabel, poseForMascot } from '../utils/companionMascot'
import {
  compactDragOffset,
  expandedDragOffset,
  shouldCollapseFromSwipe,
  shouldExpandFromSwipe,
} from '../utils/companionSheet'
import ApprovalGateCard from './ApprovalGateCard.vue'
import AttachmentThumb from './AttachmentThumb.vue'
import BackgroundTaskTray from './BackgroundTaskTray.vue'
import CompanionMascot from './CompanionMascot.vue'

const props = withDefaults(
  defineProps<{
    paired: boolean
    connectionStatus: string
    isOffline: boolean
    isDisconnected: boolean
    missingProvider: boolean
    statusText: string
    mascotState: MascotState | 'idle'
    activeTurnId: string | null
    elapsedLabel?: string
    canMoveToBackground?: boolean
    retryAvailable?: boolean
    actionLabel?: string
    pendingApprovals?: PendingApprovalSnapshot[]
    activeBackgroundTasks?: BackgroundTaskSnapshot[]
    messages?: TimelineMessageItem[]
    inspectableAssistantSeqs?: Set<number>
    loadAttachment?: (attachmentId: string) => Promise<Blob | null>
    deletingAttachmentIds?: string[]
    attachmentDeleteErrors?: Record<string, string>
    dueReminderCount?: number
    pinnedMiniAppCount?: number
  }>(),
  {
    elapsedLabel: '',
    canMoveToBackground: false,
    retryAvailable: false,
    actionLabel: '',
    pendingApprovals: () => [],
    activeBackgroundTasks: () => [],
    messages: () => [],
    inspectableAssistantSeqs: () => new Set<number>(),
    loadAttachment: undefined,
    deletingAttachmentIds: () => [],
    attachmentDeleteErrors: () => ({}),
    dueReminderCount: 0,
    pinnedMiniAppCount: 0,
  },
)

const emit = defineEmits<{
  switchMode: []
  openSettings: []
  openReminders: []
  openMiniApps: []
  openMiniApp: [appId: string]
  stop: []
  moveToBackground: []
  cancelBackgroundTask: [taskId: string]
  inspectBackgroundTask: [taskId: string]
  retry: []
  action: []
  approve: [approvalId: string]
  approveSiteTask: [approvalId: string]
  approveStanding: [approvalId: string]
  approveTask: [approvalId: string]
  reject: [approvalId: string]
  handoffAction: [approvalId: string, action: 'open_workstation' | 'resume' | 'cancel']
  openImage: [url: string, attachmentId: string]
  deleteAttachment: [attachmentId: string]
  inspectTrace: [turnId: string]
}>()

const sheetExpanded = ref(false)
const sheetScrollEl = ref<HTMLElement | null>(null)
const captionEl = ref<HTMLElement | null>(null)
const captionOverflow = ref(false)
const backgroundDrawerOpen = ref(false)
const dragKind = ref<'compact' | 'expanded' | null>(null)
const dragDeltaY = ref(0)
const dragOffset = ref(0)
let dragStartY: number | null = null

const latestAssistant = computed<TimelineMessageItem | null>(() => {
  for (let i = props.messages.length - 1; i >= 0; i -= 1) {
    const msg = props.messages[i]
    if (msg?.role === 'assistant') {
      return msg
    }
  }
  return null
})

const latestMiniAppCards = computed(() => latestAssistant.value?.mini_app_cards ?? [])

const approvalQueue = computed(() => props.pendingApprovals)
const activeApproval = computed(() => approvalQueue.value[0] ?? null)
const approvalQueueCount = computed(() => approvalQueue.value.length)
const hasApproval = computed(() => Boolean(activeApproval.value))
const backgroundTaskCount = computed(() => props.activeBackgroundTasks.length)
const showBackgroundTray = computed(
  () => backgroundDrawerOpen.value && backgroundTaskCount.value > 0,
)

watch(backgroundTaskCount, (count) => {
  if (count === 0) {
    backgroundDrawerOpen.value = false
  }
})

const showStatus = computed(
  () =>
    Boolean(props.activeTurnId)
    || hasApproval.value
    || props.retryAvailable
    || Boolean(props.actionLabel)
    || props.isDisconnected
    || props.missingProvider,
)

const latestHasCaption = computed(
  () => Boolean(latestAssistant.value?.caption && latestAssistant.value.caption !== latestAssistant.value.content),
)
const latestAttachments = computed(() => latestAssistant.value?.attachments ?? [])
const hasMore = computed(() => {
  const msg = latestAssistant.value
  if (!msg) {
    return false
  }
  return latestHasCaption.value || captionOverflow.value || latestAttachments.value.length > 0
})

const captionText = computed(() => {
  const msg = latestAssistant.value
  if (!msg) {
    return ''
  }
  const text = msg.caption || msg.content
  if (!text.trim() && latestAttachments.value.length) {
    return latestAttachments.value.some(att => att.kind === 'file')
      ? 'Shared an attachment'
      : 'Shared an image'
  }
  return text
})

const canInspectLatest = computed(() => {
  const msg = latestAssistant.value
  return Boolean(msg && msg.turn_id && props.inspectableAssistantSeqs.has(msg.seq))
})

const {
  supported,
  speaking,
  activeKey,
  preference,
  speak,
  stop,
} = useSpeech()

const speechKey = computed(() => `companion:${latestAssistant.value?.seq ?? ''}`)

const canSpeak = computed(
  () =>
    Boolean(latestAssistant.value?.content.trim())
    && supported.value
    && preference.value.enabled,
)

const isSpeakingLatest = computed(
  () => speaking.value && activeKey.value === speechKey.value,
)

function handleToggleSpeech(): void {
  if (!canSpeak.value || !latestAssistant.value) {
    return
  }
  if (isSpeakingLatest.value) {
    stop()
    return
  }
  speak(latestAssistant.value.content, speechKey.value)
}

const visibleAttachmentDeleteError = computed(() => {
  for (const att of latestAttachments.value) {
    const err = props.attachmentDeleteErrors[att.attachment_id]
    if (err) {
      return err
    }
  }
  return null
})

const miniPoseUrl = computed(() => POSE_URLS[poseForMascot(props.mascotState, false)])

const statusPillLabel = computed(() => {
  if (!props.paired) {
    return 'Not paired'
  }
  if (props.isOffline) {
    return 'Offline'
  }
  if (props.connectionStatus === 'reconnecting') {
    return 'Reconnecting…'
  }
  if (props.connectionStatus === 'connecting') {
    return 'Connecting…'
  }
  if (props.connectionStatus === 'disconnected') {
    return 'Disconnected'
  }
  return mascotStateLabel(props.mascotState)
})

const connectionState = computed(() => {
  if (!props.paired) return 'unpaired'
  if (props.connectionStatus === 'connected' && !props.isOffline) return 'connected'
  return props.connectionStatus
})

const statusPillTone = computed(() => {
  if (!props.paired || connectionState.value === 'disconnected' || props.missingProvider) {
    return 'bg-error'
  }
  if (
    props.isOffline
    || connectionState.value === 'reconnecting'
    || connectionState.value === 'connecting'
    || props.mascotState === 'alert'
  ) {
    return 'bg-warning'
  }
  return 'bg-primary'
})

function measureOverflow(): void {
  const el = captionEl.value
  if (!el) {
    captionOverflow.value = false
    return
  }
  captionOverflow.value = el.scrollHeight > el.clientHeight + 1
}

watch(
  () => [latestAssistant.value?.seq, latestAssistant.value?.content, latestAssistant.value?.caption] as const,
  () => {
    void nextTick(measureOverflow)
  },
  { immediate: true },
)

watch(
  () => props.activeTurnId,
  (turnId) => {
    if (turnId) {
      sheetExpanded.value = false
    }
  },
)

watch(
  () => latestAssistant.value?.seq ?? null,
  () => {
    sheetExpanded.value = false
  },
)

function expandSheet(): void {
  if (!hasMore.value) {
    return
  }
  backgroundDrawerOpen.value = false
  sheetExpanded.value = true
  void nextTick(() => {
    if (sheetScrollEl.value) {
      sheetScrollEl.value.scrollTop = 0
    }
  })
}

function collapseSheet(): void {
  sheetExpanded.value = false
}

function toggleBackgroundDrawer(): void {
  if (backgroundTaskCount.value === 0) {
    backgroundDrawerOpen.value = false
    return
  }
  backgroundDrawerOpen.value = !backgroundDrawerOpen.value
}

function isInteractiveTarget(target: EventTarget | null): boolean {
  return target instanceof Element && Boolean(target.closest('button, a, input, textarea, label'))
}

function startDrag(event: PointerEvent, kind: 'compact' | 'expanded'): void {
  if (event.pointerType === 'mouse' && event.button !== 0) {
    return
  }
  dragKind.value = kind
  dragStartY = event.clientY
  dragDeltaY.value = 0
  dragOffset.value = 0
  window.addEventListener('pointermove', onDragMove)
  window.addEventListener('pointerup', onDragEnd)
  window.addEventListener('pointercancel', onDragEnd)
}

function onCompactPointerDown(event: PointerEvent): void {
  if (isInteractiveTarget(event.target) || !hasMore.value) {
    return
  }
  startDrag(event, 'compact')
}

function onExpandedPointerDown(event: PointerEvent): void {
  if (isInteractiveTarget(event.target)) {
    return
  }
  if (sheetScrollEl.value && sheetScrollEl.value.scrollTop > 0) {
    return
  }
  startDrag(event, 'expanded')
}

function onDragMove(event: PointerEvent): void {
  if (dragStartY === null) {
    return
  }
  dragDeltaY.value = event.clientY - dragStartY
  dragOffset.value = dragKind.value === 'compact'
    ? compactDragOffset(dragDeltaY.value)
    : expandedDragOffset(dragDeltaY.value)
}

function cleanupDrag(): void {
  window.removeEventListener('pointermove', onDragMove)
  window.removeEventListener('pointerup', onDragEnd)
  window.removeEventListener('pointercancel', onDragEnd)
  dragKind.value = null
  dragStartY = null
  dragOffset.value = 0
}

function onDragEnd(): void {
  const kind = dragKind.value
  const delta = dragDeltaY.value
  dragDeltaY.value = 0
  cleanupDrag()
  if (kind === 'compact' && shouldExpandFromSwipe(delta) && hasMore.value) {
    expandSheet()
  }
  else if (kind === 'expanded' && shouldCollapseFromSwipe(delta)) {
    collapseSheet()
  }
}

onMounted(() => {
  window.addEventListener('resize', measureOverflow)
  startMeowScheduler()
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', measureOverflow)
  cleanupDrag()
  stopMeowScheduler()
})
</script>

<template>
  <div class="flex h-full w-full flex-col bg-muted text-highlighted">
    <header
      class="flex shrink-0 items-center justify-between gap-2 px-3 py-3"
      style="padding-top: max(0.75rem, env(safe-area-inset-top))"
    >
      <button
        v-if="sheetExpanded && latestAssistant"
        type="button"
        data-testid="docked-cat-badge"
        aria-label="Collapse Reading Sheet"
        class="flex min-w-0 flex-1 items-center gap-2.5 rounded-full text-left"
        @click="collapseSheet"
      >
        <span class="flex size-10 shrink-0 items-center justify-center overflow-hidden rounded-full border border-default bg-default shadow-sm">
          <img
            :src="miniPoseUrl"
            alt=""
            aria-hidden="true"
            class="size-9 object-contain"
          >
        </span>
        <span class="min-w-0">
          <span class="block truncate text-xs font-semibold text-highlighted">Purrcy Note</span>
          <span class="block truncate text-[11px] text-muted">{{ captionText }}</span>
        </span>
      </button>
      <component
        :is="backgroundTaskCount > 0 ? 'button' : 'div'"
        v-else
        :type="backgroundTaskCount > 0 ? 'button' : undefined"
        data-testid="companion-status-pill"
        :data-connection-status="connectionState"
        :aria-expanded="backgroundTaskCount > 0 ? showBackgroundTray : undefined"
        :aria-label="backgroundTaskCount > 0 ? `Background tasks: ${backgroundTaskCount}. Toggle task list` : undefined"
        class="inline-flex min-w-0 items-center gap-2 rounded-full border border-default bg-default px-3 py-1.5 shadow-xs"
        :class="{ 'transition hover:border-primary/40 hover:bg-elevated': backgroundTaskCount > 0 }"
        @click="toggleBackgroundDrawer"
      >
        <span
          class="size-2.5 shrink-0 rounded-full"
          :class="statusPillTone"
        />
        <span class="truncate text-xs font-semibold text-highlighted">{{ statusPillLabel }}</span>
        <span
          v-if="backgroundTaskCount > 0"
          data-testid="pill-background-count"
          class="inline-flex shrink-0 items-center gap-1 rounded-full bg-primary/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-primary ring-1 ring-primary/30"
        >
          {{ backgroundTaskCount }} bg {{ showBackgroundTray ? '▾' : '▸' }}
        </span>
      </component>

      <div class="flex shrink-0 items-center gap-1">
        <UButton
          v-if="!paired"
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
          data-testid="companion-mini-apps-button"
          @click="emit('openMiniApps')"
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
          data-testid="companion-reminders-button"
          @click="emit('openReminders')"
        >
          <UIcon
            name="i-lucide-bell"
            class="size-5"
          />
          <span
            v-if="dueReminderCount > 0"
            data-testid="companion-reminders-badge"
            class="absolute -top-0.5 -right-0.5 flex min-w-4 items-center justify-center rounded-full bg-error px-1 text-[10px] font-bold leading-4 text-white"
          >
            {{ dueReminderCount > 99 ? '99+' : dueReminderCount }}
          </span>
        </button>
        <button
          type="button"
          class="flex size-9 items-center justify-center rounded-full text-muted transition hover:bg-elevated hover:text-highlighted"
          aria-label="Switch to chat mode"
          data-testid="switch-to-chat-button"
          @click="emit('switchMode')"
        >
          <UIcon
            name="i-lucide-message-circle-more"
            class="size-5"
          />
        </button>
        <button
          type="button"
          class="flex size-9 items-center justify-center rounded-full text-muted transition hover:bg-elevated hover:text-highlighted"
          aria-label="Settings"
          data-testid="companion-settings-button"
          @click="emit('openSettings')"
        >
          <UIcon
            name="i-lucide-settings"
            class="size-5"
          />
        </button>
      </div>
    </header>

    <div
      v-if="sheetExpanded && latestAssistant"
      class="mx-auto flex min-h-0 w-full max-w-lg flex-1 flex-col px-4 pb-2"
    >
      <section
        data-testid="reading-sheet"
        class="companion-sheet flex min-h-0 flex-1 flex-col overflow-hidden rounded-3xl border border-default bg-default shadow-sm"
        :class="{ 'is-dragging': dragKind === 'expanded' }"
        :style="dragKind === 'expanded' && dragOffset ? { transform: `translateY(${dragOffset}px)` } : undefined"
      >
        <div
          class="companion-sheet-handle flex shrink-0 cursor-grab flex-col items-center pb-1 pt-2.5 active:cursor-grabbing"
          style="touch-action: none"
          @pointerdown="onExpandedPointerDown"
        >
          <div class="h-1.5 w-10 rounded-full bg-primary/25" />
        </div>
        <div
          ref="sheetScrollEl"
          class="min-h-0 flex-1 touch-pan-y overflow-y-auto px-5 pb-2 select-text"
          style="touch-action: pan-y"
          @pointerdown="onExpandedPointerDown"
        >
          <div
            v-if="latestAttachments.length && loadAttachment"
            data-testid="companion-sheet-attachments"
            class="mb-3 flex flex-wrap gap-2"
            :class="{ 'mb-0': !latestAssistant.content }"
          >
            <template
              v-for="att in latestAttachments"
              :key="att.attachment_id"
            >
              <AttachmentThumb
                v-if="(att.kind ?? 'image') === 'image'"
                :load="() => loadAttachment!(att.attachment_id)"
                :width="att.width ?? 160"
                :height="att.height ?? 120"
                :alt="att.filename || 'Attached image'"
                :deletable="true"
                :deleting="deletingAttachmentIds.includes(att.attachment_id)"
                @open="(url) => emit('openImage', url, att.attachment_id)"
                @delete="emit('deleteAttachment', att.attachment_id)"
              />
              <AttachmentFileCard
                v-else
                :filename="att.filename || 'attachment'"
                :mime-type="att.mime_type"
                :byte-size="att.byte_size"
                :load="() => loadAttachment!(att.attachment_id)"
                :deletable="true"
                :deleting="deletingAttachmentIds.includes(att.attachment_id)"
                tone="assistant"
                @delete="emit('deleteAttachment', att.attachment_id)"
              />
            </template>
          </div>
          <p
            v-if="visibleAttachmentDeleteError"
            role="alert"
            data-testid="attachment-delete-error"
            class="mb-2 text-xs text-error"
          >
            {{ visibleAttachmentDeleteError }}
          </p>
          <Markdown
            v-if="latestAssistant.content"
            :value="latestAssistant.content"
            :options="CHAT_MARKDOWN_OPTIONS"
            :plugins="CHAT_MARKDOWN_PLUGINS"
            class="break-words text-sm leading-relaxed *:first:mt-0 *:last:mb-0"
            data-testid="reading-sheet-markdown"
          />
          <p
            v-else-if="!latestAttachments.length"
            data-testid="attachment-removed-placeholder"
            class="text-xs italic text-muted"
          >
            Attachment removed
          </p>
          <div
            v-if="latestMiniAppCards.length > 0"
            data-testid="companion-sheet-mini-app-cards"
            class="mt-3 flex flex-col gap-2"
          >
            <div
              v-for="card in latestMiniAppCards"
              :key="`${card.app_id}-${card.version}-${card.action}`"
              class="flex items-center justify-between gap-2 rounded-xl border border-primary/30 bg-primary/5 px-3 py-2 text-xs"
            >
              <div class="flex min-w-0 items-center gap-2">
                <UIcon
                  name="i-lucide-layout-grid"
                  class="size-4 shrink-0 text-primary"
                />
                <span class="truncate font-semibold text-highlighted">
                  {{ card.title }}
                </span>
              </div>
              <UButton
                size="xs"
                color="primary"
                variant="soft"
                data-testid="companion-sheet-mini-app-open"
                @click="emit('openMiniApp', card.app_id)"
              >
                Open
              </UButton>
            </div>
          </div>
          <div
            v-if="canInspectLatest || canSpeak"
            class="mt-3 flex flex-wrap items-center gap-2"
          >
            <button
              v-if="canInspectLatest && latestAssistant.turn_id"
              type="button"
              data-testid="companion-inspect-trace"
              class="rounded-md px-1.5 py-0.5 text-[11px] font-medium text-muted transition hover:text-primary focus:text-primary focus:outline-none"
              @click="emit('inspectTrace', latestAssistant.turn_id)"
            >
              Inspect trace
            </button>
            <button
              v-if="canSpeak"
              type="button"
              data-testid="companion-sheet-speak-btn"
              :aria-label="isSpeakingLatest ? 'Stop speaking this reply' : 'Speak this reply'"
              :aria-pressed="isSpeakingLatest"
              class="inline-flex items-center gap-1.5 rounded-full border border-default bg-muted px-4 py-1.5 text-xs font-bold text-primary transition hover:bg-elevated active:scale-95"
              @click="handleToggleSpeech"
            >
              <UIcon
                :name="isSpeakingLatest ? 'i-lucide-square' : 'i-lucide-volume-2'"
                class="size-3.5"
                aria-hidden="true"
              />
              <span>{{ isSpeakingLatest ? 'Stop' : 'Speak' }}</span>
            </button>
          </div>
        </div>
        <div class="shrink-0 border-t border-default/70 p-3">
          <button
            type="button"
            data-testid="collapse-sheet-button"
            class="flex w-full items-center justify-center gap-1.5 rounded-full border border-default bg-muted px-4 py-1.5 text-xs font-semibold text-highlighted transition hover:bg-elevated active:scale-95"
            @click="collapseSheet"
          >
            <span>Collapse</span>
            <UIcon
              name="i-lucide-chevron-down"
              class="size-3.5"
            />
          </button>
        </div>
      </section>
    </div>

    <div
      v-else
      class="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 overflow-y-auto px-4 pb-2"
    >
      <CompanionMascot :mascot-state="mascotState" />

      <section
        data-testid="response-box"
        aria-live="polite"
        class="companion-sheet w-full max-w-lg rounded-3xl border border-default bg-default px-5 py-4 shadow-sm"
        :class="{ 'is-dragging': dragKind === 'compact' }"
        :style="dragKind === 'compact' && dragOffset ? { transform: `translateY(${dragOffset}px)` } : undefined"
        @pointerdown="onCompactPointerDown"
      >
        <BackgroundTaskTray
          v-if="showBackgroundTray"
          :tasks="activeBackgroundTasks"
          class="mb-3 text-left"
          @cancel-task="emit('cancelBackgroundTask', $event)"
          @inspect-task="emit('inspectBackgroundTask', $event)"
        />
        <template v-if="showStatus">
          <div class="flex flex-wrap items-center justify-center gap-2 text-center">
            <span
              class="size-2 shrink-0 rounded-full"
              :class="{
                'bg-warning': mascotState === 'alert',
                'bg-error': mascotState === 'embarrassed',
                'bg-primary': mascotState !== 'alert' && mascotState !== 'embarrassed',
              }"
            />
            <p
              data-testid="response-status-text"
              class="m-0 text-sm font-semibold text-highlighted"
            >
              {{ statusText }}
            </p>
            <span
              v-if="activeApproval?.background_task_title"
              class="rounded-full bg-primary/15 px-2 py-0.5 text-[11px] font-semibold text-primary ring-1 ring-primary/30"
            >
              {{ activeApproval.background_task_title }}
            </span>
            <span
              v-if="activeApproval?.tool_name"
              class="rounded-full bg-warning/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-warning ring-1 ring-warning/40"
            >
              {{ activeApproval.tool_name }}
            </span>
            <span
              v-if="approvalQueueCount > 1"
              class="rounded-full bg-elevated px-2 py-0.5 font-mono text-[11px] font-semibold text-muted ring-1 ring-default"
            >
              1 of {{ approvalQueueCount }}
            </span>
            <button
              v-if="activeTurnId && backgroundTaskCount > 0"
              type="button"
              data-testid="background-count-badge"
              :aria-expanded="showBackgroundTray"
              class="rounded-full bg-primary/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-primary ring-1 ring-primary/30 hover:bg-primary/25"
              @click="toggleBackgroundDrawer"
            >
              +{{ backgroundTaskCount }} bg
            </button>
            <span
              v-if="activeTurnId && elapsedLabel"
              class="font-mono text-[11px] text-warning"
            >
              {{ elapsedLabel }}
            </span>
          </div>

          <p
            v-if="activeApproval"
            data-testid="approval-summary"
            class="m-0 mt-1 text-center text-xs text-warning"
          >
            {{ activeApproval.action_summary }}
          </p>

          <div
            v-if="!hasApproval && (activeTurnId || retryAvailable || actionLabel)"
            class="mt-3 flex flex-wrap items-center justify-center gap-2"
          >
            <button
              v-if="activeTurnId && canMoveToBackground"
              type="button"
              data-testid="move-to-background-btn"
              aria-label="Move to background"
              title="Move to background"
              class="inline-flex size-8 items-center justify-center rounded-full bg-primary/15 text-primary ring-1 ring-primary/30 hover:bg-primary/25"
              @click="emit('moveToBackground')"
            >
              <UIcon
                name="i-lucide-picture-in-picture-2"
                class="size-4"
              />
            </button>
            <button
              v-if="activeTurnId"
              type="button"
              data-testid="response-stop-button"
              aria-label="Stop"
              title="Stop"
              class="inline-flex size-8 items-center justify-center rounded-full bg-elevated text-default hover:bg-accented"
              @click="emit('stop')"
            >
              <UIcon
                name="i-lucide-square"
                class="size-3.5 fill-current"
              />
            </button>
            <button
              v-if="!hasApproval && !activeTurnId && retryAvailable"
              type="button"
              data-testid="stage-retry-btn"
              class="rounded-full bg-error/15 px-3.5 py-1.5 text-xs font-semibold text-error ring-1 ring-error/40 hover:bg-error/25"
              @click="emit('retry')"
            >
              Retry
            </button>
            <button
              v-else-if="!hasApproval && !activeTurnId && actionLabel"
              type="button"
              data-testid="stage-action-btn"
              class="rounded-full bg-warning/15 px-3.5 py-1.5 text-xs font-semibold text-warning ring-1 ring-warning/50 hover:bg-warning/25"
              @click="emit('action')"
            >
              {{ actionLabel }}
            </button>
          </div>

          <ApprovalGateCard
            v-if="activeApproval"
            :approval="activeApproval"
            class="mt-3 text-left"
            @approve="emit('approve', $event)"
            @approve-site-task="emit('approveSiteTask', $event)"
            @approve-standing="emit('approveStanding', $event)"
            @approve-task="emit('approveTask', $event)"
            @reject="emit('reject', $event)"
            @handoff-action="(id, action) => emit('handoffAction', id, action)"
          />
        </template>

        <template v-else-if="latestAssistant">
          <p
            ref="captionEl"
            data-testid="response-caption"
            class="line-clamp-4 whitespace-pre-wrap break-words text-center text-[15px] font-medium leading-snug tracking-tight text-highlighted"
          >
            {{ captionText }}
          </p>
          <div
            v-if="hasMore || canSpeak || latestMiniAppCards.length > 0"
            class="mt-3 flex flex-wrap items-center justify-center gap-2"
          >
            <button
              v-for="card in latestMiniAppCards"
              :key="`${card.app_id}-${card.version}-${card.action}`"
              type="button"
              data-testid="companion-response-mini-app-open"
              class="inline-flex items-center gap-1.5 rounded-full bg-primary px-4 py-1.5 text-xs font-bold text-inverted transition hover:opacity-90 active:scale-95"
              @click="emit('openMiniApp', card.app_id)"
            >
              <UIcon
                name="i-lucide-layout-grid"
                class="size-3.5"
              />
              <span>Open {{ card.title }}</span>
            </button>
            <button
              v-if="hasMore"
              type="button"
              data-testid="read-more-button"
              class="inline-flex items-center gap-1.5 rounded-full border border-default bg-muted px-4 py-1.5 text-xs font-bold text-primary transition hover:bg-elevated active:scale-95"
              @click="expandSheet"
            >
              <span>Read more</span>
              <UIcon
                name="i-lucide-arrow-up-right"
                class="size-3.5"
              />
            </button>
            <button
              v-if="canSpeak"
              type="button"
              data-testid="companion-speak-btn"
              :aria-label="isSpeakingLatest ? 'Stop speaking this reply' : 'Speak this reply'"
              :aria-pressed="isSpeakingLatest"
              class="inline-flex items-center gap-1.5 rounded-full border border-default bg-muted px-4 py-1.5 text-xs font-bold text-primary transition hover:bg-elevated active:scale-95"
              @click="handleToggleSpeech"
            >
              <UIcon
                :name="isSpeakingLatest ? 'i-lucide-square' : 'i-lucide-volume-2'"
                class="size-3.5"
                aria-hidden="true"
              />
              <span>{{ isSpeakingLatest ? 'Stop' : 'Speak' }}</span>
            </button>
          </div>
        </template>

        <template v-else-if="!paired">
          <p
            data-testid="response-unpaired"
            class="text-center text-[15px] font-medium leading-snug tracking-tight text-highlighted"
          >
            Connect this device to your Host Node to start chatting.
          </p>
        </template>

        <template v-else>
          <p
            data-testid="response-empty"
            class="text-center text-[15px] font-medium leading-snug tracking-tight text-highlighted"
          >
            Meow! Ask me anything—short replies stay compact here, and long ones open in a Reading Sheet.
          </p>
        </template>
      </section>
    </div>

    <footer
      class="shrink-0 px-3 pb-3 pt-1"
      style="
        padding-bottom: max(0.75rem, env(safe-area-inset-bottom));
        padding-left: max(0.75rem, env(safe-area-inset-left));
        padding-right: max(0.75rem, env(safe-area-inset-right));
      "
    >
      <div class="mx-auto w-full max-w-lg">
        <slot name="composer" />
      </div>
    </footer>
  </div>
</template>

<style scoped>
.companion-sheet {
  transition: transform 180ms cubic-bezier(0.22, 1, 0.36, 1);
}

.companion-sheet.is-dragging {
  transition: none;
}

@media (prefers-reduced-motion: reduce) {
  .companion-sheet {
    transition: none;
  }
}
</style>
