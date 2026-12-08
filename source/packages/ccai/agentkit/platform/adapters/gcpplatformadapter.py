"""
    Defines the GcpPlatformAdapter and its GCP service implementations
    for running agents on Google Cloud Platform. Provides GcpComputeService
    (GCP Cloud Functions, invoked through their HTTPS triggers), GcpStorageService
    (GCP Cloud Storage), and GcpMessagingService (GCP Pub/Sub).

    .. module:: ccai.agentkit.platform.adapters.gcpplatformadapter
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: GCP platform adapter with Cloud Functions, Cloud Storage, and Pub/Sub services.
"""

import json
import logging
import os
import uuid

from datetime import datetime
from typing import Callable
from typing import Optional

from ccai.agentkit.errors import ConfigurationError
from ccai.agentkit.platform.adapters.httptriggerinvoker import HttpTriggerInvoker
from ccai.agentkit.platform.adapters.httptriggerinvoker import display_url
from ccai.agentkit.platform.adapters.platformadapter import PlatformAdapter
from ccai.agentkit.platform.aspectsfunctioninvoke import AspectsFunctionInvoke
from ccai.agentkit.platform.aspectsfunctioninvoke import DEFAULT_FUNCTION_INVOKE_ASPECTS
from ccai.agentkit.platform.errors import ComputeError
from ccai.agentkit.platform.errors import MessagingError
from ccai.agentkit.platform.errors import StorageError
from ccai.agentkit.platform.platformconfiguration import PlatformConfiguration
from ccai.agentkit.platform.platformtype import PlatformType
from ccai.agentkit.platform.services.computeservice import ComputeService
from ccai.agentkit.platform.services.invocationresult import InvocationResult
from ccai.agentkit.platform.services.messagingservice import MessagingService
from ccai.agentkit.platform.services.queuemessage import QueueMessage
from ccai.agentkit.platform.services.storageobject import StorageObject
from ccai.agentkit.platform.services.storageservice import StorageService


logger = logging.getLogger("ccai.agentkit.platform.adapters")


# The OAuth2 token endpoint of a service-account key that names none.
GOOGLE_DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"


# ---------------------------------------------------------------------------
# GcpComputeService
# ---------------------------------------------------------------------------

def fetch_google_id_token(audience: str, service_account_info: Optional[dict] = None) -> str:
    """
        Obtains a Google-signed ID token for an audience with google-auth: from the
        service-account key when one is given
        (google.oauth2.service_account.IDTokenCredentials), otherwise from Application
        Default Credentials (google.oauth2.id_token.fetch_id_token).

        :param audience: The token audience, the function's trigger URL.
        :param service_account_info: Optional service-account key information
            (the fields of a service-account JSON key).

        :returns: The ID token string.
        :raises: ImportError when google-auth or its requests transport is not installed.
    """
    from google.auth.transport.requests import Request
    from google.oauth2 import id_token
    from google.oauth2 import service_account

    request = Request()

    if service_account_info is not None:
        id_credentials = service_account.IDTokenCredentials.from_service_account_info(
            service_account_info,
            target_audience=audience
        )
        id_credentials.refresh(request)
        rtnval = id_credentials.token
    else:
        rtnval = id_token.fetch_id_token(request, audience)

    return rtnval


def _service_account_info_from_credential(credential) -> Optional[dict]:
    """
        Returns service-account key information from a resolved credential: a
        GcpServiceAccountKeyCredential (or any object with the same attributes) or a
        dictionary with the fields of a service-account JSON key.

        :param credential: The resolved credential.

        :returns: A service-account info dictionary, or None when the credential is not a
            service-account key.
    """
    rtnval = None

    if isinstance(credential, dict):
        if "client_email" in credential and "private_key" in credential:
            info = dict(credential)
            info.setdefault("type", "service_account")
            info.setdefault("token_uri", GOOGLE_DEFAULT_TOKEN_URI)
            rtnval = info

    else:
        client_email = getattr(credential, "client_email", None)
        private_key = getattr(credential, "private_key", None)
        if isinstance(client_email, str) and isinstance(private_key, str):
            token_uri = getattr(credential, "token_uri", None)
            rtnval = {
                "type": "service_account",
                "project_id": getattr(credential, "project_id", None),
                "private_key_id": getattr(credential, "private_key_id", None),
                "private_key": private_key,
                "client_email": client_email,
                "token_uri": token_uri if token_uri else GOOGLE_DEFAULT_TOKEN_URI
            }

    return rtnval


