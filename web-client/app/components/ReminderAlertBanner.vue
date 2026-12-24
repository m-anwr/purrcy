<script setup lang="ts">
import type { ReminderRecord } from '../types/generated/types.gen'

const props = defineProps<{
  alerts: ReminderRecord[]
}>()

const emit = defineEmits<{
  done: [reminderId: string]
  snooze: [reminderId: string, minutes: number]
  discuss: [reminder: ReminderRecord]
  dismiss: [reminderId: string]
}>()

function formatTime(iso: string | null | undefined): string {
  if (!iso) return ''
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return ''
  return dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}
</script>

<template>
  <div
    v-if="props.alerts.length > 0"
    data-testid="reminder-alert-banner"
    role="alert"
    class="z-30 flex flex-col gap-1.5 border-b border-warning/40 bg-warning/10 px-3 py-2 backdrop-blur-sm"
  >
    <div
      v-for="item in props.alerts"
      :key="item.id"
      data-testid="reminder-alert-row"
      class="mx-auto flex w-full max-w-3xl flex-wrap items-center justify-between gap-2 rounded-xl border border-warning/30 bg-default/95 px-3 py-2 shadow-xs"
    >
      <div class="flex min-w-0 items-center gap-2">
        <UIcon
          name="i-lucide-bell-ring"
          class="size-4 shrink-0 text-warning"
        />
        <div class="min-w-0">
          <p class="truncate text-sm font-semibold text-highlighted">
            {{ item.title }}
          </p>
          <p
            v-if="item.effective_at || item.notes"
            class="truncate text-xs text-muted"
          >
            <span v-if="item.effective_at">{{ formatTime(item.effective_at) }}</span>
            <span v-if="item.effective_at && item.notes"> · </span>
            <span v-if="item.notes">{{ item.notes }}</span>
          </p>
        </div>
      </div>

      <div class="flex shrink-0 items-center gap-1.5">
        <UButton
          size="xs"
          color="primary"
          variant="soft"
          data-testid="reminder-alert-done"
          @click="emit('done', item.id)"
        >
          Done
        </UButton>
        <UButton
          size="xs"
          color="neutral"
          variant="soft"
          data-testid="reminder-alert-snooze"
          @click="emit('snooze', item.id, 15)"
        >
          Snooze 15m
        </UButton>
        <UButton
          size="xs"
          color="neutral"
          variant="ghost"
          data-testid="reminder-alert-discuss"
          @click="emit('discuss', item)"
        >
          Discuss
        </UButton>
        <button
          type="button"
          class="flex size-6 items-center justify-center rounded-md text-muted transition hover:bg-elevated hover:text-highlighted"
          aria-label="Dismiss alert"
          data-testid="reminder-alert-dismiss"
          @click="emit('dismiss', item.id)"
        >
          <UIcon
            name="i-lucide-x"
            class="size-3.5"
          />
        </button>
      </div>
    </div>
  </div>
</template>
