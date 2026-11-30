<?php

declare(strict_types=1);

// Handles one web request. Required by public/api/index.php; lives outside the web root.

use Syrion\Relay\App;
use Syrion\Relay\Config;
use Syrion\Relay\Db;
use Syrion\Relay\Http\Request;
use Syrion\Relay\Http\Response;

require dirname(__DIR__) . '/vendor/autoload.php';

ini_set('display_errors', '0');

try {
    $config = Config::load(dirname(__DIR__) . '/config.php');
    $response = (new App(Db::connect($config), $config))->handle(Request::fromGlobals());
} catch (\Throwable $error) {
    // Only the class and location: a message could hold a value from the request.
    error_log('syrion-relay: ' . $error::class . ' at ' . $error->getFile() . ':' . $error->getLine());
    $response = Response::json(['error' => 'internal'], 500);
    $response->headers['Cache-Control'] = 'no-store';
    $response->headers['X-Content-Type-Options'] = 'nosniff';
}
$response->emit();
