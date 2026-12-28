<script setup lang="ts">
import type {
  DiagnosticsResponse,
  McpServerExtensionItem,
  MemoryEntryItem,
  MemoryUpdateRequest,
  PairedDeviceInfo,
  RollingSummaryResponse,
  SkillExtensionItem,
} from '~/types/generated/types.gen'
import type { MemoryFilterState } from './MemorySettings.vue'
import type { ThemePreference } from '~/utils/themeMode'
import type { AppMode } from '~/utils/appMode'
import type { StageLayout } from '~/utils/stageLayout'
import {
  fetchDiagnostics,
  updateHostUrlWithValidation,
} from '~/utils/diagnosticsClient'
import {
  deleteMemory,
  fetchMemories,
  fetchRollingSummary,
  resetRollingSummary,
  updateMemory,
  type MemoryCategory,
} from '~/utils/memoryClient'
import {
  fetchExtensions,
  refreshMcpTools,
  removeMcpServer,
  removeSkill,
  setMcpAutoApprove,
  setMcpSecret,
  setMcpServerEnabled,
  setSkillDisabled,
} from '~/utils/extensionsClient'
import { isAndroidNative } from '~/utils/nativeBridge'

export type SettingsTab = 'appearance' | 'models' | 'memory' | 'devices' | 'autonomy' | 'extensions' | 'speech'

const open = defineModel<boolean>('open', { default: false })
const tab = defineModel<SettingsTab>('tab', { default: 'appearance' })

const TAB_ITEMS = [
  { label: 'Appearance', value: 'appearance', icon: 'i-lucide-palette', slot: 'appearance' },
  { label: 'Models', value: 'models', icon: 'i-lucide-cpu', slot: 'models' },
  { label: 'Memory', value: 'memory', icon: 'i-lucide-brain', slot: 'memory' },
  { label: 'Devices', value: 'devices', icon: 'i-lucide-monitor-smartphone', slot: 'devices' },
  { label: 'Autonomy', value: 'autonomy', icon: 'i-lucide-shield-check', slot: 'autonomy' },
  { label: 'Extensions', value: 'extensions', icon: 'i-lucide-puzzle', slot: 'extensions' },
  { label: 'Voice', value: 'speech', icon: 'i-lucide-volume-2', slot: 'speech' },
] satisfies Array<{ label: string, value: SettingsTab, icon: string, slot: string }>

const { client, activeHostUrl, pairedDevice, disconnectHost } = useAuth()
const androidNative = computed(() => isAndroidNative())
const { $pwa } = useNuxtApp()
const { layout: stageLayout, options: stageLayoutOptions, setStageLayout } = useStageLayout()
const { mode: appMode, options: appModeOptions, setMode: setAppMode } = useAppMode()
const {
  preference: themePreference,
  systemTheme,
  options: themeOptions,
  setTheme,
} = useThemeMode()
const {
  providers,
  providerTypes,
  modelSettings,
  modelsCache,
  loadingModels,
  refreshAll: refreshProvidersAndModels,
  loadModels,
  loadAllConfiguredModels,
  createProvider,
  saveKey,
  deleteKey,
  verifyDraft,
  verify,
  saveModelSettings,
} = useProviders()

const THEME_ICONS: Record<ThemePreference, string> = {
  system: 'i-lucide-monitor',
  light: 'i-lucide-sun',
  dark: 'i-lucide-moon',
}

const themeItems = computed(() =>
  themeOptions.map((option) => ({
    label: option.label,
    value: option.id,
    icon: THEME_ICONS[option.id],
    description:
      option.id === 'system'
        ? `Currently ${systemTheme.value}`
        : option.id === 'light'
          ? 'Bright'
          : 'Low glare',
  })),
)

const appModeItems = computed(() =>
  appModeOptions.map((option) => ({
    label: option.label,
    value: option.id,
    description: option.description,
  })),
)

const stageLayoutItems = computed(() =>
  stageLayoutOptions.map((option) => ({
    label: option.label,
    value: option.id,
    description: option.description,
  })),
)

const themeModel = computed({
  get: () => themePreference.value,
  set: (value: string) => setTheme(value as ThemePreference),
})

const appModeModel = computed({
  get: () => appMode.value,
  set: (value: string) => setAppMode(value as AppMode),
})

const stageLayoutModel = computed({
  get: () => stageLayout.value,
  set: (value: string) => setStageLayout(value as StageLayout),
})

