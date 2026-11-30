<?php

declare(strict_types=1);

namespace Syrion\Relay\Tests;

use Syrion\Relay\Base64Url;
use Syrion\Relay\Tests\Support\RelayTestCase;
use Syrion\Relay\Tests\Support\SoftAuthenticator;

/**
 * The device token and what only the runtime may set.
 */
final class RuntimeTest extends RelayTestCase
{
    public function testTheDeviceTokenIsRequired(): void
    {
        $none = $this->call('GET', '/api/runtime/inbox');
        self::assertError(401, 'unauthenticated', $none);
        self::assertSame('Bearer', $none->headers['WWW-Authenticate']);
        self::assertError(401, 'unauthenticated', $this->runtime('GET', '/api/runtime/inbox', token: random_bytes(32)));
        self::assertError(401, 'unauthenticated', $this->runtime('GET', '/api/runtime/inbox', token: substr($this->runtimeToken, 0, 31)));
        foreach (['Basic abc', 'Bearer', 'bearer ' . Base64Url::encode($this->runtimeToken), 'Bearer ' . base64_encode($this->runtimeToken) . '='] as $header) {
            self::assertError(401, 'unauthenticated', $this->call('GET', '/api/runtime/inbox', headers: ['Authorization' => $header]));
        }
        self::assertSame(200, $this->runtime('GET', '/api/runtime/inbox')->status);
    }

    public function testABrowserCantUseTheRuntimeEndpoints(): void
    {
        $response = $this->call('GET', '/api/runtime/inbox', headers: [
            'Authorization' => 'Bearer ' . Base64Url::encode($this->runtimeToken),
            'Origin' => self::ORIGIN,
        ]);
        self::assertError(403, 'origin', $response);
        // And a browser session is no use there.
        $login = $this->login();
        self::assertError(401, 'unauthenticated', $this->browser('GET', '/api/runtime/inbox', login: $login, headers: ['Sec-Fetch-Site' => 'none']));
    }

    public function testWrongTokensAreRateLimited(): void
    {
        for ($i = 0; $i < 20; ++$i) {
            $this->runtime('GET', '/api/runtime/inbox', token: random_bytes(32));
        }
        self::assertError(429, 'rate_limited', $this->runtime('GET', '/api/runtime/inbox'));
        $this->clock->advance(300);
        self::assertSame(200, $this->runtime('GET', '/api/runtime/inbox')->status);
    }

    public function testTheRuntimeCanRotateItsToken(): void
    {
        $next = random_bytes(32);
        self::assertError(400, 'bad_request', $this->runtime('PUT', '/api/runtime/token', ['token_hash' => 'not hex']));
        self::assertError(400, 'bad_request', $this->runtime('PUT', '/api/runtime/token', ['token_hash' => strtoupper(hash('sha256', $next))]));
        self::assertSame(204, $this->runtime('PUT', '/api/runtime/token', ['token_hash' => hash('sha256', $next)])->status);
        self::assertError(401, 'unauthenticated', $this->runtime('GET', '/api/runtime/inbox'));
        self::assertSame(200, $this->runtime('GET', '/api/runtime/inbox', token: $next)->status);
        self::assertSame(1, $this->rows('runtime_token'));
    }

    public function testWithNoTokenSetNothingGetsIn(): void
    {
        $this->db->exec('DELETE FROM runtime_token');
        self::assertError(401, 'unauthenticated', $this->runtime('GET', '/api/runtime/inbox'));
    }

