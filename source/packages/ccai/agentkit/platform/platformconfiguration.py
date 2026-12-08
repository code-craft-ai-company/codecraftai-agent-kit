"""
    Defines the PlatformConfiguration class for declarative platform-specific
    settings including platform type, region, credential references, service
    endpoint overrides, and platform-specific options.

    Supports serialization to and from dictionary, JSON, and YAML
    representations. Integrates with codecraftai-credentials for credential
    resolution and codecraftai-this-app for file path resolution.

    .. module:: ccai.agentkit.platform.platformconfiguration
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Declarative platform configuration with JSON/YAML serialization.
"""

import json
import logging
import os
import urllib.parse

from typing import Any
from typing import Dict
from typing import List
from typing import Optional

import yaml

from ccai.agentkit.errors import ConfigurationError
from ccai.agentkit.platform.platformtype import PlatformType
from ccai.agentkit.appcontextpaths import resolve_app_context_path


logger = logging.getLogger("ccai.agentkit.platform.configuration")


class PlatformConfiguration:
    """
        Configuration object defining platform-specific settings including
        platform type, region, credential references, service endpoint
        overrides, and platform-specific options.

        :param platform_type: The target PlatformType value.
        :param region: An optional region string.
        :param credential_references: An optional list of credential reference names.
        :param service_endpoint_overrides: An optional dictionary mapping service
            names to endpoint URLs.
        :param options: An optional dictionary of platform-specific options.
        :param function_trigger_urls: An optional dictionary mapping a function name to
            the HTTPS trigger URL the compute service posts to when that function is
            invoked (Azure Functions, GCP Cloud Functions).
        :param function_trigger_url_template: An optional URL template used for a function
            that has no entry in ``function_trigger_urls``; the ``{function_name}``
            placeholder is replaced with the URL-quoted function name, for example
            ``"https://myapp.azurewebsites.net/api/{function_name}"``.

        A trigger URL must use ``https``; ``http`` is accepted only when the option
        ``allow_cleartext_credentials`` is True (a local emulator, for example), because the
        invocation carries a function key or an ID token. Put no key in a trigger URL
        (no ``?code=...``): the Azure function key comes from a credential reference.

        :raises: ConfigurationError when a function trigger field has the wrong shape.
    """

    REQUIRED_FIELDS = ["platform_type"]

    # The placeholder replaced in function_trigger_url_template.
    FUNCTION_NAME_PLACEHOLDER = "{function_name}"

    def __init__(self, platform_type: PlatformType, region: Optional[str] = None,
                 credential_references: Optional[List[str]] = None,
                 service_endpoint_overrides: Optional[Dict[str, str]] = None,
                 options: Optional[Dict[str, Any]] = None,
                 function_trigger_urls: Optional[Dict[str, str]] = None,
                 function_trigger_url_template: Optional[str] = None) -> None:
        self._platform_type = platform_type
        self._region = region
        self._credential_references = list(credential_references) if credential_references is not None else []
        self._service_endpoint_overrides = dict(service_endpoint_overrides) if service_endpoint_overrides is not None else {}
        self._options = dict(options) if options is not None else {}
        self._function_trigger_urls = self._validate_function_trigger_urls(function_trigger_urls)
        self._function_trigger_url_template = self._validate_function_trigger_url_template(
            function_trigger_url_template
        )
        self._resolved_credentials = {}
        return

    @classmethod
    def _validate_function_trigger_urls(cls, function_trigger_urls: Optional[Dict[str, str]]) -> Dict[str, str]:
        """
            Validates the function_trigger_urls field and returns a copy of it.

            :param function_trigger_urls: The configured mapping of function name to trigger URL, or None.

            :returns: A dictionary mapping function names to trigger URLs.
            :raises: ConfigurationError
        """
        rtnval = {}

        if function_trigger_urls is None:
            return rtnval

        if not isinstance(function_trigger_urls, dict):
            err_msg_lines = [
                "The platform configuration field 'function_trigger_urls' must be a mapping of function name to trigger URL.",
                "  Type given: {}".format(type(function_trigger_urls).__name__)
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg)

        for function_name, trigger_url in function_trigger_urls.items():
            is_valid_entry = isinstance(function_name, str) and len(function_name) > 0 \
                and isinstance(trigger_url, str) and len(trigger_url.strip()) > 0
            if not is_valid_entry:
                err_msg_lines = [
                    "Each 'function_trigger_urls' entry must map a non-empty function name to a non-empty URL string.",
                    "  Function name: {!r}".format(function_name)
                ]
                err_msg = os.linesep.join(err_msg_lines)
                raise ConfigurationError(err_msg)
            rtnval[function_name] = trigger_url.strip()

        return rtnval

    @classmethod
    def _validate_function_trigger_url_template(cls, function_trigger_url_template: Optional[str]) -> Optional[str]:
        """
            Validates the function_trigger_url_template field.

            :param function_trigger_url_template: The configured template, or None.

            :returns: The template string or None.
            :raises: ConfigurationError
        """
        if function_trigger_url_template is None:
            return None

        is_valid = isinstance(function_trigger_url_template, str) \
            and cls.FUNCTION_NAME_PLACEHOLDER in function_trigger_url_template
        if not is_valid:
            err_msg_lines = [
                "The platform configuration field 'function_trigger_url_template' must be a string containing {!r}.".format(
                    cls.FUNCTION_NAME_PLACEHOLDER),
                "  Value given: {!r}".format(function_trigger_url_template)
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg)

        rtnval = function_trigger_url_template.strip()
        return rtnval

    @property
    def platform_type(self) -> PlatformType:
        """
            The target platform type.

            :returns: The PlatformType value.
        """
        rtnval = self._platform_type
        return rtnval

    @property
    def region(self) -> Optional[str]:
        """
            The optional region string.

            :returns: The region string or None.
        """
        rtnval = self._region
        return rtnval

    @property
    def credential_references(self) -> List[str]:
        """
            A defensive copy of the credential reference names list.

            :returns: A list of credential reference name strings.
        """
        rtnval = list(self._credential_references)
        return rtnval

    @property
    def service_endpoint_overrides(self) -> Dict[str, str]:
        """
            A defensive copy of the service endpoint overrides dictionary.

            :returns: A dictionary mapping service names to endpoint URLs.
        """
        rtnval = dict(self._service_endpoint_overrides)
        return rtnval

    @property
    def options(self) -> Dict[str, Any]:
        """
            A defensive copy of the platform-specific options dictionary.

            :returns: A dictionary of platform-specific options.
        """
        rtnval = dict(self._options)
        return rtnval

    @property
    def function_trigger_urls(self) -> Dict[str, str]:
        """
            A defensive copy of the mapping of function name to HTTPS trigger URL.

            :returns: A dictionary mapping function names to trigger URLs.
        """
        rtnval = dict(self._function_trigger_urls)
        return rtnval

    @property
    def function_trigger_url_template(self) -> Optional[str]:
        """
            The optional trigger URL template containing the ``{function_name}`` placeholder.

            :returns: The template string or None.
        """
        rtnval = self._function_trigger_url_template
        return rtnval

    def resolve_function_trigger_url(self, function_name: str) -> str:
        """
            Returns the HTTPS trigger URL for a function: its ``function_trigger_urls`` entry
            when there is one, otherwise ``function_trigger_url_template`` with the
            ``{function_name}`` placeholder replaced by the URL-quoted function name.

            The URL must be an absolute ``https`` URL; ``http`` is accepted only when the
            option ``allow_cleartext_credentials`` is True.

            :param function_name: The name of the function to invoke.

            :returns: The trigger URL string.
            :raises: ConfigurationError when no trigger URL is configured for the function
                or the URL is not an acceptable absolute URL.
        """
        if function_name in self._function_trigger_urls:
            trigger_url = self._function_trigger_urls[function_name]
            source_field = "function_trigger_urls[{!r}]".format(function_name)
        elif self._function_trigger_url_template is not None:
            quoted_name = urllib.parse.quote(function_name, safe="")
            trigger_url = self._function_trigger_url_template.replace(self.FUNCTION_NAME_PLACEHOLDER, quoted_name)
            source_field = "function_trigger_url_template"
        else:
            err_msg_lines = [
                "No HTTPS trigger URL is configured for the function.",
                "  Function name: {!r}".format(function_name),
                "  Platform type: {!r}".format(self._platform_type.to_string()),
                "  Set the platform configuration field 'function_trigger_urls' (function name -> trigger URL)",
                "  or 'function_trigger_url_template' (a URL containing '{function_name}')."
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg)

        parsed = urllib.parse.urlsplit(trigger_url)
        allow_cleartext = self._options.get("allow_cleartext_credentials", False) is True

        allowed_schemes = ("https", "http") if allow_cleartext else ("https",)
        if parsed.scheme.lower() not in allowed_schemes or len(parsed.netloc) == 0:
            display_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
            err_msg_lines = [
                "The trigger URL configured for the function is not an acceptable absolute URL.",
                "  Function name: {!r}".format(function_name),
                "  Configured by: {}".format(source_field),
                "  URL (query omitted): {!r}".format(display_url),
                "  Allowed schemes: {}".format(list(allowed_schemes)),
                "  An 'http' trigger URL needs the option 'allow_cleartext_credentials': True, because the",
                "  invocation carries a function key or an ID token."
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg)

        rtnval = trigger_url
        return rtnval

    @property
    def resolved_credentials(self) -> dict:
        """
            A defensive copy of the resolved credentials dictionary.

            :returns: A dictionary mapping credential names to resolved values.
        """
        rtnval = dict(self._resolved_credentials)
        return rtnval

    def resolve_credentials(self, credential_resolver) -> None:
        """
            Resolves each credential reference through the credential resolver.

            The credential_resolver is expected to provide a lookup_credential
            method that accepts a credential name and returns the resolved
            credential object.

            :param credential_resolver: The credential resolution service.

            :raises: ConfigurationError
        """
        resolved = {}

        for cred_name in self._credential_references:
            try:
                resolved_cred = credential_resolver.lookup_credential(cred_name)
            # A core ccai.errors ConfigurationError (e.g. a missing vault key)
            # derives from BaseException and deliberately passes through this
            # handler: a wrong configuration must terminate the run.
            except Exception as exc:
                err_msg_lines = [
                    "Failed to resolve credential reference."
                ]
                err_msg_lines.append("  Credential name: {!r}".format(cred_name))
                err_msg_lines.append("  Platform type: {!r}".format(self._platform_type.to_string()))
                err_msg = os.linesep.join(err_msg_lines)
                raise ConfigurationError(err_msg, cause=exc)

            if resolved_cred is None:
                err_msg_lines = [
                    "Unresolvable credential reference."
                ]
                err_msg_lines.append("  Credential name: {!r}".format(cred_name))
                err_msg_lines.append("  Platform type: {!r}".format(self._platform_type.to_string()))
                err_msg = os.linesep.join(err_msg_lines)
                raise ConfigurationError(err_msg)

            resolved[cred_name] = resolved_cred

        self._resolved_credentials = resolved
        logger.info(
            "Resolved %d credential reference(s) for platform '%s'.",
            len(resolved), self._platform_type.to_string()
        )
        return

    def as_dict(self) -> dict:
        """
            Returns a dictionary representation of the configuration,
            excluding resolved credential values.

            :returns: A dictionary containing the configuration fields.
        """
        rtnval = {
            "platform_type": self._platform_type.to_string(),
        }

        if self._region is not None:
            rtnval["region"] = self._region

        if len(self._credential_references) > 0:
            rtnval["credential_references"] = list(self._credential_references)

        if len(self._service_endpoint_overrides) > 0:
            rtnval["service_endpoint_overrides"] = dict(self._service_endpoint_overrides)

        if len(self._options) > 0:
            rtnval["options"] = dict(self._options)

        if len(self._function_trigger_urls) > 0:
            rtnval["function_trigger_urls"] = dict(self._function_trigger_urls)

        if self._function_trigger_url_template is not None:
            rtnval["function_trigger_url_template"] = self._function_trigger_url_template

        return rtnval

    def to_json(self) -> str:
        """
            Returns a JSON string representation of the configuration,
            excluding resolved credential values.

            :returns: A JSON string.
        """
        data = self.as_dict()
        rtnval = json.dumps(data)
        return rtnval

    def to_yaml(self) -> str:
        """
            Returns a YAML string representation of the configuration,
            excluding resolved credential values.

            :returns: A YAML string.
        """
        data = self.as_dict()
        rtnval = yaml.dump(data, default_flow_style=False)
        return rtnval

    @classmethod
    def from_dict(cls, data: dict) -> "PlatformConfiguration":
        """
            Constructs a PlatformConfiguration from a dictionary.

            Validates that all required fields are present and raises
            ConfigurationError when required fields are missing.

            :param data: Dictionary containing configuration fields.

            :returns: A PlatformConfiguration instance.
            :raises: ConfigurationError
        """
        for field_name in cls.REQUIRED_FIELDS:
            if field_name not in data:
                err_msg_lines = [
                    "Missing required field in platform configuration."
                ]
                err_msg_lines.append("  Required field: {!r}".format(field_name))
                err_msg_lines.append("  Required fields: {}".format(cls.REQUIRED_FIELDS))
                err_msg = os.linesep.join(err_msg_lines)
                raise ConfigurationError(err_msg)

        platform_type_str = data["platform_type"]

        # Validate the configured value here so a bad value is reported as the
        # ConfigurationError it is; PlatformType.from_string raises SemanticError,
        # which must never be translated.
        valid_values = [member.value for member in PlatformType]
        is_valid_value = isinstance(platform_type_str, str) and platform_type_str.strip().lower() in valid_values
        if not is_valid_value:
            err_msg_lines = [
                "Invalid platform_type value in configuration."
            ]
            err_msg_lines.append("  Value: {!r}".format(platform_type_str))
            err_msg_lines.append("  Valid platform types: {}".format(valid_values))
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg)

        platform_type = PlatformType.from_string(platform_type_str)

        region = data.get("region", None)
        credential_references = data.get("credential_references", None)
        service_endpoint_overrides = data.get("service_endpoint_overrides", None)
        options = data.get("options", None)
        function_trigger_urls = data.get("function_trigger_urls", None)
        function_trigger_url_template = data.get("function_trigger_url_template", None)

        rtnval = cls(
            platform_type=platform_type,
            region=region,
            credential_references=credential_references,
            service_endpoint_overrides=service_endpoint_overrides,
            options=options,
            function_trigger_urls=function_trigger_urls,
            function_trigger_url_template=function_trigger_url_template
        )
        return rtnval

    @classmethod
    def from_json(cls, json_str: str) -> "PlatformConfiguration":
        """
            Deserializes a JSON string into a PlatformConfiguration instance.

            :param json_str: A JSON string containing configuration fields.

            :returns: A PlatformConfiguration instance.
            :raises: ConfigurationError
        """
        try:
            data = json.loads(json_str)
        except (json.JSONDecodeError, TypeError) as exc:
            err_msg_lines = [
                "Failed to parse JSON platform configuration string."
            ]
            err_msg_lines.append("  Error: {}".format(str(exc)))
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg, cause=exc)

        rtnval = cls.from_dict(data)
        return rtnval

    @classmethod
    def from_yaml(cls, yaml_str: str) -> "PlatformConfiguration":
        """
            Deserializes a YAML string into a PlatformConfiguration instance.

            :param yaml_str: A YAML string containing configuration fields.

            :returns: A PlatformConfiguration instance.
            :raises: ConfigurationError
        """
        try:
            data = yaml.safe_load(yaml_str)
        except yaml.YAMLError as exc:
            err_msg_lines = [
                "Failed to parse YAML platform configuration string."
            ]
            err_msg_lines.append("  Error: {}".format(str(exc)))
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg, cause=exc)

        rtnval = cls.from_dict(data)
        return rtnval

    @classmethod
    def from_json_file(cls, file_path: str, app_context=None) -> "PlatformConfiguration":
        """
            Loads configuration from a JSON file, resolving the path relative
            to the AppContext directory when provided.

            :param file_path: Path to the JSON configuration file.
            :param app_context: Optional AppContext for path resolution.

            :returns: A PlatformConfiguration instance.
            :raises: ConfigurationError
        """
        resolved_path = resolve_app_context_path(file_path, app_context)

        try:
            with open(resolved_path, "r") as file_handle:
                json_str = file_handle.read()
        except (OSError, IOError) as exc:
            err_msg_lines = [
                "Failed to read JSON platform configuration file."
            ]
            err_msg_lines.append("  File path: {!r}".format(resolved_path))
            err_msg_lines.append("  Error: {}".format(str(exc)))
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg, cause=exc)

        rtnval = cls.from_json(json_str)
        logger.info(
            "Loaded PlatformConfiguration from JSON file: path=%s, platform=%s",
            resolved_path, rtnval.platform_type.to_string()
        )
        return rtnval

    @classmethod
    def from_yaml_file(cls, file_path: str, app_context=None) -> "PlatformConfiguration":
        """
            Loads configuration from a YAML file, resolving the path relative
            to the AppContext directory when provided.

            :param file_path: Path to the YAML configuration file.
            :param app_context: Optional AppContext for path resolution.

            :returns: A PlatformConfiguration instance.
            :raises: ConfigurationError
        """
        resolved_path = resolve_app_context_path(file_path, app_context)

        try:
            with open(resolved_path, "r") as file_handle:
                yaml_str = file_handle.read()
        except (OSError, IOError) as exc:
            err_msg_lines = [
                "Failed to read YAML platform configuration file."
            ]
            err_msg_lines.append("  File path: {!r}".format(resolved_path))
            err_msg_lines.append("  Error: {}".format(str(exc)))
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg, cause=exc)

        rtnval = cls.from_yaml(yaml_str)
        logger.info(
            "Loaded PlatformConfiguration from YAML file: path=%s, platform=%s",
            resolved_path, rtnval.platform_type.to_string()
        )
        return rtnval

    def __repr__(self) -> str:
        """
            Returns a detailed string representation including class name,
            platform type, and region.

            :returns: A repr string for debugging.
        """
        rtnval = "PlatformConfiguration(platform_type={}, region={})".format(
            self._platform_type.to_string(), self._region
        )
        return rtnval

    def __str__(self) -> str:
        """
            Returns a human-readable summary including the platform type,
            region, and the count of service endpoint overrides.

            :returns: A human-readable string.
        """
        override_count = len(self._service_endpoint_overrides)
        rtnval = "PlatformConfiguration(platform_type={}, region={}, endpoint_overrides={})".format(
            self._platform_type.to_string(), self._region, override_count
        )
        return rtnval
