"""
    Defines the AgentKitFactoryProtocol through which packages contribute
    plugins to the agent kit's extension points, and the discovery helper
    the Agent and the PlatformRuntime use to query them.

    Plugins are discovered with the suite's SuperFactory
    (``ccai.thisapp.wellknown.ConfiguredSuperFactorySingleton`` once the
    application has established its persona; see get_agentkit_super_factory). A package
    contributes plugins by defining, in a module under the ``ccai.factories``
    namespace (or a module named in the application's extension modules
    setting), a FactoryExtension class that implements this protocol::

        from ccai.extension.factory.factoryextension import FactoryExtension
        from ccai.agentkit.agentkitfactoryprotocol import AgentKitFactoryProtocol

        class MyAgentKitFactory(FactoryExtension, AgentKitFactoryProtocol):

            @classmethod
            def get_agentkit_extensions(cls, extension_point: str) -> list:
                if extension_point == "ccai.agentkit.tools":
                    return [MyTool()]
                return []

    The extension point names are:

    - ``ccai.agentkit.tools``: Tool instances.
    - ``ccai.agentkit.transports``: Transport classes.
    - ``ccai.agentkit.message_serializers``: MessageSerializer classes.
    - ``ccai.agentkit.llm_providers``: LLMProvider classes.
    - ``ccai.agentkit.memory_backends``: MemoryStore classes.
    - ``ccai.agentkit.workflow_steps``: WorkflowStep classes.
    - ``ccai.agentkit.platform.adapters``: PlatformAdapter classes.

    (MYT-027: the agent kit used to import a ``ccai.extension.ExtensionPoint``
    that codecraftai-extension does not provide, so no plugin was ever
    discovered.)
"""

import importlib
import logging
import threading

from ccai.extension.factory.factoryprotocolbase import FactoryProtocolBase


logger = logging.getLogger("ccai.agentkit.extensions")

# The modules whose absence means that plugin discovery is not available.
_DISCOVERY_MODULE_NAMES = (
    "ccai", "ccai.extension", "ccai.extension.factory", "ccai.extension.factory.superfactory",
    "ccai.thisapp", "ccai.thisapp.persona", "ccai.thisapp.wellknown"
)

# The SuperFactory used while the application has not established its persona.
_UNCONFIGURED_SUPER_FACTORY = None
_UNCONFIGURED_SUPER_FACTORY_LOCK = threading.Lock()


class ExtensionSupportNotInstalledError(ImportError):
    """
        Raised by query_agentkit_extensions when the packages that provide
        plugin discovery (codecraftai-extension, codecraftai-foundations) are
        not installed.
    """


class AgentKitFactoryProtocol(FactoryProtocolBase):
    """
        The factory protocol through which a FactoryExtension contributes
        plugins to the agent kit's extension points.
    """

    factory_protocol_name = "codecraftai-agentkit-extensions"

    @classmethod
    def get_agentkit_extensions(cls, extension_point: str) -> list:
        """
            Returns the plugins this factory contributes to an extension point.

            :param extension_point: The extension point name, for example
                ``ccai.agentkit.tools``.

            :returns: A list of plugin entries (classes or instances, as the
                extension point expects); an empty list when the factory has
                nothing for the extension point.
        """
        rtnval = []
        return rtnval


def _import_discovery_module(module_name: str):
    """
        Imports a module that plugin discovery needs.

        :param module_name: The module name.

        :returns: The module.
        :raises: ExtensionSupportNotInstalledError when the module is not installed.
    """
    try:
        rtnval = importlib.import_module(module_name)
    except ModuleNotFoundError as not_found:
        if not_found.name not in _DISCOVERY_MODULE_NAMES:
            raise
        errmsg = "Plugin discovery needs the module '{}', which is not installed.".format(module_name)
        raise ExtensionSupportNotInstalledError(errmsg, name=not_found.name) from not_found

    return rtnval


def get_agentkit_super_factory():
    """
        Returns the SuperFactory that plugin discovery uses.

        When the application has established its persona
        (``ccai.thisapp.persona.establish_app_persona``) this is the suite's
        ``ConfiguredSuperFactorySingleton``, which also loads the extension modules
        the application configures. Otherwise it is a SuperFactory over the
        ``ccai.factories`` namespace, created once, so that agents also work in
        applications that do not establish a persona.

        :returns: The SuperFactory instance.
        :raises: ExtensionSupportNotInstalledError when codecraftai-extension or
            codecraftai-foundations is not installed.
    """
    global _UNCONFIGURED_SUPER_FACTORY

    persona_module = _import_discovery_module("ccai.thisapp.persona")

    if persona_module.APP_PERSONA_ESTABLISHED:
        wellknown_module = _import_discovery_module("ccai.thisapp.wellknown")
        rtnval = wellknown_module.ConfiguredSuperFactorySingleton()
        return rtnval

    with _UNCONFIGURED_SUPER_FACTORY_LOCK:
        if _UNCONFIGURED_SUPER_FACTORY is None:
            superfactory_module = _import_discovery_module("ccai.extension.factory.superfactory")
            _UNCONFIGURED_SUPER_FACTORY = superfactory_module.SuperFactory([])
        rtnval = _UNCONFIGURED_SUPER_FACTORY

    return rtnval


def query_agentkit_extensions(extension_point: str) -> list:
    """
        Returns the plugin entries contributed to an agent kit extension point
        by every factory that implements AgentKitFactoryProtocol.

        A factory may return a list of entries or a single entry; None and
        empty results are skipped.

        For compatibility, when the installed ``ccai.extension`` module provides
        an ``ExtensionPoint`` type (the entry-point API the agent kit was first
        written against), that type is queried instead.

        :param extension_point: The extension point name, for example
            ``ccai.agentkit.tools``.

        :returns: The list of discovered plugin entries.
        :raises: ExtensionSupportNotInstalledError when codecraftai-extension or
            codecraftai-foundations is not installed.
    """
    extension_module = _import_discovery_module("ccai.extension")

    legacy_extension_point_type = getattr(extension_module, "ExtensionPoint", None)
    if legacy_extension_point_type is not None:
        rtnval = list(legacy_extension_point_type(extension_point).query())
        return rtnval

    super_factory = get_agentkit_super_factory()

    factory_results = super_factory.create_instance_for_each(
        AgentKitFactoryProtocol.get_agentkit_extensions, extension_point
    )

    discovered = []
    for factory_result in factory_results:
        if factory_result is None:
            continue
        if isinstance(factory_result, (list, tuple)):
            discovered.extend(entry for entry in factory_result if entry is not None)
        else:
            discovered.append(factory_result)

    logger.debug("Extension point '%s': %d plugin(s) discovered.", extension_point, len(discovered))

    rtnval = discovered
    return rtnval
