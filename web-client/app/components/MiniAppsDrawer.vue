<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { MiniAppSummary } from '../types/generated/types.gen'

const props = withDefaults(
  defineProps<{
    open: boolean
    pinnedApps: MiniAppSummary[]
    unpinnedApps: MiniAppSummary[]
    loading?: boolean
    error?: string | null
  }>(),
  {
    loading: false,
    error: null,
  },
)

const emit = defineEmits<{
  'update:open': [value: boolean]
  openApp: [appId: string]
  togglePin: [appId: string, pinned: boolean]
  rename: [appId: string, title: string]
  editWithPurrcy: [app: MiniAppSummary]
  delete: [appId: string]
  refresh: []
}>()

const drawerOpen = computed({
  get: () => props.open,
  set: (value: boolean) => emit('update:open', value),
})

const renamingId = ref<string | null>(null)
const renameTitle = ref('')

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      emit('refresh')
    } else {
      renamingId.value = null
    }
  },
)

function startRename(app: MiniAppSummary): void {
  renamingId.value = app.id
  renameTitle.value = app.title
}

function submitRename(appId: string): void {
  const cleaned = renameTitle.value.trim()
  if (!cleaned) return
  emit('rename', appId, cleaned)
  renamingId.value = null
}

function iconClass(raw: string | undefined): string {
  const cleaned = (raw || 'sparkles').trim().replace(/^i-lucide-/, '')
  return `i-lucide-${cleaned || 'sparkles'}`
}
</script>

