from datetime import date
from itertools import product

import pytest

from src.api.extensions import db
from src.api.models import Project, ProjectColor, ProjectMaterial


@pytest.fixture
def complete_bom_line(app):
    project = Project(name="Status test")
    colorway = ProjectColor(project=project, name="Blue")
    material = ProjectMaterial(
        colorway=colorway,
        name="Shell",
        material="Cotton",
        supplier="Mill",
        supplier_contact="Contact",
        quantity=2,
        location="Body",
        material_size="58 in",
        uom="yd",
        color="Blue",
    )
    db.session.add(project)
    db.session.commit()
    return project.id, material.id


@pytest.mark.parametrize(
    ("incomplete", "received", "has_tracking", "is_customer"),
    list(product((False, True), repeat=4)),
)
def test_bom_status_precedence(
    employee_client,
    complete_bom_line,
    incomplete,
    received,
    has_tracking,
    is_customer,
):
    project_id, material_id = complete_bom_line
    changes = {
        "supplier": None if incomplete else "Mill",
        "supplied_by": "Customer" if is_customer else "Factory",
        "tracking_number": "TRACK-1" if has_tracking else None,
        "received": received,
        "received_date": "2026-12-01" if received else None,
    }
    response = employee_client.patch(
        f"/api/bom-lines/{material_id}",
        json=changes,
    )
    assert response.status_code == 200, response.json
    if incomplete:
        expected = "Incomplete"
    elif received:
        expected = "Received"
    elif has_tracking:
        expected = "In Transit"
    elif is_customer:
        expected = "Awaiting customer"
    else:
        expected = "BTU Sourcing"
    assert response.json["material"]["status"] == expected

    project = employee_client.get(f"/api/projects/{project_id}").json
    material = project["colorways"][0]["materials"][0]
    assert material["status"] == expected


def test_tracking_and_received_fields_round_trip(employee_client, complete_bom_line):
    project_id, material_id = complete_bom_line
    response = employee_client.patch(
        f"/api/bom-lines/{material_id}",
        json={
            "tracking_number": "  TRACK-123  ",
            "received": True,
            "received_date": "2026-12-01",
        },
    )
    assert response.status_code == 200, response.json
    assert response.json["material"]["tracking_number"] == "TRACK-123"
    assert response.json["material"]["received"] is True
    assert response.json["material"]["received_date"] == "2026-12-01"
    assert response.json["material"]["status"] == "Received"

    db.session.expire_all()
    material = db.session.get(ProjectMaterial, material_id)
    assert material.tracking_number == "TRACK-123"
    assert material.received is True
    assert material.received_date == date(2026, 12, 1)

    cleared = employee_client.patch(
        f"/api/bom-lines/{material_id}",
        json={"tracking_number": "", "received": False, "received_date": None},
    )
    assert cleared.status_code == 200
    assert cleared.json["material"]["tracking_number"] is None
    assert cleared.json["material"]["received"] is False
    assert cleared.json["material"]["received_date"] is None
    assert cleared.json["material"]["status"] == "BTU Sourcing"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tracking_number", True),
        ("tracking_number", "x" * 256),
        ("received", "yes"),
        ("received", 1),
        ("received", None),
        ("received_date", "12/01/2026"),
        ("received_date", "2026-02-30"),
        ("received_date", 20261201),
    ],
)
def test_invalid_tracking_and_received_values_are_rejected(
    employee_client, complete_bom_line, field, value
):
    _, material_id = complete_bom_line
    response = employee_client.patch(
        f"/api/bom-lines/{material_id}",
        json={"name": "Changed", field: value},
    )
    assert response.status_code == 400
    db.session.expire_all()
    material = db.session.get(ProjectMaterial, material_id)
    assert material.name == "Shell"
    assert material.tracking_number is None
    assert material.received is False
    assert material.received_date is None
