-- Run only as the isolated cluster bootstrap owner. All function references are pinned.
REVOKE CREATE ON SCHEMA public FROM PUBLIC, ssap_app;
CREATE TABLE IF NOT EXISTS ssap_keys(singleton boolean PRIMARY KEY CHECK(singleton), ipad bytea, opad bytea);
REVOKE ALL ON ssap_keys FROM PUBLIC, ssap_app;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS auth_scope jsonb;
ALTER TABLE request_contexts ADD COLUMN IF NOT EXISTS session_hash bytea;
ALTER VIEW campus_profiles SET (security_invoker=true, security_barrier=true);

-- RFC 2104 HMAC-SHA256 using PostgreSQL core sha256; no extension dependency.
CREATE OR REPLACE FUNCTION ssap_claim(purpose text) RETURNS text LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE body text := nullif(current_setting('ssap.claim',true),''); data jsonb;
BEGIN
 IF body IS NULL OR NOT EXISTS (SELECT FROM ssap_keys WHERE
    encode(sha256(opad || sha256(ipad || convert_to(body,'UTF8'))),'hex')=current_setting('ssap.mac',true))
 THEN RETURN NULL; END IF;
 data := body::jsonb;
 IF data->>0=pg_current_xact_id_if_assigned()::text AND data->>1=purpose THEN RETURN data->>2; END IF;
 RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION ssap_scope(uid bigint, space text) RETURNS jsonb LANGUAGE sql STABLE
SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT jsonb_build_object('account_id',a.id,'role',space,'login',a.login,'primary_role',a.role,
   'department',coalesce(m.department,c.department,''),'position',coalesce(m.position,c.position,''),
   'class_name',a.info->>'class_name','insights',coalesce(m.insights,c.insights,false),'must_change',a.must_change)
 FROM accounts a LEFT JOIN campus_access c ON c.account_id=a.id
 LEFT JOIN identity_spaces m ON m.account_id=a.id AND m.role=space
 WHERE a.id=uid AND a.active AND (a.role=space OR m.account_id IS NOT NULL)
$$;
REVOKE ALL ON FUNCTION ssap_scope(bigint,text) FROM PUBLIC,ssap_app;

CREATE OR REPLACE FUNCTION ssap_snapshot() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
 NEW.active_role := coalesce(NEW.active_role,(SELECT role FROM accounts WHERE id=NEW.account_id));
 NEW.auth_scope := ssap_scope(NEW.account_id,NEW.active_role);
 IF NEW.auth_scope IS NULL THEN RAISE EXCEPTION 'invalid session'; END IF;
 RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER ssap_snapshot BEFORE INSERT ON sessions FOR EACH ROW EXECUTE FUNCTION ssap_snapshot();

CREATE OR REPLACE FUNCTION ssap_principal() RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 WITH claim AS MATERIALIZED (SELECT ssap_claim('callback') callback,ssap_claim('session') sid)
 SELECT s.auth_scope FROM claim
 LEFT JOIN request_contexts r ON r.id=claim.callback
 JOIN sessions s ON s.digest=coalesce(decode(claim.sid,'hex'),r.session_hash)
 WHERE s.expires>statement_timestamp() AND s.auth_scope->>'must_change'='false'
 AND s.auth_scope=ssap_scope(s.account_id,s.active_role)
 AND (r.id IS NULL OR (r.expires_at>statement_timestamp() AND r.account_id=s.account_id
   AND r.role=s.active_role AND r.department=s.auth_scope->>'department'
   AND r.position=s.auth_scope->>'position' AND r.app=r.role||'_chat'))
$$;
CREATE OR REPLACE FUNCTION ssap_uid() RETURNS bigint LANGUAGE sql STABLE AS
$$ SELECT (public.ssap_principal()->>'account_id')::bigint $$;
CREATE OR REPLACE FUNCTION ssap_admin() RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT public.ssap_principal()->>'role'='admin' $$;

