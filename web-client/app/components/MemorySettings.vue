<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type {
  MemoryEntryItem,
  MemoryUpdateRequest,
  RollingSummaryResponse,
} from '../types/generated/types.gen'
import type { MemoryCategory } from '../utils/memoryClient'

export interface MemoryFilterState {
  q: string
  category: MemoryCategory | 'all'
  includeInvalidated: boolean
}

const CATEGORY_PILLS: Array<{ id: MemoryCategory | 'all'; label: string }> = [
  { id: 'all', label: 'All' },
  { id: 'fact', label: 'Fact' },
  { id: 'preference', label: 'Preference' },
  { id: 'project', label: 'Project' },
  { id: 'person', label: 'Person' },
  { id: 'rule', label: 'Rule' },
]

const props = withDefaults(
  defineProps<{
    summary: RollingSummaryResponse | null
    loading: boolean
    resetting: boolean
    errorMessage: string | null
    onRefresh: () => Promise<void>
    onReset: () => Promise<void>
    memories?: MemoryEntryItem[]
    totalMemories?: number
    loadingMemories?: boolean
    loadingMoreMemories?: boolean
    memoriesError?: string | null
    searchQuery?: string
    selectedCategory?: MemoryCategory | 'all'
    includeInvalidated?: boolean
    onSearchMemories?: (filters: MemoryFilterState) => Promise<void>
    onLoadMoreMemories?: () => Promise<void>
    onUpdateMemory?: (memoryId: string, body: MemoryUpdateRequest) => Promise<void>
    onForgetMemory?: (memoryId: string) => Promise<void>
  }>(),
  {
    memories: () => [],
    totalMemories: undefined,
    loadingMemories: false,
    loadingMoreMemories: false,
    memoriesError: null,
    searchQuery: '',
    selectedCategory: 'all',
    includeInvalidated: false,
    onSearchMemories: undefined,
    onLoadMoreMemories: undefined,
    onUpdateMemory: undefined,
    onForgetMemory: undefined,
  },
)

const confirmingReset = ref(false)
const localQuery = ref(props.searchQuery)
const localCategory = ref<MemoryCategory | 'all'>(props.selectedCategory)
const localIncludeInvalidated = ref(props.includeInvalidated)

watch(
  () => [props.searchQuery, props.selectedCategory, props.includeInvalidated] as const,
  ([nextQuery, nextCategory, nextInvalidated]) => {
    localQuery.value = nextQuery
    localCategory.value = nextCategory
    localIncludeInvalidated.value = nextInvalidated
  },
)

const editingId = ref<string | null>(null)
const editText = ref('')
const editCategory = ref<MemoryCategory>('fact')
const savingEdit = ref(false)

const confirmingForgetId = ref<string | null>(null)
const forgettingId = ref<string | null>(null)

const summaryText = computed(() => props.summary?.summary_text.trim() ?? '')
const hasSummary = computed(() => summaryText.value.length > 0)
const totalCount = computed(() => props.totalMemories ?? props.memories.length)
const hasMoreMemories = computed(
  () => Boolean(props.onLoadMoreMemories) && props.memories.length < totalCount.value,
)

const chunkLabel = computed(() => {
  const count = props.summary?.chunk_count ?? 0
  if (count <= 0) {
    return null
  }
  return count === 1 ? '1 chunk' : `${count} chunks`
})

function formatTimestamp(raw: string | null | undefined): string | null {
  if (!raw) {
    return null
  }
  const parsed = new Date(raw)
  if (Number.isNaN(parsed.getTime())) {
    return raw
  }
  return parsed.toLocaleString()
}

const formattedUpdatedAt = computed(() => formatTimestamp(props.summary?.updated_at))

function categoryBadgeColor(category: MemoryCategory) {
  switch (category) {
    case 'preference':
      return 'primary'
    case 'project':
      return 'info'
    case 'person':
      return 'success'
    case 'rule':
      return 'warning'
    default:
      return 'neutral'
  }
}

