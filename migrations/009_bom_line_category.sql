USE RampCoreOs;

ALTER TABLE project_materials
    ADD COLUMN category ENUM('Fabrics', 'Zippers', 'Trims', 'Packaging') NULL;
