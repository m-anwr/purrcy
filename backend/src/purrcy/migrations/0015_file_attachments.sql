-- Generalized file attachments: track kind ('image' | 'file'), original filename, and MIME type.
ALTER TABLE attachments ADD COLUMN kind TEXT NOT NULL DEFAULT 'image';
ALTER TABLE attachments ADD COLUMN filename TEXT NOT NULL DEFAULT 'image.jpg';
ALTER TABLE attachments ADD COLUMN mime_type TEXT NOT NULL DEFAULT 'image/jpeg';
