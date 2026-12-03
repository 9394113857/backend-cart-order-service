from datetime import datetime, timedelta

from flask_jwt_extended import create_access_token

from app.extensions import db
from app.models.cart_item import CartItem
from app.models.order import Order


def _headers(app, user_id):
    with app.app_context():
        token = create_access_token(identity=str(user_id))
    return {"Authorization": f"Bearer {token}"}


def _add_item(app, user_id=123, quantity=2):
    with app.app_context():
        item = CartItem(
            user_id=user_id,
            product_id=7,
            variant_id=9,
            name="Test item",
            color="Black",
            price=125,
            quantity=quantity
        )
        db.session.add(item)
        db.session.commit()
        return item.id


def test_update_cart_item_quantity(client, app, monkeypatch):
    monkeypatch.setattr(
        "app.services.cart_service.CartService._variant_stock",
        lambda product_id, variant_id: (10, None)
    )
    item_id = _add_item(app)
    response = client.patch(
        f"/api/cart/{item_id}",
        json={"quantity": 4},
        headers=_headers(app, 123)
    )

    assert response.status_code == 200
    assert response.get_json()["item"]["quantity"] == 4

    with app.app_context():
        assert db.session.get(CartItem, item_id).quantity == 4


def test_update_cart_item_rejects_zero_negative_and_non_integer(client, app):
    item_id = _add_item(app)
    headers = _headers(app, 123)

    for quantity in (0, -1, 1.5, True, "3"):
        response = client.patch(
            f"/api/cart/{item_id}",
            json={"quantity": quantity},
            headers=headers
        )
        assert response.status_code == 400


def test_update_cart_item_cannot_modify_another_users_item(client, app):
    item_id = _add_item(app, user_id=123)
    response = client.patch(
        f"/api/cart/{item_id}",
        json={"quantity": 3},
        headers=_headers(app, 456)
    )
    assert response.status_code == 404

    with app.app_context():
        assert db.session.get(CartItem, item_id).quantity == 2


def test_remove_cart_item(client, app):
    item_id = _add_item(app)
    response = client.delete(
        f"/api/cart/{item_id}",
        headers=_headers(app, 123)
    )

    assert response.status_code == 200
    assert response.get_json()["cart_item_id"] == item_id

    with app.app_context():
        assert db.session.get(CartItem, item_id) is None


def test_remove_cart_item_cannot_remove_another_users_item(client, app):
    item_id = _add_item(app, user_id=123)
    response = client.delete(
        f"/api/cart/{item_id}",
        headers=_headers(app, 456)
    )
    assert response.status_code == 404

    with app.app_context():
        assert db.session.get(CartItem, item_id) is not None


def test_cart_mutations_require_authentication(client, app):
    item_id = _add_item(app)

    assert client.patch(
        f"/api/cart/{item_id}",
        json={"quantity": 3}
    ).status_code == 401
    assert client.delete(f"/api/cart/{item_id}").status_code == 401



def _add_processing_order(app, user_id=123, created_at=None):
    with app.app_context():
        order = Order(
            user_id=user_id,
            checkout_request_id="12345678-1234-4234-8234-123456789012",
            contact="9876543210",
            address="Test address",
            total_price=250,
            status="processing",
            created_at=created_at or datetime.utcnow()
        )
        db.session.add(order)
        db.session.commit()
        return order.id


def test_update_cart_item_rejected_during_processing_checkout(client, app):
    item_id = _add_item(app)
    _add_processing_order(app)

    response = client.patch(
        f"/api/cart/{item_id}",
        json={"quantity": 3},
        headers=_headers(app, 123)
    )

    assert response.status_code == 409
    assert "checkout is processing" in response.get_json()["error"].lower()

    with app.app_context():
        assert db.session.get(CartItem, item_id).quantity == 2


def test_update_cart_item_allowed_when_processing_checkout_is_stale(client, app, monkeypatch):
    monkeypatch.setattr(
        "app.services.cart_service.CartService._variant_stock",
        lambda product_id, variant_id: (10, None)
    )
    item_id = _add_item(app)
    _add_processing_order(app, created_at=datetime.utcnow() - timedelta(minutes=16))

    response = client.patch(
        f"/api/cart/{item_id}",
        json={"quantity": 3},
        headers=_headers(app, 123)
    )

    assert response.status_code == 200
    assert response.get_json()["item"]["quantity"] == 3


def test_remove_cart_item_rejected_during_processing_checkout(client, app):
    item_id = _add_item(app)
    _add_processing_order(app)

    response = client.delete(
        f"/api/cart/{item_id}",
        headers=_headers(app, 123)
    )

    assert response.status_code == 409
    assert "checkout is processing" in response.get_json()["error"].lower()

    with app.app_context():
        assert db.session.get(CartItem, item_id) is not None


def test_remove_cart_item_allowed_when_processing_checkout_is_stale(client, app):
    item_id = _add_item(app)
    _add_processing_order(app, created_at=datetime.utcnow() - timedelta(minutes=16))

    response = client.delete(
        f"/api/cart/{item_id}",
        headers=_headers(app, 123)
    )

    assert response.status_code == 200
    assert response.get_json()["cart_item_id"] == item_id

    with app.app_context():
        assert db.session.get(CartItem, item_id) is None


def test_update_cart_item_rejects_quantity_above_variant_stock(client, app, monkeypatch):
    item_id = _add_item(app)
    monkeypatch.setattr(
        "app.services.cart_service.CartService._variant_stock",
        lambda product_id, variant_id: (3, None)
    )
    response = client.patch(
        f"/api/cart/{item_id}",
        json={"quantity": 4},
        headers=_headers(app, 123)
    )
    assert response.status_code == 409
    assert response.get_json()["maximum_quantity"] == 3
