<script setup lang="ts">
import type { PairedDeviceInfo } from '~/types/generated/types.gen'
import { inferProviderFromModelId } from '~/utils/providersClient'

const open = defineModel<boolean>('open', { default: false })

const { client, activeHostUrl, pairedDevice } = useAuth()
const { layout: stageLayout, options: stageLayoutOptions, setStageLayout } = useStageLayout()
const {
  providers,
  modelSettings,
  modelsByProvider,
  modelSourceByProvider,
  modelWarningByProvider,
  loadingModels,
  refreshAll: refreshProvidersAndModels,
  loadModels,
  saveKey,
  deleteKey,
  verify,
  saveModelSettings,
} = useProviders()

const devices = ref<PairedDeviceInfo[]>([])
const loading = ref(false)
const revokingId = ref<string | null>(null)
const errorMessage = ref<string | null>(null)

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
      await refreshProvidersAndModels()
      const activeProvider =
        inferProviderFromModelId(modelSettings.value?.roles.chat)
        ?? providers.value.find((p) => p.configured)?.id
        ?? 'openai'
      void loadModels(activeProvider, false)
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
            :model-settings="modelSettings"
            :models-by-provider="modelsByProvider"
            :model-source-by-provider="modelSourceByProvider"
            :model-warning-by-provider="modelWarningByProvider"
            :loading-models="loadingModels"
            :on-save-key="saveKey"
            :on-delete-key="deleteKey"
            :on-verify="verify"
            :on-load-models="loadModels"
            :on-save-model-settings="saveModelSettings"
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
