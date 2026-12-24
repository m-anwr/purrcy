<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import type { PushSettingsResponse } from '~/types/generated/types.gen'
import {
  detectPushSupport,
  disablePush,
  enablePush,
  fetchPushSettings,
  isIosDevice,
  sendTestPush,
  updatePushSettings,
  type AuthorizedFetch,
  type PushSupportState,
} from '~/utils/pushNotifications'

const props = defineProps<{
  activeHostUrl: string
  authorizedFetch: AuthorizedFetch
}>()

const DEFAULT_QUIET_START = '22:00'
const DEFAULT_QUIET_END = '08:00'
const DETAIL_OPTIONS = [
  { label: 'Full message', value: 'full' },
  { label: 'Private summary', value: 'private' },
]

const support = ref<PushSupportState | 'loading'>('loading')
const registration = ref<ServiceWorkerRegistration | null>(null)
const busy = ref(false)
const error = ref<string | null>(null)
const notice = ref<string | null>(null)
const hostDisabled = ref(false)

const settingsLoading = ref(true)
const settingsBusy = ref(false)
const settingsError = ref<string | null>(null)
const settingsNotice = ref<string | null>(null)
const quietEnabled = ref(true)
const quietStart = ref(DEFAULT_QUIET_START)
const quietEnd = ref(DEFAULT_QUIET_END)
const rateLimit = ref('6')
const detail = ref<NonNullable<PushSettingsResponse['detail']>>('full')

const stateLabel = computed(() => {
  switch (support.value) {
    case 'enabled':
      return 'On'
    case 'denied':
      return 'Blocked'
    case 'ios-not-installed':
      return 'Install required'
    case 'unsupported':
      return 'Unavailable'
    default:
      return 'Off'
  }
})

async function refreshSupport(): Promise<void> {
  if (typeof navigator === 'undefined' || typeof window === 'undefined') {
    support.value = 'unsupported'
    return
  }
  const hasServiceWorker = 'serviceWorker' in navigator
  const hasPushManager = 'PushManager' in window
  const hasNotification = 'Notification' in window
  if (!hasServiceWorker || !hasPushManager || !hasNotification) {
    support.value = 'unsupported'
    return
  }
  let reg: ServiceWorkerRegistration | null = null
  try {
    reg = (await navigator.serviceWorker.getRegistration()) ?? null
  } catch {
    reg = null
  }
  registration.value = reg
  if (!reg) {
    // No service worker (e.g. dev mode with the PWA disabled).
    support.value = 'unsupported'
    return
  }
  let hasSubscription = false
  try {
    hasSubscription = Boolean(await reg.pushManager.getSubscription())
  } catch {
    hasSubscription = false
  }
  const standalone
    = window.matchMedia('(display-mode: standalone)').matches
      || (navigator as Navigator & { standalone?: boolean }).standalone === true
  support.value = detectPushSupport({
    hasServiceWorker,
    hasPushManager,
    hasNotification,
    permission: Notification.permission,
    isIos: isIosDevice(navigator.userAgent),
    isStandalone: standalone,
    hasSubscription,
  })
}

async function handleEnable(): Promise<void> {
  if (!registration.value || busy.value) return
  busy.value = true
  error.value = null
  notice.value = null
  try {
    const result = await enablePush({
      hostUrl: props.activeHostUrl,
      authorizedFetch: props.authorizedFetch,
      registration: registration.value,
    })
    if (result.ok) {
      notice.value = 'Notifications enabled for this device.'
    } else {
      error.value = result.error
      hostDisabled.value = Boolean(result.hostDisabled)
    }
    await refreshSupport()
  } finally {
    busy.value = false
  }
}

async function handleDisable(): Promise<void> {
  if (!registration.value || busy.value) return
  busy.value = true
  error.value = null
  notice.value = null
  try {
    await disablePush({
      hostUrl: props.activeHostUrl,
      authorizedFetch: props.authorizedFetch,
      registration: registration.value,
    })
    await refreshSupport()
  } finally {
    busy.value = false
  }
}

async function handleTest(): Promise<void> {
  if (busy.value) return
  busy.value = true
  error.value = null
  notice.value = null
  try {
    const result = await sendTestPush({
      hostUrl: props.activeHostUrl,
      authorizedFetch: props.authorizedFetch,
    })
    if (result.ok) {
      notice.value = 'Test notification sent. It should appear on this device shortly.'
    } else {
      error.value = result.error
    }
  } finally {
    busy.value = false
  }
}

