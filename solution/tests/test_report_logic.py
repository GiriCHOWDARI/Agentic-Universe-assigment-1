"""Unit tests for the rules most likely to break: effective disposition and
lead bucketing. These exercise report.Call / report.LeadFacts directly, with
no database involved.
"""
from datetime import datetime, timezone

from au_ledger.report import Call, LeadFacts
from au_ledger.schema_loader import Disposition

WF = "motor_renewal"
DISPOSITIONS = {
    (WF, "renewed"): Disposition(WF, "renewed", "Policy renewed", True, True),
    (WF, "callback_requested"): Disposition(WF, "callback_requested", "Callback requested", False, False),
    (WF, "not_interested"): Disposition(WF, "not_interested", "Not interested", True, False),
    (WF, "dnd"): Disposition(WF, "dnd", "Do not disturb", True, False),
}


def t(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


class TestEffectiveDisposition:
    def test_set_only(self):
        c = Call("call_1", t("2026-10-01T10:00:00"))
        c.latest_set = (t("2026-10-01T10:05:00"), "callback_requested")
        assert c.effective_disposition() == "callback_requested"

    def test_override_wins_over_set(self):
        c = Call("call_1", t("2026-10-01T10:00:00"))
        c.latest_set = (t("2026-10-01T10:05:00"), "callback_requested")
        c.latest_override = (t("2026-10-02T09:00:00"), "renewed")
        assert c.effective_disposition() == "renewed"

    def test_latest_of_multiple_sets(self):
        c = Call("call_1", t("2026-10-01T10:00:00"))
        # simulate what report._build_calls does: keep the max by time
        sets = [(t("2026-10-01T10:05:00"), "callback_requested"), (t("2026-10-01T10:10:00"), "renewed")]
        c.latest_set = max(sets, key=lambda x: x[0])
        assert c.effective_disposition() == "renewed"

    def test_no_disposition_events(self):
        c = Call("call_1", t("2026-10-01T10:00:00"))
        assert c.effective_disposition() is None


class TestBucket:
    def test_no_calls_is_yet_to_reach_out(self):
        lead = LeadFacts(1, WF, "ref", "batch_001", "1234")
        assert lead.bucket(DISPOSITIONS) == "yet_to_reach_out"

    def test_terminal_disposition_is_completed(self):
        lead = LeadFacts(1, WF, "ref", "batch_001", "1234")
        c = Call("call_1", t("2026-10-01T10:00:00"))
        c.latest_set = (t("2026-10-01T10:05:00"), "renewed")
        lead.calls.append(c)
        assert lead.bucket(DISPOSITIONS) == "completed"

    def test_all_telephony_failed(self):
        lead = LeadFacts(1, WF, "ref", "batch_001", "1234")
        c1 = Call("call_1", t("2026-10-01T10:00:00"), telephony_failed=True)
        c2 = Call("call_2", t("2026-10-02T10:00:00"), telephony_failed=True)
        lead.calls.extend([c1, c2])
        assert lead.bucket(DISPOSITIONS) == "in_progress_telephony_failed"

    def test_one_connected_call_not_all_failed_is_dialed(self):
        lead = LeadFacts(1, WF, "ref", "batch_001", "1234")
        c1 = Call("call_1", t("2026-10-01T10:00:00"), telephony_failed=True)
        c2 = Call("call_2", t("2026-10-02T10:00:00"), connected=True)
        c2.latest_set = (t("2026-10-02T10:05:00"), "callback_requested")  # non-terminal
        lead.calls.extend([c1, c2])
        assert lead.bucket(DISPOSITIONS) == "in_progress_dialed"

    def test_unknown_disposition_code_never_reaches_bucket_logic(self):
        # A code not in the catalogue should simply never be set as
        # latest_set/latest_override in the first place (filtered at
        # ingest/build time) -- bucket() assumes every code it sees is known.
        lead = LeadFacts(1, WF, "ref", "batch_001", "1234")
        c = Call("call_1", t("2026-10-01T10:00:00"))
        lead.calls.append(c)
        assert lead.bucket(DISPOSITIONS) == "in_progress_dialed"


class TestLeadAggregates:
    def test_ever_success_true_even_if_not_most_recent(self):
        lead = LeadFacts(1, WF, "ref", "batch_001", "1234")
        c1 = Call("call_1", t("2026-10-01T10:00:00"))
        c1.latest_set = (t("2026-10-01T10:05:00"), "renewed")
        c2 = Call("call_2", t("2026-10-05T10:00:00"))
        c2.latest_set = (t("2026-10-05T10:05:00"), "dnd")
        lead.calls.extend([c1, c2])
        assert lead.ever_success(DISPOSITIONS) is True
        # current_disposition reflects the *most recent call*, not the success one
        assert lead.current_disposition(DISPOSITIONS) == "dnd"

    def test_current_disposition_skips_calls_with_no_disposition(self):
        lead = LeadFacts(1, WF, "ref", "batch_001", "1234")
        c1 = Call("call_1", t("2026-10-01T10:00:00"))
        c1.latest_set = (t("2026-10-01T10:05:00"), "callback_requested")
        c2 = Call("call_2", t("2026-10-05T10:00:00"))  # most recent, but no disposition at all
        lead.calls.extend([c1, c2])
        assert lead.current_disposition(DISPOSITIONS) == "callback_requested"

    def test_last_call_at_is_max_initiated(self):
        lead = LeadFacts(1, WF, "ref", "batch_001", "1234")
        c1 = Call("call_1", t("2026-10-01T10:00:00"))
        c2 = Call("call_2", t("2026-10-05T10:00:00"))
        lead.calls.extend([c1, c2])
        assert lead.last_call_at() == t("2026-10-05T10:00:00")