const devices = ref<PairedDeviceInfo[]>([])
const loading = ref(false)
const revokingId = ref<string | null>(null)
const pruningRevoked = ref(false)
const errorMessage = ref<string | null>(null)

const diagnostics = ref<DiagnosticsResponse | null>(null)
const loadingDiagnostics = ref(false)
const diagnosticsError = ref<string | null>(null)

const rollingSummary = ref<RollingSummaryResponse | null>(null)
const loadingSummary = ref(false)
const resettingSummary = ref(false)
const summaryErrorMessage = ref<string | null>(null)

const memories = ref<MemoryEntryItem[]>([])
const memoriesTotal = ref(0)
const loadingMemories = ref(false)
const loadingMoreMemories = ref(false)
const memoriesErrorMessage = ref<string | null>(null)
const memorySearchQuery = ref('')
const memoryCategory = ref<MemoryCategory | 'all'>('all')
const showInvalidatedMemories = ref(false)

const skills = ref<SkillExtensionItem[]>([])
const mcpServers = ref<McpServerExtensionItem[]>([])
const loadingExtensions = ref(false)
const extensionsError = ref<string | null>(null)
const extensionBusyName = ref<string | null>(null)

const authorizedFetch = (hostUrl: string, path: string, init?: RequestInit) =>
  client.authorizedFetch(hostUrl, path, init)

async function loadExtensions() {
  if (!pairedDevice.value) {
    skills.value = []
    mcpServers.value = []
    return
  }
  loadingExtensions.value = true
  extensionsError.value = null
  try {
    const response = await fetchExtensions(authorizedFetch, activeHostUrl.value)
    skills.value = response.skills ?? []
    mcpServers.value = response.mcp_servers ?? []
  }
  catch (err) {
    extensionsError.value = err instanceof Error ? err.message : 'Unable to load Extensions'
  }
  finally {
    loadingExtensions.value = false
  }
}

async function runExtensionAction(name: string, action: () => Promise<unknown>) {
  extensionBusyName.value = name
  extensionsError.value = null
  try {
    await action()
    await loadExtensions()
  }
  catch (err) {
    extensionsError.value = err instanceof Error ? err.message : 'Unable to update Extension'
  }
  finally {
    extensionBusyName.value = null
  }
}

async function handleSetSkillDisabled(name: string, disabled: boolean) {
  await runExtensionAction(name, () =>
    setSkillDisabled(authorizedFetch, activeHostUrl.value, name, { disabled }))
}

async function handleRemoveSkill(name: string) {
  await runExtensionAction(name, () => removeSkill(authorizedFetch, activeHostUrl.value, name))
}

async function handleSetMcpEnabled(name: string, enabled: boolean) {
  await runExtensionAction(name, () =>
    setMcpServerEnabled(authorizedFetch, activeHostUrl.value, name, { enabled }))
}

async function handleSetMcpAutoApprove(name: string, value: boolean) {
  await runExtensionAction(name, () =>
    setMcpAutoApprove(authorizedFetch, activeHostUrl.value, name, { auto_approve_readonly: value }))
}

async function handleSetMcpSecret(name: string, envName: string, value: string) {
  await runExtensionAction(name, () =>
    setMcpSecret(authorizedFetch, activeHostUrl.value, name, { env_name: envName, value }))
}

async function handleRefreshMcpTools(name: string) {
  await runExtensionAction(name, () => refreshMcpTools(authorizedFetch, activeHostUrl.value, name))
}

async function handleRemoveMcpServer(name: string) {
  await runExtensionAction(name, () => removeMcpServer(authorizedFetch, activeHostUrl.value, name))
}

async function loadMemories(filters?: MemoryFilterState) {
  if (!pairedDevice.value) {
    memories.value = []
    memoriesTotal.value = 0
    return
  }
  if (filters) {
    memorySearchQuery.value = filters.q
    memoryCategory.value = filters.category
    showInvalidatedMemories.value = filters.includeInvalidated
  }
  loadingMemories.value = true
  memoriesErrorMessage.value = null
  try {
    const response = await fetchMemories(
      (hostUrl, path, init) => client.authorizedFetch(hostUrl, path, init),
      activeHostUrl.value,
      {
        q: memorySearchQuery.value,
        category: memoryCategory.value,
        includeInvalidated: showInvalidatedMemories.value,
      },
    )
    memories.value = response.entries
    memoriesTotal.value = response.total
  } catch (err) {
    memoriesErrorMessage.value =
      err instanceof Error ? err.message : 'Unable to load Memory Entries'
  } finally {
    loadingMemories.value = false
  }
}