    public function testOnlySupportedPasskeysAreAccepted(): void
    {
        $good = (new SoftAuthenticator())->registration();
        $p384 = openssl_pkey_new(['private_key_type' => OPENSSL_KEYTYPE_EC, 'curve_name' => 'secp384r1']);
        $rsa1024 = openssl_pkey_new(['private_key_type' => OPENSSL_KEYTYPE_RSA, 'private_key_bits' => 1024]);
        $rsa2048 = openssl_pkey_new(['private_key_type' => OPENSSL_KEYTYPE_RSA, 'private_key_bits' => 2048]);
        self::assertNotFalse($p384);
        self::assertNotFalse($rsa1024);
        self::assertNotFalse($rsa2048);
        $pem = static function (\OpenSSLAsymmetricKey $key): string {
            $details = openssl_pkey_get_details($key);
            self::assertIsArray($details);
            self::assertIsString($details['key']);

            return $details['key'];
        };
        $refused = [
            'P-384' => ['public_key' => $pem($p384)] + $good,
            'RSA-1024' => ['public_key' => $pem($rsa1024)] + $good,
            'not a key' => ['public_key' => "-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n"] + $good,
            'private key' => ['public_key' => (static function (\OpenSSLAsymmetricKey $key): string {
                openssl_pkey_export($key, $out);
                self::assertIsString($out);

                return $out;
            })($rsa2048)] + $good,
            'short id' => ['credential_id' => Base64Url::encode(random_bytes(15))] + $good,
            'padded id' => ['credential_id' => base64_encode(random_bytes(32))] + $good,
            'bad passkey id' => ['passkey_id' => 'x'] + $good,
            'extra field' => $good + ['sign_count' => 0],
        ];
        foreach ($refused as $why => $credential) {
            $response = $this->runtime('PUT', '/api/runtime/credentials', ['credentials' => [$credential]]);
            self::assertContains($response->status, [400], $why);
            self::assertContains(self::error($response), ['bad_credential', 'bad_request'], $why);
        }
        self::assertSame(0, $this->rows('owner_credentials'));
        $accepted = $this->runtime('PUT', '/api/runtime/credentials', ['credentials' => [
            $good,
            ['public_key' => $pem($rsa2048)] + (new SoftAuthenticator())->registration(),
        ]]);
        self::assertSame(['credentials' => 2, 'sessions_ended' => 0], $accepted->json);
    }

    public function testCredentialsMustBeDistinctAndFew(): void
    {
        $one = (new SoftAuthenticator())->registration();
        self::assertError(400, 'bad_credential', $this->runtime('PUT', '/api/runtime/credentials', ['credentials' => [$one, $one]]));
        $sameKey = ['passkey_id' => bin2hex(random_bytes(16))] + $one;
        self::assertError(400, 'bad_credential', $this->runtime('PUT', '/api/runtime/credentials', ['credentials' => [$one, $sameKey]]));
        $many = array_map(static fn (): array => (new SoftAuthenticator())->registration(), range(1, 21));
        self::assertError(400, 'bad_request', $this->runtime('PUT', '/api/runtime/credentials', ['credentials' => $many]));
        self::assertSame(0, $this->rows('owner_credentials'));
    }

    public function testAnEmptyCredentialListLocksTheBrowserOut(): void
    {
        $login = $this->login();
        self::assertSame(['credentials' => 0, 'sessions_ended' => 1], $this->runtime('PUT', '/api/runtime/credentials', ['credentials' => []])->json);
        self::assertError(401, 'unauthenticated', $this->browser('GET', '/api/auth/session', login: $login));
    }

    public function testDevicesAreValidated(): void
    {
        foreach ([['x'], [strtoupper(self::DEVICE)], [self::DEVICE, self::DEVICE], [1], array_map(static fn (): string => bin2hex(random_bytes(16)), range(1, 21))] as $devices) {
            self::assertError(400, 'bad_request', $this->runtime('PUT', '/api/runtime/devices', ['devices' => $devices]));
        }
        $this->pair();
        self::assertSame(['devices' => 1, 'removed' => 0], $this->runtime('PUT', '/api/runtime/devices', ['devices' => [self::DEVICE]])->json);
        self::assertSame(['devices' => 0, 'removed' => 1], $this->runtime('PUT', '/api/runtime/devices', ['devices' => []])->json);
    }

    public function testUnknownFieldsAreRefused(): void
    {
        self::assertError(400, 'bad_request', $this->runtime('PUT', '/api/runtime/devices', ['devices' => [], 'admin' => true]));
        self::assertError(400, 'bad_request', $this->runtime('PUT', '/api/runtime/token', ['token_hash' => hash('sha256', 'x'), 'x' => 1]));
    }
}