async function triggerSearch(): Promise<void> {
  if (!props.onSearchMemories) {
    return
  }
  await props.onSearchMemories({
    q: localQuery.value,
    category: localCategory.value,
    includeInvalidated: localIncludeInvalidated.value,
  })
}

async function selectCategory(category: MemoryCategory | 'all'): Promise<void> {
  localCategory.value = category
  await triggerSearch()
}

const EDIT_CATEGORY_ITEMS: Array<{ label: string, value: MemoryCategory }> = [
  { label: 'Fact', value: 'fact' },
  { label: 'Preference', value: 'preference' },
  { label: 'Project', value: 'project' },
  { label: 'Person', value: 'person' },
  { label: 'Rule', value: 'rule' },
]

async function toggleIncludeInvalidated(checked: boolean | 'indeterminate'): Promise<void> {
  localIncludeInvalidated.value = Boolean(checked)
  await triggerSearch()
}

function startEdit(entry: MemoryEntryItem): void {
  confirmingForgetId.value = null
  editingId.value = entry.id
  editText.value = entry.text
  editCategory.value = entry.category
}

function cancelEdit(): void {
  editingId.value = null
  editText.value = ''
}

async function handleSaveEdit(entryId: string): Promise<void> {
  if (!props.onUpdateMemory || !editText.value.trim()) {
    return
  }
  savingEdit.value = true
  try {
    await props.onUpdateMemory(entryId, {
      text: editText.value.trim(),
      category: editCategory.value,
    })
    editingId.value = null
  } catch {
    // Error is surfaced via props.memoriesError
  } finally {
    savingEdit.value = false
  }
}

async function handleConfirmForget(entryId: string): Promise<void> {
  if (!props.onForgetMemory) {
    return
  }
  forgettingId.value = entryId
  try {
    await props.onForgetMemory(entryId)
    confirmingForgetId.value = null
  } catch {
    // Error is surfaced via props.memoriesError
  } finally {
    forgettingId.value = null
  }
}

async function handleConfirmReset(): Promise<void> {
  try {
    await props.onReset()
    confirmingReset.value = false
  } catch {
    // Error message is surfaced via props.errorMessage
  }
}
</script>

