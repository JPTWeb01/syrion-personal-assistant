<?php

declare(strict_types=1);

namespace Syrion\Relay\Tests;

use Syrion\Relay\Queues;
use Syrion\Relay\Tests\Support\RelayTestCase;

/**
 * The browser and runtime sides of the inbox, outbox and status, end to end.
 */
final class QueueTest extends RelayTestCase
{
    private const OTHER = 'fedcba9876543210fedcba9876543210';

    /** @var array{cookie: string, csrf: string} */
    private array $login;

    protected function setUp(): void
    {
        parent::setUp();
        $this->pair(self::DEVICE, self::OTHER);
        $this->login = $this->login();
    }

    public function testAMessageGoesFromTheBrowserToTheRuntime(): void
    {
        $envelope = $this->envelope('in', 1);
        $posted = $this->postInbox($envelope);
        self::assertSame(201, $posted->status, $posted->body());
        $read = self::envelopes($this->runtime('GET', '/api/runtime/inbox'));
        self::assertCount(1, $read);
        self::assertSame($posted->json['id'] ?? null, $read[0]['id']);
        self::assertSame($envelope, $read[0]['envelope']);
        $acked = $this->runtime('POST', '/api/runtime/inbox/ack', ['ids' => [$read[0]['id']]]);
        self::assertSame(['deleted' => 1], $acked->json);
        self::assertSame([], self::envelopes($this->runtime('GET', '/api/runtime/inbox')));
    }

    public function testRepliesGoFromTheRuntimeToTheirDeviceOnly(): void
    {
        $mine = [$this->envelope('out', 1), $this->envelope('out', 2)];
        $theirs = $this->envelope('out', 1, self::OTHER);
        $posted = $this->runtime('POST', '/api/runtime/outbox', ['envelopes' => [...$mine, $theirs]]);
        self::assertSame(201, $posted->status, $posted->body());
        $read = self::envelopes($this->browser('GET', '/api/outbox', query: ['device' => self::DEVICE], login: $this->login));
        self::assertSame($mine, array_column($read, 'envelope'));
        // An ack names its device, so one device can't delete another's replies.
        $ids = $posted->json['ids'] ?? [];
        self::assertIsArray($ids);
        $ack = $this->browser('POST', '/api/outbox/ack', ['device' => self::DEVICE, 'ids' => $ids], login: $this->login);
        self::assertSame(['deleted' => 2], $ack->json);
        self::assertCount(1, self::envelopes($this->browser('GET', '/api/outbox', query: ['device' => self::OTHER], login: $this->login)));
    }

    public function testReadsPageAfterAnId(): void
    {
        $batch = [];
        for ($seq = 1; $seq <= Queues::READ_LIMIT + 3; ++$seq) {
            $batch[] = $this->envelope('out', $seq);
            if (count($batch) === 25) {
                self::assertSame(201, $this->runtime('POST', '/api/runtime/outbox', ['envelopes' => $batch])->status);
                $batch = [];
            }
        }
        self::assertSame(201, $this->runtime('POST', '/api/runtime/outbox', ['envelopes' => $batch])->status);
        $first = $this->browser('GET', '/api/outbox', query: ['device' => self::DEVICE], login: $this->login);
        self::assertTrue($first->json['more'] ?? null);
        $page = self::envelopes($first);
        self::assertCount(Queues::READ_LIMIT, $page);
        $rest = $this->browser('GET', '/api/outbox', query: ['device' => self::DEVICE, 'after' => (string) $page[count($page) - 1]['id']], login: $this->login);
        self::assertFalse($rest->json['more'] ?? null);
        self::assertSame([51, 52, 53], array_map(static fn (array $e): int|string => $e['envelope']['seq'], self::envelopes($rest)));
    }

    public function testTheBrowserNeedsASessionAndTheCsrfToken(): void
    {
        $anonymous = $this->browser('POST', '/api/inbox', ['envelope' => $this->envelope('in', 1)]);
        self::assertError(401, 'unauthenticated', $anonymous);
        self::assertError(401, 'unauthenticated', $this->browser('GET', '/api/outbox', query: ['device' => self::DEVICE]));
        self::assertError(401, 'unauthenticated', $this->browser('GET', '/api/status', query: ['device' => self::DEVICE]));
        $forged = $this->browser('POST', '/api/inbox', ['envelope' => $this->envelope('in', 1)], login: ['csrf' => 'x'] + $this->login);
        self::assertError(403, 'csrf', $forged);
        self::assertError(403, 'csrf', $this->browser('POST', '/api/outbox/ack', ['device' => self::DEVICE, 'ids' => [1]], login: ['csrf' => 'x'] + $this->login));
        self::assertSame(0, $this->rows('envelopes'));
    }

