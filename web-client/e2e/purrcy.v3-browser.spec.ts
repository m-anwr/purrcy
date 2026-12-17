import { expect, test } from '@playwright/test'
import {
  ensureProviderConfigured,
  pairViaDeepLink,
  sendComposerPrompt,
  waitForAssistantReply,
  switchToChatMode,
} from './helpers'

test.describe.serial('Purrcy Browser Automation full-stack E2E suite', () => {
  test.beforeAll(async ({ request }) => {
    await ensureProviderConfigured(request)
  })

  test('task-scoped site approval grants subsequent UI interactions on the same host within the Turn', async ({
    page,
    request,
  }) => {
    await pairViaDeepLink(page, request, 'Browser Site Approval Device')
    await switchToChatMode(page)

    const centerStage = page.locator('[data-stage-layout="center"]')

    await sendComposerPrompt(page, '[BROWSER_SITE_APPROVAL] Click install and copy on docs')

    const approvalCard = centerStage.getByTestId('approval-gate-card')
    await expect(approvalCard).toBeVisible({ timeout: 15_000 })
    await expect(centerStage.getByTestId('approval-tool-name')).toHaveText('browser_click')
    await expect(approvalCard.getByTestId('approval-reject-btn')).toHaveText('Reject')
    await expect(approvalCard.getByTestId('approval-approve-btn')).toHaveText('Approve once')

    const siteApproveBtn = approvalCard.getByTestId('approval-approve-site-btn')
    await expect(siteApproveBtn).toBeVisible()
    await expect(siteApproveBtn).toHaveText('Approve on docs.example.com (this task)')

    // Granting site-scoped approval approves the first click AND auto-approves the second click
    await siteApproveBtn.click()

    await waitForAssistantReply(page, 'Completed both clicks on docs.example.com.')
    await expect(approvalCard).toBeHidden()
  })

  test('two-phase Browser Handoff transitions from waiting to handed_off and resumes cleanly', async ({
    page,
    request,
  }) => {
    await pairViaDeepLink(page, request, 'Browser Handoff Device')
    await switchToChatMode(page)

    const centerStage = page.locator('[data-stage-layout="center"]')

    await sendComposerPrompt(page, '[BROWSER_HANDOFF] Sign in to portal.example.com')

    const approvalCard = centerStage.getByTestId('approval-gate-card')
    await expect(approvalCard).toBeVisible({ timeout: 15_000 })

    // Phase 1 (waiting): reason, redacted URL, remote hint, and Open on workstation / Cancel buttons
    await expect(approvalCard.getByTestId('handoff-reason')).toContainText(
      'Complete SSO sign-in on portal.example.com',
    )
    await expect(approvalCard.getByTestId('handoff-url')).toContainText('portal.example.com')
    await expect(approvalCard.getByTestId('handoff-url')).not.toContainText('secret_tok_99')
    await expect(approvalCard.getByTestId('handoff-remote-hint')).toContainText(
      'Opens on your workstation — or move to background / cancel',
    )

    const openWorkstationBtn = approvalCard.getByTestId('handoff-open-btn')
    await expect(openWorkstationBtn).toHaveText('Open on workstation')
    await expect(approvalCard.getByTestId('handoff-cancel-btn')).toHaveText('Cancel')

    // Phase 2 (handed_off): updates in place with Resume + Cancel
    await openWorkstationBtn.click()

    await expect(approvalCard.getByTestId('handoff-waiting-status')).toHaveText(
      'Waiting in workstation browser…',
    )
    const resumeBtn = approvalCard.getByTestId('handoff-resume-btn')
    await expect(resumeBtn).toBeVisible()
    await expect(resumeBtn).toHaveText('Resume')

    await resumeBtn.click()

    await waitForAssistantReply(page, 'Browser Handoff resumed and completed sign-in.')
    await expect(approvalCard).toBeHidden()
  })

  test('Turn Trace drawer lazily fetches authenticated screenshot preview on expand and opens lightbox', async ({
    page,
    request,
  }) => {
    await pairViaDeepLink(page, request, 'Browser Screenshot Trace Device')
    await switchToChatMode(page)

    const screenshotRequests: Array<{ url: string; authHeader: string | undefined }> = []
    page.on('request', (req) => {
      if (req.url().includes('/api/browser/traces/') && req.url().endsWith('/screenshot')) {
        screenshotRequests.push({
          url: req.url(),
          authHeader: req.headers().authorization,
        })
      }
    })

    await sendComposerPrompt(page, '[BROWSER_SCREENSHOT] Capture dashboard screenshot')
    await waitForAssistantReply(page, 'Captured dashboard screenshot on docs.example.com.')

    // Timeline bubble remains strictly text-only (no inline screenshot thumbnails)
    const assistantBubble = page
      .locator('article[data-role="assistant"]')
      .filter({ hasText: 'Captured dashboard screenshot on docs.example.com.' })
      .last()
    await expect(assistantBubble.locator('img')).toHaveCount(0)

    // Open Turn Trace drawer
    await assistantBubble.getByTestId('timeline-bubble-card').click()
    await assistantBubble.getByTestId('inspect-trace-btn').click()
    const traceDialog = page.getByRole('dialog')
    await expect(traceDialog).toBeVisible({ timeout: 10_000 })

    // Collapsed Tool Run row shows camera badge and redacted browser subtitle without fetching image yet
    const screenshotRowToggle = traceDialog
      .getByTestId('tool-run-toggle')
      .filter({ hasText: 'browser_take_screenshot' })
    await expect(screenshotRowToggle).toBeVisible()
    await expect(screenshotRowToggle.getByTestId('tool-run-screenshot-badge')).toBeVisible()
    await expect(screenshotRowToggle.getByTestId('tool-run-browser-subtitle')).toContainText(
      'docs.example.com',
    )
    expect(screenshotRequests).toHaveLength(0)

    // Expanding row triggers lazy authenticated fetch and renders Blob URL thumbnail
    await screenshotRowToggle.click()

    const thumbImg = traceDialog.getByTestId('tool-run-screenshot-thumb')
    await expect(thumbImg).toBeVisible({ timeout: 10_000 })
    await expect(thumbImg).toHaveAttribute('src', /^blob:/)
    await expect
      .poll(async () => thumbImg.evaluate((el: HTMLImageElement) => el.naturalWidth))
      .toBeGreaterThan(0)

    expect(screenshotRequests).toHaveLength(1)
    expect(screenshotRequests[0]!.authHeader).toMatch(/^Bearer .+/)
    expect(screenshotRequests[0]!.url).not.toContain('token=')

    // Clicking thumbnail opens full-size lightbox and closes cleanly
    await traceDialog.getByTestId('tool-run-screenshot-thumb-btn').click()
    const lightbox = page.getByTestId('image-lightbox')
    await expect(lightbox).toBeVisible()
    await expect(lightbox.locator('img')).toHaveAttribute('src', /^blob:/)

    await lightbox.getByTestId('image-lightbox-close').click()
    await expect(lightbox).toBeHidden()
  })
})
