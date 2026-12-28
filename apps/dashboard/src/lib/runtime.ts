import type { components } from "@syrion/contracts/runtime";

import { ApiError } from "@/lib/errors";
import { currentMode } from "@/lib/mode";
import { RelayChatSocket, currentLink } from "@/lib/relay/link";
import { RelayJobsSocket } from "@/lib/relay/jobs-socket";
import { remoteApi } from "@/lib/relay/remote-api";
import { PC_MAX_BYTES, shrink } from "@/lib/receipts";

type Schemas = components["schemas"];
export type HealthResponse = Schemas["HealthResponse"];
export type SessionResponse = Schemas["SessionResponse"];
export type PasskeyResponse = Schemas["PasskeyResponse"];
export type CeremonyResponse = Schemas["CeremonyResponse"];
export type AuditEvent = Schemas["AuditEventResponse"];
export type AuditPage = Schemas["AuditPageResponse"];
export type AuditVerify = Schemas["AuditVerifyResponse"];
export type RevokeResponse = Schemas["RevokeResponse"];
export type Approval = Schemas["ApprovalResponse"];
export type ApprovalItem = Schemas["ApprovalItemModel"];
export type BundleOptions = Schemas["BundleOptionsResponse"];
export type ApproveResponse = Schemas["ApproveResponse"];
export type StopStatus = Schemas["StopStatusResponse"];
export type EngageResponse = Schemas["EngageResponse"];
export type ResumeOptions = Schemas["ResumeOptionsResponse"];
export type SystemStatus = Schemas["SystemStatusResponse"];
export type CloudUsage = Schemas["CloudUsageResponse"];
export type ModelUsage = Schemas["ModelUsageResponse"];
export type UsageTotals = Schemas["UsageTotals"];
export type Conversation = Schemas["ConversationResponse"];
export type ConversationDetail = Schemas["ConversationDetailResponse"];
export type ChatMessage = Schemas["MessageResponse"];
export type DeleteResponse = Schemas["DeleteResponse"];
export type Pairing = Schemas["PairingResponse"];
export type PairedDevice = Schemas["PairedResponse"];
export type RelayDevice = Schemas["DeviceResponse"];
export type RelaySite = Schemas["SiteResponse"];
export type NotesStatus = Schemas["NotesStatusResponse"];
export type JobsStatus = Schemas["JobsStatusResponse"];
export type Source = Schemas["SourceResponse"];
export type SourceEnableOptions = Schemas["EnableOptionsResponse"];
export type SearchStatus = Schemas["SearchStatusResponse"];
export type SearchSwitch = Schemas["SwitchResponse"];
export type Citation = Schemas["CitationResponse"];
/** The relay adds `trimmed` when the brief was cut down to fit one sealed message. */
export type Brief = Schemas["BriefResponse"] & { trimmed?: boolean };
export type BriefSwitch = Schemas["BriefSwitchResponse"];
export type Agent = Schemas["AgentResponse"];
export type AgentTask = Schemas["TaskResponse"];
export type Website = Schemas["WebsiteResponse"];
export type WebsiteCheck = Schemas["WebsiteCheckResponse"];
export type WebsiteEvery = Website["every"];
export type MailStatus = Schemas["MailStatusResponse"];
export type MailCheck = Schemas["MailCheckResponse"];
export type MailItem = Schemas["MailItemResponse"];
export type MailMessage = Schemas["MailMessageResponse"];
export type MailVerdict = MailItem["verdict"];
export type MailCategory = NonNullable<MailItem["category"]>;
export type ReceiptsList = Schemas["ReceiptsResponse"];
export type ReceiptItem = Schemas["ReceiptItemResponse"];
export type Receipt = Schemas["ReceiptResponse"];
export type AddedReceipt = Schemas["AddedReceiptResponse"];
export type ReceiptChange = Schemas["ReceiptChange"];
export type ReceiptStatus = Receipt["status"];
export type ReceiptCategory = NonNullable<Receipt["category"]>;
export type ReceiptPayment = Receipt["payment"];
export type Expenses = Schemas["ExpensesResponse"];
export type ExpenseSettings = Schemas["ExpenseSettings"];
export type ExpensePeriod = Expenses["period"];
export type CalendarOverview = Schemas["CalendarResponse"];
export type CalendarEvent = Schemas["CalendarEventResponse"];
export type CalendarFields = Schemas["EventFields"];
export type AppsStatus = Schemas["AppsResponse"];
export type ListedApp = Schemas["AppResponse"];
export type AppKind = ListedApp["kind"];
export type AppBrowser = AppsStatus["browser"];
export type AppShortcut = Schemas["ShortcutResponse"];
export type CareerStatus = Schemas["CareerStatusResponse"];
export type Application = Schemas["ApplicationResponse"];
export type ApplicationStatus = CareerStatus["statuses"][number];
export type DeveloperStatus = Schemas["DeveloperStatusResponse"];
export type RepoCheck = Schemas["RepoCheckResponse"];
export type RepoStatus = Schemas["RepoStatusItem"];
export type TasksStatus = Schemas["TasksStatusResponse"];
export type TasksList = Schemas["TasksList"];
export type TaskNote = Schemas["TaskNote"];
export type TaskItem = Schemas["TaskItem"];
export type ResearchStatus = Schemas["ResearchStatusResponse"];
export type ResearchAnswer = Schemas["ResearchAnswer"];
export type ResearchSource = Schemas["ResearchSource"];
export type InsightsStatus = Schemas["InsightsStatusResponse"];
export type BackupStatus = Schemas["BackupStatusResponse"];
export type InsightsReport = Schemas["InsightsReport"];
export type LearningStatus = Schemas["LearningStatusResponse"];
export type StudyList = Schemas["StudyList"];
export type StudyNoteProgress = Schemas["StudyNoteProgress"];
export type StudyStep = Schemas["StudyStep"];
export type Quiz = Schemas["QuizOut"];
export type VoiceStatus = Schemas["VoiceStatusResponse"];
export type WakeStatus = Schemas["WakeStatusResponse"];

