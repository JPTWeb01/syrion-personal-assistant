<?php

declare(strict_types=1);

namespace Syrion\Relay\Tests;

use Syrion\Relay\Base64Url;
use Syrion\Relay\Http\Response;
use Syrion\Relay\OwnerAuth;
use Syrion\Relay\Tests\Support\RelayTestCase;
use Syrion\Relay\Tests\Support\SoftAuthenticator;

/**
 * Passkey login against the real WebAuthn library, and the sessions it starts.
 */
final class LoginTest extends RelayTestCase
{
    private SoftAuthenticator $passkey;

    protected function setUp(): void
    {
        parent::setUp();
        $this->passkey = new SoftAuthenticator();
        $this->enroll($this->passkey);
    }

    public function testOptionsAskForUserVerificationAndNameNoCredentials(): void
    {
        $response = $this->browser('POST', '/api/auth/login/options', []);
        self::assertSame(200, $response->status);
        $options = $response->json['options'] ?? null;
        self::assertIsArray($options);
        self::assertSame(['rpId', 'timeout', 'userVerification', 'allowCredentials'], array_slice(array_keys($options), 1));
        self::assertSame([self::RP_ID, 120000, 'required', []], array_slice(array_values($options), 1));
        self::assertIsString($options['challenge']);
        self::assertSame(32, strlen((string) Base64Url::decode($options['challenge'])));
    }

    public function testAValidAssertionStartsASession(): void
    {
        $challenge = $this->challenge();
        $response = $this->verify($challenge['challenge_id'], $this->passkey->assert($challenge['challenge'], self::ORIGIN, self::RP_ID));
        self::assertSame(200, $response->status, $response->body());
        self::assertSame($this->passkey->passkeyId, $response->json['passkey_id'] ?? null);
        $now = $this->clock->now();
        self::assertSame([$now, $now + 28800, $now + 900], [
            $response->json['created_at'] ?? null, $response->json['expires_at'] ?? null, $response->json['idle_expires_at'] ?? null,
        ]);
        self::assertMatchesRegularExpression('/^__Host-syrion=[A-Za-z0-9_-]{43}; Max-Age=28800; Path=\/; Secure; HttpOnly; SameSite=Strict$/', $response->cookies[0]);
        self::assertSame(0, $this->rows('login_challenges'));
        // Only the token's hash is stored.
        self::assertSame(1, preg_match('/=([^;]+);/', $response->cookies[0], $match));
        $stored = $this->db->query('SELECT token_hash FROM sessions');
        self::assertNotFalse($stored);
        self::assertSame(hash('sha256', (string) Base64Url::decode($match[1] ?? ''), true), $stored->fetchColumn());
    }

    public function testEachChallengeWorksOnceAndOnlyBeforeItExpires(): void
    {
        $challenge = $this->challenge();
        $assertion = $this->passkey->assert($challenge['challenge'], self::ORIGIN, self::RP_ID);
        self::assertSame(200, $this->verify($challenge['challenge_id'], $assertion)->status);
        $again = $this->passkey->assert($challenge['challenge'], self::ORIGIN, self::RP_ID);
        self::assertError(401, 'login_failed', $this->verify($challenge['challenge_id'], $again));

        $late = $this->challenge();
        $this->clock->advance(OwnerAuth::CHALLENGE_TTL);
        self::assertError(401, 'login_failed', $this->verify($late['challenge_id'], $this->passkey->assert($late['challenge'], self::ORIGIN, self::RP_ID)));

        // A failed try uses the challenge up too.
        $tried = $this->challenge();
        $this->verify($tried['challenge_id'], $this->passkey->assert($tried['challenge'], 'https://evil.example', self::RP_ID));
        self::assertError(401, 'login_failed', $this->verify($tried['challenge_id'], $this->passkey->assert($tried['challenge'], self::ORIGIN, self::RP_ID)));
    }

    public function testAnAssertionForAnotherChallengeFails(): void
    {
        $first = $this->challenge();
        $second = $this->challenge();
        self::assertError(401, 'login_failed', $this->verify($second['challenge_id'], $this->passkey->assert($first['challenge'], self::ORIGIN, self::RP_ID)));
    }

