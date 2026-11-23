-- Read-only verification, after supabase_setup.sql has run successfully.
-- Expected: 13 tables, 3 views, one private research-files bucket.
select table_name, table_type
from information_schema.tables
where table_schema='research'
order by table_type, table_name;

select
  count(*) filter (where table_type='BASE TABLE') as tables_expected_13,
  count(*) filter (where table_type='VIEW') as views_expected_3
from information_schema.tables
where table_schema='research';

select id, name, public from storage.buckets where id='research-files';

-- Expected: false/false; browser API roles should have no schema access.
select
  has_schema_privilege('anon','research','USAGE') as anon_access_expected_false,
  has_schema_privilege('authenticated','research','USAGE') as authenticated_access_expected_false,
  has_table_privilege('anon','research.learner_models','SELECT') as anon_model_access_expected_false;
