<?php

declare(strict_types=1);

namespace Syrion\Relay;

/**
 * Typed reads of PDO result columns.
 */
final class Row
{
    public static function int(mixed $value): int
    {
        return is_numeric($value) ? (int) $value : throw new \UnexpectedValueException('expected a number');
    }

    public static function string(mixed $value): string
    {
        return is_string($value) ? $value : throw new \UnexpectedValueException('expected a string');
    }
}
