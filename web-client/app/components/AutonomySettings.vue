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
    <UAlert
      v-if="errorMessage"
      color="error"
      variant="subtle"
      role="alert"
      data-testid="autonomy-error"
      :description="errorMessage"
    />

    <div
      v-if="loading && !settings"
      class="text-sm text-muted"
    >
      Loading Autonomy settings…
    </div>

    <template v-if="settings">
      <!-- Autonomy Level -->
      <UCard variant="subtle">
        <template #header>
          <div class="space-y-0.5">
            <h3 class="text-sm font-semibold text-highlighted">
              Autonomy Level
            </h3>
            <p class="text-xs text-muted">
              Choose how much independence Purrcy has before prompting for approval.
            </p>
          </div>
        </template>

        <div class="space-y-2.5">
          <button
            v-for="option in LEVEL_OPTIONS"
            :key="option.value"
            type="button"
            :data-testid="`autonomy-level-${option.value}`"
            class="flex w-full items-start justify-between gap-3 rounded-lg border p-3.5 text-left transition-colors"
            :class="
              settings.level === option.value
                ? 'border-primary bg-primary/10'
                : 'border-default bg-default hover:bg-elevated/60'
            "
            :disabled="busy"
            @click="setLevel(option.value)"
          >
            <div class="space-y-0.5">
              <span class="block text-sm font-medium text-highlighted">{{ option.label }}</span>
              <span class="block text-xs text-muted">{{ option.description }}</span>
            </div>
            <UBadge
              v-if="settings.level === option.value"
              color="primary"
              variant="subtle"
              size="xs"
              class="shrink-0"
            >
              Active
            </UBadge>
          </button>
        </div>
      </UCard>

      <!-- Standing Approvals & Scratch Directory -->
      <UCard
        variant="subtle"
        :ui="{ body: 'space-y-5' }"
      >
        <template #header>
          <div class="space-y-0.5">
            <h3 class="text-sm font-semibold text-highlighted">
              Standing Approvals
            </h3>
            <p class="text-xs text-muted">
              Permanent allowances granted from approval cards or added here. Revocable anytime.
            </p>
          </div>
        </template>

        <div class="space-y-3">
          <ul
            v-if="(settings.standing_approvals ?? []).length"
            class="divide-y divide-default overflow-hidden rounded-lg border border-default bg-default"
            data-testid="standing-approvals-list"
          >
            <li
              v-for="item in settings.standing_approvals ?? []"
              :key="`${item.kind}:${item.value}`"
              class="flex items-center justify-between gap-2 px-3 py-2"
            >
              <span class="min-w-0 break-all font-mono text-xs text-default">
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
          <p
            v-else
            class="text-xs text-muted"
          >
            No Standing Approvals yet.
          </p>

          <div class="flex flex-col gap-2 sm:flex-row">
            <USelect
              v-model="newKind"
              :items="[
                { label: 'Command prefix', value: 'shell_prefix' },
                { label: 'Write directory', value: 'write_path' },
              ]"
              size="sm"
              class="sm:w-44"
              data-testid="standing-approval-kind"
            />
            <UInput
              v-model="newValue"
              size="sm"
              placeholder="git commit"
              class="min-w-0 flex-1"
              data-testid="standing-approval-value"
              @keyup.enter="addApproval"
            />
            <UButton
              size="sm"
              class="justify-center sm:w-auto"
              :disabled="busy || !newValue.trim()"
              data-testid="standing-approval-add"
              @click="addApproval"
            >
              Add
            </UButton>
          </div>
        </div>

        <USeparator />

        <!-- Scratch Directory -->
        <div class="space-y-1.5">
          <h4 class="text-xs font-semibold text-highlighted">
            Scratch Directory
          </h4>
          <p class="text-xs text-muted">
            Purrcy's free read/write space for throwaway files.
          </p>
          <code
            data-testid="autonomy-scratch-dir"
            class="block break-all rounded-md border border-default bg-default px-3 py-2 font-mono text-xs text-default"
          >{{ settings.scratch_dir }}</code>
        </div>

        <!-- Config allowlist (locked) -->
        <template v-if="(settings.config_allowlist_prefixes ?? []).length">
          <USeparator />
          <div class="space-y-2">
            <h4 class="text-xs font-semibold text-highlighted">
              From config.toml
            </h4>
            <ul
              class="divide-y divide-default overflow-hidden rounded-lg border border-default bg-default"
              data-testid="config-allowlist-list"
            >
              <li
                v-for="prefix in settings.config_allowlist_prefixes ?? []"
                :key="prefix"
                class="flex items-center justify-between gap-2 px-3 py-2"
              >
                <span class="min-w-0 break-all font-mono text-xs text-default">$ {{ prefix }}</span>
                <UBadge
                  color="neutral"
                  variant="subtle"
                  size="xs"
                  class="shrink-0"
                >
                  from config
                </UBadge>
              </li>
            </ul>
          </div>
        </template>

        <!-- Built-in safe commands -->
        <details class="group rounded-lg border border-default bg-default">
          <summary class="flex cursor-pointer list-none items-center justify-between gap-2 px-3.5 py-2.5 text-xs font-semibold text-default">
            <span>Built-in safe commands ({{ (settings.builtin_safe_commands ?? []).length }})</span>
            <UIcon
              name="i-lucide-chevron-down"
              class="size-4 text-muted transition-transform duration-200 group-open:rotate-180"
            />
          </summary>
          <p
            class="border-t border-default px-3.5 py-2.5 font-mono text-xs leading-relaxed text-muted"
            data-testid="builtin-safe-commands"
          >
            {{ (settings.builtin_safe_commands ?? []).join(', ') }}
          </p>
        </details>
      </UCard>
    </template>
  </div>
</template>