<?php

declare(strict_types=1);

namespace Syrion\Relay\Tests;

use Syrion\Relay\App;
use Syrion\Relay\Config;
use Syrion\Relay\Http\Request;
use Syrion\Relay\Tests\Support\RelayTestCase;

/**
 * Routing, request checks and the headers every response carries.
 */
final class HttpTest extends RelayTestCase
{
    public function testHealthNeedsNoCaller(): void
    {
        $response = $this->call('GET', '/api/health');
        self::assertSame([200, ['status' => 'ok']], [$response->status, $response->json]);
    }

    public function testUnknownPathsAndMethodsAreRefused(): void
    {
        self::assertError(404, 'not_found', $this->call('GET', '/api/nope'));
        self::assertError(404, 'not_found', $this->call('GET', '/api/health/'));
        $response = $this->call('DELETE', '/api/outbox');
        self::assertError(405, 'method_not_allowed', $response);
        self::assertSame('GET', $response->headers['Allow']);
    }

    public function testEveryResponseCarriesTheSecurityHeaders(): void
    {
        foreach ([$this->call('GET', '/api/health'), $this->call('GET', '/api/nope'), $this->browser('GET', '/api/auth/session')] as $response) {
            self::assertSame('no-store', $response->headers['Cache-Control']);
            self::assertSame('nosniff', $response->headers['X-Content-Type-Options']);
            self::assertSame('no-referrer', $response->headers['Referrer-Policy']);
            self::assertSame('DENY', $response->headers['X-Frame-Options']);
            self::assertSame('same-origin', $response->headers['Cross-Origin-Resource-Policy']);
            self::assertStringStartsWith("default-src 'none'; frame-ancestors 'none'", $response->headers['Content-Security-Policy']);
            self::assertSame('max-age=63072000', $response->headers['Strict-Transport-Security']);
        }
        $local = new App($this->db, new Config('', '', '', 'http://localhost:3000', 'localhost', str_repeat('k', 32)), $this->clock);
        self::assertArrayNotHasKey('Strict-Transport-Security', $local->handle(new Request('GET', '/api/health'))->headers);
    }

    public function testBodiesMustBeJson(): void
    {
        self::assertError(415, 'unsupported_media_type', $this->browser('POST', '/api/auth/login/options', [], headers: ['Content-Type' => 'text/plain']));
        self::assertError(415, 'unsupported_media_type', $this->call('POST', '/api/auth/login/options', '{}', ['Content-Type' => 'application/x-www-form-urlencoded', 'Origin' => self::ORIGIN]));
        self::assertSame(200, $this->browser('POST', '/api/auth/login/options', [], headers: ['Content-Type' => 'application/json; charset=utf-8'])->status);
    }

    public function testBrowserBodiesAreCappedBelowRuntimeBodies(): void
    {
        $big = ['padding' => str_repeat('a', App::MAX_BROWSER_BODY)];
        self::assertError(413, 'too_large', $this->browser('POST', '/api/inbox', $big));
        // The runtime may send more; this one fails later, on its shape.
        self::assertError(400, 'bad_request', $this->runtime('PUT', '/api/runtime/status', $big));
        $tooBig = new Request('PUT', '/api/runtime/status', bodyTooLarge: true);
        self::assertError(413, 'too_large', $this->app->handle($tooBig));
    }

    public function testBrowserCallsMustBeSameOrigin(): void
    {
        $options = fn (array $headers) => $this->call('POST', '/api/auth/login/options', [], $headers);
        self::assertError(403, 'origin', $options([]));
        self::assertError(403, 'origin', $options(['Origin' => 'https://evil.example']));
        self::assertError(403, 'origin', $options(['Origin' => 'https://syrion.example.evil.example']));
        self::assertError(403, 'origin', $options(['Origin' => 'null']));
        self::assertError(403, 'origin', $options(['Origin' => self::ORIGIN, 'Sec-Fetch-Site' => 'same-site']));
        self::assertError(403, 'origin', $options(['Origin' => self::ORIGIN, 'Sec-Fetch-Site' => 'cross-site']));
        self::assertSame(200, $options(['Origin' => self::ORIGIN])->status);
        // A GET has no Origin from the same origin, but a cross-site one is still refused.
        self::assertError(403, 'origin', $this->call('GET', '/api/auth/session', headers: ['Sec-Fetch-Site' => 'cross-site']));
        self::assertError(403, 'origin', $this->call('GET', '/api/auth/session', headers: ['Origin' => 'https://evil.example']));
    }

    public function testMalformedJsonIsABadRequest(): void
    {
        $login = $this->login();
        foreach (['{', '[]', '"x"', '{"envelope":1,"envelope":2', str_repeat('[', 20) . str_repeat(']', 20)] as $body) {
            $response = $this->call('POST', '/api/inbox', $body, [
                'Origin' => self::ORIGIN, 'X-CSRF-Token' => $login['csrf'],
            ], cookies: ['__Host-syrion' => $login['cookie']]);
            self::assertError(400, 'bad_request', $response);
        }
    }

    public function testBrowserRequestsAreRateLimitedPerAddress(): void
    {
        $this->db->prepare('INSERT INTO rate_limits (bucket, window_start, hits) VALUES (?, ?, 600)')->execute([
            'ip:' . substr(hash_hmac('sha256', self::IP, str_repeat('k', 32)), 0, 32),
            $this->clock->now() - ($this->clock->now() % 60),
        ]);
        $response = $this->browser('GET', '/api/auth/session');
        self::assertError(429, 'rate_limited', $response);
        self::assertMatchesRegularExpression('/^[1-9][0-9]*$/', $response->headers['Retry-After']);
        self::assertError(401, 'unauthenticated', $this->browser('GET', '/api/auth/session', ip: '198.51.100.7'));
        self::assertSame(2, $this->rows('rate_limits'));
        $buckets = $this->db->query('SELECT bucket FROM rate_limits');
        self::assertNotFalse($buckets);
        foreach ($buckets->fetchAll(\PDO::FETCH_COLUMN) as $bucket) {
            self::assertIsString($bucket);
            self::assertStringNotContainsString('198.51', $bucket);
        }
    }
}
