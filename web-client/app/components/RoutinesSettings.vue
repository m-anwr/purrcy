<script setup lang="ts">
import { onMounted, ref } from 'vue'
import BackgroundTaskTraceDrawer from './BackgroundTaskTraceDrawer.vue'
import type { RoutineSnapshot } from '../types/generated/types.gen'
import type { AuthorizedFetchFn } from '../utils/providersClient'
import { formatAndroidCapability, MEMORY_CONTEXT_LABEL } from '../utils/routineAccess'
import { fetchBackgroundTaskTrace, fetchTraceScreenshot } from '../utils/tracesClient'

const props = defineProps<{
  activeHostUrl: string
  authorizedFetch: AuthorizedFetchFn
}>()

const ROUTINES_PATH = '/api/routines'
const OUTCOME_LABELS = {
  running: 'Running',
  nothing: 'Nothing to report',
  report: 'Reported',
  failed: 'Failed',
  missed: 'Missed',
}

const routines = ref<RoutineSnapshot[] | null>(null)
const loading = ref(false)
const busy = ref(false)
const errorMessage = ref<string | null>(null)
const confirmingDelete = ref<string | null>(null)
const traceDrawerOpen = ref(false)
const activeTraceTaskId = ref<string | null>(null)

function openRoutineTrace(taskId: string) {
  activeTraceTaskId.value = taskId
  traceDrawerOpen.value = true
}

function fetchRoutineTrace(taskId: string) {
  return fetchBackgroundTaskTrace(props.authorizedFetch, props.activeHostUrl, taskId)
}

function fetchRoutineTraceScreenshot(toolRunId: string) {
  return fetchTraceScreenshot(props.authorizedFetch, props.activeHostUrl, toolRunId)
}

async function load() {
  loading.value = true
  errorMessage.value = null
  confirmingDelete.value = null
  try {
    const response = await props.authorizedFetch(props.activeHostUrl, ROUTINES_PATH)
    if (!response.ok) {
      throw new Error(`Could not load Routines (HTTP ${response.status}).`)
    }
    routines.value = await response.json() as RoutineSnapshot[]
  }
  catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Could not load Routines.'
  }
  finally {
    loading.value = false
  }
}

async function changeRoutine(routine: RoutineSnapshot, action: 'toggle' | 'run') {
  if (busy.value || loading.value) {
    return
  }
  confirmingDelete.value = null
  busy.value = true
  errorMessage.value = null
  try {
    const path = `${ROUTINES_PATH}/${encodeURIComponent(routine.id)}`
    const response = action === 'run'
      ? await props.authorizedFetch(props.activeHostUrl, `${path}/run`, { method: 'POST' })
      : await props.authorizedFetch(props.activeHostUrl, path, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: !routine.enabled }),
        })

    if (!response.ok) {
      const verb = action === 'run' ? 'run' : routine.enabled ? 'pause' : 'resume'
      const body = await response.json().catch(() => null) as { detail?: unknown } | null
      throw new Error(typeof body?.detail === 'string'
        ? body.detail
        : `Could not ${verb} this Routine (HTTP ${response.status}).`)
    }
    const updated = await response.json() as RoutineSnapshot
    routines.value = routines.value?.map(item => item.id === updated.id ? updated : item) ?? null
  }
  catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Could not update this Routine.'
  }
  finally {
    busy.value = false
  }
}

async function deleteRoutine(routine: RoutineSnapshot) {
  if (busy.value || loading.value) {
    return
  }
  if (confirmingDelete.value !== routine.id) {
    confirmingDelete.value = routine.id
    return
  }
  confirmingDelete.value = null
  busy.value = true
  errorMessage.value = null
  try {
    const path = `${ROUTINES_PATH}/${encodeURIComponent(routine.id)}`
    const response = await props.authorizedFetch(props.activeHostUrl, path, {
      method: 'DELETE',
    })
    if (!response.ok) {
      const body = await response.json().catch(() => null) as { detail?: unknown } | null
      throw new Error(typeof body?.detail === 'string'
        ? body.detail
        : `Could not delete this Routine (HTTP ${response.status}).`)
    }
    routines.value = routines.value?.filter(item => item.id !== routine.id) ?? null
  }
  catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Could not delete this Routine.'
  }
  finally {
    busy.value = false
  }
}

function formatRunTime(value: string, timeZone: string) {
  return new Date(value).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short', timeZone })
}

