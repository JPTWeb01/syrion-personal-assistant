<?php

declare(strict_types=1);

namespace Syrion\Relay;

/**
 * Deletes what has expired. Run from cron every five minutes (DEPLOYMENT §2). Expired rows are
 * never served even before this runs; purging only keeps the tables small.
 */
final class Purger
{
    public function __construct(
        private readonly \PDO $db,
        private readonly Clock $clock = new SystemClock(),
    ) {
    }

    /**
     * @return array<string, int> rows deleted per table
     */
    public function purge(): array
    {
        $now = $this->clock->now();
        $deleted = [];
        $run = function (string $table, string $sql, array $args) use (&$deleted): void {
            $statement = $this->db->prepare($sql);
            $statement->execute($args);
            $deleted[$table] = $statement->rowCount();
        };
        $run('envelopes', 'DELETE FROM envelopes WHERE expires_at <= ?', [$now]);
        $run('status_snapshots', 'DELETE FROM status_snapshots WHERE expires_at <= ?', [$now]);
        $run('pairings', 'DELETE FROM pairings WHERE expires_at <= ?', [$now]);
        $run('login_challenges', 'DELETE FROM login_challenges WHERE expires_at <= ?', [$now]);
        $run(
            'sessions',
            'DELETE FROM sessions WHERE expires_at <= ? OR last_seen_at <= ?',
            [$now, $now - OwnerAuth::SESSION_IDLE],
        );
        // The longest window is five minutes; a day keeps recent counts for diagnosis.
        $run('rate_limits', 'DELETE FROM rate_limits WHERE window_start <= ?', [$now - 86400]);

        return $deleted;
    }
}
