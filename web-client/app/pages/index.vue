<script setup lang="ts">
const { activeHostUrl, pairedDevice } = useAuth()
const { layout: stageLayout } = useStageLayout()
const {
  messages,
  activeTurnId,
  streamingText,
  mascotState,
  stageText,
  stageVisible,
  activeSpriteUrl,
  connectionStatus,
  loadingHistory,
  hasMoreHistory,
  elapsedLabel,
  sendPrompt,
  cancelTurn,
  loadOlder,
} = useTimeline()

const settingsOpen = ref(false)
const draft = ref('')
const timelineScrollEl = ref<HTMLElement | null>(null)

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
  if (!pairedDevice.value || activeTurnId.value || connectionStatus.value !== 'connected') {
    return
  }
  const text = draft.value.trim()
  if (!text) {
    return
  }
  if (sendPrompt(text)) {
    draft.value = ''
  }
}

const connectionBadgeColor = computed(() => {
  if (connectionStatus.value === 'connected') return 'success'
  if (connectionStatus.value === 'connecting') return 'warning'
  return 'neutral'
})

const connectionBadgeLabel = computed(() => {
  if (!pairedDevice.value) return 'Not paired'
  if (connectionStatus.value === 'connected') return 'Connected'
  if (connectionStatus.value === 'connecting') return 'Connecting…'
  return 'Offline'
})
</script>

<template>
  <main class="flex h-dvh w-full flex-col overflow-hidden bg-slate-950 text-slate-100">
    <!-- Top bar -->
    <header
      class="flex shrink-0 items-center justify-between gap-3 border-b border-slate-800/80 bg-slate-950/90 px-4 py-3 backdrop-blur-md"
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
          <p class="truncate text-xs text-slate-400">
            {{ pairedDevice ? `${pairedDevice.deviceName} · ${activeHostUrl}` : 'Pair with your Host Node to start chatting' }}
          </p>
        </div>
      </div>

      <div class="flex shrink-0 items-center gap-2">
        <UButton
          v-if="!pairedDevice"
          to="/pair"
          size="sm"
          color="primary"
        >
          Pair device
        </UButton>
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
          class="my-auto flex flex-col items-center justify-center py-16 text-center text-slate-400"
        >
          <p class="text-sm font-medium text-slate-200">
            {{ pairedDevice ? 'Your single continuous Timeline is ready.' : 'Connect this browser to your Host Node.' }}
          </p>
          <p class="mt-1 max-w-sm text-xs text-slate-400">
            {{
              pairedDevice
                ? 'Send a prompt below to start a Turn. Completed replies stay clean and clutter-free.'
                : 'Run `purrcy pair` on your workstation and scan the QR code or enter the Pairing Code.'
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
        />

        <!-- Live streaming assistant bubble -->
        <TimelineBubble
          v-if="streamingText"
          role="assistant"
          :content="streamingText"
          :created-at="new Date().toISOString()"
          streaming
        />
      </div>
    </section>

    <!-- Floating Status Stage anchored directly above composer bar -->
    <div class="shrink-0">
      <FloatingStatusStage
        :layout="stageLayout"
        :visible="stageVisible"
        :mascot-state="mascotState"
        :stage-text="stageText"
        :sprite-url="activeSpriteUrl"
        :active-turn-id="activeTurnId"
        :elapsed-label="elapsedLabel"
        @cancel="cancelTurn"
      />
    </div>

    <!-- Composer bar respecting safe-area insets -->
    <footer
      class="shrink-0 border-t border-slate-800/80 bg-slate-950/95 px-4 pt-3 backdrop-blur-md"
      style="
        padding-bottom: max(0.75rem, env(safe-area-inset-bottom));
        padding-left: max(1rem, env(safe-area-inset-left));
        padding-right: max(1rem, env(safe-area-inset-right));
      "
    >
      <form
        class="mx-auto flex w-full max-w-3xl items-center gap-2"
        @submit.prevent="handleSubmit"
      >
        <UInput
          v-model="draft"
          class="flex-1"
          size="lg"
          :disabled="!pairedDevice || connectionStatus !== 'connected' || Boolean(activeTurnId)"
          :placeholder="
            !pairedDevice
              ? 'Pair this device to send a prompt…'
              : activeTurnId
                ? 'Purrcy is working on your Turn…'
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
          :disabled="!pairedDevice || connectionStatus !== 'connected' || !draft.trim()"
        >
          Send
        </UButton>
      </form>
    </footer>

    <!-- Overlay Settings drawer (keeps live Timeline & WebSocket mounted) -->
    <SettingsDrawer v-model:open="settingsOpen" />
  </main>
</template>
