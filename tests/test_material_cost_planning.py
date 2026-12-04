import pytest

from src.api.extensions import db
from src.api.models import Project, ProjectColor, ProjectMaterial


@pytest.fixture
def planning_project(app):
    project = Project(name="Cost planning", production_po_quantity=100)
    colorway = ProjectColor(project=project, name="Navy")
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
        color="Navy",
        material_yield=2.5,
        cost_per_unit=12,
    )
    db.session.add(project)
    db.session.commit()
    return project.id, material.id


@pytest.mark.parametrize(
    ("material_yield", "cost_per_unit", "project_quantity", "line_quantity", "required", "cost"),
    [
        (2.5, 12, 100, None, 250, 3000),
        (1.75, 8.5, 200, None, 350, 2975),
        (2.5, 12, 100, 50, 125, 1500),
        (0, 12, 100, None, 0, 0),
    ],
)
def test_jacket_material_totals(
    app,
    employee_client,
    planning_project,
    material_yield,
    cost_per_unit,
    project_quantity,
    line_quantity,
    required,
    cost,
):
    project_id, material_id = planning_project
    with app.app_context():
        project = db.session.get(Project, project_id)
        project.production_po_quantity = project_quantity
        material = db.session.get(ProjectMaterial, material_id)
        material.material_yield = material_yield
        material.cost_per_unit = cost_per_unit
        material.production_po_quantity = line_quantity
        db.session.commit()

    response = employee_client.get(f"/api/projects/{project_id}")
    assert response.status_code == 200
    project_data = response.json["project"]
    material_data = response.json["colorways"][0]["materials"][0]
    assert material_data["effective_production_po_quantity"] == (
        line_quantity if line_quantity is not None else project_quantity
    )
    assert material_data["total_required"] == pytest.approx(required)
    assert material_data["total_cost"] == pytest.approx(cost)
    assert project_data["production_po_quantity"] == project_quantity
    assert project_data["total_cost"] == pytest.approx(cost)
    projects = employee_client.get("/api/projects").json["projects"]
    listed_project = next(row for row in projects if row["id"] == project_id)
    assert listed_project["total_cost"] == pytest.approx(cost)


def test_new_bom_line_accepts_planning_inputs(employee_client, planning_project):
    project_id, _ = planning_project
    colorway_id = ProjectColor.query.filter_by(project_id=project_id).first().id
    response = employee_client.post(
        f"/api/projects/{project_id}/bom-lines",
        json={
            "colorway_id": colorway_id,
            "name": "Sleeve lining",
            "material_yield": 1.25,
            "cost_per_unit": 4,
            "production_po_quantity": 80,
        },
    )
    assert response.status_code == 201, response.json
    material = response.json["material"]
    assert material["total_required"] == pytest.approx(100)
    assert material["total_cost"] == pytest.approx(400)
    assert material["effective_production_po_quantity"] == 80


def test_project_creation_accepts_production_po_quantity(employee_client):
    response = employee_client.post(
        "/api/projects",
        json={"name": "Jacket production", "production_po_quantity": 100},
    )
    assert response.status_code == 201, response.json
    assert response.json["project"]["production_po_quantity"] == 100
    assert response.json["project"]["total_cost"] == 0


def test_zero_planning_values_are_valid(employee_client, planning_project):
    project_id, material_id = planning_project
    project_response = employee_client.patch(
        f"/api/projects/{project_id}",
        json={"production_po_quantity": 0},
    )
    assert project_response.status_code == 200
    line_response = employee_client.patch(
        f"/api/bom-lines/{material_id}",
        json={
            "material_yield": 0,
            "cost_per_unit": 0,
            "production_po_quantity": 0,
        },
    )
    assert line_response.status_code == 200, line_response.json
    assert line_response.json["material"]["total_required"] == 0
    assert line_response.json["material"]["total_cost"] == 0


