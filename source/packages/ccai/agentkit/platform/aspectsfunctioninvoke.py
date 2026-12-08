"""
    Defines the AspectsFunctionInvoke class, the aspects that control how a
    compute service invokes a function through its HTTPS trigger: the timeout
    of one attempt, how many attempts are allowed, which failures may be
    retried and how long to wait between attempts.

    The application layer controls flow control and persistence through these
    values; the HTTPS trigger invocation only reads them.

    .. module:: ccai.agentkit.platform.aspectsfunctioninvoke
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Aspects for HTTPS trigger function invocation.
"""

import logging
import socket
import urllib.error

from typing import Callable
from typing import Optional
from typing import Tuple
from typing import Type

from ccai.aspects.aspects import Aspects


DEFAULT_FUNCTION_INVOKE_CONNECTION_TIMEOUT = 60.0
DEFAULT_FUNCTION_INVOKE_MAX_ATTEMPTS = 1
DEFAULT_FUNCTION_INVOKE_COMPLETION_INTERVAL = 2.0
DEFAULT_FUNCTION_INVOKE_COMPLETION_TIMEOUT = 600.0
DEFAULT_FUNCTION_INVOKE_ALLOWED_CONNECTION_EXCEPTIONS: Tuple[Type[BaseException], ...] = ()
DEFAULT_FUNCTION_INVOKE_MAX_RESPONSE_BYTES = 10 * 1024 * 1024


def is_connect_phase_failure(exc: BaseException) -> bool:
    """
        Classifies an exception raised by a ``urllib.request`` send as a failure that happened
        before the request could have been delivered: the connection was refused, the host name
        could not be resolved, or connecting / writing the request timed out before a response
        was requested.  Re-sending after such a failure cannot repeat a delivered request.

        ``urllib.request`` wraps failures that happen while connecting and writing the request in
        :class:`urllib.error.URLError`; a timeout while waiting for or reading the response is
        raised unwrapped and is therefore not a connect-phase failure.

        This is the default ``connection_exception_filter`` of :class:`AspectsFunctionInvoke`.

        :param exc: The exception raised by the attempt.

        :returns: ``True`` when the attempt failed before the request was delivered.
    """
    rtnval = False

    if isinstance(exc, urllib.error.URLError) and not isinstance(exc, urllib.error.HTTPError):
        reason = exc.reason
        if isinstance(reason, (ConnectionRefusedError, socket.gaierror, TimeoutError)):
            rtnval = True

    return rtnval


DEFAULT_FUNCTION_INVOKE_CONNECTION_EXCEPTION_FILTER: Optional[Callable[[BaseException], bool]] = is_connect_phase_failure


class AspectsFunctionInvoke(Aspects):
    """
        Aspects that control an HTTPS trigger function invocation (AzureComputeService,
        GcpComputeService).

        * ``connection_timeout`` - socket timeout in seconds of one attempt, used when the
          ``timeout`` argument of ``invoke`` is None.  A timeout gives an InvocationResult with
          status "timeout".
        * ``max_attempts`` - the number of attempts allowed.  An attempt is only repeated after a
          failure that :meth:`allows_connection_exception` accepts.  The default, 1, never sends
          a request twice.
        * ``allowed_connection_exceptions`` / ``connection_exception_filter`` - which exceptions
          raised while sending count as a retryable connection failure.  The default filter,
          :func:`is_connect_phase_failure`, accepts only failures before the request was
          delivered, so even with ``max_attempts`` above 1 a POST that may have reached the
          function is not re-sent.  To allow re-sending after delivery (for an idempotent
          function), list the exception types or pass a filter of your own; to make no exception
          retryable pass ``allowed_connection_exceptions=()`` and
          ``connection_exception_filter=None``.
        * ``completion_interval`` - seconds to wait between attempts.
        * ``completion_timeout`` - no new attempt is started once this many seconds have passed
          since the first one.
        * ``max_response_bytes`` - the largest response body read; a larger body is a ComputeError.
        * ``logger_name`` - an optional logger name for the invocation log records.

        Every failure not accepted as a retryable connection failure propagates (as a ComputeError
        or a "timeout" InvocationResult).
    """

    def __init__(self, *, connection_timeout: float = DEFAULT_FUNCTION_INVOKE_CONNECTION_TIMEOUT,
                 max_attempts: int = DEFAULT_FUNCTION_INVOKE_MAX_ATTEMPTS,
                 completion_interval: float = DEFAULT_FUNCTION_INVOKE_COMPLETION_INTERVAL,
                 completion_timeout: float = DEFAULT_FUNCTION_INVOKE_COMPLETION_TIMEOUT,
                 allowed_connection_exceptions: Tuple[Type[BaseException], ...] = DEFAULT_FUNCTION_INVOKE_ALLOWED_CONNECTION_EXCEPTIONS,
                 connection_exception_filter: Optional[Callable[[BaseException], bool]] = DEFAULT_FUNCTION_INVOKE_CONNECTION_EXCEPTION_FILTER,
                 max_response_bytes: int = DEFAULT_FUNCTION_INVOKE_MAX_RESPONSE_BYTES,
                 logger_name: Optional[str] = None) -> None:
        """
            Initializes a set of function invocation aspects.

            :param connection_timeout: Socket timeout in seconds of one attempt.
            :param max_attempts: Number of attempts allowed (1 never re-sends).
            :param completion_interval: Seconds to wait between attempts.
            :param completion_timeout: Seconds after the first attempt when no new attempt starts.
            :param allowed_connection_exceptions: Exception types that count as retryable
                connection failures, in addition to those ``connection_exception_filter`` accepts.
            :param connection_exception_filter: Predicate classifying an exception as a retryable
                connection failure; ``None`` accepts nothing beyond the listed types.
            :param max_response_bytes: The largest response body read.
            :param logger_name: Optional logger name for the invocation log records.
        """
        object.__setattr__(self, "__frozen__", False)

        super().__init__(completion_interval=completion_interval, completion_timeout=completion_timeout,
                         connection_timeout=connection_timeout, max_attempts=max_attempts,
                         logger_name=logger_name)

        self.allowed_connection_exceptions = tuple(allowed_connection_exceptions)
        self.connection_exception_filter = connection_exception_filter
        self.max_response_bytes = max_response_bytes

        self.freeze()
        return

    def allows_connection_exception(self, exc: BaseException) -> bool:
        """
            Decides whether an exception raised while sending an invocation is a connection
            failure the caller allowed to be retried.

            :param exc: The exception raised by the attempt.

            :returns: ``True`` when ``exc`` is an instance of one of the
                ``allowed_connection_exceptions`` types or ``connection_exception_filter`` accepts it.
        """
        rtnval = False

        if isinstance(exc, tuple(self.allowed_connection_exceptions)):
            rtnval = True
        elif self.connection_exception_filter is not None:
            rtnval = bool(self.connection_exception_filter(exc))

        return rtnval

    def get_logger(self, default_logger: logging.Logger) -> logging.Logger:
        """
            Returns the logger named by ``logger_name``, or ``default_logger`` when none is set.

            :param default_logger: The logger used when ``logger_name`` is None.

            :returns: A logging.Logger.
        """
        if self.logger_name is not None:
            rtnval = logging.getLogger(self.logger_name)
        else:
            rtnval = default_logger
        return rtnval


DEFAULT_FUNCTION_INVOKE_ASPECTS = AspectsFunctionInvoke()
