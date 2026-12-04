import math
import mimetypes
from datetime import date
from pathlib import Path
from typing import List, Optional, Tuple

from flask import Blueprint, jsonify, request, current_app, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import case, func, or_
from sqlalchemy import MetaData, Table, inspect

from src.api.extensions import db
from src.api.lib.material_fields import BOM_CATEGORIES, RESPONSIBLE_PARTIES, SOURCING_STATUSES

from src.api.models import Project, ProjectChangeLog, ProjectColor, ProjectMaterial, ProjectFile, PointsMeasured, Task, ValueSource, User, Vendor
from src.api.decorators import admin_required
from src.api.services.provenance import PROJECT_FIELDS, MATERIAL_FIELDS, MEASUREMENT_FIELDS, record_source, serialize_values

from src.api.services.document_import import import_uploaded_document
from src.api.services.import_errors import DocumentImportError
from src.api.services.tasks import missing_bom_fields, sync_project_tasks

projects_bp = Blueprint("projects", __name__)


def _blank(column):
    return func.coalesce(func.trim(column), "") == ""


# Keep this rule aligned with the required material details in materials.ts.
MISSING_BOM_ITEM = or_(
    _blank(ProjectMaterial.material),
    _blank(ProjectMaterial.supplier),
    _blank(ProjectMaterial.supplier_contact),
    _blank(ProjectMaterial.location),
    _blank(ProjectMaterial.material_size),
    _blank(ProjectMaterial.color),
    _blank(ProjectMaterial.uom),
    ProjectMaterial.quantity.is_(None) | (ProjectMaterial.quantity <= 0),
)

EDITABLE_MATERIAL_FIELDS = set(MATERIAL_FIELDS) | {"vendor_id"}
REQUIRED_MATERIAL_FIELDS = {
    "material",
    "supplier",
    "supplier_contact",
    "location",
    "material_size",
    "uom",
    "color",
}
MATERIAL_FIELD_LENGTHS = {
    "name": 50,
    "material": 100,
    "supplier": 100,
    "supplier_contact": 255,
    "location": 1000,
    "article_no": 100,
    "material_size": 50,
    "uom": 50,
    "color": 50,
    "category": 20,
    "supplied_by": 255,
    "tracking_number": 255,
    "approvals_needed": 1000,
}
PROJECT_FIELDS = {
    "name": 100,
    "status": 20,
    "style_no": 100,
    "po_no": 100,
    "customer": 255,
    "size_range": 50,
    "season": 50,
    "fabric_yarn": 100,
    "designer": 100,
    "weight": 100,
    "description": 1000,
    "production_po_quantity": 20,
}
PLANNING_NUMBER_FIELDS = {
    "cost_per_unit",
    "material_yield",
    "production_po_quantity",
}
PROJECT_STATUSES = {"blocked", "in progress", "finished"}
IMAGE_EXTENSIONS = {
    ".avif",
    ".bmp",
    ".gif",
    ".jpeg",
    ".jpg",
    ".png",
    ".svg",
    ".webp",
}


def _missing_bom_count(project_id: int) -> int:
    count = (
        db.session.query(func.count(ProjectMaterial.id))
        .join(ProjectColor, ProjectMaterial.colorway_id == ProjectColor.id)
        .filter(ProjectColor.project_id == project_id, MISSING_BOM_ITEM)
        .scalar()
    )
    return int(count or 0)


def _project_bom_counts(project_id: int) -> tuple[int, int]:
    total, missing = (
        db.session.query(
            func.count(ProjectMaterial.id),
            func.coalesce(func.sum(case((MISSING_BOM_ITEM, 1), else_=0)), 0),
        )
        .join(ProjectColor, ProjectMaterial.colorway_id == ProjectColor.id)
        .filter(ProjectColor.project_id == project_id)
        .one()
    )
    return int(total), int(missing)


def _bom_counts_query():
    return (
        db.session.query(
            ProjectColor.project_id.label("project_id"),
            func.count(ProjectMaterial.id).label("total"),
            func.sum(case((MISSING_BOM_ITEM, 1), else_=0)).label("missing"),
        )
        .join(ProjectMaterial, ProjectMaterial.colorway_id == ProjectColor.id)
        .group_by(ProjectColor.project_id)
        .subquery()
    )


def _project_costs_query():
    line_cost = (
        ProjectMaterial.material_yield
        * func.coalesce(
            ProjectMaterial.production_po_quantity,
            Project.production_po_quantity,
        )
        * ProjectMaterial.cost_per_unit
    )
    return (
        db.session.query(
            ProjectColor.project_id.label("project_id"),
            func.count(ProjectMaterial.id).label("line_count"),
            func.count(line_cost).label("costed_line_count"),
            func.sum(line_cost).label("total_cost"),
        )
        .join(ProjectMaterial, ProjectMaterial.colorway_id == ProjectColor.id)
        .join(Project, Project.id == ProjectColor.project_id)
        .group_by(ProjectColor.project_id)
        .subquery()
    )