-- No exposure of student info, password hashes or contact fields to teachers.
CREATE OR REPLACE FUNCTION ssap_students(wanted_login text,wanted_name text)
RETURNS TABLE(person_id bigint,field text) LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 WITH actor AS MATERIALIZED (SELECT ssap_principal() p)
 SELECT a.id,g.field FROM actor JOIN campus_profile_grants g
 ON p->>'role'='teacher' AND g.teacher_id=(p->>'account_id')::bigint
 AND g.department=p->>'department' AND g.department<>'' AND g.class_name<>''
 JOIN campus_access c ON c.department=g.department
 JOIN accounts a ON a.id=c.account_id AND a.active AND a.role='student' AND a.info->>'class_name'=g.class_name
 WHERE (wanted_login IS NULL AND wanted_name IS NULL OR a.login=wanted_login OR a.name=wanted_name)
$$;
CREATE INDEX IF NOT EXISTS ssap_department ON campus_access(department,account_id);
CREATE INDEX IF NOT EXISTS ssap_batch ON campus_student_records(batch);
CREATE OR REPLACE FUNCTION ssap_contact(phone text,email text) RETURNS void LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 UPDATE accounts SET info=info||jsonb_build_object('phone',phone,'email',email)
 WHERE id=ssap_uid() AND ssap_claim('session') IS NOT NULL
$$;

-- Narrow metadata for jobs that have no personal-record capability.
CREATE OR REPLACE VIEW ssap_departments WITH (security_barrier=true) AS
 SELECT department FROM campus_access UNION SELECT department FROM identity_spaces;
CREATE OR REPLACE VIEW ssap_staff WITH (security_barrier=true) AS
 SELECT id,login,active,role FROM accounts a WHERE role IN ('teacher','admin')
 OR EXISTS(SELECT FROM identity_spaces WHERE account_id=a.id AND role='teacher');
CREATE OR REPLACE VIEW ssap_demo WITH (security_barrier=true) AS
 SELECT id,login,active,role FROM accounts WHERE login IN ('teacher01','student01');
CREATE OR REPLACE VIEW ssap_staff_departments WITH (security_barrier=true) AS
 SELECT c.account_id,c.department FROM campus_access c JOIN ssap_staff a ON a.id=c.account_id
 UNION SELECT m.account_id,m.department FROM identity_spaces m JOIN ssap_staff a ON a.id=m.account_id;
GRANT SELECT ON ssap_staff_departments TO ssap_app;
CREATE OR REPLACE VIEW ssap_staff_scope WITH (security_barrier=true) AS
 SELECT id,department,position,insights FROM ssap_staff a JOIN campus_access c ON c.account_id=a.id
 WHERE a.login='teacher01' AND a.role='teacher';

DO $$
DECLARE t text;
BEGIN
 FOREACH t IN ARRAY ARRAY['campus_data_versions','campus_workbooks','campus_workbook_sheets','material_review_grants','accounts','sessions','identity_spaces','campus_access','request_contexts',
   'campus_profile_grants','campus_profile_batches','campus_profile_changes','campus_student_records',
   'campus_student_credits','campus_student_courses','campus_student_grades','campus_student_awards','campus_student_discipline']
 LOOP
   EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
   EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',t);
   EXECUTE format('REVOKE ALL ON %I FROM PUBLIC,ssap_app',t);
   EXECUTE format('DROP POLICY IF EXISTS ssap_read ON %I',t);
   EXECUTE format('DROP POLICY IF EXISTS ssap_write ON %I',t);
   EXECUTE format('DROP POLICY IF EXISTS ssap_insert ON %I',t);
   EXECUTE format('DROP POLICY IF EXISTS ssap_remove ON %I',t);
   IF t LIKE 'campus_student_%' AND t<>'campus_student_records' THEN CONTINUE; END IF;
   IF t NOT IN ('sessions','request_contexts') THEN
     EXECUTE format('CREATE POLICY ssap_write ON %I FOR ALL TO ssap_app USING ((SELECT ssap_admin())) WITH CHECK ((SELECT ssap_admin()))',t);
   END IF;
 END LOOP;
END $$;

CREATE POLICY ssap_read ON campus_student_records FOR SELECT TO ssap_app USING (
 person_id=(SELECT (p->>'account_id')::bigint FROM ssap_principal() p WHERE p->>'role'='student')
 OR (person_id,field) IN (SELECT * FROM ssap_students(NULL,NULL)));
CREATE POLICY ssap_read ON campus_profile_grants FOR SELECT TO ssap_app USING (
 teacher_id=(SELECT ssap_uid() WHERE ssap_principal()->>'role'='teacher')
 AND department=(SELECT ssap_principal()->>'department'));
