"""A Gmail message as plain data (ADR-0064): text only, links as text, attachments as names."""

from __future__ import annotations

from syrion_runtime.mail.parse import auth_results, host_of, html_text, parse
from tests.mail.conftest import raw_message


def test_a_plain_message() -> None:
    mail = parse(raw_message("a1", text="See https://example.com/menu, then reply."))
    assert mail is not None
    assert (mail.sender_name, mail.sender_address, mail.sender_domain) == (
        "Ana Cruz",
        "ana@example.com",
        "example.com",
    )
    assert mail.subject == "Lunch on Friday?"
    assert "then reply" in mail.text
    assert [link.url for link in mail.links] == ["https://example.com/menu"]
    assert mail.auth == {"spf": "pass", "dkim": "pass", "dmarc": "pass"}


def test_drafts_sent_mail_and_chats_are_skipped() -> None:
    for label in ("DRAFT", "SENT", "CHAT"):
        assert parse(raw_message("a1", labels=(label,))) is None
    assert parse({"id": "a1"}) is None


def test_html_becomes_text_and_its_links_show_where_they_go() -> None:
    html = (
        "<html><head><title>x</title><style>p{}</style></head><body>"
        "<script>alert(1)</script><p>Your account is locked.</p>"
        '<a href="https://evil.example/login">https://paypal.com</a></body></html>'
    )
    mail = parse(raw_message("a1", html=html))
    assert mail is not None
    assert "alert" not in mail.text
    assert "p{}" not in mail.text
    assert "Your account is locked." in mail.text
    assert [(link.text, link.url) for link in mail.links] == [
        ("https://paypal.com", "https://evil.example/login")
    ]
    text, links = html_text("<p>a</p><p>b</p>")
    assert text.split() == ["a", "b"]
    assert links == []


def test_attachments_are_names_types_and_sizes_only() -> None:
    mail = parse(raw_message("a1", attachments=(("invoice.pdf", "application/pdf", 2048),)))
    assert mail is not None
    assert [(a.name, a.mime, a.size) for a in mail.attachments] == [
        ("invoice.pdf", "application/pdf", 2048)
    ]


def test_control_characters_and_long_text_are_cut() -> None:
    mail = parse(raw_message("a1", subject="Hi\u202e\x00 there", text="x" * 50_000))
    assert mail is not None
    assert "\u202e" not in mail.subject
    assert "\x00" not in mail.subject
    assert len(mail.text) <= 20_000


def test_the_first_arc_result_wins_over_a_forwarders_own() -> None:
    headers = [
        ("arc-authentication-results", "i=2; mx.google.com; spf=pass; dkim=pass; dmarc=pass"),
        ("arc-authentication-results", "i=1; mx.google.com; spf=fail; dkim=none; dmarc=fail"),
        ("authentication-results", "mx.google.com; spf=pass; dkim=pass; dmarc=pass"),
    ]
    assert auth_results(headers) == {"spf": "fail", "dkim": "none", "dmarc": "fail"}


def test_host_of() -> None:
    assert host_of("https://Login.Example.com:8443/a?b") == "login.example.com"
    assert host_of("www.example.com/x") == "www.example.com"
    assert host_of("not a link") == ""
