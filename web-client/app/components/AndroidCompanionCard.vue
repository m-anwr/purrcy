<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  getNativeBridge,
  type CompanionStatus,
  type DeviceToolSwitches,
  type InstalledAppInfo,
  type NativeBridge,
} from '~/utils/nativeBridge'

const props = defineProps<{
  bridge?: NativeBridge | null
}>()

const TOOL_LABELS: Record<string, string> = {
  android_device_status: 'Device status (battery, network, DND)',
  android_dismiss_notification: 'Dismiss notifications',
  android_reply_notification: 'Reply to notifications (opt-in)',
  android_open_url: 'Open URLs',
  android_share_text: 'Share text',
  android_set_alarm: 'Set alarms',
  android_set_timer: 'Set timers',
  android_set_dnd: 'Change Do Not Disturb',
  android_ring_alarm: 'Ring Purrcy alarm',
  android_stop_alarm: 'Stop Purrcy alarm',
  android_read_calendar: 'Read calendar events',
  android_create_calendar_event: 'Create calendar events (opt-in)',
  android_update_calendar_event: 'Update calendar events (opt-in)',
  android_read_contacts: 'Search contacts (read-only)',
  android_read_sms: 'Read SMS messages',
  android_send_sms: 'Send SMS messages (opt-in)',
  android_read_call_log: 'Read call log',
  android_call_phone: 'Place phone calls (opt-in)',
  android_get_location: 'Get current location (on-demand)',
}

const loading = ref(true)
const busy = ref(false)
const error = ref<string | null>(null)
const status = ref<CompanionStatus | null>(null)
const installedApps = ref<InstalledAppInfo[]>([])
const allowlist = ref<string[]>([])
const appSearch = ref('')
const toolSwitches = ref<DeviceToolSwitches>({})

function activeBridge(): NativeBridge | null {
  return props.bridge ?? getNativeBridge()
}

const allowlistSet = computed(() => new Set(allowlist.value))

const filteredApps = computed(() => {
  const q = appSearch.value.trim().toLowerCase()
  const sorted = [...installedApps.value].sort((a, b) => {
    const aSelected = allowlistSet.value.has(a.packageName) ? 0 : 1
    const bSelected = allowlistSet.value.has(b.packageName) ? 0 : 1
    if (aSelected !== bSelected) return aSelected - bSelected
    return a.label.localeCompare(b.label)
  })
  if (!q) return sorted
  return sorted.filter(
    (app) => app.label.toLowerCase().includes(q) || app.packageName.toLowerCase().includes(q),
  )
})

const toolEntries = computed(() =>
  Object.entries(toolSwitches.value).map(([name, enabled]) => ({
    name,
    label: TOOL_LABELS[name] ?? name,
    enabled,
  })),
)

const connectionBadge = computed<{
  label: string
  color: 'success' | 'primary' | 'warning' | 'neutral'
}>(() => {
  switch (status.value?.connectionStatus) {
    case 'connected':
      return { label: 'Connected', color: 'success' }
    case 'connecting':
      return { label: 'Connecting', color: 'primary' }
    case 'paused':
      return { label: 'Paused', color: 'neutral' }
    default:
      return { label: 'Disconnected', color: 'warning' }
  }
})

async function loadAll(): Promise<void> {
  const bridge = activeBridge()
  if (!bridge) {
    loading.value = false
    return
  }
  loading.value = true
  error.value = null
  try {
    const [nextStatus, apps, nextAllowlist, nextSwitches] = await Promise.all([
      bridge.getCompanionStatus(),
      bridge.getInstalledApps(),
      bridge.getNotificationAllowlist(),
      bridge.getDeviceToolSwitches(),
    ])
    status.value = nextStatus
    installedApps.value = apps
    allowlist.value = nextAllowlist
    toolSwitches.value = nextSwitches
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Unable to load Android Companion status.'
  } finally {
    loading.value = false
  }
}

async function runBridgeAction(
  fallbackError: string,
  action: (bridge: NativeBridge) => Promise<void>,
  options: { trackBusy?: boolean } = {},
): Promise<void> {
  const bridge = activeBridge()
  if (!bridge || (options.trackBusy && busy.value)) return
  if (options.trackBusy) busy.value = true
  error.value = null
  try {
    await action(bridge)
  } catch (err) {
    error.value = err instanceof Error ? err.message : fallbackError
  } finally {
    if (options.trackBusy) busy.value = false
  }
}

async function toggleBackgroundSync(enabled: boolean): Promise<void> {
  await runBridgeAction(
    'Unable to update Background Sync.',
    async (bridge) => {
      status.value = await bridge.setBackgroundSync(enabled)
    },
    { trackBusy: true },
  )
}

