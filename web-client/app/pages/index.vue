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
import {
  ACCEPTED_IMAGE_TYPES,
  MAX_ATTACHMENTS,
  deleteAttachment,
  fetchAttachmentBlob,
  isAcceptedImage,
  uploadAttachment,
} from '~/utils/attachmentsClient'
import { canMoveTurnToBackground, getInspectableAssistantSeqs } from '~/utils/timeline'

const { $pwa } = useNuxtApp()
const { client, activeHostUrl, pairedDevice } = useAuth()
const { layout: stageLayout } = useStageLayout()
const {
  hasConfiguredProvider,
  providersLoaded,
  refreshProviders,
  refreshModelSettings,
  refreshAll: refreshProvidersAndModels,
} = useProviders()

const settingsOpen = ref(false)
const traceDrawerOpen = ref(false)
const inspectedTurnId = ref<string | null>(null)
const bgTraceDrawerOpen = ref(false)
const inspectedBackgroundTaskId = ref<string | null>(null)
const draft = ref(loadComposerDraft())
const timelineScrollEl = ref<HTMLElement | null>(null)

interface ComposerImage {
  key: string
  previewUrl: string
  status: 'uploading' | 'ready' | 'error'
  attachmentId: string | null
  error: string | null
}

const composerImages = ref<ComposerImage[]>([])
const fileInput = ref<HTMLInputElement | null>(null)
const dragActive = ref(false)
const lightboxImage = ref<{ url: string, alt: string, caption: string, attachmentId?: string } | null>(null)
const deletingAttachmentIds = ref<string[]>([])
const attachmentDeleteErrors = ref<Record<string, string>>({})
const composerNotice = ref<string | null>(null)
const authFetch = (hostUrl: string, path: string, init?: RequestInit) =>
  client.authorizedFetch(hostUrl, path, init)

const imagesUploading = computed(() => composerImages.value.some(i => i.status === 'uploading'))
const readyAttachmentIds = computed(() =>
  composerImages.value.flatMap(i => (i.attachmentId ? [i.attachmentId] : [])),
)

async function addImageFiles(files: File[]): Promise<void> {
  composerNotice.value = null
  const images = files.filter(isAcceptedImage)
  if (images.length < files.length) {
    composerNotice.value = 'Only JPEG, PNG, WebP and GIF images can be attached.'
  }
  const room = MAX_ATTACHMENTS - composerImages.value.length
  if (images.length > room) {
    composerNotice.value = `You can attach up to ${MAX_ATTACHMENTS} images.`
  }
  for (const file of images.slice(0, Math.max(room, 0))) {
    const entry = reactive<ComposerImage>({
      key: crypto.randomUUID(),
      previewUrl: URL.createObjectURL(file),
      status: 'uploading',
      attachmentId: null,
      error: null,
    })
    composerImages.value.push(entry)
    try {
      const item = await uploadAttachment(authFetch, activeHostUrl.value, file)
      entry.attachmentId = item.attachment_id
      entry.status = 'ready'
    }
    catch (error) {
      entry.status = 'error'
      entry.error = error instanceof Error ? error.message : 'Upload failed'
    }
  }
}

function removeComposerImage(key: string): void {
  const idx = composerImages.value.findIndex(i => i.key === key)
  const entry = composerImages.value[idx]
  if (!entry) return
  composerImages.value.splice(idx, 1)
  URL.revokeObjectURL(entry.previewUrl)
  if (entry.attachmentId) {
    void deleteAttachment(authFetch, activeHostUrl.value, entry.attachmentId).catch(() => {})
  }
}

function clearComposerImages(): void {
  for (const entry of composerImages.value) URL.revokeObjectURL(entry.previewUrl)
  composerImages.value = []
}

function onFilePicked(event: Event): void {
  const input = event.target as HTMLInputElement
  void addImageFiles(Array.from(input.files ?? []))
  input.value = ''
}

function onPaste(event: ClipboardEvent): void {
  const files = Array.from(event.clipboardData?.files ?? []).filter(isAcceptedImage)
  if (files.length) {
    event.preventDefault()
    void addImageFiles(files)
  }
}

function onDrop(event: DragEvent): void {
  dragActive.value = false
  const files = Array.from(event.dataTransfer?.files ?? [])
  if (files.length) void addImageFiles(files)
}

function loadAttachmentBlob(attachmentId: string): Promise<Blob | null> {
  return fetchAttachmentBlob(authFetch, activeHostUrl.value, attachmentId)
}

function openImage(url: string, attachmentId: string): void {
  lightboxImage.value = {
    url,
    alt: 'Attached image',
    caption: 'Attached image',
    attachmentId,
  }
}

