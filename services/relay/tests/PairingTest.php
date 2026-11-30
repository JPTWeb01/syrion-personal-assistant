<?php

declare(strict_types=1);

namespace Syrion\Relay\Tests;

use Syrion\Relay\Base64Url;
use Syrion\Relay\Pairings;
use Syrion\Relay\Purger;
use Syrion\Relay\Tests\Support\RelayTestCase;

/**
 * Device pairing (ADR-0025): the relay only carries the sealed request and reply.
 */
final class PairingTest extends RelayTestCase
{
    private const ID = 'fedcba9876543210fedcba9876543210';

    private static function blob(): string
    {
        return Base64Url::encode(random_bytes(200));
    }

    /**
     * @return list<array<string, mixed>>
     */
    private function pending(): array
    {
        $response = $this->runtime('GET', '/api/runtime/pair');
        self::assertSame(200, $response->status, $response->body());
        $list = $response->json['pairings'] ?? null;
        self::assertIsArray($list);

        /** @var list<array<string, mixed>> $list */
        return $list;
    }

    public function testAPhoneWithoutASessionCanPostAndReadItsPairing(): void
    {
        $request = self::blob();
        $posted = $this->browser('POST', '/api/pair', ['id' => self::ID, 'request' => $request]);
        self::assertSame(201, $posted->status, $posted->body());
        self::assertSame(Pairings::TTL, $posted->json['expires_in'] ?? null);

        $waiting = $this->browser('GET', '/api/pair', query: ['id' => self::ID]);
        self::assertSame(200, $waiting->status);
        self::assertSame(['reply' => null], $waiting->json);

        self::assertSame(
            [['id' => self::ID, 'request' => $request, 'answered' => false, 'created_at' => $this->clock->now()]],
            $this->pending(),
        );

        $reply = self::blob();
        self::assertSame(204, $this->runtime('PUT', '/api/runtime/pair', ['id' => self::ID, 'reply' => $reply])->status);
        self::assertSame(['reply' => $reply], $this->browser('GET', '/api/pair', query: ['id' => self::ID])->json);
        self::assertTrue($this->pending()[0]['answered'] ?? null);

        // The runtime answers again once the owner has decided, and then deletes it.
        $final = self::blob();
        self::assertSame(204, $this->runtime('PUT', '/api/runtime/pair', ['id' => self::ID, 'reply' => $final])->status);
        self::assertSame(204, $this->runtime('PUT', '/api/runtime/pair', ['id' => self::ID, 'reply' => $final])->status, 'the same reply again');
        self::assertSame(['reply' => $final], $this->browser('GET', '/api/pair', query: ['id' => self::ID])->json);
        self::assertSame(['deleted' => true], $this->runtime('POST', '/api/runtime/pair/delete', ['id' => self::ID])->json);
        self::assertSame(['deleted' => false], $this->runtime('POST', '/api/runtime/pair/delete', ['id' => self::ID])->json);
        self::assertError(404, 'not_found', $this->browser('GET', '/api/pair', query: ['id' => self::ID]));
    }

    public function testALivePairingIsNeverReplaced(): void
    {
        $first = self::blob();
        $this->browser('POST', '/api/pair', ['id' => self::ID, 'request' => $first]);
        self::assertError(409, 'duplicate', $this->browser('POST', '/api/pair', ['id' => self::ID, 'request' => self::blob()]));
        self::assertSame($first, $this->pending()[0]['request'] ?? null);
    }

    public function testPairingsExpireAfterTenMinutes(): void
    {
        $this->browser('POST', '/api/pair', ['id' => self::ID, 'request' => self::blob()]);
        $this->clock->advance(Pairings::TTL);
        self::assertError(404, 'not_found', $this->browser('GET', '/api/pair', query: ['id' => self::ID]));
        self::assertSame([], $this->pending());
        self::assertError(404, 'not_found', $this->runtime('PUT', '/api/runtime/pair', ['id' => self::ID, 'reply' => self::blob()]));
        // The same ID can be used again once the old one has expired, and the purge removes it.
        self::assertSame(201, $this->browser('POST', '/api/pair', ['id' => self::ID, 'request' => self::blob()])->status);
        $this->clock->advance(Pairings::TTL);
        self::assertSame(1, (new Purger($this->db, $this->clock))->purge()['pairings']);
        self::assertSame(0, $this->rows('pairings'));
    }

