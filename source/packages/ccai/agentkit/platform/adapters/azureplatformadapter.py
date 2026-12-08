"""
    Defines the AzurePlatformAdapter and its Azure service implementations
    for running agents on Microsoft Azure. Provides AzureComputeService
    (Azure Functions, invoked through their HTTPS triggers), AzureStorageService
    (Azure Blob Storage), and AzureMessagingService (Azure Service Bus).

    .. module:: ccai.agentkit.platform.adapters.azureplatformadapter
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Azure platform adapter with Functions, Blob Storage, and Service Bus services.
"""

import json
import logging
import os
import threading
import uuid

from datetime import datetime
from typing import Optional

from ccai.agentkit.errors import ConfigurationError
from ccai.agentkit.platform.adapters.httptriggerinvoker import HttpTriggerInvoker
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


# ---------------------------------------------------------------------------
# AzureComputeService
# ---------------------------------------------------------------------------

class AzureComputeService(ComputeService):
    """
        Compute service implementation for Azure Functions.

        Functions are invoked through their HTTPS trigger (D78): the payload is
        posted as JSON to the trigger URL that PlatformConfiguration resolves for
        the function (``function_trigger_urls`` or ``function_trigger_url_template``),
        with the function key in the ``x-functions-key`` header.  The function key
        is the credential named by the option ``azure_function_key_credential``:
        an entry of ``credential_references`` that resolves to an object with a
        ``token`` attribute (SecretTokenCredential, ApiTokenCredential) or to a
        string.  The key is never logged, never put in a URL and is redacted from
        error messages.

        list_functions uses the WebSiteManagementClient
        (``web_apps.list_functions(resource_group_name, name)``) with the options
        ``azure_resource_group`` and ``azure_function_app_name``.

        Timeouts and retries come from an AspectsFunctionInvoke; the default never
        re-sends a request.

        :param platform_type: The PlatformType (expected to be AZURE).
        :param configuration: An optional PlatformConfiguration.
        :param region: The Azure region string.
        :param functions_client: An optional pre-configured WebSiteManagementClient
            (azure.mgmt.web), used by list_functions.
        :param aspects: Optional AspectsFunctionInvoke used when a call passes none.
        :param http_opener: An optional object with an ``open(request, timeout=...)``
            method used to send trigger requests (a urllib.request.OpenerDirector).
    """

    OPTION_RESOURCE_GROUP = "azure_resource_group"
    OPTION_FUNCTION_APP_NAME = "azure_function_app_name"
    OPTION_FUNCTION_KEY_CREDENTIAL = "azure_function_key_credential"

    FUNCTION_KEY_HEADER = "x-functions-key"

    def __init__(self, platform_type: PlatformType,
                 configuration: PlatformConfiguration = None,
                 region: str = None,
                 functions_client=None,
                 aspects: Optional[AspectsFunctionInvoke] = None,
                 http_opener=None) -> None:
        super().__init__(
            service_name="azure-functions",
            platform_type=platform_type,
            configuration=configuration
        )
        self._region = region
        self._functions_client = functions_client
        self._aspects = aspects if aspects is not None else DEFAULT_FUNCTION_INVOKE_ASPECTS
        self._invoker = HttpTriggerInvoker(
            platform_type=PlatformType.AZURE,
            service_label="Azure Functions",
            opener=http_opener
        )
        return

    def _get_client(self):
        """
            Returns the Azure WebSiteManagementClient, creating one if not already
            provided.

            :returns: An azure.mgmt.web WebSiteManagementClient.
            :raises: ComputeError
        """
        if self._functions_client is not None:
            rtnval = self._functions_client
            return rtnval

        try:
            from azure.identity import DefaultAzureCredential
            from azure.mgmt.web import WebSiteManagementClient

            credential = None
            if self._configuration is not None:
                resolved = self._configuration.resolved_credentials
                if len(resolved) > 0:
                    first_cred = list(resolved.values())[0]
                    credential = first_cred

            if credential is None:
                credential = DefaultAzureCredential()

            subscription_id = os.environ.get("AZURE_SUBSCRIPTION_ID", "")

            client_kwargs = {}
            if self._configuration is not None:
                overrides = self._configuration.service_endpoint_overrides
                if "functions" in overrides:
                    client_kwargs["base_url"] = overrides["functions"]

            self._functions_client = WebSiteManagementClient(
                credential=credential,
                subscription_id=subscription_id,
                **client_kwargs
            )
            rtnval = self._functions_client

        except Exception as exc:
            err_msg_lines = [
                "Failed to create Azure Functions client.",
                "  Region: {!r}".format(self._region),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise ComputeError(
                err_msg,
                function_name="client_init",
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return rtnval

    def _require_configuration(self, purpose: str, field_names: list) -> PlatformConfiguration:
        """
            Returns the PlatformConfiguration, raising a ConfigurationError naming the
            fields needed for ``purpose`` when there is none.

            :param purpose: What the configuration is needed for.
            :param field_names: The configuration fields needed.

            :returns: The PlatformConfiguration.
            :raises: ConfigurationError
        """
        if self._configuration is None:
            err_msg_lines = [
                "AzureComputeService has no PlatformConfiguration; {} needs one.".format(purpose),
                "  Required configuration: {}".format(", ".join(field_names))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg)

        rtnval = self._configuration
        return rtnval

    def _require_option(self, option_name: str, purpose: str) -> str:
        """
            Returns a non-empty string option from the PlatformConfiguration.

            :param option_name: The option name.
            :param purpose: What the option is needed for.

            :returns: The option value.
            :raises: ConfigurationError naming the option when it is missing or empty.
        """
        configuration = self._require_configuration(purpose, ["options[{!r}]".format(option_name)])
        value = configuration.options.get(option_name, None)

        if not isinstance(value, str) or len(value.strip()) == 0:
            err_msg_lines = [
                "Missing Azure platform configuration option for {}.".format(purpose),
                "  Required option: options[{!r}]".format(option_name),
                "  Platform type: {!r}".format(configuration.platform_type.to_string())
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg)

        rtnval = value.strip()
        return rtnval

    def _resolve_trigger_url(self, function_name: str) -> str:
        """
            Returns the HTTPS trigger URL configured for a function.

            :param function_name: The name of the function.

            :returns: The trigger URL.
            :raises: ConfigurationError
        """
        configuration = self._require_configuration(
            "function invocation", ["function_trigger_urls", "function_trigger_url_template"]
        )
        rtnval = configuration.resolve_function_trigger_url(function_name)
        return rtnval

    def _resolve_function_key(self) -> str:
        """
            Returns the function key from the credential named by the option
            ``azure_function_key_credential``.

            :returns: The function key.
            :raises: ConfigurationError when the option is missing, the credential is not
                resolved, or it carries no key.
        """
        credential_name = self._require_option(self.OPTION_FUNCTION_KEY_CREDENTIAL, "function invocation")
        resolved = self._configuration.resolved_credentials

        if credential_name not in resolved:
            err_msg_lines = [
                "The Azure function key credential is not resolved.",
                "  options[{!r}]: {!r}".format(self.OPTION_FUNCTION_KEY_CREDENTIAL, credential_name),
                "  List the credential in 'credential_references' and call resolve_credentials()."
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg)

        credential = resolved[credential_name]
        if isinstance(credential, str):
            function_key = credential
        else:
            function_key = getattr(credential, "token", None)

        if not isinstance(function_key, str) or len(function_key) == 0:
            err_msg_lines = [
                "The Azure function key credential carries no function key.",
                "  options[{!r}]: {!r}".format(self.OPTION_FUNCTION_KEY_CREDENTIAL, credential_name),
                "  Credential type: {}".format(type(credential).__name__),
                "  Expected a credential with a non-empty 'token' (secret-token or api-token category)."
            ]
            err_msg = os.linesep.join(err_msg_lines)
            raise ConfigurationError(err_msg)

        rtnval = function_key
        return rtnval

    def invoke(self, function_name: str, payload: dict,
               timeout: float = None, *,
               aspects: Optional[AspectsFunctionInvoke] = None) -> InvocationResult:
        """
            Invokes an Azure Function synchronously through its HTTPS trigger.

            :param function_name: Name of the Azure Function to invoke.
            :param payload: Dictionary payload serialized as JSON.
            :param timeout: Optional timeout in seconds of an attempt; the aspects'
                connection_timeout when None.
            :param aspects: Optional AspectsFunctionInvoke; the service's aspects when None.

            :returns: An InvocationResult: "success" for a 2xx response; "error" for any other
                response, with the HTTP status code and a bounded, redacted body excerpt in
                error_message; "timeout" when the function did not answer in time.
            :raises: ComputeError when the request could not be sent or no response came back.
            :raises: ConfigurationError when the trigger URL or function key is not configured.
        """
        trigger_url = self._resolve_trigger_url(function_name)
        function_key = self._resolve_function_key()
        effective_aspects = aspects if aspects is not None else self._aspects

        rtnval = self._invoker.post(
            function_name,
            trigger_url,
            payload,
            {self.FUNCTION_KEY_HEADER: function_key},
            timeout=timeout,
            aspects=effective_aspects
        )
        return rtnval

    def invoke_async(self, function_name: str, payload: dict, *,
                     aspects: Optional[AspectsFunctionInvoke] = None) -> str:
        """
            Invokes an Azure Function through its HTTPS trigger, on the caller's thread like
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
        function_key = self._resolve_function_key()
        effective_aspects = aspects if aspects is not None else self._aspects

        result = self._invoker.post(
            function_name,
            trigger_url,
            payload,
            {self.FUNCTION_KEY_HEADER: function_key},
            aspects=effective_aspects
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

    def _has_list_functions_configuration(self) -> bool:
        """
            Checks whether the resource group and function app name are configured.

            :returns: True when both options are set.
        """
        rtnval = False
        if self._configuration is not None:
            options = self._configuration.options
            resource_group = options.get(self.OPTION_RESOURCE_GROUP, None)
            app_name = options.get(self.OPTION_FUNCTION_APP_NAME, None)
            rtnval = isinstance(resource_group, str) and len(resource_group.strip()) > 0 \
                and isinstance(app_name, str) and len(app_name.strip()) > 0
        return rtnval

    def list_functions(self) -> list:
        """
            Returns the names of the functions of the configured function app, using
            ``web_apps.list_functions(resource_group_name, name)``.  Azure names a function
            "<app>/<function>"; the function part is returned.

            :returns: List of function name strings.
            :raises: ComputeError
            :raises: ConfigurationError when ``azure_resource_group`` or
                ``azure_function_app_name`` is not configured.
        """
        resource_group = self._require_option(self.OPTION_RESOURCE_GROUP, "list_functions")
        app_name = self._require_option(self.OPTION_FUNCTION_APP_NAME, "list_functions")

        try:
            client = self._get_client()
            envelopes = client.web_apps.list_functions(
                resource_group_name=resource_group,
                name=app_name
            )

            rtnval = []
            for envelope in envelopes:
                full_name = getattr(envelope, "name", None)
                if full_name is None:
                    full_name = str(envelope)
                function_name = full_name.rsplit("/", 1)[-1]
                rtnval.append(function_name)

        except ComputeError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to list Azure Functions.",
                "  Resource group: {!r}".format(resource_group),
                "  Function app: {!r}".format(app_name),
                "  Region: {!r}".format(self._region),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise ComputeError(
                err_msg,
                function_name="list_functions",
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return rtnval

    def is_available(self) -> bool:
        """
            Checks whether the Azure Functions service is available: the function app is
            configured (``azure_resource_group``, ``azure_function_app_name``) and its
            functions can be listed.

            :returns: True if available, False otherwise.
        """
        if not self._has_list_functions_configuration():
            logger.info(
                "Azure Functions availability not checked: options %r and %r are not configured.",
                self.OPTION_RESOURCE_GROUP, self.OPTION_FUNCTION_APP_NAME
            )
            rtnval = False
            return rtnval

        try:
            self.list_functions()
            rtnval = True
        except Exception:
            rtnval = False

        return rtnval

    def health_check(self) -> bool:
        """
            Health check for Azure Functions service.

            :returns: True if the service is healthy.
        """
        rtnval = self.is_available()
        return rtnval


# ---------------------------------------------------------------------------
# AzureStorageService
# ---------------------------------------------------------------------------

class AzureStorageService(StorageService):
    """
        Storage service implementation that wraps Azure Blob Storage
        operations via the Azure SDK. Supports credential resolution from
        PlatformConfiguration and service endpoint overrides.

        :param platform_type: The PlatformType (expected to be AZURE).
        :param configuration: An optional PlatformConfiguration.
        :param region: The Azure region string.
        :param blob_service_client: An optional pre-configured Azure Blob Service client.
    """

    def __init__(self, platform_type: PlatformType,
                 configuration: PlatformConfiguration = None,
                 region: str = None,
                 blob_service_client=None) -> None:
        super().__init__(
            service_name="azure-blob-storage",
            platform_type=platform_type,
            configuration=configuration
        )
        self._region = region
        self._blob_service_client = blob_service_client
        return

    def _get_client(self):
        """
            Returns the Azure Blob Service client, creating one if not
            already provided.

            :returns: An Azure BlobServiceClient.
            :raises: StorageError
        """
        if self._blob_service_client is not None:
            rtnval = self._blob_service_client
            return rtnval

        try:
            from azure.identity import DefaultAzureCredential
            from azure.storage.blob import BlobServiceClient

            credential = None
            if self._configuration is not None:
                resolved = self._configuration.resolved_credentials
                if len(resolved) > 0:
                    first_cred = list(resolved.values())[0]
                    credential = first_cred

            if credential is None:
                credential = DefaultAzureCredential()

            account_url = None
            if self._configuration is not None:
                overrides = self._configuration.service_endpoint_overrides
                if "blob_storage" in overrides:
                    account_url = overrides["blob_storage"]

            if account_url is None:
                account_name = os.environ.get("AZURE_STORAGE_ACCOUNT", "")
                account_url = "https://{}.blob.core.windows.net".format(account_name)

            self._blob_service_client = BlobServiceClient(
                account_url=account_url,
                credential=credential
            )
            rtnval = self._blob_service_client

        except Exception as exc:
            err_msg_lines = [
                "Failed to create Azure Blob Storage client.",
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
                platform_type=PlatformType.AZURE
            )

        return rtnval

    def put_object(self, container_name: str, object_key: str,
                   content: bytes, content_type: str = None,
                   metadata: dict = None) -> None:
        """
            Stores an object in an Azure Blob Storage container.

            :param container_name: Name of the blob container.
            :param object_key: Key identifying the blob.
            :param content: Object content as bytes.
            :param content_type: Optional MIME content type string.
            :param metadata: Optional metadata dictionary.

            :raises: StorageError
        """
        try:
            client = self._get_client()
            blob_client = client.get_blob_client(
                container=container_name,
                blob=object_key
            )

            upload_kwargs = {}
            if content_type is not None:
                from azure.storage.blob import ContentSettings
                upload_kwargs["content_settings"] = ContentSettings(
                    content_type=content_type
                )

            if metadata is not None:
                upload_kwargs["metadata"] = metadata

            blob_client.upload_blob(content, overwrite=True, **upload_kwargs)

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to put object in Azure Blob Storage.",
                "  Container: {!r}".format(container_name),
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
                platform_type=PlatformType.AZURE
            )

        return

    def get_object(self, container_name: str, object_key: str) -> StorageObject:
        """
            Retrieves an object from an Azure Blob Storage container.

            :param container_name: Name of the blob container.
            :param object_key: Key identifying the blob.

            :returns: A StorageObject instance.
            :raises: StorageError
        """
        try:
            client = self._get_client()
            blob_client = client.get_blob_client(
                container=container_name,
                blob=object_key
            )

            download = blob_client.download_blob()
            content = download.readall()

            properties = blob_client.get_blob_properties()
            content_type = getattr(
                getattr(properties, "content_settings", None),
                "content_type", "application/octet-stream"
            )
            metadata = getattr(properties, "metadata", {}) or {}
            size = getattr(properties, "size", len(content))
            last_modified = getattr(properties, "last_modified", None)

            rtnval = StorageObject(
                key=object_key,
                content=content,
                content_type=content_type if content_type is not None else "application/octet-stream",
                metadata=metadata,
                size=size,
                last_modified=last_modified
            )

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to get object from Azure Blob Storage.",
                "  Container: {!r}".format(container_name),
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
                platform_type=PlatformType.AZURE
            )

        return rtnval

    def delete_object(self, container_name: str, object_key: str) -> None:
        """
            Removes a blob from an Azure Blob Storage container.

            :param container_name: Name of the blob container.
            :param object_key: Key identifying the blob.

            :raises: StorageError
        """
        try:
            client = self._get_client()
            blob_client = client.get_blob_client(
                container=container_name,
                blob=object_key
            )
            blob_client.delete_blob()

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to delete object from Azure Blob Storage.",
                "  Container: {!r}".format(container_name),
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
                platform_type=PlatformType.AZURE
            )

        return

    def list_objects(self, container_name: str, prefix: str = None) -> list:
        """
            Returns a list of blob names in an Azure container.

            :param container_name: Name of the blob container.
            :param prefix: Optional prefix filter string.

            :returns: List of blob name strings.
            :raises: StorageError
        """
        try:
            client = self._get_client()
            container_client = client.get_container_client(container_name)

            list_kwargs = {}
            if prefix is not None:
                list_kwargs["name_starts_with"] = prefix

            blobs = container_client.list_blobs(**list_kwargs)
            rtnval = [blob.name for blob in blobs]

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to list objects in Azure Blob Storage.",
                "  Container: {!r}".format(container_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="list_objects",
                container_name=container_name,
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return rtnval

    def object_exists(self, container_name: str, object_key: str) -> bool:
        """
            Checks whether a blob exists in an Azure container.

            :param container_name: Name of the blob container.
            :param object_key: Key identifying the blob.

            :returns: True if the blob exists, False otherwise.
            :raises: StorageError
        """
        try:
            client = self._get_client()
            blob_client = client.get_blob_client(
                container=container_name,
                blob=object_key
            )
            blob_client.get_blob_properties()
            rtnval = True

        except StorageError:
            raise

        except Exception as exc:
            error_code = getattr(exc, "error_code", "")
            if error_code == "BlobNotFound" or "BlobNotFound" in str(exc):
                rtnval = False
            else:
                err_msg_lines = [
                    "Failed to check object existence in Azure Blob Storage.",
                    "  Container: {!r}".format(container_name),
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
                    platform_type=PlatformType.AZURE
                )

        return rtnval

    def create_container(self, container_name: str) -> None:
        """
            Creates an Azure Blob Storage container.

            :param container_name: Name of the container to create.

            :raises: StorageError
        """
        try:
            client = self._get_client()
            client.create_container(container_name)

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to create container in Azure Blob Storage.",
                "  Container: {!r}".format(container_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="create_container",
                container_name=container_name,
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return

    def delete_container(self, container_name: str) -> None:
        """
            Removes an Azure Blob Storage container.

            :param container_name: Name of the container to remove.

            :raises: StorageError
        """
        try:
            client = self._get_client()
            client.delete_container(container_name)

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to delete container from Azure Blob Storage.",
                "  Container: {!r}".format(container_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="delete_container",
                container_name=container_name,
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return

    def list_containers(self) -> list:
        """
            Returns a list of Azure Blob Storage container names.

            :returns: List of container name strings.
            :raises: StorageError
        """
        try:
            client = self._get_client()
            containers = client.list_containers()
            rtnval = [c.name for c in containers]

        except StorageError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to list containers in Azure Blob Storage.",
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise StorageError(
                err_msg,
                operation_name="list_containers",
                container_name="",
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return rtnval

    def is_available(self) -> bool:
        """
            Checks whether the Azure Blob Storage service is available.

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
            Health check for Azure Blob Storage service.

            :returns: True if the service is healthy.
        """
        rtnval = self.is_available()
        return rtnval


# ---------------------------------------------------------------------------
# AzureMessagingService
# ---------------------------------------------------------------------------

class AzureMessagingService(MessagingService):
    """
        Messaging service implementation that wraps Azure Service Bus
        operations via the Azure SDK. Supports credential resolution from
        PlatformConfiguration and service endpoint overrides.

        :param platform_type: The PlatformType (expected to be AZURE).
        :param configuration: An optional PlatformConfiguration.
        :param region: The Azure region string.
        :param servicebus_client: An optional pre-configured Azure Service Bus client.
        :param servicebus_admin_client: An optional pre-configured Azure Service Bus
            administration client (azure.servicebus.management.ServiceBusAdministrationClient),
            used to create, delete and list queues.

        Queue administration uses ServiceBusAdministrationClient, which the
        ServiceBusClient does not provide (MYT-028). A received message is
        completed with the ServiceBusReceivedMessage object and the receiver that
        received it, so acknowledge_message must be called on the service instance
        that returned the message from receive_messages.
    """

    def __init__(self, platform_type: PlatformType,
                 configuration: PlatformConfiguration = None,
                 region: str = None,
                 servicebus_client=None,
                 servicebus_admin_client=None) -> None:
        super().__init__(
            service_name="azure-service-bus",
            platform_type=platform_type,
            configuration=configuration
        )
        self._region = region
        self._servicebus_client = servicebus_client
        self._servicebus_admin_client = servicebus_admin_client
        self._received_messages = {}
        self._received_messages_lock = threading.Lock()
        return

    def _resolve_credential_and_namespace(self):
        """
            Resolves the credential and the fully qualified namespace for the
            Service Bus clients from the PlatformConfiguration and environment.

            :returns: A tuple of (credential, namespace).
        """
        from azure.identity import DefaultAzureCredential

        credential = None
        if self._configuration is not None:
            resolved = self._configuration.resolved_credentials
            if len(resolved) > 0:
                first_cred = list(resolved.values())[0]
                credential = first_cred

        if credential is None:
            credential = DefaultAzureCredential()

        namespace = None
        if self._configuration is not None:
            overrides = self._configuration.service_endpoint_overrides
            if "service_bus" in overrides:
                namespace = overrides["service_bus"]

        if namespace is None:
            namespace = os.environ.get(
                "AZURE_SERVICEBUS_NAMESPACE",
                ""
            )

        rtnval = (credential, namespace)
        return rtnval

    def _get_admin_client(self):
        """
            Returns the Azure Service Bus administration client, creating one if
            not already provided.

            :returns: A ServiceBusAdministrationClient.
            :raises: MessagingError
        """
        if self._servicebus_admin_client is not None:
            rtnval = self._servicebus_admin_client
            return rtnval

        try:
            from azure.servicebus.management import ServiceBusAdministrationClient

            credential, namespace = self._resolve_credential_and_namespace()

            self._servicebus_admin_client = ServiceBusAdministrationClient(
                fully_qualified_namespace=namespace,
                credential=credential
            )
            rtnval = self._servicebus_admin_client

        except Exception as exc:
            err_msg_lines = [
                "Failed to create Azure Service Bus administration client.",
                "  Region: {!r}".format(self._region),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name="",
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return rtnval

    def _get_client(self):
        """
            Returns the Azure Service Bus client, creating one if not
            already provided.

            :returns: An Azure ServiceBusClient.
            :raises: MessagingError
        """
        if self._servicebus_client is not None:
            rtnval = self._servicebus_client
            return rtnval

        try:
            from azure.servicebus import ServiceBusClient

            credential, namespace = self._resolve_credential_and_namespace()

            self._servicebus_client = ServiceBusClient(
                fully_qualified_namespace=namespace,
                credential=credential
            )
            rtnval = self._servicebus_client

        except Exception as exc:
            err_msg_lines = [
                "Failed to create Azure Service Bus client.",
                "  Region: {!r}".format(self._region),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name="",
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return rtnval

    def send_message(self, queue_name: str, body: object,
                     attributes: dict = None) -> str:
        """
            Sends a message to an Azure Service Bus queue.

            :param queue_name: Name of the target queue.
            :param body: Message body as a Python object (serialized to JSON).
            :param attributes: Optional message attributes dictionary.

            :returns: A message identifier string.
            :raises: MessagingError
        """
        try:
            client = self._get_client()
            from azure.servicebus import ServiceBusMessage

            message_body = json.dumps(body)
            message = ServiceBusMessage(message_body)

            if attributes is not None:
                message.application_properties = attributes

            sender = client.get_queue_sender(queue_name=queue_name)
            sender.send_messages(message)

            message_id = getattr(message, "message_id", str(uuid.uuid4()))
            rtnval = str(message_id)

        except MessagingError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to send message to Azure Service Bus.",
                "  Queue name: {!r}".format(queue_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name=queue_name,
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return rtnval

    def receive_messages(self, queue_name: str, max_count: int = 1,
                         wait_time: float = None) -> list:
        """
            Receives messages from an Azure Service Bus queue.

            :param queue_name: Name of the source queue.
            :param max_count: Maximum number of messages to receive.
            :param wait_time: Optional wait time in seconds.

            :returns: A list of QueueMessage objects.
            :raises: MessagingError
        """
        try:
            client = self._get_client()
            receiver = client.get_queue_receiver(queue_name=queue_name)

            receive_kwargs = {
                "max_message_count": max_count
            }
            if wait_time is not None:
                receive_kwargs["max_wait_time"] = wait_time

            sb_messages = receiver.receive_messages(**receive_kwargs)

            messages = []
            for sb_msg in sb_messages:
                msg_body_str = str(sb_msg)
                try:
                    msg_body = json.loads(msg_body_str)
                except (json.JSONDecodeError, TypeError):
                    msg_body = msg_body_str

                msg_attrs = getattr(sb_msg, "application_properties", {}) or {}
                msg_id = str(getattr(sb_msg, "message_id", uuid.uuid4()))
                lock_token = str(getattr(sb_msg, "lock_token", ""))

                message = QueueMessage(
                    identifier=msg_id,
                    queue_name=queue_name,
                    body=msg_body,
                    attributes=msg_attrs,
                    receipt_handle=lock_token,
                    timestamp=datetime.utcnow()
                )
                messages.append(message)

                # complete_message needs the received message object and its receiver.
                with self._received_messages_lock:
                    self._received_messages[(queue_name, lock_token)] = (receiver, sb_msg)

            rtnval = messages

        except MessagingError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to receive messages from Azure Service Bus.",
                "  Queue name: {!r}".format(queue_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name=queue_name,
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return rtnval

    def acknowledge_message(self, queue_name: str, receipt_handle: str) -> None:
        """
            Acknowledges a message by completing it in Azure Service Bus.

            :param queue_name: Name of the queue.
            :param receipt_handle: Lock token string for the message.

            :raises: MessagingError
        """
        try:
            with self._received_messages_lock:
                received_entry = self._received_messages.pop((queue_name, receipt_handle), None)

            if received_entry is None:
                errmsg = (
                    "No message with receipt handle {!r} was received from queue {!r} by this "
                    "service; acknowledge a message on the service that received it."
                ).format(receipt_handle, queue_name)
                raise LookupError(errmsg)

            receiver, received_message = received_entry
            receiver.complete_message(received_message)

        except MessagingError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to acknowledge message in Azure Service Bus.",
                "  Queue name: {!r}".format(queue_name),
                "  Receipt handle: {!r}".format(receipt_handle),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name=queue_name,
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return

    def create_queue(self, queue_name: str) -> None:
        """
            Creates an Azure Service Bus queue.

            :param queue_name: Name of the queue to create.

            :raises: MessagingError
        """
        try:
            admin = self._get_admin_client()
            admin.create_queue(queue_name)

        except MessagingError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to create queue in Azure Service Bus.",
                "  Queue name: {!r}".format(queue_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name=queue_name,
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return

    def delete_queue(self, queue_name: str) -> None:
        """
            Removes an Azure Service Bus queue.

            :param queue_name: Name of the queue to remove.

            :raises: MessagingError
        """
        try:
            admin = self._get_admin_client()
            admin.delete_queue(queue_name)

        except MessagingError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to delete queue from Azure Service Bus.",
                "  Queue name: {!r}".format(queue_name),
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name=queue_name,
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return

    def list_queues(self) -> list:
        """
            Returns a list of Azure Service Bus queue names.

            :returns: List of queue name strings.
            :raises: MessagingError
        """
        try:
            admin = self._get_admin_client()
            queues = admin.list_queues()
            rtnval = [getattr(q, "name", str(q)) for q in queues]

        except MessagingError:
            raise

        except Exception as exc:
            err_msg_lines = [
                "Failed to list queues in Azure Service Bus.",
                "  Error: {}".format(str(exc))
            ]
            err_msg = os.linesep.join(err_msg_lines)
            logger.warning("%s", err_msg)
            raise MessagingError(
                err_msg,
                queue_name="",
                cause=exc,
                platform_type=PlatformType.AZURE
            )

        return rtnval

    def is_available(self) -> bool:
        """
            Checks whether the Azure Service Bus service is available.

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
            Health check for Azure Service Bus service.

            :returns: True if the service is healthy.
        """
        rtnval = self.is_available()
        return rtnval


# ---------------------------------------------------------------------------
# AzurePlatformAdapter
# ---------------------------------------------------------------------------

class AzurePlatformAdapter(PlatformAdapter):
    """
        PlatformAdapter implementation providing Azure-specific service
        implementations using Azure SDK clients for Functions, Blob Storage,
        and Service Bus.

        Resolves Azure credentials through CredentialReference entries in the
        PlatformConfiguration, falling back to the default Azure credential
        chain when no explicit credentials are configured.

        Functions are invoked through their HTTPS triggers; see AzureComputeService
        for the configuration it reads (function_trigger_urls /
        function_trigger_url_template and the options azure_function_key_credential,
        azure_resource_group and azure_function_app_name).

        :param configuration: The PlatformConfiguration for the Azure platform.
        :param functions_client: An optional pre-configured WebSiteManagementClient
            (azure.mgmt.web), used to list functions.
        :param blob_service_client: An optional pre-configured Azure Blob Service client.
        :param servicebus_client: An optional pre-configured Azure Service Bus client.
        :param servicebus_admin_client: An optional pre-configured Azure Service Bus
            administration client.
        :param function_invoke_aspects: Optional AspectsFunctionInvoke used by the
            compute service when a call passes none.
        :param http_opener: An optional object with an ``open(request, timeout=...)``
            method used by the compute service to send trigger requests.
    """

    def __init__(self, configuration: PlatformConfiguration,
                 functions_client=None, blob_service_client=None,
                 servicebus_client=None,
                 servicebus_admin_client=None,
                 function_invoke_aspects: Optional[AspectsFunctionInvoke] = None,
                 http_opener=None) -> None:
        super().__init__(configuration=configuration)
        self._region = self._resolve_region()
        self._compute_service = AzureComputeService(
            platform_type=PlatformType.AZURE,
            configuration=configuration,
            region=self._region,
            functions_client=functions_client,
            aspects=function_invoke_aspects,
            http_opener=http_opener
        )
        self._storage_service = AzureStorageService(
            platform_type=PlatformType.AZURE,
            configuration=configuration,
            region=self._region,
            blob_service_client=blob_service_client
        )
        self._messaging_service = AzureMessagingService(
            platform_type=PlatformType.AZURE,
            configuration=configuration,
            region=self._region,
            servicebus_client=servicebus_client,
            servicebus_admin_client=servicebus_admin_client
        )
        return

    @property
    def platform_type(self) -> PlatformType:
        """
            Returns PlatformType.AZURE.

            :returns: PlatformType.AZURE.
        """
        rtnval = PlatformType.AZURE
        return rtnval

    def get_compute_service(self) -> ComputeService:
        """
            Returns the AzureComputeService instance.

            :returns: The AzureComputeService.
        """
        rtnval = self._compute_service
        return rtnval

    def get_storage_service(self) -> StorageService:
        """
            Returns the AzureStorageService instance.

            :returns: The AzureStorageService.
        """
        rtnval = self._storage_service
        return rtnval

    def get_messaging_service(self) -> MessagingService:
        """
            Returns the AzureMessagingService instance.

            :returns: The AzureMessagingService.
        """
        rtnval = self._messaging_service
        return rtnval

    def _resolve_region(self) -> str:
        """
            Resolves the Azure region from configuration, falling back to
            the AZURE_REGION environment variable, defaulting to eastus.

            :returns: The resolved region string.
        """
        if self._configuration is not None and self._configuration.region is not None:
            rtnval = self._configuration.region
            return rtnval

        rtnval = os.environ.get("AZURE_REGION", "eastus")
        return rtnval
