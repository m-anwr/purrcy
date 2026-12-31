import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import AttachmentFileCard from '../app/components/AttachmentFileCard.vue'
import AttachmentThumb from '../app/components/AttachmentThumb.vue'
import ImageLightbox from '../app/components/ImageLightbox.vue'
import MessageComposer from '../app/components/MessageComposer.vue'
import TimelineBubble from '../app/components/TimelineBubble.vue'
import { deleteAttachment } from '../app/utils/attachmentsClient'
import { RealtimeSession } from '../app/utils/realtimeSession'
import { TimelineController } from '../app/utils/timeline'

describe('deleteAttachment', () => {
  it('resolves cleanly on 204 No Content and 404 Not Found', async () => {
    const fetch204 = vi.fn().mockResolvedValue(new Response(null, { status: 204 }))
    await expect(deleteAttachment(fetch204, 'http://host.local', 'att_1')).resolves.toBeUndefined()
    expect(fetch204).toHaveBeenCalledWith('http://host.local', '/api/attachments/att_1', {
      method: 'DELETE',
    })

    const fetch404 = vi.fn().mockResolvedValue(new Response(null, { status: 404 }))
    await expect(deleteAttachment(fetch404, 'http://host.local', 'att_missing')).resolves.toBeUndefined()
  })

  it('throws an error with server detail or fallback status on non-OK responses other than 404', async () => {
    const fetch500Json = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: 'Disk unlink failed' }), {
        status: 500,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    await expect(deleteAttachment(fetch500Json, 'http://host.local', 'att_2')).rejects.toThrow(
      'Disk unlink failed',
    )

    const fetch503Text = vi.fn().mockResolvedValue(new Response('unavailable', { status: 503 }))
    await expect(deleteAttachment(fetch503Text, 'http://host.local', 'att_3')).rejects.toThrow(
      'Delete failed (503)',
    )
  })
})

describe('TimelineController.removeAttachment', () => {
  it('removes only the targeted attachment from its message and notifies listeners', () => {
    const onChange = vi.fn()
    const controller = new TimelineController({ onChange })

    controller.mergeHistory([
      {
        seq: 1,
        message_id: 'm1',
        role: 'user',
        content: 'Two pics',
        created_at: '2026-12-16T00:00:01Z',
        attachments: [
          { attachment_id: 'att_1', width: 100, height: 100 },
          { attachment_id: 'att_2', width: 200, height: 150 },
        ],
      },
      {
        seq: 2,
        message_id: 'm2',
        role: 'user',
        content: '',
        created_at: '2026-12-16T00:00:02Z',
        attachments: [{ attachment_id: 'att_3', width: 80, height: 80 }],
      },
    ])
    onChange.mockClear()

    controller.removeAttachment('att_1')

    expect(onChange).toHaveBeenCalledTimes(1)
    const snap = controller.getState()
    expect(snap.messages[0]?.attachments).toEqual([
      { attachment_id: 'att_2', width: 200, height: 150 },
    ])
    expect(snap.messages[1]?.attachments).toEqual([
      { attachment_id: 'att_3', width: 80, height: 80 },
    ])

    // Unknown attachment id is a no-op
    onChange.mockClear()
    controller.removeAttachment('att_nonexistent')
    expect(onChange).not.toHaveBeenCalled()

    controller.dispose()
  })

  it('delegates through RealtimeSession.removeAttachment and emits updated snapshot', () => {
    const onStateChange = vi.fn()
    const session = new RealtimeSession({
      getHostUrl: () => 'http://host.local',
      getAccessToken: () => 'tok',
      refreshAccessToken: async () => false,
      authorizedFetch: vi.fn(),
      onStateChange,
    })

    session.controller.mergeHistory([
      {
        seq: 1,
        message_id: 'm1',
        role: 'user',
        content: '',
        created_at: '2026-12-16T00:00:01Z',
        attachments: [{ attachment_id: 'att_solo', width: 64, height: 64 }],
      },
    ])
    onStateChange.mockClear()

    session.removeAttachment('att_solo')

    expect(onStateChange).toHaveBeenCalledTimes(1)
    expect(session.getState().timeline.messages[0]?.attachments).toEqual([])

    session.dispose()
  })
})

