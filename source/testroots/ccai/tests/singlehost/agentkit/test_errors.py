"""
    Unit tests for the ccai.agentkit.errors module.

    Tests the exception hierarchy: AgentKitError, ConfigurationError,
    SemanticError, and LifecycleError.
"""

import ccai.errors.exceptions

from ccai.agentkit.errors import AgentKitError
from ccai.agentkit.errors import ConfigurationError
from ccai.agentkit.errors import LifecycleError
from ccai.agentkit.errors import SemanticError


def test_agentkit_error_inherits_from_exception():
    """
        Verify that AgentKitError inherits from Exception.
    """
    err = AgentKitError("test error")
    is_exception = isinstance(err, Exception)
    assert is_exception is True, "AgentKitError should inherit from Exception"
    return


def test_configuration_error_derives_from_ccai_configuration_error():
    """
        Verify that ConfigurationError derives from the suite's ccai.errors ConfigurationError
        (a BaseException) and is not an Exception, so 'except Exception' cannot swallow it.
    """
    err = ConfigurationError("config error")
    is_ccai_error = isinstance(err, ccai.errors.exceptions.ConfigurationError)
    is_exception = isinstance(err, Exception)
    assert is_ccai_error is True, "ConfigurationError should derive from ccai.errors ConfigurationError"
    assert is_exception is False, "ConfigurationError must not derive from Exception"
    return


def test_semantic_error_derives_from_ccai_semantic_error():
    """
        Verify that SemanticError derives from the suite's ccai.errors SemanticError
        (a BaseException) and is not an Exception, so 'except Exception' cannot swallow it.
    """
    err = SemanticError("semantic error")
    is_ccai_error = isinstance(err, ccai.errors.exceptions.SemanticError)
    is_exception = isinstance(err, Exception)
    assert is_ccai_error is True, "SemanticError should derive from ccai.errors SemanticError"
    assert is_exception is False, "SemanticError must not derive from Exception"
    return


def test_lifecycle_error_inherits_from_agentkit_error():
    """
        Verify that LifecycleError inherits from AgentKitError.
    """
    err = LifecycleError("lifecycle error")
    is_agentkit_error = isinstance(err, AgentKitError)
    assert is_agentkit_error is True, "LifecycleError should inherit from AgentKitError"
    return


def test_agentkit_error_message_property():
    """
        Verify that AgentKitError stores and exposes the message.
    """
    err = AgentKitError("something went wrong")
    message = err.message
    assert message == "something went wrong", "Message property should return the provided message"
    return


def test_agentkit_error_cause_is_none_by_default():
    """
        Verify that cause is None when not provided.
    """
    err = AgentKitError("no cause")
    cause = err.cause
    assert cause is None, "Cause should be None when not provided"
    return


def test_agentkit_error_cause_chaining():
    """
        Verify that cause exception is stored and accessible.
    """
    original = ValueError("original error")
    err = AgentKitError("wrapped error", cause=original)
    cause = err.cause
    assert cause is original, "Cause should be the original exception"

    dunder_cause = err.__cause__
    assert dunder_cause is original, "__cause__ should be set for exception chaining"
    return


def test_configuration_error_cause_chaining():
    """
        Verify that ConfigurationError supports cause chaining.
    """
    original = IOError("file not found")
    err = ConfigurationError("config load failed", cause=original)
    cause = err.cause
    assert cause is original, "ConfigurationError cause should be the original exception"
    return


def test_semantic_error_cause_chaining():
    """
        Verify that SemanticError supports cause chaining.
    """
    original = RuntimeError("bad state")
    err = SemanticError("invalid usage", cause=original)
    cause = err.cause
    assert cause is original, "SemanticError cause should be the original exception"
    return


def test_lifecycle_error_cause_chaining():
    """
        Verify that LifecycleError supports cause chaining.
    """
    original = TimeoutError("timed out")
    err = LifecycleError("transition failed", cause=original)
    cause = err.cause
    assert cause is original, "LifecycleError cause should be the original exception"
    return


def test_agentkit_error_repr():
    """
        Verify that __repr__ includes class name and message.
    """
    err = AgentKitError("test repr message")
    repr_str = repr(err)
    has_class_name = "AgentKitError" in repr_str
    has_message = "test repr message" in repr_str
    assert has_class_name is True, "repr should contain the class name"
    assert has_message is True, "repr should contain the message"
    return


def test_configuration_error_repr():
    """
        Verify that ConfigurationError __repr__ includes its own class name.
    """
    err = ConfigurationError("config repr message")
    repr_str = repr(err)
    has_class_name = "ConfigurationError" in repr_str
    has_message = "config repr message" in repr_str
    assert has_class_name is True, "repr should contain ConfigurationError class name"
    assert has_message is True, "repr should contain the message"
    return


def test_semantic_error_repr():
    """
        Verify that SemanticError __repr__ includes its own class name.
    """
    err = SemanticError("semantic repr message")
    repr_str = repr(err)
    has_class_name = "SemanticError" in repr_str
    has_message = "semantic repr message" in repr_str
    assert has_class_name is True, "repr should contain SemanticError class name"
    assert has_message is True, "repr should contain the message"
    return


def test_lifecycle_error_repr():
    """
        Verify that LifecycleError __repr__ includes its own class name.
    """
    err = LifecycleError("lifecycle repr message")
    repr_str = repr(err)
    has_class_name = "LifecycleError" in repr_str
    has_message = "lifecycle repr message" in repr_str
    assert has_class_name is True, "repr should contain LifecycleError class name"
    assert has_message is True, "repr should contain the message"
    return


def test_lifecycle_error_catchable_as_agentkit_error():
    """
        Verify that LifecycleError can be caught as AgentKitError.
    """
    caught = False
    try:
        raise LifecycleError("lifecycle")
    except AgentKitError:
        caught = True

    assert caught is True, "LifecycleError should be catchable as AgentKitError"

    return


def test_configuration_and_semantic_errors_pass_through_except_exception():
    """
        Verify that ConfigurationError and SemanticError pass through an 'except Exception'
        handler (coding standard rule 7).
    """
    for exc in (ConfigurationError("config"), SemanticError("semantic")):
        passed_through = False
        try:
            try:
                raise exc
            except Exception:
                pass
        except BaseException as outer:
            passed_through = outer is exc

        assert passed_through is True, "{} was swallowed by 'except Exception'".format(type(exc).__name__)

    return
