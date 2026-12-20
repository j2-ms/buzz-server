"""Synthetic clock and persisted observations only. No network or systemd."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from buzz_server import monitor_events as events
from buzz_server.errors import Error


HOST = "workshop"


def sample(status="critical", reason="unexpected_stop", *, signal="worker", agent="helper", at=1000):
    return {"agent": agent, "signal": signal, "status": status, "reason": reason, "observed_at": at}


def tick(state, item, now=None):
    return events.plan(HOST, [item], state, item["observed_at"] if now is None else now)


class EventTests(unittest.TestCase):
    def test_clock_regression_preserves_retry_and_incident_while_other_streams_progress(self):
        state, (first,) = tick({}, sample(at=5000))
        events.settle(state, first, False, 5002)
        for now in (5001, 4970, 1400):
            self.assertTrue(events.clock_regressed(state, now))
            before = deepcopy(state)
            state, due = tick(state, sample("ok", "worker_ready", at=now))
            self.assertEqual((state, due), (before, []))
        state, (other,) = events.plan(HOST, [sample("ok", "worker_ready", at=1410),
                                            sample(agent="second", at=1410)], state, 1410)
        self.assertEqual(other["agent"], "second")
        events.settle(state, other, True, 1410)
        self.assertFalse(events.clock_regressed(state, 5002))
        healthy = [sample("ok", "worker_ready", at=5062), sample(agent="second", at=5062)]
        state, (retry,) = events.plan(HOST, healthy, state, 5062)
        self.assertEqual(retry, first)
        events.settle(state, retry, True, 5062)
        state, (recovery,) = events.plan(HOST, healthy, state, 5063)
        self.assertEqual((recovery["incident_id"], recovery["event"]), (first["incident_id"], "recovered"))

    def test_quiet_then_open_material_change_recovery_and_same_second_recurrence(self):
        healthy = sample("ok", "worker_ready")
        state, due = tick({}, healthy)
        self.assertEqual(due, [])
        self.assertEqual(events.summary(state), {"open": 0, "pending": 0, "exhausted": 0, "deferred": 0})
        transitions = [
            ("opened", sample("warning", "readiness_unknown")),
            ("changed", sample("warning", "autostart")),
            ("changed", sample()),
            ("recovered", healthy),
            ("opened", sample()),
        ]
        history = []
        for kind, item in transitions:
            state, (event,) = tick(state, item)
            self.assertEqual(set(event), set(item) | {"schema_version", "event", "host", "incident_id", "event_id"})
            self.assertEqual(event, {**event, **item, "schema_version": 1, "event": kind, "host": HOST})
            for key in ("incident_id", "event_id"):
                self.assertRegex(event[key], r"^[a-f0-9]{32}$")
            events.settle(state, event, True, 1000)
            history.append(event)
            state, due = tick(state, item)
            self.assertEqual(due, [])
        self.assertEqual(len({e["event_id"] for e in history}), 5)
        self.assertEqual(len({e["incident_id"] for e in history[:-1]}), 1)
        self.assertNotEqual(history[0]["incident_id"], history[-1]["incident_id"])
        state, due = tick(state, sample(at=1111))
        self.assertEqual(due, [])
        self.assertEqual(events.unresolved(state), [("helper", "worker")])

    def test_coverage_opens_but_missing_login_or_version_never_recovers(self):
        missing = [sample("unknown", "coverage_missing", signal="collector", agent=None),
                   sample("unknown", "agent_missing"),
                   sample("unknown", "login_unknown", signal="login"),
                   sample("unsupported", "version_unsupported", signal="version")]
        state, due = events.plan(HOST, missing, {}, 1000)
        self.assertEqual([events.alert(item) for item in missing], [True, True, False, False])
        self.assertEqual([(e["agent"], e["signal"]) for e in due], [(None, "collector"), ("helper", "worker")])
        self.assertEqual(events.unresolved(state), [(None, "collector"), ("helper", "worker")])
        for signal, failure, success in (("login", "login_expired", "login_verified"),
                                          ("version", "version_drift", "version_current")):
            state, (first,) = tick({}, sample("warning", failure, signal=signal))
            events.settle(state, first, True, 1000)
            for status in ("unknown", "unsupported"):
                state, due = tick(state, sample(status, signal + "_" + status, signal=signal, at=1100))
                self.assertEqual(due, [])
                self.assertEqual(events.unresolved(state), [("helper", signal)])
            state, due = tick(state, sample("ok", success, signal=signal, at=1050), now=1100)
            self.assertEqual(due, [])
            state, (end,) = tick(state, sample("ok", success, signal=signal, at=1110))
            self.assertEqual(end["incident_id"], first["incident_id"])
            self.assertEqual(end["event"], "recovered")
            self.assertEqual(events.unresolved(state), [])

    def test_kuma_only_tracks_unresolved_without_a_backlog(self):
        state = {}
        for status, reason, count in (("critical", "login_expired", 1), ("unknown", "login_stale", 1),
                                      ("ok", "login_verified", 0)):
            state, due = events.plan(HOST, [sample(status, reason, signal="login")], state, 1000, webhook=False)
            self.assertEqual(due, [])
            self.assertEqual(events.summary(state), {"open": count, "pending": 0, "exhausted": 0, "deferred": 0})
        pending, _ = tick({}, sample())
        with self.assertRaises(Error):
            events.plan(HOST, [sample()], pending, 1000, webhook=False)

    def test_login_failure_cannot_be_downgraded_by_a_reminder(self):
        for failure in ("authorization_failed", "login_expired"):
            state, (first,) = tick({}, sample("critical", failure, signal="login"))
            events.settle(state, first, True, 1000)
            for reminder in ("login_due", "login_past"):
                state, due = tick(state, sample("warning", reminder, signal="login", at=3000))
                self.assertEqual(due, [])
            self.assertEqual(events.unresolved(state), [("helper", "login")])
            state, (end,) = tick(state, sample("ok", "login_verified", signal="login", at=3001))
            self.assertEqual(end["event"], "recovered")
            self.assertEqual(first["incident_id"], end["incident_id"])

    def test_interruption_replays_identical_payload_and_queued_transitions_cannot_overtake(self):
        state, (first,) = tick({}, sample())
        saved = json.loads(json.dumps(state))
        state, due = tick(saved, sample(at=1001))
        self.assertEqual(due, [first])
        events.settle(state, first, False, 1001)
        self.assertEqual(tick(saved, sample())[1], [first])  # plan did not mutate its input
        for item in (sample("critical", "worker_failed", at=1002), sample("ok", "worker_ready", at=1003),
                     sample(at=1004)):
            state, due = tick(state, item)
            self.assertEqual(due, [])
        self.assertEqual(events.summary(state)["pending"], 4)
        for i, kind in enumerate(("opened", "changed", "recovered", "opened")):
            state, (event,) = tick(json.loads(json.dumps(state)), sample(at=1061))
            self.assertEqual((event["event"], event["observed_at"]), (kind, (1000, 1002, 1003, 1004)[i]))
            if i == 0:
                self.assertEqual(event, first)
            else:
                with self.assertRaises(Error):
                    events.settle(state, first, True, 1061)
            events.settle(state, event, True, 1061)
        self.assertEqual(events.summary(state)["pending"], 0)

    def test_bounded_backoff_survives_restart_and_exhaustion_is_visible(self):
        state, (first,) = tick({}, sample())
        now = 1000
        for delay in (60, 300, 900):
            events.settle(state, first, False, now)
            state, due = tick(json.loads(json.dumps(state)), sample(at=now + delay - 1))
            self.assertEqual(due, [])
            now += delay
            state, due = tick(state, sample(at=now))
            self.assertEqual(due, [first])
        events.settle(state, first, False, now)
        state, due = tick(state, sample(at=now + 100000))
        self.assertEqual(due, [])
        self.assertEqual(events.summary(state), {"open": 1, "pending": 0, "exhausted": 1, "deferred": 0})
        state, (recovered,) = tick(state, sample("ok", "worker_ready", at=now + 100001))
        self.assertEqual(recovered["event"], "recovered")
        events.settle(state, recovered, True, now + 100001)
        self.assertEqual(events.summary(state)["exhausted"], 0)

    def test_full_queue_retains_head_and_rechecks_latest_evidence_when_space_returns(self):
        state = {}
        for n in range(events.MAX_QUEUE + 1):
            item = sample(at=1000 + n) if n % 2 == 0 else sample("ok", "worker_ready", at=1000 + n)
            state, (head,) = tick(state, item)
            self.assertEqual(head["observed_at"], 1000)
        self.assertEqual(events.summary(state)["deferred"], 1)
        self.assertEqual(events.summary(state)["pending"], events.MAX_QUEUE)
        events.settle(state, head, True, 1100)
        state, (next_event,) = tick(state, item, now=1100)
        self.assertEqual(next_event["observed_at"], 1001)
        self.assertEqual(events.summary(state)["deferred"], 0)
        self.assertEqual(events.summary(state)["pending"], events.MAX_QUEUE)

    def test_inconclusive_checks_cannot_erase_deferred_failure(self):
        state = {}
        for n in range(events.MAX_QUEUE):
            status, reason = ("ok", "login_verified") if n % 2 else ("warning", "login_due")
            state, _ = tick(state, sample(status, reason, signal="login", at=1000 + n))
        for status, reason in (("critical", "login_expired"), ("unknown", "login_stale"), ("warning", "login_due")):
            state, (head,) = tick(state, sample(status, reason, signal="login", at=1100))
            self.assertEqual(events.summary(state)["deferred"], 1)
            self.assertEqual(events.unresolved(state), [("helper", "login")])
        for n in range(events.MAX_QUEUE):
            events.settle(state, head, True, 1100)
            state, (head,) = tick(state, sample("unknown", "login_stale", signal="login", at=1100))
        self.assertEqual(head["reason"], "login_expired")
        self.assertEqual(events.summary(state)["deferred"], 0)

    def test_every_stream_is_bounded_and_gets_a_turn_under_the_private_file_limit(self):
        aliases = ["agent_{}".format(n).ljust(32, "_") for n in range(24)]
        when = events.LIMIT - 1000
        reason = "x" * 48
        items = [sample("critical", reason, agent=None, signal="collector", at=when)]
        items.extend(sample("critical", reason, agent=alias, signal=key, at=when)
                     for alias in aliases for key in ("worker", "login", "version"))
        state, sent = {}, set()
        with patch.dict(events.REASONS, {reason: "Synthetic fixed code"}):
            for _ in range(10):
                state, due = events.plan(HOST, items, state, when)
                self.assertLessEqual(len(due), 8)
                for event in due:
                    events.settle(state, event, True, when)
                    sent.add(event["event_id"])
            self.assertEqual(len(sent), 73)
            for stream in state["streams"].values():
                stream["last"].update(sequence=2147483600, incident=2147483600)
            for n in range(events.MAX_QUEUE):
                for item in items:
                    item["status"] = "critical" if n % 2 else "warning"
                state, due = events.plan(HOST, items, state, when)
            self.assertEqual(events.summary(state)["pending"], 73 * events.MAX_QUEUE)
            self.assertLess(len(json.dumps(state).encode()), 120 * 1024)
            for item in items:
                item["status"] = "warning"
            state, _ = events.plan(HOST, items, state, when)
            self.assertEqual(events.summary(state)["deferred"], 73)
            self.assertLess(len(json.dumps(state).encode()), 128 * 1024)

    def test_corrupt_state_cannot_supply_aliases_messages_or_request_fields(self):
        state, (event,) = tick({}, sample())
        cases = [{"reason": "PRIVATE"}, {"status": "PRIVATE"}, {"event": "PRIVATE"},
                 {"observed_at": True}, {"incident": 3}, {"headers": "PRIVATE"}, {"sequence": -2}]
        for fields in cases:
            corrupt = deepcopy(state)
            corrupt["streams"]["helper/worker"]["queue"][0].update(fields)
            with self.subTest(field=list(fields)), self.assertRaises(Error) as err:
                tick(corrupt, sample())
            self.assertNotIn("PRIVATE", str(err.exception))
        for bad in (None, [], {"version": True}, {**state, "host": "other"},
                    {**state, "streams": {"other/worker": state["streams"]["helper/worker"]}}):
            with self.assertRaises(Error):
                tick(bad, sample())
        for change in ({"agent": "PRIVATE\n"}, {"signal": []}, {"reason": "PRIVATE"},
                       {"observed_at": 1001}, {"status": "PRIVATE"}, {"error": "PRIVATE"}):
            with self.assertRaises(Error):
                tick({}, {**sample(), **change}, now=1000)
        with self.assertRaises(Error):
            events.settle(state, {**event, "event_id": "0" * 32}, True, 1000)
        self.assertEqual(events.summary(state)["pending"], 1)