def _completeness(total: int, missing: int) -> dict:
    return {
        "total_bom_lines": total,
        "missing_bom_items": missing,
        "percent_complete": (
            round((total - missing) / total * 100)
            if total
            else 0
        ),
    }


def _validate_project_changes(changes: dict) -> Tuple[Optional[dict], Optional[str]]:
    changes = dict(changes)
    if "stage" in changes:
        if "status" in changes:
            return None, "Provide either stage or status, not both."
        changes["status"] = changes.pop("stage")

    unknown_fields = set(changes) - (set(PROJECT_FIELDS) | {"project_date"})
    if unknown_fields:
        return None, "One or more project fields cannot be edited."

    normalized = {}
    for field, value in changes.items():
        if field == "production_po_quantity":
            if value is None:
                normalized[field] = None
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None, "production_po_quantity must be a number of 0 or more, or null."
            quantity = float(value)
            if not math.isfinite(quantity) or quantity < 0:
                return None, "production_po_quantity must be a number of 0 or more, or null."
            normalized[field] = quantity
            continue
        if field == "project_date":
            if value is None or value == "":
                normalized[field] = None
                continue
            if not isinstance(value, str):
                return None, "Project date must be a date in YYYY-MM-DD format or null."
            try:
                parsed_date = date.fromisoformat(value)
            except ValueError:
                return None, "Project date must be a date in YYYY-MM-DD format or null."
            if parsed_date.isoformat() != value:
                return None, "Project date must be a date in YYYY-MM-DD format or null."
            normalized[field] = parsed_date
            continue

        if value is not None and not isinstance(value, str):
            return None, f"{field.replace('_', ' ').capitalize()} must be text or null."
        if value is None:
            if field in {"name", "status"}:
                return None, f"{field.capitalize()} cannot be blank."
            normalized[field] = None
            continue

        value = value.strip()
        if field in {"name", "status"} and not value:
            return None, f"{field.capitalize()} cannot be blank."
        if len(value) > PROJECT_FIELDS[field]:
            return None, f"{field.replace('_', ' ').capitalize()} is too long."
        if field == "status" and value not in PROJECT_STATUSES:
            return None, "Stage must be blocked, in progress, or finished."
        normalized[field] = value or None

    return normalized, None


def _material_payload(material: ProjectMaterial) -> dict:
    return {
        "id": material.id,
        "colorway_id": material.colorway_id,
        "vendor_id": material.vendor_id,
        "name": material.name,
        "material": material.material,
        "supplier": material.supplier,
        "supplier_contact": material.supplier_contact,
        "quantity": material.quantity,
        "material_yield": material.material_yield,
        "cost_per_unit": material.cost_per_unit,
        "production_po_quantity": material.production_po_quantity,
        **_material_planning_totals(material),
        "location": material.location,
        "article_no": material.article_no,
        "material_size": material.material_size,
        "uom": material.uom,
        "color": material.color,
        "category": material.category,
        "notes": material.notes,
        "supplied_by": material.supplied_by,
        "required_arrival": material.required_arrival.isoformat() if material.required_arrival else None,
        "tracking_number": material.tracking_number,
        "received": material.received,
        "received_date": material.received_date.isoformat() if material.received_date else None,
        "status": _material_status(material),
        "sourcing_status": material.sourcing_status,
        "approvals_needed": material.approvals_needed,
    }


def _material_planning_totals(material: ProjectMaterial) -> dict:
    project_quantity = material.colorway.project.production_po_quantity
    effective_quantity = (
        material.production_po_quantity
        if material.production_po_quantity is not None
        else project_quantity
    )
    total_required = (
        material.material_yield * effective_quantity
        if material.material_yield is not None and effective_quantity is not None
        else None
    )
    total_cost = (
        total_required * material.cost_per_unit
        if total_required is not None and material.cost_per_unit is not None
        else None
    )
    return {
        "effective_production_po_quantity": effective_quantity,
        "total_required": total_required,
        "total_cost": total_cost,
    }


def _project_total_cost(project: Project) -> Optional[float]:
    materials = [
        material
        for colorway in project.colorways
        for material in colorway.materials
    ]
    if not materials:
        return 0.0

    totals = [_material_planning_totals(material)["total_cost"] for material in materials]
    if any(total is None for total in totals):
        return None
    return sum(totals)


def _material_status(material: ProjectMaterial) -> str:
    if missing_bom_fields(material):
        return "Incomplete"
    if material.received:
        return "Received"
    if material.tracking_number and material.tracking_number.strip():
        return "In Transit"
    if (material.supplied_by or "").strip().casefold() == "customer":
        return "Awaiting customer"
    return "BTU Sourcing"


def _image_mimetype(project_file: ProjectFile) -> Optional[str]:
    file_type = (project_file.file_type or "").strip().lower()
    if file_type.startswith("image/"):
        return file_type

    extension = Path(project_file.file_name).suffix.lower()
    if extension not in IMAGE_EXTENSIONS:
        extension = f".{file_type.lstrip('.')}"
    if extension not in IMAGE_EXTENSIONS:
        return None
    return mimetypes.guess_type(f"image{extension}")[0]


