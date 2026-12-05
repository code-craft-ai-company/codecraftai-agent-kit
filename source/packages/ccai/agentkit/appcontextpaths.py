"""
    Resolves file paths that configuration loaders and file exporters receive
    relative to an application context.

    The agent kit's ``from_json_file`` / ``from_yaml_file`` loaders and the
    File*Exporter classes accept an optional ``app_context`` object. A relative
    file path is resolved against the context's configuration directory, which
    the context provides as the ``configuration`` attribute (canonical). For
    compatibility, a context that provides ``directory`` or ``home_directory``
    instead is accepted too (MYT-852: the loaders used to disagree on the
    attribute name).
"""

import os

from ccai.agentkit.errors import ConfigurationError


# The app_context attributes that name the configuration directory, in order of
# preference: 'configuration' is canonical, the others are accepted for compatibility.
APP_CONTEXT_DIRECTORY_ATTRIBUTES = ("configuration", "directory", "home_directory")


def resolve_app_context_directory(app_context) -> str:
    """
        Returns the configuration directory an application context provides.

        :param app_context: The application context object.

        :returns: The directory path.
        :raises ConfigurationError: When the context provides none of the
            attributes in APP_CONTEXT_DIRECTORY_ATTRIBUTES as a path.
    """
    for attribute_name in APP_CONTEXT_DIRECTORY_ATTRIBUTES:
        directory = getattr(app_context, attribute_name, None)
        if isinstance(directory, (str, os.PathLike)):
            rtnval = os.fspath(directory)
            return rtnval

    errmsg = (
        "The app_context {!r} provides no configuration directory: expected a path in "
        "one of the attributes {}."
    ).format(app_context, ", ".join(APP_CONTEXT_DIRECTORY_ATTRIBUTES))
    raise ConfigurationError(errmsg)


def resolve_app_context_path(file_path: str, app_context) -> str:
    """
        Resolves a file path against an application context's configuration
        directory. An absolute file path is returned unchanged, as is any path
        when no application context is given.

        :param file_path: The file path.
        :param app_context: The application context object, or None.

        :returns: The resolved file path.
        :raises ConfigurationError: When the context provides no configuration
            directory (see resolve_app_context_directory).
    """
    if app_context is None:
        return file_path

    base_dir = resolve_app_context_directory(app_context)
    rtnval = os.path.join(base_dir, file_path)
    return rtnval
