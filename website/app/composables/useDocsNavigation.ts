import type { ContentNavigationItem } from '@nuxt/content'

export function useDocsNavigation() {
  const navigation = inject<Ref<ContentNavigationItem[] | null>>('navigation', ref(null))

  return computed<ContentNavigationItem[]>(() => {
    const root = navigation.value
    if (!root?.length) return []
    if (root.length === 1 && root[0]?.path === '/docs' && root[0].children?.length) {
      return root[0].children
    }
    return root
  })
}