/**
 * Base URL of the local runtime. Empty means same origin: the runtime serves the built dashboard at
 * http://localhost:8765. Passkeys are bound to `localhost`, so during `next dev` open
 * http://localhost:3000, set NEXT_PUBLIC_RUNTIME_URL=http://localhost:8765 and start the runtime
 * with SYRION_ALLOWED_ORIGINS='["http://localhost:3000"]'.
 */
export const RUNTIME_URL = process.env.NEXT_PUBLIC_RUNTIME_URL ?? "";

export { ApiError };

async function request<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
  const init: RequestInit = {
    method,
    cache: "no-store",
    // The session cookie is HttpOnly: the browser sends it, scripts never see it.
    credentials: "include",
  };
  if (method === "POST") {
    init.headers = { "content-type": "application/json" };
    init.body = JSON.stringify(body ?? {});
  }
  const response = await fetch(`${RUNTIME_URL}${path}`, init);
  if (response.status === 204) return undefined as T;
  const payload: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const code =
      payload && typeof payload === "object" && "error" in payload
        ? String((payload as { error: unknown }).error)
        : `http_${response.status}`;
    throw new ApiError(response.status, code);
  }
  return payload as T;
}

export async function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  const response = await fetch(`${RUNTIME_URL}/api/health`, {
    signal: signal ?? null,
    cache: "no-store",
    credentials: "omit",
  });
  if (!response.ok) throw new Error(`Runtime returned ${response.status}`);
  return (await response.json()) as HealthResponse;
}

