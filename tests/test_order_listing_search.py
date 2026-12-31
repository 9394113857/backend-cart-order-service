from datetime import datetime, timedelta

from flask_jwt_extended import create_access_token

from app.extensions import db
from app.models.order import Order
from app.models.order_item import OrderItem


def _headers(app, user_id="123"):
    with app.app_context():
        token = create_access_token(identity=user_id)
    return {"Authorization": f"Bearer {token}"}


def _create_order(user_id, status, item_specs, created_at=None):
    order = Order(
        user_id=user_id,
        contact="9999999999",
        address="Test address",
        total_price=sum(item["price"] * item["quantity"] for item in item_specs),
        status=status,
        payment_method="cash_on_delivery",
        stock_restored=False,
        created_at=created_at or datetime.utcnow()
    )
    db.session.add(order)
    db.session.flush()

    for item in item_specs:
        db.session.add(OrderItem(
            order_id=order.id,
            product_id=item.get("product_id", 1),
            variant_id=item.get("variant_id", 1),
            product_name=item.get("product_name"),
            color=item.get("color"),
            quantity=item["quantity"],
            price=item["price"]
        ))

    db.session.commit()
    return order.id


def test_order_list_includes_snapshot_item_names_variants_and_prices(app, client):
    with app.app_context():
        order_id = _create_order(123, "placed", [{
            "product_id": 21,
            "variant_id": 4,
            "product_name": "Gaming Laptop Pro",
            "color": "Silver",
            "quantity": 2,
            "price": 75000
        }])

    response = client.get("/api/orders/?page=1&size=5", headers=_headers(app))

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["pagination"]["total_records"] == 1
    assert payload["orders"][0]["order_id"] == order_id
    assert payload["orders"][0]["items"] == [{
        "product_id": 21,
        "variant_id": 4,
        "product_name": "Gaming Laptop Pro",
        "color": "Silver",
        "quantity": 2,
        "price": 75000
    }]


def test_order_search_matches_order_id_product_name_and_variant_color(app, client):
    with app.app_context():
        order_id = _create_order(123, "placed", [{
            "product_id": 21,
            "variant_id": 4,
            "product_name": "Gaming Laptop Pro",
            "color": "Silver",
            "quantity": 1,
            "price": 75000
        }])
        _create_order(123, "cancelled", [{
            "product_name": "Wireless Mouse",
            "color": "Black",
            "quantity": 1,
            "price": 1500
        }])

    for term in (str(order_id), "gaming laptop", "silver"):
        response = client.get(
            f"/api/orders/?search={term}",
            headers=_headers(app)
        )
        assert response.status_code == 200
        assert [order["order_id"] for order in response.get_json()["orders"]] == [order_id]


def test_order_search_and_status_filter_keep_customer_ownership(app, client):
    with app.app_context():
        own_order_id = _create_order(123, "placed", [{
            "product_name": "Gaming Laptop Pro",
            "color": "Silver",
            "quantity": 1,
            "price": 75000
        }])
        _create_order(456, "placed", [{
            "product_name": "Gaming Laptop Pro",
            "color": "Black",
            "quantity": 1,
            "price": 75000
        }])

    response = client.get(
        "/api/orders/?status=placed&search=Gaming",
        headers=_headers(app, "123")
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert [order["order_id"] for order in payload["orders"]] == [own_order_id]
    assert payload["pagination"]["total_records"] == 1


def test_order_list_paginates_after_status_and_search_filters(app, client):
    with app.app_context():
        for index in range(7):
            _create_order(123, "placed" if index < 6 else "cancelled", [{
                "product_name": f"Gaming Laptop Model {index}",
                "color": "Silver",
                "quantity": 1,
                "price": 1000 + index
            }], created_at=datetime.utcnow() + timedelta(seconds=index))

    first = client.get(
        "/api/orders/?status=placed&search=Gaming&page=1&size=2",
        headers=_headers(app)
    ).get_json()
    second = client.get(
        "/api/orders/?status=placed&search=Gaming&page=2&size=2",
        headers=_headers(app)
    ).get_json()

    assert len(first["orders"]) == 2
    assert len(second["orders"]) == 2
    assert first["pagination"]["total_records"] == 6
    assert first["pagination"]["total_pages"] == 3
    assert first["pagination"]["has_next"] is True
    assert second["pagination"]["has_prev"] is True
    assert {o["order_id"] for o in first["orders"]}.isdisjoint(
        {o["order_id"] for o in second["orders"]}
    )


def test_order_search_returns_empty_result_without_leaking_other_customer_orders(app, client):
    with app.app_context():
        _create_order(456, "placed", [{
            "product_name": "Private Gaming Laptop",
            "color": "Black",
            "quantity": 1,
            "price": 75000
        }])

    response = client.get(
        "/api/orders/?search=Private",
        headers=_headers(app, "123")
    )

    assert response.status_code == 200
    assert response.get_json()["orders"] == []
    assert response.get_json()["pagination"]["total_records"] == 0


def test_order_id_filter_returns_only_the_requested_customer_order(app, client):
    with app.app_context():
        own_order_id = _create_order(123, "placed", [{
            "product_name": "Gaming Laptop Pro",
            "color": "Silver",
            "quantity": 1,
            "price": 75000
        }])
        _create_order(123, "placed", [{
            "product_name": "Wireless Mouse",
            "color": "Black",
            "quantity": 1,
            "price": 1500
        }])
        other_customer_order_id = _create_order(456, "placed", [{
            "product_name": "Private Laptop",
            "color": "Black",
            "quantity": 1,
            "price": 90000
        }])

    response = client.get(
        f"/api/orders/?order_id={own_order_id}",
        headers=_headers(app, "123")
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert [order["order_id"] for order in payload["orders"]] == [own_order_id]
    assert payload["pagination"]["total_records"] == 1

    unauthorized = client.get(
        f"/api/orders/?order_id={other_customer_order_id}",
        headers=_headers(app, "123")
    )
    assert unauthorized.status_code == 200
    assert unauthorized.get_json()["orders"] == []
    assert unauthorized.get_json()["pagination"]["total_records"] == 0
