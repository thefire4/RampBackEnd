import io
from itertools import product

import pytest

from src.api.extensions import db
from src.api.models import Project, ProjectFile
from src.api.services.bom_import import BomImportResult
from src.api.services.measurements_import import MeasurementImportResult
from src.api.services.excel_images import EmbeddedImage, ImageExtraction
from src.api.services import document_import


def make_project():
    project = Project(name="Flags")
    db.session.add(project)
    db.session.commit()
    return project.id


def upload(client, pid, **extra):
    return client.post(f"/api/projects/{pid}/import", data={
        "file": (io.BytesIO(b"Notes,Details\nExample,Text\n"), "notes.csv"), **extra,
    })


def test_no_content_and_read_only_flags(employee_client):
    pid = make_project()
    url = f"/api/projects/{pid}/file-content-summary"
    assert employee_client.get(url).json == {
        "project_id": pid, "has_bom_files": False,
        "has_measurement_files": False, "has_image_files": False,
    }
    response = upload(employee_client, pid, has_bom="true", has_measurements="true", has_illustrations="true")
    assert response.status_code == 200, response.json
    fid = response.json["file_id"]
    flags_url = f"/api/projects/{pid}/files/{fid}/content-flags"
    assert employee_client.get(flags_url).json == {
        "project_id": pid, "file_id": fid, "has_bom": False,
        "has_measurements": False, "has_illustrations": False,
    }
    assert employee_client.patch(flags_url, json={"has_bom": True}).status_code == 405
    file = employee_client.get(f"/api/projects/{pid}").json["files"][0]
    assert file["has_bom"] is False
    assert file["has_measurements"] is False
    assert file["has_illustrations"] is False


def test_import_sets_and_aggregates_flags(employee_client, monkeypatch):
    pid, other = make_project(), make_project()
    monkeypatch.setattr(document_import, "import_bom_from_file", lambda *a, **kw: BomImportResult(materials_created=2))
    monkeypatch.setattr(document_import, "import_measurements_from_file", lambda *a, **kw: MeasurementImportResult(points_created=3))
    monkeypatch.setattr(document_import, "extract_excel_images", lambda *a: ImageExtraction(images=[EmbeddedImage(b"image", "Sketch", ".png", "image/png")]))
    response = upload(employee_client, pid)
    assert response.status_code == 200, response.json
    source = db.session.get(ProjectFile, response.json["file_id"])
    assert source.has_bom and source.has_measurements and source.has_illustrations
    image = ProjectFile.query.filter_by(source_file_id=source.id).one()
    assert image.has_illustrations and not image.has_bom and not image.has_measurements
    summary = employee_client.get(f"/api/projects/{pid}/file-content-summary").json
    assert all(summary[key] for key in ("has_bom_files", "has_measurement_files", "has_image_files"))
    assert employee_client.get(f"/api/projects/{other}/file-content-summary").json["has_bom_files"] is False
    assert employee_client.get(f"/api/projects/{other}/files/{source.id}/content-flags").status_code == 404
    assert employee_client.get('/api/projects/99999/file-content-summary').status_code == 404


def test_content_routes_require_login(app):
    client = app.test_client()
    assert client.get('/api/projects/1/file-content-summary').status_code == 401
    assert client.get('/api/projects/1/files/1/content-flags').status_code == 401


@pytest.mark.parametrize("has_bom,has_measurements,has_illustrations", list(product((False, True), repeat=3)))
def test_real_workbook_content_flags(employee_client, has_bom, has_measurements, has_illustrations):
    import openpyxl
    from openpyxl.drawing.image import Image as ExcelImage
    from PIL import Image

    workbook = openpyxl.Workbook()
    workbook.active.title = "Notes"
    workbook.active.append(["Notes", "Reference only"])
    if has_bom:
        bom = workbook.create_sheet("BOM")
        bom.append(["Item", "Product Description"])
        bom.append(["Shell", "Cotton"])
    if has_measurements:
        spec = workbook.create_sheet("Measurements")
        spec.append(["Code", "Points Measured", "Tolerance", "S", "M", "L"])
        spec.append(["A", "Chest", "1/4", 20, 21, 22])
    if has_illustrations:
        drawing = workbook.create_sheet("Sketch")
        png = io.BytesIO()
        Image.new("RGB", (400, 400), "white").save(png, format="PNG")
        png.seek(0)
        drawing.add_image(ExcelImage(png), "A1")
    data = io.BytesIO()
    workbook.save(data)
    workbook.close()
    data.seek(0)
    pid = make_project()
    response = employee_client.post(f"/api/projects/{pid}/import", data={"file": (data, "pack.xlsx")})
    assert response.status_code == 200, response.json
    flags = employee_client.get(f"/api/projects/{pid}/files/{response.json['file_id']}/content-flags").json
    assert flags == {
        "project_id": pid, "file_id": response.json["file_id"],
        "has_bom": has_bom, "has_measurements": has_measurements,
        "has_illustrations": has_illustrations,
    }
    assert employee_client.get(f"/api/projects/{pid}/file-content-summary").json == {
        "project_id": pid, "has_bom_files": has_bom,
        "has_measurement_files": has_measurements, "has_image_files": has_illustrations,
    }
    from src.api.models import PointsMeasured, ProjectMaterial
    assert ProjectMaterial.query.count() == int(has_bom)
    assert PointsMeasured.query.count() == 3 * int(has_measurements)
    assert ProjectFile.query.filter_by(source_file_id=response.json["file_id"]).count() == int(has_illustrations)
