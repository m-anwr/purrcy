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
</script>

<template>
  <div class="space-y-5">
    <!-- Live Host Node Diagnostics -->
    <div class="space-y-3 rounded-xl border border-default bg-muted p-3.5">
      <div class="flex items-center justify-between gap-2">
        <div class="flex items-center gap-2">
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
          :loading="loadingDiagnostics || loadingDevices"
          @click="onRefresh()"
        >
          Refresh
        </UButton>
      </div>

      <UAlert
        v-if="diagnosticsError"
        color="error"
        variant="subtle"
        :description="diagnosticsError"
      />

      <div
        v-else-if="diagnostics"
        class="space-y-2.5 text-xs"
      >
        <div class="flex flex-wrap items-center justify-between gap-2 text-muted">
          <span>Host Node v{{ diagnostics.version }}</span>
          <span>Uptime {{ formatUptime(diagnostics.uptime_seconds) }}</span>
        </div>

        <dl class="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <div class="rounded-lg border border-default bg-default p-2.5">
            <dt class="text-muted">
              Tunnel
            </dt>
            <dd class="mt-1 flex flex-wrap items-center gap-1.5 font-medium text-default">
              <span>{{ diagnostics.tunnel.provider }}</span>
              <UBadge
                :color="diagnostics.tunnel.ready ? 'success' : 'warning'"
                variant="subtle"
                size="xs"
              >
                {{ diagnostics.tunnel.status }}
              </UBadge>
            </dd>
            <p
              v-if="diagnostics.tunnel.public_url"
              class="mt-1 truncate font-mono text-[11px] text-muted"
            >
              {{ diagnostics.tunnel.public_url }}
            </p>
            <p
              v-if="diagnostics.tunnel.startup_latency_ms !== null && diagnostics.tunnel.startup_latency_ms !== undefined"
              class="mt-0.5 text-[11px] text-muted"
            >
              Startup {{ diagnostics.tunnel.startup_latency_ms }}ms
            </p>
            <p
              v-if="diagnostics.tunnel.error"
              class="mt-1 text-[11px] text-warning"
            >
              {{ diagnostics.tunnel.error }}
            </p>
          </div>

          <div class="rounded-lg border border-default bg-default p-2.5">
            <dt class="text-muted">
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

          <div class="rounded-lg border border-default bg-default p-2.5">
            <dt class="text-muted">
              Active Model
            </dt>
            <dd class="mt-1 truncate font-medium text-default">
              {{ diagnostics.model.active_model || 'Not configured' }}
            </dd>
            <p class="mt-0.5 text-[11px] text-muted">
              Provider: {{ diagnostics.model.active_provider || 'none' }}
            </p>
          </div>

          <div class="rounded-lg border border-default bg-default p-2.5">
            <dt class="text-muted">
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
        </dl>
      </div>

      <p
        v-else-if="loadingDiagnostics"
        class="text-xs text-muted"
      >
        Loading Host Node diagnostics…
      </p>
    </div>

    <!-- Host URL management (Quick Tunnel rotation & Disconnect / Switch) -->
    <div class="space-y-3 rounded-xl border border-default bg-muted p-3.5">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="min-w-0">
          <h3 class="text-sm font-semibold text-highlighted">
            Host Node Connection
          </h3>
          <p class="truncate font-mono text-xs text-muted">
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

      <UAlert
        v-if="updateUrlSuccess"
        color="success"
        variant="subtle"
        :description="updateUrlSuccess"
      />

      <form
        v-if="editingUrl"
        class="space-y-2.5"
        @submit.prevent="submitUpdateUrl"
      >
        <p class="text-xs text-muted">
          Update the URL after a Quick Tunnel restart without re-pairing. We verify
          <code>/api/health</code> and authenticated <code>/api/diagnostics</code> first.
        </p>
        <UInput
          v-model="candidateUrl"
          type="url"
          placeholder="https://new-tunnel.trycloudflare.com"
          aria-label="New Host Node URL"
          class="w-full"
        />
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

      <div class="border-t border-default pt-3">
        <UButton
          size="xs"
          color="error"
          variant="soft"
          @click="onDisconnectHost()"
        >
          Disconnect / Switch Host Node
        </UButton>
      </div>
    </div>

    <!-- Paired Devices -->
    <div class="space-y-2.5">
      <h3 class="text-sm font-semibold text-highlighted">
        Paired Devices
      </h3>

      <UAlert
        v-if="devicesError"
        color="error"
        variant="subtle"
        :description="devicesError"
      />

      <ul class="space-y-2">
        <li
          v-for="device in activeDevices"
          :key="device.device_id"
          class="flex items-center justify-between gap-3 rounded-lg border border-default p-3"
        >
          <div class="min-w-0">
            <div class="flex items-center gap-2">
              <span class="truncate text-sm font-medium">
                {{ device.device_name }}
              </span>
              <UBadge
                v-if="device.device_id === currentDeviceId"
                color="primary"
                variant="subtle"
                size="xs"
              >
                This device
              </UBadge>
            </div>
            <p class="truncate font-mono text-xs text-muted">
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

      <details
        v-if="revokedDevices.length > 0"
        class="group rounded-lg border border-default bg-muted/40"
        data-testid="revoked-devices-disclosure"
      >
        <summary
          class="flex cursor-pointer list-none items-center justify-between gap-2 px-3 py-2 text-xs font-medium text-muted select-none hover:text-default [&::-webkit-details-marker]:hidden"
        >
          <span>Revoked devices ({{ revokedDevices.length }})</span>
          <span
            aria-hidden="true"
            class="text-[11px] transition-transform group-open:rotate-180"
          >▾</span>
        </summary>
        <div class="space-y-2.5 border-t border-default p-3">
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
          <ul class="space-y-2">
            <li
              v-for="device in revokedDevices"
              :key="device.device_id"
              class="flex items-center justify-between gap-3 rounded-lg border border-default bg-default p-2.5 opacity-80"
            >
              <div class="min-w-0">
                <div class="flex items-center gap-2">
                  <span class="truncate text-sm font-medium">
                    {{ device.device_name }}
                  </span>
                  <UBadge
                    color="neutral"
                    variant="subtle"
                    size="xs"
                  >
                    Revoked
                  </UBadge>
                </div>
                <p class="truncate font-mono text-xs text-muted">
                  {{ device.device_id }}
                </p>
              </div>
            </li>
          </ul>
        </div>
      </details>
    </div>
  </div>
</template>
