"""Synthetic examples of the neutral contract and minimal source references."""

from dataclasses import replace
from datetime import timedelta, timezone
import json
import unittest

from attendance_bridge.access_logs import ReadError, collect
from attendance_bridge.events import BridgeEvent, ContractError, Reference
from attendance_bridge.normalization import from_access
from tests.test_access_logs import FakeReader, WINDOW, hit, page, parse_time


def record(identifier="synthetic-event", *, collected=None, **changes):
    value = BridgeEvent("unifi_access", "synthetic-console", identifier,
                        parse_time("2026-10-25T00:30:00Z"),
                        collected or parse_time("2026-10-25T04:00:00Z"),
                        source_type="access.door.unlock", source_result="ACCESS",
                        category="door_unlock", outcome="access")
    return replace(value, **changes)


class ContractTests(unittest.TestCase):
    def test_round_trip_preserves_both_times_and_reference_order(self):
        original = record(published_at=parse_time("2026-10-25T00:30:00.945Z"),
                          references=(Reference("reader", "synthetic-reader"),
                                      Reference("actor", "synthetic-actor")))
        self.assertEqual(BridgeEvent.from_json(original.to_json()), original)
        self.assertEqual(original.references[0].kind, "actor")
        data = original.to_dict()
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["time"]["published_at"], "2026-10-25T00:30:00.945Z")
        self.assertNotIn("attendance", original.to_json())
        self.assertNotIn("destination", original.to_json())

    def test_unknown_and_visitor_categories_are_not_selection_policy(self):
        for category in ("visitor_call", "unsupported"):
            value = record(category=category, outcome="unknown", source_result="SUCCESS")
            self.assertEqual(BridgeEvent.from_dict(value.to_dict()), value)
            self.assertNotIn("eligible", value.to_json())

    def test_timezone_is_normalized_without_changing_instant(self):
        value = record(occurred_at=parse_time("2026-10-25T02:30:00+02:00"))
        self.assertEqual(value.occurred_at.tzinfo, timezone.utc)
        self.assertEqual(value.to_dict()["time"]["occurred_at"], "2026-10-25T00:30:00.000Z")

    def test_invalid_contracts_and_future_versions_fail_with_fixed_codes(self):
        for version in (2, True, "1"):
            value = record().to_dict()
            value["schema_version"] = version
            with self.assertRaisesRegex(ContractError, "^unsupported_contract_version$"):
                BridgeEvent.from_dict(value)
        for key in ("attendance_eligible", "destination_user"):
            value = record().to_dict()
            value[key] = "DO_NOT_PRINT"
            with self.assertRaisesRegex(ContractError, "^invalid_contract_shape$"):
                BridgeEvent.from_dict(value)
        for payload in ("DO_NOT_PRINT", "[", "null", "[]"):
            with self.assertRaises(ContractError) as exc:
                BridgeEvent.from_json(payload)
            self.assertNotIn("DO_NOT_PRINT", str(exc.exception))

    def test_invalid_time_precision_codes_and_references_fail(self):
        changes = [
            {"occurred_at": WINDOW.start.replace(tzinfo=None)},
            {"occurred_at": WINDOW.start + timedelta(microseconds=1)},
            {"occurred_at": WINDOW.start + timedelta(milliseconds=1), "timestamp_precision_ms": 1000},
            {"timestamp_precision_ms": True}, {"timestamp_precision_ms": 7},
            {"source_event_id": "secret\nidentifier"}, {"source_result": "x" * 257},
            {"category": "made_up"}, {"direction": "alternating"},
            {"references": (Reference("door", "synthetic-door"),) * 2},
        ]
        for change in changes:
            with self.subTest(fields=list(change)), self.assertRaises(ContractError):
                record(**change)
        with self.assertRaises(ContractError):
            Reference("destination_user", "synthetic-id")

    def test_source_adapter_preserves_ids_and_drops_display_names(self):
        raw = hit()
        raw["_source"]["event"].update(type="access.door.unlock", result="BLOCKED")
        raw["_source"]["target"] += [
            {"type": "door", "id": "DO_NOT_PRINT_DOOR"},
            {"type": "reader", "id": "synthetic-reader", "display_name": "DO_NOT_PRINT_NAME"}]
        event = collect(FakeReader(page([raw])), "synthetic-console", WINDOW, page_size=2).events[0]
        value = from_access(event, parse_time("2026-10-25T04:00:00Z"))
        self.assertEqual(len(value.references), 3)
        self.assertEqual(value.authentication_method, "NFC")
        self.assertEqual(value.outcome, "blocked")
        self.assertNotIn("DO_NOT_PRINT_PERSON", value.to_json())
        self.assertNotIn("DO_NOT_PRINT_NAME", value.to_json())
        self.assertEqual(event.door_ids, ("DO_NOT_PRINT_DOOR",))

    def test_malformed_source_references_fail_before_batch_return(self):
        for value in (1, " ", "x\ny", "x" * 1025):
            raw = hit()
            raw["_source"]["actor"]["id"] = value
            with self.subTest(value=repr(value)[:20]), self.assertRaises(ReadError) as exc:
                collect(FakeReader(page([raw])), "synthetic-console", WINDOW, page_size=2)
            self.assertEqual(exc.exception.code, "invalid_source_reference")

    def test_empty_optional_source_references_remain_unknown(self):
        raw = hit()
        raw["_source"]["actor"]["id"] = ""
        raw["_source"]["target"][0]["id"] = ""
        batch = collect(FakeReader(page([raw])), "synthetic-console", WINDOW, page_size=2)
        self.assertEqual(batch.summary["actor_id_present"],0)
        self.assertEqual(batch.summary["door_id_present"],0)
        self.assertEqual(batch.summary["unique_events"],1)
        value = from_access(batch.events[0],parse_time("2026-10-25T04:00:00Z"))
        self.assertEqual(value.references,())
        self.assertEqual(value.direction,"unknown")
