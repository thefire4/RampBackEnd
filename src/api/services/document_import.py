from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from flask import current_app
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

from src.api.extensions import db
from src.api.models import Project, ProjectFile, ProjectMaterial, PointsMeasured
from src.api.services.provenance import record_source, MATERIAL_FIELDS, MEASUREMENT_FIELDS
from src.api.services.excel_images import extract_excel_images
from src.api.services.bom_import import BomImportResult, import_bom_from_file
from src.api.services.import_errors import DocumentImportError
from src.api.services.measurements_import import (
    MeasurementImportResult,
    import_measurements_from_file,
)
from src.api.services.tasks import sync_project_tasks
from src.api.services.tech_pack_import import (
    apply_project_details,
    extract_project_details_from_file,
)


@dataclass
class DocumentImportSummary:
    project_id: int
    project_fields_updated: list[str] = field(default_factory=list)
    bom: Optional[BomImportResult] = None
    measurements: Optional[MeasurementImportResult] = None
    file_record_id: Optional[int] = None
    images_created: int = 0
    images_skipped: int = 0
    image_warnings: list[str] = field(default_factory=list)


def import_uploaded_document(
    *,
    upload: FileStorage,
    project: Project,
    user_id: int,
    upload_dir: Path,
    import_bom: bool = True,
    import_measurements: bool = True,
    import_project_details: bool = True,
) -> DocumentImportSummary:
    if not upload or not upload.filename:
        raise DocumentImportError("No file was uploaded.")

    suffix = Path(upload.filename).suffix.lower()
    if suffix not in {".xlsx", ".xlsm", ".csv", ".pdf", ".xltx", ".xltm"}:
        raise DocumentImportError(
            f"File '{upload.filename}' has unsupported type '{suffix}'. "
            "Upload Excel, CSV, or PDF.",
            status_code=415,
        )

    max_size = current_app.config["MAX_UPLOAD_SIZE"]
    upload_size = _upload_size(upload)
    if upload_size > max_size:
        raise DocumentImportError(
            f"File '{upload.filename}' is too large "
            f"({upload_size} bytes; maximum is {max_size} bytes).",
            status_code=413,
        )

    stored_path: Optional[Path] = None
    try:
        stored_path = _persist_upload(upload, upload_dir, suffix)
        return _import_saved_file(
            stored_path,
            project=project,
            user_id=user_id,
            original_filename=upload.filename,
            image_dir=upload_dir / "images",
            import_bom=import_bom,
            import_measurements=import_measurements,
            import_project_details=import_project_details,
        )
    except DocumentImportError as exc:
        if stored_path is not None:
            stored_path.unlink(missing_ok=True)
        raise DocumentImportError(
            f"Could not import '{upload.filename}': {exc.message}",
            status_code=exc.status_code,
        ) from exc
    except Exception as exc:
        if stored_path is not None:
            stored_path.unlink(missing_ok=True)
        reason = str(exc) or exc.__class__.__name__
        raise DocumentImportError(
            f"Could not import '{upload.filename}': {reason}"
        ) from exc


def import_document_path(
    path: Path,
    *,
    project: Project,
    user_id: int,
    original_filename: Optional[str] = None,
    import_bom: bool = True,
    import_measurements: bool = True,
    import_project_details: bool = True,
) -> DocumentImportSummary:
    return _import_saved_file(
        path,
        project=project,
        user_id=user_id,
        original_filename=original_filename or path.name,
        import_bom=import_bom,
        import_measurements=import_measurements,
        import_project_details=import_project_details,
    )


