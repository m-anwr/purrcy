<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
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
  android_open_url: 'Open URLs',
  android_share_text: 'Share text',
  android_set_alarm: 'Set alarms',
  android_set_timer: 'Set timers',
  android_set_dnd: 'Change Do Not Disturb',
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

async function toggleBackgroundSync(enabled: boolean): Promise<void> {
  const bridge = activeBridge()
  if (!bridge || busy.value) return
  busy.value = true
  error.value = null
  try {
    status.value = await bridge.setBackgroundSync(enabled)
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Unable to update Background Sync.'
  } finally {
    busy.value = false
  }
}

async function handleOpenBatterySettings(): Promise<void> {
  const bridge = activeBridge()
  if (!bridge) return
  error.value = null
  try {
    await bridge.openBatterySettings()
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Unable to open battery settings.'
  }
}

async function handleRequestNotifications(): Promise<void> {
  const bridge = activeBridge()
  if (!bridge || busy.value) return
  busy.value = true
  error.value = null
  try {
    const res = await bridge.requestNotificationPermission()
    if (status.value) {
      status.value = { ...status.value, notificationPermissionGranted: res.granted }
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Unable to request notification permission.'
  } finally {
    busy.value = false
  }
}

async function handleOpenNotificationChannels(): Promise<void> {
  const bridge = activeBridge()
  if (!bridge) return
  error.value = null
  try {
    await bridge.openNotificationChannels()
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Unable to open notification channels.'
  }
}

async function handleOpenListenerSettings(): Promise<void> {
  const bridge = activeBridge()
  if (!bridge) return
  error.value = null
  try {
    await bridge.openNotificationListenerSettings()
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Unable to open Notification Access settings.'
  }
}

async function toggleAppAllowlist(packageName: string, allowed: boolean): Promise<void> {
  const bridge = activeBridge()
  if (!bridge || busy.value) return
  busy.value = true
  error.value = null
  const next = allowed
    ? Array.from(new Set([...allowlist.value, packageName]))
    : allowlist.value.filter((pkg) => pkg !== packageName)
  try {
    allowlist.value = await bridge.setNotificationAllowlist(next)
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Unable to update notification allowlist.'
  } finally {
    busy.value = false
  }
}

async function toggleDeviceTool(toolName: string, enabled: boolean): Promise<void> {
  const bridge = activeBridge()
  if (!bridge || busy.value) return
  busy.value = true
  error.value = null
  try {
    toolSwitches.value = await bridge.setDeviceToolSwitch(toolName, enabled)
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Unable to update Device Tool switch.'
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  void loadAll()
})
</script>

<template>
  <UCard
    variant="subtle"
    data-testid="android-companion-card"
    :ui="{ header: 'flex items-center justify-between gap-2 p-4', body: 'space-y-4 p-4 pt-0' }"
  >
    <template #header>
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
        :loading="loading"
        data-testid="android-companion-refresh"
        @click="loadAll"
      >
        Refresh
      </UButton>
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
      <div class="space-y-3 rounded-lg border border-default bg-default/60 p-3">
        <div class="flex items-center justify-between gap-3">
          <div class="min-w-0">
            <p class="text-xs font-medium text-default">
              Background Sync
            </p>
            <p class="mt-0.5 text-xs text-muted">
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

        <div class="flex flex-wrap items-center justify-between gap-2 border-t border-default/70 pt-2.5">
          <div class="min-w-0">
            <p class="text-xs font-medium text-default">
              {{ status.isMiui ? 'MIUI / Battery Optimization' : 'Battery Optimization' }}
            </p>
            <p class="text-xs text-muted">
              {{ status.batteryOptimizationIgnored ? 'Unrestricted background battery enabled.' : 'Set battery saver to No restrictions for reliable delivery.' }}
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
      </div>

      <!-- Notification & Listener Permissions -->
      <div class="space-y-2.5 rounded-lg border border-default bg-default/60 p-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="text-xs font-medium text-default">Notifications</span>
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

        <div class="flex flex-wrap items-center justify-between gap-2 border-t border-default/70 pt-2.5">
          <div class="flex items-center gap-2">
            <span class="text-xs font-medium text-default">Notification Listener</span>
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

      <!-- Per-App Notification Allowlist -->
      <div class="space-y-2.5 border-t border-default pt-3">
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
          size="xs"
          placeholder="Search installed apps…"
          aria-label="Search installed apps"
          class="w-full"
          data-testid="android-app-search"
        />

        <ul
          v-if="filteredApps.length > 0"
          class="max-h-48 space-y-1.5 overflow-y-auto pr-1"
        >
          <li
            v-for="app in filteredApps"
            :key="app.packageName"
            class="flex items-center justify-between gap-2 rounded-md border border-default bg-default px-2.5 py-1.5"
            :data-testid="`android-app-row-${app.packageName}`"
          >
            <div class="min-w-0">
              <p class="truncate text-xs font-medium text-default">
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

      <!-- Per-Tool Local Kill-Switches -->
      <div class="space-y-2.5 border-t border-default pt-3">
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
          class="space-y-1.5"
        >
          <li
            v-for="tool in toolEntries"
            :key="tool.name"
            class="flex items-center justify-between gap-2 rounded-md border border-default bg-default px-2.5 py-1.5"
          >
            <div class="min-w-0">
              <p class="truncate text-xs font-medium text-default">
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
