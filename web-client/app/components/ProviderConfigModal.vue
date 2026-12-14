<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type {
  ProviderCreateRequest,
  ProviderInfo,
  ProviderKeyUpdateRequest,
  ProviderTypeInfo,
  ProviderVerifyRequest,
  ProviderVerifyResponse,
} from '../types/generated/types.gen'
import type { ProviderType } from '../utils/providersClient'

const props = defineProps<{
  open: boolean
  providerTypes: ProviderTypeInfo[]
  existingProviders: ProviderInfo[]
  editingProvider: ProviderInfo | null
  onCreate: (payload: ProviderCreateRequest) => Promise<void>
  onUpdate: (providerId: string, payload: ProviderKeyUpdateRequest) => Promise<void>
  onVerifyDraft: (payload: ProviderVerifyRequest) => Promise<ProviderVerifyResponse>
  onVerifyExisting: (
    providerId: string,
    payload: ProviderVerifyRequest,
  ) => Promise<ProviderVerifyResponse>
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
}>()

const selectedType = ref<ProviderType>('openrouter')
const instanceName = ref('')
const nameTouched = ref(false)
const apiKey = ref('')
const baseUrl = ref('')
const busy = ref(false)
const verifying = ref(false)
const feedback = ref<{ ok: boolean; message: string } | null>(null)

const activeTypeInfo = computed<ProviderTypeInfo | undefined>(() =>
  props.providerTypes.find((t) => t.id === selectedType.value),
)

function suggestInstanceName(typeId: ProviderType): string {
  const typeInfo = props.providerTypes.find((t) => t.id === typeId)
  const baseLabel = typeInfo?.name ?? typeId
  const sameTypeCount = props.existingProviders.filter((p) => p.provider_type === typeId).length
  return sameTypeCount === 0 ? baseLabel : `${baseLabel} ${sameTypeCount + 1}`
}

function resetForm(): void {
  feedback.value = null
  apiKey.value = ''
  if (props.editingProvider) {
    selectedType.value = props.editingProvider.provider_type
    instanceName.value = props.editingProvider.name
    nameTouched.value = true
    baseUrl.value = props.editingProvider.base_url ?? ''
  } else {
    const defaultType = props.providerTypes[0]?.id ?? 'openrouter'
    selectedType.value = defaultType
    nameTouched.value = false
    instanceName.value = suggestInstanceName(defaultType)
    baseUrl.value = activeTypeInfo.value?.default_base_url ?? ''
  }
}

watch(
  () => [props.open, props.editingProvider?.id ?? null] as const,
  ([isOpen]) => {
    if (isOpen) {
      resetForm()
    }
  },
  { immediate: true },
)

function handleTypeChange(event: Event): void {
  const nextType = (event.target as HTMLSelectElement).value as ProviderType
  selectedType.value = nextType
  if (!nameTouched.value) {
    instanceName.value = suggestInstanceName(nextType)
  }
  const info = props.providerTypes.find((t) => t.id === nextType)
  baseUrl.value = info?.default_base_url ?? ''
  feedback.value = null
}

function close(): void {
  apiKey.value = ''
  emit('update:open', false)
}

async function handleVerify(): Promise<void> {
  verifying.value = true
  feedback.value = null
  try {
    const payload: ProviderVerifyRequest = {
      provider_type: selectedType.value,
      api_key: apiKey.value.trim() || null,
      base_url: !activeTypeInfo.value?.requires_api_key ? baseUrl.value.trim() || null : null,
    }
    const result = props.editingProvider
      ? await props.onVerifyExisting(props.editingProvider.id, payload)
      : await props.onVerifyDraft(payload)
    feedback.value = { ok: result.ok, message: result.message }
  } catch (err) {
    feedback.value = {
      ok: false,
      message: err instanceof Error ? err.message : 'Verification failed.',
    }
  } finally {
    verifying.value = false
  }
}

