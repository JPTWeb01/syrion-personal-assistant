<?php

declare(strict_types=1);

namespace Syrion\Relay;

use ReportUri\Passkeys\WebAuthn;
use ReportUri\Passkeys\WebAuthnException;
use Syrion\Relay\Http\HttpError;
use Syrion\Relay\Http\Input;

/**
 * Passkey login and sessions for the owner's browser.
 *
 * The relay only decides who may use the queues. It can't approve anything: approvals are
 * passkey signatures the runtime verifies itself (ADR-0004).
 */
final class OwnerAuth
{
    public const COOKIE = '__Host-syrion';

    public const SESSION_MAX = 28800;

    public const SESSION_IDLE = 900;

    public const CHALLENGE_TTL = 120;

    /** last_seen_at is written at most this often, so polling doesn't write on every request. */
    private const TOUCH_EVERY = 30;

    public function __construct(
        private readonly \PDO $db,
        private readonly Clock $clock,
        private readonly Config $config,
    ) {
    }

    /**
     * @return array{challenge_id: string, options: array<string, mixed>}
     */
    public function beginLogin(): array
    {
        $id = bin2hex(random_bytes(16));
        $challenge = random_bytes(32);
        $this->db->prepare('INSERT INTO login_challenges (id, challenge, expires_at) VALUES (?, ?, ?)')
            ->execute([$id, $challenge, $this->clock->now() + self::CHALLENGE_TTL]);

        // Discoverable credentials only, so allowCredentials stays empty and the page learns
        // nothing about which passkeys exist.
        return [
            'challenge_id' => $id,
            'options' => [
                'challenge' => Base64Url::encode($challenge),
                'rpId' => $this->config->rpId,
                'timeout' => self::CHALLENGE_TTL * 1000,
                'userVerification' => 'required',
                'allowCredentials' => [],
            ],
        ];
    }

    /**
     * Verifies a login assertion. Every failure is the same 401 login_failed.
     *
     * @return array{token: string, session: Session}
     */
    public function finishLogin(string $challengeId, Input $credential): array
    {
        $challenge = $this->consumeChallenge($challengeId);
        $parts = $this->assertion($credential);
        $row = $this->credential($parts['raw_id']);
        if ($challenge === null || $row === null) {
            throw new HttpError(401, 'login_failed');
        }

        $client = json_decode($parts['client_data'], true);
        if (!is_array($client) || ($client['origin'] ?? null) !== $this->config->origin) {
            throw new HttpError(401, 'login_failed');
        }

        $webauthn = new WebAuthn('Syrion', $this->config->rpId);
        try {
            $webauthn->processGet(
                $parts['client_data'],
                $parts['authenticator_data'],
                $parts['signature'],
                $row['public_key'],
                $challenge,
                $row['sign_count'],
                true,
                true,
            );
        } catch (WebAuthnException) {
            throw new HttpError(401, 'login_failed');
        }

        $now = $this->clock->now();
        $counter = $webauthn->getSignatureCounter() ?? $row['sign_count'];
        // Conditional, so two logins racing with one assertion can't both succeed.
        $update = $this->db->prepare(
            'UPDATE owner_credentials SET sign_count = ?, last_used_at = ? WHERE id = ? AND sign_count = ?'
        );
        $update->execute([$counter, $now, $row['id'], $row['sign_count']]);
        if ($update->rowCount() !== 1) {
            throw new HttpError(401, 'login_failed');
        }

        $token = random_bytes(32);
        $this->db->prepare(
            'INSERT INTO sessions (token_hash, credential_row, created_at, last_seen_at, expires_at)
             VALUES (?, ?, ?, ?, ?)'
        )->execute([hash('sha256', $token, true), $row['id'], $now, $now, $now + self::SESSION_MAX]);

        $session = $this->authenticate(Base64Url::encode($token));
        if ($session === null) {
            throw new HttpError(401, 'login_failed');
        }

        return ['token' => Base64Url::encode($token), 'session' => $session];
    }

