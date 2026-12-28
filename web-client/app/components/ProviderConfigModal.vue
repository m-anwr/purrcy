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

const providerTypeItems = computed(() =>
  props.providerTypes.map((pt) => ({
    label: pt.name,
    value: pt.id,
  })),
)

function handleTypeChange(nextType: string): void {
  const typed = nextType as ProviderType
  selectedType.value = typed
  if (!nameTouched.value) {
    instanceName.value = suggestInstanceName(typed)
  }
  const info = props.providerTypes.find((t) => t.id === typed)
  baseUrl.value = info?.default_base_url ?? ''
  feedback.value = null
}

function handleOpenChange(nextOpen: boolean): void {
  if (!nextOpen) {
    close()
    return
  }
  emit('update:open', true)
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
  <UModal
    :open="open"
    :title="editingProvider ? 'Edit provider' : 'Configure provider'"
    description="API keys are write-only and stored securely in the Host Node's SecretStore."
    @update:open="handleOpenChange"
  >
    <template #body>
      <form
        data-testid="provider-config-modal"
        class="space-y-4"
        @submit.prevent="handleSubmit"
      >
        <UFormField label="Provider">
          <USelect
            :model-value="selectedType"
            :items="providerTypeItems"
            :disabled="Boolean(editingProvider)"
            data-testid="modal-provider-type-select"
            class="w-full"
            @update:model-value="handleTypeChange"
          />
        </UFormField>

        <UFormField label="Instance name">
          <UInput
            v-model="instanceName"
            data-testid="modal-provider-name-input"
            type="text"
            placeholder="e.g. OpenRouter 1, Google Dev, Anthropic Local Use"
            class="w-full"
            @input="nameTouched = true"
          />
        </UFormField>

        <UFormField
          v-if="activeTypeInfo?.requires_api_key !== false"
          label="API key"
          :hint="editingProvider?.masked_suffix ? `Current: ${editingProvider.masked_suffix}` : undefined"
        >
          <UInput
            v-model="apiKey"
            data-testid="modal-provider-key-input"
            type="password"
            autocomplete="off"
            :placeholder="editingProvider ? 'Leave blank to keep existing key…' : 'Paste API key…'"
            class="w-full"
          />
        </UFormField>

        <UFormField
          v-else
          label="Ollama Base URL"
        >
          <UInput
            v-model="baseUrl"
            data-testid="modal-provider-url-input"
            type="url"
            placeholder="http://127.0.0.1:11434"
            class="w-full"
          />
        </UFormField>

        <UAlert
          v-if="feedback"
          :color="feedback.ok ? 'primary' : 'error'"
          variant="subtle"
          :description="feedback.message"
          data-testid="modal-provider-feedback"
        />

        <div class="flex items-center justify-between gap-2 pt-2">
          <UButton
            type="button"
            size="sm"
            color="neutral"
            variant="outline"
            data-testid="modal-provider-verify-btn"
            :loading="verifying"
            :disabled="busy"
            @click="handleVerify"
          >
            {{ verifying ? 'Verifying…' : 'Verify' }}
          </UButton>

          <div class="flex items-center gap-2">
            <UButton
              type="button"
              size="sm"
              color="neutral"
              variant="ghost"
              @click="close"
            >
              Cancel
            </UButton>
            <UButton
              type="submit"
              size="sm"
              color="primary"
              data-testid="modal-provider-save-btn"
              :loading="busy"
              :disabled="verifying"
            >
              {{ busy ? 'Saving…' : editingProvider ? 'Save changes' : 'Add provider' }}
            </UButton>
          </div>
        </div>
      </form>
    </template>
  </UModal>
</template>
