"""Testy operacji anulowania zamówienia (Wersja A)."""

import copy
import json
import shutil
from datetime import datetime

import pytest

import main
import orders
import storage
from orders import (
    CANCELLATION_REASON_MAX_LENGTH,
    build_order_report,
    can_cancel_order,
    cancel_order,
    change_order_status,
    format_order_details,
)

FIXED_NOW = datetime(2026, 12, 1, 10, 30, 0)


def make_order(status="NEW", order_id="ORD-0100"):
    return {
        "id": order_id,
        "customer_id": "CUS-001",
        "created_at": "2026-05-02T09:15:00",
        "status": status,
        "payment_method": "CARD",
        "delivery_method": "COURIER",
        "items": [{"product_id": "PRD-001", "quantity": 2, "unit_price": 10.5}],
        "total": 21.0,
    }


@pytest.fixture
def fixed_time(monkeypatch):
    monkeypatch.setattr(orders, "get_current_datetime", lambda: FIXED_NOW)


# --- reguły statusów -------------------------------------------------------

@pytest.mark.parametrize("status", ["NEW", "PAID"])
def test_cancels_order_in_allowed_status(status, fixed_time):
    order = make_order(status)

    cancel_order(order, "Klient zrezygnował")

    assert order["status"] == "CANCELLED"
    assert order["cancelled_at"] == "2026-12-01T10:30:00"
    assert order["cancellation_reason"] == "Klient zrezygnował"


@pytest.mark.parametrize("status", ["PROCESSING", "SHIPPED", "DELIVERED"])
def test_rejects_cancellation_in_not_allowed_status(status):
    order = make_order(status)
    original = copy.deepcopy(order)

    with pytest.raises(ValueError, match="Nie można anulować"):
        cancel_order(order, "Klient zrezygnował")

    assert order == original


def test_rejects_cancelling_already_cancelled_order():
    order = make_order("CANCELLED")
    original = copy.deepcopy(order)

    with pytest.raises(ValueError, match="już anulowane"):
        cancel_order(order, "Ponowna próba")

    assert order == original


def test_can_cancel_order_reflects_allowed_statuses():
    assert can_cancel_order(make_order("NEW")) is True
    assert can_cancel_order(make_order("SHIPPED")) is False
    assert can_cancel_order(make_order("CANCELLED")) is False


# --- powód anulowania ------------------------------------------------------

@pytest.mark.parametrize("reason", ["", "   ", None])
def test_requires_cancellation_reason(reason):
    order = make_order("NEW")

    with pytest.raises(ValueError, match="Powód anulowania"):
        cancel_order(order, reason)

    assert order["status"] == "NEW"
    assert "cancelled_at" not in order


def test_strips_cancellation_reason(fixed_time):
    order = make_order("NEW")

    cancel_order(order, "  Duplikat zamówienia  ")

    assert order["cancellation_reason"] == "Duplikat zamówienia"


def test_accepts_reason_with_maximum_length(fixed_time):
    order = make_order("NEW")

    cancel_order(order, "x" * CANCELLATION_REASON_MAX_LENGTH)

    assert order["status"] == "CANCELLED"


def test_rejects_too_long_reason():
    order = make_order("NEW")

    with pytest.raises(ValueError, match="maksymalnie"):
        cancel_order(order, "x" * (CANCELLATION_REASON_MAX_LENGTH + 1))

    assert order["status"] == "NEW"


# --- zachowanie danych historycznych ----------------------------------------

def test_cancellation_preserves_historical_data(fixed_time):
    order = make_order("PAID")
    original = copy.deepcopy(order)

    cancel_order(order, "Brak towaru u dostawcy")

    for key in original:
        if key != "status":
            assert order[key] == original[key]


def test_cancelled_order_status_cannot_be_changed_afterwards(fixed_time):
    order = make_order("NEW")
    cancel_order(order, "Klient zrezygnował")

    with pytest.raises(ValueError):
        change_order_status(order, "PAID")


def test_report_counts_cancelled_order(fixed_time):
    order_list = [make_order("NEW", "ORD-0100"), make_order("PAID", "ORD-0101")]
    cancel_order(order_list[0], "Klient zrezygnował")

    report = build_order_report(order_list)

    assert report["order_count"] == 2
    assert report["status_counts"]["CANCELLED"] == 1
    assert report["status_values"]["CANCELLED"] == 21.0


def test_details_show_cancellation_information(fixed_time):
    order = make_order("NEW")
    cancel_order(order, "Klient zrezygnował")
    customer = {"id": "CUS-001", "first_name": "Anna", "last_name": "Kowalska",
                "email": "anna@example.com"}

    details = format_order_details(order, customer, [])

    assert "Status: CANCELLED" in details
    assert "Data anulowania: 2026-12-01 10:30" in details
    assert "Powód anulowania: Klient zrezygnował" in details


# --- testy integracyjne przepływu konsolowego -------------------------------

@pytest.fixture
def data_copy(tmp_path, monkeypatch):
    """Kopiuje dane demonstracyjne do katalogu tymczasowego."""
    shutil.copytree(storage.DATA_DIRECTORY, tmp_path / "data")
    monkeypatch.setattr(storage, "DATA_DIRECTORY", tmp_path / "data")
    return tmp_path / "data"


def feed_input(monkeypatch, answers):
    answers = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))


def read_orders(data_dir):
    with (data_dir / "orders.json").open(encoding="utf-8") as file:
        return {order["id"]: order for order in json.load(file)}


def test_console_flow_cancels_and_saves_order(data_copy, monkeypatch, fixed_time, capsys):
    before = read_orders(data_copy)
    feed_input(monkeypatch, ["ord-0001", "Klient zrezygnował", "T"])

    main.handle_order_cancellation()

    after = read_orders(data_copy)
    assert after["ORD-0001"]["status"] == "CANCELLED"
    assert after["ORD-0001"]["cancellation_reason"] == "Klient zrezygnował"
    assert len(after) == len(before)
    assert {k: v for k, v in after.items() if k != "ORD-0001"} == {
        k: v for k, v in before.items() if k != "ORD-0001"
    }
    assert "zostało anulowane" in capsys.readouterr().out


def test_console_flow_without_confirmation_changes_nothing(data_copy, monkeypatch):
    before = read_orders(data_copy)
    feed_input(monkeypatch, ["ORD-0001", "Klient zrezygnował", "N"])

    main.handle_order_cancellation()

    assert read_orders(data_copy) == before


def test_console_flow_rejects_shipped_order(data_copy, monkeypatch, capsys):
    before = read_orders(data_copy)
    feed_input(monkeypatch, ["ORD-0004"])

    main.handle_order_cancellation()

    assert read_orders(data_copy) == before
    assert "Nie można anulować" in capsys.readouterr().out


def test_console_flow_handles_unknown_and_invalid_id(data_copy, monkeypatch, capsys):
    feed_input(monkeypatch, ["ORD-9999"])
    main.handle_order_cancellation()
    feed_input(monkeypatch, ["abc"])
    main.handle_order_cancellation()

    output = capsys.readouterr().out
    assert "Nie znaleziono zamówienia o ID ORD-9999" in output
    assert "format ORD-0001" in output
