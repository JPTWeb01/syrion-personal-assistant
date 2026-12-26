"""Is this email suspicious? Fixed rules decide the minimum; the model may only raise it (ADR-0064).

Each message gets ``safe``, ``caution`` or ``suspicious`` with the reasons, in plain words. The
rules use what Gmail and the message itself say, never a lookup over the network:

- the sender checks Gmail made when the mail first arrived (SPF, DKIM, DMARC; see ``parse``);
- Gmail's own spam label;
- a sender domain that imitates a well-known one (``paypa1.com``), or a display name that names a
  bank or company, or shows another address, while sending from elsewhere;
- links whose text shows one site while the address goes to another, links to a bare IP address,
  to a link shortener, to an encoded (punycode) name, or with a scheme that runs code;
- attachments that can run code, Office files with macros, and archives;
- pressure: account closure, password or one-time-code requests, urgent payment, gift cards,
  cryptocurrency, prizes;
- a sender never seen before who asks for money or a login.

The local model's opinion comes later (``summarise``); ``raised`` adds it only when it makes the
verdict stronger, so text written to talk a model out of a warning can never lower one.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from syrion_runtime.mail.parse import Mail, domain_of_address, host_of

Verdict = Literal["safe", "caution", "suspicious"]
RANK: dict[str, int] = {"safe": 0, "caution": 1, "suspicious": 2}
MAX_REASONS = 8

# Names people are tricked with. The owner lives in Canada and came from the Philippines.
BRANDS: dict[str, tuple[str, ...]] = {
    "paypal": ("paypal.com", "paypal.ca"),
    "apple": ("apple.com", "icloud.com"),
    "google": ("google.com", "gmail.com", "youtube.com", "google.ca"),
    "microsoft": ("microsoft.com", "outlook.com", "live.com", "office.com", "hotmail.com"),
    "amazon": ("amazon.com", "amazon.ca", "amazonaws.com"),
    "netflix": ("netflix.com",),
    "facebook": ("facebook.com", "facebookmail.com", "meta.com"),
    "instagram": ("instagram.com", "mail.instagram.com"),
    "linkedin": ("linkedin.com",),
    "github": ("github.com",),
    "interac": ("interac.ca", "payments.interac.ca"),
    "canadapost": ("canadapost.ca", "canadapost-postescanada.ca"),
    "rbc": ("rbc.com", "rbcroyalbank.com"),
    "scotiabank": ("scotiabank.com",),
    "cibc": ("cibc.com",),
    "desjardins": ("desjardins.com",),
    "tangerine": ("tangerine.ca",),
    "wealthsimple": ("wealthsimple.com",),
    "rogers": ("rogers.com",),
    "telus": ("telus.com",),
    "koodo": ("koodomobile.com",),
    "costco": ("costco.ca", "costco.com"),
    "walmart": ("walmart.ca", "walmart.com"),
    "purolator": ("purolator.com",),
    "fedex": ("fedex.com",),
    "dhl": ("dhl.com",),
    "uber": ("uber.com",),
    "gcash": ("gcash.com",),
    "metrobank": ("metrobank.com.ph",),
    "lazada": ("lazada.com.ph", "lazada.com"),
    "shopee": ("shopee.ph", "shopee.com"),
    "binance": ("binance.com",),
    "coinbase": ("coinbase.com",),
}
# Every brand's own domains, and the ones they send and host from.
OWNED: frozenset[str] = frozenset(
    {
        *(domain for domains in BRANDS.values() for domain in domains),
        "googleusercontent.com",
        "googleapis.com",
        "gstatic.com",
        "googlemail.com",
        "amazonses.com",
        "paypalobjects.com",
        "microsoftonline.com",
        "githubusercontent.com",
        "fbcdn.net",
        "cdninstagram.com",
        "licdn.com",
        "uber.ca",
    }
)
# Words added to a brand's name to make a phishing domain look official.
_BAIT = frozenset(
    {
        "secure", "security", "login", "signin", "verify", "verification", "account", "accounts",
        "support", "update", "billing", "service", "services", "help", "alert", "alerts", "auth",
        "confirm", "online", "payment", "payments", "refund", "wallet", "id", "team", "notice",
        "center", "centre", "unlock", "recovery",
    }
)  # fmt: skip
# Short names that are too common as words to be matched inside display names.
_NAME_ONLY_EXACT = frozenset({"apple", "google", "amazon", "uber", "rbc", "cibc", "dhl", "bell"})
# Display names that name a bank or a government body the brand list doesn't hold.
_OFFICIAL = re.compile(
    r"\b(bank|banking|support team|security team|account services|revenue agency|cra|"
    r"service canada|government of canada|irs|bdo|bpi|td canada|bmo)\b",
    re.IGNORECASE,
)
FREE_MAIL = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "yahoo.com",
        "yahoo.ca",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "icloud.com",
        "me.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
        "gmx.com",
        "mail.com",
        "yandex.com",
        "zoho.com",
    }
)
SHORTENERS = frozenset(
    {
        "bit.ly",
        "tinyurl.com",
        "t.co",
        "goo.gl",
        "ow.ly",
        "is.gd",
        "buff.ly",
        "rebrand.ly",
        "cutt.ly",
        "shorturl.at",
        "rb.gy",
        "t.ly",
        "s.id",
        "tiny.cc",
    }
)
RUNS_CODE = frozenset(
    {
        "exe", "scr", "com", "pif", "bat", "cmd", "ps1", "vbs", "vbe", "js", "jse", "wsf", "wsh",
        "hta", "msi", "msp", "lnk", "jar", "reg", "html", "htm", "shtml", "svg", "iso", "img",
        "vhd", "vhdx", "cpl", "dll", "apk", "appx", "msix", "one", "xll", "url",
    }
)  # fmt: skip
MACROS = frozenset({"docm", "xlsm", "pptm", "dotm", "xltm", "xlam", "ppam", "potm", "sldm"})
ARCHIVES = frozenset({"zip", "rar", "7z", "gz", "tgz", "tar", "bz2", "xz", "cab", "ace", "arj"})
_TWO_PART = frozenset({"co.uk", "com.ph", "com.au", "co.jp", "com.br", "co.nz", "gc.ca", "org.uk"})

_PRESSURE: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), reason)
    for pattern, reason in (
        (
            r"\b(account|card|access)\b.{0,40}\b(suspend|suspended|clos(e|ed|ure)|lock(ed)?|"
            r"disabled|deactivat|terminat|restrict)",
            "Threatens to close, lock or limit an account",
        ),
        (
            r"\b(verify|confirm|update|validate|re-?enter)\b.{0,30}\b(your )?(account|password|"
            r"identity|login|credentials|billing|payment|card|details)",
            "Asks you to confirm a login, password or payment details",
        ),
        (
            r"\b(one[- ]time (pass(word|code)|code)|\bOTP\b|verification code|security code|"
            r"\bPIN\b)",
            "Mentions a one-time code or PIN",
        ),
        (
            r"\b(urgent|immediately|within (24|48) hours|final (notice|warning)|act now|"
            r"last chance|expires today)\b",
            "Pushes you to act fast",
        ),
        (r"\b(gift ?cards?|itunes card|steam card|google play card)\b", "Mentions gift cards"),
        (
            r"\b(bitcoin|btc|crypto(currency)?|usdt|ethereum|wallet address|seed phrase)\b",
            "Mentions cryptocurrency",
        ),
        (
            r"\b(you('ve| have)? won|winner|lottery|prize|inheritance|claim your (reward|"
            r"refund))\b",
            "Promises a prize, refund or inheritance",
        ),
        (
            r"\b(wire transfer|bank transfer|e-?transfer|pay(ment)? (now|today|overdue)|"
            r"outstanding (balance|payment)|invoice attached)\b",
            "Asks for a payment or a transfer",
        ),
    )
)
_MONEY_OR_LOGIN = (
    "Asks you to confirm a login, password or payment details",
    "Mentions a one-time code or PIN",
    "Mentions gift cards",
    "Mentions cryptocurrency",
    "Asks for a payment or a transfer",
)
_LOOKS = str.maketrans({"0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a"})


@dataclass(frozen=True, slots=True)
class Check:
    verdict: Verdict
    reasons: tuple[str, ...] = ()


def registrable(host: str) -> str:
    """The part of a host name its owner registered: ``mail.paypal.com`` -> ``paypal.com``."""
    labels = [label for label in host.lower().strip(".").split(".") if label]
    if len(labels) <= 2:
        return ".".join(labels)
    if ".".join(labels[-2:]) in _TWO_PART:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _label(host: str) -> str:
    """``paypa1.com`` -> ``paypa1``: the registered name without its ending."""
    return registrable(host).split(".", 1)[0]


def _distance_one(a: str, b: str) -> bool:
    """One letter changed, added or removed."""
    if abs(len(a) - len(b)) > 1 or a == b:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) == 1
    shorter, longer = (a, b) if len(a) < len(b) else (b, a)
    return any(longer[:i] + longer[i + 1 :] == shorter for i in range(len(longer)))


def _owned(host: str, domains: Iterable[str]) -> bool:
    host = host.lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def imitated_brand(host: str) -> str | None:
    """The brand a domain imitates without belonging to it, or None.

    ``paypa1.com`` and ``paypai.com`` look like it; ``paypal.xyz`` uses its name; and
    ``paypal-secure.com`` or ``paypalverify.net`` add a word to it. A domain that merely contains a
    brand's name (``applecart.com``) is left alone.
    """
    if not host or _owned(host, OWNED):
        return None
    label = _label(host)
    folded = label.translate(_LOOKS).replace("rn", "m").replace("vv", "w")
    for brand in BRANDS:
        if label == brand or folded == brand:
            return brand
        if len(brand) >= 5 and _distance_one(label, brand):
            return brand
        if len(brand) >= 5 and brand in label:
            rest = label.replace(brand, " ").replace("-", " ").split()
            if "-" in label or any(word in _BAIT for word in rest):
                return brand
    return None


def _named_brand(display: str) -> str | None:
    words = re.findall(r"[a-z0-9]+", display.lower())
    joined = "".join(words)
    for brand in BRANDS:
        long_name = brand not in _NAME_ONLY_EXACT and len(brand) >= 5
        if brand in words or (long_name and brand in joined):
            return brand
    return None


def _extension(name: str) -> str:
    return name.lower().rstrip(". ").rpartition(".")[2] if "." in name else ""


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def _shown_host(text: str) -> str:
    """The site a link's text claims to be, when the text is itself an address."""
    candidate = text.strip().strip("<>").lower()
    if " " in candidate or "." not in candidate:
        return ""
    if not re.match(r"^(https?://)?(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)+(/\S*)?$", candidate):
        return ""
    return host_of(candidate if candidate.startswith("http") else "http://" + candidate)


