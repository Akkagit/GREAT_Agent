-- Raw bootstrap runs this after pg_0001.sql. Alembic stamps its own revision.
-- One active statistics generation. The preceding generations remain readable
-- until explicitly retired by the database owner.
CREATE TABLE app.lexical_generations (
    generation bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    analyzer text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE app.lexical_state (
    singleton boolean PRIMARY KEY CHECK (singleton),
    generation bigint NOT NULL REFERENCES app.lexical_generations(generation)
);
WITH initial AS (
    INSERT INTO app.lexical_generations(analyzer) VALUES ('bm25-v2') RETURNING generation
)
INSERT INTO app.lexical_state SELECT true, generation FROM initial;

CREATE TABLE app.lexical_versions (
    generation bigint NOT NULL REFERENCES app.lexical_generations(generation) ON DELETE CASCADE,
    version_id varchar(36) NOT NULL REFERENCES app.knowledge_versions(id) ON DELETE CASCADE,
    n bigint NOT NULL CHECK (n > 0),
    sum_dl bigint NOT NULL CHECK (sum_dl >= n),
    PRIMARY KEY (generation, version_id)
);
CREATE INDEX lexical_versions_version ON app.lexical_versions(version_id);
CREATE TABLE app.lexical_chunks (
    generation bigint NOT NULL,
    version_id varchar(36) NOT NULL,
    chunk_id varchar(36) NOT NULL REFERENCES app.knowledge_chunks(id) ON DELETE CASCADE,
    dl integer NOT NULL CHECK (dl > 0),
    PRIMARY KEY (generation, version_id, chunk_id),
    FOREIGN KEY (generation, version_id) REFERENCES app.lexical_versions ON DELETE CASCADE
);
CREATE INDEX lexical_chunks_chunk ON app.lexical_chunks(chunk_id);
CREATE TABLE app.lexical_postings (
    generation bigint NOT NULL,
    version_id varchar(36) NOT NULL,
    chunk_id varchar(36) NOT NULL,
    term text COLLATE "C" NOT NULL CHECK (octet_length(term) BETWEEN 1 AND 2046),
    tf integer NOT NULL CHECK (tf > 0),
    PRIMARY KEY (generation, version_id, chunk_id, term),
    FOREIGN KEY (generation, version_id, chunk_id) REFERENCES app.lexical_chunks ON DELETE CASCADE
);
CREATE INDEX lexical_postings_term ON app.lexical_postings(generation, term, version_id)
    INCLUDE (chunk_id, tf);
CREATE TABLE app.lexical_df (
    generation bigint NOT NULL,
    version_id varchar(36) NOT NULL,
    term text COLLATE "C" NOT NULL CHECK (octet_length(term) BETWEEN 1 AND 2046),
    df bigint NOT NULL CHECK (df > 0),
    PRIMARY KEY (generation, version_id, term),
    FOREIGN KEY (generation, version_id) REFERENCES app.lexical_versions ON DELETE CASCADE
);
CREATE INDEX lexical_df_term ON app.lexical_df(generation, term, version_id) INCLUDE (df);

UPDATE ops.alembic_version SET version_num='pg_0002' WHERE version_num='pg_0001';
