import { expect, test } from '@playwright/test'
import { HOST_URL, pairViaDeepLink } from './helpers'

test.describe.serial('Extensions settings', () => {
  test('manage skills and MCP servers: disable, secret entry, auto-approve, remove', async ({
    page,
    request,
  }) => {
    await pairViaDeepLink(page, request, 'Extensions Device')
    const seed = await request.post(`${HOST_URL}/_e2e/seed-extensions`)
    expect(seed.ok()).toBeTruthy()

    await page.getByRole('button', { name: 'Settings', exact: true }).click()
    await page.getByRole('tab', { name: 'Extensions', exact: true }).click()

    // Seeded skill and MCP server are listed.
    await expect(page.getByTestId('skill-item-demo-skill')).toBeVisible()
    await expect(page.getByTestId('skill-item-find-skills')).toBeVisible()
    await expect(page.getByTestId('mcp-item-demo-server')).toBeVisible()

    // Bundled skill has no remove button; installed skill does.
    await expect(page.getByTestId('skill-remove-find-skills')).toHaveCount(0)
    await expect(page.getByTestId('skill-remove-demo-skill')).toBeVisible()

    // Disable the installed skill -> Disabled badge appears.
    await page.getByTestId('skill-toggle-demo-skill').click()
    await expect(page.getByTestId('skill-item-demo-skill')).toContainText('Disabled')
    // Re-enable.
    await page.getByTestId('skill-toggle-demo-skill').click()
    await expect(page.getByTestId('skill-item-demo-skill')).not.toContainText('Disabled')

    // Required secret starts unset; entering it marks it Set.
    const mcpCard = page.getByTestId('mcp-item-demo-server')
    await expect(mcpCard).toContainText('Required')
    await page.getByTestId('mcp-secret-input-demo-server-DEMO_KEY').fill('sk-e2e')
    await page.getByTestId('mcp-secret-save-demo-server-DEMO_KEY').click()
    await expect(mcpCard).toContainText('Set')

    // Toggle auto-approve read-only tools.
    await page.getByTestId('mcp-auto-approve-demo-server').click()

    // Remove the installed skill (two-step confirmation).
    await page.getByTestId('skill-remove-demo-skill').click()
    await expect(page.getByTestId('skill-remove-demo-skill')).toContainText('Confirm')
    await page.getByTestId('skill-remove-demo-skill').click()
    await expect(page.getByTestId('skill-item-demo-skill')).toHaveCount(0)

    // Remove the MCP server (two-step confirmation).
    await page.getByTestId('mcp-remove-demo-server').click()
    await page.getByTestId('mcp-remove-demo-server').click()
    await expect(page.getByTestId('mcp-item-demo-server')).toHaveCount(0)
  })

  test('settings tabs stay contained in a 360px mobile viewport without page horizontal overflow', async ({
    page,
    request,
  }) => {
    await page.setViewportSize({ width: 360, height: 800 })
    await pairViaDeepLink(page, request, 'Mobile Extensions Device')
    await page.getByRole('button', { name: 'Settings', exact: true }).click()
    await page.getByRole('tab', { name: 'Extensions', exact: true }).click()

    // The viewport itself must not overflow horizontally at 360px; the 7-tab strip scrolls internally.
    const layout = await page.evaluate(() => {
      const list = document.querySelector('[data-slot="list"]') as HTMLElement | null
      return {
        found: Boolean(list),
        listOverflowX: list ? getComputedStyle(list).overflowX : '',
        docScrollWidth: document.documentElement.scrollWidth,
        viewportWidth: window.innerWidth,
      }
    })
    expect(layout.found).toBe(true)
    expect(layout.listOverflowX).toBe('auto')
    expect(layout.docScrollWidth).toBeLessThanOrEqual(layout.viewportWidth + 1)

    const activeLabel = page.locator('[data-slot="trigger"][data-state="active"] [data-slot="label"]')
    await expect(activeLabel).toContainText('Extensions')
  })
})