<script setup lang="ts">
import type { PairedDeviceInfo } from '~/types/generated/types.gen'

const open = defineModel<boolean>('open', { default: false })

const { client, activeHostUrl, pairedDevice } = useAuth()
const devices = ref<PairedDeviceInfo[]>([])
const loading = ref(false)
const revokingId = ref<string | null>(null)
const errorMessage = ref<string | null>(null)

async function loadDevices() {
  if (!pairedDevice.value) {
    devices.value = []
    return
  }
  loading.value = true
  errorMessage.value = null
  try {
    devices.value = await client.listDevices(activeHostUrl.value)
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Unable to load Paired Devices'
  } finally {
    loading.value = false
  }
}

async function handleRevoke(deviceId: string) {
  revokingId.value = deviceId
  errorMessage.value = null
  try {
    await client.revokeDevice(activeHostUrl.value, deviceId)
    await loadDevices()
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Unable to revoke Paired Device'
  } finally {
    revokingId.value = null
  }
}

watch(open, (isOpen) => {
  if (isOpen) {
    void loadDevices()
  }
})
</script>

<template>
  <USlideover
    v-model:open="open"
    title="Settings"
    description="Manage your Host Node connection and Paired Devices."
  >
    <template #body>
      <section class="space-y-4">
        <div class="flex items-center justify-between">
          <div>
            <h2 class="text-base font-semibold">
              Devices &amp; Host
            </h2>
            <p class="text-xs text-slate-400">
              {{ activeHostUrl }}
            </p>
          </div>
          <UButton
            size="xs"
            color="neutral"
            variant="soft"
            :loading="loading"
            @click="loadDevices"
          >
            Refresh
          </UButton>
        </div>

        <UAlert
          v-if="errorMessage"
          color="error"
          variant="subtle"
          :description="errorMessage"
        />

        <div
          v-if="!pairedDevice"
          class="rounded-lg border border-slate-800 p-4 text-sm text-slate-400 space-y-3"
        >
          <p>This browser is not paired with a Host Node yet.</p>
          <UButton
            to="/pair"
            size="sm"
          >
            Pair this device
          </UButton>
        </div>

        <ul
          v-else
          class="space-y-2"
        >
          <li
            v-for="device in devices"
            :key="device.device_id"
            class="flex items-center justify-between gap-3 rounded-lg border border-slate-800 p-3"
          >
            <div class="min-w-0">
              <div class="flex items-center gap-2">
                <span class="truncate text-sm font-medium">
                  {{ device.device_name }}
                </span>
                <UBadge
                  v-if="device.device_id === pairedDevice.deviceId"
                  color="primary"
                  variant="subtle"
                  size="xs"
                >
                  This device
                </UBadge>
                <UBadge
                  v-if="device.revoked_at"
                  color="neutral"
                  variant="subtle"
                  size="xs"
                >
                  Revoked
                </UBadge>
              </div>
              <p class="truncate text-xs text-slate-400 font-mono">
                {{ device.device_id }}
              </p>
            </div>

            <UButton
              v-if="!device.revoked_at"
              size="xs"
              color="error"
              variant="soft"
              :loading="revokingId === device.device_id"
              @click="handleRevoke(device.device_id)"
            >
              Revoke
            </UButton>
          </li>
        </ul>
      </section>
    </template>
  </USlideover>
</template>
