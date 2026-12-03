USE RampCoreOs;

ALTER TABLE projects
    ADD COLUMN production_po_quantity DOUBLE NULL;

ALTER TABLE project_materials
    ADD COLUMN material_yield DOUBLE NULL,
    ADD COLUMN cost_per_unit DOUBLE NULL,
    ADD COLUMN production_po_quantity DOUBLE NULL;
