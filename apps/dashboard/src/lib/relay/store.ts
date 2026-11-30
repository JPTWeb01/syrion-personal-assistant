/**
 * This phone's pairing, in IndexedDB (ADR-0026). Never localStorage: the envelope keys are
 * non-extractable CryptoKeys, which IndexedDB keeps as they are and no script can read out.
 *
 * Holds the device id and label, the two envelope keys, and three counters: the last seq this phone
 * sent, and the last seq it accepted from the PC for replies and for status.
 */
import type { EnvelopeKeys } from "@/lib/relay/crypto";

export type PairedPhone = { device: string; label: string; keys: EnvelopeKeys; pairedAt: number };
export type Counter = "sent" | "out" | "status";

const DB = "syrion-relay";
const STORE = "phone";

function open(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("indexeddb"));
  });
}

/** Run `work` in one transaction; resolves once it has committed. */
async function transact<T>(
  mode: IDBTransactionMode,
  work: (store: IDBObjectStore, done: (value: T) => void) => void,
): Promise<T> {
  const db = await open();
  try {
    return await new Promise<T>((resolve, reject) => {
      const tx = db.transaction(STORE, mode);
      let result: T;
      work(tx.objectStore(STORE), (value) => (result = value));
      tx.oncomplete = () => resolve(result);
      tx.onerror = () => reject(tx.error ?? new Error("indexeddb"));
      tx.onabort = () => reject(tx.error ?? new Error("indexeddb"));
    });
  } finally {
    db.close();
  }
}

export function loadPhone(): Promise<PairedPhone | null> {
  return transact("readonly", (store, done) => {
    const request = store.get("phone");
    request.onsuccess = () => done((request.result as PairedPhone | undefined) ?? null);
  });
}

/** Store a new pairing, replacing any earlier one and starting every counter at zero. */
export function savePhone(phone: PairedPhone): Promise<void> {
  return transact("readwrite", (store, done) => {
    store.clear();
    store.put(phone, "phone");
    for (const counter of ["sent", "out", "status"] satisfies Counter[]) store.put(0, counter);
    done(undefined);
  });
}

/** Forget this phone's pairing and keys. The PC still lists it until it is revoked there. */
export function forgetPhone(): Promise<void> {
  return transact("readwrite", (store, done) => {
    store.clear();
    done(undefined);
  });
}

export function lastSeq(counter: Counter): Promise<number> {
  return transact("readonly", (store, done) => {
    const request = store.get(counter);
    request.onsuccess = () => done(typeof request.result === "number" ? request.result : 0);
  });
}

/** The next seq to send. One transaction, so two tabs never take the same one. */
export function nextSeq(): Promise<number> {
  return transact("readwrite", (store, done) => {
    const request = store.get("sent");
    request.onsuccess = () => {
      const next = (typeof request.result === "number" ? request.result : 0) + 1;
      store.put(next, "sent");
      done(next);
    };
  });
}

/** Remember the highest seq accepted from the PC, so an old envelope is never taken again. */
export function accept(counter: "out" | "status", seq: number): Promise<void> {
  return transact("readwrite", (store, done) => {
    const request = store.get(counter);
    request.onsuccess = () => {
      if (typeof request.result !== "number" || seq > request.result) store.put(seq, counter);
      done(undefined);
    };
  });
}
