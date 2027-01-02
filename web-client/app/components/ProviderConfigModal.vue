<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type {
  ProviderCreateRequest,
  ProviderHeaderMask,
  ProviderInfo,
  ProviderKeyUpdateRequest,
  ProviderTypeInfo,
  ProviderVerifyRequest,
  ProviderVerifyResponse,
} from '../types/generated/types.gen'
import type { ProviderType } from '../utils/providersClient'

interface HeaderDraftRow {
  name: string
  value: string
}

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
const showAdvanced = ref(false)
const existingHeaders = ref<ProviderHeaderMask[]>([])
const removedHeaders = ref<string[]>([])
const draftHeaders = ref<HeaderDraftRow[]>([])
const busy = ref(false)
const verifying = ref(false)
const feedback = ref<{ ok: boolean; warning?: boolean; message: string } | null>(null)

const activeTypeInfo = computed<ProviderTypeInfo | undefined>(() =>
  props.providerTypes.find((t) => t.id === selectedType.value),
)

const isCustomOrLocal = computed(
  () => Boolean(activeTypeInfo.value?.is_custom || activeTypeInfo.value?.is_local),
)

const requiresApiKey = computed(() => activeTypeInfo.value?.requires_api_key ?? true)

function suggestInstanceName(typeId: ProviderType): string {
  const typeInfo = props.providerTypes.find((t) => t.id === typeId)
  const baseLabel = typeInfo?.name ?? typeId
  const sameTypeCount = props.existingProviders.filter((p) => p.provider_type === typeId).length
  return sameTypeCount === 0 ? baseLabel : `${baseLabel} ${sameTypeCount + 1}`
}

function resetForm(): void {
  feedback.value = null
  apiKey.value = ''
  removedHeaders.value = []
  draftHeaders.value = []
  if (props.editingProvider) {
    selectedType.value = props.editingProvider.provider_type
    instanceName.value = props.editingProvider.name
    nameTouched.value = true
    baseUrl.value = props.editingProvider.base_url ?? ''
    existingHeaders.value = [...(props.editingProvider.custom_headers ?? [])]
    const defaultUrl = activeTypeInfo.value?.default_base_url ?? ''
    const hasCustomUrl = Boolean(baseUrl.value && baseUrl.value !== defaultUrl)
    showAdvanced.value =
      isCustomOrLocal.value || hasCustomUrl || existingHeaders.value.length > 0
  } else {
    const defaultType = props.providerTypes[0]?.id ?? 'openrouter'
    selectedType.value = defaultType
    nameTouched.value = false
    instanceName.value = suggestInstanceName(defaultType)
    const info = props.providerTypes.find((t) => t.id === defaultType)
    baseUrl.value = info?.default_base_url ?? ''
    existingHeaders.value = []
    showAdvanced.value = Boolean(info?.is_custom || info?.is_local)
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
    description: pt.is_custom
      ? `Custom • ${pt.wire_format.replace('_', ' ')}`
      : pt.model_count
        ? `${pt.model_count} catalog models`
        : pt.is_local
          ? 'Local endpoint'
          : pt.id,
    value: pt.id,
  })),
)

function handleTypeChange(nextType: unknown): void {
  const value =
    typeof nextType === 'string'
      ? nextType
      : typeof nextType === 'object' && nextType !== null && 'value' in nextType
        ? String((nextType as { value: unknown }).value)
        : ''
  if (!value) {
    return
  }
  const typed = value as ProviderType
  selectedType.value = typed
  if (!nameTouched.value) {
    instanceName.value = suggestInstanceName(typed)
  }
  const info = props.providerTypes.find((t) => t.id === typed)
  baseUrl.value = info?.default_base_url ?? ''
  showAdvanced.value = Boolean(info?.is_custom || info?.is_local)
  feedback.value = null
}

function addHeaderRow(): void {
  draftHeaders.value = [...draftHeaders.value, { name: '', value: '' }]
}