const localApi = {
  session: () => request<SessionResponse>("GET", "/api/auth/session"),
  logout: () => request<void>("POST", "/api/auth/logout"),
  loginOptions: () => request<CeremonyResponse>("POST", "/api/auth/login/options"),
  loginVerify: (challenge_id: string, credential: unknown) =>
    request<SessionResponse>("POST", "/api/auth/login/verify", { challenge_id, credential }),
  enrollOptions: (code: string) =>
    request<CeremonyResponse>("POST", "/api/auth/enroll/options", { code }),
  enrollVerify: (challenge_id: string, credential: unknown, label: string) =>
    request<PasskeyResponse>("POST", "/api/auth/enroll/verify", {
      challenge_id,
      credential,
      label,
    }),
  passkeys: () => request<PasskeyResponse[]>("GET", "/api/passkeys"),
  revokePasskey: (id: string) =>
    request<RevokeResponse>("POST", `/api/passkeys/${encodeURIComponent(id)}/revoke`),
  audit: (before?: number) =>
    request<AuditPage>("GET", `/api/audit?limit=50${before ? `&before=${before}` : ""}`),
  verifyAudit: () => request<AuditVerify>("GET", "/api/audit/verify"),
  approvals: () => request<Approval[]>("GET", "/api/approvals"),
  approvalOptions: (items: ApprovalItem[]) =>
    request<BundleOptions>("POST", "/api/approvals/options", { items }),
  approve: (items: ApprovalItem[], credential: unknown) =>
    request<ApproveResponse>("POST", "/api/approvals/approve", { items, credential }),
  deny: (item: ApprovalItem, reason: string) =>
    request<void>("POST", `/api/approvals/${encodeURIComponent(item.approval_id)}/deny`, {
      operation_hash: item.operation_hash,
      reason,
    }),
  stopStatus: () => request<StopStatus>("GET", "/api/stop"),
  engageStop: (reason?: string) =>
    request<EngageResponse>("POST", "/api/stop", reason ? { reason } : {}),
  resumeOptions: () => request<ResumeOptions>("POST", "/api/stop/resume/options"),
  resume: (stop_id: string, credential: unknown) =>
    request<void>("POST", "/api/stop/resume", { stop_id, credential }),
  systemStatus: () => request<SystemStatus>("GET", "/api/system/status"),
  cloudUsage: () => request<CloudUsage>("GET", "/api/usage/cloud"),
  conversations: () => request<{ conversations: Conversation[] }>("GET", "/api/chat/conversations"),
  conversation: (id: string) =>
    request<ConversationDetail>("GET", `/api/chat/conversations/${encodeURIComponent(id)}`),
  deleteConversation: (id: string) =>
    request<DeleteResponse>("POST", `/api/chat/conversations/${encodeURIComponent(id)}/delete`),
  deleteAllConversations: () =>
    request<DeleteResponse>("POST", "/api/chat/conversations/delete-all", { confirm: true }),
  pairing: () => request<Pairing>("GET", "/api/relay/pairing"),
  startPairing: () => request<Pairing>("POST", "/api/relay/pairing"),
  pairingOptions: () => request<{ options: unknown }>("POST", "/api/relay/pairing/options"),
  confirmPairing: (code: string, credential: unknown) =>
    request<PairedDevice>("POST", "/api/relay/pairing/confirm", { code, credential }),
  cancelPairing: () => request<void>("POST", "/api/relay/pairing/cancel"),
  relayDevices: () => request<RelayDevice[]>("GET", "/api/relay/devices"),
  relaySite: () => request<RelaySite>("GET", "/api/relay/site"),
  revokeRelayDevice: (id: string) =>
    request<void>("POST", `/api/relay/devices/${encodeURIComponent(id)}/revoke`),
  notesStatus: () => request<NotesStatus>("GET", "/api/notes"),
  jobsStatus: () => request<JobsStatus>("GET", "/api/jobs"),
  careerStatus: () => request<CareerStatus>("GET", "/api/career"),
  developerStatus: () => request<DeveloperStatus>("GET", "/api/developer"),
  tasksStatus: () => request<TasksStatus>("GET", "/api/tasks"),
  researchStatus: () => request<ResearchStatus>("GET", "/api/research"),
  insights: () => request<InsightsStatus>("GET", "/api/insights"),
  learning: () => request<LearningStatus>("GET", "/api/learning"),
  voiceStatus: () => request<VoiceStatus>("GET", "/api/voice"),
  wakeStatus: () => request<WakeStatus>("GET", "/api/voice/wake"),
  wakeOnOptions: () =>
    request<Schemas["WakeOptionsResponse"]>("POST", "/api/voice/wake/on/options", {}),
  wakeOn: (credential: unknown) =>
    request<WakeStatus>("POST", "/api/voice/wake/on", { credential }),
  wakeOff: () => request<void>("POST", "/api/voice/wake/off", {}),
  pollWake: (handsFree: boolean) =>
    request<Schemas["WakePollResponse"]>(
      "GET",
      `/api/voice/wake/poll?hands_free=${handsFree ? "true" : "false"}`,
    ),
  backupStatus: () => request<BackupStatus>("GET", "/api/backup"),
  sources: () => request<Source[]>("GET", "/api/sources"),
  disableSource: (name: string) =>
    request<void>("POST", `/api/sources/${encodeURIComponent(name)}/disable`),
  sourceEnableOptions: (name: string) =>
    request<SourceEnableOptions>("POST", `/api/sources/${encodeURIComponent(name)}/enable/options`),
  enableSource: (name: string, credential: unknown) =>
    request<void>("POST", `/api/sources/${encodeURIComponent(name)}/enable`, { credential }),
  searchStatus: () => request<SearchStatus>("GET", "/api/search"),
  disableSearch: (name: string) =>
    request<void>("POST", `/api/search/${encodeURIComponent(name)}/disable`),
  searchEnableOptions: (name: string) =>
    request<SourceEnableOptions>("POST", `/api/search/${encodeURIComponent(name)}/enable/options`),
  enableSearch: (name: string, credential: unknown) =>
    request<void>("POST", `/api/search/${encodeURIComponent(name)}/enable`, { credential }),
  rebuildSearch: () => request<void>("POST", "/api/search/rebuild"),
  brief: () => request<Brief>("GET", "/api/brief"),
  refreshBrief: () => request<Brief>("POST", "/api/brief/refresh"),
  briefSwitches: () => request<{ switches: BriefSwitch[] }>("GET", "/api/brief/switches"),
  disableBriefSwitch: (name: string) =>
    request<void>("POST", `/api/brief/switches/${encodeURIComponent(name)}/disable`),
  briefSwitchEnableOptions: (name: string) =>
    request<SourceEnableOptions>(
      "POST",
      `/api/brief/switches/${encodeURIComponent(name)}/enable/options`,
    ),
  enableBriefSwitch: (name: string, credential: unknown) =>
    request<void>("POST", `/api/brief/switches/${encodeURIComponent(name)}/enable`, {
      credential,
    }),
  agents: () => request<{ agents: Agent[] }>("GET", "/api/agents"),
  websites: () => request<{ sites: Website[] }>("GET", "/api/websites"),
  addWebsiteOptions: (url: string) =>
    request<Schemas["AddWebsiteOptionsResponse"]>("POST", "/api/websites/add/options", { url }),
  addWebsite: (url: string, credential: unknown) =>
    request<Website>("POST", "/api/websites/add", { url, credential }),
  changeWebsite: (id: string, change: { enabled?: boolean; every?: WebsiteEvery }) =>
    request<Website>("POST", `/api/websites/${encodeURIComponent(id)}`, change),
  checkWebsite: (id: string) =>
    request<Website>("POST", `/api/websites/${encodeURIComponent(id)}/check`),
  removeWebsite: (id: string) =>
    request<void>("POST", `/api/websites/${encodeURIComponent(id)}/remove`),
  mail: () => request<MailStatus>("GET", "/api/mail"),
  mailMessages: (filter: {
    verdict?: MailVerdict | undefined;
    category?: MailCategory | "unsorted" | undefined;
    q?: string | undefined;
  }) => {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(filter)) if (value) query.set(key, value);
    const tail = query.toString() ? `?${query.toString()}` : "";
    return request<Schemas["MailListResponse"]>("GET", `/api/mail/messages${tail}`);
  },
  mailMessage: (id: string) =>
    request<MailMessage>("GET", `/api/mail/messages/${encodeURIComponent(id)}`),
  checkMail: () => request<MailCheck>("POST", "/api/mail/check"),
  receipts: (status?: ReceiptStatus) =>
    request<ReceiptsList>("GET", `/api/receipts${status ? `?status=${status}` : ""}`),
  receipt: (id: string) => request<Receipt>("GET", `/api/receipts/${encodeURIComponent(id)}`),
  /** A picture made smaller first (lib/receipts.ts), sent as it is rather than as JSON. */
  addReceipt: async (picture: Blob): Promise<AddedReceipt> => {
    const small = await shrink(picture, PC_MAX_BYTES);
    const response = await fetch(`${RUNTIME_URL}/api/receipts`, {
      method: "POST",
      cache: "no-store",
      credentials: "include",
      headers: { "content-type": small.type || "image/jpeg" },
      body: small,
    });
    const payload: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      const code =
        payload && typeof payload === "object" && "error" in payload
          ? String((payload as { error: unknown }).error)
          : `http_${response.status}`;
      throw new ApiError(response.status, code);
    }
    return payload as AddedReceipt;
  },
  saveReceipt: (id: string, change: ReceiptChange) =>
    request<Receipt>("POST", `/api/receipts/${encodeURIComponent(id)}`, change),
  readReceiptAgain: (id: string) =>
    request<Receipt>("POST", `/api/receipts/${encodeURIComponent(id)}/read`),
  deleteReceipt: (id: string) =>
    request<void>("POST", `/api/receipts/${encodeURIComponent(id)}/delete`),
  expenses: (period?: ExpensePeriod, offset = 0) =>
    request<Expenses>("GET", `/api/expenses?${expensesQuery(period, offset)}`),
  saveExpenseSettings: (settings: ExpenseSettings) =>
    request<ExpenseSettings>("POST", "/api/expenses/settings", settings),
  calendar: () => request<CalendarOverview>("GET", "/api/calendar"),
  suggestEvent: (text: string, source: "pc" | "chat" = "pc") =>
    request<CalendarEvent>("POST", "/api/calendar/suggest", { text, source }),
  createEvent: (fields: CalendarFields) =>
    request<CalendarEvent>("POST", "/api/calendar/events", fields),
  saveEvent: (id: string, fields: CalendarFields) =>
    request<CalendarEvent>("POST", `/api/calendar/${encodeURIComponent(id)}`, fields),
  proposeEvent: (id: string) =>
    request<CalendarEvent>("POST", `/api/calendar/${encodeURIComponent(id)}/propose`),
  removeEvent: (id: string) =>
    request<CalendarEvent>("POST", `/api/calendar/${encodeURIComponent(id)}/remove`),
  withdrawEvent: (id: string) =>
    request<CalendarEvent>("POST", `/api/calendar/${encodeURIComponent(id)}/withdraw`),
  discardEvent: (id: string) =>
    request<void>("POST", `/api/calendar/${encodeURIComponent(id)}/discard`),
  saveBusyCalendars: (calendars: string[]) =>
    request<{ busy: string[] }>("POST", "/api/calendar/busy", { calendars }),
  apps: () => request<AppsStatus>("GET", "/api/apps"),
  appShortcuts: () => request<Schemas["ShortcutsResponse"]>("GET", "/api/apps/shortcuts"),
  addAppOptions: (name: string, kind: AppKind, target: string) =>
    request<Schemas["AddAppOptionsResponse"]>("POST", "/api/apps/add/options", {
      name,
      kind,
      target,
    }),
  addApp: (name: string, kind: AppKind, target: string, credential: unknown) =>
    request<ListedApp>("POST", "/api/apps/add", { name, kind, target, credential }),
  removeApp: (name: string) => request<void>("POST", "/api/apps/remove", { name }),
  setAppBrowser: (browser: AppBrowser) => request<void>("POST", "/api/apps/browser", { browser }),
};

