import type { Metadata } from "next";
import { Suspense } from "react";

import { PageHeader } from "@/components/page-header";
import { LoginForm } from "@/components/passkey-forms";

export const metadata: Metadata = { title: "Sign in" };

export default function LoginPage() {
  return (
    <>
      <PageHeader
        title="Sign in"
        description="The dashboard only shows real data after you sign in with a passkey."
      />
      <Suspense>
        <LoginForm />
      </Suspense>
    </>
  );
}
