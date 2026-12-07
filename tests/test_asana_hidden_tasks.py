"""A lead whose stored Asana task is HIDDEN from the sync token (Asana
answers 403 "no access") must be reported in the summary and left exactly
as it is: no Sheet write, no new task, nothing removed, not an error."""

import os
import sys

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import outreach  # noqa: E402

HIDDEN_GID = "1220504719550100"
VISIBLE_GID = "5550001"


def _response(status):
    """A REAL requests.Response, so raise_for_status() builds the same
    HTTPError (with .response) that production sees."""
    resp = requests.Response()
    resp.status_code = status
    resp._content = b'{"data": {}}'
    resp.url = "https://app.asana.com/api/1.0/x"
    return resp


class _Json:
    """Wraps a dict as a 200 response."""
    def __init__(self, data):
        self._data = data
        self.status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


class Sheets:
    def __init__(self, leads):
        self.leads = leads
        self.writes = []

    def get_all_leads(self):
        return [dict(lead) for lead in self.leads]

    def update_lead_fields(self, row, fields):
        self.writes.append((row, dict(fields)))


def _lead(row, email, gid, **extra):
    lead = {"_row": row, "Email": email, "AsanaTaskGID": gid, "FirstName": "A", "LastName": "B",
            "Status": "Active", "LastSyncedAsanaStage": "Outreach Sent", "IntroSentAt": "2026-11-16 16:42:44"}
    lead.update(extra)
    return lead


def _install(monkeypatch, forbid_on, forbid_status=403):
    """forbid_on(method, url) -> True makes that call answer forbid_status."""
    calls = []

    def fake(method, url, headers=None, timeout=None, json=None):
        calls.append((method, url))
        if forbid_on(method, url):
            return _response(forbid_status)
        if method == "GET" and url.endswith("/workspaces"):
            return _Json({"data": [{"name": "W", "gid": "w1"}]})
        if method == "GET" and "/projects?" in url:
            return _Json({"data": [{"name": "Creator Outreach", "gid": "proj_1"}]})
        if method == "GET" and "/projects/proj_1?" in url:
            return _Json({"data": {"sections": [{"name": "Outreach Sent", "gid": "s_out"},
                                                 {"name": "Rights Secured", "gid": "s_rs"}],
                                    "custom_field_settings": []}})
        if method == "GET" and "/tasks/" in url and "opt_fields=memberships" in url:
            return _Json({"data": {"memberships": [{"project": {"gid": "proj_1"},
                                                     "section": {"name": "Outreach Sent"}}]}})
        if method in ("PUT", "POST"):
            return _Json({"data": {"gid": "new_gid"}})
        raise AssertionError(f"unexpected call {method} {url}")

    monkeypatch.setattr(outreach.requests, "request", fake)
    return calls


CFG = {"asana": {"enabled": True, "project_name": "Creator Outreach"}}


def test_forbidden_task_is_reported_hidden_not_an_error_and_others_still_sync(monkeypatch):
    calls = _install(monkeypatch, lambda m, u: m == "GET" and f"/tasks/{HIDDEN_GID}" in u)
    sheets = Sheets([_lead(2, "preacherpugh33@yahoo.com", HIDDEN_GID), _lead(3, "ok@x.com", VISIBLE_GID)])

    result = outreach.sync_campaign_to_asana(sheets, CFG, api_key="k")

    assert result["hidden"] == [{"email": "preacherpugh33@yahoo.com", "task_gid": HIDDEN_GID}]
    assert result["errors"] == []
    assert result["updated"] == 1 and result["created"] == 0
    # nothing was written for the hidden lead, in the Sheet or in Asana
    assert all(row != 2 for row, _ in sheets.writes)
    assert not any(HIDDEN_GID in u for m, u in calls if m in ("PUT", "POST"))
    # and no replacement task was created (that would duplicate it)
    assert not any(m == "POST" and u.endswith("/tasks") for m, u in calls)


def test_forbidden_on_a_later_write_call_is_also_hidden(monkeypatch):
    _install(monkeypatch, lambda m, u: m == "PUT" and f"/tasks/{HIDDEN_GID}" in u)
    sheets = Sheets([_lead(2, "h@x.com", HIDDEN_GID)])
    result = outreach.sync_campaign_to_asana(sheets, CFG, api_key="k")
    assert result["hidden"] == [{"email": "h@x.com", "task_gid": HIDDEN_GID}]
    assert result["errors"] == [] and result["updated"] == 0
    assert sheets.writes == []


def test_other_http_errors_are_still_real_errors(monkeypatch):
    _install(monkeypatch, lambda m, u: m == "GET" and f"/tasks/{HIDDEN_GID}" in u, forbid_status=401)
    sheets = Sheets([_lead(2, "h@x.com", HIDDEN_GID)])
    result = outreach.sync_campaign_to_asana(sheets, CFG, api_key="k")
    assert result["hidden"] == []
    assert len(result["errors"]) == 1 and result["errors"][0]["email"] == "h@x.com"


def test_forbidden_while_creating_for_a_lead_with_no_task_is_a_real_error(monkeypatch):
    _install(monkeypatch, lambda m, u: m == "POST" and u.endswith("/tasks"))
    sheets = Sheets([_lead(2, "new@x.com", "")])
    result = outreach.sync_campaign_to_asana(sheets, CFG, api_key="k")
    assert result["hidden"] == []
    assert len(result["errors"]) == 1


def test_disabled_result_has_empty_hidden():
    result = outreach.sync_campaign_to_asana(Sheets([]), {"asana": {"enabled": False}}, api_key="k")
    assert result["hidden"] == []


def test_summary_lines_name_the_lead_and_say_nothing_was_removed():
    lines = outreach.format_hidden_asana_lines("X (Asana): ", [{"email": "h@x.com", "task_gid": HIDDEN_GID}])
    text = "\n".join(lines)
    assert "1 task(s) hidden" in text and "h@x.com" in text and HIDDEN_GID in text
    assert "nothing was changed or removed" in text
    assert outreach.format_hidden_asana_lines("X: ", []) == []


@pytest.mark.parametrize("status,expected", [(403, True), (401, False), (404, False), (500, False)])
def test_is_asana_forbidden_only_for_403(status, expected):
    try:
        _response(status).raise_for_status()
    except requests.exceptions.HTTPError as exc:
        assert outreach._is_asana_forbidden(exc) is expected
    else:
        pytest.fail("expected HTTPError")
    assert outreach._is_asana_forbidden(RuntimeError("x")) is False
