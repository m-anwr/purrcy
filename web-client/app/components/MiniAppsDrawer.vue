<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { AttachmentLibraryItem, MiniAppSummary } from '../types/generated/types.gen'
import AttachmentFileCard from './AttachmentFileCard.vue'
import AttachmentThumb from './AttachmentThumb.vue'

const props = withDefaults(
  defineProps<{
    open: boolean
    pinnedApps: MiniAppSummary[]
    unpinnedApps: MiniAppSummary[]
    loading?: boolean
    error?: string | null
    loadAttachments?: (role: 'assistant' | 'all') => Promise<AttachmentLibraryItem[]>
    loadAttachmentBlob?: (attachmentId: string) => Promise<Blob | null>
    deletingAttachmentIds?: string[]
  }>(),
  {
    loading: false,
    error: null,
    loadAttachments: undefined,
    loadAttachmentBlob: undefined,
    deletingAttachmentIds: () => [],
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
  openImage: [url: string, attachmentId: string]
  deleteAttachment: [attachmentId: string]
  jumpToSeq: [seq: number]
}>()

const drawerOpen = computed({
  get: () => props.open,
  set: (value: boolean) => emit('update:open', value),
})

const activeTab = ref<'apps' | 'attachments'>('apps')
const attachmentFilter = ref<'assistant' | 'all'>('assistant')
const attachmentItems = ref<AttachmentLibraryItem[]>([])
const loadingAttachments = ref(false)
const attachmentsError = ref<string | null>(null)

const renamingId = ref<string | null>(null)
const renameTitle = ref('')

async function refreshAttachments(): Promise<void> {
  if (!props.loadAttachments) return
  loadingAttachments.value = true
  attachmentsError.value = null
  try {
    attachmentItems.value = await props.loadAttachments(attachmentFilter.value)
  } catch {
    attachmentsError.value = 'Could not load attachments.'
  } finally {
    loadingAttachments.value = false
  }
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      emit('refresh')
      if (activeTab.value === 'attachments') {
        void refreshAttachments()
      }
    } else {
      renamingId.value = null
    }
  },
)

watch(activeTab, (tab) => {
  if (tab === 'attachments' && props.open) {
    void refreshAttachments()
  }
})

watch(attachmentFilter, () => {
  if (activeTab.value === 'attachments' && props.open) {
    void refreshAttachments()
  }
})

function handleDeleteAttachment(attachmentId: string): void {
  attachmentItems.value = attachmentItems.value.filter((item) => item.attachment_id !== attachmentId)
  emit('deleteAttachment', attachmentId)
}

function formatAttachmentDate(iso: string): string {
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return ''
  return dt.toLocaleDateString([], { month: 'short', day: 'numeric' })
}

async function openLibraryAttachment(att: AttachmentLibraryItem): Promise<void> {
  if (!props.loadAttachmentBlob) return
  const blob = await props.loadAttachmentBlob(att.attachment_id)
  if (!blob) return
  const url = URL.createObjectURL(blob)
  if ((att.kind ?? 'image') === 'image') {
    emit('openImage', url, att.attachment_id)
    return
  }
  window.open(url, '_blank', 'noopener,noreferrer')
  setTimeout(() => URL.revokeObjectURL(url), 60_000)
}

