
CREATE DATABASE IF NOT EXISTS RampCoreOs;

USE RampCoreOs;

-- Users
CREATE TABLE IF NOT EXISTS users (
    id INT AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(20) NOT NULL UNIQUE,
    email VARCHAR(100) NOT NULL UNIQUE,
    password VARCHAR(255) NOT NULL,
    tier ENUM('admin', 'standard') NOT NULL DEFAULT 'standard',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Projects
CREATE TABLE IF NOT EXISTS projects (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    status ENUM('blocked', 'in progress', 'finished')
        NOT NULL DEFAULT 'in progress',
    style_no VARCHAR(100),
    po_no VARCHAR(100),
    project_date DATE,
    customer VARCHAR(255),
    size_range VARCHAR(50),
    season VARCHAR(50),
    fabric_yarn VARCHAR(100),
    designer VARCHAR(100),
    weight VARCHAR(100),
    description VARCHAR(1000),
    production_po_quantity DOUBLE NULL,
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Users assigned to projects (many-to-many)
CREATE TABLE IF NOT EXISTS project_users (
    project_id INT NOT NULL,
    user_id INT NOT NULL,
    PRIMARY KEY (project_id, user_id),

    FOREIGN KEY (project_id)
        REFERENCES projects(id)
        ON DELETE CASCADE,

    FOREIGN KEY (user_id)
        REFERENCES users(id)
        ON DELETE CASCADE
);

-- Project colorways
CREATE TABLE IF NOT EXISTS project_colors (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(50) NOT NULL,
    project_id INT NOT NULL,

    UNIQUE (project_id, name),

    FOREIGN KEY (project_id)
        REFERENCES projects(id)
        ON DELETE CASCADE
);

-- Vendors associated with BOM lines
CREATE TABLE IF NOT EXISTS vendors (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    contact_name VARCHAR(255),
    email VARCHAR(255),
    phone VARCHAR(50),
    notes TEXT
);

-- Customers
CREATE TABLE IF NOT EXISTS customers (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    contact_name VARCHAR(255),
    email VARCHAR(255),
    phone VARCHAR(50),
    notes TEXT
);

-- Materials associated with each colorway
CREATE TABLE IF NOT EXISTS project_materials (
    id INT AUTO_INCREMENT PRIMARY KEY,
    colorway_id INT NOT NULL,
    vendor_id INT NULL,
    name VARCHAR(50),
    material VARCHAR(100),
    supplier VARCHAR(100),
    supplier_contact VARCHAR(255),
    quantity DOUBLE,
    material_yield DOUBLE NULL,
    cost_per_unit DOUBLE NULL,
    production_po_quantity DOUBLE NULL,
    location VARCHAR(1000),
    article_no VARCHAR(100),
    material_size VARCHAR(50),
    uom VARCHAR(50),
    color VARCHAR(50),
    category ENUM('Fabrics', 'Zippers', 'Trims', 'Packaging') NULL,
    notes TEXT,
    supplied_by VARCHAR(255) NULL,
    required_arrival DATE NULL,
    tracking_number VARCHAR(255) NULL,
    received BOOLEAN NOT NULL DEFAULT FALSE,
    received_date DATE NULL,
    sourcing_status ENUM('awaiting', 'delayed', 'in stock') NULL,
    approvals_needed TEXT NULL,
    import_source_file VARCHAR(255),
    import_source_row INT,
    import_field_sources TEXT,
    status ENUM('delayed', 'awaiting', 'in stock'),

    FOREIGN KEY (colorway_id)
        REFERENCES project_colors(id)
        ON DELETE CASCADE,

    FOREIGN KEY (vendor_id)
        REFERENCES vendors(id)
        ON DELETE SET NULL
);

-- Follow-up tasks for incomplete BOM lines
CREATE TABLE IF NOT EXISTS tasks (
    id INT AUTO_INCREMENT PRIMARY KEY,
    bom_line_id INT NOT NULL,
    project_id INT NOT NULL,
    missing_fields JSON NOT NULL,
    owner_id INT NULL,
    status ENUM('open', 'in progress', 'done') NOT NULL DEFAULT 'open',
    due_date DATE NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,

    UNIQUE (bom_line_id),
    FOREIGN KEY (bom_line_id)
        REFERENCES project_materials(id)
        ON DELETE CASCADE,
    FOREIGN KEY (project_id)
        REFERENCES projects(id)
        ON DELETE CASCADE,
    FOREIGN KEY (owner_id)
        REFERENCES users(id)
        ON DELETE SET NULL
);

-- Project measurement points
CREATE TABLE IF NOT EXISTS points_measured (
    id INT AUTO_INCREMENT PRIMARY KEY,
    project_id INT NOT NULL,
    code VARCHAR(10),
    name VARCHAR(100),
    tol VARCHAR(10),
    sizes VARCHAR(10),
    measure VARCHAR(10),
    grade VARCHAR(10),
    notes VARCHAR(1000),

    FOREIGN KEY (project_id)
        REFERENCES projects(id)
        ON DELETE CASCADE
);

-- Files attached to projects
CREATE TABLE IF NOT EXISTS files (
    id INT AUTO_INCREMENT PRIMARY KEY,
    project_id INT NOT NULL,
    user_id INT NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    file_path VARCHAR(500),
    file_type VARCHAR(50),
    has_illustrations BOOLEAN NOT NULL DEFAULT FALSE,
    has_measurements BOOLEAN NOT NULL DEFAULT FALSE,
    has_bom BOOLEAN NOT NULL DEFAULT FALSE,
    source_sheet VARCHAR(255),
    source_file_id INT NULL,
    FOREIGN KEY (source_file_id) REFERENCES files(id) ON DELETE SET NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY (project_id)
        REFERENCES projects(id)
        ON DELETE CASCADE,

    FOREIGN KEY (user_id)
        REFERENCES users(id)
        ON DELETE CASCADE
);

-- Current source of each project detail, BOM value, or measurement value either user, file or unknown.
CREATE TABLE IF NOT EXISTS value_sources (
    id INT AUTO_INCREMENT PRIMARY KEY,
    project_id INT NOT NULL,
    entity_type VARCHAR(30) NOT NULL,
    entity_id INT NOT NULL,
    `field` VARCHAR(50) NOT NULL,
    kind VARCHAR(20) NOT NULL,
    file_id INT NULL,
    file_name VARCHAR(255),
    sheet VARCHAR(255),
    `row` INT NULL,
    user_id INT NULL,

    CONSTRAINT uq_value_source
        UNIQUE (project_id, entity_type, entity_id, `field`),
    INDEX ix_value_sources_project_id (project_id),

    FOREIGN KEY (project_id) REFERENCES projects(id),
    FOREIGN KEY (file_id) REFERENCES files(id),
    FOREIGN KEY (user_id) REFERENCES users(id)
);

-- Project comments, optionally linked to a file
CREATE TABLE IF NOT EXISTS comments (
    id INT AUTO_INCREMENT PRIMARY KEY,
    project_id INT NOT NULL,
    user_id INT NOT NULL,
    file_id INT NULL,
    note TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY (project_id)
        REFERENCES projects(id)
        ON DELETE CASCADE,

    FOREIGN KEY (user_id)
        REFERENCES users(id)
        ON DELETE CASCADE,

    FOREIGN KEY (file_id)
        REFERENCES files(id)
        ON DELETE SET NULL
);

-- Project change log
CREATE TABLE IF NOT EXISTS project_change_log (
    id INT AUTO_INCREMENT PRIMARY KEY,
    project_id INT NOT NULL,
    user_id INT NULL, 
    action VARCHAR(50) NOT NULL, 
    entity_type VARCHAR(50) NOT NULL,
    entity_id INT,
    field_name VARCHAR(100),
    old_value TEXT,
    new_value TEXT,
    changed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (project_id)
        REFERENCES projects(id)
        ON DELETE CASCADE,
    FOREIGN KEY (user_id)
        REFERENCES users(id)
        ON DELETE SET NULL
);

-- Project follow-up conversations (recipients may be external contacts).
CREATE TABLE IF NOT EXISTS follow_ups (
    id INT AUTO_INCREMENT PRIMARY KEY,
    project_id INT NOT NULL,
    asked_to VARCHAR(255) NOT NULL,
    question TEXT NOT NULL,
    reply TEXT NULL,
    task_id INT NULL,
    remind_at DATETIME NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,
    INDEX ix_follow_ups_project_id (project_id),
    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);