    /**
     * @return iterable<string, array{\Closure(SoftAuthenticator, string): array<string, mixed>}>
     */
    public static function forgeries(): iterable
    {
        yield 'other origin' => [static fn (SoftAuthenticator $p, string $c): array => $p->assert($c, 'https://evil.example', self::RP_ID)];
        yield 'subdomain origin' => [static fn (SoftAuthenticator $p, string $c): array => $p->assert($c, 'https://x.syrion.example', self::RP_ID)];
        yield 'other RP ID' => [static fn (SoftAuthenticator $p, string $c): array => $p->assert($c, self::ORIGIN, 'example')];
        yield 'no user verification' => [static fn (SoftAuthenticator $p, string $c): array => $p->assert($c, self::ORIGIN, self::RP_ID, SoftAuthenticator::UP)];
        yield 'no user presence' => [static fn (SoftAuthenticator $p, string $c): array => $p->assert($c, self::ORIGIN, self::RP_ID, SoftAuthenticator::UV)];
        yield 'registration ceremony' => [static fn (SoftAuthenticator $p, string $c): array => $p->assert($c, self::ORIGIN, self::RP_ID, type: 'webauthn.create')];
        yield 'unenrolled passkey' => [static fn (SoftAuthenticator $p, string $c): array => (new SoftAuthenticator())->assert($c, self::ORIGIN, self::RP_ID)];
        yield 'signature from another key' => [static function (SoftAuthenticator $p, string $c): array {
            $forged = (new SoftAuthenticator())->assert($c, self::ORIGIN, self::RP_ID);
            $forged['id'] = $forged['rawId'] = Base64Url::encode($p->rawId);

            return $forged;
        }];
        yield 'tampered client data' => [static function (SoftAuthenticator $p, string $c): array {
            $assertion = $p->assert($c, self::ORIGIN, self::RP_ID);
            $response = $assertion['response'];
            self::assertIsArray($response);
            $response['clientDataJSON'] = Base64Url::encode(json_encode(['type' => 'webauthn.get', 'challenge' => $c, 'origin' => self::ORIGIN], JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES));
            $assertion['response'] = $response;

            return $assertion;
        }];
        yield 'id and rawId differ' => [static function (SoftAuthenticator $p, string $c): array {
            $assertion = $p->assert($c, self::ORIGIN, self::RP_ID);
            $assertion['id'] = Base64Url::encode(random_bytes(32));

            return $assertion;
        }];
        yield 'not a public key' => [static fn (SoftAuthenticator $p, string $c): array => ['type' => 'password'] + $p->assert($c, self::ORIGIN, self::RP_ID)];
        yield 'not base64url' => [static function (SoftAuthenticator $p, string $c): array {
            $assertion = $p->assert($c, self::ORIGIN, self::RP_ID);
            $assertion['response'] = ['signature' => '***'] + (array) $assertion['response'];

            return $assertion;
        }];
    }

    /**
     * @param \Closure(SoftAuthenticator, string): array<string, mixed> $forge
     */
    #[\PHPUnit\Framework\Attributes\DataProvider('forgeries')]
    public function testForgedAssertionsFailAlike(\Closure $forge): void
    {
        $challenge = $this->challenge();
        self::assertError(401, 'login_failed', $this->verify($challenge['challenge_id'], $forge($this->passkey, $challenge['challenge'])));
        self::assertSame(0, $this->rows('sessions'));
    }

    public function testAReplayedOrRolledBackCounterFails(): void
    {
        $this->login($this->passkey);
        $counter = $this->passkey->counter;
        $challenge = $this->challenge();
        self::assertError(401, 'login_failed', $this->verify($challenge['challenge_id'], $this->passkey->assert($challenge['challenge'], self::ORIGIN, self::RP_ID, counter: $counter)));
        $challenge = $this->challenge();
        self::assertError(401, 'login_failed', $this->verify($challenge['challenge_id'], $this->passkey->assert($challenge['challenge'], self::ORIGIN, self::RP_ID, counter: 0)));
        $this->login($this->passkey);
    }

    public function testPasskeysThatKeepNoCounterStillLogIn(): void
    {
        for ($i = 0; $i < 2; ++$i) {
            $challenge = $this->challenge();
            self::assertSame(200, $this->verify($challenge['challenge_id'], $this->passkey->assert($challenge['challenge'], self::ORIGIN, self::RP_ID, counter: 0))->status);
        }
    }

    public function testFailuresAreRateLimitedPerAddressAndOverall(): void
    {
        for ($i = 0; $i < 10; ++$i) {
            self::assertError(401, 'login_failed', $this->verify(str_repeat('0', 32), []));
        }
        self::assertError(429, 'rate_limited', $this->verify(str_repeat('0', 32), []));
        // Even a good assertion waits out the window.
        $challenge = $this->challenge();
        self::assertError(429, 'rate_limited', $this->verify($challenge['challenge_id'], $this->passkey->assert($challenge['challenge'], self::ORIGIN, self::RP_ID)));
        // Another address isn't blocked until failures from everywhere reach 50.
        for ($i = 0; $i < 40; ++$i) {
            self::assertError(401, 'login_failed', $this->verify(str_repeat('0', 32), [], '198.51.100.' . ($i % 4)));
        }
        self::assertError(429, 'rate_limited', $this->verify(str_repeat('0', 32), [], '192.0.2.1'));
        $this->clock->advance(300);
        $this->login($this->passkey);
    }

    public function testChallengesAreRateLimited(): void
    {
        for ($i = 0; $i < 30; ++$i) {
            $this->challenge();
        }
        self::assertError(429, 'rate_limited', $this->browser('POST', '/api/auth/login/options', []));
    }