def _serve_project_file(
    project_file: ProjectFile,
    mimetype: Optional[str] = None,
    file_label: str = "Project file",
):
    if not project_file.file_path:
        return jsonify({"error": f"{file_label} is missing."}), 404

    path = Path(project_file.file_path)
    if not path.is_file():
        return jsonify({"error": f"{file_label} is missing."}), 404

    try:
        with path.open("rb") as image_file:
            image_file.read(1)
    except OSError:
        current_app.logger.exception("Could not open %s %s", file_label.lower(), path)
        return jsonify({"error": f"{file_label} could not be opened."}), 500

    try:
        return send_file(
            path,
            mimetype=mimetype,
            as_attachment=False,
            download_name=project_file.file_name,
        )
    except OSError:
        current_app.logger.exception("Could not serve %s %s", file_label.lower(), path)
        return jsonify({"error": f"{file_label} could not be opened."}), 500


def _validate_material_changes(
    changes: dict,
) -> Tuple[Optional[dict], Optional[str]]:
    unknown_fields = set(changes) - EDITABLE_MATERIAL_FIELDS
    if unknown_fields:
        return None, "One or more BOM fields cannot be edited."

    normalized = {}
    for field, value in changes.items():
        if field == "required_arrival":
            if value is None or isinstance(value, str) and not value.strip():
                normalized[field] = None
                continue
            if not isinstance(value, str):
                return None, "required_arrival must be a date in YYYY-MM-DD format or null."
            try:
                parsed = date.fromisoformat(value)
                if parsed.isoformat() != value:
                    raise ValueError
            except ValueError:
                return None, "required_arrival must be a valid date in YYYY-MM-DD format."
            normalized[field] = parsed
            continue
        if field == "received_date":
            if value is None or isinstance(value, str) and not value.strip():
                normalized[field] = None
                continue
            if not isinstance(value, str):
                return None, "received_date must be a date in YYYY-MM-DD format or null."
            try:
                parsed = date.fromisoformat(value)
                if parsed.isoformat() != value:
                    raise ValueError
            except ValueError:
                return None, "received_date must be a valid date in YYYY-MM-DD format."
            normalized[field] = parsed
            continue
        if field == "received":
            if not isinstance(value, bool):
                return None, "received must be true or false."
            normalized[field] = value
            continue
        if field == "supplied_by":
            if isinstance(value, str):
                value = value.strip() or None
            if value is not None:
                # Any capitalization is accepted and saved as "Customer" or "BTU"
                match = next(
                    (p for p in RESPONSIBLE_PARTIES if isinstance(value, str) and p.casefold() == value.casefold()),
                    None,
                )
                if match is None:
                    return None, f"supplied_by must be one of: {', '.join(RESPONSIBLE_PARTIES)}, or null."
                value = match
            normalized[field] = value
            continue
        if field == "sourcing_status":
            if isinstance(value, str):
                value = value.strip() or None
            if value is not None and value not in SOURCING_STATUSES:
                return None, f"sourcing_status must be one of: {', '.join(SOURCING_STATUSES)}, or null."
            normalized[field] = value
            continue
        if field == "category":
            if isinstance(value, str):
                value = value.strip() or None
            if value is not None and value not in BOM_CATEGORIES:
                return None, f"category must be one of: {', '.join(BOM_CATEGORIES)}, or null."
            normalized[field] = value
            continue
        if field == "vendor_id":
            if value is None:
                normalized[field] = None
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                return None, "Vendor ID must be an integer or null."
            normalized[field] = value
            continue

        if field in PLANNING_NUMBER_FIELDS | {"quantity"}:
            if value is None:
                normalized[field] = None
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None, f"{field} must be a number of 0 or more, or null."
            quantity = float(value)
            if not math.isfinite(quantity) or quantity < 0:
                return None, f"{field} must be a number of 0 or more, or null."
            normalized[field] = quantity
            continue

        if value is not None and not isinstance(value, str):
            return None, f"{field} must be text or null."
        if isinstance(value, str):
            value = value.strip()
            if field in REQUIRED_MATERIAL_FIELDS and not value:
                return None, f"{field.replace('_', ' ').capitalize()} cannot be blank."
            if len(value) > MATERIAL_FIELD_LENGTHS.get(field, 1000):
                return None, f"{field.replace('_', ' ').capitalize()} is too long."
            normalized[field] = value or None
        else:
            normalized[field] = None

    return normalized, None


def _change_entries(
    *,
    project_id: int,
    user_id: int,
    action: str,
    material_id: int,
    values: dict,
    old_values: Optional[dict] = None,
) -> List[ProjectChangeLog]:
    old_values = old_values or {}
    return [
        ProjectChangeLog(
            project_id=project_id,
            user_id=user_id,
            action=action,
            entity_type="material",
            entity_id=material_id,
            field_name=field,
            old_value=None if old_values.get(field) is None else str(old_values[field]),
            new_value=None if value is None else str(value),
        )
        for field, value in values.items()
        if field not in old_values or old_values[field] != value
    ]