def test_totals_recalculate_for_line_and_project_changes(employee_client, planning_project):
    project_id, material_id = planning_project
    line_url = f"/api/bom-lines/{material_id}"
    project_url = f"/api/projects/{project_id}"

    def totals():
        response = employee_client.get(project_url)
        assert response.status_code == 200
        body = response.json
        line = body["colorways"][0]["materials"][0]
        return line["total_required"], line["total_cost"], body["project"]["total_cost"]

    assert totals() == (250, 3000, 3000)

    response = employee_client.patch(project_url, json={"production_po_quantity": 200})
    assert response.status_code == 200, response.json
    assert totals() == (500, 6000, 6000)

    response = employee_client.patch(line_url, json={"material_yield": 3})
    assert response.status_code == 200, response.json
    assert response.json["material"]["total_required"] == 600
    assert response.json["material"]["total_cost"] == 7200
    assert totals() == (600, 7200, 7200)

    response = employee_client.patch(line_url, json={"cost_per_unit": 10})
    assert response.status_code == 200, response.json
    assert response.json["material"]["total_cost"] == 6000
    assert totals() == (600, 6000, 6000)

    response = employee_client.patch(line_url, json={"production_po_quantity": 50})
    assert response.status_code == 200, response.json
    assert response.json["material"]["effective_production_po_quantity"] == 50
    assert response.json["material"]["total_required"] == 150
    assert response.json["material"]["total_cost"] == 1500
    assert totals() == (150, 1500, 1500)

    response = employee_client.patch(project_url, json={"production_po_quantity": 300})
    assert response.status_code == 200, response.json
    assert totals() == (150, 1500, 1500)


def test_project_total_cost_sums_lines_and_is_unknown_if_a_line_cannot_be_costed(
    app, employee_client, planning_project
):
    project_id, _ = planning_project
    project = db.session.get(Project, project_id)
    colorway = project.colorways[0]
    second_line = ProjectMaterial(
        colorway=colorway,
        name="Lining",
        material="Polyester",
        supplier="Mill",
        supplier_contact="Contact",
        quantity=1,
        location="Body",
        material_size="58 in",
        uom="yd",
        color="Navy",
        material_yield=1.5,
        cost_per_unit=8,
    )
    db.session.add(second_line)
    db.session.commit()

    response = employee_client.get(f"/api/projects/{project_id}")
    assert response.json["project"]["total_cost"] == pytest.approx(4200)

    second_line.cost_per_unit = None
    db.session.commit()
    response = employee_client.get(f"/api/projects/{project_id}")
    assert response.json["project"]["total_cost"] is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("material_yield", -0.1),
        ("material_yield", "2.5"),
        ("material_yield", True),
        ("material_yield", 1.2e309),
        ("cost_per_unit", -1),
        ("cost_per_unit", False),
        ("production_po_quantity", -1),
        ("production_po_quantity", "100"),
        ("production_po_quantity", True),
        ("production_po_quantity", 1.2e309),
    ],
)
def test_invalid_line_planning_numbers_are_rejected_without_partial_update(
    employee_client, planning_project, field, value
):
    _, material_id = planning_project
    response = employee_client.patch(
        f"/api/bom-lines/{material_id}",
        json={"name": "Changed", field: value},
    )
    assert response.status_code == 400
    material = db.session.get(ProjectMaterial, material_id)
    assert material.name == "Shell"
    assert material.material_yield == 2.5
    assert material.cost_per_unit == 12


@pytest.mark.parametrize("value", [-1, "100", True, 1.2e309])
def test_invalid_project_po_quantity_is_rejected(
    employee_client, planning_project, value
):
    project_id, _ = planning_project
    response = employee_client.patch(
        f"/api/projects/{project_id}",
        json={"name": "Changed", "production_po_quantity": value},
    )
    assert response.status_code == 400
    project = db.session.get(Project, project_id)
    assert project.name == "Cost planning"
    assert project.production_po_quantity == 100
