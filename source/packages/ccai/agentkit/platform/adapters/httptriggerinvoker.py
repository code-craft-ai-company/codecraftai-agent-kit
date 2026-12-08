"""
    Defines the HttpTriggerInvoker class that invokes a cloud function through
    its HTTPS trigger: it posts the JSON payload to the trigger URL with the
    authentication headers the compute service supplies (an Azure function key,
    a GCP ID token), honours the AspectsFunctionInvoke timeout and retry
    settings, and maps the response to an InvocationResult.

    It also keeps the results of invoke_async calls for get_invocation_status.

    Credentials are passed only as request headers. They are never logged,
    never put in a URL and are redacted from every error message and response
    excerpt. Redirects are not followed, so a header is never forwarded to
    another host.

    .. module:: ccai.agentkit.platform.adapters.httptriggerinvoker
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: HTTPS trigger invocation shared by the Azure and GCP compute services.
"""

import codecs
import json
import logging
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from typing import Dict
from typing import List
from typing import Optional

from ccai.agentkit.platform.aspectsfunctioninvoke import AspectsFunctionInvoke
from ccai.agentkit.platform.aspectsfunctioninvoke import DEFAULT_FUNCTION_INVOKE_ASPECTS
from ccai.agentkit.platform.errors import ComputeError
from ccai.agentkit.platform.platformtype import PlatformType
from ccai.agentkit.platform.services.invocationresult import InvocationResult


logger = logging.getLogger("ccai.agentkit.platform.adapters")


# The largest number of characters of a failed response body kept in an "error" InvocationResult.
RESPONSE_EXCERPT_MAX_CHARS = 512

# The number of bytes read from a failed response body to build the excerpt.
RESPONSE_EXCERPT_READ_BYTES = 4096

# The text that replaces a credential value in messages and excerpts.
REDACTED_TEXT = "***"


