<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import type {
  ModelOption,
  ModelSettingsResponse,
  ModelSettingsUpdateRequest,
  ProviderCreateRequest,
  ProviderInfo,
  ProviderKeyUpdateRequest,
  ProviderTypeInfo,
  ProviderVerifyRequest,
  ProviderVerifyResponse,
} from '../types/generated/types.gen'
import type { ProviderModelsEntry } from '../composables/useProviders'
import { inferProviderFromModelId } from '../utils/providersClient'
import ModelSearchSelect from './ModelSearchSelect.vue'
import ProviderConfigModal from './ProviderConfigModal.vue'

interface FallbackEntry {
  modelId: string
  providerId: string | null
}

const props = defineProps<{
  providers: ProviderInfo[]
  providerTypes: ProviderTypeInfo[]
  modelSettings: ModelSettingsResponse | null
  modelsCache: Record<string, ProviderModelsEntry>
  loadingModels: boolean
  onCreateProvider: (payload: ProviderCreateRequest) => Promise<ProviderInfo>
  onSaveKey: (providerId: string, payload: ProviderKeyUpdateRequest) => Promise<ProviderInfo>
  onDeleteKey: (providerId: string) => Promise<void>
  onVerifyDraft: (payload: ProviderVerifyRequest) => Promise<ProviderVerifyResponse>
  onVerify: (
    providerId: string,
    payload?: ProviderVerifyRequest,
  ) => Promise<ProviderVerifyResponse>
  onLoadModels: (providerId: string, refresh?: boolean) => Promise<void>
  onSaveModelSettings: (payload: ModelSettingsUpdateRequest) => Promise<void>
}>()

const modalOpen = ref(false)
const editingProvider = ref<ProviderInfo | null>(null)
const providerBusy = reactive<Record<string, boolean>>({})
const providerFeedback = reactive<Record<string, { ok: boolean; message: string } | null>>({})

const selectedProviderId = ref<string>('')
const chatModelId = ref<string>('')
const advancedOpen = ref(false)

const utilityModelId = ref('')
const utilityProviderId = ref<string | null>(null)
const summarizationModelId = ref('')
const summarizationProviderId = ref<string | null>(null)
const memoryExtractionModelId = ref('')
const memoryExtractionProviderId = ref<string | null>(null)
const browserModelId = ref('')
const browserProviderId = ref<string | null>(null)
const visionModelId = ref('')
const visionProviderId = ref<string | null>(null)

const fallbackEntries = ref<FallbackEntry[]>([])
const savingModel = ref(false)
const modelFeedback = ref<{ ok: boolean; message: string } | null>(null)

const providerTypeLabelMap = computed(() => {
  const map: Record<string, string> = {}
  for (const pt of props.providerTypes) {
    map[pt.id] = pt.name
  }
  return map
})

const providerNameMap = computed(() => {
  const map: Record<string, string> = {}
  for (const p of props.providers) {
    map[p.id] = p.name
  }
  return map
})

const activeProviderEntry = computed<ProviderModelsEntry | undefined>(() =>
  selectedProviderId.value ? props.modelsCache[selectedProviderId.value] : undefined,
)

const activeProviderModels = computed<ModelOption[]>(() => activeProviderEntry.value?.models ?? [])

const allConfiguredModels = computed<ModelOption[]>(() => {
  const combined: ModelOption[] = []
  for (const p of props.providers) {
    const entry = props.modelsCache[p.id]
    if (!entry) {
      continue
    }
    for (const m of entry.models) {
      combined.push({
        ...m,
        provider_id: m.provider_id ?? p.id,
        provider_name: m.provider_name ?? p.name,
      })
    }
  }
  return combined
})

