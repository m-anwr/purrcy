<script setup lang="ts">
import {
  buildAndroidPairingDeepLink,
  isAndroidBrowser,
  parseAndStripPairingFragment,
  parsePairingQrPayload,
  suggestDeviceName,
} from '~/utils/pairing'
import { getNativeBridge, isAndroidNative } from '~/utils/nativeBridge'

const route = useRoute()
const { client, activeHostUrl } = useAuth()

const androidNative = ref(false)
const androidWebBrowser = ref(false)
const scanningQr = ref(false)
const hostUrl = ref(activeHostUrl.value)
const code = ref('')
const deviceName = ref(suggestDeviceName())
const submitting = ref(false)
const errorHint = ref<string | null>(null)
const fromDeepLink = ref(false)

const androidAppDeepLink = computed(() =>
  buildAndroidPairingDeepLink(hostUrl.value, code.value),
)

onMounted(() => {
  androidNative.value = isAndroidNative()
  androidWebBrowser.value = !androidNative.value && isAndroidBrowser()
  const fragment = parseAndStripPairingFragment(window.location, window.history)
  const queryHost = typeof route.query.host === 'string' ? route.query.host.trim() : ''

  if (fragment.hostUrl) {
    hostUrl.value = fragment.hostUrl
    fromDeepLink.value = true
  } else if (queryHost) {
    hostUrl.value = queryHost
  }

  if (fragment.code) {
    code.value = fragment.code
    fromDeepLink.value = true
  }
})

async function scanQrCode() {
  const bridge = getNativeBridge()
  if (!bridge || scanningQr.value) return
  scanningQr.value = true
  errorHint.value = null
  try {
    const result = await bridge.scanQrCode()
    if (result.cancelled) {
      return
    }
    const parsed = result.raw ? parsePairingQrPayload(result.raw) : { hostUrl: null, code: null }
    const scannedHost = result.hostUrl?.trim() || parsed.hostUrl
    const scannedCode = result.code?.trim() || parsed.code
    if (scannedHost) {
      hostUrl.value = scannedHost
      fromDeepLink.value = true
    }
    if (scannedCode) {
      code.value = scannedCode
      fromDeepLink.value = true
    }
    if (!scannedHost && !scannedCode) {
      errorHint.value = 'That QR code did not contain a Purrcy pairing link.'
    }
  } catch (err) {
    errorHint.value = err instanceof Error ? err.message : 'Unable to scan QR code.'
  } finally {
    scanningQr.value = false
  }
}

async function submitPair() {
  if (!hostUrl.value.trim() || !code.value.trim() || !deviceName.value.trim()) {
    errorHint.value = 'Enter your Host Node URL, Pairing Code, and a device name.'
    return
  }

  submitting.value = true
  errorHint.value = null
  try {
    const platform = androidNative.value ? 'android' : 'web'
    const result = await client.pair(hostUrl.value, code.value, deviceName.value, platform)
    if (result.ok) {
      await navigateTo('/')
      return
    }
    errorHint.value = result.hint
    // Preserve hostUrl and deviceName; clear only the Pairing Code on 401/410/429
    if (result.status === 401 || result.status === 410 || result.status === 429) {
      code.value = ''
    }
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <main class="relative flex min-h-dvh items-center justify-center bg-muted p-6 text-highlighted">
    <div class="absolute right-4 top-4">
      <ThemeToggleButton />
    </div>
    <UCard class="w-full max-w-md">
      <template #header>
        <div class="flex items-center gap-4">
          <img
            src="/mascot/greeting.webp"
            alt="Purrcy greeting mascot"
            width="64"
            height="64"
            class="h-16 w-16 rounded-xl object-contain"
          >
          <div>
            <h1 class="text-xl font-semibold">
              Pair with Purrcy Host Node
            </h1>
            <p class="text-sm text-muted">
              {{ fromDeepLink ? 'Review the details below and confirm pairing.' : 'Enter your Host Node URL and single-use Pairing Code.' }}
            </p>
          </div>
        </div>
      </template>

      <form
        class="space-y-4"
        @submit.prevent="submitPair"
      >
        <UButton
          v-if="androidWebBrowser"
          :to="androidAppDeepLink"
          external
          block
          color="primary"
          variant="soft"
          icon="i-lucide-smartphone"
          data-testid="pair-open-android-app"
        >
          Open in Purrcy Android app
        </UButton>

        <UButton
          v-if="androidNative"
          type="button"
          block
          color="primary"
          variant="soft"
          icon="i-lucide-qr-code"
          :loading="scanningQr"
          data-testid="pair-scan-qr"
          @click="scanQrCode"
        >
          Scan QR
        </UButton>

        <UFormField
          label="Host Node URL"
          name="hostUrl"
        >
          <UInput
            v-model="hostUrl"
            placeholder="https://purrcy.example.com"
            autocomplete="url"
            class="w-full"
          />
        </UFormField>

        <UFormField
          label="Pairing Code"
          name="code"
          hint="Generated by `purrcy pair`"
        >
          <UInput
            v-model="code"
            placeholder="XXXX-XXXX"
            autocomplete="one-time-code"
            class="w-full font-mono uppercase"
          />
        </UFormField>

        <UFormField
          label="Device Name"
          name="deviceName"
        >
          <UInput
            v-model="deviceName"
            placeholder="Browser on Linux"
            class="w-full"
          />
        </UFormField>

        <UAlert
          v-if="errorHint"
          color="error"
          variant="subtle"
          :description="errorHint"
        />

        <div class="flex items-center justify-between gap-3 pt-2">
          <UButton
            to="/"
            color="neutral"
            variant="ghost"
          >
            Back
          </UButton>
          <UButton
            type="submit"
            :loading="submitting"
          >
            Pair this device
          </UButton>
        </div>
      </form>
    </UCard>
  </main>
</template>
