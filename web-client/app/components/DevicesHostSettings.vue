<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type {
  DiagnosticsResponse,
  PairedDeviceInfo,
} from '~/types/generated/types.gen'

const props = defineProps<{
  activeHostUrl: string
  currentDeviceId: string
  diagnostics: DiagnosticsResponse | null
  loadingDiagnostics: boolean
  diagnosticsError: string | null
  devices: PairedDeviceInfo[]
  loadingDevices: boolean
  revokingId: string | null
  pruningRevoked?: boolean
  devicesError: string | null
  onRefresh: () => Promise<void> | void
  onRevokeDevice: (deviceId: string) => Promise<void>
  onPruneRevoked?: () => Promise<void>
  onUpdateHostUrl: (nextUrl: string) => Promise<{ ok: boolean; error?: string }>
  onDisconnectHost: () => void
}>()

const activeDevices = computed(() => props.devices.filter((d) => !d.revoked_at))
const revokedDevices = computed(() => props.devices.filter((d) => Boolean(d.revoked_at)))

const editingUrl = ref(false)
const candidateUrl = ref(props.activeHostUrl)
const updatingUrl = ref(false)
const updateUrlError = ref<string | null>(null)
const updateUrlSuccess = ref<string | null>(null)

watch(
  () => props.activeHostUrl,
  (next) => {
    if (!editingUrl.value) {
      candidateUrl.value = next
    }
  },
)

function startEditUrl(): void {
  candidateUrl.value = props.activeHostUrl
  updateUrlError.value = null
  updateUrlSuccess.value = null
  editingUrl.value = true
}

function cancelEditUrl(): void {
  editingUrl.value = false
  updateUrlError.value = null
  candidateUrl.value = props.activeHostUrl
}

async function submitUpdateUrl(): Promise<void> {
  updatingUrl.value = true
  updateUrlError.value = null
  updateUrlSuccess.value = null
  try {
    const result = await props.onUpdateHostUrl(candidateUrl.value)
    if (!result.ok) {
      updateUrlError.value = result.error ?? 'Unable to validate the new Host Node URL.'
      return
    }
    editingUrl.value = false
    updateUrlSuccess.value = 'Host Node URL updated and reconnected.'
  } finally {
    updatingUrl.value = false
  }
}

function formatUptime(seconds: number): string {
  if (seconds < 60) return `${seconds}s`
  const mins = Math.floor(seconds / 60)
  if (mins < 60) return `${mins}m`
  const hours = Math.floor(mins / 60)
  const remMins = mins % 60
  return `${hours}h ${remMins}m`
}

function tailscaleStatusColor(
  status: string,
): 'success' | 'primary' | 'neutral' {
  if (status === 'funneling' || status === 'serving') return 'success'
  if (status === 'running') return 'primary'
  return 'neutral'
}

function browserStatusColor(
  status: string,
): 'success' | 'primary' | 'warning' | 'neutral' {
  if (status === 'ready') return 'success'
  if (status === 'running') return 'primary'
  if (status === 'handed_off' || status === 'not_installed') return 'warning'
  return 'neutral'
}
</script>

