"""Provider-neutral encrypted evidence and isolated manifest-signing boundaries.

This module deliberately contains no cloud credentials, private signing key,
filesystem fallback, or production transport. Deployments inject a KMS-backed
key provider, immutable object-store client, and authenticated IPC signer client.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Protocol

from cryptography.exceptions import InvalidTag, InvalidSignature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


MAX_PROVIDER_EVIDENCE_BYTES = 8 * 1024 * 1024
MAX_MANIFEST_REQUEST_IDENTITY_BYTES = 16 * 1024
MAX_MANIFEST_LOCATOR_BYTES = 8 * 1024
MAX_EVENT_MANIFEST_BYTES = 256 * 1024
_SECRET_FIELD_NAMES = {"api_key", "apikey", "authorization", "credential", "credentials", "password", "secret", "secret_key", "client_secret", "access_token", "auth_token", "api_token", "bearer_token"}
_ENVELOPE_MAGIC = b"M9EV2"
_LEGACY_ENVELOPE_MAGIC = b"M9EV1"
_SIGNING_DOMAIN = b"MODULE9-EVENT-DERIVATION-MANIFEST-SHA256\x00V1\x00"


def build_event_derivation_manifest(
    event, *, parser_id: str, parser_version: str, mapping_record,
    field_names_by_group: dict,
    receipt_bindings_by_group: dict,
) -> "EventDerivationManifest":
    """Build the current provider-derived field groups from exact receipt bindings.

    Mapping-record and local derivation-context provenance remain separate gates;
    this builder does not claim those fields came from provider responses. It
    never chooses a page receipt heuristically. Callers must map each
    field group to the exact captured provider receipt and record locator that
    produced it; missing, cross-network, unencrypted, or mismatched evidence is
    rejected before a manifest can be signed.
    """
    from dataclasses import is_dataclass

    groups = ("EVENT_PAYLOAD", "CANONICAL_HEADER", "FINALITY", "TRANSACTION_IDENTITY")
    if not is_dataclass(event):
        raise ValueError("event derivation requires a typed normalized event dataclass")
    if not is_dataclass(mapping_record) and not isinstance(mapping_record, dict):
        raise ValueError("event derivation requires the exact typed persisted asset mapping record")
    mapping_payload = dict(mapping_record) if isinstance(mapping_record, dict) else asdict(mapping_record)
    mapping_reference = MappingRecordReference.from_mapping(mapping_payload)
    event_projection = asdict(event)
    if (mapping_reference.mapping_id != event.mapping_id
            or mapping_reference.asset_id != event.asset_id
            or mapping_reference.network_id != event.network_id
            or mapping_payload.get("decimals") != event.decimals):
        raise ValueError("asset mapping record identity or decimals do not match the normalized event")
    if mapping_payload.get("network_family") == "EVM":
        contract = mapping_payload.get("contract_address")
        if (not isinstance(contract, str)
                or event.scope != f"contract:{contract.lower()}"):
            raise ValueError("EVM mapping contract does not match the normalized event ingestion scope")
    if (not isinstance(field_names_by_group, dict)
            or not isinstance(receipt_bindings_by_group, dict)
            or set(field_names_by_group) != set(groups)
            or set(receipt_bindings_by_group) != set(groups)):
        raise ValueError("event derivation requires explicit field and receipt bindings for every field group")
    required_fields = {
        # Decimal precision and asset/mapping identity originate from the
        # approved mapping record, not from the raw Transfer log response.
        "EVENT_PAYLOAD": {"to_address", "amount_raw"},
        "CANONICAL_HEADER": {"block_number", "block_hash", "block_time"},
        "FINALITY": {"finality_snapshot"},
        "TRANSACTION_IDENTITY": {"event_id", "transaction_hash"},
    }
    if not ("from_address" in event_projection or "from_addresses" in event_projection):
        raise ValueError("normalized event has no source address field for payload provenance")
    references_by_id = {}
    dependencies = []
    solana_header_transaction_index = None
    solana_address_transaction_index = None
    snapshot = event_projection.get("finality_snapshot")
    if not isinstance(snapshot, dict) or not snapshot:
        raise ValueError("normalized event lacks a typed finality snapshot")
    for group in groups:
        fields = field_names_by_group[group]
        bindings = receipt_bindings_by_group[group]
        if (not isinstance(fields, (tuple, list)) or not fields
                or any(not isinstance(name, str) or name not in event_projection for name in fields)
                or not required_fields[group].issubset(set(fields))
                or (group == "EVENT_PAYLOAD"
                    and not {"from_address", "from_addresses"}.intersection(fields))
                or (group == "TRANSACTION_IDENTITY" and event.event_index is not None
                    and "event_index" not in fields)
                or not isinstance(bindings, (tuple, list)) or not bindings):
            raise ValueError("event field dependency group is incomplete or has no exact provider receipt binding")
        reference_ids = []
        for binding in bindings:
            if not isinstance(binding, (tuple, list)) or len(binding) != 2:
                raise ValueError("event receipt binding must be an exact (receipt, record_locator) pair")
            receipt, locator = binding
            reference = ProviderResponseReference.from_receipt(
                receipt, record_locator=locator,
            )
            if (reference.request.provider, reference.request.network_id) != (
                event.provider, event.network_id,
            ):
                raise ValueError("event derivation receipt belongs to another provider or network")
            selector = reference.record_locator["selector"]
            if group == "EVENT_PAYLOAD":
                if reference.record_locator != event_record_locator(event):
                    raise ValueError("event payload receipt locator does not select this exact normalized event")
                if event.network_id == "xrpl-mainnet":
                    parameters = reference.request.parameters
                    account = event.scope.split(":mapping:", 1)[0].removeprefix("account:")
                    if (reference.request.method != "account_tx"
                            or parameters.get("account") != account
                            or isinstance(parameters.get("ledger_index_min"), bool)
                            or not isinstance(parameters.get("ledger_index_min"), int)
                            or isinstance(parameters.get("ledger_index_max"), bool)
                            or not isinstance(parameters.get("ledger_index_max"), int)
                            or not parameters["ledger_index_min"] <= event.block_number <= parameters["ledger_index_max"]
                            or parameters.get("forward") is not False
                            or parameters.get("binary") is not False
                            or parameters.get("api_version") != 2):
                        raise ValueError("XRPL Payment event is not bound to its exact validated account_tx range")
                elif event.network_id == "bitcoin-mainnet":
                    parameters = reference.request.parameters
                    if (reference.request.method != "GET api/v2/tx"
                            or parameters.get("txid", "").lower() != event.transaction_hash.lower()
                            or parameters.get("query") != {"spending": "false"}):
                        raise ValueError("Bitcoin transaction-output evidence is not bound to this exact tx detail request")
                elif event.network_id == "solana-mainnet":
                    parameters = reference.request.parameters.get("rpc_params")
                    address = event.scope.split(":mapping:", 1)[0].removeprefix("address:")
                    config = parameters[1] if isinstance(parameters, list) and len(parameters) == 2 else None
                    slot_filter = config.get("filters", {}).get("slot") if isinstance(config, dict) else None
                    if (reference.request.method != "getTransactionsForAddress"
                            or not isinstance(parameters, list) or len(parameters) != 2
                            or parameters[0] != address or not isinstance(config, dict)
                            or config.get("transactionDetails") != "full"
                            or config.get("commitment") != "finalized"
                            or config.get("encoding") != "json"
                            or config.get("maxSupportedTransactionVersion") != 1
                            or config.get("filters", {}).get("status") != "succeeded"
                            or config.get("filters", {}).get("tokenAccounts") != "balanceChanged"
                            or not isinstance(slot_filter, dict)
                            or isinstance(slot_filter.get("gte"), bool)
                            or not isinstance(slot_filter.get("gte"), int)
                            or isinstance(slot_filter.get("lte"), bool)
                            or not isinstance(slot_filter.get("lte"), int)
                            or slot_filter["gte"] > event.block_number
                            or slot_filter["lte"] < event.block_number
                            or f"mint={mapping_payload.get('contract_address')};" not in event.provenance):
                        raise ValueError("Solana instruction event is not bound to the exact finalized address/mint transaction query")
                elif event.network_id in {"ethereum-mainnet", "bnb-smart-chain-mainnet"}:
                    parameters = reference.request.parameters.get("rpc_params")
                    log_filter = parameters[0] if isinstance(parameters, list) and len(parameters) == 1 else None
                    if (reference.request.method != "eth_getLogs" or not isinstance(log_filter, dict)
                            or str(log_filter.get("address", "")).lower() != mapping_payload.get("contract_address", "").lower()
                            or log_filter.get("topics") != ["0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"]
                            or not isinstance(log_filter.get("fromBlock"), str)
                            or not isinstance(log_filter.get("toBlock"), str)
                            or not log_filter["fromBlock"].startswith("0x")
                            or not log_filter["toBlock"].startswith("0x")
                            or int(log_filter["fromBlock"], 16) > event.block_number
                            or int(log_filter["toBlock"], 16) < event.block_number):
                        raise ValueError("EVM transfer event is not bound to the exact Transfer-topic contract/range query")
            elif group == "CANONICAL_HEADER":
                if event.network_id == "bitcoin-mainnet":
                    params = reference.request.parameters.get("rpc_params")
                    expected_kind = (
                        "bitcoin_block_hash" if reference.request.method == "getblockhash"
                        else "bitcoin_block_header" if reference.request.method == "getblockheader"
                        else None
                    )
                    request_matches = (
                        params == [event.block_number]
                        if reference.request.method == "getblockhash"
                        else isinstance(params, list) and len(params) == 2
                        and str(params[0]).lower() == event.block_hash.lower() and params[1] is True
                        if reference.request.method == "getblockheader"
                        else False
                    )
                    if (reference.record_locator.get("kind") != expected_kind
                            or not request_matches
                            or selector.get("height") != event.block_number
                            or selector.get("block_hash") != event.block_hash):
                        raise ValueError("Bitcoin canonical header receipt locator does not match this event block")
                elif event.network_id == "xrpl-mainnet":
                    parameters = reference.request.parameters
                    close_time = selector.get("close_time")
                    parent_hash = selector.get("parent_hash")
                    try:
                        event_time = datetime.fromisoformat(event.block_time.replace("Z", "+00:00"))
                    except (AttributeError, ValueError):
                        raise ValueError("XRPL event block time is malformed for ledger-header binding") from None
                    if (event_time.tzinfo is None or event_time.utcoffset() is None
                            or isinstance(close_time, bool) or not isinstance(close_time, int)
                            or not isinstance(parent_hash, str)
                            or re.fullmatch(r"[0-9a-f]{64}", parent_hash) is None
                            or reference.request.method != "ledger"
                            or parameters != {"ledger_index": event.block_number,
                                              "transactions": False, "expand": False}
                            or reference.record_locator.get("kind") != "xrpl_validated_ledger_header"
                            or selector.get("ledger_index") != event.block_number
                            or selector.get("ledger_hash", "").lower() != event.block_hash.lower()
                            or selector.get("validated") is not True
                            or close_time + 946684800 != int(event_time.timestamp())):
                        raise ValueError("XRPL validated ledger-header receipt does not match this event ledger")
                elif event.network_id == "solana-mainnet":
                    params = reference.request.parameters.get("rpc_params")
                    if reference.request.method == "getBlocks":
                        if (reference.record_locator.get("kind") != "solana_produced_slots_range"
                                or not isinstance(params, list) or len(params) != 3
                                or params[0] != selector.get("start_slot")
                                or params[1] != selector.get("end_slot")
                                or params[2] != {"commitment": "finalized"}
                                or selector.get("produced_slot") != event.block_number
                                or not selector.get("start_slot") <= event.block_number <= selector.get("end_slot")):
                            raise ValueError("Solana produced-slot receipt does not bind this event's exact slot")
                    elif reference.request.method == "getBlock":
                        config = {
                            "commitment": "finalized", "transactionDetails": "signatures",
                            "rewards": False, "maxSupportedTransactionVersion": 1,
                        }
                        if (reference.record_locator.get("kind") != "solana_block_header"
                                or params != [event.block_number, config]
                                or selector.get("slot") != event.block_number
                                or selector.get("block_hash") != event.block_hash
                                or selector.get("signature") != event.transaction_hash
                                or isinstance(selector.get("transaction_index"), bool)
                                or not isinstance(selector.get("transaction_index"), int)
                                or selector["transaction_index"] < 0):
                            raise ValueError("Solana canonical block header receipt does not bind the event transaction position")
                        solana_header_transaction_index = selector["transaction_index"]
                    else:
                        raise ValueError("Solana canonical header dependency uses an unsupported provider method")
                elif (reference.request.method != "eth_getBlockByNumber"
                        or reference.request.parameters.get("rpc_params") != [hex(event.block_number), False]
                        or selector.get("block_number") != event.block_number
                        or selector.get("block_hash") != event.block_hash):
                    raise ValueError("canonical header receipt locator does not match this event block")
            elif group == "FINALITY":
                if event.network_id == "xrpl-mainnet":
                    parameters = reference.request.parameters
                    head_height = selector.get("validated_head_height")
                    if (reference.request.method != "server_info" or parameters != {}
                            or reference.record_locator.get("kind") != "xrpl_validated_server_head"
                            or snapshot.get("status") != "FINALIZED"
                            or snapshot.get("reference") != "validated=true"
                            or selector.get("network_id") != "xrpl-mainnet"
                            or selector.get("status") != "AVAILABLE"
                            or selector.get("finality") != "FINALIZED"
                            or isinstance(head_height, bool) or not isinstance(head_height, int)
                            or head_height < event.block_number):
                        raise ValueError("XRPL validated server head does not cover this finalized event ledger")
                elif event.network_id == "solana-mainnet":
                    params = reference.request.parameters.get("rpc_params")
                    if (snapshot.get("status") != "FINALIZED"
                            or snapshot.get("reference") != "commitment=finalized"):
                        raise ValueError("Solana event finality snapshot is not finalized commitment")
                    if reference.request.method == "getGenesisHash":
                        from .onchain_providers import SOLANA_MAINNET_GENESIS_HASH
                        if (params != [] or selector.get("network_id") != "solana-mainnet"
                                or selector.get("genesis_hash") != SOLANA_MAINNET_GENESIS_HASH
                                or reference.record_locator.get("kind") != "solana_network_genesis"):
                            raise ValueError("Solana genesis receipt does not prove the approved mainnet network identity")
                    elif reference.request.method == "getSlot":
                        finalized_slot = selector.get("finalized_slot")
                        if (params != [{"commitment": "finalized"}]
                                or selector.get("network_id") != "solana-mainnet"
                                or selector.get("commitment") != "finalized"
                                or isinstance(finalized_slot, bool)
                                or not isinstance(finalized_slot, int)
                                or finalized_slot < event.block_number
                                or reference.record_locator.get("kind") != "solana_finalized_slot"):
                            raise ValueError("Solana finalized-slot receipt does not cover this event slot")
                    else:
                        raise ValueError("Solana finality dependency uses an unsupported provider method")
                elif event.network_id == "bitcoin-mainnet":
                    match = re.fullmatch(r"confirmations-policy:min=(\d+)", snapshot.get("reference", ""))
                    minimum = selector.get("minimum_confirmations")
                    tip_height = selector.get("tip_height")
                    if (reference.request.method != "getblockcount"
                            or reference.request.parameters.get("rpc_params") != []
                            or selector.get("network_id") != event.network_id
                            or selector.get("status") != "CONFIRMED"
                            or snapshot.get("status") != "CONFIRMED"
                            or match is None or isinstance(minimum, bool)
                            or not isinstance(minimum, int) or minimum != int(match.group(1))
                            or isinstance(tip_height, bool) or not isinstance(tip_height, int)
                            or tip_height - event.block_number + 1 < minimum):
                        raise ValueError("Bitcoin confirmation tip does not satisfy this event's minimum confirmation policy")
                else:
                    finalized_height = selector.get("finalized_height")
                    expected_finality_request = (
                        ("eth_getBlockByNumber", ["finalized", False])
                        if event.network_id == "ethereum-mainnet"
                        else ("eth_getFinalizedHeader", [-3])
                    )
                    if ((reference.request.method, reference.request.parameters.get("rpc_params")) != expected_finality_request
                            or selector.get("network_id") != event.network_id
                            or selector.get("status") != snapshot.get("status")
                            or selector.get("reference") != snapshot.get("reference")
                            or isinstance(finalized_height, bool)
                            or not isinstance(finalized_height, int)
                            or finalized_height < event.block_number):
                        raise ValueError("finality receipt locator does not match this event finality snapshot or finalized height")
            elif group == "TRANSACTION_IDENTITY":
                if event.network_id == "xrpl-mainnet":
                    parameters = reference.request.parameters
                    account = event.scope.split(":mapping:", 1)[0].removeprefix("account:")
                    transaction_index = selector.get("transaction_index")
                    if (reference.request.method != "account_tx"
                            or reference.record_locator.get("kind") != "xrpl_account_history_transaction"
                            or parameters.get("account") != account
                            or selector.get("account") != account
                            or selector.get("transaction_hash") != event.transaction_hash
                            or selector.get("ledger_index") != event.block_number
                            or selector.get("validated") is not True
                            or (event.event_index is not None and transaction_index != event.event_index)
                            or (event.event_index is None and transaction_index is not None)):
                        raise ValueError("XRPL account-history transaction identity does not match this exact validated event")
                elif event.network_id == "solana-mainnet":
                    params = reference.request.parameters.get("rpc_params")
                    address = event.scope.split(":mapping:", 1)[0].removeprefix("address:")
                    config = params[1] if isinstance(params, list) and len(params) == 2 else None
                    slot_filter = config.get("filters", {}).get("slot") if isinstance(config, dict) else None
                    if (reference.request.method != "getTransactionsForAddress"
                            or reference.record_locator.get("kind") != "solana_address_history_transaction"
                            or not isinstance(params, list) or len(params) != 2
                            or params[0] != address or not isinstance(slot_filter, dict)
                            or selector.get("address") != address
                            or selector.get("signature") != event.transaction_hash
                            or selector.get("slot") != event.block_number
                            or isinstance(selector.get("transaction_index"), bool)
                            or not isinstance(selector.get("transaction_index"), int)
                            or selector["transaction_index"] < 0
                            or selector["slot"] != event.block_number
                            or slot_filter.get("gte") > event.block_number
                            or slot_filter.get("lte") < event.block_number):
                        raise ValueError("Solana address-history transaction identity does not match this exact event")
                    solana_address_transaction_index = selector["transaction_index"]
                elif event.network_id == "bitcoin-mainnet":
                    match = re.fullmatch(r"confirmations-policy:min=(\d+)", snapshot.get("reference", ""))
                    confirmations = selector.get("confirmations")
                    address = event.scope.removeprefix("address:")
                    request_parameters = reference.request.parameters
                    query = request_parameters.get("query")
                    if (reference.request.method != "GET api/v2/address"
                            or request_parameters.get("address") != address
                            or not isinstance(query, dict) or query.get("details") != "txs"
                            or reference.record_locator.get("kind") != "bitcoin_address_history_transaction"
                            or selector.get("address") != address
                            or selector.get("txid") != event.transaction_hash
                            or selector.get("block_height") != event.block_number
                            or selector.get("block_hash") != event.block_hash
                            or match is None or isinstance(confirmations, bool)
                            or not isinstance(confirmations, int)
                            or confirmations < int(match.group(1))):
                        raise ValueError("Bitcoin address-history identity does not match this confirmed transaction output")
                elif (reference.request.method != "eth_getBlockByNumber"
                        or reference.request.parameters.get("rpc_params") != [hex(event.block_number), False]
                        or selector.get("transaction_hash") != event.transaction_hash
                        or selector.get("block_number") != event.block_number
                        or selector.get("block_hash") != event.block_hash
                        or (event.event_index is not None
                            and selector.get("event_index") != event.event_index)):
                    raise ValueError("transaction identity receipt locator does not match this exact event")
            reference_id = reference.reference_id
            references_by_id[reference_id] = reference
            if reference_id not in reference_ids:
                reference_ids.append(reference_id)
        dependencies.append(EventFieldDependency(
            field_group=group, fields=tuple(fields),
            response_reference_ids=tuple(reference_ids),
        ))
    projection_sha256 = hashlib.sha256(_canonical_json(event_projection)).hexdigest()
    dependencies.append(EventFieldDependency(
        field_group="MAPPING_CONTEXT", fields=("mapping_id", "asset_id", "decimals"),
        response_reference_ids=(), mapping_record_sha256=mapping_reference.mapping_record_sha256,
    ))
    return EventDerivationManifest(
        event_id=event.event_id, provider=event.provider, network_id=event.network_id,
        parser_id=parser_id, parser_version=parser_version,
        canonicalization_version=1, event_projection_sha256=projection_sha256,
        response_references=tuple(references_by_id.values()),
        field_dependencies=tuple(dependencies), mapping_record_reference=mapping_reference,
    )


def validate_signed_event_manifest_for_event(
    signed: SignedEventManifest, event, receipts,
) -> EventDerivationManifest:
    """Revalidate a persisted signed manifest against its exact event and page receipts.

    Signature trust is verified separately with ``verify_signed_event_manifest``;
    this function proves the signed payload describes this event and only the
    exact encrypted provider receipts committed with the same page.
    """
    from dataclasses import is_dataclass

    if not isinstance(signed, SignedEventManifest) or not is_dataclass(event):
        raise ValueError("signed event manifest or normalized event type is invalid")
    restored = SignedEventManifest.from_dict(signed.to_dict())
    try:
        manifest = EventDerivationManifest.from_dict(json.loads(restored.payload.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
        raise ValueError("signed event manifest payload is invalid") from None
    projection = asdict(event)
    projection_digest = hashlib.sha256(_canonical_json(projection)).hexdigest()
    if (manifest.event_id != event.event_id or manifest.provider != event.provider
            or manifest.network_id != event.network_id
            or manifest.event_projection_sha256 != projection_digest):
        raise ValueError("signed event manifest does not describe the exact normalized event projection")
    groups = ("EVENT_PAYLOAD", "CANONICAL_HEADER", "FINALITY", "TRANSACTION_IDENTITY", "MAPPING_CONTEXT")
    if (manifest.mapping_record_reference is None
            or len(manifest.field_dependencies) != len(groups)
            or {item.field_group for item in manifest.field_dependencies} != set(groups)):
        raise ValueError("signed event manifest does not contain each required field dependency group exactly once")
    receipt_values = tuple(receipts)
    references = {item.reference_id: item for item in manifest.response_references}
    field_names_by_group = {}
    receipt_bindings_by_group = {}
    for dependency in manifest.field_dependencies:
        if dependency.field_group == "MAPPING_CONTEXT":
            continue
        field_names_by_group[dependency.field_group] = dependency.fields
        bindings = []
        for reference_id in dependency.response_reference_ids:
            reference = references.get(reference_id)
            if reference is None:
                raise ValueError("signed event manifest references an unknown provider response")
            request = reference.request
            matches = [receipt for receipt in receipt_values if (
                getattr(receipt, "provider", None) == request.provider
                and getattr(receipt, "network_id", None) == request.network_id
                and getattr(receipt, "method", None) == request.method
                and getattr(receipt, "request_scope", None) == request.scope
                and getattr(receipt, "endpoint_profile_sha256", None) == request.endpoint_profile_sha256
                and getattr(receipt, "request_sha256", None) == request.transport_request_sha256
                and getattr(receipt, "request_parameters", None) == request.parameters
                and getattr(receipt, "response_sha256", None) == reference.response_sha256
                and getattr(receipt, "response_bytes", None) == reference.response_bytes
                and getattr(receipt, "http_status", None) == reference.http_status
                and getattr(receipt, "received_at", None) == reference.received_at
                and getattr(receipt, "evidence_object_id", None) == reference.evidence_object_id
                and getattr(receipt, "evidence_encryption_key_id", None) == reference.evidence_encryption_key_id
            )]
            def receipt_identity(receipt):
                return _canonical_json({
                    "provider": getattr(receipt, "provider", None),
                    "network_id": getattr(receipt, "network_id", None),
                    "method": getattr(receipt, "method", None),
                    "request_scope": getattr(receipt, "request_scope", None),
                    "endpoint_profile_sha256": getattr(receipt, "endpoint_profile_sha256", None),
                    "request_sha256": getattr(receipt, "request_sha256", None),
                    "response_sha256": getattr(receipt, "response_sha256", None),
                    "response_bytes": getattr(receipt, "response_bytes", None),
                    "http_status": getattr(receipt, "http_status", None),
                    "received_at": getattr(receipt, "received_at", None),
                    "evidence_object_id": getattr(receipt, "evidence_object_id", None),
                    "evidence_encryption_key_id": getattr(receipt, "evidence_encryption_key_id", None),
                    "request_parameters": getattr(receipt, "request_parameters", None),
                })
            distinct_matches = {receipt_identity(item): item for item in matches}
            if len(distinct_matches) != 1:
                raise ValueError("signed event manifest response reference is not uniquely bound to this page's durable receipts")
            bindings.append((next(iter(distinct_matches.values())), reference.record_locator))
        receipt_bindings_by_group[dependency.field_group] = tuple(bindings)
    rebuilt = build_event_derivation_manifest(
        event, parser_id=manifest.parser_id, parser_version=manifest.parser_version,
        mapping_record=manifest.mapping_record_reference.mapping_payload,
        field_names_by_group=field_names_by_group,
        receipt_bindings_by_group=receipt_bindings_by_group,
    )
    if rebuilt.canonical_bytes != manifest.canonical_bytes:
        raise ValueError("signed event manifest differs from rebuilt event-to-receipt provenance")
    return manifest


def validate_event_manifest_page(events, receipts, signed_event_manifests) -> tuple[dict, ...]:
    """Validate one-to-one signed-manifest coverage for an atomic ingestion page."""
    from .onchain_ingestion import NormalizedTransferEvent

    event_values = tuple(
        item if isinstance(item, NormalizedTransferEvent)
        else NormalizedTransferEvent(**item) if isinstance(item, dict)
        else None
        for item in events
    )
    if any(item is None for item in event_values):
        raise ValueError("event manifest page contains an invalid normalized event")
    receipt_values = tuple(receipts)
    signed_values = tuple(signed_event_manifests)
    if not event_values and signed_values:
        raise ValueError("empty ingestion page cannot contain event derivation manifests")
    evidence_flags = [
        (getattr(item, "evidence_object_id", None),
         getattr(item, "evidence_encryption_key_id", None))
        for item in receipt_values
    ]
    if any(bool(object_id) != bool(key_id) for object_id, key_id in evidence_flags):
        raise ValueError("provider receipt contains a partial encrypted evidence reference")
    has_encrypted_evidence = any(object_id and key_id for object_id, key_id in evidence_flags)
    if event_values and has_encrypted_evidence and not signed_values:
        raise ValueError("encrypted provider evidence pages require one signed derivation manifest per event")
    if signed_values and len(signed_values) != len(event_values):
        raise ValueError("signed event derivation manifests must cover every page event exactly once")
    if not signed_values:
        return ()
    if not receipt_values or any(not object_id or not key_id for object_id, key_id in evidence_flags):
        raise ValueError("signed event derivation manifests require fully encrypted provider page receipts")
    manifests = []
    for item in signed_values:
        signed = item if isinstance(item, SignedEventManifest) else SignedEventManifest.from_dict(item)
        manifests.append(signed)
    manifest_by_event = {}
    for signed in manifests:
        manifest = EventDerivationManifest.from_dict(json.loads(signed.payload.decode("utf-8")))
        if manifest.event_id in manifest_by_event:
            raise ValueError("ingestion page contains duplicate event derivation manifest identities")
        manifest_by_event[manifest.event_id] = signed
    if set(manifest_by_event) != {event.event_id for event in event_values}:
        raise ValueError("signed event derivation manifests do not match the exact page event identities")
    persisted = []
    for event in event_values:
        signed = manifest_by_event[event.event_id]
        validate_signed_event_manifest_for_event(signed, event, receipt_values)
        persisted.append(signed.to_dict())
    return tuple(persisted)


def verify_page_event_manifests(material: dict, trusted_public_keys: dict,
                                expected_authority_id: str) -> tuple[EventDerivationManifest, ...]:
    """Verify Ed25519 trust for every event manifest in a durable page payload."""
    if not isinstance(material, dict) or not isinstance(material.get("page_material"), dict):
        raise ValueError("ingestion page material is malformed for event manifest verification")
    values = material["page_material"].get("event_derivation_manifests", ())
    if not values:
        return ()
    if not isinstance(values, (tuple, list)) or not isinstance(trusted_public_keys, dict) or not trusted_public_keys:
        raise ValueError("trusted event manifest public keys are required before page acceptance")
    if not isinstance(expected_authority_id, str) or not expected_authority_id.strip():
        raise ValueError("trusted event manifest authority ID is required before page acceptance")
    verified = []
    event_ids = set()
    for value in values:
        signed = value if isinstance(value, SignedEventManifest) else SignedEventManifest.from_dict(value)
        manifest = verify_signed_event_manifest(
            signed, trusted_public_keys=trusted_public_keys,
            expected_authority_id=expected_authority_id,
        )
        event_id = manifest.get("event_id")
        if not isinstance(event_id, str) or event_id in event_ids:
            raise ValueError("ingestion page contains duplicate or malformed signed event manifest identities")
        event_ids.add(event_id)
        verified.append(EventDerivationManifest.from_dict(manifest))
    events = material["page_material"].get("events", ())
    if not isinstance(events, (tuple, list)) or event_ids != {
        item.get("event_id") for item in events if isinstance(item, dict)
    }:
        raise ValueError("signed event manifest identities do not match the exact page events")
    return tuple(verified)


def event_record_locator(event) -> dict:
    """Return a chain-specific exact source-record selector for one normalized event.

    This is deliberately a selector, not a JSONPath guess: provider response
    adapters differ in envelope shape, while these chain-native identities are
    stable and must resolve to exactly one parsed record.
    """
    required = ("network_id", "provider", "transaction_hash", "event_index", "event_id", "block_number")
    if any(not hasattr(event, field) for field in required):
        raise ValueError("normalized event lacks source-record identity fields")
    network = event.network_id
    provider = event.provider
    tx_hash = event.transaction_hash
    event_id = event.event_id
    index = event.event_index
    height = event.block_number
    if (not isinstance(tx_hash, str) or not tx_hash.strip()
            or not isinstance(event_id, str) or not event_id.strip()
            or isinstance(height, bool) or not isinstance(height, int) or height < 0):
        raise ValueError("normalized event source-record identity is malformed")
    if network == "ethereum-mainnet" or network == "bnb-smart-chain-mainnet":
        if (provider != "alchemy" or re.fullmatch(r"0x[0-9a-f]{64}", tx_hash) is None
                or isinstance(index, bool) or not isinstance(index, int) or index < 0
                or event_id != f"{tx_hash}:{index}"):
            raise ValueError("EVM event does not have an exact transactionHash/logIndex identity")
        return {"kind": "evm_transfer_log", "selector": {
            "transaction_hash": tx_hash, "log_index": index,
        }}
    if network == "bitcoin-mainnet":
        if (provider != "alchemy" or re.fullmatch(r"[0-9a-f]{64}", tx_hash) is None
                or isinstance(index, bool) or not isinstance(index, int) or index < 0
                or event_id != f"{tx_hash}:{index}"):
            raise ValueError("Bitcoin event does not have an exact txid/vout identity")
        return {"kind": "bitcoin_transaction_output", "selector": {
            "txid": tx_hash, "vout": index,
        }}
    if network == "solana-mainnet":
        if (provider != "alchemy" or re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{64,90}", tx_hash) is None
                or index is not None or not event_id.startswith(tx_hash + ":")):
            raise ValueError("Solana event does not have an exact signature/instruction identity")
        path = event_id[len(tx_hash) + 1:]
        if (re.fullmatch(r"outer:(0|[1-9][0-9]*)", path) is None
                and re.fullmatch(r"inner:(0|[1-9][0-9]*):(0|[1-9][0-9]*)", path) is None):
            raise ValueError("Solana event instruction trace locator is ambiguous or unsupported")
        return {"kind": "solana_transaction_instruction", "selector": {
            "signature": tx_hash, "instruction_path": path,
        }}
    if network == "xrpl-mainnet":
        if (provider not in {"chainstack", "xrplcluster"}
                or re.fullmatch(r"[0-9a-f]{64}", tx_hash) is None or event_id != tx_hash
                or (index is not None and (isinstance(index, bool) or not isinstance(index, int) or index < 0))):
            raise ValueError("XRPL event does not have an exact transaction/ledger identity")
        selector = {"transaction_hash": tx_hash, "ledger_index": height}
        if index is not None:
            selector["transaction_index"] = index
        return {"kind": "xrpl_account_transaction", "selector": selector}
    raise ValueError("normalized event network has no approved exact record locator")


class EvidenceKeyProvider(Protocol):
    active_key_id: str

    def get_key(self, key_id: str) -> bytes | None: ...


class ImmutableEvidenceObjectStore(Protocol):
    def put_if_absent(self, object_id: str, payload: bytes) -> bool: ...

    def get(self, object_id: str) -> bytes: ...


class ManifestSigningTransport(Protocol):
    """Authenticated IPC/RPC to a signer process; never a private-key holder here."""

    def sign(self, payload: bytes) -> bytes: ...


@dataclass(frozen=True)
class EncryptedEvidenceReceipt:
    version: int
    object_id: str
    response_sha256: str
    response_bytes: int
    encryption_key_id: str
    algorithm: str = "AES-256-GCM"


@dataclass(frozen=True)
class SignedEventManifest:
    version: int
    key_id: str
    authority_id: str
    payload: bytes
    signature: bytes
    algorithm: str = "Ed25519"

    def to_dict(self) -> dict:
        if (self.version != 1 or self.algorithm != "Ed25519"
                or not isinstance(self.payload, bytes) or not isinstance(self.signature, bytes)
                or len(self.signature) != 64):
            raise ValueError("signed event manifest envelope is invalid")
        return {
            "version": self.version, "key_id": self.key_id,
            "authority_id": self.authority_id, "algorithm": self.algorithm,
            "payload_json": self.payload.decode("utf-8"),
            "signature_hex": self.signature.hex(),
        }

    @classmethod
    def from_dict(cls, value: dict) -> "SignedEventManifest":
        required = {"version", "key_id", "authority_id", "algorithm", "payload_json", "signature_hex"}
        if not isinstance(value, dict) or set(value) != required:
            raise ValueError("signed event manifest envelope fields are incomplete or unsupported")
        if (value["version"] != 1 or value["algorithm"] != "Ed25519"
                or re.fullmatch(r"[A-Za-z0-9._-]{1,128}", value["key_id"] or "") is None
                or re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value["authority_id"] or "") is None
                or not isinstance(value["payload_json"], str)
                or re.fullmatch(r"[a-f0-9]{128}", value["signature_hex"] or "") is None):
            raise ValueError("signed event manifest envelope identity or signature is invalid")
        payload = value["payload_json"].encode("utf-8")
        try:
            manifest = EventDerivationManifest.from_dict(json.loads(payload.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
            raise ValueError("signed event manifest payload is not a complete typed manifest") from None
        if manifest.canonical_bytes != payload:
            raise ValueError("signed event manifest payload is not canonical")
        return cls(
            version=1, key_id=value["key_id"], authority_id=value["authority_id"],
            payload=payload, signature=bytes.fromhex(value["signature_hex"]),
            algorithm="Ed25519",
        )


def _signing_input(payload: bytes, *, key_id: str, authority_id: str) -> bytes:
    if not isinstance(payload, bytes) or not 1 <= len(payload) <= MAX_EVENT_MANIFEST_BYTES:
        raise ValueError("event manifest signing payload is outside the supported canonical byte limit")
    context = _canonical_json({"key_id": key_id, "authority_id": authority_id,
                               "payload_digest_algorithm": "SHA-256"})
    payload_digest = hashlib.sha256(payload).digest()
    return _SIGNING_DOMAIN + context + b"\x00" + payload_digest


def _canonical_json(value: dict) -> bytes:
    if not isinstance(value, dict):
        raise ValueError("manifest or evidence identity must be a JSON object")
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        raise ValueError("manifest or evidence identity is not canonical finite JSON") from None


def _validate_identity(identity: dict) -> bytes:
    required = ("provider", "network_id", "method", "scope", "request_sha256")
    if (not isinstance(identity, dict)
            or any(not isinstance(identity.get(key), str) or not identity[key].strip()
                   for key in required)
            or re.fullmatch(r"[a-f0-9]{64}", identity.get("request_sha256", "")) is None):
        raise ValueError("provider evidence identity is incomplete or malformed")
    canonical = {key: identity[key] for key in required}
    endpoint_profile = identity.get("endpoint_profile_sha256")
    if endpoint_profile is not None:
        if not isinstance(endpoint_profile, str) or re.fullmatch(r"[a-f0-9]{64}", endpoint_profile) is None:
            raise ValueError("provider evidence endpoint profile fingerprint is malformed")
        canonical["endpoint_profile_sha256"] = endpoint_profile
    parameters = identity.get("parameters")
    if parameters is not None:
        if not isinstance(parameters, dict):
            raise ValueError("provider evidence semantic request parameters must be an object")
        _reject_secret_fields(parameters)
        parameters_bytes = _canonical_json(parameters)
        if len(parameters_bytes) > MAX_MANIFEST_REQUEST_IDENTITY_BYTES:
            raise ValueError("provider evidence semantic request parameters exceed the byte limit")
        canonical["parameters"] = json.loads(parameters_bytes.decode("utf-8"))
    return _canonical_json(canonical)


def _reject_secret_fields(value, *, depth: int = 0) -> None:
    if depth > 16:
        raise ValueError("manifest evidence metadata nesting exceeds limit")
    if isinstance(value, dict):
        for key, child in value.items():
            normalized_key = key.lower().replace("-", "_") if isinstance(key, str) else ""
            if not normalized_key or normalized_key in _SECRET_FIELD_NAMES:
                raise ValueError("manifest evidence metadata contains a secret-bearing field")
            _reject_secret_fields(child, depth=depth + 1)
    elif isinstance(value, list):
        for child in value:
            _reject_secret_fields(child, depth=depth + 1)


@dataclass(frozen=True)
class ProviderRequestIdentity:
    provider: str
    network_id: str
    method: str
    scope: str
    endpoint_profile_sha256: str
    transport_request_sha256: str
    parameters: dict
    _parameters_json: str = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if any(not isinstance(value, str) or not value.strip() for value in (
            self.provider, self.network_id, self.method, self.scope,
        )):
            raise ValueError("provider request identity fields are invalid")
        if (re.fullmatch(r"[a-f0-9]{64}", self.endpoint_profile_sha256 or "") is None
                or re.fullmatch(r"[a-f0-9]{64}", self.transport_request_sha256 or "") is None):
            raise ValueError("provider request endpoint or transport digest is invalid")
        if not isinstance(self.parameters, dict):
            raise ValueError("provider request parameters must be an object")
        _reject_secret_fields(self.parameters)
        parameters_json = _canonical_json(self.parameters).decode("utf-8")
        object.__setattr__(self, "_parameters_json", parameters_json)
        if len(_canonical_json(self.to_dict())) > MAX_MANIFEST_REQUEST_IDENTITY_BYTES:
            raise ValueError("provider request identity exceeds the supported byte limit")

    def to_dict(self) -> dict:
        return {
            "provider": self.provider, "network_id": self.network_id,
            "method": self.method, "scope": self.scope,
            "endpoint_profile_sha256": self.endpoint_profile_sha256,
            "transport_request_sha256": self.transport_request_sha256,
            "parameters": json.loads(self._parameters_json),
        }

    @property
    def request_sha256(self) -> str:
        return hashlib.sha256(_canonical_json(self.to_dict())).hexdigest()


@dataclass(frozen=True)
class ProviderResponseReference:
    request: ProviderRequestIdentity
    response_sha256: str
    response_bytes: int
    http_status: int
    received_at: str
    evidence_object_id: str
    evidence_encryption_key_id: str
    record_locator: dict
    _record_locator_json: str = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if not isinstance(self.request, ProviderRequestIdentity):
            raise ValueError("provider response reference request identity is invalid")
        if (re.fullmatch(r"[a-f0-9]{64}", self.response_sha256 or "") is None
                or re.fullmatch(r"[a-f0-9]{64}", self.evidence_object_id or "") is None
                or re.fullmatch(r"[A-Za-z0-9._-]{1,64}", self.evidence_encryption_key_id or "") is None):
            raise ValueError("provider response reference or encrypted evidence identity is invalid")
        if (isinstance(self.response_bytes, bool) or not isinstance(self.response_bytes, int)
                or not 1 <= self.response_bytes <= MAX_PROVIDER_EVIDENCE_BYTES
                or isinstance(self.http_status, bool) or not isinstance(self.http_status, int)
                or not 200 <= self.http_status <= 299):
            raise ValueError("provider response reference metadata is invalid")
        try:
            parsed = datetime.fromisoformat(self.received_at.replace("Z", "+00:00"))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("provider response reference timestamp is invalid") from None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("provider response reference timestamp must be timezone-aware")
        if (not isinstance(self.record_locator, dict)
                or not isinstance(self.record_locator.get("kind"), str)
                or not self.record_locator["kind"].strip()
                or not isinstance(self.record_locator.get("selector"), dict)
                or not self.record_locator["selector"]):
            raise ValueError("provider response record locator is invalid")
        _reject_secret_fields(self.record_locator)
        locator_json = _canonical_json(self.record_locator).decode("utf-8")
        object.__setattr__(self, "_record_locator_json", locator_json)
        if len(locator_json.encode("utf-8")) > MAX_MANIFEST_LOCATOR_BYTES:
            raise ValueError("provider response record locator exceeds the supported byte limit")

    @classmethod
    def from_receipt(cls, receipt, *, record_locator: dict) -> "ProviderResponseReference":
        """Convert a durable provider receipt only when all manifest identity is present."""
        required = (
            "provider", "network_id", "method", "request_scope", "request_sha256",
            "response_sha256", "response_bytes", "http_status", "received_at",
            "endpoint_profile_sha256", "evidence_object_id",
            "evidence_encryption_key_id", "request_parameters",
        )
        if any(not hasattr(receipt, field) for field in required):
            raise ValueError("provider receipt lacks fields required for a typed evidence reference")
        if any(getattr(receipt, field) is None for field in required):
            raise ValueError("provider receipt lacks request scope, semantic parameters or encrypted evidence")
        request = ProviderRequestIdentity(
            provider=receipt.provider, network_id=receipt.network_id, method=receipt.method,
            scope=receipt.request_scope,
            endpoint_profile_sha256=receipt.endpoint_profile_sha256,
            transport_request_sha256=receipt.request_sha256,
            parameters=receipt.request_parameters,
        )
        return cls(
            request=request, response_sha256=receipt.response_sha256,
            response_bytes=receipt.response_bytes, http_status=receipt.http_status,
            received_at=receipt.received_at, evidence_object_id=receipt.evidence_object_id,
            evidence_encryption_key_id=receipt.evidence_encryption_key_id,
            record_locator=record_locator,
        )

    def to_dict(self) -> dict:
        return {
            "request": self.request.to_dict(),
            "response_sha256": self.response_sha256,
            "response_bytes": self.response_bytes,
            "http_status": self.http_status,
            "received_at": self.received_at,
            "evidence_object_id": self.evidence_object_id,
            "evidence_encryption_key_id": self.evidence_encryption_key_id,
            "record_locator": json.loads(self._record_locator_json),
        }

    @property
    def reference_id(self) -> str:
        return hashlib.sha256(
            b"module9-provider-response-reference-v1\x00" + _canonical_json(self.to_dict())
        ).hexdigest()


@dataclass(frozen=True)
class MappingRecordReference:
    mapping_id: str
    asset_id: str
    network_id: str
    mapping_record_sha256: str
    mapping_payload: dict
    source_attestation_status: str = "NOT_ESTABLISHED"
    _mapping_payload_json: str = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if any(not isinstance(value, str) or not value.strip() for value in (
            self.mapping_id, self.asset_id, self.network_id,
        )):
            raise ValueError("mapping record reference identity is incomplete")
        if self.source_attestation_status != "NOT_ESTABLISHED":
            raise ValueError("mapping record source attestation cannot be promoted by event manifest construction")
        if not isinstance(self.mapping_payload, dict):
            raise ValueError("mapping record reference payload must be a typed mapping object")
        _reject_secret_fields(self.mapping_payload)
        payload_bytes = _canonical_json(self.mapping_payload)
        if len(payload_bytes) > MAX_MANIFEST_REQUEST_IDENTITY_BYTES:
            raise ValueError("mapping record reference exceeds the supported byte limit")
        if hashlib.sha256(payload_bytes).hexdigest() != self.mapping_record_sha256:
            raise ValueError("mapping record reference digest does not match its canonical payload")
        if (self.mapping_payload.get("mapping_id"), self.mapping_payload.get("asset_id"),
                self.mapping_payload.get("network_id")) != (self.mapping_id, self.asset_id, self.network_id):
            raise ValueError("mapping record reference identity does not match its canonical payload")
        object.__setattr__(self, "_mapping_payload_json", payload_bytes.decode("utf-8"))

    @classmethod
    def from_mapping(cls, mapping) -> "MappingRecordReference":
        payload = dict(mapping) if isinstance(mapping, dict) else asdict(mapping)
        if set(payload) != {
            "mapping_id", "asset_id", "binance_symbol", "network_id", "network_family",
            "chain_id", "representation", "contract_address", "token_standard", "decimals",
            "mapping_status", "source_type", "source_url", "verified_at", "issuer_address",
            "issued_currency",
        }:
            raise ValueError("mapping record payload fields are incomplete or unsupported")
        digest = hashlib.sha256(_canonical_json(payload)).hexdigest()
        return cls(
            mapping_id=payload["mapping_id"], asset_id=payload["asset_id"],
            network_id=payload["network_id"], mapping_record_sha256=digest,
            mapping_payload=payload,
        )

    def to_dict(self) -> dict:
        return {
            "mapping_id": self.mapping_id, "asset_id": self.asset_id,
            "network_id": self.network_id,
            "mapping_record_sha256": self.mapping_record_sha256,
            "mapping_payload": json.loads(self._mapping_payload_json),
            "source_attestation_status": self.source_attestation_status,
        }


@dataclass(frozen=True)
class EventFieldDependency:
    field_group: str
    fields: tuple[str, ...]
    response_reference_ids: tuple[str, ...]
    mapping_record_sha256: str | None = None

    def __post_init__(self):
        allowed_groups = {"EVENT_PAYLOAD", "CANONICAL_HEADER", "FINALITY", "TRANSACTION_IDENTITY", "MAPPING_CONTEXT"}
        if self.field_group not in allowed_groups:
            raise ValueError("event field dependency group is unsupported")
        if (not isinstance(self.fields, tuple) or not self.fields
                or any(not isinstance(item, str) or not item.strip() for item in self.fields)
                or len(set(self.fields)) != len(self.fields)):
            raise ValueError("event field dependency fields are invalid")
        if self.field_group == "MAPPING_CONTEXT":
            if (self.response_reference_ids != ()
                    or re.fullmatch(r"[a-f0-9]{64}", self.mapping_record_sha256 or "") is None):
                raise ValueError("mapping context dependency must bind one mapping digest and no provider receipts")
        elif (not isinstance(self.response_reference_ids, tuple) or not self.response_reference_ids
                or any(re.fullmatch(r"[a-f0-9]{64}", item or "") is None
                       for item in self.response_reference_ids)
                or len(set(self.response_reference_ids)) != len(self.response_reference_ids)
                or self.mapping_record_sha256 is not None):
            raise ValueError("event field dependency response references are invalid")


@dataclass(frozen=True)
class EventDerivationManifest:
    event_id: str
    provider: str
    network_id: str
    parser_id: str
    parser_version: str
    canonicalization_version: int
    event_projection_sha256: str
    response_references: tuple[ProviderResponseReference, ...]
    field_dependencies: tuple[EventFieldDependency, ...]
    mapping_record_reference: MappingRecordReference | None = None
    manifest_version: int = 1

    def __post_init__(self):
        if any(not isinstance(value, str) or not value.strip() for value in (
            self.event_id, self.provider, self.network_id, self.parser_id, self.parser_version,
        )):
            raise ValueError("event derivation manifest identity is invalid")
        if (isinstance(self.manifest_version, bool) or self.manifest_version != 1
                or isinstance(self.canonicalization_version, bool)
                or not isinstance(self.canonicalization_version, int)
                or self.canonicalization_version != 1
                or re.fullmatch(r"[a-f0-9]{64}", self.event_projection_sha256 or "") is None):
            raise ValueError("event derivation manifest version or projection digest is invalid")
        if (not isinstance(self.response_references, tuple) or not self.response_references
                or any(not isinstance(item, ProviderResponseReference) for item in self.response_references)
                or not isinstance(self.field_dependencies, tuple) or not self.field_dependencies
                or any(not isinstance(item, EventFieldDependency) for item in self.field_dependencies)):
            raise ValueError("event derivation manifest evidence dependencies are incomplete")
        reference_ids = [item.reference_id for item in self.response_references]
        if len(set(reference_ids)) != len(reference_ids):
            raise ValueError("event derivation manifest contains duplicate response references")
        if any((item.request.provider, item.request.network_id) != (self.provider, self.network_id)
               for item in self.response_references):
            raise ValueError("event derivation response provider/network does not match event")
        declared = {item for dependency in self.field_dependencies
                    for item in dependency.response_reference_ids}
        if declared != set(reference_ids):
            raise ValueError("event derivation manifest has missing or unreferenced response dependencies")
        mapping_dependencies = [item for item in self.field_dependencies if item.field_group == "MAPPING_CONTEXT"]
        if self.mapping_record_reference is None:
            if mapping_dependencies:
                raise ValueError("event manifest mapping dependency has no mapping record reference")
        elif (not isinstance(self.mapping_record_reference, MappingRecordReference)
              or len(mapping_dependencies) != 1
              or mapping_dependencies[0].mapping_record_sha256 != self.mapping_record_reference.mapping_record_sha256
              or (self.mapping_record_reference.mapping_id, self.mapping_record_reference.asset_id,
                  self.mapping_record_reference.network_id) != (self.mapping_record_reference.mapping_payload.get("mapping_id"),
                  self.mapping_record_reference.mapping_payload.get("asset_id"),
                  self.mapping_record_reference.mapping_payload.get("network_id"))):
            raise ValueError("event manifest mapping record reference and field dependency do not match")
        canonical_payload = _canonical_json(self.to_dict())
        if len(canonical_payload) > MAX_EVENT_MANIFEST_BYTES:
            raise ValueError("event derivation manifest exceeds the supported canonical byte limit")

    @classmethod
    def from_dict(cls, value: dict) -> "EventDerivationManifest":
        required = {
            "manifest_version", "event_id", "provider", "network_id", "parser_id",
            "parser_version", "canonicalization_version", "event_projection_sha256",
            "response_references", "field_dependencies", "mapping_record_reference",
        }
        if not isinstance(value, dict) or set(value) != required:
            raise ValueError("event derivation manifest fields are incomplete or unsupported")
        if not isinstance(value["response_references"], list) or not isinstance(value["field_dependencies"], list):
            raise ValueError("event derivation manifest evidence arrays are invalid")
        references = []
        for item in value["response_references"]:
            ref_fields = {
                "request", "response_sha256", "response_bytes", "http_status", "received_at",
                "evidence_object_id", "evidence_encryption_key_id", "record_locator",
            }
            if not isinstance(item, dict) or set(item) != ref_fields:
                raise ValueError("provider response reference fields are incomplete or unsupported")
            request = item["request"]
            request_fields = {
                "provider", "network_id", "method", "scope", "endpoint_profile_sha256",
                "transport_request_sha256", "parameters",
            }
            if not isinstance(request, dict) or set(request) != request_fields:
                raise ValueError("provider request identity fields are incomplete or unsupported")
            typed_request = ProviderRequestIdentity(
                provider=request["provider"], network_id=request["network_id"],
                method=request["method"], scope=request["scope"],
                endpoint_profile_sha256=request["endpoint_profile_sha256"],
                transport_request_sha256=request["transport_request_sha256"],
                parameters=request["parameters"],
            )
            references.append(ProviderResponseReference(
                request=typed_request, response_sha256=item["response_sha256"],
                response_bytes=item["response_bytes"], http_status=item["http_status"],
                received_at=item["received_at"], evidence_object_id=item["evidence_object_id"],
                evidence_encryption_key_id=item["evidence_encryption_key_id"],
                record_locator=item["record_locator"],
            ))
        dependencies = []
        for item in value["field_dependencies"]:
            if not isinstance(item, dict) or set(item) != {
                "field_group", "fields", "response_reference_ids", "mapping_record_sha256",
            }:
                raise ValueError("event field dependency fields are incomplete or unsupported")
            if (not isinstance(item["fields"], (list, tuple))
                    or not isinstance(item["response_reference_ids"], (list, tuple))):
                raise ValueError("event field dependency arrays are invalid")
            dependencies.append(EventFieldDependency(
                field_group=item["field_group"], fields=tuple(item["fields"]),
                response_reference_ids=tuple(item["response_reference_ids"]),
                mapping_record_sha256=item["mapping_record_sha256"],
            ))
        mapping_value = value["mapping_record_reference"]
        mapping_reference = None
        if mapping_value is not None:
            if not isinstance(mapping_value, dict) or set(mapping_value) != {
                "mapping_id", "asset_id", "network_id", "mapping_record_sha256",
                "mapping_payload", "source_attestation_status",
            }:
                raise ValueError("event manifest mapping record reference fields are incomplete")
            mapping_reference = MappingRecordReference(
                mapping_id=mapping_value["mapping_id"], asset_id=mapping_value["asset_id"],
                network_id=mapping_value["network_id"],
                mapping_record_sha256=mapping_value["mapping_record_sha256"],
                mapping_payload=mapping_value["mapping_payload"],
                source_attestation_status=mapping_value["source_attestation_status"],
            )
        manifest = cls(
            event_id=value["event_id"], provider=value["provider"], network_id=value["network_id"],
            parser_id=value["parser_id"], parser_version=value["parser_version"],
            canonicalization_version=value["canonicalization_version"],
            event_projection_sha256=value["event_projection_sha256"],
            response_references=tuple(references), field_dependencies=tuple(dependencies),
            mapping_record_reference=mapping_reference,
            manifest_version=value["manifest_version"],
        )
        if _canonical_json(manifest.to_dict()) != _canonical_json(value):
            raise ValueError("event derivation manifest is not in canonical typed form")
        return manifest

    def to_dict(self) -> dict:
        return {
            "manifest_version": self.manifest_version,
            "event_id": self.event_id,
            "provider": self.provider,
            "network_id": self.network_id,
            "parser_id": self.parser_id,
            "parser_version": self.parser_version,
            "canonicalization_version": self.canonicalization_version,
            "event_projection_sha256": self.event_projection_sha256,
            "response_references": [item.to_dict() for item in self.response_references],
            "field_dependencies": [asdict(item) for item in self.field_dependencies],
            "mapping_record_reference": (
                self.mapping_record_reference.to_dict()
                if self.mapping_record_reference is not None else None
            ),
        }

    @property
    def canonical_bytes(self) -> bytes:
        return _canonical_json(self.to_dict())

    @property
    def manifest_sha256(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()


class EncryptedProviderEvidenceStore:
    """Encrypt bounded raw responses before writing to an immutable object store."""

    def __init__(self, key_provider: EvidenceKeyProvider,
                 object_store: ImmutableEvidenceObjectStore, *,
                 max_response_bytes: int = MAX_PROVIDER_EVIDENCE_BYTES):
        if not callable(getattr(key_provider, "get_key", None)):
            raise ValueError("evidence key provider is invalid")
        if not callable(getattr(object_store, "put_if_absent", None)) or not callable(
            getattr(object_store, "get", None)
        ):
            raise ValueError("immutable evidence object store is invalid")
        if (isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int)
                or not 1 <= max_response_bytes <= MAX_PROVIDER_EVIDENCE_BYTES):
            raise ValueError("provider evidence response limit is outside the approved bound")
        self._key_provider = key_provider
        self._object_store = object_store
        self._max_response_bytes = max_response_bytes

    @staticmethod
    def _key(key_provider: EvidenceKeyProvider, key_id: str) -> bytes:
        if not isinstance(key_id, str) or re.fullmatch(r"[A-Za-z0-9._-]{1,64}", key_id) is None:
            raise ValueError("provider evidence encryption key ID is invalid")
        key = key_provider.get_key(key_id)
        if not isinstance(key, bytes) or len(key) != 32:
            raise ValueError("provider evidence KMS key must resolve to exactly 32 bytes")
        return key

    def store(self, raw_response: bytes, *, identity: dict) -> EncryptedEvidenceReceipt:
        if not isinstance(raw_response, bytes) or not raw_response:
            raise ValueError("provider response evidence must be non-empty bytes")
        if len(raw_response) > self._max_response_bytes:
            raise ValueError("provider response evidence exceeds configured byte limit")
        identity_bytes = _validate_identity(identity)
        response_digest = hashlib.sha256(raw_response).hexdigest()
        object_id = hashlib.sha256(
            b"module9-evidence-object-v1\x00" + identity_bytes + bytes.fromhex(response_digest)
        ).hexdigest()
        encryption_context = {
            "module9:purpose": "provider-evidence", "module9:object_id": object_id,
        }
        create_key = getattr(self._key_provider, "create_key", None)
        if callable(create_key):
            key_id, key, wrapped_key = create_key(encryption_context=encryption_context)
            if (not isinstance(key_id, str) or re.fullmatch(r"[A-Za-z0-9._-]{1,64}", key_id) is None
                    or not isinstance(key, bytes) or len(key) != 32
                    or not isinstance(wrapped_key, bytes) or not wrapped_key
                    or len(wrapped_key) > 65535):
                raise ValueError("provider evidence key provider returned an invalid wrapped data key")
        else:
            key_id = getattr(self._key_provider, "active_key_id", None)
            key = self._key(self._key_provider, key_id)
            wrapped_key = b""
        nonce = os.urandom(12)
        aad = b"module9-provider-response-v1\x00" + identity_bytes + b"\x00" + key_id.encode("ascii")
        ciphertext = AESGCM(key).encrypt(nonce, raw_response, aad)
        key_id_bytes = key_id.encode("ascii")
        envelope = (
            _ENVELOPE_MAGIC + struct.pack("!B", len(key_id_bytes)) + key_id_bytes
            + struct.pack("!H", len(wrapped_key)) + wrapped_key + nonce + ciphertext
        )
        try:
            created = self._object_store.put_if_absent(object_id, envelope)
            if not isinstance(created, bool):
                raise ValueError("immutable object store must return a boolean create result")
            if created:
                stored_key_id = key_id
            else:
                existing = self._object_store.get(object_id)
                if not isinstance(existing, bytes) or not (
                    existing.startswith(_ENVELOPE_MAGIC) or existing.startswith(_LEGACY_ENVELOPE_MAGIC)
                ):
                    raise ValueError("existing immutable evidence object is malformed")
                magic = _ENVELOPE_MAGIC if existing.startswith(_ENVELOPE_MAGIC) else _LEGACY_ENVELOPE_MAGIC
                key_offset = len(magic)
                key_length = existing[key_offset]
                key_offset += 1
                if not 1 <= key_length <= 64:
                    raise ValueError("existing immutable evidence key ID is malformed")
                stored_key_id = existing[key_offset:key_offset + key_length].decode("ascii")
        except Exception:
            raise ValueError("provider evidence immutable object write failed") from None
        receipt = EncryptedEvidenceReceipt(
            version=1, object_id=object_id, response_sha256=response_digest,
            response_bytes=len(raw_response), encryption_key_id=stored_key_id,
        )
        if not created:
            if self.load(receipt, identity=identity) != raw_response:
                raise ValueError("existing immutable evidence object does not match submitted response")
        return receipt

    def load(self, receipt: EncryptedEvidenceReceipt, *, identity: dict) -> bytes:
        if (not isinstance(receipt, EncryptedEvidenceReceipt) or receipt.version != 1
                or receipt.algorithm != "AES-256-GCM"
                or re.fullmatch(r"[a-f0-9]{64}", receipt.object_id or "") is None
                or re.fullmatch(r"[a-f0-9]{64}", receipt.response_sha256 or "") is None
                or isinstance(receipt.response_bytes, bool)
                or not isinstance(receipt.response_bytes, int)
                or not 1 <= receipt.response_bytes <= self._max_response_bytes):
            raise ValueError("provider evidence receipt is malformed")
        identity_bytes = _validate_identity(identity)
        expected_object_id = hashlib.sha256(
            b"module9-evidence-object-v1\x00" + identity_bytes + bytes.fromhex(receipt.response_sha256)
        ).hexdigest()
        if expected_object_id != receipt.object_id:
            raise ValueError("provider evidence receipt does not match request identity")
        try:
            envelope = self._object_store.get(receipt.object_id)
            if not isinstance(envelope, bytes) or not (
                envelope.startswith(_ENVELOPE_MAGIC) or envelope.startswith(_LEGACY_ENVELOPE_MAGIC)
            ):
                raise ValueError
            is_wrapped_envelope = envelope.startswith(_ENVELOPE_MAGIC)
            magic = _ENVELOPE_MAGIC if is_wrapped_envelope else _LEGACY_ENVELOPE_MAGIC
            offset = len(magic)
            key_id_length = envelope[offset]
            offset += 1
            if not 1 <= key_id_length <= 64:
                raise ValueError
            key_id = envelope[offset:offset + key_id_length].decode("ascii")
            offset += key_id_length
            wrapped_key = b""
            if is_wrapped_envelope:
                if len(envelope) < offset + 2:
                    raise ValueError
                wrapped_key_length = struct.unpack("!H", envelope[offset:offset + 2])[0]
                offset += 2
                if wrapped_key_length > len(envelope) - offset - 28:
                    raise ValueError
                wrapped_key = envelope[offset:offset + wrapped_key_length]
                offset += wrapped_key_length
            nonce, ciphertext = envelope[offset:offset + 12], envelope[offset + 12:]
            if (len(nonce) != 12 or len(ciphertext) < 16
                    or key_id != receipt.encryption_key_id):
                raise ValueError
            if wrapped_key:
                key = self._key_provider.get_key(
                    key_id, wrapped_key=wrapped_key,
                    encryption_context={
                        "module9:purpose": "provider-evidence",
                        "module9:object_id": receipt.object_id,
                    },
                )
                if not isinstance(key, bytes) or len(key) != 32:
                    raise ValueError
            else:
                key = self._key(self._key_provider, key_id)
            aad = b"module9-provider-response-v1\x00" + identity_bytes + b"\x00" + key_id.encode("ascii")
            raw = AESGCM(key).decrypt(nonce, ciphertext, aad)
        except Exception:
            raise ValueError("provider evidence decrypt or integrity verification failed") from None
        if (len(raw) != receipt.response_bytes
                or hashlib.sha256(raw).hexdigest() != receipt.response_sha256):
            raise ValueError("provider evidence plaintext does not match receipt digest")
        return raw


class IsolatedManifestSignerClient:
    """Public-key verifier for a remote signer; this client never receives private key bytes."""

    def __init__(self, transport: ManifestSigningTransport, *, key_id: str,
                 authority_id: str, trusted_public_key: Ed25519PublicKey):
        if not callable(getattr(transport, "sign", None)):
            raise ValueError("isolated manifest signer transport is invalid")
        if not isinstance(key_id, str) or re.fullmatch(r"[A-Za-z0-9._-]{1,128}", key_id) is None:
            raise ValueError("manifest signer key ID is invalid")
        if not isinstance(authority_id, str) or re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", authority_id) is None:
            raise ValueError("manifest signer authority ID is invalid")
        if not isinstance(trusted_public_key, Ed25519PublicKey):
            raise ValueError("manifest signer requires a trusted Ed25519 public key")
        self._transport = transport
        self.key_id = key_id
        self.authority_id = authority_id
        self._trusted_public_key = trusted_public_key

    def sign(self, manifest: dict | EventDerivationManifest) -> SignedEventManifest:
        if isinstance(manifest, EventDerivationManifest):
            typed_manifest = manifest
        else:
            typed_manifest = EventDerivationManifest.from_dict(manifest)
        payload = typed_manifest.canonical_bytes
        signing_input = _signing_input(
            payload, key_id=self.key_id, authority_id=self.authority_id,
        )
        try:
            signature = self._transport.sign(signing_input)
            if not isinstance(signature, bytes) or len(signature) != 64:
                raise ValueError
            self._trusted_public_key.verify(signature, signing_input)
        except Exception:
            raise ValueError("isolated manifest signer returned an invalid signature") from None
        return SignedEventManifest(
            version=1, key_id=self.key_id, authority_id=self.authority_id,
            payload=payload, signature=signature,
        )


def verify_signed_event_manifest(
    signed: SignedEventManifest, *,
    trusted_public_keys: dict[str, Ed25519PublicKey],
    expected_authority_id: str,
) -> dict:
    """Verify a persisted manifest against an explicit key/authority trust map."""
    if (not isinstance(signed, SignedEventManifest) or signed.version != 1
            or signed.algorithm != "Ed25519"
            or not isinstance(signed.key_id, str) or not signed.key_id
            or not isinstance(expected_authority_id, str) or not expected_authority_id
            or signed.authority_id != expected_authority_id
            or not isinstance(trusted_public_keys, dict)):
        raise ValueError("signed event manifest trust identity is invalid")
    public_key = trusted_public_keys.get(signed.key_id)
    if not isinstance(public_key, Ed25519PublicKey):
        raise ValueError("signed event manifest key ID is not trusted")
    try:
        manifest = json.loads(signed.payload.decode("utf-8"))
        typed_manifest = EventDerivationManifest.from_dict(manifest)
        if (_canonical_json(typed_manifest.to_dict()) != signed.payload
                or not isinstance(signed.signature, bytes)
                or len(signed.signature) != 64):
            raise ValueError
        public_key.verify(
            signed.signature,
            _signing_input(
                signed.payload, key_id=signed.key_id,
                authority_id=signed.authority_id,
            ),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError, TypeError,
            ValueError, InvalidSignature):
        raise ValueError("signed event manifest signature or payload is invalid") from None
    return manifest