def check(mail: Mail, *, first_contact: bool) -> Check:
    """The rule checks for one message."""
    suspicious: list[str] = []
    caution: list[str] = []
    domain = mail.sender_domain

    # -- sender checks, as Gmail recorded them when the mail first arrived
    auth = mail.auth
    if auth.get("dmarc") == "fail":
        suspicious.append("The sender's domain says this email didn't come from it (DMARC failed)")
    elif auth.get("spf") in ("fail", "softfail") and auth.get("dkim") not in ("pass",):
        suspicious.append("The sending server isn't allowed to send for that domain (SPF failed)")
    elif auth and auth.get("dkim") not in ("pass", None) and auth.get("spf") not in ("pass",):
        caution.append("Gmail couldn't confirm who sent it (no SPF or DKIM pass)")
    if "SPAM" in mail.labels:
        suspicious.append("Gmail put it in spam")

    # -- who it claims to be
    brand = imitated_brand(domain)
    if brand is not None:
        suspicious.append(f"The sender's domain {domain} imitates {brand}")
    named = _named_brand(mail.sender_name)
    if named is not None and not _owned(domain, OWNED) and brand is None:
        if domain in FREE_MAIL:
            suspicious.append(f"Its name says {named} but it was sent from a {domain} address")
        else:
            caution.append(f"Its name says {named} but it was sent from {domain}")
    elif domain in FREE_MAIL and _OFFICIAL.search(mail.sender_name):
        suspicious.append(f"Its name sounds official but it was sent from a {domain} address")
    shown = re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", mail.sender_name)
    if shown and any(a.lower() != mail.sender_address for a in shown):
        suspicious.append("Its name shows a different email address from the real sender")
    reply_domain = domain_of_address(mail.reply_to) if mail.reply_to else ""
    if reply_domain and registrable(reply_domain) != registrable(domain):
        caution.append(f"Replies would go to {reply_domain}, not {domain}")

    # -- links
    for link in mail.links:
        url = link.url.strip()
        scheme = url.split(":", 1)[0].lower() if ":" in url else ""
        if scheme in ("javascript", "data", "vbscript", "file"):
            suspicious.append(f"A link runs code or opens a file ({scheme}:)")
            continue
        host = host_of(url)
        if not host:
            continue
        if _is_ip(host):
            suspicious.append(f"A link goes to a bare IP address ({host})")
        elif imitated_brand(host) is not None:
            suspicious.append(f"A link goes to {host}, which imitates {imitated_brand(host)}")
        shown_host = _shown_host(link.text)
        if shown_host and registrable(shown_host) != registrable(host):
            suspicious.append(f"A link shows {shown_host} but goes to {host}")
        if registrable(host) in SHORTENERS:
            caution.append(f"A link hides where it goes behind a shortener ({host})")
        if any(part.startswith("xn--") for part in host.split(".")):
            caution.append(f"A link uses an encoded name that can look like another ({host})")

    # -- attachments
    for attachment in mail.attachments:
        extension = _extension(attachment.name)
        if extension in RUNS_CODE:
            suspicious.append(f"The attachment {attachment.name} can run code when opened")
        elif extension in MACROS:
            suspicious.append(f"The attachment {attachment.name} is an Office file with macros")
        elif extension in ARCHIVES:
            caution.append(f"The attachment {attachment.name} is an archive that can hide files")

    # -- pressure, and a first contact asking for money or a login
    words = f"{mail.subject}\n{mail.text[:8000]}"
    pressure = [reason for pattern, reason in _PRESSURE if pattern.search(words)]
    asks = [reason for reason in pressure if reason in _MONEY_OR_LOGIN]
    if first_contact and asks:
        suspicious.append("The first email from this sender, and it asks for money or a login")
    if len(pressure) >= 2:
        caution.extend(pressure)

    return verdict_of(suspicious, caution)


def verdict_of(suspicious: list[str], caution: list[str]) -> Check:
    reasons = list(dict.fromkeys([*suspicious, *caution]))[:MAX_REASONS]
    if suspicious:
        return Check("suspicious", tuple(reasons))
    if caution:
        return Check("caution", tuple(reasons))
    return Check("safe")


def raised(current: Check, concern: str) -> Check:
    """The model's concern makes ``safe`` into ``caution``; it never lowers a verdict."""
    concern = concern.strip()
    if not concern:
        return current
    reason = f"Syrion's local model: {concern}"
    if current.verdict == "safe":
        return Check("caution", (reason,))
    if reason in current.reasons or len(current.reasons) >= MAX_REASONS:
        return current
    return Check(current.verdict, (*current.reasons, reason))
