from flask import jsonify
from ..extensions import db
from ..models.cart_item import CartItem
from ..models.order import Order


class CartService:

    @staticmethod
    def add_to_cart(user_id, data):
        required = ("product_id", "variant_id", "name", "color", "price", "quantity")
        if not isinstance(data, dict) or any(key not in data for key in required):
            return jsonify({"error": "product_id, variant_id, name, color, price and quantity are required"}), 400

        quantity = data.get("quantity")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            return jsonify({"error": "quantity must be a positive integer"}), 400

        item = CartItem(
            user_id=user_id,
            product_id=data["product_id"],
            variant_id=data["variant_id"],
            name=data["name"],
            color=data["color"],
            price=data["price"],
            quantity=quantity
        )

        try:
            db.session.add(item)
            db.session.commit()
        except Exception:
            db.session.rollback()
            return jsonify({"error": "Cart item could not be added"}), 500

        return jsonify({"message": "Added to cart", "cart_item_id": item.id}), 201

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
            return jsonify({"error": "quantity must be a positive integer"}), 400

        item = CartItem.query.filter_by(
            id=cart_item_id,
            user_id=user_id
        ).with_for_update().first()

        if item is None:
            return jsonify({"error": "Cart item not found"}), 404

        # Lock the cart row before checking checkout state. Checkout locks the
        # same rows while creating its processing order, so a mutation that
        # waits behind checkout observes that processing order and is rejected.
        if Order.query.filter_by(user_id=user_id, status="processing").first():
            return jsonify({"error": "Cart cannot be changed while checkout is processing"}), 409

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
        item = CartItem.query.filter_by(
            id=cart_item_id,
            user_id=user_id
        ).with_for_update().first()

        if item is None:
            return jsonify({"error": "Cart item not found"}), 404

        # The cart row is locked above before this state check, matching the
        # lock order used by checkout and preventing an acknowledged mutation
        # from being silently discarded by an in-flight checkout.
        if Order.query.filter_by(user_id=user_id, status="processing").first():
            return jsonify({"error": "Cart cannot be changed while checkout is processing"}), 409

        try:
            db.session.delete(item)
            db.session.commit()
        except Exception:
            db.session.rollback()
            return jsonify({"error": "Cart item could not be removed"}), 500

        return jsonify({
            "message": "Cart item removed",
            "cart_item_id": cart_item_id
        }), 200