class _PassThroughErrorProcessor(urllib.request.HTTPErrorProcessor):
    """
        Returns every response to the caller, whatever its status code, so the invoker maps
        non-2xx responses itself and no redirect is followed.
    """

    def http_response(self, request: urllib.request.Request, response):
        """
            Returns the response unchanged.

            :param request: The request that was sent.
            :param response: The response that was received.

            :returns: The response.
        """
        return response

    https_response = http_response


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """
        Refuses to follow redirects, so authentication headers never reach another URL.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """
            Declines every redirect.

            :returns: None.
        """
        return None


def build_trigger_opener() -> urllib.request.OpenerDirector:
    """
        Builds the urllib opener used for HTTPS trigger calls: certificate verification with the
        default SSL context, no redirects, and every response returned to the caller.

        :returns: A urllib.request.OpenerDirector.
    """
    ssl_context = ssl.create_default_context()
    rtnval = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl_context),
        _NoRedirectHandler(),
        _PassThroughErrorProcessor()
    )
    return rtnval


def display_url(url: str) -> str:
    """
        Returns a URL without its query string, fragment and user information, for use in log
        records and error messages.

        :param url: The URL.

        :returns: The URL with scheme, host, port and path only.
    """
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname if parsed.hostname is not None else ""
    netloc = host if parsed.port is None else "{}:{}".format(host, parsed.port)
    rtnval = urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
    return rtnval


def redact(text: str, secrets: List[str]) -> str:
    """
        Replaces every occurrence of each secret value in a text with a placeholder.

        :param text: The text to redact.
        :param secrets: The secret values.

        :returns: The redacted text.
    """
    rtnval = text
    for secret in secrets:
        if secret is not None and len(secret) > 0:
            rtnval = rtnval.replace(secret, REDACTED_TEXT)
    return rtnval


def _is_timeout(exc: BaseException) -> bool:
    """
        Decides whether an exception raised by a urllib send or read is a timeout.

        :param exc: The exception.

        :returns: True for a timeout.
    """
    rtnval = isinstance(exc, TimeoutError)
    if not rtnval and isinstance(exc, urllib.error.URLError):
        rtnval = isinstance(exc.reason, TimeoutError)
    return rtnval


class HttpTriggerInvoker:
    """
        Invokes cloud functions through their HTTPS triggers for a compute service.

        :param platform_type: The PlatformType reported in ComputeError instances.
        :param service_label: A label for messages, for example "Azure Functions".
        :param opener: An optional object with an ``open(request, timeout=...)`` method used to send
            requests (a urllib.request.OpenerDirector); defaults to :func:`build_trigger_opener`.
    """

    def __init__(self, platform_type: PlatformType, service_label: str, opener=None) -> None:
        self._platform_type = platform_type
        self._service_label = service_label
        self._opener = opener if opener is not None else build_trigger_opener()
        self._recorded_results = {}
        self._recorded_lock = threading.Lock()
        return

    def post(self, function_name: str, trigger_url: str, payload: dict,
             secret_headers: Dict[str, str], timeout: Optional[float] = None,
             request_id: Optional[str] = None, *,
             aspects: AspectsFunctionInvoke = DEFAULT_FUNCTION_INVOKE_ASPECTS) -> InvocationResult:
        """
            Posts the payload as JSON to the trigger URL and maps the response.

            A 2xx response gives an InvocationResult with status "success" whose response is the
            parsed JSON body (or the body text when it is not JSON).  Any other response gives an
            InvocationResult with status "error" whose error_message names the HTTP status code and
            carries a bounded, redacted excerpt of the body (the excerpt is also the response).  A
            timeout gives an InvocationResult with status "timeout".  A ComputeError is raised only
            when the request could not be sent or no response came back.

            :param function_name: The name of the function invoked.
            :param trigger_url: The function's trigger URL.
            :param payload: The payload serialized as the JSON request body.
            :param secret_headers: Authentication headers; their values are never logged and are
                redacted from messages.
            :param timeout: The socket timeout in seconds of an attempt; ``aspects.connection_timeout``
                when None.
            :param request_id: The request identifier of the InvocationResult; a new UUID when None.
            :param aspects: The aspects controlling timeouts and retries.

            :returns: An InvocationResult.
            :raises: ComputeError for a transport failure.
        """
        if request_id is None:
            request_id = str(uuid.uuid4())

        log = aspects.get_logger(logger)
        secrets = []
        for header_value in secret_headers.values():
            if header_value is not None and len(header_value) > 0:
                secrets.append(header_value)
                # "Bearer <token>": the token alone is a secret too.
                value_parts = header_value.split(" ", 1)
                if len(value_parts) == 2 and len(value_parts[1]) > 0:
                    secrets.append(value_parts[1])
        safe_url = display_url(trigger_url)

        try:
            body = json.dumps(payload).encode("utf-8")
        except (TypeError, ValueError) as exc:
            err_msg_lines = [
                "{} invocation payload is not JSON serializable.".format(self._service_label),
                "  Function: {!r}".format(function_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ComputeError(err_msg, function_name=function_name, cause=exc,
                               platform_type=self._platform_type)

        socket_timeout = timeout if timeout is not None else aspects.connection_timeout
        start_time = time.monotonic()
        attempt = 0

        while True:
            attempt += 1

            request = urllib.request.Request(trigger_url, data=body, method="POST")
            request.add_header("Content-Type", "application/json")
            request.add_header("Accept", "application/json")
            for header_name, header_value in secret_headers.items():
                request.add_unredirected_header(header_name, header_value)

            log.debug(
                "Invoking %s function %r through its HTTPS trigger %s (attempt %d of %d).",
                self._service_label, function_name, safe_url, attempt, aspects.max_attempts
            )

            try:
                response = self._opener.open(request, timeout=socket_timeout)
                try:
                    status_code = self._response_status(response)
                    if 200 <= status_code < 300:
                        raw_body = response.read(aspects.max_response_bytes + 1)
                    else:
                        raw_body = response.read(RESPONSE_EXCERPT_READ_BYTES)
                    content_type, charset = self._response_content_type(response)
                finally:
                    response.close()
                break

            except Exception as exc:
                elapsed = time.monotonic() - start_time
                can_retry = attempt < aspects.max_attempts \
                    and elapsed < aspects.completion_timeout \
                    and aspects.allows_connection_exception(exc)

                if can_retry:
                    log.info(
                        "%s function %r attempt %d of %d failed with an allowed connection failure (%s); "
                        "retrying in %.1f seconds.",
                        self._service_label, function_name, attempt, aspects.max_attempts,
                        type(exc).__name__, aspects.completion_interval
                    )
                    time.sleep(aspects.completion_interval)
                    continue

                duration = time.monotonic() - start_time

                if _is_timeout(exc):
                    timeout_msg = "{} function {!r} did not answer within {:.1f} seconds (attempt {}).".format(
                        self._service_label, function_name, socket_timeout, attempt
                    )
                    log.warning("%s", timeout_msg)
                    rtnval = InvocationResult(
                        status="timeout",
                        error_message=timeout_msg,
                        duration=duration,
                        request_id=request_id
                    )
                    return rtnval

                err_msg_lines = [
                    "{} invocation failed.".format(self._service_label),
                    "  Function: {!r}".format(function_name),
                    "  Trigger URL (query omitted): {}".format(safe_url),
                    "  Attempts: {}".format(attempt),
                    "  Error: {}: {}".format(type(exc).__name__, redact(str(exc), secrets))
                ]
                err_msg = os.linesep.join(err_msg_lines)
                log.warning("%s", err_msg)
                raise ComputeError(err_msg, function_name=function_name, cause=exc,
                                   platform_type=self._platform_type)

        duration = time.monotonic() - start_time

        if not (200 <= status_code < 300):
            body_text = raw_body.decode(charset, errors="replace")
            excerpt = redact(body_text, secrets)[:RESPONSE_EXCERPT_MAX_CHARS]
            error_message = "HTTP {}: {}".format(status_code, excerpt)
            log.warning(
                "%s invocation of function %r through %s returned HTTP %d.",
                self._service_label, function_name, safe_url, status_code
            )
            rtnval = InvocationResult(
                status="error",
                response=excerpt,
                error_message=error_message,
                duration=duration,
                request_id=request_id
            )
            return rtnval

        if len(raw_body) > aspects.max_response_bytes:
            error_message = "HTTP {}: response larger than max_response_bytes ({}).".format(
                status_code, aspects.max_response_bytes
            )
            log.warning(
                "%s invocation of function %r: %s", self._service_label, function_name, error_message
            )
            rtnval = InvocationResult(
                status="error",
                response=None,
                error_message=error_message,
                duration=duration,
                request_id=request_id
            )
            return rtnval

        response_value = self._decode_body(raw_body, content_type, charset)

        rtnval = InvocationResult(
            status="success",
            response=response_value,
            duration=duration,
            request_id=request_id
        )
        return rtnval

    def record_result(self, result: InvocationResult) -> None:
        """
            Keeps the result of an invoke_async call for :meth:`get_recorded_result`.

            :param result: The InvocationResult, keyed by its request identifier.
        """
        with self._recorded_lock:
            self._recorded_results[result.request_id] = result
        return

    def get_recorded_result(self, request_id: str) -> Optional[InvocationResult]:
        """
            Returns the result kept by :meth:`record_result` for a request identifier.

            :param request_id: The request identifier.

            :returns: The InvocationResult, or None when the request identifier is not known.
        """
        with self._recorded_lock:
            rtnval = self._recorded_results.get(request_id, None)
        return rtnval

    @staticmethod
    def _response_status(response) -> int:
        """
            Returns the HTTP status code of a response.

            :param response: The response object.

            :returns: The status code.
        """
        status_code = getattr(response, "status", None)
        if status_code is None:
            status_code = response.getcode()
        rtnval = int(status_code)
        return rtnval

    @staticmethod
    def _response_content_type(response) -> tuple:
        """
            Returns the content type and character set of a response.

            :param response: The response object.

            :returns: A tuple of (content type string, charset string).
        """
        content_type = ""
        charset = "utf-8"

        headers = getattr(response, "headers", None)
        if headers is not None:
            content_type = headers.get("Content-Type", "") or ""
            get_charset = getattr(headers, "get_content_charset", None)
            if get_charset is not None:
                charset = get_charset() or "utf-8"

        try:
            codecs.lookup(charset)
        except LookupError:
            charset = "utf-8"

        rtnval = (content_type, charset)
        return rtnval

    @staticmethod
    def _decode_body(raw_body: bytes, content_type: str, charset: str) -> object:
        """
            Decodes a response body: parsed JSON for a JSON content type, otherwise the text.

            :param raw_body: The body bytes.
            :param content_type: The response content type.
            :param charset: The response character set.

            :returns: The parsed JSON object or the body text.
        """
        body_text = raw_body.decode(charset, errors="replace")
        rtnval = body_text

        if "json" in content_type.lower() and len(body_text.strip()) > 0:
            try:
                rtnval = json.loads(body_text)
            except ValueError:
                rtnval = body_text

        return rtnval
