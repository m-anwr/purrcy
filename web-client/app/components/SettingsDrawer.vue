<script setup lang="ts">
import type {
  MemoryEntryItem,
  MemoryUpdateRequest,
  PairedDeviceInfo,
  RollingSummaryResponse,
} from '~/types/generated/types.gen'
import type { MemoryFilterState } from './MemorySettings.vue'
import {
  deleteMemory,
  fetchMemories,
  fetchRollingSummary,
  resetRollingSummary,
  updateMemory,
  type MemoryCategory,
} from '~/utils/memoryClient'

const open = defineModel<boolean>('open', { default: false })

const { client, activeHostUrl, pairedDevice } = useAuth()
const { layout: stageLayout, options: stageLayoutOptions, setStageLayout } = useStageLayout()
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
const errorMessage = ref<string | null>(null)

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

watch(open, async (isOpen) => {
  if (isOpen) {
    void loadDevices()
    if (pairedDevice.value) {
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
        <section class="space-y-3">
          <div>
            <h2 class="text-base font-semibold">
              Appearance &amp; Stage
            </h2>
            <p class="text-xs text-slate-400">
              Saved on this device only. Switches the Floating Status Stage immediately.
            </p>
          </div>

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
                  ? 'border-emerald-500/70 bg-emerald-950/30 text-slate-100'
                  : 'border-slate-800 bg-slate-900/60 text-slate-300 hover:border-slate-700'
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
                <p class="text-xs text-slate-400">
                  {{ option.description }}
                </p>
              </div>
              <span
                class="mt-1 h-4 w-4 shrink-0 rounded-full border-2"
                :class="
                  stageLayout === option.id
                    ? 'border-emerald-400 bg-emerald-400'
                    : 'border-slate-600'
                "
              />
            </button>
          </div>
        </section>

        <!-- Models & Providers (Host Node-synced) -->
        <section class="space-y-4 border-t border-slate-800 pt-6">
          <div>
            <h2 class="text-base font-semibold">
              Models &amp; Providers
            </h2>
            <p class="text-xs text-slate-400">
              Manage LLM provider API keys, active model, role overrides, and fallback chain.
            </p>
          </div>

          <div
            v-if="!pairedDevice"
            class="rounded-lg border border-slate-800 p-4 text-sm text-slate-400"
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
        <section class="space-y-4 border-t border-slate-800 pt-6">
          <div>
            <h2 class="text-base font-semibold">
              Memory
            </h2>
            <p class="text-xs text-slate-400">
              Search, edit, or forget long-term Memory Entries and manage the Rolling Summary.
            </p>
          </div>

          <div
            v-if="!pairedDevice"
            class="rounded-lg border border-slate-800 p-4 text-sm text-slate-400"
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
        <section class="space-y-4 border-t border-slate-800 pt-6">
          <div class="flex items-center justify-between">
            <div>
              <h2 class="text-base font-semibold">
                Devices &amp; Host
              </h2>
              <p class="text-xs text-slate-400">
                {{ activeHostUrl }}
              </p>
            </div>
            <UButton
              size="xs"
              color="neutral"
              variant="soft"
              :loading="loading"
              @click="loadDevices"
            >
              Refresh
            </UButton>
          </div>

          <UAlert
            v-if="errorMessage"
            color="error"
            variant="subtle"
            :description="errorMessage"
          />

          <div
            v-if="!pairedDevice"
            class="space-y-3 rounded-lg border border-slate-800 p-4 text-sm text-slate-400"
          >
            <p>This browser is not paired with a Host Node yet.</p>
            <UButton
              to="/pair"
              size="sm"
            >
              Pair this device
            </UButton>
          </div>

          <ul
            v-else
            class="space-y-2"
          >
            <li
              v-for="device in devices"
              :key="device.device_id"
              class="flex items-center justify-between gap-3 rounded-lg border border-slate-800 p-3"
            >
              <div class="min-w-0">
                <div class="flex items-center gap-2">
                  <span class="truncate text-sm font-medium">
                    {{ device.device_name }}
                  </span>
                  <UBadge
                    v-if="device.device_id === pairedDevice.deviceId"
                    color="primary"
                    variant="subtle"
                    size="xs"
                  >
                    This device
                  </UBadge>
                  <UBadge
                    v-if="device.revoked_at"
                    color="neutral"
                    variant="subtle"
                    size="xs"
                  >
                    Revoked
                  </UBadge>
                </div>
                <p class="truncate font-mono text-xs text-slate-400">
                  {{ device.device_id }}
                </p>
              </div>

              <UButton
                v-if="!device.revoked_at"
                size="xs"
                color="error"
                variant="soft"
                :loading="revokingId === device.device_id"
                @click="handleRevoke(device.device_id)"
              >
                Revoke
              </UButton>
            </li>
          </ul>
        </section>
      </div>
    </template>
  </USlideover>
</template>
