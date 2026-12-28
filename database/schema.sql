
BEGIN;
CREATE TABLE universities (
 id serial PRIMARY KEY, name text NOT NULL, city text,
 has_dormitory boolean, has_military_dept boolean, source_url text UNIQUE
);
CREATE TABLE programs (
 id serial PRIMARY KEY,
 university_id integer NOT NULL REFERENCES universities(id) ON DELETE CASCADE,
 code varchar, name text, price numeric, budget_places integer, paid_places integer,
 passing_score integer, url text UNIQUE, program_name text, institute text, form text,
 catalog_year integer, passing_score_paid integer,
 passing_score_2022 integer, passing_score_2023 integer, passing_score_2024 integer, passing_score_2025 integer,
 average_score_2022 numeric, average_score_2023 numeric, average_score_2024 numeric, average_score_2025 numeric,
 updated_at timestamptz DEFAULT now(), education_level text, has_additional_exams boolean DEFAULT false,
 passing_score_year integer, passing_score_paid_year integer,
 CONSTRAINT budget_places_non_negative CHECK (budget_places IS NULL OR budget_places >= 0),
 CONSTRAINT paid_places_non_negative CHECK (paid_places IS NULL OR paid_places >= 0),
 CONSTRAINT price_non_negative CHECK (price IS NULL OR price >= 0)
);
CREATE TABLE program_statistics (
 id serial PRIMARY KEY, program_id integer REFERENCES programs(id) ON DELETE CASCADE,
 year integer NOT NULL, passing_score integer, passing_score_paid integer, average_score numeric,
 UNIQUE(program_id,year)
);
CREATE TABLE categories (id serial PRIMARY KEY, name text NOT NULL UNIQUE, description text);
CREATE TABLE program_categories (
 program_id integer NOT NULL REFERENCES programs(id) ON DELETE CASCADE,
 category_id integer NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
 confidence numeric, classified_at timestamptz DEFAULT now(), PRIMARY KEY(program_id,category_id)
);
CREATE TABLE subjects (id serial PRIMARY KEY, name text NOT NULL UNIQUE, exam_type text DEFAULT 'EGE');
CREATE TABLE exam_groups (
 id serial PRIMARY KEY, program_id integer REFERENCES programs(id) ON DELETE CASCADE,
 group_number integer NOT NULL, required_count integer NOT NULL,
 CONSTRAINT exam_groups_program_group_unique UNIQUE(program_id,group_number)
);
CREATE TABLE exam_options (
 group_id integer NOT NULL REFERENCES exam_groups(id) ON DELETE CASCADE,
 subject_id integer NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
 min_score integer, min_score_budget integer, min_score_paid integer,
 PRIMARY KEY(group_id,subject_id), CONSTRAINT min_score_range CHECK(min_score IS NULL OR min_score BETWEEN 0 AND 100)
);
COMMIT;
