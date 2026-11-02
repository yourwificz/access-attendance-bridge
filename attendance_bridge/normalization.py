"""The UniFi adapter to the neutral contract; no consumer-selection policy."""

from .events import BridgeEvent, Reference


def from_access(event, collected_at):
    references = []
    if event.actor_id is not None:
        references.append(Reference("actor", event.actor_id))
    references.extend(Reference("door", value) for value in event.door_ids)
    references.extend(Reference("reader", value) for value in event.reader_ids)
    return BridgeEvent(
        source_kind="unifi_access", source_instance=event.console_id,
        source_event_id=event.event_id, occurred_at=event.occurred_at,
        collected_at=collected_at, published_at=event.published_at,
        timestamp_precision_ms=event.timestamp_precision_ms,
        source_type=event.event_type, source_result=event.result,
        category=event.category, outcome=event.outcome, direction=event.direction,
        references=tuple(references), authentication_method=event.authentication_method,
    )
