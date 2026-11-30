<?php

declare(strict_types=1);

namespace Syrion\Relay;

/**
 * Settings from config.php, which lives outside the web root and is never committed.
 */
final class Config
{
    /**
     * @param string $origin The dashboard's exact origin, for example https://syrion.josepaulotimbang.com
     * @param string $rpId The passkey RP ID: the origin's host
     * @param string $addressKey 32+ bytes used to hash client addresses for rate limits
     */
    public function __construct(
        public readonly string $dsn,
        public readonly string $dbUser,
        public readonly string $dbPassword,
        public readonly string $origin,
        public readonly string $rpId,
        public readonly string $addressKey,
    ) {
        $parts = parse_url($origin);
        $scheme = $parts['scheme'] ?? '';
        $host = $parts['host'] ?? '';
        $local = $host === 'localhost';
        if (
            $origin !== $scheme . '://' . $host . (isset($parts['port']) ? ':' . $parts['port'] : '')
            || !($scheme === 'https' || ($scheme === 'http' && $local))
        ) {
            throw new \InvalidArgumentException('origin must be https://HOST, or http://localhost[:PORT] for development');
        }
        if ($rpId !== $host) {
            throw new \InvalidArgumentException('rp_id must be the origin\'s host');
        }
        if (strlen($addressKey) < 32) {
            throw new \InvalidArgumentException('address_key must be at least 32 bytes');
        }
    }

    public function secure(): bool
    {
        return str_starts_with($this->origin, 'https://');
    }

    /**
     * @param array<mixed> $values
     */
    public static function fromArray(array $values): self
    {
        $db = $values['db'] ?? null;
        if (!is_array($db)) {
            throw new \InvalidArgumentException('config: db is missing');
        }

        return new self(
            self::string($db, 'dsn'),
            self::string($db, 'user'),
            self::string($db, 'password'),
            self::string($values, 'origin'),
            self::string($values, 'rp_id'),
            self::string($values, 'address_key'),
        );
    }

    public static function load(string $path): self
    {
        if (!is_file($path)) {
            throw new \RuntimeException('config.php not found');
        }
        $values = require $path;
        if (!is_array($values)) {
            throw new \RuntimeException('config.php must return an array');
        }

        return self::fromArray($values);
    }

    /**
     * @param array<mixed> $values
     */
    private static function string(array $values, string $key): string
    {
        $value = $values[$key] ?? null;
        if (!is_string($value)) {
            throw new \InvalidArgumentException("config: $key must be a string");
        }

        return $value;
    }
}
