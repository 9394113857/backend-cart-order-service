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
        payment_method = str(data.get("payment_method") or "cash_on_delivery").strip()
        raw_selected_ids = data.get("selected_cart_item_ids")

        if not contact or not address or not checkout_request_id:
            return jsonify({"error": "contact, address and checkout_request_id are required"}), 400
        if len(contact) > 20 or len(address) > 500 or len(checkout_request_id) != 36:
            return jsonify({"error": "contact, address or checkout_request_id is invalid"}), 400
        if payment_method not in ("cash_on_delivery", "demo_upi"):
            return jsonify({"error": "Unsupported payment method"}), 400

        selected_ids = None
        if raw_selected_ids is not None:
            if not isinstance(raw_selected_ids, list) or not raw_selected_ids:
                return jsonify({"error": "selected_cart_item_ids must be a non-empty array"}), 400
            try:
                if any(isinstance(value, bool) for value in raw_selected_ids):
                    raise ValueError()
                selected_ids = [int(value) for value in raw_selected_ids]
                if any(value <= 0 for value in selected_ids) or len(set(selected_ids)) != len(selected_ids):
                    raise ValueError()
            except (TypeError, ValueError):
                return jsonify({"error": "selected_cart_item_ids must contain unique positive cart item IDs"}), 400

        try:
            existing_order = Order.query.filter_by(
                user_id=user_id, checkout_request_id=checkout_request_id
            ).with_for_update().first()

            if existing_order:
                if (existing_order.contact != contact or
                    existing_order.address != address or
                    (existing_order.payment_method or "cash_on_delivery") != payment_method):
                    return jsonify({"error": "checkout_request_id was already used with different checkout details"}), 409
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

            all_cart_items = CartItem.query.filter_by(user_id=user_id).order_by(
                CartItem.id
            ).with_for_update().all()

            if existing_order:
                # The persisted order items are the immutable checkout snapshot.
                # A retry must not depend on the current cart: the customer may
                # have edited it after the original stock request timed out.
                order = existing_order
                order_items = OrderItem.query.filter_by(order_id=order.id).order_by(
                    OrderItem.id
                ).all()
                if not order_items:
                    return jsonify({"error": "Stored checkout items are missing"}), 409
                cart_items = all_cart_items
            else:
                if selected_ids is None:
                    cart_items = all_cart_items
                else:
                    by_id = {item.id: item for item in all_cart_items}
                    if any(item_id not in by_id for item_id in selected_ids):
                        return jsonify({"error": "One or more selected cart items are no longer available"}), 409
                    cart_items = [by_id[item_id] for item_id in selected_ids]

                if not cart_items:
                    return jsonify({"error": "No items selected for checkout"}), 400

                order = Order(
                    user_id=user_id,
                    checkout_request_id=checkout_request_id,
                    total_price=sum(c.price * c.quantity for c in cart_items),
                    contact=contact,
                    address=address,
                    payment_method=payment_method,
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
                        product_name=item.name,
                        color=item.color,
                        quantity=item.quantity,
                        price=item.price
                    ))
                db.session.commit()
                order_items = OrderItem.query.filter_by(order_id=order.id).order_by(
                    OrderItem.id
                ).all()

            payload = {
                "operation_id": f"order:{order.id}:checkout",
                "items": [
                    {"product_id": item.product_id, "variant_id": item.variant_id, "quantity": item.quantity}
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
                    body = response.json() if response.headers.get("Content-Type", "").startswith("application/json") else {}
                    return jsonify({
                        "error": body.get("error", "Stock validation failed"),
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

            # Remove only cart rows that still exactly match this order's
            # persisted snapshot. If the customer changed quantity or added
            # another item while a timed-out checkout was pending, preserve it.
            remaining_cart_items = list(cart_items)
            for order_item in order_items:
                matching_index = next((
                    index for index, cart_item in enumerate(remaining_cart_items)
                    if cart_item.product_id == order_item.product_id
                    and cart_item.variant_id == order_item.variant_id
                    and cart_item.quantity == order_item.quantity
                    and cart_item.price == order_item.price
                ), None)
                if matching_index is not None:
                    db.session.delete(remaining_cart_items.pop(matching_index))

            db.session.commit()

            OrderEventService.create_event(order.id, "ORDER_PLACED")
            InvoiceHistoryService.create_record(order.id, "CREATED")
            OrderAnalyticsService.create_record(order.id, order.total_price, order.status)
            PostOrderService.process_order_files(order.id, order.total_price, order.status)

            return jsonify({
                "order_id": order.id,
                "status": "placed",
                "total_price": order.total_price,
                "payment_method": order.payment_method
            }), 201

        except Exception:
            db.session.rollback()
            current_app.logger.exception("Checkout error")
            return jsonify({"error": "Checkout could not be completed"}), 500