function resolveProviderForRole(
  role: string,
  modelId: string,
  settings: ModelSettingsResponse | null,
): string {
  const explicit = settings?.role_providers?.[role]
  if (explicit && props.providers.some((p) => p.id === explicit)) {
    return explicit
  }
  const inferredType = inferProviderFromModelId(modelId)
  if (inferredType) {
    const matching = props.providers.find((p) => p.provider_type === inferredType)
    if (matching) {
      return matching.id
    }
  }
  return props.providers[0]?.id ?? ''
}

function syncFromSettings(settings: ModelSettingsResponse | null): void {
  if (!settings) {
    if (!selectedProviderId.value && props.providers[0]) {
      selectedProviderId.value = props.providers[0].id
    }
    return
  }
  const chat = settings.roles.chat ?? ''
  chatModelId.value = chat
  selectedProviderId.value = resolveProviderForRole('chat', chat, settings)

  utilityModelId.value = settings.roles.utility ?? ''
  utilityProviderId.value = settings.role_providers?.utility ?? null

  summarizationModelId.value = settings.roles.summarization ?? ''
  summarizationProviderId.value = settings.role_providers?.summarization ?? null

  memoryExtractionModelId.value = settings.roles.memory_extraction ?? ''
  memoryExtractionProviderId.value = settings.role_providers?.memory_extraction ?? null

  browserModelId.value = settings.roles.browser ?? ''
  browserProviderId.value = settings.role_providers?.browser ?? null

  visionModelId.value = settings.roles.vision ?? ''
  visionProviderId.value = settings.role_providers?.vision ?? null

  fallbackEntries.value = settings.fallback_models.map((modelId, idx) => ({
    modelId,
    providerId: settings.fallback_providers?.[idx] ?? null,
  }))
}

watch(
  () => [props.modelSettings, props.providers] as const,
  ([nextSettings]) => {
    syncFromSettings(nextSettings)
  },
  { immediate: true },
)

function openAddProviderModal(): void {
  editingProvider.value = null
  modalOpen.value = true
}

function openEditProviderModal(provider: ProviderInfo): void {
  editingProvider.value = provider
  modalOpen.value = true
}

async function handleCreateProvider(payload: ProviderCreateRequest): Promise<void> {
  const created = await props.onCreateProvider(payload)
  if (!selectedProviderId.value) {
    selectedProviderId.value = created.id
  }
}

async function handleUpdateProvider(
  providerId: string,
  payload: ProviderKeyUpdateRequest,
): Promise<void> {
  await props.onSaveKey(providerId, payload)
}

async function handleVerifyCard(provider: ProviderInfo): Promise<void> {
  providerBusy[provider.id] = true
  providerFeedback[provider.id] = null
  try {
    const result = await props.onVerify(provider.id, {})
    providerFeedback[provider.id] = { ok: result.ok, message: result.message }
  } catch (err) {
    providerFeedback[provider.id] = {
      ok: false,
      message: err instanceof Error ? err.message : 'Verification failed.',
    }
  } finally {
    providerBusy[provider.id] = false
  }
}

async function handleDeleteCard(provider: ProviderInfo): Promise<void> {
  providerBusy[provider.id] = true
  providerFeedback[provider.id] = null
  try {
    await props.onDeleteKey(provider.id)
    if (selectedProviderId.value === provider.id) {
      const next = props.providers.find((p) => p.id !== provider.id)
      selectedProviderId.value = next?.id ?? ''
      chatModelId.value = ''
    }
  } catch (err) {
    providerFeedback[provider.id] = {
      ok: false,
      message: err instanceof Error ? err.message : 'Unable to remove provider.',
    }
  } finally {
    providerBusy[provider.id] = false
  }
}

async function handleProviderSelectChange(event: Event): Promise<void> {
  const nextId = (event.target as HTMLSelectElement).value
  const prevProvider = props.providers.find((p) => p.id === selectedProviderId.value)
  const nextProvider = props.providers.find((p) => p.id === nextId)
  selectedProviderId.value = nextId
  if (prevProvider && nextProvider && prevProvider.provider_type !== nextProvider.provider_type) {
    chatModelId.value = ''
  }
  if (nextId) {
    await props.onLoadModels(nextId, false)
  }
}