async function loadMoreMemories() {
  if (
    !pairedDevice.value
    || loadingMemories.value
    || loadingMoreMemories.value
    || memories.value.length >= memoriesTotal.value
  ) {
    return
  }
  loadingMoreMemories.value = true
  memoriesErrorMessage.value = null
  try {
    const response = await fetchMemories(
      (hostUrl, path, init) => client.authorizedFetch(hostUrl, path, init),
      activeHostUrl.value,
      {
        q: memorySearchQuery.value,
        category: memoryCategory.value,
        includeInvalidated: showInvalidatedMemories.value,
        offset: memories.value.length,
      },
    )
    const seenIds = new Set(memories.value.map((entry) => entry.id))
    const appended = response.entries.filter((entry) => !seenIds.has(entry.id))
    memories.value = [...memories.value, ...appended]
    memoriesTotal.value = response.total
  } catch (err) {
    memoriesErrorMessage.value =
      err instanceof Error ? err.message : 'Unable to load more Memory Entries'
  } finally {
    loadingMoreMemories.value = false
  }
}

async function handleUpdateMemory(memoryId: string, body: MemoryUpdateRequest) {
  if (!pairedDevice.value) {
    return
  }
  memoriesErrorMessage.value = null
  try {
    await updateMemory(
      (hostUrl, path, init) => client.authorizedFetch(hostUrl, path, init),
      activeHostUrl.value,
      memoryId,
      body,
    )
    await loadMemories()
  } catch (err) {
    memoriesErrorMessage.value =
      err instanceof Error ? err.message : 'Unable to update Memory Entry'
    throw err
  }
}

async function handleForgetMemory(memoryId: string) {
  if (!pairedDevice.value) {
    return
  }
  memoriesErrorMessage.value = null
  try {
    await deleteMemory(
      (hostUrl, path, init) => client.authorizedFetch(hostUrl, path, init),
      activeHostUrl.value,
      memoryId,
    )
    await loadMemories()
  } catch (err) {
    memoriesErrorMessage.value =
      err instanceof Error ? err.message : 'Unable to forget Memory Entry'
    throw err
  }
}

async function loadRollingSummary() {
  if (!pairedDevice.value) {
    rollingSummary.value = null
    return
  }
  loadingSummary.value = true
  summaryErrorMessage.value = null
  try {
    rollingSummary.value = await fetchRollingSummary(
      (hostUrl, path, init) => client.authorizedFetch(hostUrl, path, init),
      activeHostUrl.value,
    )
  } catch (err) {
    summaryErrorMessage.value =
      err instanceof Error ? err.message : 'Unable to load Rolling Summary'
  } finally {
    loadingSummary.value = false
  }
}

async function handleResetRollingSummary() {
  if (!pairedDevice.value) {
    return
  }
  resettingSummary.value = true
  summaryErrorMessage.value = null
  try {
    rollingSummary.value = await resetRollingSummary(
      (hostUrl, path, init) => client.authorizedFetch(hostUrl, path, init),
      activeHostUrl.value,
    )
  } catch (err) {
    summaryErrorMessage.value =
      err instanceof Error ? err.message : 'Unable to reset Rolling Summary'
    throw err
  } finally {
    resettingSummary.value = false
  }
}

async function loadDevices() {
  if (!pairedDevice.value) {
    devices.value = []
    return
  }
  loading.value = true
  errorMessage.value = null
  try {
    devices.value = await client.listDevices(activeHostUrl.value)
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Unable to load Paired Devices'
  } finally {
    loading.value = false
  }
}

async function handleRevoke(deviceId: string) {
  revokingId.value = deviceId
  errorMessage.value = null
  try {
    await client.revokeDevice(activeHostUrl.value, deviceId)
    await loadDevices()
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Unable to revoke Paired Device'
  } finally {
    revokingId.value = null
  }
}

async function handlePruneRevoked() {
  pruningRevoked.value = true
  errorMessage.value = null
  try {
    await client.pruneRevokedDevices(activeHostUrl.value)
    await loadDevices()
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Unable to clear revoked devices'
  } finally {
    pruningRevoked.value = false
  }
}

