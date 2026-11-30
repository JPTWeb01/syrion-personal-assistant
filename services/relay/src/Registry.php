<?php

declare(strict_types=1);

namespace Syrion\Relay;

use Syrion\Relay\Http\HttpError;
use Syrion\Relay\Http\Input;

/**
 * What only the runtime sets: its own device token, the owner's passkeys for this site, and the
 * paired devices. The relay keeps them so it can turn strangers away, but it trusts none of them
 * for authorization (ADR-0004, ADR-0005).
 */
final class Registry
{
    public const MAX_CREDENTIALS = 20;

    public const MAX_DEVICES = 20;

    public function __construct(
        private readonly \PDO $db,
        private readonly Clock $clock,
    ) {
    }

    /**
     * Replaces the device token's hash. The token itself never reaches the relay.
     */
    public function setTokenHash(string $hex): void
    {
        if (preg_match('/^[0-9a-f]{64}$/D', $hex) !== 1) {
            throw new HttpError(400, 'bad_request');
        }
        $this->db->prepare(
            'INSERT INTO runtime_token (id, token_hash, created_at) VALUES (1, ?, ?)
             ON DUPLICATE KEY UPDATE token_hash = VALUES(token_hash), created_at = VALUES(created_at)'
        )->execute([hex2bin($hex), $this->clock->now()]);
    }

    public function tokenMatches(string $token): bool
    {
        $row = $this->db->query('SELECT token_hash FROM runtime_token WHERE id = 1');
        $stored = $row === false ? false : $row->fetchColumn();

        return is_string($stored) && hash_equals($stored, hash('sha256', $token, true));
    }

    /**
     * Replaces the set of passkeys. A removed passkey's sessions end with it.
     *
     * @param list<mixed> $items
     * @return array{credentials: int, sessions_ended: int}
     */
    public function setCredentials(array $items): array
    {
        if (count($items) > self::MAX_CREDENTIALS) {
            throw new HttpError(400, 'bad_request');
        }
        $wanted = [];
        foreach ($items as $item) {
            $input = Input::object($item)->only(['passkey_id', 'credential_id', 'public_key']);
            $passkey = $input->string('passkey_id', 32);
            $rawId = Base64Url::decode($input->string('credential_id', 1400));
            $key = $input->string('public_key', 4096);
            if (
                preg_match('/^[0-9a-f]{32}$/D', $passkey) !== 1
                || $rawId === null || strlen($rawId) < 16 || strlen($rawId) > 1023
                || !self::supportedKey($key)
                || isset($wanted[$passkey])
            ) {
                throw new HttpError(400, 'bad_credential');
            }
            $wanted[$passkey] = ['raw_id' => $rawId, 'public_key' => $key];
        }

        $this->db->beginTransaction();
        try {
            $existing = [];
            foreach ($this->db->query('SELECT id, passkey_id, credential_hash, public_key FROM owner_credentials FOR UPDATE') ?: [] as $row) {
                if (is_array($row)) {
                    $existing[Row::string($row['passkey_id'])] = $row;
                }
            }
            $ended = 0;
            foreach ($existing as $passkey => $row) {
                $want = $wanted[$passkey] ?? null;
                $same = $want !== null
                    && hash_equals(Row::string($row['credential_hash']), hash('sha256', $want['raw_id'], true))
                    && $want['public_key'] === $row['public_key'];
                if (!$same) {
                    $ended += $this->sessionsOf(Row::int($row['id']));
                    $this->db->prepare('DELETE FROM owner_credentials WHERE id = ?')->execute([$row['id']]);
                    unset($existing[$passkey]);
                }
            }
            $now = $this->clock->now();
            foreach ($wanted as $passkey => $want) {
                if (isset($existing[$passkey])) {
                    continue;
                }
                $this->db->prepare(
                    'INSERT INTO owner_credentials (passkey_id, credential_id, credential_hash, public_key, created_at)
                     VALUES (?, ?, ?, ?, ?)'
                )->execute([$passkey, $want['raw_id'], hash('sha256', $want['raw_id'], true), $want['public_key'], $now]);
            }
            $this->db->commit();
        } catch (\PDOException $error) {
            $this->db->rollBack();
            if (($error->errorInfo[1] ?? null) === 1062) {
                throw new HttpError(400, 'bad_credential');
            }
            throw $error;
        } catch (\Throwable $error) {
            $this->db->rollBack();
            throw $error;
        }

        return ['credentials' => count($wanted), 'sessions_ended' => $ended];
    }

    /**
     * Replaces the set of paired devices. A removed device's envelopes and status go with it.
     *
     * @param list<mixed> $items
     * @return array{devices: int, removed: int}
     */
    public function setDevices(array $items): array
    {
        if (count($items) > self::MAX_DEVICES) {
            throw new HttpError(400, 'bad_request');
        }
        $wanted = [];
        foreach ($items as $item) {
            if (!is_string($item) || preg_match('/^[0-9a-f]{32}$/D', $item) !== 1 || isset($wanted[$item])) {
                throw new HttpError(400, 'bad_request');
            }
            $wanted[$item] = true;
        }
        $this->db->beginTransaction();
        try {
            $removed = 0;
            $current = $this->db->query('SELECT device_id FROM devices FOR UPDATE');
            foreach (($current === false ? [] : $current->fetchAll(\PDO::FETCH_COLUMN)) as $device) {
                if (!isset($wanted[Row::string($device)])) {
                    $this->db->prepare('DELETE FROM devices WHERE device_id = ?')->execute([$device]);
                    ++$removed;
                }
                unset($wanted[Row::string($device)]);
            }
            $now = $this->clock->now();
            foreach (array_keys($wanted) as $device) {
                $this->db->prepare('INSERT INTO devices (device_id, created_at) VALUES (?, ?)')->execute([$device, $now]);
            }
            $this->db->commit();
        } catch (\Throwable $error) {
            $this->db->rollBack();
            throw $error;
        }
        $total = $this->db->query('SELECT COUNT(*) FROM devices');

        return ['devices' => Row::int($total === false ? 0 : $total->fetchColumn()), 'removed' => $removed];
    }

    /**
     * ES256 (P-256) and RS256 (2048+ bits) only: OpenSSL verifies both on every PHP the relay runs
     * on, while Ed25519 needs PHP 8.4 or sodium.
     */
    private static function supportedKey(string $pem): bool
    {
        if (!str_starts_with($pem, "-----BEGIN PUBLIC KEY-----\n")) {
            return false;
        }
        $key = openssl_pkey_get_public($pem);
        if ($key === false) {
            return false;
        }
        $details = openssl_pkey_get_details($key);
        if (!is_array($details)) {
            return false;
        }
        if ($details['type'] === OPENSSL_KEYTYPE_EC) {
            return is_array($details['ec'] ?? null) && ($details['ec']['curve_name'] ?? null) === 'prime256v1';
        }

        return $details['type'] === OPENSSL_KEYTYPE_RSA && $details['bits'] >= 2048;
    }

    private function sessionsOf(int $credentialRow): int
    {
        $statement = $this->db->prepare('SELECT COUNT(*) FROM sessions WHERE credential_row = ?');
        $statement->execute([$credentialRow]);

        return Row::int($statement->fetchColumn());
    }
}
