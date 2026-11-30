<?php

declare(strict_types=1);

namespace Syrion\Relay;

final class Db
{
    public static function connect(Config $config): \PDO
    {
        return self::open($config->dsn, $config->dbUser, $config->dbPassword);
    }

    public static function open(string $dsn, string $user, string $password): \PDO
    {
        $db = new \PDO($dsn, $user, $password, [
            \PDO::ATTR_ERRMODE => \PDO::ERRMODE_EXCEPTION,
            // Real prepared statements, never string interpolation by the driver.
            \PDO::ATTR_EMULATE_PREPARES => false,
            \PDO::ATTR_STRINGIFY_FETCHES => false,
            // rowCount() counts matched rows, so a conditional UPDATE that changes nothing visible
            // still reports whether it matched.
            \PDO::MYSQL_ATTR_FOUND_ROWS => true,
        ]);
        $db->exec("SET NAMES utf8mb4 COLLATE utf8mb4_bin, time_zone = '+00:00', sql_mode = 'STRICT_ALL_TABLES,NO_ENGINE_SUBSTITUTION,ERROR_FOR_DIVISION_BY_ZERO'");

        return $db;
    }
}
