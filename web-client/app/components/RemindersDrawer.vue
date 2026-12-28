<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type {
  ReminderCreateRequest,
  ReminderRecord,
  ReminderUpdateRequest,
} from '../types/generated/types.gen'
import { groupOpenReminders } from '../composables/useReminders'

type ReminderRecurrence = 'daily' | 'weekly' | 'monthly'

const props = withDefaults(
  defineProps<{
    open: boolean
    openReminders: ReminderRecord[]
    recentCompleted: ReminderRecord[]
    loading?: boolean
    error?: string | null
    focusReminderId?: string | null
  }>(),
  {
    loading: false,
    error: null,
    focusReminderId: null,
  },
)

const emit = defineEmits<{
  'update:open': [value: boolean]
  create: [payload: ReminderCreateRequest]
  update: [reminderId: string, payload: ReminderUpdateRequest]
  complete: [reminderId: string, status: 'done' | 'dismissed']
  snooze: [reminderId: string, payload: { minutes?: number, until?: string }]
  reopen: [reminderId: string]
  delete: [reminderId: string]
  discuss: [reminder: ReminderRecord]
  refresh: []
}>()

const drawerOpen = computed({
  get: () => props.open,
  set: (value: boolean) => emit('update:open', value),
})

const grouped = computed(() => groupOpenReminders(props.openReminders))
const sections = computed(() =>
  [
    { key: 'overdue', label: 'Overdue', items: grouped.value.overdue, tone: 'text-error' },
    { key: 'today', label: 'Today', items: grouped.value.today, tone: 'text-primary' },
    { key: 'upcoming', label: 'Upcoming', items: grouped.value.upcoming, tone: 'text-highlighted' },
    { key: 'undated', label: 'Undated', items: grouped.value.undated, tone: 'text-muted' },
  ].filter((section) => section.items.length > 0),
)

// Quick-create form
const showAddForm = ref(false)
const newTitle = ref('')
const newRemindAtLocal = ref('')
const newRecurrence = ref<'' | ReminderRecurrence>('')
const newNotes = ref('')
const newAlarmMode = ref(false)
const newEscalateEvery = ref(5)

// Inline edit state
const editingId = ref<string | null>(null)
const editTitle = ref('')
const editRemindAtLocal = ref('')
const editRecurrence = ref<'' | ReminderRecurrence>('')
const editNotes = ref('')

// Snooze menu state
const snoozeOpenId = ref<string | null>(null)
const customSnoozeLocal = ref('')

// Recent completed toggle
const showCompleted = ref(false)

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      emit('refresh')
    } else {
      snoozeOpenId.value = null
      editingId.value = null
    }
  },
)

