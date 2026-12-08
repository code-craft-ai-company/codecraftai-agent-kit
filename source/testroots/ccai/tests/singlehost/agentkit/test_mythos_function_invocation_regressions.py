"""
    Regression tests (Mythos scan, December 2026) for Azure Functions and GCP Cloud Functions
    invocation through the HTTPS trigger (MYT-028, MYT-029; decision D78).

    The Azure compute service called ``client.invoke`` and ``client.list_functions()`` on the
    WebSiteManagementClient and the GCP compute service called ``client.invoke`` on the Cloud
    Functions client; neither client has those methods.  Invocation now posts to the function's
    HTTPS trigger URL from PlatformConfiguration with the Azure function key (x-functions-key) or a
    GCP ID token (Authorization: Bearer, audience = trigger URL); Azure list_functions uses
    ``web_apps.list_functions(resource_group_name, name)``.

    No network and no cloud: a loopback HTTP server (127.0.0.1) or a stub opener stands in for the
    trigger, a fake id_token fetcher (or fake google-auth modules) for google-auth, and a fake
    WebSiteManagementClient for azure-mgmt-web.

    .. module:: ccai.tests.singlehost.agentkit.test_mythos_function_invocation_regressions
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Regression tests for HTTPS trigger function invocation (MYT-028, MYT-029).
"""

import contextlib
import http.server
import json
import logging
import sys
import threading
import types
import urllib.error

from ccai.credentials.gcpserviceaccountkeycredential import GcpServiceAccountKeyCredential
from ccai.credentials.secrettokencredential import SecretTokenCredential

from ccai.agentkit.errors import ConfigurationError
from ccai.agentkit.platform.adapters.azureplatformadapter import AzureComputeService
from ccai.agentkit.platform.adapters.azureplatformadapter import AzurePlatformAdapter
from ccai.agentkit.platform.adapters.gcpplatformadapter import GcpComputeService
from ccai.agentkit.platform.adapters.gcpplatformadapter import fetch_google_id_token
from ccai.agentkit.platform.aspectsfunctioninvoke import AspectsFunctionInvoke
from ccai.agentkit.platform.errors import ComputeError
from ccai.agentkit.platform.platformconfiguration import PlatformConfiguration
from ccai.agentkit.platform.platformtype import PlatformType


FUNCTION_KEY = "fk-SECRET-0123456789abcdef"
ID_TOKEN = "eyJ-FAKE-ID-TOKEN-SECRET.payload.signature"
FAKE_PRIVATE_KEY = "-----BEGIN PRIVATE KEY-----\nFAKEKEYMATERIAL\n-----END PRIVATE KEY-----\n"


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

class _Resolver:
    def __init__(self, credentials):
        self._credentials = credentials
        return

    def lookup_credential(self, name):
        return self._credentials.get(name)


class _QuietServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # A handler released after the client gave up writes to a closed socket.
        return


class _LoopbackFunction:
    """
        A loopback HTTP server standing in for a function's HTTPS trigger.  It records each
        request and answers with the configured status, body and content type, optionally
        after waiting for ``release``.
    """

    def __init__(self, status=200, body=b'{"result": "ok"}', content_type="application/json",
                 wait_for_release=False):
        self.status = status
        self.body = body
        self.content_type = content_type
        self.wait_for_release = wait_for_release
        self.release = threading.Event()
        self.requests = []
        owner = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                request_body = self.rfile.read(length)
                owner.requests.append({
                    "method": "POST",
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": request_body,
                })
                if owner.wait_for_release:
                    owner.release.wait(10)
                self.send_response(owner.status)
                self.send_header("Content-Type", owner.content_type)
                self.send_header("Content-Length", str(len(owner.body)))
                self.end_headers()
                self.wfile.write(owner.body)
                return

            def log_message(self, *args):
                return

        self._server = _QuietServer(("127.0.0.1", 0), _Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        return

    def url(self, path="/api/my-function"):
        return "http://127.0.0.1:{}{}".format(self.port, path)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc_info):
        self.release.set()
        self._server.shutdown()
        self._server.server_close()
        return False


class _LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.messages = []
        return

    def emit(self, record):
        self.messages.append(record.getMessage())
        return

    def text(self):
        return "\n".join(self.messages)


