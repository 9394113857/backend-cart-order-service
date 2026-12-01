from flask_jwt_extended import create_access_token
from requests import Timeout
from app.extensions import db
from app.models.cart_item import CartItem
from app.models.order import Order


def _headers(app):
    with app.app_context():
        token = create_access_token(identity="123")
    return {"Authorization": f"Bearer {token}"}


def _cart_item(app):
    with app.app_context():
        item = CartItem(
            user_id=123, product_id=7, variant_id=9, name="Test item",
            color="Black", price=125, quantity=2
        )
        db.session.add(item)
        db.session.commit()


def test_checkout_reuses_processing_order_after_ambiguous_timeout(
    client, app, monkeypatch
):
    _cart_item(app)
    calls = []

    def fake_post(url, json, headers, timeout):
        calls.append(json)
        if len(calls) == 1:
            raise Timeout("response lost after remote commit")
        return type("Response", (), {"status_code": 200})()

    monkeypatch.setattr("app.services.checkout_service.requests.post", fake_post)
    monkeypatch.setattr("app.services.checkout_service.OrderEventService.create_event", lambda *a: None)
    monkeypatch.setattr("app.services.checkout_service.InvoiceHistoryService.create_record", lambda *a: None)
    monkeypatch.setattr("app.services.checkout_service.OrderAnalyticsService.create_record", lambda *a: None)
    monkeypatch.setattr("app.services.checkout_service.PostOrderService.process_order_files", lambda *a: None)

    payload = {"contact": "9999999999", "address": "Test delivery address"}
    headers = _headers(app)

    first = client.post("/api/checkout/", json=payload, headers=headers)
    assert first.status_code == 503
    first_order_id = first.get_json()["order_id"]

    second = client.post("/api/checkout/", json=payload, headers=headers)
    assert second.status_code == 201
    assert second.get_json()["order_id"] == first_order_id
    assert calls[0]["operation_id"] == calls[1]["operation_id"] == f"order:{first_order_id}:checkout"

    with app.app_context():
        orders = Order.query.filter_by(user_id=123).all()
        assert len(orders) == 1
        assert orders[0].status == "placed"
        assert CartItem.query.filter_by(user_id=123).count() == 0

def test_checkout_retry_returns_existing_placed_order_after_cart_was_cleared(
    client, app, monkeypatch
):
    _cart_item(app)
    calls = []

    def fake_post(url, json, headers, timeout):
        calls.append(json)
        return type("Response", (), {"status_code": 200})()

    monkeypatch.setattr("app.services.checkout_service.requests.post", fake_post)
    monkeypatch.setattr("app.services.checkout_service.OrderEventService.create_event", lambda *a: None)
    monkeypatch.setattr("app.services.checkout_service.InvoiceHistoryService.create_record", lambda *a: None)
    monkeypatch.setattr("app.services.checkout_service.OrderAnalyticsService.create_record", lambda *a: None)
    monkeypatch.setattr("app.services.checkout_service.PostOrderService.process_order_files", lambda *a: None)

    payload = {"contact": "9999999999", "address": "Test delivery address"}
    headers = _headers(app)

    first = client.post("/api/checkout/", json=payload, headers=headers)
    assert first.status_code == 201
    original_order_id = first.get_json()["order_id"]

    # Simulate the client retrying because it never received the first response.
    # The successful first request has already removed the cart rows.
    second = client.post("/api/checkout/", json=payload, headers=headers)

    assert second.status_code == 200
    assert second.get_json()["order_id"] == original_order_id
    assert second.get_json()["status"] == "placed"
    assert len(calls) == 1

    with app.app_context():
        orders = Order.query.filter_by(user_id=123).all()
        assert len(orders) == 1
        assert orders[0].status == "placed"
        assert CartItem.query.filter_by(user_id=123).count() == 0