function toLocalInputValue(iso: string | null | undefined): string {
  if (!iso) return ''
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}T${pad(dt.getHours())}:${pad(dt.getMinutes())}`
}

function fromLocalInputValue(raw: string): string | null {
  const cleaned = raw.trim()
  if (!cleaned) return null
  const dt = new Date(cleaned)
  if (Number.isNaN(dt.getTime())) return null
  return dt.toISOString()
}

function formatReminderTime(iso: string | null | undefined): string {
  if (!iso) return ''
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return ''
  return dt.toLocaleString([], {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function submitCreate(): void {
  const title = newTitle.value.trim()
  if (!title) return
  const remindAt = fromLocalInputValue(newRemindAtLocal.value)
  const useAlarm = Boolean(remindAt && newAlarmMode.value)
  emit('create', {
    title,
    notes: newNotes.value.trim(),
    remind_at: remindAt,
    recurrence: remindAt && newRecurrence.value ? newRecurrence.value : null,
    priority: 'urgent',
    alert_mode: useAlarm ? 'alarm' : 'notification',
    ...(useAlarm ? { escalate_every_minutes: newEscalateEvery.value } : {}),
    source: 'user',
  })
  newTitle.value = ''
  newRemindAtLocal.value = ''
  newRecurrence.value = ''
  newNotes.value = ''
  newAlarmMode.value = false
  newEscalateEvery.value = 5
  showAddForm.value = false
}

function startEdit(item: ReminderRecord): void {
  editingId.value = item.id
  snoozeOpenId.value = null
  editTitle.value = item.title
  editRemindAtLocal.value = toLocalInputValue(item.remind_at)
  editRecurrence.value = item.recurrence ?? ''
  editNotes.value = item.notes ?? ''
}

function saveEdit(item: ReminderRecord): void {
  const title = editTitle.value.trim()
  if (!title) return
  const nextRemindAt = fromLocalInputValue(editRemindAtLocal.value)
  emit('update', item.id, {
    title,
    notes: editNotes.value.trim(),
    remind_at: nextRemindAt,
    clear_remind_at: nextRemindAt === null,
    recurrence: nextRemindAt && editRecurrence.value ? editRecurrence.value : null,
    clear_recurrence: !nextRemindAt || !editRecurrence.value,
  })
  editingId.value = null
}

function snoozeTomorrowMorning(reminderId: string): void {
  const dt = new Date()
  dt.setDate(dt.getDate() + 1)
  dt.setHours(9, 0, 0, 0)
  emit('snooze', reminderId, { until: dt.toISOString() })
  snoozeOpenId.value = null
}

function submitCustomSnooze(reminderId: string): void {
  const until = fromLocalInputValue(customSnoozeLocal.value)
  if (!until) return
  emit('snooze', reminderId, { until })
  customSnoozeLocal.value = ''
  snoozeOpenId.value = null
}
</script>

<template>
  <USlideover
    v-model:open="drawerOpen"
    title="Reminders"
    description="Timed reminders, recurrences, and undated open loops."
    :ui="{ content: 'w-full max-w-none sm:max-w-md', body: 'p-4' }"
  >
    <template #body>
      <div
        data-testid="reminders-drawer-body"
        class="flex flex-col gap-4"
      >
        <div
          v-if="props.error"
          class="rounded-lg border border-error/40 bg-error/10 px-3 py-2 text-xs text-error"
        >
          {{ props.error }}
        </div>

        <!-- Quick-create toggle / form -->
        <div class="rounded-xl border border-default bg-elevated/40 p-3">
          <div class="flex items-center justify-between gap-2">
            <span class="text-xs font-semibold text-highlighted">Quick Add</span>
            <UButton
              size="xs"
              color="primary"
              variant="soft"
              :icon="showAddForm ? 'i-lucide-chevron-up' : 'i-lucide-plus'"
              data-testid="reminders-add-toggle"
              @click="showAddForm = !showAddForm"
            >
              {{ showAddForm ? 'Close' : 'Add Reminder' }}
            </UButton>
          </div>

          <form
            v-if="showAddForm"
            data-testid="reminders-add-form"
            class="mt-3 flex flex-col gap-2.5"
            @submit.prevent="submitCreate"
          >
            <input
              v-model="newTitle"
              type="text"
              required
              placeholder="What should Purrcy remind you about?"
              data-testid="reminders-add-title"
              class="w-full rounded-lg border border-default bg-default px-3 py-2 text-sm text-highlighted outline-none focus:border-primary"
            >
            <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <input
                v-model="newRemindAtLocal"
                type="datetime-local"
                aria-label="Remind at"
                data-testid="reminders-add-time"
                class="w-full rounded-lg border border-default bg-default px-2.5 py-1.5 text-xs text-highlighted outline-none focus:border-primary"
              >
              <select
                v-model="newRecurrence"
                aria-label="Recurrence"
                :disabled="!newRemindAtLocal"
                data-testid="reminders-add-recurrence"
                class="w-full rounded-lg border border-default bg-default px-2.5 py-1.5 text-xs text-highlighted outline-none focus:border-primary disabled:opacity-50"
              >
                <option value="">Does not repeat</option>
                <option value="daily">Daily</option>
                <option value="weekly">Weekly</option>
                <option value="monthly">Monthly</option>
              </select>
            </div>
            <input
              v-model="newNotes"
              type="text"
              placeholder="Optional notes"
              data-testid="reminders-add-notes"
              class="w-full rounded-lg border border-default bg-default px-3 py-1.5 text-xs text-highlighted outline-none focus:border-primary"
            >
            <label
              class="flex items-center justify-between gap-2 rounded-lg border border-default bg-default px-2.5 py-1.5 text-xs text-highlighted"
              :class="!newRemindAtLocal ? 'opacity-50' : ''"
            >
              <span class="flex items-center gap-1.5">
                <input
                  v-model="newAlarmMode"
                  type="checkbox"
                  :disabled="!newRemindAtLocal"
                  data-testid="reminders-add-alarm-toggle"
                  class="rounded border-default"
                >
                Alarm Reminder (rings &amp; escalates until check-in)
              </span>
              <select
                v-if="newAlarmMode && newRemindAtLocal"
                v-model.number="newEscalateEvery"
                aria-label="Escalation interval"
                class="rounded border border-default bg-default px-1.5 py-0.5 text-xs"
              >
                <option :value="3">Every 3m</option>
                <option :value="5">Every 5m</option>
                <option :value="10">Every 10m</option>
              </select>
            </label>
            <div class="flex justify-end">
              <UButton
                type="submit"
                size="xs"
                color="primary"
                data-testid="reminders-add-submit"
              >
                Save Reminder
              </UButton>
            </div>
          </form>
        </div>

        <!-- Open reminder sections -->
        <div
          v-if="sections.length === 0 && !props.loading"
          data-testid="reminders-empty-state"
          class="rounded-xl border border-dashed border-default px-4 py-8 text-center text-sm text-muted"
        >
          No open reminders right now. Ask Purrcy in chat or add one above.
        </div>

        <section
          v-for="section in sections"
          :key="section.key"
          :data-testid="`reminders-section-${section.key}`"
          class="flex flex-col gap-2"
        >
          <h3
            class="text-xs font-semibold uppercase tracking-wide"
            :class="section.tone"
          >
            {{ section.label }} ({{ section.items.length }})
          </h3>

          <div
            v-for="item in section.items"
            :key="item.id"
            :data-testid="`reminder-row-${item.id}`"
            class="rounded-xl border bg-default p-3 transition"
            :class="
              props.focusReminderId === item.id
                ? 'border-primary ring-2 ring-primary/30'
                : 'border-default'
            "
          >
            <!-- Edit mode -->
            <form
              v-if="editingId === item.id"
              class="flex flex-col gap-2"
              @submit.prevent="saveEdit(item)"
            >
              <input
                v-model="editTitle"
                type="text"
                required
                class="w-full rounded-lg border border-default bg-default px-2.5 py-1.5 text-sm text-highlighted"
              >
              <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
                <input
                  v-model="editRemindAtLocal"
                  type="datetime-local"
                  class="w-full rounded-lg border border-default bg-default px-2 py-1 text-xs text-highlighted"
                >
                <select
                  v-model="editRecurrence"
                  :disabled="!editRemindAtLocal"
                  class="w-full rounded-lg border border-default bg-default px-2 py-1 text-xs text-highlighted disabled:opacity-50"
                >
                  <option value="">Does not repeat</option>
                  <option value="daily">Daily</option>
                  <option value="weekly">Weekly</option>
                  <option value="monthly">Monthly</option>
                </select>
              </div>
              <input
                v-model="editNotes"
                type="text"
                placeholder="Notes"
                class="w-full rounded-lg border border-default bg-default px-2.5 py-1 text-xs text-highlighted"
              >
              <div class="flex justify-end gap-1.5">
                <UButton
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  @click="editingId = null"
                >
                  Cancel
                </UButton>
                <UButton
                  type="submit"
                  size="xs"
                  color="primary"
                >
                  Save
                </UButton>
              </div>
            </form>

            <!-- Normal display -->
            <div v-else>
              <div class="flex items-start justify-between gap-2">
                <div class="min-w-0">
                  <p class="text-sm font-medium text-highlighted">
                    {{ item.title }}
                  </p>
                  <p
                    v-if="item.effective_at || item.recurrence"
                    class="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-muted"
                  >
                    <span v-if="item.effective_at">{{ formatReminderTime(item.effective_at) }}</span>
                    <span
                      v-if="item.alert_mode === 'alarm'"
                      :data-testid="`reminder-alarm-badge-${item.id}`"
                      class="rounded bg-error/15 px-1.5 py-0.5 text-[10px] font-semibold text-error"
                    >
                      Alarm · every {{ item.escalate_every_minutes ?? 5 }}m
                    </span>
                    <span
                      v-if="item.snoozed_until"
                      class="rounded bg-warning/15 px-1.5 py-0.5 text-[10px] font-medium text-warning"
                    >
                      Snoozed
                    </span>
                    <span
                      v-if="item.recurrence"
                      class="rounded bg-primary/10 px-1.5 py-0.5 text-[10px] font-medium text-primary"
                    >
                      Repeats {{ item.recurrence }}
                    </span>
                  </p>
                  <p
                    v-if="item.notes"
                    class="mt-1 text-xs text-muted"
                  >
                    {{ item.notes }}
                  </p>
                </div>
              </div>

              <div class="mt-2.5 flex flex-wrap items-center gap-1.5">
                <UButton
                  size="xs"
                  color="primary"
                  variant="soft"
                  :data-testid="`reminder-done-${item.id}`"
                  @click="emit('complete', item.id, 'done')"
                >
                  Done
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="soft"
                  :data-testid="`reminder-snooze-toggle-${item.id}`"
                  @click="snoozeOpenId = snoozeOpenId === item.id ? null : item.id"
                >
                  Snooze
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  :data-testid="`reminder-discuss-${item.id}`"
                  @click="emit('discuss', item)"
                >
                  Discuss
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  @click="startEdit(item)"
                >
                  Edit
                </UButton>
                <UButton
                  size="xs"
                  color="error"
                  variant="ghost"
                  @click="emit('delete', item.id)"
                >
                  Delete
                </UButton>
              </div>

              <!-- Snooze presets -->
              <div
                v-if="snoozeOpenId === item.id"
                class="mt-2 flex flex-col gap-2 rounded-lg border border-default bg-elevated/50 p-2"
              >
                <div class="flex flex-wrap gap-1.5">
                  <UButton
                    size="xs"
                    color="neutral"
                    variant="soft"
                    @click="emit('snooze', item.id, { minutes: 15 }); snoozeOpenId = null"
                  >
                    15m
                  </UButton>
                  <UButton
                    size="xs"
                    color="neutral"
                    variant="soft"
                    @click="emit('snooze', item.id, { minutes: 60 }); snoozeOpenId = null"
                  >
                    1h
                  </UButton>
                  <UButton
                    size="xs"
                    color="neutral"
                    variant="soft"
                    @click="snoozeTomorrowMorning(item.id)"
                  >
                    Tomorrow 9am
                  </UButton>
                </div>
                <div class="flex items-center gap-1.5">
                  <input
                    v-model="customSnoozeLocal"
                    type="datetime-local"
                    aria-label="Custom snooze time"
                    class="min-w-0 flex-1 rounded-md border border-default bg-default px-2 py-1 text-xs text-highlighted"
                  >
                  <UButton
                    size="xs"
                    color="primary"
                    variant="soft"
                    :disabled="!customSnoozeLocal"
                    @click="submitCustomSnooze(item.id)"
                  >
                    Set
                  </UButton>
                </div>
              </div>
            </div>
          </div>
        </section>

        <!-- Collapsed Recent Completed / Dismissed -->
        <div
          v-if="props.recentCompleted.length > 0"
          class="border-t border-default pt-3"
        >
          <button
            type="button"
            data-testid="reminders-completed-toggle"
            class="flex w-full items-center justify-between text-xs font-medium text-muted hover:text-highlighted"
            @click="showCompleted = !showCompleted"
          >
            <span>Recent completed / dismissed ({{ props.recentCompleted.length }})</span>
            <UIcon
              :name="showCompleted ? 'i-lucide-chevron-up' : 'i-lucide-chevron-down'"
              class="size-4"
            />
          </button>

          <div
            v-if="showCompleted"
            data-testid="reminders-completed-list"
            class="mt-2 flex flex-col gap-1.5"
          >
            <div
              v-for="item in props.recentCompleted"
              :key="item.id"
              class="flex items-center justify-between gap-2 rounded-lg border border-default/70 bg-elevated/30 px-3 py-2"
            >
              <span class="truncate text-xs text-muted line-through">
                {{ item.title }}
              </span>
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                :data-testid="`reminder-reopen-${item.id}`"
                @click="emit('reopen', item.id)"
              >
                Reopen
              </UButton>
            </div>
          </div>
        </div>
      </div>
    </template>
  </USlideover>
</template>