async function handleDeleteAttachment(attachmentId: string): Promise<void> {
  if (deletingAttachmentIds.value.includes(attachmentId)) {
    return
  }
  deletingAttachmentIds.value = [...deletingAttachmentIds.value, attachmentId]
  const { [attachmentId]: _cleared, ...restErrors } = attachmentDeleteErrors.value
  attachmentDeleteErrors.value = restErrors
  try {
    await deleteAttachment(authFetch, activeHostUrl.value, attachmentId)
    removeAttachment(attachmentId)
    if (lightboxImage.value?.attachmentId === attachmentId) {
      lightboxImage.value = null
    }
  }
  catch (error) {
    attachmentDeleteErrors.value = {
      ...attachmentDeleteErrors.value,
      [attachmentId]: error instanceof Error ? error.message : 'Failed to delete attachment',
    }
  }
  finally {
    deletingAttachmentIds.value = deletingAttachmentIds.value.filter(id => id !== attachmentId)
  }
}

onBeforeUnmount(clearComposerImages)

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

onMounted(() => {
  if (pairedDevice.value) {
    void refreshProvidersAndModels()
  }
})

watch(
  () => [activeHostUrl.value, pairedDevice.value?.deviceId ?? null] as const,
  ([, deviceId]) => {
    if (deviceId) {
      void refreshProvidersAndModels()
    }
  },
)

watch(draft, (value) => {
  saveComposerDraft(value)
})

const {
  messages,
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
    } else {
      void refreshModelSettings()
    }
  },
})

const inspectableAssistantSeqs = computed(() =>
  getInspectableAssistantSeqs(messages.value, activeTurnId.value),
)

const canMoveToBackground = computed(() =>
  canMoveTurnToBackground(messages.value, activeTurnId.value, streamingText.value),
)

function scrollToBottom(): void {
  nextTick(() => {
    const el = timelineScrollEl.value
    if (el) {
      el.scrollTop = el.scrollHeight
    }
  })
}

watch(
  () => [messages.value.length, streamingText.value.length] as const,
  () => {
    scrollToBottom()
  },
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
    composerNotice.value = 'Remove the failed image before sending.'
    return
  }
  if (sendPrompt(text, readyAttachmentIds.value)) {
    draft.value = ''
    clearComposerDraft()
    clearComposerImages()
  }
}

