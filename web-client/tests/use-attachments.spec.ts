import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { useAttachments } from '../app/composables/useAttachments'

function mountAttachments(options: {
  authorizedFetch: (hostUrl: string, path: string, init?: RequestInit) => Promise<Response>
  hostUrl?: () => string
  onAttachmentRemoved?: (attachmentId: string) => void
}) {
  const state: ReturnType<typeof useAttachments> = {} as ReturnType<typeof useAttachments>
  const wrapper = mount(
    defineComponent({
      setup() {
        Object.assign(state, useAttachments({
          authorizedFetch: options.authorizedFetch,
          hostUrl: options.hostUrl ?? (() => 'http://host.local'),
          onAttachmentRemoved: options.onAttachmentRemoved,
        }))
        return () => h('div')
      },
    }),
  )
  return { wrapper, state }
}

function pngFile(name = 'pixel.png'): File {
  return new File([new Uint8Array([1, 2, 3])], name, { type: 'image/png' })
}

describe('useAttachments', () => {
  it('uploads picked images and exposes their ready attachment ids', async () => {
    const authorizedFetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ attachment_id: 'att_1', width: 4, height: 2 }), {
        status: 201,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    const { wrapper, state } = mountAttachments({ authorizedFetch })

    await state.addImageFiles([pngFile()])
    await flushPromises()

    expect(state.composerImages.value).toHaveLength(1)
    expect(state.composerImages.value[0]?.status).toBe('ready')
    expect(state.readyAttachmentIds.value).toEqual(['att_1'])
    expect(authorizedFetch).toHaveBeenCalledWith(
      'http://host.local',
      '/api/attachments',
      expect.objectContaining({ method: 'POST' }),
    )

    wrapper.unmount()
  })

  it('reports unsupported file types without uploading them', async () => {
    const authorizedFetch = vi.fn()
    const { wrapper, state } = mountAttachments({ authorizedFetch })

    await state.addImageFiles([new File(['x'], 'notes.txt', { type: 'text/plain' })])
    await flushPromises()

    expect(state.composerImages.value).toHaveLength(0)
    expect(state.composerNotice.value).toContain('JPEG, PNG, WebP and GIF')
    expect(authorizedFetch).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('deletes an attachment, notifies the timeline, and closes the lightbox', async () => {
    const authorizedFetch = vi.fn().mockResolvedValue(new Response(null, { status: 204 }))
    const onAttachmentRemoved = vi.fn()
    const { wrapper, state } = mountAttachments({ authorizedFetch, onAttachmentRemoved })

    state.openImage('blob:1', 'att_9')
    expect(state.lightboxImage.value?.attachmentId).toBe('att_9')

    await state.handleDeleteAttachment('att_9')
    await flushPromises()

    expect(authorizedFetch).toHaveBeenCalledWith(
      'http://host.local',
      '/api/attachments/att_9',
      { method: 'DELETE' },
    )
    expect(onAttachmentRemoved).toHaveBeenCalledWith('att_9')
    expect(state.lightboxImage.value).toBeNull()

    wrapper.unmount()
  })

  it('keeps the lightbox open and records the error when deletion fails', async () => {
    const authorizedFetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: 'Disk unlink failed' }), {
        status: 500,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    const onAttachmentRemoved = vi.fn()
    const { wrapper, state } = mountAttachments({ authorizedFetch, onAttachmentRemoved })

    state.openImage('blob:1', 'att_9')
    await state.handleDeleteAttachment('att_9')
    await flushPromises()

    expect(onAttachmentRemoved).not.toHaveBeenCalled()
    expect(state.lightboxImage.value?.attachmentId).toBe('att_9')
    expect(state.attachmentDeleteErrors.value['att_9']).toBe('Disk unlink failed')

    wrapper.unmount()
  })
})
