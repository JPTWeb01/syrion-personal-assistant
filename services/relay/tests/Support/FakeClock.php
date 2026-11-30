<?php

declare(strict_types=1);

namespace Syrion\Relay\Tests\Support;

use Syrion\Relay\Clock;

final class FakeClock implements Clock
{
    public function __construct(public int $time = 1_800_000_000)
    {
    }

    public function now(): int
    {
        return $this->time;
    }

    public function advance(int $seconds): void
    {
        $this->time += $seconds;
    }
}
