from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from src.api.lib.material_fields import is_colorway_column, match_bom_field, normalize_header
from src.api.extensions import db
from src.api.models import Project, ProjectColor, ProjectMaterial
from src.api.services.import_errors import DocumentImportError
from src.api.services.measurements_import import _find_measurement_header
from src.api.services.spreadsheet_utils import (
    cell_text as spreadsheet_cell_text,
    find_header_row,
    load_sheet_rows,
    parse_quantity,
    pick_sheet_names,
    row_has_content,
)


def _bom_cell_text(value):
    text = spreadsheet_cell_text(value)
    return None if text is not None and text.casefold() in {'n/a', 'tbd'} else text


def _category_from_section(value: Any) -> Optional[str]:
    normalized = normalize_header(value).rstrip(":")
    labels = {
        "fabric": "Fabrics",
        "fabrics": "Fabrics",
        "zipper": "Zippers",
        "zippers": "Zippers",
        "trim": "Trims",
        "trims": "Trims",
        "thread": "Trims",
        "packaging": "Packaging",
        "label": "Packaging",
        "labels": "Packaging",
        "labels & packaging": "Packaging",
        "labels and packaging": "Packaging",
    }
    return labels.get(normalized)


def _category_from_material_name(value: Optional[str]) -> Optional[str]:
    normalized = normalize_header(value)
    if not normalized:
        return None

    terms = (
        (("zipper", "zip"), "Zippers"),
        (("fabric", "shell", "lining", "interlining", "fleece", "jersey"), "Fabrics"),
        (("trim", "thread", "button", "snap", "elastic", "drawcord", "cord", "buckle",
          "eyelet", "rivet", "toggle", "hook and loop"), "Trims"),
        (("packaging", "label", "hangtag", "hang tag", "polybag", "carton", "sticker"), "Packaging"),
    )
    for words, category in terms:
        if any(word in normalized for word in words):
            return category
    return None


def _section_category_from_row(row: tuple[Any, ...]) -> Optional[str]:
    categories = {
        category
        for value in row
        if (category := _category_from_section(_bom_cell_text(value))) is not None
    }
    return categories.pop() if len(categories) == 1 else None


@dataclass
class BomImportResult:
    materials_created: int = 0
    colorways_created: int = 0
    rows_processed: int = 0
    sheet_name: Optional[str] = None
    skipped_rows: list[int] = field(default_factory=list)


def import_bom_from_file(
    path: Path,
    project: Project,
    *,
    file_name: Optional[str] = None,
    allow_missing: bool = False,
) -> BomImportResult:
    file_name = file_name or path.name
    sheet_names = pick_sheet_names(path, ("bill of material", "bom"))
    last_error: Optional[str] = None
    parsing_error = False
    for sheet_name in sheet_names:
        try:
            rows = load_sheet_rows(path, sheet_name)
            # Measurement tables share aliases such as code/notes/size with BOMs.
            # Explicit POM headers identify specs even when no BOM tab exists.
            measurement_header = _find_measurement_header(rows)
            if measurement_header is not None:
                header_row, _, name_col, *_ = measurement_header
                cells = next(row for number, row in rows if number == header_row)
                if normalize_header(cells[name_col]) in {
                    "points measured", "point name", "measurement",
                }:
                    continue
            header = find_header_row(rows)
            if header is None:
                last_error = f"No BOM header row found in sheet '{sheet_name}'."
                continue
            header_row_number, field_map, raw_headers = header
            field_map = _resolve_section_fields(field_map, raw_headers)
            color_columns = _detect_colorway_columns(raw_headers, field_map)
            if color_columns:
                return _import_wide_bom(
                    project,
                    rows,
                    header_row_number,
                    field_map,
                    raw_headers,
                    color_columns,
                    file_name=file_name,
                    sheet_name=sheet_name,
                )
            return _import_long_bom(
                project,
                rows,
                header_row_number,
                field_map,
                raw_headers,
                file_name=file_name,
                sheet_name=sheet_name,
            )
        except DocumentImportError:
            raise
        except Exception as exc:
            parsing_error = True
            last_error = str(exc)
    if allow_missing and not parsing_error:
        return BomImportResult()
    raise DocumentImportError(
        last_error or "Could not locate a bill of materials in this file."
    )


def _detect_colorway_columns(
    raw_headers: dict[int, str],
    field_map: dict[int, str],
) -> list[tuple[int, str]]:
    columns: list[tuple[int, str]] = []
    for col_index, header in raw_headers.items():
        mapped = field_map.get(col_index)
        if is_colorway_column(header, mapped):
            columns.append((col_index, str(header).strip()))
    return columns