function applySettings(updated: PushSettingsResponse): void {
  const start = updated.quiet_hours_start ?? DEFAULT_QUIET_START
  const end = updated.quiet_hours_end ?? DEFAULT_QUIET_END
  const enabled = start !== end
  quietEnabled.value = enabled
  quietStart.value = enabled ? start : DEFAULT_QUIET_START
  quietEnd.value = enabled ? end : DEFAULT_QUIET_END
  rateLimit.value = String(updated.rate_limit_per_hour ?? 6)
  detail.value = updated.detail ?? 'full'
}

async function loadSettings(): Promise<void> {
  settingsLoading.value = true
  settingsError.value = null
  try {
    const loaded = await fetchPushSettings({
      hostUrl: props.activeHostUrl,
      authorizedFetch: props.authorizedFetch,
    })
    applySettings(loaded)
  } catch (err) {
    settingsError.value = err instanceof Error ? err.message : 'Unable to load notification settings'
  } finally {
    settingsLoading.value = false
  }
}

async function handleSaveSettings(): Promise<void> {
  if (settingsBusy.value || settingsLoading.value) return
  settingsBusy.value = true
  settingsError.value = null
  settingsNotice.value = null
  const rate = Number(rateLimit.value)
  if (!Number.isInteger(rate) || rate < 1 || rate > 60) {
    settingsError.value = 'Hourly limit must be a whole number between 1 and 60.'
    settingsBusy.value = false
    return
  }
  const timePattern = /^(?:[01]\d|2[0-3]):[0-5]\d$/
  if (quietEnabled.value) {
    if (!timePattern.test(quietStart.value) || !timePattern.test(quietEnd.value)) {
      settingsError.value = 'Enter valid Quiet Hours start and end times.'
      settingsBusy.value = false
      return
    }
    if (quietStart.value === quietEnd.value) {
      settingsError.value = 'Quiet Hours start and end must differ, or turn Quiet Hours off.'
      settingsBusy.value = false
      return
    }
  }
  try {
    const updated = await updatePushSettings(
      {
        hostUrl: props.activeHostUrl,
        authorizedFetch: props.authorizedFetch,
      },
      {
        quiet_hours_start: quietEnabled.value ? quietStart.value : '00:00',
        quiet_hours_end: quietEnabled.value ? quietEnd.value : '00:00',
        rate_limit_per_hour: rate,
        detail: detail.value,
      },
    )
    applySettings(updated)
    settingsNotice.value = 'Notification settings saved.'
  } catch (err) {
    settingsError.value = err instanceof Error ? err.message : 'Unable to save notification settings'
  } finally {
    settingsBusy.value = false
  }
}

onMounted(() => {
  void refreshSupport()
  void loadSettings()
})
</script>

