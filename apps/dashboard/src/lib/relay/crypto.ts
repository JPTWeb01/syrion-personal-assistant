/**
 * Envelope and pairing cryptography for the remote dashboard (ADR-0025, ADR-0026).
 *
 * A line-for-line mirror of services/runtime/src/syrion_runtime/relay_client/crypto.py, on
 * WebCrypto only. Both sides must reproduce packages/contracts/relay/crypto.vectors.json exactly:
 * the same bytes, and the same error code for every refusal, checked in the same order.
 *
 * Keys made here are non-extractable: a script on the page can use them while it runs, but can't
 * read them out, and they are never written anywhere but IndexedDB.
 */

export const VERSION = 1;
export const NONCE_BYTES = 12;
export const TAG_BYTES = 16;
export const MAC_BYTES = 32;
export const MAX_PLAINTEXT = 32 * 1024;
export const MAX_SKEW = 300;
const MAX_SEQ = Number.MAX_SAFE_INTEGER; // 2^53 - 1, the same bound as the runtime and the relay

export type Kind = "in" | "out" | "status";
export type Message = { type: string } & Record<string, unknown>;
export type Envelope = {
  v: number;
  kind: Kind;
  device: string;
  seq: number;
  ts: number;
  nonce: string;
  ct: string;
};

/** Anything that fails to verify or decode. The code names the check, never the data. */
export class CryptoError extends Error {
  constructor(readonly code: string) {
    super(code);
    this.name = "CryptoError";
  }
}

type Bytes = Uint8Array<ArrayBuffer>;
const subtle = (): SubtleCrypto => globalThis.crypto.subtle;
const encoder = new TextEncoder();
const HEX32 = /^[0-9a-f]{32}$/;
const B64URL = /^[A-Za-z0-9_-]*$/;

// -- encoding --------------------------------------------------------------------------------------

export function utf8(text: string): Bytes {
  return encoder.encode(text);
}

export function concat(...parts: Uint8Array[]): Bytes {
  const out = new Uint8Array(parts.reduce((total, part) => total + part.length, 0));
  let offset = 0;
  for (const part of parts) {
    out.set(part, offset);
    offset += part.length;
  }
  return out;
}

