<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  detectPushSupport,
  disablePush,
  enablePush,
  isIosDevice,
  sendTestPush,
  type AuthorizedFetch,
  type PushSupportState,
} from '~/utils/pushNotifications'

const props = defineProps<{
  activeHostUrl: string
  authorizedFetch: AuthorizedFetch
}>()

const support = ref<PushSupportState | 'loading'>('loading')
const registration = ref<ServiceWorkerRegistration | null>(null)
const busy = ref(false)
const error = ref<string | null>(null)
const notice = ref<string | null>(null)
const hostDisabled = ref(false)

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

onMounted(() => {
  void refreshSupport()
})
</script>

<template>
  <UCard
    variant="subtle"
    data-testid="push-card"
    :ui="{ header: 'flex items-center justify-between gap-2 p-3.5', body: 'space-y-3 p-3.5 pt-0' }"
  >
    <template #header>
      <div class="flex items-center gap-2">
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
  </UCard>
</template>