async function downloadLibraryAttachment(att: AttachmentLibraryItem): Promise<void> {
  if (!props.loadAttachmentBlob) return
  const blob = await props.loadAttachmentBlob(att.attachment_id)
  if (!blob) return
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = att.filename || 'attachment'
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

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
    title="Library"
    description="Mini-Apps and attachments shared in your Timeline."
    :ui="{ content: 'w-full max-w-none sm:max-w-md', body: 'p-4' }"
  >
    <template #body>
      <div
        data-testid="mini-apps-drawer-body"
        class="flex flex-col gap-4"
      >
        <div
          role="tablist"
          aria-label="Library sections"
          class="grid grid-cols-2 gap-1 rounded-xl border border-default bg-elevated/60 p-1"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'apps'"
            data-testid="library-tab-apps"
            class="rounded-lg px-3 py-1.5 text-xs font-semibold transition"
            :class="
              activeTab === 'apps'
                ? 'bg-default text-highlighted shadow-xs'
                : 'text-muted hover:text-highlighted'
            "
            @click="activeTab = 'apps'"
          >
            Mini-Apps
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'attachments'"
            data-testid="library-tab-attachments"
            class="rounded-lg px-3 py-1.5 text-xs font-semibold transition"
            :class="
              activeTab === 'attachments'
                ? 'bg-default text-highlighted shadow-xs'
                : 'text-muted hover:text-highlighted'
            "
            @click="activeTab = 'attachments'"
          >
            Attachments
          </button>
        </div>

        <template v-if="activeTab === 'apps'">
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
        </template>

        <template v-else>
          <div class="flex items-center justify-between gap-2">
            <div class="inline-flex rounded-lg border border-default bg-elevated/50 p-0.5 text-xs">
              <button
                type="button"
                data-testid="attachments-filter-purrcy"
                class="rounded-md px-2.5 py-1 font-medium transition"
                :class="
                  attachmentFilter === 'assistant'
                    ? 'bg-default text-highlighted shadow-xs'
                    : 'text-muted hover:text-highlighted'
                "
                @click="attachmentFilter = 'assistant'"
              >
                From Purrcy
              </button>
              <button
                type="button"
                data-testid="attachments-filter-all"
                class="rounded-md px-2.5 py-1 font-medium transition"
                :class="
                  attachmentFilter === 'all'
                    ? 'bg-default text-highlighted shadow-xs'
                    : 'text-muted hover:text-highlighted'
                "
                @click="attachmentFilter = 'all'"
              >
                All
              </button>
            </div>
            <span class="text-[11px] text-muted">
              {{ attachmentItems.length }} item{{ attachmentItems.length === 1 ? '' : 's' }}
            </span>
          </div>

          <div
            v-if="attachmentsError"
            class="rounded-lg border border-error/40 bg-error/10 px-3 py-2 text-xs text-error"
          >
            {{ attachmentsError }}
          </div>

          <div
            v-if="loadingAttachments"
            class="py-8 text-center text-xs text-muted"
          >
            Loading attachments…
          </div>

          <div
            v-else-if="attachmentItems.length === 0"
            data-testid="attachments-empty-state"
            class="rounded-xl border border-dashed border-default px-4 py-8 text-center text-sm text-muted"
          >
            {{
              attachmentFilter === 'assistant'
                ? 'No images or files sent by Purrcy yet.'
                : 'No attachments in your Timeline yet.'
            }}
          </div>

          <div
            v-else
            data-testid="attachments-library-list"
            class="flex flex-col gap-3"
          >
            <div
              v-for="att in attachmentItems"
              :key="att.attachment_id"
              class="rounded-xl border border-default bg-default p-3"
            >
              <div class="mb-2 flex items-center justify-between gap-2 text-[11px] text-muted">
                <span class="truncate font-medium text-highlighted">
                  {{ att.role === 'assistant' ? 'Purrcy' : 'You' }} · {{ formatAttachmentDate(att.created_at) }}
                </span>
                <button
                  type="button"
                  class="shrink-0 font-medium text-primary hover:underline"
                  @click="emit('jumpToSeq', att.message_seq); drawerOpen = false"
                >
                  Jump to message
                </button>
              </div>
              <AttachmentThumb
                v-if="(att.kind ?? 'image') === 'image' && loadAttachmentBlob"
                :load="() => loadAttachmentBlob!(att.attachment_id)"
                :width="att.width ?? 220"
                :height="att.height ?? 140"
                :alt="att.filename || 'Attachment'"
                :deletable="true"
                :deleting="deletingAttachmentIds.includes(att.attachment_id)"
                @open="(url) => emit('openImage', url, att.attachment_id)"
                @delete="handleDeleteAttachment(att.attachment_id)"
              />
              <AttachmentFileCard
                v-else-if="loadAttachmentBlob"
                :filename="att.filename || 'attachment'"
                :mime-type="att.mime_type"
                :byte-size="att.byte_size"
                :load="() => loadAttachmentBlob!(att.attachment_id)"
                :deletable="true"
                :deleting="deletingAttachmentIds.includes(att.attachment_id)"
                tone="assistant"
                @delete="handleDeleteAttachment(att.attachment_id)"
              />
              <div
                v-if="loadAttachmentBlob"
                class="mt-2.5 flex flex-wrap items-center gap-1.5"
              >
                <UButton
                  size="xs"
                  color="primary"
                  variant="soft"
                  icon="i-lucide-external-link"
                  :data-testid="`attachment-open-${att.attachment_id}`"
                  @click="void openLibraryAttachment(att)"
                >
                  Open
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="soft"
                  icon="i-lucide-download"
                  :data-testid="`attachment-download-${att.attachment_id}`"
                  @click="void downloadLibraryAttachment(att)"
                >
                  Download
                </UButton>
              </div>
            </div>
          </div>
        </template>
      </div>
    </template>
  </USlideover>
</template>
