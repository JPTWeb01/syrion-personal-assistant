-- Relay schema, version 1 (ADR-0024). Runs on MySQL 8.0+ and MariaDB 10.6+.
-- Times are Unix seconds. Secrets are stored only as SHA-256 hashes. Envelope bodies are
-- ciphertext the relay cannot read (ADR-0005).

-- The PC's device token: one row, replaced on rotation.
CREATE TABLE runtime_token (
    id TINYINT UNSIGNED NOT NULL PRIMARY KEY,
    token_hash BINARY(32) NOT NULL,
    created_at BIGINT NOT NULL,
    CONSTRAINT runtime_token_single CHECK (id = 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Passkeys for this site's RP ID. Only the runtime sets them, after verifying the registration
-- itself; the relay uses them only to decide who may use the queues.
CREATE TABLE owner_credentials (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    passkey_id CHAR(32) NOT NULL,
    credential_id VARBINARY(1023) NOT NULL,
    credential_hash BINARY(32) NOT NULL,
    public_key TEXT NOT NULL,
    sign_count BIGINT UNSIGNED NOT NULL DEFAULT 0,
    created_at BIGINT NOT NULL,
    last_used_at BIGINT NULL,
    UNIQUE KEY owner_credentials_passkey (passkey_id),
    UNIQUE KEY owner_credentials_hash (credential_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Paired browser devices, also set only by the runtime. An envelope for any other device is refused.
CREATE TABLE devices (
    device_id CHAR(32) NOT NULL PRIMARY KEY,
    created_at BIGINT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE login_challenges (
    id CHAR(32) NOT NULL PRIMARY KEY,
    challenge BINARY(32) NOT NULL,
    expires_at BIGINT NOT NULL,
    KEY login_challenges_expiry (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE sessions (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    token_hash BINARY(32) NOT NULL,
    credential_row BIGINT UNSIGNED NOT NULL,
    created_at BIGINT NOT NULL,
    last_seen_at BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    UNIQUE KEY sessions_token (token_hash),
    KEY sessions_expiry (expires_at),
    CONSTRAINT sessions_credential FOREIGN KEY (credential_row)
        REFERENCES owner_credentials (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- inbox: browser to runtime. outbox: runtime to browser.
CREATE TABLE envelopes (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    queue ENUM('inbox', 'outbox') NOT NULL,
    device_id CHAR(32) NOT NULL,
    seq BIGINT UNSIGNED NOT NULL,
    ts BIGINT NOT NULL,
    nonce CHAR(16) NOT NULL,
    ct MEDIUMTEXT NOT NULL,
    created_at BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    UNIQUE KEY envelopes_seq (queue, device_id, seq),
    KEY envelopes_read (queue, device_id, id),
    KEY envelopes_expiry (expires_at),
    CONSTRAINT envelopes_device FOREIGN KEY (device_id)
        REFERENCES devices (device_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- The latest status snapshot per device, overwritten rather than queued.
CREATE TABLE status_snapshots (
    device_id CHAR(32) NOT NULL PRIMARY KEY,
    seq BIGINT UNSIGNED NOT NULL,
    ts BIGINT NOT NULL,
    nonce CHAR(16) NOT NULL,
    ct MEDIUMTEXT NOT NULL,
    expires_at BIGINT NOT NULL,
    CONSTRAINT status_device FOREIGN KEY (device_id)
        REFERENCES devices (device_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Fixed-window counters. Client addresses are stored only as a keyed hash.
CREATE TABLE rate_limits (
    bucket VARCHAR(80) NOT NULL,
    window_start BIGINT NOT NULL,
    hits INT UNSIGNED NOT NULL,
    PRIMARY KEY (bucket, window_start),
    KEY rate_limits_window (window_start)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
