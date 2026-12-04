USE RampCoreOs;

ALTER TABLE project_materials
    ADD COLUMN tracking_number VARCHAR(255) NULL,
    ADD COLUMN received BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN received_date DATE NULL;