function removeDraftHeaderRow(index: number): void {
  draftHeaders.value = draftHeaders.value.filter((_, idx) => idx !== index)
}

function markExistingHeaderRemoved(name: string): void {
  if (!removedHeaders.value.includes(name)) {
    removedHeaders.value = [...removedHeaders.value, name]
  }
  existingHeaders.value = existingHeaders.value.filter((h) => h.name !== name)
}

function buildCustomHeadersPayload(): Record<string, string> | null {
  const map: Record<string, string> = {}
  for (const row of draftHeaders.value) {
    const k = row.name.trim()
    const v = row.value.trim()
    if (k && v) {
      map[k] = v
    }
  }
  return Object.keys(map).length > 0 ? map : null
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
  draftHeaders.value = []
  emit('update:open', false)
}

async function handleVerify(): Promise<void> {
  verifying.value = true
  feedback.value = null
  try {
    const payload: ProviderVerifyRequest = {
      provider_type: selectedType.value,
      api_key: apiKey.value.trim() || null,
      base_url: baseUrl.value.trim() || null,
      custom_headers: buildCustomHeadersPayload(),
    }
    const result = props.editingProvider
      ? await props.onVerifyExisting(props.editingProvider.id, payload)
      : await props.onVerifyDraft(payload)
    feedback.value = {
      ok: result.ok,
      warning: Boolean(result.warning),
      message: result.message,
    }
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
    feedback.value = { ok: false, message: 'Enter a name for this Model Provider.' }
    return
  }
  const trimmedKey = apiKey.value.trim()
  const trimmedUrl = baseUrl.value.trim()
  if (!props.editingProvider && requiresApiKey.value && !trimmedKey) {
    feedback.value = { ok: false, message: 'Enter an API key to configure this provider.' }
    return
  }
  if (activeTypeInfo.value?.is_custom && !trimmedUrl) {
    feedback.value = { ok: false, message: 'Enter a Base URL for this custom endpoint.' }
    return
  }

  const customHeaders = buildCustomHeadersPayload()

  busy.value = true
  feedback.value = null
  try {
    if (props.editingProvider) {
      await props.onUpdate(props.editingProvider.id, {
        name: trimmedName,
        api_key: trimmedKey || null,
        base_url: trimmedUrl || null,
        custom_headers: customHeaders,
        remove_headers: removedHeaders.value.length > 0 ? removedHeaders.value : null,
      })
    } else {
      await props.onCreate({
        provider_type: selectedType.value,
        name: trimmedName,
        api_key: trimmedKey || null,
        base_url: trimmedUrl || null,
        custom_headers: customHeaders,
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
    :title="editingProvider ? 'Edit Model Provider' : 'Configure Model Provider'"
    description="API keys and custom headers are write-only and stored securely in the Host Node's SecretStore."
    @update:open="handleOpenChange"
  >
    <template #body>
      <form
        data-testid="provider-config-modal"
        class="space-y-4"
        @submit.prevent="handleSubmit"
      >
        <UFormField label="Provider">
          <USelectMenu
            :model-value="selectedType"
            value-key="value"
            :items="providerTypeItems"
            :disabled="Boolean(editingProvider)"
            :search-input="{ placeholder: 'Search 300+ providers or custom…' }"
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
            placeholder="e.g. OpenRouter, Groq Work, Local LM Studio"
            class="w-full"
            @input="nameTouched = true"
          />
        </UFormField>

        <UFormField
          v-if="isCustomOrLocal"
          label="Base URL"
          :hint="activeTypeInfo?.default_base_url ? `Default: ${activeTypeInfo.default_base_url}` : undefined"
        >
          <UInput
            v-model="baseUrl"
            data-testid="modal-provider-url-input"
            type="url"
            :placeholder="activeTypeInfo?.default_base_url ?? 'https://gateway.example.com/v1'"
            class="w-full"
          />
        </UFormField>

        <UFormField
          :label="requiresApiKey ? 'API key' : 'API key (optional)'"
          :hint="editingProvider?.masked_suffix ? `Current: ${editingProvider.masked_suffix}` : undefined"
        >
          <UInput
            v-model="apiKey"
            data-testid="modal-provider-key-input"
            type="password"
            autocomplete="off"
            :placeholder="
              editingProvider
                ? 'Leave blank to keep existing key…'
                : requiresApiKey
                  ? 'Paste API key…'
                  : 'Optional for local or header-authenticated endpoints…'
            "
            class="w-full"
          />
        </UFormField>

        <!-- Advanced Base URL override (for cloud presets) & Custom Headers (for all providers) -->
        <div class="rounded-lg border border-default p-3">
          <button
            type="button"
            class="flex w-full items-center justify-between text-left text-xs font-medium text-muted hover:text-highlighted"
            data-testid="modal-provider-advanced-toggle"
            @click="showAdvanced = !showAdvanced"
          >
            <span>
              {{ isCustomOrLocal ? 'Custom headers' : 'Advanced (Base URL override & custom headers)' }}
            </span>
            <UIcon
              :name="showAdvanced ? 'i-lucide-chevron-up' : 'i-lucide-chevron-down'"
              class="size-4"
            />
          </button>

          <div
            v-if="showAdvanced"
            class="mt-3 space-y-3"
          >
            <UFormField
              v-if="!isCustomOrLocal"
              label="Base URL override"
              :hint="activeTypeInfo?.default_base_url ? `Default: ${activeTypeInfo.default_base_url}` : undefined"
            >
              <UInput
                v-model="baseUrl"
                data-testid="modal-provider-url-input"
                type="url"
                :placeholder="activeTypeInfo?.default_base_url ?? 'https://api.example.com/v1'"
                class="w-full"
              />
            </UFormField>

            <div class="space-y-2">
              <div class="flex items-center justify-between">
                <span class="text-xs font-medium text-highlighted">Custom HTTP headers</span>
                <UButton
                  type="button"
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  icon="i-lucide-plus"
                  data-testid="modal-add-header-btn"
                  @click="addHeaderRow"
                >
                  Add header
                </UButton>
              </div>

              <div
                v-if="existingHeaders.length > 0"
                class="space-y-1.5"
              >
                <div
                  v-for="hdr in existingHeaders"
                  :key="hdr.name"
                  class="flex items-center justify-between gap-2 rounded border border-default bg-elevated/40 px-2.5 py-1.5 text-xs"
                >
                  <span class="truncate font-mono text-highlighted">
                    {{ hdr.name }}: <span class="text-muted">{{ hdr.masked_value }}</span>
                  </span>
                  <UButton
                    type="button"
                    size="xs"
                    color="error"
                    variant="ghost"
                    icon="i-lucide-x"
                    aria-label="Remove header"
                    @click="markExistingHeaderRemoved(hdr.name)"
                  />
                </div>
              </div>

              <div
                v-for="(row, idx) in draftHeaders"
                :key="idx"
                class="flex items-center gap-2"
              >
                <UInput
                  v-model="row.name"
                  size="xs"
                  type="text"
                  placeholder="Header name (e.g. cf-aig-authorization)"
                  class="flex-1"
                />
                <UInput
                  v-model="row.value"
                  size="xs"
                  type="password"
                  autocomplete="off"
                  placeholder="Value"
                  class="flex-1"
                />
                <UButton
                  type="button"
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  icon="i-lucide-trash-2"
                  aria-label="Remove row"
                  @click="removeDraftHeaderRow(idx)"
                />
              </div>

              <p
                v-if="existingHeaders.length === 0 && draftHeaders.length === 0"
                class="text-xs text-muted"
              >
                Stored write-only in SecretStore (e.g. gateway auth or routing headers).
              </p>
            </div>
          </div>
        </div>

        <UAlert
          v-if="feedback"
          :color="feedback.ok ? (feedback.warning ? 'warning' : 'primary') : 'error'"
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