def _import_saved_file(
    path: Path,
    *,
    project: Project,
    user_id: int,
    original_filename: str,
    import_bom: bool,
    import_measurements: bool,
    import_project_details: bool,
    image_dir: Optional[Path] = None,
) -> DocumentImportSummary:
    file_name = original_filename
    old_materials = {m.id for c in project.colorways for m in c.materials}
    old_points = {p.id for p in project.measurement_points}
    summary = DocumentImportSummary(project_id=project.id)

    if import_project_details and path.suffix.lower() in {
        ".xlsx",
        ".xlsm",
        ".csv",
        ".pdf",
        ".xltx",
        ".xltm",
    }:
        details = extract_project_details_from_file(path)
        summary.project_fields_updated = apply_project_details(project, details)

    if import_bom and path.suffix.lower() in {".xlsx", ".xlsm", ".csv", ".xltx", ".xltm"}:
        summary.bom = import_bom_from_file(path, project, file_name=file_name, allow_missing=True)

    if import_measurements and path.suffix.lower() in {
        ".xlsx",
        ".xlsm",
        ".csv",
        ".xltx",
        ".xltm",
    }:
        summary.measurements = import_measurements_from_file(path, project)

    file_record = ProjectFile(
        project=project,
        user_id=user_id,
        file_name=file_name,
        file_path=str(path.resolve()),
        file_type=path.suffix.lower().lstrip("."),
        has_bom=bool(summary.bom and summary.bom.materials_created),
        has_measurements=bool(summary.measurements and summary.measurements.points_created),
    )
    db.session.add(file_record)
    db.session.flush()
    for field in summary.project_fields_updated:
        record_source(project.id, "project", project.id, field, kind="file", file=file_record)
    for colorway in project.colorways:
        for material in colorway.materials:
            if material.id in old_materials:
                continue
            for field in MATERIAL_FIELDS:
                if getattr(material, field) is not None:
                    record_source(project.id, "material", material.id, field, kind="file", file=file_record,
                                  sheet=summary.bom.sheet_name, row=material.import_source_row)
    for point in PointsMeasured.query.filter_by(project_id=project.id).all():
        if point.id in old_points:
            continue
        for field in MEASUREMENT_FIELDS:
            if getattr(point, field) is not None:
                record_source(project.id, "measurement", point.id, field, kind="file", file=file_record,
                              sheet=summary.measurements.sheet_name, row=getattr(point, "_source_row", None))
    image_paths = []
    try:
        extraction = extract_excel_images(path)
        summary.images_skipped = extraction.skipped
        summary.image_warnings = extraction.warnings
        if extraction.images:
            if image_dir is None:
                root = Path(current_app.config.get("UPLOAD_FOLDER", "uploads"))
                if not root.is_absolute():
                    root = Path(current_app.root_path).parent / root
                image_dir = root / "images"
            image_dir.mkdir(parents=True, exist_ok=True)
        for index, image in enumerate(extraction.images, 1):
            target = image_dir / (uuid.uuid4().hex + image.extension)
            image_paths.append(target)
            target.write_bytes(image.data)
            db.session.add(ProjectFile(
                project=project, user_id=user_id,
                file_name=f"{secure_filename(image.sheet) or 'sheet'}_{index}{image.extension}",
                file_path=str(target.resolve()), file_type=image.mimetype,
                source_sheet=image.sheet, source_file_id=file_record.id,
                has_illustrations=True,
            ))
            summary.images_created += 1
        file_record.has_illustrations = summary.images_created > 0
        sync_project_tasks(project.id)
        db.session.commit()
    except Exception:
        for target in image_paths:
            target.unlink(missing_ok=True)
        raise
    summary.file_record_id = file_record.id
    return summary


def _persist_upload(upload: FileStorage, upload_dir: Path, suffix: str) -> Path:
    upload_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = secure_filename(Path(upload.filename).stem) or "upload"
    unique = uuid.uuid4().hex[:8]
    target = upload_dir / f"{safe_stem}_{unique}{suffix}"
    try:
        upload.save(target)
    except OSError as exc:
        raise DocumentImportError(f"Could not save uploaded file: {exc}") from exc
    return target


def _upload_size(upload: FileStorage) -> int:
    try:
        position = upload.stream.tell()
        upload.stream.seek(0, 2)
        size = upload.stream.tell()
        upload.stream.seek(position)
        return size
    except (AttributeError, OSError, ValueError) as exc:
        if upload.content_length is not None:
            return upload.content_length
        raise DocumentImportError(
            f"Could not determine the size of '{upload.filename}': {exc}"
        ) from exc