@contextlib.contextmanager
def _capture_adapter_logs():
    capture = _LogCapture()
    adapter_logger = logging.getLogger("ccai.agentkit.platform.adapters")
    original_level = adapter_logger.level
    adapter_logger.addHandler(capture)
    adapter_logger.setLevel(logging.DEBUG)
    try:
        yield capture
    finally:
        adapter_logger.removeHandler(capture)
        adapter_logger.setLevel(original_level)
    return


def _azure_config(function_trigger_urls=None, function_trigger_url_template=None, options=None,
                  with_key=True):
    effective_options = {
        "azure_function_key_credential": "fnkey",
        "azure_resource_group": "rg-agents",
        "azure_function_app_name": "agents-app",
        "allow_cleartext_credentials": True,
    }
    if options is not None:
        effective_options.update(options)
    config = PlatformConfiguration(
        platform_type=PlatformType.AZURE,
        credential_references=["fnkey"] if with_key else [],
        options=effective_options,
        function_trigger_urls=function_trigger_urls,
        function_trigger_url_template=function_trigger_url_template,
    )
    if with_key:
        key_credential = SecretTokenCredential(identifier="fnkey", categories=["secret-token"],
                                               endpoint="", token=FUNCTION_KEY)
        config.resolve_credentials(_Resolver({"fnkey": key_credential}))
    return config


def _gcp_service_account(identifier="gcp-sa", email="svc@proj.iam.gserviceaccount.com"):
    return GcpServiceAccountKeyCredential(identifier=identifier, categories=["cloud-venue"],
                                          project_id="proj", client_email=email,
                                          private_key_id="kid-1", private_key=FAKE_PRIVATE_KEY)


def _gcp_config(function_trigger_urls=None, credentials=None, options=None):
    effective_options = {"allow_cleartext_credentials": True}
    if options is not None:
        effective_options.update(options)
    credentials = credentials if credentials is not None else {}
    config = PlatformConfiguration(
        platform_type=PlatformType.GCP,
        credential_references=list(credentials.keys()),
        options=effective_options,
        function_trigger_urls=function_trigger_urls,
    )
    if len(credentials) > 0:
        config.resolve_credentials(_Resolver(credentials))
    return config


class _TokenFetcher:
    def __init__(self, token=ID_TOKEN):
        self.token = token
        self.calls = []
        return

    def __call__(self, audience, service_account_info):
        self.calls.append((audience, service_account_info))
        return self.token


def _expect_configuration_error(callable_obj):
    try:
        callable_obj()
    except ConfigurationError as exc:
        return str(exc)
    raise AssertionError("expected a ConfigurationError")


class _StubOpener:
    """A stand-in for the urllib opener that raises the given exception on every open."""

    def __init__(self, exc_factory):
        self._exc_factory = exc_factory
        self.calls = 0
        return

    def open(self, request, timeout=None):
        self.calls += 1
        raise self._exc_factory()


# --------------------------------------------------------------------------
# MYT-028: Azure Functions
# --------------------------------------------------------------------------

def test_myt028_azure_invoke_posts_to_trigger_with_function_key_header():
    with _LoopbackFunction() as function, _capture_adapter_logs() as logs:
        config = _azure_config(function_trigger_urls={"my-function": function.url()})
        svc = AzureComputeService(PlatformType.AZURE, configuration=config)

        result = svc.invoke("my-function", {"key": "value"})

    assert result.status == "success", result
    assert result.response == {"result": "ok"}, result.response
    assert len(function.requests) == 1
    request = function.requests[0]
    assert request["path"] == "/api/my-function", request["path"]
    assert request["headers"].get("x-functions-key") == FUNCTION_KEY
    assert request["headers"].get("content-type") == "application/json"
    assert json.loads(request["body"]) == {"key": "value"}
    assert FUNCTION_KEY not in request["path"], "the function key must not be put in the URL"
    assert FUNCTION_KEY not in logs.text(), "the function key must not be logged"
    return


def test_myt028_azure_invoke_uses_trigger_url_template():
    with _LoopbackFunction() as function:
        template = "http://127.0.0.1:{}/api/{{function_name}}".format(function.port)
        config = _azure_config(function_trigger_url_template=template)
        svc = AzureComputeService(PlatformType.AZURE, configuration=config)

        result = svc.invoke("process order", {"n": 1})

    assert result.status == "success"
    assert function.requests[0]["path"] == "/api/process%20order", function.requests[0]["path"]
    return