<template>
  <USlideover
    v-model:open="drawerOpen"
    title="Mini-Apps"
    description="Interactive tools built by Purrcy with synced Host state."
    :ui="{ content: 'w-full max-w-none sm:max-w-md', body: 'p-4' }"
  >
    <template #body>
      <div
        data-testid="mini-apps-drawer-body"
        class="flex flex-col gap-4"
      >
        <div
          v-if="props.error"
          class="rounded-lg border border-error/40 bg-error/10 px-3 py-2 text-xs text-error"
        >
          {{ props.error }}
        </div>

        <div
          v-if="props.pinnedApps.length === 0 && props.unpinnedApps.length === 0 && !props.loading"
          data-testid="mini-apps-empty-state"
          class="rounded-xl border border-dashed border-default px-4 py-8 text-center text-sm text-muted"
        >
          No Mini-Apps yet. Ask Purrcy to build an interactive calculator, packing checklist,
          habit tracker, or chart!
        </div>

        <section
          v-if="props.pinnedApps.length > 0"
          data-testid="mini-apps-section-pinned"
          class="flex flex-col gap-2"
        >
          <h3 class="text-xs font-semibold uppercase tracking-wide text-primary">
            Pinned ({{ props.pinnedApps.length }})
          </h3>
          <div
            v-for="app in props.pinnedApps"
            :key="app.id"
            :data-testid="`mini-app-row-${app.id}`"
            class="rounded-xl border border-default bg-default p-3"
          >
            <form
              v-if="renamingId === app.id"
              class="flex items-center gap-1.5"
              @submit.prevent="submitRename(app.id)"
            >
              <input
                v-model="renameTitle"
                type="text"
                required
                class="min-w-0 flex-1 rounded-lg border border-default bg-default px-2.5 py-1 text-sm text-highlighted"
              >
              <UButton
                type="submit"
                size="xs"
                color="primary"
              >
                Save
              </UButton>
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                @click="renamingId = null"
              >
                Cancel
              </UButton>
            </form>
            <template v-else>
              <div class="flex items-start justify-between gap-2">
                <button
                  type="button"
                  class="flex min-w-0 flex-1 items-start gap-2.5 text-left"
                  :data-testid="`mini-app-open-${app.id}`"
                  @click="emit('openApp', app.id); drawerOpen = false"
                >
                  <span class="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
                    <UIcon
                      :name="iconClass(app.icon)"
                      class="size-4"
                    />
                  </span>
                  <span class="min-w-0">
                    <span class="block truncate text-sm font-semibold text-highlighted">
                      {{ app.title }}
                    </span>
                    <span
                      v-if="app.description"
                      class="block truncate text-xs text-muted"
                    >
                      {{ app.description }}
                    </span>
                  </span>
                </button>
                <span class="shrink-0 rounded bg-elevated px-1.5 py-0.5 font-mono text-[10px] text-muted">
                  v{{ app.version }}
                </span>
              </div>
              <div class="mt-2.5 flex flex-wrap items-center gap-1.5">
                <UButton
                  size="xs"
                  color="primary"
                  variant="soft"
                  @click="emit('openApp', app.id); drawerOpen = false"
                >
                  Open
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="soft"
                  :data-testid="`mini-app-edit-chat-${app.id}`"
                  @click="emit('editWithPurrcy', app); drawerOpen = false"
                >
                  Edit with Purrcy
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  :data-testid="`mini-app-unpin-${app.id}`"
                  @click="emit('togglePin', app.id, false)"
                >
                  Unpin
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  @click="startRename(app)"
                >
                  Rename
                </UButton>
                <UButton
                  size="xs"
                  color="error"
                  variant="ghost"
                  @click="emit('delete', app.id)"
                >
                  Delete
                </UButton>
              </div>
            </template>
          </div>
        </section>

        <section
          v-if="props.unpinnedApps.length > 0"
          data-testid="mini-apps-section-recent"
          class="flex flex-col gap-2"
        >
          <h3 class="text-xs font-semibold uppercase tracking-wide text-muted">
            Recent ({{ props.unpinnedApps.length }})
          </h3>
          <div
            v-for="app in props.unpinnedApps"
            :key="app.id"
            :data-testid="`mini-app-row-${app.id}`"
            class="rounded-xl border border-default bg-default p-3"
          >
            <form
              v-if="renamingId === app.id"
              class="flex items-center gap-1.5"
              @submit.prevent="submitRename(app.id)"
            >
              <input
                v-model="renameTitle"
                type="text"
                required
                class="min-w-0 flex-1 rounded-lg border border-default bg-default px-2.5 py-1 text-sm text-highlighted"
              >
              <UButton
                type="submit"
                size="xs"
                color="primary"
              >
                Save
              </UButton>
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                @click="renamingId = null"
              >
                Cancel
              </UButton>
            </form>
            <template v-else>
              <div class="flex items-start justify-between gap-2">
                <button
                  type="button"
                  class="flex min-w-0 flex-1 items-start gap-2.5 text-left"
                  :data-testid="`mini-app-open-${app.id}`"
                  @click="emit('openApp', app.id); drawerOpen = false"
                >
                  <span class="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg bg-elevated text-muted">
                    <UIcon
                      :name="iconClass(app.icon)"
                      class="size-4"
                    />
                  </span>
                  <span class="min-w-0">
                    <span class="block truncate text-sm font-semibold text-highlighted">
                      {{ app.title }}
                    </span>
                    <span
                      v-if="app.description"
                      class="block truncate text-xs text-muted"
                    >
                      {{ app.description }}
                    </span>
                  </span>
                </button>
                <span class="shrink-0 rounded bg-elevated px-1.5 py-0.5 font-mono text-[10px] text-muted">
                  v{{ app.version }}
                </span>
              </div>
              <div class="mt-2.5 flex flex-wrap items-center gap-1.5">
                <UButton
                  size="xs"
                  color="primary"
                  variant="soft"
                  @click="emit('openApp', app.id); drawerOpen = false"
                >
                  Open
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="soft"
                  :data-testid="`mini-app-pin-${app.id}`"
                  @click="emit('togglePin', app.id, true)"
                >
                  Pin
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  @click="emit('editWithPurrcy', app); drawerOpen = false"
                >
                  Edit with Purrcy
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  @click="startRename(app)"
                >
                  Rename
                </UButton>
                <UButton
                  size="xs"
                  color="error"
                  variant="ghost"
                  @click="emit('delete', app.id)"
                >
                  Delete
                </UButton>
              </div>
            </template>
          </div>
        </section>
      </div>
    </template>
  </USlideover>
</template>
