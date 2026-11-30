<?php

declare(strict_types=1);

namespace Syrion\Relay\Tests\Support;

use PHPUnit\Framework\TestCase;
use Syrion\Relay\App;
use Syrion\Relay\Base64Url;
use Syrion\Relay\Config;
use Syrion\Relay\Db;
use Syrion\Relay\Http\Request;
use Syrion\Relay\Http\Response;
use Syrion\Relay\Migrator;
use Syrion\Relay\Registry;

/**
 * Runs each test against a freshly emptied real database (compose.test.yaml).
 */
abstract class RelayTestCase extends TestCase
{
    public const ORIGIN = 'https://syrion.example';

    public const RP_ID = 'syrion.example';

    public const IP = '203.0.113.5';

    public const DEVICE = '0123456789abcdef0123456789abcdef';

    public const TABLES = [
        'runtime_token', 'owner_credentials', 'devices', 'login_challenges',
        'sessions', 'envelopes', 'status_snapshots', 'rate_limits', 'pairings',
    ];

    private static ?\PDO $shared = null;

    protected \PDO $db;

    protected FakeClock $clock;

    protected Config $config;

    protected App $app;

    protected string $runtimeToken;

    /**
     * A connection to an empty, fully migrated test database, shared by the whole run.
     */
    protected static function connect(): \PDO
    {
        if (self::$shared === null) {
            $dsn = getenv('RELAY_TEST_DSN');
            if (!is_string($dsn) || $dsn === '') {
                self::fail('RELAY_TEST_DSN is not set; run the tests through compose.test.yaml');
            }
            $db = Db::open($dsn, (string) getenv('RELAY_TEST_USER'), (string) getenv('RELAY_TEST_PASSWORD'));
            self::dropAll($db);
            (new Migrator($db, dirname(__DIR__, 2) . '/migrations'))->migrate();
            self::$shared = $db;
        }

        return self::$shared;
    }

    protected static function dropAll(\PDO $db): void
    {
        $db->exec('SET FOREIGN_KEY_CHECKS = 0');
        $tables = $db->query('SHOW TABLES');
        foreach ($tables === false ? [] : $tables->fetchAll(\PDO::FETCH_COLUMN) as $table) {
            $db->exec('DROP TABLE `' . (is_string($table) ? $table : '') . '`');
        }
        $db->exec('SET FOREIGN_KEY_CHECKS = 1');
    }

    protected function setUp(): void
    {
        $this->db = self::connect();
        $this->db->exec('SET FOREIGN_KEY_CHECKS = 0');
        foreach (self::TABLES as $table) {
            $this->db->exec("TRUNCATE TABLE $table");
        }
        $this->db->exec('SET FOREIGN_KEY_CHECKS = 1');
        $this->clock = new FakeClock();
        $this->config = new Config('', '', '', self::ORIGIN, self::RP_ID, str_repeat('k', 32));
        $this->app = new App($this->db, $this->config, $this->clock);
        $this->runtimeToken = random_bytes(32);
        (new Registry($this->db, $this->clock))->setTokenHash(hash('sha256', $this->runtimeToken));
    }

    /**
     * @param array<mixed>|string|null $body
     * @param array<string, string> $headers
     * @param array<string, string> $query
     * @param array<string, string> $cookies
     */
    protected function call(
        string $method,
        string $path,
        array|string|null $body = null,
        array $headers = [],
        array $query = [],
        array $cookies = [],
        string $ip = self::IP,
    ): Response {
        if (is_array($body)) {
            $body = json_encode($body, JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES);
        }
        if ($body !== null && !array_key_exists('Content-Type', $headers)) {
            $headers['Content-Type'] = 'application/json';
        }

        return $this->app->handle(new Request($method, $path, $query, $headers, $cookies, $body ?? '', $ip));
    }

    /**
     * @param array<mixed>|null $body
     * @param array<string, string> $query
     */
    protected function runtime(string $method, string $path, ?array $body = null, array $query = [], ?string $token = null): Response
    {
        return $this->call($method, $path, $body, [
            'Authorization' => 'Bearer ' . Base64Url::encode($token ?? $this->runtimeToken),
        ], $query);
    }