type Api = typeof localApi;

/** Only on the PC's own dashboard: refused on the relay's origin rather than half-working. */
const pcOnly = () => Promise.reject(new ApiError(501, "pc_only"));

/**
 * The dashboard's calls. On this PC they go to the local runtime; on the relay's origin (ADR-0026)
 * sign-in goes to the relay, approvals and the stop go to the PC as sealed requests, and the rest
 * is refused with `pc_only`.
 */
export const api: Api = Object.fromEntries(
  Object.entries(localApi).map(([name, local]) => [
    name,
    (...args: unknown[]) => {
      if (currentMode() === "local") return (local as (...a: unknown[]) => unknown)(...args);
      const remote = (remoteApi as Record<string, (...a: unknown[]) => unknown>)[name];
      return remote ? remote(...args) : pcOnly();
    },
  ]),
) as Api;

/** The chat WebSocket (ADR-0020). The browser sends the session cookie and its Origin. */
export function chatSocketUrl(): string {
  const base = RUNTIME_URL || window.location.origin;
  return `${base.replace(/^http/, "ws")}/api/chat/ws`;
}

/** The Notes page's WebSocket (ADR-0029): on this PC only, never through the relay. */
export function notesSocketUrl(): string {
  const base = RUNTIME_URL || window.location.origin;
  return `${base.replace(/^http/, "ws")}/api/notes/ws`;
}

