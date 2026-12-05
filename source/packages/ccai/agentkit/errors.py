"""
    Exception hierarchy for the codecraftai-agent-kit framework.

    Provides AgentKitError as the base exception for ordinary framework failures, with
    LifecycleError as a specialized subclass.

    ConfigurationError and SemanticError derive from the suite's ``ccai.errors`` classes,
    which derive from :class:`BaseException` on purpose: they pass through every
    ``except Exception`` handler and end the run (coding standard, exception-handling
    rules 5-7).  They are not AgentKitError subclasses.  They keep the agent-kit
    constructor signature (``message``, optional ``cause``) and the ``message`` / ``cause``
    properties.
"""

from typing import Optional

from ccai.errors.exceptions import ConfigurationError as CcaiConfigurationError
from ccai.errors.exceptions import SemanticError as CcaiSemanticError


class AgentKitError(Exception):
    """
        Base exception for all codecraftai-agent-kit framework errors.

        :param message: A descriptive error message.
        :param cause: An optional exception that caused this error.
    """

    def __init__(self, message: str, cause: Optional[Exception] = None) -> None:
        self._message = message
        self._cause = cause

        if cause is not None:
            super().__init__(message)
            self.__cause__ = cause
        else:
            super().__init__(message)

        return

    @property
    def message(self) -> str:
        """
            The descriptive error message.

            :returns: The error message string.
        """
        return self._message

    @property
    def cause(self) -> Optional[Exception]:
        """
            The optional cause exception.

            :returns: The cause exception or None.
        """
        return self._cause

    def __repr__(self) -> str:
        """
            Returns a detailed string representation including class name and message.

            :returns: A repr string for debugging.
        """
        repr_str = "{}(message={!r})".format(self.__class__.__name__, self._message)
        return repr_str


class _ErrorDetailsMixin:
    """
        Supplies the agent-kit ``message`` / ``cause`` properties and ``__repr__`` to the
        error classes that derive from the ``ccai.errors`` BaseException classes.
    """

    def _set_details(self, message: str, cause: Optional[BaseException]) -> None:
        """
            Stores the message and the optional cause and chains the cause.

            :param message: A descriptive error message.
            :param cause: An optional exception that caused this error.
        """
        self._message = message
        self._cause = cause

        if cause is not None:
            self.__cause__ = cause

        return

    @property
    def message(self) -> str:
        """
            The descriptive error message.

            :returns: The error message string.
        """
        return self._message

    @property
    def cause(self) -> Optional[BaseException]:
        """
            The optional cause exception.

            :returns: The cause exception or None.
        """
        return self._cause

    def __repr__(self) -> str:
        """
            Returns a detailed string representation including class name and message.

            :returns: A repr string for debugging.
        """
        repr_str = "{}(message={!r})".format(self.__class__.__name__, self._message)
        return repr_str


class ConfigurationError(_ErrorDetailsMixin, CcaiConfigurationError):
    """
        Raised for configuration-related problems in the agent framework.

        Derives from :class:`ccai.errors.exceptions.ConfigurationError` (a BaseException):
        never catch, translate or downgrade it.

        :param message: A descriptive error message.
        :param cause: An optional exception that caused this error.
    """

    def __init__(self, message: str, cause: Optional[BaseException] = None) -> None:
        CcaiConfigurationError.__init__(self, message)
        self._set_details(message, cause)
        return


class SemanticError(_ErrorDetailsMixin, CcaiSemanticError):
    """
        Raised for API misuse in the agent framework.

        Derives from :class:`ccai.errors.exceptions.SemanticError` (a BaseException):
        never catch, translate or downgrade it.

        :param message: A descriptive error message.
        :param cause: An optional exception that caused this error.
    """

    def __init__(self, message: str, cause: Optional[BaseException] = None) -> None:
        CcaiSemanticError.__init__(self, message)
        self._set_details(message, cause)
        return


class LifecycleError(AgentKitError):
    """
        Raised for errors that occur during lifecycle transitions.

        :param message: A descriptive error message.
        :param cause: An optional exception that caused this error.
    """

    def __init__(self, message: str, cause: Optional[Exception] = None) -> None:
        super().__init__(message, cause=cause)
        return
