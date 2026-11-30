<?php

declare(strict_types=1);

namespace Syrion\Relay\Http;

/**
 * A refusal with a stable error code. The message is never shown; only the code is.
 */
final class HttpError extends \RuntimeException
{
    /**
     * @param array<string, string> $headers
     */
    public function __construct(
        public readonly int $status,
        public readonly string $error,
        public readonly array $headers = [],
    ) {
        parent::__construct($error);
    }
}
