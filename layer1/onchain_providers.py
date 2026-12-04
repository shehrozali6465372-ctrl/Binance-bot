"""Read-only, bounded provider probes for the five Module 9 mainnets.

These adapters deliberately expose chain heads/health only. They do not submit
transactions, infer whale intent, or fabricate transaction-level observations.
"""
from __future__ import annotations

import contextvars
import functools
import http.client
import hashlib
import json
import math
import os
import re
import ssl
import time
from dataclasses import dataclass, replace
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener
from typing import Any, Callable, Optional


ALCHEMY_ENDPOINTS = {
    "bitcoin-mainnet": "https://bitcoin-mainnet.g.alchemy.com/v2/{api_key}",
    "ethereum-mainnet": "https://eth-mainnet.g.alchemy.com/v2/{api_key}",
    "solana-mainnet": "https://solana-mainnet.g.alchemy.com/v2/{api_key}",
    "bnb-smart-chain-mainnet": "https://bnb-mainnet.g.alchemy.com/v2/{api_key}",
}
SOLANA_MAINNET_GENESIS_HASH = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
# SQLite INTEGER and PostgreSQL BIGINT are signed 64-bit; do not accept
# protocol-u64 slots that cannot be represented by the durable journal schema.
SOLANA_MAX_PERSISTABLE_SLOT = 0x7FFFFFFFFFFFFFFF

_PROVIDER_READ_METHODS = {
    "alchemy": {
        "bitcoin-mainnet": frozenset({"getblockcount", "getblockhash", "getblockheader", "GET api/v2/address", "GET api/v2/tx"}),
        "ethereum-mainnet": frozenset({"eth_chainId", "eth_getBlockByNumber", "alchemy_getAssetTransfers", "eth_getLogs"}),
        "solana-mainnet": frozenset({"getGenesisHash", "getSlot", "getBlock", "getBlocks", "getTransactionsForAddress"}),
        "bnb-smart-chain-mainnet": frozenset({"eth_chainId", "eth_getFinalizedHeader", "eth_getLogs", "eth_getBlockByNumber"}),
    },
    "chainstack": {"xrpl-mainnet": frozenset({"account_tx", "ledger", "server_info"})},
    "xrplcluster": {"xrpl-mainnet": frozenset({"account_tx", "ledger", "server_info"})},
}


def _endpoint_profile_sha256(endpoint: str) -> str:
    """Hash only the canonical HTTPS origin; never include path credentials or query."""
    if not isinstance(endpoint, str) or not endpoint:
        raise ValueError("provider endpoint must be a non-empty HTTPS URL")
    parsed = urlparse(endpoint)
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("provider endpoint authority is invalid") from None
    if (parsed.scheme.lower() != "https" or not parsed.hostname
            or parsed.username is not None or parsed.password is not None):
        raise ValueError("provider endpoint profile must be an HTTPS origin without credentials")
    hostname = parsed.hostname.encode("idna").decode("ascii").lower()
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    canonical_port = port if port is not None else 443
    canonical_origin = f"https://{hostname}:{canonical_port}"
    return hashlib.sha256(canonical_origin.encode("ascii")).hexdigest()


class _NoRedirectHandler(HTTPRedirectHandler):
    """Keep API-key-bearing provider endpoints on their configured origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _PeerIdentityHTTPResponse(http.client.HTTPResponse):
    """Capture the leaf certificate presented by the already-verified TLS socket."""

    def __init__(self, sock, *args, **kwargs):
        certificate_der = sock.getpeercert(binary_form=True)
        self.peer_certificate_sha256 = (
            hashlib.sha256(certificate_der).hexdigest()
            if isinstance(certificate_der, bytes) and certificate_der else None
        )
        super().__init__(sock, *args, **kwargs)


class _PeerIdentityHTTPSConnection(http.client.HTTPSConnection):
    response_class = _PeerIdentityHTTPResponse


class _PeerIdentityHTTPSHandler(HTTPSHandler):
    """Use normal urllib TLS verification while retaining verified peer leaf evidence."""

    def https_open(self, req):
        return self.do_open(
            _PeerIdentityHTTPSConnection, req,
            context=self._context, check_hostname=self._check_hostname,
        )


def _approved_endpoint_id(provider: str, network_id: str) -> Optional[str]:
    """Stable, non-secret endpoint identity paired with the pinned provider/network origin."""
    if provider == "alchemy" and network_id in ALCHEMY_ENDPOINTS:
        return f"alchemy:{network_id}"
    if provider in {"chainstack", "xrplcluster"} and network_id == "xrpl-mainnet":
        return f"{provider}:xrpl-mainnet"
    return None


def _approved_provider_method(provider: str, network_id: str, method: str) -> bool:
    """Return whether a persisted receipt names a read-only adapter method.

    This is rechecked at durable acceptance time; transport-time allowlisting
    alone is insufficient when persisted receipt material is replayed later.
    """
    if not all(isinstance(value, str) and value for value in (provider, network_id, method)):
        return False
    return method in _PROVIDER_READ_METHODS.get(provider, {}).get(network_id, frozenset())


def _approved_endpoint_profile_sha256(provider: str, network_id: str) -> Optional[str]:
    """Resolve the pinned, non-secret endpoint origin for a provider/network pair."""
    if provider == "alchemy":
        template = ALCHEMY_ENDPOINTS.get(network_id)
        if template is None:
            return None
        endpoint = template.format(api_key="endpoint-profile-placeholder")
    elif provider == "chainstack" and network_id == "xrpl-mainnet":
        endpoint = "https://xrpl-mainnet.core.chainstack.com/endpoint-profile-placeholder"
    elif provider == "xrplcluster" and network_id == "xrpl-mainnet":
        endpoint = "https://xrplcluster.com/"
    else:
        return None
    return _endpoint_profile_sha256(endpoint)


def _open_without_redirect(request, *, timeout: int):
    # Explicit empty proxy map disables HTTP_PROXY/HTTPS_PROXY/ALL_PROXY and
    # system proxy discovery. Provider traffic is direct-only by policy.
    # An explicit default SSL context requires trusted certificates and hostname
    # verification; do not replace it with an unverified/custom context.
    tls_context = ssl.create_default_context()
    return build_opener(
        ProxyHandler({}),
        _PeerIdentityHTTPSHandler(context=tls_context),
        _NoRedirectHandler,
    ).open(request, timeout=timeout)


def _alchemy_endpoint(network_id: str, api_key: str) -> str:
    template = ALCHEMY_ENDPOINTS.get(network_id)
    if template is None or re.fullmatch(r"[A-Za-z0-9_-]{1,256}", api_key) is None:
        raise ValueError("Alchemy endpoint profile or API key is invalid")
    endpoint = template.format(api_key=api_key)
    parsed = urlparse(endpoint)
    expected_host = urlparse(template.format(api_key="placeholder")).hostname
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("Alchemy endpoint authority is invalid") from None
    if (parsed.scheme != "https" or parsed.hostname != expected_host
            or parsed.netloc not in {expected_host, f"{expected_host}:443"}
            or port not in (None, 443) or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment
            or parsed.path != f"/v2/{api_key}"):
        raise ValueError("Alchemy endpoint does not match the approved HTTPS provider profile")
    return endpoint


class ProviderTransportError(RuntimeError):
    def __init__(self, reason_code: str, message: str, http_status: Optional[int] = None,
                 retry_after_seconds: Optional[float] = None):
        super().__init__(message)
        self.reason_code = reason_code
        self.http_status = http_status
        self.retry_after_seconds = retry_after_seconds


def _reject_duplicate_json_members(pairs):
    """Reject ambiguous JSON objects instead of accepting last-key-wins parsing."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("provider JSON object contains a duplicate member")
        result[key] = value
    return result


def _reject_nonstandard_json_constant(value):
    """Reject NaN/Infinity tokens, which are not valid JSON numbers."""
    raise ValueError("provider JSON contains a non-standard numeric constant")


MAX_ONCHAIN_PROVIDER_RESPONSE_BYTES = 8 * 1024 * 1024

def _max_provider_response_bytes_from_env(environ=os.environ) -> int:
    raw = environ.get("ONCHAIN_MAX_PROVIDER_RESPONSE_BYTES", "")
    if not isinstance(raw, str) or re.fullmatch(r"[1-9][0-9]*", raw.strip()) is None:
        raise ValueError("ONCHAIN_MAX_PROVIDER_RESPONSE_BYTES must be an explicit positive integer")
    value = int(raw.strip())
    if value > MAX_ONCHAIN_PROVIDER_RESPONSE_BYTES:
        raise ValueError("ONCHAIN_MAX_PROVIDER_RESPONSE_BYTES cannot exceed the approved 8 MiB ceiling")
    return value


def _read_bounded_response(response, max_response_bytes: int) -> bytes:
    headers = getattr(response, "headers", None)
    content_length = headers.get("Content-Length") if headers is not None else None
    if content_length is not None:
        raw_length = str(content_length).strip()
        if re.fullmatch(r"[0-9]+", raw_length) is None:
            raise ProviderTransportError("INVALID_CONTENT_LENGTH", "provider response Content-Length is invalid")
        if int(raw_length) > max_response_bytes:
            raise ProviderTransportError("RESPONSE_TOO_LARGE", "provider response exceeded configured byte limit")

    chunks = []
    total = 0
    while True:
        # Read at most one byte beyond the remaining budget to detect an
        # oversized/chunked response without buffering an unbounded body.
        chunk = response.read(min(65536, max_response_bytes - total + 1))
        if not isinstance(chunk, (bytes, bytearray)):
            raise ProviderTransportError("INVALID_RESPONSE_BODY", "provider response body is not bytes")
        if not chunk:
            break
        total += len(chunk)
        if total > max_response_bytes:
            raise ProviderTransportError("RESPONSE_TOO_LARGE", "provider response exceeded configured byte limit")
        chunks.append(bytes(chunk))
    return b"".join(chunks)


def retry_provider_operation(
    operation: Callable[[], Any], *, attempts: int = 3,
    sleep: Callable[[float], None] = time.sleep,
    base_delay_seconds: float = 0.25,
    max_delay_seconds: float = 2.0,
    max_retry_after_seconds: float = 120.0,
):
    """Retry only transient provider failures with bounded backoff and Retry-After."""
    if not callable(operation) or not callable(sleep):
        raise ValueError("operation and sleep must be callable")
    if isinstance(attempts, bool) or not isinstance(attempts, int) or not 1 <= attempts <= 10:
        raise ValueError("attempts must be between 1 and 10")
    for value, name in (
        (base_delay_seconds, "base_delay_seconds"),
        (max_delay_seconds, "max_delay_seconds"),
        (max_retry_after_seconds, "max_retry_after_seconds"),
    ):
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value < 0):
            raise ValueError(f"{name} must be a finite non-negative number")
    if base_delay_seconds <= 0 or max_delay_seconds <= 0:
        raise ValueError("base and maximum backoff delays must be positive")

    for attempt in range(attempts):
        try:
            return operation()
        except ProviderTransportError as exc:
            retryable = exc.reason_code in {"TIMEOUT", "NETWORK_ERROR", "RATE_LIMITED"} or (
                exc.reason_code == "HTTP_ERROR" and exc.http_status is not None
                and exc.http_status >= 500
            )
            if not retryable or attempt + 1 >= attempts:
                raise
            delay = min(base_delay_seconds * (2 ** attempt), max_delay_seconds)
            if exc.retry_after_seconds is not None:
                delay = max(delay, min(float(exc.retry_after_seconds), max_retry_after_seconds))
            sleep(delay)


def _retry_after_seconds(headers) -> Optional[float]:
    if headers is None:
        return None
    raw = headers.get("Retry-After")
    if raw is None:
        return None
    try:
        seconds = float(raw)
        return max(0.0, seconds) if seconds == seconds and seconds not in (float("inf"), float("-inf")) else None
    except (TypeError, ValueError):
        try:
            retry_at = parsedate_to_datetime(str(raw))
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


