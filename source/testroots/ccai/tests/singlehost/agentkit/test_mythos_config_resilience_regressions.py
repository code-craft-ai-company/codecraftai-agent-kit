"""
    Regression tests (Mythos scan, December 2026) for configuration, resilience, observability and plugins.

    MYT-203 (ConfigurationSerializer redaction), MYT-301 (CircuitBreaker HALF_OPEN),
    MYT-303 / MYT-304 / MYT-305 (ConfigurationManager env / reload), MYT-306 (degradation),
    MYT-307 (HealthMonitor), MYT-311 (log exporters), MYT-313 (PluginManager hooks),
    MYT-314 (ResiliencePipeline per-call retry policy).

    Each test failed before the corresponding fix (Mythos scan, December 2026).
"""

import json
import os
import tempfile
import time

from ccai.agentkit.circuitbreaker import CircuitBreaker
from ccai.agentkit.circuitbreakerconfiguration import CircuitBreakerConfiguration
from ccai.agentkit.circuitbreakerstate import CircuitBreakerState
from ccai.agentkit.configurationmanager import ConfigurationManager
from ccai.agentkit.configurationerrors import ConfigurationValidationError
from ccai.agentkit.configurationerrors import PluginLoadError
from ccai.agentkit.configurationschema import ConfigurationSchema
from ccai.agentkit.configurationschemafield import ConfigurationSchemaField
from ccai.agentkit.configurationserializer import ConfigurationSerializer
from ccai.agentkit.degradationlevel import DegradationLevel
from ccai.agentkit.degradationpolicy import DegradationPolicy
from ccai.agentkit.degradationstrategy import DegradationStrategy
from ccai.agentkit.errors import ConfigurationError
from ccai.agentkit.errors import SemanticError
from ccai.agentkit.healthcheck import HealthCheck
from ccai.agentkit.healthstatus import HealthStatus
from ccai.agentkit.logexporter import LogExporter
from ccai.agentkit.logformatter import JsonLogFormatter
from ccai.agentkit.observabilityconfiguration import ObservabilityConfiguration
from ccai.agentkit.observabilitypipeline import ObservabilityPipeline
from ccai.agentkit.plugindescriptor import PluginDescriptor
from ccai.agentkit.pluginlifecyclehook import PluginLifecycleHook
from ccai.agentkit.pluginmanager import PluginManager
from ccai.agentkit.pluginstatus import PluginStatus
from ccai.agentkit.resilienceconfiguration import ResilienceConfiguration
from ccai.agentkit.resiliencepipeline import ResiliencePipeline
from ccai.agentkit.retrypolicy import RetryPolicy


# --------------------------------------------------------------------------
# MYT-203
# --------------------------------------------------------------------------

def test_myt203_common_secret_names_redacted():
    out = json.loads(ConfigurationSerializer().to_json({
        "llm": {"api_key": "sk-live-123"},
        "providers": [{"client_secret": "s3"}],
        "authorization": "Bearer abc",
    }))
    text = json.dumps(out)
    for secret in ("sk-live-123", "s3\"", "Bearer abc"):
        assert secret not in text, "secret {!r} written in clear: {}".format(secret, text)
    return


def test_myt203_max_tokens_not_redacted():
    out = json.loads(ConfigurationSerializer().to_json({"llm": {"max_tokens": 4096}}))
    assert out["llm"]["max_tokens"] == 4096, "numeric setting corrupted: {}".format(out)
    return


# --------------------------------------------------------------------------
# MYT-301
# --------------------------------------------------------------------------

def test_myt301_half_open_does_not_lock_out_forever():
    cb = CircuitBreaker("cb", CircuitBreakerConfiguration(
        failure_threshold=1, success_threshold=2, open_state_timeout=0.05, half_open_max_attempts=1))

    def boom():
        raise ConnectionError("down")

    try:
        cb.execute(boom)
    except ConnectionError:
        pass
    time.sleep(0.07)
    cb.execute(lambda: "ok")   # the one permitted probe succeeds
    ok_later = False
    for _ in range(3):
        time.sleep(0.07)
        try:
            cb.execute(lambda: "ok")
            ok_later = True
            break
        except Exception:
            pass
    assert ok_later, "breaker stuck in {} rejecting every call".format(cb.state)
    return


# --------------------------------------------------------------------------
# MYT-303
# --------------------------------------------------------------------------

def test_myt303_env_overrides_snake_case_key():
    os.environ["MYTCFG_LOG_LEVEL"] = "debug"
    try:
        mgr = ConfigurationManager(agent_identifier="a")
        mgr.load_defaults({"log_level": "info"})
        mgr.load_from_environment(prefix="MYTCFG_")
        assert mgr.get("log_level") == "debug", "merged: {}".format(mgr.merged_configuration)
    finally:
        del os.environ["MYTCFG_LOG_LEVEL"]
    return


