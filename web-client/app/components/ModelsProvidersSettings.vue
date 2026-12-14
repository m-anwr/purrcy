<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import type {
  ModelOption,
  ModelSettingsResponse,
  ModelSettingsUpdateRequest,
  ProviderInfo,
  ProviderKeyUpdateRequest,
  ProviderVerifyRequest,
  ProviderVerifyResponse,
} from '../types/generated/types.gen'
import { inferProviderFromModelId, type ProviderId } from '../utils/providersClient'

const props = defineProps<{
  providers: ProviderInfo[]
  modelSettings: ModelSettingsResponse | null
  modelsByProvider: Partial<Record<ProviderId, ModelOption[]>>
  modelSourceByProvider: Partial<Record<ProviderId, 'live' | 'registry' | 'cache'>>
  modelWarningByProvider: Partial<Record<ProviderId, string | null>>
  loadingModels: boolean
  onSaveKey: (providerId: ProviderId, payload: ProviderKeyUpdateRequest) => Promise<void>
  onDeleteKey: (providerId: ProviderId) => Promise<void>
  onVerify: (
    providerId: ProviderId,
    payload?: ProviderVerifyRequest,
  ) => Promise<ProviderVerifyResponse>
  onLoadModels: (providerId: ProviderId, refresh?: boolean) => Promise<void>
  onSaveModelSettings: (payload: ModelSettingsUpdateRequest) => Promise<void>
}>()

const keyInputs = reactive<Record<string, string>>({})
const baseUrlInputs = reactive<Record<string, string>>({})
const providerBusy = reactive<Record<string, boolean>>({})
const providerFeedback = reactive<Record<string, { ok: boolean; message: string } | null>>({})

const selectedProviderId = ref<ProviderId>('openai')
const selectedModelId = ref<string>('')
const customModelId = ref<string>('')
const advancedOpen = ref(false)
const utilityOverride = ref('')
const summarizationOverride = ref('')
const memoryExtractionOverride = ref('')
const fallbackModels = ref<string[]>([])
const newFallbackInput = ref('')
const savingModel = ref(false)
const modelFeedback = ref<{ ok: boolean; message: string } | null>(null)

const sortedProviders = computed(() => {
  return [...props.providers].sort((a, b) => Number(b.configured) - Number(a.configured))
})

const activeProviderModels = computed<ModelOption[]>(() => {
  return props.modelsByProvider[selectedProviderId.value] ?? []
})

const activeModelSource = computed(() => props.modelSourceByProvider[selectedProviderId.value])
const activeModelWarning = computed(() => props.modelWarningByProvider[selectedProviderId.value])

function syncFromSettings(settings: ModelSettingsResponse | null): void {
  if (!settings) {
    return
  }
  const chat = settings.roles.chat ?? ''
  const inferred = inferProviderFromModelId(chat)
  if (inferred) {
    selectedProviderId.value = inferred
  } else {
    const firstConfigured = props.providers.find((p) => p.configured)
    if (firstConfigured) {
      selectedProviderId.value = firstConfigured.id
    }
  }
  selectedModelId.value = chat
  customModelId.value = chat
  utilityOverride.value = settings.roles.utility ?? ''
  summarizationOverride.value = settings.roles.summarization ?? ''
  memoryExtractionOverride.value = settings.roles.memory_extraction ?? ''
  fallbackModels.value = [...settings.fallback_models]
}

watch(
  () => props.providers,
  (list) => {
    for (const p of list) {
      if (p.base_url && !(p.id in baseUrlInputs)) {
        baseUrlInputs[p.id] = p.base_url
      }
    }
  },
  { immediate: true },
)

watch(
  () => props.modelSettings,
  (next) => {
    syncFromSettings(next)
  },
  { immediate: true },
)

async function handleSaveKey(provider: ProviderInfo): Promise<void> {
  providerBusy[provider.id] = true
  providerFeedback[provider.id] = null
  try {
    const rawKey = (keyInputs[provider.id] ?? '').trim()
    const rawBaseUrl = (baseUrlInputs[provider.id] ?? '').trim()
    await props.onSaveKey(provider.id, {
      api_key: rawKey || null,
      base_url: !provider.requires_api_key ? rawBaseUrl || provider.base_url || null : null,
    })
    keyInputs[provider.id] = ''
    providerFeedback[provider.id] = {
      ok: true,
      message: provider.requires_api_key ? 'API key saved securely.' : 'Local provider saved.',
    }
    if (selectedProviderId.value === provider.id) {
      await props.onLoadModels(provider.id, true)
    }
  } catch (err) {
    providerFeedback[provider.id] = {
      ok: false,
      message: err instanceof Error ? err.message : 'Unable to save provider credentials.',
    }
  } finally {
    providerBusy[provider.id] = false
  }
}

