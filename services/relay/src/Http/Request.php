<?php

declare(strict_types=1);

namespace Syrion\Relay\Http;

final class Request
{
    /** The largest body any route accepts; larger bodies are refused unread. */
    public const MAX_BODY = 262144;

    /** @var array<string, string> */
    private array $headers = [];

    /**
     * @param array<string, string> $query
     * @param array<string, string> $headers names in any case
     * @param array<string, string> $cookies
     */
    public function __construct(
        public readonly string $method,
        public readonly string $path,
        public readonly array $query = [],
        array $headers = [],
        public readonly array $cookies = [],
        public readonly string $body = '',
        public readonly string $remoteAddr = '',
        public readonly bool $bodyTooLarge = false,
    ) {
        foreach ($headers as $name => $value) {
            $this->headers[strtolower($name)] = $value;
        }
    }

    public function header(string $name): ?string
    {
        return $this->headers[strtolower($name)] ?? null;
    }

    public static function fromGlobals(): self
    {
        $headers = [];
        foreach ($_SERVER as $key => $value) {
            if (!is_string($value)) {
                continue;
            }
            if (str_starts_with($key, 'HTTP_')) {
                $headers[str_replace('_', '-', substr($key, 5))] = $value;
            } elseif ($key === 'CONTENT_TYPE' || $key === 'CONTENT_LENGTH') {
                $headers[str_replace('_', '-', $key)] = $value;
            }
        }
        $length = (int) ($headers['CONTENT-LENGTH'] ?? 0);
        $tooLarge = $length > self::MAX_BODY;
        $body = '';
        if (!$tooLarge) {
            $read = file_get_contents('php://input', false, null, 0, self::MAX_BODY + 1);
            $body = $read === false ? '' : $read;
            $tooLarge = strlen($body) > self::MAX_BODY;
        }
        $uri = is_string($_SERVER['REQUEST_URI'] ?? null) ? $_SERVER['REQUEST_URI'] : '/';
        $path = parse_url($uri, PHP_URL_PATH);

        return new self(
            is_string($_SERVER['REQUEST_METHOD'] ?? null) ? $_SERVER['REQUEST_METHOD'] : 'GET',
            is_string($path) ? $path : '/',
            self::strings($_GET),
            $headers,
            self::strings($_COOKIE),
            $tooLarge ? '' : $body,
            is_string($_SERVER['REMOTE_ADDR'] ?? null) ? $_SERVER['REMOTE_ADDR'] : '',
            $tooLarge,
        );
    }

    /**
     * @param array<mixed> $values
     * @return array<string, string>
     */
    private static function strings(array $values): array
    {
        $out = [];
        foreach ($values as $key => $value) {
            if (is_string($key) && is_string($value)) {
                $out[$key] = $value;
            }
        }

        return $out;
    }
}
