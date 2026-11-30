<?php

declare(strict_types=1);

namespace Syrion\Relay;

use Syrion\Relay\Http\HttpError;
use Syrion\Relay\Http\Input;

/**
 * An end-to-end encrypted envelope (ADR-0005, packages/contracts/relay/envelope.schema.json).
 *
 * The relay checks only its shape and routing fields. It can't read or verify the ciphertext;
 * the runtime and the browser reject anything forged or replayed (S-12).
 */
final class Envelope
{
    public const KINDS = ['in', 'out', 'status'];

    /** About 32 KiB of ciphertext. */
    public const MAX_CT = 43692;

    /** The largest integer that JavaScript represents exactly. */
    public const MAX_SEQ = 9007199254740991;

    /** How far an envelope's timestamp may be from the relay's clock. */
    public const MAX_SKEW = 300;

    private function __construct(
        public readonly string $kind,
        public readonly string $device,
        public readonly int $seq,
        public readonly int $ts,
        public readonly string $nonce,
        public readonly string $ct,
    ) {
    }

    public static function parse(mixed $value, string $kind, int $now): self
    {
        $input = Input::object($value)->only(['v', 'kind', 'device', 'seq', 'ts', 'nonce', 'ct']);
        $input->int('v', 1, 1);
        $envelope = new self(
            $input->string('kind', 8),
            $input->string('device', 32),
            $input->int('seq', 1, self::MAX_SEQ),
            $input->int('ts', 0, self::MAX_SEQ),
            $input->string('nonce', 16),
            $input->string('ct', self::MAX_CT),
        );
        $nonce = Base64Url::decode($envelope->nonce);
        $ct = Base64Url::decode($envelope->ct);
        if (
            !in_array($envelope->kind, self::KINDS, true)
            || preg_match('/^[0-9a-f]{32}$/D', $envelope->device) !== 1
            || $nonce === null || strlen($nonce) !== 12
            || $ct === null || strlen($ct) < 16
        ) {
            throw new HttpError(400, 'bad_envelope');
        }
        if ($envelope->kind !== $kind) {
            throw new HttpError(400, 'wrong_kind');
        }
        if (abs($envelope->ts - $now) > self::MAX_SKEW) {
            throw new HttpError(400, 'clock_skew');
        }

        return $envelope;
    }

    /**
     * @param array<string, mixed> $row
     */
    public static function fromRow(array $row, string $kind): self
    {
        return new self(
            $kind,
            Row::string($row['device_id']),
            Row::int($row['seq']),
            Row::int($row['ts']),
            Row::string($row['nonce']),
            Row::string($row['ct']),
        );
    }

    /**
     * @return array<string, int|string>
     */
    public function toArray(): array
    {
        return [
            'v' => 1,
            'kind' => $this->kind,
            'device' => $this->device,
            'seq' => $this->seq,
            'ts' => $this->ts,
            'nonce' => $this->nonce,
            'ct' => $this->ct,
        ];
    }
}
