/** Shared UI types for images shown in the Timeline (attachments and browser screenshots). */

export interface ImageLightboxState {
  url: string
  alt: string
  caption: string
  /** Present only for user attachments that can be deleted from the lightbox. */
  attachmentId?: string
}
