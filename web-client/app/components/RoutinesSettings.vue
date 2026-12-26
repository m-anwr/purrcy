<script setup lang="ts">
import { onMounted, ref } from 'vue'
import type { RoutineSnapshot } from '../types/generated/types.gen'
import type { AuthorizedFetchFn } from '../utils/providersClient'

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
  <section class="space-y-2 border-t border-default pt-4">
    <div class="flex items-start justify-between gap-2">
      <div class="space-y-1">
        <h3 class="text-sm font-semibold">
          Routines
        </h3>
        <p class="text-xs text-muted">
          Ask Purrcy in chat to set up recurring checks using your files, installed Skills,
          public web sources, or any pre-approved commands and read-only MCP tools.
        </p>
      </div>
      <UButton
        size="xs"
        color="neutral"
        variant="soft"
        :loading="loading"
        :disabled="busy"
        @click="load"
      >
        Refresh
      </UButton>
    </div>

    <p
      v-if="errorMessage"
      role="alert"
      class="rounded-lg border border-error/40 bg-error/10 px-3 py-2 text-xs text-error"
    >
      {{ errorMessage }}
    </p>
    <p v-if="loading && !routines" class="text-xs text-muted" role="status">
      Loading Routines…
    </p>
    <p v-else-if="routines?.length === 0" class="text-xs text-muted">
      No Routines yet.
    </p>

    <ul v-if="routines?.length" class="space-y-2">
      <li
        v-for="routine in routines"
        :key="routine.id"
        class="space-y-2 rounded-lg border border-default p-3"
      >
        <div class="flex flex-wrap items-center gap-2">
          <h4 class="min-w-0 break-words text-sm font-medium text-highlighted">
            {{ routine.name }}
          </h4>
          <UBadge color="neutral" variant="subtle" size="xs">
            {{ routine.enabled ? 'Active' : 'Paused' }}
          </UBadge>
        </div>
        <div class="space-y-0.5 text-xs text-muted">
          <p v-if="routine.notification_trigger">
            Trigger: {{ formatNotificationTrigger(routine) }}
          </p>
          <p v-if="routine.allowed_commands?.length">
            Allowed commands: {{ routine.allowed_commands.join(', ') }}
          </p>
          <p v-if="routine.allowed_mcp_servers?.length">
            Allowed MCP servers: {{ routine.allowed_mcp_servers.join(', ') }}
          </p>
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
          <p v-if="routine.last_error" class="text-error">
            {{ routine.last_error }}
          </p>
        </div>
        <div class="flex flex-wrap gap-2">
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
      </li>
    </ul>
  </section>
</template>
