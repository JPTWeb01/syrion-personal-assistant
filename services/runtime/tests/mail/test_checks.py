"""The rule checks that mark mail Safe, Caution or Suspicious (ADR-0064)."""

from __future__ import annotations

import pytest

from syrion_runtime.mail.checks import Check, check, imitated_brand, raised, registrable
from syrion_runtime.mail.parse import Mail, parse
from tests.mail.conftest import raw_message


def _mail(**kwargs: object) -> Mail:
    mail = parse(raw_message("a1", **kwargs))  # type: ignore[arg-type]
    assert mail is not None
    return mail


def test_ordinary_mail_is_safe() -> None:
    assert check(_mail(), first_contact=False) == Check("safe")
    assert check(_mail(), first_contact=True).verdict == "safe"


@pytest.mark.parametrize(
    "host",
    ["paypa1.com", "paypai.com", "paypal-secure.com", "paypalverify.net", "rnicrosoft.com"],
)
def test_look_alike_domains_are_caught(host: str) -> None:
    assert imitated_brand(host) is not None


@pytest.mark.parametrize(
    "host", ["paypal.com", "mail.paypal.com", "applecart.com", "example.com", "amazon.ca"]
)
def test_real_and_unrelated_domains_are_left_alone(host: str) -> None:
    assert imitated_brand(host) is None


def test_registrable() -> None:
    assert registrable("a.b.paypal.com") == "paypal.com"
    assert registrable("shop.example.co.uk") == "example.co.uk"


def test_a_failed_dmarc_is_suspicious() -> None:
    result = check(
        _mail(auth="mx.google.com; spf=fail; dkim=none; dmarc=fail"), first_contact=False
    )
    assert result.verdict == "suspicious"
    assert any("DMARC" in reason for reason in result.reasons)


def test_a_bank_name_from_a_free_address_is_suspicious() -> None:
    result = check(_mail(sender="RBC Royal Bank <rbc.alerts@gmail.com>"), first_contact=False)
    assert result.verdict == "suspicious"


def test_a_link_that_shows_one_site_but_goes_to_another() -> None:
    html = '<p>Sign in</p><a href="https://evil.example/x">www.paypal.com</a>'
    result = check(_mail(html=html), first_contact=False)
    assert result.verdict == "suspicious"
    assert any("shows" in reason for reason in result.reasons)


def test_links_that_run_code_or_go_to_an_ip_are_suspicious() -> None:
    for href in ("javascript:alert(1)", "http://192.168.4.20/login"):
        html = f'<a href="{href}">Open</a>'
        assert check(_mail(html=html), first_contact=False).verdict == "suspicious"


def test_attachments_that_run_code() -> None:
    risky = _mail(attachments=(("invoice.pdf.exe", "application/octet-stream", 10),))
    assert check(risky, first_contact=False).verdict == "suspicious"
    macros = _mail(attachments=(("pay.docm", "application/octet-stream", 10),))
    assert check(macros, first_contact=False).verdict == "suspicious"
    archive = _mail(attachments=(("files.zip", "application/zip", 10),))
    assert check(archive, first_contact=False).verdict == "caution"


def test_a_reply_to_elsewhere_is_caution() -> None:
    result = check(_mail(reply_to="pay@other.example"), first_contact=False)
    assert result.verdict == "caution"


def test_spam_is_suspicious() -> None:
    assert check(_mail(labels=("SPAM",)), first_contact=False).verdict == "suspicious"


def test_the_model_can_only_raise_a_verdict() -> None:
    assert raised(Check("safe"), "") == Check("safe")
    assert raised(Check("safe"), "asks for a gift card").verdict == "caution"
    worse = raised(Check("suspicious", ("DMARC failed",)), "pretends to be a bank")
    assert worse.verdict == "suspicious"
    assert len(worse.reasons) == 2