    public function testUnpairedDevicesAreRefused(): void
    {
        $stranger = '00000000000000000000000000000000';
        self::assertError(403, 'unknown_device', $this->postInbox($this->envelope('in', 1, $stranger)));
        self::assertError(403, 'unknown_device', $this->runtime('POST', '/api/runtime/outbox', ['envelopes' => [$this->envelope('out', 1, $stranger)]]));
        self::assertError(403, 'unknown_device', $this->runtime('PUT', '/api/runtime/status', ['envelope' => $this->envelope('status', 1, $stranger)]));
        self::assertError(403, 'unknown_device', $this->browser('GET', '/api/outbox', query: ['device' => $stranger], login: $this->login));
        self::assertError(403, 'unknown_device', $this->browser('GET', '/api/status', query: ['device' => $stranger], login: $this->login));
        self::assertError(400, 'bad_request', $this->browser('GET', '/api/outbox', query: ['device' => 'x'], login: $this->login));
        self::assertError(400, 'bad_request', $this->browser('GET', '/api/outbox', query: ['device' => self::DEVICE, 'after' => '-1'], login: $this->login));
    }

    public function testEachSideSendsOnlyItsOwnKind(): void
    {
        self::assertError(400, 'wrong_kind', $this->postInbox($this->envelope('out', 1)));
        self::assertError(400, 'wrong_kind', $this->runtime('POST', '/api/runtime/outbox', ['envelopes' => [$this->envelope('in', 1)]]));
        self::assertError(400, 'wrong_kind', $this->runtime('PUT', '/api/runtime/status', ['envelope' => $this->envelope('out', 1)]));
    }

    public function testASequenceNumberIsUsedOncePerDeviceAndDirection(): void
    {
        self::assertSame(201, $this->postInbox($this->envelope('in', 7))->status);
        self::assertError(409, 'duplicate', $this->postInbox($this->envelope('in', 7)));
        self::assertSame(201, $this->postInbox($this->envelope('in', 7, self::OTHER))->status);
        self::assertSame(201, $this->runtime('POST', '/api/runtime/outbox', ['envelopes' => [$this->envelope('out', 7)]])->status);
    }

    public function testABatchWithAProblemStoresNothing(): void
    {
        $batch = [$this->envelope('out', 1), $this->envelope('out', 2), $this->envelope('out', 1)];
        self::assertError(409, 'duplicate', $this->runtime('POST', '/api/runtime/outbox', ['envelopes' => $batch]));
        self::assertSame(0, $this->rows('envelopes'));
        $tooMany = array_map(fn (int $seq): array => $this->envelope('out', $seq), range(1, 26));
        self::assertError(400, 'bad_request', $this->runtime('POST', '/api/runtime/outbox', ['envelopes' => $tooMany]));
    }

    public function testStaleEnvelopesAreRefused(): void
    {
        self::assertError(400, 'clock_skew', $this->postInbox($this->envelope('in', 1, ts: $this->clock->now() - 301)));
    }

    public function testQueuesAreCapped(): void
    {
        for ($seq = 1; $seq <= Queues::MAX_INBOX; ++$seq) {
            self::assertSame(201, $this->postInbox($this->envelope('in', $seq))->status);
        }
        self::assertError(429, 'queue_full', $this->postInbox($this->envelope('in', 101)));
        self::assertSame(201, $this->postInbox($this->envelope('in', 1, self::OTHER))->status, 'the cap is per device');
        // Room again once the runtime takes some.
        $ids = array_column(self::envelopes($this->runtime('GET', '/api/runtime/inbox')), 'id');
        $this->runtime('POST', '/api/runtime/inbox/ack', ['ids' => array_slice($ids, 0, 1)]);
        self::assertSame(201, $this->postInbox($this->envelope('in', 101))->status);
    }