-- INVOKER keeps the record policies in force, including when called directly.
CREATE OR REPLACE FUNCTION ssap_visible_batch(key uuid) RETURNS boolean LANGUAGE sql STABLE
SECURITY INVOKER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT EXISTS(SELECT FROM campus_student_records WHERE batch=key)
$$;
CREATE POLICY ssap_read ON campus_profile_batches FOR SELECT TO ssap_app USING (ssap_visible_batch(id));
CREATE POLICY ssap_read ON campus_access FOR SELECT TO ssap_app USING (account_id=(SELECT ssap_uid()));
CREATE POLICY ssap_read ON identity_spaces FOR SELECT TO ssap_app USING (account_id=(SELECT ssap_uid()));

CREATE OR REPLACE FUNCTION ssap_session_uid() RETURNS bigint LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT account_id FROM sessions WHERE digest=decode(coalesce(ssap_claim('restricted'),ssap_claim('session'),
 ssap_claim('password')),'hex') AND expires>statement_timestamp() AND auth_scope=ssap_scope(account_id,active_role)
$$;
CREATE POLICY ssap_read ON accounts FOR SELECT TO ssap_app USING (
 id=(SELECT ssap_uid()) OR id=(SELECT ssap_session_uid()) OR login=(SELECT ssap_claim('login')));
CREATE OR REPLACE FUNCTION ssap_change_password(new_salt bytea,new_digest bytea) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE uid bigint := ssap_session_uid();
BEGIN
 IF uid IS NULL OR ssap_claim('password') IS NULL THEN RAISE EXCEPTION 'password authorization required'; END IF;
 UPDATE accounts SET salt=new_salt,digest=new_digest,must_change=false WHERE id=uid;
 DELETE FROM sessions WHERE account_id=uid;
END $$;
CREATE POLICY ssap_read ON sessions FOR SELECT TO ssap_app USING (
 digest=decode((SELECT coalesce(ssap_claim('session'),ssap_claim('restricted'),ssap_claim('password'))),'hex')
 OR (SELECT ssap_admin()));
CREATE POLICY ssap_insert ON sessions FOR INSERT TO ssap_app WITH CHECK (
 (SELECT ssap_claim('issue'))=account_id::text||':'||active_role||':'||encode(digest,'hex')
 AND expires<=now()+interval '8 hours');
CREATE POLICY ssap_remove ON sessions FOR DELETE TO ssap_app USING (
 digest=decode((SELECT coalesce(ssap_claim('session'),ssap_claim('restricted'))),'hex')
 OR (SELECT ssap_admin()));
CREATE POLICY ssap_read ON request_contexts FOR SELECT TO ssap_app USING (
 id=(SELECT ssap_claim('callback')) OR session_hash=decode((SELECT ssap_claim('session')),'hex'));
CREATE POLICY ssap_insert ON request_contexts FOR INSERT TO ssap_app WITH CHECK (
 account_id=(SELECT ssap_uid()) AND role=(SELECT ssap_principal()->>'role') AND app=role||'_chat'
 AND session_hash=decode((SELECT ssap_claim('session')),'hex') AND expires_at<=now()+interval '11 minutes');
CREATE POLICY ssap_write ON request_contexts FOR UPDATE TO ssap_app USING (
 id=(SELECT ssap_claim('callback')) OR session_hash=decode((SELECT ssap_claim('session')),'hex'))
 WITH CHECK (account_id=(SELECT ssap_uid()) AND role=(SELECT ssap_principal()->>'role'));
CREATE POLICY ssap_remove ON request_contexts FOR DELETE TO ssap_app USING (
 session_hash=decode((SELECT ssap_claim('session')),'hex'));

GRANT SELECT ON campus_profiles,ssap_staff,ssap_departments,ssap_demo,ssap_staff_scope,identity_spaces TO ssap_app;
GRANT SELECT,INSERT,UPDATE ON accounts,campus_access,campus_student_records TO ssap_app;
GRANT SELECT,INSERT,DELETE ON campus_profile_grants TO ssap_app;
GRANT SELECT(id,source),INSERT ON campus_profile_batches TO ssap_app;
GRANT SELECT,INSERT ON campus_profile_changes TO ssap_app;
GRANT SELECT,INSERT,DELETE,UPDATE(uses,profile_query,profile_receipt) ON request_contexts TO ssap_app;
GRANT SELECT,INSERT,DELETE ON sessions TO ssap_app;

