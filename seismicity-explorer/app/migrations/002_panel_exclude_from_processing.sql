ALTER TABLE mining_panels
    ADD COLUMN exclude_from_processing boolean NOT NULL DEFAULT false;