    public function testABrowserSessionCanPostAtMost120AMinute(): void
    {
        $this->db->prepare('INSERT INTO rate_limits (bucket, window_start, hits) VALUES (?, ?, 120)')->execute([
            'inbox:1', $this->clock->now() - ($this->clock->now() % 60),
        ]);
        self::assertError(429, 'rate_limited', $this->postInbox($this->envelope('in', 1)));
    }

    public function testExpiredEnvelopesAreNotServed(): void
    {
        $this->postInbox($this->envelope('in', 1));
        $this->runtime('POST', '/api/runtime/outbox', ['envelopes' => [$this->envelope('out', 1)]]);
        $this->clock->advance(Queues::ENVELOPE_TTL - 1);
        self::assertCount(1, self::envelopes($this->runtime('GET', '/api/runtime/inbox')));
        $this->clock->advance(1);
        self::assertSame([], self::envelopes($this->runtime('GET', '/api/runtime/inbox')));
        $this->login = $this->login();
        self::assertSame([], self::envelopes($this->browser('GET', '/api/outbox', query: ['device' => self::DEVICE], login: $this->login)));
    }

    public function testOnlyANewerStatusReplacesTheStoredOne(): void
    {
        self::assertSame(['envelope' => null], $this->readStatus()->json);
        $second = $this->envelope('status', 2);
        self::assertSame(204, $this->runtime('PUT', '/api/runtime/status', ['envelope' => $second])->status);
        self::assertSame(204, $this->runtime('PUT', '/api/runtime/status', ['envelope' => $this->envelope('status', 1)])->status);
        self::assertSame(204, $this->runtime('PUT', '/api/runtime/status', ['envelope' => $this->envelope('status', 2)])->status);
        self::assertSame(['envelope' => $second], $this->readStatus()->json);
        $third = $this->envelope('status', 3);
        $this->runtime('PUT', '/api/runtime/status', ['envelope' => $third]);
        self::assertSame(['envelope' => $third], $this->readStatus()->json);
        $this->clock->advance(Queues::STATUS_TTL);
        $this->login = $this->login();
        self::assertSame(['envelope' => null], $this->readStatus()->json);
    }

    public function testTheRuntimeLearnsWhenTheOwnerIsActive(): void
    {
        self::assertTrue($this->remoteActive());
        $this->clock->advance(120);
        self::assertFalse($this->remoteActive());
        $this->browser('GET', '/api/auth/session', login: $this->login);
        self::assertTrue($this->remoteActive());
    }

    public function testUnpairingADeviceDropsItsEnvelopesAndStatus(): void
    {
        $this->postInbox($this->envelope('in', 1));
        $this->postInbox($this->envelope('in', 1, self::OTHER));
        $this->runtime('PUT', '/api/runtime/status', ['envelope' => $this->envelope('status', 1)]);
        $response = $this->runtime('PUT', '/api/runtime/devices', ['devices' => [self::OTHER]]);
        self::assertSame(['devices' => 1, 'removed' => 1], $response->json);
        self::assertSame(1, $this->rows('envelopes'));
        self::assertSame(0, $this->rows('status_snapshots'));
    }

    public function testAcksTakeOnlyPositiveIntegerIds(): void
    {
        foreach ([['1'], [0], [-1], [1.5], array_fill(0, 51, 1)] as $ids) {
            self::assertError(400, 'bad_request', $this->runtime('POST', '/api/runtime/inbox/ack', ['ids' => $ids]));
        }
        self::assertSame(['deleted' => 0], $this->runtime('POST', '/api/runtime/inbox/ack', ['ids' => []])->json);
    }

    private function remoteActive(): mixed
    {
        $response = $this->runtime('GET', '/api/runtime/inbox');
        self::assertIsArray($response->json);

        return $response->json['remote_active'] ?? null;
    }

    /**
     * @param array<string, int|string> $envelope
     */
    private function postInbox(array $envelope): \Syrion\Relay\Http\Response
    {
        return $this->browser('POST', '/api/inbox', ['envelope' => $envelope], login: $this->login);
    }

    private function readStatus(): \Syrion\Relay\Http\Response
    {
        $response = $this->browser('GET', '/api/status', query: ['device' => self::DEVICE], login: $this->login);
        self::assertSame(200, $response->status, $response->body());

        return $response;
    }
}