class ReadOnlyJsonRpcTransport:
    """Bounded read-only HTTP transport with non-secret origin/response digests."""

    def __init__(self, endpoint: str, timeout_seconds: int = 10,
                 request_style: str = "jsonrpc2", opener: Optional[Callable] = None,
                 max_response_bytes: Optional[int] = None, evidence_store=None,
                 evidence_identity_factory: Optional[Callable[[dict], dict]] = None):
        parsed = urlparse(endpoint)
        if (parsed.scheme != "https" or not parsed.hostname
                or parsed.username is not None or parsed.password is not None):
            raise ValueError("provider endpoint must be an HTTPS URL without embedded credentials")
        if request_style not in {"jsonrpc2", "xrpl"}:
            raise ValueError("unsupported JSON-RPC request style")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be a positive integer")
        if (isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int)
                or max_response_bytes <= 0):
            raise ValueError("max_response_bytes must be an explicit positive integer")
        self._endpoint = endpoint
        self._endpoint_profile_sha256 = _endpoint_profile_sha256(endpoint)
        self._timeout_seconds = timeout_seconds
        self._request_style = request_style
        self._max_response_bytes = max_response_bytes
        # Provider credentials may be embedded in endpoint paths; never follow
        # redirects to a different origin with those credentials in the URL.
        self._uses_verified_default_transport = opener is None
        self._opener = opener if opener is not None else _open_without_redirect
        self._request_id = 0
        if (evidence_store is None) != (evidence_identity_factory is None):
            raise ValueError("encrypted evidence store and identity factory must be configured together")
        if evidence_identity_factory is not None and not callable(evidence_identity_factory):
            raise ValueError("encrypted evidence identity factory must be callable")
        self._evidence_store = evidence_store
        self._evidence_identity_factory = evidence_identity_factory
        self._last_encrypted_evidence_receipt = None
        self._last_response_attestation = None

    @property
    def last_encrypted_evidence_receipt(self):
        """Encrypted evidence reference for the most recent fully validated response."""
        return self._last_encrypted_evidence_receipt

    @property
    def last_response_attestation(self) -> Optional[dict]:
        """Return non-secret transport metadata for the most recent successful read.

        This is an application-observed digest record, not a provider signature
        or independently verifiable proof of remote provider identity.
        """
        return dict(self._last_response_attestation) if self._last_response_attestation else None

    def _record_response_attestation(self, request_identity: dict, raw: bytes, response) -> None:
        request_bytes = json.dumps(
            request_identity, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False,
        ).encode("utf-8")
        getcode = getattr(response, "getcode", None)
        status = getcode() if callable(getcode) else 200
        if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599:
            raise ProviderTransportError("INVALID_HTTP_STATUS", "provider returned an invalid HTTP status")
        peer_certificate_sha256 = getattr(response, "peer_certificate_sha256", None)
        if (self._uses_verified_default_transport and (
                not isinstance(peer_certificate_sha256, str)
                or re.fullmatch(r"[a-f0-9]{64}", peer_certificate_sha256) is None
        )):
            raise ProviderTransportError(
                "MISSING_TLS_PEER_CERTIFICATE_EVIDENCE",
                "verified provider transport did not expose the negotiated TLS peer certificate",
            )
        if (peer_certificate_sha256 is not None and (
                not isinstance(peer_certificate_sha256, str)
                or re.fullmatch(r"[a-f0-9]{64}", peer_certificate_sha256) is None
        )):
            raise ProviderTransportError("INVALID_TLS_PEER_CERTIFICATE_EVIDENCE", "TLS peer certificate fingerprint is malformed")
        self._last_response_attestation = {
            "request_sha256": hashlib.sha256(request_bytes).hexdigest(),
            "endpoint_profile_sha256": self._endpoint_profile_sha256,
            "tls_peer_certificate_sha256": peer_certificate_sha256,
            "response_sha256": hashlib.sha256(raw).hexdigest(),
            "response_bytes": len(raw),
            "http_status": status,
            "received_at": datetime.now(timezone.utc).isoformat(),
        }

    def configure_encrypted_evidence_capture(self, evidence_store, identity_factory) -> None:
        """Attach adapter-scoped encrypted capture before this transport is used."""
        if self._request_id != 0 or self._last_response_attestation is not None:
            raise ValueError("encrypted evidence capture must be configured before the first request")
        if self._evidence_store is not None or self._evidence_identity_factory is not None:
            raise ValueError("encrypted evidence capture is already configured")
        if evidence_store is None or not callable(getattr(evidence_store, "store", None)):
            raise ValueError("encrypted evidence store must provide store()")
        if not callable(identity_factory):
            raise ValueError("encrypted evidence identity factory must be callable")
        self._evidence_store = evidence_store
        self._evidence_identity_factory = identity_factory

    def _capture_encrypted_evidence(self, raw: bytes) -> None:
        if self._evidence_store is None:
            return
        attestation = self.last_response_attestation
        if not isinstance(attestation, dict) or attestation.get("http_status", 0) not in range(200, 300):
            raise ProviderTransportError(
                "EVIDENCE_CAPTURE_UNAVAILABLE",
                "encrypted provider evidence requires a successful attested response",
            )
        try:
            identity = self._evidence_identity_factory(dict(attestation))
            if (not isinstance(identity, dict)
                    or identity.get("request_sha256") != attestation.get("request_sha256")):
                raise ValueError("evidence identity does not bind the exact transport request digest")
            receipt = self._evidence_store.store(raw, identity=identity)
            if (not isinstance(getattr(receipt, "object_id", None), str)
                    or not isinstance(getattr(receipt, "encryption_key_id", None), str)
                    or not isinstance(getattr(receipt, "response_sha256", None), str)
                    or receipt.response_sha256 != attestation.get("response_sha256")):
                raise ValueError("evidence store returned an invalid encrypted object receipt")
        except Exception:
            # Evidence-enabled capture is fail-closed: never fall back to an
            # unretained/plaintext-only receipt when the encrypted write fails.
            self._last_encrypted_evidence_receipt = None
            raise ProviderTransportError(
                "ENCRYPTED_EVIDENCE_WRITE_FAILED",
                "provider response could not be durably retained as encrypted evidence",
            ) from None
        self._last_encrypted_evidence_receipt = receipt

    def get_json(self, path: str, query: Optional[dict] = None) -> dict:
        if (not isinstance(path, str) or not path or path.startswith("/")
                or any(part in {".", ".."} for part in path.split("/"))):
            raise ValueError("REST path must be a safe relative path")
        if query is None:
            query = {}
        if not isinstance(query, dict) or any(
            not isinstance(key, str) or not isinstance(value, (str, int)) or isinstance(value, bool)
            for key, value in query.items()
        ):
            raise ValueError("REST query parameters must be string/integer values")
        url = self._endpoint.rstrip("/") + "/" + path
        if query:
            url += "?" + urlencode(query)
        request = Request(url, headers={"Accept": "application/json"}, method="GET")
        self._last_response_attestation = None
        self._last_encrypted_evidence_receipt = None
        try:
            with self._opener(request, timeout=self._timeout_seconds) as response:
                raw = _read_bounded_response(response, self._max_response_bytes)
                self._record_response_attestation({
                    "http_method": "GET", "relative_path": path, "query": query,
                }, raw, response)
        except HTTPError as exc:
            status = int(exc.code)
            reason = "RATE_LIMITED" if status == 429 else "HTTP_ERROR"
            raise ProviderTransportError(
                reason, f"provider returned HTTP {status}", status,
                retry_after_seconds=_retry_after_seconds(exc.headers),
            ) from None
        except URLError:
            raise ProviderTransportError("NETWORK_ERROR", "provider network request failed") from None
        except TimeoutError:
            raise ProviderTransportError("TIMEOUT", "provider request timed out") from None
        except OSError:
            raise ProviderTransportError("NETWORK_ERROR", "provider network request failed") from None
        try:
            decoded = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_json_members, parse_constant=_reject_nonstandard_json_constant)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
            raise ProviderTransportError("INVALID_JSON", "provider returned invalid JSON") from None
        if not isinstance(decoded, dict):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "provider REST response must be a JSON object")
        self._capture_encrypted_evidence(raw)
        return decoded

    def call(self, method: str, params: Optional[list] = None) -> Any:
        if not isinstance(method, str) or not method or not method.replace("_", "").isalnum():
            raise ValueError("RPC method name is invalid")
        self._request_id += 1
        request_id = self._request_id
        if self._request_style == "xrpl":
            payload = {"method": method, "params": params if params is not None else [{}], "id": request_id}
        else:
            payload = {"jsonrpc": "2.0", "id": request_id, "method": method,
                       "params": params if params is not None else []}
        request = Request(
            self._endpoint,
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        self._last_response_attestation = None
        self._last_encrypted_evidence_receipt = None
        try:
            with self._opener(request, timeout=self._timeout_seconds) as response:
                raw = _read_bounded_response(response, self._max_response_bytes)
                self._record_response_attestation({
                    "http_method": "POST", "rpc_request": payload,
                }, raw, response)
        except HTTPError as exc:
            status = int(exc.code)
            reason = "RATE_LIMITED" if status == 429 else "HTTP_ERROR"
            raise ProviderTransportError(
                reason, f"provider returned HTTP {status}", status,
                retry_after_seconds=_retry_after_seconds(exc.headers),
            ) from None
        except URLError:
            raise ProviderTransportError("NETWORK_ERROR", "provider network request failed") from None
        except TimeoutError:
            raise ProviderTransportError("TIMEOUT", "provider request timed out") from None
        except OSError:
            raise ProviderTransportError("NETWORK_ERROR", "provider network request failed") from None
        try:
            decoded = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_json_members, parse_constant=_reject_nonstandard_json_constant)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
            raise ProviderTransportError("INVALID_JSON", "provider returned invalid JSON") from None
        if (not isinstance(decoded, dict) or type(decoded.get("id")) is not int
                or decoded.get("id") != request_id
                or (self._request_style == "jsonrpc2" and decoded.get("jsonrpc") != "2.0")):
            raise ProviderTransportError("INVALID_RPC_ENVELOPE", "provider response ID/envelope is invalid")
        if decoded.get("error") is not None:
            error = decoded.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            raise ProviderTransportError("RPC_ERROR", f"provider RPC method failed (code={code})")
        if self._request_style == "xrpl" and decoded.get("status") not in {None, "success"}:
            raise ProviderTransportError("RPC_ERROR", "XRPL provider reported an unsuccessful response")
        if "result" not in decoded:
            raise ProviderTransportError("INVALID_RPC_ENVELOPE", "provider response has no result")
        self._capture_encrypted_evidence(raw)
        return decoded["result"]


@dataclass(frozen=True)
class ProviderHealthResult:
    provider: str
    network_id: str
    status: str
    observed_at: str
    head_height: Optional[int] = None
    block_hash: Optional[str] = None
    block_time: Optional[str] = None
    head_age_seconds: Optional[int] = None
    history_range: Optional[str] = None
    finality: str = "UNVERIFIED"
    finality_reference: str = ""
    reason_code: str = ""


def _configure_encrypted_evidence_capture(
    transport, evidence_store, *, provider, network_id, method, scope, parameters=None,
):
    if parameters is not None:
        try:
            canonical_parameters = json.dumps(
                parameters, sort_keys=True, separators=(",", ":"), allow_nan=False,
            )
        except (TypeError, ValueError):
            raise ProviderTransportError("INVALID_REQUEST_PARAMETERS", "provider request parameters are not canonical JSON") from None
        if len(canonical_parameters.encode("utf-8")) > 16 * 1024:
            raise ProviderTransportError("REQUEST_PARAMETERS_TOO_LARGE", "provider request parameters exceed the 16 KiB evidence limit")
        transport._module9_request_parameters = json.loads(canonical_parameters)
    transport._module9_request_scope = scope
    if evidence_store is None:
        return
    configure_capture = getattr(transport, "configure_encrypted_evidence_capture", None)
    if not callable(configure_capture):
        raise ProviderTransportError(
            "ENCRYPTED_EVIDENCE_TRANSPORT_UNSUPPORTED",
            "configured provider transport cannot enforce encrypted evidence capture",
        )
    configure_capture(evidence_store, lambda attestation: {
        "provider": provider, "network_id": network_id,
        "method": method, "scope": scope,
        "endpoint_profile_sha256": attestation.get("endpoint_profile_sha256"),
        "request_sha256": attestation.get("request_sha256"),
        **({"parameters": parameters} if parameters is not None else {}),
    })


def _encrypted_evidence_receipt_kwargs(transport) -> dict:
    receipt = getattr(transport, "last_encrypted_evidence_receipt", None)
    result = {
        "request_parameters": getattr(transport, "_module9_request_parameters", None),
        "request_scope": getattr(transport, "_module9_request_scope", None),
    }
    if receipt is not None:
        result.update({
            "evidence_object_id": getattr(receipt, "object_id", None),
            "evidence_encryption_key_id": getattr(receipt, "encryption_key_id", None),
        })
    return result


