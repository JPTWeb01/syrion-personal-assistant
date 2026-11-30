<?php

declare(strict_types=1);

namespace Syrion\Relay;

interface Clock
{
    /** Unix seconds. */
    public function now(): int;
}
