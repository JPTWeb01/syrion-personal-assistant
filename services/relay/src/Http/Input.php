<?php

declare(strict_types=1);

namespace Syrion\Relay\Http;

/**
 * A decoded JSON object with typed getters. Every problem is a 400 bad_request.
 */
final class Input
{
    /**
     * @param array<string, mixed> $values
     */
    private function __construct(private readonly array $values)
    {
    }

    public static function fromBody(string $body): self
    {
        try {
            $values = json_decode($body, true, 16, JSON_THROW_ON_ERROR | JSON_BIGINT_AS_STRING);
        } catch (\JsonException) {
            throw new HttpError(400, 'bad_request');
        }

        return self::object($values);
    }

    public static function object(mixed $values): self
    {
        if (!is_array($values) || ($values !== [] && array_is_list($values))) {
            throw new HttpError(400, 'bad_request');
        }
        /** @var array<string, mixed> $values */
        return new self($values);
    }

    /**
     * @param list<string> $allowed
     */
    public function only(array $allowed): self
    {
        foreach (array_keys($this->values) as $key) {
            if (!in_array($key, $allowed, true)) {
                throw new HttpError(400, 'bad_request');
            }
        }

        return $this;
    }

    public function has(string $key): bool
    {
        return array_key_exists($key, $this->values);
    }

    public function string(string $key, int $maxLength = 4096): string
    {
        $value = $this->values[$key] ?? null;
        if (!is_string($value) || strlen($value) > $maxLength) {
            throw new HttpError(400, 'bad_request');
        }

        return $value;
    }

    public function int(string $key, int $min, int $max): int
    {
        $value = $this->values[$key] ?? null;
        if (!is_int($value) || $value < $min || $value > $max) {
            throw new HttpError(400, 'bad_request');
        }

        return $value;
    }

    public function input(string $key): self
    {
        return self::object($this->values[$key] ?? null);
    }

    /**
     * @return list<mixed>
     */
    public function list(string $key, int $maxItems): array
    {
        $value = $this->values[$key] ?? null;
        if (!is_array($value) || !array_is_list($value) || count($value) > $maxItems) {
            throw new HttpError(400, 'bad_request');
        }

        return $value;
    }

    /**
     * @return array<string, mixed>
     */
    public function all(): array
    {
        return $this->values;
    }
}
