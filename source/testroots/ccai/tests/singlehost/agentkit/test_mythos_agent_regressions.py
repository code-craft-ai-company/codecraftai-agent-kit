"""
    Regression tests (Mythos scan, December 2026) for the ccai.agentkit Agent / AsyncAgent classes.

    MYT-027 (extension-point discovery dead), MYT-297 (AgentRegistry leak),
    MYT-299 / MYT-546 (LLM fallback chain), MYT-300 (AsyncAgent sync lifecycle in a loop),
    MYT-692 (context-window token counter), MYT-693 (DebugInspector).

    No model or network calls: LLM providers are local stubs.
    Each test failed before the corresponding fix (Mythos scan, December 2026).
"""

import asyncio
import gc
import logging

from ccai.agentkit.agent import Agent
from ccai.agentkit.agentconfiguration import AgentConfiguration
from ccai.agentkit.agentregistry import AgentRegistry
from ccai.agentkit.asyncagent import AsyncAgent
from ccai.agentkit.builtins.filereadtool import FileReadTool
from ccai.agentkit.debuginspector import DebugInspector
from ccai.agentkit.errors import SemanticError
from ccai.agentkit.fallbackchain import FallbackChain
from ccai.agentkit.lifecyclestate import LifecycleState
from ccai.agentkit.llmconversation import LLMConversation
from ccai.agentkit.llmmessage import LLMMessage
from ccai.agentkit.llmprovider import LLMProvider
from ccai.agentkit.llmresponse import LLMResponse
from ccai.agentkit.tokenusage import TokenUsage


class _SyncAgent(Agent):
    def initialize(self):
        self._perform_transition(LifecycleState.INITIALIZED, "on_initialize")
        return

    def start(self):
        self._perform_transition(LifecycleState.RUNNING, "on_start")
        return

    def pause(self):
        return

    def resume(self):
        return

    def stop(self):
        self._perform_transition(LifecycleState.STOPPED, "on_stop")
        return

    def reset(self):
        return


class _AsyncAgent(AsyncAgent):
    async def async_initialize(self):
        await self._async_perform_transition(LifecycleState.INITIALIZED, "on_initialize")
        return

    async def async_start(self):
        await self._async_perform_transition(LifecycleState.RUNNING, "on_start")
        return

    async def async_pause(self):
        return

    async def async_resume(self):
        return

    async def async_stop(self):
        return

    async def async_reset(self):
        return


def _config(name="mythos-agent", identifier=None):
    identity = {"name": name, "version": "1.0"}
    if identifier is not None:
        identity["identifier"] = identifier
    return AgentConfiguration.from_dict({"identity": identity})


class _StubProvider(LLMProvider):
    def __init__(self, provider_name, model_name, fail=False, calls=None):
        super().__init__(provider_name=provider_name, model_name=model_name)
        self._fail = fail
        self._calls = calls if calls is not None else []
        return

    def complete(self, conversation, **kwargs):
        self._calls.append(self.provider_name)
        if self._fail:
            raise ConnectionError("{} unavailable".format(self.provider_name))
        return LLMResponse(message=LLMMessage(role="assistant", content="ok"),
                           token_usage=TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
                           provider_name=self.provider_name, model_name=self.model_name, duration=0.0)

    def complete_stream(self, conversation, handler, **kwargs):
        return None


class _LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.messages = []
        return

    def emit(self, record):
        self.messages.append(record.getMessage())
        return


# --------------------------------------------------------------------------
# MYT-027
# --------------------------------------------------------------------------

def test_myt027_installed_extension_package_not_reported_missing():
    import ccai.extension  # noqa: F401  (installed: a declared runtime dependency)

    AgentRegistry.instance()._reset()
    capture = _LogCapture()
    root = logging.getLogger("ccai.agentkit")
    old_disable = logging.root.manager.disable
    logging.disable(logging.NOTSET)
    root.addHandler(capture)
    old_level = root.level
    root.setLevel(logging.DEBUG)
    try:
        agent = _SyncAgent(_config())
        agent._initialize_tools()
        agent._initialize_llm_providers()
        agent._initialize_workflows()
    finally:
        root.removeHandler(capture)
        root.setLevel(old_level)
        logging.disable(old_disable)
        AgentRegistry.instance()._reset()
    wrong = [m for m in capture.messages if "codecraftai-extension not available" in m]
    assert wrong == [], "plugin discovery skipped although ccai.extension is installed: {}".format(wrong[:1])
    return


def test_myt027_superfactory_plugin_tool_is_registered():
    import sys
    import types

    from ccai.agentkit.agentkitfactoryprotocol import AgentKitFactoryProtocol
    from ccai.agentkit.agentkitfactoryprotocol import get_agentkit_super_factory
    from ccai.extension.factory.factoryextension import FactoryExtension

    module_name = "ccai_agentkit_myt027_test_factories"
    enabled = {"on": False}

    factory_module = types.ModuleType(module_name)

    class _ToolFactory(FactoryExtension, AgentKitFactoryProtocol):

        @classmethod
        def get_agentkit_extensions(cls, extension_point):
            if enabled["on"] and extension_point == "ccai.agentkit.tools":
                return [FileReadTool()]
            return []

    _ToolFactory.__module__ = module_name
    factory_module._ToolFactory = _ToolFactory
    sys.modules[module_name] = factory_module

    AgentRegistry.instance()._reset()
    enabled["on"] = True
    try:
        get_agentkit_super_factory().add_factory_module(module_name)
        agent = _SyncAgent(_config())
        agent._initialize_tools()
        assert agent.tools.has_tool(tool_name="file_read") is True, \
            "a tool contributed through AgentKitFactoryProtocol was not registered"
    finally:
        enabled["on"] = False
        AgentRegistry.instance()._reset()
    return


