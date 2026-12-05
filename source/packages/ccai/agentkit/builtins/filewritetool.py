"""
    Built-in tool for writing content to a file.

    Provides the FileWriteTool class which writes string content to a file
    at a specified path and returns the number of bytes written.
"""

import os

from ccai.agentkit.builtins.workspacepath import resolve_workspace_path
from ccai.agentkit.tool import Tool
from ccai.agentkit.toolerrors import ToolExecutionError


class FileWriteTool(Tool):
    """
        Writes content to a file at the specified path.

        Accepts required file_path and content parameters, and an optional
        encoding parameter (defaulting to utf-8). Returns the number of
        bytes written. Raises ToolExecutionError for permission errors.

        The path comes from the model, so it is confined to the workspace root
        directory set by the application (MYT-202): a path outside the root, or any
        path when no root is configured, is refused.  ``unrestricted_workspace=True``
        is the explicit opt-out.

        :param tags: Optional dictionary of key-value tags.
        :param credential_names: Optional list of credential reference names.
        :param root_directory: The workspace root directory; relative paths are
            taken relative to it.
        :param unrestricted_workspace: Explicit opt-out that allows any path.
    """

    TOOL_NAME = "file_write"
    TOOL_DESCRIPTION = "Writes content to a file at the specified path."
    TOOL_VERSION = "1.0.0"

    INPUT_SCHEMA = {
        "parameters": [
            {
                "name": "file_path",
                "type": "string",
                "required": True,
                "description": "Path to the file to write.",
            },
            {
                "name": "content",
                "type": "string",
                "required": True,
                "description": "Content to write.",
            },
            {
                "name": "encoding",
                "type": "string",
                "required": False,
                "default": "utf-8",
                "description": "File encoding.",
            },
        ]
    }

    OUTPUT_SCHEMA = {
        "parameters": [
            {
                "name": "bytes_written",
                "type": "integer",
                "required": True,
                "description": "Number of bytes written.",
            },
        ]
    }

    def __init__(self, tags: dict = None, credential_names: list = None, *,
                 root_directory: str = None, unrestricted_workspace: bool = False) -> None:
        super().__init__(tags=tags, credential_names=credential_names)
        self._root_directory = root_directory
        self._unrestricted_workspace = unrestricted_workspace
        return

    @property
    def root_directory(self) -> str:
        """
            The workspace root directory that confines the paths this tool accepts.

            :returns: The root directory, or None.
        """
        return self._root_directory

    def execute(self, inputs: dict, credentials: dict = None) -> dict:
        """
            Writes content to the file specified by the inputs.

            :param inputs: Dictionary containing 'file_path', 'content', and optional 'encoding'.
            :param credentials: Optional dictionary of resolved credentials (unused).

            :returns: A dictionary with a 'bytes_written' key containing the byte count.

            :raises: ToolExecutionError
        """
        file_path = inputs["file_path"]
        content = inputs["content"]
        encoding = inputs.get("encoding", "utf-8")

        resolved_path = resolve_workspace_path(
            tool_name=self.TOOL_NAME, file_path=file_path, root_directory=self._root_directory,
            unrestricted_workspace=self._unrestricted_workspace)

        try:
            content_bytes = content.encode(encoding)
            with open(resolved_path, mode="wb") as file_handle:
                file_handle.write(content_bytes)
        except PermissionError as perm_err:
            err_msg_lines = [
                "Permission denied writing file: '{}'.".format(file_path),
                "DETAIL: {}".format(str(perm_err)),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(tool_name=self.TOOL_NAME, cause=PermissionError(err_msg)) from perm_err
        except (OSError, UnicodeError, LookupError) as write_err:
            err_msg_lines = [
                "Failed to write file: '{}'.".format(file_path),
                "DETAIL: {}: {}".format(type(write_err).__name__, str(write_err)),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(tool_name=self.TOOL_NAME, cause=OSError(err_msg)) from write_err

        bytes_written = len(content_bytes)

        rtnval = {"bytes_written": bytes_written}

        return rtnval
