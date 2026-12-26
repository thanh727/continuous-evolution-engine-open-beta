"""Deterministic end-to-end fixture and synthetic performance measurements."""

from datetime import datetime, time, timedelta
import json
from pathlib import Path
import resource
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns, process_time_ns

from cee.capability import STAGES, history
from cee.intake import drain_signed, enroll_spool, receive
from cee.learning import guidance, process
from cee.registry import Registry
from cee.service import ZONE, daily, health, tick
from cee.store import encode, now
from cee.trust import enroll, sign

SCOPE = dict(workspace="synthetic", package="fixture", skill="units", version="1", source_digest="a" * 64)


def require(condition, step):
    if not condition:
        raise RuntimeError("acceptance failed at " + step)


def sample(root):
    registry = Registry(root / "state")
    started = process_time_ns()
    measures = {}
    keys = {}

    def measured(name, fn, *args, **kwargs):
        before = perf_counter_ns()
        result = fn(*args, **kwargs)
        measures[name] = round((perf_counter_ns() - before) / 1000, 2)
        return result

    def db_count(query):
        with registry.connection() as db:
            return db.execute(query).fetchone()[0]

    def deliver(actor, kind, evidence, payload):
        return dict(schema="cee.evidence.v2", actor=actor, id=evidence, kind=kind, scope=SCOPE,
                    basis="controlled", at=now(), payload=payload)

    def submit(actor, kind, name, payload):
        obj = deliver(actor, kind, name, payload)
        return receive(registry, obj, sign(obj, keys[actor]), keys[actor])

    def lookup(family="convert", facts=None):
        return guidance(registry, SCOPE, task_family=family, environment="fixture",
                        facts=["mixed_units"] if facts is None else facts, basis="controlled")["guidance"]

    def task(value, unit, advice):
        if unit == "mm" and any(entry["guidance"] == "convert_mm_to_cm" for entry in advice):
            return value / 10
        return value

    baseline_bytes = registry.database.stat().st_size
    for number, (actor, role) in enumerate((("producer", "observer"), ("reviewer", "reviewer"), ("owner", "owner")), 1):
        key = root / actor
        key.touch(mode=0o600)
        key.write_bytes(bytes([number]) * 32)
        keys[actor] = key
        enroll(registry, actor, role, SCOPE, ["controlled"], key)

    require(task(20, "mm", lookup()) == 20, "reproduce unconverted measurement")
    proposal = dict(topic="unit_conversion", category="failure_pattern", finding="mixed_units_unchanged",
                    guidance="convert_mm_to_cm", authority="fixture-assertion",
                    applicability=dict(task_family="convert", environment="fixture", requires=["mixed_units"]))
    envelope = deliver("producer", "candidate", "controlled-failure", proposal)
    line = (encode({"envelope": envelope, "signature": sign(envelope, keys["producer"])}) + "\n").encode()
    spool = root / "evidence.ndjson"
    spool.touch(mode=0o600)
    spool.write_bytes(line)
    enroll_spool(registry, "fixture", spool, "producer", SCOPE, scheduled_key=keys["producer"])
    received = measured("intake_us", drain_signed, registry, "fixture", keys["producer"])
    require(received["position"] == len(line) and received["recorded"] == 1, "first intake checkpoint")
    require(db_count("SELECT count(*) FROM lessons") == 0, "independent intake cursor")
    require(measured("learning_processing_us", process, registry)["outcomes"] == {"candidate": 1}, "new lesson")
    require(not lookup(), "unreviewed lesson withheld")
    with registry.connection() as db:
        lesson = db.execute("SELECT id FROM lessons").fetchone()[0]
    mark = perf_counter_ns()
    submit("reviewer", "validate", "controlled-review", dict(lesson=lesson, revision=1, reference="matched-fixture"))
    require(process(registry)["outcomes"] == {"validated": 1}, "independent role validation")
    advice = measured("scoped_retrieval_us", lookup)
    measures["learning_to_guidance_us"] = round((perf_counter_ns() - mark) / 1000, 2)
    require(task(20, "mm", advice) == 2, "guided task correct")
    require(not lookup("other") and not lookup(facts=[]), "applicability")
    require(task(2, "cm", lookup("other")) == 2, "distinct case unaffected")
    require(not guidance(registry, SCOPE, task_family="convert", environment="fixture",
                         facts=["mixed_units"])["guidance"], "production cohort isolated")
    with spool.open("ab") as stream:
        stream.write(line)
    replay = measured("duplicate_replay_us", drain_signed, registry, "fixture", keys["producer"])
    require(replay["position"] == 2 * len(line) and replay["recorded"] == 0, "duplicate checkpoint")
    require(process(registry)["processed"] == 0 and db_count("SELECT count(*) FROM lessons") == 1, "no new lesson")

    plan = dict(lesson=lesson, target_version="2", target_digest="f" * 64, change="enforce_units",
                validation_plan="matched_comparison", rollback="restore_previous_decoder", reference="fixture")
    for state in STAGES:
        submit("owner" if state == "capability_integrated" else "reviewer", "advance_capability", state,
               plan | {"next_state": state})
    require(process(registry)["processed"] == len(STAGES), "capability transitions")
    require(history(registry, lesson)[0]["state"] == "generalization_verified", "generalization")
    require(task(20, "mm", []) == 20, "simulated regression")
    submit("producer", "recurrence", "controlled-regression", dict(lesson=lesson, revision=1, reference="replay"))
    require(process(registry)["outcomes"] == {"reopened": 1}, "lesson reopened")
    require(history(registry, lesson)[0]["state"] == "capability_regression" and not lookup(), "recall")

    day = datetime.now(ZONE).date()
    tomorrow = day + timedelta(days=1)
    result = measured("scheduled_collector_us", tick, registry, datetime.combine(tomorrow, time(0, 5), ZONE))
    require(result["reports"] == 1 and result["source_errors"] == 0, "daily schedule")
    require(tick(registry, datetime.combine(tomorrow, time(0, 6), ZONE))["reports"] == 0, "no duplicate report")
    published = json.loads((registry.directory / "reports" / (day.isoformat() + ".json")).read_text())
    require(published["lessons"]["controlled"]["reopened"] == 1 and "observed" not in published["lessons"],
            "report provenance")
    require(health(registry)["integrity"] == "ok", "registry integrity")
    measures["daily_report_ms"] = result["reporting_ms"]
    measures["cpu_us"] = round((process_time_ns() - started) / 1000, 2)
    measures["storage_growth_bytes"] = registry.database.stat().st_size - baseline_bytes
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    measures["process_peak_rss_bytes"] = peak if sys.platform == "darwin" else peak * 1024
    return measures


def main():
    results = []
    for _ in range(7):
        with TemporaryDirectory(prefix="cee-offline-") as directory:
            results.append(sample(Path(directory).resolve()))
    summary = {name: dict(median=median(r[name] for r in results), maximum=max(r[name] for r in results))
               for name in results[0]}
    print(json.dumps({"schema": "cee.acceptance.v1", "basis": "synthetic_controlled", "trials": len(results),
                      "passed": len(results), "external_model_calls": 0, "measurements": summary}, indent=2,
                     sort_keys=True))


if __name__ == "__main__":
    main()