/** The Jobs page's WebSocket on this PC (ADR-0031); the phone uses `openJobsSocket`. */
export function jobsSocketUrl(): string {
  const base = RUNTIME_URL || window.location.origin;
  return `${base.replace(/^http/, "ws")}/api/jobs/ws`;
}

/** The Applications page's WebSocket (ADR-0041): on this PC only, never through the relay. */
export function careerSocketUrl(): string {
  const base = RUNTIME_URL || window.location.origin;
  return `${base.replace(/^http/, "ws")}/api/career/ws`;
}

/** The Developer page's WebSocket (ADR-0046): on this PC only, never through the relay. */
export function developerSocketUrl(): string {
  const base = RUNTIME_URL || window.location.origin;
  return `${base.replace(/^http/, "ws")}/api/developer/ws`;
}

/** The Tasks page's WebSocket (ADR-0047): on this PC only, never through the relay. */
export function tasksSocketUrl(): string {
  const base = RUNTIME_URL || window.location.origin;
  return `${base.replace(/^http/, "ws")}/api/tasks/ws`;
}

/** The Research page's WebSocket (ADR-0048): on this PC only, never through the relay. */
export function researchSocketUrl(): string {
  const base = RUNTIME_URL || window.location.origin;
  return `${base.replace(/^http/, "ws")}/api/research/ws`;
}

/** The Insights page's WebSocket (ADR-0049): on this PC only, never through the relay. */
export function insightsSocketUrl(): string {
  const base = RUNTIME_URL || window.location.origin;
  return `${base.replace(/^http/, "ws")}/api/insights/ws`;
}

export function learningSocketUrl(): string {
  const base = RUNTIME_URL || window.location.origin;
  return `${base.replace(/^http/, "ws")}/api/learning/ws`;
}

export type ChatSocket = { readonly readyState: number; send(text: string): void; close(): void };
export const SOCKET_OPEN = 1;

/**
 * The Jobs page's transport: the runtime's WebSocket on this PC, or sealed requests through the
 * relay on the phone (ADR-0031, part 8a-1b). Both carry the same frames.
 */
