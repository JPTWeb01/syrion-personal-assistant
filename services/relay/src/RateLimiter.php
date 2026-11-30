<?php

declare(strict_types=1);

namespace Syrion\Relay;

use Syrion\Relay\Http\HttpError;

/**
 * Fixed-window counters in MySQL. A shared host has no shared memory between requests, and one
 * small upsert per counted request is cheap.
 */
final class RateLimiter
{
    public function __construct(
        private readonly \PDO $db,
        private readonly Clock $clock,
        private readonly string $addressKey,
    ) {
    }

    /**
     * A bucket name for a client address. Addresses are never stored, only a keyed hash.
     */
    public function address(string $prefix, string $remoteAddr): string
    {
        return $prefix . ':' . substr(hash_hmac('sha256', $remoteAddr, $this->addressKey), 0, 32);
    }

    /**
     * Counts one hit and refuses with 429 once the window already has $limit hits.
     */
    public function hit(string $bucket, int $limit, int $window): void
    {
        if ($this->count($bucket, $window) >= $limit) {
            throw $this->refusal($window);
        }
        $this->add($bucket, $window);
    }

    /**
     * Refuses with 429 if the window has $limit hits, without counting this request.
     */
    public function check(string $bucket, int $limit, int $window): void
    {
        if ($this->count($bucket, $window) >= $limit) {
            throw $this->refusal($window);
        }
    }

    public function add(string $bucket, int $window): void
    {
        $this->db->prepare(
            'INSERT INTO rate_limits (bucket, window_start, hits) VALUES (?, ?, 1)
             ON DUPLICATE KEY UPDATE hits = hits + 1'
        )->execute([$bucket, $this->start($window)]);
    }

    public function count(string $bucket, int $window): int
    {
        $statement = $this->db->prepare('SELECT hits FROM rate_limits WHERE bucket = ? AND window_start = ?');
        $statement->execute([$bucket, $this->start($window)]);
        $hits = $statement->fetchColumn();

        return is_numeric($hits) ? (int) $hits : 0;
    }

    private function start(int $window): int
    {
        $now = $this->clock->now();

        return $now - ($now % $window);
    }

    private function refusal(int $window): HttpError
    {
        $now = $this->clock->now();

        return new HttpError(429, 'rate_limited', ['Retry-After' => (string) ($window - ($now % $window))]);
    }
}
