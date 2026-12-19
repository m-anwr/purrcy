<script setup lang="ts">
import { onMounted, ref } from 'vue'
import type { AutonomySettingsResponse } from '../types/generated/types.gen'
import {
  addStandingApproval,
  fetchAutonomySettings,
  removeStandingApproval,
  updateAutonomyLevel,
} from '../utils/autonomyClient'
import type { AuthorizedFetchFn } from '../utils/providersClient'

const props = defineProps<{
  activeHostUrl: string
  authorizedFetch: AuthorizedFetchFn
}>()

const settings = ref<AutonomySettingsResponse | null>(null)
const loading = ref(false)
const busy = ref(false)
const errorMessage = ref<string | null>(null)
const newKind = ref<'shell_prefix' | 'write_path'>('shell_prefix')
const newValue = ref('')

const LEVEL_OPTIONS: Array<{
  value: AutonomySettingsResponse['level']
  label: string
  description: string
}> = [
  {
    value: 'careful',
    label: 'Careful',
    description: 'Every file write and shell command asks first.',
  },
  {
    value: 'balanced',
    label: 'Balanced',
    description: 'Safe reads, scratch writes, and known-safe commands run freely; the rest asks.',
  },
  {
    value: 'auto',
    label: 'Auto',
    description: 'Balanced, plus a quick judge model decides the remaining actions. Risky ones still ask.',
  },
]

async function load() {
  loading.value = true
  errorMessage.value = null
  try {
    settings.value = await fetchAutonomySettings(props.authorizedFetch, props.activeHostUrl)
  }
  catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Unable to load Autonomy settings'
  }
  finally {
    loading.value = false
  }
}

async function setLevel(level: AutonomySettingsResponse['level']) {
  if (busy.value || settings.value?.level === level) {
    return
  }
  busy.value = true
  errorMessage.value = null
  try {
    settings.value = await updateAutonomyLevel(props.authorizedFetch, props.activeHostUrl, level)
  }
  catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Unable to update Autonomy Level'
  }
  finally {
    busy.value = false
  }
}

async function addApproval() {
  const value = newValue.value.trim()
  if (!value || busy.value) {
    return
  }
  busy.value = true
  errorMessage.value = null
  try {
    settings.value = await addStandingApproval(props.authorizedFetch, props.activeHostUrl, {
      kind: newKind.value,
      value,
    })
    newValue.value = ''
  }
  catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Unable to add Standing Approval'
  }
  finally {
    busy.value = false
  }
}

async function revokeApproval(kind: string, value: string) {
  if (busy.value) {
    return
  }
  busy.value = true
  errorMessage.value = null
  try {
    settings.value = await removeStandingApproval(
      props.authorizedFetch,
      props.activeHostUrl,
      kind,
      value,
    )
  }
  catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Unable to revoke Standing Approval'
  }
  finally {
    busy.value = false
  }
}

onMounted(() => {
  void load()
})

defineExpose({ refresh: load })
</script>