async function handleVerify(provider: ProviderInfo): Promise<void> {
  providerBusy[provider.id] = true
  providerFeedback[provider.id] = null
  try {
    const rawKey = (keyInputs[provider.id] ?? '').trim()
    const rawBaseUrl = (baseUrlInputs[provider.id] ?? '').trim()
    const result = await props.onVerify(provider.id, {
      api_key: rawKey || null,
      base_url: !provider.requires_api_key ? rawBaseUrl || provider.base_url || null : null,
    })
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

async function handleDeleteKey(provider: ProviderInfo): Promise<void> {
  providerBusy[provider.id] = true
  providerFeedback[provider.id] = null
  try {
    await props.onDeleteKey(provider.id)
    keyInputs[provider.id] = ''
    providerFeedback[provider.id] = { ok: true, message: 'Credentials removed.' }
  } catch (err) {
    providerFeedback[provider.id] = {
      ok: false,
      message: err instanceof Error ? err.message : 'Unable to remove credentials.',
    }
  } finally {
    providerBusy[provider.id] = false
  }
}

async function handleProviderSelectChange(event: Event): Promise<void> {
  const target = event.target as HTMLSelectElement
  const nextId = target.value as ProviderId
  selectedProviderId.value = nextId
  await props.onLoadModels(nextId, false)
}

function handleDiscoveredModelSelect(event: Event): void {
  const target = event.target as HTMLSelectElement
  selectedModelId.value = target.value
  if (target.value) {
    customModelId.value = target.value
  }
}

function addFallbackModel(): void {
  const trimmed = newFallbackInput.value.trim()
  if (!trimmed || fallbackModels.value.includes(trimmed)) {
    return
  }
  fallbackModels.value = [...fallbackModels.value, trimmed]
  newFallbackInput.value = ''
}

function removeFallbackModel(index: number): void {
  fallbackModels.value = fallbackModels.value.filter((_, idx) => idx !== index)
}

function moveFallback(index: number, delta: -1 | 1): void {
  const nextIndex = index + delta
  if (nextIndex < 0 || nextIndex >= fallbackModels.value.length) {
    return
  }
  const copy = [...fallbackModels.value]
  const [moved] = copy.splice(index, 1)
  if (moved !== undefined) {
    copy.splice(nextIndex, 0, moved)
    fallbackModels.value = copy
  }
}

async function handleSaveModelSettings(): Promise<void> {
  const chatModel = customModelId.value.trim() || selectedModelId.value.trim()
  if (!chatModel) {
    modelFeedback.value = {
      ok: false,
      message: 'Select a model or enter a custom model ID first.',
    }
    return
  }
  savingModel.value = true
  modelFeedback.value = null
  try {
    await props.onSaveModelSettings({
      roles: {
        chat: chatModel,
        utility: utilityOverride.value.trim() || null,
        summarization: summarizationOverride.value.trim() || null,
        memory_extraction: memoryExtractionOverride.value.trim() || null,
      },
      fallback_models: [...fallbackModels.value],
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
    <!-- Provider API Key Cards -->
    <div class="space-y-3">
      <div>
        <h3 class="text-sm font-semibold text-slate-100">
          Providers
        </h3>
        <p class="text-xs text-slate-400">
          API keys are write-only and stored in the Host Node's SecretStore. Raw keys are never sent back.
        </p>
      </div>

      <div class="space-y-3">
        <div
          v-for="provider in providers"
          :key="provider.id"
          :data-testid="`provider-card-${provider.id}`"
          class="space-y-2.5 rounded-xl border border-slate-800 bg-slate-900/60 p-3"
        >
          <div class="flex items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="text-sm font-semibold text-slate-100">
                {{ provider.name }}
              </span>
              <span
                v-if="provider.configured"
                class="rounded-full bg-emerald-950/80 px-2 py-0.5 text-[11px] font-medium text-emerald-300"
              >
                Configured
              </span>
              <span
                v-else
                class="rounded-full bg-slate-800 px-2 py-0.5 text-[11px] font-medium text-slate-400"
              >
                Not configured
              </span>
            </div>
            <span
              v-if="provider.masked_suffix"
              class="font-mono text-xs text-slate-400"
            >
              {{ provider.masked_suffix }}
            </span>
          </div>

          <div
            v-if="provider.requires_api_key"
            class="flex items-center gap-2"
          >
            <input
              v-model="keyInputs[provider.id]"
              :data-testid="`provider-key-input-${provider.id}`"
              type="password"
              autocomplete="off"
              :placeholder="provider.configured ? 'Enter new API key to replace…' : 'Paste API key…'"
              class="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
            >
          </div>

          <div
            v-else
            class="space-y-1"
          >
            <label class="block text-[11px] text-slate-400">
              Ollama Base URL
            </label>
            <input
              v-model="baseUrlInputs[provider.id]"
              :data-testid="`provider-url-input-${provider.id}`"
              type="url"
              placeholder="http://127.0.0.1:11434"
              class="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
            >
          </div>

          <div class="flex flex-wrap items-center gap-2">
            <button
              type="button"
              :data-testid="`provider-save-${provider.id}`"
              :disabled="providerBusy[provider.id]"
              class="rounded-lg bg-emerald-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
              @click="handleSaveKey(provider)"
            >
              {{ provider.requires_api_key ? 'Save key' : 'Enable Ollama' }}
            </button>
            <button
              type="button"
              :data-testid="`provider-verify-${provider.id}`"
              :disabled="providerBusy[provider.id]"
              class="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-50"
              @click="handleVerify(provider)"
            >
              Verify
            </button>
            <button
              v-if="provider.configured"
              type="button"
              :data-testid="`provider-delete-${provider.id}`"
              :disabled="providerBusy[provider.id]"
              class="rounded-lg border border-rose-900/60 bg-rose-950/50 px-2.5 py-1 text-xs font-medium text-rose-300 hover:bg-rose-900/50 disabled:opacity-50"
              @click="handleDeleteKey(provider)"
            >
              Remove
            </button>
          </div>

          <p
            v-if="providerFeedback[provider.id]"
            class="text-xs"
            :class="providerFeedback[provider.id]?.ok ? 'text-emerald-400' : 'text-rose-400'"
          >
            {{ providerFeedback[provider.id]?.message }}
          </p>
        </div>
      </div>
    </div>

    <!-- Active Model Selector (Provider-first -> Model + Custom ID) -->
    <div class="space-y-3 border-t border-slate-800 pt-5">
      <div>
        <h3 class="text-sm font-semibold text-slate-100">
          Active Chat Model
        </h3>
        <p class="text-xs text-slate-400">
          Applies on the next Turn and syncs across all Paired Devices.
        </p>
      </div>

      <div class="space-y-2.5">
        <div class="space-y-1">
          <label class="block text-xs font-medium text-slate-300">
            Provider
          </label>
          <div class="flex items-center gap-2">
            <select
              :value="selectedProviderId"
              data-testid="active-provider-select"
              class="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
              @change="handleProviderSelectChange"
            >
              <option
                v-for="p in sortedProviders"
                :key="p.id"
                :value="p.id"
              >
                {{ p.name }}{{ p.configured ? ' (Configured)' : '' }}
              </option>
            </select>
            <button
              type="button"
              data-testid="refresh-models-btn"
              :disabled="loadingModels"
              class="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-50"
              @click="onLoadModels(selectedProviderId, true)"
            >
              {{ loadingModels ? 'Loading…' : 'Discover' }}
            </button>
          </div>
        </div>

        <div class="space-y-1">
          <div class="flex items-center justify-between">
            <label class="block text-xs font-medium text-slate-300">
              Discovered / Registry Models
            </label>
            <span
              v-if="activeModelSource"
              class="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-slate-400"
            >
              {{ activeModelSource }}
            </span>
          </div>
          <select
            :value="selectedModelId"
            data-testid="discovered-model-select"
            class="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
            @change="handleDiscoveredModelSelect"
          >
            <option value="">
              -- Select a model or enter a custom ID below --
            </option>
            <option
              v-for="m in activeProviderModels"
              :key="m.id"
              :value="m.id"
            >
              {{ m.label }} ({{ m.id }})
            </option>
          </select>
          <p
            v-if="activeModelWarning"
            class="text-[11px] text-amber-400"
          >
            {{ activeModelWarning }}
          </p>
        </div>

        <div class="space-y-1">
          <label class="block text-xs font-medium text-slate-300">
            Chat Model ID (supports custom model IDs)
          </label>
          <input
            v-model="customModelId"
            data-testid="custom-model-input"
            type="text"
            placeholder="e.g. openai/gpt-4o or ollama/llama3.2"
            class="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
          >
        </div>
      </div>

      <!-- Collapsible Advanced: Role Overrides & Fallbacks -->
      <div class="rounded-xl border border-slate-800 bg-slate-900/40">
        <button
          type="button"
          data-testid="toggle-advanced-routing"
          :aria-expanded="advancedOpen"
          class="flex w-full items-center justify-between px-3 py-2.5 text-left text-xs font-semibold text-slate-200 hover:text-white"
          @click="advancedOpen = !advancedOpen"
        >
          <span>Advanced: Role Overrides &amp; Fallbacks</span>
          <span class="text-slate-400">{{ advancedOpen ? '▾' : '▸' }}</span>
        </button>

        <div
          v-if="advancedOpen"
          class="space-y-4 border-t border-slate-800 p-3"
        >
          <div class="space-y-2.5">
            <p class="text-[11px] text-slate-400">
              Leave any optional role blank to inherit the active chat model.
            </p>
            <div class="space-y-1">
              <label class="block text-[11px] font-medium text-slate-300">
                Utility model override
              </label>
              <input
                v-model="utilityOverride"
                data-testid="role-override-utility"
                type="text"
                :placeholder="`Inherit chat (${customModelId || 'unset'})`"
                class="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
              >
            </div>
            <div class="space-y-1">
              <label class="block text-[11px] font-medium text-slate-300">
                Summarization model override
              </label>
              <input
                v-model="summarizationOverride"
                data-testid="role-override-summarization"
                type="text"
                :placeholder="`Inherit chat (${customModelId || 'unset'})`"
                class="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
              >
            </div>
            <div class="space-y-1">
              <label class="block text-[11px] font-medium text-slate-300">
                Memory extraction model override
              </label>
              <input
                v-model="memoryExtractionOverride"
                data-testid="role-override-memory-extraction"
                type="text"
                :placeholder="`Inherit chat (${customModelId || 'unset'})`"
                class="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
              >
            </div>
          </div>

          <div class="space-y-2 border-t border-slate-800 pt-3">
            <label class="block text-[11px] font-medium text-slate-300">
              Ordered Fallback Chain
            </label>
            <div class="flex items-center gap-2">
              <input
                v-model="newFallbackInput"
                data-testid="fallback-model-input"
                type="text"
                placeholder="e.g. anthropic/claude-3-5-sonnet-20241022"
                class="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                @keydown.enter.prevent="addFallbackModel"
              >
              <button
                type="button"
                data-testid="add-fallback-btn"
                class="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
                @click="addFallbackModel"
              >
                Add
              </button>
            </div>

            <ul
              v-if="fallbackModels.length > 0"
              class="space-y-1.5"
            >
              <li
                v-for="(fb, idx) in fallbackModels"
                :key="fb"
                class="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1.5"
              >
                <span class="truncate font-mono text-xs text-slate-200">
                  {{ idx + 1 }}. {{ fb }}
                </span>
                <div class="flex shrink-0 items-center gap-1">
                  <button
                    type="button"
                    :disabled="idx === 0"
                    class="rounded px-1.5 py-0.5 text-[11px] text-slate-400 hover:bg-slate-800 disabled:opacity-30"
                    @click="moveFallback(idx, -1)"
                  >
                    ↑
                  </button>
                  <button
                    type="button"
                    :disabled="idx === fallbackModels.length - 1"
                    class="rounded px-1.5 py-0.5 text-[11px] text-slate-400 hover:bg-slate-800 disabled:opacity-30"
                    @click="moveFallback(idx, 1)"
                  >
                    ↓
                  </button>
                  <button
                    type="button"
                    class="rounded px-1.5 py-0.5 text-[11px] text-rose-400 hover:bg-rose-950/60"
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
          :disabled="savingModel"
          class="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
          @click="handleSaveModelSettings"
        >
          {{ savingModel ? 'Saving…' : 'Save model routing' }}
        </button>
        <p
          v-if="modelFeedback"
          class="text-xs"
          :class="modelFeedback.ok ? 'text-emerald-400' : 'text-rose-400'"
        >
          {{ modelFeedback.message }}
        </p>
      </div>
    </div>
  </div>
</template>
