from datetime import date

from flask_login import UserMixin
from sqlalchemy import CheckConstraint
from .extensions import db, login_manager
from .lib.material_fields import BOM_CATEGORIES, SOURCING_STATUSES


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email = db.Column(db.String(255), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="user")

    @property
    def is_admin(self):
        return self.role == "admin"


# Project tables are defined in SQL_Setup.sql; these models map onto them.
class Project(db.Model):
    __tablename__ = "projects"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="in progress")
    style_no = db.Column(db.String(100))
    po_no = db.Column(db.String(100))
    project_date = db.Column(db.Date)
    customer = db.Column(db.String(255))
    size_range = db.Column(db.String(50))
    season = db.Column(db.String(50))
    fabric_yarn = db.Column(db.String(100))
    designer = db.Column(db.String(100))
    weight = db.Column(db.String(100))
    description = db.Column(db.String(1000))
    production_po_quantity = db.Column(db.Float)
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    archived = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())

    colorways = db.relationship(
        "ProjectColor",
        back_populates="project",
        cascade="all, delete-orphan",
    )
    measurement_points = db.relationship(
        "PointsMeasured",
        back_populates="project",
        cascade="all, delete-orphan",
    )
    files = db.relationship(
        "ProjectFile",
        back_populates="project",
        cascade="all, delete-orphan",
    )


class ProjectColor(db.Model):
    __tablename__ = "project_colors"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), nullable=False)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)

    project = db.relationship("Project", back_populates="colorways")
    materials = db.relationship(
        "ProjectMaterial",
        back_populates="colorway",
        cascade="all, delete-orphan",
    )


class Vendor(db.Model):
    __tablename__ = "vendors"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    contact_name = db.Column(db.String(255))
    email = db.Column(db.String(255))
    phone = db.Column(db.String(50))
    notes = db.Column(db.Text)

    bom_lines = db.relationship("ProjectMaterial", back_populates="vendor")


class Customer(db.Model):
    __tablename__ = "customers"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    contact_name = db.Column(db.String(255))
    email = db.Column(db.String(255))
    phone = db.Column(db.String(50))
    notes = db.Column(db.Text)

class ProjectMaterial(db.Model):
    __tablename__ = "project_materials"

    id = db.Column(db.Integer, primary_key=True)
    colorway_id = db.Column(
        db.Integer,
        db.ForeignKey("project_colors.id", ondelete="CASCADE"),
        nullable=False
    )
    vendor_id = db.Column(
        db.Integer,
        db.ForeignKey("vendors.id", ondelete="SET NULL"),
        nullable=True,
    )
    name = db.Column(db.String(50))
    material = db.Column(db.String(100))
    supplier = db.Column(db.String(100))
    supplier_contact = db.Column(db.String(255))
    quantity = db.Column(db.Float)
    material_yield = db.Column(db.Float)
    cost_per_unit = db.Column(db.Float)
    production_po_quantity = db.Column(db.Float)
    location = db.Column(db.String(1000))
    article_no = db.Column(db.String(100))
    material_size = db.Column(db.String(50))
    uom = db.Column(db.String(50))
    color = db.Column(db.String(50))
    category = db.Column(db.Enum(*BOM_CATEGORIES, name="bom_category", create_constraint=True))
    notes = db.Column(db.Text)
    supplied_by = db.Column(db.String(255))
    required_arrival = db.Column(db.Date)
    tracking_number = db.Column(db.String(255))
    received = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    received_date = db.Column(db.Date)
    sourcing_status = db.Column(db.Enum(*SOURCING_STATUSES, name="bom_sourcing_status", create_constraint=True))
    approvals_needed = db.Column(db.Text)
    import_source_file = db.Column(db.String(255))
    import_source_row = db.Column(db.Integer)
    import_field_sources = db.Column(db.Text)

    colorway = db.relationship("ProjectColor", back_populates="materials")
    vendor = db.relationship("Vendor", back_populates="bom_lines")


class Task(db.Model):
    __tablename__ = "tasks"
    __table_args__ = (
        db.UniqueConstraint("bom_line_id", name="uq_task_bom_line"),
        CheckConstraint(
            "status IN ('open', 'in progress', 'done')",
            name="ck_tasks_status",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    bom_line_id = db.Column(
        db.Integer,
        db.ForeignKey("project_materials.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    missing_fields = db.Column(db.JSON, nullable=False, default=list)
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    status = db.Column(db.String(20), nullable=False, default="open")
    due_date = db.Column(db.Date)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.now())
    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        server_default=db.func.now(),
        onupdate=db.func.now(),
    )

    bom_line = db.relationship("ProjectMaterial")
    owner = db.relationship("User")


class FollowUp(db.Model):
    __tablename__ = "follow_ups"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    asked_to = db.Column(db.String(255), nullable=False)
    question = db.Column(db.Text, nullable=False)
    reply = db.Column(db.Text)
    task_id = db.Column(db.Integer, db.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    remind_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.now())
    updated_at = db.Column(db.DateTime, nullable=False, server_default=db.func.now(), onupdate=db.func.now())


class ProjectChangeLog(db.Model):
    __tablename__ = "project_change_log"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    action = db.Column(db.String(50), nullable=False)
    entity_type = db.Column(db.String(50), nullable=False)
    entity_id = db.Column(db.Integer)
    field_name = db.Column(db.String(100))
    old_value = db.Column(db.Text)
    new_value = db.Column(db.Text)
    changed_at = db.Column(db.DateTime, nullable=False, server_default=db.func.now())

    user = db.relationship("User")


class PointsMeasured(db.Model):
    __tablename__ = "points_measured"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    code = db.Column(db.String(10))
    name = db.Column(db.String(100))
    tol = db.Column(db.String(10))
    sizes = db.Column(db.String(10))
    measure = db.Column(db.String(10))
    grade = db.Column(db.String(10))
    notes = db.Column(db.String(1000))

    project = db.relationship("Project", back_populates="measurement_points")


class ProjectFile(db.Model):
    __tablename__ = "files"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    file_name = db.Column(db.String(255), nullable=False)
    file_path = db.Column(db.String(500))
    file_type = db.Column(db.String(50))
    has_illustrations = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    has_measurements = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    has_bom = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    source_sheet = db.Column(db.String(255))
    source_file_id = db.Column(db.Integer, db.ForeignKey("files.id", ondelete="SET NULL"))
    created_at = db.Column(db.DateTime, server_default=db.func.now())

    project = db.relationship("Project", back_populates="files")


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))

class ValueSource(db.Model):
    __tablename__ = "value_sources"
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False, index=True)
    entity_type = db.Column(db.String(30), nullable=False)
    entity_id = db.Column(db.Integer, nullable=False)
    field = db.Column(db.String(50), nullable=False)
    kind = db.Column(db.String(20), nullable=False)
    file_id = db.Column(db.Integer, db.ForeignKey("files.id"))
    file_name = db.Column(db.String(255))
    sheet = db.Column(db.String(255))
    row = db.Column(db.Integer)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    __table_args__ = (db.UniqueConstraint("project_id", "entity_type", "entity_id", "field", name="uq_value_source"),)