def test_myt028_azure_non_2xx_gives_error_result_with_status_and_bounded_redacted_excerpt():
    echoed_body = ("denied for key " + FUNCTION_KEY + " " + "x" * 5000).encode("utf-8")
    with _LoopbackFunction(status=401, body=echoed_body, content_type="text/plain") as function, \
            _capture_adapter_logs() as logs:
        config = _azure_config(function_trigger_urls={"my-function": function.url()})
        svc = AzureComputeService(PlatformType.AZURE, configuration=config)

        result = svc.invoke("my-function", {"key": "value"})

    assert result.status == "error", result
    assert result.error_message.startswith("HTTP 401: denied for key ***"), result.error_message
    assert len(result.error_message) <= len("HTTP 401: ") + 512, len(result.error_message)
    assert result.response.startswith("denied for key ***") and len(result.response) <= 512
    assert FUNCTION_KEY not in result.error_message, "the function key must not appear in the result"
    assert FUNCTION_KEY not in result.response
    assert FUNCTION_KEY not in logs.text()
    assert len(function.requests) == 1
    return


def test_myt028_azure_missing_trigger_url_raises_configuration_error_naming_the_fields():
    config = _azure_config()
    svc = AzureComputeService(PlatformType.AZURE, configuration=config)
    message = _expect_configuration_error(lambda: svc.invoke("my-function", {}))
    assert "function_trigger_urls" in message and "function_trigger_url_template" in message, message

    unconfigured = AzureComputeService(PlatformType.AZURE)
    message = _expect_configuration_error(lambda: unconfigured.invoke_async("my-function", {}))
    assert "function_trigger_urls" in message, message
    return


def test_myt028_azure_missing_function_key_raises_configuration_error_naming_the_option():
    config = _azure_config(function_trigger_urls={"f": "https://app.azurewebsites.net/api/f"},
                           options={"azure_function_key_credential": None}, with_key=False)
    svc = AzureComputeService(PlatformType.AZURE, configuration=config)
    message = _expect_configuration_error(lambda: svc.invoke("f", {}))
    assert "azure_function_key_credential" in message, message

    config = _azure_config(function_trigger_urls={"f": "https://app.azurewebsites.net/api/f"},
                           with_key=False)
    svc = AzureComputeService(PlatformType.AZURE, configuration=config)
    message = _expect_configuration_error(lambda: svc.invoke("f", {}))
    assert "not resolved" in message and "fnkey" in message, message
    return


def test_myt028_cleartext_trigger_url_refused_without_opt_in():
    config = _azure_config(function_trigger_urls={"f": "http://app.example/api/f?code=abc"},
                           options={"allow_cleartext_credentials": False})
    svc = AzureComputeService(PlatformType.AZURE, configuration=config)
    message = _expect_configuration_error(lambda: svc.invoke("f", {}))
    assert "allow_cleartext_credentials" in message, message
    assert "code=abc" not in message, "the query string must not be echoed"
    return


def test_myt028_azure_invoke_async_sends_synchronously_and_records_the_outcome():
    with _LoopbackFunction(status=500, body=b"boom", content_type="text/plain") as function:
        config = _azure_config(function_trigger_urls={"my-function": function.url()})
        svc = AzureComputeService(PlatformType.AZURE, configuration=config)

        request_id = svc.invoke_async("my-function", {"a": 1})

        # The request was sent on the caller's thread before invoke_async returned.
        assert len(function.requests) == 1
        assert function.requests[0]["headers"].get("x-functions-key") == FUNCTION_KEY

    result = svc.get_invocation_status(request_id)
    assert result.request_id == request_id
    assert result.status == "error" and result.error_message == "HTTP 500: boom", result.error_message

    def _refused():
        return urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))

    failing = AzureComputeService(PlatformType.AZURE, configuration=config, http_opener=_StubOpener(_refused))
    try:
        failing.invoke_async("my-function", {})
        raise AssertionError("a transport failure must raise ComputeError from invoke_async")
    except ComputeError as exc:
        assert exc.function_name == "my-function"
        assert FUNCTION_KEY not in str(exc)
    return


