<script setup lang="ts">
import { provide } from 'vue'
import type { ThemePreference } from '~/utils/themeMode'
import type { AppMode } from '~/utils/appMode'
import type { StageLayout } from '~/utils/stageLayout'
import { createHostHttpClient } from '~/utils/hostHttpClient'
import { HOST_HTTP_CLIENT_KEY } from '~/composables/useHostApi'
import { useExtensionsSettings } from '~/composables/useExtensionsSettings'
import { useMemorySettings } from '~/composables/useMemorySettings'
import { useDevicesSettings } from '~/composables/useDevicesSettings'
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

const isPaired = computed(() => Boolean(pairedDevice.value))
const authorizedFetch = (hostUrl: string, path: string, init?: RequestInit) =>
  client.authorizedFetch(hostUrl, path, init)
const hostApi = createHostHttpClient(() => activeHostUrl.value, authorizedFetch)
provide(HOST_HTTP_CLIENT_KEY, hostApi)

const extensions = useExtensionsSettings({
  activeHostUrl,
  isPaired,
  authorizedFetch,
})

const memory = useMemorySettings({
  isPaired,
  hostApi,
})

const devicesSettings = useDevicesSettings({
  activeHostUrl,
  isPaired,
  client,
  hostApi,
  onHostUrlCommitted: () => {},
})

function handleDisconnectHost() {
  open.value = false
  disconnectHost()
}

async function loadActiveTab(activeTab: SettingsTab) {
  if (!pairedDevice.value) {
    return
  }
  if (activeTab === 'devices') {
    void devicesSettings.refreshAll()
  }
  else if (activeTab === 'memory') {
    void memory.loadAll()
  }
  else if (activeTab === 'extensions') {
    void extensions.load()
  }
  else if (activeTab === 'models') {
    await refreshProvidersAndModels()
    void loadAllConfiguredModels(false)
  }
}

watch(
  [open, tab],
  ([isOpen, activeTab]) => {
    if (isOpen) {
      void loadActiveTab(activeTab)
    }
  },
  { immediate: true },
)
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
              :summary="memory.rollingSummary.value"
              :loading="memory.loadingSummary.value"
              :resetting="memory.resettingSummary.value"
              :error-message="memory.summaryErrorMessage.value"
              :on-refresh="memory.loadRollingSummary"
              :on-reset="memory.resetSummary"
              :memories="memory.memories.value"
              :total-memories="memory.memoriesTotal.value"
              :loading-memories="memory.loadingMemories.value"
              :loading-more-memories="memory.loadingMoreMemories.value"
              :memories-error="memory.memoriesErrorMessage.value"
              :on-search-memories="memory.loadMemories"
              :on-load-more-memories="memory.loadMoreMemories"
              :on-update-memory="memory.updateMemoryEntry"
              :on-forget-memory="memory.forgetMemoryEntry"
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
              description="This device is not paired with a Host Node yet."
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
                :diagnostics="devicesSettings.diagnostics.value"
                :loading-diagnostics="devicesSettings.loadingDiagnostics.value"
                :diagnostics-error="devicesSettings.diagnosticsError.value"
                :devices="devicesSettings.devices.value"
                :loading-devices="devicesSettings.loading.value"
                :revoking-id="devicesSettings.revokingId.value"
                :pruning-revoked="devicesSettings.pruningRevoked.value"
                :devices-error="devicesSettings.errorMessage.value"
                :on-refresh="devicesSettings.refreshAll"
                :on-revoke-device="devicesSettings.revokeDevice"
                :on-prune-revoked="devicesSettings.pruneRevoked"
                :on-update-host-url="devicesSettings.updateHostUrl"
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
              :skills="extensions.skills.value"
              :mcp-servers="extensions.mcpServers.value"
              :loading="extensions.loading.value"
              :error-message="extensions.error.value"
              :busy-name="extensions.busyName.value"
              :on-refresh="extensions.load"
              :on-set-skill-disabled="extensions.handleSetSkillDisabled"
              :on-remove-skill="extensions.handleRemoveSkill"
              :on-set-mcp-enabled="extensions.handleSetMcpEnabled"
              :on-set-mcp-auto-approve="extensions.handleSetMcpAutoApprove"
              :on-set-mcp-secret="extensions.handleSetMcpSecret"
              :on-refresh-mcp-tools="extensions.handleRefreshMcpTools"
              :on-remove-mcp-server="extensions.handleRemoveMcpServer"
            />
          </section>
        </template>
      </UTabs>
    </template>
  </USlideover>
</template>