<template>
  <div class="space-y-5">
    <!-- Tier 2 Long-Term Memory Entries -->
    <UCard
      v-if="onSearchMemories"
      variant="subtle"
      data-testid="long-term-memory-card"
      :ui="{ body: 'space-y-4' }"
    >
      <template #header>
        <div class="flex items-start justify-between gap-3">
          <div class="space-y-0.5">
            <div class="flex flex-wrap items-center gap-2">
              <h3 class="text-sm font-semibold text-highlighted">
                Memory Entries
              </h3>
              <UBadge
                color="neutral"
                variant="subtle"
                size="xs"
                data-testid="memory-entries-count"
              >
                {{ totalCount }}
              </UBadge>
            </div>
            <p class="text-xs text-muted">
              Atomic personal facts, preferences, projects, people, and rules recalled automatically.
            </p>
          </div>

          <UButton
            size="xs"
            color="neutral"
            variant="soft"
            icon="i-lucide-refresh-cw"
            :loading="loadingMemories"
            class="shrink-0"
            @click="triggerSearch()"
          >
            Refresh
          </UButton>
        </div>
      </template>

      <UAlert
        v-if="memoriesError"
        color="error"
        variant="subtle"
        :description="memoriesError"
      />

      <!-- Search & Filters -->
      <div class="space-y-3">
        <form
          class="flex items-center gap-2"
          @submit.prevent="triggerSearch()"
        >
          <UInput
            v-model="localQuery"
            type="search"
            size="sm"
            icon="i-lucide-search"
            data-testid="memory-search-input"
            placeholder="Search memories…"
            class="min-w-0 flex-1"
          />
          <UButton
            type="submit"
            size="sm"
            color="neutral"
            variant="soft"
            :loading="loadingMemories"
          >
            Search
          </UButton>
        </form>

        <div class="flex flex-wrap items-center justify-between gap-2">
          <div
            class="flex flex-wrap gap-1.5"
            role="group"
            aria-label="Filter memories by category"
          >
            <UButton
              v-for="pill in CATEGORY_PILLS"
              :key="pill.id"
              type="button"
              size="xs"
              :color="localCategory === pill.id ? 'primary' : 'neutral'"
              :variant="localCategory === pill.id ? 'soft' : 'outline'"
              :data-testid="`memory-category-pill-${pill.id}`"
              :aria-pressed="localCategory === pill.id"
              class="rounded-full"
              @click="selectCategory(pill.id)"
            >
              {{ pill.label }}
            </UButton>
          </div>

          <UCheckbox
            :model-value="localIncludeInvalidated"
            label="Show invalidated"
            size="sm"
            data-testid="memory-show-invalidated"
            @update:model-value="toggleIncludeInvalidated"
          />
        </div>
      </div>

      <!-- Entries list -->
      <UEmpty
        v-if="memories.length === 0"
        data-testid="memory-entries-empty"
        icon="i-lucide-brain"
        title="No matching Memory Entries"
        description="Purrcy extracts durable memories automatically as you chat."
        variant="naked"
        size="sm"
      />

      <ul
        v-else
        class="max-h-96 divide-y divide-default overflow-y-auto rounded-lg border border-default bg-default"
      >
        <li
          v-for="entry in memories"
          :key="entry.id"
          data-testid="memory-entry-item"
          class="space-y-2 p-3.5 text-xs"
          :class="entry.active === false ? 'bg-elevated/40 opacity-80' : ''"
        >
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-1.5">
              <UBadge
                :color="categoryBadgeColor(entry.category)"
                variant="subtle"
                size="xs"
              >
                {{ entry.category }}
              </UBadge>
              <UBadge
                v-if="entry.active === false"
                color="warning"
                variant="subtle"
                size="xs"
              >
                Invalidated
              </UBadge>
              <span
                v-if="typeof entry.score === 'number'"
                class="font-mono text-[11px] text-muted"
              >
                {{ entry.score.toFixed(2) }}
              </span>
            </div>

            <div
              v-if="entry.active !== false && editingId !== entry.id"
              class="flex items-center gap-1"
            >
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                @click="startEdit(entry)"
              >
                Edit
              </UButton>
              <UButton
                size="xs"
                color="error"
                variant="ghost"
                @click="confirmingForgetId = entry.id"
              >
                Forget
              </UButton>
            </div>
          </div>

          <!-- Inline edit form -->
          <div
            v-if="editingId === entry.id"
            data-testid="memory-edit-form"
            class="space-y-2.5"
          >
            <UTextarea
              v-model="editText"
              data-testid="memory-edit-input"
              :rows="2"
              size="sm"
              class="w-full"
            />
            <div class="flex flex-wrap items-center justify-between gap-2">
              <USelect
                v-model="editCategory"
                :items="EDIT_CATEGORY_ITEMS"
                size="xs"
                data-testid="memory-edit-category"
                class="w-36"
              />
              <div class="flex items-center gap-1.5">
                <UButton
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  :disabled="savingEdit"
                  @click="cancelEdit"
                >
                  Cancel
                </UButton>
                <UButton
                  size="xs"
                  color="primary"
                  variant="solid"
                  data-testid="memory-edit-save"
                  :loading="savingEdit"
                  :disabled="!editText.trim()"
                  @click="handleSaveEdit(entry.id)"
                >
                  Save
                </UButton>
              </div>
            </div>
          </div>

          <!-- Display text -->
          <p
            v-else
            class="text-sm leading-relaxed"
            :class="entry.active === false ? 'text-muted line-through' : 'text-default'"
          >
            {{ entry.text }}
          </p>

          <!-- Invalidated metadata -->
          <div
            v-if="entry.active === false"
            data-testid="memory-invalidated-meta"
            class="rounded-md bg-muted/60 px-2.5 py-1.5 text-xs text-muted"
          >
            <span v-if="entry.invalidated_reason">
              Reason: {{ entry.invalidated_reason }}
            </span>
            <span v-if="entry.invalidated_at">
              · {{ formatTimestamp(entry.invalidated_at) }}
            </span>
          </div>

          <!-- Confirmed Forget prompt -->
          <UAlert
            v-if="confirmingForgetId === entry.id"
            color="warning"
            variant="subtle"
            description="Forget this Memory Entry? It will be soft-invalidated and excluded from future recall."
            data-testid="memory-forget-confirm"
          >
            <template #actions>
              <UButton
                size="xs"
                color="error"
                variant="solid"
                :loading="forgettingId === entry.id"
                @click="handleConfirmForget(entry.id)"
              >
                Confirm forget
              </UButton>
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                :disabled="forgettingId === entry.id"
                @click="confirmingForgetId = null"
              >
                Cancel
              </UButton>
            </template>
          </UAlert>
        </li>
      </ul>

      <div
        v-if="hasMoreMemories"
        class="flex items-center justify-between gap-2 pt-1 text-xs text-muted"
      >
        <span>
          Showing {{ memories.length }} of {{ totalCount }}
        </span>
        <UButton
          size="xs"
          color="neutral"
          variant="soft"
          data-testid="memory-load-more"
          :loading="loadingMoreMemories"
          :disabled="loadingMemories"
          @click="onLoadMoreMemories?.()"
        >
          Load more
        </UButton>
      </div>
    </UCard>

    <!-- Rolling Summary -->
    <UAlert
      v-if="errorMessage"
      color="error"
      variant="subtle"
      :description="errorMessage"
    />

    <UCard
      variant="subtle"
      data-testid="rolling-summary-card"
      :ui="{ body: 'space-y-3' }"
    >
      <template #header>
        <div class="flex items-start justify-between gap-3">
          <div class="space-y-0.5">
            <div class="flex flex-wrap items-center gap-2">
              <h3 class="text-sm font-semibold text-highlighted">
                Rolling Summary
              </h3>
              <UBadge
                v-if="chunkLabel"
                color="neutral"
                variant="subtle"
                size="xs"
              >
                {{ chunkLabel }}
              </UBadge>
            </div>
            <p class="text-xs text-muted">
              Updated automatically in the background every 10 completed Turns.
            </p>
          </div>

          <UButton
            size="xs"
            color="neutral"
            variant="soft"
            icon="i-lucide-refresh-cw"
            :loading="loading"
            class="shrink-0"
            @click="onRefresh()"
          >
            Refresh
          </UButton>
        </div>
      </template>

      <div
        v-if="hasSummary"
        data-testid="rolling-summary-text"
        class="max-h-56 overflow-y-auto whitespace-pre-wrap rounded-lg border border-default bg-default p-3.5 text-xs leading-relaxed text-default"
      >
        {{ summaryText }}
      </div>
      <UEmpty
        v-else
        data-testid="rolling-summary-empty"
        icon="i-lucide-scroll-text"
        title="No Rolling Summary yet"
        description="Purrcy will condense older Turns automatically once 10 Turns complete."
        variant="naked"
        size="sm"
      />

      <div
        v-if="formattedUpdatedAt"
        class="text-xs text-muted"
      >
        Last updated {{ formattedUpdatedAt }}
      </div>

      <UAlert
        v-if="confirmingReset"
        color="warning"
        variant="subtle"
        description="Reset the Rolling Summary? Purrcy will start fresh on the next 10 completed Turns."
        data-testid="rolling-summary-reset-confirm"
      >
        <template #actions>
          <UButton
            size="xs"
            color="error"
            variant="solid"
            :loading="resetting"
            @click="handleConfirmReset"
          >
            Confirm reset
          </UButton>
          <UButton
            size="xs"
            color="neutral"
            variant="ghost"
            :disabled="resetting"
            @click="confirmingReset = false"
          >
            Cancel
          </UButton>
        </template>
      </UAlert>

      <template
        v-if="!confirmingReset"
        #footer
      >
        <div class="flex justify-end">
          <UButton
            size="xs"
            color="error"
            variant="soft"
            :disabled="!hasSummary || loading || resetting"
            @click="confirmingReset = true"
          >
            Reset summary
          </UButton>
        </div>
      </template>
    </UCard>
  </div>
</template>