class GcpComputeService(ComputeService):
    """
        Compute service implementation for GCP Cloud Functions.

        Functions are invoked through their HTTPS trigger (D78): the payload is
        posted as JSON to the trigger URL that PlatformConfiguration resolves for
        the function (``function_trigger_urls`` or ``function_trigger_url_template``),
        with ``Authorization: Bearer <ID token>``.  The ID token's audience is the
        trigger URL (without query string).  It is obtained with google-auth from
        the service-account credential when one is configured (the credential named
        by the option ``gcp_id_token_credential``, or the only service-account key
        among the resolved credentials), otherwise from Application Default
        Credentials.  The token is never logged and is redacted from error messages.

        list_functions uses the Cloud Functions FunctionServiceClient.

        Timeouts and retries come from an AspectsFunctionInvoke; the default never
        re-sends a request.

        :param platform_type: The PlatformType (expected to be GCP).
        :param configuration: An optional PlatformConfiguration.
        :param region: The GCP region string.
        :param functions_client: An optional pre-configured GCP Cloud Functions client.
        :param aspects: Optional AspectsFunctionInvoke used when a call passes none.
        :param http_opener: An optional object with an ``open(request, timeout=...)``
            method used to send trigger requests (a urllib.request.OpenerDirector).
        :param id_token_fetcher: An optional callable ``(audience, service_account_info)``
            returning an ID token string; defaults to :func:`fetch_google_id_token`.
    """

    OPTION_ID_TOKEN_CREDENTIAL = "gcp_id_token_credential"

    def __init__(self, platform_type: PlatformType,
                 configuration: PlatformConfiguration = None,
                 region: str = None,
                 functions_client=None,
                 aspects: Optional[AspectsFunctionInvoke] = None,
                 http_opener=None,
                 id_token_fetcher: Optional[Callable[[str, Optional[dict]], str]] = None) -> None:
        super().__init__(
            service_name="gcp-cloud-functions",
            platform_type=platform_type,
            configuration=configuration
        )
        self._region = region
        self._functions_client = functions_client
        self._project_id = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
        self._aspects = aspects if aspects is not None else DEFAULT_FUNCTION_INVOKE_ASPECTS
        self._id_token_fetcher = id_token_fetcher if id_token_fetcher is not None else fetch_google_id_token
        self._invoker = HttpTriggerInvoker(
            platform_type=PlatformType.GCP,
            service_label="GCP Cloud Functions",
            opener=http_opener
        )
        return

    def _get_client(self):
        """
            Returns the GCP Cloud Functions client, creating one if not
            already provided.

            :returns: A GCP Cloud Functions client.
            :raises: ComputeError
        """
        if self._functions_client is not None:
            rtnval = self._functions_client
            return rtnval

        try:
            from google.cloud import functions_v2

            client_kwargs = {}

            if self._configuration is not None:
                resolved = self._configuration.resolved_credentials
                if len(resolved) > 0:
                    first_cred = list(resolved.values())[0]
                    client_kwargs["credentials"] = first_cred

                overrides = self._configuration.service_endpoint_overrides
                if "functions" in overrides:
                    client_kwargs["client_options"] = {
                        "api_endpoint": overrides["functions"]
                    }

            self._functions_client = functions_v2.FunctionServiceClient(**client_kwargs)
            rtnval = self._functions_client

        except Exception as exc:
            err_msg_lines = [
                "Failed to create GCP Cloud Functions client.",
                "  Region: {!r}".format(self._region),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise ComputeError(
                err_msg,
                function_name="client_init",
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return rtnval

    def _resolve_trigger_url(self, function_name: str) -> str:
        """
            Returns the HTTPS trigger URL configured for a function.

            :param function_name: The name of the function.

            :returns: The trigger URL.
            :raises: ConfigurationError
        """
        if self._configuration is None:
            err_msg_lines = [
                "GcpComputeService has no PlatformConfiguration; function invocation needs one.",
                "  Required configuration: function_trigger_urls, function_trigger_url_template"
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg)

        rtnval = self._configuration.resolve_function_trigger_url(function_name)
        return rtnval

    def _resolve_service_account_info(self) -> Optional[dict]:
        """
            Returns the service-account key information used to sign ID tokens: the
            credential named by the option ``gcp_id_token_credential`` when set, otherwise
            the only service-account key among the resolved credentials, otherwise None
            (Application Default Credentials).

            :returns: A service-account info dictionary or None.
            :raises: ConfigurationError when the named credential is missing or is not a
                service-account key, or several service-account keys are resolved and none
                is named.
        """
        rtnval = None

        if self._configuration is None:
            return rtnval

        options = self._configuration.options
        resolved = self._configuration.resolved_credentials
        credential_name = options.get(self.OPTION_ID_TOKEN_CREDENTIAL, None)

        if credential_name is not None:
            if not isinstance(credential_name, str) or credential_name not in resolved:
                err_msg_lines = [
                    "The GCP ID token credential is not resolved.",
                    "  options[{!r}]: {!r}".format(self.OPTION_ID_TOKEN_CREDENTIAL, credential_name),
                    "  List the credential in 'credential_references' and call resolve_credentials()."
                ]
                err_msg = os.linesep.join(err_msg_lines)
                raise ConfigurationError(err_msg)

            credential = resolved[credential_name]
            rtnval = _service_account_info_from_credential(credential)
            if rtnval is None:
                err_msg_lines = [
                    "The GCP ID token credential is not a service-account key.",
                    "  options[{!r}]: {!r}".format(self.OPTION_ID_TOKEN_CREDENTIAL, credential_name),
                    "  Credential type: {}".format(type(credential).__name__),
                    "  Expected a GcpServiceAccountKeyCredential or a service-account key mapping."
                ]
                err_msg = os.linesep.join(err_msg_lines)
                raise ConfigurationError(err_msg)

            return rtnval

        candidates = []
        for candidate_name, credential in resolved.items():
            info = _service_account_info_from_credential(credential)
            if info is not None:
                candidates.append((candidate_name, info))

        if len(candidates) == 1:
            rtnval = candidates[0][1]
        elif len(candidates) > 1:
            err_msg_lines = [
                "Several GCP service-account credentials are resolved; name the one that signs ID tokens.",
                "  Candidates: {}".format(sorted([name for name, _ in candidates])),
                "  Set the platform configuration option options[{!r}].".format(self.OPTION_ID_TOKEN_CREDENTIAL)
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg)

        return rtnval

    def _fetch_id_token(self, function_name: str, audience: str,
                        service_account_info: Optional[dict]) -> str:
        """
            Obtains the ID token for an invocation.

            :param function_name: The name of the function, for error messages.
            :param audience: The token audience.
            :param service_account_info: Service-account key information or None (ADC).

            :returns: The ID token.
            :raises: ComputeError
        """
        source = "service-account credential" if service_account_info is not None else "Application Default Credentials"

        try:
            token = self._id_token_fetcher(audience, service_account_info)

        except ImportError as exc:
            err_msg_lines = [
                "GCP Cloud Functions invocation needs google-auth and its 'requests' transport to obtain an ID token.",
                "  Function: {!r}".format(function_name),
                "  Install the GCP SDK (google-cloud-functions brings google-auth and requests).",
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise ComputeError(err_msg, function_name=function_name, cause=exc,
                               platform_type=PlatformType.GCP)

        except Exception as exc:
            err_msg_lines = [
                "Failed to obtain a GCP ID token for the function invocation.",
                "  Function: {!r}".format(function_name),
                "  Audience: {}".format(audience),
                "  Token source: {}".format(source),
                "  Error: {}: {}".format(type(exc).__name__, str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise ComputeError(err_msg, function_name=function_name, cause=exc,
                               platform_type=PlatformType.GCP)

        if not isinstance(token, str) or len(token) == 0:
            err_msg_lines = [
                "No GCP ID token was obtained for the function invocation.",
                "  Function: {!r}".format(function_name),
                "  Audience: {}".format(audience),
                "  Token source: {}".format(source)
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise ComputeError(err_msg, function_name=function_name, platform_type=PlatformType.GCP)

        rtnval = token
        return rtnval

    def _invoke_with_token(self, function_name: str, trigger_url: str, payload: dict,
                           service_account_info: Optional[dict], timeout: Optional[float],
                           request_id: Optional[str], aspects: AspectsFunctionInvoke) -> InvocationResult:
        """
            Obtains the ID token and posts the invocation.

            :param function_name: The name of the function.
            :param trigger_url: The trigger URL.
            :param payload: The payload.
            :param service_account_info: Service-account key information or None (ADC).
            :param timeout: Optional timeout in seconds of an attempt.
            :param request_id: Optional request identifier.
            :param aspects: The aspects controlling timeouts and retries.

            :returns: An InvocationResult.
            :raises: ComputeError
        """
        audience = display_url(trigger_url)
        token = self._fetch_id_token(function_name, audience, service_account_info)

        rtnval = self._invoker.post(
            function_name,
            trigger_url,
            payload,
            {"Authorization": "Bearer {}".format(token)},
            timeout=timeout,
            request_id=request_id,
            aspects=aspects
        )
        return rtnval

    def invoke(self, function_name: str, payload: dict,
               timeout: float = None, *,
               aspects: Optional[AspectsFunctionInvoke] = None) -> InvocationResult:
        """
            Invokes a GCP Cloud Function synchronously through its HTTPS trigger.

            :param function_name: Name of the Cloud Function to invoke.
            :param payload: Dictionary payload serialized as JSON.
            :param timeout: Optional timeout in seconds of an attempt; the aspects'
                connection_timeout when None.
            :param aspects: Optional AspectsFunctionInvoke; the service's aspects when None.

            :returns: An InvocationResult: "success" for a 2xx response; "error" for any other
                response, with the HTTP status code and a bounded, redacted body excerpt in
                error_message; "timeout" when the function did not answer in time.
            :raises: ComputeError when the request could not be sent or no response came back (or the ID token request failed).
            :raises: ConfigurationError when the trigger URL or the ID token credential is
                not configured correctly.
        """
        trigger_url = self._resolve_trigger_url(function_name)
        service_account_info = self._resolve_service_account_info()
        effective_aspects = aspects if aspects is not None else self._aspects

        rtnval = self._invoke_with_token(
            function_name, trigger_url, payload, service_account_info,
            timeout, None, effective_aspects
        )
        return rtnval

    def invoke_async(self, function_name: str, payload: dict, *,
                     aspects: Optional[AspectsFunctionInvoke] = None) -> str:
        """
            Invokes a GCP Cloud Function through its HTTPS trigger, on the caller's thread like
            invoke, keeps the outcome for get_invocation_status and returns its request
            identifier.  A non-2xx response or a timeout is reported through
            get_invocation_status ("error" / "timeout").

            :param function_name: Name of the function to invoke.
            :param payload: Dictionary payload serialized as JSON.
            :param aspects: Optional AspectsFunctionInvoke; the service's aspects when None.

            :returns: A request identifier string.
            :raises: ComputeError when the request could not be sent or no response came back.
            :raises: ConfigurationError when the invocation is not configured.
        """
        trigger_url = self._resolve_trigger_url(function_name)
        service_account_info = self._resolve_service_account_info()
        effective_aspects = aspects if aspects is not None else self._aspects

        result = self._invoke_with_token(
            function_name, trigger_url, payload, service_account_info,
            None, None, effective_aspects
        )
        self._invoker.record_result(result)

        rtnval = result.request_id
        return rtnval

    def get_invocation_status(self, request_id: str) -> InvocationResult:
        """
            Returns the InvocationResult of an invocation made by invoke_async.  A request
            identifier this service did not issue gives an InvocationResult with status
            "success" and no response, as before (the outcome is not tracked).

            :param request_id: The request identifier from invoke_async.

            :returns: An InvocationResult representing the current status.
        """
        rtnval = self._invoker.get_recorded_result(request_id)
        if rtnval is None:
            rtnval = InvocationResult(
                status="success",
                response=None,
                request_id=request_id
            )
        return rtnval

    def list_functions(self) -> list:
        """
            Returns a list of available GCP Cloud Function names.

            :returns: List of function name strings.
            :raises: ComputeError
        """
        try:
            client = self._get_client()
            response = client.list_functions(
                parent="projects/{}/locations/{}".format(
                    self._project_id, self._region
                )
            )
            functions = getattr(response, "functions", response) if response is not None else []
            rtnval = [getattr(f, "name", str(f)) for f in functions]

        except ComputeError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to list GCP Cloud Functions.",
                "  Region: {!r}".format(self._region),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise ComputeError(
                err_msg,
                function_name="list_functions",
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return rtnval

    def is_available(self) -> bool:
        """
            Checks whether the GCP Cloud Functions service is available.

            :returns: True if available, False otherwise.
        """
        try:
            self.list_functions()
            rtnval = True
        except Exception:
            rtnval = False

        return rtnval

    def health_check(self) -> bool:
        """
            Health check for GCP Cloud Functions service.

            :returns: True if the service is healthy.
        """
        rtnval = self.is_available()
        return rtnval


# ---------------------------------------------------------------------------
# GcpStorageService
# ---------------------------------------------------------------------------

class GcpStorageService(StorageService):
    """
        Storage service implementation that wraps GCP Cloud Storage
        operations via the GCP SDK. Supports credential resolution from
        PlatformConfiguration and service endpoint overrides.

        :param platform_type: The PlatformType (expected to be GCP).
        :param configuration: An optional PlatformConfiguration.
        :param region: The GCP region string.
        :param storage_client: An optional pre-configured GCP Storage client.
    """

    def __init__(self, platform_type: PlatformType,
                 configuration: PlatformConfiguration = None,
                 region: str = None,
                 storage_client=None) -> None:
        super().__init__(
            service_name="gcp-cloud-storage",
            platform_type=platform_type,
            configuration=configuration
        )
        self._region = region
        self._storage_client = storage_client
        return

    def _get_client(self):
        """
            Returns the GCP Cloud Storage client, creating one if not
            already provided.

            :returns: A GCP Storage client.
            :raises: StorageError
        """
        if self._storage_client is not None:
            rtnval = self._storage_client
            return rtnval

        try:
            from google.cloud import storage

            client_kwargs = {}

            if self._configuration is not None:
                resolved = self._configuration.resolved_credentials
                if len(resolved) > 0:
                    first_cred = list(resolved.values())[0]
                    client_kwargs["credentials"] = first_cred

                overrides = self._configuration.service_endpoint_overrides
                if "storage" in overrides:
                    client_kwargs["client_options"] = {
                        "api_endpoint": overrides["storage"]
                    }

            self._storage_client = storage.Client(**client_kwargs)
            rtnval = self._storage_client

        except Exception as exc:
            err_msg_lines = [
                "Failed to create GCP Cloud Storage client.",
                "  Region: {!r}".format(self._region),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="client_init",
                container_name="",
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return rtnval

    def put_object(self, container_name: str, object_key: str,
                   content: bytes, content_type: str = None,
                   metadata: dict = None) -> None:
        """
            Stores an object in a GCP Cloud Storage bucket.

            :param container_name: Name of the GCS bucket.
            :param object_key: Key identifying the object.
            :param content: Object content as bytes.
            :param content_type: Optional MIME content type string.
            :param metadata: Optional metadata dictionary.

            :raises: StorageError
        """
        try:
            client = self._get_client()
            bucket = client.bucket(container_name)
            blob = bucket.blob(object_key)

            if content_type is not None:
                blob.content_type = content_type

            if metadata is not None:
                blob.metadata = metadata

            blob.upload_from_string(content)

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to put object in GCP Cloud Storage.",
                "  Bucket: {!r}".format(container_name),
                "  Key: {!r}".format(object_key),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="put_object",
                container_name=container_name,
                object_key=object_key,
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return

    def get_object(self, container_name: str, object_key: str) -> StorageObject:
        """
            Retrieves an object from a GCP Cloud Storage bucket.

            :param container_name: Name of the GCS bucket.
            :param object_key: Key identifying the object.

            :returns: A StorageObject instance.
            :raises: StorageError
        """
        try:
            client = self._get_client()
            bucket = client.bucket(container_name)
            blob = bucket.blob(object_key)

            content = blob.download_as_bytes()
            blob.reload()

            content_type = blob.content_type if blob.content_type is not None else "application/octet-stream"
            metadata = blob.metadata if blob.metadata is not None else {}
            size = blob.size if blob.size is not None else len(content)
            last_modified = blob.updated

            rtnval = StorageObject(
                key=object_key,
                content=content,
                content_type=content_type,
                metadata=metadata,
                size=size,
                last_modified=last_modified
            )

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to get object from GCP Cloud Storage.",
                "  Bucket: {!r}".format(container_name),
                "  Key: {!r}".format(object_key),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="get_object",
                container_name=container_name,
                object_key=object_key,
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return rtnval

    def delete_object(self, container_name: str, object_key: str) -> None:
        """
            Removes an object from a GCP Cloud Storage bucket.

            :param container_name: Name of the GCS bucket.
            :param object_key: Key identifying the object.

            :raises: StorageError
        """
        try:
            client = self._get_client()
            bucket = client.bucket(container_name)
            blob = bucket.blob(object_key)
            blob.delete()

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to delete object from GCP Cloud Storage.",
                "  Bucket: {!r}".format(container_name),
                "  Key: {!r}".format(object_key),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="delete_object",
                container_name=container_name,
                object_key=object_key,
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return

    def list_objects(self, container_name: str, prefix: str = None) -> list:
        """
            Returns a list of object key strings in a GCS bucket.

            :param container_name: Name of the GCS bucket.
            :param prefix: Optional prefix filter string.

            :returns: List of object key strings.
            :raises: StorageError
        """
        try:
            client = self._get_client()
            bucket = client.bucket(container_name)

            list_kwargs = {}
            if prefix is not None:
                list_kwargs["prefix"] = prefix

            blobs = bucket.list_blobs(**list_kwargs)
            rtnval = [blob.name for blob in blobs]

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to list objects in GCP Cloud Storage.",
                "  Bucket: {!r}".format(container_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="list_objects",
                container_name=container_name,
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return rtnval

    def object_exists(self, container_name: str, object_key: str) -> bool:
        """
            Checks whether an object exists in a GCS bucket.

            :param container_name: Name of the GCS bucket.
            :param object_key: Key identifying the object.

            :returns: True if the object exists, False otherwise.
            :raises: StorageError
        """
        try:
            client = self._get_client()
            bucket = client.bucket(container_name)
            blob = bucket.blob(object_key)
            rtnval = blob.exists()

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to check object existence in GCP Cloud Storage.",
                "  Bucket: {!r}".format(container_name),
                "  Key: {!r}".format(object_key),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="object_exists",
                container_name=container_name,
                object_key=object_key,
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return rtnval

    def create_container(self, container_name: str) -> None:
        """
            Creates a GCP Cloud Storage bucket.

            :param container_name: Name of the bucket to create.

            :raises: StorageError
        """
        try:
            client = self._get_client()
            client.create_bucket(container_name, location=self._region)

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to create bucket in GCP Cloud Storage.",
                "  Bucket: {!r}".format(container_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="create_container",
                container_name=container_name,
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return

    def delete_container(self, container_name: str) -> None:
        """
            Removes a GCP Cloud Storage bucket.

            :param container_name: Name of the bucket to remove.

            :raises: StorageError
        """
        try:
            client = self._get_client()
            bucket = client.bucket(container_name)
            bucket.delete()

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to delete bucket from GCP Cloud Storage.",
                "  Bucket: {!r}".format(container_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="delete_container",
                container_name=container_name,
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return

    def list_containers(self) -> list:
        """
            Returns a list of GCP Cloud Storage bucket names.

            :returns: List of bucket name strings.
            :raises: StorageError
        """
        try:
            client = self._get_client()
            buckets = client.list_buckets()
            rtnval = [b.name for b in buckets]

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to list buckets in GCP Cloud Storage.",
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="list_containers",
                container_name="",
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return rtnval

    def is_available(self) -> bool:
        """
            Checks whether the GCP Cloud Storage service is available.

            :returns: True if available, False otherwise.
        """
        try:
            self.list_containers()
            rtnval = True
        except Exception:
            rtnval = False

        return rtnval

    def health_check(self) -> bool:
        """
            Health check for GCP Cloud Storage service.

            :returns: True if the service is healthy.
        """
        rtnval = self.is_available()
        return rtnval


# ---------------------------------------------------------------------------
# GcpMessagingService
# ---------------------------------------------------------------------------

class GcpMessagingService(MessagingService):
    """
        Messaging service implementation that wraps GCP Pub/Sub operations
        via the GCP SDK. Supports credential resolution from
        PlatformConfiguration and service endpoint overrides.

        :param platform_type: The PlatformType (expected to be GCP).
        :param configuration: An optional PlatformConfiguration.
        :param region: The GCP region string.
        :param publisher_client: An optional pre-configured GCP Pub/Sub publisher client.
        :param subscriber_client: An optional pre-configured GCP Pub/Sub subscriber client.
    """

    def __init__(self, platform_type: PlatformType,
                 configuration: PlatformConfiguration = None,
                 region: str = None,
                 publisher_client=None,
                 subscriber_client=None) -> None:
        super().__init__(
            service_name="gcp-pubsub",
            platform_type=platform_type,
            configuration=configuration
        )
        self._region = region
        self._publisher_client = publisher_client
        self._subscriber_client = subscriber_client
        self._project_id = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
        return

    def _get_publisher(self):
        """
            Returns the GCP Pub/Sub publisher client, creating one if not
            already provided.

            :returns: A GCP PublisherClient.
            :raises: MessagingError
        """
        if self._publisher_client is not None:
            rtnval = self._publisher_client
            return rtnval

        try:
            from google.cloud import pubsub_v1

            client_kwargs = {}

            if self._configuration is not None:
                resolved = self._configuration.resolved_credentials
                if len(resolved) > 0:
                    first_cred = list(resolved.values())[0]
                    client_kwargs["credentials"] = first_cred

                overrides = self._configuration.service_endpoint_overrides
                if "pubsub" in overrides:
                    client_kwargs["client_options"] = {
                        "api_endpoint": overrides["pubsub"]
                    }

            self._publisher_client = pubsub_v1.PublisherClient(**client_kwargs)
            rtnval = self._publisher_client

        except Exception as exc:
            err_msg_lines = [
                "Failed to create GCP Pub/Sub publisher client.",
                "  Region: {!r}".format(self._region),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name="",
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return rtnval

    def _get_subscriber(self):
        """
            Returns the GCP Pub/Sub subscriber client, creating one if not
            already provided.

            :returns: A GCP SubscriberClient.
            :raises: MessagingError
        """
        if self._subscriber_client is not None:
            rtnval = self._subscriber_client
            return rtnval

        try:
            from google.cloud import pubsub_v1

            client_kwargs = {}

            if self._configuration is not None:
                resolved = self._configuration.resolved_credentials
                if len(resolved) > 0:
                    first_cred = list(resolved.values())[0]
                    client_kwargs["credentials"] = first_cred

                overrides = self._configuration.service_endpoint_overrides
                if "pubsub" in overrides:
                    client_kwargs["client_options"] = {
                        "api_endpoint": overrides["pubsub"]
                    }

            self._subscriber_client = pubsub_v1.SubscriberClient(**client_kwargs)
            rtnval = self._subscriber_client

        except Exception as exc:
            err_msg_lines = [
                "Failed to create GCP Pub/Sub subscriber client.",
                "  Region: {!r}".format(self._region),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name="",
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return rtnval

    def send_message(self, queue_name: str, body: object,
                     attributes: dict = None) -> str:
        """
            Publishes a message to a GCP Pub/Sub topic.

            :param queue_name: Name of the Pub/Sub topic.
            :param body: Message body as a Python object (serialized to JSON).
            :param attributes: Optional message attributes dictionary.

            :returns: A message identifier string.
            :raises: MessagingError
        """
        try:
            publisher = self._get_publisher()
            topic_path = "projects/{}/topics/{}".format(
                self._project_id, queue_name
            )

            message_data = json.dumps(body).encode("utf-8")

            publish_kwargs = {
                "topic": topic_path,
                "data": message_data
            }

            if attributes is not None:
                str_attrs = {}
                for attr_key, attr_val in attributes.items():
                    str_attrs[str(attr_key)] = str(attr_val)
                publish_kwargs["attributes"] = str_attrs

            future = publisher.publish(**publish_kwargs)
            message_id = future.result()
            rtnval = str(message_id)

        except MessagingError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to send message to GCP Pub/Sub.",
                "  Topic: {!r}".format(queue_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name=queue_name,
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return rtnval

    def receive_messages(self, queue_name: str, max_count: int = 1,
                         wait_time: float = None) -> list:
        """
            Pulls messages from a GCP Pub/Sub subscription.

            :param queue_name: Name of the Pub/Sub subscription.
            :param max_count: Maximum number of messages to receive.
            :param wait_time: Optional wait time in seconds, passed to pull as
                the request timeout (how long the pull waits for messages).

            :returns: A list of QueueMessage objects.
            :raises: MessagingError
        """
        try:
            subscriber = self._get_subscriber()
            subscription_path = "projects/{}/subscriptions/{}".format(
                self._project_id, queue_name
            )

            pull_kwargs = {
                "subscription": subscription_path,
                "max_messages": max_count
            }
            if wait_time is not None:
                pull_kwargs["timeout"] = wait_time

            response = subscriber.pull(**pull_kwargs)

            received_messages = getattr(response, "received_messages", [])
            messages = []

            for received in received_messages:
                pubsub_msg = received.message
                msg_data = pubsub_msg.data.decode("utf-8") if pubsub_msg.data is not None else ""

                try:
                    msg_body = json.loads(msg_data)
                except (json.JSONDecodeError, TypeError):
                    msg_body = msg_data

                msg_attrs = dict(pubsub_msg.attributes) if pubsub_msg.attributes is not None else {}
                msg_id = str(pubsub_msg.message_id) if hasattr(pubsub_msg, "message_id") else str(uuid.uuid4())
                ack_id = received.ack_id if hasattr(received, "ack_id") else ""

                message = QueueMessage(
                    identifier=msg_id,
                    queue_name=queue_name,
                    body=msg_body,
                    attributes=msg_attrs,
                    receipt_handle=ack_id,
                    timestamp=datetime.utcnow()
                )
                messages.append(message)

            rtnval = messages

        except MessagingError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to receive messages from GCP Pub/Sub.",
                "  Subscription: {!r}".format(queue_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name=queue_name,
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return rtnval

    def acknowledge_message(self, queue_name: str, receipt_handle: str) -> None:
        """
            Acknowledges a message in a GCP Pub/Sub subscription.

            :param queue_name: Name of the subscription.
            :param receipt_handle: Ack ID string for the message.

            :raises: MessagingError
        """
        try:
            subscriber = self._get_subscriber()
            subscription_path = "projects/{}/subscriptions/{}".format(
                self._project_id, queue_name
            )

            subscriber.acknowledge(
                subscription=subscription_path,
                ack_ids=[receipt_handle]
            )

        except MessagingError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to acknowledge message in GCP Pub/Sub.",
                "  Subscription: {!r}".format(queue_name),
                "  Ack ID: {!r}".format(receipt_handle),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name=queue_name,
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return

    def create_queue(self, queue_name: str) -> None:
        """
            Creates a GCP Pub/Sub topic and a subscription of the same name
            attached to it, from which receive_messages pulls. Pub/Sub only
            delivers messages to subscriptions that exist when a message is
            published, so the queue is not usable without one (MYT-029).

            :param queue_name: Name of the topic and subscription to create.

            :raises: MessagingError
        """
        try:
            publisher = self._get_publisher()
            topic_path = "projects/{}/topics/{}".format(
                self._project_id, queue_name
            )
            publisher.create_topic(name=topic_path)

            subscriber = self._get_subscriber()
            subscription_path = "projects/{}/subscriptions/{}".format(
                self._project_id, queue_name
            )
            subscriber.create_subscription(name=subscription_path, topic=topic_path)

        except MessagingError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to create topic in GCP Pub/Sub.",
                "  Topic: {!r}".format(queue_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name=queue_name,
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return

    def delete_queue(self, queue_name: str) -> None:
        """
            Removes the GCP Pub/Sub subscription and topic that create_queue
            created.

            :param queue_name: Name of the topic and subscription to remove.

            :raises: MessagingError
        """
        try:
            subscriber = self._get_subscriber()
            subscription_path = "projects/{}/subscriptions/{}".format(
                self._project_id, queue_name
            )
            subscriber.delete_subscription(subscription=subscription_path)

            publisher = self._get_publisher()
            topic_path = "projects/{}/topics/{}".format(
                self._project_id, queue_name
            )
            publisher.delete_topic(topic=topic_path)

        except MessagingError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to delete topic from GCP Pub/Sub.",
                "  Topic: {!r}".format(queue_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name=queue_name,
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return

    def list_queues(self) -> list:
        """
            Returns a list of GCP Pub/Sub topic names.

            :returns: List of topic name strings.
            :raises: MessagingError
        """
        try:
            publisher = self._get_publisher()
            project_path = "projects/{}".format(self._project_id)
            topics = publisher.list_topics(project=project_path)
            rtnval = [t.name.split("/")[-1] for t in topics]

        except MessagingError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to list topics in GCP Pub/Sub.",
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name="",
                cause=exc,
                platform_type=PlatformType.GCP
            )

        return rtnval

    def is_available(self) -> bool:
        """
            Checks whether the GCP Pub/Sub service is available.

            :returns: True if available, False otherwise.
        """
        try:
            self.list_queues()
            rtnval = True
        except Exception:
            rtnval = False

        return rtnval

    def health_check(self) -> bool:
        """
            Health check for GCP Pub/Sub service.

            :returns: True if the service is healthy.
        """
        rtnval = self.is_available()
        return rtnval


# ---------------------------------------------------------------------------
# GcpPlatformAdapter
# ---------------------------------------------------------------------------

class GcpPlatformAdapter(PlatformAdapter):
    """
        PlatformAdapter implementation providing GCP-specific service
        implementations using GCP SDK clients for Cloud Functions, Cloud
        Storage, and Pub/Sub.

        Resolves GCP credentials through CredentialReference entries in the
        PlatformConfiguration, falling back to GCP application default
        credentials when no explicit credentials are configured.

        Functions are invoked through their HTTPS triggers with an ID token; see
        GcpComputeService for the configuration it reads (function_trigger_urls /
        function_trigger_url_template and the option gcp_id_token_credential).

        :param configuration: The PlatformConfiguration for the GCP platform.
        :param functions_client: An optional pre-configured GCP Cloud Functions client.
        :param storage_client: An optional pre-configured GCP Storage client.
        :param publisher_client: An optional pre-configured GCP Pub/Sub publisher client.
        :param subscriber_client: An optional pre-configured GCP Pub/Sub subscriber client.
        :param function_invoke_aspects: Optional AspectsFunctionInvoke used by the
            compute service when a call passes none.
        :param http_opener: An optional object with an ``open(request, timeout=...)``
            method used by the compute service to send trigger requests.
        :param id_token_fetcher: An optional callable ``(audience, service_account_info)``
            returning an ID token, used by the compute service.
    """

    def __init__(self, configuration: PlatformConfiguration,
                 functions_client=None, storage_client=None,
                 publisher_client=None, subscriber_client=None,
                 function_invoke_aspects: Optional[AspectsFunctionInvoke] = None,
                 http_opener=None,
                 id_token_fetcher: Optional[Callable[[str, Optional[dict]], str]] = None) -> None:
        super().__init__(configuration=configuration)
        self._region = self._resolve_region()
        self._compute_service = GcpComputeService(
            platform_type=PlatformType.GCP,
            configuration=configuration,
            region=self._region,
            functions_client=functions_client,
            aspects=function_invoke_aspects,
            http_opener=http_opener,
            id_token_fetcher=id_token_fetcher
        )
        self._storage_service = GcpStorageService(
            platform_type=PlatformType.GCP,
            configuration=configuration,
            region=self._region,
            storage_client=storage_client
        )
        self._messaging_service = GcpMessagingService(
            platform_type=PlatformType.GCP,
            configuration=configuration,
            region=self._region,
            publisher_client=publisher_client,
            subscriber_client=subscriber_client
        )
        return

    @property
    def platform_type(self) -> PlatformType:
        """
            Returns PlatformType.GCP.

            :returns: PlatformType.GCP.
        """
        rtnval = PlatformType.GCP
        return rtnval

    def get_compute_service(self) -> ComputeService:
        """
            Returns the GcpComputeService instance.

            :returns: The GcpComputeService.
        """
        rtnval = self._compute_service
        return rtnval

    def get_storage_service(self) -> StorageService:
        """
            Returns the GcpStorageService instance.

            :returns: The GcpStorageService.
        """
        rtnval = self._storage_service
        return rtnval

    def get_messaging_service(self) -> MessagingService:
        """
            Returns the GcpMessagingService instance.

            :returns: The GcpMessagingService.
        """
        rtnval = self._messaging_service
        return rtnval

    def _resolve_region(self) -> str:
        """
            Resolves the GCP region from configuration, falling back to
            the GCP_REGION environment variable, defaulting to us-central1.

            :returns: The resolved region string.
        """
        if self._configuration is not None and self._configuration.region is not None:
            rtnval = self._configuration.region
            return rtnval

        rtnval = os.environ.get("GCP_REGION", "us-central1")
        return rtnval
