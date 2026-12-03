import io

import pytest

from src.api.extensions import db
from src.api.models import ProjectMaterial, ValueSource


def test_import_assigns_categories_from_section_headings(employee_client):
    data = (
        "SYMBOL,FABRIC,VENDOR,CONTENT,Black,SIZE,USAGE,UOM,POSITION\n"
        "F1,Shell Fabric,Mill,Cotton,Black,Wide,1,METERS,Body\n"
        "SYMBOL,ZIPPERS,VENDOR,CONTENT,Black,SIZE,USAGE,UOM,POSITION\n"
        "Z1,Front Zipper,YKK,Nylon,Black,Long,1,EACH,Front\n"
        "SYMBOL,TRIMS,VENDOR,CONTENT,Black,SIZE,USAGE,UOM,POSITION\n"
        "T1,Button,Factory,Metal,Black,Small,1,EACH,Front\n"
        "SYMBOL,LABELS & PACKAGING:,VENDOR,CONTENT,Black,SIZE,USAGE,UOM,POSITION\n"
        "P1,Main label,Labels Ltd,Polyester,Black,One size,1,EACH,Neck\n"
    )
    response = employee_client.post("/api/projects/import", data={
        "file": (io.BytesIO(data.encode()), "categories.csv"),
    })
    assert response.status_code == 201, response.json

    details = employee_client.get(
        f'/api/projects/{response.json["project_id"]}'
    ).json
    materials = details["colorways"][0]["materials"]
    assert [material["category"] for material in materials] == [
        "Fabrics",
        "Zippers",
        "Trims",
        "Packaging",
    ]

    for material in materials:
        source = ValueSource.query.filter_by(
            entity_type="material",
            entity_id=material["id"],
            field="category",
        ).one()
        assert source.kind == "file"


def test_import_infers_category_from_material_name_and_leaves_uncertain_blank(employee_client):
    data = (
        "Item,Product Description,Color\n"
        "Shell fabric,Cotton,Blue\n"
        "Zipper,Nylon,Blue\n"
        "Button,Metal,Blue\n"
        "Main label,Polyester,Blue\n"
        "Unspecified part,Unknown material,Blue\n"
    )
    response = employee_client.post("/api/projects/import", data={
        "file": (io.BytesIO(data.encode()), "material-names.csv"),
    })
    assert response.status_code == 201, response.json

    materials = employee_client.get(
        f'/api/projects/{response.json["project_id"]}'
    ).json["colorways"][0]["materials"]
    assert [material["category"] for material in materials] == [
        "Fabrics",
        "Zippers",
        "Trims",
        "Packaging",
        None,
    ]


@pytest.mark.parametrize("category", ["Fabrics", "Zippers", "Trims", "Packaging"])
def test_category_can_be_edited_through_bom_line_patch(employee_client, category):
    response = employee_client.post("/api/projects/import", data={
        "file": (
            io.BytesIO(b"Item,Product Description\nUnknown part,Unknown material\n"),
            "unknown.csv",
        ),
    })
    assert response.status_code == 201, response.json
    material = ProjectMaterial.query.first()

    updated = employee_client.patch(
        f"/api/bom-lines/{material.id}",
        json={"category": category},
    )
    assert updated.status_code == 200, updated.json
    assert updated.json["material"]["category"] == category

    db.session.expire_all()
    assert db.session.get(ProjectMaterial, material.id).category == category

    cleared = employee_client.patch(
        f"/api/bom-lines/{material.id}",
        json={"category": None},
    )
    assert cleared.status_code == 200
    assert cleared.json["material"]["category"] is None


@pytest.mark.parametrize("category", ["not-a-category", 1, True, []])
def test_category_patch_rejects_invalid_values_without_partial_update(
    employee_client, category
):
    response = employee_client.post("/api/projects/import", data={
        "file": (
            io.BytesIO(b"Item,Product Description\nUnknown part,Unknown material\n"),
            "unknown.csv",
        ),
    })
    assert response.status_code == 201, response.json
    material = ProjectMaterial.query.first()

    updated = employee_client.patch(
        f"/api/bom-lines/{material.id}",
        json={"name": "Changed name", "category": category},
    )
    assert updated.status_code == 400
    db.session.expire_all()
    saved = db.session.get(ProjectMaterial, material.id)
    assert saved.name == "Unknown part"
    assert saved.category is None
