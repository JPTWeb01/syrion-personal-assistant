"use client";

import { BackupSettings } from "@/components/backup-settings";
import { BriefSettings } from "@/components/brief";
import { ChatSearchSettings } from "@/components/chat-search-settings";
import { PasskeyList } from "@/components/passkey-list";
import { RelayDevices } from "@/components/relay-devices";
import { RequireSession } from "@/components/session";
import { Sources } from "@/components/sources";
import { ThisPhone } from "@/components/this-phone";
import { Badge } from "@/components/ui/badge";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { VoiceSettings } from "@/components/voice-settings";
import { WakeSettings } from "@/components/wake-settings";
import { useMode } from "@/lib/mode";

const SECTIONS = [
  {
    title: "Models",
    description:
      "Default local model qwen3:4b at 8k context. Cloud providers need approval per request.",
    phase: "Phase 2",
  },
  {
    title: "Job Finder",
    description: "Read access to Job Finder's matches. Applications are never sent for you.",
    phase: "Phase 6",
  },
] as const;

export function Settings() {
  const mode = useMode();
  if (mode === null) return null;
  // On a phone only its own pairing and its voice choices are here (ADR-0059). The pairing is shown
  // signed in or not, so a revoked phone can always be forgotten. Passkeys and paired phones are
  // managed on the PC.
  if (mode === "remote")
    return (
      <div className="space-y-6">
        <ThisPhone />
        <RequireSession what="Voice">
          <VoiceSettings />
        </RequireSession>
      </div>
    );
  return (
    <div className="space-y-6">
      <RequireSession what="your passkeys">
        <PasskeyList />
      </RequireSession>
      <RequireSession what="your sources">
        <Sources />
      </RequireSession>
      <RequireSession what="Chat search">
        <ChatSearchSettings />
      </RequireSession>
      <RequireSession what="Voice">
        <VoiceSettings />
      </RequireSession>
      <RequireSession what="Wake by voice">
        <WakeSettings />
      </RequireSession>
      <RequireSession what="the morning brief">
        <BriefSettings />
      </RequireSession>
      <RequireSession what="your paired phones">
        <RelayDevices />
      </RequireSession>
      <RequireSession what="Backups">
        <BackupSettings />
      </RequireSession>
      <ul className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {SECTIONS.map((section) => (
          <li key={section.title}>
            <Card className="h-full space-y-2">
              <div className="flex items-center justify-between gap-2">
                <CardTitle>{section.title}</CardTitle>
                <Badge>{section.phase}</Badge>
              </div>
              <CardDescription>{section.description}</CardDescription>
            </Card>
          </li>
        ))}
      </ul>
    </div>
  );
}
