-- Track client platform (web or android) on Paired Devices (ADR-0019).
ALTER TABLE paired_devices ADD COLUMN platform TEXT NOT NULL DEFAULT 'web';
