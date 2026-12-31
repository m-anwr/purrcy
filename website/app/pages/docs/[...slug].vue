<script setup lang="ts">
import type { PageLink } from '@nuxt/ui'

definePageMeta({
  layout: 'docs',
})

const route = useRoute()

const normalizedPath = computed(() => {
  const p = route.path.replace(/\/+$/, '')
  return p || '/docs'
})

const { data: page } = await useAsyncData(`docs-page-${normalizedPath.value}`, () =>
  queryCollection('docs').path(normalizedPath.value).first(),
)

if (!page.value) {
  throw createError({
    statusCode: 404,
    statusMessage: 'Documentation page not found',
    fatal: true,
  })
}

const { data: surround } = await useAsyncData(`docs-surround-${normalizedPath.value}`, () =>
  queryCollectionItemSurroundings('docs', normalizedPath.value, {
    fields: ['description'],
  }),
)

useSeoMeta({
  title: page.value.title,
  description: page.value.description,
})

const communityLinks = computed<PageLink[]>(() => [
  {
    icon: 'i-lucide-external-link',
    label: 'Open app.purrcy.ai',
    to: 'https://app.purrcy.ai',
    target: '_blank',
  },
  {
    icon: 'i-simple-icons-github',
    label: 'View on GitHub',
    to: 'https://github.com/m-anwr/purrcy',
    target: '_blank',
  },
  {
    icon: 'i-lucide-shield-check',
    label: 'Security Policy',
    to: 'https://github.com/m-anwr/purrcy/blob/master/SECURITY.md',
    target: '_blank',
  },
])
</script>

<template>
  <UPage v-if="page">
    <UPageHeader :title="page.title" :description="page.description">
      <template v-if="page.mascot || page.badge" #headline>
        <div class="flex items-center gap-2.5">
          <img
            v-if="page.mascot"
            :src="`/mascot/${page.mascot}.webp`"
            :alt="page.mascotAlt || `Purrcy mascot (${page.mascot})`"
            width="32"
            height="32"
            class="size-8 rounded-lg bg-elevated p-0.5 object-contain"
          >
          <UBadge v-if="page.badge" color="primary" variant="subtle" size="sm">
            {{ page.badge }}
          </UBadge>
        </div>
      </template>
    </UPageHeader>

    <UPageBody>
      <ContentRenderer :value="page" />

      <USeparator v-if="surround?.filter(Boolean).length" class="my-8" />

      <UContentSurround v-if="surround?.filter(Boolean).length" :surround="surround" />
    </UPageBody>

    <template v-if="page.body?.toc?.links?.length" #right>
      <UContentToc :links="page.body.toc.links">
        <template #bottom>
          <USeparator type="dashed" class="my-4" />
          <UPageLinks title="Resources" :links="communityLinks" />
        </template>
      </UContentToc>
    </template>
  </UPage>
</template>