    public function testBadPairingRequestsAreRefused(): void
    {
        $cases = [
            ['id' => 'not hex', 'request' => self::blob()],
            ['id' => strtoupper(self::ID), 'request' => self::blob()],
            ['id' => self::ID, 'request' => ''],
            ['id' => self::ID, 'request' => 'has spaces and = padding'],
            ['id' => self::ID, 'request' => self::blob(), 'extra' => 1],
            ['id' => self::ID],
            ['id' => self::ID, 'request' => 42],
        ];
        foreach ($cases as $body) {
            self::assertError(400, 'bad_request', $this->browser('POST', '/api/pair', $body));
        }
        self::assertError(413, 'too_large', $this->browser('POST', '/api/pair', ['id' => self::ID, 'request' => str_repeat('a', 8200)]));
        self::assertError(400, 'bad_request', $this->browser('POST', '/api/pair', ['id' => self::ID, 'request' => str_repeat('a', Pairings::MAX_BLOB + 1)]));
        self::assertError(400, 'bad_request', $this->browser('GET', '/api/pair', query: ['id' => 'x']));
        self::assertSame(0, $this->rows('pairings'));
    }

    public function testPairingIsSameOriginOnly(): void
    {
        $body = ['id' => self::ID, 'request' => self::blob()];
        self::assertError(403, 'origin', $this->browser('POST', '/api/pair', $body, headers: ['Origin' => 'https://evil.example']));
        self::assertError(403, 'origin', $this->call('POST', '/api/pair', $body));
        self::assertError(403, 'origin', $this->browser('GET', '/api/pair', query: ['id' => self::ID], headers: ['Sec-Fetch-Site' => 'cross-site']));
        self::assertSame(0, $this->rows('pairings'));
    }

    public function testOnlyTheRuntimeSeesAndAnswersPairings(): void
    {
        $this->browser('POST', '/api/pair', ['id' => self::ID, 'request' => self::blob()]);
        self::assertError(401, 'unauthenticated', $this->call('GET', '/api/runtime/pair'));
        self::assertError(401, 'unauthenticated', $this->runtime('PUT', '/api/runtime/pair', ['id' => self::ID, 'reply' => self::blob()], token: random_bytes(32)));
        self::assertError(403, 'origin', $this->call('PUT', '/api/runtime/pair', ['id' => self::ID, 'reply' => self::blob()], headers: [
            'Authorization' => 'Bearer ' . Base64Url::encode($this->runtimeToken),
            'Origin' => self::ORIGIN,
        ]));
        // The phone's route takes no reply.
        self::assertError(405, 'method_not_allowed', $this->browser('PUT', '/api/pair', ['id' => self::ID, 'reply' => self::blob()]));
        self::assertSame(['reply' => null], $this->browser('GET', '/api/pair', query: ['id' => self::ID])->json);
    }

    public function testPairingRequestsAreRateLimitedPerAddressAndInAll(): void
    {
        for ($i = 0; $i < 10; ++$i) {
            self::assertSame(201, $this->browser('POST', '/api/pair', ['id' => sprintf('%032x', $i), 'request' => self::blob()])->status);
        }
        $limited = $this->browser('POST', '/api/pair', ['id' => sprintf('%032x', 99), 'request' => self::blob()]);
        self::assertError(429, 'rate_limited', $limited);
        self::assertArrayHasKey('Retry-After', $limited->headers);

        // Ten more addresses fill the pending limit before the overall rate limit.
        for ($i = 10; $i < Pairings::MAX_PENDING; ++$i) {
            $response = $this->browser('POST', '/api/pair', ['id' => sprintf('%032x', $i), 'request' => self::blob()], ip: '198.51.100.' . $i);
            self::assertSame(201, $response->status, $response->body());
        }
        self::assertError(429, 'queue_full', $this->browser('POST', '/api/pair', ['id' => sprintf('%032x', 98), 'request' => self::blob()], ip: '198.51.100.200'));
        self::assertSame(Pairings::MAX_PENDING, $this->rows('pairings'));

        // In all, at most 60 requests in five minutes, wherever they come from.
        $this->db->exec('DELETE FROM pairings');
        for ($i = 0; $i < 60 - Pairings::MAX_PENDING - 1; ++$i) {
            $this->browser('POST', '/api/pair', ['id' => self::ID, 'request' => 'x'], ip: '192.0.2.' . $i);
        }
        self::assertError(429, 'rate_limited', $this->browser('POST', '/api/pair', ['id' => sprintf('%032x', 97), 'request' => self::blob()], ip: '192.0.2.250'));
    }
}