function formatNotificationTrigger(routine: RoutineSnapshot): string | null {
  const trigger = routine.notification_trigger
  if (!trigger) {
    return null
  }
  const parts = [trigger.package_name]
  if (trigger.title_regex) {
    parts.push(`sender /${trigger.title_regex}/`)
  }
  if (trigger.text_regex) {
    parts.push(`text /${trigger.text_regex}/`)
  }
  const debounce = trigger.debounce_seconds ?? 15
  parts.push(`debounce ${debounce}s`)
  return parts.join(' · ')
}

function formatReplyRule(rule: { package_name: string, title_regex?: string | null }): string {
  return rule.title_regex ? `${rule.package_name} (/${rule.title_regex}/)` : rule.package_name
}

onMounted(() => {
  void load()
})
</script>

<template>
  <UCard
    variant="subtle"
    :ui="{ body: 'space-y-3' }"
  >
    <template #header>
      <div class="flex items-start justify-between gap-3">
        <div class="space-y-0.5">
          <h3 class="text-sm font-semibold text-highlighted">
            Routines
          </h3>
          <p class="text-xs text-muted">
            Ask Purrcy in chat to set up recurring checks using your files, installed Skills,
            public web sources, or pre-approved commands and read-only MCP tools.
          </p>
        </div>
        <UButton
          size="xs"
          color="neutral"
          variant="soft"
          icon="i-lucide-refresh-cw"
          :loading="loading"
          :disabled="busy"
          class="shrink-0"
          @click="load"
        >
          Refresh
        </UButton>
      </div>
    </template>

    <UAlert
      v-if="errorMessage"
      color="error"
      variant="subtle"
      role="alert"
      :description="errorMessage"
    />

    <p
      v-if="loading && !routines"
      class="text-xs text-muted"
      role="status"
    >
      Loading Routines…
    </p>

    <UEmpty
      v-else-if="routines?.length === 0"
      icon="i-lucide-calendar-clock"
      title="No Routines yet"
      description="Ask Purrcy in chat to schedule a recurring check."
      variant="naked"
      size="sm"
    />

    <ul
      v-if="routines?.length"
      class="divide-y divide-default overflow-hidden rounded-lg border border-default bg-default"
    >
      <li
        v-for="routine in routines"
        :key="routine.id"
        class="space-y-2.5 p-3.5"
      >
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex min-w-0 flex-wrap items-center gap-2">
            <h4 class="min-w-0 break-words text-sm font-medium text-highlighted">
              {{ routine.name }}
            </h4>
            <UBadge
              :color="routine.enabled ? 'success' : 'neutral'"
              variant="subtle"
              size="xs"
            >
              {{ routine.enabled ? 'Active' : 'Paused' }}
            </UBadge>
          </div>

          <div class="flex shrink-0 items-center gap-1">
            <UButton
              v-if="routine.last_task_id"
              size="xs"
              color="neutral"
              variant="ghost"
              icon="i-lucide-activity"
              data-testid="routine-trace-btn"
              :aria-label="`Inspect last run trace: ${routine.name}`"
              @click="openRoutineTrace(routine.last_task_id)"
            >
              Trace
            </UButton>
            <UButton
              size="xs"
              color="neutral"
              variant="soft"
              :disabled="busy || loading || routine.last_outcome === 'running'"
              :aria-label="`Run now: ${routine.name}`"
              @click="changeRoutine(routine, 'run')"
            >
              Run now
            </UButton>
            <UButton
              size="xs"
              color="neutral"
              variant="ghost"
              :disabled="busy || loading"
              :aria-label="`${routine.enabled ? 'Pause' : 'Resume'} ${routine.name}`"
              @click="changeRoutine(routine, 'toggle')"
            >
              {{ routine.enabled ? 'Pause' : 'Resume' }}
            </UButton>
            <UButton
              size="xs"
              :color="confirmingDelete === routine.id ? 'error' : 'neutral'"
              variant="ghost"
              :disabled="busy || loading"
              :aria-label="`${confirmingDelete === routine.id ? 'Confirm delete' : 'Delete'} ${routine.name}`"
              @click="deleteRoutine(routine)"
            >
              {{ confirmingDelete === routine.id ? 'Confirm' : 'Delete' }}
            </UButton>
          </div>
        </div>

        <div class="space-y-1 text-xs text-muted">
          <p v-if="routine.notification_trigger">
            Trigger: {{ formatNotificationTrigger(routine) }}
          </p>
          <p v-else-if="routine.sms_trigger">
            Trigger: Incoming SMS{{ routine.sms_trigger.sender_regex ? ` (${routine.sms_trigger.sender_regex})` : '' }}
          </p>
          <p v-else-if="routine.missed_call_trigger">
            Trigger: Missed call{{ routine.missed_call_trigger.number_regex ? ` (${routine.missed_call_trigger.number_regex})` : '' }}
          </p>
          <p v-else-if="routine.context_signal_trigger">
            Trigger: {{ routine.context_signal_trigger.signal_type }}{{ routine.context_signal_trigger.target ? ` (${routine.context_signal_trigger.target})` : '' }}
          </p>
          <p v-else-if="routine.watched_folder_trigger">
            Trigger: Watched folder ({{ routine.watched_folder_trigger.path }})
          </p>
          <p v-if="routine.allowed_commands?.length">
            Allowed commands: <span class="font-mono text-default">{{ routine.allowed_commands.join(', ') }}</span>
          </p>
          <p v-if="routine.allowed_mcp_servers?.length">
            Allowed MCP servers: <span class="font-mono text-default">{{ routine.allowed_mcp_servers.join(', ') }}</span>
          </p>
          <div
            v-if="routine.allowed_android_capabilities?.length"
            data-testid="routine-android-capabilities"
            class="flex flex-wrap items-center gap-1 pt-0.5"
          >
            <span>Android access:</span>
            <UBadge
              v-for="capability in routine.allowed_android_capabilities"
              :key="`${routine.id}-android-${capability}`"
              color="neutral"
              variant="subtle"
              size="xs"
            >
              {{ formatAndroidCapability(capability) }}
            </UBadge>
          </div>
          <div
            v-if="routine.allow_memory_context"
            data-testid="routine-memory-context"
            class="flex flex-wrap items-center gap-1 pt-0.5"
          >
            <span>Context:</span>
            <UBadge
              color="primary"
              variant="subtle"
              size="xs"
            >
              {{ MEMORY_CONTEXT_LABEL }}
            </UBadge>
          </div>
          <p
            v-if="routine.device_id"
            data-testid="routine-pinned-device"
          >
            Pinned device: <span class="font-mono text-default">{{ routine.device_id }}</span>
          </p>
          <div
            v-if="routine.allow_reminders || routine.allow_alarm_reminders || routine.allow_emergency_ring"
            class="flex flex-wrap items-center gap-1 pt-0.5"
          >
            <span>Alerts:</span>
            <UBadge
              v-if="routine.allow_reminders"
              color="neutral"
              variant="subtle"
              size="xs"
            >
              Reminders
            </UBadge>
            <UBadge
              v-if="routine.allow_alarm_reminders"
              color="error"
              variant="subtle"
              size="xs"
            >
              Alarm Reminders
            </UBadge>
            <UBadge
              v-if="routine.allow_emergency_ring"
              color="error"
              variant="solid"
              size="xs"
              data-testid="routine-emergency-ring-badge"
            >
              Emergency Ring
            </UBadge>
          </div>
          <div
            v-if="routine.allowed_reply_rules?.length"
            class="flex flex-wrap items-center gap-1 pt-0.5"
          >
            <span>Auto-reply:</span>
            <UBadge
              v-for="(rule, idx) in routine.allowed_reply_rules"
              :key="`${routine.id}-reply-${idx}`"
              color="primary"
              variant="subtle"
              size="xs"
            >
              {{ formatReplyRule(rule) }}
            </UBadge>
          </div>
          <p v-if="routine.enabled && routine.next_run_at">
            Next run: {{ formatRunTime(routine.next_run_at, routine.timezone ?? 'UTC') }}
            ({{ routine.timezone ?? 'UTC' }})
          </p>
          <p>
            {{ routine.last_outcome ? OUTCOME_LABELS[routine.last_outcome] : 'No runs yet' }}
            <template v-if="routine.last_run_at">
              · {{ formatRunTime(routine.last_run_at, routine.timezone ?? 'UTC') }}
            </template>
          </p>
          <p
            v-if="routine.last_error"
            class="text-error"
          >
            {{ routine.last_error }}
          </p>
        </div>
      </li>
    </ul>

    <BackgroundTaskTraceDrawer
      v-model:open="traceDrawerOpen"
      :task-id="activeTraceTaskId"
      :fetch-trace="fetchRoutineTrace"
      :fetch-screenshot="fetchRoutineTraceScreenshot"
    />
  </UCard>
</template>
