-- =====================================================================
-- Kent Eats - PostgreSQL schema
-- Every business rule that CAN live in the database lives here, so the
-- rules hold no matter which program (Flask app, seed script, psql) writes.
-- Constraint names are explicit so the app can turn errors into messages.
-- =====================================================================

DROP TABLE IF EXISTS restaurant_stats, reviews, opening_hours, restaurants, users CASCADE;
DROP FUNCTION IF EXISTS check_owner_role() CASCADE;

-- ---------------------------------------------------------------------
-- users: students write reviews, owners manage restaurants, admins do both
-- ---------------------------------------------------------------------
CREATE TABLE users (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL CONSTRAINT users_name_not_blank CHECK (length(trim(name)) > 0),
    email       TEXT NOT NULL CONSTRAINT users_email_unique UNIQUE,
    role        TEXT NOT NULL DEFAULT 'student'
                CONSTRAINT users_role_valid CHECK (role IN ('student', 'owner', 'admin')),
    created_at  TIMESTAMP NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------
-- restaurants: location, menu and delivery zone live in MongoDB under
-- the same id (restaurants.id == locations._id == menus._id)
-- ---------------------------------------------------------------------
CREATE TABLE restaurants (
    id           SERIAL PRIMARY KEY,
    name         TEXT NOT NULL
                 CONSTRAINT restaurants_name_not_blank CHECK (length(trim(name)) > 0),
    cuisine      TEXT NOT NULL,
    price_level  SMALLINT NOT NULL
                 CONSTRAINT restaurants_price_level_range CHECK (price_level BETWEEN 1 AND 4),
    accepts_flex BOOLEAN NOT NULL DEFAULT FALSE,   -- takes KSU FLEX dollars
    delivers     BOOLEAN NOT NULL DEFAULT FALSE,
    address      TEXT,
    owner_id     INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at   TIMESTAMP NOT NULL DEFAULT now(),
    CONSTRAINT restaurants_name_unique UNIQUE (name)
);

-- A CHECK constraint cannot look at another table, so "the owner must
-- have role owner/admin" is enforced with a trigger.
CREATE FUNCTION check_owner_role() RETURNS trigger AS $$
BEGIN
    IF NEW.owner_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM users WHERE id = NEW.owner_id AND role IN ('owner', 'admin')
    ) THEN
        RAISE EXCEPTION 'restaurant owner must be a user with role owner or admin (user id %)', NEW.owner_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'restaurants_owner_role';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER restaurants_owner_role
    BEFORE INSERT OR UPDATE OF owner_id ON restaurants
    FOR EACH ROW EXECUTE FUNCTION check_owner_role();

-- ---------------------------------------------------------------------
-- opening_hours: one row per open day. A missing day means "closed".
-- closes < opens means the restaurant is open past midnight.
-- Deleting a restaurant deletes its hours (CASCADE).
-- ---------------------------------------------------------------------
CREATE TABLE opening_hours (
    restaurant_id INTEGER NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
    weekday       SMALLINT NOT NULL
                  CONSTRAINT opening_hours_weekday_range CHECK (weekday BETWEEN 0 AND 6),  -- 0 = Monday
    opens         TIME NOT NULL,
    closes        TIME NOT NULL,
    CONSTRAINT opening_hours_not_zero_length CHECK (opens <> closes),
    PRIMARY KEY (restaurant_id, weekday)
);

-- ---------------------------------------------------------------------
-- reviews: one per user per restaurant. Deleting a restaurant that has
-- reviews is BLOCKED (RESTRICT): reviews are user content, not ours to drop.
-- ---------------------------------------------------------------------
CREATE TABLE reviews (
    id            SERIAL PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    restaurant_id INTEGER NOT NULL
                  CONSTRAINT reviews_restaurant_fk REFERENCES restaurants(id) ON DELETE RESTRICT,
    rating        SMALLINT NOT NULL CONSTRAINT reviews_rating_range CHECK (rating BETWEEN 1 AND 5),
    body          TEXT NOT NULL
                  CONSTRAINT reviews_body_length CHECK (length(trim(body)) BETWEEN 1 AND 2000),
    created_at    TIMESTAMP NOT NULL DEFAULT now(),
    updated_at    TIMESTAMP,
    CONSTRAINT reviews_one_per_user UNIQUE (user_id, restaurant_id)
);

-- ---------------------------------------------------------------------
-- restaurant_stats: denormalized count/sum so listing pages never have to
-- aggregate 60k reviews. Kept correct by updating it in the SAME
-- transaction as the review write (see repository.add_review).
-- avg_rating is a generated column: the database computes it.
-- ---------------------------------------------------------------------
CREATE TABLE restaurant_stats (
    restaurant_id INTEGER PRIMARY KEY REFERENCES restaurants(id) ON DELETE CASCADE,
    review_count  INTEGER NOT NULL DEFAULT 0
                  CONSTRAINT stats_count_non_negative CHECK (review_count >= 0),
    rating_sum    INTEGER NOT NULL DEFAULT 0,
    avg_rating    NUMERIC(3, 2) GENERATED ALWAYS AS (
                      CASE WHEN review_count = 0 THEN NULL
                           ELSE ROUND(rating_sum::numeric / review_count, 2) END
                  ) STORED,
    -- every rating is 1..5, so the sum must lie between count*1 and count*5
    CONSTRAINT stats_sum_consistent CHECK (rating_sum BETWEEN review_count AND 5 * review_count)
);

-- ---------------------------------------------------------------------
-- Indexes (see index_experiment.py for the before/after measurements)
-- reviews_one_per_user already gives an index on (user_id, restaurant_id).
-- ---------------------------------------------------------------------
CREATE INDEX idx_reviews_restaurant_created ON reviews (restaurant_id, created_at DESC);
CREATE INDEX idx_restaurants_cuisine ON restaurants (cuisine);