def _bom_line_response(material: ProjectMaterial, project_id: int):
    total, missing = _project_bom_counts(project_id)
    return jsonify({
        "material": _material_payload(material),
        **_completeness(total, missing),
    })


@projects_bp.route("/projects", methods=["GET"])
@login_required
def get_projects():
    bom_counts = _bom_counts_query()
    project_costs = _project_costs_query()
    total_lines = func.coalesce(bom_counts.c.total, 0)
    missing_lines = func.coalesce(bom_counts.c.missing, 0)
    total_cost = case(
        (project_costs.c.project_id.is_(None), 0.0),
        (
            project_costs.c.costed_line_count == project_costs.c.line_count,
            project_costs.c.total_cost,
        ),
        else_=None,
    )

    query = (
        db.session.query(
            Project,
            total_lines,
            missing_lines,
            total_cost,
        )
        .outerjoin(bom_counts, bom_counts.c.project_id == Project.id)
        .outerjoin(project_costs, project_costs.c.project_id == Project.id)
    )

    archived = request.args.get("archived", "false").strip().lower()
    if archived not in {"true", "false"}:
        return jsonify({"error": "The archived filter must be true or false."}), 400
    query = query.filter(Project.archived.is_(archived == "true"))

    search = request.args.get("search", "").strip()
    if search:
        escaped_search = (
            search.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        search_pattern = f"%{escaped_search}%"
        query = query.filter(or_(
            Project.style_no.ilike(search_pattern, escape="\\"),
            Project.description.ilike(search_pattern, escape="\\"),
            Project.po_no.ilike(search_pattern, escape="\\"),
        ))

    stage = request.args.get("stage", "").strip()
    if stage:
        query = query.filter(func.lower(Project.status) == stage.lower())

    division = request.args.get("division", "").strip()
    if division:
        query = query.filter(
            func.lower(func.trim(Project.customer)) == division.lower()
        )

    complete = request.args.get("complete")
    if complete is not None:
        complete = complete.strip().lower()
        if complete not in {"true", "false"}:
            return jsonify({"error": "The complete filter must be true or false."}), 400
        if complete == "true":
            query = query.filter(total_lines > 0, missing_lines == 0)
        else:
            query = query.filter(or_(total_lines == 0, missing_lines > 0))

    rows = query.order_by(Project.created_at.desc(), Project.id.desc()).all()

    return jsonify({
        "projects": [
            {
                "id": project.id,
                "name": project.name,
                "customer": project.customer,
                "style_no": project.style_no,
                "description": project.description,
                "style_description": project.description,
                "archived": project.archived,
                "stage": project.status,
                "po_no": project.po_no,
                "project_date": (
                    project.project_date.isoformat()
                    if project.project_date else None
                ),
                "production_po_quantity": project.production_po_quantity,
                "total_cost": total_cost_value,
                "created_at": (
                    project.created_at.isoformat()
                    if project.created_at else None
                ),
                **_completeness(int(total), int(missing)),
            }
            for project, total, missing, total_cost_value in rows
        ]
    }), 200


@projects_bp.route("/projects/<int:project_id>/archive", methods=["POST"])
@login_required
def archive_project(project_id: int):
    project = db.session.get(Project, project_id)
    if project is None:
        return jsonify({"error": "Project not found."}), 404

    project.archived = True
    db.session.commit()
    return jsonify({"project": _project_payload(project)}), 200


@projects_bp.route("/projects/<int:project_id>/restore", methods=["POST"])
@login_required
def restore_project(project_id: int):
    project = db.session.get(Project, project_id)
    if project is None:
        return jsonify({"error": "Project not found."}), 404

    project.archived = False
    db.session.commit()
    return jsonify({"project": _project_payload(project)}), 200


def _stored_upload_paths(files: List[ProjectFile]) -> List[Path]:
    upload_root = _upload_dir().resolve()
    paths = []
    for project_file in files:
        if not project_file.file_path:
            continue
        stored_path = Path(project_file.file_path)
        path = (stored_path if stored_path.is_absolute() else upload_root / stored_path).resolve()
        if not path.is_relative_to(upload_root):
            raise ValueError("A stored file is outside the upload directory.")
        if path.exists() and not path.is_file():
            raise ValueError("A stored file path is not a regular file.")
        paths.append(path)
    return paths


def _remove_stored_uploads(paths: List[Path]) -> None:
    for path in paths:
        if path.exists():
            path.unlink()


def _optional_project_table(table_name: str):
    connection = db.session.connection()
    if table_name not in inspect(connection).get_table_names():
        return None
    return Table(table_name, MetaData(), autoload_with=connection)


def _delete_optional_project_rows(project_id: int, table_names: Tuple[str, ...]) -> None:
    for table_name in table_names:
        table = _optional_project_table(table_name)
        if table is not None and "project_id" in table.c:
            db.session.execute(table.delete().where(table.c.project_id == project_id))


def _clear_optional_file_references(file_id: int, table_names: Tuple[str, ...]) -> None:
    for table_name in table_names:
        table = _optional_project_table(table_name)
        if table is not None and "file_id" in table.c:
            db.session.execute(
                table.update()
                .where(table.c.file_id == file_id)
                .values(file_id=None)
            )


@projects_bp.route("/projects/<int:project_id>", methods=["DELETE"])
@admin_required
def delete_project(project_id: int):
    project = db.session.get(Project, project_id)
    if project is None:
        return jsonify({"error": "Project not found."}), 404

    files = ProjectFile.query.filter_by(project_id=project_id).all()
    try:
        stored_paths = _stored_upload_paths(files)
        _remove_stored_uploads(stored_paths)
    except (OSError, ValueError):
        db.session.rollback()
        current_app.logger.exception("Could not remove stored files for project %s", project_id)
        return jsonify({"error": "Project files could not be removed."}), 500

    file_ids = [project_file.id for project_file in files]
    colorway_ids = [
        row[0] for row in db.session.query(ProjectColor.id)
        .filter_by(project_id=project_id)
        .all()
    ]

    _delete_optional_project_rows(
        project_id,
        ("follow_ups", "tasks", "project_tasks", "comments", "project_users"),
    )
    if file_ids:
        ValueSource.query.filter(
            or_(
                ValueSource.project_id == project_id,
                ValueSource.file_id.in_(file_ids),
            )
        ).delete(synchronize_session=False)
    else:
        ValueSource.query.filter_by(project_id=project_id).delete(
            synchronize_session=False
        )
    ProjectChangeLog.query.filter_by(project_id=project_id).delete(synchronize_session=False)
    PointsMeasured.query.filter_by(project_id=project_id).delete(synchronize_session=False)
    if colorway_ids:
        ProjectMaterial.query.filter(
            ProjectMaterial.colorway_id.in_(colorway_ids)
        ).delete(synchronize_session=False)
    ProjectColor.query.filter_by(project_id=project_id).delete(synchronize_session=False)
    if file_ids:
        ProjectFile.query.filter(ProjectFile.source_file_id.in_(file_ids)).update(
            {ProjectFile.source_file_id: None},
            synchronize_session=False,
        )
    ProjectFile.query.filter_by(project_id=project_id).delete(synchronize_session=False)
    db.session.execute(
        Project.__table__.delete().where(Project.id == project_id)
    )
    db.session.commit()
    return jsonify({"deleted": True, "id": project_id}), 200


@projects_bp.route(
    "/projects/<int:project_id>/files/<int:file_id>",
    methods=["DELETE"],
)
@admin_required
def delete_project_file(project_id: int, file_id: int):
    project_file = ProjectFile.query.filter_by(
        id=file_id,
        project_id=project_id,
    ).first()
    if project_file is None:
        return jsonify({"error": "Project file not found."}), 404

    try:
        stored_paths = _stored_upload_paths([project_file])
        _remove_stored_uploads(stored_paths)
    except (OSError, ValueError):
        db.session.rollback()
        current_app.logger.exception("Could not remove stored file %s", file_id)
        return jsonify({"error": "Project file could not be removed."}), 500

    _clear_optional_file_references(file_id, ("comments",))
    ValueSource.query.filter_by(file_id=file_id).delete(synchronize_session=False)
    ProjectFile.query.filter_by(source_file_id=file_id).update(
        {ProjectFile.source_file_id: None},
        synchronize_session=False,
    )
    db.session.delete(project_file)
    db.session.commit()
    return jsonify({"deleted": True, "id": file_id}), 200


@projects_bp.route("/projects/<int:project_id>/images", methods=["GET"])
@login_required
def get_project_images(project_id: int):
    project = db.session.get(Project, project_id)
    if project is None:
        return jsonify({"error": "Project not found."}), 404

    images = (
        ProjectFile.query
        .filter_by(project_id=project_id)
        .order_by(ProjectFile.created_at.desc(), ProjectFile.id.desc())
        .all()
    )
    image_payloads = []
    for image in images:
        mimetype = _image_mimetype(image)
        if mimetype is None:
            continue
        image_payloads.append({
            "id": image.id,
            "file_name": image.file_name,
            "source_sheet": image.source_sheet,
            "source_file_id": image.source_file_id,
            "file_type": mimetype,
            "uploaded_at": image.created_at.isoformat() if image.created_at else None,
            "url": url_for(
                "projects.get_project_image",
                project_id=project_id,
                file_id=image.id,
            ),
        })

    return jsonify({"images": image_payloads}), 200


@projects_bp.route(
    "/projects/<int:project_id>/images/<int:file_id>",
    methods=["GET"],
)
@login_required
def get_project_image(project_id: int, file_id: int):
    image = ProjectFile.query.filter_by(
        id=file_id,
        project_id=project_id,
    ).first()
    if image is None:
        return jsonify({"error": "Project image not found."}), 404

    mimetype = _image_mimetype(image)
    if mimetype is None:
        return jsonify({"error": "Project file is not an image."}), 404
    return _serve_project_file(image, mimetype, file_label="Image file")


@projects_bp.route("/projects/<int:project_id>", methods=["PATCH"])
@login_required
def update_project(project_id: int):
    project = db.session.get(Project, project_id)
    if project is None:
        return jsonify({"error": "Project not found."}), 404

    changes = request.get_json(silent=True)
    if not isinstance(changes, dict) or not changes:
        return jsonify({"error": "Provide at least one project field to update."}), 400

    normalized, error = _validate_project_changes(changes)
    if error:
        return jsonify({"error": error}), 400

    for field, value in normalized.items():
        setattr(project, field, value)
        if field == "production_po_quantity":
            record_source(
                project_id,
                "project",
                project.id,
                field,
                kind="manual",
                user_id=current_user.id,
            )
    db.session.commit()

    total, missing = _project_bom_counts(project_id)
    return jsonify({
        "project": {
            **_project_payload(project),
            "stage": project.status,
            "created_at": project.created_at.isoformat() if project.created_at else None,
            **_completeness(total, missing),
        }
    }), 200


@projects_bp.route("/projects", methods=["POST"])
@login_required
def create_project():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Project name is required."}), 400

    planning_values = {}
    if "production_po_quantity" in data:
        planning_values, error = _validate_project_changes(
            {"production_po_quantity": data["production_po_quantity"]}
        )
        if error:
            return jsonify({"error": error}), 400

    project = Project(
        name=name,
        status=data.get("status") or "in progress",
        **planning_values,
    )
    db.session.add(project)
    db.session.flush()
    for field in ("name", "status"):
        record_source(project.id, "project", project.id, field, kind="manual", user_id=current_user.id)
    if "production_po_quantity" in planning_values:
        record_source(
            project.id,
            "project",
            project.id,
            "production_po_quantity",
            kind="manual",
            user_id=current_user.id,
        )
    db.session.commit()
    return jsonify({"project": _project_payload(project)}), 201


@projects_bp.route("/bom-lines/<int:material_id>", methods=["PATCH"])
@projects_bp.route("/materials/<int:material_id>", methods=["PATCH"])
@login_required
def update_material(material_id: int):
    material = db.session.get(ProjectMaterial, material_id)
    if material is None:
        return jsonify({"error": "BOM line not found."}), 404

    changes = request.get_json(silent=True)
    if not isinstance(changes, dict) or not changes:
        return jsonify({"error": "Provide at least one BOM field to update."}), 400

    normalized, error = _validate_material_changes(changes)
    if error:
        return jsonify({"error": error}), 400
    if normalized.get("vendor_id") is not None and db.session.get(
        Vendor, normalized["vendor_id"]
    ) is None:
        return jsonify({"error": "Vendor not found."}), 404

    old_values = {field: getattr(material, field) for field in normalized}
    project_id = material.colorway.project_id
    for field, value in normalized.items():
        setattr(material, field, value)
        if field in MATERIAL_FIELDS:
            record_source(project_id, "material", material.id, field, kind="manual", user_id=current_user.id)
    db.session.add_all(_change_entries(
        project_id=project_id,
        user_id=current_user.id,
        action="updated",
        material_id=material.id,
        values=normalized,
        old_values=old_values,
    ))

    sync_project_tasks(project_id)
    db.session.commit()
    return _bom_line_response(material, project_id), 200


@projects_bp.route("/projects/<int:project_id>/bom-lines", methods=["POST"])
@login_required
def create_bom_line(project_id: int):
    project = db.session.get(Project, project_id)
    if project is None:
        return jsonify({"error": "Project not found."}), 404

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "A JSON object is required."}), 400
    if "colorway_id" not in body:
        return jsonify({"error": "A colorway_id is required."}), 400

    colorway_id = body.pop("colorway_id")
    if isinstance(colorway_id, bool) or not isinstance(colorway_id, int):
        return jsonify({"error": "colorway_id must be an integer."}), 400
    colorway = ProjectColor.query.filter_by(
        id=colorway_id,
        project_id=project_id,
    ).first()
    if colorway is None:
        return jsonify({"error": "Colorway not found for this project."}), 404

    if "quantity" not in body:
        body["quantity"] = None
    normalized, error = _validate_material_changes(body)
    if error:
        return jsonify({"error": error}), 400
    if normalized.get("vendor_id") is not None and db.session.get(
        Vendor, normalized["vendor_id"]
    ) is None:
        return jsonify({"error": "Vendor not found."}), 404

    material = ProjectMaterial(colorway=colorway, **normalized)
    db.session.add(material)
    db.session.flush()
    for field in normalized:
        if field in MATERIAL_FIELDS:
            record_source(project_id, "material", material.id, field, kind="manual", user_id=current_user.id)
    db.session.add_all(_change_entries(
        project_id=project_id,
        user_id=current_user.id,
        action="created",
        material_id=material.id,
        values={field: getattr(material, field) for field in MATERIAL_FIELDS},
    ))
    sync_project_tasks(project_id)
    db.session.commit()
    return _bom_line_response(material, project_id), 201


