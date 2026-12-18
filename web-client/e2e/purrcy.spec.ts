import { expect, test } from '@playwright/test'
import {
  HOST_URL,
  listProviders,
  pairViaDeepLink,
  readWorkspaceFile,
  sendComposerPrompt,
  setApprovalTimeout,
  waitForAssistantReply,
  switchToChatMode,
} from './helpers'

test.describe.serial('Purrcy v1 full-stack E2E suite', () => {
  test('pairing code deep link, fragment stripping, Paired Device auth persistence/refresh, and first-run provider setup', async ({
    page,
    request,
  }) => {
    // Serial-suite retries re-enter this test against a Host Node that may already have a provider
    const isFirstRun = !(await listProviders(request)).has_configured_provider

    await pairViaDeepLink(page, request, 'Primary Workstation')
    await switchToChatMode(page)

    // Missing-provider prompt appears on the Floating Status Stage (no separate top banner)
    const stage = page.locator('[data-stage-layout="center"]')
    await expect(stage).toBeVisible()
    if (isFirstRun) {
      await expect(stage.getByTestId('stage-action-btn')).toHaveText('Configure provider')
      await expect(page.locator('footer textarea')).toBeDisabled()
    } else {
      await expect(page.locator('footer textarea')).toBeEnabled()
    }

    // Reload verifies Paired Device auth persists cleanly
    await page.reload()
    await expect(page.getByText('Connected', { exact: true })).toBeVisible()
    if (isFirstRun) {
      await expect(stage.getByTestId('stage-action-btn')).toHaveText('Configure provider')
    }

    // Force an invalid access token in localStorage and reload to verify single-flight refresh
    const refreshResponsePromise = page.waitForResponse(
      (resp) => resp.url().includes('/api/auth/refresh') && resp.status() === 200,
    )
    await page.evaluate((hostUrl) => {
      const raw = localStorage.getItem('purrcy.auth.hosts')
      if (!raw) throw new Error('Expected purrcy.auth.hosts in localStorage')
      const map = JSON.parse(raw) as Record<string, { accessToken: string; expiresAt: number }>
      const entry = map[hostUrl]
      if (!entry) throw new Error(`Missing host entry for ${hostUrl}`)
      entry.accessToken = 'expired.invalid.jwt'
      entry.expiresAt = Date.now() - 60_000
      localStorage.setItem('purrcy.auth.hosts', JSON.stringify(map))
    }, HOST_URL)

    await page.reload()
    await refreshResponsePromise
    await expect(page.getByText('Connected', { exact: true })).toBeVisible()

    // First-run provider setup directly from the Floating Status Stage action button
    if (isFirstRun) {
      await stage.getByTestId('stage-action-btn').click()
      await expect(page.getByRole('heading', { name: 'Models & Providers' })).toBeVisible()

      await page.getByTestId('open-configure-provider-btn').click()
      const modal = page.getByTestId('provider-config-modal')
      await expect(modal).toBeVisible()

      await modal.getByTestId('modal-provider-type-select').selectOption('openai')
      await modal.getByTestId('modal-provider-name-input').fill('OpenAI E2E')
      await modal.getByTestId('modal-provider-key-input').fill('sk-e2e-test-9999')

      await modal.getByTestId('modal-provider-verify-btn').click()
      await expect(modal.getByTestId('modal-provider-feedback')).toContainText('Verified openai')

      await modal.getByTestId('modal-provider-save-btn').click()
      await expect(modal).toBeHidden()

      // Close Settings drawer and verify composer unlocks & missing-provider guard clears
      await page.keyboard.press('Escape')
      await expect(page.locator('footer textarea')).toBeEnabled()
      await expect(stage.getByTestId('stage-action-btn')).toHaveCount(0)
    }
  })

  test('turn submission, status event latency (<100ms local / <250ms CI), 1.2s completed dismissal, and clean timeline', async ({
    page,
    request,
  }) => {
    const latencyCeilingMs = process.env.CI ? 250 : 100

    // Instrument WebSocket status.update receipt -> Floating Status Stage DOM render latency
    await page.addInitScript(() => {
      const receipts: Array<{ text: string; receivedAt: number; renderedAt: number | null }> = []
      ;(window as unknown as Record<string, unknown>).__E2E_STATUS_LATENCIES__ = receipts

      const OriginalWebSocket = window.WebSocket
      class InstrumentedWebSocket extends OriginalWebSocket {
        constructor(url: string | URL, protocols?: string | string[]) {
          super(url, protocols)
          this.addEventListener('message', (ev) => {
            try {
              const data = JSON.parse(String(ev.data)) as { type?: string; stage_text?: string }
              if (data.type === 'status.update' && typeof data.stage_text === 'string') {
                receipts.push({
                  text: data.stage_text,
                  receivedAt: performance.now(),
                  renderedAt: null,
                })
              }
            } catch {
              // ignore non-JSON frames
            }
          })
        }
      }
      window.WebSocket = InstrumentedWebSocket

      const checkPending = () => {
        const stageEl = document.querySelector('[data-stage-layout]')
        if (!stageEl) return
        const currentText = stageEl.textContent ?? ''
        const now = performance.now()
        for (const item of receipts) {
          if (item.renderedAt === null && currentText.includes(item.text)) {
            item.renderedAt = now
          }
        }
      }

      const observer = new MutationObserver(checkPending)
      window.addEventListener('DOMContentLoaded', () => {
        observer.observe(document.body, {
          subtree: true,
          childList: true,
          characterData: true,
          attributes: true,
        })
      })
    })

    await pairViaDeepLink(page, request, 'Latency & Timeline Device')
    await switchToChatMode(page)

    const stage = page.locator('[data-stage-layout="center"]')
    await sendComposerPrompt(page, 'Hello Purrcy [DELAY_MS=250]')

    // Floating Status Stage should appear during Turn, show Completed, then auto-dismiss after ~1.2s
    await expect(stage).toBeVisible()
    await waitForAssistantReply(page, 'Purrcy E2E response: Hello Purrcy [DELAY_MS=250]')
    await expect(stage.locator('img[alt="Purrcy completed"]').first()).toBeVisible()

    const completedSeenAt = Date.now()
    await expect(stage).toBeHidden({ timeout: 4_000 })
    const dismissElapsedMs = Date.now() - completedSeenAt
    expect(dismissElapsedMs).toBeGreaterThanOrEqual(800)

    // Verify emit/receipt-to-render latency meets target
    const latencies = await page.evaluate(() => {
      const items = (
        window as unknown as Record<
          string,
          Array<{ text: string; receivedAt: number; renderedAt: number | null }>
        >
      ).__E2E_STATUS_LATENCIES__
      return (items ?? [])
        .filter((i) => i.renderedAt !== null)
        .map((i) => ({ text: i.text, deltaMs: (i.renderedAt as number) - i.receivedAt }))
    })
    expect(latencies.length).toBeGreaterThan(0)
    for (const sample of latencies) {
      expect(sample.deltaMs).toBeLessThan(latencyCeilingMs)
    }

    // Verify clean historical Timeline bubbles: no mascot images or approval/tool clutter inside bubbles
    const userBubbles = page.locator('article[data-role="user"] [data-testid="timeline-bubble-card"]')
    const assistantBubbles = page.locator(
      'article[data-role="assistant"] [data-testid="timeline-bubble-card"]',
    )
    await expect(userBubbles.last()).toContainText('Hello Purrcy')
    await expect(assistantBubbles.last()).toContainText('Purrcy E2E response:')
    await expect(assistantBubbles.last().locator('img')).toHaveCount(0)
    await expect(assistantBubbles.last().getByTestId('approval-gate-card')).toHaveCount(0)
  })

  test('inline Approval Gate approve, reject (graceful continuation), and expiry flows', async ({
    page,
    request,
  }) => {
    await pairViaDeepLink(page, request, 'Approval Gate Device')
    await switchToChatMode(page)

    const stage = page.locator('[data-stage-layout="center"]')

    // 1. Approve flow: file_write writes to isolated workspace only after Approve
    await sendComposerPrompt(page, '[APPROVE_WRITE] write approved note')
    const approvalCard = stage.getByTestId('approval-gate-card')
    await expect(approvalCard).toBeVisible()
    await expect(stage.getByTestId('approval-tool-name')).toHaveText('file_write')
    await expect(stage.locator('img[alt="Purrcy alert"]').first()).toBeVisible()

    // File must not exist before approval
    const beforeApprove = await readWorkspaceFile(request, 'e2e-approved.txt')
    expect(beforeApprove.exists).toBe(false)

    await approvalCard.getByTestId('approval-approve-btn').click()
    await waitForAssistantReply(page, 'File written and verified after your approval.')

    const afterApprove = await readWorkspaceFile(request, 'e2e-approved.txt')
    expect(afterApprove.exists).toBe(true)
    expect(afterApprove.content).toContain('Approved via Playwright E2E')

    // 2. Reject flow: shell_run rejected -> graceful assistant continuation
    await sendComposerPrompt(page, '[REJECT_SHELL] run forbidden shell command')
    await expect(approvalCard).toBeVisible()
    await expect(stage.getByTestId('approval-tool-name')).toHaveText('shell_run')

    await approvalCard.getByTestId('approval-reject-btn').click()
    await waitForAssistantReply(
      page,
      'Understood — I skipped that command after you rejected the Approval Gate.',
    )

    // 3. Expiry flow: shorten approval timeout, let it expire, verify no file written
    await setApprovalTimeout(request, 0.8)
    try {
      await sendComposerPrompt(page, '[EXPIRE_WRITE] write expiring file')
      await expect(approvalCard).toBeVisible()
      await waitForAssistantReply(
        page,
        'The Approval Gate timed out, so I did not modify any files.',
      )
      const afterExpire = await readWorkspaceFile(request, 'e2e-expired.txt')
      expect(afterExpire.exists).toBe(false)
    } finally {
      await setApprovalTimeout(request, 300)
    }
  })

  test('Turn Trace and memory_trace debug drawer inspection', async ({ page, request }) => {
    await pairViaDeepLink(page, request, 'Trace Inspector Device')
    await switchToChatMode(page)

    // Trigger a Turn that extracts a Tier 2 Memory Entry, then a follow-up that retrieves it
    await sendComposerPrompt(page, '[MEMORY_TURN] I love using Neovim on Linux.')
    await waitForAssistantReply(page, 'I will remember that you prefer Neovim on Linux.')

    await sendComposerPrompt(page, 'Tell me about Neovim on Linux')
    await waitForAssistantReply(page, 'Purrcy E2E response: Tell me about Neovim on Linux')

    // Inspect the earlier approved-tool Turn Trace to verify Tool Runs expand cleanly
    const toolArticle = page
      .locator('article[data-role="assistant"]')
      .filter({ hasText: 'File written and verified after your approval.' })
      .last()
    await toolArticle.getByTestId('timeline-bubble-card').click()
    await toolArticle.getByTestId('inspect-trace-btn').click()

    const traceDialog = page.getByRole('dialog')
    await expect(traceDialog).toBeVisible()
    await expect(traceDialog).toContainText('openai/gpt-4o-mini')
    await expect(traceDialog).toContainText('file_write')

    await traceDialog.getByTestId('tool-run-toggle').first().click()
    await expect(traceDialog.getByTestId('tool-run-details').first()).toContainText(
      'e2e-approved.txt',
    )

    await page.keyboard.press('Escape')
    await expect(traceDialog).toBeHidden()

    // Inspect the follow-up Turn Trace to verify memory_trace (Tier 1 + retrieved Memory Entry)
    const memoryFollowupArticle = page
      .locator('article[data-role="assistant"]')
      .filter({ hasText: 'Purrcy E2E response: Tell me about Neovim on Linux' })
      .last()
    await memoryFollowupArticle.getByTestId('timeline-bubble-card').click()
    await memoryFollowupArticle.getByTestId('inspect-trace-btn').click()

    await expect(traceDialog).toBeVisible()
    const memorySection = traceDialog.getByTestId('memory-trace-section')
    await expect(memorySection).toBeVisible()
    await expect(memorySection.getByTestId('retrieved-memory-item').first()).toContainText(
      'User prefers Neovim on Linux.',
    )
  })

  test('per-device Floating Status Stage layout vs Host Node-synced Settings across reloads and devices', async ({
    browser,
    page,
    request,
  }) => {
    await pairViaDeepLink(page, request, 'Settings Device A')
    await switchToChatMode(page)

    // Open Settings on Device A
    await page.getByRole('button', { name: 'Settings', exact: true }).click()

    // 1. Change per-device Floating Status Stage layout to Companion Shelf Dock
    await page.getByRole('radio', { name: /Companion Shelf Dock/i }).click()
    await expect(page.locator('[data-stage-layout="dock"]')).toHaveCount(1)

    // 2. Change Host Node-synced active chat model to openai/gpt-4.1
    await page.getByTestId('chat-model-select-trigger').click()
    await page
      .getByTestId('chat-model-select-dropdown')
      .getByRole('option', { name: /gpt-4\.1/ })
      .click()
    await page.getByTestId('save-model-settings').click()
    await expect(page.getByText('Model routing saved.')).toBeVisible()

    // Reload Device A: both per-device layout and Host Node-synced model must persist
    await page.reload()
    await expect(page.getByText('Connected', { exact: true })).toBeVisible()
    await expect(page.locator('[data-stage-layout="dock"]')).toHaveCount(1)
    await page.getByRole('button', { name: 'Settings', exact: true }).click()
    await expect(page.getByTestId('chat-model-select-trigger')).toContainText('gpt-4.1')
    await page.keyboard.press('Escape')

    // Open a second isolated browser context (Device B) paired to the same Host Node
    const secondContext = await browser.newContext()
    try {
      const deviceB = await secondContext.newPage()
      await pairViaDeepLink(deviceB, request, 'Settings Device B')
      await switchToChatMode(deviceB)

      // Device B must keep the default Peeking Center Stage (per-device localStorage isolation)
      await expect(deviceB.locator('[data-stage-layout="center"]')).toHaveCount(1)

      // Device B must see the Host Node-synced provider & active chat model (openai/gpt-4.1)
      await deviceB.getByRole('button', { name: 'Settings', exact: true }).click()
      await expect(
        deviceB
          .locator('[data-testid^="provider-card-"]')
          .getByText('OpenAI E2E', { exact: true }),
      ).toBeVisible()
      await expect(deviceB.getByTestId('chat-model-select-trigger')).toContainText('gpt-4.1')
    } finally {
      await secondContext.close()
    }
  })

  test('real WebSocket network-cut recovery with compressed watchdog, composer restore, and duplicate-free smart Retry', async ({
    page,
    request,
  }) => {
    // Inject compressed test-only watchdog timers via Playwright init script
    await page.addInitScript(() => {
      ;(
        window as unknown as {
          __PURRCY_WATCHDOG_MS__?: {
            pingIntervalMs: number
            watchdogSoftMs: number
            watchdogHardMs: number
          }
        }
      ).__PURRCY_WATCHDOG_MS__ = {
        pingIntervalMs: 80,
        watchdogSoftMs: 180,
        watchdogHardMs: 420,
      }
    })

    // Intercept the real /ws/agent socket: forward prompt.send to the Host Node on connection #1
    // so the Host Node processes it while server->client frames are blackholed, then let connection #2
    // reconcile via after_seq replay + client_msg_id dedup without creating duplicate bubbles.
    let wsConnectionCount = 0
    await page.routeWebSocket(/\/ws\/agent$/, (ws) => {
      wsConnectionCount += 1
      const currentConn = wsConnectionCount
      const server = ws.connectToServer()
      let blackholed = false

      ws.onMessage((raw) => {
        if (currentConn === 1) {
          try {
            const parsed = JSON.parse(String(raw)) as { type?: string }
            if (parsed.type === 'prompt.send') {
              blackholed = true
              server.send(raw)
              return
            }
            if (blackholed && parsed.type === 'ping') {
              return
            }
          } catch {
            // fall through
          }
        }
        server.send(raw)
      })

      server.onMessage((raw) => {
        if (!blackholed) {
          ws.send(raw)
        }
      })
    })

    await pairViaDeepLink(page, request, 'Resilience Device')
    await switchToChatMode(page)

    const uniquePrompt = 'Recover this network-cut prompt cleanly'
    await sendComposerPrompt(page, uniquePrompt)

    // Watchdog hard timeout triggers Embarrassed mascot state, Retry button, and restores draft
    const stage = page.locator('[data-stage-layout="center"]')
    await expect(stage).toBeVisible()
    await expect(stage.locator('img[alt="Purrcy embarrassed"]').first()).toBeVisible({
      timeout: 5_000,
    })
    await expect(stage.getByTestId('stage-retry-btn')).toBeVisible()
    await expect(page.locator('footer textarea')).toHaveValue(uniquePrompt)

    // Click Retry -> reconnects on connection #2, reconciles via seq replay, and delivers exactly once
    await stage.getByTestId('stage-retry-btn').click()
    await waitForAssistantReply(page, `Purrcy E2E response: ${uniquePrompt}`)

    // Composer draft is cleared and there are zero duplicate bubbles
    await expect(page.locator('footer textarea')).toHaveValue('')
    await expect(
      page
        .locator('article[data-role="user"] [data-testid="timeline-bubble-card"]')
        .filter({ hasText: uniquePrompt }),
    ).toHaveCount(1)
    await expect(
      page
        .locator('article[data-role="assistant"] [data-testid="timeline-bubble-card"]')
        .filter({ hasText: `Purrcy E2E response: ${uniquePrompt}` }),
    ).toHaveCount(1)
  })
})
