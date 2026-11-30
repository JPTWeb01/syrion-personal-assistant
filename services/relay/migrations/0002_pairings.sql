-- Relay schema, version 2 (ADR-0025): pending device pairings.
-- A phone that is not yet paired posts a pairing request, sealed with a MAC keyed from the one-time
-- secret in the QR code; the runtime reads it, checks it at home and posts a sealed reply. The
-- relay can't read or forge either. Rows live 10 minutes and the purge job deletes them.
CREATE TABLE pairings (
    id CHAR(32) NOT NULL PRIMARY KEY,
    request TEXT NOT NULL,
    reply TEXT NULL,
    created_at BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    KEY pairings_expiry (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
