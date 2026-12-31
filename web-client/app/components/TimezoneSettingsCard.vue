<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { TimezoneSettingsResponse } from '~/types/generated/types.gen'
import { useHostApi } from '~/composables/useHostApi'
import { createHostHttpClient, type AuthorizedFetchFn } from '~/utils/hostHttpClient'
import {
  detectDeviceTimezone,
  listSupportedTimezones,
} from '~/utils/timezoneClient'

const HOST_DEFAULT_VALUE = '__host_default__'

const props = defineProps<{
  activeHostUrl?: string
  authorizedFetch?: AuthorizedFetchFn
}>()

const hostApi = props.authorizedFetch && props.activeHostUrl !== undefined
  ? createHostHttpClient(() => props.activeHostUrl!, (...args) => props.authorizedFetch!(...args))
  : useHostApi()

const loading = ref(true)
const saving = ref(false)
const error = ref<string | null>(null)
const notice = ref<string | null>(null)
const settings = ref<TimezoneSettingsResponse | null>(null)
const selected = ref<string>(HOST_DEFAULT_VALUE)

const deviceTimezone = detectDeviceTimezone()
const allZones = listSupportedTimezones()

const timezoneItems = computed(() => {
  const hostDefaultLabel = settings.value && !settings.value.timezone
    ? `Host OS default (${settings.value.effective_timezone})`
    : 'Host OS default'
  const items: Array<{ label: string, value: string }> = [
    { label: hostDefaultLabel, value: HOST_DEFAULT_VALUE },
  ]
  const seen = new Set<string>()
  const extraZones = [
    ...(settings.value?.timezone ? [settings.value.timezone] : []),
    ...(deviceTimezone ? [deviceTimezone] : []),
    ...allZones,
  ]
  for (const zone of extraZones) {
    if (!seen.has(zone)) {
      seen.add(zone)
      items.push({ label: zone.replaceAll('_', ' '), value: zone })
    }
  }
  return items
})

const canUseDeviceTimezone = computed(() => {
  if (!deviceTimezone || loading.value || saving.value) return false
  return settings.value?.effective_timezone !== deviceTimezone
})

async function loadSettings(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    const res = await hostApi.getTimezone()
    settings.value = res
    selected.value = res.timezone ?? HOST_DEFAULT_VALUE
  }
  catch (err) {
    error.value = err instanceof Error ? err.message : 'Unable to load Time Zone settings.'
  }
  finally {
    loading.value = false
  }
}

async function applyTimezone(value: string): Promise<void> {
  if (saving.value) return
  const nextTimezone = value === HOST_DEFAULT_VALUE ? null : value
  if (settings.value && (settings.value.timezone ?? null) === nextTimezone) {
    return
  }
  saving.value = true
  error.value = null
  notice.value = null
  try {
    const updated = await hostApi.setTimezone({
      timezone: nextTimezone,
    })
    settings.value = updated
    selected.value = updated.timezone ?? HOST_DEFAULT_VALUE
    notice.value = updated.timezone
      ? `Time zone set to ${updated.effective_timezone}.`
      : `Using Host OS default (${updated.effective_timezone}).`
  }
  catch (err) {
    error.value = err instanceof Error ? err.message : 'Unable to save Time Zone.'
    selected.value = settings.value?.timezone ?? HOST_DEFAULT_VALUE
  }
  finally {
    saving.value = false
  }
}

watch(
  () => hostApi.hostUrl,
  () => {
    void loadSettings()
  },
)

onMounted(() => {
  void loadSettings()
})
</script>

<template>
  <UCard
    variant="subtle"
    :ui="{ body: 'space-y-3' }"
    data-testid="timezone-settings-card"
  >
    <template #header>
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <UIcon
            name="i-lucide-clock"
            class="size-4 text-muted"
          />
          <h3 class="text-sm font-semibold text-highlighted">
            Time Zone
          </h3>
        </div>
        <UBadge
          v-if="settings"
          color="neutral"
          variant="subtle"
          size="xs"
          class="font-mono tabular-nums"
          data-testid="timezone-current-time"
        >
          {{ settings.current_local_time }}
        </UBadge>
      </div>
    </template>

    <UAlert
      v-if="error"
      color="error"
      variant="subtle"
      :description="error"
      data-testid="timezone-error"
    />
    <UAlert
      v-if="notice"
      color="success"
      variant="subtle"
      :description="notice"
      data-testid="timezone-notice"
    />

    <p
      v-if="loading"
      class="text-xs text-muted"
      data-testid="timezone-loading"
    >
      Loading time zone…
    </p>

    <template v-else>
      <div class="space-y-2.5">
        <div class="flex flex-col gap-2 sm:flex-row sm:items-center">
          <USelectMenu
            :model-value="selected"
            :items="timezoneItems"
            value-key="value"
            :disabled="saving"
            :loading="saving"
            placeholder="Search time zone…"
            aria-label="Host Node Time Zone"
            class="w-full flex-1"
            data-testid="timezone-select"
            @update:model-value="(val: string) => applyTimezone(val)"
          />
          <UButton
            v-if="canUseDeviceTimezone && deviceTimezone"
            size="sm"
            color="neutral"
            variant="soft"
            icon="i-lucide-locate-fixed"
            class="shrink-0"
            data-testid="timezone-use-device"
            @click="applyTimezone(deviceTimezone)"
          >
            Use {{ deviceTimezone.split('/').pop()?.replaceAll('_', ' ') }}
          </UButton>
        </div>

        <p class="text-xs text-muted">
          Used for conversation timestamps, Quiet Hours, and new Routines across all Paired Devices.
        </p>
      </div>
    </template>
  </UCard>
</template>
