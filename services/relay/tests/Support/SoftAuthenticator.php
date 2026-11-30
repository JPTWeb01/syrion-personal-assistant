<?php

declare(strict_types=1);

namespace Syrion\Relay\Tests\Support;

use Syrion\Relay\Base64Url;

/**
 * A software passkey (ES256) that signs assertions the way a browser's authenticator does, so
 * the login path is tested against the real WebAuthn library and not a mock.
 */
final class SoftAuthenticator
{
    public const UP = 0x01;

    public const UV = 0x04;

    public readonly string $passkeyId;

    public readonly string $rawId;

    public readonly string $publicKey;

    public int $counter = 0;

    private \OpenSSLAsymmetricKey $key;

    public function __construct(?string $passkeyId = null)
    {
        $key = openssl_pkey_new(['private_key_type' => OPENSSL_KEYTYPE_EC, 'curve_name' => 'prime256v1']);
        if ($key === false) {
            throw new \RuntimeException('openssl_pkey_new failed');
        }
        $details = openssl_pkey_get_details($key);
        if (!is_array($details) || !is_string($details['key'] ?? null)) {
            throw new \RuntimeException('openssl_pkey_get_details failed');
        }
        $this->key = $key;
        $this->publicKey = $details['key'];
        $this->rawId = random_bytes(32);
        $this->passkeyId = $passkeyId ?? bin2hex(random_bytes(16));
    }

    /**
     * @return array{passkey_id: string, credential_id: string, public_key: string}
     */
    public function registration(): array
    {
        return [
            'passkey_id' => $this->passkeyId,
            'credential_id' => Base64Url::encode($this->rawId),
            'public_key' => $this->publicKey,
        ];
    }

    /**
     * A PublicKeyCredential as the browser's toJSON() gives it. Each call bumps the counter
     * unless $counter is given.
     *
     * @return array<string, mixed>
     */
    public function assert(
        string $challenge,
        string $origin,
        string $rpId,
        int $flags = self::UP | self::UV,
        ?int $counter = null,
        string $type = 'webauthn.get',
    ): array {
        $counter ??= ++$this->counter;
        $clientData = json_encode(
            ['type' => $type, 'challenge' => $challenge, 'origin' => $origin, 'crossOrigin' => false],
            JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES,
        );
        $authData = hash('sha256', $rpId, true) . chr($flags) . pack('N', $counter);
        openssl_sign($authData . hash('sha256', $clientData, true), $signature, $this->key, OPENSSL_ALGO_SHA256);
        if (!is_string($signature)) {
            throw new \RuntimeException('openssl_sign failed');
        }
        $id = Base64Url::encode($this->rawId);

        return [
            'id' => $id,
            'rawId' => $id,
            'type' => 'public-key',
            'response' => [
                'clientDataJSON' => Base64Url::encode($clientData),
                'authenticatorData' => Base64Url::encode($authData),
                'signature' => Base64Url::encode($signature),
            ],
        ];
    }
}