@projects_bp.route("/bom-lines/<int:material_id>", methods=["DELETE"])
@login_required
def delete_bom_line(material_id: int):
    material = db.session.get(ProjectMaterial, material_id)
    if material is None:
        return jsonify({"error": "BOM line not found."}), 404

    project_id = material.colorway.project_id
    old_values = {field: getattr(material, field) for field in MATERIAL_FIELDS}
    db.session.add_all(_change_entries(
        project_id=project_id,
        user_id=current_user.id,
        action="deleted",
        material_id=material.id,
        values={field: None for field in MATERIAL_FIELDS},
        old_values=old_values,
    ))
    ValueSource.query.filter_by(project_id=project_id, entity_type="material", entity_id=material.id).delete()
    Task.query.filter_by(bom_line_id=material.id).delete(synchronize_session=False)
    db.session.delete(material)
    db.session.commit()
    return jsonify({
        "deleted": True,
        "id": material_id,
        "missing_bom_items": _missing_bom_count(project_id),
    }), 200


@projects_bp.route("/projects/<int:project_id>/history", methods=["GET"])
@login_required
def project_history(project_id: int):
    if db.session.get(Project, project_id) is None:
        return jsonify({"error": "Project not found."}), 404

    entries = (
        db.session.query(ProjectChangeLog, User.username)
        .outerjoin(User, ProjectChangeLog.user_id == User.id)
        .filter(ProjectChangeLog.project_id == project_id)
        .order_by(ProjectChangeLog.changed_at.desc(), ProjectChangeLog.id.desc())
        .limit(500)
        .all()
    )
    return jsonify({
        "history": [
            {
                "id": entry.id,
                "project_id": entry.project_id,
                "user_id": entry.user_id,
                "username": username,
                "action": entry.action,
                "entity_type": entry.entity_type,
                "entity_id": entry.entity_id,
                "field_name": entry.field_name,
                "old_value": entry.old_value,
                "new_value": entry.new_value,
                "changed_at": entry.changed_at.isoformat() if entry.changed_at else None,
            }
            for entry, username in entries
        ]
    }), 200


