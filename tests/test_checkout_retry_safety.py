from flask_jwt_extended import create_access_token
from requests import Timeout
from app.extensions import db
from app.models.cart_item import CartItem
from app.models.order import Order
from app.models.order_item import OrderItem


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
        return item.id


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

    payload = {"contact": "9999999999", "address": "Test delivery address", "checkout_request_id": "a4f5d6e7-1234-4abc-8def-123456789001"}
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

def test_checkout_retry_uses_saved_order_snapshot_after_cart_quantity_changes(
    client, app, monkeypatch
):
    cart_item_id = _cart_item(app)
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

    payload = {
        "contact": "9999999999",
        "address": "Test delivery address",
        "checkout_request_id": "e4f5d6e7-1234-4abc-8def-123456789005"
    }
    headers = _headers(app)

    first = client.post("/api/checkout/", json=payload, headers=headers)
    assert first.status_code == 503
    order_id = first.get_json()["order_id"]

    # Simulate the customer editing the cart after the checkout lock expires.
    with app.app_context():
        cart_item = db.session.get(CartItem, cart_item_id)
        cart_item.quantity = 3
        db.session.commit()

    second = client.post("/api/checkout/", json=payload, headers=headers)

    assert second.status_code == 201
    assert second.get_json()["order_id"] == order_id
    assert calls[0] == calls[1]
    assert calls[1]["operation_id"] == f"order:{order_id}:checkout"
    assert calls[1]["items"] == [{"product_id": 7, "variant_id": 9, "quantity": 2}]

    with app.app_context():
        order = db.session.get(Order, order_id)
        assert order.status == "placed"
        saved_item = OrderItem.query.filter_by(order_id=order_id).one()
        assert saved_item.quantity == 2
        # The changed cart row is not accidentally deleted by the old checkout.
        assert db.session.get(CartItem, cart_item_id).quantity == 3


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

    payload = {"contact": "9999999999", "address": "Test delivery address", "checkout_request_id": "a4f5d6e7-1234-4abc-8def-123456789001"}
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

def test_new_checkout_reference_does_not_return_previous_order(client, app, monkeypatch):
    _cart_item(app)

    def fake_post(url, json, headers, timeout):
        return type("Response", (), {"status_code": 200})()

    monkeypatch.setattr("app.services.checkout_service.requests.post", fake_post)
    monkeypatch.setattr("app.services.checkout_service.OrderEventService.create_event", lambda *a: None)
    monkeypatch.setattr("app.services.checkout_service.InvoiceHistoryService.create_record", lambda *a: None)
    monkeypatch.setattr("app.services.checkout_service.OrderAnalyticsService.create_record", lambda *a: None)
    monkeypatch.setattr("app.services.checkout_service.PostOrderService.process_order_files", lambda *a: None)

    headers = _headers(app)
    first_payload = {
        "contact": "9999999999",
        "address": "Same delivery address",
        "checkout_request_id": "b4f5d6e7-1234-4abc-8def-123456789002"
    }
    first = client.post("/api/checkout/", json=first_payload, headers=headers)
    assert first.status_code == 201

    # A genuinely new checkout with the same details gets a different reference.
    _cart_item(app)
    second_payload = {
        **first_payload,
        "checkout_request_id": "c4f5d6e7-1234-4abc-8def-123456789003"
    }
    second = client.post("/api/checkout/", json=second_payload, headers=headers)

    assert second.status_code == 201
    assert second.get_json()["order_id"] != first.get_json()["order_id"]
    with app.app_context():
        assert Order.query.filter_by(user_id=123, status="placed").count() == 2


def test_checkout_requires_request_reference(client, app):
    _cart_item(app)
    response = client.post(
        "/api/checkout/",
        json={"contact": "9999999999", "address": "Test delivery address"},
        headers=_headers(app)
    )
    assert response.status_code == 400
    assert "checkout_request_id" in response.get_json()["error"]


def test_checkout_only_selected_cart_rows_and_persists_payment_method(client, app, monkeypatch):
    selected_id = _cart_item(app)
    with app.app_context():
        remaining = CartItem(
            user_id=123, product_id=8, variant_id=10, name="Keep in cart",
            color="Red", price=50, quantity=1
        )
        db.session.add(remaining)
        db.session.commit()
        remaining_id = remaining.id

    def fake_post(url, json, headers, timeout):
        assert json["items"] == [{"product_id": 7, "variant_id": 9, "quantity": 2}]
        return type("Response", (), {"status_code": 200})()

    monkeypatch.setattr("app.services.checkout_service.requests.post", fake_post)
    monkeypatch.setattr("app.services.checkout_service.OrderEventService.create_event", lambda *a: None)
    monkeypatch.setattr("app.services.checkout_service.InvoiceHistoryService.create_record", lambda *a: None)
    monkeypatch.setattr("app.services.checkout_service.OrderAnalyticsService.create_record", lambda *a: None)
    monkeypatch.setattr("app.services.checkout_service.PostOrderService.process_order_files", lambda *a: None)

    response = client.post(
        "/api/checkout/",
        json={
            "contact": "9999999999",
            "address": "Test delivery address",
            "checkout_request_id": "d4f5d6e7-1234-4abc-8def-123456789004",
            "selected_cart_item_ids": [selected_id],
            "payment_method": "demo_upi"
        },
        headers=_headers(app)
    )

    assert response.status_code == 201
    assert response.get_json()["payment_method"] == "demo_upi"
    with app.app_context():
        order = Order.query.filter_by(user_id=123).one()
        assert order.total_price == 250
        assert order.payment_method == "demo_upi"
        order_item = OrderItem.query.filter_by(order_id=order.id).one()
        assert order_item.product_name == "Test item"
        assert order_item.color == "Black"
        assert CartItem.query.filter_by(id=selected_id).first() is None
        assert CartItem.query.filter_by(id=remaining_id).first() is not None