async function loadDiagnostics() {
  if (!pairedDevice.value) {
    diagnostics.value = null
    return
  }
  loadingDiagnostics.value = true
  diagnosticsError.value = null
  try {
    diagnostics.value = await fetchDiagnostics(
      (hostUrl, path, init) => client.authorizedFetch(hostUrl, path, init),
      activeHostUrl.value,
    )
  } catch (err) {
    diagnosticsError.value =
      err instanceof Error ? err.message : 'Unable to load Host Node diagnostics'
  } finally {
    loadingDiagnostics.value = false
  }
}

async function refreshDevicesAndDiagnostics() {
  await Promise.all([loadDiagnostics(), loadDevices()])
}

async function handleUpdateHostUrl(nextUrl: string): Promise<{ ok: boolean; error?: string }> {
  const result = await updateHostUrlWithValidation({
    client,
    currentHostUrl: activeHostUrl.value,
    nextHostUrl: nextUrl,
  })
  if (!result.ok) {
    return { ok: false, error: result.error }
  }
  diagnostics.value = result.diagnostics
  diagnosticsError.value = null
  await loadDevices()
  return { ok: true }
}

function handleDisconnectHost() {
  open.value = false
  disconnectHost()
}

watch(open, async (isOpen) => {
  if (isOpen) {
    void loadDevices()
    if (pairedDevice.value) {
      void loadDiagnostics()
      void loadRollingSummary()
      void loadMemories()
      void loadExtensions()
      await refreshProvidersAndModels()
      void loadAllConfiguredModels(false)
    }
  }
})
</script>