@projects_bp.route("/projects/<int:project_id>/import", methods=["POST"])
@login_required
def import_project_document(project_id: int):
    project = db.session.get(Project, project_id)
    if project is None:
        return jsonify({"error": "Project not found."}), 404

    upload = request.files.get("file")
    try:
        summary = import_uploaded_document(
            upload=upload,
            project=project,
            user_id=current_user.id,
            upload_dir=_upload_dir(),
        )
    except DocumentImportError as exc:
        db.session.rollback()
        return jsonify({"error": exc.message}), exc.status_code

    return jsonify(_summary_payload(summary)), 200


@projects_bp.route("/projects/import", methods=["POST"])
@login_required
def import_new_project_document():
    upload = request.files.get("file")
    name = (request.form.get("name") or "").strip()
    if not name and upload and upload.filename:
        name = Path(upload.filename).stem[:100]
    if not name:
        name = "Imported project"

    project = Project(name=name, status="in progress")
    db.session.add(project)
    db.session.flush()

    try:
        summary = import_uploaded_document(
            upload=upload,
            project=project,
            user_id=current_user.id,
            upload_dir=_upload_dir(),
        )
    except DocumentImportError as exc:
        db.session.rollback()
        return jsonify({"error": exc.message}), exc.status_code

    for field in ("name", "status"):
        record_source(project.id, "project", project.id, field,
                      kind="manual" if field == "name" and request.form.get("name") else "generated",
                      user_id=current_user.id)
    if summary.project_fields_updated:
        description = project.description
        if description and not project.name.startswith(description[:20]):
            pass
    db.session.commit()
    return jsonify(_summary_payload(summary)), 201