async function handleOpenBatterySettings(): Promise<void> {
  await runBridgeAction('Unable to open battery settings.', (bridge) => bridge.openBatterySettings())
}

async function toggleFloatingBubble(enabled: boolean): Promise<void> {
  await runBridgeAction(
    'Unable to update Floating Bubble.',
    async (bridge) => {
      status.value = await bridge.setFloatingBubbleEnabled(enabled)
    },
    { trackBusy: true },
  )
}

async function handleOpenOverlayPermissionSettings(): Promise<void> {
  await runBridgeAction('Unable to open overlay permission settings.', (bridge) =>
    bridge.openOverlayPermissionSettings(),
  )
}

async function handleRequestNotifications(): Promise<void> {
  await runBridgeAction(
    'Unable to request notification permission.',
    async (bridge) => {
      const res = await bridge.requestNotificationPermission()
      if (status.value) {
        status.value = { ...status.value, notificationPermissionGranted: res.granted }
      }
    },
    { trackBusy: true },
  )
}

async function handleRequestPermissions(permissions: string[]): Promise<void> {
  await runBridgeAction(
    'Unable to request Android permissions.',
    async (bridge) => {
      await bridge.requestPermissions(permissions)
      status.value = await bridge.getCompanionStatus()
    },
    { trackBusy: true },
  )
}

async function handleOpenNotificationChannels(): Promise<void> {
  await runBridgeAction('Unable to open notification channels.', (bridge) => bridge.openNotificationChannels())
}

async function handleOpenListenerSettings(): Promise<void> {
  await runBridgeAction('Unable to open Notification Access settings.', (bridge) =>
    bridge.openNotificationListenerSettings(),
  )
}

async function toggleAppAllowlist(packageName: string, allowed: boolean): Promise<void> {
  const next = allowed
    ? Array.from(new Set([...allowlist.value, packageName]))
    : allowlist.value.filter((pkg) => pkg !== packageName)
  await runBridgeAction(
    'Unable to update notification allowlist.',
    async (bridge) => {
      allowlist.value = await bridge.setNotificationAllowlist(next)
    },
    { trackBusy: true },
  )
}

async function toggleDeviceTool(toolName: string, enabled: boolean): Promise<void> {
  await runBridgeAction(
    'Unable to update Device Tool switch.',
    async (bridge) => {
      toolSwitches.value = await bridge.setDeviceToolSwitch(toolName, enabled)
    },
    { trackBusy: true },
  )
}

function handleVisibilityChange(): void {
  if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
    void loadAll()
  }
}

onMounted(() => {
  void loadAll()
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', handleVisibilityChange)
  }
})

onBeforeUnmount(() => {
  if (typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', handleVisibilityChange)
  }
})
</script>

