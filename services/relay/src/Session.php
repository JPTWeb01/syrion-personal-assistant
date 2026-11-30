<?php

declare(strict_types=1);

namespace Syrion\Relay;

final class Session
{
    public function __construct(
        public readonly int $id,
        public readonly string $passkeyId,
        public readonly int $createdAt,
        public readonly int $expiresAt,
        public readonly int $idleExpiresAt,
        public readonly string $csrfToken,
    ) {
    }

    /**
     * @return array<string, int|string>
     */
    public function toArray(): array
    {
        return [
            'passkey_id' => $this->passkeyId,
            'created_at' => $this->createdAt,
            'expires_at' => $this->expiresAt,
            'idle_expires_at' => $this->idleExpiresAt,
            'csrf_token' => $this->csrfToken,
        ];
    }
}
