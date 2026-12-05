"""
    Regression tests (Mythos scan, December 2026) for the ccai.agentkit workflow subsystem.

    MYT-003 (ApprovalGate), MYT-030 (ApprovalStep), MYT-032 (step retry),
    MYT-206 (from_dict passthrough), MYT-298 (resume_workflow without name),
    MYT-302 (condition evaluator), MYT-316 / MYT-696 (parallel branches),
    MYT-694 (PromptTemplate field names), MYT-697 (latest-version lookup).

    Each test failed before the corresponding fix (Mythos scan, December 2026).
"""

import threading
import time

from ccai.agentkit.approvalgate import ApprovalGate
from ccai.agentkit.checkpointmanager import CheckpointManager
from ccai.agentkit.conditionevaluator import ConditionEvaluator
from ccai.agentkit.inmemorystore import InMemoryStore
from ccai.agentkit.parallelbranch import ParallelBranch
from ccai.agentkit.prompttemplate import PromptTemplate
from ccai.agentkit.prompttemplateregistry import PromptTemplateRegistry
from ccai.agentkit.retrypolicy import RetryPolicy
from ccai.agentkit.stepexecutionstatus import StepExecutionStatus
from ccai.agentkit.stepresult import StepResult
from ccai.agentkit.steps.approvalstep import ApprovalStep
from ccai.agentkit.workflowcontext import WorkflowContext
from ccai.agentkit.workflowdefinition import WorkflowDefinition
from ccai.agentkit.workflowedge import WorkflowEdge
from ccai.agentkit.workflowerrors import ApprovalTimeoutError
from ccai.agentkit.workflowerrors import WorkflowDefinitionError
from ccai.agentkit.workflowerrors import WorkflowExecutionError
from ccai.agentkit.workflowexecutionstatus import WorkflowExecutionStatus
from ccai.agentkit.workflowexecutor import WorkflowExecutor
from ccai.agentkit.workflowregistry import WorkflowRegistry
from ccai.agentkit.workflowstep import WorkflowStep


class _FnStep(WorkflowStep):
    """A WorkflowStep that runs a callable and records each execution."""

    def __init__(self, step_id, func=None, calls=None, retry_policy=None):
        super().__init__(step_id=step_id, name=step_id, step_type="fn", retry_policy=retry_policy)
        self._func = func
        self._calls = calls if calls is not None else []
        return

    def execute(self, context):
        self._calls.append(self.step_id)
        output = {}
        if self._func is not None:
            output = self._func() or {}
        result = StepResult(step_id=self.step_id, step_name=self.name,
                            status=StepExecutionStatus.COMPLETED, output=output)
        return result


class _Identity:
    identifier = "fake-agent"


class _FakeAgent:
    def __init__(self):
        self.approval_gate = ApprovalGate()
        self.identity = _Identity()
        return


# --------------------------------------------------------------------------
# MYT-003
# --------------------------------------------------------------------------

def test_myt003_approve_after_reject_keeps_rejection():
    gate = ApprovalGate()
    req = gate.create_request("e", "s", "d", "a")
    gate.reject(req.identifier, "no")
    gate.approve(req.identifier)
    stored = gate._pending_requests.get(req.identifier)
    status = stored.status if stored is not None else "rejected"
    assert status == "rejected", "a rejected request was flipped to " + status
    return


def test_myt003_rejecting_handler_wins_over_later_approver():
    gate = ApprovalGate()
    gate.register_handler(lambda r: gate.reject(r.identifier, "policy says no"))
    gate.register_handler(lambda r: gate.approve(r.identifier))
    agent = _FakeAgent()
    agent.approval_gate = gate
    step = ApprovalStep(step_id="ap", name="ap", description="deploy")
    result = step.execute(WorkflowContext(inputs={}, agent=agent))
    assert result.status != StepExecutionStatus.COMPLETED, "policy deny was overridden by a later handler"
    return


def test_myt003_handlers_after_a_resolution_are_not_invoked():
    gate = ApprovalGate()
    invoked = []
    gate.register_handler(lambda r: gate.reject(r.identifier, "policy says no"))
    gate.register_handler(lambda r: invoked.append(r.identifier))
    req = gate.create_request("e", "s", "d", "a")
    assert invoked == [], "a handler was invoked after the request was rejected"
    assert gate.get_request(req.identifier).status == "rejected"
    return


def test_myt206_explicit_passthrough_type_still_allowed_with_registry():
    data = {
        "name": "w", "version": "1", "start_step_id": "p",
        "steps": {"p": {"step_type": "passthrough", "name": "p"}},
        "edges": [],
    }
    wf = WorkflowDefinition.from_dict(data, step_type_registry={})
    assert wf.get_step("p").step_type == "passthrough"
    return


# --------------------------------------------------------------------------
# MYT-030
# --------------------------------------------------------------------------

