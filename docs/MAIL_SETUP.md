# Mail setup: a decoy Gmail for Syrion

Syrion's Mail agent ([ADR-0064](decisions/0064-mail-agent.md)) reads **one decoy Gmail account**,
read-only. Your personal Gmail forwards a copy of its mail there, minus security mail. Syrion
never signs in to your personal account and can't send, delete or move anything.

It takes about 15 minutes, once. Do every step on the PC that runs Syrion.

## 1. Make the decoy account

1. Make a new Gmail account just for Syrion, for example `yourname.syrion@gmail.com`.
2. Give it a strong password used nowhere else, and turn on 2-Step Verification
   (Google Account → Security).
3. **Never** make the decoy the recovery email or phone of your personal account, or of anything
   else.

## 2. Make a Google Cloud project on the decoy

Sign in to <https://console.cloud.google.com> **as the decoy**, not your personal account.

1. **Make the project in Personal mode.** Create a new project; when Google asks who the app is
   for, choose the option for your own account only (Google calls it Personal mode). A
   Personal-mode app works only for the account that made it, and you won't see an "unverified
   app" warning. This choice can't be changed later, which is what you want.
   - If you don't see that choice, set the app's audience to **External** and press
     **Publish app** so it is "In production". Don't leave it in "Testing": Google then ends the
     sign-in every 7 days. In production you'll see a "Google hasn't verified this app" screen
     when connecting; choose **Advanced → Go to Syrion** (it's your own app).
2. **Turn on the Gmail API:** APIs & Services → Library → search "Gmail API" → **Enable**.
3. **Name the app:** Google Auth Platform → Branding: app name `Syrion`, support email the decoy.
4. **Make the client:** Google Auth Platform → Clients → **Create client** → type
   **Desktop app**, name `Syrion`. Press **Download JSON** and save it, for example as
   `C:\Users\<you>\Downloads\client_secret.json`.

You don't need to add any scope in the console: Syrion asks for `gmail.readonly` only, and
refuses a sign-in that grants more.

## 3. Connect Syrion

In a terminal in the repository:

```powershell
uv run --project services/runtime syrion mail connect C:\Users\<you>\Downloads\client_secret.json
```

1. Your browser opens Google's page. **Sign in as the decoy** and allow "View your email messages
   and settings".
2. The terminal shows the address that signed in. Type `yes` if it is the decoy. Anything else
   ends the sign-in at once.
3. The sign-in is kept in Windows Credential Manager (`Syrion/mail-google`). **Delete the JSON
   file** afterwards; Syrion keeps its own copy there.
4. Turn the source on:

   ```powershell
   uv run --project services/runtime syrion sources on mail
   ```

Restart Syrion if it was running. The Mail page then checks every 15 minutes, or press
**Check now**. The first check reads the last 14 days.

## 4. Forward from your personal Gmail, without security mail

In your **personal** Gmail on the web:

1. Settings (gear) → **See all settings** → **Forwarding and POP/IMAP** → **Add a forwarding
   address** → type the decoy's address. Google sends a confirmation code to the decoy: open the
   decoy in a private window, copy the code and confirm it.
2. Leave "Forward a copy of incoming mail" **off**. The filter below does the forwarding, so it
   can leave security mail out.
3. Make the filter: the search box's options (the sliders icon), and in **Doesn't have** paste:

   ```text
   {"verification code" "security code" "security alert" "sign-in" "sign in attempt" "password reset" "reset your password" "one-time" "OTP" "2-step" "two-step" "login code" "confirm your email"}
   ```

   Press **Create filter**, tick **Forward it to** and choose the decoy, then **Create filter**.
   (Gmail may warn that the filter matches nearly everything: that's intended.)

Gmail doesn't forward what it already put in Spam, so Syrion is a second check behind Gmail's own.

## 5. Test it

1. From another address, send your personal Gmail a normal message, for example "Lunch on
   Friday?". Within a few minutes it shows in the decoy, and on Syrion's Mail page after a check.
2. Ask a site you use for a password reset or a sign-in code to your personal address. It must
   **not** arrive in the decoy. If it does, add its words to the filter's list.

## Day to day

| Command | What it does |
| --- | --- |
| `syrion mail status` | Shows the connected address, the source switch and the last check. |
| `syrion mail keep DAYS` | How long Syrion keeps mail, 7 to 365 days (30 by default). The decoy keeps its own copy. |
| `syrion mail disconnect` | Ends the sign-in at Google, removes it from the PC and deletes every message Syrion kept. |

- **Chat search** and the **morning brief** each have their own Mail switch in Settings, off by
  default. Mail is never searched from your phone, and the phone's brief shows counts only.
- Mail is **not in backups**. After a restore, the next check reads the last 14 days again.
- If Mail says **signed out** (for example after you changed the decoy's password), run
  `syrion mail connect` again with a freshly downloaded client file.
- To stop everything at once: `syrion mail disconnect`, then remove the forwarding filter in your
  personal Gmail.