@dataclass(frozen=True)
class ProviderResponseReceipt:
    """Application-observed response digest; endpoint hash is optional for legacy rows.

    The endpoint hash identifies only the approved HTTPS origin. The optional
    TLS leaf-certificate hash records the certificate observed after the default
    verified TLS handshake; it is not a pin, provider signature, or proof that
    application data faithfully represents upstream chain state.
    """
    sequence: int
    provider: str
    network_id: str
    method: str
    request_sha256: str
    response_sha256: str
    response_bytes: int
    http_status: int
    received_at: str
    endpoint_profile_sha256: Optional[str] = None
    tls_peer_certificate_sha256: Optional[str] = None
    evidence_object_id: Optional[str] = None
    evidence_encryption_key_id: Optional[str] = None
    request_parameters: Optional[dict] = None
    request_scope: Optional[str] = None

    def __post_init__(self):
        if (isinstance(self.sequence, bool) or not isinstance(self.sequence, int) or self.sequence < 1
                or not all(isinstance(value, str) and value for value in (
                    self.provider, self.network_id, self.method, self.received_at,
                ))
                or not all(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
                           for value in (self.request_sha256, self.response_sha256))
                or (self.endpoint_profile_sha256 is not None and (
                    not isinstance(self.endpoint_profile_sha256, str)
                    or re.fullmatch(r"[a-f0-9]{64}", self.endpoint_profile_sha256) is None
                ))
                or (self.tls_peer_certificate_sha256 is not None and (
                    not isinstance(self.tls_peer_certificate_sha256, str)
                    or re.fullmatch(r"[a-f0-9]{64}", self.tls_peer_certificate_sha256) is None
                ))
                or ((self.evidence_object_id is None) != (self.evidence_encryption_key_id is None))
                or (self.evidence_object_id is not None and (
                    not isinstance(self.evidence_object_id, str)
                    or re.fullmatch(r"[a-f0-9]{64}", self.evidence_object_id) is None
                ))
                or (self.evidence_encryption_key_id is not None and (
                    not isinstance(self.evidence_encryption_key_id, str)
                    or re.fullmatch(r"[A-Za-z0-9._-]{1,64}", self.evidence_encryption_key_id) is None
                ))
                or (self.request_scope is not None and (
                    not isinstance(self.request_scope, str) or not self.request_scope.strip()
                    or len(self.request_scope.encode("utf-8")) > 512
                ))
                or isinstance(self.response_bytes, bool) or not isinstance(self.response_bytes, int)
                or self.response_bytes < 0
                or isinstance(self.http_status, bool) or not isinstance(self.http_status, int)
                or not 100 <= self.http_status <= 599):
            raise ValueError("provider response receipt is malformed")
        if self.request_parameters is not None:
            if not isinstance(self.request_parameters, dict):
                raise ValueError("provider response receipt request parameters must be an object")
            def reject_secret_keys(value, depth=0):
                if depth > 16:
                    raise ValueError("provider response receipt request parameters exceed nesting limit")
                if isinstance(value, dict):
                    for key, child in value.items():
                        normalized = key.lower().replace("-", "_") if isinstance(key, str) else ""
                        if not normalized or normalized in {
                            "api_key", "apikey", "authorization", "credential", "credentials",
                            "password", "secret", "secret_key", "client_secret",
                            "access_token", "auth_token", "api_token", "bearer_token",
                        }:
                            raise ValueError("provider response receipt request parameters contain a secret field")
                        reject_secret_keys(child, depth + 1)
                elif isinstance(value, list):
                    for child in value:
                        reject_secret_keys(child, depth + 1)
            reject_secret_keys(self.request_parameters)
            try:
                canonical_parameters = json.dumps(
                    self.request_parameters, sort_keys=True, separators=(",", ":"), allow_nan=False,
                )
            except (TypeError, ValueError):
                raise ValueError("provider response receipt request parameters are not canonical JSON") from None
            if len(canonical_parameters.encode("utf-8")) > 16 * 1024:
                raise ValueError("provider response receipt request parameters exceed the byte limit")
            object.__setattr__(self, "request_parameters", json.loads(canonical_parameters))
        try:
            parsed_received_at = datetime.fromisoformat(self.received_at.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("provider receipt received_at must be timezone-aware ISO-8601") from None
        if parsed_received_at.tzinfo is None or parsed_received_at.utcoffset() is None:
            raise ValueError("provider receipt received_at must be timezone-aware ISO-8601")


_ACTIVE_PAGE_RECEIPTS = contextvars.ContextVar("onchain_page_receipts", default=None)
_ACTIVE_PROVIDER_RUN = contextvars.ContextVar("onchain_provider_run", default=False)
_CAPTURE_BATCH_CAPABILITY = object()


@dataclass(frozen=True, init=False)
class CapturedProviderReceiptBatch:
    """Opaque receipt batch issued only by the active provider-call collector."""
    receipts: tuple[ProviderResponseReceipt, ...]
    _capability: object

    def __init__(self, receipts, *, _capability=None):
        if _capability is not _CAPTURE_BATCH_CAPABILITY:
            raise ValueError("captured provider receipt batch can only be issued by the provider collector")
        values = tuple(receipts)
        if any(not isinstance(item, ProviderResponseReceipt) for item in values):
            raise ValueError("captured provider receipt batch contains an invalid receipt")
        if any(item.sequence != index for index, item in enumerate(values, 1)):
            raise ValueError("captured provider receipt batch sequence is invalid")
        object.__setattr__(self, "receipts", values)
        object.__setattr__(self, "_capability", _CAPTURE_BATCH_CAPABILITY)

    def is_collector_issued(self) -> bool:
        return self._capability is _CAPTURE_BATCH_CAPABILITY


def drain_provider_run_receipts() -> CapturedProviderReceiptBatch:
    """Return and clear an opaque, collector-issued batch for one page commit."""
    collector = _ACTIVE_PAGE_RECEIPTS.get()
    if collector is None:
        raise RuntimeError("provider receipt batch can only be drained inside a worker capture scope")
    drained = tuple(replace(item, sequence=index) for index, item in enumerate(collector, 1))
    collector.clear()
    return CapturedProviderReceiptBatch(drained, _capability=_CAPTURE_BATCH_CAPABILITY)


def include_provider_receipts_in_current_scope(batch: CapturedProviderReceiptBatch) -> None:
    """Attach previously captured shared evidence to another page in the same run."""
    if (not isinstance(batch, CapturedProviderReceiptBatch)
            or not batch.is_collector_issued()):
        raise ValueError("only a collector-issued provider receipt batch can be replayed")
    collector = _ACTIVE_PAGE_RECEIPTS.get()
    if collector is None:
        raise RuntimeError("shared provider receipts require an active worker capture scope")
    for item in batch.receipts:
        collector.append(replace(item, sequence=len(collector) + 1))


def _capture_provider_run_receipts(method):
    """Give one worker run a context-local collector for all supporting RPC calls."""
    @functools.wraps(method)
    def wrapped(*args, **kwargs):
        run_token = _ACTIVE_PROVIDER_RUN.set(True)
        if _ACTIVE_PAGE_RECEIPTS.get() is not None:
            try:
                return method(*args, **kwargs)
            finally:
                _ACTIVE_PROVIDER_RUN.reset(run_token)
        collector = []
        token = _ACTIVE_PAGE_RECEIPTS.set(collector)
        try:
            return method(*args, **kwargs)
        finally:
            _ACTIVE_PAGE_RECEIPTS.reset(token)
            _ACTIVE_PROVIDER_RUN.reset(run_token)
    return wrapped


def _capture_provider_page_receipts(method):
    """Collect page RPCs, joining an enclosing worker scope when one exists."""
    @functools.wraps(method)
    def wrapped(self, *args, **kwargs):
        collector = _ACTIVE_PAGE_RECEIPTS.get()
        owns_collector = collector is None
        if owns_collector:
            collector = []
            token = _ACTIVE_PAGE_RECEIPTS.set(collector)
        start = len(collector)
        try:
            page = method(self, *args, **kwargs)
        finally:
            if owns_collector:
                _ACTIVE_PAGE_RECEIPTS.reset(token)
        if not isinstance(page, ProviderDataPage):
            raise TypeError("provider page operation did not return ProviderDataPage")
        page_receipts = tuple(
            replace(item, sequence=index)
            for index, item in enumerate(collector[start:], 1)
        )
        return replace(page, response_receipts=page_receipts)
    return wrapped


@dataclass(frozen=True)
class ProviderDataPage:
    provider: str
    network_id: str
    scope: str
    records: tuple
    next_cursor: Any = None
    page_number: Optional[int] = None
    total_pages: Optional[int] = None
    from_block: Optional[int] = None
    to_block: Optional[int] = None
    finalized_height: Optional[int] = None
    finality_reference: str = ""
    response_receipts: tuple[ProviderResponseReceipt, ...] = ()

    def __post_init__(self):
        if not isinstance(self.response_receipts, tuple) or any(
            not isinstance(item, ProviderResponseReceipt) for item in self.response_receipts
        ):
            raise ValueError("provider page response receipts must be an immutable receipt tuple")
        if any(item.sequence != index for index, item in enumerate(self.response_receipts, 1)):
            raise ValueError("provider page response receipt sequence is invalid")

    @property
    def complete(self) -> bool:
        return self.next_cursor is None


@dataclass(frozen=True)
class BitcoinAddressTransaction:
    txid: str
    confirmations: int
    block_height: Optional[int]
    block_hash: Optional[str]
    block_time: Optional[int]
    finality: str
    raw: dict


@dataclass(frozen=True)
class SolanaAddressTransaction:
    signature: str
    slot: int
    block_time: Optional[int]
    raw: dict
    transaction_index: Optional[int] = None


@dataclass(frozen=True)
class XrplAccountTransaction:
    transaction_hash: str
    ledger_index: int
    close_time_iso: Optional[str]
    transaction: dict
    metadata: dict
    raw: dict


@dataclass(frozen=True)
class EthereumAssetTransfer:
    block_number: int
    transaction_hash: str
    from_address: str
    to_address: str
    category: str
    amount_raw: str
    decimals: int
    contract_address: Optional[str]
    asset_label: Optional[str]
    block_timestamp: Optional[str]
    raw: dict


@dataclass(frozen=True)
class EvmTokenTransferLog:
    network_id: str
    contract_address: str
    from_address: str
    to_address: str
    amount_raw: str
    block_number: int
    block_hash: str
    transaction_hash: str
    log_index: int
    removed: bool
    transaction_index: int = 0


TRANSFER_EVENT_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


def _is_evm_address(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]{40}", value) is not None


_BITCOIN_BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_BITCOIN_BECH32_ALPHABET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BITCOIN_BECH32_INDEX = {character: index for index, character in enumerate(_BITCOIN_BECH32_ALPHABET)}


def _bech32_polymod(values: list[int]) -> int:
    generators = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    checksum = 1
    for value in values:
        top = checksum >> 25
        checksum = ((checksum & 0x1FFFFFF) << 5) ^ value
        for bit, generator in enumerate(generators):
            if (top >> bit) & 1:
                checksum ^= generator
    return checksum


def _is_valid_bitcoin_mainnet_address(value: Any) -> bool:
    """Validate mainnet P2PKH/P2SH Base58Check and SegWit Bech32 addresses."""
    if not isinstance(value, str) or not value or any(character.isspace() for character in value):
        return False
    if value[0] in "13":
        number = 0
        for character in value:
            digit = _BITCOIN_BASE58_ALPHABET.find(character)
            if digit < 0:
                return False
            number = number * 58 + digit
        decoded = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
        decoded = (b"\x00" * (len(value) - len(value.lstrip("1")))) + decoded
        if len(decoded) != 25 or decoded[0] not in (0x00, 0x05):
            return False
        return hashlib.sha256(hashlib.sha256(decoded[:-4]).digest()).digest()[:4] == decoded[-4:]
    if len(value) < 8 or len(value) > 90 or value.lower() != value and value.upper() != value:
        return False
    normalized = value.lower()
    separator = normalized.rfind("1")
    if separator < 1 or separator + 7 > len(normalized) or normalized[:separator] != "bc":
        return False
    try:
        data = [_BITCOIN_BECH32_INDEX[character] for character in normalized[separator + 1:]]
    except KeyError:
        return False
    if any(item < 0 or item > 31 for item in data) or len(data) < 7:
        return False
    hrp_expanded = [ord(character) >> 5 for character in "bc"] + [0] + [ord(character) & 31 for character in "bc"]
    polymod = _bech32_polymod(hrp_expanded + data)
    payload = data[:-6]
    if not payload or payload[0] > 16:
        return False
    witness_version = payload[0]
    accumulator = bits = 0
    decoded_program = bytearray()
    for item in payload[1:]:
        accumulator = (accumulator << 5) | item
        bits += 5
        while bits >= 8:
            bits -= 8
            decoded_program.append((accumulator >> bits) & 0xFF)
    if bits >= 5 or ((accumulator << (8 - bits)) & 0xFF) != 0:
        return False
    if not 2 <= len(decoded_program) <= 40:
        return False
    if witness_version == 0 and len(decoded_program) not in (20, 32):
        return False
    expected_constant = 1 if witness_version == 0 else 0x2BC830A3
    return polymod == expected_constant


_SOLANA_BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _solana_base58_decode(value: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise ProviderTransportError("INVALID_SOLANA_BASE58", "Solana base58 value is empty")
    number = 0
    for character in value:
        digit = _SOLANA_BASE58_ALPHABET.find(character)
        if digit < 0:
            raise ProviderTransportError("INVALID_SOLANA_BASE58", "Solana base58 value contains an invalid character")
        number = number * 58 + digit
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    leading_zero_bytes = len(value) - len(value.lstrip("1"))
    return b"\x00" * leading_zero_bytes + body


def _is_base58_pubkey(value: Any) -> bool:
    try:
        return len(_solana_base58_decode(value)) == 32
    except ProviderTransportError:
        return False


def _is_base58_signature(value: Any) -> bool:
    try:
        return len(_solana_base58_decode(value)) == 64
    except ProviderTransportError:
        return False


_XRPL_BASE58_ALPHABET = "rpshnaf39wBUDNEGHJKLM4PQRST7VWXYZ2bcdeCg65jkm8oFqi1tuvAxyz"
_XRPL_BASE58_INDEX = {character: index for index, character in enumerate(_XRPL_BASE58_ALPHABET)}


def is_valid_xrpl_classic_address(value: Any) -> bool:
    """Validate a classic XRPL AccountID address, including version and checksum.

    XRPL classic addresses encode a 0x00 version byte, 20-byte AccountID and
    four-byte double-SHA256 checksum using XRPL's own base58 alphabet.
    X-addresses are intentionally not accepted as account_tx account seeds.
    """
    if (not isinstance(value, str) or not 25 <= len(value) <= 35
            or not value.startswith("r")):
        return False
    number = 0
    for character in value:
        digit = _XRPL_BASE58_INDEX.get(character)
        if digit is None:
            return False
        number = number * 58 + digit
    decoded = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    leading_zeroes = len(value) - len(value.lstrip(_XRPL_BASE58_ALPHABET[0]))
    decoded = (b"\x00" * leading_zeroes) + decoded
    if len(decoded) != 25 or decoded[0] != 0:
        return False
    payload, checksum = decoded[:-4], decoded[-4:]
    expected = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    return checksum == expected


_XRPL_STANDARD_CURRENCY_CHARACTERS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789?!@#$%^&*<>(){}[]|"
)


def is_valid_xrpl_issued_currency_code(value: Any) -> bool:
    """Validate XRPL issued-currency API codes without accepting XRP encodings.

    Standard codes are exactly three permitted ASCII characters, except the
    reserved uppercase XRP code. Nonstandard 160-bit hex codes must not use
    the 0x00 prefix reserved for standard-format codes (including XRP and the
    all-zero XRP sentinel).
    """
    if not isinstance(value, str):
        return False
    if len(value) == 3:
        return value != "XRP" and all(character in _XRPL_STANDARD_CURRENCY_CHARACTERS
                                      for character in value)
    if re.fullmatch(r"[0-9a-fA-F]{40}", value) is None:
        return False
    return value[:2].lower() != "00"


def _is_canonical_json_rpc_quantity(value: Any) -> bool:
    """EIP-1474 Quantity: lowercase 0x prefix, no leading zeroes, zero as 0x0."""
    return isinstance(value, str) and re.fullmatch(r"0x(?:0|[1-9a-f][0-9a-f]*)", value) is not None


MAX_DATETIME_UNIX_TIMESTAMP = 253402300799  # 9999-12-31T23:59:59Z, the durable ISO-8601 upper bound
BITCOIN_MAX_BLOCK_TIMESTAMP = (1 << 32) - 1


def _parse_hex_quantity(value: Any, field: str) -> int:
    if not _is_canonical_json_rpc_quantity(value):
        raise ProviderTransportError("INVALID_PROVIDER_DATA", f"provider {field} is not a canonical JSON-RPC quantity")
    return int(value, 16)


class AlchemyReadOnlyAdapter:
    """Read-only chain-head probes for BTC, ETH, SOL and BNB Smart Chain."""

    _READ_METHODS = _PROVIDER_READ_METHODS["alchemy"]

    def __init__(self, api_key: str, timeout_seconds: int = 10,
                 transport_factory: Optional[Callable[[str, int], ReadOnlyJsonRpcTransport]] = None,
                 max_response_bytes: Optional[int] = None, *, quota_limiter=None,
                 quota_bucket_id: Optional[str] = None, quota_cu_per_second: Optional[float] = None,
                 quota_method_costs: Optional[dict[str, float]] = None,
                 quota_config_fingerprint: Optional[str] = None,
                 request_budget_callback: Optional[Callable[[], None]] = None,
                 evidence_store=None):
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Alchemy API key is required")
        if re.fullmatch(r"[A-Za-z0-9_-]{1,256}", api_key.strip()) is None:
            raise ValueError("Alchemy API key contains invalid URL characters")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be a positive integer")
        self._api_key = api_key.strip()
        if evidence_store is not None and not callable(getattr(evidence_store, "store", None)):
            raise ValueError("encrypted evidence store must provide store()")
        self._evidence_store = evidence_store
        self._timeout_seconds = timeout_seconds
        if transport_factory is None and (
            isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int)
            or max_response_bytes <= 0
        ):
            raise ValueError("max_response_bytes must be an explicit positive integer")
        self._transport_factory = transport_factory or (
            lambda endpoint, timeout: ReadOnlyJsonRpcTransport(
                endpoint, timeout, max_response_bytes=max_response_bytes,
            )
        )
        self._quota_limiter = quota_limiter
        self._quota_bucket_id = quota_bucket_id
        self._quota_cu_per_second = quota_cu_per_second
        self._quota_method_costs = dict(quota_method_costs or {})
        self._quota_config_fingerprint = quota_config_fingerprint
        self.request_budget_callback = request_budget_callback
        if request_budget_callback is not None and not callable(request_budget_callback):
            raise ValueError("request_budget_callback must be callable")
        if quota_limiter is not None:
            if (not isinstance(quota_bucket_id, str) or not quota_bucket_id.strip()
                    or isinstance(quota_cu_per_second, bool)
                    or not isinstance(quota_cu_per_second, (int, float))
                    or not math.isfinite(quota_cu_per_second) or quota_cu_per_second <= 0
                    or not self._quota_method_costs
                    or not isinstance(quota_config_fingerprint, str)
                    or re.fullmatch(r"[a-f0-9]{64}", quota_config_fingerprint) is None):
                raise ValueError("an explicit Alchemy quota bucket, CU/s rate and method-cost map are required")

    def _before_provider_request(self) -> None:
        if self.request_budget_callback is not None:
            self.request_budget_callback()

    def _reserve_quota(self, method: str) -> None:
        if self._quota_limiter is None:
            return
        cost = self._quota_method_costs.get(method)
        if (isinstance(cost, bool) or not isinstance(cost, (int, float))
                or not math.isfinite(cost) or cost <= 0):
            raise ValueError(
                f"no verified throughput-CU cost is configured for Alchemy method {method}"
            )
        from .onchain_provider_quota import ProviderQuotaUnavailable
        decision = self._quota_limiter.reserve(
            self._quota_bucket_id, self._quota_cu_per_second, float(cost),
            config_fingerprint=self._quota_config_fingerprint,
        )
        if not decision.granted:
            raise ProviderQuotaUnavailable(decision.wait_seconds)

    @classmethod
    def from_env(cls, environ=os.environ, *, quota_limiter=None,
                 quota_bucket_id=None, quota_cu_per_second=None, quota_method_costs=None,
                 quota_config_fingerprint=None, request_budget_callback=None,
                 evidence_store=None):
        api_key = environ.get("ALCHEMY_API_KEY", "")
        if not api_key:
            raise ValueError("ALCHEMY_API_KEY is not configured")
        max_response_bytes = _max_provider_response_bytes_from_env(environ)
        return cls(
            api_key, max_response_bytes=max_response_bytes,
            quota_limiter=quota_limiter, quota_bucket_id=quota_bucket_id,
            quota_cu_per_second=quota_cu_per_second,
            quota_method_costs=quota_method_costs,
            quota_config_fingerprint=quota_config_fingerprint,
            request_budget_callback=request_budget_callback,
            evidence_store=evidence_store,
        )

    def _call(self, network_id: str, method: str, params: Optional[list] = None):
        allowed = self._READ_METHODS.get(network_id)
        if allowed is None:
            raise ValueError("network is not supported by the Alchemy adapter")
        if method not in allowed:
            raise ValueError("RPC method is not allowed by the read-only Alchemy adapter")
        self._before_provider_request()
        self._reserve_quota(method)
        endpoint = _alchemy_endpoint(network_id, self._api_key)
        transport = self._transport_factory(endpoint, self._timeout_seconds)
        _configure_encrypted_evidence_capture(
            transport, self._evidence_store, provider="alchemy", network_id=network_id,
            method=method, scope=f"rpc:{method}",
            parameters={"rpc_params": params if params is not None else []},
        )
        result = transport.call(method, params)
        collector = _ACTIVE_PAGE_RECEIPTS.get()
        attestation = getattr(transport, "last_response_attestation", None)
        if collector is not None and (_ACTIVE_PROVIDER_RUN.get() or (
                isinstance(attestation, dict)
                and attestation.get("endpoint_profile_sha256") is not None
        )):
            if not isinstance(attestation, dict):
                raise ProviderTransportError(
                    "MISSING_RESPONSE_ATTESTATION",
                    "Alchemy RPC response has no transport receipt attestation",
                )
            expected_endpoint_profile = _endpoint_profile_sha256(endpoint)
            if attestation.get("endpoint_profile_sha256") != expected_endpoint_profile:
                raise ProviderTransportError(
                    "ENDPOINT_PROFILE_MISMATCH",
                    "provider response attestation does not match the approved endpoint profile",
                )
            collector.append(ProviderResponseReceipt(
                sequence=len(collector) + 1, provider="alchemy", network_id=network_id,
                method=method, request_sha256=attestation.get("request_sha256"),
                response_sha256=attestation.get("response_sha256"),
                endpoint_profile_sha256=attestation.get("endpoint_profile_sha256"),
                tls_peer_certificate_sha256=attestation.get("tls_peer_certificate_sha256"),
                response_bytes=attestation.get("response_bytes"),
                http_status=attestation.get("http_status"),
                received_at=attestation.get("received_at"),
                **_encrypted_evidence_receipt_kwargs(transport),
            ))
        return result

    @staticmethod
    def _hex_int(value: Any, field: str) -> int:
        if not _is_canonical_json_rpc_quantity(value):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", f"provider {field} is not a canonical JSON-RPC quantity")
        return int(value, 16)

    def fetch_bitcoin_tip_height(self) -> int:
        """Return the Bitcoin mainnet tip height from the read-only RPC endpoint."""
        height = self._call("bitcoin-mainnet", "getblockcount")
        if isinstance(height, bool) or not isinstance(height, int) or height <= 0:
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin tip height is invalid")
        return height

    def fetch_bitcoin_block_header(self, height: int) -> dict:
        """Resolve a height independently through getblockhash + getblockheader."""
        if isinstance(height, bool) or not isinstance(height, int) or height < 0:
            raise ValueError("Bitcoin block height must be a non-negative integer")
        block_hash = self._call("bitcoin-mainnet", "getblockhash", [height])
        if not isinstance(block_hash, str) or re.fullmatch(r"[0-9a-fA-F]{64}", block_hash) is None:
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin getblockhash returned an invalid hash")
        header = self._call("bitcoin-mainnet", "getblockheader", [block_hash, True])
        previous_block_hash = header.get("previousblockhash") if isinstance(header, dict) else None
        if (not isinstance(header, dict)
                or isinstance(header.get("height"), bool)
                or not isinstance(header.get("height"), int)
                or header.get("height") != height
                or not isinstance(header.get("hash"), str)
                or header["hash"].lower() != block_hash.lower()
                or (height == 0 and previous_block_hash is not None)
                or (height > 0 and (not isinstance(previous_block_hash, str)
                    or re.fullmatch(r"[0-9a-fA-F]{64}", previous_block_hash) is None))
                or isinstance(header.get("time"), bool)
                or not isinstance(header.get("time"), int)
                or not 1 <= header["time"] <= 0xFFFFFFFF):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin canonical block header is malformed or mismatched")
        return {
            "number": height, "hash": block_hash.lower(),
            "previous_block_hash": previous_block_hash.lower() if previous_block_hash is not None else None,
            "timestamp": header["time"],
        }

    def fetch_bitcoin_transaction(self, txid: str) -> dict:
        """Fetch full UTXO input/output details for one exact transaction ID."""
        if not isinstance(txid, str) or re.fullmatch(r"[0-9a-fA-F]{64}", txid) is None:
            raise ValueError("Bitcoin transaction ID must be exactly 32-byte hex")
        self._before_provider_request()
        self._reserve_quota("GET api/v2/tx")
        endpoint = _alchemy_endpoint("bitcoin-mainnet", self._api_key)
        transport = self._transport_factory(endpoint, self._timeout_seconds)
        _configure_encrypted_evidence_capture(
            transport, self._evidence_store, provider="alchemy", network_id="bitcoin-mainnet",
            method="GET api/v2/tx", scope="bitcoin-transaction",
            parameters={"txid": txid.lower(), "query": {"spending": "false"}},
        )
        result = transport.get_json(
            f"api/v2/tx/{quote(txid, safe='')}", {"spending": "false"},
        )
        collector = _ACTIVE_PAGE_RECEIPTS.get()
        attestation = getattr(transport, "last_response_attestation", None)
        if collector is not None and (_ACTIVE_PROVIDER_RUN.get() or (
                isinstance(attestation, dict)
                and attestation.get("endpoint_profile_sha256") is not None
        )):
            if not isinstance(attestation, dict):
                raise ProviderTransportError(
                    "MISSING_RESPONSE_ATTESTATION",
                    "Alchemy Bitcoin transaction-detail response has no transport receipt attestation",
                )
            expected_endpoint_profile = _endpoint_profile_sha256(endpoint)
            if attestation.get("endpoint_profile_sha256") != expected_endpoint_profile:
                raise ProviderTransportError(
                    "ENDPOINT_PROFILE_MISMATCH",
                    "Bitcoin transaction-detail response does not match the approved endpoint profile",
                )
            collector.append(ProviderResponseReceipt(
                sequence=len(collector) + 1, provider="alchemy", network_id="bitcoin-mainnet",
                method="GET api/v2/tx", request_sha256=attestation.get("request_sha256"),
                response_sha256=attestation.get("response_sha256"),
                endpoint_profile_sha256=attestation.get("endpoint_profile_sha256"),
                tls_peer_certificate_sha256=attestation.get("tls_peer_certificate_sha256"),
                response_bytes=attestation.get("response_bytes"),
                http_status=attestation.get("http_status"),
                received_at=attestation.get("received_at"),
                **_encrypted_evidence_receipt_kwargs(transport),
            ))
        returned_txid = result.get("txid") if isinstance(result, dict) else None
        if (not isinstance(returned_txid, str)
                or re.fullmatch(r"[0-9a-fA-F]{64}", returned_txid) is None
                or returned_txid.lower() != txid.lower()):
            raise ProviderTransportError("TRANSACTION_ID_MISMATCH", "Bitcoin transaction details do not match the requested txid")
        if (not isinstance(result.get("vin"), list)
                or any(not isinstance(item, dict) for item in result["vin"])
                or not isinstance(result.get("vout"), list)
                or any(not isinstance(item, dict) for item in result["vout"])):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin transaction details require vin and vout arrays")
        return result

    @_capture_provider_page_receipts
    def fetch_bitcoin_address_transactions(self, address: str, page: int = 1,
                                           page_size: int = 1000,
                                           from_height: Optional[int] = None,
                                           to_height: Optional[int] = None) -> ProviderDataPage:
        if not _is_valid_bitcoin_mainnet_address(address):
            raise ValueError("Bitcoin address must be a valid Bitcoin mainnet address")
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValueError("Bitcoin page must be a positive integer")
        if isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= 1000:
            raise ValueError("Bitcoin page_size must be between 1 and 1000")
        if from_height is not None and (isinstance(from_height, bool) or not isinstance(from_height, int) or from_height < 0):
            raise ValueError("from_height must be a non-negative integer")
        if to_height is not None and (isinstance(to_height, bool) or not isinstance(to_height, int) or to_height < 0):
            raise ValueError("to_height must be a non-negative integer")
        if from_height is not None and to_height is not None and from_height > to_height:
            raise ValueError("from_height must not exceed to_height")
        self._before_provider_request()
        self._reserve_quota("GET api/v2/address")
        endpoint = _alchemy_endpoint("bitcoin-mainnet", self._api_key)
        transport = self._transport_factory(endpoint, self._timeout_seconds)
        query = {"page": page, "pageSize": page_size, "details": "txs"}
        if from_height is not None:
            query["from"] = from_height
        if to_height is not None:
            query["to"] = to_height
        _configure_encrypted_evidence_capture(
            transport, self._evidence_store, provider="alchemy", network_id="bitcoin-mainnet",
            method="GET api/v2/address", scope="bitcoin-address-page",
            parameters={"address": address, "query": query},
        )
        response = transport.get_json(
            f"api/v2/address/{quote(address, safe='')}", query,
        )
        collector = _ACTIVE_PAGE_RECEIPTS.get()
        attestation = getattr(transport, "last_response_attestation", None)
        if collector is not None and (_ACTIVE_PROVIDER_RUN.get() or (
                isinstance(attestation, dict)
                and attestation.get("endpoint_profile_sha256") is not None
        )):
            if not isinstance(attestation, dict):
                raise ProviderTransportError(
                    "MISSING_RESPONSE_ATTESTATION",
                    "Alchemy Bitcoin REST response has no transport receipt attestation",
                )
            expected_endpoint_profile = _endpoint_profile_sha256(endpoint)
            if attestation.get("endpoint_profile_sha256") != expected_endpoint_profile:
                raise ProviderTransportError(
                    "ENDPOINT_PROFILE_MISMATCH",
                    "provider response attestation does not match the approved endpoint profile",
                )
            collector.append(ProviderResponseReceipt(
                sequence=len(collector) + 1, provider="alchemy", network_id="bitcoin-mainnet",
                method="GET api/v2/address", request_sha256=attestation.get("request_sha256"),
                response_sha256=attestation.get("response_sha256"),
                endpoint_profile_sha256=attestation.get("endpoint_profile_sha256"),
                tls_peer_certificate_sha256=attestation.get("tls_peer_certificate_sha256"),
                response_bytes=attestation.get("response_bytes"),
                http_status=attestation.get("http_status"),
                received_at=attestation.get("received_at"),
                **_encrypted_evidence_receipt_kwargs(transport),
            ))
        if response.get("address") != address:
            raise ProviderTransportError("ADDRESS_SCOPE_MISMATCH", "Bitcoin provider returned a different address scope")
        returned_page, total_pages = response.get("page"), response.get("totalPages")
        raw_records = response.get("txs")
        if (isinstance(returned_page, bool) or not isinstance(returned_page, int) or returned_page != page
                or isinstance(total_pages, bool) or not isinstance(total_pages, int) or total_pages < 0
                or not isinstance(raw_records, list) or any(not isinstance(item, dict) for item in raw_records)):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin address transaction page has an invalid shape")
        if returned_page > max(total_pages, 1):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin provider page exceeds its reported page count")
        if len(raw_records) > page_size:
            raise ProviderTransportError("PAGE_LIMIT_EXCEEDED", "Bitcoin provider returned more transactions than the requested page size")
        if total_pages == 0 and raw_records:
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin provider returned records while reporting zero total pages")
        records = []
        for item in raw_records:
            txid = item.get("txid")
            confirmations = item.get("confirmations")
            if (not isinstance(txid, str) or re.fullmatch(r"[0-9a-fA-F]{64}", txid) is None
                    or isinstance(confirmations, bool) or not isinstance(confirmations, int)):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin address transaction identity/confirmation data is invalid")
            height, block_hash, block_time = item.get("blockHeight"), item.get("blockHash"), item.get("blockTime")
            if confirmations > 0:
                if (isinstance(height, bool) or not isinstance(height, int) or height <= 0
                        or not isinstance(block_hash, str) or re.fullmatch(r"[0-9a-fA-F]{64}", block_hash) is None
                        or isinstance(block_time, bool) or not isinstance(block_time, int) or block_time <= 0):
                    raise ProviderTransportError("INVALID_PROVIDER_DATA", "confirmed Bitcoin transaction lacks a valid block reference")
                finality = "CONFIRMED"
            elif confirmations == 0:
                height, block_hash, block_time, finality = None, None, None, "PENDING"
            else:
                finality = "ORPHANED"
            records.append(BitcoinAddressTransaction(txid, confirmations, height, block_hash, block_time, finality, item))
        cursor = page + 1 if page < total_pages else None
        return ProviderDataPage("alchemy", "bitcoin-mainnet", address, tuple(records),
                                cursor, returned_page, total_pages)

    @_capture_provider_page_receipts
    def fetch_ethereum_asset_transfers(self, contract_addresses=None,
                                       from_block: Optional[int] = None,
                                       to_block: Optional[int] = None,
                                       from_address: Optional[str] = None,
                                       to_address: Optional[str] = None,
                                       categories=("erc20",), page_key: Optional[str] = None,
                                       max_count: int = 1000) -> ProviderDataPage:
        if (isinstance(from_block, bool) or not isinstance(from_block, int) or from_block < 0
                or isinstance(to_block, bool) or not isinstance(to_block, int) or to_block < from_block):
            raise ValueError("Ethereum transfer query requires a fixed non-negative block range")
        allowed_categories = {"external", "internal", "erc20"}
        categories = tuple(categories)
        if not categories or any(category not in allowed_categories for category in categories):
            raise ValueError("Ethereum transfer categories are invalid")
        contracts = tuple(contract_addresses or ())
        if any(not _is_evm_address(address) for address in contracts):
            raise ValueError("Ethereum contract addresses must be exact EVM addresses")
        if from_address is not None and not _is_evm_address(from_address):
            raise ValueError("from_address must be an exact EVM address")
        if to_address is not None and not _is_evm_address(to_address):
            raise ValueError("to_address must be an exact EVM address")
        if not contracts and from_address is None and to_address is None:
            raise ValueError("Ethereum transfer query must be scoped by a contract or monitored address")
        if any(category in {"external", "internal"} for category in categories) and from_address is None and to_address is None:
            raise ValueError("native/internal Ethereum transfer categories require a monitored from/to address")
        if any(category in {"erc20", "erc721", "erc1155"} for category in categories) and not contracts:
            raise ValueError("token transfer query requires exact contract_addresses")
        if isinstance(max_count, bool) or not isinstance(max_count, int) or not 1 <= max_count <= 1000:
            raise ValueError("max_count must be between 1 and 1000")
        if page_key is not None and (not isinstance(page_key, str) or not page_key.strip()):
            raise ValueError("page_key must be a non-empty opaque string")
        chain_id = self._call("ethereum-mainnet", "eth_chainId")
        if not isinstance(chain_id, str) or chain_id.lower() != "0x1":
            raise ProviderTransportError("NETWORK_ID_MISMATCH", "Alchemy endpoint returned the wrong Ethereum mainnet chain ID")
        finalized_block = self._call("ethereum-mainnet", "eth_getBlockByNumber", ["finalized", False])
        if not isinstance(finalized_block, dict) or not isinstance(finalized_block.get("hash"), str):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Ethereum finalized block response is invalid")
        finalized_height = self._hex_int(finalized_block.get("number"), "finalized block number")
        if to_block > finalized_height:
            raise ProviderTransportError("BLOCK_RANGE_NOT_FINALIZED", "Ethereum transfer query extends beyond the finalized block")
        params = {
            "fromBlock": hex(from_block), "toBlock": hex(to_block),
            "category": list(categories), "excludeZeroValue": True,
            "withMetadata": True, "maxCount": hex(max_count),
        }
        if contracts:
            params["contractAddresses"] = list(contracts)
        if from_address is not None:
            params["fromAddress"] = from_address
        if to_address is not None:
            params["toAddress"] = to_address
        if page_key is not None:
            params["pageKey"] = page_key
        result = self._call("ethereum-mainnet", "alchemy_getAssetTransfers", [params])
        if not isinstance(result, dict) or not isinstance(result.get("transfers"), list):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy Ethereum transfer page has an invalid shape")
        if len(result["transfers"]) > max_count:
            raise ProviderTransportError("PAGE_LIMIT_EXCEEDED", "Alchemy returned more transfers than the requested max_count")
        records = []
        for transfer in result["transfers"]:
            if (not isinstance(transfer, dict)
                    or not isinstance(transfer.get("hash"), str)
                    or re.fullmatch(r"0x[0-9a-fA-F]{64}", transfer["hash"]) is None
                    or not isinstance(transfer.get("category"), str)
                    or transfer["category"] not in categories
                    or not _is_evm_address(transfer.get("from"))
                    or not _is_evm_address(transfer.get("to"))):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy returned a malformed Ethereum transfer record")
            block_number = _parse_hex_quantity(transfer.get("blockNum"), "transfer block number")
            if not from_block <= block_number <= to_block:
                raise ProviderTransportError("TRANSFER_BLOCK_OUT_OF_RANGE", "Alchemy returned a transfer outside the requested block range")
            raw_contract = transfer.get("rawContract")
            if not isinstance(raw_contract, dict):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy transfer is missing raw-contract amount metadata")
            raw_value = raw_contract.get("value")
            if not isinstance(raw_value, str) or re.fullmatch(r"0x[0-9a-fA-F]+", raw_value) is None:
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy transfer raw amount is invalid")
            raw_decimals = raw_contract.get("decimal")
            decimals = _parse_hex_quantity(raw_decimals, "transfer decimals")
            if decimals > 36:
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy transfer decimals exceed the supported range")
            contract = raw_contract.get("address")
            if transfer["category"] == "erc20":
                if not _is_evm_address(contract) or contract.lower() not in {item.lower() for item in contracts}:
                    raise ProviderTransportError("TRANSFER_CONTRACT_MISMATCH", "Alchemy returned a token transfer outside the requested contract mapping")
            elif contract is not None and not _is_evm_address(contract):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy native transfer contract reference is malformed")
            metadata = transfer.get("metadata")
            block_timestamp = metadata.get("blockTimestamp") if isinstance(metadata, dict) else None
            if block_timestamp is not None and not isinstance(block_timestamp, str):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy transfer block timestamp is invalid")
            asset_label = transfer.get("asset")
            if asset_label is not None and not isinstance(asset_label, str):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy transfer asset label is invalid")
            records.append(EthereumAssetTransfer(
                block_number, transfer["hash"], transfer["from"], transfer["to"],
                transfer["category"], str(int(raw_value, 16)), decimals,
                contract, asset_label, block_timestamp, transfer,
            ))
        cursor = result.get("pageKey")
        if cursor == "":
            cursor = None
        if cursor is not None and not isinstance(cursor, str):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy transfer page cursor is invalid")
        return ProviderDataPage("alchemy", "ethereum-mainnet", ",".join(contracts) or from_address or to_address,
                                tuple(records), cursor, from_block=from_block, to_block=to_block,
                                finalized_height=finalized_height,
                                finality_reference="eth_getBlockByNumber:finalized")

    def fetch_ethereum_finalized_height(self) -> int:
        """Return Ethereum mainnet's execution-layer finalized block height."""
        chain_id = self._call("ethereum-mainnet", "eth_chainId")
        if not isinstance(chain_id, str) or chain_id.lower() != "0x1":
            raise ProviderTransportError("NETWORK_ID_MISMATCH", "Alchemy endpoint returned the wrong Ethereum mainnet chain ID")
        header = self._call("ethereum-mainnet", "eth_getBlockByNumber", ["finalized", False])
        if not isinstance(header, dict):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Ethereum finalized block response is invalid")
        height = self._hex_int(header.get("number"), "Ethereum finalized block number")
        if not isinstance(header.get("hash"), str) or re.fullmatch(r"0x[0-9a-fA-F]{64}", header["hash"]) is None:
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Ethereum finalized block hash is invalid")
        return height

    def fetch_ethereum_block_header(self, block_number: int) -> dict:
        """Fetch one exact Ethereum execution-layer block header by height."""
        if isinstance(block_number, bool) or not isinstance(block_number, int) or block_number < 0:
            raise ValueError("block_number must be a non-negative integer")
        header = self._call("ethereum-mainnet", "eth_getBlockByNumber", [hex(block_number), False])
        if not isinstance(header, dict):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Ethereum block header response is invalid")
        returned_number = self._hex_int(header.get("number"), "Ethereum block number")
        timestamp = self._hex_int(header.get("timestamp"), "Ethereum block timestamp")
        if timestamp > MAX_DATETIME_UNIX_TIMESTAMP:
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Ethereum block timestamp exceeds the supported UTC datetime range")
        block_hash = header.get("hash")
        parent_hash = header.get("parentHash")
        transactions = header.get("transactions")
        if (returned_number != block_number or not isinstance(block_hash, str)
                or re.fullmatch(r"0x[0-9a-fA-F]{64}", block_hash) is None
                or not isinstance(parent_hash, str)
                or re.fullmatch(r"0x[0-9a-fA-F]{64}", parent_hash) is None
                or not isinstance(transactions, list)
                or any(not isinstance(item, str) or re.fullmatch(r"0x[0-9a-fA-F]{64}", item) is None
                       for item in transactions)
                or len({item.lower() for item in transactions}) != len(transactions)):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Ethereum canonical block header identity or transaction hash list is invalid")
        return {
            "number": returned_number, "hash": block_hash.lower(),
            "parent_hash": parent_hash.lower(), "timestamp": timestamp,
            "transaction_hashes": tuple(item.lower() for item in transactions),
        }

    @_capture_provider_page_receipts
    def fetch_ethereum_erc20_transfer_logs(self, contract_address: str,
                                           from_block: int, to_block: int) -> ProviderDataPage:
        """Fetch a bounded mapped-contract ERC-20 Transfer log range on Ethereum."""
        if not _is_evm_address(contract_address):
            raise ValueError("Ethereum token contract must be an exact EVM address")
        if (isinstance(from_block, bool) or not isinstance(from_block, int) or from_block < 0
                or isinstance(to_block, bool) or not isinstance(to_block, int) or to_block < from_block):
            raise ValueError("Ethereum log query requires a fixed non-negative block range")
        # Keep requests conservatively bounded to ten blocks, matching the
        # existing free-tier BNB path; do not infer a larger plan entitlement.
        if to_block - from_block + 1 > 10:
            raise ValueError("Ethereum eth_getLogs request is limited to at most 10 blocks")
        chain_id = self._call("ethereum-mainnet", "eth_chainId")
        if not isinstance(chain_id, str) or chain_id.lower() != "0x1":
            raise ProviderTransportError("NETWORK_ID_MISMATCH", "Alchemy endpoint returned the wrong Ethereum mainnet chain ID")
        finalized_header = self._call("ethereum-mainnet", "eth_getBlockByNumber", ["finalized", False])
        if not isinstance(finalized_header, dict) or not isinstance(finalized_header.get("hash"), str):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Ethereum finalized header response is invalid")
        finalized_height = self._hex_int(finalized_header.get("number"), "Ethereum finalized block number")
        if re.fullmatch(r"0x[0-9a-fA-F]{64}", finalized_header["hash"]) is None:
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Ethereum finalized header hash is invalid")
        if to_block > finalized_height:
            raise ProviderTransportError("BLOCK_RANGE_NOT_FINALIZED", "Ethereum log query extends beyond the finalized block")
        logs = self._call("ethereum-mainnet", "eth_getLogs", [{
            "fromBlock": hex(from_block), "toBlock": hex(to_block),
            "address": contract_address, "topics": [TRANSFER_EVENT_TOPIC],
        }])
        if not isinstance(logs, list):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy Ethereum eth_getLogs response must be an array")
        records = tuple(self._decode_evm_transfer_log(
            "ethereum-mainnet", contract_address, item, from_block, to_block
        ) for item in logs)
        return ProviderDataPage(
            "alchemy", "ethereum-mainnet", contract_address, records,
            from_block=from_block, to_block=to_block,
            finalized_height=finalized_height,
            finality_reference="eth_getBlockByNumber:finalized",
        )

    def fetch_bnb_finalized_height(self) -> int:
        """Return the BNB finalized height after checking the endpoint chain ID."""
        chain_id = self._call("bnb-smart-chain-mainnet", "eth_chainId")
        if not isinstance(chain_id, str) or chain_id.lower() != "0x38":
            raise ProviderTransportError("NETWORK_ID_MISMATCH", "Alchemy endpoint returned the wrong BNB Smart Chain ID")
        header = self._call("bnb-smart-chain-mainnet", "eth_getFinalizedHeader", [-3])
        if not isinstance(header, dict):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "BNB finalized header response is invalid")
        height = self._hex_int(header.get("number"), "BNB finalized block number")
        if not isinstance(header.get("hash"), str) or re.fullmatch(r"0x[0-9a-fA-F]{64}", header["hash"]) is None:
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "BNB finalized header hash is invalid")
        return height

    def fetch_bnb_block_header(self, block_number: int) -> dict:
        """Fetch one independently addressable canonical BNB block header."""
        if isinstance(block_number, bool) or not isinstance(block_number, int) or block_number < 0:
            raise ValueError("block_number must be a non-negative integer")
        header = self._call("bnb-smart-chain-mainnet", "eth_getBlockByNumber", [hex(block_number), False])
        if not isinstance(header, dict):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "BNB block header response is invalid")
        returned_number = self._hex_int(header.get("number"), "BNB block number")
        timestamp = self._hex_int(header.get("timestamp"), "BNB block timestamp")
        if timestamp > MAX_DATETIME_UNIX_TIMESTAMP:
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "BNB block timestamp exceeds the supported UTC datetime range")
        block_hash = header.get("hash")
        parent_hash = header.get("parentHash")
        transactions = header.get("transactions")
        if (returned_number != block_number or not isinstance(block_hash, str)
                or re.fullmatch(r"0x[0-9a-fA-F]{64}", block_hash) is None
                or not isinstance(parent_hash, str)
                or re.fullmatch(r"0x[0-9a-fA-F]{64}", parent_hash) is None
                or not isinstance(transactions, list)
                or any(not isinstance(item, str) or re.fullmatch(r"0x[0-9a-fA-F]{64}", item) is None
                       for item in transactions)
                or len({item.lower() for item in transactions}) != len(transactions)):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "BNB canonical block header identity or transaction hash list is invalid")
        return {
            "number": returned_number, "hash": block_hash.lower(),
            "parent_hash": parent_hash.lower(), "timestamp": timestamp,
            "transaction_hashes": tuple(item.lower() for item in transactions),
        }

    @_capture_provider_page_receipts
    def fetch_bnb_erc20_transfer_logs(self, contract_address: str, from_block: int,
                                     to_block: int) -> ProviderDataPage:
        if not _is_evm_address(contract_address):
            raise ValueError("BNB token contract must be an exact EVM address")
        if (isinstance(from_block, bool) or not isinstance(from_block, int) or from_block < 0
                or isinstance(to_block, bool) or not isinstance(to_block, int) or to_block < from_block):
            raise ValueError("BNB log query requires a fixed non-negative block range")
        if to_block - from_block + 1 > 10:
            raise ValueError("Alchemy Free BNB eth_getLogs supports at most 10 blocks per query")
        chain_id = self._call("bnb-smart-chain-mainnet", "eth_chainId")
        if not isinstance(chain_id, str) or chain_id.lower() != "0x38":
            raise ProviderTransportError("NETWORK_ID_MISMATCH", "Alchemy endpoint returned the wrong BNB Smart Chain ID")
        finalized_header = self._call("bnb-smart-chain-mainnet", "eth_getFinalizedHeader", [-3])
        if (not isinstance(finalized_header, dict)
                or not isinstance(finalized_header.get("hash"), str)
                or re.fullmatch(r"0x[0-9a-fA-F]{64}", finalized_header["hash"]) is None):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "BNB finalized header response is invalid")
        finalized_height = self._hex_int(finalized_header.get("number"), "BNB finalized block number")
        if to_block > finalized_height:
            raise ProviderTransportError("BLOCK_RANGE_NOT_FINALIZED", "BNB transfer query extends beyond the finalized block")
        logs = self._call("bnb-smart-chain-mainnet", "eth_getLogs", [{
            "fromBlock": hex(from_block), "toBlock": hex(to_block),
            "address": contract_address, "topics": [TRANSFER_EVENT_TOPIC],
        }])
        if not isinstance(logs, list):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy BNB eth_getLogs response must be an array")
        events = tuple(self._decode_bnb_transfer_log(contract_address, item, from_block, to_block) for item in logs)
        return ProviderDataPage("alchemy", "bnb-smart-chain-mainnet", contract_address,
                                events, from_block=from_block, to_block=to_block,
                                finalized_height=finalized_height,
                                finality_reference="eth_getFinalizedHeader:verifiedValidatorNum=-3")

    @staticmethod
    def _decode_bnb_transfer_log(contract_address: str, log: dict,
                                 from_block: int, to_block: int) -> EvmTokenTransferLog:
        return AlchemyReadOnlyAdapter._decode_evm_transfer_log(
            "bnb-smart-chain-mainnet", contract_address, log, from_block, to_block
        )

    @staticmethod
    def _decode_evm_transfer_log(network_id: str, contract_address: str, log: dict,
                                 from_block: int, to_block: int) -> EvmTokenTransferLog:
        label = "Ethereum" if network_id == "ethereum-mainnet" else "BNB"
        log_address = log.get("address") if isinstance(log, dict) else None
        if not isinstance(log_address, str) or log_address.lower() != contract_address.lower():
            raise ProviderTransportError("CONTRACT_SCOPE_MISMATCH", f"{label} log does not belong to the requested token contract")
        topics = log.get("topics")
        if (not isinstance(topics, list) or len(topics) != 3
                or any(not isinstance(topic, str) or re.fullmatch(r"0x[0-9a-fA-F]{64}", topic) is None for topic in topics)
                or topics[0].lower() != TRANSFER_EVENT_TOPIC
                or topics[1][2:26] != "0" * 24 or topics[2][2:26] != "0" * 24):
            raise ProviderTransportError("INVALID_TRANSFER_LOG", f"{label} log is not a standard ERC-20 Transfer event")
        data = log.get("data")
        if not isinstance(data, str) or re.fullmatch(r"0x[0-9a-fA-F]{64}", data) is None:
            raise ProviderTransportError("INVALID_TRANSFER_LOG", f"{label} Transfer event amount must be one uint256 word")
        block_number = _parse_hex_quantity(log.get("blockNumber"), "log block number")
        log_index = _parse_hex_quantity(log.get("logIndex"), "log index")
        transaction_index = _parse_hex_quantity(log.get("transactionIndex"), "log transaction index")
        block_hash, tx_hash = log.get("blockHash"), log.get("transactionHash")
        if (not isinstance(block_hash, str) or re.fullmatch(r"0x[0-9a-fA-F]{64}", block_hash) is None
                or not isinstance(tx_hash, str) or re.fullmatch(r"0x[0-9a-fA-F]{64}", tx_hash) is None
                or not from_block <= block_number <= to_block):
            raise ProviderTransportError("INVALID_TRANSFER_LOG", f"{label} Transfer event block/transaction references are invalid")
        removed = log.get("removed")
        if not isinstance(removed, bool):
            raise ProviderTransportError("INVALID_TRANSFER_LOG", f"{label} log removed flag must be present and boolean")
        return EvmTokenTransferLog(
            network_id, contract_address,
            "0x" + topics[1][-40:], "0x" + topics[2][-40:],
            str(int(data, 16)), block_number, block_hash, tx_hash, log_index, removed,
            transaction_index,
        )

    @_capture_provider_page_receipts
    def fetch_solana_address_transactions(self, address: str,
                                          pagination_token: Optional[str] = None,
                                          limit: int = 100,
                                          slot_start: Optional[int] = None,
                                          slot_end: Optional[int] = None) -> ProviderDataPage:
        if not _is_base58_pubkey(address):
            raise ValueError("Solana account must be a valid base58 public key")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("Solana full transaction page limit must be between 1 and 100")
        if pagination_token is not None and (not isinstance(pagination_token, str) or not pagination_token.strip()):
            raise ValueError("Solana pagination_token must be a non-empty opaque string")
        if (slot_start is None) != (slot_end is None):
            raise ValueError("Solana fixed slot queries require both slot_start and slot_end")
        if slot_start is not None and (
            isinstance(slot_start, bool) or not isinstance(slot_start, int)
            or not 0 <= slot_start <= SOLANA_MAX_PERSISTABLE_SLOT
            or isinstance(slot_end, bool) or not isinstance(slot_end, int)
            or not slot_start <= slot_end <= SOLANA_MAX_PERSISTABLE_SLOT
        ):
            raise ValueError("Solana slot range must be a fixed non-negative inclusive range")
        genesis = self._call("solana-mainnet", "getGenesisHash")
        if genesis != SOLANA_MAINNET_GENESIS_HASH:
            raise ProviderTransportError("NETWORK_ID_MISMATCH", "Alchemy endpoint returned the wrong Solana genesis hash")
        config = {
            "transactionDetails": "full", "sortOrder": "desc", "limit": limit,
            "commitment": "finalized", "encoding": "json",
            "maxSupportedTransactionVersion": 1,
            "filters": {"status": "succeeded", "tokenAccounts": "balanceChanged"},
        }
        if pagination_token is not None:
            config["paginationToken"] = pagination_token
        if slot_start is not None:
            config["filters"]["slot"] = {"gte": slot_start, "lte": slot_end}
        result = self._call("solana-mainnet", "getTransactionsForAddress", [address, config])
        if not isinstance(result, dict):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy Solana transaction page has an invalid shape")
        raw_records = result.get("transactions", result.get("data"))
        if not isinstance(raw_records, list) or any(not isinstance(item, dict) for item in raw_records):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy Solana transaction records are invalid")
        if len(raw_records) > limit:
            raise ProviderTransportError("PAGE_LIMIT_EXCEEDED", "Alchemy returned more Solana transactions than the requested limit")
        records = []
        for item in raw_records:
            signature = item.get("signature")
            if signature is None and isinstance(item.get("transaction"), dict):
                signatures = item["transaction"].get("signatures")
                signature = signatures[0] if isinstance(signatures, list) and signatures else None
            slot, block_time = item.get("slot"), item.get("blockTime")
            transaction_index = item.get("transactionIndex")
            if (not _is_base58_signature(signature)
                    or isinstance(slot, bool) or not isinstance(slot, int)
                    or not 1 <= slot <= SOLANA_MAX_PERSISTABLE_SLOT
                    or (transaction_index is not None and (
                        isinstance(transaction_index, bool) or not isinstance(transaction_index, int)
                        or transaction_index < 0))
                    or (slot_start is not None and not slot_start <= slot <= slot_end)
                    or (slot_start is not None and transaction_index is None)
                    or not isinstance(item.get("transaction"), dict)
                    or not isinstance(item.get("meta"), dict)
                    or (block_time is not None and (
                        isinstance(block_time, bool) or not isinstance(block_time, int)
                        or not 0 < block_time <= MAX_DATETIME_UNIX_TIMESTAMP))):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy Solana transaction lacks a valid signature, slot, transaction metadata or block time")
            records.append(SolanaAddressTransaction(
                signature, slot, block_time, item, transaction_index))
        cursor = result.get("paginationToken")
        if cursor == "":
            cursor = None
        if cursor is not None and not isinstance(cursor, str):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Alchemy Solana pagination token is invalid")
        return ProviderDataPage("alchemy", "solana-mainnet", address, tuple(records), cursor,
                                finality_reference="commitment=finalized")

    def fetch_solana_finalized_slot(self) -> int:
        """Return the Solana mainnet finalized slot after genesis verification."""
        genesis = self._call("solana-mainnet", "getGenesisHash")
        if genesis != SOLANA_MAINNET_GENESIS_HASH:
            raise ProviderTransportError("NETWORK_ID_MISMATCH", "Alchemy endpoint returned the wrong Solana genesis hash")
        slot = self._call("solana-mainnet", "getSlot", [{"commitment": "finalized"}])
        if (isinstance(slot, bool) or not isinstance(slot, int)
                or not 1 <= slot <= SOLANA_MAX_PERSISTABLE_SLOT):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Solana finalized slot is invalid")
        return slot

    def fetch_solana_produced_slots(self, start_slot: int, end_slot: int) -> tuple[int, ...]:
        """Return only produced block slots; skipped slots are not fake blocks."""
        if (isinstance(start_slot, bool) or not isinstance(start_slot, int)
                or not 0 <= start_slot <= SOLANA_MAX_PERSISTABLE_SLOT
                or isinstance(end_slot, bool) or not isinstance(end_slot, int)
                or not start_slot <= end_slot <= SOLANA_MAX_PERSISTABLE_SLOT):
            raise ValueError("Solana produced-slot range must be fixed and non-negative")
        slots = self._call("solana-mainnet", "getBlocks", [
            start_slot, end_slot, {"commitment": "finalized"},
        ])
        if (not isinstance(slots, list)
                or any(isinstance(slot, bool) or not isinstance(slot, int)
                       or not 0 <= slot <= SOLANA_MAX_PERSISTABLE_SLOT
                       or not start_slot <= slot <= end_slot for slot in slots)
                or slots != sorted(set(slots))):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Solana getBlocks returned malformed or unordered produced slots")
        return tuple(slots)

    def fetch_solana_block_header(self, slot: int) -> Optional[dict]:
        """Fetch finalized block identity/time; None means the slot has no block."""
        if (isinstance(slot, bool) or not isinstance(slot, int)
                or not 0 <= slot <= SOLANA_MAX_PERSISTABLE_SLOT):
            raise ValueError("Solana slot must be a non-negative UInt64 integer")
        block = self._call("solana-mainnet", "getBlock", [
            slot, {"commitment": "finalized", "transactionDetails": "signatures",
                   "rewards": False, "maxSupportedTransactionVersion": 1},
        ])
        if block is None:
            return None
        parent_slot = block.get("parentSlot") if isinstance(block, dict) else None
        previous_block_hash = block.get("previousBlockhash") if isinstance(block, dict) else None
        signatures = block.get("signatures") if isinstance(block, dict) else None
        if (not isinstance(block, dict)
                or not isinstance(signatures, list)
                or any(not _is_base58_signature(signature) for signature in signatures)
                or len(set(signatures)) != len(signatures)
                or not isinstance(block.get("blockhash"), str)
                or not _is_base58_pubkey(block.get("blockhash"))
                or not isinstance(previous_block_hash, str)
                or not _is_base58_pubkey(previous_block_hash)
                or isinstance(parent_slot, bool) or not isinstance(parent_slot, int)
                or not 0 <= parent_slot <= SOLANA_MAX_PERSISTABLE_SLOT or parent_slot >= slot
                or (block.get("blockTime") is not None and (
                    isinstance(block.get("blockTime"), bool)
                    or not isinstance(block.get("blockTime"), int)
                    or not 0 < block["blockTime"] <= MAX_DATETIME_UNIX_TIMESTAMP))):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Solana finalized block header or parent linkage is malformed")
        return {
            "number": slot, "hash": block["blockhash"],
            "timestamp": block["blockTime"],
            "parent_slot": parent_slot,
            "previous_block_hash": previous_block_hash,
            "transaction_signatures": tuple(signatures),
            "finality_reference": "commitment=finalized",
        }

    def probe(self, network_id: str) -> ProviderHealthResult:
        observed_at = datetime.now(timezone.utc).isoformat()
        if network_id == "bitcoin-mainnet":
            height = self._call(network_id, "getblockcount")
            if isinstance(height, bool) or not isinstance(height, int) or height <= 0:
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin block height is invalid")
            block_hash = self._call(network_id, "getblockhash", [height])
            header = self._call(network_id, "getblockheader", [block_hash, True])
            if not isinstance(header, dict) or header.get("height") != height or header.get("hash") != block_hash:
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin block header does not match requested tip")
            confirmations = header.get("confirmations")
            if isinstance(confirmations, bool) or not isinstance(confirmations, int) or confirmations < 0:
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin confirmation count is invalid")
            block_time = header.get("time")
            if (isinstance(block_time, bool) or not isinstance(block_time, int)
                    or not 0 < block_time <= BITCOIN_MAX_BLOCK_TIMESTAMP):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin block time is outside the protocol UInt32 range")
            return ProviderHealthResult(
                "alchemy", network_id, "AVAILABLE", observed_at, height, block_hash,
                datetime.fromtimestamp(block_time, timezone.utc).isoformat(),
                finality="CONFIRMED" if confirmations > 0 else "UNVERIFIED",
                finality_reference=f"confirmations={confirmations}",
                reason_code="BITCOIN_CHAIN_TIP_READ_ONLY",
            )
        if network_id in {"ethereum-mainnet", "bnb-smart-chain-mainnet"}:
            expected_chain_id = "0x1" if network_id == "ethereum-mainnet" else "0x38"
            actual_chain_id = self._call(network_id, "eth_chainId")
            if not isinstance(actual_chain_id, str) or actual_chain_id.lower() != expected_chain_id:
                raise ProviderTransportError("NETWORK_ID_MISMATCH", "Alchemy endpoint returned the wrong EVM chain ID")
            if network_id == "ethereum-mainnet":
                block = self._call(network_id, "eth_getBlockByNumber", ["finalized", False])
                finality_reference = "eth_getBlockByNumber:finalized"
            else:
                block = self._call(network_id, "eth_getFinalizedHeader", [-3])
                finality_reference = "eth_getFinalizedHeader:verifiedValidatorNum=-3"
            if not isinstance(block, dict) or not isinstance(block.get("hash"), str):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "finalized EVM block response is invalid")
            height = self._hex_int(block.get("number"), "block number")
            block_timestamp = self._hex_int(block.get("timestamp"), "block timestamp")
            if block_timestamp > MAX_DATETIME_UNIX_TIMESTAMP:
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "finalized EVM block timestamp exceeds the supported UTC datetime range")
            return ProviderHealthResult(
                "alchemy", network_id, "AVAILABLE", observed_at, height, block["hash"],
                datetime.fromtimestamp(block_timestamp, timezone.utc).isoformat(),
                finality="FINALIZED", finality_reference=finality_reference,
                reason_code="EVM_FINALIZED_HEAD_READ_ONLY",
            )
        if network_id == "solana-mainnet":
            genesis_hash = self._call(network_id, "getGenesisHash")
            if genesis_hash != SOLANA_MAINNET_GENESIS_HASH:
                raise ProviderTransportError("NETWORK_ID_MISMATCH", "Alchemy endpoint returned the wrong Solana genesis hash")
            slot = self._call(network_id, "getSlot", [{"commitment": "finalized"}])
            if (isinstance(slot, bool) or not isinstance(slot, int)
                    or not 1 <= slot <= SOLANA_MAX_PERSISTABLE_SLOT):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Solana finalized slot is invalid")
            return ProviderHealthResult(
                "alchemy", network_id, "AVAILABLE", observed_at, slot,
                finality="FINALIZED", finality_reference="commitment=finalized",
                reason_code="SOLANA_FINALIZED_SLOT_READ_ONLY",
            )
        raise ValueError("network is not supported by the Alchemy adapter")


