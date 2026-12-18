import { expect, test } from '@playwright/test'
import {
  ensureProviderConfigured,
  pairViaDeepLink,
  readWorkspaceFile,
  releaseGate,
  sendComposerPrompt,
  waitForAssistantReply,
  switchToChatMode,
} from './helpers'

test.describe.serial('Purrcy Background Tasks full-stack E2E suite', () => {
  test.beforeAll(async ({ request }) => {
    await ensureProviderConfigured(request)
  })

  test('spawning a Shell Task, continuing foreground chat with pill/+1 bg indicator, and receiving reactive follow-up on completion', async ({
    page,
    request,
  }) => {
    await pairViaDeepLink(page, request, 'BG Shell Device')
    await switchToChatMode(page)

    const centerStage = page.locator('[data-stage-layout="center"]')
    const pillStage = page.locator('[data-stage-layout="pill"]')

    // Trigger Shell Task spawn -> clears upfront Approval Gate before launch
    await sendComposerPrompt(page, '[BG_SHELL_SPAWN:gate=e2e-shell-1,title=Run E2E shell job]')
    const approvalCard = centerStage.getByTestId('approval-gate-card')
    await expect(approvalCard).toBeVisible()
    await expect(centerStage.getByTestId('approval-tool-name')).toHaveText('background_shell_spawn')
    await approvalCard.getByTestId('approval-approve-btn').click()

    await waitForAssistantReply(page, 'Started background shell task: Run E2E shell job.')

    // Foreground is idle while Shell Task runs -> mascot stage remains visible in compact pill layout
    await expect(pillStage).toBeVisible()
    await expect(pillStage.getByTestId('background-tray-toggle')).toContainText('Run E2E shell job')
    await expect(pillStage.locator('img[alt="Purrcy executing"]').first()).toBeVisible()
    await expect(page.locator('footer textarea')).toBeEnabled()

    // Continue foreground conversation while the Shell Task is running -> stage shows +1 bg badge
    await sendComposerPrompt(page, '[GATE=e2e-fg-shell] Chatting while shell job runs')
    await expect(centerStage).toBeVisible()
    await expect(centerStage.getByTestId('background-count-badge')).toHaveText('+1 bg')

    await releaseGate(request, 'e2e-fg-shell')
    await waitForAssistantReply(
      page,
      'Purrcy E2E response: [GATE=e2e-fg-shell] Chatting while shell job runs',
    )

    // After foreground Turn completes, stage returns to compact pill for the still-running Shell Task
    await expect(pillStage).toBeVisible()
    await expect(pillStage.getByTestId('background-tray-toggle')).toContainText('Run E2E shell job')

    // Release Shell Task -> automatic reactive follow-up Turn arrives on the Timeline
    await releaseGate(request, 'e2e-shell-1')
    await waitForAssistantReply(page, 'Background task update — Run E2E shell job:')
    await waitForAssistantReply(page, 'Shell output: completed Run E2E shell job')
  })

  test('expanding Floating Status Stage to inspect running Background Task progress/trace and cancelling it independently', async ({
    page,
    request,
  }) => {
    await pairViaDeepLink(page, request, 'BG Inspect Cancel Device')
    await switchToChatMode(page)

    const centerStage = page.locator('[data-stage-layout="center"]')
    const pillStage = page.locator('[data-stage-layout="pill"]')

    // Spawn a gated Shell Task and approve upfront
    await sendComposerPrompt(
      page,
      '[BG_SHELL_SPAWN:gate=e2e-shell-cancel,title=Long build to cancel]',
    )
    const approvalCard = centerStage.getByTestId('approval-gate-card')
    await expect(approvalCard).toBeVisible()
    await approvalCard.getByTestId('approval-approve-btn').click()
    await waitForAssistantReply(page, 'Started background shell task: Long build to cancel.')

    // Expand inline tray from the pill stage and verify live progress preview
    await expect(pillStage).toBeVisible()
    await pillStage.getByTestId('background-tray-toggle').click()

    const tray = pillStage.getByTestId('background-task-tray')
    await expect(tray).toBeVisible()
    const taskItem = tray
      .getByTestId('background-task-item')
      .filter({ hasText: 'Long build to cancel' })
    await expect(taskItem).toBeVisible()
    await expect(taskItem.getByTestId('background-task-kind')).toHaveText('shell')
    await expect(taskItem.getByTestId('background-task-preview')).toContainText(
      'Shell progress: running Long build to cancel',
    )

    // Open Background Task Trace drawer and verify persisted live trace details
    await taskItem.getByTestId('background-task-trace-btn').click()
    const traceDialog = page.getByRole('dialog')
    await expect(traceDialog).toBeVisible()
    await expect(traceDialog).toContainText('Long build to cancel')
    await expect(traceDialog).toContainText('running')
    await expect(traceDialog).toContainText('Shell progress: running Long build to cancel')
    await page.keyboard.press('Escape')
    await expect(traceDialog).toBeHidden()

    // Collapse pill tray so we can also verify opening the tray from the +1 bg badge during a Turn
    await pillStage.getByTestId('background-tray-toggle').click()
    await expect(tray).toBeHidden()

    // Start an active foreground Turn, then cancel the Background Task independently via +1 bg tray
    await sendComposerPrompt(page, '[GATE=e2e-fg-keepalive] Foreground must survive bg cancel')
    await expect(centerStage).toBeVisible()
    const bgBadge = centerStage.getByTestId('background-count-badge')
    await expect(bgBadge).toHaveText('+1 bg')

    await bgBadge.click()
    const centerTray = centerStage.getByTestId('background-task-tray')
    await expect(centerTray).toBeVisible()
    const cancelBtn = centerTray
      .getByTestId('background-task-item')
      .filter({ hasText: 'Long build to cancel' })
      .getByTestId('background-task-cancel-btn')
    await cancelBtn.click()

    // Background task disappears while the active foreground Turn remains running
    await expect(bgBadge).toHaveCount(0)
    await expect(page.locator('footer textarea')).toBeDisabled()

    // Release foreground Turn -> completes cleanly unaffected by background cancellation
    await releaseGate(request, 'e2e-fg-keepalive')
    await waitForAssistantReply(
      page,
      'Purrcy E2E response: [GATE=e2e-fg-keepalive] Foreground must survive bg cancel',
    )
  })

  test('Agent Task pauses mid-flight on a labeled Approval Gate, approves in Floating Status Stage, and posts synthesized Timeline follow-up', async ({
    page,
    request,
  }) => {
    await pairViaDeepLink(page, request, 'BG Agent Approval Device')
    await switchToChatMode(page)

    const pillStage = page.locator('[data-stage-layout="pill"]')

    await sendComposerPrompt(page, '[BG_AGENT_APPROVAL:title=Audit config writer]')
    await waitForAssistantReply(
      page,
      "Started Audit config writer in the background. I'll message you when it's done.",
    )

    // Agent Task pauses mid-flight on file_write -> labeled Approval Gate appears in pill stage
    await expect(pillStage).toBeVisible()
    await expect(pillStage.locator('img[alt="Purrcy alert"]').first()).toBeVisible()
    await expect(pillStage.getByTestId('approval-task-title')).toHaveText('Audit config writer')
    await expect(pillStage.getByTestId('approval-tool-name')).toHaveText('file_write')

    // File must not exist before approving the background gate
    const beforeApprove = await readWorkspaceFile(request, 'bg-agent-approved.txt')
    expect(beforeApprove.exists).toBe(false)

    // Approve directly in the Floating Status Stage
    await pillStage.getByTestId('approval-approve-btn').click()

    // Agent Task finishes and triggers synthesized reactive follow-up on the Timeline
    await waitForAssistantReply(page, 'Background task update — Audit config writer:')
    await waitForAssistantReply(page, "Agent Task 'Audit config writer' wrote bg-agent-approved.txt")

    const afterApprove = await readWorkspaceFile(request, 'bg-agent-approved.txt')
    expect(afterApprove.exists).toBe(true)
    expect(afterApprove.content).toContain('Written by background Agent Task')
  })

  test('coalescing multiple Background Task completions behind an active foreground Turn into one reactive follow-up', async ({
    page,
    request,
  }) => {
    await pairViaDeepLink(page, request, 'BG Coalesce Device')
    await switchToChatMode(page)

    const centerStage = page.locator('[data-stage-layout="center"]')
    const pillStage = page.locator('[data-stage-layout="pill"]')

    // Spawn two gated Agent Tasks in parallel
    await sendComposerPrompt(page, '[BG_COALESCE_SPAWN]')
    await waitForAssistantReply(
      page,
      "Started Coalesce Task Alpha and Coalesce Task Beta in the background. "
        + "I'll message you when they're done.",
    )

    await expect(pillStage).toBeVisible()
    await expect(pillStage.getByTestId('background-tray-toggle')).toContainText(
      '2 background tasks',
    )

    // Hold a foreground Turn active while both background tasks finish
    await sendComposerPrompt(page, '[GATE=e2e-fg-coalesce] Hold foreground while tasks finish')
    await expect(centerStage).toBeVisible()
    const bgBadge = centerStage.getByTestId('background-count-badge')
    await expect(bgBadge).toHaveText('+2 bg')

    await releaseGate(request, 'coalesce-alpha')
    await releaseGate(request, 'coalesce-beta')

    // Wait for both tasks to finish in the background while foreground Turn is still held
    await expect(bgBadge).toHaveCount(0)
    await expect(
      page
        .locator('article[data-role="assistant"] [data-testid="timeline-bubble-card"]')
        .filter({ hasText: 'Background task update —' })
        .filter({ hasText: 'Coalesce Task Alpha' }),
    ).toHaveCount(0)

    // Release foreground Turn -> foreground finishes first, then one coalesced follow-up covers both
    await releaseGate(request, 'e2e-fg-coalesce')
    await waitForAssistantReply(
      page,
      'Purrcy E2E response: [GATE=e2e-fg-coalesce] Hold foreground while tasks finish',
    )

    const coalescedBubble = page
      .locator('article[data-role="assistant"] [data-testid="timeline-bubble-card"]')
      .filter({ hasText: 'Background task update —' })
      .filter({ hasText: 'Coalesce Task Alpha' })
      .filter({ hasText: 'Coalesce Task Beta' })
    await expect(coalescedBubble).toHaveCount(1, { timeout: 15_000 })
  })

  test('Move to background hides once streaming starts, promotes active foreground Turn, unlocks composer for concurrent chat, and posts final completion', async ({
    page,
    request,
  }) => {
    await pairViaDeepLink(page, request, 'BG Promote Device')
    await switchToChatMode(page)

    const centerStage = page.locator('[data-stage-layout="center"]')
    const pillStage = page.locator('[data-stage-layout="pill"]')

    // 1. Confirm Move to background hides once token.delta streaming begins
    await sendComposerPrompt(page, '[STREAM_GATED:gate=e2e-stream-hide] Verify streaming hides button')
    await expect(
      page
        .locator('article[data-role="assistant"] [data-testid="timeline-bubble-card"]')
        .filter({ hasText: 'Streaming started...' })
        .last(),
    ).toBeVisible({ timeout: 10_000 })
    await expect(page.getByTestId('move-to-background-btn')).toHaveCount(0)

    await releaseGate(request, 'e2e-stream-hide')
    await waitForAssistantReply(page, 'Streaming started... and finished cleanly.')

    // 2. Click Move to background during active foreground Turn (before streaming starts)
    await sendComposerPrompt(page, '[PROMOTE_GATED:gate=e2e-promote-1] Deep background research')
    await expect(centerStage).toBeVisible()
    const moveBtn = centerStage.getByTestId('move-to-background-btn')
    await expect(moveBtn).toBeVisible()
    await moveBtn.click()

    // Synthetic Timeline acknowledgement appears and composer unlocks immediately
    await waitForAssistantReply(page, 'to the background — I\'ll follow up here once it\'s done.')
    await expect(page.locator('footer textarea')).toBeEnabled()

    // Promoted task remains visible in the compact pill layout
    await expect(pillStage).toBeVisible()

    // Chat concurrently while the promoted task is still running
    await sendComposerPrompt(page, 'Quick concurrent chat after moving to background')
    await waitForAssistantReply(
      page,
      'Purrcy E2E response: Quick concurrent chat after moving to background',
    )

    // Release promoted task -> final completion arrives automatically on the Timeline
    await releaseGate(request, 'e2e-promote-1')
    await waitForAssistantReply(page, 'Promoted background task finished with full findings.')
  })
})
