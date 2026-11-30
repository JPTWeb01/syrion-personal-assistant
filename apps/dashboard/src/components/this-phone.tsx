"use client";

import { Smartphone } from "lucide-react";
import { useEffect, useState } from "react";

import { useSession } from "@/components/session";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { stopLink } from "@/lib/relay/link";
import { forgetPhone, loadPhone, type PairedPhone } from "@/lib/relay/store";

/**
 * Remote only: this phone's pairing. Forgetting it deletes the keys in this browser; the PC still
 * lists the phone until it is revoked there. Never done by itself, even when the relay no longer
 * knows the phone.
 */
export function ThisPhone() {
  const { refresh } = useSession();
  const [phone, setPhone] = useState<PairedPhone | null | undefined>(undefined);
  const [confirming, setConfirming] = useState(false);

  useEffect(() => {
    let cancelled = false;
    loadPhone()
      .then((found) => !cancelled && setPhone(found))
      .catch(() => !cancelled && setPhone(null));
    return () => {
      cancelled = true;
    };
  }, []);

  async function forget() {
    stopLink();
    await forgetPhone();
    setPhone(null);
    setConfirming(false);
    await refresh();
  }

  return (
    <Card className="space-y-3">
      <CardTitle className="flex items-center gap-2">
        <Smartphone aria-hidden="true" className="size-5" />
        This phone
      </CardTitle>
      {phone === undefined && <CardDescription>Loading…</CardDescription>}
      {phone === null && (
        <CardDescription>
          Not paired. On your PC, open Settings, choose <strong>Pair a phone</strong> and scan the
          code with this phone.
        </CardDescription>
      )}
      {phone && (
        <>
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt className="text-muted-foreground">Name</dt>
            <dd className="break-words">{phone.label}</dd>
            <dt className="text-muted-foreground">Paired</dt>
            <dd>{new Date(phone.pairedAt).toLocaleString()}</dd>
            <dt className="text-muted-foreground">Device id</dt>
            <dd className="font-mono text-xs break-all">{phone.device}</dd>
          </dl>
          <CardDescription>
            Its keys stay in this browser and can&apos;t be copied out. To unpair it everywhere,
            revoke it in Settings on your PC.
          </CardDescription>
          {confirming ? (
            <div role="group" aria-label="Confirm forgetting this phone" className="space-y-2">
              <p className="text-sm">
                Forget this phone? You&apos;ll need to pair it again from your PC to use it.
              </p>
              <div className="flex flex-wrap gap-2">
                <Button variant="danger" onClick={() => void forget()}>
                  Forget this phone
                </Button>
                <Button variant="outline" onClick={() => setConfirming(false)}>
                  Keep it
                </Button>
              </div>
            </div>
          ) : (
            <Button variant="outline" onClick={() => setConfirming(true)}>
              Forget this phone
            </Button>
          )}
        </>
      )}
    </Card>
  );
}
