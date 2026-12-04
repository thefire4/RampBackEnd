"""Project follow-ups and transactional, field-level audit history."""
from datetime import datetime, timezone
import re

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from src.api.extensions import db
from src.api.models import FollowUp, Project, ProjectChangeLog, Task

follow_ups_bp = Blueprint("follow_ups", __name__)
FIELDS = ("asked_to", "question", "reply", "task_id", "remind_at")


def _payload(follow_up):
    return {
        "id": follow_up.id,
        "project_id": follow_up.project_id,
        **{field: getattr(follow_up, field) for field in FIELDS},
        "remind_at": follow_up.remind_at.isoformat() if follow_up.remind_at else None,
        "created_at": follow_up.created_at.isoformat(),
        "updated_at": follow_up.updated_at.isoformat(),
    }


def _validate(body, *, project_id, creating=False):
    if not isinstance(body, dict) or not body:
        return None, "Provide follow-up fields as a non-empty JSON object."
    if set(body) - set(FIELDS):
        return None, "One or more follow-up fields cannot be edited."
    if creating and not {"asked_to", "question"}.issubset(body):
        return None, "asked_to and question are required."
    values = {}
    for field, value in body.items():
        if field in {"task_id", "remind_at"}:
            if value is None:
                values[field] = None
            elif field == "task_id":
                if isinstance(value, bool) or not isinstance(value, int):
                    return None, "task_id must be an integer or null."
                task = db.session.get(Task, value)
                if task is None or task.project_id != project_id:
                    return None, "Task not found for this project."
                values[field] = value
            else:
                error = "remind_at must be an ISO date and time (YYYY-MM-DDTHH:MM[:SS], optional UTC offset) or null."
                if not isinstance(value, str) or not re.fullmatch(
                    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?", value
                ):
                    return None, error
                try:
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    # Store UTC without tzinfo for MySQL DATETIME; unzoned input is UTC.
                    if parsed.tzinfo is not None:
                        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
                except (ValueError, OverflowError):
                    return None, error
                values[field] = parsed
            continue
        if field == "reply" and value is None:
            values[field] = None
            continue
        if not isinstance(value, str):
            return None, f"{field} must be a string."
        value = value.strip()
        if field != "reply" and not value:
            return None, f"{field} cannot be blank."
        # MySQL TEXT has a 65,535-byte limit.
        if (field == "asked_to" and len(value) > 255) or len(value.encode("utf-8")) > 65535:
            return None, f"{field} is too long."
        values[field] = value
    return values, None


def _log(follow_up, action, old, new):
    for field in FIELDS:
        if action == "updated" and old[field] == new[field]:
            continue
        db.session.add(ProjectChangeLog(
            project_id=follow_up.project_id,
            user_id=current_user.id,
            action=action,
            entity_type="follow_up",
            entity_id=follow_up.id,
            field_name=field,
            old_value=None if old.get(field) is None else str(old[field]),
            new_value=None if new.get(field) is None else str(new[field]),
        ))


@follow_ups_bp.route("/projects/<int:project_id>/follow-ups", methods=["GET", "POST"])
@login_required
def project_follow_ups(project_id):
    if db.session.get(Project, project_id) is None:
        return jsonify({"error": "Project not found."}), 404
    if request.method == "GET":
        rows = FollowUp.query.filter_by(project_id=project_id).order_by(
            FollowUp.created_at.desc(), FollowUp.id.desc()
        ).all()
        return jsonify({"follow_ups": [_payload(row) for row in rows]}), 200
    values, error = _validate(request.get_json(silent=True), project_id=project_id, creating=True)
    if error:
        return jsonify({"error": error}), 400
    follow_up = FollowUp(project_id=project_id, **values)
    db.session.add(follow_up)
    db.session.flush()
    _log(follow_up, "created", {}, {field: getattr(follow_up, field) for field in FIELDS})
    db.session.commit()
    return jsonify({"follow_up": _payload(follow_up)}), 201


@follow_ups_bp.route("/follow-ups/<int:follow_up_id>", methods=["GET", "PATCH", "DELETE"])
@follow_ups_bp.route("/projects/<int:project_id>/follow-ups/<int:follow_up_id>", methods=["GET", "PATCH", "DELETE"])
@login_required
def follow_up_detail(follow_up_id, project_id=None):
    follow_up = db.session.get(FollowUp, follow_up_id)
    if follow_up is None or (project_id is not None and follow_up.project_id != project_id):
        return jsonify({"error": "Follow-up not found."}), 404
    if request.method == "GET":
        return jsonify({"follow_up": _payload(follow_up)}), 200
    old = {field: getattr(follow_up, field) for field in FIELDS}
    if request.method == "DELETE":
        _log(follow_up, "deleted", old, {})
        db.session.delete(follow_up)
        db.session.commit()
        return "", 204
    values, error = _validate(request.get_json(silent=True), project_id=follow_up.project_id)
    if error:
        return jsonify({"error": error}), 400
    for field, value in values.items():
        setattr(follow_up, field, value)
    _log(follow_up, "updated", old, {field: getattr(follow_up, field) for field in FIELDS})
    db.session.commit()
    return jsonify({"follow_up": _payload(follow_up)}), 200
