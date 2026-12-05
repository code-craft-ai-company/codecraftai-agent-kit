"""
    Defines the ConfigurationSerializer class for serializing and deserializing
    configuration dictionaries to and from JSON and YAML formats.

    The ConfigurationSerializer provides round-trip fidelity for configuration
    data and excludes resolved credential values from serialized output to
    prevent accidental credential leakage.
"""

import json
import re

from ccai.agentkit.errors import ConfigurationError

try:
    import yaml
    YAML_AVAILABLE = True
except ImportError:
    YAML_AVAILABLE = False


# Keys containing any of these substrings (case-insensitive) are treated as
# credential keys and their values are redacted during serialization.
_CREDENTIAL_KEY_PATTERNS = ("credential", "secret", "password", "passwd", "passphrase",
                            "authorization", "connection_string", "connectionstring")

# Keys whose last word is one of these (``auth_token``, ``api_key``, ``dsn``) are
# credential keys too.  Matching the last word keeps ``max_tokens`` and
# ``token_usage`` readable.
_CREDENTIAL_KEY_LAST_WORDS = ("token", "key", "dsn", "apikey", "accesskey", "privatekey")

# Separators between the words of a key name.
_KEY_WORD_SEPARATOR = re.compile(r"[^a-z0-9]+")

# Placeholder string used to replace redacted credential values.
_REDACTED_PLACEHOLDER = "[REDACTED]"


class ConfigurationSerializer:
    """
        Serializes and deserializes configuration dictionaries to and from
        JSON and YAML formats with round-trip fidelity.
        Excludes resolved credential values from serialized output.
    """

    def to_json(self, configuration: dict) -> str:
        """
            Serializes a configuration dictionary to a JSON string.
            Credential values are filtered out and replaced with a
            redacted placeholder before serialization.

            :param configuration: The configuration dictionary.

            :returns: A JSON string representation.
        """
        filtered = self._filter_credentials(configuration)
        json_str = json.dumps(filtered)
        return json_str

    def from_json(self, json_str: str) -> dict:
        """
            Deserializes a JSON string to a configuration dictionary.

            :param json_str: The JSON string.

            :returns: A configuration dictionary.
            :raises: ConfigurationError
        """
        try:
            result = json.loads(json_str)
        except (json.JSONDecodeError, TypeError) as err:
            errmsg = "Failed to parse JSON configuration: {}".format(str(err))
            raise ConfigurationError(errmsg, cause=err) from err

        return result

    def to_yaml(self, configuration: dict) -> str:
        """
            Serializes a configuration dictionary to a YAML string.
            Credential values are filtered out and replaced with a
            redacted placeholder before serialization.

            :param configuration: The configuration dictionary.

            :returns: A YAML string representation.
            :raises: ConfigurationError
        """
        if YAML_AVAILABLE is not True:
            errmsg = "PyYAML is not available. Install PyYAML to use YAML serialization."
            raise ConfigurationError(errmsg)

        filtered = self._filter_credentials(configuration)
        yaml_str = yaml.dump(filtered, default_flow_style=False)
        return yaml_str

    def from_yaml(self, yaml_str: str) -> dict:
        """
            Deserializes a YAML string to a configuration dictionary.

            :param yaml_str: The YAML string.

            :returns: A configuration dictionary.
            :raises: ConfigurationError
        """
        if YAML_AVAILABLE is not True:
            errmsg = "PyYAML is not available. Install PyYAML to use YAML deserialization."
            raise ConfigurationError(errmsg)

        try:
            result = yaml.safe_load(yaml_str)
        except yaml.YAMLError as err:
            errmsg = "Failed to parse YAML configuration: {}".format(str(err))
            raise ConfigurationError(errmsg, cause=err) from err

        if result is None:
            result = {}

        return result

    def _filter_credentials(self, configuration: dict) -> dict:
        """
            Recursively filters credential values from a configuration dictionary.
            Keys that name a credential (see :meth:`_is_credential_key`) are replaced
            with a redacted placeholder. Values that are dicts containing a '_resolved'
            key are also replaced with the redacted placeholder. Dictionaries inside
            lists and tuples are filtered as well.

            :param configuration: The configuration dictionary to filter.

            :returns: A new dictionary with credential values redacted.
        """
        filtered = {}

        for key, value in configuration.items():
            is_credential_key = self._is_credential_key(str(key))

            if is_credential_key is True:
                filtered[key] = _REDACTED_PLACEHOLDER
                continue

            filtered[key] = self._filter_value(value)

        return filtered

    def _filter_value(self, value):
        """
            Filters credential values from one configuration value.

            :param value: The configuration value (dict, list, tuple or scalar).

            :returns: The value with credential values redacted.
        """
        rtnval = value

        if isinstance(value, dict):
            if "_resolved" in value:
                rtnval = _REDACTED_PLACEHOLDER
            else:
                rtnval = self._filter_credentials(value)
        elif isinstance(value, (list, tuple)):
            rtnval = [self._filter_value(item) for item in value]

        return rtnval

    def _is_credential_key(self, key: str) -> bool:
        """
            Determines whether a configuration key names a credential.

            :param key: The configuration key.

            :returns: True when the key's value must be redacted.
        """
        key_lower = key.lower()

        is_credential_key = False

        for pattern in _CREDENTIAL_KEY_PATTERNS:
            if pattern in key_lower:
                is_credential_key = True
                break

        if is_credential_key is False:
            key_words = [word for word in _KEY_WORD_SEPARATOR.split(key_lower) if len(word) > 0]
            if len(key_words) > 0:
                last_word = key_words[-1]
                if last_word in _CREDENTIAL_KEY_LAST_WORDS or last_word.endswith("token"):
                    is_credential_key = True

        return is_credential_key

    def __repr__(self) -> str:
        """
            Returns a detailed string representation including the class name.

            :returns: A repr string for debugging.
        """
        repr_str = "ConfigurationSerializer()"
        return repr_str

    def __str__(self) -> str:
        """
            Returns a human-readable summary including the supported format names.

            :returns: A human-readable string.
        """
        str_val = "ConfigurationSerializer (formats: json, yaml)"
        return str_val
