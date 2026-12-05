"""
    Built-in tool for executing shell commands.

    Provides the ShellCommandTool class which executes a shell command
    using subprocess and returns the exit code, stdout, and stderr.
"""

import os
import shlex
import subprocess

from ccai.agentkit.tool import Tool
from ccai.agentkit.toolerrors import ToolExecutionError

# The agent's environment variables a child inherits when the application sets no
# allowed_environment_variables and the tool is not unrestricted.
DEFAULT_ALLOWED_ENVIRONMENT_VARIABLES = (
    "PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP",
    "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR",
)


class ShellCommandTool(Tool):
    """
        Executes a shell command and returns the output.

        The tool inputs (chosen by the model) are the command, an optional
        working_directory and an optional timeout_seconds.  The restrictions are
        constructor options set by the application, never tool inputs: a model
        cannot switch safe mode off or inject environment variables (MYT-004).
        Returns the exit code, stdout, and stderr. Raises ToolExecutionError for
        timeout, missing working directory, a disallowed executable and shell
        metacharacter rejection in safe mode.

        The command is split with shlex and run without a shell, but the tool is
        NOT a sandbox: any allowed executable runs with the agent's privileges.

        :param tags: Optional dictionary of key-value tags.
        :param credential_names: Optional list of credential reference names.
        :param safe_mode: Reject commands that contain shell metacharacters (default True).
        :param allowed_executables: List of executable names or paths the command may
            start.  When it is not given, no executable is allowed unless
            ``unrestricted=True``.
        :param environment: Optional dictionary of environment variables the
            application adds to the child's environment.
        :param allowed_environment_variables: Optional list of names of the agent's
            environment variables the child inherits; when it is not given the child
            inherits only DEFAULT_ALLOWED_ENVIRONMENT_VARIABLES (or the whole
            environment when ``unrestricted=True``).
        :param unrestricted: Explicit opt-out: any executable may run and the child
            inherits the whole environment (safe_mode still applies).
    """

    TOOL_NAME = "shell_command"
    TOOL_DESCRIPTION = "Executes a shell command and returns the output."
    TOOL_VERSION = "1.0.0"

    INPUT_SCHEMA = {
        "parameters": [
            {
                "name": "command",
                "type": "string",
                "required": True,
                "description": "Shell command to execute.",
            },
            {
                "name": "working_directory",
                "type": "string",
                "required": False,
                "description": "Working directory for command execution.",
            },
            {
                "name": "timeout_seconds",
                "type": "float",
                "required": False,
                "default": 60.0,
                "description": "Command timeout in seconds.",
            },
        ]
    }

    OUTPUT_SCHEMA = {
        "parameters": [
            {
                "name": "exit_code",
                "type": "integer",
                "required": True,
                "description": "Process exit code.",
            },
            {
                "name": "stdout",
                "type": "string",
                "required": True,
                "description": "Standard output.",
            },
            {
                "name": "stderr",
                "type": "string",
                "required": True,
                "description": "Standard error.",
            },
        ]
    }

    SHELL_METACHARACTERS = set(";|&$`\\!#~")

    def __init__(self, tags: dict = None, credential_names: list = None, *,
                 safe_mode: bool = True, allowed_executables: list = None,
                 environment: dict = None, allowed_environment_variables: list = None,
                 unrestricted: bool = False) -> None:
        super().__init__(tags=tags, credential_names=credential_names)

        self._safe_mode = safe_mode
        self._unrestricted = unrestricted

        self._allowed_executables = None
        if allowed_executables is not None:
            self._allowed_executables = list(allowed_executables)

        self._environment = None
        if environment is not None:
            self._environment = dict(environment)

        self._allowed_environment_variables = None
        if allowed_environment_variables is not None:
            self._allowed_environment_variables = list(allowed_environment_variables)
        elif unrestricted is False:
            self._allowed_environment_variables = list(DEFAULT_ALLOWED_ENVIRONMENT_VARIABLES)

        return

    @property
    def safe_mode(self) -> bool:
        """
            Whether commands with shell metacharacters are rejected.

            :returns: True when safe mode is enabled.
        """
        return self._safe_mode

    def execute(self, inputs: dict, credentials: dict = None) -> dict:
        """
            Executes the shell command specified by the inputs.

            :param inputs: Dictionary containing 'command' and optional
                'working_directory' and 'timeout_seconds'.  A 'safe_mode' input
                can only tighten the constructor setting (True enables the
                metacharacter check); an 'environment' input is ignored.
            :param credentials: Optional dictionary of resolved credentials (unused).

            :returns: A dictionary with 'exit_code', 'stdout', and 'stderr' keys.

            :raises: ToolExecutionError
        """
        command = inputs["command"]
        working_directory = inputs.get("working_directory", None)
        timeout_seconds = inputs.get("timeout_seconds", 60.0)

        safe_mode = self._safe_mode or inputs.get("safe_mode", False) is True

        if safe_mode is True:
            self._check_metacharacters(command=command)

        if working_directory is not None:
            if os.path.isdir(working_directory) is not True:
                err_msg_lines = [
                    "Working directory does not exist: '{}'.".format(working_directory),
                ]
                err_msg = os.linesep.join(err_msg_lines)
                raise ToolExecutionError(
                    tool_name=self.TOOL_NAME,
                    cause=FileNotFoundError(err_msg),
                )

        merged_env = self._build_environment()

        command_parts = shlex.split(command)

        if self._unrestricted is False:
            self._check_executable(command=command, command_parts=command_parts)

        try:
            completed = subprocess.run(
                command_parts,
                cwd=working_directory,
                env=merged_env,
                timeout=timeout_seconds,
                capture_output=True,
            )
        except subprocess.TimeoutExpired as timeout_err:
            err_msg_lines = [
                "Shell command timed out.",
                "COMMAND: {}".format(command),
                "TIMEOUT: {} seconds".format(timeout_seconds),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(
                tool_name=self.TOOL_NAME,
                cause=TimeoutError(err_msg),
            ) from timeout_err

        exit_code = completed.returncode
        stdout = completed.stdout.decode("utf-8")
        stderr = completed.stderr.decode("utf-8")

        rtnval = {
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
        }

        return rtnval

    def _build_environment(self) -> dict:
        """
            Builds the child's environment from the constructor options.

            :returns: The environment dictionary, or None to inherit the agent's
                environment unchanged.
        """
        merged_env = None

        if self._allowed_environment_variables is not None:
            merged_env = {}
            for var_name in self._allowed_environment_variables:
                if var_name in os.environ:
                    merged_env[var_name] = os.environ[var_name]

        if self._environment is not None:
            if merged_env is None:
                merged_env = dict(os.environ)
            merged_env.update(self._environment)

        return merged_env

    def _check_executable(self, command: str, command_parts: list) -> None:
        """
            Checks that the command starts one of the allowed executables.

            :param command: The command string, for the error message.
            :param command_parts: The shlex-split command.

            :raises: ToolExecutionError
        """
        executable = command_parts[0] if len(command_parts) > 0 else ""
        allowed_executables = self._allowed_executables if self._allowed_executables is not None else []

        if executable not in allowed_executables:
            err_msg_lines = [
                "Command starts an executable that is not in allowed_executables.",
                "Construct the tool with allowed_executables=[...] (or unrestricted=True).",
                "COMMAND: {}".format(command),
                "EXECUTABLE: {}".format(executable),
                "ALLOWED: {}".format(", ".join(allowed_executables)),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(
                tool_name=self.TOOL_NAME,
                cause=PermissionError(err_msg),
            )

        return

    def _check_metacharacters(self, command: str) -> None:
        """
            Checks the command string for shell metacharacters and raises
            ToolExecutionError if any are found.

            :param command: The command string to check.

            :raises: ToolExecutionError
        """
        found_chars = []

        for char in command:
            if char in self.SHELL_METACHARACTERS:
                found_chars.append(char)

        if len(found_chars) > 0:
            err_msg_lines = [
                "Command contains shell metacharacters and safe_mode is enabled.",
                "COMMAND: {}".format(command),
                "METACHARACTERS FOUND: {}".format(", ".join(found_chars)),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(
                tool_name=self.TOOL_NAME,
                cause=ValueError(err_msg),
            )

        return
