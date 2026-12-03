import requests
from datetime import datetime, timedelta
from flask import jsonify, current_app, request
from ..extensions import db
from ..models.cart_item import CartItem
from ..models.order import Order


class CartService:
    # A checkout that has not progressed for this long is treated as abandoned
    # for cart-edit locking. Checkout retries remain idempotent via checkout_request_id.
    CHECKOUT_LOCK_TTL_MINUTES = 15

    @staticmethod
    def _has_active_checkout(user_id):
        cutoff = datetime.utcnow() - timedelta(minutes=CartService.CHECKOUT_LOCK_TTL_MINUTES)
        return Order.query.filter(
            Order.user_id == user_id,
            Order.status == "processing",
            Order.created_at.isnot(None),
            Order.created_at >= cutoff
        ).first() is not None

    @staticmethod
    def _variant_stock(product_id, variant_id):
        """Read authoritative variant stock from Product Service."""
        try:
            response = requests.get(
                f"{current_app.config['PRODUCT_BASE_URL']}/api/v1/products/{product_id}",
                headers={"Authorization": request.headers.get("Authorization")},
                timeout=6
            )
        except requests.RequestException:
            return None, (jsonify({"error": "Product stock could not be checked. Please retry."}), 503)

        if response.status_code != 200:
            return None, (jsonify({"error": "Product stock could not be checked.", "product_service_status": response.status_code}), 502)

        product = response.json()
        variant = next(
            (v for v in product.get("variants", []) if int(v.get("variant_id", v.get("id", 0))) == int(variant_id)),
            None
        )
        if not variant:
            return None, (jsonify({"error": "Selected product variant was not found"}), 404)
        try:
            return max(0, int(variant.get("stock", 0))), None
        except (TypeError, ValueError):
            return None, (jsonify({"error": "Product returned an invalid stock quantity"}), 502)

    @staticmethod
    def _validate_stock(user_id, product_id, variant_id, requested_quantity, exclude_cart_item_id=None):
        stock, error = CartService._variant_stock(product_id, variant_id)
        if error:
            return error
        query = CartItem.query.filter_by(
            user_id=user_id, product_id=product_id, variant_id=variant_id
        )
        if exclude_cart_item_id is not None:
            query = query.filter(CartItem.id != exclude_cart_item_id)
        already_in_cart = sum(item.quantity for item in query.all())
        if already_in_cart + requested_quantity > stock:
            return jsonify({
                "error": "Requested quantity exceeds available stock",
                "available_stock": stock,
                "already_in_cart": already_in_cart,
                "maximum_quantity": max(0, stock - already_in_cart)
            }), 409
        return None

    @staticmethod
    def add_to_cart(user_id, data):
        required = ("product_id", "variant_id", "name", "color", "price", "quantity")
        if not isinstance(data, dict) or any(key not in data for key in required):
            return jsonify({"error": "product_id, variant_id, name, color, price and quantity are required"}), 400

        try:
            product_id = int(data["product_id"])
            variant_id = int(data["variant_id"])
            quantity = int(data["quantity"])
            price = float(data["price"])
        except (TypeError, ValueError):
            return jsonify({"error": "product_id, variant_id, price and quantity must be valid numbers"}), 400
        if isinstance(data.get("quantity"), bool) or quantity < 1 or price < 0:
            return jsonify({"error": "quantity must be positive and price cannot be negative"}), 400

        existing = CartItem.query.filter_by(
            user_id=user_id, product_id=product_id, variant_id=variant_id
        ).with_for_update().first()
        next_quantity = (existing.quantity if existing else 0) + quantity
        stock_error = CartService._validate_stock(
            user_id, product_id, variant_id, next_quantity,
            exclude_cart_item_id=existing.id if existing else None
        )
        if stock_error:
            return stock_error

        try:
            if existing:
                existing.quantity = next_quantity
                existing.name = str(data["name"])
                existing.color = str(data["color"])
                existing.price = price
                item = existing
            else:
                item = CartItem(
                    user_id=user_id,
                    product_id=product_id,
                    variant_id=variant_id,
                    name=str(data["name"]),
                    color=str(data["color"]),
                    price=price,
                    quantity=quantity
                )
                db.session.add(item)
            db.session.commit()
        except Exception:
            db.session.rollback()
            return jsonify({"error": "Cart item could not be added"}), 500

        return jsonify({
            "message": "Added to cart",
            "cart_item_id": item.id,
            "quantity": item.quantity
        }), 201

    @staticmethod
    def get_cart(user_id):
        items = CartItem.query.filter_by(user_id=user_id).order_by(CartItem.id).all()
        return jsonify([
            {
                "cart_item_id": i.id,
                "product_id": i.product_id,
                "variant_id": i.variant_id,
                "name": i.name,
                "color": i.color,
                "price": i.price,
                "quantity": i.quantity
            }
            for i in items
        ]), 200

    @staticmethod
    def update_cart_item(user_id, cart_item_id, data):
        quantity = data.get("quantity") if isinstance(data, dict) else None
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            return jsonify({"error": "quantity must be a positive integer; use DELETE to remove the item"}), 400

        item = CartItem.query.filter_by(id=cart_item_id, user_id=user_id).with_for_update().first()
        if item is None:
            return jsonify({"error": "Cart item not found"}), 404

        if CartService._has_active_checkout(user_id):
            return jsonify({"error": "Cart cannot be changed while checkout is processing"}), 409

        stock_error = CartService._validate_stock(
            user_id, item.product_id, item.variant_id, quantity,
            exclude_cart_item_id=item.id
        )
        if stock_error:
            return stock_error

        item.quantity = quantity
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            return jsonify({"error": "Cart item quantity could not be updated"}), 500

        return jsonify({
            "message": "Cart quantity updated",
            "item": {
                "cart_item_id": item.id,
                "product_id": item.product_id,
                "variant_id": item.variant_id,
                "name": item.name,
                "color": item.color,
                "price": item.price,
                "quantity": item.quantity
            }
        }), 200

    @staticmethod
    def remove_cart_item(user_id, cart_item_id):
        item = CartItem.query.filter_by(id=cart_item_id, user_id=user_id).with_for_update().first()
        if item is None:
            return jsonify({"error": "Cart item not found"}), 404

        if Order.query.filter_by(user_id=user_id, status="processing").first():
            return jsonify({"error": "Cart cannot be changed while checkout is processing"}), 409

        try:
            db.session.delete(item)
            db.session.commit()
        except Exception:
            db.session.rollback()
            return jsonify({"error": "Cart item could not be removed"}), 500

        return jsonify({"message": "Cart item removed", "cart_item_id": cart_item_id}), 200
