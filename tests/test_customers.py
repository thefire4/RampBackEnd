from src.api.extensions import db
from src.api.models import Customer


def test_customer_list_create_and_get(employee_client, app):
    with app.app_context():
        db.session.add(Customer(name="Zulu"))
        db.session.commit()

    created = employee_client.post(
        "/api/customers",
        json={
            "name": "Acme Mills",
            "contact_name": "Avery Smith",
            "email": "avery@example.com",
            "phone": "555-0100",
            "notes": "Preferred supplier",
        },
    )
    assert created.status_code == 201
    customer = created.get_json()["customer"]
    assert customer == {
        "id": customer["id"],
        "name": "Acme Mills",
        "contact_name": "Avery Smith",
        "email": "avery@example.com",
        "phone": "555-0100",
        "notes": "Preferred supplier",
    }

    listed = employee_client.get("/api/customers")
    assert listed.status_code == 200
    assert [row["name"] for row in listed.get_json()["customers"]] == [
        "Acme Mills",
        "Zulu",
    ]

    fetched = employee_client.get(f"/api/customers/{customer['id']}")
    assert fetched.status_code == 200
    assert fetched.get_json()["customer"] == customer


def test_customer_create_requires_valid_name(employee_client):
    for payload in ({}, {"name": "  "}, {"name": 42}, {"name": "A", "other": 1}):
        response = employee_client.post("/api/customers", json=payload)
        assert response.status_code == 400


def test_customer_edit_updates_supplied_fields(employee_client, app):
    with app.app_context():
        customer = Customer(
            name="Old Name",
            contact_name="Old Contact",
            email="old@example.com",
            phone="555-0000",
            notes="Old notes",
        )
        db.session.add(customer)
        db.session.commit()
        customer_id = customer.id

    response = employee_client.patch(
        f"/api/customers/{customer_id}",
        json={"name": "New Name", "phone": None},
    )

    assert response.status_code == 200
    assert response.get_json()["customer"] == {
        "id": customer_id,
        "name": "New Name",
        "contact_name": "Old Contact",
        "email": "old@example.com",
        "phone": None,
        "notes": "Old notes",
    }



def test_customer_delete_and_missing_routes(employee_client):
    created = employee_client.post("/api/customers", json={"name": "Customer"})
    customer_id = created.json["customer"]["id"]
    url = f"/api/customers/{customer_id}"
    assert employee_client.delete(url).json == {"deleted": True, "id": customer_id}
    for method in ("get", "patch", "delete"):
        assert getattr(employee_client, method)(url, json={"name": "Other"}).status_code == 404
    assert db.session.get(Customer, customer_id) is None


def test_customer_validation(employee_client):
    for body in ([], {"name": None}, {"name": "x" * 256}, {"name": "C", "phone": "1" * 51}):
        assert employee_client.post("/api/customers", json=body).status_code == 400
    row = employee_client.post("/api/customers", json={"name": " C ", "email": " "}).json["customer"]
    assert row["name"] == "C"
    assert row["email"] is None
    for body in ({}, {"name": " "}, {"unknown": "value"}, {"notes": 42}):
        assert employee_client.patch(f"/api/customers/{row['id']}", json=body).status_code == 400


def test_customer_routes_require_login(app):
    client = app.test_client()
    for method, url in (("get", "/api/customers"), ("post", "/api/customers"),
                        ("get", "/api/customers/1"), ("patch", "/api/customers/1"),
                        ("delete", "/api/customers/1")):
        assert getattr(client, method)(url).status_code == 401
