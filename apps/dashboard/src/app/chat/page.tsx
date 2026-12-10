import type { Metadata } from "next";

import { Chat } from "@/components/chat";
import { PageHeader } from "@/components/page-header";
import { RequireSession } from "@/components/session";

export const metadata: Metadata = { title: "Chat" };

export default function ChatPage() {
  return (
    // One centred column, title included.
    <div className="mx-auto w-full max-w-3xl">
      <PageHeader
        title="Chat"
        description="Talk to a model on this PC, or a cloud model after approving each message with your passkey. You choose the model; Syrion never switches it for you. Conversations are kept until you delete them."
      />
      <RequireSession what="your conversations">
        <Chat />
      </RequireSession>
    </div>
  );
}
