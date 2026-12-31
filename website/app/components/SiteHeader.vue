<script setup lang="ts">
import type { ContentNavigationItem } from '@nuxt/content'
import type { NavigationMenuItem } from '@nuxt/ui'

const route = useRoute()
const navigation = inject<Ref<ContentNavigationItem[] | null>>('navigation', ref(null))

const items = computed<NavigationMenuItem[]>(() => [
  {
    label: 'Quick Starts',
    to: '/docs/quick-start/linux',
    active: route.path.startsWith('/docs/quick-start'),
  },
  {
    label: 'Docs',
    to: '/docs',
    active: route.path === '/docs' || (route.path.startsWith('/docs/') && !route.path.startsWith('/docs/quick-start')),
  },
  {
    label: 'Web App',
    to: 'https://app.purrcy.ai',
    target: '_blank',
  },
])

const docsNav = computed(() => {
  const root = navigation.value
  if (!root?.length) return []
  if (root.length === 1 && root[0]?.path === '/docs' && root[0].children?.length) {
    return root[0].children
  }
  return root
})
</script>

<template>
  <UHeader
    to="/"
    :ui="{
      root: 'bg-[var(--purrcy-surface-warm)]/85 backdrop-blur border-b border-default/70',
    }"
  >
    <template #title>
      <span class="inline-flex items-center gap-2.5 font-semibold tracking-tight">
        <img
          src="/icons/app-icon-64.png"
          alt="Purrcy"
          width="28"
          height="28"
          class="rounded-lg shadow-xs"
        >
        <span class="text-lg">Purrcy</span>
      </span>
    </template>

    <UNavigationMenu :items="items" variant="link" />

    <template #right>
      <UColorModeButton />

      <UButton
        to="https://github.com/m-anwr/purrcy"
        target="_blank"
        icon="i-simple-icons-github"
        aria-label="Purrcy on GitHub"
        color="neutral"
        variant="ghost"
      />

      <UButton
        to="https://app.purrcy.ai"
        target="_blank"
        color="primary"
        variant="soft"
        size="sm"
        class="hidden sm:inline-flex"
        trailing-icon="i-lucide-arrow-up-right"
      >
        Open App
      </UButton>
    </template>

    <template #body>
      <div class="space-y-4 py-2">
        <UNavigationMenu :items="items" orientation="vertical" class="-mx-2.5" />

        <template v-if="docsNav.length">
          <USeparator />
          <p class="text-xs font-semibold uppercase tracking-wider text-muted px-1">
            Documentation
          </p>
          <UContentNavigation :navigation="docsNav" highlight />
        </template>
      </div>
    </template>
  </UHeader>
</template>
