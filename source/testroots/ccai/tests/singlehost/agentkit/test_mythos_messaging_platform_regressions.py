"""
    Regression tests (Mythos scan, December 2026) for agent messaging transports and the platform layer.

    MYT-031 (HTTP request/response), MYT-204 (transport TLS / https host),
    MYT-205 (WebSocket malformed frame), MYT-312 (AWS list pagination),
    MYT-695 (protobuf format), MYT-852 (app_context attribute), MYT-853 (platform detection).

    No network: urllib.request.urlopen and the cloud SDK clients are local fakes.
    Each test failed before the corresponding fix (Mythos scan, December 2026).
"""

import json
import os
import tempfile
import urllib.request

from ccai.agentkit.agent import Agent
from ccai.agentkit.agentaddress import AgentAddress
from ccai.agentkit.agentconfiguration import AgentConfiguration
from ccai.agentkit.agentregistry import AgentRegistry
from ccai.agentkit.errors import ConfigurationError
from ccai.agentkit.lifecyclestate import LifecycleState
from ccai.agentkit.message import Message
from ccai.agentkit.messagepattern import MessagePattern
from ccai.agentkit.messagingconfiguration import MessagingConfiguration
from ccai.agentkit.messagingerrors import TransportError
from ccai.agentkit.platform.adapters.awsplatformadapter import AwsStorageService
from ccai.agentkit.platform.platformdetector import PlatformDetector
from ccai.agentkit.platform.platformtype import PlatformType
from ccai.agentkit.transportconfiguration import TransportConfiguration
from ccai.agentkit.transports.httptransport import HttpTransport
from ccai.agentkit.transports.websockettransport import WebSocketTransport


class _SyncAgent(Agent):
    def initialize(self):
        return

    def start(self):
        return

    def pause(self):
        return

    def resume(self):
        return

    def stop(self):
        return

    def reset(self):
        return


def _message(pattern=MessagePattern.FIRE_AND_FORGET, correlation_id=None, sender="peer", recipient="me"):
    return Message(sender=AgentAddress(sender, "http"), recipient=AgentAddress(recipient, "http"),
                   payload={"x": 1}, pattern=pattern, correlation_id=correlation_id)


# --------------------------------------------------------------------------
# MYT-031
# --------------------------------------------------------------------------

def test_myt031_http_request_receives_reply_from_response_body():
    AgentRegistry.instance()._reset()
    original = urllib.request.urlopen

    class _Resp:
        status = 200

        def __init__(self, body):
            self._body = body

        def read(self, *args):
            return self._body

        def getheaders(self):
            return []

        def close(self):
            return

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=None, context=None):
        sent = json.loads(request.data.decode("utf-8"))
        reply = _message(MessagePattern.RESPONSE, correlation_id=sent.get("correlation_id") or sent.get("identifier"),
                         sender="peer", recipient=sent["sender"]["agent_identifier"])
        return _Resp(json.dumps(reply.as_dict()).encode("utf-8"))

    urllib.request.urlopen = fake_urlopen
    try:
        agent = _SyncAgent(AgentConfiguration.from_dict({"identity": {"name": "req", "version": "1"}}))
        transport = HttpTransport("http", TransportConfiguration("http", "127.0.0.1", 9))
        transport.connect()
        agent.register_transport(transport)
        agent.address_resolver.register_address("peer", "http", {"host": "127.0.0.1", "port": 9})
        response = agent.request("peer", {"q": 1}, transport_name="http", timeout=0.5)
        assert response.pattern == MessagePattern.RESPONSE
    finally:
        urllib.request.urlopen = original
        AgentRegistry.instance()._reset()
    return


# --------------------------------------------------------------------------
# MYT-204
# --------------------------------------------------------------------------

def test_myt204_https_host_gives_https_url():
    transport = HttpTransport("h", TransportConfiguration("http", "https://example.com", 443))
    transport.connect()
    assert transport._base_url.startswith("https://") and "http://https://" not in transport._base_url, \
        "base URL {!r}".format(transport._base_url)
    return


