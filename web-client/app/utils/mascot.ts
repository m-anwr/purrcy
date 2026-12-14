import type { MascotState } from '../types/generated/types.gen'

export const MASCOT_POOLS: Record<MascotState, readonly string[]> = {
  greeting: [
    '/mascot/greeting.webp',
    '/mascot/greeting-sparkle.webp',
    '/mascot/greeting-happy.webp',
  ],
  thinking: [
    '/mascot/thinking.webp',
    '/mascot/thinking-reading.webp',
    '/mascot/thinking-curious.webp',
  ],
  executing: ['/mascot/executing.webp', '/mascot/executing-notes.webp'],
  alert: ['/mascot/alert.webp', '/mascot/alert-bell.webp'],
  completed: ['/mascot/completed.webp', '/mascot/completed-cheer.webp'],
  dozing: ['/mascot/dozing.webp', '/mascot/dozing-tired.webp'],
  embarrassed: ['/mascot/embarrassed.webp', '/mascot/embarrassed-shocked.webp'],
}

export const ALL_MASCOT_ASSETS: readonly string[] = Object.values(MASCOT_POOLS).flat()

let preloaded = false

/**
 * Preload all local WebP mascot sprites so state transitions never trigger network fetches.
 */
export function preloadMascotAssets(): void {
  if (preloaded || typeof Image === 'undefined') {
    return
  }
  preloaded = true
  for (const url of ALL_MASCOT_ASSETS) {
    const img = new Image()
    img.decoding = 'async'
    img.src = url
  }
}

/**
 * Selects frames from each Mascot State's local sprite pool without repeating the
 * immediately previous frame across Turns.
 */
export class MascotFramePicker {
  private readonly lastIndexByState = new Map<MascotState, number>()
  private readonly randomFn: () => number

  constructor(randomFn: () => number = Math.random) {
    this.randomFn = randomFn
  }

  pick(state: MascotState): string {
    const pool = MASCOT_POOLS[state]
    if (pool.length <= 1) {
      return pool[0] ?? '/mascot/greeting.webp'
    }

    const lastIndex = this.lastIndexByState.get(state)
    let nextIndex: number
    if (lastIndex === undefined) {
      nextIndex = 0
    } else {
      const candidates: number[] = []
      for (let i = 0; i < pool.length; i++) {
        if (i !== lastIndex) {
          candidates.push(i)
        }
      }
      const chosen = Math.floor(this.randomFn() * candidates.length)
      nextIndex = candidates[Math.min(chosen, candidates.length - 1)] ?? 0
    }

    this.lastIndexByState.set(state, nextIndex)
    return pool[nextIndex] ?? pool[0]!
  }
}
