<?php

declare(strict_types=1);

namespace Syrion\Relay;

use Syrion\Relay\Http\HttpError;
use Syrion\Relay\Http\Input;
use Syrion\Relay\Http\Request;
use Syrion\Relay\Http\Response;

/**
 * The relay's HTTP API. See services/relay/README.md for every route.
 *
 * Two kinds of caller: the owner's browser (passkey session cookie, same origin only) and the
 * runtime on the PC (device token, never a browser). Neither can authorize an operation here.
 */
final class App
{
    /** Browser bodies; the runtime may send up to Request::MAX_BODY. */
    public const MAX_BROWSER_BODY = 65536;

    /** A pairing request: two sealed blobs at most, so far smaller than any other body. */
    public const MAX_PAIR_BODY = 8192;

    /** How recently a session must have been used for the runtime to poll fast. */
    public const ACTIVE_WITHIN = 120;

    private const ROUTES = [
        'GET /api/health' => 'health',
        'POST /api/auth/login/options' => 'loginOptions',
        'POST /api/auth/login/verify' => 'loginVerify',
        'GET /api/auth/session' => 'session',
        'POST /api/auth/logout' => 'logout',
        'POST /api/inbox' => 'postInbox',
        'GET /api/outbox' => 'readOutbox',
        'POST /api/outbox/ack' => 'ackOutbox',
        'GET /api/status' => 'readStatus',
        'POST /api/pair' => 'postPair',
        'GET /api/pair' => 'readPair',
        'GET /api/runtime/inbox' => 'runtimeReadInbox',
        'POST /api/runtime/inbox/ack' => 'runtimeAckInbox',
        'POST /api/runtime/outbox' => 'runtimePostOutbox',
        'PUT /api/runtime/status' => 'runtimePutStatus',
        'PUT /api/runtime/credentials' => 'runtimeCredentials',
        'PUT /api/runtime/devices' => 'runtimeDevices',
        'PUT /api/runtime/token' => 'runtimeToken',
        'GET /api/runtime/pair' => 'runtimeReadPairs',
        'PUT /api/runtime/pair' => 'runtimeAnswerPair',
        'POST /api/runtime/pair/delete' => 'runtimeDeletePair',
    ];

    private readonly OwnerAuth $auth;

    private readonly Queues $queues;

    private readonly Registry $registry;

    private readonly RateLimiter $limits;

    private readonly Pairings $pairings;

    public function __construct(
        private readonly \PDO $db,
        private readonly Config $config,
        private readonly Clock $clock = new SystemClock(),
    ) {
        $this->auth = new OwnerAuth($db, $clock, $config);
        $this->queues = new Queues($db, $clock);
        $this->registry = new Registry($db, $clock);
        $this->limits = new RateLimiter($db, $clock, $config->addressKey);
        $this->pairings = new Pairings($db, $clock);
    }

    public function handle(Request $request): Response
    {
        try {
            $response = $this->route($request);
        } catch (HttpError $error) {
            $response = Response::json(['error' => $error->error], $error->status);
            $response->headers += $error->headers;
        }

        return $this->secure($response);
    }

    private function route(Request $request): Response
    {
        $handler = self::ROUTES[$request->method . ' ' . $request->path] ?? null;
        if ($handler === null) {
            $allowed = [];
            foreach (array_keys(self::ROUTES) as $route) {
                [$method, $path] = explode(' ', $route, 2);
                if ($path === $request->path) {
                    $allowed[] = $method;
                }
            }
            if ($allowed === []) {
                throw new HttpError(404, 'not_found');
            }
            throw new HttpError(405, 'method_not_allowed', ['Allow' => implode(', ', $allowed)]);
        }
        if ($request->bodyTooLarge) {
            throw new HttpError(413, 'too_large');
        }
        if ($request->method !== 'GET' && $request->method !== 'HEAD') {
            $type = strtolower(trim(explode(';', $request->header('Content-Type') ?? '')[0]));
            if ($type !== 'application/json') {
                throw new HttpError(415, 'unsupported_media_type');
            }
        }
        if ($handler === 'health') {
            return $this->health();
        }

        $runtime = str_starts_with($request->path, '/api/runtime/');
        $runtime ? $this->runtimeCaller($request) : $this->browserCaller($request);

        return $this->{$handler}($request);
    }

    // ---- Callers ----------------------------------------------------------------------------

    private function browserCaller(Request $request): void
    {
        $this->limits->hit($this->limits->address('ip', $request->remoteAddr), 600, 60);
        if (strlen($request->body) > self::MAX_BROWSER_BODY) {
            throw new HttpError(413, 'too_large');
        }
        // Same origin only. Browsers send Origin on every POST and on cross-origin GETs, and
        // Sec-Fetch-Site on everything; a page elsewhere can't use the session.
        $origin = $request->header('Origin');
        if ($origin !== null && $origin !== $this->config->origin) {
            throw new HttpError(403, 'origin');
        }
        if ($request->method !== 'GET' && $origin === null) {
            throw new HttpError(403, 'origin');
        }
        $site = $request->header('Sec-Fetch-Site');
        if ($site !== null && $site !== 'same-origin') {
            throw new HttpError(403, 'origin');
        }
    }

