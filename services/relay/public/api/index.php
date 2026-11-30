<?php

declare(strict_types=1);

// The relay's only web-accessible PHP file. Everything else is outside the web root:
// deployed, public_html/syrion/api/ -> ../../../syrion-relay (DEPLOYMENT §2); in the repo,
// services/relay/public/api/ -> ../..
foreach ([dirname(__DIR__, 3) . '/syrion-relay', dirname(__DIR__, 2)] as $root) {
    if (is_file($root . '/src/bootstrap.php') && is_file($root . '/composer.json')) {
        require $root . '/src/bootstrap.php';

        return;
    }
}
http_response_code(500);