<template>
  <USlideover
    v-model:open="open"
    title="Settings"
    description="Manage appearance, models, memory, autonomy, extensions, voice, and connected devices."
    :ui="{
      content: 'w-full max-w-none sm:max-w-2xl',
      header: 'px-5 py-4 sm:px-6',
      body: 'p-0',
    }"
  >
    <template #body>
      <UTabs
        v-model="tab"
        :items="TAB_ITEMS"
        :unmount-on-hide="false"
        variant="link"
        size="sm"
        class="w-full"
        :ui="{
          list: 'sticky top-0 z-10 w-full justify-start gap-1 overflow-x-auto overflow-y-hidden border-b border-default bg-default/95 px-4 py-0 backdrop-blur-sm [scrollbar-width:none] [&::-webkit-scrollbar]:hidden sm:px-6',
          trigger: 'shrink-0 py-2.5',
          content: 'p-5 sm:p-6',
        }"
      >
        <!-- Appearance & Stage (Device Settings, per-device localStorage) -->
        <template #appearance>
          <section class="space-y-6">
            <header class="space-y-1">
              <h2 class="text-base font-semibold text-highlighted">
                Appearance &amp; Stage
              </h2>
              <p class="text-sm text-muted">
                Saved on this device only. Changes apply immediately.
              </p>
            </header>

            <UCard variant="subtle">
              <URadioGroup
                v-model="themeModel"
                :items="themeItems"
                legend="Theme"
                variant="card"
                indicator="hidden"
                orientation="horizontal"
                :ui="{
                  legend: 'mb-3 text-sm font-medium text-highlighted',
                  fieldset: 'grid grid-cols-3 gap-2.5',
                  item: 'w-full bg-default',
                }"
              />
            </UCard>

            <UCard
              variant="subtle"
              :ui="{ body: 'space-y-6' }"
            >
              <URadioGroup
                v-model="appModeModel"
                :items="appModeItems"
                legend="Interface Mode"
                variant="card"
                :ui="{
                  legend: 'mb-3 text-sm font-medium text-highlighted',
                  fieldset: 'space-y-2',
                  item: 'bg-default',
                }"
              >
                <template #label="{ item }">
                  <span class="flex items-center gap-2">
                    <span>{{ item.label }}</span>
                    <UBadge
                      v-if="item.value === 'companion'"
                      color="neutral"
                      variant="subtle"
                      size="xs"
                    >
                      Default
                    </UBadge>
                  </span>
                </template>
              </URadioGroup>

              <USeparator />

              <URadioGroup
                v-model="stageLayoutModel"
                :items="stageLayoutItems"
                legend="Floating Status Stage"
                variant="card"
                :ui="{
                  legend: 'mb-3 text-sm font-medium text-highlighted',
                  fieldset: 'space-y-2',
                  item: 'bg-default',
                }"
              >
                <template #label="{ item }">
                  <span class="flex items-center gap-2">
                    <span>{{ item.label }}</span>
                    <UBadge
                      v-if="item.value === 'center'"
                      color="neutral"
                      variant="subtle"
                      size="xs"
                    >
                      Default
                    </UBadge>
                  </span>
                </template>
              </URadioGroup>
            </UCard>

            <UCard
              v-if="$pwa?.showInstallPrompt && !$pwa?.isPWAInstalled"
              variant="subtle"
            >
              <div class="flex flex-wrap items-center justify-between gap-3">
                <div class="space-y-0.5">
                  <h3 class="text-sm font-semibold text-highlighted">
                    Install App
                  </h3>
                  <p class="text-xs text-muted">
                    Add Purrcy to your device for quick access and native windowing.
                  </p>
                </div>
                <UButton
                  size="sm"
                  color="primary"
                  variant="soft"
                  icon="i-lucide-download"
                  data-testid="settings-pwa-install-button"
                  @click="$pwa?.install()"
                >
                  Install Purrcy
                </UButton>
              </div>
            </UCard>
          </section>
        </template>

        <!-- Models & Providers (Host Settings) -->
        <template #models>
          <section class="space-y-6">
            <header class="space-y-1">
              <h2 class="text-base font-semibold text-highlighted">
                Models &amp; Providers
              </h2>
              <p class="text-sm text-muted">
                Manage LLM provider API keys, active model, role overrides, and fallback chain.
              </p>
            </header>

            <UEmpty
              v-if="!pairedDevice"
              icon="i-lucide-cpu"
              title="No Host Node paired"
              description="Pair this device with a Host Node to configure LLM providers and models."
              :actions="[{ label: 'Pair this device', to: '/pair', size: 'sm' }]"
            />

            <ModelsProvidersSettings
              v-else
              :providers="providers"
              :provider-types="providerTypes"
              :model-settings="modelSettings"
              :models-cache="modelsCache"
              :loading-models="loadingModels"
              :on-create-provider="createProvider"
              :on-save-key="saveKey"
              :on-delete-key="deleteKey"
              :on-verify-draft="verifyDraft"
              :on-verify="verify"
              :on-load-models="loadModels"
              :on-save-model-settings="saveModelSettings"
            />
          </section>
        </template>

        <!-- Memory (Host Settings) -->
        <template #memory>
          <section class="space-y-6">
            <header class="space-y-1">
              <h2 class="text-base font-semibold text-highlighted">
                Memory
              </h2>
              <p class="text-sm text-muted">
                Search, edit, or forget long-term Memory Entries and manage the Rolling Summary.
              </p>
            </header>

            <UEmpty
              v-if="!pairedDevice"
              icon="i-lucide-brain"
              title="No Host Node paired"
              description="Pair this device with a Host Node to view and manage Memory."
              :actions="[{ label: 'Pair this device', to: '/pair', size: 'sm' }]"
            />

            <MemorySettings
              v-else
              :summary="rollingSummary"
              :loading="loadingSummary"
              :resetting="resettingSummary"
              :error-message="summaryErrorMessage"
              :on-refresh="loadRollingSummary"
              :on-reset="handleResetRollingSummary"
              :memories="memories"
              :total-memories="memoriesTotal"
              :loading-memories="loadingMemories"
              :loading-more-memories="loadingMoreMemories"
              :memories-error="memoriesErrorMessage"
              :search-query="memorySearchQuery"
              :selected-category="memoryCategory"
              :include-invalidated="showInvalidatedMemories"
              :on-search-memories="loadMemories"
              :on-load-more-memories="loadMoreMemories"
              :on-update-memory="handleUpdateMemory"
              :on-forget-memory="handleForgetMemory"
            />
          </section>
        </template>

        <!-- Devices & Host (Host Settings) -->
        <template #devices>
          <section class="space-y-6">
            <header class="space-y-1">
              <h2 class="text-base font-semibold text-highlighted">
                Devices &amp; Host
              </h2>
              <p class="text-sm text-muted">
                Time zone, notifications, Paired Devices, and Host Node connection &amp; diagnostics.
              </p>
            </header>

            <UEmpty
              v-if="!pairedDevice"
              icon="i-lucide-monitor-smartphone"
              title="No Host Node paired"
              description="This browser is not paired with a Host Node yet."
              :actions="[{ label: 'Pair this device', to: '/pair', size: 'sm' }]"
            />

            <div
              v-else
              class="space-y-5"
            >
              <TimezoneSettingsCard
                :active-host-url="activeHostUrl"
                :authorized-fetch="authorizedFetch"
              />
              <AndroidCompanionCard v-if="androidNative" />
              <PushNotificationsCard
                v-else
                :active-host-url="activeHostUrl"
                :authorized-fetch="authorizedFetch"
              />
              <DevicesHostSettings
                :active-host-url="activeHostUrl"
                :current-device-id="pairedDevice.deviceId"
                :diagnostics="diagnostics"
                :loading-diagnostics="loadingDiagnostics"
                :diagnostics-error="diagnosticsError"
                :devices="devices"
                :loading-devices="loading"
                :revoking-id="revokingId"
                :pruning-revoked="pruningRevoked"
                :devices-error="errorMessage"
                :on-refresh="refreshDevicesAndDiagnostics"
                :on-revoke-device="handleRevoke"
                :on-prune-revoked="handlePruneRevoked"
                :on-update-host-url="handleUpdateHostUrl"
                :on-disconnect-host="handleDisconnectHost"
              />
            </div>
          </section>
        </template>

        <!-- Autonomy (Host Settings: Autonomy Level, Standing Approvals) -->
        <template #autonomy>
          <section class="space-y-6">
            <header class="space-y-1">
              <h2 class="text-base font-semibold text-highlighted">
                Autonomy
              </h2>
              <p class="text-sm text-muted">
                How often Purrcy asks before acting. Syncs across all paired devices.
              </p>
            </header>

            <UEmpty
              v-if="!pairedDevice"
              icon="i-lucide-shield-check"
              title="No Host Node paired"
              description="Pair this device with a Host Node to manage Autonomy."
              :actions="[{ label: 'Pair this device', to: '/pair', size: 'sm' }]"
            />

            <div
              v-else
              class="space-y-5"
            >
              <AutonomySettings
                :active-host-url="activeHostUrl"
                :authorized-fetch="authorizedFetch"
              />
              <RoutinesSettings
                v-if="open && tab === 'autonomy'"
                :key="activeHostUrl"
                :active-host-url="activeHostUrl"
                :authorized-fetch="authorizedFetch"
              />
            </div>
          </section>
        </template>

        <!-- Voice (Device Setting, per-device localStorage) -->
        <template #speech>
          <section class="space-y-6">
            <header class="space-y-1">
              <h2 class="text-base font-semibold text-highlighted">
                Voice &amp; Sounds
              </h2>
              <p class="text-sm text-muted">
                Saved on this device only. Uses your browser's built-in voices—nothing is sent to a server.
              </p>
            </header>

            <SpeechSettings />
          </section>
        </template>

        <!-- Extensions (Host Settings: Skills & MCP Servers) -->
        <template #extensions>
          <section class="space-y-6">
            <header class="space-y-1">
              <h2 class="text-base font-semibold text-highlighted">
                Extensions
              </h2>
              <p class="text-sm text-muted">
                Manage installed Skills and MCP Servers. Ask Purrcy in chat to find and install new ones.
              </p>
            </header>

            <UEmpty
              v-if="!pairedDevice"
              icon="i-lucide-puzzle"
              title="No Host Node paired"
              description="Pair this device with a Host Node to manage Extensions."
              :actions="[{ label: 'Pair this device', to: '/pair', size: 'sm' }]"
            />

            <ExtensionsSettings
              v-else
              :skills="skills"
              :mcp-servers="mcpServers"
              :loading="loadingExtensions"
              :error-message="extensionsError"
              :busy-name="extensionBusyName"
              :on-refresh="loadExtensions"
              :on-set-skill-disabled="handleSetSkillDisabled"
              :on-remove-skill="handleRemoveSkill"
              :on-set-mcp-enabled="handleSetMcpEnabled"
              :on-set-mcp-auto-approve="handleSetMcpAutoApprove"
              :on-set-mcp-secret="handleSetMcpSecret"
              :on-refresh-mcp-tools="handleRefreshMcpTools"
              :on-remove-mcp-server="handleRemoveMcpServer"
            />
          </section>
        </template>
      </UTabs>
    </template>
  </USlideover>
</template>
