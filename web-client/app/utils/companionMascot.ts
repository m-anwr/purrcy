import type { MascotState } from '../types/generated/types.gen'

export type CompanionPose = 'success' | 'excited' | 'alert' | 'happy' | 'thinking' | 'working'

export const POSE_URLS: Record<CompanionPose, string> = {
  success: '/mascot/poses/success.svg',
  excited: '/mascot/poses/excited.svg',
  alert: '/mascot/poses/alert.svg',
  happy: '/mascot/poses/happy.svg',
  thinking: '/mascot/poses/thinking.svg',
  working: '/mascot/poses/working.svg',
}

export const AURA_URL = '/mascot/poses/aura.svg'
export const DESK_URL = '/mascot/poses/desk.svg'

export type CompanionMascotState = MascotState | 'idle' | 'petted'

const BASE_POSES: Record<MascotState, CompanionPose> = {
  greeting: 'excited',
  thinking: 'thinking',
  executing: 'working',
  alert: 'alert',
  completed: 'success',
  dozing: 'happy',
  embarrassed: 'alert',
}

/** Pose for the current Mascot State; idle (no active Turn) uses the neutral working pose. */
export function companionPose(state: MascotState | 'idle'): CompanionPose {
  if (state === 'idle') {
    return 'working'
  }
  return BASE_POSES[state]
}

export function poseForMascot(state: MascotState | 'idle', petted: boolean): CompanionPose {
  return petted ? 'happy' : companionPose(state)
}

/** Dozing and embarrassed reuse existing poses with a small overlay. */
export function mascotOverlay(state: MascotState | 'idle', petted: boolean): 'zzz' | 'sweat' | null {
  if (petted) {
    return null
  }
  if (state === 'dozing') {
    return 'zzz'
  }
  if (state === 'embarrassed') {
    return 'sweat'
  }
  return null
}

export function mascotStateLabel(state: MascotState | 'idle'): string {
  switch (state) {
    case 'greeting':
      return 'Ready'
    case 'thinking':
      return 'Thinking…'
    case 'executing':
      return 'Working…'
    case 'alert':
      return 'Needs you'
    case 'completed':
      return 'Done'
    case 'dozing':
    case 'idle':
      return 'Idle'
    case 'embarrassed':
      return 'Oops'
    default:
      return 'Idle'
  }
}
