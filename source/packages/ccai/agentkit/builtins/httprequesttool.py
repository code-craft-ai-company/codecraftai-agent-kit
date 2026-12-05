"""
    Built-in tool for making HTTP requests.

    Provides the HttpRequestTool class which makes HTTP requests using
    urllib and returns the response status code, headers, and body.
"""

import ipaddress
import os
import urllib.parse
import urllib.request
import urllib.error

from ccai.agentkit.tool import Tool
from ccai.agentkit.toolerrors import ToolExecutionError


DEFAULT_MAX_RESPONSE_BYTES = 10 * 1024 * 1024

ALLOWED_URL_SCHEMES = ("http", "https")

DEFAULT_PORTS = {"http": 80, "https": 443}


class HttpRequestTool(Tool):
    """
        Makes an HTTP request to the specified URL.

        Accepts required url and method parameters, and optional headers,
        body, and timeout_seconds parameters. Returns the response status
        code, headers, and body. Raises ToolExecutionError for timeout
        and connection errors.

        The URL is chosen by the model, so the tool applies restrictions set by the
        application (MYT-021):

        * only ``http`` and ``https`` URLs are requested;
        * resolved credentials are sent only to the origins listed in
          ``credential_origins`` (``scheme://host[:port]``); a request that carries
          credentials to any other origin is refused.  Credentials are added as
          unredirected headers, so a redirect never forwards them;
        * loopback, private, link-local and other non-public IP literals and
          ``localhost`` names are refused unless ``allow_private_targets=True``.  Host
          names are not resolved, so a public name that resolves to a private address
          is not detected; bind credentials with ``credential_origins``;
        * the response body is read up to ``max_response_bytes``.

        :param tags: Optional dictionary of key-value tags.
        :param credential_names: Optional list of credential reference names.
        :param credential_origins: Optional list of origins (``scheme://host[:port]``)
            that may receive the resolved credentials; None or empty sends them nowhere.
        :param allow_private_targets: Explicit opt-out that allows loopback and private
            address targets (default False).
        :param max_response_bytes: The largest response body that is read.
    """

    TOOL_NAME = "http_request"
    TOOL_DESCRIPTION = "Makes an HTTP request to the specified URL."
    TOOL_VERSION = "1.0.0"

    INPUT_SCHEMA = {
        "parameters": [
            {
                "name": "url",
                "type": "string",
                "required": True,
                "description": "Request URL.",
            },
            {
                "name": "method",
                "type": "string",
                "required": True,
                "description": "HTTP method (GET, POST, PUT, DELETE, PATCH).",
            },
            {
                "name": "headers",
                "type": "dictionary",
                "required": False,
                "description": "Request headers.",
            },
            {
                "name": "body",
                "type": "string",
                "required": False,
                "description": "Request body.",
            },
            {
                "name": "timeout_seconds",
                "type": "float",
                "required": False,
                "default": 30.0,
                "description": "Request timeout in seconds.",
            },
        ]
    }

    OUTPUT_SCHEMA = {
        "parameters": [
            {
                "name": "status_code",
                "type": "integer",
                "required": True,
                "description": "HTTP response status code.",
            },
            {
                "name": "headers",
                "type": "dictionary",
                "required": True,
                "description": "Response headers.",
            },
            {
                "name": "body",
                "type": "string",
                "required": True,
                "description": "Response body.",
            },
        ]
    }

    def __init__(self, tags: dict = None, credential_names: list = None, *,
                 credential_origins: list = None, allow_private_targets: bool = False,
                 max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES) -> None:
        super().__init__(tags=tags, credential_names=credential_names)

        self._credential_origins = []
        if credential_origins is not None:
            for origin in credential_origins:
                self._credential_origins.append(self._normalize_origin(origin))

        self._allow_private_targets = allow_private_targets
        self._max_response_bytes = max_response_bytes
        return

    def execute(self, inputs: dict, credentials: dict = None) -> dict:
        """
            Makes an HTTP request using the provided inputs.

            :param inputs: Dictionary containing 'url', 'method', and optional
                'headers', 'body', 'timeout_seconds'.
            :param credentials: Optional dictionary of resolved credentials
                for authentication headers.

            :returns: A dictionary with 'status_code', 'headers', and 'body' keys.

            :raises: ToolExecutionError
        """
        url = inputs["url"]
        method = inputs["method"]
        request_headers = inputs.get("headers", None)
        body = inputs.get("body", None)
        timeout_seconds = inputs.get("timeout_seconds", 30.0)

        if request_headers is None:
            request_headers = {}

        target_origin = self._check_target(url=url)

        has_credentials = credentials is not None and len(credentials) > 0
        if has_credentials and target_origin not in self._credential_origins:
            err_msg_lines = [
                "Refusing to send credentials to an origin that is not in credential_origins.",
                "URL: {}".format(url),
                "ORIGIN: {}".format(target_origin),
                "CREDENTIAL ORIGINS: {}".format(", ".join(self._credential_origins)),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(tool_name=self.TOOL_NAME, cause=PermissionError(err_msg))

        body_bytes = None
        if body is not None:
            body_bytes = body.encode("utf-8")

        request = urllib.request.Request(
            url=url,
            data=body_bytes,
            headers=request_headers,
            method=method,
        )

        if has_credentials:
            # Unredirected headers are not copied to a redirected request.
            for cred_key, cred_value in credentials.items():
                request.add_unredirected_header(cred_key, cred_value)

        try:
            response = urllib.request.urlopen(
                url=request,
                timeout=timeout_seconds,
            )

            status_code = response.status
            response_headers = dict(response.getheaders())
            response_body = self._read_body(url=url, stream=response)

        except urllib.error.HTTPError as http_err:
            # HTTPError is a subclass of URLError and MUST be caught first; a
            # 4xx/5xx is a real HTTP response whose status/headers/body we return
            # rather than reclassifying it as a connection error below.
            status_code = http_err.code
            response_headers = dict(http_err.headers.items())
            response_body = self._read_body(url=url, stream=http_err)

        except urllib.error.URLError as url_err:
            if isinstance(url_err.reason, TimeoutError) or "timed out" in str(url_err):
                err_msg_lines = [
                    "HTTP request timed out.",
                    "URL: {}".format(url),
                    "METHOD: {}".format(method),
                    "TIMEOUT: {} seconds".format(timeout_seconds),
                ]
                err_msg = os.linesep.join(err_msg_lines)
                raise ToolExecutionError(tool_name=self.TOOL_NAME, cause=TimeoutError(err_msg)) from url_err

            err_msg_lines = [
                "HTTP request connection error.",
                "URL: {}".format(url),
                "DETAIL: {}".format(str(url_err)),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(tool_name=self.TOOL_NAME, cause=ConnectionError(err_msg)) from url_err

        rtnval = {
            "status_code": status_code,
            "headers": response_headers,
            "body": response_body,
        }

        return rtnval

    def _check_target(self, url: str) -> str:
        """
            Checks the URL scheme and target host and returns the URL's origin.

            :param url: The request URL.

            :returns: The normalized origin string ``scheme://host:port``.

            :raises: ToolExecutionError
        """
        url_parts = urllib.parse.urlsplit(url)
        scheme = url_parts.scheme.lower()

        if scheme not in ALLOWED_URL_SCHEMES or not url_parts.hostname:
            err_msg_lines = [
                "Only http and https URLs with a host are allowed.",
                "URL: {}".format(url),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(tool_name=self.TOOL_NAME, cause=ValueError(err_msg))

        host = url_parts.hostname.lower()

        if self._allow_private_targets is False and self._is_private_host(host):
            err_msg_lines = [
                "Refusing a request to a loopback or private address (allow_private_targets is False).",
                "URL: {}".format(url),
                "HOST: {}".format(host),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(tool_name=self.TOOL_NAME, cause=PermissionError(err_msg))

        rtnval = self._normalize_origin(url)
        return rtnval

    def _is_private_host(self, host: str) -> bool:
        """
            Determines whether a host is a loopback, private or otherwise non-public
            IP literal or a ``localhost`` name.  Host names are not resolved.

            :param host: The lower-cased host name or IP literal.

            :returns: True when the host is not a public target.
        """
        is_private = False

        if host == "localhost" or host.endswith(".localhost"):
            is_private = True
        else:
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                address = None

            if address is not None:
                is_private = (address.is_private or address.is_loopback or address.is_link_local
                              or address.is_reserved or address.is_multicast or address.is_unspecified)

        return is_private

    def _normalize_origin(self, url: str) -> str:
        """
            Builds the normalized origin ``scheme://host:port`` of a URL or origin string.

            :param url: A URL or an origin string.

            :returns: The normalized origin string.
        """
        url_parts = urllib.parse.urlsplit(url)
        scheme = url_parts.scheme.lower()
        host = (url_parts.hostname or "").lower()
        port = url_parts.port
        if port is None:
            port = DEFAULT_PORTS.get(scheme)

        if ":" in host:
            host = "[{}]".format(host)

        rtnval = "{}://{}:{}".format(scheme, host, port)
        return rtnval

    def _read_body(self, url: str, stream) -> str:
        """
            Reads and decodes a response body of at most max_response_bytes.

            :param url: The request URL, for the error message.
            :param stream: The response (or HTTPError) to read from.

            :returns: The decoded body text.

            :raises: ToolExecutionError
        """
        body_bytes = stream.read(self._max_response_bytes + 1)

        if len(body_bytes) > self._max_response_bytes:
            err_msg_lines = [
                "HTTP response body is larger than max_response_bytes.",
                "URL: {}".format(url),
                "MAX RESPONSE BYTES: {}".format(self._max_response_bytes),
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ToolExecutionError(tool_name=self.TOOL_NAME, cause=ValueError(err_msg))

        rtnval = body_bytes.decode("utf-8")
        return rtnval