export function openJobsSocket(on: {
  open: () => void;
  message: (data: string) => void;
  close: () => void;
}): ChatSocket {
  if (currentMode() === "remote") {
    const link = currentLink();
    if (!link) throw new ApiError(401, "unauthenticated");
    const socket = new RelayJobsSocket(link);
    socket.onopen = on.open;
    socket.onmessage = (event) => on.message(event.data);
    socket.onclose = on.close;
    return socket;
  }
  const socket = new WebSocket(jobsSocketUrl());
  socket.onopen = () => on.open();
  socket.onmessage = (event) => on.message(String(event.data));
  socket.onclose = () => on.close();
  return socket;
}

/**
 * The chat's transport: the runtime's WebSocket on this PC, or sealed envelopes through the relay
 * (ADR-0026). Both carry the same frames.
 */
export function openChatSocket(on: {
  open: () => void;
  message: (data: string) => void;
  close: () => void;
}): ChatSocket {
  if (currentMode() === "remote") {
    const link = currentLink();
    if (!link) throw new ApiError(401, "unauthenticated");
    const socket = new RelayChatSocket(link);
    socket.onopen = on.open;
    socket.onmessage = (event) => on.message(event.data);
    socket.onclose = on.close;
    return socket;
  }
  const socket = new WebSocket(chatSocketUrl());
  socket.onopen = () => on.open();
  socket.onmessage = (event) => on.message(String(event.data));
  socket.onclose = () => on.close();
  return socket;
}

const MESSAGES: Record<string, string> = {
  invalid_code: "That code is wrong, used or expired. Run `syrion passkey enroll` for a new one.",
  invalid_challenge: "That attempt expired. Try again.",
  verification_failed: "The passkey could not be verified. Try again.",
  unknown_passkey: "This passkey isn't registered here, or it was revoked.",
  already_registered: "This passkey is already registered.",
  invalid_label: "Give the passkey a name of 1 to 64 characters.",
  rate_limited: "Too many failed attempts. Wait five minutes and try again.",
  last_passkey: "You can't revoke your only passkey here. Add another one first.",
  unauthenticated: "Your session ended. Sign in again.",
  pc_only: "That's only on your PC's dashboard.",
  pc_offline:
    "Your PC didn't answer in time. If it comes back within 5 minutes it will still act on this.",
  site_unverified:
    "Your PC hasn't confirmed this site is the version you deployed, so it won't take approvals or resume from a phone. Deny and stop still work.",
  local_only:
    "This is approved only on your PC: note changes always, and high-risk requests unless you allowed them from the phone. Open the dashboard there.",
  not_paired: "This phone isn't paired. Pair it from your PC's dashboard first.",
  unknown_device: "The relay doesn't know this phone any more. Pair it again from your PC.",
  not_found: "That passkey no longer exists or is already revoked.",
};

/** Refusals from the pairing endpoints. */
const PAIRING_MESSAGES: Record<string, string> = {
  relay_not_configured:
    "The relay isn't set up. Run `syrion relay setup` and `syrion relay enable`, then restart.",
  no_pairing: "No pairing is in progress. Start again.",
  wrong_state: "The pairing moved on or expired. Start again.",
  code_mismatch: "That code doesn't match the phone's. The pairing was cancelled for safety.",
  verification_failed: "Your passkey couldn't be verified. Try confirming again.",
  already_registered: "The phone's passkey is already registered.",
  not_found: "That device is no longer paired.",
};

/** Refusals from the approval endpoints, which reuse some codes with another meaning. */
const APPROVAL_MESSAGES: Record<string, string> = {
  verification_failed: "The passkey signature didn't match these requests. Nothing was approved.",
  not_found: "A request on this card no longer exists. Reload the list.",
  hash_mismatch: "A request changed since it was shown. Reload the list and check it again.",
  expired: "A request on this card expired. Nothing was approved.",
  invalid_state: "A request on this card was already decided. Reload the list.",
  mixed_agents: "One card can only hold requests from one agent.",
  high_risk_bundled: "High-risk requests must be approved one at a time.",
  invalid_bundle: "Select between 1 and 10 requests.",
  stopped: "The emergency stop is on. Nothing can be approved until you resume.",
};

/** Refusals from the source switches. */
const SOURCE_MESSAGES: Record<string, string> = {
  verification_failed: "The passkey signature didn't match. The source is still off.",
  already_on: "That source is already on.",
  unknown_source: "Syrion doesn't know that source.",
  stopped: "The emergency stop is on. Resume first, then switch the source on.",
};

