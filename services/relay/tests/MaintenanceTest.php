<?php

declare(strict_types=1);

namespace Syrion\Relay\Tests;

use Syrion\Relay\Migrator;
use Syrion\Relay\Purger;
use Syrion\Relay\Queues;
use Syrion\Relay\Tests\Support\RelayTestCase;
use Syrion\Relay\Tests\Support\SoftAuthenticator;

/**
 * Migrations and the purge cron job.
 */
final class MaintenanceTest extends RelayTestCase
{
    public function testMigrationsRunOnceAndAreRecorded(): void
    {
        $migrator = new Migrator($this->db, dirname(__DIR__) . '/migrations', $this->clock);
        self::assertSame([], $migrator->pending());
        self::assertSame([], $migrator->migrate());
        $versions = $this->db->query('SELECT version, name FROM schema_migrations ORDER BY version');
        self::assertNotFalse($versions);
        self::assertSame([['version' => '0001', 'name' => '0001_initial'], ['version' => '0002', 'name' => '0002_pairings']], $versions->fetchAll(\PDO::FETCH_ASSOC));
    }

    public function testAFreshDatabaseMigratesFromNothing(): void
    {
        self::dropAll($this->db);
        try {
            $migrator = new Migrator($this->db, dirname(__DIR__) . '/migrations', $this->clock);
            self::assertSame(['0001', '0002'], $migrator->pending());
            self::assertSame(['0001', '0002'], $migrator->migrate());
            $tables = $this->db->query('SHOW TABLES');
            self::assertNotFalse($tables);
            $names = $tables->fetchAll(\PDO::FETCH_COLUMN);
            sort($names);
            $expected = [...self::TABLES, 'schema_migrations'];
            sort($expected);
            self::assertSame($expected, $names);
        } finally {
            // Leave the shared connection as the other tests expect it.
            (new Migrator($this->db, dirname(__DIR__) . '/migrations', $this->clock))->migrate();
        }
    }

    public function testTheRuntimeTokenTableHoldsOneRow(): void
    {
        $this->expectException(\PDOException::class);
        $this->db->exec("INSERT INTO runtime_token (id, token_hash, created_at) VALUES (2, REPEAT('a', 32), 0)");
    }

    public function testPurgeDeletesOnlyWhatHasExpired(): void
    {
        $this->pair();
        $passkey = new SoftAuthenticator();
        $this->enroll($passkey);
        $login = $this->login($passkey);
        $this->browser('POST', '/api/inbox', ['envelope' => $this->envelope('in', 1)], login: $login);
        $this->runtime('PUT', '/api/runtime/status', ['envelope' => $this->envelope('status', 1)]);
        $this->browser('POST', '/api/auth/login/options', []);
        $purger = new Purger($this->db, $this->clock);

        $nothing = $purger->purge();
        self::assertSame(0, array_sum($nothing));

        $this->clock->advance(Queues::ENVELOPE_TTL);
        $this->browser('POST', '/api/inbox', ['envelope' => $this->envelope('in', 2)], login: $this->login($passkey));
        $deleted = $purger->purge();
        self::assertSame(1, $deleted['envelopes']);
        self::assertSame(1, $deleted['status_snapshots']);
        self::assertSame(1, $deleted['login_challenges']);
        self::assertSame(1, $deleted['sessions'], 'the idle one');
        self::assertSame(0, $deleted['rate_limits']);
        self::assertSame(1, $this->rows('envelopes'));
        self::assertSame(1, $this->rows('sessions'));

        $this->clock->advance(86400);
        self::assertGreaterThan(0, $purger->purge()['rate_limits']);
        self::assertSame(0, $this->rows('rate_limits'));
    }
}
