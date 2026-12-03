from flask import jsonify, request, Response, current_app
import requests
import csv
from io import StringIO

from ..extensions import db
from ..models.order import Order
from ..models.order_item import OrderItem

from .order_event_service import OrderEventService
from .invoice_history_service import InvoiceHistoryService
from .order_analytics_service import OrderAnalyticsService


# ============================================================
# ORDER SERVICE
# ============================================================

class OrderService:

    # ========================================================
    # GET ALL ORDERS OF A USER
    # ========================================================
    @staticmethod
    def get_orders(user_id):

        page = max(1, request.args.get("page", 1, type=int))

        # Keep order-history queries bounded even if a client requests a huge page.
        size = min(50, max(1, request.args.get("size", 10, type=int)))

        status = request.args.get("status")

        order_id = request.args.get(
            "order_id",
            type=int
        )

        print(f"PAGE={page}")
        print(f"SIZE={size}")
        print(f"STATUS={status}")
        print(f"ORDER_ID={order_id}")

        # Base query
        query = Order.query.filter_by(
            user_id=user_id
        )

        # Optional status filter
        if status:
            query = query.filter(
                Order.status == status
            )

        # Optional order id filter
        if order_id:
            query = query.filter(
                Order.id == order_id
            )

        # Pagination
        pagination = query.order_by(
            Order.created_at.desc()
        ).paginate(
            page=page,
            per_page=size,
            error_out=False
        )

        orders = pagination.items

        print(f"TOTAL_ORDERS={pagination.total}")

        return jsonify({
            "orders": [
                {
                    "order_id": order.id,
                    "status": order.status,
                    "total_price": order.total_price,
                    "payment_method": order.payment_method,
                    "created_at": order.created_at
                }
                for order in orders
            ],
            "pagination": {
                "page": pagination.page,
                "size": pagination.per_page,
                "total_records": pagination.total,
                "total_pages": pagination.pages,
                "has_next": pagination.has_next,
                "has_prev": pagination.has_prev
            }
        }), 200

    # ========================================================
    # GET SINGLE ORDER DETAILS
    # ========================================================
    @staticmethod
    def get_order_details(user_id, order_id):

        order = Order.query.filter_by(
            id=order_id,
            user_id=user_id
        ).first_or_404()

        items = OrderItem.query.filter_by(
            order_id=order.id
        ).all()

        return jsonify({
            "order_id": order.id,
            "status": order.status,
            "total_price": order.total_price,
            "payment_method": order.payment_method,
            "contact": order.contact,
            "address": order.address,
            "created_at": order.created_at,
            "items": [
                {
                    "product_id": item.product_id,
                    "variant_id": item.variant_id,
                    "product_name": item.product_name,
                    "color": item.color,
                    "quantity": item.quantity,
                    "price": item.price
                }
                for item in items
            ]
        }), 200

    # ========================================================
    # CANCEL ORDER
    # ========================================================
    @staticmethod
    def cancel_order(user_id, order_id):

        # Lock the order row so concurrent cancellation requests serialize.
        order = Order.query.filter_by(
            id=order_id,
            user_id=user_id
        ).with_for_update().first_or_404()

        if order.status == "cancelled":
            return jsonify({
                "message": "Order is already cancelled",
                "order_id": order.id,
                "status": order.status,
                "stock_restored": bool(order.stock_restored)
            }), 200

        if order.status != "placed":
            return jsonify({
                "error": "Order cannot be cancelled",
                "status": order.status
            }), 400

        if order.stock_restored:
            # Defensive repair for a previously interrupted status update.
            order.status = "cancelled"
            db.session.commit()
            return jsonify({
                "message": "Order cancelled",
                "order_id": order.id,
                "status": order.status,
                "stock_restored": True
            }), 200

        items = OrderItem.query.filter_by(order_id=order.id).all()
        if not items:
            return jsonify({"error": "Order has no items to restore"}), 400

        payload = {
            "operation_id": f"order:{order.id}:restore",
            "items": [
                {
                    "product_id": item.product_id,
                    "variant_id": item.variant_id,
                    "quantity": item.quantity
                }
                for item in items
            ]
        }

        try:
            response = requests.post(
                f"{current_app.config['PRODUCT_BASE_URL']}/api/v1/products/restore-stock",
                json=payload,
                headers={
                    "Authorization": request.headers.get("Authorization")
                },
                timeout=8
            )
        except requests.RequestException:
            db.session.rollback()
            return jsonify({
                "error": "Stock restoration could not be confirmed. Please retry cancellation."
            }), 503

        if response.status_code != 200:
            db.session.rollback()
            return jsonify({
                "error": "Stock restore failed",
                "product_service_status": response.status_code
            }), 502

        # Product Service stores operation_id durably. If this DB commit fails,
        # a retry replays the same operation_id and cannot increment stock twice.
        order.stock_restored = True
        order.status = "cancelled"

        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            return jsonify({
                "error": "Stock was restored; order status update is pending. Retry cancellation safely."
            }), 503

        OrderEventService.create_event(order.id, "ORDER_CANCELLED")
        InvoiceHistoryService.create_record(order.id, "CANCELLED")
        OrderAnalyticsService.create_record(order.id, order.total_price, order.status)

        return jsonify({
            "message": "Order cancelled",
            "order_id": order.id,
            "status": order.status,
            "stock_restored": True
        }), 200

    # ========================================================
    # EXPORT ORDERS AS CSV
    # ========================================================
    @staticmethod
    def export_orders_csv(user_id):

        orders = Order.query.filter_by(
            user_id=user_id
        ).all()

        output = StringIO()
        writer = csv.writer(output)

        writer.writerow([
            "Order ID",
            "Status",
            "Total Price",
            "Created At",
            "Product ID",
            "Variant ID",
            "Quantity",
            "Price"
        ])

        for order in orders:

            items = OrderItem.query.filter_by(
                order_id=order.id
            ).all()

            for item in items:
                writer.writerow([
                    order.id,
                    order.status,
                    order.total_price,
                    order.created_at,
                    item.product_id,
                    item.variant_id,
                    item.quantity,
                    item.price
                ])

        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={
                "Content-Disposition":
                "attachment; filename=orders.csv"
            }
        )