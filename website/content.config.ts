import { defineCollection, defineContentConfig, z } from '@nuxt/content'

export default defineContentConfig({
  collections: {
    docs: defineCollection({
      type: 'page',
      source: {
        include: 'docs/**',
      },
      schema: z.object({
        title: z.string(),
        description: z.string().optional(),
        badge: z.string().optional(),
        mascot: z.string().optional(),
        mascotAlt: z.string().optional(),
        navigation: z
          .union([
            z.boolean(),
            z.object({
              title: z.string().optional(),
              icon: z.string().optional(),
              badge: z.string().optional(),
            }),
          ])
          .optional(),
      }),
    }),
  },
})
