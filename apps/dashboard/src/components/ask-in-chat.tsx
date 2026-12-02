"use client";

import { MessageSquare } from "lucide-react";
import { useRouter } from "next/navigation";

import { Button } from "@/components/ui/button";
import { attach, type Attachment } from "@/lib/attachment";

/** Opens Chat with this attached (ADR-0032). The owner still writes and sends the message. */
export function AskInChat({
  attachment,
  label = "Ask in Chat",
  disabled = false,
}: {
  attachment: () => Attachment | null;
  label?: string;
  disabled?: boolean;
}) {
  const router = useRouter();
  return (
    <Button
      variant="outline"
      disabled={disabled}
      onClick={() => {
        const made = attachment();
        if (!made) return;
        attach(made);
        router.push("/chat/");
      }}
    >
      <MessageSquare aria-hidden="true" />
      {label}
    </Button>
  );
}
