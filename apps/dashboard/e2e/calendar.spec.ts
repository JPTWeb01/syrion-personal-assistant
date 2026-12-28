import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";

import type { CalendarEvent, CalendarOverview } from "../src/lib/runtime";

const NOW = Math.floor(Date.now() / 1000);

const SESSION = {
  created_at: NOW,
  expires_at: NOW + 3600,
  idle_expires_at: NOW + 900,
  passkey_id: "0".repeat(32),
  passkey_label: "Test PC",
};

function event(fields: Partial<CalendarEvent> = {}): CalendarEvent {
  return {
    id: "a".repeat(32),
    status: "suggested",
    source: "pc",
    title: "Dentist",
    start_date: "2027-01-08",
    end_date: "2027-01-08",
    start_time: "15:00",
    end_time: "16:00",
    location: "Main St Dental",
    notes: "",
    reminder: 30,
    when: "Fri 8 Jan 2027, 3:00 PM to 4:00 PM",
    problem: null,
    approval_id: null,
    read_by: null,
    created_at: NOW,
    added_at: null,
    ...fields,
  };
}

function overview(fields: Partial<CalendarOverview> = {}): CalendarOverview {
  return {
    connected: true,
    address: "decoy@gmail.com",
    busy: ["me@gmail.com"],
    today: "2027-01-04",
    events: [],
    ...fields,
  };
}

type Posted = { path: string; body: unknown };

async function signedIn(page: Page, state: { overview: CalendarOverview }) {
  const posted: Posted[] = [];
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/calendar**", async (route: Route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (request.method() === "GET") return route.fulfill({ json: state.overview });
    const body: unknown = request.postDataJSON();
    posted.push({ path, body });
    if (path.endsWith("/suggest")) {
      const made = event({ title: "Dentist" });
      state.overview = { ...state.overview, events: [made] };
      return route.fulfill({ json: made });
    }
    if (path.endsWith("/propose")) {
      const waiting = event({ status: "waiting", approval_id: "c".repeat(32) });
      state.overview = { ...state.overview, events: [waiting] };
      return route.fulfill({ json: waiting });
    }
    if (path.endsWith("/discard")) {
      state.overview = { ...state.overview, events: [] };
      return route.fulfill({ status: 204, body: "" });
    }
    if (path.endsWith("/busy")) return route.fulfill({ json: { busy: ["me@gmail.com"] } });
    if (path.endsWith("/withdraw"))
      return route.fulfill({ status: 400, json: { error: "not_waiting" } });
    return route.fulfill({ json: event(body as Partial<CalendarEvent>) });
  });
  return posted;
}

test("a typed line becomes a suggestion, and Add puts it on a card", async ({ page }) => {
  const state = { overview: overview() };
  const posted = await signedIn(page, state);
  await page.goto("/calendar/");
  await expect(
    page.getByText("Events go on the Syrion calendar in decoy@gmail.com."),
  ).toBeVisible();
  await expect(page.getByText("No events yet.")).toBeVisible();

  await page.getByLabel("What to put on the calendar").fill("dentist friday 3pm");
  await page.getByRole("button", { name: "Suggest", exact: true }).click();
  const card = page.getByRole("main").getByLabel("Dentist");
  await expect(card.getByText("Fri 8 Jan 2027, 3:00 PM to 4:00 PM · Main St Dental")).toBeVisible();
  await expect(card.getByText("Suggestion")).toBeVisible();
  expect(posted[0]).toEqual({
    path: "/api/calendar/suggest",
    body: { text: "dentist friday 3pm", source: "pc" },
  });

  await card.getByRole("button", { name: "Add to Google Calendar" }).click();
  await expect(page.getByText("Approve the card under Approvals")).toBeVisible();
  await expect(card.getByText("Waiting for your approval")).toBeVisible();
  await expect(card.getByRole("link", { name: "Open Approvals" })).toHaveAttribute(
    "href",
    "/approvals/",
  );

  await card.getByRole("button", { name: "Withdraw the card" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText(
    "That event isn't waiting for approval any more.",
  );

  const results = await new AxeBuilder({ page }).analyze();
  expect(results.violations).toEqual([]);
});

test("a suggestion is changed in the form, and thrown away", async ({ page }) => {
  const state = { overview: overview({ events: [event({ source: "chat" })] }) };
  const posted = await signedIn(page, state);
  await page.goto("/calendar/");
  const card = page.getByRole("main").getByLabel("Dentist");
  await expect(card.getByText("From Chat")).toBeVisible();

  await card.getByRole("button", { name: "Change" }).click();
  const form = page.getByRole("form", { name: "Change event" });
  await form.getByLabel("Title").fill("Dentist, cleaning");
  await form.getByLabel("All day").check();
  await form.getByLabel("Reminder").selectOption({ label: "1 day before" });
  await form.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Saved.")).toBeVisible();
  expect(posted.at(-1)).toEqual({
    path: `/api/calendar/${"a".repeat(32)}`,
    body: {
      title: "Dentist, cleaning",
      start_date: "2027-01-08",
      end_date: "2027-01-08",
      start_time: null,
      end_time: null,
      location: "Main St Dental",
      notes: "",
      reminder: 1440,
    },
  });

  await page
    .getByRole("main")
    .getByLabel("Dentist")
    .getByRole("button", { name: "Throw away" })
    .click();
  await expect(page.getByText("No events yet.")).toBeVisible();
});

test("not connected: Add is off and the page says how to connect", async ({ page }) => {
  await signedIn(page, {
    overview: overview({
      connected: false,
      address: null,
      events: [event({ status: "suggested", problem: "denied" })],
    }),
  });
  await page.goto("/calendar/");
  await expect(page.getByText("syrion calendar connect").first()).toBeVisible();
  const card = page.getByRole("main").getByLabel("Dentist");
  await expect(card.getByRole("button", { name: "Add to Google Calendar" })).toBeDisabled();
  await expect(card.getByText("You denied the card.")).toBeVisible();
});

test("the calendars checked for clashes are saved", async ({ page }) => {
  const posted = await signedIn(page, { overview: overview() });
  await page.goto("/calendar/");
  const box = page.getByLabel("Calendars, one per line");
  await expect(box).toHaveValue("me@gmail.com");
  await box.fill("me@gmail.com\nwork@example.com");
  await page.getByRole("button", { name: "Save calendars" }).click();
  await expect(page.getByText("Saved.")).toBeVisible();
  expect(posted.at(-1)).toEqual({
    path: "/api/calendar/busy",
    body: { calendars: ["me@gmail.com", "work@example.com"] },
  });
});