def test_myt028_azure_timeout_gives_timeout_result():
    with _LoopbackFunction(wait_for_release=True) as function:
        config = _azure_config(function_trigger_urls={"my-function": function.url()})
        svc = AzureComputeService(PlatformType.AZURE, configuration=config)

        result = svc.invoke("my-function", {}, timeout=0.3)

    assert result.status == "timeout", result
    assert "0.3" in result.error_message, result.error_message
    assert len(function.requests) == 1, "a timed-out POST must not be re-sent"
    return


def test_myt028_default_aspects_never_resend_and_retries_follow_aspects():
    config = _azure_config(function_trigger_urls={"f": "https://app.azurewebsites.net/api/f"})

    def _refused():
        return urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))

    opener = _StubOpener(_refused)
    svc = AzureComputeService(PlatformType.AZURE, configuration=config, http_opener=opener)
    try:
        svc.invoke("f", {})
        raise AssertionError("a refused connection must raise ComputeError")
    except ComputeError as exc:
        assert FUNCTION_KEY not in str(exc)
    assert opener.calls == 1, "the default aspects must not re-send, got {} attempts".format(opener.calls)

    retrying = AspectsFunctionInvoke(max_attempts=3, completion_interval=0.0)
    opener = _StubOpener(_refused)
    svc = AzureComputeService(PlatformType.AZURE, configuration=config, http_opener=opener)
    try:
        svc.invoke("f", {}, aspects=retrying)
        raise AssertionError("a refused connection must raise ComputeError")
    except ComputeError:
        pass
    assert opener.calls == 3, "connect-phase failures are retried up to max_attempts, got {}".format(opener.calls)

    # A read timeout happens after the request was delivered: not re-sent by the default filter.
    opener = _StubOpener(lambda: TimeoutError("timed out"))
    svc = AzureComputeService(PlatformType.AZURE, configuration=config, http_opener=opener)
    result = svc.invoke("f", {}, aspects=retrying)
    assert result.status == "timeout"
    assert opener.calls == 1, "a possibly delivered POST must not be re-sent, got {}".format(opener.calls)
    return


def test_myt028_azure_list_functions_uses_web_apps_list_functions():
    recorder = []

    class _Envelope:
        def __init__(self, name):
            self.name = name

    class _WebApps:
        def list_functions(self, resource_group_name, name):
            recorder.append((resource_group_name, name))
            return iter([_Envelope("agents-app/fn-one"), _Envelope("agents-app/fn-two")])

    class _WebSiteManagementClient:
        web_apps = _WebApps()

    adapter = AzurePlatformAdapter(configuration=_azure_config(),
                                   functions_client=_WebSiteManagementClient(),
                                   blob_service_client=object(), servicebus_client=object())
    svc = adapter.get_compute_service()

    assert svc.list_functions() == ["fn-one", "fn-two"]
    assert recorder == [("rg-agents", "agents-app")], recorder
    assert svc.is_available() is True
    return


def test_myt028_azure_list_functions_missing_resource_group_raises_configuration_error():
    config = _azure_config(options={"azure_resource_group": ""})
    svc = AzureComputeService(PlatformType.AZURE, configuration=config, functions_client=object())
    message = _expect_configuration_error(svc.list_functions)
    assert "azure_resource_group" in message, message

    config = _azure_config(options={"azure_function_app_name": None})
    svc = AzureComputeService(PlatformType.AZURE, configuration=config, functions_client=object())
    message = _expect_configuration_error(svc.list_functions)
    assert "azure_function_app_name" in message, message
    return


def test_myt028_configuration_trigger_fields_round_trip_and_validation():
    original = PlatformConfiguration(
        platform_type=PlatformType.AZURE,
        function_trigger_urls={"f": "https://app.azurewebsites.net/api/f"},
        function_trigger_url_template="https://app.azurewebsites.net/api/{function_name}",
    )
    restored = PlatformConfiguration.from_json(original.to_json())
    assert restored.function_trigger_urls == {"f": "https://app.azurewebsites.net/api/f"}
    assert restored.function_trigger_url_template == "https://app.azurewebsites.net/api/{function_name}"
    assert restored.resolve_function_trigger_url("g") == "https://app.azurewebsites.net/api/g"

    message = _expect_configuration_error(lambda: PlatformConfiguration(
        platform_type=PlatformType.AZURE, function_trigger_url_template="https://app/api/"))
    assert "function_trigger_url_template" in message, message

    message = _expect_configuration_error(lambda: PlatformConfiguration.from_dict(
        {"platform_type": "gcp", "function_trigger_urls": ["https://x"]}))
    assert "function_trigger_urls" in message, message
    return


