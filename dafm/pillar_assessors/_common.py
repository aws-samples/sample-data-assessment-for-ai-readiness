"""
DAFM — Pillar Assessors Common Utilities

Shared helper functions used across all pillar assessor modules.
"""
import boto3
import botocore
from datetime import datetime, timezone
from botocore.exceptions import ClientError, NoCredentialsError

# Error codes that mean the caller is not allowed to make the call.
ACCESS_DENIED_CODES = frozenset({
    "AccessDenied", "AccessDeniedException", "UnauthorizedOperation",
    "AuthFailure", "UnauthorizedAccess",
})
# Error codes that mean the queried feature is simply not configured.
NOT_CONFIGURED_CODES = frozenset({
    "EntityNotFoundException", "ResourceNotFoundException", "NotFoundException",
})


def get_client(service, region):
    """Create boto3 client for a service. Returns None if service unavailable."""
    try:
        return boto3.client(service, region_name=region)
    except Exception:
        return None


class NullClient:
    """Dummy client that returns error on any method call."""
    def __getattr__(self, name):
        def method(*args, **kwargs):
            raise ClientError(
                {"Error": {"Code": "ServiceUnavailable", "Message": "Service not available"}},
                name)
        return method


def get_client_safe(service, region):
    """Create boto3 client, returns NullClient if creation fails."""
    try:
        return boto3.client(service, region_name=region)
    except Exception:
        return NullClient()


def safe_call(fn, default=None):
    """Safely call an AWS API and return result or default on error.
    Handles: AccessDenied, service not in region, endpoint not found,
    invalid credentials, throttling, and any other exception."""
    try:
        return fn()
    except ClientError as e:
        return {"_error": str(e), "_code": e.response["Error"]["Code"]}
    except NoCredentialsError:
        return {"_error": "No AWS credentials configured", "_code": "NoCredentials"}
    except Exception as e:
        # Catches: EndpointConnectionError, UnknownServiceError,
        # BotoCoreError, ConnectionError, etc.
        return {"_error": str(e), "_code": type(e).__name__}


# GetCatalogDiscovery is read by two criteria (P1.22 and P2.18); fetch it once per run.
_CATALOG_DISCOVERY_CACHE = {}


def get_catalog_discovery(region, glue):
    """Return the cached ``glue.get_catalog_discovery()`` result for ``region``.

    The first caller makes the call (through ``safe_call``, so failures come
    back as an error dict); later callers reuse the result.
    """
    if region not in _CATALOG_DISCOVERY_CACHE:
        _CATALOG_DISCOVERY_CACHE[region] = safe_call(lambda: glue.get_catalog_discovery())
    return _CATALOG_DISCOVERY_CACHE[region]


# Results of the list calls in launch_signals, keyed (service, operation, region, limit).
RUN_CACHE = {}


def reset_run_cache():
    """Forget per-run results. Called at the start of every assessment run."""
    _CATALOG_DISCOVERY_CACHE.clear()
    RUN_CACHE.clear()


def call_failed(result):
    """True if a safe_call result is an error dict."""
    return isinstance(result, dict) and "_error" in result


def call_denied(result):
    """True if a safe_call result is an access-denied error."""
    return call_failed(result) and result.get("_code") in ACCESS_DENIED_CODES


def call_not_configured(result):
    """True if a safe_call result says the feature is not configured."""
    return call_failed(result) and result.get("_code") in NOT_CONFIGURED_CODES


def sdk_lacks(capability):
    """Evidence text for a capability the installed SDK cannot detect."""
    return (f"installed SDK lacks an API to detect {capability} "
            f"(botocore {botocore.__version__})")


def make_criterion(index, name, met, evidence, confidence=80, undetermined=False):
    """Build a criterion result dict.

    When ``undetermined`` is True the check could not reach a verdict (for
    example the installed SDK lacks the needed API, or the call was denied).
    The collector records such a criterion as UNDETERMINED instead of failed.
    """
    result = {
        "index": index,
        "name": name,
        "met": met,
        "evidence": {
            "description": evidence,
            "confidence_percent": confidence,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    }
    if undetermined:
        result["undetermined"] = True
    return result
