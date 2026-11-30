<?php

declare(strict_types=1);

namespace Syrion\Relay;

/**
 * Applies migrations/NNNN_name.sql in order, once each. Forward only: the relay holds nothing
 * that can't be recreated, so a bad release is fixed with a new migration.
 */
final class Migrator
{
    public function __construct(
        private readonly \PDO $db,
        private readonly string $directory,
        private readonly Clock $clock = new SystemClock(),
    ) {
    }

    /**
     * @return list<string> the versions applied by this call
     */
    public function migrate(): array
    {
        $this->db->exec(
            'CREATE TABLE IF NOT EXISTS schema_migrations (
                version CHAR(4) NOT NULL PRIMARY KEY,
                name VARCHAR(100) NOT NULL,
                applied_at BIGINT NOT NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin'
        );
        $applied = $this->applied();
        $done = [];
        foreach ($this->available() as $version => $file) {
            if (in_array($version, $applied, true)) {
                continue;
            }
            $sql = file_get_contents($file);
            if ($sql === false) {
                throw new \RuntimeException("can't read $file");
            }
            // MySQL commits DDL implicitly, so each statement runs on its own; a failure stops
            // before the version is recorded and the next run reports it again.
            foreach (self::statements($sql) as $statement) {
                $this->db->exec($statement);
            }
            $this->db->prepare('INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)')
                ->execute([$version, basename($file, '.sql'), $this->clock->now()]);
            $done[] = $version;
        }

        return $done;
    }

    /**
     * @return list<string>
     */
    public function pending(): array
    {
        $applied = $this->tableExists() ? $this->applied() : [];

        return array_values(array_diff(array_keys($this->available()), $applied));
    }

    /**
     * @return array<string, string> version => path, in order
     */
    private function available(): array
    {
        $files = glob($this->directory . '/[0-9][0-9][0-9][0-9]_*.sql') ?: [];
        sort($files, SORT_STRING);
        $out = [];
        foreach ($files as $file) {
            $out[substr(basename($file), 0, 4)] = $file;
        }

        return $out;
    }

    /**
     * @return list<string>
     */
    private function applied(): array
    {
        $rows = $this->db->query('SELECT version FROM schema_migrations');

        return array_values(array_map(Row::string(...), $rows === false ? [] : $rows->fetchAll(\PDO::FETCH_COLUMN)));
    }

    private function tableExists(): bool
    {
        $statement = $this->db->query("SHOW TABLES LIKE 'schema_migrations'");

        return $statement !== false && $statement->fetchColumn() !== false;
    }

    /**
     * Splits on semicolons that end a line. Migrations contain no procedures or string literals
     * with semicolons, and comment lines are dropped.
     *
     * @return list<string>
     */
    private static function statements(string $sql): array
    {
        $lines = array_filter(
            preg_split('/\R/', $sql) ?: [],
            static fn (string $line): bool => !str_starts_with(ltrim($line), '--'),
        );
        $parts = preg_split('/;\s*$/m', implode("\n", $lines)) ?: [];

        return array_values(array_filter(array_map('trim', $parts), static fn (string $part): bool => $part !== ''));
    }
}
