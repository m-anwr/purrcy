import { expect, type APIRequestContext, type Page } from '@playwright/test'

export const HOST_PORT = Number(process.env.PURRCY_E2E_HOST_PORT || 18787)
export const HOST_URL = `http://127.0.0.1:${HOST_PORT}`

export async function requestPairingCode(request: APIRequestContext): Promise<string> {
  const resp = await request.post(`${HOST_URL}/_e2e/pair-code`)
  expect(resp.ok()).toBeTruthy()
  const body = (await resp.json()) as { code: string }
  expect(body.code).toBeTruthy()
  return body.code
}

export async function setApprovalTimeout(
  request: APIRequestContext,
  seconds: number,
): Promise<void> {
  const resp = await request.post(`${HOST_URL}/_e2e/approval-timeout`, {
    data: { seconds },
  })
  expect(resp.ok()).toBeTruthy()
}

export async function readWorkspaceFile(
  request: APIRequestContext,
  filePath: string,
): Promise<{ exists: boolean; content: string | null }> {
  const resp = await request.get(`${HOST_URL}/_e2e/workspace-file`, {
    params: { path: filePath },
  })
  expect(resp.ok()).toBeTruthy()
  return (await resp.json()) as { exists: boolean; content: string | null }
}

export async function releaseGate(request: APIRequestContext, name: string): Promise<void> {
  const resp = await request.post(`${HOST_URL}/_e2e/gate/${encodeURIComponent(name)}`)
  expect(resp.ok()).toBeTruthy()
}

async function bootstrapHeaders(request: APIRequestContext): Promise<Record<string, string>> {
  const code = await requestPairingCode(request)
  const pairResp = await request.post(`${HOST_URL}/api/auth/pair`, {
    data: { code, device_name: 'E2E Bootstrap Device' },
  })
  expect(pairResp.ok()).toBeTruthy()
  const { access_token: token } = (await pairResp.json()) as { access_token: string }
  return { Authorization: `Bearer ${token}` }
}

export async function listProviders(
  request: APIRequestContext,
): Promise<{ providers: Array<{ id: string; name: string }>; has_configured_provider: boolean }> {
  const headers = await bootstrapHeaders(request)
  const listResp = await request.get(`${HOST_URL}/api/providers`, { headers })
  expect(listResp.ok()).toBeTruthy()
  return (await listResp.json()) as {
    providers: Array<{ id: string; name: string }>
    has_configured_provider: boolean
  }
}

export async function ensureProviderConfigured(request: APIRequestContext): Promise<void> {
  const headers = await bootstrapHeaders(request)
  const listResp = await request.get(`${HOST_URL}/api/providers`, { headers })
  expect(listResp.ok()).toBeTruthy()
  const listing = (await listResp.json()) as {
    providers: Array<{ id: string }>
    has_configured_provider: boolean
  }
  if (listing.has_configured_provider) {
    return
  }

  const createResp = await request.post(`${HOST_URL}/api/providers`, {
    headers,
    data: {
      provider_type: 'openai',
      name: 'OpenAI E2E',
      api_key: 'sk-e2e-test-9999',
    },
  })
  expect(createResp.ok()).toBeTruthy()
}

export async function pairViaDeepLink(
  page: Page,
  request: APIRequestContext,
  deviceName = 'Playwright Chromium',
): Promise<void> {
  const code = await requestPairingCode(request)
  const fragment = `#host=${encodeURIComponent(HOST_URL)}&code=${encodeURIComponent(code)}`
  await page.goto(`/pair${fragment}`)

  // Fragment must be stripped immediately from window.location.hash
  await expect
    .poll(async () => page.evaluate(() => window.location.hash))
    .toBe('')

  const hostInput = page.getByLabel('Host Node URL')
  const codeInput = page.getByLabel('Pairing Code')
  const deviceInput = page.getByLabel('Device Name')

  await expect(hostInput).toHaveValue(HOST_URL)
  await expect(codeInput).toHaveValue(code)

  await deviceInput.fill(deviceName)
  await page.getByRole('button', { name: 'Pair this device' }).click()

  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByRole('button', { name: 'Settings', exact: true })).toBeVisible()
}

export async function switchToChatMode(page: Page): Promise<void> {
  const button = page.getByTestId('switch-to-chat-button')
  if (await button.count()) {
    await button.click()
  }
  await expect(page.getByTestId('switch-to-companion-button')).toBeVisible()
}

export async function sendComposerPrompt(page: Page, prompt: string): Promise<void> {
  const input = page.locator('footer textarea')
  await expect(input).toBeEnabled()
  await input.fill(prompt)
  await page.getByRole('button', { name: 'Send', exact: true }).click()
}

export async function waitForAssistantReply(page: Page, expectedText: string): Promise<void> {
  const assistantBubble = page
    .locator('article[data-role="assistant"] [data-testid="timeline-bubble-card"]')
    .filter({ hasText: expectedText })
    .last()
  await expect(assistantBubble).toBeVisible({ timeout: 15_000 })
}