    /**
     * A same-origin request from the owner's browser, signed in as $login when given.
     *
     * @param array<mixed>|null $body
     * @param array<string, string> $query
     * @param array{cookie: string, csrf: string}|null $login
     * @param array<string, string> $headers
     */
    protected function browser(
        string $method,
        string $path,
        ?array $body = null,
        array $query = [],
        ?array $login = null,
        array $headers = [],
        string $ip = self::IP,
    ): Response {
        $headers += ['Sec-Fetch-Site' => 'same-origin'];
        if ($method !== 'GET') {
            $headers += ['Origin' => self::ORIGIN];
        }
        $cookies = [];
        if ($login !== null) {
            $cookies['__Host-syrion'] = $login['cookie'];
            $headers += ['X-CSRF-Token' => $login['csrf']];
        }

        return $this->call($method, $path, $body, $headers, $query, $cookies, $ip);
    }

    protected function enroll(SoftAuthenticator ...$passkeys): void
    {
        $response = $this->runtime('PUT', '/api/runtime/credentials', [
            'credentials' => array_map(static fn (SoftAuthenticator $p): array => $p->registration(), $passkeys),
        ]);
        self::assertSame(200, $response->status, $response->body());
    }

    /**
     * @return array{challenge_id: string, challenge: string}
     */
    protected function challenge(): array
    {
        $options = $this->browser('POST', '/api/auth/login/options', []);
        self::assertSame(200, $options->status, $options->body());

        return [
            'challenge_id' => self::field($options, 'challenge_id'),
            'challenge' => self::field($options, 'options', 'challenge'),
        ];
    }

    /**
     * @return array{cookie: string, csrf: string}
     */
    protected function login(?SoftAuthenticator $passkey = null): array
    {
        if ($passkey === null) {
            $passkey = new SoftAuthenticator();
            $this->enroll($passkey);
        }
        $challenge = $this->challenge();
        $response = $this->browser('POST', '/api/auth/login/verify', [
            'challenge_id' => $challenge['challenge_id'],
            'credential' => $passkey->assert($challenge['challenge'], self::ORIGIN, self::RP_ID),
        ]);
        self::assertSame(200, $response->status, $response->body());
        self::assertCount(1, $response->cookies);
        self::assertSame(1, preg_match('/^__Host-syrion=([A-Za-z0-9_-]+);/', $response->cookies[0], $match));

        return ['cookie' => $match[1] ?? '', 'csrf' => self::field($response, 'csrf_token')];
    }

    protected function pair(string ...$devices): void
    {
        $response = $this->runtime('PUT', '/api/runtime/devices', ['devices' => $devices === [] ? [self::DEVICE] : $devices]);
        self::assertSame(200, $response->status, $response->body());
    }

    /**
     * @return array<string, int|string>
     */
    protected function envelope(string $kind, int $seq, string $device = self::DEVICE, ?int $ts = null): array
    {
        return [
            'v' => 1,
            'kind' => $kind,
            'device' => $device,
            'seq' => $seq,
            'ts' => $ts ?? $this->clock->now(),
            'nonce' => Base64Url::encode(random_bytes(12)),
            'ct' => Base64Url::encode(random_bytes(48)),
        ];
    }

    protected function rows(string $table): int
    {
        $count = $this->db->query("SELECT COUNT(*) FROM $table");
        self::assertNotFalse($count);

        return (int) $count->fetchColumn();
    }

    protected static function error(Response $response): ?string
    {
        $error = $response->json['error'] ?? null;

        return is_string($error) ? $error : null;
    }

    protected static function assertError(int $status, string $error, Response $response): void
    {
        self::assertSame([$status, $error], [$response->status, self::error($response)], $response->body());
    }

    /**
     * A string from the response JSON, by path.
     */
    protected static function field(Response $response, string ...$path): string
    {
        $value = $response->json;
        foreach ($path as $key) {
            $value = is_array($value) ? ($value[$key] ?? null) : null;
        }
        self::assertIsString($value, $response->body());

        return $value;
    }

    /**
     * @return list<array{id: int, envelope: array<string, int|string>}>
     */
    protected static function envelopes(Response $response): array
    {
        self::assertSame(200, $response->status, $response->body());
        $list = $response->json['envelopes'] ?? null;
        self::assertIsArray($list);

        /** @var list<array{id: int, envelope: array<string, int|string>}> $list */
        return $list;
    }
}
