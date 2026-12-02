from flask import Blueprint, request
from flask_jwt_extended import jwt_required, get_jwt_identity

from ..services.cart_service import CartService

cart_bp = Blueprint("cart", __name__)


# ============================================================
# ADD TO CART
# ============================================================
@cart_bp.post("/")
@jwt_required()
def add_to_cart():
    user_id = get_jwt_identity()
    data = request.get_json() or {}
    return CartService.add_to_cart(user_id, data)


# ============================================================
# GET CART
# ============================================================
@cart_bp.get("/")
@jwt_required()
def get_cart():
    user_id = get_jwt_identity()
    return CartService.get_cart(user_id)


# ============================================================
# UPDATE CART ITEM QUANTITY
# ============================================================
@cart_bp.patch("/<int:cart_item_id>")
@jwt_required()
def update_cart_item(cart_item_id):
    user_id = get_jwt_identity()
    data = request.get_json() or {}
    return CartService.update_cart_item(user_id, cart_item_id, data)


# ============================================================
# REMOVE CART ITEM
# ============================================================
@cart_bp.delete("/<int:cart_item_id>")
@jwt_required()
def remove_cart_item(cart_item_id):
    user_id = get_jwt_identity()
    return CartService.remove_cart_item(user_id, cart_item_id)