class ChainstackXrplReadOnlyAdapter:
    """Read-only XRPL mainnet adapter for a Chainstack Global Node."""
    provider_id = "chainstack"
    approved_host = "xrpl-mainnet.core.chainstack.com"
    endpoint_error = "Chainstack XRPL mainnet endpoint must match the approved HTTPS host/path profile"

    def __init__(self, endpoint: str, timeout_seconds: int = 10,
                 transport_factory: Optional[Callable[[str, int], ReadOnlyJsonRpcTransport]] = None,
                 max_response_bytes: Optional[int] = None, *, request_limiter=None,
                 request_bucket_id: Optional[str] = None,
                 requests_per_second: Optional[float] = None,
                 burst_requests: Optional[int] = None,
                 request_config_fingerprint: Optional[str] = None,
                 request_budget_callback: Optional[Callable[[], None]] = None,
                 evidence_store=None):
        parsed = urlparse(endpoint)
        expected_host = self.approved_host
        try:
            port = parsed.port
        except ValueError:
            raise ValueError("Chainstack XRPL endpoint authority is invalid") from None
        valid_path = (
            re.fullmatch(r"/[A-Za-z0-9_-]{1,256}", parsed.path) is not None
            if self.provider_id == "chainstack" else parsed.path in {"", "/"}
        )
        if (parsed.scheme != "https" or parsed.hostname != expected_host
                or parsed.netloc not in {expected_host, f"{expected_host}:443"}
                or port not in (None, 443) or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment
                or not valid_path):
            raise ValueError(self.endpoint_error)
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be a positive integer")
        self._endpoint = endpoint
        self._endpoint_profile_sha256 = _endpoint_profile_sha256(endpoint)
        if evidence_store is not None and not callable(getattr(evidence_store, "store", None)):
            raise ValueError("encrypted evidence store must provide store()")
        self._evidence_store = evidence_store
        self._timeout_seconds = timeout_seconds
        if transport_factory is None and (
            isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int)
            or max_response_bytes <= 0
        ):
            raise ValueError("max_response_bytes must be an explicit positive integer")
        self._transport_factory = transport_factory or (
            lambda url, timeout: ReadOnlyJsonRpcTransport(
                url, timeout, request_style="xrpl", max_response_bytes=max_response_bytes,
            )
        )
        self._request_limiter = request_limiter
        self._request_bucket_id = request_bucket_id
        self._requests_per_second = requests_per_second
        self._burst_requests = burst_requests
        self._request_config_fingerprint = request_config_fingerprint
        self.request_budget_callback = request_budget_callback
        if request_budget_callback is not None and not callable(request_budget_callback):
            raise ValueError("request_budget_callback must be callable")
        if request_limiter is not None:
            if (not isinstance(request_bucket_id, str) or not request_bucket_id.strip()
                    or isinstance(requests_per_second, bool)
                    or not isinstance(requests_per_second, (int, float))
                    or not math.isfinite(requests_per_second) or requests_per_second <= 0
                    or isinstance(burst_requests, bool) or not isinstance(burst_requests, int)
                    or burst_requests < 1
                    or not isinstance(request_config_fingerprint, str)
                    or re.fullmatch(r"[a-f0-9]{64}", request_config_fingerprint) is None):
                raise ValueError("explicit XRPL request-rate bucket, rate, burst and fingerprint are required")

    def _reserve_request(self) -> None:
        if self.request_budget_callback is not None:
            self.request_budget_callback()
        if self._request_limiter is None:
            return
        from .onchain_provider_request_rate import ProviderRequestRateUnavailable
        decision = self._request_limiter.reserve(
            self._request_bucket_id, self._requests_per_second, self._burst_requests,
            config_fingerprint=self._request_config_fingerprint,
        )
        if not decision.granted:
            raise ProviderRequestRateUnavailable(decision.wait_seconds)

    @classmethod
    def from_env(cls, environ=os.environ, *, request_limiter=None,
                 request_bucket_id=None, requests_per_second=None,
                 burst_requests=None, request_config_fingerprint=None,
                 request_budget_callback=None, evidence_store=None):
        endpoint = environ.get("CHAINSTACK_XRPL_ENDPOINT", "")
        if not endpoint:
            raise ValueError("CHAINSTACK_XRPL_ENDPOINT is not configured")
        max_response_bytes = _max_provider_response_bytes_from_env(environ)
        return cls(
            endpoint, max_response_bytes=max_response_bytes,
            request_limiter=request_limiter, request_bucket_id=request_bucket_id,
            requests_per_second=requests_per_second, burst_requests=burst_requests,
            request_config_fingerprint=request_config_fingerprint,
            request_budget_callback=request_budget_callback,
            evidence_store=evidence_store,
        )

    @_capture_provider_page_receipts
    def fetch_account_transactions(self, account: str,
                                   ledger_index_min: int, ledger_index_max: int,
                                   marker=None, limit: int = 200) -> ProviderDataPage:
        if not is_valid_xrpl_classic_address(account):
            raise ValueError("XRPL account must be a checksum-valid classic mainnet address")
        if (isinstance(ledger_index_min, bool) or not isinstance(ledger_index_min, int) or ledger_index_min < 0
                or isinstance(ledger_index_max, bool) or not isinstance(ledger_index_max, int)
                or ledger_index_max < ledger_index_min or ledger_index_max > 0xFFFFFFFF):
            raise ValueError("XRPL account_tx requires a fixed UInt32 ledger range")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("XRPL account_tx limit must be between 1 and 1000")
        if marker is not None:
            try:
                json.dumps(marker, allow_nan=False)
            except (TypeError, ValueError):
                raise ValueError("XRPL marker must be a JSON-compatible opaque cursor") from None
        self._reserve_request()
        transport = self._transport_factory(self._endpoint, self._timeout_seconds)
        params = {
            "account": account, "ledger_index_min": ledger_index_min,
            "ledger_index_max": ledger_index_max, "limit": limit,
            "forward": False, "binary": False, "api_version": 2,
        }
        if marker is not None:
            params["marker"] = marker
        _configure_encrypted_evidence_capture(
            transport, self._evidence_store, provider=self.provider_id,
            network_id="xrpl-mainnet", method="account_tx", scope="account-transactions",
            parameters=params,
        )
        result = transport.call("account_tx", [params])
        collector = _ACTIVE_PAGE_RECEIPTS.get()
        attestation = getattr(transport, "last_response_attestation", None)
        if collector is not None and (_ACTIVE_PROVIDER_RUN.get() or (
                isinstance(attestation, dict)
                and attestation.get("endpoint_profile_sha256") is not None
        )):
            if not isinstance(attestation, dict):
                raise ProviderTransportError(
                    "MISSING_RESPONSE_ATTESTATION",
                    "XRPL account_tx response has no transport receipt attestation",
                )
            expected_endpoint_profile = self._endpoint_profile_sha256
            if attestation.get("endpoint_profile_sha256") != expected_endpoint_profile:
                raise ProviderTransportError(
                    "ENDPOINT_PROFILE_MISMATCH",
                    "provider response attestation does not match the approved endpoint profile",
                )
            collector.append(ProviderResponseReceipt(
                sequence=len(collector) + 1, provider=self.provider_id, network_id="xrpl-mainnet",
                method="account_tx", request_sha256=attestation.get("request_sha256"),
                response_sha256=attestation.get("response_sha256"),
                endpoint_profile_sha256=attestation.get("endpoint_profile_sha256"),
                tls_peer_certificate_sha256=attestation.get("tls_peer_certificate_sha256"),
                response_bytes=attestation.get("response_bytes"),
                http_status=attestation.get("http_status"),
                received_at=attestation.get("received_at"),
                **_encrypted_evidence_receipt_kwargs(transport),
            ))
        if not isinstance(result, dict) or result.get("validated") is not True:
            raise ProviderTransportError("UNVALIDATED_XRPL_PAGE", "XRPL account_tx page is not marked validated")
        if result.get("account") != account:
            raise ProviderTransportError("ADDRESS_SCOPE_MISMATCH", "XRPL provider returned a different account scope")
        raw_records = result.get("transactions")
        if not isinstance(raw_records, list):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "XRPL account_tx transaction list is invalid")
        if len(raw_records) > limit:
            raise ProviderTransportError("PAGE_LIMIT_EXCEEDED", "XRPL returned more transactions than the requested limit")
        records = []
        for item in raw_records:
            if not isinstance(item, dict) or item.get("validated") is not True:
                raise ProviderTransportError("UNVALIDATED_XRPL_TRANSACTION", "XRPL account_tx contains a transaction without validated-ledger proof")
            tx_hash, ledger_index = item.get("hash"), item.get("ledger_index")
            transaction, metadata = item.get("tx_json"), item.get("meta")
            ledger_hash = item.get("ledger_hash")
            if (not isinstance(tx_hash, str) or re.fullmatch(r"[0-9a-fA-F]{64}", tx_hash) is None
                    or isinstance(ledger_index, bool) or not isinstance(ledger_index, int)
                    or not ledger_index_min <= ledger_index <= ledger_index_max
                    or not isinstance(ledger_hash, str)
                    or re.fullmatch(r"[0-9a-fA-F]{64}", ledger_hash) is None
                    or not isinstance(transaction, dict) or not isinstance(metadata, dict)):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "XRPL transaction identity, ledger hash or metadata is malformed")
            close_time = item.get("close_time_iso")
            if close_time is not None and not isinstance(close_time, str):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "XRPL close_time_iso must be a string")
            records.append(XrplAccountTransaction(tx_hash, ledger_index, close_time, transaction, metadata, item))
        returned_min, returned_max = result.get("ledger_index_min"), result.get("ledger_index_max")
        if (isinstance(returned_min, bool) or not isinstance(returned_min, int)
                or not 0 <= returned_min <= 0xFFFFFFFF
                or isinstance(returned_max, bool) or not isinstance(returned_max, int)
                or not 0 <= returned_max <= 0xFFFFFFFF
                or returned_min > ledger_index_min or returned_max < ledger_index_max):
            raise ProviderTransportError("XRPL_LEDGER_RANGE_INCOMPLETE", "XRPL provider did not cover the requested fixed ledger range")
        cursor = result.get("marker")
        if cursor is not None:
            try:
                json.dumps(cursor, allow_nan=False)
            except (TypeError, ValueError):
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "XRPL pagination marker is not JSON-compatible") from None
        return ProviderDataPage(self.provider_id, "xrpl-mainnet", account, tuple(records), cursor,
                                from_block=ledger_index_min, to_block=ledger_index_max,
                                finality_reference="validated=true")

    def fetch_ledger_header(self, ledger_index: int) -> dict:
        """Fetch one exact validated ledger header for canonical hash/time proof."""
        if (isinstance(ledger_index, bool) or not isinstance(ledger_index, int)
                or not 1 <= ledger_index <= 0xFFFFFFFF):
            raise ValueError("XRPL ledger index must be a positive UInt32 integer")
        self._reserve_request()
        transport = self._transport_factory(self._endpoint, self._timeout_seconds)
        ledger_params = {
            "ledger_index": ledger_index, "transactions": False, "expand": False,
        }
        _configure_encrypted_evidence_capture(
            transport, self._evidence_store, provider=self.provider_id,
            network_id="xrpl-mainnet", method="ledger", scope="canonical-ledger-header",
            parameters=ledger_params,
        )
        result = transport.call("ledger", [ledger_params])
        collector = _ACTIVE_PAGE_RECEIPTS.get()
        if collector is not None:
            attestation = getattr(transport, "last_response_attestation", None)
            if not isinstance(attestation, dict):
                raise ProviderTransportError(
                    "MISSING_RESPONSE_ATTESTATION",
                    "XRPL ledger-header response has no transport receipt attestation",
                )
            if attestation.get("endpoint_profile_sha256") != self._endpoint_profile_sha256:
                raise ProviderTransportError(
                    "ENDPOINT_PROFILE_MISMATCH",
                    "XRPL ledger-header response does not match the approved endpoint profile",
                )
            collector.append(ProviderResponseReceipt(
                sequence=len(collector) + 1, provider=self.provider_id,
                network_id="xrpl-mainnet", method="ledger",
                request_sha256=attestation.get("request_sha256"),
                response_sha256=attestation.get("response_sha256"),
                endpoint_profile_sha256=attestation.get("endpoint_profile_sha256"),
                tls_peer_certificate_sha256=attestation.get("tls_peer_certificate_sha256"),
                response_bytes=attestation.get("response_bytes"),
                http_status=attestation.get("http_status"),
                received_at=attestation.get("received_at"),
                **_encrypted_evidence_receipt_kwargs(transport),
            ))
        if not isinstance(result, dict) or result.get("validated") is not True:
            raise ProviderTransportError("UNVALIDATED_XRPL_LEDGER", "XRPL ledger header is not validated")
        ledger = result.get("ledger")
        if not isinstance(ledger, dict):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "XRPL ledger response is missing its ledger object")
        returned_index = result.get("ledger_index")
        nested_index = ledger.get("ledger_index")
        returned_hash = result.get("ledger_hash")
        ledger_hash = ledger.get("ledger_hash")
        parent_hash = ledger.get("parent_hash")
        close_time = ledger.get("close_time")
        if (isinstance(returned_index, bool) or not isinstance(returned_index, int)
                or returned_index != ledger_index
                or isinstance(nested_index, bool) or not isinstance(nested_index, int)
                or nested_index != ledger_index
                or not isinstance(returned_hash, str)
                or re.fullmatch(r"[0-9a-fA-F]{64}", returned_hash) is None
                or not isinstance(ledger_hash, str)
                or re.fullmatch(r"[0-9a-fA-F]{64}", ledger_hash) is None
                or returned_hash.lower() != ledger_hash.lower()
                or not isinstance(parent_hash, str)
                or re.fullmatch(r"[0-9a-fA-F]{64}", parent_hash) is None
                or isinstance(close_time, bool) or not isinstance(close_time, int)
                or not 0 <= close_time <= 0xFFFFFFFF):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "XRPL outer/nested ledger identity, parent hash or close time is malformed or inconsistent")
        # XRPL close_time is seconds since 2000-01-01T00:00:00Z.
        timestamp = close_time + 946684800
        return {
            "number": ledger_index, "hash": ledger_hash.lower(),
            "parent_hash": parent_hash.lower(), "timestamp": timestamp,
            "finality_reference": "validated=true",
        }

    def probe(self) -> ProviderHealthResult:
        self._reserve_request()
        transport = self._transport_factory(self._endpoint, self._timeout_seconds)
        _configure_encrypted_evidence_capture(
            transport, self._evidence_store, provider=self.provider_id,
            network_id="xrpl-mainnet", method="server_info", scope="validated-ledger-health",
            parameters={},
        )
        response = transport.call("server_info", [{}])
        collector = _ACTIVE_PAGE_RECEIPTS.get()
        if collector is not None:
            attestation = getattr(transport, "last_response_attestation", None)
            if not isinstance(attestation, dict):
                raise ProviderTransportError(
                    "MISSING_RESPONSE_ATTESTATION",
                    "XRPL server_info response has no transport receipt attestation",
                )
            if attestation.get("endpoint_profile_sha256") != self._endpoint_profile_sha256:
                raise ProviderTransportError(
                    "ENDPOINT_PROFILE_MISMATCH",
                    "XRPL server_info response does not match the approved endpoint profile",
                )
            collector.append(ProviderResponseReceipt(
                sequence=len(collector) + 1, provider=self.provider_id,
                network_id="xrpl-mainnet", method="server_info",
                request_sha256=attestation.get("request_sha256"),
                response_sha256=attestation.get("response_sha256"),
                endpoint_profile_sha256=attestation.get("endpoint_profile_sha256"),
                tls_peer_certificate_sha256=attestation.get("tls_peer_certificate_sha256"),
                response_bytes=attestation.get("response_bytes"),
                http_status=attestation.get("http_status"),
                received_at=attestation.get("received_at"),
                **_encrypted_evidence_receipt_kwargs(transport),
            ))
        info = response.get("info") if isinstance(response, dict) else None
        ledger = info.get("validated_ledger") if isinstance(info, dict) else None
        if not isinstance(ledger, dict):
            raise ProviderTransportError("XRPL_VALIDATED_LEDGER_UNAVAILABLE", "XRPL provider did not return a validated XRPL ledger")
        height, block_hash, age = ledger.get("seq"), ledger.get("hash"), ledger.get("age")
        history_range = info.get("complete_ledgers")
        if not isinstance(history_range, str) or not history_range.strip() or history_range == "empty":
            raise ProviderTransportError("XRPL_HISTORY_WINDOW_UNAVAILABLE", "XRPL provider did not report an available XRPL ledger-history window")
        if (isinstance(height, bool) or not isinstance(height, int)
                or not 1 <= height <= 0xFFFFFFFF
                or not isinstance(block_hash, str) or not block_hash
                or isinstance(age, bool) or not isinstance(age, (int, float)) or age < 0):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Chainstack validated-ledger metadata is invalid")
        return ProviderHealthResult(
            self.provider_id, "xrpl-mainnet", "AVAILABLE", datetime.now(timezone.utc).isoformat(),
            height, block_hash, head_age_seconds=int(age), history_range=history_range,
            finality="FINALIZED", finality_reference="validated_ledger=true",
            reason_code="XRPL_VALIDATED_LEDGER_READ_ONLY",
        )


