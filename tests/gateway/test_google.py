"""The agency loop's plumbing: sends thread correctly, threads he started are
watched for replies (once each), and the first email to someone needs his tap."""

import asyncio
import base64

import pytest
from fastapi.testclient import TestClient

from gateway import app as app_mod
from gateway import google
from gateway.config import settings
from gateway.state import store


@pytest.fixture(autouse=True)
def gmail(tmp_path, monkeypatch):
    import gateway.state as state_mod
    monkeypatch.setattr(state_mod, "_store", None)
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "t.db"))
    calls, inbox = [], []

    async def fake(method, url, **kw):
        calls.append((method, url, kw))
        if url.endswith("/messages/send"):
            return {"ok": True, "id": "m1", "threadId": kw["json"].get("threadId", "t1")}
        if url.endswith("/threads/t1"):
            return {"ok": True, "messages": [{"payload": {"headers": [
                {"name": "Message-ID", "value": "<abc@mail>"}, {"name": "Subject", "value": "Demo for you"}]}}]}
        if url.endswith("/messages") and method == "GET":
            return {"ok": True, "messages": inbox}
        return {"ok": True, "threadId": "t1", "snippet": "sounds good",
                "payload": {"headers": [{"name": "From", "value": "lead@example.com"},
                                        {"name": "Subject", "value": "Re: Demo for you"}]}}

    monkeypatch.setattr(google, "_call", fake)
    return calls, inbox


def run(c):
    return asyncio.run(c)


def test_send_then_a_reply_is_reported_once(gmail):
    calls, inbox = gmail
    out = run(google.gmail_send({"to": "lead@example.com", "subject": "Demo for you", "body": "Hi"}))
    assert out["ok"] and out["thread_id"] == "t1"
    inbox += [{"id": "r1", "threadId": "t1"}, {"id": "x", "threadId": "someone-else"}]
    [reply] = run(google.new_replies())
    assert reply["from"] == "lead@example.com" and reply["snippet"] == "sounds good"
    assert run(google.new_replies()) == []  # told once


def test_a_follow_up_threads_onto_the_last_message(gmail):
    calls, _ = gmail
    run(google.gmail_send({"to": "lead@example.com", "body": "Following up", "thread_id": "t1"}))
    sent = calls[-1][2]["json"]
    raw = base64.urlsafe_b64decode(sent["raw"]).decode()
    assert sent["threadId"] == "t1" and "In-Reply-To: <abc@mail>" in raw and "Subject: Re: Demo for you" in raw


def test_first_email_needs_his_tap_but_a_follow_up_doesnt(gmail, monkeypatch):
    asked = []

    async def approval(request_id, title, detail, wait):
        text = f"{title}\n{detail}"
        asked.append(text)
        return "deny"

    monkeypatch.setattr(app_mod.approvals, "ask", approval)
    monkeypatch.setattr(settings, "brain_token", "b")
    client = TestClient(app_mod.app)
    new = client.post("/tools/gmail/send", json={"to": "a@b.in", "subject": "Hi", "body": "x"},
                      headers={"X-Mimir-Token": "b"}).json()
    assert new["ok"] is False and len(asked) == 1
    follow = client.post("/tools/gmail/send", json={"to": "a@b.in", "body": "x", "thread_id": "t1"},
                         headers={"X-Mimir-Token": "b"}).json()
    assert follow["ok"] is True and len(asked) == 1


def test_sheet_urls_work_as_ids():
    assert google._sheet_id("https://docs.google.com/spreadsheets/d/1AbC_d-9/edit#gid=0") == "1AbC_d-9"


def test_follow_ups_are_due_after_three_quiet_days(gmail):
    import time as _t
    run(google.gmail_send({"to": "lead@example.com", "subject": "Demo", "body": "Hi"}))
    now = _t.time()
    assert google.follow_ups_due(now) == []
    later = now + 4 * 86400
    assert [d["to"] for d in google.follow_ups_due(later)] == ["lead@example.com"]
    threads = store().get(google._OUTREACH)
    threads["t1"]["replied"] = later - 10  # they wrote back
    store().put(google._OUTREACH, threads)
    assert google.follow_ups_due(later) == []
