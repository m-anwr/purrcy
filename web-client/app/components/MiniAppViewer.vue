<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { MiniAppRecord } from '../types/generated/types.gen'
import { buildSandboxedMiniAppHtml } from '../utils/miniAppSandbox'

const props = withDefaults(
  defineProps<{
    app: MiniAppRecord
    savingState?: boolean
    mode?: 'split' | 'sheet'
  }>(),
  {
    savingState: false,
    mode: 'split',
  },
)

const emit = defineEmits<{
  close: []
  togglePin: [appId: string, pinned: boolean]
  undo: [appId: string]
  editWithPurrcy: [app: MiniAppRecord]
  saveState: [appId: string, state: unknown, resolve: (ok: boolean, saved?: unknown) => void]
}>()

const iframeEl = ref<HTMLIFrameElement | null>(null)
const reloadNonce = ref(0)

function makeToken(): string {
  return `ma_${Math.random().toString(36).slice(2)}_${Date.now().toString(36)}`
}

const bridgeToken = ref(makeToken())
const renderedHtml = ref('')
const lastLocalStateJson = ref<string | null>(null)

function rebuildFrame(): void {
  bridgeToken.value = makeToken()
  lastLocalStateJson.value = null
  renderedHtml.value = buildSandboxedMiniAppHtml(
    props.app.html,
    bridgeToken.value,
    props.app.state ?? {},
  )
}

// Rebuild iframe ONLY when app ID, HTML source, or manual reload actually changes
// (use an array of getter sources so Vue compares each value individually, never on state/pin updates)
watch(
  [() => props.app.id, () => props.app.html, reloadNonce],
  () => {
    rebuildFrame()
  },
  { immediate: true },
)

// Push live external state changes into the running iframe without reloading it
watch(
  () => props.app.state,
  (nextState) => {
    const serialized = JSON.stringify(nextState ?? {})
    if (lastLocalStateJson.value !== null && serialized === lastLocalStateJson.value) {
      return
    }
    const win = iframeEl.value?.contentWindow
    if (!win) return
    win.postMessage(
      {
        __purrcyMiniApp: true,
        token: bridgeToken.value,
        type: 'stateUpdated',
        state: nextState ?? {},
      },
      '*',
    )
  },
  { deep: true },
)

function onWindowMessage(event: MessageEvent): void {
  const win = iframeEl.value?.contentWindow
  if (!win || event.source !== win) return
  const data = event.data as
    | {
      __purrcyMiniApp?: boolean
      token?: string
      type?: string
      reqId?: number
      state?: unknown
    }
    | null
  if (!data || data.__purrcyMiniApp !== true || data.token !== bridgeToken.value) {
    return
  }
  if (data.type === 'saveState' && typeof data.reqId === 'number') {
    const reqId = data.reqId
    lastLocalStateJson.value = JSON.stringify(data.state ?? {})
    emit('saveState', props.app.id, data.state ?? {}, (ok, saved) => {
      if (ok) {
        lastLocalStateJson.value = JSON.stringify(saved ?? data.state ?? {})
      }
      win.postMessage(
        {
          __purrcyMiniApp: true,
          token: bridgeToken.value,
          type: 'saveAck',
          reqId,
          ok,
          state: saved ?? data.state ?? {},
          error: ok ? undefined : 'Could not save state',
        },
        '*',
      )
    })
  }
}

onMounted(() => {
  window.addEventListener('message', onWindowMessage)
})

onBeforeUnmount(() => {
  window.removeEventListener('message', onWindowMessage)
})

const containerClass = computed(() =>
  props.mode === 'sheet'
    ? 'fixed inset-0 z-40 flex flex-col bg-default'
    : 'flex h-full min-h-0 flex-col border-l border-default bg-default',
)
</script>

<template>
  <section
    data-testid="mini-app-viewer"
    :class="containerClass"
    :aria-label="`Mini-App: ${props.app.title}`"
  >
    <header
      class="flex shrink-0 items-center justify-between gap-2 border-b border-default bg-default/95 px-3 py-2.5"
      :style="props.mode === 'sheet' ? 'padding-top: max(0.75rem, env(safe-area-inset-top))' : undefined"
    >
      <div class="flex min-w-0 items-center gap-2">
        <h2 class="truncate text-sm font-semibold text-highlighted">
          {{ props.app.title }}
        </h2>
        <span class="shrink-0 rounded bg-elevated px-1.5 py-0.5 font-mono text-[10px] text-muted">
          v{{ props.app.version }}
        </span>
        <span
          v-if="props.savingState"
          class="shrink-0 text-[11px] text-muted"
        >
          Saving…
        </span>
      </div>

      <div class="flex shrink-0 items-center gap-1">
        <UButton
          v-if="props.app.has_previous_version"
          size="xs"
          color="warning"
          variant="soft"
          icon="i-lucide-undo-2"
          data-testid="mini-app-viewer-undo"
          @click="emit('undo', props.app.id)"
        >
          Undo
        </UButton>
        <UButton
          size="xs"
          :color="props.app.pinned ? 'primary' : 'neutral'"
          :variant="props.app.pinned ? 'soft' : 'ghost'"
          :icon="props.app.pinned ? 'i-lucide-pin-off' : 'i-lucide-pin'"
          data-testid="mini-app-viewer-pin"
          @click="emit('togglePin', props.app.id, !props.app.pinned)"
        >
          {{ props.app.pinned ? 'Pinned' : 'Pin' }}
        </UButton>
        <UButton
          size="xs"
          color="neutral"
          variant="soft"
          icon="i-lucide-sparkles"
          data-testid="mini-app-viewer-edit"
          @click="emit('editWithPurrcy', props.app)"
        >
          Edit
        </UButton>
        <button
          type="button"
          class="flex size-7 items-center justify-center rounded-md text-muted transition hover:bg-elevated hover:text-highlighted"
          aria-label="Reload Mini-App"
          data-testid="mini-app-viewer-reload"
          @click="reloadNonce += 1"
        >
          <UIcon
            name="i-lucide-rotate-cw"
            class="size-3.5"
          />
        </button>
        <button
          type="button"
          class="flex size-7 items-center justify-center rounded-md text-muted transition hover:bg-elevated hover:text-highlighted"
          aria-label="Close Mini-App"
          data-testid="mini-app-viewer-close"
          @click="emit('close')"
        >
          <UIcon
            name="i-lucide-x"
            class="size-4"
          />
        </button>
      </div>
    </header>

    <iframe
      ref="iframeEl"
      data-testid="mini-app-iframe"
      sandbox="allow-scripts"
      :srcdoc="renderedHtml"
      :title="props.app.title"
      class="min-h-0 w-full flex-1 border-0 bg-white dark:bg-neutral-950"
    />
  </section>
</template>
