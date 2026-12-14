-- Add sliding 30-day refresh token expiration column to paired_devices

ALTER TABLE paired_devices ADD COLUMN refresh_expires_at TEXT;