def test_myt303_no_prefix_does_not_import_whole_environment():
    os.environ["MYT303_SECRET_ACCESS_KEY"] = "abc123"
    try:
        mgr = ConfigurationManager(agent_identifier="a")
        raised = False
        try:
            mgr.load_from_environment()
        except SemanticError:
            raised = True
        assert raised, "load_from_environment without a prefix must raise SemanticError"
        assert "abc123" not in json.dumps(mgr.merged_configuration), "whole os.environ copied into configuration"
    finally:
        del os.environ["MYT303_SECRET_ACCESS_KEY"]
    return


def test_myt303_double_underscore_nests():
    os.environ["MYTCFG_LLM__MAX_TOKENS"] = "128"
    try:
        mgr = ConfigurationManager(agent_identifier="a")
        mgr.load_from_environment(prefix="MYTCFG_")
        assert mgr.get("llm.max_tokens") == "128", "merged: {}".format(mgr.merged_configuration)
    finally:
        del os.environ["MYTCFG_LLM__MAX_TOKENS"]
    return


def test_myt303_reload_keeps_snake_case_key():
    os.environ["MYTCFG_LOG_LEVEL"] = "debug"
    try:
        mgr = ConfigurationManager(agent_identifier="a")
        mgr.load_from_environment(prefix="MYTCFG_")
        os.environ["MYTCFG_LOG_LEVEL"] = "error"
        mgr.reload()
        assert mgr.get("log_level") == "error", "merged: {}".format(mgr.merged_configuration)
    finally:
        del os.environ["MYTCFG_LOG_LEVEL"]
    return


# --------------------------------------------------------------------------
# MYT-304 / MYT-305
# --------------------------------------------------------------------------

def _timeout_schema():
    schema = ConfigurationSchema(name="s")
    schema.add_field(ConfigurationSchemaField(field_path="timeout", type_constraint="float", required=True))
    return schema


def test_myt304_reload_validates_against_schema():
    with tempfile.TemporaryDirectory() as root:
        path = os.path.join(root, "agent.json")
        with open(path, "w") as fh:
            json.dump({"timeout": 1.5}, fh)
        mgr = ConfigurationManager(agent_identifier="a", schema=_timeout_schema())
        mgr.load_from_file(path)
        with open(path, "w") as fh:
            json.dump({"timeout": "not-a-number"}, fh)
        old_cwd = os.getcwd()
        os.chdir(root)   # isolate MYT-305 (reload by basename) from this test
        try:
            try:
                mgr.reload()
            except ConfigurationValidationError:
                pass
        finally:
            os.chdir(old_cwd)
        assert mgr.get("timeout") == 1.5, "schema-invalid value applied by reload: {!r}".format(mgr.get("timeout"))
    return


def test_myt305_reload_rereads_file_outside_cwd():
    with tempfile.TemporaryDirectory() as root:
        path = os.path.join(root, "agent.json")
        with open(path, "w") as fh:
            json.dump({"value": 1}, fh)
        mgr = ConfigurationManager(agent_identifier="a")
        mgr.load_from_file(path)
        with open(path, "w") as fh:
            json.dump({"value": 2}, fh)
        mgr.reload()
        assert mgr.get("value") == 2
    return


def test_reload_of_unparsable_file_raises_configuration_error():
    """D30: _reload_file_layer no longer downgrades a ConfigurationError to a warning."""
    with tempfile.TemporaryDirectory() as root:
        path = os.path.join(root, "agent.json")
        with open(path, "w") as fh:
            json.dump({"value": 1}, fh)
        mgr = ConfigurationManager(agent_identifier="a")
        mgr.load_from_file(path)
        with open(path, "w") as fh:
            fh.write("{not json")
        raised = False
        try:
            mgr.reload()
        except ConfigurationError:
            raised = True
        assert raised, "an unparsable configuration file must raise ConfigurationError on reload"
        assert mgr.get("value") == 1, "the previous configuration must stay in place"
    return


def test_myt301_closed_success_resets_failure_count():
    cb = CircuitBreaker("cb", CircuitBreakerConfiguration(
        failure_threshold=2, success_threshold=1, open_state_timeout=60.0, half_open_max_attempts=1))

    def boom():
        raise ConnectionError("down")

    for _ in range(3):
        try:
            cb.execute(boom)
        except ConnectionError:
            pass
        cb.execute(lambda: "ok")
    assert cb.failure_count == 0 and cb.state is CircuitBreakerState.CLOSED, \
        "non-consecutive failures opened the breaker: {} failures, {}".format(cb.failure_count, cb.state)
    return


