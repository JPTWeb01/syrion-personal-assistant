<?php

declare(strict_types=1);

namespace Syrion\Relay\Tests;

use PHPUnit\Framework\TestCase;
use Syrion\Relay\Envelope;
use Syrion\Relay\Http\HttpError;

/**
 * The relay agrees with packages/contracts/relay, which the runtime and dashboard test against too.
 */
final class ContractTest extends TestCase
{
    private const DIR = __DIR__ . '/../../../packages/contracts/relay';

    public function testTheSchemaMatchesTheParsersLimits(): void
    {
        $schema = self::json('envelope.schema.json');
        $properties = $schema['properties'] ?? null;
        self::assertIsArray($properties);
        self::assertSame(['v', 'kind', 'device', 'seq', 'ts', 'nonce', 'ct'], $schema['required'] ?? null);
        self::assertSame(array_keys($properties), $schema['required']);
        self::assertFalse($schema['additionalProperties'] ?? null);
        foreach (['kind', 'seq', 'ct'] as $name) {
            self::assertIsArray($properties[$name] ?? null);
        }
        self::assertSame(Envelope::KINDS, $properties['kind']['enum'] ?? null);
        self::assertSame(Envelope::MAX_SEQ, $properties['seq']['maximum'] ?? null);
        self::assertSame(Envelope::MAX_CT, $properties['ct']['maxLength'] ?? null);
    }

    public function testTheRelayAcceptsEveryValidVector(): void
    {
        $vectors = self::json('envelope.vectors.json');
        self::assertIsInt($vectors['now'] ?? null);
        self::assertIsArray($vectors['valid'] ?? null);
        self::assertNotEmpty($vectors['valid']);
        foreach ($vectors['valid'] as $vector) {
            self::assertIsArray($vector);
            $envelope = $vector['envelope'] ?? null;
            self::assertIsArray($envelope);
            self::assertIsString($envelope['kind'] ?? null);
            self::assertSame($envelope, Envelope::parse($envelope, $envelope['kind'], $vectors['now'])->toArray(), (string) json_encode($vector['name'] ?? ''));
        }
    }

    public function testTheRelayRefusesEveryInvalidVectorWithItsCode(): void
    {
        $vectors = self::json('envelope.vectors.json');
        self::assertIsInt($vectors['now'] ?? null);
        self::assertIsArray($vectors['invalid'] ?? null);
        self::assertNotEmpty($vectors['invalid']);
        foreach ($vectors['invalid'] as $vector) {
            self::assertIsArray($vector);
            $name = is_string($vector['name'] ?? null) ? $vector['name'] : '?';
            try {
                Envelope::parse($vector['envelope'] ?? null, 'in', $vectors['now']);
                self::fail("accepted: $name");
            } catch (HttpError $refusal) {
                self::assertSame([400, $vector['error'] ?? null], [$refusal->status, $refusal->error], $name);
            }
        }
    }

    /**
     * @return array<string, mixed>
     */
    private static function json(string $file): array
    {
        $text = file_get_contents(self::DIR . '/' . $file);
        self::assertIsString($text, "missing $file");
        $value = json_decode($text, true, 32, JSON_THROW_ON_ERROR);
        self::assertIsArray($value);

        /** @var array<string, mixed> $value */
        return $value;
    }
}