CREATE OR REPLACE FUNCTION ssap_lock_session() RETURNS void LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT NULL::void FROM sessions s JOIN accounts a ON a.id=s.account_id
 WHERE s.digest=decode(coalesce(ssap_claim('restricted'),ssap_claim('session')),'hex')
 FOR SHARE OF a,s
$$;

REVOKE ALL ON campus_current_sheets FROM PUBLIC,ssap_app;
ALTER VIEW campus_current_sheets SET (security_invoker=true,security_barrier=true);
GRANT SELECT ON campus_archive TO ssap_app;
GRANT SELECT ON ssap_catalog_links TO ssap_app;

-- Statistical data has hashed identifiers and its own existing insights permission.
CREATE OR REPLACE FUNCTION ssap_insights_department() RETURNS text LANGUAGE sql STABLE
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT nullif(p->>'department','') FROM ssap_principal() p
 WHERE p->>'role'='teacher' AND p->>'insights'='true'
$$;
CREATE POLICY ssap_read ON campus_data_versions FOR SELECT TO ssap_app
 USING (department=(SELECT ssap_insights_department()));
CREATE POLICY ssap_insert ON campus_data_versions FOR ALL TO ssap_app
 USING (department=(SELECT ssap_insights_department()) AND uploaded_by=(SELECT ssap_uid()))
 WITH CHECK (department=(SELECT ssap_insights_department()) AND uploaded_by=(SELECT ssap_uid()));
-- Original files cannot be field-filtered. An uploader can review their own file.
CREATE POLICY ssap_read ON campus_workbooks FOR ALL TO ssap_app
 USING (department=(SELECT ssap_insights_department()) AND uploaded_by=(SELECT ssap_uid())
   AND EXISTS(SELECT FROM material_review_grants g WHERE g.account_id=(SELECT ssap_uid())
              AND g.department IN ('',campus_workbooks.department) AND g.position=''))
 WITH CHECK (department=(SELECT ssap_insights_department()) AND uploaded_by=(SELECT ssap_uid())
   AND EXISTS(SELECT FROM material_review_grants g WHERE g.account_id=(SELECT ssap_uid())
              AND g.department IN ('',campus_workbooks.department) AND g.position=''));
CREATE POLICY ssap_read ON campus_workbook_sheets FOR ALL TO ssap_app
 USING (ticket_id IN (SELECT ticket_id FROM campus_workbooks))
 WITH CHECK (ticket_id IN (SELECT ticket_id FROM campus_workbooks));
CREATE POLICY ssap_read ON material_review_grants FOR SELECT TO ssap_app USING (true);
GRANT SELECT,INSERT,DELETE ON material_review_grants TO ssap_app;
GRANT SELECT,INSERT ON campus_workbooks TO ssap_app;
GRANT SELECT,INSERT,UPDATE(data_version_id) ON campus_workbook_sheets TO ssap_app;
GRANT SELECT,INSERT,UPDATE(catalog_id,revoked) ON campus_data_versions TO ssap_app;
CREATE OR REPLACE FUNCTION ssap_review_lock(uid bigint) RETURNS boolean LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT EXISTS (SELECT FROM material_review_grants WHERE account_id=uid FOR SHARE)
$$;
CREATE OR REPLACE FUNCTION ssap_login_lock() RETURNS void LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT NULL::void FROM accounts WHERE login=ssap_claim('login') FOR SHARE
$$;
GRANT SELECT,INSERT,UPDATE,DELETE ON campus_sources,campus_documents,campus_versions,
 campus_events,campus_attachments,campus_dify_index,conversations,conversation_turns,dify_end_users,
 insight_reports,ingest_reviews,insight_drafts,dify_tool_invocations,
 material_review_tickets,material_originals,knowledge_checkpoints,campus_wall_batches,
 campus_table_schema_runs,campus_analysis_results,campus_wall_observations,
 campus_wall_post_tags,chat_attachments,chat_archive_receipts,web_collections,web_pages,
 web_revisions,analysis_runs,web_collection_history,admin_ai,ai_usage,knowledge_schedule,knowledge_runs TO ssap_app;
GRANT SELECT,INSERT ON campus_audit TO ssap_app;