def test_myt027_platform_adapter_class_entry_is_selected_and_instance_not_called():
    from ccai.agentkit.platform.adapters.localplatformadapter import LocalPlatformAdapter
    from ccai.agentkit.platform.platformconfiguration import PlatformConfiguration
    from ccai.agentkit.platform.platformruntime import PlatformRuntime
    from ccai.agentkit.platform.platformtype import PlatformType

    configuration = PlatformConfiguration(platform_type=PlatformType.LOCAL)

    from_class = PlatformRuntime._select_plugin_adapter(LocalPlatformAdapter, PlatformType.LOCAL, configuration)
    assert isinstance(from_class, LocalPlatformAdapter), \
        "an adapter class whose platform_type is a property was not selected: {!r}".format(from_class)

    instance = LocalPlatformAdapter(configuration=configuration)
    from_instance = PlatformRuntime._select_plugin_adapter(instance, PlatformType.LOCAL, configuration)
    assert from_instance is instance, "an adapter instance entry was not used as it is"

    other = PlatformRuntime._select_plugin_adapter(LocalPlatformAdapter, PlatformType.AWS, configuration)
    assert other is None
    return


# --------------------------------------------------------------------------
# MYT-297
# --------------------------------------------------------------------------

def test_myt297_agent_with_fixed_identifier_can_be_recreated():
    AgentRegistry.instance()._reset()
    try:
        first = _SyncAgent(_config(identifier="fixed-id"))
        first.initialize()
        first.start()
        first.stop()
        del first
        gc.collect()
        _SyncAgent(_config(identifier="fixed-id"))
    finally:
        AgentRegistry.instance()._reset()
    return


# --------------------------------------------------------------------------
# MYT-299
# --------------------------------------------------------------------------

def test_myt299_missing_fallback_provider_does_not_rerun_failed_one():
    AgentRegistry.instance()._reset()
    try:
        calls = []
        agent = _SyncAgent(_config())
        agent.register_llm_provider(_StubProvider("a", "m", fail=True, calls=calls))
        agent.register_llm_provider(_StubProvider("c", "m", calls=calls))
        chain = FallbackChain([("a", "m"), ("typo", "m"), ("c", "m")])
        conv = LLMConversation([LLMMessage(role="user", content="hi")])
        agent.complete("a", "m", conv, fallback_chain=chain)
        assert calls == ["a", "c"], "provider calls: {}".format(calls)
    finally:
        AgentRegistry.instance()._reset()
    return


# --------------------------------------------------------------------------
# MYT-546
# --------------------------------------------------------------------------

def test_myt546_chain_without_primary_is_not_silently_ignored():
    AgentRegistry.instance()._reset()
    try:
        calls = []
        agent = _SyncAgent(_config())
        agent.register_llm_provider(_StubProvider("primary", "m", fail=True, calls=calls))
        agent.register_llm_provider(_StubProvider("backup", "m", calls=calls))
        conv = LLMConversation([LLMMessage(role="user", content="hi")])
        try:
            agent.complete("primary", "m", conv, fallback_chain=FallbackChain([("backup", "m")]))
        except Exception as ex:
            # Rejecting such a chain up front (SemanticError) is an acceptable fix too.
            assert "backup" in str(ex) and "chain" in str(ex).lower(), \
                "backup never tried and no explanation: {}".format(ex)
            return
        assert "backup" in calls
    finally:
        AgentRegistry.instance()._reset()
    return


# --------------------------------------------------------------------------
# MYT-300
# --------------------------------------------------------------------------

def test_myt300_sync_lifecycle_inside_running_loop_is_not_fire_and_forget():
    AgentRegistry.instance()._reset()
    observed = {}

    async def main():
        agent = _AsyncAgent(_config())
        try:
            agent.initialize()
        except SemanticError as sem_err:
            # The fix: a clear error pointing at async_initialize().
            observed["raised"] = "async_initialize" in str(sem_err)
            return
        observed["state"] = agent.state
        return

    try:
        asyncio.run(main())
    finally:
        AgentRegistry.instance()._reset()
    assert observed.get("raised") is True or observed.get("state") == LifecycleState.INITIALIZED, \
        "initialize() returned with the agent still in {}".format(observed.get("state"))
    return


# --------------------------------------------------------------------------
# MYT-692
# --------------------------------------------------------------------------

def test_myt692_context_window_counts_unspaced_text_as_many_tokens():
    AgentRegistry.instance()._reset()
    try:
        agent = _SyncAgent(_config())
        agent._initialize_memory()
        minified_json = '{"k":"' + ("x" * 40000) + '"}'
        counted = agent.context_window._token_counter(minified_json)
        assert counted > 1000, "a 40 kB string without spaces counted as {} token(s)".format(counted)
    finally:
        AgentRegistry.instance()._reset()
    return


# --------------------------------------------------------------------------
# MYT-693
# --------------------------------------------------------------------------

def test_myt693_inspector_reports_registered_tools():
    AgentRegistry.instance()._reset()
    try:
        agent = _SyncAgent(_config())
        agent.register_tool(FileReadTool())
        names = DebugInspector(agent).get_tool_names()
        assert "file_read" in names, "inspector reports {}".format(names)
    finally:
        AgentRegistry.instance()._reset()
    return


def test_myt693_inspector_reports_memory_stores():
    AgentRegistry.instance()._reset()
    try:
        agent = _SyncAgent(_config())
        agent._initialize_memory()
        names = DebugInspector(agent).get_memory_store_names()
        assert "primary" in names, "inspector reports {}".format(names)
    finally:
        AgentRegistry.instance()._reset()
    return
