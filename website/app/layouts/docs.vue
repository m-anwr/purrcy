<script setup lang="ts">
import type { ContentNavigationItem } from '@nuxt/content'

const navigation = inject<Ref<ContentNavigationItem[] | null>>('navigation', ref(null))

const sidebarNavigation = computed<ContentNavigationItem[]>(() => {
  const root = navigation.value
  if (!root?.length) return []
  if (root.length === 1 && root[0]?.path === '/docs' && root[0].children?.length) {
    return root[0].children
  }
  return root
})
</script>

<template>
  <UContainer>
    <UPage>
      <template #left>
        <UPageAside>
          <div class="space-y-6">
            <UContentNavigation :navigation="sidebarNavigation" highlight />

            <div class="rounded-2xl border border-default/80 bg-elevated/50 p-4 space-y-2.5">
              <div class="flex items-center gap-2.5">
                <img
                  src="/mascot/thinking-reading.webp"
                  alt="Purrcy reading documentation"
                  width="40"
                  height="40"
                  class="size-10 rounded-lg bg-default p-0.5 ring-1 ring-default object-contain"
                >
                <div>
                  <p class="text-xs font-semibold text-highlighted">Need the Web App?</p>
                  <p class="text-xs text-muted">Pair directly from your browser</p>
                </div>
              </div>
              <UButton
                to="https://app.purrcy.ai"
                target="_blank"
                color="primary"
                variant="soft"
                size="xs"
                block
                trailing-icon="i-lucide-arrow-up-right"
              >
                Open app.purrcy.ai
              </UButton>
            </div>
          </div>
        </UPageAside>
      </template>

      <slot />
    </UPage>
  </UContainer>
</template>