<template>
  <div class="space-y-5">
    <div
      v-if="errorMessage"
      role="alert"
      data-testid="autonomy-error"
      class="rounded-lg border border-error/40 bg-error/10 px-3 py-2 text-xs text-error"
    >
      {{ errorMessage }}
    </div>

    <div v-if="loading && !settings" class="text-sm text-muted">
      Loading Autonomy settings…
    </div>

    <template v-if="settings">
      <!-- Autonomy Level -->
      <div class="space-y-2">
        <h3 class="text-sm font-semibold">
          Autonomy Level
        </h3>
        <div class="space-y-2">
          <button
            v-for="option in LEVEL_OPTIONS"
            :key="option.value"
            type="button"
            :data-testid="`autonomy-level-${option.value}`"
            class="w-full rounded-lg border p-3 text-left transition-colors"
            :class="
              settings.level === option.value
                ? 'border-primary bg-primary/10'
                : 'border-default hover:bg-elevated'
            "
            :disabled="busy"
            @click="setLevel(option.value)"
          >
            <span class="block text-sm font-semibold">{{ option.label }}</span>
            <span class="block text-xs text-muted">{{ option.description }}</span>
          </button>
        </div>
      </div>

      <!-- Scratch Directory -->
      <div class="space-y-1">
        <h3 class="text-sm font-semibold">
          Scratch Directory
        </h3>
        <p class="text-xs text-muted">
          Purrcy's free read/write space for throwaway files.
        </p>
        <code
          data-testid="autonomy-scratch-dir"
          class="block break-all rounded-lg border border-default bg-elevated px-2 py-1.5 font-mono text-[11px]"
        >{{ settings.scratch_dir }}</code>
      </div>

      <!-- Standing Approvals -->
      <div class="space-y-2">
        <h3 class="text-sm font-semibold">
          Standing Approvals
        </h3>
        <p class="text-xs text-muted">
          Permanent allowances granted from approval cards or added here. Revocable anytime.
        </p>
        <ul
          v-if="(settings.standing_approvals ?? []).length"
          class="space-y-1.5"
          data-testid="standing-approvals-list"
        >
          <li
            v-for="item in settings.standing_approvals ?? []"
            :key="`${item.kind}:${item.value}`"
            class="flex items-center justify-between gap-2 rounded-lg border border-default px-2.5 py-1.5"
          >
            <span class="min-w-0 break-all font-mono text-[11px]">
              {{ item.kind === 'shell_prefix' ? `$ ${item.value}` : item.value }}
            </span>
            <UButton
              size="xs"
              color="error"
              variant="ghost"
              :disabled="busy"
              :data-testid="`standing-approval-revoke-${item.value}`"
              @click="revokeApproval(item.kind, item.value)"
            >
              Revoke
            </UButton>
          </li>
        </ul>
        <p v-else class="text-xs text-muted">
          No Standing Approvals yet.
        </p>
        <div class="flex gap-2">
          <USelect
            v-model="newKind"
            :items="[
              { label: 'Command prefix', value: 'shell_prefix' },
              { label: 'Write directory', value: 'write_path' },
            ]"
            class="w-40"
            data-testid="standing-approval-kind"
          />
          <UInput
            v-model="newValue"
            placeholder="git commit"
            class="flex-1"
            data-testid="standing-approval-value"
            @keyup.enter="addApproval"
          />
          <UButton
            size="sm"
            :disabled="busy || !newValue.trim()"
            data-testid="standing-approval-add"
            @click="addApproval"
          >
            Add
          </UButton>
        </div>
      </div>

      <!-- Config allowlist (locked) -->
      <div v-if="(settings.config_allowlist_prefixes ?? []).length" class="space-y-2">
        <h3 class="text-sm font-semibold">
          From config.toml
        </h3>
        <ul class="space-y-1.5" data-testid="config-allowlist-list">
          <li
            v-for="prefix in settings.config_allowlist_prefixes ?? []"
            :key="prefix"
            class="flex items-center justify-between gap-2 rounded-lg border border-default px-2.5 py-1.5"
          >
            <span class="min-w-0 break-all font-mono text-[11px]">$ {{ prefix }}</span>
            <span class="shrink-0 rounded-full bg-elevated px-2 py-0.5 text-[10px] text-muted">
              from config
            </span>
          </li>
        </ul>
      </div>

      <!-- Built-in safe commands -->
      <details class="rounded-lg border border-default px-3 py-2">
        <summary class="cursor-pointer text-sm font-semibold">
          Built-in safe commands ({{ (settings.builtin_safe_commands ?? []).length }})
        </summary>
        <p class="mt-2 font-mono text-[11px] text-muted" data-testid="builtin-safe-commands">
          {{ (settings.builtin_safe_commands ?? []).join(', ') }}
        </p>
      </details>
    </template>
  </div>
</template>