def _resolve_section_fields(field_map, raw_headers):
    """Symbol-based packs put part names beside a separate material-content column."""
    headers = {column: normalize_header(value) for column, value in raw_headers.items()}
    if any('symbol' in value for value in headers.values()) and 'content' in headers.values():
        field_map = dict(field_map)
        for column, value in headers.items():
            if value in {'fabric', 'trims', 'thread', 'labels & packaging', 'labels & packaging:'}:
                field_map[column] = 'name'
    return field_map


def _is_repeated_header(row, field_map):
    matches = sum(
        match_bom_field(_bom_cell_text(row[column]) or '') == field
        for column, field in field_map.items() if column < len(row)
    )
    return matches >= 3


def _is_instruction_section(row, field_map):
    payload = _build_row_payload(row, field_map)
    label = normalize_header(payload.get('name'))
    return label in {'general', 'general instructions', 'construction notes', 'instructions'} and not any(
        payload.get(field) for field in ('material', 'supplier', 'article_no', 'quantity', 'material_size', 'uom')
    )


def _get_or_create_colorway(project: Project, name: str) -> tuple[ProjectColor, bool]:
    normalized = name.strip()
    existing = ProjectColor.query.filter_by(
        project_id=project.id,
        name=normalized,
    ).first()
    if existing:
        return existing, False
    colorway = ProjectColor(name=normalized, project_id=project.id)
    project.colorways.append(colorway)
    db.session.add(colorway)
    return colorway, True