function handleAddFallback(selection: { modelId: string; providerId: string | null }): void {
  const trimmed = selection.modelId.trim()
  if (!trimmed) {
    return
  }
  const exists = fallbackEntries.value.some(
    (entry) => entry.modelId === trimmed && entry.providerId === selection.providerId,
  )
  if (exists) {
    return
  }
  fallbackEntries.value = [
    ...fallbackEntries.value,
    { modelId: trimmed, providerId: selection.providerId },
  ]
}

function removeFallbackModel(index: number): void {
  fallbackEntries.value = fallbackEntries.value.filter((_, idx) => idx !== index)
}

function moveFallback(index: number, delta: -1 | 1): void {
  const nextIndex = index + delta
  if (nextIndex < 0 || nextIndex >= fallbackEntries.value.length) {
    return
  }
  const copy = [...fallbackEntries.value]
  const [moved] = copy.splice(index, 1)
  if (moved !== undefined) {
    copy.splice(nextIndex, 0, moved)
    fallbackEntries.value = copy
  }
}

async function handleSaveModelSettings(): Promise<void> {
  const chat = chatModelId.value.trim()
  if (!chat) {
    modelFeedback.value = {
      ok: false,
      message: 'Select a chat model first.',
    }
    return
  }
  savingModel.value = true
  modelFeedback.value = null
  try {
    const roleProviders: Record<string, string> = {}
    if (selectedProviderId.value) {
      roleProviders.chat = selectedProviderId.value
    }
    if (utilityModelId.value.trim() && utilityProviderId.value) {
      roleProviders.utility = utilityProviderId.value
    }
    if (summarizationModelId.value.trim() && summarizationProviderId.value) {
      roleProviders.summarization = summarizationProviderId.value
    }
    if (memoryExtractionModelId.value.trim() && memoryExtractionProviderId.value) {
      roleProviders.memory_extraction = memoryExtractionProviderId.value
    }
    if (browserModelId.value.trim() && browserProviderId.value) {
      roleProviders.browser = browserProviderId.value
    }
    if (visionModelId.value.trim() && visionProviderId.value) {
      roleProviders.vision = visionProviderId.value
    }

    await props.onSaveModelSettings({
      roles: {
        chat,
        utility: utilityModelId.value.trim() || null,
        summarization: summarizationModelId.value.trim() || null,
        memory_extraction: memoryExtractionModelId.value.trim() || null,
        browser: browserModelId.value.trim() || null,
        vision: visionModelId.value.trim() || null,
      },
      role_providers: roleProviders,
      fallback_models: fallbackEntries.value.map((e) => e.modelId),
      fallback_providers: fallbackEntries.value.map((e) => e.providerId),
    })
    modelFeedback.value = {
      ok: true,
      message: 'Model routing saved. Changes take effect on the next Turn.',
    }
  } catch (err) {
    modelFeedback.value = {
      ok: false,
      message: err instanceof Error ? err.message : 'Unable to save model routing.',
    }
  } finally {
    savingModel.value = false
  }
}
</script>