    public function testSessionsExpireWhenIdleAndAtTheirLimit(): void
    {
        $login = $this->login($this->passkey);
        $this->clock->advance(899);
        self::assertSame(200, $this->browser('GET', '/api/auth/session', login: $login)->status);
        $this->clock->advance(900);
        self::assertError(401, 'unauthenticated', $this->browser('GET', '/api/auth/session', login: $login));
        self::assertSame(0, $this->rows('sessions'));

        $login = $this->login($this->passkey);
        for ($elapsed = 0; $elapsed < OwnerAuth::SESSION_MAX - 600; $elapsed += 600) {
            $this->clock->advance(600);
            self::assertSame(200, $this->browser('GET', '/api/auth/session', login: $login)->status);
        }
        $this->clock->advance(600);
        self::assertError(401, 'unauthenticated', $this->browser('GET', '/api/auth/session', login: $login));
    }

    public function testUsingASessionWritesAtMostEveryThirtySeconds(): void
    {
        $login = $this->login($this->passkey);
        $start = $this->clock->now();
        $this->clock->advance(29);
        $this->browser('GET', '/api/auth/session', login: $login);
        self::assertSame($start, $this->lastSeen());
        $this->clock->advance(1);
        $response = $this->browser('GET', '/api/auth/session', login: $login);
        self::assertSame($start + 30, $this->lastSeen());
        self::assertSame($start + 30 + 900, $response->json['idle_expires_at'] ?? null);
    }

    public function testLogoutNeedsTheCsrfTokenAndEndsTheSession(): void
    {
        $login = $this->login($this->passkey);
        self::assertError(403, 'csrf', $this->browser('POST', '/api/auth/logout', [], login: ['csrf' => 'wrong'] + $login));
        self::assertError(403, 'csrf', $this->call('POST', '/api/auth/logout', [], ['Origin' => self::ORIGIN], cookies: ['__Host-syrion' => $login['cookie']]));
        $response = $this->browser('POST', '/api/auth/logout', [], login: $login);
        self::assertSame(204, $response->status);
        self::assertStringStartsWith('__Host-syrion=; Max-Age=0;', $response->cookies[0]);
        self::assertError(401, 'unauthenticated', $this->browser('GET', '/api/auth/session', login: $login));
    }

    public function testTheCsrfTokenBelongsToOneSession(): void
    {
        $first = $this->login($this->passkey);
        $second = $this->login($this->passkey);
        self::assertNotSame($first['csrf'], $second['csrf']);
        self::assertError(403, 'csrf', $this->browser('POST', '/api/auth/logout', [], login: ['csrf' => $second['csrf']] + $first));
    }

    public function testGarbageCookiesAreStrangers(): void
    {
        foreach (['', 'x', str_repeat('A', 43), Base64Url::encode(random_bytes(32)), '../../etc'] as $cookie) {
            self::assertError(401, 'unauthenticated', $this->browser('GET', '/api/auth/session', login: ['cookie' => $cookie, 'csrf' => '']));
        }
    }

    public function testRemovingAPasskeyEndsItsSessions(): void
    {
        $other = new SoftAuthenticator();
        $this->enroll($this->passkey, $other);
        $mine = $this->login($this->passkey);
        $theirs = $this->login($other);
        $response = $this->runtime('PUT', '/api/runtime/credentials', ['credentials' => [$other->registration()]]);
        self::assertSame(['credentials' => 1, 'sessions_ended' => 1], $response->json);
        self::assertError(401, 'unauthenticated', $this->browser('GET', '/api/auth/session', login: $mine));
        self::assertSame(200, $this->browser('GET', '/api/auth/session', login: $theirs)->status);
    }

    public function testPushingTheSameSetKeepsSessionsAndCounters(): void
    {
        $login = $this->login($this->passkey);
        $response = $this->runtime('PUT', '/api/runtime/credentials', ['credentials' => [$this->passkey->registration()]]);
        self::assertSame(['credentials' => 1, 'sessions_ended' => 0], $response->json);
        self::assertSame(200, $this->browser('GET', '/api/auth/session', login: $login)->status);
        $challenge = $this->challenge();
        self::assertError(401, 'login_failed', $this->verify($challenge['challenge_id'], $this->passkey->assert($challenge['challenge'], self::ORIGIN, self::RP_ID, counter: 1)));
    }

    /**
     * @param array<string, mixed> $credential
     */
    private function verify(string $challengeId, array $credential, string $ip = self::IP): Response
    {
        return $this->browser('POST', '/api/auth/login/verify', ['challenge_id' => $challengeId, 'credential' => $credential], ip: $ip);
    }

    private function lastSeen(): int
    {
        $row = $this->db->query('SELECT last_seen_at FROM sessions');
        self::assertNotFalse($row);

        return (int) $row->fetchColumn();
    }
}
