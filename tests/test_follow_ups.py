import pytest

from src.api.extensions import db
from src.api.models import FollowUp, Project, ProjectChangeLog


def project_id():
    project = Project(name="Follow-up project")
    db.session.add(project)
    db.session.commit()
    return project.id


def test_follow_up_crud_and_history(employee_client, employee):
    pid = project_id()
    base = f"/api/projects/{pid}/follow-ups"
    created = employee_client.post(base, json={"asked_to": "Vendor", "question": "Arrival date?"})
    assert created.status_code == 201
    row = created.json["follow_up"]
    fid = row["id"]
    assert row["reply"] is None
    assert row["task_id"] is None
    assert row["remind_at"] is None
    assert employee_client.get(base).json["follow_ups"] == [row]
    assert employee_client.get(f"{base}/{fid}").json["follow_up"] == row
    url = f"/api/follow-ups/{fid}"
    assert employee_client.patch(url, json={"reply": "Friday"}).json["follow_up"]["reply"] == "Friday"
    logs = ProjectChangeLog.query.filter_by(entity_type="follow_up", entity_id=fid).all()
    assert len(logs) == 6
    assert all(log.user_id == employee.id for log in logs)
    update = logs[-1]
    assert (update.action, update.field_name, update.old_value, update.new_value) == ("updated", "reply", None, "Friday")
    employee_client.patch(url, json={"reply": "Friday"})
    assert ProjectChangeLog.query.count() == 6  # No-op updates produce no history.
    assert employee_client.delete(f"{base}/{fid}").status_code == 204
    assert db.session.get(FollowUp, fid) is None
    assert employee_client.get(url).status_code == 404
    history = employee_client.get(f"/api/projects/{pid}/history").json["history"]
    assert len(history) == 11
    assert any(log["action"] == "deleted" and log["old_value"] == "Friday" for log in history)


@pytest.mark.parametrize("body", [None, [], {}, {"asked_to": "Vendor"},
    {"asked_to": " ", "question": "Q"}, {"asked_to": 1, "question": "Q"},
    {"asked_to": "V", "question": "Q", "reply": False},
    {"asked_to": "V" * 256, "question": "Q"},
    {"asked_to": "V", "question": "Q", "id": 3}])
def test_invalid_creation_has_no_side_effects(employee_client, body):
    response = employee_client.post(f"/api/projects/{project_id()}/follow-ups", json=body)
    assert response.status_code == 400
    assert FollowUp.query.count() == ProjectChangeLog.query.count() == 0


def test_scope_validation_and_auth(app, employee_client):
    pid, other = project_id(), project_id()
    fid = employee_client.post(f"/api/projects/{pid}/follow-ups", json={"asked_to": "V", "question": "Q"}).json["follow_up"]["id"]
    for method in ("get", "patch", "delete"):
        assert getattr(employee_client, method)(f"/api/projects/{other}/follow-ups/{fid}", json={"reply": "x"}).status_code == 404
    assert employee_client.patch(f"/api/follow-ups/{fid}", json={"question": None}).status_code == 400
    assert employee_client.patch(f"/api/follow-ups/{fid}", json={"project_id": other}).status_code == 400
    assert employee_client.get("/api/projects/99999/follow-ups").status_code == 404


def test_authentication_required(app):
    client = app.test_client()
    pid, fid = 1, 1
    for method, path in (("get", f"/api/projects/{pid}/follow-ups"), ("post", f"/api/projects/{pid}/follow-ups"), ("get", f"/api/follow-ups/{fid}"), ("patch", f"/api/follow-ups/{fid}"), ("delete", f"/api/follow-ups/{fid}")):
        assert getattr(client, method)(path).status_code == 401


def test_project_deletion_removes_follow_ups(admin_client):
    pid = project_id()
    admin_client.post(f"/api/projects/{pid}/follow-ups", json={"asked_to": "V", "question": "Q"})
    assert admin_client.delete(f"/api/projects/{pid}").status_code == 200
    assert FollowUp.query.count() == 0


def make_task(pid):
    from src.api.models import ProjectColor, ProjectMaterial, Task
    color = ProjectColor(name="Navy", project_id=pid)
    material = ProjectMaterial(colorway=color, material="Cotton")
    db.session.add(material)
    db.session.flush()
    task = Task(project_id=pid, bom_line_id=material.id, missing_fields=["supplier"])
    db.session.add(task)
    db.session.commit()
    return task.id