export function hex(data: Uint8Array): string {
  return Array.from(data, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function b64url(data: Uint8Array): string {
  let binary = "";
  for (const byte of data) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function b64urlDecode(text: unknown, maxChars = 65536): Bytes {
  if (typeof text !== "string" || text.length > maxChars || !B64URL.test(text))
    throw new CryptoError("bad_encoding");
  if (text.length % 4 === 1) throw new CryptoError("bad_encoding");
  const binary = atob(text.replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}

function equal(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= (a[i] ?? 0) ^ (b[i] ?? 0);
  return diff === 0;
}

/** JSON as Python's json.dumps(..., separators=(",", ":"), ensure_ascii=True) writes it. */
function asciiJson(value: unknown): string {
  return JSON.stringify(value).replace(
    /[\u0080-￿]/g,
    (char) => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`,
  );
}

function parseJson(data: Uint8Array): unknown {
  try {
    return JSON.parse(new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(data));
  } catch {
    throw new CryptoError("bad_message");
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function sha256(...parts: Uint8Array[]): Promise<Bytes> {
  return new Uint8Array(await subtle().digest("SHA-256", concat(...parts)));
}

async function hkdfKey(ikm: Uint8Array): Promise<CryptoKey> {
  return subtle().importKey("raw", concat(ikm), "HKDF", false, ["deriveBits", "deriveKey"]);
}

/** HKDF-SHA256. An empty salt is the same as none: HMAC pads both to zeros (RFC 5869). */
async function hkdf(ikm: CryptoKey, salt: Uint8Array, info: Uint8Array, length: number) {
  const params = { name: "HKDF", hash: "SHA-256", salt: concat(salt), info: concat(info) };
  return new Uint8Array(await subtle().deriveBits(params, ikm, length * 8));
}

// -- keys ------------------------------------------------------------------------------------------

/** The two AES-256-GCM keys of this phone: `inbound` seals to the PC, `outbound` opens its replies. */
export type EnvelopeKeys = { inbound: CryptoKey; outbound: CryptoKey };

/** The X25519 algorithm, or null where this browser doesn't have it. */
export async function supportsX25519(): Promise<boolean> {
  try {
    await subtle().generateKey({ name: "X25519" }, false, ["deriveBits"]);
    return true;
  } catch {
    return false;
  }
}

/** This phone's key pair. The private half can't be exported, even by this page. */
export async function newKeyPair(): Promise<{ privateKey: CryptoKey; publicKey: Bytes }> {
  const pair = (await subtle().generateKey({ name: "X25519" }, false, [
    "deriveBits",
  ])) as CryptoKeyPair;
  const publicKey = new Uint8Array(await subtle().exportKey("raw", pair.publicKey));
  return { privateKey: pair.privateKey, publicKey };
}

/** A device is named by its public key, so neither side chooses the name. */
export async function deviceId(devicePublic: Uint8Array): Promise<string> {
  return hex(await sha256(utf8("syrion.device.v1\n"), devicePublic)).slice(0, 32);
}

export async function deriveKeys(
  privateKey: CryptoKey,
  peerPublic: Uint8Array,
  {
    secret,
    device,
    extractable = false,
  }: { secret: Uint8Array; device: string; extractable?: boolean },
): Promise<EnvelopeKeys> {
  let shared: Bytes;
  try {
    const peer = await subtle().importKey("raw", concat(peerPublic), { name: "X25519" }, true, []);
    shared = new Uint8Array(
      await subtle().deriveBits({ name: "X25519", public: peer }, privateKey, 256),
    );
  } catch {
    throw new CryptoError("bad_public_key"); // a wrong length or a low-order point
  }
  if (shared.every((byte) => byte === 0)) throw new CryptoError("bad_public_key");
  const ikm = await hkdfKey(shared);
  const salt = await sha256(utf8("syrion.relay.v1 salt\n"), secret);
  const prefix = utf8(`syrion.relay.v1 key\n${device}\n`);
  const aes = async (label: string) =>
    subtle().importKey(
      "raw",
      await hkdf(ikm, salt, concat(prefix, utf8(label)), 32),
      "AES-GCM",
      extractable,
      ["encrypt", "decrypt"],
    );
  return { inbound: await aes("in"), outbound: await aes("out") };
}

// -- envelopes -------------------------------------------------------------------------------------

export function additionalData(kind: string, device: string, seq: number, ts: number): Bytes {
  return utf8(`syrion.relay.v${VERSION}\n${kind}\n${device}\n${seq}\n${ts}`);
}

function keyFor(keys: EnvelopeKeys, kind: Kind): CryptoKey {
  return kind === "in" ? keys.inbound : keys.outbound;
}

export async function seal(
  keys: EnvelopeKeys,
  {
    kind,
    device,
    seq,
    ts,
    message,
    nonce,
  }: { kind: Kind; device: string; seq: number; ts: number; message: Message; nonce?: Uint8Array },
): Promise<Envelope> {
  const plaintext = utf8(JSON.stringify(message));
  if (plaintext.length > MAX_PLAINTEXT) throw new CryptoError("too_large");
  // A fixed nonce is for the shared vectors only; everything else gets a fresh random one.
  const iv = concat(nonce ?? globalThis.crypto.getRandomValues(new Uint8Array(NONCE_BYTES)));
  const ct = await subtle().encrypt(
    { name: "AES-GCM", iv, additionalData: additionalData(kind, device, seq, ts) },
    keyFor(keys, kind),
    plaintext,
  );
  return { v: VERSION, kind, device, seq, ts, nonce: b64url(iv), ct: b64url(new Uint8Array(ct)) };
}

export type Opened = { device: string; seq: number; ts: number; message: Message };

const ENVELOPE_KEYS = ["ct", "device", "kind", "nonce", "seq", "ts", "v"].join(",");

/** Like Python's `type(x) is int`: a whole JSON number, never a boolean or a fraction. */
function isInt(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value);
}

/** Check and decrypt one envelope of `kind`. `afterSeq` is the last seq accepted. */
export async function openEnvelope(
  keys: EnvelopeKeys,
  envelope: unknown,
  { kind, afterSeq, now }: { kind: Kind; afterSeq: number; now: number },
): Promise<Opened> {
  if (!isObject(envelope) || Object.keys(envelope).sort().join(",") !== ENVELOPE_KEYS)
    throw new CryptoError("bad_envelope");
  const { device, seq, ts } = envelope;
  if (typeof device !== "string" || !HEX32.test(device)) throw new CryptoError("bad_envelope");
  if (envelope.v !== VERSION || !isInt(seq) || !isInt(ts) || seq < 1 || seq > MAX_SEQ || ts < 0)
    throw new CryptoError("bad_envelope");
  if (envelope.kind !== kind) throw new CryptoError("wrong_kind");
  const nonce = b64urlDecode(envelope.nonce, 16);
  const ct = b64urlDecode(envelope.ct, 43692);
  if (nonce.length !== NONCE_BYTES || ct.length < TAG_BYTES) throw new CryptoError("bad_envelope");
  let plaintext: Bytes;
  try {
    plaintext = new Uint8Array(
      await subtle().decrypt(
        { name: "AES-GCM", iv: nonce, additionalData: additionalData(kind, device, seq, ts) },
        keyFor(keys, kind),
        ct,
      ),
    );
  } catch {
    throw new CryptoError("forged");
  }
  // Only checked once the envelope is known to be genuine, so a forgery can't move the counter.
  if (seq <= afterSeq) throw new CryptoError("replayed");
  if (Math.abs(now - ts) > MAX_SKEW) throw new CryptoError("stale");
  const message = parseJson(plaintext);
  if (!isObject(message) || typeof message.type !== "string") throw new CryptoError("bad_message");
  return { device, seq, ts, message: message as Message };
}

// -- pairing ---------------------------------------------------------------------------------------

type Label = "request" | "reply";

/** The one-time secret behind a QR code. */
export class PairingSecret {
  private constructor(
    readonly raw: Bytes,
    readonly pairId: string,
    private readonly macKey: CryptoKey,
  ) {}

  static async from(raw: Uint8Array): Promise<PairingSecret> {
    const ikm = await hkdfKey(raw);
    const empty = new Uint8Array(0);
    const pairId = hex(await hkdf(ikm, empty, utf8("syrion.pair.v1 id"), 16));
    const macKey = await subtle().importKey(
      "raw",
      await hkdf(ikm, empty, utf8("syrion.pair.v1 mac"), 32),
      { name: "HMAC", hash: "SHA-256" },
      false,
      ["sign"],
    );
    return new PairingSecret(concat(raw), pairId, macKey);
  }

  private async hmac(data: Uint8Array): Promise<Bytes> {
    return new Uint8Array(await subtle().sign("HMAC", this.macKey, concat(data)));
  }

  private mac(label: Label, payload: Uint8Array): Promise<Bytes> {
    return this.hmac(concat(utf8(`syrion.pair.v1 ${label}\n${this.pairId}\n`), payload));
  }

  async seal(label: Label, message: Record<string, unknown>): Promise<string> {
    const payload = utf8(asciiJson(message));
    return b64url(concat(await this.mac(label, payload), payload));
  }

  async open(label: Label, blob: unknown): Promise<Record<string, unknown>> {
    const raw = b64urlDecode(blob, 6144);
    const tag = raw.subarray(0, MAC_BYTES);
    const payload = raw.subarray(MAC_BYTES);
    if (tag.length !== MAC_BYTES || !equal(tag, await this.mac(label, payload)))
      throw new CryptoError("forged");
    const message = parseJson(payload);
    if (!isObject(message) || message.v !== VERSION) throw new CryptoError("bad_message");
    return message;
  }

  /** The phone's passkey registration signs over this, binding the passkey to its key. */
  registrationChallenge(devicePublic: Uint8Array): Promise<Bytes> {
    return sha256(utf8("syrion.pair.v1 register\n"), this.raw, devicePublic);
  }

  /** The six digits this phone shows and the owner types on the PC. */
  async code(devicePublic: Uint8Array, runtimePublic: Uint8Array): Promise<string> {
    const digest = await this.hmac(
      concat(utf8("syrion.pair.v1 code\n"), devicePublic, runtimePublic),
    );
    const number = new DataView(digest.buffer).getUint32(0, false);
    return String(number % 1_000_000).padStart(6, "0");
  }
}
