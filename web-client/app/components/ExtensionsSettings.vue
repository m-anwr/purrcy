<script setup lang="ts">
import { reactive, ref } from 'vue'
import type {
  McpServerExtensionItem,
  SkillExtensionItem,
} from '../types/generated/types.gen'

const props = withDefaults(
  defineProps<{
    skills?: SkillExtensionItem[]
    mcpServers?: McpServerExtensionItem[]
    loading?: boolean
    errorMessage?: string | null
    busyName?: string | null
    onRefresh: () => Promise<void>
    onSetSkillDisabled: (name: string, disabled: boolean) => Promise<void>
    onRemoveSkill: (name: string) => Promise<void>
    onSetMcpEnabled: (name: string, enabled: boolean) => Promise<void>
    onSetMcpAutoApprove: (name: string, value: boolean) => Promise<void>
    onSetMcpSecret: (name: string, envName: string, value: string) => Promise<void>
    onRefreshMcpTools: (name: string) => Promise<void>
    onRemoveMcpServer: (name: string) => Promise<void>
  }>(),
  {
    skills: () => [],
    mcpServers: () => [],
    loading: false,
    errorMessage: null,
    busyName: null,
  },
)

const confirmingRemove = ref<string | null>(null)
const secretDrafts = reactive<Record<string, string>>({})
const savingSecret = ref<string | null>(null)

function secretKey(server: string, env: string): string {
  return `${server}:${env}`
}

function isBusy(name: string): boolean {
  return props.busyName === name
}

async function toggleSkill(skill: SkillExtensionItem, disabled: boolean) {
  confirmingRemove.value = null
  await props.onSetSkillDisabled(skill.name, disabled)
}

async function removeSkill(name: string) {
  if (confirmingRemove.value !== `skill:${name}`) {
    confirmingRemove.value = `skill:${name}`
    return
  }
  confirmingRemove.value = null
  await props.onRemoveSkill(name)
}

async function removeMcp(name: string) {
  if (confirmingRemove.value !== `mcp:${name}`) {
    confirmingRemove.value = `mcp:${name}`
    return
  }
  confirmingRemove.value = null
  await props.onRemoveMcpServer(name)
}

async function saveSecret(server: string, env: string) {
  const key = secretKey(server, env)
  const value = secretDrafts[key] ?? ''
  if (!value.trim()) {
    return
  }
  savingSecret.value = key
  try {
    await props.onSetMcpSecret(server, env, value)
    secretDrafts[key] = ''
  }
  finally {
    savingSecret.value = null
  }
}

function shortCommit(commit: string): string {
  return commit ? commit.slice(0, 7) : ''
}
</script>