def test_myt204_credentials_refused_over_explicit_cleartext():
    cfg = TransportConfiguration("http", "example.com", 80, options={"tls": False},
                                 credential_references={"authorization": "Bearer s3cr3t"})
    transport = HttpTransport("h", cfg)
    refused = False
    try:
        transport.connect()
    except ConfigurationError:
        refused = True
    assert refused is True, "an Authorization credential was attached to a cleartext endpoint"
    return


def test_myt204_tls_option_contradicting_host_scheme_is_rejected():
    cfg = TransportConfiguration("http", "https://example.com", 443, options={"tls": False})
    rejected = False
    try:
        HttpTransport("h", cfg).connect()
    except ConfigurationError:
        rejected = True
    assert rejected is True
    return


def test_myt204_credentials_not_sent_over_cleartext_by_default():
    cfg = TransportConfiguration("http", "example.com", 443,
                                 credential_references={"authorization": "Bearer s3cr3t"})
    transport = HttpTransport("h", cfg)
    transport.connect()
    cleartext_with_secret = transport._base_url.startswith("http://") and \
        "Authorization" in transport._default_headers
    assert not cleartext_with_secret, "Authorization header over {}".format(transport._base_url)
    return


# --------------------------------------------------------------------------
# MYT-205
# --------------------------------------------------------------------------

def test_myt205_malformed_frame_does_not_disconnect():
    bad = _message().as_dict()
    bad["pattern"] = "BOGUS"
    good = _message().as_dict()
    frames = [json.dumps(bad), json.dumps(good)]

    class _FakeWs:
        def recv(self):
            return frames.pop(0)

        def close(self):
            return

    transport = WebSocketTransport("ws", TransportConfiguration("websocket", "127.0.0.1", 9))
    transport._ws_client = _FakeWs()
    transport._ws_url = "ws://127.0.0.1:9"
    transport._connected = True
    transport._connection_state = "connected"
    try:
        transport.receive()
    except TransportError:
        pass
    assert transport.is_connected() is True, "one malformed frame marked the transport disconnected"
    message = transport.receive()
    assert message.payload == {"x": 1}
    return


# --------------------------------------------------------------------------
# MYT-312
# --------------------------------------------------------------------------

def test_myt205_message_from_dict_rejects_malformed_data():
    from ccai.agentkit.messagingerrors import MessageSerializationError

    bad = _message().as_dict()
    bad["pattern"] = "BOGUS"
    for data in (bad, {"sender": {}}, ["not", "a", "dict"]):
        raised = False
        try:
            Message.from_dict(data)
        except MessageSerializationError:
            raised = True
        assert raised is True, "malformed message data was not rejected: {!r}".format(data)
    return


def test_myt312_lambda_and_sqs_lists_follow_next_tokens():
    from ccai.agentkit.platform.adapters.awsplatformadapter import AwsComputeService
    from ccai.agentkit.platform.adapters.awsplatformadapter import AwsMessagingService

    class _FakeLambda:
        def list_functions(self, **kwargs):
            if kwargs.get("Marker") is None:
                return {"Functions": [{"FunctionName": "f{}".format(i)} for i in range(50)], "NextMarker": "m2"}
            return {"Functions": [{"FunctionName": "last"}]}

    class _FakeSqs:
        def list_queues(self, **kwargs):
            if kwargs.get("NextToken") is None:
                return {"QueueUrls": ["https://sqs/1/q1"], "NextToken": "t2"}
            return {"QueueUrls": ["https://sqs/1/q2"]}

    compute = AwsComputeService(PlatformType.AWS, region="us-east-1", lambda_client=_FakeLambda())
    assert len(compute.list_functions()) == 51
    messaging = AwsMessagingService(PlatformType.AWS, region="us-east-1", sqs_client=_FakeSqs())
    assert messaging.list_queues() == ["q1", "q2"]
    return


