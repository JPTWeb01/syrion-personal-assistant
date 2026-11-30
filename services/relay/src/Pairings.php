<?php

declare(strict_types=1);

namespace Syrion\Relay;

use Syrion\Relay\Http\HttpError;

/**
 * Pending device pairings (ADR-0025). The request and reply are opaque to the relay: each is
 * sealed with a MAC keyed from the pairing secret, which only the QR code and the runtime know.
 * The ID is derived from the same secret, so nobody else can find, answer or squat a pairing.
 */
final class Pairings
{
    public const TTL = 600;

    /** Pairings waiting at once, from everywhere. The owner pairs one device at a time. */
    public const MAX_PENDING = 20;

    /** Base64url characters in a request or reply; the body limit is 8 KiB. */
    public const MAX_BLOB = 6144;

    public function __construct(
        private readonly \PDO $db,
        private readonly Clock $clock,
    ) {
    }

    public function create(string $id, string $request): void
    {
        $now = $this->clock->now();
        $count = $this->db->prepare('SELECT COUNT(*) FROM pairings WHERE expires_at > ?');
        $count->execute([$now]);
        if (Row::int($count->fetchColumn()) >= self::MAX_PENDING) {
            throw new HttpError(429, 'queue_full');
        }
        // An expired row with the same ID is gone for good; a live one is never replaced.
        $this->db->prepare('DELETE FROM pairings WHERE id = ? AND expires_at <= ?')->execute([$id, $now]);
        try {
            $this->db->prepare('INSERT INTO pairings (id, request, created_at, expires_at) VALUES (?, ?, ?, ?)')
                ->execute([$id, $request, $now, $now + self::TTL]);
        } catch (\PDOException $error) {
            if (Queues::duplicate($error)) {
                throw new HttpError(409, 'duplicate');
            }
            throw $error;
        }
    }

    /**
     * The runtime's reply, or null while it has not answered.
     */
    public function reply(string $id): ?string
    {
        $statement = $this->db->prepare('SELECT reply FROM pairings WHERE id = ? AND expires_at > ?');
        $statement->execute([$id, $this->clock->now()]);
        $row = $statement->fetch(\PDO::FETCH_ASSOC);
        if (!is_array($row)) {
            throw new HttpError(404, 'not_found');
        }

        return $row['reply'] === null ? null : Row::string($row['reply']);
    }

    /**
     * @return list<array{id: string, request: string, answered: bool, created_at: int}>
     */
    public function pending(): array
    {
        $statement = $this->db->prepare(
            'SELECT id, request, reply, created_at FROM pairings WHERE expires_at > ? ORDER BY created_at, id LIMIT '
            . self::MAX_PENDING
        );
        $statement->execute([$this->clock->now()]);
        $out = [];
        foreach ($statement->fetchAll(\PDO::FETCH_ASSOC) as $row) {
            if (!is_array($row)) {
                continue;
            }
            $out[] = [
                'id' => Row::string($row['id']),
                'request' => Row::string($row['request']),
                'answered' => $row['reply'] !== null,
                'created_at' => Row::int($row['created_at']),
            ];
        }

        return $out;
    }

    /**
     * Sets or replaces the reply. The runtime answers once with its key and again when the owner
     * has confirmed or refused the pairing.
     */
    public function answer(string $id, string $reply): void
    {
        $statement = $this->db->prepare('UPDATE pairings SET reply = ? WHERE id = ? AND expires_at > ?');
        $statement->execute([$reply, $id, $this->clock->now()]);
        if ($statement->rowCount() === 0 && $this->find($id) === false) {
            throw new HttpError(404, 'not_found');
        }
    }

    public function delete(string $id): bool
    {
        $statement = $this->db->prepare('DELETE FROM pairings WHERE id = ?');
        $statement->execute([$id]);

        return $statement->rowCount() > 0;
    }

    private function find(string $id): bool
    {
        $statement = $this->db->prepare('SELECT 1 FROM pairings WHERE id = ? AND expires_at > ?');
        $statement->execute([$id, $this->clock->now()]);

        return $statement->fetchColumn() !== false;
    }

    public static function blob(string $value): string
    {
        if ($value === '' || strlen($value) > self::MAX_BLOB || preg_match('/^[A-Za-z0-9_-]+$/D', $value) !== 1) {
            throw new HttpError(400, 'bad_request');
        }

        return $value;
    }
}
