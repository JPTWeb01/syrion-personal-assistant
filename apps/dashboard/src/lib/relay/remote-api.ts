/**
 * The dashboard's `api` on the relay's origin (ADR-0026). Signing in is the relay's; approvals,
 * the emergency stop, Job Finder's status (ADR-0031), the morning brief (ADR-0036) and voice
 * (ADR-0059) are sealed
 * requests to the PC, answered through the outbox, and so are receipts (ADR-0065), sent in parts, the Expenses report (ADR-0066) and the Calendar
 * agent's suggestions (ADR-0067). Everything else
 * (audit, passkeys, usage, history, pairing) stays on the PC's own dashboard and is refused here
 * with `pc_only`, rather than half-working.
 */
import { ApiError } from "@/lib/errors";
import { relay } from "@/lib/relay/client";
import { currentLink, startLink, stopLink, type RelayLink } from "@/lib/relay/link";
import { loadPhone } from "@/lib/relay/store";
import { PHONE_MAX_BYTES, sendInParts, shrink } from "@/lib/receipts";
import type {
  AddedReceipt,
  CalendarEvent,
  CalendarFields,
  CalendarOverview,
  ExpensePeriod,
  Expenses,
  Approval,
  ApprovalItem,
  ApproveResponse,
  Brief,
  BundleOptions,
  CeremonyResponse,
  EngageResponse,
  JobsStatus,
  Receipt,
  ReceiptChange,
  ReceiptsList,
  ResumeOptions,
  SessionResponse,
  StopStatus,
  VoiceStatus,
} from "@/lib/runtime";

async function paired() {
  const phone = await loadPhone();
  if (!phone) throw new ApiError(428, "not_paired");
  return phone;
}

function link(): RelayLink {
  const live = currentLink();
  if (!live) throw new ApiError(401, "unauthenticated");
  return live;
}

async function signedIn(
  session: Awaited<ReturnType<typeof relay.session>>,
): Promise<SessionResponse> {
  const phone = await paired();
  startLink(phone);
  return {
    passkey_id: session.passkey_id,
    passkey_label: phone.label,
    created_at: session.created_at,
    expires_at: session.expires_at,
    idle_expires_at: session.idle_expires_at,
  };
}

export const remoteApi = {
  session: async (): Promise<SessionResponse> => {
    await paired();
    return signedIn(await relay.session());
  },
  logout: async (): Promise<void> => {
    stopLink();
    await relay.logout();
  },
  loginOptions: async (): Promise<CeremonyResponse> => {
    await paired();
    return (await relay.loginOptions()) as CeremonyResponse;
  },
  loginVerify: async (challenge_id: string, credential: unknown): Promise<SessionResponse> =>
    signedIn(await relay.loginVerify(challenge_id, credential)),

  approvals: async (): Promise<Approval[]> =>
    (await link().request<{ approvals: Approval[] }>("approvals.list")).approvals,
  approvalOptions: (items: ApprovalItem[]): Promise<BundleOptions> =>
    link().request<BundleOptions>("approvals.options", { items }),
  approve: (items: ApprovalItem[], credential: unknown): Promise<ApproveResponse> =>
    link().request<ApproveResponse>("approvals.approve", { items, credential }),
  deny: async (item: ApprovalItem, reason: string): Promise<void> => {
    await link().request("approvals.deny", {
      approval_id: item.approval_id,
      operation_hash: item.operation_hash,
      reason,
    });
  },

  /** From the PC's last sealed snapshot. Who stopped it isn't in the snapshot. */
  stopStatus: async (): Promise<StopStatus> => {
    const { status } = await link().refreshStatus();
    if (!status) throw new ApiError(503, "pc_offline");
    return {
      stopped: status.stopped,
      stop_id: status.stop?.stop_id ?? null,
      reason: status.stop?.reason ?? null,
      engaged_at: status.stop?.engaged_at ?? null,
      source: null,
      in_flight: [],
    };
  },
  engageStop: async (reason?: string): Promise<EngageResponse> => {
    const result = await link().request<Omit<EngageResponse, "in_flight">>(
      "stop.engage",
      reason ? { reason } : {},
    );
    return { ...result, in_flight: [] };
  },
  /** Job Finder's clone and switch on the PC; the Jobs page's reads go through `openJobsSocket`. */
  jobsStatus: (): Promise<JobsStatus> => link().request<JobsStatus>("jobs.status"),
  /** Today's brief, only while its "Also on my phone" switch is on at the PC. */
  brief: async (): Promise<Brief> => (await link().request<{ brief: Brief }>("brief.get")).brief,
  refreshBrief: async (): Promise<Brief> =>
    (await link().request<{ brief: Brief }>("brief.get", { refresh: true })).brief,

  /** The PC's speech models, for this phone's microphone and speaker (ADR-0059). */
  voiceStatus: async (): Promise<VoiceStatus> => await link().request<VoiceStatus>("voice.status"),

  /** The PC's Receipts agent (ADR-0065): no picture view and no delete on the phone. */
  receipts: (): Promise<ReceiptsList> => link().request<ReceiptsList>("receipts.list"),
  receipt: (id: string): Promise<Receipt> => link().request<Receipt>("receipts.get", { id }),
  addReceipt: async (picture: Blob): Promise<AddedReceipt> =>
    sendInParts<AddedReceipt>(await shrink(picture, PHONE_MAX_BYTES)),
  saveReceipt: (id: string, change: ReceiptChange): Promise<Receipt> =>
    link().request<Receipt>("receipts.save", { id, ...change }),
  readReceiptAgain: (id: string): Promise<Receipt> =>
    link().request<Receipt>("receipts.read", { id }),

  /** What was spent in a period (ADR-0066); the settings change on the PC only. */
  expenses: (period?: ExpensePeriod, offset = 0): Promise<Expenses> =>
    link().request<Expenses>("expenses.report", { ...(period ? { period } : {}), offset }),

  /** The Calendar agent (ADR-0067); which calendars are checked for clashes changes on the PC. */
  calendar: (): Promise<CalendarOverview> => link().request<CalendarOverview>("calendar.list"),
  suggestEvent: async (text: string, source: "pc" | "chat" = "pc"): Promise<CalendarEvent> =>
    (
      await link().request<{ event: CalendarEvent }>("calendar.suggest", {
        text,
        chat: source === "chat",
      })
    ).event,
  createEvent: async (fields: CalendarFields): Promise<CalendarEvent> =>
    (await link().request<{ event: CalendarEvent }>("calendar.create", fields)).event,
  saveEvent: async (id: string, fields: CalendarFields): Promise<CalendarEvent> =>
    (await link().request<{ event: CalendarEvent }>("calendar.save", { id, ...fields })).event,
  proposeEvent: async (id: string): Promise<CalendarEvent> =>
    (await link().request<{ event: CalendarEvent }>("calendar.propose", { id })).event,
  removeEvent: async (id: string): Promise<CalendarEvent> =>
    (await link().request<{ event: CalendarEvent }>("calendar.remove", { id })).event,
  withdrawEvent: async (id: string): Promise<CalendarEvent> =>
    (await link().request<{ event: CalendarEvent }>("calendar.withdraw", { id })).event,
  discardEvent: async (id: string): Promise<void> => {
    await link().request("calendar.discard", { id });
  },

  resumeOptions: (): Promise<ResumeOptions> => link().request<ResumeOptions>("stop.resume.options"),
  resume: async (stop_id: string, credential: unknown): Promise<void> => {
    await link().request("stop.resume", { stop_id, credential });
  },
};

export type RemoteApi = typeof remoteApi;