    public function authenticate(?string $cookie): ?Session
    {
        $token = $cookie === null ? null : Base64Url::decode($cookie);
        if ($token === null || strlen($token) !== 32) {
            return null;
        }
        $statement = $this->db->prepare(
            'SELECT s.id, s.created_at, s.last_seen_at, s.expires_at, c.passkey_id
             FROM sessions s JOIN owner_credentials c ON c.id = s.credential_row
             WHERE s.token_hash = ?'
        );
        $statement->execute([hash('sha256', $token, true)]);
        $row = $statement->fetch(\PDO::FETCH_ASSOC);
        if (!is_array($row)) {
            return null;
        }
        $now = $this->clock->now();
        $id = Row::int($row['id']);
        $lastSeen = Row::int($row['last_seen_at']);
        $expires = Row::int($row['expires_at']);
        if ($expires <= $now || $lastSeen + self::SESSION_IDLE <= $now) {
            $this->db->prepare('DELETE FROM sessions WHERE id = ?')->execute([$id]);

            return null;
        }
        if ($now - $lastSeen >= self::TOUCH_EVERY) {
            $this->db->prepare('UPDATE sessions SET last_seen_at = ? WHERE id = ?')->execute([$now, $id]);
            $lastSeen = $now;
        }

        return new Session(
            $id,
            Row::string($row['passkey_id']),
            Row::int($row['created_at']),
            $expires,
            min($expires, $lastSeen + self::SESSION_IDLE),
            Base64Url::encode(hash_hmac('sha256', 'syrion.relay.csrf', $token, true)),
        );
    }

    public function logout(?string $cookie): void
    {
        $token = $cookie === null ? null : Base64Url::decode($cookie);
        if ($token !== null) {
            $this->db->prepare('DELETE FROM sessions WHERE token_hash = ?')->execute([hash('sha256', $token, true)]);
        }
    }

    /**
     * Whether the owner has used a session recently, so the runtime can poll faster (ADR-0002).
     */
    public function remoteActive(int $within): bool
    {
        $statement = $this->db->prepare('SELECT 1 FROM sessions WHERE last_seen_at > ? AND expires_at > ? LIMIT 1');
        $now = $this->clock->now();
        $statement->execute([$now - $within, $now]);

        return $statement->fetchColumn() !== false;
    }

    public static function cookie(string $token, int $maxAge): string
    {
        // __Host-: Secure, Path=/ and no Domain, so a sibling subdomain can't set or read it.
        return self::COOKIE . '=' . $token . '; Max-Age=' . $maxAge
            . '; Path=/; Secure; HttpOnly; SameSite=Strict';
    }

    private function consumeChallenge(string $id): ?string
    {
        if (preg_match('/^[0-9a-f]{32}$/D', $id) !== 1) {
            return null;
        }
        // Deleted whether or not the assertion verifies, so each challenge is tried once.
        $this->db->beginTransaction();
        try {
            $statement = $this->db->prepare('SELECT challenge, expires_at FROM login_challenges WHERE id = ? FOR UPDATE');
            $statement->execute([$id]);
            $row = $statement->fetch(\PDO::FETCH_ASSOC);
            $this->db->prepare('DELETE FROM login_challenges WHERE id = ?')->execute([$id]);
            $this->db->commit();
        } catch (\Throwable $error) {
            $this->db->rollBack();
            throw $error;
        }
        if (!is_array($row) || Row::int($row['expires_at']) <= $this->clock->now()) {
            return null;
        }

        return Row::string($row['challenge']);
    }

    /**
     * @return array{raw_id: string, client_data: string, authenticator_data: string, signature: string}
     */
    private function assertion(Input $credential): array
    {
        $response = $credential->input('response');
        $decode = static function (Input $from, string $key): string {
            $bytes = Base64Url::decode($from->string($key, 16384));
            if ($bytes === null) {
                throw new HttpError(400, 'bad_request');
            }

            return $bytes;
        };
        if ($credential->string('type', 16) !== 'public-key' || $credential->string('id', 2048) !== $credential->string('rawId', 2048)) {
            throw new HttpError(400, 'bad_request');
        }

        return [
            'raw_id' => $decode($credential, 'rawId'),
            'client_data' => $decode($response, 'clientDataJSON'),
            'authenticator_data' => $decode($response, 'authenticatorData'),
            'signature' => $decode($response, 'signature'),
        ];
    }

    /**
     * @return array{id: int, public_key: string, sign_count: int}|null
     */
    private function credential(string $rawId): ?array
    {
        $statement = $this->db->prepare('SELECT id, public_key, sign_count FROM owner_credentials WHERE credential_hash = ?');
        $statement->execute([hash('sha256', $rawId, true)]);
        $row = $statement->fetch(\PDO::FETCH_ASSOC);
        if (!is_array($row)) {
            return null;
        }

        return [
            'id' => Row::int($row['id']),
            'public_key' => Row::string($row['public_key']),
            'sign_count' => Row::int($row['sign_count']),
        ];
    }
}
