<?php

declare(strict_types=1);

namespace Syrion\Relay\Tests;

use PHPUnit\Framework\Attributes\DataProvider;
use PHPUnit\Framework\TestCase;
use Syrion\Relay\Base64Url;
use Syrion\Relay\Config;
use Syrion\Relay\Envelope;
use Syrion\Relay\Http\HttpError;
use Syrion\Relay\OwnerAuth;

/**
 * The parts that need no database.
 */
final class UnitTest extends TestCase
{
    public function testBase64UrlRoundTripsAndRefusesNonCanonicalText(): void
    {
        foreach (['', "\0", "\xff\xfe", random_bytes(31), random_bytes(32), random_bytes(33)] as $bytes) {
            self::assertSame($bytes, Base64Url::decode(Base64Url::encode($bytes)));
        }
        foreach (['AA==', 'A', 'AB', 'a+b/', 'ab cd', "AAAA\n"] as $text) {
            self::assertNull(Base64Url::decode($text), $text);
        }
    }

    public function testConfigAcceptsHttpsAndLocalhostOnly(): void
    {
        $key = str_repeat('k', 32);
        self::assertTrue((new Config('', '', '', 'https://syrion.example', 'syrion.example', $key))->secure());
        self::assertFalse((new Config('', '', '', 'http://localhost:8080', 'localhost', $key))->secure());
        foreach ([
            ['http://syrion.example', 'syrion.example', $key],
            ['https://syrion.example/', 'syrion.example', $key],
            ['https://syrion.example', 'example', $key],
            ['https://syrion.example', 'syrion.example', 'short'],
        ] as [$origin, $rpId, $addressKey]) {
            try {
                new Config('', '', '', $origin, $rpId, $addressKey);
                self::fail("accepted $origin $rpId");
            } catch (\InvalidArgumentException) {
                self::addToAssertionCount(1);
            }
        }
    }

    public function testSessionCookieIsHostOnlyAndHidden(): void
    {
        self::assertSame(
            '__Host-syrion=abc; Max-Age=28800; Path=/; Secure; HttpOnly; SameSite=Strict',
            OwnerAuth::cookie('abc', 28800),
        );
    }

    /**
     * @return iterable<string, array{array<string, mixed>, string}>
     */
    public static function badEnvelopes(): iterable
    {
        $good = self::good();
        yield 'version 2' => [['v' => 2] + $good, 'bad_request'];
        yield 'extra field' => [$good + ['type' => 'chat'], 'bad_request'];
        yield 'seq 0' => [['seq' => 0] + $good, 'bad_request'];
        yield 'seq as string' => [['seq' => '1'] + $good, 'bad_request'];
        yield 'seq past 2^53' => [['seq' => Envelope::MAX_SEQ + 1] + $good, 'bad_request'];
        yield 'unknown kind' => [['kind' => 'cmd'] + $good, 'bad_envelope'];
        yield 'upper-case device' => [['device' => strtoupper($good['device'])] + $good, 'bad_envelope'];
        yield 'short nonce' => [['nonce' => Base64Url::encode(random_bytes(11))] + $good, 'bad_envelope'];
        yield 'padded nonce' => [['nonce' => base64_encode(random_bytes(12)) . '='] + $good, 'bad_request'];
        yield 'short ciphertext' => [['ct' => Base64Url::encode(random_bytes(15))] + $good, 'bad_envelope'];
        yield 'huge ciphertext' => [['ct' => str_repeat('A', Envelope::MAX_CT + 4)] + $good, 'bad_request'];
        yield 'other kind' => [['kind' => 'out'] + $good, 'wrong_kind'];
        yield 'from the past' => [['ts' => 1_000 - Envelope::MAX_SKEW - 1] + $good, 'clock_skew'];
        yield 'from the future' => [['ts' => 1_000 + Envelope::MAX_SKEW + 1] + $good, 'clock_skew'];
    }

    /**
     * @param array<string, mixed> $envelope
     */
    #[DataProvider('badEnvelopes')]
    public function testEnvelopeRefuses(array $envelope, string $error): void
    {
        try {
            Envelope::parse($envelope, 'in', 1_000);
            self::fail('accepted');
        } catch (HttpError $refusal) {
            self::assertSame([400, $error], [$refusal->status, $refusal->error]);
        }
    }

    public function testEnvelopeAcceptsTheEdgesAndRoundTrips(): void
    {
        foreach ([
            self::good(),
            ['ts' => 1_000 - Envelope::MAX_SKEW, 'seq' => Envelope::MAX_SEQ] + self::good(),
            ['ts' => 1_000 + Envelope::MAX_SKEW, 'ct' => Base64Url::encode(random_bytes(32769))] + self::good(),
        ] as $value) {
            $parsed = Envelope::parse($value, 'in', 1_000)->toArray();
            ksort($value);
            ksort($parsed);
            self::assertSame($value, $parsed);
        }
    }

    /**
     * @return array{v: int, kind: string, device: string, seq: int, ts: int, nonce: string, ct: string}
     */
    private static function good(): array
    {
        return [
            'v' => 1,
            'kind' => 'in',
            'device' => '0123456789abcdef0123456789abcdef',
            'seq' => 1,
            'ts' => 1_000,
            'nonce' => Base64Url::encode(random_bytes(12)),
            'ct' => Base64Url::encode(random_bytes(16)),
        ];
    }
}
