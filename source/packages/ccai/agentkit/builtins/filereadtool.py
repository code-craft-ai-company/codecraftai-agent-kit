"""
    Built-in tool for reading file contents.

    Provides the FileReadTool class which reads the contents of a file
    at a specified path and returns the content as a string.
"""

import os

from ccai.agentkit.builtins.workspacepath import resolve_workspace_path
from ccai.agentkit.tool import Tool
from ccai.agentkit.toolerrors import ToolExecutionError

DEFAULT_MAX_READ_BYTES = 10 * 1024 * 1024


class FileReadTool(Tool):
    """
        Reads the contents of a file at the specified path.

        Accepts a required file_path parameter and an optional encoding
        parameter (defaulting to utf-8). Returns the file contents as
        a string. Raises ToolExecutionError for file-not-found, permission,
        other operating-system and decoding errors.

        The path comes from the model, so it is confined to the workspace root
        directory set by the application (MYT-202): a path outside the root, or any
        path when no root is configured, is refused.  ``unrestricted_workspace=True``
        is the explicit opt-out.

        :param tags: Optional dictionary of key-value tags.
        :param credential_names: Optional list of credential reference names.
        :param root_directory: The workspace root directory; relative paths are
            taken relative to it.
        :param unrestricted_workspace: Explicit opt-out that allows any path.
        :param max_read_bytes: The largest file content that is read.
    """

    TOOL_NAME = "file_read"
    TOOL_DESCRIPTION = "Reads the contents of a file at the specified path."
    TOOL_VERSION = "1.0.0"

    INPUT_SCHEMA = {
        "parameters": [
            {
                "name": "file_path",
                "type": "string",
                "required": True,
                "description": "Path to the file to read.",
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
                "name": "content",
                "type": "string",
                "required": True,
                "description": "File contents.",
            },
        ]
    }

    def __init__(self, tags: dict = None, credential_names: list = None, *,
                 root_directory: str = None, unrestricted_workspace: bool = False,
                 max_read_bytes: int = DEFAULT_MAX_READ_BYTES) -> None:
        super().__init__(tags=tags, credential_names=credential_names)
        self._root_directory = root_directory
        self._unrestricted_workspace = unrestricted_workspace
        self._max_read_bytes = max_read_bytes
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
            Reads the contents of the file specified by the inputs.

            :param inputs: Dictionary containing 'file_path' and optional 'encoding'.
            :param credentials: Optional dictionary of resolved credentials (unused).

            :returns: A dictionary with a 'content' key containing the file contents.

            :raises: ToolExecutionError
        """
        file_path = inputs["file_path"]
        encoding = inputs.get("encoding", "utf-8")

        resolved_path = resolve_workspace_path(
            tool_name=self.TOOL_NAME, file_path=file_path, root_directory=self._root_directory,
            unrestricted_workspace=self._unrestricted_workspace)

        try:
            file_size = os.path.getsize(resolved_path)
            if file_size > self._max_read_bytes:
                err_msg_lines = [
                    "File is larger than max_read_bytes: '{}'.".format(file_path),
                    "FILE SIZE: {}".format(file_size),
                    "MAX READ BYTES: {}".format(self._max_read_bytes),
                ]
                err_msg = os.linesep.join(err_msg_lines)
                raise ToolExecutionError(tool_name=self.TOOL_NAME, cause=ValueError(err_msg))

            with open(resolved_path, mode="r", encoding=encoding) as file_handle:
                content = file_handle.read()
        except FileNotFoundError as fnf_err:
            err_msg_lines = [
                "File not found: '{}'.".format(file_path),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(tool_name=self.TOOL_NAME, cause=FileNotFoundError(err_msg)) from fnf_err
        except PermissionError as perm_err:
            err_msg_lines = [
                "Permission denied reading file: '{}'.".format(file_path),
                "DETAIL: {}".format(str(perm_err)),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(tool_name=self.TOOL_NAME, cause=PermissionError(err_msg)) from perm_err
        except (OSError, UnicodeError, LookupError) as read_err:
            err_msg_lines = [
                "Failed to read file: '{}'.".format(file_path),
                "DETAIL: {}: {}".format(type(read_err).__name__, str(read_err)),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(tool_name=self.TOOL_NAME, cause=OSError(err_msg)) from read_err

        rtnval = {"content": content}

        return rtnval
