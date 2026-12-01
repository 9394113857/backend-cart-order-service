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
        if not contact or not address:
            return jsonify({"error": "contact and address are required"}), 400
        if len(contact) > 20 or len(address) > 500:
            return jsonify({"error": "contact or address is too long"}), 400

        try:
            cart_items = CartItem.query.filter_by(user_id=user_id).order_by(CartItem.id).with_for_update().all()

            # A successful checkout may have committed and emptied the cart
            # even when its HTTP response was lost. On an empty-cart retry,
            # return the latest matching placed order instead of reporting
            # "Cart is empty". If the customer has added new items, continue
            # with a new checkout as usual.
            if not cart_items:
                completed_order = Order.query.filter_by(
                    user_id=user_id, status="placed", contact=contact, address=address
                ).order_by(Order.created_at.desc()).first()
                if completed_order:
                    return jsonify({
                        "order_id": completed_order.id,
                        "status": "placed",
                        "total_price": completed_order.total_price,
                        "message": "This checkout was already completed."
                    }), 200
                return jsonify({"error": "Cart is empty"}), 400

            cart_signature = sorted(
                (c.product_id, c.variant_id, c.quantity, c.price) for c in cart_items
            )

            # A processing order is a durable retry record. If the previous request
            # timed out after Product Service committed stock, reuse its order ID
            # and therefore the same Product Service idempotency key.
            order = Order.query.filter_by(
                user_id=user_id, status="processing", contact=contact, address=address
            ).order_by(Order.created_at.desc()).with_for_update().first()

            if order:
                existing_items = OrderItem.query.filter_by(order_id=order.id).all()
                existing_signature = sorted(
                    (i.product_id, i.variant_id, i.quantity, i.price) for i in existing_items
                )
                if existing_signature != cart_signature:
                    order = None

            if not order:
                order = Order(
                    user_id=user_id,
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

            payload = {
                "operation_id": f"order:{order.id}:checkout",
                "items": [
                    {
                        "product_id": item.product_id,
                        "variant_id": item.variant_id,
                        "quantity": item.quantity
                    }
                    for item in OrderItem.query.filter_by(order_id=order.id).all()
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
                # Keep the durable processing order so the same request can be
                # retried with the same idempotency key.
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

            # Stock mutation is idempotent at Product Service. If this commit
            # fails, a retry reuses the processing order and same operation key.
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

        except Exception as exc:
            db.session.rollback()
            current_app.logger.exception("Checkout error")
            return jsonify({"error": "Checkout could not be completed"}), 500