def test_myt312_s3_list_objects_follows_continuation_token():
    class _FakeS3:
        def list_objects_v2(self, **kwargs):
            if kwargs.get("ContinuationToken") is None:
                return {"Contents": [{"Key": "k{}".format(i)} for i in range(1000)],
                        "IsTruncated": True, "NextContinuationToken": "t2"}
            return {"Contents": [{"Key": "k{}".format(i)} for i in range(1000, 1500)], "IsTruncated": False}

        def get_paginator(self, name):
            client = self

            class _Pager:
                def paginate(self, **kwargs):
                    token = None
                    while True:
                        call = dict(kwargs)
                        if token is not None:
                            call["ContinuationToken"] = token
                        page = client.list_objects_v2(**call)
                        yield page
                        if not page.get("IsTruncated"):
                            break
                        token = page["NextContinuationToken"]
            return _Pager()

    svc = AwsStorageService(PlatformType.AWS, region="us-east-1", s3_client=_FakeS3())
    keys = svc.list_objects("bucket")
    assert len(keys) == 1500, "returned {} of 1500 keys".format(len(keys))
    return


# --------------------------------------------------------------------------
# MYT-695
# --------------------------------------------------------------------------

def test_myt695_protobuf_serializer_is_deprecated_and_explains_dict_input():
    import warnings

    from ccai.agentkit.messagingerrors import MessageSerializationError
    from ccai.agentkit.protobufmessageserializer import ProtobufMessageSerializer

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        serializer = ProtobufMessageSerializer()
    deprecations = [w for w in caught if issubclass(w.category, DeprecationWarning)]
    assert len(deprecations) == 1, "constructing the protobuf serializer gave no DeprecationWarning"

    detail = None
    try:
        serializer.serialize(_message().as_dict())
    except MessageSerializationError as ser_err:
        detail = str(ser_err)
    assert detail is not None and "json" in detail, "unclear error for a message dict: {!r}".format(detail)
    return


# --------------------------------------------------------------------------
# MYT-852
# --------------------------------------------------------------------------

def test_myt852_loaders_agree_on_app_context_attribute():
    class _Ctx:
        def __init__(self, directory):
            self.directory = directory

    with tempfile.TemporaryDirectory() as root:
        with open(os.path.join(root, "agent.json"), "w") as fh:
            json.dump({"identity": {"name": "a", "version": "1"}}, fh)
        with open(os.path.join(root, "messaging.json"), "w") as fh:
            json.dump({"default_transport": "http", "default_serialization_format": "json"}, fh)
        ctx = _Ctx(root)
        AgentConfiguration.from_json_file("agent.json", ctx)
        MessagingConfiguration.from_json_file("messaging.json", ctx)
    return


def test_myt852_canonical_configuration_attribute_and_missing_directory():
    class _CanonicalCtx:
        def __init__(self, configuration):
            self.configuration = configuration

    with tempfile.TemporaryDirectory() as root:
        with open(os.path.join(root, "messaging.json"), "w") as fh:
            json.dump({"default_transport": "http", "default_serialization_format": "json"}, fh)
        MessagingConfiguration.from_json_file("messaging.json", _CanonicalCtx(root))

        raised = False
        try:
            AgentConfiguration.from_json_file("agent.json", object())
        except ConfigurationError:
            raised = True
        assert raised is True, "an app_context without a directory attribute was silently ignored"
    return


# --------------------------------------------------------------------------
# MYT-853
# --------------------------------------------------------------------------

_CLOUD_VARS = ("AWS_LAMBDA_FUNCTION_NAME", "AWS_EXECUTION_ENV", "AWS_REGION",
               "AZURE_FUNCTIONS_ENVIRONMENT", "WEBSITE_SITE_NAME", "AZURE_REGION",
               "FUNCTIONS_WORKER_RUNTIME", "WEBSITE_INSTANCE_ID", "K_SERVICE", "FUNCTION_TARGET",
               "GOOGLE_CLOUD_PROJECT", "FUNCTION_NAME", "GCP_REGION")


