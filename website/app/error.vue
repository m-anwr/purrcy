<script setup lang="ts">
import type { NuxtError } from '#app'

const props = defineProps<{
  error: NuxtError
}>()

const isNotFound = computed(() => props.error?.statusCode === 404)
const mascotSrc = computed(() =>
  isNotFound.value ? '/mascot/embarrassed.webp' : '/mascot/alert.webp',
)
const heading = computed(() =>
  isNotFound.value ? 'Purrcy couldn’t find that page' : 'Something went sideways',
)
const description = computed(() =>
  isNotFound.value
    ? 'The link may have moved or been mistyped. Jump back to the landing page or start with one of the Quick Starts.'
    : props.error?.statusMessage || 'An unexpected error occurred while loading this page.',
)

useHead({
  title: isNotFound.value ? 'Page not found' : 'Error',
})
</script>

<template>
  <UApp>
    <div class="min-h-screen flex flex-col">
      <SiteHeader />

      <main class="flex-1 flex items-center justify-center px-4 py-20">
        <div class="max-w-lg text-center space-y-6">
          <img
            :src="mascotSrc"
            alt="Purrcy looking surprised"
            width="160"
            height="160"
            class="mx-auto size-36 sm:size-40 object-contain purrcy-mascot-float"
          >

          <div class="space-y-2">
            <UBadge color="warning" variant="subtle" size="md">
              {{ error?.statusCode || 404 }}
            </UBadge>
            <h1 class="text-3xl font-bold tracking-tight text-highlighted">
              {{ heading }}
            </h1>
            <p class="text-muted leading-relaxed">
              {{ description }}
            </p>
          </div>

          <div class="flex flex-wrap items-center justify-center gap-3">
            <UButton to="/" color="primary" size="md" icon="i-lucide-home">
              Back to Home
            </UButton>
            <UButton
              to="/docs/quick-start/host-node"
              color="neutral"
              variant="outline"
              size="md"
              icon="i-lucide-rocket"
            >
              Host Node Quick Start
            </UButton>
            <UButton to="/docs" color="neutral" variant="ghost" size="md">
              Browse Docs
            </UButton>
          </div>
        </div>
      </main>

      <SiteFooter />
    </div>
  </UApp>
</template>