<template>
  <UCard
    variant="subtle"
    data-testid="android-companion-card"
    :ui="{ body: 'space-y-5' }"
  >
    <template #header>
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <UIcon
            name="i-lucide-smartphone"
            class="size-4 text-muted"
          />
          <h3 class="text-sm font-semibold text-highlighted">
            Android Companion
          </h3>
          <UBadge
            v-if="status"
            :color="connectionBadge.color"
            variant="subtle"
            size="xs"
            data-testid="android-connection-status"
          >
            {{ connectionBadge.label }}
          </UBadge>
        </div>
        <UButton
          size="xs"
          color="neutral"
          variant="soft"
          icon="i-lucide-refresh-cw"
          :loading="loading"
          data-testid="android-companion-refresh"
          @click="loadAll"
        >
          Refresh
        </UButton>
      </div>
    </template>

    <UAlert
      v-if="error"
      color="error"
      variant="subtle"
      :description="error"
      data-testid="android-companion-error"
    />

    <p
      v-if="loading && !status"
      class="text-xs text-muted"
    >
      Loading Android Companion controls…
    </p>

    <template v-else-if="status">
      <!-- Background Sync & Battery Optimization -->
      <div class="space-y-4">
        <div class="flex items-center justify-between gap-4">
          <div class="min-w-0">
            <p class="text-sm font-medium text-highlighted">
              Background Sync
            </p>
            <p class="text-xs text-muted">
              Keep the Foreground Service connected for native notifications and Device Tools.
            </p>
          </div>
          <USwitch
            :model-value="status.backgroundSyncEnabled"
            :disabled="busy"
            aria-label="Background Sync"
            data-testid="android-background-sync-toggle"
            @update:model-value="toggleBackgroundSync"
          />
        </div>

        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="min-w-0">
            <p class="text-sm font-medium text-highlighted">
              {{ status.isMiui ? 'MIUI / Battery Optimization' : 'Battery Optimization' }}
            </p>
            <p class="text-xs text-muted">
              {{ status.batteryOptimizationIgnored ? 'Unrestricted background battery enabled.' : 'Exempt Purrcy from battery optimization for reliable background sync and emergency rings.' }}
            </p>
          </div>
          <UButton
            size="xs"
            color="neutral"
            variant="soft"
            data-testid="android-battery-settings"
            @click="handleOpenBatterySettings"
          >
            Battery settings
          </UButton>
        </div>

        <USeparator />

        <div
          class="space-y-2.5"
          data-testid="android-secretary-permissions"
        >
          <p class="text-xs font-semibold uppercase tracking-wide text-muted">
            Secretary Permissions (Opt-In)
          </p>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <p class="text-sm font-medium text-highlighted">
                  Calendar
                </p>
                <UBadge
                  :color="status.calendarReadGranted ? 'success' : 'neutral'"
                  variant="subtle"
                  size="xs"
                >
                  {{ status.calendarWriteGranted ? 'Read & Write' : status.calendarReadGranted ? 'Read-only' : 'Not granted' }}
                </UBadge>
              </div>
              <p class="text-xs text-muted">
                Read synced phone calendars and optionally create or update events.
              </p>
            </div>
            <div class="flex flex-wrap gap-1.5">
              <UButton
                v-if="!status.calendarReadGranted"
                size="xs"
                color="neutral"
                variant="soft"
                :disabled="busy"
                data-testid="android-grant-calendar-read"
                @click="handleRequestPermissions(['android.permission.READ_CALENDAR'])"
              >
                Grant Read
              </UButton>
              <UButton
                v-if="!status.calendarWriteGranted"
                size="xs"
                color="neutral"
                variant="soft"
                :disabled="busy"
                data-testid="android-grant-calendar-write"
                @click="handleRequestPermissions(['android.permission.READ_CALENDAR', 'android.permission.WRITE_CALENDAR'])"
              >
                Grant Write
              </UButton>
            </div>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <p class="text-sm font-medium text-highlighted">
                  Contacts
                </p>
                <UBadge
                  :color="status.contactsReadGranted ? 'success' : 'neutral'"
                  variant="subtle"
                  size="xs"
                >
                  {{ status.contactsReadGranted ? 'Read-only' : 'Not granted' }}
                </UBadge>
              </div>
              <p class="text-xs text-muted">
                Resolve sender names, phone numbers, and VIPs (strictly read-only).
              </p>
            </div>
            <UButton
              v-if="!status.contactsReadGranted"
              size="xs"
              color="neutral"
              variant="soft"
              :disabled="busy"
              data-testid="android-grant-contacts-read"
              @click="handleRequestPermissions(['android.permission.READ_CONTACTS'])"
            >
              Grant Read
            </UButton>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <p class="text-sm font-medium text-highlighted">
                  Calls &amp; Call Log
                </p>
                <UBadge
                  :color="(status.callLogReadGranted || status.phoneStateGranted) ? 'success' : 'neutral'"
                  variant="subtle"
                  size="xs"
                >
                  {{ status.callPhoneGranted ? 'Read & Call' : (status.callLogReadGranted || status.phoneStateGranted) ? 'Observe & Log' : 'Not granted' }}
                </UBadge>
              </div>
              <p class="text-xs text-muted">
                Detect active calls, read call logs, and optionally place calls behind Approval Gates.
              </p>
            </div>
            <div class="flex flex-wrap gap-1.5">
              <UButton
                v-if="!status.callLogReadGranted || !status.phoneStateGranted"
                size="xs"
                color="neutral"
                variant="soft"
                :disabled="busy"
                data-testid="android-grant-calls-read"
                @click="handleRequestPermissions(['android.permission.READ_PHONE_STATE', 'android.permission.READ_CALL_LOG'])"
              >
                Grant Observe
              </UButton>
              <UButton
                v-if="!status.callPhoneGranted"
                size="xs"
                color="neutral"
                variant="soft"
                :disabled="busy"
                data-testid="android-grant-call-phone"
                @click="handleRequestPermissions(['android.permission.CALL_PHONE'])"
              >
                Grant Call
              </UButton>
            </div>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <p class="text-sm font-medium text-highlighted">
                  SMS
                </p>
                <UBadge
                  :color="status.smsReadGranted ? 'success' : 'neutral'"
                  variant="subtle"
                  size="xs"
                >
                  {{ status.smsSendGranted ? 'Read & Send' : status.smsReadGranted ? 'Read-only' : 'Not granted' }}
                </UBadge>
              </div>
              <p class="text-xs text-muted">
                Read OTPs/alerts on demand, trigger Routines on incoming SMS, and optionally send SMS.
              </p>
            </div>
            <div class="flex flex-wrap gap-1.5">
              <UButton
                v-if="!status.smsReadGranted"
                size="xs"
                color="neutral"
                variant="soft"
                :disabled="busy"
                data-testid="android-grant-sms-read"
                @click="handleRequestPermissions(['android.permission.READ_SMS', 'android.permission.RECEIVE_SMS'])"
              >
                Grant Read
              </UButton>
              <UButton
                v-if="!status.smsSendGranted"
                size="xs"
                color="neutral"
                variant="soft"
                :disabled="busy"
                data-testid="android-grant-sms-send"
                @click="handleRequestPermissions(['android.permission.SEND_SMS'])"
              >
                Grant Send
              </UButton>
            </div>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <p class="text-sm font-medium text-highlighted">
                  Location &amp; Context Signals
                </p>
                <UBadge
                  :color="status.locationGranted ? 'success' : 'neutral'"
                  variant="subtle"
                  size="xs"
                >
                  {{ status.backgroundLocationGranted ? 'Geofences Ready' : status.locationGranted ? 'Foreground Only' : 'Not granted' }}
                </UBadge>
              </div>
              <p class="text-xs text-muted">
                Emit Saved Place arrival/departure, Bluetooth, and activity Context Signals without streaming raw GPS.
              </p>
            </div>
            <div class="flex flex-wrap gap-1.5">
              <UButton
                v-if="!status.locationGranted"
                size="xs"
                color="neutral"
                variant="soft"
                :disabled="busy"
                data-testid="android-grant-location"
                @click="handleRequestPermissions(['android.permission.ACCESS_FINE_LOCATION'])"
              >
                Grant Location
              </UButton>
              <UButton
                v-if="status.locationGranted && !status.backgroundLocationGranted"
                size="xs"
                color="neutral"
                variant="soft"
                :disabled="busy"
                data-testid="android-grant-background-location"
                @click="handleRequestPermissions(['android.permission.ACCESS_BACKGROUND_LOCATION'])"
              >
                Enable Geofences
              </UButton>
              <UButton
                v-if="!status.bluetoothConnectGranted"
                size="xs"
                color="neutral"
                variant="soft"
                :disabled="busy"
                data-testid="android-grant-bluetooth"
                @click="handleRequestPermissions(['android.permission.BLUETOOTH_CONNECT'])"
              >
                Grant Bluetooth
              </UButton>
              <UButton
                v-if="!status.activityRecognitionGranted"
                size="xs"
                color="neutral"
                variant="soft"
                :disabled="busy"
                data-testid="android-grant-activity"
                @click="handleRequestPermissions(['android.permission.ACTIVITY_RECOGNITION'])"
              >
                Grant Activity
              </UButton>
            </div>
          </div>
        </div>

        <div class="space-y-2">
          <div class="flex items-center justify-between gap-4">
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <p class="text-sm font-medium text-highlighted">
                  Floating Bubble
                </p>
                <UBadge
                  v-if="status.floatingBubbleEnabled && !status.overlayPermissionGranted"
                  color="warning"
                  variant="subtle"
                  size="xs"
                >
                  Permission needed
                </UBadge>
              </div>
              <p class="text-xs text-muted">
                Show a draggable floating bubble over other apps for quick Timeline replies.
              </p>
            </div>
            <USwitch
              :model-value="Boolean(status.floatingBubbleEnabled)"
              :disabled="busy"
              aria-label="Floating Bubble"
              data-testid="android-floating-bubble-toggle"
              @update:model-value="toggleFloatingBubble"
            />
          </div>
          <p
            v-if="status.floatingBubbleEnabled && !status.backgroundSyncEnabled"
            class="text-xs text-warning"
            data-testid="android-floating-bubble-sync-warning"
          >
            Enable Background Sync above so the Floating Bubble can stay active.
          </p>
          <div
            v-if="!status.overlayPermissionGranted"
            class="flex flex-wrap items-center justify-between gap-2"
          >
            <p class="text-xs text-muted">
              Allow “Display over other apps” so the Floating Bubble can appear over other apps.
            </p>
            <UButton
              size="xs"
              color="neutral"
              variant="soft"
              data-testid="android-overlay-permission-settings"
              @click="handleOpenOverlayPermissionSettings"
            >
              Overlay permission
            </UButton>
          </div>
        </div>
      </div>

      <USeparator />

      <!-- Notification & Listener Permissions -->
      <div class="space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="text-sm font-medium text-highlighted">Notifications</span>
            <UBadge
              :color="status.notificationPermissionGranted ? 'success' : 'warning'"
              variant="subtle"
              size="xs"
            >
              {{ status.notificationPermissionGranted ? 'Allowed' : 'Permission needed' }}
            </UBadge>
          </div>
          <div class="flex flex-wrap gap-1.5">
            <UButton
              v-if="!status.notificationPermissionGranted"
              size="xs"
              color="primary"
              :loading="busy"
              data-testid="android-request-notifications"
              @click="handleRequestNotifications"
            >
              Allow
            </UButton>
            <UButton
              size="xs"
              color="neutral"
              variant="soft"
              data-testid="android-notification-channels"
              @click="handleOpenNotificationChannels"
            >
              Channels
            </UButton>
          </div>
        </div>

        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="text-sm font-medium text-highlighted">Notification Listener</span>
            <UBadge
              :color="status.notificationListenerEnabled ? 'success' : 'neutral'"
              variant="subtle"
              size="xs"
            >
              {{ status.notificationListenerEnabled ? 'Enabled' : 'Off' }}
            </UBadge>
          </div>
          <UButton
            size="xs"
            color="neutral"
            variant="soft"
            data-testid="android-listener-settings"
            @click="handleOpenListenerSettings"
          >
            Listener settings
          </UButton>
        </div>
      </div>

      <USeparator />

      <!-- Per-App Notification Allowlist -->
      <div class="space-y-3">
        <div>
          <h4 class="text-xs font-semibold text-highlighted">
            Captured Notification Allowlist ({{ allowlist.length }} selected)
          </h4>
          <p class="mt-0.5 text-xs text-muted">
            Default-deny on this device. Only notifications from selected apps are synced.
          </p>
        </div>

        <UInput
          v-model="appSearch"
          size="sm"
          icon="i-lucide-search"
          placeholder="Search installed apps…"
          aria-label="Search installed apps"
          class="w-full"
          data-testid="android-app-search"
        />

        <ul
          v-if="filteredApps.length > 0"
          class="max-h-48 divide-y divide-default overflow-y-auto rounded-lg border border-default bg-default"
        >
          <li
            v-for="app in filteredApps"
            :key="app.packageName"
            class="flex items-center justify-between gap-2 px-3 py-2"
            :data-testid="`android-app-row-${app.packageName}`"
          >
            <div class="min-w-0">
              <p class="truncate text-xs font-medium text-highlighted">
                {{ app.label }}
              </p>
              <p class="truncate font-mono text-[11px] text-muted">
                {{ app.packageName }}
              </p>
            </div>
            <USwitch
              :model-value="allowlistSet.has(app.packageName)"
              :disabled="busy"
              :aria-label="`Allow ${app.label}`"
              :data-testid="`android-app-toggle-${app.packageName}`"
              @update:model-value="(val: boolean) => toggleAppAllowlist(app.packageName, val)"
            />
          </li>
        </ul>
        <p
          v-else
          class="text-xs text-muted"
        >
          No matching apps found.
        </p>
      </div>

      <USeparator />

      <!-- Per-Tool Local Kill-Switches -->
      <div class="space-y-3">
        <div>
          <h4 class="text-xs font-semibold text-highlighted">
            Device Tool Kill-Switches
          </h4>
          <p class="mt-0.5 text-xs text-muted">
            Stored locally on this phone. Disabled tools are rejected before execution.
          </p>
        </div>

        <ul
          v-if="toolEntries.length > 0"
          class="divide-y divide-default overflow-hidden rounded-lg border border-default bg-default"
        >
          <li
            v-for="tool in toolEntries"
            :key="tool.name"
            class="flex items-center justify-between gap-2 px-3 py-2"
          >
            <div class="min-w-0">
              <p class="truncate text-xs font-medium text-highlighted">
                {{ tool.label }}
              </p>
              <p class="truncate font-mono text-[11px] text-muted">
                {{ tool.name }}
              </p>
            </div>
            <USwitch
              :model-value="tool.enabled"
              :disabled="busy"
              :aria-label="`Enable ${tool.name}`"
              :data-testid="`android-tool-toggle-${tool.name}`"
              @update:model-value="(val: boolean) => toggleDeviceTool(tool.name, val)"
            />
          </li>
        </ul>
      </div>
    </template>
  </UCard>
</template>
