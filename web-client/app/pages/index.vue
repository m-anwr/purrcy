<script setup lang="ts">
const runtimeConfig = useRuntimeConfig()
const { hostUrl, loading, health, error, checkHealth } = useHostHealth(
  runtimeConfig.public.defaultHostUrl,
)

onMounted(() => {
  void checkHealth()
})
</script>

<template>
  <main class="min-h-dvh flex items-center justify-center p-6 bg-slate-950 text-slate-100">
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
              Purrcy
            </h1>
            <p class="text-sm text-slate-400">
              Host Node connectivity check
            </p>
          </div>
        </div>
      </template>

      <form
        class="space-y-4"
        @submit.prevent="checkHealth"
      >
        <UFormField
          label="Host Node URL"
          name="hostUrl"
        >
          <UInput
            v-model="hostUrl"
            placeholder="http://127.0.0.1:8787"
            class="w-full"
          />
        </UFormField>

        <div class="flex items-center justify-between gap-3">
          <UBadge
            v-if="health"
            color="success"
            variant="subtle"
          >
            {{ health.status }} · v{{ health.version }} · protocol v{{ health.protocol_version }}
          </UBadge>
          <UBadge
            v-else-if="error"
            color="error"
            variant="subtle"
          >
            Unreachable
          </UBadge>
          <UBadge
            v-else
            color="neutral"
            variant="subtle"
          >
            Checking…
          </UBadge>

          <UButton
            type="submit"
            :loading="loading"
          >
            Check health
          </UButton>
        </div>

        <p
          v-if="error"
          class="text-xs text-red-400"
        >
          {{ error }}
        </p>
      </form>
    </UCard>
  </main>
</template>