<template>
  <div class="space-y-5">
    <UAlert
      v-if="errorMessage"
      color="error"
      variant="subtle"
      :description="errorMessage"
    />

    <!-- Skills -->
    <UCard
      variant="subtle"
      data-testid="extensions-skills-card"
    >
      <template #header>
        <div class="flex items-start justify-between gap-3">
          <div class="space-y-0.5">
            <div class="flex flex-wrap items-center gap-2">
              <h3 class="text-sm font-semibold text-highlighted">
                Skills
              </h3>
              <UBadge
                color="neutral"
                variant="subtle"
                size="xs"
              >
                {{ skills.length }}
              </UBadge>
            </div>
            <p class="text-xs text-muted">
              Instruction packages Purrcy loads on demand. Discover and install new skills by chatting.
            </p>
          </div>
          <UButton
            size="xs"
            color="neutral"
            variant="soft"
            icon="i-lucide-refresh-cw"
            :loading="loading"
            data-testid="extensions-refresh"
            class="shrink-0"
            @click="onRefresh()"
          >
            Refresh
          </UButton>
        </div>
      </template>

      <UEmpty
        v-if="!skills.length"
        icon="i-lucide-sparkles"
        title="No skills installed yet."
        description="Ask Purrcy in chat to discover and install skills."
        variant="naked"
        size="sm"
      />

      <ul
        v-else
        class="divide-y divide-default overflow-hidden rounded-lg border border-default bg-default"
      >
        <li
          v-for="skill in skills"
          :key="skill.name"
          class="p-3.5"
          :data-testid="`skill-item-${skill.name}`"
        >
          <div class="flex items-start justify-between gap-3">
            <div class="min-w-0 space-y-1">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-sm font-medium text-highlighted">{{ skill.name }}</span>
                <UBadge
                  v-if="skill.bundled"
                  color="info"
                  variant="subtle"
                  size="xs"
                >
                  Bundled
                </UBadge>
                <UBadge
                  v-if="skill.disabled"
                  color="neutral"
                  variant="subtle"
                  size="xs"
                >
                  Disabled
                </UBadge>
              </div>
              <p
                v-if="skill.description"
                class="line-clamp-2 text-xs text-muted"
              >
                {{ skill.description }}
              </p>
              <p
                v-if="skill.source"
                class="text-xs text-dimmed"
              >
                {{ skill.source }}<span v-if="skill.commit"> @ {{ shortCommit(skill.commit) }}</span>
              </p>
            </div>
            <div class="flex shrink-0 items-center gap-2">
              <USwitch
                :model-value="!skill.disabled"
                :disabled="isBusy(skill.name)"
                :aria-label="`Enable skill ${skill.name}`"
                :data-testid="`skill-toggle-${skill.name}`"
                @update:model-value="(value: boolean) => toggleSkill(skill, !value)"
              />
              <UButton
                v-if="!skill.bundled"
                size="xs"
                :color="confirmingRemove === `skill:${skill.name}` ? 'error' : 'neutral'"
                variant="soft"
                :loading="isBusy(skill.name)"
                :data-testid="`skill-remove-${skill.name}`"
                @click="removeSkill(skill.name)"
              >
                {{ confirmingRemove === `skill:${skill.name}` ? 'Confirm' : 'Remove' }}
              </UButton>
            </div>
          </div>
        </li>
      </ul>
    </UCard>

    <!-- MCP Servers -->
    <UCard
      variant="subtle"
      data-testid="extensions-mcp-card"
    >
      <template #header>
        <div class="space-y-0.5">
          <div class="flex flex-wrap items-center gap-2">
            <h3 class="text-sm font-semibold text-highlighted">
              MCP Servers
            </h3>
            <UBadge
              color="neutral"
              variant="subtle"
              size="xs"
            >
              {{ mcpServers.length }}
            </UBadge>
          </div>
          <p class="text-xs text-muted">
            External tool providers. Discover and install new servers by chatting; manage them here.
          </p>
        </div>
      </template>

      <UEmpty
        v-if="!mcpServers.length"
        icon="i-lucide-plug"
        title="No MCP servers installed yet."
        description="Ask Purrcy in chat to connect external MCP tool servers."
        variant="naked"
        size="sm"
      />

      <ul
        v-else
        class="divide-y divide-default overflow-hidden rounded-lg border border-default bg-default"
      >
        <li
          v-for="server in mcpServers"
          :key="server.name"
          class="space-y-3.5 p-3.5"
          :data-testid="`mcp-item-${server.name}`"
        >
          <div class="flex items-start justify-between gap-3">
            <div class="min-w-0 space-y-1">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-sm font-medium text-highlighted">{{ server.name }}</span>
                <UBadge
                  color="neutral"
                  variant="subtle"
                  size="xs"
                >
                  {{ server.transport }}
                </UBadge>
                <UBadge
                  v-if="!server.enabled"
                  color="neutral"
                  variant="subtle"
                  size="xs"
                >
                  Disabled
                </UBadge>
              </div>
              <p
                v-if="server.description"
                class="line-clamp-2 text-xs text-muted"
              >
                {{ server.description }}
              </p>
              <p class="text-xs text-dimmed">
                v{{ server.version }} · {{ server.tool_count }} tools
              </p>
              <p
                v-if="server.command || server.url"
                class="break-all font-mono text-xs text-dimmed"
              >
                {{ server.command ? `${server.command} ${(server.args ?? []).join(' ')}` : server.url }}
              </p>
            </div>
            <div class="flex shrink-0 items-center gap-2">
              <USwitch
                :model-value="server.enabled"
                :disabled="isBusy(server.name)"
                :aria-label="`Enable MCP server ${server.name}`"
                :data-testid="`mcp-toggle-${server.name}`"
                @update:model-value="(value: boolean) => onSetMcpEnabled(server.name, value)"
              />
              <UButton
                size="xs"
                :color="confirmingRemove === `mcp:${server.name}` ? 'error' : 'neutral'"
                variant="soft"
                :loading="isBusy(server.name)"
                :data-testid="`mcp-remove-${server.name}`"
                @click="removeMcp(server.name)"
              >
                {{ confirmingRemove === `mcp:${server.name}` ? 'Confirm' : 'Remove' }}
              </UButton>
            </div>
          </div>

          <div class="flex items-center justify-between gap-3 rounded-md bg-muted/40 px-3 py-2 text-xs text-toned">
            <span>Auto-approve read-only tools</span>
            <USwitch
              :model-value="server.auto_approve_readonly"
              :disabled="isBusy(server.name)"
              size="sm"
              :aria-label="`Auto-approve read-only tools for ${server.name}`"
              :data-testid="`mcp-auto-approve-${server.name}`"
              @update:model-value="(value: boolean) => onSetMcpAutoApprove(server.name, value)"
            />
          </div>

          <div
            v-if="server.env_vars?.length"
            class="space-y-2.5 border-t border-default pt-3"
          >
            <p class="text-xs font-semibold text-highlighted">
              Secrets
            </p>
            <div
              v-for="env in server.env_vars"
              :key="env.name"
              class="space-y-1.5"
            >
              <div class="flex items-center justify-between gap-2 text-xs">
                <span class="font-mono text-toned">{{ env.name }}</span>
                <UBadge
                  :color="env.secret_set ? 'success' : (env.required ? 'warning' : 'neutral')"
                  variant="subtle"
                  size="xs"
                >
                  {{ env.secret_set ? 'Set' : (env.required ? 'Required' : 'Optional') }}
                </UBadge>
              </div>
              <form
                class="flex items-center gap-2"
                @submit.prevent="saveSecret(server.name, env.name)"
              >
                <UInput
                  v-model="secretDrafts[secretKey(server.name, env.name)]"
                  type="password"
                  size="sm"
                  autocomplete="off"
                  :placeholder="env.secret_set ? 'Replace value…' : 'Enter value…'"
                  :data-testid="`mcp-secret-input-${server.name}-${env.name}`"
                  class="min-w-0 flex-1"
                />
                <UButton
                  type="submit"
                  size="sm"
                  color="neutral"
                  variant="soft"
                  :loading="savingSecret === secretKey(server.name, env.name)"
                  :data-testid="`mcp-secret-save-${server.name}-${env.name}`"
                >
                  Save
                </UButton>
              </form>
            </div>
          </div>

          <div class="flex justify-end">
            <UButton
              size="xs"
              color="neutral"
              variant="ghost"
              icon="i-lucide-refresh-cw"
              :loading="isBusy(server.name)"
              :data-testid="`mcp-refresh-tools-${server.name}`"
              @click="onRefreshMcpTools(server.name)"
            >
              Refresh tools
            </UButton>
          </div>
        </li>
      </ul>
    </UCard>
  </div>
</template>