async function handleSubmit(): Promise<void> {
  const trimmedName = instanceName.value.trim()
  if (!trimmedName) {
    feedback.value = { ok: false, message: 'Enter a name for this provider instance.' }
    return
  }
  const requiresKey = activeTypeInfo.value?.requires_api_key ?? true
  const trimmedKey = apiKey.value.trim()
  if (!props.editingProvider && requiresKey && !trimmedKey) {
    feedback.value = { ok: false, message: 'Enter an API key to configure this provider.' }
    return
  }

  busy.value = true
  feedback.value = null
  try {
    if (props.editingProvider) {
      await props.onUpdate(props.editingProvider.id, {
        name: trimmedName,
        api_key: trimmedKey || null,
        base_url: !requiresKey ? baseUrl.value.trim() || null : null,
      })
    } else {
      await props.onCreate({
        provider_type: selectedType.value,
        name: trimmedName,
        api_key: trimmedKey || null,
        base_url: !requiresKey ? baseUrl.value.trim() || null : null,
      })
    }
    close()
  } catch (err) {
    feedback.value = {
      ok: false,
      message: err instanceof Error ? err.message : 'Unable to save provider.',
    }
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div
    v-if="open"
    role="dialog"
    aria-modal="true"
    data-testid="provider-config-modal"
    class="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4 backdrop-blur-sm dark:bg-slate-950/80"
    @keydown.esc.stop.prevent="close"
  >
    <div class="w-full max-w-md space-y-4 rounded-2xl border border-slate-200 bg-white p-5 shadow-2xl dark:border-slate-700 dark:bg-slate-900">
      <div class="flex items-start justify-between gap-3">
        <div>
          <h3 class="text-base font-semibold text-slate-900 dark:text-slate-100">
            {{ editingProvider ? 'Edit provider' : 'Configure provider' }}
          </h3>
          <p class="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
            API keys are write-only and stored securely in the Host Node's SecretStore.
          </p>
        </div>
        <button
          type="button"
          class="rounded-lg px-2 py-1 text-sm text-slate-500 hover:bg-slate-100 hover:text-slate-800 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-200"
          @click="close"
        >
          ×
        </button>
      </div>

      <form
        class="space-y-3.5"
        @submit.prevent="handleSubmit"
      >
        <div class="space-y-1">
          <label class="block text-xs font-medium text-slate-700 dark:text-slate-300">
            Provider
          </label>
          <select
            :value="selectedType"
            :disabled="Boolean(editingProvider)"
            data-testid="modal-provider-type-select"
            class="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-900 focus:border-emerald-500 focus:outline-none disabled:opacity-60 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100"
            @change="handleTypeChange"
          >
            <option
              v-for="pt in providerTypes"
              :key="pt.id"
              :value="pt.id"
            >
              {{ pt.name }}
            </option>
          </select>
        </div>

        <div class="space-y-1">
          <label class="block text-xs font-medium text-slate-700 dark:text-slate-300">
            Instance name
          </label>
          <input
            v-model="instanceName"
            data-testid="modal-provider-name-input"
            type="text"
            placeholder="e.g. OpenRouter 1, Google Dev, Anthropic Local Use"
            class="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-900 placeholder:text-slate-400 focus:border-emerald-500 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 dark:placeholder:text-slate-500"
            @input="nameTouched = true"
          >
        </div>

        <div
          v-if="activeTypeInfo?.requires_api_key !== false"
          class="space-y-1"
        >
          <div class="flex items-center justify-between">
            <label class="block text-xs font-medium text-slate-700 dark:text-slate-300">
              API key
            </label>
            <span
              v-if="editingProvider?.masked_suffix"
              class="font-mono text-[11px] text-slate-500 dark:text-slate-400"
            >
              Current: {{ editingProvider.masked_suffix }}
            </span>
          </div>
          <input
            v-model="apiKey"
            data-testid="modal-provider-key-input"
            type="password"
            autocomplete="off"
            :placeholder="editingProvider ? 'Leave blank to keep existing key…' : 'Paste API key…'"
            class="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-900 placeholder:text-slate-400 focus:border-emerald-500 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 dark:placeholder:text-slate-500"
          >
        </div>

        <div
          v-else
          class="space-y-1"
        >
          <label class="block text-xs font-medium text-slate-700 dark:text-slate-300">
            Ollama Base URL
          </label>
          <input
            v-model="baseUrl"
            data-testid="modal-provider-url-input"
            type="url"
            placeholder="http://127.0.0.1:11434"
            class="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-900 placeholder:text-slate-400 focus:border-emerald-500 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 dark:placeholder:text-slate-500"
          >
        </div>

        <p
          v-if="feedback"
          data-testid="modal-provider-feedback"
          class="rounded-lg border px-3 py-2 text-xs"
          :class="
            feedback.ok
              ? 'border-emerald-300 bg-emerald-50 text-emerald-700 dark:border-emerald-800/60 dark:bg-emerald-950/40 dark:text-emerald-300'
              : 'border-rose-300 bg-rose-50 text-rose-700 dark:border-rose-800/60 dark:bg-rose-950/40 dark:text-rose-300'
          "
        >
          {{ feedback.message }}
        </p>

        <div class="flex items-center justify-between gap-2 pt-2">
          <button
            type="button"
            data-testid="modal-provider-verify-btn"
            :disabled="verifying || busy"
            class="rounded-lg border border-slate-300 bg-slate-50 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
            @click="handleVerify"
          >
            {{ verifying ? 'Verifying…' : 'Verify' }}
          </button>

          <div class="flex items-center gap-2">
            <button
              type="button"
              class="rounded-lg px-3 py-1.5 text-xs font-medium text-slate-500 hover:bg-slate-100 hover:text-slate-800 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-200"
              @click="close"
            >
              Cancel
            </button>
            <button
              type="submit"
              data-testid="modal-provider-save-btn"
              :disabled="busy || verifying"
              class="rounded-lg bg-emerald-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
            >
              {{ busy ? 'Saving…' : editingProvider ? 'Save changes' : 'Add provider' }}
            </button>
          </div>
        </div>
      </form>
    </div>
  </div>
</template>
