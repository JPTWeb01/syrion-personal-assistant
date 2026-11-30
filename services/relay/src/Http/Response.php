<?php

declare(strict_types=1);

namespace Syrion\Relay\Http;

final class Response
{
    /** @var array<string, string> */
    public array $headers = [];

    /** @var list<string> Set-Cookie values */
    public array $cookies = [];

    /**
     * @param array<mixed>|null $json null sends no body
     */
    public function __construct(
        public readonly int $status,
        public readonly ?array $json = null,
    ) {
    }

    /**
     * @param array<mixed> $json
     */
    public static function json(array $json, int $status = 200): self
    {
        return new self($status, $json);
    }

    public static function noContent(): self
    {
        return new self(204);
    }

    public function body(): string
    {
        if ($this->json === null) {
            return '';
        }

        return json_encode($this->json, JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES | JSON_PRESERVE_ZERO_FRACTION);
    }

    public function emit(): void
    {
        http_response_code($this->status);
        // Don't advertise the PHP version.
        header_remove('X-Powered-By');
        foreach ($this->headers as $name => $value) {
            header("$name: $value");
        }
        foreach ($this->cookies as $cookie) {
            header("Set-Cookie: $cookie", false);
        }
        $body = $this->body();
        if ($body !== '') {
            header('Content-Type: application/json');
            echo $body;
        }
    }
}
