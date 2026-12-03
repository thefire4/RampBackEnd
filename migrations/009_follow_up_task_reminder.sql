USE RampCoreOs;

-- Reminder datetimes are stored in UTC.
ALTER TABLE follow_ups
    ADD COLUMN task_id INT NULL,
    ADD COLUMN remind_at DATETIME NULL,
    ADD CONSTRAINT fk_follow_ups_task
        FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL;