def _build_row_payload(
    row: tuple[Any, ...],
    field_map: dict[int, str],
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for col_index, canonical in field_map.items():
        if col_index >= len(row):
            continue
        value = _bom_cell_text(row[col_index])
        if value is None:
            continue
        if canonical == "quantity":
            payload[canonical] = parse_quantity(row[col_index])
        elif canonical == "name" and payload.get("name"):
            continue
        else:
            payload[canonical] = value
    # A missing UOM column uses the measured size; an explicit blank UOM stays blank.
    if "uom" not in field_map.values() and payload.get("material_size") is not None:
        payload["uom"] = payload["material_size"]
    if "supplier_contact" not in field_map.values() and payload.get("supplier") is not None:
        payload["supplier_contact"] = payload["supplier"]
    return payload


def _should_skip_bom_row(name: Optional[str]) -> bool:
    if not name:
        return True
    upper = name.upper()
    if name.startswith("*") or "DO NOT PURCHASE" in upper:
        return True
    if "STREET" in upper and any(token in upper for token in ("MT", "AVE", "BOZEMAN")):
        return True
    normalized = normalize_header(name)
    if "match to bom" in normalized:
        return True
    if normalized in {"fabric", "trims", "thread", "colorways"}:
        return True
    return False


def _compose_notes(payload: dict[str, Any]) -> Optional[str]:
    parts: list[str] = []
    for key in ("category", "yield", "measurement"):
        value = payload.get(key)
        if value is None or str(value).strip() == "":
            continue
        label = key.replace("_", " ").title()
        parts.append(f"{label}: {value}")
    existing = payload.get("notes")
    if existing:
        parts.append(str(existing))
    if not parts:
        return None
    return " | ".join(parts)[:1000]


def _create_material(
    colorway: ProjectColor,
    payload: dict[str, Any],
    *,
    category: Optional[str],
    file_name: str,
    row_number: int,
) -> ProjectMaterial:
    notes_payload = dict(payload)
    source_payload = {**payload, "category": category} if category is not None else payload
    material = ProjectMaterial(
        colorway=colorway,
        name=payload.get("name"),
        material=payload.get("material"),
        supplier=payload.get("supplier"),
        supplier_contact=payload.get("supplier_contact"),
        quantity=payload.get("quantity"),
        location=payload.get("location"),
        article_no=payload.get("article_no"),
        material_size=payload.get("material_size"),
        uom=payload.get("uom"),
        color=payload.get("color"),
        category=category,
        notes=_compose_notes(notes_payload),
        import_source_file=file_name,
        import_source_row=row_number,
        import_field_sources=_field_sources(
            file_name=file_name,
            row_number=row_number,
            payload=source_payload,
        ),
    )
    colorway.materials.append(material)
    return material


def _field_sources(
    *,
    file_name: str,
    row_number: int,
    payload: dict[str, Any],
) -> str:
    fields = {key: {"file": file_name, "row": row_number} for key in payload}
    return json.dumps({"import": {"file": file_name, "row": row_number, "fields": fields}})


def _import_wide_bom(
    project: Project,
    rows: list[tuple[int, tuple[Any, ...]]],
    header_row_number: int,
    field_map: dict[int, str],
    raw_headers: dict[int, str],
    color_columns: list[tuple[int, str]],
    *,
    file_name: str,
    sheet_name: str,
) -> BomImportResult:
    result = BomImportResult(sheet_name=sheet_name)
    colorway_cache: dict[str, ProjectColor] = {}
    current_category = _section_category_from_row(tuple(raw_headers.values())) if raw_headers else None

    for row_number, row in rows:
        if row_number <= header_row_number:
            continue
        if not row_has_content(row):
            continue
        if _is_instruction_section(row, field_map):
            break
        if _is_repeated_header(row, field_map):
            current_category = _section_category_from_row(row)
            continue
        base_payload = _build_row_payload(row, field_map)
        name = base_payload.get('name')
        section_category = _category_from_section(name)
        if section_category and not any(
            base_payload.get(field)
            for field in ("material", "supplier", "article_no", "quantity", "material_size", "uom", "location")
        ):
            current_category = section_category
            continue
        if _should_skip_bom_row(name):
            result.skipped_rows.append(row_number)
            continue

        if not base_payload.get("name"):
            base_payload["name"] = name
        result.rows_processed += 1

        for col_index, colorway_name in color_columns:
            color_value = _bom_cell_text(row[col_index]) if col_index < len(row) else None
            if colorway_name not in colorway_cache:
                colorway, created = _get_or_create_colorway(project, colorway_name)
                colorway_cache[colorway_name] = colorway
                if created:
                    result.colorways_created += 1
            else:
                colorway = colorway_cache[colorway_name]

            payload = dict(base_payload)
            payload["color"] = color_value
            _create_material(
                colorway,
                payload,
                category=current_category or _category_from_material_name(name)
                or _category_from_section(base_payload.get("category")),
                file_name=file_name,
                row_number=row_number,
            )
            result.materials_created += 1

    if result.materials_created == 0:
        raise DocumentImportError(
            f"No BOM rows were imported from sheet '{sheet_name}'."
        )
    return result


def _import_long_bom(
    project: Project,
    rows: list[tuple[int, tuple[Any, ...]]],
    header_row_number: int,
    field_map: dict[int, str],
    raw_headers: dict[int, str],
    *,
    file_name: str,
    sheet_name: str,
) -> BomImportResult:
    result = BomImportResult(sheet_name=sheet_name)
    color_columns = _detect_colorway_columns(raw_headers, field_map)
    colorway_cache: dict[str, ProjectColor] = {}
    current_category = _section_category_from_row(tuple(raw_headers.values())) if raw_headers else None

    for row_number, row in rows:
        if row_number <= header_row_number:
            continue
        if not row_has_content(row):
            continue
        if _is_instruction_section(row, field_map):
            break
        if _is_repeated_header(row, field_map):
            current_category = _section_category_from_row(row)
            continue

        base_payload = _build_row_payload(row, field_map)
        name = base_payload.get("name") or (_bom_cell_text(row[0]) if row else None)
        section_category = _category_from_section(name)
        if section_category and not any(
            base_payload.get(field)
            for field in ("material", "supplier", "article_no", "quantity", "material_size", "uom", "location")
        ):
            current_category = section_category
            continue
        if _should_skip_bom_row(name):
            result.skipped_rows.append(row_number)
            continue
        if not name and not base_payload.get("material"):
            result.skipped_rows.append(row_number)
            continue

        base_payload["name"] = name
        result.rows_processed += 1

        row_colors: list[tuple[str, Optional[str]]] = []
        explicit_color = base_payload.pop("color", None)
        if explicit_color:
            row_colors.append((explicit_color, explicit_color))
        for _, color_header in color_columns:
            col_index = next(
                (idx for idx, raw in raw_headers.items() if raw == color_header),
                None,
            )
            if col_index is None or col_index >= len(row):
                continue
            value = _bom_cell_text(row[col_index])
            if value:
                row_colors.append((color_header, value))

        if not row_colors:
            row_colors.append(("Default", explicit_color))

        for colorway_name, color_value in row_colors:
            if colorway_name not in colorway_cache:
                colorway, created = _get_or_create_colorway(project, colorway_name)
                colorway_cache[colorway_name] = colorway
                if created:
                    result.colorways_created += 1
            else:
                colorway = colorway_cache[colorway_name]

            payload = dict(base_payload)
            payload["color"] = color_value
            _create_material(
                colorway,
                payload,
                category=current_category or _category_from_material_name(name)
                or _category_from_section(base_payload.get("category")),
                file_name=file_name,
                row_number=row_number,
            )
            result.materials_created += 1

    if result.materials_created == 0:
        raise DocumentImportError(
            f"No BOM rows were imported from sheet '{sheet_name}'."
        )
    return result
