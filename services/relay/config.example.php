<?php

// Copy to config.php next to this file (outside the web root) and fill in. Never commit config.php.
// Generate address_key with: php -r 'echo bin2hex(random_bytes(32)), PHP_EOL;'

return [
    'db' => [
        'dsn' => 'mysql:host=localhost;dbname=DATABASE;charset=utf8mb4',
        'user' => 'USER',
        'password' => 'PASSWORD',
    ],
    'origin' => 'https://syrion.josepaulotimbang.com',
    'rp_id' => 'syrion.josepaulotimbang.com',
    'address_key' => '', // 64 hex characters, generated as above
];
