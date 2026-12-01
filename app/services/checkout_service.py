from flask import jsonify, current_app, request
import requests

from ..extensions import db
from ..models.cart_item import CartItem
from ..models.order import Order
from ..models.order_item import OrderItem

from .order_event_service import OrderEventService
from .invoice_history_service import InvoiceHistoryService
from .order_analytics_service import OrderAnalyticsService
from .post_order_service import PostOrderService


class CheckoutService:

    @staticmethod
    def checkout(user_id, data):
        contact = str(data.get("contact") or "").strip()
        address = str(data.get("address") or "").strip()
        checkout_request_id = str(data.get("checkout_request_id") or "").strip()
        if not contact or not address or not checkout_request_id:
            return jsonify({
                "error": "contact, address and checkout_request_id are required"
            }), 400
        if len(contact) > 20 or len(address) > 500 or len(checkout_request_id) != 36:
            return jsonify({"error": "contact, address or checkout_request_id is invalid"}), 400

        try:
            # The client-generated reference uniquely identifies one explicit
            # confirmation attempt. It is the only key used to resolve retries.
            existing_order = Order.query.filter_by(
                user_id=user_id, checkout_request_id=checkout_request_id
            ).with_for_update().first()

            if existing_order:
                if existing_order.contact != contact or existing_order.address != address:
                    return jsonify({"error": "checkout_request_id was already used with different details"}), 409
                if existing_order.status == "placed":
                    return jsonify({
                        "order_id": existing_order.id,
                        "status": "placed",
                        "total_price": existing_order.total_price,
                        "message": "This checkout was already completed."
                    }), 200
                if existing_order.status != "processing":
                    return jsonify({
                        "error": "This checkout request cannot be retried",
                        "order_id": existing_order.id,
                        "status": existing_order.status
                    }), 409

            cart_items = CartItem.query.filter_by(user_id=user_id).order_by(
                CartItem.id
            ).with_for_update().all()

            if existing_order:
                order = existing_order
                existing_items = OrderItem.query.filter_by(order_id=order.id).all()
                existing_signature = sorted(
                    (i.product_id, i.variant_id, i.quantity, i.price) for i in existing_items
                )
                current_signature = sorted(
                    (c.product_id, c.variant_id, c.quantity, c.price) for c in cart_items
                )
                if cart_items and current_signature != existing_signature:
                    return jsonify({
                        "error": "Cart changed after this checkout was started. Review the cart and start a new checkout."
                    }), 409
                if not existing_items:
                    return jsonify({"error": "Stored checkout items are missing"}), 409
            else:
                if not cart_items:
                    return jsonify({"error": "Cart is empty"}), 400

                order = Order(
                    user_id=user_id,
                    checkout_request_id=checkout_request_id,
                    total_price=sum(c.price * c.quantity for c in cart_items),
                    contact=contact,
                    address=address,
                    status="processing",
                    stock_restored=False
                )
                db.session.add(order)
                db.session.flush()

                for item in cart_items:
                    db.session.add(OrderItem(
                        order_id=order.id,
                        product_id=item.product_id,
                        variant_id=item.variant_id,
                        quantity=item.quantity,
                        price=item.price
                    ))
                db.session.commit()

            order_items = OrderItem.query.filter_by(order_id=order.id).all()
            payload = {
                "operation_id": f"order:{order.id}:checkout",
                "items": [
                    {
                        "product_id": item.product_id,
                        "variant_id": item.variant_id,
                        "quantity": item.quantity
                    }
                    for item in order_items
                ]
            }

            try:
                response = requests.post(
                    f"{current_app.config['PRODUCT_BASE_URL']}/api/v1/products/decrease-stock",
                    json=payload,
                    headers={"Authorization": request.headers.get("Authorization")},
                    timeout=8
                )
            except requests.RequestException:
                db.session.rollback()
                return jsonify({
                    "error": "Checkout is still processing. Retry the same checkout confirmation safely.",
                    "order_id": order.id,
                    "status": "processing"
                }), 503

            if response.status_code != 200:
                if response.status_code in (400, 401, 403, 404):
                    order.status = "failed"
                    db.session.commit()
                    return jsonify({
                        "error": (response.json() if response.headers.get("Content-Type", "").startswith("application/json") else {}).get("error", "Stock validation failed"),
                        "order_id": order.id,
                        "status": "failed"
                    }), 400
                db.session.rollback()
                return jsonify({
                    "error": "Stock update could not be confirmed. Retry checkout safely.",
                    "order_id": order.id,
                    "status": "processing"
                }), 503

            order.status = "placed"
            for item in cart_items:
                db.session.delete(item)
            db.session.commit()

            OrderEventService.create_event(order.id, "ORDER_PLACED")
            InvoiceHistoryService.create_record(order.id, "CREATED")
            OrderAnalyticsService.create_record(order.id, order.total_price, order.status)
            PostOrderService.process_order_files(order.id, order.total_price, order.status)

            return jsonify({
                "order_id": order.id,
                "status": "placed",
                "total_price": order.total_price
            }), 201

        except Exception:
            db.session.rollback()
            current_app.logger.exception("Checkout error")
            return jsonify({"error": "Checkout could not be completed"}), 500
