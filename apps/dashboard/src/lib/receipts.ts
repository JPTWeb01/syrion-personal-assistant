/**
 * Receipts (ADR-0065): a photo is made smaller here before it is sent, as a plain JPEG, so an
 * upload is quick and a phone's picture fits the relay. The PC cleans it again either way.
 */
import { ApiError } from "@/lib/errors";
import { b64url } from "@/lib/relay/crypto";
import { currentLink } from "@/lib/relay/link";

/** The same as the PC's `relay_client/receipts.py`. */
export const PART_BYTES = 22 * 1024;
export const MAX_PARTS = 40;
/** The most a phone sends: 40 parts. */
export const PHONE_MAX_BYTES = PART_BYTES * MAX_PARTS;
/** The PC's own limit on an upload. */
export const PC_MAX_BYTES = 15 * 1024 * 1024;
export const LONG_SIDE = 1600;
const SENT_AS_IS = ["image/jpeg", "image/png", "image/webp"];

/** Cents as Canadian dollars, like $1,234.56. */
export function cad(cents: number | null | undefined): string {
  if (cents === null || cents === undefined) return "—";
  return (cents / 100).toLocaleString("en-CA", { style: "currency", currency: "CAD" });
}

/** Typed dollars ("12.5", "$1,234.56") as cents; null when empty, undefined when not a number. */
export function toCents(typed: string): number | null | undefined {
  const plain = typed.replace(/[$,\s]/g, "");
  if (plain === "") return null;
  if (!/^-?\d+(\.\d{0,2})?$/.test(plain)) return undefined;
  return Math.round(Number(plain) * 100);
}

/** Cents as the text in an amount box. */
export function fromCents(cents: number | null | undefined): string {
  return cents === null || cents === undefined ? "" : (cents / 100).toFixed(2);
}

function scaled(width: number, height: number, side: number): [number, number] {
  const ratio = Math.min(1, side / Math.max(width, height));
  return [Math.max(1, Math.round(width * ratio)), Math.max(1, Math.round(height * ratio))];
}

async function asJpeg(bitmap: ImageBitmap, side: number, quality: number): Promise<Blob | null> {
  const [width, height] = scaled(bitmap.width, bitmap.height, side);
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  if (!context) return null;
  context.fillStyle = "#fff"; // a transparent picture goes on white, like paper
  context.fillRect(0, 0, width, height);
  context.drawImage(bitmap, 0, 0, width, height);
  return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
}

/**
 * The photo as a JPEG at most `LONG_SIDE` pixels a side and at most `maxBytes`. A photo this
 * browser can't open is sent as it is when it is a JPEG, PNG or WebP, and refused otherwise.
 */
export async function shrink(file: Blob, maxBytes: number): Promise<Blob> {
  let bitmap: ImageBitmap | null = null;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  } catch {
    bitmap = null;
  }
  if (!bitmap) {
    if (SENT_AS_IS.includes(file.type) && file.size <= maxBytes) return file;
    throw new ApiError(415, "not_a_picture");
  }
  try {
    for (const [side, quality] of [
      [LONG_SIDE, 0.85],
      [LONG_SIDE, 0.7],
      [1280, 0.7],
      [1024, 0.6],
    ] as const) {
      const jpeg = await asJpeg(bitmap, side, quality);
      if (jpeg && jpeg.size <= maxBytes) return jpeg;
    }
  } finally {
    bitmap.close();
  }
  throw new ApiError(413, "too_large");
}

function uploadId(): string {
  return Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

/** A picture sent to the PC through the relay: every part at once, the last answer has it. */
export async function sendInParts<T>(picture: Blob): Promise<T> {
  const live = currentLink();
  if (!live) throw new ApiError(401, "unauthenticated");
  const bytes = new Uint8Array(await picture.arrayBuffer());
  if (bytes.length === 0) throw new ApiError(400, "empty");
  if (bytes.length > PHONE_MAX_BYTES) throw new ApiError(413, "too_large");
  const upload = uploadId();
  const parts = Math.ceil(bytes.length / PART_BYTES);
  const answers = await Promise.all(
    Array.from({ length: parts }, (_, part) =>
      live.request<{ receipt?: unknown }>("receipts.add", {
        upload,
        part,
        parts,
        picture: b64url(bytes.subarray(part * PART_BYTES, (part + 1) * PART_BYTES)),
      }),
    ),
  );
  const added = answers.find((answer) => answer.receipt !== undefined);
  if (!added) throw new ApiError(502, "not_received");
  return added as T;
}
