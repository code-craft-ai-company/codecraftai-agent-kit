"""
    Builds the file names that the file-based stores (FileMemoryStore,
    FileDeadLetterStore) use for their entries, refusing identifiers that would
    address a file outside the store directory (MYT-659).
"""

from ccai.agentkit.errors import SemanticError


# Characters that may not appear in an entry identifier used as a file name.
_UNSAFE_IDENTIFIER_CHARACTERS = ("/", "\\", "\0", ":")


def identifier_json_filename(identifier: str) -> str:
    """
        Returns the '<identifier>.json' file name for an entry identifier.

        :param identifier: The entry identifier.

        :returns: The file name.
        :raises SemanticError: When the identifier is empty, is '.' or '..', or
            contains a path separator, ':' or NUL.
    """
    is_safe = isinstance(identifier, str) and len(identifier) > 0 \
        and identifier not in (".", "..") \
        and not any(character in identifier for character in _UNSAFE_IDENTIFIER_CHARACTERS)

    if not is_safe:
        errmsg = (
            "The entry identifier {!r} cannot be used as a file name: it must be non-empty, "
            "not '.' or '..', and contain no '/', '\\\\', ':' or NUL."
        ).format(identifier)
        raise SemanticError(errmsg)

    rtnval = "{}.json".format(identifier)
    return rtnval
