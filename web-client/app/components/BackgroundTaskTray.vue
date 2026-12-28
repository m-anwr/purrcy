<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import type { BackgroundTaskSnapshot } from '../types/generated/types.gen'

defineProps<{
  tasks: BackgroundTaskSnapshot[]
}>()

const emit = defineEmits<{
  cancelTask: [taskId: string]
  inspectTask: [taskId: string]
}>()

const nowMs = ref(Date.now())
let ticker: ReturnType<typeof setInterval> | null = null

onMounted(() => {
  ticker = setInterval(() => {
    nowMs.value = Date.now()
  }, 1000)
})

onBeforeUnmount(() => {
  if (ticker !== null) {
    clearInterval(ticker)
    ticker = null
  }
})

function formatElapsed(task: BackgroundTaskSnapshot): string {
  const refTime = task.started_at ?? task.created_at
  const startMs = Date.parse(refTime)
  if (Number.isNaN(startMs)) {
    return '0s'
  }
  const secs = Math.max(0, Math.floor((nowMs.value - startMs) / 1000))
  if (secs < 60) {
    return `${secs}s`
  }
  const mins = Math.floor(secs / 60)
  const rem = secs % 60
  return `${mins}m ${rem}s`
}
function formatStatus(status: BackgroundTaskSnapshot['status']): string {
  switch (status) {
    case 'running':
      return 'Running'
    case 'awaiting_approval':
      return 'Awaiting approval'
    case 'completed':
      return 'Completed'
    case 'failed':
      return 'Failed'
    case 'cancelled':
      return 'Cancelled'
    case 'timed_out':
      return 'Timed out'
    case 'interrupted':
      return 'Interrupted'
  }
}

function statusBadgeClass(status: BackgroundTaskSnapshot['status']): string {
  if (status === 'awaiting_approval') {
    return 'bg-warning/15 text-warning ring-warning/35'
  }
  if (status === 'running') {
    return 'bg-success/15 text-success ring-success/30'
  }
  return 'bg-muted/15 text-muted ring-default/40'
}
</script>

<template>
  <div
    data-testid="background-task-tray"
    class="flex w-full flex-col gap-2 border-t border-default/70 pt-2"
  >
    <ul class="m-0 flex list-none flex-col gap-2 p-0">
      <li
        v-for="task in tasks"
        :key="task.task_id"
        data-testid="background-task-item"
        :data-task-id="task.task_id"
        class="flex flex-col gap-1.5 rounded-xl border border-default/80 bg-elevated/70 px-3 py-2 text-left"
      >
        <div class="flex items-start gap-2">
          <span class="min-w-0 flex-1 line-clamp-2 text-xs font-semibold leading-snug text-highlighted">
            {{ task.title }}
          </span>
          <div class="flex shrink-0 items-center gap-1">
            <button
              type="button"
              data-testid="background-task-trace-btn"
              aria-label="Inspect trace"
              title="Inspect trace"
              class="inline-flex size-7 items-center justify-center rounded-lg bg-default text-muted ring-1 ring-default hover:bg-accented hover:text-highlighted"
              @click="emit('inspectTask', task.task_id)"
            >
              <UIcon
                name="i-lucide-scroll-text"
                class="size-3.5"
              />
            </button>
            <button
              type="button"
              data-testid="background-task-cancel-btn"
              aria-label="Cancel task"
              title="Cancel task"
              class="inline-flex size-7 items-center justify-center rounded-lg bg-error/15 text-error ring-1 ring-error/40 hover:bg-error/25"
              @click="emit('cancelTask', task.task_id)"
            >
              <UIcon
                name="i-lucide-x"
                class="size-3.5"
              />
            </button>
          </div>
        </div>
        <div class="flex flex-wrap items-center gap-1.5">
          <span
            data-testid="background-task-kind"
            class="shrink-0 rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-wide ring-1"
            :class="
              task.kind === 'agent'
                ? 'bg-info/15 text-info ring-info/30'
                : 'bg-primary/15 text-primary ring-primary/30'
            "
          >
            {{ task.kind }}
          </span>
          <span
            data-testid="background-task-status"
            class="shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium ring-1"
            :class="statusBadgeClass(task.status)"
          >
            {{ formatStatus(task.status) }}
          </span>
          <span
            data-testid="background-task-elapsed"
            class="shrink-0 font-mono text-[11px] text-muted"
          >
            {{ formatElapsed(task) }}
          </span>
        </div>
        <p
          v-if="task.progress_preview"
          data-testid="background-task-preview"
          class="m-0 truncate font-mono text-[11px] text-muted"
        >
          {{ task.progress_preview }}
        </p>
      </li>
    </ul>
  </div>
</template>
