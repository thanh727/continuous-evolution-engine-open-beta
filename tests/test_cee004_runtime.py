from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from cee import plugin_events, runtime, service
from scripts import runtime_cee004 as launcher
from test_plugin_events import enroll
from test_selective import Fixture, assessment, event

PROMPT = "Implement the checked fixture output."
EXPECTED = b"retained-value\n"
GUIDANCE = "Write retained-value followed by one newline to outcome.txt."


class RuntimeFixture(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.project = root / "project"
        self.other = root / "other"
        self.home = root / "home"
        self.state = root / "runtime"
        for path in (self.project, self.other, self.home, self.state):
            path.mkdir(mode=0o700)
        self.fixture = Fixture(root)
        enroll(self.fixture, project="project-one")
        self.fixture.submit("selective_event", event(details=assessment()))
        self.lesson = self.fixture.target("gaze")
        self.fixture.verify(self.lesson)
        self.route = {
            "id": "fixture-task", "family": "fixture", "environment": "offline", "basis": "controlled",
            "facts": ["comparable"], "lesson": {"scope": self.fixture.scope, "project": "project-one",
                "id": self.lesson, "revision": 1, "sharing": "authorized_project", "classification": "project_scoped", "text": GUIDANCE},
            "proof": {"file": "outcome.txt", "sha256": sha256(EXPECTED).hexdigest()},
        }
        self.config = {"schema": 1, "registry": str(self.fixture.registry.directory), "projects": {
            str(self.project): {"project": "project-one", "scope": self.fixture.scope,
                                "tasks": {runtime.prompt_digest(PROMPT): self.route}}
        }}
        service.tick(self.fixture.registry)
        source = root / "config.json"
        source.write_text(json.dumps(self.config))
        source.chmod(0o600)
        launcher.prepare(self.state, source)
        self.config = json.loads((self.state / launcher.SETTINGS).read_text())

    def send(self, kind, *, cwd=None, session="session-1", turn="turn-1", actual=None, **fields):
        cwd = cwd or self.project
        event = {"hook_event_name": kind, "session_id": session, "turn_id": turn, "cwd": str(cwd), **fields}
        return runtime.handle(self.state, self.config, event, actual or cwd)

    def submit_prompt(self, **fields):
        return self.send("UserPromptSubmit", **({"prompt": PROMPT} | fields))

    def stop(self, **fields):
        return self.send("Stop", **({"stop_hook_active": False} | fields))

    def rows(self, statement):
        with runtime.journal(self.state) as db:
            return db.execute(statement).fetchall()

    def test_start_resume_fork_and_subagent_state(self):
        for source in ("startup", "resume", "fork"):
            self.assertEqual(self.send("SessionStart", source=source), {})
        self.assertEqual(self.send("SubagentStart", agent_id="child"), {})
        self.assertEqual(self.send("SessionStart", cwd=self.other, source="startup", session="unattributed"), {})
        self.assertEqual(self.rows("SELECT state,COUNT(*) FROM sessions GROUP BY state"),
                         [("authorized_scope", 4), ("ready", 1)])
        self.assertNotIn(b"session-1", (self.state / "runtime.sqlite").read_bytes())

    def test_verified_application_and_deduplicated_candidate(self):
        for index in range(2):
            session = f"session-{index}"
            (self.project / "outcome.txt").unlink(missing_ok=True)
            self.assertEqual(self.submit_prompt(session=session)["hookSpecificOutput"]["additionalContext"], GUIDANCE)
            self.assertEqual(self.submit_prompt(session=session), {})
            (self.project / "outcome.txt").write_bytes(EXPECTED)
            self.assertEqual(self.stop(session=session), {"systemMessage": "CEE-LAST is activated."})
            self.assertEqual(self.stop(session=session), {})
        self.assertEqual(self.rows("SELECT outcome,application FROM turns"),
                         [("review_candidate", "behavior_verified_after_delivery")] * 2)
        self.assertEqual(self.rows("SELECT COUNT(*),SUM(occurrences) FROM review_queue"), [(1,2)])
        self.assertNotIn(PROMPT.encode(), (self.state / "runtime.sqlite").read_bytes())
        self.assertNotIn(GUIDANCE.encode(), (self.state / "runtime.sqlite").read_bytes())

    def test_no_repeated_guidance_and_no_proof_from_an_existing_artifact(self):
        (self.project / "outcome.txt").write_bytes(EXPECTED)
        self.assertTrue(self.submit_prompt())
        self.assertEqual(self.submit_prompt(turn="turn-2"), {})
        self.assertTrue(self.stop())
        self.assertEqual(self.rows("SELECT outcome,application FROM turns WHERE state='closed'"),
                         [("completion_unverified", "unknown")])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM review_queue"), [(0,)])

    def test_irrelevant_and_unattributed_controls(self):
        self.assertEqual(self.submit_prompt(prompt="What is 2 + 2?"), {})
        self.assertEqual(self.stop(), {})
        self.assertEqual(self.submit_prompt(cwd=self.other), {})
        self.assertEqual(self.submit_prompt(actual=self.other), {})
        self.assertEqual(self.rows("SELECT COUNT(*) FROM turns"), [(0,)])

    def test_interruption_and_recursive_stop_never_activate(self):
        self.submit_prompt()
        self.assertEqual(self.stop(stop_hook_active=True), {})
        self.assertEqual(self.send("Interrupt"), {})
        self.assertEqual(self.stop(), {})
        self.assertEqual(self.rows("SELECT outcome FROM turns"), [("interrupted",)])
        self.assertTrue(self.submit_prompt(session="resumed"))
        self.assertTrue(self.stop(session="resumed"))

    def test_no_learning_needed_and_unavailable_collector(self):
        tasks = self.config["projects"][str(self.project)]["tasks"]
        tasks[runtime.prompt_digest(PROMPT)].pop("proof")
        self.submit_prompt()
        self.assertEqual(self.stop(), {"systemMessage": "CEE-LAST is activated."})
        self.assertEqual(self.rows("SELECT outcome FROM turns"), [("no_learning_needed",)])
        self.submit_prompt(turn="later")
        service.control(self.fixture.registry, "paused", True)
        self.assertEqual(self.stop(turn="later"), {"systemMessage": "CEE-LAST is unavailable."})

    def test_revoked_grant_and_revision_prevent_reuse(self):
        self.submit_prompt()
        plugin_events.revoke(self.fixture.registry, "owner")
        self.assertEqual(self.stop(), {"systemMessage": "CEE-LAST is unavailable."})
        self.assertEqual(self.submit_prompt(session="after-revoke"), {})
        self.assertEqual(self.rows("SELECT COUNT(delivery) FROM turns"), [(1,)])

    def test_cross_project_requires_explicit_share_and_owner_approval(self):
        target = self.fixture.scope | {"workspace": "project-other"}
        self.fixture.add_scope(target, "-other")
        enroll(self.fixture, target, "-other", project="project-two")
        related = assessment("shared", scope_level="CROSS_PACKAGE",
                             promotion_authority="owner_and_independent_review")
        self.fixture.submit("selective_event", event(details=related))
        lesson = self.fixture.target("shared")
        reviewed = self.fixture.submit("review_event",
            {"schema":"cee.review.v1","lesson":lesson,"revision":1,"subject":"cross-project-review",
             "reference":"independent-replay","validation":"matched_replay","metric":"guidance_validation",
             "eligible":True,"successful":True},"reviewer")
        self.assertEqual(reviewed, {"validated": 1})
        route = self.route | {"lesson": self.route["lesson"] | {
            "id": lesson, "sharing": "authorized_cross_project", "classification": "globally_reusable"}}
        self.config["projects"][str(self.other)] = {"project": "project-two", "scope": target,
                                                   "tasks": {runtime.prompt_digest(PROMPT): route}}
        self.assertEqual(self.submit_prompt(cwd=self.other), {})
        self.assertEqual(self.fixture.submit("approve_policy",
            {"lesson":lesson,"revision":1,"reference":"cross-project-reuse"}, "owner"), {"approved": 1})
        self.assertTrue(self.submit_prompt(cwd=self.other, session="allowed"))
        self.assertEqual(self.fixture.submit("recurrence",
            {"lesson":lesson,"revision":1,"reference":"regression-confirmed"}), {"reopened": 1})
        self.assertEqual(self.submit_prompt(cwd=self.other, session="deprecated"), {})

    def test_wrong_facts_and_unstable_artifact_do_not_confirm_application(self):
        task = self.config["projects"][str(self.project)]["tasks"][runtime.prompt_digest(PROMPT)]
        task["facts"] = ["out-of-domain"]
        self.assertEqual(self.submit_prompt(), {})
        (self.other / "outcome.txt").write_bytes(EXPECTED)
        (self.project / "outcome.txt").symlink_to(self.other / "outcome.txt")
        self.assertTrue(self.stop())
        self.assertEqual(self.rows("SELECT outcome,application FROM turns"),
                         [("completion_unverified", "unknown")])

    def test_account_private_and_quarantined_knowledge_is_never_delivered(self):
        config = self.config["projects"][str(self.project)]["tasks"][runtime.prompt_digest(PROMPT)]
        for index, classification in enumerate(("account_scoped", "organization_scoped", "session_scoped",
                                                 "restricted", "unattributed_quarantine")):
            config["lesson"]["classification"] = classification
            self.assertEqual(self.submit_prompt(session=f"unknown-{index}"), {})
        self.assertEqual(self.rows("SELECT COUNT(delivery) FROM turns"), [(0,)])

    def test_known_failure_becomes_review_evidence_without_claimed_application(self):
        task = self.config["projects"][str(self.project)]["tasks"][runtime.prompt_digest(PROMPT)]
        result = b"known failure\n"
        task["proof"]["failure_sha256"] = sha256(result).hexdigest()
        self.assertTrue(self.submit_prompt())
        (self.project / "outcome.txt").write_bytes(result)
        self.assertTrue(self.stop())
        self.assertEqual(self.rows("SELECT outcome,application FROM turns"),
                         [("review_candidate_verified_failure", "unknown")])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM review_queue"), [(1,)])

    def test_concurrent_delivery_and_reversible_registration(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(lambda _: self.submit_prompt(), range(6)))
        self.assertEqual(sum(bool(reply) for reply in replies), 1)
        prior = b'{ "hooks": { "SessionStart": [{"hooks":[{"type":"command","command":"CRO fixture"}]}] }}\n'
        hooks = self.home / "hooks.json"
        service.atomic(hooks, prior)
        launcher.registration(self.state, self.home)
        self.assertEqual(json.loads(hooks.read_bytes())["hooks"]["SessionStart"][0],
                         json.loads(prior)["hooks"]["SessionStart"][0])
        launcher.registration(self.state, self.home, rollback=True)
        self.assertEqual(hooks.read_bytes(), prior)


if __name__ == "__main__":
    unittest.main()
