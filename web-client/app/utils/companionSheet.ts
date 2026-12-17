export const SWIPE_EXPAND_THRESHOLD_PX = 35
export const SWIPE_COLLAPSE_THRESHOLD_PX = 55

export function compactDragOffset(deltaY: number): number {
  if (deltaY >= 0) {
    return 0
  }
  return Math.max(deltaY * 0.4, -36)
}

export function expandedDragOffset(deltaY: number): number {
  if (deltaY <= 0) {
    return 0
  }
  return Math.min(deltaY * 0.65, 140)
}

export function shouldExpandFromSwipe(deltaY: number): boolean {
  return deltaY < -SWIPE_EXPAND_THRESHOLD_PX
}

export function shouldCollapseFromSwipe(deltaY: number): boolean {
  return deltaY > SWIPE_COLLAPSE_THRESHOLD_PX
}
