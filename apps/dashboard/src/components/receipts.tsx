"use client";

import { Camera, ImagePlus, RefreshCw, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";

import { RequireSession, useSession } from "@/components/session";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { useMode } from "@/lib/mode";
import { cad, fromCents, toCents } from "@/lib/receipts";
import {
  ApiError,
  RUNTIME_URL,
  api,
  describeError,
  type Receipt,
  type ReceiptCategory,
  type ReceiptChange,
  type ReceiptItem,
  type ReceiptPayment,
  type ReceiptStatus,
  type ReceiptsList,
} from "@/lib/runtime";

const STATUS: Record<ReceiptStatus, { label: string; tone: BadgeTone }> = {
  waiting: { label: "Being read", tone: "neutral" },
  read: { label: "Check it", tone: "warning" },
  failed: { label: "Couldn't read", tone: "danger" },
  confirmed: { label: "Confirmed", tone: "success" },
};

const CATEGORIES: Record<ReceiptCategory, string> = {
  groceries: "Groceries",
  dining: "Dining",
  fuel: "Fuel",
  transport: "Transport",
  shopping: "Shopping",
  household: "Household",
  health: "Health",
  bills: "Bills",
  entertainment: "Entertainment",
  travel: "Travel",
  other: "Other",
};

const PAYMENTS: Record<ReceiptPayment, string> = {
  "": "Not shown",
  cash: "Cash",
  debit: "Debit",
  credit: "Credit",
  other: "Other",
};

const AMOUNTS = [
  ["subtotal", "Subtotal"],
  ["gst", "GST"],
  ["pst", "PST / QST"],
  ["hst", "HST"],
  ["tip", "Tip"],
  ["total", "Total"],
] as const;
type Amount = (typeof AMOUNTS)[number][0];

const FIELD = "min-h-10 w-full rounded-md border bg-background px-2";

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

function when(seconds: number): string {
  return new Date(seconds * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

function monthName(month: string): string {
  const [year, number] = month.split("-").map(Number);
  return new Date(year ?? 2000, (number ?? 1) - 1, 1).toLocaleString(undefined, {
    month: "long",
    year: "numeric",
  });
}

type Line = { name: string; amount: string };

/** What the form holds: amounts as typed text, turned into cents when saved. */
type Draft = {
  merchant: string;
  date: string;
  currency: string;
  amounts: Record<Amount, string>;
  payment: ReceiptPayment;
  category: ReceiptCategory | "";
  items: Line[];
  note: string;
};

function draftOf(receipt: Receipt): Draft {
  return {
    merchant: receipt.merchant,
    date: receipt.date ?? "",
    currency: receipt.currency,
    amounts: Object.fromEntries(AMOUNTS.map(([key]) => [key, fromCents(receipt[key])])) as Record<
      Amount,
      string
    >,
    payment: receipt.payment,
    category: receipt.category ?? "",
    items: receipt.items.map((item) => ({ name: item.name, amount: fromCents(item.amount) })),
    note: receipt.note,
  };
}

/** The change to send, or the sentence on what to fix first. */
function changeOf(draft: Draft, confirm: boolean): ReceiptChange | string {
  const change: ReceiptChange = {
    merchant: draft.merchant.trim(),
    date: draft.date.trim() || null,
    currency: draft.currency.trim().toUpperCase() || "CAD",
    payment: draft.payment,
    category: draft.category || null,
    note: draft.note.trim(),
    confirm,
    items: [],
  };
  if (!/^[A-Z]{3}$/.test(change.currency ?? ""))
    return "Type the currency as three letters, like CAD.";
  for (const [key, label] of AMOUNTS) {
    const cents = toCents(draft.amounts[key]);
    if (cents === undefined || (cents !== null && cents < 0))
      return `${label} isn't an amount. Type it like 12.34.`;
    change[key] = cents;
  }
  for (const line of draft.items) {
    if (!line.name.trim()) continue;
    const cents = toCents(line.amount);
    if (cents === undefined) return `The amount for "${line.name}" isn't an amount.`;
    change.items?.push({ name: line.name.trim(), amount: cents });
  }
  if (confirm && change.total === null) return "Type the total before confirming.";
  return change;
}

function Uploader({
  remote,
  onAdded,
  onError,
}: {
  remote: boolean;
  onAdded: (receipt: Receipt, duplicates: number) => void;
  onError: (caught: unknown) => void;
}) {
  const camera = useRef<HTMLInputElement>(null);
  const files = useRef<HTMLInputElement>(null);
  const [sending, setSending] = useState<string | null>(null);

  async function send(event: ChangeEvent<HTMLInputElement>) {
    const picked = Array.from(event.target.files ?? []);
    event.target.value = "";
    let last: Receipt | null = null;
    let duplicates = 0;
    try {
      for (const [index, file] of picked.entries()) {
        setSending(
          picked.length > 1 ? `Sending ${index + 1} of ${picked.length}…` : "Sending the picture…",
        );
        const added = await api.addReceipt(file);
        last = added.receipt;
        if (added.duplicate) duplicates++;
      }
      if (last) onAdded(last, duplicates);
    } catch (caught) {
      onError(caught);
    } finally {
      setSending(null);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <input
        ref={camera}
        type="file"
        accept="image/*"
        capture="environment"
        className="hidden"
        aria-label="Take a photo of a receipt"
        onChange={(event) => void send(event)}
      />
      <input
        ref={files}
        type="file"
        accept="image/jpeg,image/png,image/webp,image/heic,image/heif"
        multiple
        className="hidden"
        aria-label="Choose receipt pictures"
        onChange={(event) => void send(event)}
      />
      {remote && (
        <Button disabled={sending !== null} onClick={() => camera.current?.click()}>
          <Camera aria-hidden="true" />
          Take a photo
        </Button>
      )}
      <Button
        variant={remote ? "outline" : "primary"}
        disabled={sending !== null}
        onClick={() => files.current?.click()}
      >
        <ImagePlus aria-hidden="true" />
        {remote ? "Choose pictures" : "Upload receipts"}
      </Button>
      {sending && (
        <span className="text-sm text-muted-foreground" role="status">
          {sending}
        </span>
      )}
    </div>
  );
}

function StatusCard({
  list,
  remote,
  onAdded,
  onError,
}: {
  list: ReceiptsList;
  remote: boolean;
  onAdded: (receipt: Receipt, duplicates: number) => void;
  onError: (caught: unknown) => void;
}) {
  const { counts, month_total: total } = list;
  return (
    <Card className="space-y-3" aria-labelledby="receipts-status-heading">
      <div className="flex flex-wrap items-center gap-3">
        <CardTitle id="receipts-status-heading" className="flex-1">
          {monthName(list.month)}: {cad(total.total)}
        </CardTitle>
        <Badge tone={counts.read > 0 ? "warning" : "neutral"}>
          {plural(counts.read, "to check", "to check")}
        </Badge>
      </div>
      <CardDescription>
        {plural(total.count, "confirmed receipt", "confirmed receipts")} dated this month, in
        Canadian dollars. A receipt counts only once you&apos;ve checked and confirmed it. Pictures
        are read on the PC by a local model only, and their location and camera details are removed.
      </CardDescription>
      {list.reading && (
        <p className="text-sm text-warning-foreground" role="status">
          {plural(counts.waiting, "receipt is", "receipts are")} waiting: {list.reading.message}.
        </p>
      )}
      <Uploader remote={remote} onAdded={onAdded} onError={onError} />
    </Card>
  );
}

function Editor({
  receipt,
  remote,
  busy,
  onSave,
  onReadAgain,
  onDelete,
  onClose,
}: {
  receipt: Receipt;
  remote: boolean;
  busy: boolean;
  onSave: (change: ReceiptChange) => void;
  onReadAgain: () => void;
  onDelete: () => void;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState<Draft>(() => draftOf(receipt));
  const [problem, setProblem] = useState<string | null>(null);
  const [sure, setSure] = useState(false);

  function save(event: FormEvent, confirm: boolean) {
    event.preventDefault();
    const change = changeOf(draft, confirm);
    if (typeof change === "string") {
      setProblem(change);
      return;
    }
    setProblem(null);
    onSave(change);
  }

  const set = (patch: Partial<Draft>) => setDraft((current) => ({ ...current, ...patch }));
  const waiting = receipt.status === "waiting";

  return (
    <Card className="space-y-4" aria-labelledby="receipt-heading">
      <div className="flex flex-wrap items-center gap-3">
        <CardTitle id="receipt-heading" className="flex-1">
          {receipt.merchant || "Receipt"}
        </CardTitle>
        <Badge tone={STATUS[receipt.status].tone}>{STATUS[receipt.status].label}</Badge>
        <Button variant="ghost" onClick={onClose}>
          Close
        </Button>
      </div>
      <p className="text-sm text-muted-foreground">
        Added {when(receipt.added_at)} from {receipt.source === "phone" ? "a phone" : "this PC"}
        {receipt.read_by && `, read by ${receipt.read_by} on the PC`}
        {receipt.confirmed_at && `, confirmed ${when(receipt.confirmed_at)}`}.
      </p>
      {waiting && (
        <p className="text-sm" role="status">
          The PC is reading this receipt. Its fields fill in when it&apos;s done; you can also type
          them yourself now.
        </p>
      )}
      {receipt.status === "failed" && (
        <p className="text-sm text-danger-foreground" role="status">
          The model couldn&apos;t read this picture after three tries. Type the fields yourself, or
          read it again.
        </p>
      )}
      {receipt.warnings.length > 0 && (
        <ul className="list-disc space-y-1 rounded-md border border-warning bg-warning/20 p-3 pl-8 text-sm">
          {receipt.warnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      )}
      <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
        {!remote && (
          // eslint-disable-next-line @next/next/no-img-element -- served by the runtime, no-store
          <img
            src={`${RUNTIME_URL}/api/receipts/${receipt.id}/picture`}
            alt={`The receipt from ${receipt.merchant || "an unknown shop"}`}
            width={receipt.width}
            height={receipt.height}
            className="h-auto max-h-[70vh] w-full rounded-md border object-contain"
          />
        )}
        <form className="space-y-3" onSubmit={(event) => save(event, true)}>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-sm sm:col-span-2">
              <span className="block font-medium">Shop</span>
              <input
                value={draft.merchant}
                maxLength={120}
                onChange={(event) => set({ merchant: event.target.value })}
                className={FIELD}
              />
            </label>
            <label className="space-y-1 text-sm">
              <span className="block font-medium">Date</span>
              <input
                type="date"
                value={draft.date}
                onChange={(event) => set({ date: event.target.value })}
                className={FIELD}
              />
            </label>
            <label className="space-y-1 text-sm">
              <span className="block font-medium">Currency</span>
              <input
                value={draft.currency}
                maxLength={3}
                onChange={(event) => set({ currency: event.target.value })}
                className={FIELD}
              />
            </label>
            {AMOUNTS.map(([key, label]) => (
              <label key={key} className="space-y-1 text-sm">
                <span className="block font-medium">{label}</span>
                <input
                  inputMode="decimal"
                  value={draft.amounts[key]}
                  placeholder="0.00"
                  onChange={(event) =>
                    set({ amounts: { ...draft.amounts, [key]: event.target.value } })
                  }
                  className={FIELD}
                />
              </label>
            ))}
            <label className="space-y-1 text-sm">
              <span className="block font-medium">Paid by</span>
              <select
                value={draft.payment}
                onChange={(event) => set({ payment: event.target.value as ReceiptPayment })}
                className={FIELD}
              >
                {Object.entries(PAYMENTS).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1 text-sm">
              <span className="block font-medium">Category</span>
              <select
                value={draft.category}
                onChange={(event) => set({ category: event.target.value as ReceiptCategory | "" })}
                className={FIELD}
              >
                <option value="">Pick one</option>
                {Object.entries(CATEGORIES).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">Items</legend>
            {draft.items.map((line, index) => (
              <div key={index} className="flex gap-2">
                <input
                  aria-label={`Item ${index + 1}`}
                  value={line.name}
                  maxLength={80}
                  onChange={(event) =>
                    set({
                      items: draft.items.map((item, at) =>
                        at === index ? { ...item, name: event.target.value } : item,
                      ),
                    })
                  }
                  className={FIELD}
                />
                <input
                  aria-label={`Amount for item ${index + 1}`}
                  inputMode="decimal"
                  value={line.amount}
                  onChange={(event) =>
                    set({
                      items: draft.items.map((item, at) =>
                        at === index ? { ...item, amount: event.target.value } : item,
                      ),
                    })
                  }
                  className={`${FIELD} max-w-28`}
                />
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`Remove item ${index + 1}`}
                  onClick={() => set({ items: draft.items.filter((_, at) => at !== index) })}
                >
                  <Trash2 aria-hidden="true" />
                </Button>
              </div>
            ))}
            {draft.items.length < 40 && (
              <Button
                variant="outline"
                onClick={() => set({ items: [...draft.items, { name: "", amount: "" }] })}
              >
                Add an item
              </Button>
            )}
          </fieldset>
          <label className="block space-y-1 text-sm">
            <span className="block font-medium">Note</span>
            <textarea
              value={draft.note}
              maxLength={500}
              rows={2}
              onChange={(event) => set({ note: event.target.value })}
              className={`${FIELD} py-2`}
            />
          </label>
          {problem && (
            <p role="alert" className="text-sm text-danger-foreground">
              {problem}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button type="submit" disabled={busy}>
              {receipt.status === "confirmed" ? "Save" : "Confirm"}
            </Button>
            {receipt.status !== "confirmed" && (
              <Button variant="outline" disabled={busy} onClick={(event) => save(event, false)}>
                Save for later
              </Button>
            )}
            <Button variant="outline" disabled={busy || waiting} onClick={onReadAgain}>
              <RefreshCw aria-hidden="true" />
              Read again
            </Button>
            {!remote &&
              (sure ? (
                <Button variant="danger" disabled={busy} onClick={onDelete}>
                  Delete for good
                </Button>
              ) : (
                <Button variant="ghost" disabled={busy} onClick={() => setSure(true)}>
                  <Trash2 aria-hidden="true" />
                  Delete
                </Button>
              ))}
          </div>
          {receipt.status === "confirmed" && (
            <p className="text-sm text-muted-foreground">
              It stays confirmed when you save a correction. Reading it again takes it back to
              unchecked.
            </p>
          )}
        </form>
      </div>
    </Card>
  );
}

function ReceiptRow({ item, onOpen }: { item: ReceiptItem; onOpen: () => void }) {
  const status = STATUS[item.status];
  return (
    <li className="py-3">
      <button
        type="button"
        onClick={onOpen}
        className="flex w-full flex-wrap items-start gap-x-3 gap-y-1 text-left"
      >
        <span className="min-w-0 flex-1">
          <span className="block font-medium break-words">
            {item.merchant || (item.status === "waiting" ? "Being read…" : "Unknown shop")}
          </span>
          <span className="block text-sm text-muted-foreground">
            {item.date ?? "No date"} · {item.category ? CATEGORIES[item.category] : "No category"}
            {item.currency !== "CAD" && ` · ${item.currency}`}
            {item.warnings > 0 && ` · ${plural(item.warnings, "thing", "things")} to check`}
          </span>
        </span>
        <span className="font-medium tabular-nums">{cad(item.total)}</span>
        <Badge tone={status.tone}>{status.label}</Badge>
      </button>
    </li>
  );
}

function Receipts({ remote }: { remote: boolean }) {
  const { refresh } = useSession();
  const [list, setList] = useState<ReceiptsList | null>(null);
  const [show, setShow] = useState<ReceiptStatus | "">("");
  const [open, setOpen] = useState<Receipt | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  const fail = useCallback(
    async (caught: unknown) => {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setNotice(describeError(caught, "receipts"));
    },
    [refresh],
  );

  const load = useCallback(() => {
    api.receipts().then(setList).catch(fail);
  }, [fail]);

  const waiting = (list?.counts.waiting ?? 0) > 0;
  // The reading happens on the PC; the page looks again often while receipts are being read.
  useEffect(() => {
    load();
    const timer = window.setInterval(load, waiting ? 10_000 : 60_000);
    return () => window.clearInterval(timer);
  }, [load, waiting]);

  // An open receipt still being read fills in when the PC is done.
  const openId = open?.id;
  const openWaiting = open?.status === "waiting";
  const listed = list?.receipts.find((item) => item.id === openId);
  useEffect(() => {
    if (!openId || !openWaiting || !listed || listed.status === "waiting") return;
    api.receipt(openId).then(setOpen).catch(fail);
  }, [openId, openWaiting, listed, fail]);

  async function act(action: () => Promise<Receipt | void>, done?: string) {
    setBusy(true);
    setNotice(null);
    setInfo(null);
    try {
      const result = await action();
      setOpen(result ?? null);
      if (done) setInfo(done);
      load();
    } catch (caught) {
      await fail(caught);
    } finally {
      setBusy(false);
    }
  }

  async function openReceipt(id: string) {
    setNotice(null);
    setInfo(null);
    try {
      setOpen(await api.receipt(id));
    } catch (caught) {
      await fail(caught);
    }
  }

  if (list === null)
    return notice ? (
      <p role="alert" className="text-sm text-danger-foreground">
        {notice}
      </p>
    ) : (
      <p className="text-sm text-muted-foreground">Loading…</p>
    );

  const shown = show ? list.receipts.filter((item) => item.status === show) : list.receipts;

  return (
    <div className="space-y-4">
      <StatusCard
        list={list}
        remote={remote}
        onAdded={(receipt, duplicates) => {
          setNotice(null);
          setInfo(
            duplicates > 0
              ? `${plural(duplicates, "picture was", "pictures were")} already uploaded, so ${duplicates === 1 ? "it wasn't" : "they weren't"} added again.`
              : null,
          );
          setOpen(receipt);
          load();
        }}
        onError={(caught) => void fail(caught)}
      />
      {notice && (
        <p role="alert" className="text-sm text-danger-foreground">
          {notice}
        </p>
      )}
      {info && (
        <p role="status" className="text-sm">
          {info}
        </p>
      )}
      {open && (
        <Editor
          // A new reading or a save starts the form again from what the PC has.
          key={`${open.id}-${open.updated_at}-${open.status}`}
          receipt={open}
          remote={remote}
          busy={busy}
          onSave={(change) =>
            void act(
              () => api.saveReceipt(open.id, change),
              change.confirm ? "Confirmed." : "Saved. It isn't counted until you confirm it.",
            )
          }
          onReadAgain={() => void act(() => api.readReceiptAgain(open.id))}
          onDelete={() => void act(() => api.deleteReceipt(open.id), "Deleted.")}
          onClose={() => setOpen(null)}
        />
      )}
      <Card className="space-y-3" aria-labelledby="receipts-list-heading">
        <div className="flex flex-wrap items-center gap-3">
          <CardTitle id="receipts-list-heading" className="flex-1">
            Your receipts
          </CardTitle>
          <select
            aria-label="Show"
            value={show}
            onChange={(event) => setShow(event.target.value as ReceiptStatus | "")}
            className="min-h-10 rounded-md border bg-background px-2 text-sm"
          >
            <option value="">All</option>
            {Object.entries(STATUS).map(([value, { label }]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </div>
        {shown.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {list.receipts.length === 0
              ? "No receipts yet. Upload a photo of one and Syrion reads it."
              : "None of these."}
          </p>
        ) : (
          <ul className="divide-y" aria-label="Receipts">
            {shown.map((item) => (
              <ReceiptRow key={item.id} item={item} onOpen={() => void openReceipt(item.id)} />
            ))}
          </ul>
        )}
        {remote && list.receipts.length >= 30 && (
          <p className="text-sm text-muted-foreground">
            The phone shows the newest 30. Every receipt is on the PC&apos;s Receipts page.
          </p>
        )}
      </Card>
    </div>
  );
}

export function ReceiptsPage() {
  const mode = useMode();
  if (mode === null) return null;
  return (
    <RequireSession what="your receipts">
      <Receipts remote={mode === "remote"} />
    </RequireSession>
  );
}