def _project_payload(project: Project) -> dict:
    return {
        "id": project.id,
        "name": project.name,
        "status": project.status,
        "style_no": project.style_no,
        "po_no": project.po_no,
        "project_date": project.project_date.isoformat() if project.project_date else None,
        "customer": project.customer,
        "size_range": project.size_range,
        "season": project.season,
        "fabric_yarn": project.fabric_yarn,
        "designer": project.designer,
        "weight": project.weight,
        "description": project.description,
        "production_po_quantity": project.production_po_quantity,
        "total_cost": _project_total_cost(project),
        "archived": project.archived,
    }


def _summary_payload(summary) -> dict:
    payload = {
        "project_id": summary.project_id,
        "project_fields_updated": summary.project_fields_updated,
        "file_id": summary.file_record_id,
        "images_created": summary.images_created,
        "images_skipped": summary.images_skipped,
        "image_warnings": summary.image_warnings,
        "missing_bom_items": _missing_bom_count(summary.project_id),
    }
    if summary.bom:
        payload["bom"] = {
            "materials_created": summary.bom.materials_created,
            "colorways_created": summary.bom.colorways_created,
            "rows_processed": summary.bom.rows_processed,
            "sheet_name": summary.bom.sheet_name,
            "skipped_rows": summary.bom.skipped_rows,
        }
    if summary.measurements:
        payload["measurements"] = {
            "points_created": summary.measurements.points_created,
            "sheet_name": summary.measurements.sheet_name,
        }
    return payload