def test_myt301_unmonitored_exception_does_not_count():
    cb = CircuitBreaker("cb", CircuitBreakerConfiguration(
        failure_threshold=1, success_threshold=1, open_state_timeout=60.0, half_open_max_attempts=1,
        monitored_exception_types=[ConnectionError]))

    def bad_input():
        raise ValueError("caller error")

    try:
        cb.execute(bad_input)
    except ValueError:
        pass
    assert cb.state is CircuitBreakerState.CLOSED, "an unmonitored exception opened the breaker"
    return


# --------------------------------------------------------------------------
# MYT-306
# --------------------------------------------------------------------------

class _CachedAnswer(DegradationStrategy):
    def __init__(self):
        super().__init__("cached")
        self.calls = 0
        return

    def degrade(self, dependency_name, exception, context=None):
        self.calls += 1
        return {"cached": True}


def test_myt306_degradation_strategy_supplies_fallback():
    pipe = ResiliencePipeline(ResilienceConfiguration(default_retry_policy=RetryPolicy(0, "fixed", 0.0, 0.0)), "a")
    strategy = _CachedAnswer()
    pipe.degradation_manager.register_policy(
        DegradationPolicy("llm", strategy, DegradationLevel.DEGRADED, fallback_value={"cached": True}))

    def failing():
        raise ConnectionError("llm down")

    result = None
    try:
        result = pipe.execute_with_resilience(failing, operation_name="llm")
    except Exception:
        pass
    assert result == {"cached": True} and strategy.calls >= 1, \
        "no fallback: strategy calls={}, result={!r}".format(strategy.calls, result)
    return


def test_myt306_level_recovers_after_success():
    pipe = ResiliencePipeline(ResilienceConfiguration(default_retry_policy=RetryPolicy(0, "fixed", 0.0, 0.0)), "a")

    def failing():
        raise ConnectionError("down")

    for _ in range(2):
        try:
            pipe.execute_with_resilience(failing, operation_name="dep")
        except Exception:
            pass
    pipe.execute_with_resilience(lambda: "ok", operation_name="dep")
    assert pipe.degradation_manager.get_dependency_level("dep") == DegradationLevel.NORMAL
    return


# --------------------------------------------------------------------------
# MYT-307
# --------------------------------------------------------------------------

class _CountingCheck(HealthCheck):
    def __init__(self):
        super().__init__("counting", check_interval=0.05)
        self.count = 0
        return

    def check(self):
        self.count += 1
        return HealthStatus("counting", "healthy")


def test_myt307_started_monitor_runs_checks_periodically():
    pipe = ResiliencePipeline(ResilienceConfiguration(health_check_interval=0.05), "a")
    monitor = pipe.health_monitor
    check = _CountingCheck()
    monitor._health_check_registry.register(check)
    monitor.start()
    try:
        time.sleep(0.3)
    finally:
        monitor.stop()
    assert check.count >= 2, "health check executed {} times while the monitor was active".format(check.count)
    return


# --------------------------------------------------------------------------
# MYT-311
# --------------------------------------------------------------------------

class _RecordingExporter(LogExporter):
    def __init__(self):
        super().__init__(JsonLogFormatter())
        self.entries = []
        return

    def export(self, entry):
        self.entries.append(entry)
        return

    def flush(self):
        return

    def shutdown(self):
        return


def test_myt311_registered_log_exporter_receives_entries():
    pipe = ObservabilityPipeline(ObservabilityConfiguration(), agent_id="a")
    exporter = _RecordingExporter()
    pipe.register_log_exporter(exporter)
    pipe.logger.error("boom")
    assert len(exporter.entries) == 1, "log exporter received {} entries".format(len(exporter.entries))
    return


# --------------------------------------------------------------------------
# MYT-313
# --------------------------------------------------------------------------

class _FailingHook(PluginLifecycleHook):
    def on_load(self):
        raise RuntimeError("cannot load")

    def on_activate(self):
        return

    def on_deactivate(self):
        return

    def on_unload(self):
        return


def test_myt313_failed_on_load_not_reported_loaded():
    mgr = PluginManager(agent_identifier="a")
    raised = False
    try:
        mgr.load_plugin(PluginDescriptor("p", "1.0", "d", "me"), hook=_FailingHook())
    except PluginLoadError:
        raised = True
    assert raised, "a failing on_load hook must raise PluginLoadError"
    assert mgr.get_plugin("p").status is PluginStatus.FAILED
    return


# --------------------------------------------------------------------------
# MYT-314
# --------------------------------------------------------------------------

def test_myt314_per_call_retry_policy_is_honoured():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("transient")
        return "ok"

    pipe = ResiliencePipeline(ResilienceConfiguration(), "a")
    result = None
    try:
        result = pipe.execute_with_resilience(flaky, retry_policy=RetryPolicy(5, "fixed", 0.0, 0.0))
    except ConnectionError:
        pass
    assert result == "ok", "per-call retry policy ignored; calls={}".format(len(calls))
    return