const connectionBadgeColor = computed(() => {
  if (connectionStatus.value === 'connected') return 'success'
  if (connectionStatus.value === 'connecting' || connectionStatus.value === 'reconnecting') {
    return 'warning'
  }
  return 'neutral'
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
    <!-- Top bar -->
    <header
      class="flex shrink-0 items-center justify-between gap-3 border-b border-default/80 bg-default/90 px-4 py-3 backdrop-blur-md"
      style="padding-top: max(0.75rem, env(safe-area-inset-top))"
    >
      <div class="flex min-w-0 items-center gap-3">
        <img
          src="/icons/app-icon-64.png"
          alt="Purrcy"
          width="32"
          height="32"
          class="h-8 w-8 shrink-0 rounded-lg"
        >
        <div class="min-w-0">
          <div class="flex items-center gap-2">
            <h1 class="truncate text-base font-semibold">
              Purrcy
            </h1>
            <UBadge
              :color="connectionBadgeColor"
              variant="subtle"
              size="xs"
            >
              {{ connectionBadgeLabel }}
            </UBadge>
          </div>
          <p class="truncate text-xs text-muted">
            {{ pairedDevice ? `${pairedDevice.deviceName} · ${activeHostUrl}` : 'Pair with your Host Node to start chatting' }}
          </p>
        </div>
      </div>

      <div class="flex shrink-0 items-center gap-2">
        <UButton
          v-if="$pwa?.showInstallPrompt && !$pwa?.isPWAInstalled"
          size="sm"
          color="primary"
          variant="soft"
          icon="i-lucide-download"
          data-testid="pwa-install-button"
          @click="$pwa?.install()"
        >
          Install
        </UButton>
        <UButton
          v-if="!pairedDevice"
          to="/pair"
          size="sm"
          color="primary"
        >
          Pair device
        </UButton>
        <ThemeToggleButton />
        <UButton
          color="neutral"
          variant="soft"
          size="sm"
          @click="settingsOpen = true"
        >
          Settings
        </UButton>
      </div>
    </header>

    <!-- Single-thread Timeline -->
    <section
      ref="timelineScrollEl"
      class="min-h-0 flex-1 overflow-y-auto px-4 py-5"
      aria-label="Timeline"
    >
      <div class="mx-auto flex w-full max-w-3xl flex-col gap-3">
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
                ? 'Connect this browser to your Host Node.'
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
          :role="msg.role"
          :content="msg.content"
          :created-at="msg.created_at"
          :turn-id="msg.turn_id"
          :attachments="msg.attachments ?? []"
          :load-attachment="loadAttachmentBlob"
          :can-delete-attachment="true"
          :deleting-attachment-ids="deletingAttachmentIds"
          :attachment-delete-errors="attachmentDeleteErrors"
          :show-inspect-trace="inspectableAssistantSeqs.has(msg.seq)"
          @inspect-trace="openTurnTrace"
          @open-image="openImage"
          @delete-attachment="handleDeleteAttachment"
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
        @action="settingsOpen = true"
        @approve="(id) => respondApproval(id, 'approve')"
        @approve-site-task="(id) => respondApproval(id, 'approve_site_task')"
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
      <form
        class="mx-auto flex w-full max-w-3xl flex-wrap items-center gap-2 rounded-xl"
        :class="dragActive ? 'ring-2 ring-primary' : ''"
        @submit.prevent="handleSubmit"
        @paste="onPaste"
        @dragover.prevent="dragActive = true"
        @dragleave="dragActive = false"
        @drop.prevent="onDrop"
      >
        <div
          v-if="composerImages.length || composerNotice"
          class="flex w-full flex-wrap items-center gap-2"
        >
          <div
            v-for="img in composerImages"
            :key="img.key"
            data-testid="composer-image"
            class="relative size-16 overflow-hidden rounded-lg border border-default"
            :class="img.status === 'error' ? 'border-error' : ''"
            :title="img.error ?? undefined"
          >
            <img
              :src="img.previewUrl"
              alt="Attachment preview"
              class="size-full object-cover"
              :class="img.status === 'uploading' ? 'opacity-50' : ''"
            >
            <button
              type="button"
              class="absolute right-0.5 top-0.5 flex size-5 items-center justify-center rounded-full bg-black/70 text-xs text-white"
              aria-label="Remove image"
              @click="removeComposerImage(img.key)"
            >
              ×
            </button>
          </div>
          <p
            v-if="composerNotice"
            class="text-xs text-warning"
          >
            {{ composerNotice }}
          </p>
        </div>
        <input
          ref="fileInput"
          type="file"
          class="hidden"
          multiple
          :accept="ACCEPTED_IMAGE_TYPES.join(',')"
          data-testid="composer-file-input"
          @change="onFilePicked"
        >
        <UButton
          type="button"
          icon="i-lucide-image-plus"
          color="neutral"
          variant="ghost"
          size="lg"
          aria-label="Attach images"
          :disabled="!pairedDevice || Boolean(activeTurnId) || composerImages.length >= MAX_ATTACHMENTS"
          @click="fileInput?.click()"
        />
        <UInput
          v-model="draft"
          class="flex-1"
          size="lg"
          :disabled="!pairedDevice || composerBlockedByMissingProvider || Boolean(activeTurnId)"
          :placeholder="
            !pairedDevice
              ? 'Pair this device to send a prompt…'
              : composerBlockedByMissingProvider
                ? 'Configure an LLM provider in Settings to start chatting…'
                : activeTurnId
                  ? 'Purrcy is working on your Turn…'
                  : connectionStatus !== 'connected'
                    ? 'Draft saved locally while offline…'
                    : 'Message Purrcy…'
          "
        />
        <UButton
          v-if="activeTurnId"
          type="button"
          color="error"
          variant="soft"
          size="lg"
          @click="cancelTurn"
        >
          Stop
        </UButton>
        <UButton
          v-else
          type="submit"
          color="primary"
          size="lg"
          :disabled="
            !pairedDevice
              || composerBlockedByMissingProvider
              || connectionStatus !== 'connected'
              || (!draft.trim() && readyAttachmentIds.length === 0)
              || imagesUploading
          "
        >
          Send
        </UButton>
      </form>
    </footer>

    <BrowserScreenshotLightbox
      :lightbox="lightboxImage"
      :can-delete="Boolean(lightboxImage?.attachmentId)"
      :deleting="Boolean(lightboxImage?.attachmentId && deletingAttachmentIds.includes(lightboxImage.attachmentId))"
      :error="lightboxImage?.attachmentId ? (attachmentDeleteErrors[lightboxImage.attachmentId] ?? null) : null"
      @close="lightboxImage = null"
      @delete="lightboxImage?.attachmentId && handleDeleteAttachment(lightboxImage.attachmentId)"
    />

    <!-- Overlay Settings & Turn Trace drawers (keep live Timeline & WebSocket mounted) -->
    <SettingsDrawer v-model:open="settingsOpen" />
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