<template>
  <div class="space-y-5">
    <!-- Live Host Node Diagnostics -->
    <UCard
      variant="subtle"
      :ui="{ body: 'space-y-4' }"
    >
      <template #header>
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <UIcon
              name="i-lucide-activity"
              class="size-4 text-muted"
            />
            <h3 class="text-sm font-semibold text-highlighted">
              Host Diagnostics
            </h3>
            <UBadge
              v-if="diagnostics"
              :color="diagnostics.status === 'ok' ? 'success' : 'warning'"
              variant="subtle"
              size="xs"
            >
              {{ diagnostics.status === 'ok' ? 'Healthy' : 'Degraded' }}
            </UBadge>
          </div>
          <UButton
            size="xs"
            color="neutral"
            variant="soft"
            icon="i-lucide-refresh-cw"
            :loading="loadingDiagnostics || loadingDevices"
            @click="onRefresh()"
          >
            Refresh
          </UButton>
        </div>
      </template>

      <UAlert
        v-if="diagnosticsError"
        color="error"
        variant="subtle"
        :description="diagnosticsError"
      />

      <div
        v-else-if="diagnostics"
        class="space-y-3 text-xs"
      >
        <div class="flex flex-wrap items-center justify-between gap-2 text-muted">
          <span>Host Node v{{ diagnostics.version }}</span>
          <span>Uptime {{ formatUptime(diagnostics.uptime_seconds) }}</span>
        </div>

        <dl class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
          <div class="rounded-lg bg-default p-3 ring-1 ring-default/70">
            <dt class="text-xs text-muted">
              Ingress &amp; Endpoints
            </dt>
            <dd class="mt-1 flex flex-wrap items-center gap-1.5 font-medium text-highlighted">
              <span class="font-mono text-[11px]">
                {{ diagnostics.ingress.bind_host }}:{{ diagnostics.ingress.bind_port }}
              </span>
              <UBadge
                v-if="diagnostics.ingress.tailscale_status && diagnostics.ingress.tailscale_status !== 'not_installed'"
                :color="tailscaleStatusColor(diagnostics.ingress.tailscale_status)"
                variant="subtle"
                size="xs"
              >
                Tailscale: {{ diagnostics.ingress.tailscale_status }}
              </UBadge>
            </dd>
            <ul
              v-if="(diagnostics.ingress.endpoints ?? []).length > 0"
              class="mt-1.5 space-y-0.5 text-[11px] text-muted"
            >
              <li
                v-for="ep in diagnostics.ingress.endpoints"
                :key="ep.url"
                class="flex items-center justify-between gap-2"
              >
                <span class="truncate font-mono">{{ ep.url }}</span>
                <span class="shrink-0 text-[10px] uppercase tracking-wide opacity-75">
                  {{ ep.scope }}
                </span>
              </li>
            </ul>
          </div>

          <div class="rounded-lg bg-default p-3 ring-1 ring-default/70">
            <dt class="text-xs text-muted">
              Storage &amp; Embeddings
            </dt>
            <dd class="mt-1 flex flex-wrap gap-1.5">
              <UBadge
                :color="diagnostics.sqlite.ready ? 'success' : 'error'"
                variant="subtle"
                size="xs"
              >
                SQLite v{{ diagnostics.sqlite.schema_version }}
              </UBadge>
              <UBadge
                :color="diagnostics.qdrant.ready ? 'success' : 'error'"
                variant="subtle"
                size="xs"
              >
                Qdrant
              </UBadge>
              <UBadge
                :color="diagnostics.embedder.ready ? 'success' : 'warning'"
                variant="subtle"
                size="xs"
              >
                {{ diagnostics.embedder.provider }}
              </UBadge>
            </dd>
            <p class="mt-1 truncate font-mono text-[11px] text-muted">
              {{ diagnostics.embedder.model_name }}
            </p>
          </div>

          <div class="rounded-lg bg-default p-3 ring-1 ring-default/70">
            <dt class="text-xs text-muted">
              Active Model
            </dt>
            <dd class="mt-1 truncate font-medium text-highlighted">
              {{ diagnostics.model.active_model || 'Not configured' }}
            </dd>
            <p class="mt-0.5 text-[11px] text-muted">
              Provider: {{ diagnostics.model.active_provider || 'none' }}
            </p>
          </div>

          <div class="rounded-lg bg-default p-3 ring-1 ring-default/70">
            <dt class="text-xs text-muted">
              SecretStore &amp; Queue
            </dt>
            <dd class="mt-1 flex flex-wrap items-center gap-1.5">
              <UBadge
                :color="diagnostics.secret_store.ready ? 'success' : 'error'"
                variant="subtle"
                size="xs"
              >
                {{ diagnostics.secret_store.backend }}
              </UBadge>
              <span class="text-default">
                Queue: {{ diagnostics.memory_queue.extraction_queue_depth }}
              </span>
            </dd>
            <p
              v-if="diagnostics.secret_store.error"
              class="mt-1 text-[11px] text-error"
            >
              {{ diagnostics.secret_store.error }}
            </p>
          </div>

          <div
            v-if="diagnostics.browser"
            class="rounded-lg bg-default p-3 ring-1 ring-default/70 sm:col-span-2"
            data-testid="browser-diagnostics-card"
          >
            <dt class="text-xs text-muted">
              Browser Automation
            </dt>
            <dd class="mt-1 flex flex-wrap items-center gap-1.5 font-medium text-highlighted">
              <UBadge
                :color="browserStatusColor(diagnostics.browser.status)"
                variant="subtle"
                size="xs"
              >
                {{ diagnostics.browser.status }}
              </UBadge>
              <span class="font-mono text-[11px] text-muted">
                channel: {{ diagnostics.browser.channel }}
              </span>
              <span
                v-if="diagnostics.browser.active_lease_owner"
                class="font-mono text-[11px] text-muted"
              >
                lease: {{ diagnostics.browser.active_lease_owner }}
              </span>
            </dd>
            <p
              v-if="diagnostics.browser.install_hint"
              class="mt-1 text-[11px] text-warning"
            >
              {{ diagnostics.browser.install_hint }}
            </p>
            <UCollapsible
              class="mt-2.5 rounded-md border border-default bg-muted/30"
              data-testid="browser-origins-disclosure"
            >
              <UButton
                block
                color="neutral"
                variant="ghost"
                size="xs"
                trailing-icon="i-lucide-chevron-down"
                class="group justify-between px-2.5 py-1.5 text-[11px] font-medium text-muted"
                :ui="{ trailingIcon: 'transition-transform duration-200 group-data-[state=open]:rotate-180' }"
              >
                Origin policy ({{ (diagnostics.browser.allowed_origins ?? []).length }} allowed,
                {{ (diagnostics.browser.blocked_origins ?? []).length }} blocked)
              </UButton>
              <template #content>
                <div class="space-y-1.5 border-t border-default p-2.5 text-[11px]">
                  <p class="text-muted">
                    Read-only — configure under <code>[browser]</code> in <code>config.toml</code>.
                  </p>
                  <div>
                    <span class="font-medium text-default">Allowed origins:</span>
                    <span
                      v-if="(diagnostics.browser.allowed_origins ?? []).length === 0"
                      class="ml-1 text-muted"
                    >
                      None (prompt on first visit)
                    </span>
                    <ul
                      v-else
                      class="mt-0.5 space-y-0.5 font-mono text-muted"
                    >
                      <li
                        v-for="origin in diagnostics.browser.allowed_origins"
                        :key="`allow-${origin}`"
                        class="truncate"
                      >
                        {{ origin }}
                      </li>
                    </ul>
                  </div>
                  <div>
                    <span class="font-medium text-default">Blocked origins:</span>
                    <span
                      v-if="(diagnostics.browser.blocked_origins ?? []).length === 0"
                      class="ml-1 text-muted"
                    >
                      None
                    </span>
                    <ul
                      v-else
                      class="mt-0.5 space-y-0.5 font-mono text-muted"
                    >
                      <li
                        v-for="origin in diagnostics.browser.blocked_origins"
                        :key="`block-${origin}`"
                        class="truncate"
                      >
                        {{ origin }}
                      </li>
                    </ul>
                  </div>
                </div>
              </template>
            </UCollapsible>
          </div>
        </dl>
      </div>

      <p
        v-else-if="loadingDiagnostics"
        class="text-xs text-muted"
      >
        Loading Host Node diagnostics…
      </p>
    </UCard>

    <!-- Host URL management (Endpoint change & Disconnect / Switch) -->
    <UCard
      variant="subtle"
      :ui="editingUrl || updateUrlSuccess ? { body: 'space-y-3' } : { body: 'hidden' }"
    >
      <template #header>
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="min-w-0">
            <div class="flex items-center gap-2">
              <UIcon
                name="i-lucide-link"
                class="size-4 shrink-0 text-muted"
              />
              <h3 class="text-sm font-semibold text-highlighted">
                Host Node Connection
              </h3>
            </div>
            <p class="mt-0.5 truncate font-mono text-xs text-muted">
              {{ activeHostUrl }}
            </p>
          </div>
          <UButton
            v-if="!editingUrl"
            size="xs"
            color="neutral"
            variant="soft"
            @click="startEditUrl"
          >
            Update Host URL
          </UButton>
        </div>
      </template>

      <UAlert
        v-if="updateUrlSuccess"
        color="success"
        variant="subtle"
        :description="updateUrlSuccess"
      />

      <form
        v-if="editingUrl"
        class="space-y-3"
        @submit.prevent="submitUpdateUrl"
      >
        <UFormField
          label="New Host Node URL"
          description="Update the Host Node URL (e.g. switching between Tailscale, LAN, or custom domain) without re-pairing. We verify /api/health and /api/diagnostics first."
        >
          <UInput
            v-model="candidateUrl"
            type="url"
            placeholder="https://my-host.tailnet.ts.net"
            aria-label="New Host Node URL"
            class="w-full"
          />
        </UFormField>
        <UAlert
          v-if="updateUrlError"
          color="error"
          variant="subtle"
          :description="updateUrlError"
        />
        <div class="flex items-center gap-2">
          <UButton
            type="submit"
            size="xs"
            color="primary"
            :loading="updatingUrl"
          >
            Validate &amp; Save URL
          </UButton>
          <UButton
            type="button"
            size="xs"
            color="neutral"
            variant="ghost"
            :disabled="updatingUrl"
            @click="cancelEditUrl"
          >
            Cancel
          </UButton>
        </div>
      </form>

      <template #footer>
        <div class="flex justify-end">
          <UButton
            size="xs"
            color="error"
            variant="soft"
            @click="onDisconnectHost()"
          >
            Disconnect / Switch Host Node
          </UButton>
        </div>
      </template>
    </UCard>

    <!-- Paired Devices -->
    <UCard
      variant="subtle"
      :ui="{ body: 'space-y-3' }"
    >
      <template #header>
        <div class="flex items-center gap-2">
          <UIcon
            name="i-lucide-monitor-smartphone"
            class="size-4 text-muted"
          />
          <h3 class="text-sm font-semibold text-highlighted">
            Paired Devices
          </h3>
        </div>
      </template>

      <UAlert
        v-if="devicesError"
        color="error"
        variant="subtle"
        :description="devicesError"
      />

      <ul
        v-if="activeDevices.length > 0"
        class="divide-y divide-default overflow-hidden rounded-lg border border-default bg-default"
      >
        <li
          v-for="device in activeDevices"
          :key="device.device_id"
          class="flex items-center justify-between gap-3 p-3.5"
        >
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-2">
              <span class="truncate text-sm font-medium text-highlighted">
                {{ device.device_name }}
              </span>
              <UBadge
                v-if="device.platform === 'android'"
                color="success"
                variant="subtle"
                size="xs"
                data-testid="device-platform-android"
              >
                Android
              </UBadge>
              <UBadge
                v-if="device.device_id === currentDeviceId"
                color="primary"
                variant="subtle"
                size="xs"
              >
                This device
              </UBadge>
            </div>
            <p class="mt-0.5 truncate font-mono text-xs text-muted">
              {{ device.device_id }}
            </p>
          </div>

          <UButton
            size="xs"
            color="error"
            variant="soft"
            :loading="revokingId === device.device_id"
            @click="onRevokeDevice(device.device_id)"
          >
            Revoke
          </UButton>
        </li>
      </ul>

      <UCollapsible
        v-if="revokedDevices.length > 0"
        class="rounded-lg border border-default bg-default"
        data-testid="revoked-devices-disclosure"
      >
        <UButton
          block
          color="neutral"
          variant="ghost"
          size="xs"
          trailing-icon="i-lucide-chevron-down"
          class="group justify-between px-3.5 py-2.5 text-xs font-medium text-muted"
          :ui="{ trailingIcon: 'transition-transform duration-200 group-data-[state=open]:rotate-180' }"
        >
          Revoked devices ({{ revokedDevices.length }})
        </UButton>
        <template #content>
          <div class="space-y-3 border-t border-default p-3.5">
            <div class="flex items-center justify-between gap-2">
              <p class="text-xs text-muted">
                Kept for debugging. Clearing removes them permanently.
              </p>
              <UButton
                v-if="onPruneRevoked"
                size="xs"
                color="neutral"
                variant="soft"
                :loading="pruningRevoked"
                @click="onPruneRevoked()"
              >
                Clear revoked
              </UButton>
            </div>
            <ul class="divide-y divide-default overflow-hidden rounded-lg border border-default bg-muted/30">
              <li
                v-for="device in revokedDevices"
                :key="device.device_id"
                class="flex items-center justify-between gap-3 p-3 opacity-80"
              >
                <div class="min-w-0">
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="truncate text-sm font-medium">
                      {{ device.device_name }}
                    </span>
                    <UBadge
                      v-if="device.platform === 'android'"
                      color="success"
                      variant="subtle"
                      size="xs"
                      data-testid="device-platform-android"
                    >
                      Android
                    </UBadge>
                    <UBadge
                      color="neutral"
                      variant="subtle"
                      size="xs"
                    >
                      Revoked
                    </UBadge>
                  </div>
                  <p class="mt-0.5 truncate font-mono text-xs text-muted">
                    {{ device.device_id }}
                  </p>
                </div>
              </li>
            </ul>
          </div>
        </template>
      </UCollapsible>
    </UCard>
  </div>
</template>