/** Refusals from Settings -> Chat search (ADR-0033). */
const SEARCH_MESSAGES: Record<string, string> = {
  verification_failed: "The passkey signature didn't match. Chat search is still off.",
  already_on: "That switch is already on.",
  unknown_switch: "Syrion doesn't know that switch.",
  source_off: "Switch the vault source on first, then Chat search for it.",
  stopped: "The emergency stop is on. Resume first.",
};

/** Refusals from the morning brief and its switches (ADR-0036). */
const BRIEF_MESSAGES: Record<string, string> = {
  verification_failed: "The passkey signature didn't match. That switch is still off.",
  already_on: "That switch is already on.",
  source_off: "Switch its source on first (Settings, Sources), then the brief switch.",
  stopped: "The emergency stop is on, so no new brief is built. Resume first.",
  phone_off:
    'The brief isn\'t shown on your phone. Turn on "Also on my phone" in Settings on the PC.',
  unavailable: "This PC's Syrion doesn't have the morning brief yet. Update it on the PC.",
  unknown_type: "This PC's Syrion doesn't have the morning brief yet. Update it on the PC.",
};

/** Refusals from the Websites page (ADR-0039). */
const MAIL_MESSAGES: Record<string, string> = {
  too_soon: "Mail was checked less than a minute ago. Try again shortly.",
  busy: "Mail is being checked right now.",
  not_found: "That message is gone: it was deleted after its keep days, or mail was disconnected.",
};

/** The query for one period of Expenses (ADR-0066), also used by the CSV download's link. */
export function expensesQuery(period: ExpensePeriod | undefined, offset: number): string {
  const query = new URLSearchParams({ offset: String(offset) });
  if (period) query.set("period", period);
  return query.toString();
}

/** Refusals from the Expenses page (ADR-0066). */
const EXPENSE_MESSAGES: Record<string, string> = {
  payday_needed: "Set your payday in Expenses settings to see pay periods.",
  bad_payday: "That payday doesn't exist. Pick a date from the calendar.",
  bad_pay_days: "Pick two different paydays, the first one before the 28th.",
  bad_budget: "A budget is an amount above zero.",
  bad_offset: "That period is too far back or ahead.",
  pc_only: "Expenses settings change on the PC only.",
  unavailable: "This PC's Syrion doesn't have Expenses yet. Update it on the PC.",
  unknown_type: "This PC's Syrion doesn't have Expenses yet. Update it on the PC.",
};

/** Refusals from the Calendar page (ADR-0067). */
const CALENDAR_MESSAGES: Record<string, string> = {
  not_connected: "Google Calendar isn't connected. On the PC, run: syrion calendar connect",
  no_title: "Give the event a title.",
  too_long: "That is too long. Shorten the title, place or notes.",
  bad_date: "That date doesn't exist, or the event ends before it starts.",
  bad_time: "Give both times, with the end after the start.",
  bad_reminder: "Pick one of the reminder choices.",
  bad_calendar: "Type each calendar as an email address, like me@gmail.com.",
  no_text: "Type what to put on the calendar.",
  not_found: "That event is gone. Reload the page.",
  not_suggested: "That event is no longer a suggestion. Reload the page.",
  not_editable: "Only a suggestion can be changed.",
  not_discardable: "Only a suggestion can be thrown away.",
  not_added: "That event isn't on Google Calendar.",
  not_waiting: "That event isn't waiting for approval any more.",
  stopped: "The emergency stop is on. Resume first.",
  pc_only: "The calendars checked for clashes change on the PC only.",
  unavailable: "This PC's Syrion doesn't have Calendar yet. Update it on the PC.",
  unknown_type: "This PC's Syrion doesn't have Calendar yet. Update it on the PC.",
};

/** Refusals from the Receipts page (ADR-0065). */
const RECEIPT_MESSAGES: Record<string, string> = {
  not_a_picture: "That isn't a photo Syrion can read. Use a JPEG, PNG or WebP picture.",
  bad_type: "That isn't a photo Syrion can read. Use a JPEG, PNG or WebP picture.",
  too_small: "That picture is too small to read. Take the photo closer to the receipt.",
  too_large: "That picture is too large. Take a smaller photo, or crop it to the receipt.",
  empty: "That file is empty.",
  not_found: "That receipt is gone: it was deleted. Reload the list.",
  bad_date: "That date doesn't exist. Type it as YYYY-MM-DD, like 2026-12-20.",
  not_received: "The PC didn't get the whole picture. Try again.",
  pc_only: "Deleting a receipt works on the PC only.",
  unavailable: "This PC's Syrion doesn't have Receipts yet. Update it on the PC.",
  unknown_type: "This PC's Syrion doesn't have Receipts yet. Update it on the PC.",
};