def test_task_reminder_create_patch_clear_and_audit(employee_client):
    pid = project_id()
    tid = make_task(pid)
    base = f"/api/projects/{pid}/follow-ups"
    created = employee_client.post(base, json={
        "asked_to": "Vendor", "question": "Delivery?", "task_id": tid,
        "remind_at": "2026-12-10T09:30:00",
    })
    assert created.status_code == 201
    row = created.json["follow_up"]
    assert row["task_id"] == tid
    assert row["remind_at"] == "2026-12-10T09:30:00"
    url = f"/api/follow-ups/{row['id']}"
    updated = employee_client.patch(url, json={"remind_at": "2026-12-12T14:45:00"})
    assert updated.status_code == 200
    assert updated.json["follow_up"]["task_id"] == tid
    assert updated.json["follow_up"]["remind_at"] == "2026-12-12T14:45:00"
    log = ProjectChangeLog.query.filter_by(action="updated", field_name="remind_at").one()
    assert (log.old_value, log.new_value) == ("2026-12-10 09:30:00", "2026-12-12 14:45:00")
    cleared = employee_client.patch(url, json={"task_id": None, "remind_at": None})
    assert cleared.status_code == 200
    assert cleared.json["follow_up"]["task_id"] is None
    assert cleared.json["follow_up"]["remind_at"] is None
    task_log = ProjectChangeLog.query.filter_by(action="updated", field_name="task_id").one()
    assert task_log.old_value == str(tid) and task_log.new_value is None
    relinked = employee_client.patch(url, json={"task_id": tid, "remind_at": "2028-02-29T12:00:00"})
    assert relinked.status_code == 200
    row = relinked.json["follow_up"]
    assert employee_client.get(base).json["follow_ups"] == [row]
    assert employee_client.get(url).json["follow_up"] == row


@pytest.mark.parametrize("changes", [
    {"task_id": True}, {"task_id": "1"}, {"task_id": 1.5}, {"task_id": 999999},
    {"remind_at": "12/10/2026"}, {"remind_at": "2026-02-30"},
    {"remind_at": "20261210"}, {"remind_at": ""}, {"remind_at": 123},
    {"remind_at": "2026-12-10"}, {"remind_at": "2026-12-10T25:00:00"},
    {"remind_at": "2026-02-30T10:00:00"},
])
def test_invalid_task_reminder_is_atomic(employee_client, changes):
    pid = project_id()
    base = f"/api/projects/{pid}/follow-ups"
    body = {"asked_to": "Vendor", "question": "Q"}
    assert employee_client.post(base, json={**body, **changes}).status_code == 400
    assert FollowUp.query.count() == ProjectChangeLog.query.count() == 0
    fid = employee_client.post(base, json=body).json["follow_up"]["id"]
    count = ProjectChangeLog.query.count()
    assert employee_client.patch(f"/api/follow-ups/{fid}", json={"reply": "Should not save", **changes}).status_code == 400
    db.session.expire_all()
    assert db.session.get(FollowUp, fid).reply is None
    assert ProjectChangeLog.query.count() == count


def test_task_must_belong_to_follow_up_project(employee_client):
    pid = project_id()
    other_task = make_task(project_id())
    base = f"/api/projects/{pid}/follow-ups"
    body = {"asked_to": "Vendor", "question": "Q"}
    assert employee_client.post(base, json={**body, "task_id": other_task}).status_code == 400
    fid = employee_client.post(base, json=body).json["follow_up"]["id"]
    assert employee_client.patch(f"/api/follow-ups/{fid}", json={"task_id": other_task}).status_code == 400


def test_task_deletion_sets_link_null(employee_client):
    from sqlalchemy import text
    from src.api.models import Task
    # Production MySQL enforces FKs; explicitly enable them for this SQLite test.
    db.session.execute(text("PRAGMA foreign_keys=ON"))
    assert db.session.execute(text("PRAGMA foreign_keys")).scalar() == 1
    pid = project_id()
    tid = make_task(pid)
    row = employee_client.post(f"/api/projects/{pid}/follow-ups", json={
        "asked_to": "Vendor", "question": "Q", "task_id": tid, "remind_at": "2026-12-10T09:30:00",
    }).json["follow_up"]
    db.session.delete(db.session.get(Task, tid))
    db.session.commit()
    db.session.expire_all()
    follow_up = db.session.get(FollowUp, row["id"])
    assert follow_up.task_id is None
    assert follow_up.remind_at.isoformat() == "2026-12-10T09:30:00"


@pytest.mark.parametrize("value,expected", [
    ("2026-12-10T09:30", "2026-12-10T09:30:00"),
    ("2026-12-10T09:30:15Z", "2026-12-10T09:30:15"),
    ("2026-12-10T09:30:15-05:00", "2026-12-10T14:30:15"),
])
def test_reminder_datetime_round_trip(employee_client, value, expected):
    pid = project_id()
    row = employee_client.post(f"/api/projects/{pid}/follow-ups", json={
        "asked_to": "Vendor", "question": "Q", "remind_at": value,
    }).json["follow_up"]
    assert row["remind_at"] == expected
    assert employee_client.get(f"/api/follow-ups/{row['id']}").json["follow_up"]["remind_at"] == expected
    response = employee_client.patch(f"/api/follow-ups/{row['id']}", json={"remind_at": value})
    assert response.status_code == 200
    assert response.json["follow_up"]["remind_at"] == expected