def _with_env(values, func):
    saved = {k: os.environ.get(k) for k in _CLOUD_VARS}
    for k in _CLOUD_VARS:
        os.environ.pop(k, None)
    os.environ.update(values)
    try:
        return func()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_myt853_workstation_region_variable_is_not_a_cloud_runtime():
    result = _with_env({"AWS_REGION": "us-east-1"}, lambda: PlatformDetector().detect())
    assert result is PlatformType.LOCAL, "AWS_REGION alone detected as {}".format(result)
    return


def test_myt853_cli_variables_for_two_clouds_do_not_abort():
    result = _with_env({"AWS_REGION": "us-east-1", "GOOGLE_CLOUD_PROJECT": "p"},
                       lambda: PlatformDetector().detect())
    assert result is PlatformType.LOCAL
    return


# --------------------------------------------------------------------------
# MYT-028 / MYT-029 (the parts that do not depend on the invocation credential shape)
# --------------------------------------------------------------------------

class _Recorder:
    def __init__(self):
        self.calls = []
        return


def test_myt028_azure_complete_message_gets_received_message_object():
    from ccai.agentkit.platform.adapters.azureplatformadapter import AzureMessagingService

    recorder = _Recorder()

    class _SbMessage:
        message_id = "m-1"
        lock_token = "lock-1"
        application_properties = {}

        def __str__(self):
            return '{"x": 1}'

    received = _SbMessage()

    class _Receiver:
        def receive_messages(self, **kwargs):
            return [received]

        def complete_message(self, message):
            recorder.calls.append(message)
            return

    class _Client:
        def get_queue_receiver(self, queue_name):
            return _Receiver()

    svc = AzureMessagingService(PlatformType.AZURE, servicebus_client=_Client())
    messages = svc.receive_messages("q")
    svc.acknowledge_message("q", messages[0].receipt_handle)
    assert recorder.calls == [received], "complete_message got {!r}".format(recorder.calls)
    return


def test_myt028_azure_queue_admin_uses_administration_client():
    from ccai.agentkit.platform.adapters.azureplatformadapter import AzureMessagingService

    recorder = _Recorder()

    class _Admin:
        def create_queue(self, name):
            recorder.calls.append(("create", name))

        def delete_queue(self, name):
            recorder.calls.append(("delete", name))

        def list_queues(self):
            return []

    class _ClientWithoutAdmin:
        pass

    svc = AzureMessagingService(PlatformType.AZURE, servicebus_client=_ClientWithoutAdmin(),
                                servicebus_admin_client=_Admin())
    svc.create_queue("q")
    svc.delete_queue("q")
    assert svc.list_queues() == []
    assert recorder.calls == [("create", "q"), ("delete", "q")]
    return


def test_myt029_gcp_create_queue_creates_subscription_and_pull_waits():
    from ccai.agentkit.platform.adapters.gcpplatformadapter import GcpMessagingService

    recorder = _Recorder()

    class _Publisher:
        def create_topic(self, name):
            recorder.calls.append(("create_topic", name))

        def delete_topic(self, topic):
            recorder.calls.append(("delete_topic", topic))

    class _PullResponse:
        received_messages = []

    class _Subscriber:
        def create_subscription(self, name, topic):
            recorder.calls.append(("create_subscription", name, topic))

        def delete_subscription(self, subscription):
            recorder.calls.append(("delete_subscription", subscription))

        def pull(self, **kwargs):
            recorder.calls.append(("pull", kwargs.get("timeout")))
            return _PullResponse()

    svc = GcpMessagingService(PlatformType.GCP, publisher_client=_Publisher(),
                              subscriber_client=_Subscriber())
    svc._project_id = "p"
    svc.create_queue("q")
    svc.receive_messages("q", wait_time=2.5)
    svc.delete_queue("q")
    assert recorder.calls == [
        ("create_topic", "projects/p/topics/q"),
        ("create_subscription", "projects/p/subscriptions/q", "projects/p/topics/q"),
        ("pull", 2.5),
        ("delete_subscription", "projects/p/subscriptions/q"),
        ("delete_topic", "projects/p/topics/q"),
    ], "calls: {}".format(recorder.calls)
    return
