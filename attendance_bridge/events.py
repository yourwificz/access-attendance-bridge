"""Version 1 of the destination-independent bridge event contract.

Serialization contains source identifiers. Callers must not log or print records
as diagnostics; the CLI exposes aggregates only.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re

from .errors import BridgeError


MAX_REFERENCES = 100


class ContractError(BridgeError):
    pass


def identifier(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 1024
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ContractError("invalid_contract_identifier")
    return value


def utc(value):
    if (not isinstance(value, datetime) or value.tzinfo is None
            or value.utcoffset() is None or value.microsecond % 1000):
        raise ContractError("invalid_contract_time")
    try:
        value = value.astimezone(timezone.utc)
        if value < datetime(1970, 1, 1, tzinfo=timezone.utc):
            raise ContractError("invalid_contract_time")
        return value
    except (ValueError, OverflowError):
        raise ContractError("invalid_contract_time") from None


def format_utc(value):
    return utc(value).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def read_utc(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", value):
        raise ContractError("invalid_contract_time")
    try:
        return utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except (ValueError, OverflowError):
        raise ContractError("invalid_contract_time") from None


def optional_code(value):
    if value is not None:
        identifier(value)
        if len(value) > 256:
            raise ContractError("invalid_contract_code")


@dataclass(frozen=True)
class Reference:
    kind: str
    source_id: str

    def __post_init__(self):
        if self.kind not in ("actor", "door", "reader"):
            raise ContractError("invalid_contract_reference")
        identifier(self.source_id)


@dataclass(frozen=True)
class BridgeEvent:
    source_kind: str
    source_instance: str
    source_event_id: str
    occurred_at: datetime
    collected_at: datetime
    published_at: datetime | None = None
    timestamp_precision_ms: int = 1000
    source_type: str | None = None
    source_result: str | None = None
    category: str = "unsupported"
    outcome: str = "unknown"
    direction: str = "unknown"
    references: tuple[Reference, ...] = ()
    authentication_method: str | None = None

    def __post_init__(self):
        for value in (self.source_kind, self.source_instance, self.source_event_id):
            identifier(value)
        for name in ("occurred_at", "collected_at", "published_at"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, utc(value))
            elif name != "published_at":
                raise ContractError("invalid_contract_time")
        if (type(self.timestamp_precision_ms) is not int
                or self.timestamp_precision_ms not in (1, 10, 100, 1000)):
            raise ContractError("invalid_contract_precision")
        if self.occurred_at.microsecond % (self.timestamp_precision_ms * 1000):
            raise ContractError("invalid_contract_precision")
        if (self.category not in ("door_unlock", "visitor_call", "unsupported")
                or self.outcome not in ("access", "blocked", "incomplete", "unknown")
                or self.direction not in ("entry", "exit", "unknown")):
            raise ContractError("invalid_contract_classification")
        if self.category != "door_unlock" and self.outcome != "unknown":
            raise ContractError("invalid_contract_classification")
        if (not isinstance(self.references, tuple) or len(self.references) > MAX_REFERENCES
                or not all(isinstance(ref, Reference) for ref in self.references)
                or len(set(self.references)) != len(self.references)):
            raise ContractError("invalid_contract_reference")
        object.__setattr__(self, "references", tuple(sorted(
            self.references, key=lambda ref: (ref.kind, ref.source_id))))
        for value in (self.source_type, self.source_result, self.authentication_method):
            optional_code(value)

    @property
    def key(self):
        return self.source_kind, self.source_instance, self.source_event_id

    def to_dict(self):
        return {
            "schema_version": 1,
            "source": {"kind": self.source_kind, "instance": self.source_instance,
                       "event_id": self.source_event_id, "type": self.source_type,
                       "result": self.source_result},
            "time": {"occurred_at": format_utc(self.occurred_at),
                     "published_at": format_utc(self.published_at) if self.published_at else None,
                     "collected_at": format_utc(self.collected_at),
                     "precision_ms": self.timestamp_precision_ms},
            "classification": {"category": self.category, "outcome": self.outcome,
                               "direction": self.direction},
            "references": [{"kind": ref.kind, "source_id": ref.source_id} for ref in self.references],
            "authentication_method": self.authentication_method,
        }

    def to_json(self):
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=True)

    @classmethod
    def from_dict(cls, value):
        def fields(obj, names):
            if not isinstance(obj, dict) or set(obj) != set(names):
                raise ContractError("invalid_contract_shape")
            return obj

        fields(value, ("schema_version", "source", "time", "classification",
                       "references", "authentication_method"))
        if type(value["schema_version"]) is not int or value["schema_version"] != 1:
            raise ContractError("unsupported_contract_version")
        source = fields(value["source"], ("kind", "instance", "event_id", "type", "result"))
        times = fields(value["time"], ("occurred_at", "published_at", "collected_at", "precision_ms"))
        category = fields(value["classification"], ("category", "outcome", "direction"))
        refs = value["references"]
        if not isinstance(refs, list) or len(refs) > MAX_REFERENCES:
            raise ContractError("invalid_contract_reference")
        references = []
        for ref in refs:
            fields(ref, ("kind", "source_id"))
            references.append(Reference(ref["kind"], ref["source_id"]))
        return cls(source["kind"], source["instance"], source["event_id"],
                   read_utc(times["occurred_at"]), read_utc(times["collected_at"]),
                   read_utc(times["published_at"]) if times["published_at"] is not None else None,
                   times["precision_ms"], source["type"], source["result"],
                   category["category"], category["outcome"], category["direction"],
                   tuple(references), value["authentication_method"])

    @classmethod
    def from_json(cls, value):
        try:
            return cls.from_dict(json.loads(value))
        except (ValueError, TypeError, RecursionError):
            raise ContractError("invalid_contract_json") from None