<template>
  <div class="space-y-6">
    <!-- Configured Provider Instances -->
    <div class="space-y-3">
      <div class="flex items-center justify-between gap-2">
        <div>
          <h3 class="text-sm font-semibold text-highlighted">
            Providers
          </h3>
          <p class="text-xs text-muted">
            Add one or more named provider instances (e.g. OpenRouter 1, Google Dev).
          </p>
        </div>
        <button
          type="button"
          data-testid="open-configure-provider-btn"
          class="shrink-0 rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-inverted hover:opacity-90"
          @click="openAddProviderModal"
        >
          + Configure provider
        </button>
      </div>

      <div
        v-if="providers.length === 0"
        data-testid="empty-providers-state"
        class="rounded-xl border border-dashed border-accented bg-muted p-4 text-center text-xs text-muted"
      >
        No providers configured yet. Click <strong class="text-default">+ Configure provider</strong> to add an API key or local Ollama endpoint.
      </div>

      <ul
        v-else
        class="space-y-2"
      >
        <li
          v-for="provider in providers"
          :key="provider.id"
          :data-testid="`provider-card-${provider.id}`"
          class="space-y-2 rounded-xl border border-default bg-muted p-3"
        >
          <div class="flex items-start justify-between gap-2">
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-1.5">
                <span class="truncate text-sm font-semibold text-highlighted">
                  {{ provider.name }}
                </span>
                <span class="rounded-full bg-elevated px-2 py-0.5 text-[10px] font-medium text-default">
                  {{ providerTypeLabelMap[provider.provider_type] ?? provider.provider_type }}
                </span>
              </div>
              <p class="mt-0.5 font-mono text-[11px] text-muted">
                <template v-if="provider.masked_suffix">
                  Key {{ provider.masked_suffix }}
                </template>
                <template v-else-if="provider.base_url">
                  {{ provider.base_url }}
                </template>
              </p>
            </div>

            <div class="flex shrink-0 items-center gap-1.5">
              <button
                type="button"
                :data-testid="`provider-verify-${provider.id}`"
                :disabled="providerBusy[provider.id]"
                class="rounded-md border border-accented bg-default px-2 py-1 text-[11px] font-medium text-default hover:bg-elevated disabled:opacity-50"
                @click="handleVerifyCard(provider)"
              >
                Verify
              </button>
              <button
                type="button"
                :data-testid="`provider-edit-${provider.id}`"
                :disabled="providerBusy[provider.id]"
                class="rounded-md border border-accented bg-default px-2 py-1 text-[11px] font-medium text-default hover:bg-elevated disabled:opacity-50"
                @click="openEditProviderModal(provider)"
              >
                Edit
              </button>
              <button
                type="button"
                :data-testid="`provider-delete-${provider.id}`"
                :disabled="providerBusy[provider.id]"
                class="rounded-md border border-error/40 bg-error/10 px-2 py-1 text-[11px] font-medium text-error hover:bg-error/20 disabled:opacity-50"
                @click="handleDeleteCard(provider)"
              >
                Remove
              </button>
            </div>
          </div>

          <p
            v-if="providerFeedback[provider.id]"
            class="text-xs"
            :class="providerFeedback[provider.id]?.ok ? 'text-primary' : 'text-error'"
          >
            {{ providerFeedback[provider.id]?.message }}
          </p>
        </li>
      </ul>
    </div>

    <!-- Active Chat Model Selector -->
    <div class="space-y-3 border-t border-default pt-5">
      <div>
        <h3 class="text-sm font-semibold text-highlighted">
          Active Chat Model
        </h3>
        <p class="text-xs text-muted">
          Applies on the next Turn and syncs across all Paired Devices.
        </p>
      </div>

      <div class="space-y-2.5">
        <div class="space-y-1">
          <label class="block text-xs font-medium text-default">
            Provider instance
          </label>
          <div class="flex items-center gap-2">
            <select
              :value="selectedProviderId"
              :disabled="providers.length === 0"
              data-testid="active-provider-select"
              class="min-w-0 flex-1 rounded-lg border border-accented bg-default px-2.5 py-1.5 text-xs text-highlighted focus:border-primary focus:outline-none disabled:opacity-50"
              @change="handleProviderSelectChange"
            >
              <option
                v-if="providers.length === 0"
                value=""
              >
                Configure a provider first…
              </option>
              <option
                v-for="p in providers"
                :key="p.id"
                :value="p.id"
              >
                {{ p.name }} ({{ providerTypeLabelMap[p.provider_type] ?? p.provider_type }})
              </option>
            </select>
            <button
              type="button"
              data-testid="refresh-models-btn"
              :disabled="loadingModels || !selectedProviderId"
              class="rounded-lg border border-accented bg-default px-2.5 py-1.5 text-xs font-medium text-default hover:bg-elevated disabled:opacity-50"
              @click="selectedProviderId && onLoadModels(selectedProviderId, true)"
            >
              {{ loadingModels ? 'Loading…' : 'Discover' }}
            </button>
          </div>
        </div>

        <div class="space-y-1">
          <div class="flex items-center justify-between">
            <label class="block text-xs font-medium text-default">
              Chat model
            </label>
            <span
              v-if="activeProviderEntry?.source"
              data-testid="active-model-source"
              class="rounded bg-elevated px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-muted"
            >
              {{ activeProviderEntry.source }}
            </span>
          </div>

          <ModelSearchSelect
            v-model="chatModelId"
            :provider-id="selectedProviderId || null"
            :options="activeProviderModels"
            :loading="loadingModels"
            :disabled="providers.length === 0"
            placeholder="Search and select a chat model…"
            test-id="chat-model-select"
          />

          <p
            v-if="activeProviderEntry?.warning"
            class="text-[11px] text-warning"
          >
            {{ activeProviderEntry.warning }}
          </p>
        </div>
      </div>

      <!-- Collapsible Advanced: Role Overrides & Fallbacks -->
      <div class="rounded-xl border border-default bg-muted">
        <button
          type="button"
          data-testid="toggle-advanced-routing"
          :aria-expanded="advancedOpen"
          class="flex w-full items-center justify-between px-3 py-2.5 text-left text-xs font-semibold text-default hover:text-highlighted"
          @click="advancedOpen = !advancedOpen"
        >
          <span>Advanced: Role Overrides &amp; Fallbacks</span>
          <span class="text-muted">{{ advancedOpen ? '▾' : '▸' }}</span>
        </button>

        <div
          v-if="advancedOpen"
          class="space-y-4 border-t border-default p-3"
        >
          <div class="space-y-2.5">
            <p class="text-[11px] text-muted">
              Leave any optional role unset to inherit the active chat model.
            </p>

            <div class="space-y-1">
              <label class="block text-[11px] font-medium text-default">
                Utility model override
              </label>
              <ModelSearchSelect
                v-model="utilityModelId"
                :provider-id="utilityProviderId"
                :options="allConfiguredModels"
                :loading="loadingModels"
                clearable
                :placeholder="`Inherit chat (${chatModelId || 'unset'})`"
                test-id="role-override-utility"
                @select="(sel) => { utilityProviderId = sel.providerId }"
              />
            </div>

            <div class="space-y-1">
              <label class="block text-[11px] font-medium text-default">
                Summarization model override
              </label>
              <ModelSearchSelect
                v-model="summarizationModelId"
                :provider-id="summarizationProviderId"
                :options="allConfiguredModels"
                :loading="loadingModels"
                clearable
                :placeholder="`Inherit chat (${chatModelId || 'unset'})`"
                test-id="role-override-summarization"
                @select="(sel) => { summarizationProviderId = sel.providerId }"
              />
            </div>

            <div class="space-y-1">
              <label class="block text-[11px] font-medium text-default">
                Memory extraction model override
              </label>
              <ModelSearchSelect
                v-model="memoryExtractionModelId"
                :provider-id="memoryExtractionProviderId"
                :options="allConfiguredModels"
                :loading="loadingModels"
                clearable
                :placeholder="`Inherit chat (${chatModelId || 'unset'})`"
                test-id="role-override-memory-extraction"
                @select="(sel) => { memoryExtractionProviderId = sel.providerId }"
              />
            </div>

            <div class="space-y-1">
              <label class="block text-[11px] font-medium text-default">
                Browser agent model override
              </label>
              <ModelSearchSelect
                v-model="browserModelId"
                :provider-id="browserProviderId"
                :options="allConfiguredModels"
                :loading="loadingModels"
                clearable
                :placeholder="`Inherit chat (${chatModelId || 'unset'})`"
                test-id="role-override-browser"
                @select="(sel) => { browserProviderId = sel.providerId }"
              />
            </div>

            <div class="space-y-1">
              <label class="block text-[11px] font-medium text-default">
                Vision model override
              </label>
              <ModelSearchSelect
                v-model="visionModelId"
                :provider-id="visionProviderId"
                :options="allConfiguredModels"
                :loading="loadingModels"
                clearable
                :placeholder="`Inherit chat (${chatModelId || 'unset'})`"
                test-id="role-override-vision"
                @select="(sel) => { visionProviderId = sel.providerId }"
              />
            </div>
          </div>

          <div class="space-y-2 border-t border-default pt-3">
            <label class="block text-[11px] font-medium text-default">
              Ordered Fallback Chain
            </label>
            <ModelSearchSelect
              model-value=""
              :options="allConfiguredModels"
              :loading="loadingModels"
              reset-after-select
              placeholder="Search and add a fallback model…"
              test-id="fallback-model-select"
              @select="handleAddFallback"
            />

            <ul
              v-if="fallbackEntries.length > 0"
              class="space-y-1.5"
            >
              <li
                v-for="(fb, idx) in fallbackEntries"
                :key="`${fb.providerId ?? ''}:${fb.modelId}:${idx}`"
                class="flex items-center justify-between gap-2 rounded-lg border border-default bg-default px-2.5 py-1.5"
              >
                <div class="flex min-w-0 items-center gap-1.5">
                  <span class="shrink-0 text-[11px] text-muted">{{ idx + 1 }}.</span>
                  <span
                    v-if="fb.providerId && providerNameMap[fb.providerId]"
                    class="shrink-0 rounded bg-elevated px-1.5 py-0.5 text-[10px] text-primary"
                  >
                    {{ providerNameMap[fb.providerId] }}
                  </span>
                  <span class="truncate font-mono text-xs text-default">
                    {{ fb.modelId }}
                  </span>
                </div>
                <div class="flex shrink-0 items-center gap-1">
                  <button
                    type="button"
                    :disabled="idx === 0"
                    class="rounded px-1.5 py-0.5 text-[11px] text-muted hover:bg-elevated disabled:opacity-30"
                    @click="moveFallback(idx, -1)"
                  >
                    ↑
                  </button>
                  <button
                    type="button"
                    :disabled="idx === fallbackEntries.length - 1"
                    class="rounded px-1.5 py-0.5 text-[11px] text-muted hover:bg-elevated disabled:opacity-30"
                    @click="moveFallback(idx, 1)"
                  >
                    ↓
                  </button>
                  <button
                    type="button"
                    class="rounded px-1.5 py-0.5 text-[11px] text-error hover:bg-error/10"
                    @click="removeFallbackModel(idx)"
                  >
                    ×
                  </button>
                </div>
              </li>
            </ul>
          </div>
        </div>
      </div>

      <div class="flex items-center gap-3">
        <button
          type="button"
          data-testid="save-model-settings"
          :disabled="savingModel || providers.length === 0"
          class="rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-inverted hover:opacity-90 disabled:opacity-50"
          @click="handleSaveModelSettings"
        >
          {{ savingModel ? 'Saving…' : 'Save model routing' }}
        </button>
        <p
          v-if="modelFeedback"
          class="text-xs"
          :class="modelFeedback.ok ? 'text-primary' : 'text-error'"
        >
          {{ modelFeedback.message }}
        </p>
      </div>
    </div>

    <ProviderConfigModal
      v-model:open="modalOpen"
      :provider-types="providerTypes"
      :existing-providers="providers"
      :editing-provider="editingProvider"
      :on-create="handleCreateProvider"
      :on-update="handleUpdateProvider"
      :on-verify-draft="onVerifyDraft"
      :on-verify-existing="onVerify"
    />
  </div>
</template>
