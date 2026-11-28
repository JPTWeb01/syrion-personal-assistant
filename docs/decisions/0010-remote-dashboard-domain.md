# ADR-0010: Remote dashboard at syrion.josepaulotimbang.com

**Status:** Accepted · **Date:** 2026-11-28

## Context
The remote dashboard needs an HTTPS origin, which also serves as the WebAuthn RP ID.

## Decision
Use the subdomain `syrion.josepaulotimbang.com` on the existing Hostinger account, at no extra cost.

## Consequences
- The RP ID is tied to this domain. Moving to another domain later requires re-registering
  passkeys, and the docs will cover this.
- Sibling subdomains could try cookie tossing, so all relay cookies use the `__Host-` prefix.
- The folder `public_html/syrion/` sits inside the portfolio's deploy target. Since
  josepaulotimbang.com commit `ce201dc` the portfolio deploy only deletes files its own build owns,
  so the folder is protected (see DEPLOYMENT §2).
