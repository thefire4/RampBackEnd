from flask import Blueprint, jsonify, request
from flask_login import login_required

from src.api.extensions import db
from src.api.models import Customer

customers_bp = Blueprint("customers", __name__)

CUSTOMER_FIELD_LENGTHS = {
    "name": 255,
    "contact_name": 255,
    "email": 255,
    "phone": 50,
}
CUSTOMER_FIELDS = set(CUSTOMER_FIELD_LENGTHS) | {"notes"}


def _customer_payload(customer: Customer) -> dict:
    return {
        "id": customer.id,
        "name": customer.name,
        "contact_name": customer.contact_name,
        "email": customer.email,
        "phone": customer.phone,
        "notes": customer.notes,
    }


def _validate_customer_changes(changes: dict, *, require_name: bool = False):
    unknown_fields = set(changes) - CUSTOMER_FIELDS
    if unknown_fields:
        return None, "One or more customer fields cannot be edited."
    if require_name and "name" not in changes:
        return None, "Customer name is required."

    normalized = {}
    for field, value in changes.items():
        if value is not None and not isinstance(value, str):
            return None, f"{field.replace('_', ' ').capitalize()} must be text or null."
        if value is None:
            if field == "name":
                return None, "Customer name cannot be blank."
            normalized[field] = None
            continue
        value = value.strip()
        if field == "name" and not value:
            return None, "Customer name cannot be blank."
        if len(value) > CUSTOMER_FIELD_LENGTHS.get(field, 5000):
            return None, f"{field.replace('_', ' ').capitalize()} is too long."
        normalized[field] = value or None

    return normalized, None


@customers_bp.route("/customers", methods=["GET"])
@login_required
def list_customers():
    customers = Customer.query.order_by(Customer.name, Customer.id).all()
    return jsonify({"customers": [_customer_payload(customer) for customer in customers]}), 200


@customers_bp.route("/customers", methods=["POST"])
@login_required
def create_customer():
    changes = request.get_json(silent=True)
    if not isinstance(changes, dict):
        return jsonify({"error": "A JSON object is required."}), 400
    normalized, error = _validate_customer_changes(changes, require_name=True)
    if error:
        return jsonify({"error": error}), 400

    customer = Customer(**normalized)
    db.session.add(customer)
    db.session.commit()
    return jsonify({"customer": _customer_payload(customer)}), 201


@customers_bp.route("/customers/<int:customer_id>", methods=["GET"])
@login_required
def get_customer(customer_id: int):
    customer = db.session.get(Customer, customer_id)
    if customer is None:
        return jsonify({"error": "Customer not found."}), 404
    return jsonify({"customer": _customer_payload(customer)}), 200


@customers_bp.route("/customers/<int:customer_id>", methods=["PATCH"])
@login_required
def update_customer(customer_id: int):
    customer = db.session.get(Customer, customer_id)
    if customer is None:
        return jsonify({"error": "Customer not found."}), 404
    changes = request.get_json(silent=True)
    if not isinstance(changes, dict) or not changes:
        return jsonify({"error": "Provide at least one customer field to update."}), 400

    normalized, error = _validate_customer_changes(changes)
    if error:
        return jsonify({"error": error}), 400
    for field, value in normalized.items():
        setattr(customer, field, value)
    db.session.commit()
    return jsonify({"customer": _customer_payload(customer)}), 200


@customers_bp.route("/customers/<int:customer_id>", methods=["DELETE"])
@login_required
def delete_customer(customer_id: int):
    customer = db.session.get(Customer, customer_id)
    if customer is None:
        return jsonify({"error": "Customer not found."}), 404

    db.session.delete(customer)
    db.session.commit()
    return jsonify({"deleted": True, "id": customer_id}), 200

