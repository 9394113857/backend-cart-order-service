from types import SimpleNamespace
from flask_jwt_extended import create_access_token
from app.extensions import db
from app.models.order import Order
from app.models.order_item import OrderItem


def _headers(app):
    with app.app_context():
        token = create_access_token(identity="123")
    return {"Authorization": f"Bearer {token}"}


def _order(app):
    with app.app_context():
        order = Order(
            user_id=123, contact="9999999999", address="Test address",
            total_price=250, status="placed", stock_restored=False
        )
        db.session.add(order)
        db.session.flush()
        db.session.add(OrderItem(
            order_id=order.id, product_id=7, variant_id=9,
            quantity=2, price=125
        ))
        db.session.commit()
        return order.id


def test_cancel_order_uses_stable_restore_operation_and_is_repeat_safe(client, app, monkeypatch):
    order_id = _order(app)
    calls = []
    app.config["PRODUCT_BASE_URL"] = "https://product-service.test"

    def fake_post(url, json, headers, timeout):
        calls.append((url, json))
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr("app.services.order_service.requests.post", fake_post)
    headers = _headers(app)

    first = client.patch(f"/api/orders/{order_id}/cancel", headers=headers)
    second = client.patch(f"/api/orders/{order_id}/cancel", headers=headers)

    assert first.status_code == 200
    assert first.get_json()["stock_restored"] is True
    assert second.status_code == 200
    assert len(calls) == 1
    assert calls[0][0] == "https://product-service.test/api/v1/products/restore-stock"
    assert calls[0][1]["operation_id"] == f"order:{order_id}:restore"

    with app.app_context():
        order = db.session.get(Order, order_id)
        assert order.status == "cancelled"
        assert order.stock_restored is True


def test_cancel_order_does_not_mark_cancelled_when_product_service_fails(client, app, monkeypatch):
    order_id = _order(app)

    def failed_post(url, json, headers, timeout):
        return SimpleNamespace(status_code=503)

    monkeypatch.setattr("app.services.order_service.requests.post", failed_post)
    response = client.patch(f"/api/orders/{order_id}/cancel", headers=_headers(app))

    assert response.status_code == 502
    with app.app_context():
        order = db.session.get(Order, order_id)
        assert order.status == "placed"
        assert order.stock_restored is False