describe('AttachmentThumb delete control', () => {
  it('renders an accessible delete button when deletable and emits delete without opening', async () => {
    const createObjectURL = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:thumb-1')
    const revokeObjectURL = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    try {
      const wrapper = mount(AttachmentThumb, {
        props: {
          load: async () => new Blob(['img'], { type: 'image/jpeg' }),
          width: 100,
          height: 100,
          deletable: true,
        },
      })
      await flushPromises()

      const delBtn = wrapper.find('[data-testid="attachment-delete-btn"]')
      expect(delBtn.exists()).toBe(true)
      expect(delBtn.attributes('aria-label')).toBe('Delete attachment')

      await delBtn.trigger('click')
      expect(wrapper.emitted('delete')).toHaveLength(1)
      expect(wrapper.emitted('open')).toBeUndefined()

      await wrapper.find('[data-testid="attachment-thumb"]').trigger('click')
      expect(wrapper.emitted('open')).toEqual([['blob:thumb-1']])

      wrapper.unmount()
    }
    finally {
      createObjectURL.mockRestore()
      revokeObjectURL.mockRestore()
    }
  })

  it('omits the delete button when deletable is false', () => {
    const wrapper = mount(AttachmentThumb, {
      props: {
        load: async () => null,
        width: 100,
        height: 100,
      },
    })
    expect(wrapper.find('[data-testid="attachment-delete-btn"]').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('ImageLightbox delete control', () => {
  it('shows Delete button and inline error when canDelete is true, and hides it otherwise', async () => {
    const teleportStub = { template: '<div><slot /></div>' }
    const readOnly = mount(ImageLightbox, {
      props: {
        lightbox: { url: 'blob:1', alt: 'Shot', caption: 'Shot' },
      },
      global: { stubs: { Teleport: teleportStub } },
    })
    expect(readOnly.find('[data-testid="image-lightbox-delete"]').exists()).toBe(false)
    readOnly.unmount()

    const deletable = mount(ImageLightbox, {
      props: {
        lightbox: { url: 'blob:2', alt: 'Attached image', caption: 'Attached image' },
        canDelete: true,
        deleting: false,
        error: 'Could not delete',
      },
      global: { stubs: { Teleport: teleportStub } },
    })
    const delBtn = deletable.find('[data-testid="image-lightbox-delete"]')
    expect(delBtn.exists()).toBe(true)
    expect(deletable.find('[data-testid="image-lightbox-error"]').text()).toBe('Could not delete')

    await delBtn.trigger('click')
    expect(deletable.emitted('delete')).toHaveLength(1)

    await deletable.setProps({ deleting: true })
    expect(deletable.find('[data-testid="image-lightbox-delete"]').attributes('disabled')).toBeDefined()
    deletable.unmount()
  })
})

describe('TimelineBubble attachment deletion & placeholder', () => {
  const MarkdownStub = {
    name: 'Markdown',
    props: ['value'],
    template: '<div data-testid="md">{{ value }}</div>',
  }
  const global = { stubs: { Markdown: MarkdownStub } }

  it('renders "Attachment removed" only when both content and attachments are empty', () => {
    const emptyUser = mount(TimelineBubble, {
      props: {
        role: 'user',
        content: '',
        createdAt: '2026-12-16T00:00:00Z',
        attachments: [],
      },
      global,
    })
    expect(emptyUser.find('[data-testid="attachment-removed-placeholder"]').text()).toBe(
      'Attachment removed',
    )

    const emptyAssistant = mount(TimelineBubble, {
      props: {
        role: 'assistant',
        content: '',
        createdAt: '2026-12-16T00:00:00Z',
        attachments: [],
      },
      global,
    })
    expect(emptyAssistant.find('[data-testid="attachment-removed-placeholder"]').text()).toBe(
      'Attachment removed',
    )

    const textOnly = mount(TimelineBubble, {
      props: {
        role: 'user',
        content: 'Still has text',
        createdAt: '2026-12-16T00:00:00Z',
        attachments: [],
      },
      global,
    })
    expect(textOnly.find('[data-testid="attachment-removed-placeholder"]').exists()).toBe(false)

    const imageOnly = mount(TimelineBubble, {
      props: {
        role: 'user',
        content: '',
        createdAt: '2026-12-16T00:00:00Z',
        attachments: [{ attachment_id: 'att_1', width: 64, height: 64 }],
        loadAttachment: async () => null,
      },
      global,
    })
    expect(imageOnly.find('[data-testid="attachment-removed-placeholder"]').exists()).toBe(false)
  })

  it('forwards deleteAttachment and openImage with attachmentId and renders inline delete errors', async () => {
    const createObjectURL = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:bubble-att')
    const revokeObjectURL = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    try {
      const wrapper = mount(TimelineBubble, {
        props: {
          role: 'user',
          content: 'Check this',
          createdAt: '2026-12-16T00:00:00Z',
          attachments: [{ attachment_id: 'att_9', width: 64, height: 64 }],
          loadAttachment: async () => new Blob(['img'], { type: 'image/jpeg' }),
          canDeleteAttachment: true,
          attachmentDeleteErrors: { att_9: 'Server error' },
        },
        global,
      })
      await flushPromises()

      expect(wrapper.find('[data-testid="attachment-delete-error"]').text()).toBe('Server error')

      await wrapper.find('[data-testid="attachment-thumb"]').trigger('click')
      expect(wrapper.emitted('openImage')).toEqual([['blob:bubble-att', 'att_9']])

      await wrapper.find('[data-testid="attachment-delete-btn"]').trigger('click')
      expect(wrapper.emitted('deleteAttachment')).toEqual([['att_9']])

      wrapper.unmount()
    }
    finally {
      createObjectURL.mockRestore()
      revokeObjectURL.mockRestore()
    }
  })

  it('renders AttachmentFileCard for non-image file attachments', () => {
    const wrapper = mount(TimelineBubble, {
      props: {
        role: 'user',
        content: 'Here is the PDF',
        createdAt: '2026-12-16T00:00:00Z',
        attachments: [
          {
            attachment_id: 'att_pdf',
            kind: 'file',
            filename: 'report.pdf',
            mime_type: 'application/pdf',
            byte_size: 2048,
            width: null,
            height: null,
          },
        ],
        loadAttachment: async () => new Blob(['%PDF'], { type: 'application/pdf' }),
        canDeleteAttachment: true,
      },
      global: {
        ...global,
        stubs: { ...global.stubs, UIcon: true },
        components: { AttachmentFileCard },
      },
    })

    expect(wrapper.find('[data-testid="attachment-file-card"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('report.pdf')
    expect(wrapper.find('[data-testid="attachment-thumb"]').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('MessageComposer attachment picker', () => {
  it('opens desktop popover with Photos and Files (hiding Take photo) and renders file chips', async () => {
    const wrapper = mount(MessageComposer, {
      props: {
        modelValue: '',
        canAttach: true,
        composerImages: [
          {
            key: 'k1',
            kind: 'file',
            filename: 'budget.xlsx',
            byteSize: 4096,
            mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            previewUrl: null,
            status: 'ready',
            attachmentId: 'att_1',
            error: null,
          },
        ],
      },
      global: { stubs: { UIcon: true } },
    })

    expect(wrapper.find('[data-testid="composer-file-chip"]').text()).toContain('budget.xlsx')
    await wrapper.find('[data-testid="composer-attach-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="attach-popover"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="attach-option-photos"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="attach-option-files"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="attach-option-camera"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
