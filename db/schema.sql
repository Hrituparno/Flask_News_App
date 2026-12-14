-- NewsFlash X news archive (Neon Postgres). Applied once; scripts/snapshot.py fills it.
-- A story group keeps one id across snapshots: each article belongs to one group,
-- and a new snapshot reuses the group its articles already belong to.

CREATE TABLE IF NOT EXISTS story_groups (
  id           text PRIMARY KEY,                -- the story id of the article that started the group
  title        text NOT NULL,                   -- the current lead headline
  lead_url     text NOT NULL,
  first_seen   timestamptz NOT NULL DEFAULT now(),
  last_seen    timestamptz NOT NULL DEFAULT now(),
  sources      int NOT NULL DEFAULT 1,
  lens         jsonb,
  compare      jsonb,
  first_report jsonb
);

CREATE TABLE IF NOT EXISTS articles (
  id           text PRIMARY KEY,                -- sha1(url)[:10], the same id as /story/<id>
  url          text NOT NULL UNIQUE,
  source       text NOT NULL,
  title        text NOT NULL,
  description  text NOT NULL DEFAULT '',
  image        text,
  published_at timestamptz,
  first_seen   timestamptz NOT NULL DEFAULT now(),
  last_seen    timestamptz NOT NULL DEFAULT now(),
  search       tsvector GENERATED ALWAYS AS (
                 setweight(to_tsvector('english', title), 'A') ||
                 setweight(to_tsvector('english', description), 'B')) STORED
);

CREATE TABLE IF NOT EXISTS group_members (
  article_id   text PRIMARY KEY REFERENCES articles(id) ON DELETE CASCADE,
  group_id     text NOT NULL REFERENCES story_groups(id) ON DELETE CASCADE,
  joined_at    timestamptz NOT NULL DEFAULT now()
);

-- A row only when an outlet's figure changes: the "how this developed" history.
CREATE TABLE IF NOT EXISTS figures (
  id           bigserial PRIMARY KEY,
  group_id     text NOT NULL REFERENCES story_groups(id) ON DELETE CASCADE,
  metric       text NOT NULL,
  source       text NOT NULL,
  value        double precision NOT NULL,
  figure       text NOT NULL,
  observed_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS snapshots (
  id           bigserial PRIMARY KEY,
  taken_at     timestamptz NOT NULL DEFAULT now(),
  groups       int NOT NULL,
  articles     int NOT NULL,
  new_articles int NOT NULL,
  seconds      real NOT NULL
);

CREATE INDEX IF NOT EXISTS articles_search_idx ON articles USING gin (search);
CREATE INDEX IF NOT EXISTS articles_last_seen_idx ON articles (last_seen);
CREATE INDEX IF NOT EXISTS group_members_group_idx ON group_members (group_id);
CREATE INDEX IF NOT EXISTS figures_group_idx ON figures (group_id, metric, source, observed_at DESC);
CREATE INDEX IF NOT EXISTS story_groups_last_seen_idx ON story_groups (last_seen);
