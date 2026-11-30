<?php

declare(strict_types=1);

namespace Syrion\Relay;

use Syrion\Relay\Http\HttpError;

/**
 * The inbox (browser to runtime), outbox (runtime to browser) and status snapshots.
 * Each holds ciphertext with a short lifetime and is deleted once acknowledged.
 */
final class Queues
{
    public const ENVELOPE_TTL = 900;

    public const STATUS_TTL = 600;

    public const MAX_INBOX = 100;

    public const MAX_OUTBOX = 500;

    public const READ_LIMIT = 50;

    public function __construct(
        private readonly \PDO $db,
        private readonly Clock $clock,
    ) {
    }

    public function enqueue(string $queue, Envelope $envelope): int
    {
        $this->requireDevice($envelope->device);
        $now = $this->clock->now();
        $count = $this->db->prepare('SELECT COUNT(*) FROM envelopes WHERE queue = ? AND device_id = ? AND expires_at > ?');
        $count->execute([$queue, $envelope->device, $now]);
        if (Row::int($count->fetchColumn()) >= ($queue === 'inbox' ? self::MAX_INBOX : self::MAX_OUTBOX)) {
            throw new HttpError(429, 'queue_full');
        }
        try {
            $this->db->prepare(
                'INSERT INTO envelopes (queue, device_id, seq, ts, nonce, ct, created_at, expires_at)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?)'
            )->execute([
                $queue, $envelope->device, $envelope->seq, $envelope->ts, $envelope->nonce, $envelope->ct,
                $now, $now + self::ENVELOPE_TTL,
            ]);
        } catch (\PDOException $error) {
            if (self::duplicate($error)) {
                throw new HttpError(409, 'duplicate');
            }
            throw $error;
        }

        return Row::int($this->db->lastInsertId());
    }

    /**
     * @return array{envelopes: list<array{id: int, envelope: array<string, int|string>}>, more: bool}
     */
    public function read(string $queue, ?string $device, int $after): array
    {
        $sql = 'SELECT id, device_id, seq, ts, nonce, ct FROM envelopes WHERE queue = ? AND id > ? AND expires_at > ?';
        $args = [$queue, $after, $this->clock->now()];
        if ($device !== null) {
            $sql .= ' AND device_id = ?';
            $args[] = $device;
        }
        $statement = $this->db->prepare($sql . ' ORDER BY id LIMIT ' . (self::READ_LIMIT + 1));
        $statement->execute($args);
        $kind = $queue === 'inbox' ? 'in' : 'out';
        $out = [];
        foreach ($statement->fetchAll(\PDO::FETCH_ASSOC) as $row) {
            if (!is_array($row)) {
                continue;
            }
            /** @var array<string, mixed> $row */
            $out[] = ['id' => Row::int($row['id']), 'envelope' => Envelope::fromRow($row, $kind)->toArray()];
        }
        $more = count($out) > self::READ_LIMIT;

        return ['envelopes' => array_slice($out, 0, self::READ_LIMIT), 'more' => $more];
    }

    /**
     * @param list<int> $ids
     */
    public function ack(string $queue, ?string $device, array $ids): int
    {
        if ($ids === []) {
            return 0;
        }
        $sql = 'DELETE FROM envelopes WHERE queue = ? AND id IN (' . implode(',', array_fill(0, count($ids), '?')) . ')';
        $args = [$queue, ...$ids];
        if ($device !== null) {
            $sql .= ' AND device_id = ?';
            $args[] = $device;
        }
        $statement = $this->db->prepare($sql);
        $statement->execute($args);

        return $statement->rowCount();
    }

    public function putStatus(Envelope $envelope): void
    {
        $this->requireDevice($envelope->device);
        $now = $this->clock->now();
        // Only a newer snapshot replaces the stored one, so a retried old write can't roll it back.
        $this->db->prepare(
            'INSERT INTO status_snapshots (device_id, seq, ts, nonce, ct, expires_at) VALUES (?, ?, ?, ?, ?, ?)
             ON DUPLICATE KEY UPDATE
               ts = IF(VALUES(seq) > seq, VALUES(ts), ts),
               nonce = IF(VALUES(seq) > seq, VALUES(nonce), nonce),
               ct = IF(VALUES(seq) > seq, VALUES(ct), ct),
               expires_at = IF(VALUES(seq) > seq, VALUES(expires_at), expires_at),
               seq = IF(VALUES(seq) > seq, VALUES(seq), seq)'
        )->execute([$envelope->device, $envelope->seq, $envelope->ts, $envelope->nonce, $envelope->ct, $now + self::STATUS_TTL]);
    }

    /**
     * @return array<string, int|string>|null
     */
    public function status(string $device): ?array
    {
        $statement = $this->db->prepare(
            'SELECT device_id, seq, ts, nonce, ct FROM status_snapshots WHERE device_id = ? AND expires_at > ?'
        );
        $statement->execute([$device, $this->clock->now()]);
        $row = $statement->fetch(\PDO::FETCH_ASSOC);

        return is_array($row) ? Envelope::fromRow($row, 'status')->toArray() : null;
    }

    public function requireDevice(string $device): void
    {
        $statement = $this->db->prepare('SELECT 1 FROM devices WHERE device_id = ?');
        $statement->execute([$device]);
        if ($statement->fetchColumn() === false) {
            throw new HttpError(403, 'unknown_device');
        }
    }

    private static function duplicate(\PDOException $error): bool
    {
        return ($error->errorInfo[1] ?? null) === 1062;
    }
}