def test_myt030_timeout_waits_for_asynchronous_approval():
    agent = _FakeAgent()
    gate = agent.approval_gate

    def approve_later(req):
        threading.Timer(0.2, gate.approve, args=(req.identifier,)).start()
        return

    gate.register_handler(approve_later)
    step = ApprovalStep(step_id="ap", name="ap", description="deploy", timeout=5.0)
    wf = WorkflowDefinition(name="w", version="1", steps={"ap": step}, edges=[], start_step_id="ap")
    result = WorkflowExecutor().execute(wf, {}, agent=agent)
    assert result.status == WorkflowExecutionStatus.COMPLETED, \
        "approval given 0.2 s later inside a 5 s timeout was not waited for: {} {}".format(result.status, result.error)
    return


def test_myt030_timeout_without_resolution_still_raises():
    agent = _FakeAgent()
    step = ApprovalStep(step_id="ap", name="ap", description="deploy", timeout=0.1)
    started = time.monotonic()
    raised = False
    try:
        step.execute(WorkflowContext(inputs={}, agent=agent))
    except ApprovalTimeoutError:
        raised = True
    assert raised is True
    assert time.monotonic() - started >= 0.09, "the step did not wait for the timeout"
    return


def test_myt030_pending_approval_is_not_reported_as_failed():
    agent = _FakeAgent()
    step = ApprovalStep(step_id="ap", name="ap", description="deploy")
    wf = WorkflowDefinition(name="w", version="1", steps={"ap": step}, edges=[], start_step_id="ap")
    result = WorkflowExecutor().execute(wf, {}, agent=agent)
    assert result.status != WorkflowExecutionStatus.FAILED, \
        "a workflow waiting for approval is reported FAILED (error={!r})".format(result.error)
    assert result.status == WorkflowExecutionStatus.PAUSED
    return


# --------------------------------------------------------------------------
# MYT-032
# --------------------------------------------------------------------------

def test_myt032_retryable_exceptions_filter_retries_matching_error():
    attempts = []

    def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise ConnectionError("transient")
        return {"ok": True}

    policy = RetryPolicy(5, "fixed", 0.0, 0.0, retryable_exceptions=[ConnectionError])
    step = _FnStep("s", func=flaky, retry_policy=policy)
    wf = WorkflowDefinition(name="w", version="1", steps={"s": step}, edges=[], start_step_id="s")
    result = WorkflowExecutor().execute(wf, {})
    assert result.status == WorkflowExecutionStatus.COMPLETED, \
        "ConnectionError not retried; attempts={}".format(len(attempts))
    return


def test_myt032_retryable_exceptions_filter_does_not_retry_other_error():
    attempts = []

    def broken():
        attempts.append(1)
        raise ValueError("permanent")

    policy = RetryPolicy(5, "fixed", 0.0, 0.0, retryable_exceptions=[ConnectionError])
    step = _FnStep("s", func=broken, retry_policy=policy)
    wf = WorkflowDefinition(name="w", version="1", steps={"s": step}, edges=[], start_step_id="s")
    result = WorkflowExecutor().execute(wf, {})
    assert result.status == WorkflowExecutionStatus.FAILED
    assert len(attempts) == 1, "a non-retryable error was retried {} times".format(len(attempts) - 1)
    return


# --------------------------------------------------------------------------
# MYT-206
# --------------------------------------------------------------------------

def test_myt206_unregistered_approval_step_type_is_rejected():
    data = {
        "name": "w", "version": "1", "start_step_id": "ap",
        "steps": {"ap": {"step_type": "approval", "name": "ap"},
                  "do": {"step_type": "tool", "name": "do"}},
        "edges": [{"source_step_id": "ap", "target_step_id": "do"}],
    }
    raised = False
    try:
        wf = WorkflowDefinition.from_dict(data, step_type_registry={})
    except WorkflowDefinitionError:
        raised = True
    if not raised:
        result = WorkflowExecutor().execute(wf, {}, agent=_FakeAgent())
        assert result.status != WorkflowExecutionStatus.COMPLETED, \
            "approval/tool steps silently became no-op passthrough steps"
    return


# --------------------------------------------------------------------------
# MYT-298
# --------------------------------------------------------------------------

def test_myt298_resume_without_workflow_name_uses_checkpoint_name():
    from ccai.agentkit.agent import Agent
    from ccai.agentkit.agentconfiguration import AgentConfiguration
    from ccai.agentkit.agentregistry import AgentRegistry

    class _A(Agent):
        def initialize(self): return
        def start(self): return
        def pause(self): return
        def resume(self): return
        def stop(self): return
        def reset(self): return

    AgentRegistry.instance()._reset()
    agent = _A(AgentConfiguration.from_dict({"identity": {"name": "r", "version": "1"}}))
    try:
        calls = []
        steps = {"a": _FnStep("a", calls=calls), "b": _FnStep("b", calls=calls)}
        wf = WorkflowDefinition(name="wfr", version="1", steps=steps,
                                edges=[WorkflowEdge("a", "b")], start_step_id="a")
        agent.register_workflow(wf)
        store = InMemoryStore("m")
        agent._checkpoint_manager = CheckpointManager(memory_store=store)
        ctx = WorkflowContext(inputs={})
        ctx.set_metadata("workflow_name", "wfr")
        ctx.set_step_output("a", {})
        agent._checkpoint_manager.save_checkpoint("exec-1", ctx, {"a"}, "b")

        result = agent.resume_workflow("exec-1")
        assert result.status == WorkflowExecutionStatus.COMPLETED
    finally:
        AgentRegistry.instance()._reset()
    return


