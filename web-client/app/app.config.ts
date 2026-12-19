export default defineAppConfig({
  ui: {
    colors: {
      primary: 'emerald',
      neutral: 'slate',
      warning: 'amber',
      error: 'rose',
    },
    prose: {
      code: {
        // ProseCode is inline-block, so its shrink-to-fit width is the full
        // unbroken code string; cap it and wrap instead of overflowing bubbles.
        base: 'max-w-full break-words',
      },
    },
  },
})
