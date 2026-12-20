-- One row per student. Compare revisions, never a source document's effective date.
CREATE TABLE IF NOT EXISTS campus_student_data_state (
    person_id bigint PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    data_version bigint NOT NULL DEFAULT 1,
    data_updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    change_source text NOT NULL DEFAULT 'initial',
    portrait_version bigint NOT NULL DEFAULT 0,
    generated_at timestamptz,
    portrait jsonb,
    lease uuid, lease_until timestamptz,
    failures integer NOT NULL DEFAULT 0,
    retry_at timestamptz NOT NULL DEFAULT now(),
    last_error text,
    CHECK (portrait_version <= data_version),
    CHECK ((portrait IS NOT NULL) = (portrait_version = data_version)),
    CHECK ((lease IS NULL) = (lease_until IS NULL))
);
CREATE INDEX IF NOT EXISTS portrait_due ON campus_student_data_state(retry_at,person_id)
    WHERE portrait_version < data_version;
ALTER TABLE campus_student_data_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE campus_student_data_state FORCE ROW LEVEL SECURITY;
REVOKE ALL ON campus_student_data_state FROM PUBLIC,ssap_app;
GRANT SELECT,UPDATE ON campus_student_data_state TO ssap_app;
DROP POLICY IF EXISTS portrait_worker ON campus_student_data_state;
CREATE POLICY portrait_worker ON campus_student_data_state TO ssap_app
    USING ((SELECT ssap_claim('portrait-worker'))='refresh')
    WITH CHECK ((SELECT ssap_claim('portrait-worker'))='refresh');

CREATE OR REPLACE FUNCTION ssap_mark_student(who bigint, why text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
 IF who IS NULL THEN RETURN; END IF;
 IF NOT EXISTS (SELECT FROM accounts WHERE id=who AND role='student' AND active) THEN
   DELETE FROM campus_student_data_state WHERE person_id=who;
   RETURN;
 END IF;
 INSERT INTO campus_student_data_state AS s(person_id,change_source,retry_at)
 VALUES(who,why,clock_timestamp())
 ON CONFLICT(person_id) DO UPDATE SET
   data_version=s.data_version+1, data_updated_at=clock_timestamp(), change_source=why,
   portrait=NULL, lease=NULL, lease_until=NULL, failures=0, last_error=NULL, retry_at=clock_timestamp();
 -- PostgreSQL coalesces identical notifications from the same transaction.
 PERFORM pg_notify('ssap_portrait_dirty','');
END $$;
REVOKE ALL ON FUNCTION ssap_mark_student(bigint,text) FROM PUBLIC,ssap_app;

CREATE OR REPLACE FUNCTION ssap_student_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE previous_id bigint; current_id bigint; why text := TG_TABLE_NAME || ':' || TG_OP;
BEGIN
 IF TG_OP='UPDATE' AND NEW IS NOT DISTINCT FROM OLD THEN RETURN NULL; END IF;
 IF TG_OP <> 'INSERT' THEN previous_id := (to_jsonb(OLD)->>TG_ARGV[0])::bigint; END IF;
 IF TG_OP <> 'DELETE' THEN current_id := (to_jsonb(NEW)->>TG_ARGV[0])::bigint; END IF;
 IF previous_id IS DISTINCT FROM current_id THEN PERFORM ssap_mark_student(previous_id,why); END IF;
 PERFORM ssap_mark_student(current_id,why);
 RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION ssap_student_change() FROM PUBLIC,ssap_app;
CREATE OR REPLACE TRIGGER portrait_account AFTER INSERT OR UPDATE OF name,login,info,active,role
 ON accounts FOR EACH ROW EXECUTE FUNCTION ssap_student_change('id');
CREATE OR REPLACE TRIGGER portrait_department AFTER INSERT OR UPDATE OR DELETE
 ON campus_access FOR EACH ROW EXECUTE FUNCTION ssap_student_change('account_id');
DO $$
DECLARE tab text;
BEGIN
 FOREACH tab IN ARRAY ARRAY['campus_roster_profiles','campus_student_records','campus_contacts',
                            'campus_student_activities','campus_record_evidence']
 LOOP
   EXECUTE format('CREATE OR REPLACE TRIGGER portrait_change AFTER INSERT OR UPDATE OR DELETE ON %I
                   FOR EACH ROW EXECUTE FUNCTION ssap_student_change(''person_id'')',tab);
 END LOOP;
END $$;
INSERT INTO campus_student_data_state(person_id)
 SELECT id FROM accounts WHERE role='student' AND active ON CONFLICT DO NOTHING;

-- Only the signed background transaction holding this specific lease may obtain these inputs.
CREATE OR REPLACE FUNCTION ssap_portrait_input(who bigint, ticket uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT jsonb_build_object('name',a.name,'info',jsonb_build_object('grade',a.info->>'grade','major',a.info->>'major'),
   'records',coalesce((SELECT jsonb_agg(jsonb_build_array(r.term,r.field,r.item,r.value,r.attrs,b.source,b.id)
                            ORDER BY r.term,r.field,r.item)
      FROM campus_student_records r JOIN campus_profile_batches b ON b.id=r.batch
      WHERE r.person_id=who AND r.field IN ('credits','grades','courses','competitions','research','awards','student_work','practice')),
      '[]'::jsonb))
 FROM campus_student_data_state s JOIN accounts a ON a.id=s.person_id
 WHERE ssap_claim('portrait-worker')='refresh' AND s.person_id=who AND s.lease=ticket
   AND s.lease_until>statement_timestamp() AND a.active AND a.role='student'
$$;

-- Never expose another department's cached full portrait to a teacher with a partial grant.
CREATE OR REPLACE FUNCTION ssap_portrait_status(wanted bigint DEFAULT NULL)
RETURNS TABLE(person_id bigint,state text,data_updated_at timestamptz,generated_at timestamptz,portrait jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT s.person_id, CASE WHEN s.data_version=s.portrait_version THEN 'ready'
    WHEN s.lease_until>statement_timestamp() THEN 'running'
    WHEN s.failures>0 THEN 'retry'
    WHEN s.generated_at IS NULL THEN 'initial' ELSE 'pending' END,
    s.data_updated_at,s.generated_at,CASE WHEN wanted=s.person_id THEN s.portrait END
 FROM campus_student_data_state s JOIN ssap_college_roster() r ON r.person_id=s.person_id
 WHERE wanted IS NULL OR s.person_id=wanted
$$;
REVOKE ALL ON FUNCTION ssap_portrait_input(bigint,uuid),ssap_portrait_status(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ssap_portrait_input(bigint,uuid),ssap_portrait_status(bigint) TO ssap_app;
