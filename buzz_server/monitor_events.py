"""Bounded incident journal for one approved webhook, independent of transport."""
from copy import deepcopy
from hashlib import sha256
import json
import re

from .errors import Error
from .monitor_signals import REASONS


SIGNALS = ("worker", "login", "version", "collector")
STATUSES = ("ok", "warning", "critical", "unknown", "unsupported")
MAX_STREAMS = 24 * 3 + 1
MAX_QUEUE = 6
MAX_DELIVERIES = 8
RETRIES = (60, 300, 900)
LIMIT = 253402300799
SAMPLE = {"agent", "signal", "status", "reason", "observed_at"}
RECORD = {"incident", "sequence", "opened_at", "event", "status", "reason", "observed_at"}


def alert(signal):
    """Missing coverage matters. Missing evidence of a login or version isn't a failure."""
    return (signal["status"] in ("warning", "critical")
            or signal["status"] == "unknown" and signal["signal"] in ("worker", "collector"))


def _require(condition):
    if not condition:
        raise Error("monitor_state", "Cannot verify webhook delivery history against the monitoring settings. "
                    "Check the private state before resetting delivery history.")


def _fields(item, fields):
    _require(isinstance(item, dict) and set(item) == fields)


def _integer(value, maximum=LIMIT):
    return type(value) is int and 0 <= value <= maximum


def _alias(value):
    return isinstance(value, str) and re.fullmatch("[a-z][a-z0-9_-]{0,31}", value)


def _key(agent, signal):
    _require(signal in SIGNALS and (agent is None if signal == "collector" else _alias(agent)))
    return (agent or "") + "/" + signal


def _pair(key):
    _require(isinstance(key, str))
    agent, _, signal = key.partition("/")
    _require(key == _key(agent or None, signal))
    return agent or None, signal


def _sample(item):
    _require(item["status"] in STATUSES and _integer(item["observed_at"])
             and isinstance(item["reason"], str) and item["reason"] in REASONS
             and re.fullmatch("[a-z][a-z0-9_]{0,47}", item["reason"]))


def _open(record):
    return record is not None and record["event"] != "recovered"


def _latest(stream):
    return stream["queue"][-1] if stream["queue"] else stream["last"]


def _keep_failure(previous, sample):
    # A reminder appearing after an expired sign-in check ages out says
    # nothing about whether the operator restored access.
    return (previous is not None and previous["status"] == "critical" and sample["signal"] == "login"
            and sample["reason"] in ("login_due", "login_past"))


def _defer(stream, sample, change):
    # All six delivery slots are committed. Keep the latest conclusive
    # observation separately until a slot opens. A missing check can't erase it.
    held = stream["deferred"]
    if ((not alert(sample) and sample["status"] != "ok") or _keep_failure(held, sample)
            or _keep_failure(_latest(stream), sample)):
        return
    if change is None:
        stream["deferred"] = None
    elif not held or any(held[k] != change[k] for k in ("status", "reason")):
        stream["deferred"] = {k: change[k] for k in ("status", "reason", "observed_at")}


def _transition(previous, sample):
    """Only a conclusive healthy observation closes an incident."""
    if _keep_failure(previous, sample):
        return None
    if alert(sample):
        if _open(previous) and all(previous[k] == sample[k] for k in ("status", "reason")):
            return None
        event = "changed" if _open(previous) else "opened"
    elif sample["status"] == "ok" and _open(previous):
        event = "recovered"
    else:
        return None
    sequence = previous["sequence"] + 1 if previous else 1
    _require(sequence <= 2147483647)
    return {"event": event, "sequence": sequence,
            "incident": sequence if event == "opened" else previous["incident"],
            "opened_at": sample["observed_at"] if event == "opened" else previous["opened_at"],
            "status": sample["status"], "reason": sample["reason"], "observed_at": sample["observed_at"]}


def _record(item, signal):
    _fields(item, RECORD)
    _sample(item)
    _require(item["event"] in ("opened", "changed", "recovered")
             and _integer(item["incident"]) and _integer(item["sequence"], 2147483647)
             and 1 <= item["incident"] <= item["sequence"]
             and _integer(item["opened_at"]) and item["opened_at"] <= item["observed_at"]
             and (item["event"] == "opened") == (item["incident"] == item["sequence"])
             and (item["event"] != "opened" or item["opened_at"] == item["observed_at"])
             and (alert({**item, "signal": signal}) if _open(item) else item["status"] == "ok"))


def _validate(state):
    if state == {}:
        return
    _fields(state, {"version", "host", "streams"})
    _require(type(state["version"]) is int and state["version"] == 1 and _alias(state["host"])
             and isinstance(state["streams"], dict) and len(state["streams"]) <= MAX_STREAMS)
    for key, stream in state["streams"].items():
        _, signal = _pair(key)
        _fields(stream, {"last", "queue", "failures", "retry_at", "seen", "exhausted", "deferred"})
        queue, previous = stream["queue"], stream["last"]
        _require(isinstance(queue, list) and len(queue) <= MAX_QUEUE and (queue or previous is not None)
                 and _integer(stream["failures"], len(RETRIES)) and _integer(stream["retry_at"])
                 and bool(stream["failures"]) == bool(stream["retry_at"])
                 and (queue or not stream["failures"]) and _integer(stream["seen"])
                 and type(stream["exhausted"]) is bool)
        if previous is not None:
            _record(previous, signal)
        for item in queue:
            _record(item, signal)
            _require((previous is None or item["observed_at"] >= previous["observed_at"])
                     and _transition(previous, {**item, "signal": signal}) == item)
            previous = item
        _require(previous["observed_at"] <= stream["seen"] and (not stream["exhausted"] or stream["last"] is not None))
        held = stream["deferred"]
        if held is not None:
            _fields(held, {"status", "reason", "observed_at"})
            _sample(held)
            _require(len(queue) == MAX_QUEUE and previous["observed_at"] <= held["observed_at"] <= stream["seen"]
                     and _transition(previous, {**held, "signal": signal}) is not None)