class XrplClusterReadOnlyAdapter(ChainstackXrplReadOnlyAdapter):
    """Opt-in XRPL public-cluster adapter with distinct provider lineage."""
    provider_id = "xrplcluster"
    approved_host = "xrplcluster.com"
    endpoint_error = "XRPL public-cluster endpoint must match the approved HTTPS origin"

    def __init__(self, endpoint: str, timeout_seconds: int = 10,
                 transport_factory: Optional[Callable[[str, int], ReadOnlyJsonRpcTransport]] = None,
                 max_response_bytes: Optional[int] = None, *, request_limiter=None,
                 request_bucket_id: Optional[str] = None,
                 requests_per_second: Optional[float] = None,
                 burst_requests: Optional[int] = None,
                 request_config_fingerprint: Optional[str] = None,
                 request_budget_callback: Optional[Callable[[], None]] = None,
                 evidence_store=None):
        parsed = urlparse(endpoint)
        try:
            port = parsed.port
        except ValueError:
            raise ValueError(self.endpoint_error) from None
        if (parsed.scheme != "https" or parsed.hostname != self.approved_host
                or parsed.netloc not in {self.approved_host, f"{self.approved_host}:443"}
                or port not in (None, 443) or parsed.username is not None
                or parsed.password is not None or parsed.path not in {"", "/"}
                or parsed.query or parsed.fragment):
            raise ValueError(self.endpoint_error)
        super().__init__(
            endpoint, timeout_seconds, transport_factory, max_response_bytes,
            request_limiter=request_limiter, request_bucket_id=request_bucket_id,
            requests_per_second=requests_per_second, burst_requests=burst_requests,
            request_config_fingerprint=request_config_fingerprint,
            request_budget_callback=request_budget_callback,
            evidence_store=evidence_store,
        )
    @classmethod
    def from_env(cls, environ=os.environ, *, request_limiter=None,
                 request_bucket_id=None, requests_per_second=None,
                 burst_requests=None, request_config_fingerprint=None,
                 request_budget_callback=None, evidence_store=None):
        endpoint = environ.get("XRPL_PUBLIC_ENDPOINT", "")
        if not endpoint:
            raise ValueError("XRPL_PUBLIC_ENDPOINT is not configured")
        max_response_bytes = _max_provider_response_bytes_from_env(environ)
        return cls(
            endpoint, max_response_bytes=max_response_bytes,
            request_limiter=request_limiter, request_bucket_id=request_bucket_id,
            requests_per_second=requests_per_second, burst_requests=burst_requests,
            request_config_fingerprint=request_config_fingerprint,
            request_budget_callback=request_budget_callback,
            evidence_store=evidence_store,
        )


def xrpl_read_only_adapter_from_env(environ=os.environ, *, request_limiter=None,
                                    request_bucket_id=None, requests_per_second=None,
                                    burst_requests=None, request_config_fingerprint=None,
                                    request_budget_callback=None, evidence_store=None):
    """Build the explicitly selected XRPL adapter; never auto-fallback providers."""
    provider = str(environ.get("XRPL_PROVIDER", "chainstack")).strip().lower() or "chainstack"
    quota = dict(
        request_limiter=request_limiter, request_bucket_id=request_bucket_id,
        requests_per_second=requests_per_second, burst_requests=burst_requests,
        request_config_fingerprint=request_config_fingerprint,
        request_budget_callback=request_budget_callback,
        evidence_store=evidence_store,
    )
    if provider == "chainstack":
        return ChainstackXrplReadOnlyAdapter.from_env(environ, **quota)
    if provider == "xrplcluster":
        return XrplClusterReadOnlyAdapter.from_env(environ, **quota)
    raise ValueError("XRPL_PROVIDER must be either chainstack or xrplcluster")