    private function runtimeCaller(Request $request): void
    {
        // The runtime is never a browser. A request with an Origin came from a web page.
        if ($request->header('Origin') !== null) {
            throw new HttpError(403, 'origin');
        }
        $failures = $this->limits->address('token_fail', $request->remoteAddr);
        $this->limits->check($failures, 20, 300);
        $header = $request->header('Authorization') ?? '';
        $token = str_starts_with($header, 'Bearer ') ? Base64Url::decode(substr($header, 7)) : null;
        if ($token === null || strlen($token) !== 32 || !$this->registry->tokenMatches($token)) {
            $this->limits->add($failures, 300);
            throw new HttpError(401, 'unauthenticated', ['WWW-Authenticate' => 'Bearer']);
        }
        $this->limits->hit('runtime', 1200, 60);
    }

    private function session(Request $request): Response
    {
        return Response::json($this->requireSession($request, false)->toArray());
    }

    private function requireSession(Request $request, bool $changes): Session
    {
        $session = $this->auth->authenticate($request->cookies[OwnerAuth::COOKIE] ?? null);
        if ($session === null) {
            throw new HttpError(401, 'unauthenticated');
        }
        if ($changes && !hash_equals($session->csrfToken, $request->header('X-CSRF-Token') ?? '')) {
            throw new HttpError(403, 'csrf');
        }

        return $session;
    }

    // ---- Public -----------------------------------------------------------------------------

    private function health(): Response
    {
        try {
            $this->db->query('SELECT 1');
        } catch (\PDOException) {
            return Response::json(['status' => 'unavailable'], 503);
        }

        return Response::json(['status' => 'ok']);
    }

    // ---- Owner login ------------------------------------------------------------------------

    private function loginOptions(Request $request): Response
    {
        $this->limits->hit($this->limits->address('challenge', $request->remoteAddr), 30, 60);

        return Response::json($this->auth->beginLogin());
    }

    private function loginVerify(Request $request): Response
    {
        // Ten failures from one address, or 50 from everywhere, in five minutes stop logins
        // (THREAT_MODEL T-04). Only failures count, so the owner isn't locked out by using it.
        $address = $this->limits->address('login_fail', $request->remoteAddr);
        $this->limits->check($address, 10, 300);
        $this->limits->check('login_fail', 50, 300);
        try {
            $body = Input::fromBody($request->body)->only(['challenge_id', 'credential']);
            $login = $this->auth->finishLogin($body->string('challenge_id', 64), $body->input('credential'));
        } catch (HttpError $error) {
            $this->limits->add($address, 300);
            $this->limits->add('login_fail', 300);
            throw $error->status === 401 ? $error : new HttpError(401, 'login_failed');
        }
        $response = Response::json($login['session']->toArray());
        $response->cookies[] = OwnerAuth::cookie($login['token'], OwnerAuth::SESSION_MAX);

        return $response;
    }

    private function logout(Request $request): Response
    {
        $this->requireSession($request, true);
        $this->auth->logout($request->cookies[OwnerAuth::COOKIE] ?? null);
        $response = Response::noContent();
        $response->cookies[] = OwnerAuth::cookie('', 0);

        return $response;
    }

    // ---- Browser queues ---------------------------------------------------------------------

    private function postInbox(Request $request): Response
    {
        $session = $this->requireSession($request, true);
        $this->limits->hit('inbox:' . $session->id, 120, 60);
        $body = Input::fromBody($request->body)->only(['envelope']);
        $envelope = Envelope::parse($body->all()['envelope'] ?? null, 'in', $this->clock->now());

        return Response::json(['id' => $this->queues->enqueue('inbox', $envelope)], 201);
    }

    private function readOutbox(Request $request): Response
    {
        $this->requireSession($request, false);
        $device = $this->device($request->query['device'] ?? '');
        $this->queues->requireDevice($device);

        return Response::json($this->queues->read('outbox', $device, $this->after($request)));
    }

    private function ackOutbox(Request $request): Response
    {
        $this->requireSession($request, true);
        $body = Input::fromBody($request->body)->only(['device', 'ids']);
        $device = $this->device($body->string('device', 32));

        return Response::json(['deleted' => $this->queues->ack('outbox', $device, $this->ids($body))]);
    }

    private function readStatus(Request $request): Response
    {
        $this->requireSession($request, false);
        $device = $this->device($request->query['device'] ?? '');
        $this->queues->requireDevice($device);

        return Response::json(['envelope' => $this->queues->status($device)]);
    }

    // ---- Pairing (ADR-0025) -----------------------------------------------------------------

