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
    assert employee_client.get(base).json["follow_ups"] == [row]
    assert employee_client.get(f"{base}/{fid}").json["follow_up"] == row
    url = f"/api/follow-ups/{fid}"
    assert employee_client.patch(url, json={"reply": "Friday"}).json["follow_up"]["reply"] == "Friday"
    logs = ProjectChangeLog.query.filter_by(entity_type="follow_up", entity_id=fid).all()
    assert len(logs) == 4
    assert all(log.user_id == employee.id for log in logs)
    update = logs[-1]
    assert (update.action, update.field_name, update.old_value, update.new_value) == ("updated", "reply", None, "Friday")
    employee_client.patch(url, json={"reply": "Friday"})
    assert ProjectChangeLog.query.count() == 4  # No-op updates produce no history.
    assert employee_client.delete(f"{base}/{fid}").status_code == 204
    assert db.session.get(FollowUp, fid) is None
    assert employee_client.get(url).status_code == 404
    history = employee_client.get(f"/api/projects/{pid}/history").json["history"]
    assert len(history) == 7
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