# --------------------------------------------------------------------------
# MYT-029: GCP Cloud Functions
# --------------------------------------------------------------------------

def test_myt029_gcp_invoke_sends_id_token_with_trigger_url_audience():
    fetcher = _TokenFetcher()
    with _LoopbackFunction() as function, _capture_adapter_logs() as logs:
        trigger_url = function.url("/my-function")
        config = _gcp_config(function_trigger_urls={"my-function": trigger_url})
        svc = GcpComputeService(PlatformType.GCP, configuration=config, id_token_fetcher=fetcher)

        result = svc.invoke("my-function", {"key": "value"})

    assert result.status == "success", result
    assert result.response == {"result": "ok"}
    assert fetcher.calls == [(trigger_url, None)], "ADC is used and the audience is the trigger URL: {}".format(
        fetcher.calls)
    request = function.requests[0]
    assert request["path"] == "/my-function"
    assert request["headers"].get("authorization") == "Bearer " + ID_TOKEN
    assert json.loads(request["body"]) == {"key": "value"}
    assert ID_TOKEN not in logs.text(), "the ID token must not be logged"
    return


def test_myt029_gcp_service_account_credential_signs_the_id_token_and_errors_redact_it():
    fetcher = _TokenFetcher()
    echoed_body = ("bad token " + ID_TOKEN).encode("utf-8")
    with _LoopbackFunction(status=403, body=echoed_body, content_type="text/plain") as function, \
            _capture_adapter_logs() as logs:
        config = _gcp_config(function_trigger_urls={"f": function.url("/f?trace=1")},
                             credentials={"gcp-sa": _gcp_service_account()},
                             options={"gcp_id_token_credential": "gcp-sa"})
        svc = GcpComputeService(PlatformType.GCP, configuration=config, id_token_fetcher=fetcher)

        result = svc.invoke("f", {})

    assert result.status == "error" and result.error_message == "HTTP 403: bad token ***", result.error_message
    audience, info = fetcher.calls[0]
    assert audience == function.url("/f"), "the audience omits the query string: {}".format(audience)
    assert info["client_email"] == "svc@proj.iam.gserviceaccount.com"
    assert info["private_key"] == FAKE_PRIVATE_KEY
    assert info["type"] == "service_account"
    assert ID_TOKEN not in result.error_message and ID_TOKEN not in result.response
    assert ID_TOKEN not in logs.text()
    assert FAKE_PRIVATE_KEY not in logs.text()
    return


def test_myt029_gcp_several_service_accounts_need_the_option():
    config = _gcp_config(function_trigger_urls={"f": "https://r-p.cloudfunctions.net/f"},
                         credentials={"sa-1": _gcp_service_account("sa-1"),
                                      "sa-2": _gcp_service_account("sa-2", "other@proj.iam.gserviceaccount.com")})
    svc = GcpComputeService(PlatformType.GCP, configuration=config, id_token_fetcher=_TokenFetcher())
    message = _expect_configuration_error(lambda: svc.invoke("f", {}))
    assert "gcp_id_token_credential" in message, message

    config = _gcp_config(function_trigger_urls={"f": "https://r-p.cloudfunctions.net/f"},
                         options={"gcp_id_token_credential": "missing"})
    svc = GcpComputeService(PlatformType.GCP, configuration=config, id_token_fetcher=_TokenFetcher())
    message = _expect_configuration_error(lambda: svc.invoke("f", {}))
    assert "gcp_id_token_credential" in message and "missing" in message, message
    return


def test_myt029_gcp_missing_trigger_url_raises_configuration_error_naming_the_fields():
    svc = GcpComputeService(PlatformType.GCP, configuration=_gcp_config(), id_token_fetcher=_TokenFetcher())
    message = _expect_configuration_error(lambda: svc.invoke("f", {}))
    assert "function_trigger_urls" in message and "function_trigger_url_template" in message, message

    unconfigured = GcpComputeService(PlatformType.GCP, id_token_fetcher=_TokenFetcher())
    message = _expect_configuration_error(lambda: unconfigured.invoke_async("f", {}))
    assert "function_trigger_urls" in message, message
    return