    /**
     * An unpaired phone has no session, so this is the one write anybody may make. It is small,
     * short-lived and limited, and the runtime ignores anything not sealed with a secret it issued.
     */
    private function postPair(Request $request): Response
    {
        if (strlen($request->body) > self::MAX_PAIR_BODY) {
            throw new HttpError(413, 'too_large');
        }
        $this->limits->hit($this->limits->address('pair', $request->remoteAddr), 10, 300);
        $this->limits->hit('pair', 60, 300);
        $body = Input::fromBody($request->body)->only(['id', 'request']);
        $this->pairings->create($this->device($body->string('id', 32)), Pairings::blob($body->string('request', Pairings::MAX_BLOB)));

        return Response::json(['expires_in' => Pairings::TTL], 201);
    }

    private function readPair(Request $request): Response
    {
        return Response::json(['reply' => $this->pairings->reply($this->device($request->query['id'] ?? ''))]);
    }

    // ---- Runtime ----------------------------------------------------------------------------

    private function runtimeReadInbox(Request $request): Response
    {
        $page = $this->queues->read('inbox', null, $this->after($request));
        $page['remote_active'] = $this->auth->remoteActive(self::ACTIVE_WITHIN);

        return Response::json($page);
    }

    private function runtimeAckInbox(Request $request): Response
    {
        $body = Input::fromBody($request->body)->only(['ids']);

        return Response::json(['deleted' => $this->queues->ack('inbox', null, $this->ids($body))]);
    }

    private function runtimePostOutbox(Request $request): Response
    {
        $body = Input::fromBody($request->body)->only(['envelopes']);
        $now = $this->clock->now();
        $envelopes = array_map(
            static fn (mixed $item): Envelope => Envelope::parse($item, 'out', $now),
            $body->list('envelopes', 25),
        );
        $ids = [];
        $this->db->beginTransaction();
        try {
            foreach ($envelopes as $envelope) {
                $ids[] = $this->queues->enqueue('outbox', $envelope);
            }
            $this->db->commit();
        } catch (\Throwable $error) {
            $this->db->rollBack();
            throw $error;
        }

        return Response::json(['ids' => $ids], 201);
    }

    private function runtimePutStatus(Request $request): Response
    {
        $body = Input::fromBody($request->body)->only(['envelope']);
        $this->queues->putStatus(Envelope::parse($body->all()['envelope'] ?? null, 'status', $this->clock->now()));

        return Response::noContent();
    }

    private function runtimeCredentials(Request $request): Response
    {
        $body = Input::fromBody($request->body)->only(['credentials']);

        return Response::json($this->registry->setCredentials($body->list('credentials', Registry::MAX_CREDENTIALS)));
    }

    private function runtimeDevices(Request $request): Response
    {
        $body = Input::fromBody($request->body)->only(['devices']);

        return Response::json($this->registry->setDevices($body->list('devices', Registry::MAX_DEVICES)));
    }

    private function runtimeToken(Request $request): Response
    {
        $body = Input::fromBody($request->body)->only(['token_hash']);
        $this->registry->setTokenHash($body->string('token_hash', 64));

        return Response::noContent();
    }

    private function runtimeReadPairs(Request $request): Response
    {
        return Response::json(['pairings' => $this->pairings->pending()]);
    }

    private function runtimeAnswerPair(Request $request): Response
    {
        $body = Input::fromBody($request->body)->only(['id', 'reply']);
        $this->pairings->answer($this->device($body->string('id', 32)), Pairings::blob($body->string('reply', Pairings::MAX_BLOB)));

        return Response::noContent();
    }

    private function runtimeDeletePair(Request $request): Response
    {
        $body = Input::fromBody($request->body)->only(['id']);

        return Response::json(['deleted' => $this->pairings->delete($this->device($body->string('id', 32)))]);
    }

    // ---- Helpers ----------------------------------------------------------------------------

    private function device(string $value): string
    {
        if (preg_match('/^[0-9a-f]{32}$/D', $value) !== 1) {
            throw new HttpError(400, 'bad_request');
        }

        return $value;
    }

    private function after(Request $request): int
    {
        $after = $request->query['after'] ?? '0';
        if (preg_match('/^(0|[1-9][0-9]{0,17})$/D', $after) !== 1) {
            throw new HttpError(400, 'bad_request');
        }

        return (int) $after;
    }

    /**
     * @return list<int>
     */
    private function ids(Input $body): array
    {
        $ids = [];
        foreach ($body->list('ids', Queues::READ_LIMIT) as $id) {
            if (!is_int($id) || $id < 1) {
                throw new HttpError(400, 'bad_request');
            }
            $ids[] = $id;
        }

        return $ids;
    }

    private function secure(Response $response): Response
    {
        $response->headers += [
            'Cache-Control' => 'no-store',
            'Content-Security-Policy' => "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            'Cross-Origin-Resource-Policy' => 'same-origin',
            'Referrer-Policy' => 'no-referrer',
            'X-Content-Type-Options' => 'nosniff',
            'X-Frame-Options' => 'DENY',
        ];
        if ($this->config->secure()) {
            $response->headers['Strict-Transport-Security'] = 'max-age=63072000';
        }

        return $response;
    }
}
