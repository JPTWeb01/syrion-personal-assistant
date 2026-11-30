/**
 * The dashboard's relay crypto reproduces the runtime's shared vectors byte for byte
 * (packages/contracts/relay/crypto.vectors.json, made by services/runtime/tests/relay/make_vectors.py).
 * Runs in Node's WebCrypto, which is the same API the browser has.
 */
import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";

import {
  CryptoError,
  PairingSecret,
  b64url,
  b64urlDecode,
  deriveKeys,
  deviceId,
  openEnvelope,
  seal,
  type EnvelopeKeys,
  type Kind,
  type Message,
} from "../src/lib/relay/crypto";

type Vectors = {
  now: number;
  keys: Record<
    | "device_private"
    | "device_public"
    | "runtime_private"
    | "runtime_public"
    | "device"
    | "inbound"
    | "outbound",
    string
  >;
  pairing: {
    raw: string;
    user_handle: string;
    fragment: string;
    pair_id: string;
    registration_challenge: string;
    code: string;
    request: Record<string, unknown>;
    request_blob: string;
    replies: Record<string, { message: Record<string, unknown>; blob: string }>;
    rejects: { name: string; label: "request" | "reply"; blob: string; error: string }[];
  };
  envelopes: {
    name: string;
    kind: Kind;
    message: Message;
    plaintext: string;
    nonce: string;
    envelope: { seq: number; ts: number };
  }[];
  rejects: {
    name: string;
    kind: Kind;
    after_seq: number;
    now: number;
    envelope: unknown;
    error: string;
  }[];
  accepts: { name: string; kind: Kind; after_seq: number; now: number; envelope: unknown }[];
};

const VECTORS = JSON.parse(
  readFileSync(
    path.resolve(__dirname, "../../../packages/contracts/relay/crypto.vectors.json"),
    "utf8",
  ),
) as Vectors;

/** Test only: a fixed private key from the vectors. The dashboard itself only ever generates one. */
async function importPrivate(privateB64: string, publicB64: string): Promise<CryptoKey> {
  return crypto.subtle.importKey(
    "jwk",
    { kty: "OKP", crv: "X25519", d: privateB64, x: publicB64 },
    { name: "X25519" },
    false,
    ["deriveBits"],
  );
}

async function phoneKeys(extractable = false): Promise<EnvelopeKeys> {
  const { keys, pairing } = VECTORS;
  return deriveKeys(
    await importPrivate(keys.device_private, keys.device_public),
    b64urlDecode(keys.runtime_public),
    { secret: b64urlDecode(pairing.raw), device: keys.device, extractable },
  );
}

async function refusal(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    if (error instanceof CryptoError) return error.code;
    throw error;
  }
  return "accepted";
}

test("the device id and both envelope keys match the runtime's", async () => {
  const { keys } = VECTORS;
  expect(await deviceId(b64urlDecode(keys.device_public))).toBe(keys.device);
  const derived = await phoneKeys(true);
  const raw = async (key: CryptoKey) =>
    b64url(new Uint8Array(await crypto.subtle.exportKey("raw", key)));
  expect(await raw(derived.inbound)).toBe(keys.inbound);
  expect(await raw(derived.outbound)).toBe(keys.outbound);
  // The runtime's side of the exchange agrees.
  const runtime = await deriveKeys(
    await importPrivate(keys.runtime_private, keys.runtime_public),
    b64urlDecode(keys.device_public),
    { secret: b64urlDecode(VECTORS.pairing.raw), device: keys.device, extractable: true },
  );
  expect(await raw(runtime.inbound)).toBe(keys.inbound);
});

test("keys are not extractable unless a test asks", async () => {
  const keys = await phoneKeys();
  expect(keys.inbound.extractable).toBe(false);
  expect(keys.outbound.extractable).toBe(false);
});

test("a low-order public key is refused", async () => {
  const { keys, pairing } = VECTORS;
  const code = await refusal(
    deriveKeys(await importPrivate(keys.device_private, keys.device_public), new Uint8Array(32), {
      secret: b64urlDecode(pairing.raw),
      device: keys.device,
    }),
  );
  expect(code).toBe("bad_public_key");
});

test("pairing values match: id, challenge, code, request and replies", async () => {
  const { pairing, keys } = VECTORS;
  const [secretPart, handle] = pairing.fragment.split(".");
  expect(secretPart).toBe(pairing.raw);
  expect(handle).toBe(pairing.user_handle);
  const secret = await PairingSecret.from(b64urlDecode(pairing.raw));
  expect(secret.pairId).toBe(pairing.pair_id);
  expect(b64url(await secret.registrationChallenge(b64urlDecode(keys.device_public)))).toBe(
    pairing.registration_challenge,
  );
  expect(
    await secret.code(b64urlDecode(keys.device_public), b64urlDecode(keys.runtime_public)),
  ).toBe(pairing.code);
  expect(await secret.seal("request", pairing.request)).toBe(pairing.request_blob);
  for (const { message, blob } of Object.values(pairing.replies)) {
    expect(await secret.seal("reply", message)).toBe(blob);
    expect(await secret.open("reply", blob)).toEqual(message);
  }
});

test("a pairing blob is refused for the same reason as in the runtime", async () => {
  const secret = await PairingSecret.from(b64urlDecode(VECTORS.pairing.raw));
  for (const reject of VECTORS.pairing.rejects)
    expect(await refusal(secret.open(reject.label, reject.blob)), reject.name).toBe(reject.error);
});

test("sealing with the same nonce gives the runtime's envelope exactly", async () => {
  const keys = await phoneKeys();
  for (const vector of VECTORS.envelopes) {
    expect(JSON.stringify(vector.message), vector.name).toBe(vector.plaintext);
    const envelope = await seal(keys, {
      kind: vector.kind,
      device: VECTORS.keys.device,
      seq: vector.envelope.seq,
      ts: vector.envelope.ts,
      message: vector.message,
      nonce: b64urlDecode(vector.nonce),
    });
    expect(envelope, vector.name).toEqual(vector.envelope);
    const opened = await openEnvelope(keys, vector.envelope, {
      kind: vector.kind,
      afterSeq: vector.envelope.seq - 1,
      now: VECTORS.now,
    });
    expect(opened.message, vector.name).toEqual(vector.message);
  }
});

test("every bad envelope is refused with the runtime's code", async () => {
  const keys = await phoneKeys();
  for (const reject of VECTORS.rejects) {
    const code = await refusal(
      openEnvelope(keys, reject.envelope, {
        kind: reject.kind,
        afterSeq: reject.after_seq,
        now: reject.now,
      }),
    );
    expect(code, reject.name).toBe(reject.error);
  }
  for (const accept of VECTORS.accepts) {
    const code = await refusal(
      openEnvelope(keys, accept.envelope, {
        kind: accept.kind,
        afterSeq: accept.after_seq,
        now: accept.now,
      }),
    );
    expect(code, accept.name).toBe("accepted");
  }
});

test("base64url is as strict as the runtime's", () => {
  for (const bad of ["a+b", "a/b", "ab==", "A", 5, null])
    expect(() => b64urlDecode(bad)).toThrow(CryptoError);
  expect(b64urlDecode("")).toEqual(new Uint8Array(0));
  expect(() => b64urlDecode("AAAA", 3)).toThrow(CryptoError);
});