def _id(*parts):
    return sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()[:32]


def _payload(host, agent, signal, record):
    # Project fixed fields only. Neither a serialized request nor its IDs come
    # from disk. A new incident in the same second has a distinct sequence.
    incident = _id(host, agent, signal, record["opened_at"], record["incident"])
    event = _id(incident, record["sequence"], record["event"], record["status"], record["reason"], record["observed_at"])
    return {"schema_version": 1, "event": record["event"], "incident_id": incident, "event_id": event,
            "host": host, "agent": agent, "signal": signal, "status": record["status"],
            "reason": record["reason"], "observed_at": record["observed_at"]}


def _ahead(stream, now):
    # A retry can legitimately be in the future. Only its attempt time
    # (the scheduled retry minus the backoff) is evidence of clock skew.
    return (stream["seen"] > now or
            stream["failures"] > 0 and stream["retry_at"] - RETRIES[stream["failures"] - 1] > now)


def clock_regressed(state, now):
    _validate(state)
    return any(_ahead(stream, now) for stream in state.get("streams", {}).values())


def plan(host, signals, previous, now, *, webhook=True):
    """Return a new journal and the oldest due front event for up to eight streams."""
    _require(_alias(host) and _integer(now) and type(webhook) is bool
             and isinstance(signals, list) and len(signals) <= MAX_STREAMS)
    _validate(previous)
    samples = {}
    for item in signals:
        _fields(item, SAMPLE)
        _sample(item)
        key = _key(item["agent"], item["signal"])
        _require(key not in samples and item["observed_at"] <= now)
        samples[key] = item
    # Every pass supplies the approved set, even for missing agents. Never
    # release an old alias to a changed destination or accept one from disk.
    _require(len({s["agent"] for s in signals if s["agent"] is not None}) <= 24)
    _require(not previous or previous["host"] == host and previous["streams"].keys() <= samples.keys())
    state = deepcopy(previous) if previous else {"version": 1, "host": host, "streams": {}}
    due = []
    for key, sample in samples.items():
        if key not in state["streams"] and not alert(sample):
            continue
        stream = state["streams"].setdefault(key, {"last": None, "queue": [], "seen": 0, "exhausted": False,
                                                   "failures": 0, "retry_at": 0, "deferred": None})
        queue = stream["queue"]
        _require(webhook or not queue)
        if _ahead(stream, now):
            # Preserve this stream's ordering, retry schedule and IDs. Other
            # streams, including new failures, can still make progress.
            continue
        if sample["observed_at"] >= stream["seen"]:
            stream["seen"] = sample["observed_at"]
            change = _transition(_latest(stream), sample)
            if len(queue) == MAX_QUEUE:
                _defer(stream, sample, change)
            elif change and not webhook:
                stream["last"] = change
            elif change:
                queue.append(change)
        if queue and stream["retry_at"] <= now:
            due.append((stream["retry_at"] or queue[0]["observed_at"], key))
    events = [_payload(host, samples[key]["agent"], samples[key]["signal"], state["streams"][key]["queue"][0])
              for _, key in sorted(due)[:MAX_DELIVERIES]]
    return state, events


def settle(state, event, success, now):
    """A timeout may mean the receiver accepted the request. Retain its exact ID."""
    _validate(state)
    _require(state and isinstance(event, dict) and type(success) is bool and _integer(now))
    key = _key(event.get("agent"), event.get("signal"))
    stream = state["streams"].get(key)
    _require(stream and stream["queue"] and stream["retry_at"] <= now
             and type(event.get("schema_version")) is int and _integer(event.get("observed_at"))
             and event == _payload(state["host"], *_pair(key), stream["queue"][0]))
    failures = stream["failures"]
    if not success and failures < len(RETRIES):
        stream.update(failures=failures + 1, retry_at=min(now + RETRIES[failures], LIMIT))
    else:
        # Exhaustion releases the next transition. Keep the failure visible
        # until a later event for this stream actually reaches the receiver.
        stream.update(last=stream["queue"].pop(0), exhausted=not success, failures=0, retry_at=0)
        if stream["deferred"]:
            sample = {**stream["deferred"], "signal": event["signal"]}
            stream["queue"].append(_transition(_latest(stream), sample))
            stream["deferred"] = None


def unresolved(state):
    """Open conditions in the latest evidence, independent of delivery progress."""
    _validate(state)
    active = []
    for key, stream in state.get("streams", {}).items():
        held = stream["deferred"]
        if (held["status"] != "ok" if held else _open(_latest(stream))):
            active.append(_pair(key))
    return sorted(active, key=lambda pair: (pair[0] or "", pair[1]))


def summary(state):
    active = unresolved(state)
    streams = state.get("streams", {}).values()
    return {"open": len(active), "pending": sum(len(s["queue"]) for s in streams),
            "exhausted": sum(s["exhausted"] for s in streams), "deferred": sum(s["deferred"] is not None for s in streams)}