def _upload_dir() -> Path:
    base = Path(current_app.config.get("UPLOAD_FOLDER", "uploads"))
    if not base.is_absolute():
        base = Path(current_app.root_path).parent / base
    return base


def project_source_payload(project):
    project_id = project.id
    sources = ValueSource.query.filter_by(project_id=project_id).all()
    def values(entity, kind, fields):
        return serialize_values(entity, fields, {s.field: s for s in sources if s.entity_type == kind and s.entity_id == entity.id})
    payload = _project_payload(project)
    payload["fields"] = values(project, "project", PROJECT_FIELDS)
    payload["materials"] = [{"id": m.id, "colorway_id": c.id, "status": _material_status(m), "fields": values(m, "material", MATERIAL_FIELDS)} for c in project.colorways for m in c.materials]
    payload["measurements"] = [{"id": p.id, "fields": values(p, "measurement", MEASUREMENT_FIELDS)} for p in project.measurement_points]
    return payload


def project_dashboard(project_id):
    from src.api.routes.project_detail import get_project
    return get_project(project_id)


@projects_bp.route("/projects/<int:project_id>", methods=["PATCH"])
@projects_bp.route("/projects/<int:project_id>/materials/<int:material_id>", methods=["PATCH"])
@projects_bp.route("/projects/<int:project_id>/measurements/<int:point_id>", methods=["PATCH"])
@login_required
def update_values(project_id, material_id=None, point_id=None):
    project = db.session.get(Project, project_id)
    if project is None:
        return jsonify(error="Project not found."), 404
    entity, kind, fields = project, "project", PROJECT_FIELDS
    if material_id is not None:
        entity = ProjectMaterial.query.join(ProjectMaterial.colorway).filter_by(project_id=project_id).filter(ProjectMaterial.id == material_id).first()
        kind, fields = "material", MATERIAL_FIELDS
    elif point_id is not None:
        entity = PointsMeasured.query.filter_by(id=point_id, project_id=project_id).first()
        kind, fields = "measurement", MEASUREMENT_FIELDS
    if entity is None:
        return jsonify(error="Value record not found."), 404
    data = request.get_json(silent=True)
    allowed_fields = set(fields) | {"vendor_id"} if kind == "material" else fields
    if not isinstance(data, dict) or not data or any(k not in allowed_fields for k in data):
        return jsonify(error="Provide supported fields to update."), 400
    if kind == "material":
        normalized, error = _validate_material_changes(data)
        if error:
            return jsonify(error=error), 400
        if normalized.get("vendor_id") is not None and db.session.get(
            Vendor, normalized["vendor_id"]
        ) is None:
            return jsonify(error="Vendor not found."), 404
        old_values = {field: getattr(entity, field) for field in normalized}
        for field, value in normalized.items():
            setattr(entity, field, value)
            if field in MATERIAL_FIELDS:
                record_source(project_id, kind, entity.id, field, kind="manual", user_id=current_user.id)
        db.session.add_all(_change_entries(project_id=project_id, user_id=current_user.id,
                           action="updated", material_id=entity.id, values=normalized, old_values=old_values))
        sync_project_tasks(project_id)
        db.session.commit()
        return project_dashboard(project_id)
    if kind == "project":
        normalized, error = _validate_project_changes(data)
        if error:
            return jsonify(error=error), 400
        for field, value in normalized.items():
            setattr(project, field, value)
            record_source(project_id, kind, project.id, field, kind="manual", user_id=current_user.id)
        db.session.commit()
        return project_dashboard(project_id)

    try:
        for field, value in data.items():
            column = entity.__table__.columns[field]
            if value is None and not column.nullable:
                raise ValueError(f"{field} is required.")
            if field == "quantity":
                if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                    raise ValueError("quantity must be an integer.")
            elif value is not None:
                if not isinstance(value, str):
                    raise ValueError(f"{field} must be text.")
                if getattr(column.type, "length", None) and len(value) > column.type.length:
                    raise ValueError(f"{field} is too long.")
                if field == "project_date":
                    value = date.fromisoformat(value)
                if field == "name" and entity is project and not value.strip():
                    raise ValueError("Project name is required.")
            setattr(entity, field, value)
            record_source(project_id, kind, entity.id, field, kind="manual", user_id=current_user.id)
        db.session.commit()
    except (ValueError, TypeError) as exc:
        db.session.rollback()
        return jsonify(error=str(exc)), 400
    return project_dashboard(project_id)


@projects_bp.route("/projects/<int:project_id>/files/<int:file_id>", methods=["GET"])
@login_required
def open_source_file(project_id, file_id):
    file = ProjectFile.query.filter_by(id=file_id, project_id=project_id).first()
    if file is None or not file.file_path:
        return jsonify(error="Source file not found."), 404
    from src.api.routes.project_detail import get_file
    return get_file(file_id)