<template>
  <UCard
    variant="subtle"
    data-testid="push-card"
    :ui="{ header: 'flex items-center justify-between gap-2 p-4', body: 'space-y-3 p-4 pt-0' }"
  >
    <template #header>
      <div class="flex items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <UIcon
            name="i-lucide-bell"
            class="size-4 text-muted"
          />
          <h3 class="text-sm font-semibold text-highlighted">
            Notifications
          </h3>
          <UBadge
            :color="support === 'enabled' ? 'success' : 'neutral'"
            variant="subtle"
            size="xs"
            data-testid="push-state"
          >
            {{ stateLabel }}
          </UBadge>
        </div>
      </div>
    </template>

    <UAlert
      v-if="error"
      color="error"
      variant="subtle"
      :description="error"
      data-testid="push-error"
    />
    <UAlert
      v-if="notice"
      color="success"
      variant="subtle"
      :description="notice"
      data-testid="push-notice"
    />

    <p
      v-if="support === 'loading'"
      class="text-xs text-muted"
    >
      Checking push support…
    </p>

    <p
      v-else-if="support === 'unsupported'"
      class="text-xs text-muted"
    >
      This browser can't receive Web Push here. Use a current Chrome, Edge, Firefox,
      or an installed Purrcy PWA on iOS. Everything still works live in the app.
    </p>

    <div
      v-else-if="support === 'ios-not-installed'"
      class="space-y-2 text-xs text-muted"
    >
      <p>
        On iPhone and iPad, notifications require the installed app:
      </p>
      <ol class="list-decimal space-y-1 pl-4">
        <li>Tap the Share button in Safari.</li>
        <li>Choose <span class="font-medium text-default">Add to Home Screen</span>.</li>
        <li>Open Purrcy from your Home Screen, then enable notifications here.</li>
      </ol>
    </div>

    <p
      v-else-if="support === 'denied'"
      class="text-xs text-muted"
    >
      Notifications are blocked for this site. Allow them in your browser's site
      settings, then reload and enable again.
    </p>

    <div
      v-else-if="support === 'prompt'"
      class="space-y-2"
    >
      <p class="text-xs text-muted">
        Get a nudge when Purrcy needs your approval or finishes background work
        while you're away. You'll be asked for permission once.
      </p>
      <UButton
        size="xs"
        color="primary"
        :loading="busy"
        :disabled="hostDisabled"
        data-testid="push-enable"
        @click="handleEnable"
      >
        Enable notifications
      </UButton>
    </div>

    <div
      v-else
      class="space-y-2"
    >
      <p class="text-xs text-muted">
        This device receives Purrcy notifications when you're not looking at the app.
      </p>
      <div class="flex flex-wrap gap-2">
        <UButton
          size="xs"
          color="neutral"
          variant="soft"
          :loading="busy"
          data-testid="push-test"
          @click="handleTest"
        >
          Send test
        </UButton>
        <UButton
          size="xs"
          color="neutral"
          variant="ghost"
          :loading="busy"
          data-testid="push-disable"
          @click="handleDisable"
        >
          Disable
        </UButton>
      </div>
    </div>

    <div
      class="space-y-3 border-t border-default pt-3.5"
      data-testid="push-settings"
    >
      <div>
        <h4 class="text-xs font-semibold text-highlighted">
          Delivery settings
        </h4>
        <p class="mt-0.5 text-xs text-muted">
          Shared by all Paired Devices. Quiet Hours follow the Host Node's Time Zone.
        </p>
      </div>

      <UAlert
        v-if="settingsError"
        color="error"
        variant="subtle"
        :description="settingsError"
        data-testid="push-settings-error"
      />
      <UAlert
        v-if="settingsNotice"
        color="success"
        variant="subtle"
        :description="settingsNotice"
        data-testid="push-settings-notice"
      />

      <p
        v-if="settingsLoading"
        class="text-xs text-muted"
        data-testid="push-settings-loading"
      >
        Loading notification settings…
      </p>

      <template v-else>
        <div class="space-y-3 rounded-lg border border-default bg-default/60 p-3">
          <div class="flex items-center justify-between gap-3">
            <div class="min-w-0">
              <p class="text-xs font-medium text-default">
                Quiet Hours
              </p>
              <p class="mt-0.5 text-xs text-muted">
                Pause ordinary notifications during this window. Urgent ones still go through.
              </p>
            </div>
            <USwitch
              v-model="quietEnabled"
              aria-label="Quiet Hours"
              data-testid="push-quiet-hours"
            />
          </div>

          <div
            v-if="quietEnabled"
            class="grid grid-cols-2 gap-3 border-t border-default/70 pt-3"
            data-testid="push-quiet-times"
          >
            <label class="flex flex-col gap-1.5 text-xs text-muted">
              <span class="font-medium text-default">Start</span>
              <UInput
                v-model="quietStart"
                type="time"
                size="sm"
                class="w-full"
                data-testid="push-quiet-start"
              />
            </label>
            <label class="flex flex-col gap-1.5 text-xs text-muted">
              <span class="font-medium text-default">End</span>
              <UInput
                v-model="quietEnd"
                type="time"
                size="sm"
                class="w-full"
                data-testid="push-quiet-end"
              />
            </label>
          </div>
        </div>

        <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label class="flex flex-col gap-1.5 text-xs text-muted">
            <span class="font-medium text-default">Max per hour</span>
            <UInput
              v-model="rateLimit"
              type="number"
              min="1"
              max="60"
              size="sm"
              class="w-full"
              data-testid="push-rate-limit"
            />
          </label>
          <label class="flex flex-col gap-1.5 text-xs text-muted">
            <span class="font-medium text-default">Notification text</span>
            <USelect
              v-model="detail"
              :items="DETAIL_OPTIONS"
              size="sm"
              class="w-full"
              data-testid="push-detail"
            />
          </label>
        </div>

        <div class="flex justify-end pt-0.5">
          <UButton
            size="sm"
            color="primary"
            :loading="settingsBusy"
            :disabled="settingsLoading"
            data-testid="push-settings-save"
            @click="handleSaveSettings"
          >
            Save delivery settings
          </UButton>
        </div>
      </template>
    </div>
  </UCard>
</template>
