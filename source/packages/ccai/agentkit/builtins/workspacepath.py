"""
    Resolves the file paths that the built-in file tools receive from the model
    against the workspace root directory set by the application.

    .. module:: ccai.agentkit.builtins.workspacepath
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Workspace confinement for the built-in file tools.
"""

import os

from ccai.agentkit.toolerrors import ToolExecutionError


def resolve_workspace_path(tool_name: str, file_path: str, root_directory: str,
                           unrestricted_workspace: bool) -> str:
    """
        Resolves a model-supplied file path and checks that it stays inside the
        workspace root directory.

        A relative path is taken relative to the root directory.  Symbolic links are
        resolved (``os.path.realpath``) before the check, so a link that points outside
        the root is refused too.

        :param tool_name: The name of the tool, for the error.
        :param file_path: The file path supplied as a tool input.
        :param root_directory: The workspace root directory, or None.
        :param unrestricted_workspace: The explicit opt-out that allows any path.

        :returns: The resolved absolute file path.

        :raises: ToolExecutionError
    """
    if unrestricted_workspace is True:
        rtnval = os.path.realpath(file_path)
        return rtnval

    if root_directory is None:
        err_msg_lines = [
            "No workspace root_directory is configured for this tool, so no path is allowed.",
            "Construct the tool with root_directory=<dir> (or unrestricted_workspace=True).",
            "PATH: {}".format(file_path),
        ]
        err_msg = os.linesep.join(err_msg_lines)
        raise ToolExecutionError(tool_name=tool_name, cause=PermissionError(err_msg))

    real_root = os.path.realpath(root_directory)
    candidate_path = os.path.join(real_root, file_path)
    real_path = os.path.realpath(candidate_path)

    is_inside = False
    try:
        is_inside = os.path.commonpath([real_root, real_path]) == real_root
    except ValueError:
        # Different drives on Windows.
        is_inside = False

    if is_inside is False:
        err_msg_lines = [
            "Path is outside the workspace root directory.",
            "PATH: {}".format(file_path),
            "ROOT DIRECTORY: {}".format(real_root),
        ]
        err_msg = os.linesep.join(err_msg_lines)
        raise ToolExecutionError(tool_name=tool_name, cause=PermissionError(err_msg))

    rtnval = real_path
    return rtnval
