import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const webClientRoot = resolve(import.meta.dirname, '..')
const publicDir = resolve(webClientRoot, 'public')
const nuxtConfigSource = readFileSync(resolve(webClientRoot, 'nuxt.config.ts'), 'utf-8')

function readPngDimensions(filePath: string): { width: number; height: number } {
  const buf = readFileSync(filePath)
  // PNG signature is 8 bytes, followed by IHDR length (4), 'IHDR' (4), width (4 BE), height (4 BE)
  expect(buf.subarray(0, 8)).toEqual(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]))
  return {
    width: buf.readUInt32BE(16),
    height: buf.readUInt32BE(20),
  }
}

describe('PWA installability configuration', () => {
  it('links /manifest.webmanifest statically in app.head.link', () => {
    expect(nuxtConfigSource).toContain("rel: 'manifest'")
    expect(nuxtConfigSource).toContain("href: '/manifest.webmanifest'")
  })

  it('ships all declared PNG icons with matching dimensions', () => {
    const expectedIcons: Array<[string, number, number]> = [
      ['icons/app-icon-64.png', 64, 64],
      ['icons/apple-touch-icon.png', 180, 180],
      ['icons/app-icon-192.png', 192, 192],
      ['icons/app-icon-512.png', 512, 512],
      ['icons/app-icon-maskable-192.png', 192, 192],
      ['icons/app-icon-maskable-512.png', 512, 512],
    ]

    for (const [relPath, width, height] of expectedIcons) {
      const fullPath = resolve(publicDir, relPath)
      expect(existsSync(fullPath), `Missing icon ${relPath}`).toBe(true)
      expect(readPngDimensions(fullPath)).toEqual({ width, height })
    }
  })

  it('separates any and maskable icon purposes instead of combining them', () => {
    expect(nuxtConfigSource).not.toContain('any maskable')
    expect(nuxtConfigSource).toContain("purpose: 'any'")
    expect(nuxtConfigSource).toContain("purpose: 'maskable'")
  })

  it('excludes 200.html and 404.html from Workbox precaching', () => {
    expect(nuxtConfigSource).toContain('**/200.html')
    expect(nuxtConfigSource).toContain('**/404.html')
  })

  it('configures Cloudflare Pages _headers for manifest MIME type and sw.js revalidation', () => {
    const headersPath = resolve(publicDir, '_headers')
    expect(existsSync(headersPath)).toBe(true)
    const headers = readFileSync(headersPath, 'utf-8')
    expect(headers).toContain('/manifest.webmanifest')
    expect(headers).toContain('application/manifest+json')
    expect(headers).toContain('/sw.js')
    expect(headers).toContain('must-revalidate')
  })
})