def test_myt029_gcp_token_failure_raises_compute_error():
    def _failing_fetcher(audience, info):
        raise RuntimeError("metadata server unavailable")

    config = _gcp_config(function_trigger_urls={"f": "https://r-p.cloudfunctions.net/f"})
    svc = GcpComputeService(PlatformType.GCP, configuration=config, id_token_fetcher=_failing_fetcher,
                            http_opener=_StubOpener(lambda: AssertionError("no request without a token")))
    try:
        svc.invoke("f", {})
        raise AssertionError("a failed token request must raise ComputeError")
    except ComputeError as exc:
        assert exc.function_name == "f"
        assert "Application Default Credentials" in str(exc), str(exc)
    return


def test_myt029_gcp_invoke_async_sends_synchronously_and_records_the_outcome():
    fetcher = _TokenFetcher()
    with _LoopbackFunction(body=b"plain text reply", content_type="text/plain") as function:
        config = _gcp_config(function_trigger_urls={"f": function.url("/f")})
        svc = GcpComputeService(PlatformType.GCP, configuration=config, id_token_fetcher=fetcher)

        request_id = svc.invoke_async("f", {"a": 1})

        assert len(function.requests) == 1, "the request is sent before invoke_async returns"
        assert function.requests[0]["headers"].get("authorization") == "Bearer " + ID_TOKEN

    result = svc.get_invocation_status(request_id)
    assert result.status == "success", result
    assert result.response == "plain text reply"
    assert result.request_id == request_id

    failing = GcpComputeService(PlatformType.GCP, configuration=config, id_token_fetcher=fetcher,
                                http_opener=_StubOpener(lambda: RuntimeError("connection failed")))
    try:
        failing.invoke_async("f", {})
        raise AssertionError("a transport failure must raise ComputeError from invoke_async")
    except ComputeError as exc:
        assert exc.function_name == "f"
        assert ID_TOKEN not in str(exc)
    return


def test_myt029_default_fetcher_uses_google_auth():
    calls = []

    class _Request:
        pass

    class _IDTokenCredentials:
        def __init__(self, info, target_audience):
            self.info = info
            self.target_audience = target_audience
            self.token = None
            return

        @classmethod
        def from_service_account_info(cls, info, target_audience):
            calls.append(("service_account", info["client_email"], target_audience))
            return cls(info, target_audience)

        def refresh(self, request):
            assert isinstance(request, _Request)
            self.token = "sa-token"
            return

    def _fetch_id_token(request, audience):
        assert isinstance(request, _Request)
        calls.append(("adc", audience))
        return "adc-token"

    fake_modules = {
        "google.auth": types.ModuleType("google.auth"),
        "google.auth.transport": types.ModuleType("google.auth.transport"),
        "google.auth.transport.requests": types.ModuleType("google.auth.transport.requests"),
        "google.oauth2": types.ModuleType("google.oauth2"),
        "google.oauth2.id_token": types.ModuleType("google.oauth2.id_token"),
        "google.oauth2.service_account": types.ModuleType("google.oauth2.service_account"),
    }
    fake_modules["google.auth.transport.requests"].Request = _Request
    fake_modules["google.oauth2.id_token"].fetch_id_token = _fetch_id_token
    fake_modules["google.oauth2.service_account"].IDTokenCredentials = _IDTokenCredentials
    fake_modules["google.oauth2"].id_token = fake_modules["google.oauth2.id_token"]
    fake_modules["google.oauth2"].service_account = fake_modules["google.oauth2.service_account"]

    saved = {name: sys.modules.get(name) for name in fake_modules}
    sys.modules.update(fake_modules)
    try:
        adc_token = fetch_google_id_token("https://r-p.cloudfunctions.net/f")
        sa_token = fetch_google_id_token("https://r-p.cloudfunctions.net/f",
                                         {"client_email": "svc@proj.iam.gserviceaccount.com",
                                          "private_key": FAKE_PRIVATE_KEY})
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    assert adc_token == "adc-token" and sa_token == "sa-token"
    assert calls == [
        ("adc", "https://r-p.cloudfunctions.net/f"),
        ("service_account", "svc@proj.iam.gserviceaccount.com", "https://r-p.cloudfunctions.net/f"),
    ], calls
    return


if __name__ == "__main__":
    from ccai.testbase.entrypoints import generic_test_entrypoint
    generic_test_entrypoint()
