<script setup lang="ts">
import type {
  DiagnosticsResponse,
  MemoryEntryItem,
  MemoryUpdateRequest,
  PairedDeviceInfo,
  RollingSummaryResponse,
} from '~/types/generated/types.gen'
import type { MemoryFilterState } from './MemorySettings.vue'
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

const open = defineModel<boolean>('open', { default: false })

const { client, activeHostUrl, pairedDevice, disconnectHost } = useAuth()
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
const loadingMemories = ref(false)
const memoriesErrorMessage = ref<string | null>(null)
const memorySearchQuery = ref('')
const memoryCategory = ref<MemoryCategory | 'all'>('all')
const showInvalidatedMemories = ref(false)

async function loadMemories(filters?: MemoryFilterState) {
  if (!pairedDevice.value) {
    memories.value = []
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
  } catch (err) {
    memoriesErrorMessage.value =
      err instanceof Error ? err.message : 'Unable to load Memory Entries'
  } finally {
    loadingMemories.value = false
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
    description="Customize this device's Floating Status Stage and manage Paired Devices."
    :ui="{ content: 'w-full max-w-none sm:max-w-md' }"
  >
    <template #body>
      <div class="space-y-8">
        <!-- Appearance & Stage (per-device localStorage) -->
        <section class="space-y-4">
          <div>
            <h2 class="text-base font-semibold">
              Appearance &amp; Stage
            </h2>
            <p class="text-xs text-muted">
              Saved on this device only. Switches theme and Floating Status Stage immediately.
            </p>
          </div>

          <div class="space-y-2">
            <h3 class="text-xs font-semibold uppercase tracking-wide text-muted">
              Theme
            </h3>
            <div
              class="grid grid-cols-3 gap-2"
              role="radiogroup"
              aria-label="Color theme"
            >
              <button
                v-for="option in themeOptions"
                :key="option.id"
                type="button"
                role="radio"
                :data-testid="`theme-option-${option.id}`"
                :aria-checked="themePreference === option.id"
                class="flex flex-col items-start gap-1 rounded-xl border p-2.5 text-left transition-colors"
                :class="
                  themePreference === option.id
                    ? 'border-primary/70 bg-primary/10 text-highlighted'
                    : 'border-default bg-muted text-default hover:border-accented'
                "
                @click="setTheme(option.id)"
              >
                <div class="flex w-full items-center justify-between gap-1.5">
                  <span class="text-xs font-semibold">
                    {{ option.label }}
                  </span>
                  <span
                    class="h-3.5 w-3.5 shrink-0 rounded-full border-2"
                    :class="
                      themePreference === option.id
                        ? 'border-primary bg-primary'
                        : 'border-accented'
                    "
                  />
                </div>
                <span class="text-[11px] text-muted">
                  {{ option.id === 'system' ? `Currently ${systemTheme}` : option.id === 'light' ? 'Bright' : 'Low glare' }}
                </span>
              </button>
            </div>
          </div>

          <div
            v-if="$pwa?.showInstallPrompt && !$pwa?.isPWAInstalled"
            class="space-y-2"
          >
            <h3 class="text-xs font-semibold uppercase tracking-wide text-muted">
              Install App
            </h3>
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

          <div class="space-y-2">
            <h3 class="text-xs font-semibold uppercase tracking-wide text-muted">
              Interface Mode
            </h3>
            <div
              class="space-y-2"
              role="radiogroup"
              aria-label="Interface mode"
            >
              <button
                v-for="option in appModeOptions"
                :key="option.id"
                type="button"
                role="radio"
                :aria-checked="appMode === option.id"
                class="flex w-full items-start justify-between gap-3 rounded-xl border p-3 text-left transition-colors"
                :class="
                  appMode === option.id
                    ? 'border-primary/70 bg-primary/10 text-highlighted'
                    : 'border-default bg-muted text-default hover:border-accented'
                "
                @click="setAppMode(option.id)"
              >
                <div class="space-y-0.5">
                  <div class="flex items-center gap-2">
                    <span class="text-sm font-semibold">{{ option.label }}</span>
                    <UBadge
                      v-if="option.id === 'companion'"
                      color="neutral"
                      variant="subtle"
                      size="xs"
                    >
                      Default
                    </UBadge>
                  </div>
                  <p class="text-xs text-muted">
                    {{ option.description }}
                  </p>
                </div>
                <span
                  class="mt-1 h-4 w-4 shrink-0 rounded-full border-2"
                  :class="
                    appMode === option.id
                      ? 'border-primary bg-primary'
                      : 'border-accented'
                  "
                />
              </button>
            </div>
          </div>

          <div class="space-y-2">
            <h3 class="text-xs font-semibold uppercase tracking-wide text-muted">
              Floating Status Stage
            </h3>
            <div
              class="space-y-2"
              role="radiogroup"
              aria-label="Floating Status Stage layout"
            >
              <button
                v-for="option in stageLayoutOptions"
                :key="option.id"
                type="button"
                role="radio"
                :aria-checked="stageLayout === option.id"
                class="flex w-full items-start justify-between gap-3 rounded-xl border p-3 text-left transition-colors"
                :class="
                  stageLayout === option.id
                    ? 'border-primary/70 bg-primary/10 text-highlighted'
                    : 'border-default bg-muted text-default hover:border-accented'
                "
                @click="setStageLayout(option.id)"
              >
                <div class="space-y-0.5">
                  <div class="flex items-center gap-2">
                    <span class="text-sm font-semibold">
                      {{ option.label }}
                    </span>
                    <UBadge
                      v-if="option.id === 'center'"
                      color="neutral"
                      variant="subtle"
                      size="xs"
                    >
                      Default
                    </UBadge>
                  </div>
                  <p class="text-xs text-muted">
                    {{ option.description }}
                  </p>
                </div>
                <span
                  class="mt-1 h-4 w-4 shrink-0 rounded-full border-2"
                  :class="
                    stageLayout === option.id
                      ? 'border-primary bg-primary'
                      : 'border-accented'
                  "
                />
              </button>
            </div>
          </div>
        </section>

        <!-- Models & Providers (Host Node-synced) -->
        <section class="space-y-4 border-t border-default pt-6">
          <div>
            <h2 class="text-base font-semibold">
              Models &amp; Providers
            </h2>
            <p class="text-xs text-muted">
              Manage LLM provider API keys, active model, role overrides, and fallback chain.
            </p>
          </div>

          <div
            v-if="!pairedDevice"
            class="rounded-lg border border-default p-4 text-sm text-muted"
          >
            Pair this device with a Host Node to configure LLM providers and models.
          </div>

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

        <!-- Memory (Host Node-synced) -->
        <section class="space-y-4 border-t border-default pt-6">
          <div>
            <h2 class="text-base font-semibold">
              Memory
            </h2>
            <p class="text-xs text-muted">
              Search, edit, or forget long-term Memory Entries and manage the Rolling Summary.
            </p>
          </div>

          <div
            v-if="!pairedDevice"
            class="rounded-lg border border-default p-4 text-sm text-muted"
          >
            Pair this device with a Host Node to view and manage Memory.
          </div>

          <MemorySettings
            v-else
            :summary="rollingSummary"
            :loading="loadingSummary"
            :resetting="resettingSummary"
            :error-message="summaryErrorMessage"
            :on-refresh="loadRollingSummary"
            :on-reset="handleResetRollingSummary"
            :memories="memories"
            :loading-memories="loadingMemories"
            :memories-error="memoriesErrorMessage"
            :search-query="memorySearchQuery"
            :selected-category="memoryCategory"
            :include-invalidated="showInvalidatedMemories"
            :on-search-memories="loadMemories"
            :on-update-memory="handleUpdateMemory"
            :on-forget-memory="handleForgetMemory"
          />
        </section>

        <!-- Devices & Host (Host Node-synced) -->
        <section class="space-y-4 border-t border-default pt-6">
          <div>
            <h2 class="text-base font-semibold">
              Devices &amp; Host
            </h2>
            <p class="text-xs text-muted">
              Live Host Node diagnostics, Quick Tunnel URL updates, and Paired Devices.
            </p>
          </div>

          <div
            v-if="!pairedDevice"
            class="space-y-3 rounded-lg border border-default p-4 text-sm text-muted"
          >
            <p>This browser is not paired with a Host Node yet.</p>
            <UButton
              to="/pair"
              size="sm"
            >
              Pair this device
            </UButton>
          </div>

          <DevicesHostSettings
            v-else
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
        </section>
      </div>
    </template>
  </USlideover>
</template>