const WEBSITE_MESSAGES: Record<string, string> = {
  bad_url: "That isn't a web address. Type something like example.com.",
  not_https: "Only https:// addresses are checked.",
  home_only: "Type just the address, like example.com. Only the home page is checked.",
  bad_port: "Only the normal https port is checked.",
  no_ip_address: "Type the site's name, not an IP address.",
  already_added: "That site is already on the list.",
  too_many: "The list is full (20 sites). Remove one first.",
  no_challenge: "The passkey prompt expired. Press Add again.",
  verification_failed: "The passkey signature didn't match. The site wasn't added.",
  too_soon: "That site was checked less than a minute ago. Wait a moment.",
  unknown_site: "That site is no longer on the list. Reload the page.",
  stopped: "The emergency stop is on. Resume first.",
};

/** Refusals from Macro settings (ADR-0057). */
const APPS_MESSAGES: Record<string, string> = {
  bad_name: "Give it a short name of letters, numbers and spaces, like VS Code.",
  not_absolute: "Paste the program's full path, starting with a drive like C:\\.",
  not_a_program: "Only .exe programs and .lnk shortcuts can be added.",
  not_found: "Nothing is at that path on this PC.",
  not_a_document:
    "Only documents, pictures, music and videos can be added, never a file that can run code.",
  network_path: "Only files and folders on this PC can be added, not on a network share.",
  bad_url: "That isn't a web address. Type something like youtube.com.",
  not_web: "Only http:// and https:// websites can be added.",
  too_many: "The list is full (50). Remove one first.",
  no_browser: "That browser isn't installed on this PC.",
  not_listed: "That one is no longer on the list. Reload the page.",
  no_challenge: "The passkey prompt expired. Press Add again.",
  verification_failed: "The passkey signature didn't match. Nothing was added.",
  stopped: "The emergency stop is on. Resume first.",
};

/** Refusals from the emergency stop endpoints. */
const STOP_MESSAGES: Record<string, string> = {
  verification_failed: "The passkey signature didn't match this stop. Syrion is still stopped.",
  not_stopped: "Syrion isn't stopped any more.",
  stale_stop: "Syrion was stopped again since you started. Try resuming again.",
};

/** Refusals from the wake word switch (ADR-0058). */
const WAKE_MESSAGES: Record<string, string> = {
  no_challenge: "The passkey prompt expired. Press Turn on again.",
  verification_failed: "The passkey signature didn't match. Wake by voice is still off.",
  stopped: "The emergency stop is on. Resume first.",
};

/** A sentence for the person, never the raw error. */
export function describeError(
  error: unknown,
  context:
    | "approval"
    | "stop"
    | "pairing"
    | "source"
    | "search"
    | "brief"
    | "website"
    | "mail"
    | "receipts"
    | "expenses"
    | "calendar"
    | "apps"
    | "wake"
    | null = null,
): string {
  if (error instanceof ApiError) {
    // A route this runtime doesn't have yet answers 404 not_found: it is older than the dashboard.
    if (
      (context === "apps" ||
        context === "wake" ||
        context === "receipts" ||
        context === "expenses" ||
        context === "calendar") &&
      error.status === 404 &&
      error.code === "not_found"
    )
      return "This PC's Syrion is older than the dashboard. Restart Syrion, then try again.";
    const message =
      (context === "approval" && APPROVAL_MESSAGES[error.code]) ||
      (context === "stop" && STOP_MESSAGES[error.code]) ||
      (context === "pairing" && PAIRING_MESSAGES[error.code]) ||
      (context === "source" && SOURCE_MESSAGES[error.code]) ||
      (context === "search" && SEARCH_MESSAGES[error.code]) ||
      (context === "brief" && BRIEF_MESSAGES[error.code]) ||
      (context === "website" && WEBSITE_MESSAGES[error.code]) ||
      (context === "mail" && MAIL_MESSAGES[error.code]) ||
      (context === "receipts" && RECEIPT_MESSAGES[error.code]) ||
      (context === "expenses" && EXPENSE_MESSAGES[error.code]) ||
      (context === "calendar" && CALENDAR_MESSAGES[error.code]) ||
      (context === "apps" && APPS_MESSAGES[error.code]) ||
      (context === "wake" && WAKE_MESSAGES[error.code]) ||
      MESSAGES[error.code];
    return message ?? `The runtime refused (${error.code}).`;
  }
  if (error instanceof DOMException && error.name === "NotAllowedError")
    return "The passkey prompt was cancelled or timed out.";
  if (error instanceof Error && error.name === "WebAuthnError") return error.message;
  return currentMode() === "remote"
    ? "Can't reach the relay. Check your connection."
    : "Can't reach the runtime. Is it running?";
}
