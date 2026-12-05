"""
    Defines the version ordering the agent kit registries use to find the
    latest version of a named item (PromptTemplateRegistry, WorkflowRegistry).

    Versions are ordered semantically, not as text (MYT-697), so "1.10.0" is
    later than "1.9.0". The rules:

    - Build metadata after the first '+' is ignored for ordering.
    - The part after the first '-' is a pre-release; a release with a
      pre-release sorts before the same release without one
      ("1.0.0-rc.1" < "1.0.0").
    - The release and the pre-release are split on '.' into parts and compared
      part by part. Numeric parts compare as numbers; a non-numeric part sorts
      after every numeric part and non-numeric parts compare as text (the
      semver rule for pre-release identifiers), so "1.x" > "1.9".
    - When one version's parts are a prefix of the other's, the shorter
      version sorts first ("1.10" < "1.10.0").
    - Versions that are still equal are ordered by their full text, so the
      order is total and deterministic.
"""


def _part_key(part: str) -> tuple:
    """
        Returns the ordering key of one dot-separated version part.

        :param part: The version part.

        :returns: A key tuple; numeric parts sort before non-numeric parts.
    """
    if part.isdigit():
        rtnval = (0, int(part), "")
    else:
        rtnval = (1, 0, part)
    return rtnval


def version_sort_key(version: str) -> tuple:
    """
        Returns a key that orders version strings semantically (see the module
        documentation).

        :param version: The version string.

        :returns: A key tuple usable with sorted() / max().
    """
    version_text = str(version)
    main_part, _, _ = version_text.partition("+")
    release, has_pre_release, pre_release = main_part.partition("-")

    release_key = tuple(_part_key(part) for part in release.split("."))

    if has_pre_release:
        pre_release_key = (0, tuple(_part_key(part) for part in pre_release.split(".")))
    else:
        pre_release_key = (1, ())

    rtnval = (release_key, pre_release_key, version_text)
    return rtnval