# --------------------------------------------------------------------------
# MYT-302
# --------------------------------------------------------------------------

def test_myt302_missing_field_is_not_a_raw_typeerror():
    ctx = WorkflowContext(inputs={})
    ctx.set_step_output("a", {"other": 1})
    try:
        ConditionEvaluator().evaluate("steps.a.count > 3", ctx)
    except TypeError as terr:
        raise AssertionError("raw TypeError escaped: {}".format(terr))
    except WorkflowExecutionError:
        pass
    return


def test_myt302_sign_on_a_non_number_is_rejected():
    ctx = WorkflowContext(inputs={"x": "text"})
    raised = False
    try:
        ConditionEvaluator().evaluate("-inputs.x == 1", ctx)
    except WorkflowDefinitionError:
        raised = True
    assert raised is True
    return


def test_myt302_negative_literal_allowed():
    ctx = WorkflowContext(inputs={"x": 0})
    assert ConditionEvaluator().evaluate("inputs.x > -1", ctx) is True
    return


# --------------------------------------------------------------------------
# MYT-316
# --------------------------------------------------------------------------

def test_myt316_converging_branches_run_shared_step_once():
    calls = []
    steps = {sid: _FnStep(sid, calls=calls) for sid in ("F", "A", "B", "C", "J")}
    edges = [WorkflowEdge("F", "A"), WorkflowEdge("F", "B"), WorkflowEdge("A", "C"),
             WorkflowEdge("B", "C"), WorkflowEdge("C", "J")]
    raised = False
    try:
        wf = WorkflowDefinition(name="w", version="1", steps=steps, edges=edges,
                                start_step_id="F", parallel_branches=[ParallelBranch("F", "J")])
    except WorkflowDefinitionError:
        raised = True   # rejecting the shape at definition time is an acceptable fix
    if not raised:
        WorkflowExecutor().execute(wf, {})
        assert calls.count("C") == 1, "shared step C executed {} times: {}".format(calls.count("C"), calls)
    return


# --------------------------------------------------------------------------
# MYT-696
# --------------------------------------------------------------------------

def test_myt696_failed_branch_still_records_other_branch_results():
    calls = []

    def boom():
        time.sleep(0.1)   # let branch B start before A fails
        raise RuntimeError("A fails")

    def slow():
        time.sleep(0.3)
        return {}

    steps = {"F": _FnStep("F", calls=calls), "A": _FnStep("A", func=boom, calls=calls),
             "B": _FnStep("B", func=slow, calls=calls), "B2": _FnStep("B2", calls=calls),
             "J": _FnStep("J", calls=calls)}
    edges = [WorkflowEdge("F", "A"), WorkflowEdge("F", "B"), WorkflowEdge("B", "B2"),
             WorkflowEdge("A", "J"), WorkflowEdge("B2", "J")]
    wf = WorkflowDefinition(name="w", version="1", steps=steps, edges=edges,
                            start_step_id="F", parallel_branches=[ParallelBranch("F", "J")])
    result = WorkflowExecutor().execute(wf, {})
    reported = [r.step_id for r in result.step_results]
    executed_not_reported = [c for c in calls if c not in reported]
    assert executed_not_reported == [], \
        "steps executed but missing from the result: {} (reported {})".format(executed_not_reported, reported)
    return


# --------------------------------------------------------------------------
# MYT-697
# --------------------------------------------------------------------------

def test_myt697_prompt_latest_version_is_semantic():
    reg = PromptTemplateRegistry()
    reg.register(PromptTemplate("p", "1.9.0", "x"))
    reg.register(PromptTemplate("p", "1.10.0", "y"))
    assert reg.lookup("p").version == "1.10.0"
    return


def test_myt697_workflow_latest_version_is_semantic():
    reg = WorkflowRegistry()
    for ver in ("1.9.0", "1.10.0"):
        reg.register(WorkflowDefinition(name="w", version=ver, steps={"s": _FnStep("s")},
                                        edges=[], start_step_id="s"))
    assert reg.lookup("w").version == "1.10.0"
    return


def test_myt697_pre_release_and_non_numeric_parts_order():
    from ccai.agentkit.versionordering import version_sort_key

    ordered = ["1.0", "1.0.0-alpha", "1.0.0-alpha.2", "1.0.0-alpha.10", "1.0.0-beta",
               "1.0.0", "1.2.0", "1.10.0+build.5", "1.x"]
    assert sorted(reversed(ordered), key=version_sort_key) == ordered
    return


# --------------------------------------------------------------------------
# MYT-694
# --------------------------------------------------------------------------

def test_myt694_prompt_template_index_field_renders():
    rendered = PromptTemplate("q", "1", "Hi {user[name]}").render({"user": {"name": "x"}})
    assert rendered == "Hi x"
    return


def test_myt694_prompt_template_attribute_field_renders():
    class _U:
        name = "y"

    rendered = PromptTemplate("q", "1", "Hi {user.name}").render({"user": _U()})
    assert rendered == "Hi y"
    return
