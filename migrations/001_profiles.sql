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

-- Teachers access profile data through the scoped functions below.
-- 2026-12-18, the owner's rule: a teacher reads every record of every student of the college the teacher
-- belongs to, without any grant; what an administrator grants beyond that is another college (a class of
-- it, or the whole college), field by field. Students and administrators never come through here.
CREATE OR REPLACE FUNCTION ssap_students(wanted_login text,wanted_name text)
RETURNS TABLE(person_id bigint,field text) LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 WITH actor AS MATERIALIZED (SELECT ssap_principal() p),
 own AS (
  SELECT a.id AS person_id, f.field FROM actor
  JOIN campus_access c ON p->>'role'='teacher' AND c.department=p->>'department' AND p->>'department'<>''
  JOIN accounts a ON a.id=c.account_id AND a.active AND a.role='student'
  CROSS JOIN LATERAL unnest(ARRAY['credits','courses','grades','awards','discipline','competitions','research',
                                 'student_work','practice','hardship','funding','disbursement','contact','activities','roster']) AS f(field)
  WHERE wanted_login IS NULL AND wanted_name IS NULL OR a.login=wanted_login OR a.name=wanted_name),
 given AS (
  SELECT a.id AS person_id, g.field FROM actor JOIN campus_profile_grants g
  ON p->>'role'='teacher' AND g.teacher_id=(p->>'account_id')::bigint AND g.department<>'' AND g.field<>'list'
  JOIN campus_access c ON c.department=g.department
  JOIN accounts a ON a.id=c.account_id AND a.active AND a.role='student'
       AND (g.class_name='' OR a.info->>'class_name'=g.class_name)
  WHERE wanted_login IS NULL AND wanted_name IS NULL OR a.login=wanted_login OR a.name=wanted_name)
 SELECT DISTINCT person_id, field FROM (SELECT * FROM own UNION ALL SELECT * FROM given) every_
$$;
CREATE INDEX IF NOT EXISTS ssap_department ON campus_access(department,account_id);
CREATE INDEX IF NOT EXISTS ssap_batch ON campus_student_records(batch);
CREATE OR REPLACE FUNCTION ssap_contact(phone text,email text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE uid bigint := ssap_uid(); day date := (statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date;
        chan text; val text;   -- not named like a column of campus_contacts: that would be ambiguous
BEGIN
 IF uid IS NULL OR ssap_claim('session') IS NULL THEN RAISE EXCEPTION 'password authorization required'; END IF;
 UPDATE accounts SET info=info||jsonb_build_object('phone',phone,'email',email) WHERE id=uid;
 FOREACH chan IN ARRAY ARRAY['phone','email'] LOOP
  val := CASE chan WHEN 'phone' THEN phone ELSE email END;
  IF coalesce(val,'')<>'' THEN
   INSERT INTO campus_contacts(person_id,channel,value,source,source_date,updated_at) VALUES (uid,chan,val,'student',day,now())
   ON CONFLICT (person_id,channel) DO UPDATE SET value=excluded.value,source='student',source_date=excluded.source_date,
    import_id=NULL,updated_at=now() WHERE campus_contacts.value<>excluded.value OR campus_contacts.source<>'student';
  END IF;
 END LOOP;
END $$;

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
 FOREACH t IN ARRAY ARRAY['material_originals','campus_attachments','campus_data_versions','campus_workbooks','campus_workbook_sheets','material_review_grants','accounts','sessions','identity_spaces','campus_access','request_contexts',
   'campus_roster_profiles','campus_profile_grants','campus_profile_batches','campus_profile_changes','campus_student_records',
   'campus_student_credits','campus_student_courses','campus_student_grades','campus_student_awards','campus_student_discipline',
   'campus_student_competitions','campus_student_research','campus_student_work','campus_student_practice',
   'campus_student_hardship','campus_student_funding','campus_student_disbursement',
   'campus_record_imports','campus_record_rows','campus_record_evidence','campus_record_changes','campus_contacts',
   'campus_record_headers','campus_student_activities','intake_unplaced']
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

-- A student reads their own records, except the restricted business fields (困难认定, 资助, 实际发放):
-- those are granted to teachers field by field and are not shown to the student here.
CREATE POLICY ssap_read ON campus_student_records FOR SELECT TO ssap_app USING (
 (person_id=(SELECT (p->>'account_id')::bigint FROM ssap_principal() p WHERE p->>'role'='student')
  AND field<>ALL(ARRAY['hardship','funding','disbursement']))
 OR (person_id,field) IN (SELECT * FROM ssap_students(NULL,NULL)));
GRANT SELECT,INSERT,UPDATE,DELETE ON campus_record_imports,campus_record_rows,campus_record_evidence,
 campus_record_changes,campus_contacts,campus_record_headers TO ssap_app;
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

-- The unplaced queue: an administrator reads all of it; a teacher the items of their own college. Both
-- may decide for what they can see; the writes go through the two functions below, as the owner, which
-- check the caller's college themselves (the collection loop holds no session and only registers).
CREATE POLICY ssap_read ON intake_unplaced FOR SELECT TO ssap_app USING (
 (SELECT ssap_admin()) OR ((SELECT ssap_principal()->>'role'='teacher') AND department<>''
  AND department=(SELECT ssap_principal()->>'department'))
 OR (state='pending' AND (SELECT ssap_claim('unplaced'))='suggest'));
DROP POLICY IF EXISTS ssap_suggest ON intake_unplaced;
CREATE POLICY ssap_suggest ON intake_unplaced FOR UPDATE TO ssap_app
 USING (state='pending' AND suggestion='{}'::jsonb AND (SELECT ssap_claim('unplaced'))='suggest')
 WITH CHECK (state='pending' AND (SELECT ssap_claim('unplaced'))='suggest');
GRANT UPDATE(suggestion) ON intake_unplaced TO ssap_app;
GRANT SELECT ON intake_unplaced TO ssap_app;
CREATE OR REPLACE FUNCTION ssap_unplaced_register(item jsonb) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE actor jsonb := ssap_principal(); key bigint; department text;
BEGIN
 IF actor IS NULL OR ssap_uid() IS NULL THEN
  IF item->>'operator' IS DISTINCT FROM 'collection' THEN RAISE EXCEPTION '请重新登录'; END IF;   -- the collection loop
  department := coalesce(item->>'department','');
 ELSE
  IF coalesce(actor->>'role','') NOT IN ('teacher','admin') THEN RAISE EXCEPTION '需要教师或管理权限'; END IF;
  IF actor->>'role'='teacher' THEN
   department := actor->>'department';
   IF coalesce(department,'')='' THEN RAISE EXCEPTION '当前账号没有所属学院'; END IF;
  ELSE department := coalesce(item->>'department',''); END IF;
 END IF;
 INSERT INTO intake_unplaced(origin, department, filename, ticket_id, job_id, locator, evidence, seen, reason, fingerprint)
 VALUES (item->>'origin', department, left(coalesce(item->>'filename',''),300), nullif(item->>'ticket_id','')::bigint,
  nullif(item->>'job_id','')::bigint, left(coalesce(item->>'locator',''),200), left(coalesce(item->>'evidence',''),4000),
  coalesce(item->'seen','{}'::jsonb), left(coalesce(item->>'reason',''),500), coalesce(item->>'fingerprint',''))
 ON CONFLICT (fingerprint) DO NOTHING RETURNING id INTO key;
 IF key IS NOT NULL THEN
  INSERT INTO campus_audit(action,target,operator) VALUES ('unplaced-registered', (item->>'origin')||':'||key, coalesce(item->>'operator','system'));
 END IF;
 RETURN key;
END $$;
CREATE OR REPLACE FUNCTION ssap_unplaced_decide(wanted bigint[], action text, decision_note text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE actor jsonb := ssap_principal(); who_id bigint := ssap_uid(); r intake_unplaced%ROWTYPE;
 n integer := 0; learned integer := 0; left_ bigint[] := '{}'; import_id uuid; created_ boolean; kind_ text; msg text;
BEGIN
 IF actor IS NULL OR who_id IS NULL THEN RAISE EXCEPTION '请重新登录'; END IF;
 IF coalesce(actor->>'role','') NOT IN ('teacher','admin') THEN RAISE EXCEPTION '需要教师或管理权限'; END IF;
 IF action NOT IN ('accept','dismiss','reask') THEN RAISE EXCEPTION '未知操作'; END IF;
 FOR r IN SELECT * FROM intake_unplaced WHERE id = ANY(wanted) AND state='pending' ORDER BY id FOR UPDATE LOOP
  IF actor->>'role'='teacher' AND r.department<>coalesce(actor->>'department','') THEN
   RAISE EXCEPTION '只能处理本学院的待归置内容（#%）', r.id; END IF;
  IF action='dismiss' THEN
   UPDATE intake_unplaced SET state='dismissed', decided_by=who_id, decided_at=now(), note=coalesce(decision_note,'') WHERE id=r.id; n := n + 1;
  ELSIF action='reask' THEN
   UPDATE intake_unplaced SET suggestion='{}'::jsonb, note='' WHERE id=r.id; n := n + 1;
  ELSIF r.origin='record_column' AND coalesce(r.suggestion->>'kind','')<>'' AND coalesce(r.suggestion->>'header','')<>'' THEN
   INSERT INTO campus_record_headers(kind, role, header) VALUES (r.suggestion->>'kind', coalesce(r.suggestion->>'role','attrs'), left(r.suggestion->>'header',80))
    ON CONFLICT DO NOTHING;
   UPDATE intake_unplaced SET state='accepted', decided_by=who_id, decided_at=now(), note='已记下这一列的表头词，下次同类表格直接识别' WHERE id=r.id;
   learned := learned + 1; n := n + 1;
  ELSE
   left_ := array_append(left_, r.id);
   UPDATE intake_unplaced SET note='平台无法自动归置：' || coalesce(r.suggestion->>'reason','Agent 没有给出可执行的建议') || '；请人工处理' WHERE id=r.id;
   n := n + 1;
  END IF;
 END LOOP;
 INSERT INTO campus_audit(action,target,operator) VALUES ('unplaced-decide', action||':'||n||'/'||learned, actor->>'login');
 RETURN jsonb_build_object('decided', n, 'placed', learned, 'left', left_);
END $$;
-- The queue holds what is still wrong. A page the collection gave up on was read later, or its task was
-- restarted or cancelled: its items go, and if the page fails again the loop registers that anew (the
-- same thing twice is one item, so a row kept as dismissed would have hidden it). Called by the
-- collection loop, which holds no session. Without an address: every pending failure of the task.
CREATE OR REPLACE FUNCTION ssap_unplaced_forget(job bigint, address text DEFAULT NULL, why text DEFAULT '')
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE n integer;
BEGIN
 DELETE FROM intake_unplaced WHERE state='pending' AND origin='collection_failure' AND job_id=ssap_unplaced_forget.job
  AND (address IS NULL OR left(coalesce(seen->>'url',''),300)=left(coalesce(address,''),300));
 GET DIAGNOSTICS n = ROW_COUNT;
 IF n > 0 THEN
  INSERT INTO campus_audit(action,target,operator) VALUES ('unplaced-resolved', 'collection:' || n || ':' || coalesce(why,''), 'collection');
 END IF;
 RETURN n;
END $$;
REVOKE ALL ON FUNCTION ssap_unplaced_register(jsonb),ssap_unplaced_decide(bigint[],text,text),
 ssap_unplaced_forget(bigint,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ssap_unplaced_register(jsonb),ssap_unplaced_decide(bigint[],text,text),
 ssap_unplaced_forget(bigint,text,text) TO ssap_app;
GRANT SELECT ON campus_profiles,ssap_staff,ssap_departments,ssap_demo,ssap_staff_scope,identity_spaces TO ssap_app;
GRANT SELECT,INSERT,UPDATE ON accounts,campus_access,campus_roster_profiles,campus_student_records TO ssap_app;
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
-- Faculty can read all current college data. Upload and revocation use the separate write policy.
CREATE POLICY ssap_read ON campus_data_versions FOR SELECT TO ssap_app
 USING (department=(SELECT nullif(p->>'department','') FROM ssap_principal() p WHERE p->>'role'='teacher'));
CREATE POLICY ssap_insert ON campus_data_versions FOR ALL TO ssap_app
 USING (department=(SELECT ssap_insights_department()) AND uploaded_by=(SELECT ssap_uid()))
 WITH CHECK (department=(SELECT ssap_insights_department()) AND uploaded_by=(SELECT ssap_uid()));
-- Review belongs to the college. Only the authenticated uploader may create a file.
ALTER TABLE material_originals ADD COLUMN IF NOT EXISTS upload_department text;
ALTER TABLE material_originals ADD COLUMN IF NOT EXISTS manual_upload boolean NOT NULL DEFAULT false;
-- Only backfill local uploads with a known college. Never infer school scope from missing metadata.
UPDATE material_originals o SET manual_upload=true,upload_department=coalesce(
 nullif(t.material->>'department',''),nullif(c.department,''))
 FROM material_review_tickets t, campus_access c
 WHERE o.upload_department IS NULL AND o.submitted_url IS NULL AND c.account_id=o.uploaded_by
 AND t.source_id=o.source_id AND o.key=split_part(t.material->>'original_url','/api/materials/originals/',2)
 AND coalesce(nullif(t.material->>'department',''),nullif(c.department,'')) IS NOT NULL
-- A page the directory collector read is filed under the task owner's account with no submitted_url, exactly
-- like a pasted text. It is not a teacher's upload and keeps the publication scope it already has: on the formal
-- instance 1243 of the 1256 rows this UPDATE matched were collected pages.
 AND NOT EXISTS (SELECT FROM web_pages w WHERE w.ticket=t.id)
 AND NOT EXISTS (SELECT FROM web_revisions r WHERE r.ticket=t.id);
UPDATE material_review_tickets t SET version_evidence=t.version_evidence ||
 jsonb_build_object('review_department',o.upload_department,'suggested_scope','college',
   'scope_locked',t.material->>'category'='学生信息' OR coalesce(t.material->>'position','')<>''),
 material=jsonb_set(t.material,'{department}',to_jsonb(o.upload_department))
 FROM material_originals o WHERE o.manual_upload AND o.upload_department<>''
 AND NOT (t.version_evidence ? 'review_department') AND o.source_id=t.source_id
 AND o.key=split_part(t.material->>'original_url','/api/materials/originals/',2);
CREATE POLICY ssap_read ON campus_workbooks FOR SELECT TO ssap_app
 USING (department=(SELECT ssap_insights_department())
   AND EXISTS(SELECT FROM material_review_grants g WHERE g.account_id=(SELECT ssap_uid())
              AND g.department IN ('',campus_workbooks.department) AND g.position=''));
CREATE POLICY ssap_insert ON campus_workbooks FOR INSERT TO ssap_app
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
 campus_events,campus_dify_index,conversations,conversation_turns,dify_end_users,
 insight_reports,ingest_reviews,insight_drafts,dify_tool_invocations,
 material_review_tickets,knowledge_checkpoints,campus_wall_batches,
 campus_table_schema_runs,campus_analysis_results,campus_wall_observations,
 campus_wall_post_tags,chat_attachments,chat_archive_receipts,web_collections,web_pages,web_analysis_queue,
 web_revisions,analysis_runs,web_collection_history,admin_ai,ai_usage,knowledge_schedule,knowledge_runs,campus_logins,campus_login_attempts,
 campus_question_suggestions TO ssap_app;
GRANT SELECT,INSERT ON campus_audit TO ssap_app;

-- The Dify callback resolves submission metadata only. It cannot retrieve the file.
CREATE OR REPLACE VIEW ssap_upload_scope WITH (security_barrier=true) AS
 SELECT key,source_id,upload_department,manual_upload,body_text FROM material_originals;
GRANT SELECT ON ssap_upload_scope TO ssap_app;
GRANT SELECT,INSERT ON material_originals TO ssap_app;
CREATE POLICY ssap_insert ON material_originals FOR INSERT TO ssap_app
 WITH CHECK (NOT manual_upload OR (uploaded_by=(SELECT ssap_uid())
   AND upload_department=(SELECT ssap_principal()->>'department') AND upload_department<>''));
CREATE POLICY ssap_read ON material_originals FOR SELECT TO ssap_app
 USING (NOT manual_upload OR (upload_department=(SELECT ssap_principal()->>'department')
   AND (SELECT ssap_principal()->>'role')='teacher'
   AND EXISTS (SELECT FROM material_review_grants g WHERE g.account_id=(SELECT ssap_uid())
        AND g.department IN ('',upload_department) AND (g.position='' OR g.position=(SELECT ssap_principal()->>'position')))));
-- Published copies follow publication scope, independently of the submitting college.
GRANT SELECT,INSERT,UPDATE ON campus_attachments TO ssap_app;
CREATE POLICY ssap_insert ON campus_attachments FOR INSERT TO ssap_app WITH CHECK (true);
CREATE POLICY ssap_remove ON campus_attachments FOR UPDATE TO ssap_app
 USING (NOT EXISTS (SELECT FROM material_review_tickets t WHERE t.version_id=campus_attachments.version_id))
 WITH CHECK (NOT EXISTS (SELECT FROM material_review_tickets t WHERE t.version_id=campus_attachments.version_id));

-- A file can be held by several departments without duplicating the ticket or the bytes.
CREATE TABLE IF NOT EXISTS campus_file_departments (
 ticket_id bigint NOT NULL REFERENCES material_review_tickets ON DELETE CASCADE,
 department text NOT NULL CHECK(department<>''), uploaded_by bigint NOT NULL REFERENCES accounts,
 registered_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(ticket_id,department,uploaded_by)
);
REVOKE ALL ON campus_file_departments FROM PUBLIC,ssap_app;
CREATE INDEX IF NOT EXISTS ssap_original_hash ON material_originals(sha256(content));
CREATE INDEX IF NOT EXISTS ssap_workbook_hash ON campus_workbooks(fingerprint);

CREATE OR REPLACE VIEW ssap_file_registry AS
 SELECT t.id,t.version_id,t.document,t.version,t.status,t.material->>'title' title,
        coalesce(w.department,o.upload_department,nullif(t.material->>'department','')) department,
        coalesce(w.filename,o.filename) filename,coalesce(w.original,o.content) content,
        w.ticket_id IS NOT NULL workbook,o.key,
        coalesce(t.material->>'position','') position_name,
        (t.material->>'category'<>'学生信息' AND coalesce(v.category,'')<>'学生信息'
          AND coalesce(t.material->>'position','')='' AND coalesce(v.position,'')=''
          AND NOT coalesce((t.version_evidence->>'scope_locked')::boolean,w.ticket_id IS NOT NULL)) shareable,
        coalesce(v.department='' AND v.state='published' AND v.effective_on<=(statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date,false) school,
        coalesce(w.fingerprint,encode(sha256(o.content),'hex')) fingerprint
 FROM material_review_tickets t JOIN campus_sources s ON s.key=t.source_id
 LEFT JOIN campus_versions v ON v.id=t.version_id
 LEFT JOIN campus_workbooks w ON w.ticket_id=t.id
 LEFT JOIN material_originals o ON o.source_id=t.source_id
    AND o.key=split_part(t.material->>'original_url','/api/materials/originals/',2)
 WHERE s.active AND (w.ticket_id IS NOT NULL OR o.manual_upload)
 AND (t.status='pending' OR (t.status='approved' AND v.state IN ('pending','published')
      AND (v.expires_on IS NULL OR v.expires_on>=(statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date)
      AND (v.event_cutoff IS NULL OR v.event_cutoff>statement_timestamp())));
REVOKE ALL ON ssap_file_registry FROM PUBLIC,ssap_app;

CREATE OR REPLACE FUNCTION ssap_teacher_files(wanted bigint DEFAULT NULL)
RETURNS TABLE(ticket_id bigint,version_id bigint,filename text,title text,status text,workbook boolean,
              school boolean,original_key text,body bytea)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 WITH actor AS MATERIALIZED (SELECT ssap_principal() p)
 SELECT f.id,f.version_id,f.filename,f.title,f.status,f.workbook,f.school AND f.shareable,f.key,
        CASE WHEN wanted=f.id THEN f.content END
 FROM ssap_file_registry f CROSS JOIN actor
 WHERE p->>'role'='teacher' AND p->>'department'<>''
 AND (wanted IS NULL OR f.id=wanted) AND f.position_name IN ('',p->>'position')
 AND ((f.department=p->>'department' AND (f.shareable OR EXISTS (
      SELECT FROM material_review_grants g WHERE g.account_id=(p->>'account_id')::bigint
      AND g.department IN ('',f.department) AND g.position IN ('',p->>'position')
      AND (NOT f.workbook OR p->>'insights'='true')))) OR (f.shareable AND (f.school OR EXISTS (
      SELECT FROM campus_file_departments d WHERE d.ticket_id=f.id AND d.department=p->>'department'))))
$$;

CREATE OR REPLACE FUNCTION ssap_match_upload(payload bytea,is_book boolean)
RETURNS TABLE(ticket_id bigint,document text,version text) LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE p jsonb := ssap_principal(); dept text := p->>'department'; uid bigint := (p->>'account_id')::bigint;
        matched record;
BEGIN
 IF p IS NULL OR p->>'role'<>'teacher' OR nullif(dept,'') IS NULL THEN RETURN; END IF;
 SELECT f.id,f.document,f.version INTO matched FROM ssap_file_registry f
 WHERE f.workbook=is_book AND f.fingerprint=encode(sha256(payload),'hex') AND f.content=payload
 AND f.position_name IN ('',p->>'position') AND (f.shareable OR f.id IN (SELECT x.ticket_id FROM ssap_teacher_files(f.id) x))
 ORDER BY (f.department=dept) DESC NULLS LAST,f.school DESC,f.id DESC LIMIT 1;
 IF NOT FOUND THEN RETURN; END IF;
 INSERT INTO campus_file_departments(ticket_id,department,uploaded_by)
 VALUES(matched.id,dept,uid) ON CONFLICT DO NOTHING;
 RETURN QUERY SELECT matched.id,matched.document,matched.version;
END $$;
REVOKE ALL ON FUNCTION ssap_teacher_files(bigint),ssap_match_upload(bytea,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ssap_teacher_files(bigint),ssap_match_upload(bytea,boolean) TO ssap_app;

CREATE POLICY ssap_read ON campus_attachments FOR SELECT TO ssap_app USING (
 NOT EXISTS (SELECT FROM material_review_tickets t WHERE t.version_id=campus_attachments.version_id
             AND t.version_evidence ? 'review_department')
 OR EXISTS (SELECT FROM campus_versions v JOIN campus_documents d ON d.key=v.document
    JOIN campus_sources s ON s.key=d.source CROSS JOIN ssap_principal() p
    WHERE v.id=campus_attachments.version_id AND s.active AND v.state IN ('published','archived')
    -- An archived copy stays readable for its year in the expired library, with its notice, like any other citation.
    AND (v.state='archived' OR (
      v.effective_on<=(statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date
      AND (v.expires_on IS NULL OR v.expires_on>=(statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date)
      AND (v.event_cutoff IS NULL OR v.event_cutoff>statement_timestamp())))
    AND (v.department IN ('',p->>'department') OR v.id IN
        (SELECT version_id FROM ssap_teacher_files() WHERE version_id IS NOT NULL)) AND v.position IN ('',p->>'position')
    AND (p->>'role'='teacher' OR (p->>'role'='student' AND 'student'=ANY(v.audience_roles)
         AND v.category IN ('学工数据','通用知识','活动','办事指引','就业实习','官方入口','新闻','政策')))));

-- ---- Student record intake (2026-12-17) ----------------------------------------------------
-- Narrow lookup functions for the intake, which also runs unattended: fixed statements, no caller-supplied SQL.
CREATE OR REPLACE FUNCTION ssap_roster_lookup(logins text[]) RETURNS TABLE(person_id bigint,login text,name text,
 department text,class_name text,active boolean) LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT a.id,a.login,a.name,c.department,coalesce(a.info->>'class_name',''),a.active
 FROM accounts a JOIN campus_access c ON c.account_id=a.id
 WHERE a.role='student' AND a.login=ANY(logins)
$$;
CREATE OR REPLACE FUNCTION ssap_records_of(people bigint[],kinds text[]) RETURNS TABLE(person_id bigint,field text,
 term text,item text,value text,attrs jsonb,data_date date) LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT r.person_id,r.field,r.term,r.item,r.value,r.attrs,r.data_date FROM campus_student_records r
 WHERE r.person_id=ANY(people) AND (kinds IS NULL OR r.field=ANY(kinds))
$$;
CREATE OR REPLACE FUNCTION ssap_contacts_of(people bigint[]) RETURNS TABLE(person_id bigint,channel text,value text,
 source text,source_date date) LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT c.person_id,c.channel,c.value,c.source,c.source_date FROM campus_contacts c WHERE c.person_id=ANY(people)
$$;
-- Names and classes of students the caller passes, for a list the teacher is allowed to give: the
-- caller builds the list from its own per-class grants (ssap_students), which this re-checks.
CREATE OR REPLACE FUNCTION ssap_student_names(people bigint[]) RETURNS TABLE(person_id bigint,name text,class_name text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT a.id,a.name,coalesce(a.info->>'class_name','') FROM accounts a
 WHERE a.id=ANY(people) AND a.role='student'
   AND (a.id IN (SELECT person_id FROM ssap_students(NULL,NULL)) OR a.id=ssap_uid() OR ssap_admin())
$$;
-- Whether a teacher of the current session holds the list permission (the grant row with field 'list').
CREATE OR REPLACE FUNCTION ssap_record_lists() RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT EXISTS(SELECT 1 FROM ssap_principal() p WHERE p->>'role'='teacher' AND coalesce(p->>'department','')<>'')
     OR EXISTS(SELECT 1 FROM campus_profile_grants g, ssap_principal() p
   WHERE p->>'role'='teacher' AND g.teacher_id=(p->>'account_id')::bigint AND g.class_name='' AND g.field='list')
$$;
-- A teacher imports a roster of their own college's students (2026-12-18, the owner's rule). The
-- whole comparison and every write happen here, as the owner: the caller's session may read neither
-- accounts nor access rows. The caller must be a teacher with a college (or an administrator, who
-- names the college); every row becomes a student of that college, whatever its own column says;
-- an account of another role, another person or another college is refused as a whole; what an
-- account never had is filled in; passwords, grants and the enabled flag are never touched.
-- ``dry`` returns what would be written. Credentials for new accounts come from the platform (scrypt).
CREATE OR REPLACE FUNCTION ssap_roster_import(department text, rows jsonb, filename text, dry boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
 actor jsonb := ssap_principal(); who_id bigint := ssap_uid(); is_admin boolean := ssap_admin();
 r jsonb; a accounts%ROWTYPE; c text; stored_roster jsonb; changes jsonb; roster_changes jsonb; uid bigint;
 known boolean; n integer := 0; result jsonb := '[]'; seen text[] := '{}'; batch_ uuid; old text;
BEGIN
 IF actor IS NULL OR who_id IS NULL THEN RAISE EXCEPTION '请重新登录'; END IF;
 IF NOT is_admin AND (actor->>'role'<>'teacher' OR coalesce(actor->>'department','')='') THEN
   RAISE EXCEPTION '只有所属学院的教师或管理员可以导入名册'; END IF;
 IF NOT is_admin THEN department := actor->>'department'; END IF;
 IF coalesce(department,'')='' THEN RAISE EXCEPTION '请指定学院'; END IF;
 IF jsonb_typeof(rows)<>'array' OR jsonb_array_length(rows)=0 THEN RAISE EXCEPTION '没有可导入的记录'; END IF;
 IF jsonb_array_length(rows)>5000 THEN RAISE EXCEPTION '账号表最多 5000 条记录，请拆分后重试'; END IF;
 FOR r IN SELECT value FROM jsonb_array_elements(rows) LOOP
  IF r->>'role' IS DISTINCT FROM 'student' THEN RAISE EXCEPTION '教师只能导入学生账号（%）', r->>'login'; END IF;
  IF coalesce(r->>'login','')='' OR coalesce(r->>'name','')='' THEN RAISE EXCEPTION '每一行都需要学号和姓名'; END IF;
  IF r->>'login' = ANY(seen) THEN RAISE EXCEPTION '% 在这份表里出现了两次', r->>'login'; END IF;
  seen := array_append(seen, r->>'login');
  SELECT * INTO a FROM accounts ar WHERE ar.login=r->>'login' FOR UPDATE;
  known := FOUND;
  SELECT ac.department INTO c FROM campus_access ac WHERE ac.account_id=a.id;
  IF known THEN
   IF a.role<>'student' THEN RAISE EXCEPTION '% 已是% 账号，不能用学生身份重复建立', r->>'login', CASE a.role WHEN 'teacher' THEN '教师' ELSE '管理员' END; END IF;
   IF coalesce(a.name,'')<>'' AND a.name<>r->>'name' THEN RAISE EXCEPTION '% 已登记为「%」，与本行的「%」不一致', r->>'login', a.name, r->>'name'; END IF;
   IF coalesce(c,'')<>'' AND c<>department THEN RAISE EXCEPTION '% 已属于%，教师只能导入本学院学生', r->>'login', c; END IF;
  END IF;
  SELECT coalesce(jsonb_object_agg(key, value), '{}'::jsonb) INTO changes FROM jsonb_each(coalesce(r->'info','{}'::jsonb))
   WHERE value IS DISTINCT FROM '""'::jsonb AND value IS DISTINCT FROM 'null'::jsonb AND (NOT known OR (a.info->>key) IS DISTINCT FROM (value#>>'{}'));
  IF NOT known OR coalesce(a.name,'')='' THEN changes := changes || jsonb_build_object('name', r->>'name'); END IF;
  IF NOT known OR coalesce(c,'')='' THEN changes := changes || jsonb_build_object('department', department); END IF;
  SELECT details INTO stored_roster FROM campus_roster_profiles WHERE person_id=a.id;
  SELECT coalesce(jsonb_object_agg(key, value), '{}'::jsonb) INTO roster_changes FROM jsonb_each(coalesce(r->'roster','{}'::jsonb))
   WHERE value IS DISTINCT FROM '""'::jsonb AND value IS DISTINCT FROM 'null'::jsonb AND (NOT known OR coalesce(stored_roster->>key,'') IS DISTINCT FROM (value#>>'{}'));
  IF NOT known OR changes<>'{}'::jsonb OR roster_changes<>'{}'::jsonb THEN
   n := n + 1;
   uid := a.id;
   IF NOT dry THEN
    IF batch_ IS NULL THEN
     batch_ := gen_random_uuid();
     INSERT INTO campus_profile_batches(id, source, operator_login) VALUES (batch_, left(filename,200), coalesce(actor->>'login','roster'));
    END IF;
    IF NOT known THEN
     INSERT INTO accounts(login, role, salt, digest, must_change, name, info)
     VALUES (r->>'login', 'student', decode(r->>'salt','hex'), decode(r->>'digest','hex'), true, r->>'name',
             changes - 'name' - 'department') RETURNING id INTO uid;
     INSERT INTO campus_access(account_id, department) VALUES (uid, department);
    ELSE
     UPDATE accounts SET name = CASE WHEN changes ? 'name' THEN changes->>'name' ELSE name END,
            info = info || (changes - 'name' - 'department') WHERE id=uid;
     INSERT INTO campus_access(account_id, department) VALUES (uid, department)
      ON CONFLICT (account_id) DO UPDATE SET department=EXCLUDED.department WHERE campus_access.department='';
    END IF;
    IF roster_changes<>'{}'::jsonb THEN
     INSERT INTO campus_roster_profiles(person_id, details) VALUES (uid, roster_changes)
      ON CONFLICT (person_id) DO UPDATE SET details=campus_roster_profiles.details||excluded.details;
    END IF;
    INSERT INTO campus_profile_changes(batch, person_id, fields)
     VALUES (batch_, uid, (SELECT array_agg(DISTINCT k) FROM jsonb_object_keys(changes || roster_changes) k));
    INSERT INTO campus_audit(action, target, operator) VALUES ('roster-import', r->>'login', actor->>'login');
   END IF;
   result := result || jsonb_build_object('login', r->>'login', 'name', r->>'name', 'department', department,
     'action', CASE WHEN known THEN '更新' ELSE '新建' END,
     'changes', (SELECT coalesce(jsonb_agg(txt), '[]'::jsonb) FROM (
        SELECT key || ' ' || coalesce(a.info->>key,'空') || ' → ' || (changes->>key) AS txt FROM jsonb_each(changes)
         WHERE key NOT IN ('name','department') AND value IS DISTINCT FROM '""'::jsonb AND value IS DISTINCT FROM 'null'::jsonb
        UNION ALL SELECT '姓名 空 → ' || (changes->>'name') WHERE changes ? 'name'
        UNION ALL SELECT '学院 空 → ' || department WHERE changes ? 'department'
        UNION ALL SELECT key || ' ' || coalesce(stored_roster->>key,'空') || ' → ' || (roster_changes->>key) FROM jsonb_each(roster_changes) WHERE value IS DISTINCT FROM '""'::jsonb) t));
  ELSE
   result := result || jsonb_build_object('login', r->>'login', 'name', r->>'name', 'department', department, 'action', '无变化', 'changes', '[]'::jsonb);
  END IF;
 END LOOP;
 RETURN jsonb_build_object('rows', result, 'changed', n, 'batch', batch_);
END $$;
REVOKE ALL ON FUNCTION ssap_roster_import(text,jsonb,text,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ssap_roster_import(text,jsonb,text,boolean) TO ssap_app;

-- The roster fields of one student (campus_roster_profiles + the account's own basic profile), for the
-- question path: an administrator reads anyone's, a teacher any student of the college (or granted), a
-- student only their own. Narrow and fixed; the caller passes a person_id it already resolved.
CREATE OR REPLACE FUNCTION ssap_roster_of(person bigint) RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT coalesce(jsonb_build_object(
   'basic', (SELECT jsonb_build_object('login',a.login,'name',a.name,'info',a.info) FROM accounts a WHERE a.id=person),
   'department', (SELECT department FROM campus_access WHERE account_id=person),
   'roster', (SELECT details FROM campus_roster_profiles WHERE person_id=person)), '{}'::jsonb)
 WHERE person = ssap_uid() OR ssap_admin()
    OR (SELECT ssap_principal()->>'role'='teacher' AND EXISTS (SELECT 1 FROM ssap_students(NULL,NULL) s WHERE s.person_id=person AND s.field='roster'))
$$;
REVOKE ALL ON FUNCTION ssap_roster_of(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ssap_roster_of(bigint) TO ssap_app;

-- Students who may be the one a row names without a 学号: the name (a pattern where a masked character
-- stands for one character) inside the college, class, major and grade the row states; an empty scope
-- value does not filter. For the intake, which also runs unattended: fixed statements only.
CREATE OR REPLACE FUNCTION ssap_roster_find(pattern text, department text, class_name text, major text, grade text,
 lim integer) RETURNS TABLE(person_id bigint, login text, name text, department text, class_name text, major text, grade text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT a.id,a.login,a.name,c.department,coalesce(a.info->>'class_name',''),coalesce(a.info->>'major',''),coalesce(a.info->>'grade','')
 FROM accounts a JOIN campus_access c ON c.account_id=a.id
 WHERE a.role='student' AND a.active AND a.name ~ pattern AND pattern<>''
   AND (department IS NULL OR department='' OR c.department=department)
   AND (class_name IS NULL OR class_name='' OR a.info->>'class_name'=class_name)
   AND (major IS NULL OR major='' OR a.info->>'major'=major)
   AND (grade IS NULL OR grade='' OR a.info->>'grade'=grade)
 ORDER BY a.id LIMIT greatest(coalesce(lim,1),1)
$$;
-- Activities as the caller may read them: an administrator all; a student their own and those of their
-- class or college; a teacher those of the students and classes they hold any grant for. Published only.
CREATE OR REPLACE FUNCTION ssap_activities_visible(wanted bigint DEFAULT NULL)
RETURNS TABLE(id bigint, person_id bigint, scope jsonb, kind text, title text, detail jsonb, event_at timestamptz, event_end timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT a.id,a.person_id,a.scope,a.kind,a.title,a.detail,a.event_at,a.event_end FROM campus_student_activities a,
 (SELECT ssap_principal() p) principal
 WHERE a.state='published' AND (wanted IS NULL OR a.person_id=wanted OR a.person_id IS NULL)
   AND (ssap_admin()
        OR (p->>'role'='student' AND ssap_uid() IS NOT NULL AND a.person_id IS NOT NULL AND a.person_id=ssap_uid())
        OR (p->>'role'='student' AND ssap_uid() IS NOT NULL AND a.person_id IS NULL
            AND (coalesce(a.scope->>'班级','')='' OR a.scope->>'班级'=(SELECT coalesce(info->>'class_name','') FROM accounts WHERE id=ssap_uid()))
            AND (coalesce(a.scope->>'学院','')='' OR a.scope->>'学院'=coalesce(p->>'department','')))
        OR (p->>'role'='teacher' AND ssap_uid() IS NOT NULL AND a.person_id IS NOT NULL
            AND a.person_id IN (SELECT person_id FROM ssap_students(NULL,NULL)))
        OR (p->>'role'='teacher' AND ssap_uid() IS NOT NULL AND a.person_id IS NULL
            AND (coalesce(a.scope->>'学院','') IN ('', p->>'department')
                 OR coalesce(a.scope->>'班级','') IN (SELECT class_name FROM campus_profile_grants
                        WHERE teacher_id=ssap_uid() AND class_name<>''))))
 ORDER BY a.event_at DESC NULLS LAST, a.id
$$;
-- Archive what is a week past, drop what was archived a year ago. For the unattended loop.
CREATE OR REPLACE FUNCTION ssap_activities_expire(day date) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE archived_ integer; removed_ integer;
BEGIN
 UPDATE campus_student_activities SET state='archived',archived_on=day WHERE state='published'
  AND event_at IS NOT NULL AND event_at + interval '7 days' < day::timestamp;
 GET DIAGNOSTICS archived_ = ROW_COUNT;
 DELETE FROM campus_student_activities WHERE state='archived' AND archived_on<day-365;
 GET DIAGNOSTICS removed_ = ROW_COUNT;
 INSERT INTO campus_audit(action,target,operator) VALUES('activities-expired',archived_||':'||removed_,'record-intake');
 RETURN jsonb_build_object('archived',archived_,'removed',removed_);
END $$;
-- Write a change list. The platform has parsed, matched and compared the rows before this call;
-- the function only stores them. Nothing here touches a student's record. The same file staged
-- again gives the list already made for it ('existing:…'), so a re-upload never doubles anything.
CREATE OR REPLACE FUNCTION ssap_stage_records(payload jsonb) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE key uuid; r jsonb; n integer := 0;
BEGIN
 SELECT id INTO key FROM campus_record_imports WHERE coalesce(payload->>'fingerprint','')<>''
  AND fingerprint=payload->>'fingerprint' AND status<>'dismissed' ORDER BY created_at DESC LIMIT 1;
 IF FOUND THEN RETURN 'existing:' || key::text; END IF;
 key := gen_random_uuid();
 INSERT INTO campus_record_imports(id,department,kind,filename,fingerprint,source,data_date,automatic,created_by,note)
 VALUES (key,payload->>'department',payload->>'kind',left(payload->>'filename',300),coalesce(payload->>'fingerprint',''),
         coalesce(payload->'source','{}'::jsonb),(payload->>'data_date')::date,coalesce((payload->>'automatic')::boolean,false),
         (payload->>'created_by')::bigint,left(coalesce(payload->>'note',''),2000));
 FOR r IN SELECT value FROM jsonb_array_elements(payload->'rows') LOOP
  n := n + 1;
  INSERT INTO campus_record_rows(import_id,row_no,locator,evidence,person_id,login,name_in_source,field,term,item,value,
                                 attrs,state,old_value,old_attrs,message)
  VALUES (key,n,left(coalesce(r->>'locator',''),200),left(coalesce(r->>'evidence',''),2000),
          nullif(r->>'person_id','')::bigint,left(coalesce(r->>'login',''),80),left(coalesce(r->>'name',''),80),
          r->>'field',left(coalesce(r->>'term',''),40),left(coalesce(r->>'item',''),300),left(coalesce(r->>'value',''),2000),
          coalesce(r->'attrs','{}'::jsonb),coalesce(r->>'state','invalid'),r->>'old_value',r->'old_attrs',
          left(coalesce(r->>'message',''),300));
 END LOOP;
 INSERT INTO campus_audit(action,target,operator) VALUES ('record-import-staged',key::text,coalesce(payload->>'operator','system'));
 RETURN 'new:' || key::text;
END $$;
-- Approved materials that may state facts about students and have no change list yet, oldest first;
-- and the stored original of one of them. For the unattended intake, which holds no administrator session.
CREATE OR REPLACE FUNCTION ssap_record_candidates(limit_rows integer, since timestamptz) RETURNS TABLE(ticket_id bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT t.id FROM material_review_tickets t JOIN campus_versions v ON v.id=t.version_id
 WHERE t.status='approved' AND t.reviewed_at >= since
   AND (v.body ~ '学号|负责人|主持人' OR EXISTS (SELECT 1 FROM campus_workbooks w WHERE w.ticket_id=t.id))
   AND NOT EXISTS (SELECT 1 FROM campus_record_imports i WHERE i.source->>'ticket_id'=t.id::text)
   AND NOT EXISTS (SELECT 1 FROM campus_audit a WHERE a.action='record-intake-skipped'
                   AND a.target LIKE t.id::text || ':%')
 ORDER BY t.id LIMIT greatest(coalesce(limit_rows,1),1)
$$;
-- Approved materials since ``since`` that name a student of the college and have no change list: a news
-- page, or a list published without 学号. The table readers never saw most of them, because the candidate
-- above wants 学号 in the text (2026-12-21: 46 students' competition and paper results were in the
-- library and in nobody's record). Whether such a material says anything worth recording is not decided
-- here: the information Agent reads it and judges (campus_records.prose_rows). The name is only the
-- scope (a record is about an identified student); a name written without its · is found as well. A mark
-- of its own, record-intake-named-skipped, says a material was read. ``after`` is the moment of the last
-- scan that found nothing: what was approved since is looked at again.
CREATE OR REPLACE FUNCTION ssap_record_named(limit_rows integer, since timestamptz, after timestamptz)
RETURNS TABLE(ticket_id bigint) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 WITH names AS (SELECT string_agg(DISTINCT regexp_replace(word, '([\\.+*?()[\]{}^$|])', '\\\1', 'g'), '|') AS words
                FROM (SELECT a.name AS word FROM accounts a WHERE a.role='student' AND a.active
                                                             AND length(coalesce(a.name,'')) BETWEEN 2 AND 12
                      UNION SELECT replace(replace(replace(a.name, '·', ''), '•', ''), ' ', '')
                      FROM accounts a WHERE a.role='student' AND a.active AND length(coalesce(a.name,'')) BETWEEN 2 AND 12) n)
 SELECT t.id FROM material_review_tickets t JOIN campus_versions v ON v.id=t.version_id, names
 WHERE t.status='approved' AND t.reviewed_at >= since AND (after IS NULL OR t.reviewed_at > after)
   AND v.body ~ names.words
   AND NOT EXISTS (SELECT 1 FROM campus_record_imports i WHERE i.source->>'ticket_id'=t.id::text)
   AND NOT EXISTS (SELECT 1 FROM campus_audit a WHERE a.action='record-intake-named-skipped'
                   AND a.target LIKE t.id::text || ':%')
 ORDER BY t.id LIMIT greatest(coalesce(limit_rows,1),1)
$$;
-- The names, the 学号 and the class / major names of a college's students, for the intake, which holds no
-- session: to find the places in a long text where a student is named, so that only those are read.
CREATE OR REPLACE FUNCTION ssap_roster_terms(department text)
RETURNS TABLE(names text[], logins text[], units text[], pairs text[]) LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT coalesce(array_agg(DISTINCT a.name) FILTER (WHERE coalesce(a.name,'')<>''), '{}'),
        coalesce(array_agg(DISTINCT a.login) FILTER (WHERE a.login ~ '^[0-9]{8,14}$'), '{}'),
        coalesce(array_agg(DISTINCT value) FILTER (WHERE coalesce(value,'')<>'' AND length(value)>=4), '{}'),
        coalesce(array_agg(DISTINCT a.login || '=' || a.name) FILTER (WHERE coalesce(a.name,'')<>''), '{}')
 FROM accounts a JOIN campus_access c ON c.account_id=a.id
 CROSS JOIN LATERAL (VALUES (a.info->>'class_name'), (a.info->>'major')) v(value)
 WHERE a.role='student' AND a.active AND (department IS NULL OR department='' OR c.department=department)
$$;
-- The hosts of the sites registered as a college's own (a source with a home page and that college).
-- For the intake, which holds no session: a page published there that says 我院 names its own students.
CREATE OR REPLACE FUNCTION ssap_college_sites(department text) RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT coalesce(array_agg(DISTINCT regexp_replace(homepage, '^https?://([^/:]+).*$', '\1')), '{}')
 FROM campus_sources WHERE department=ssap_college_sites.department AND active AND coalesce(homepage,'')<>''
$$;
-- ``effective_on`` is the material's own day (its 发文日期): the date a list is dated when it is
-- compared with what is on record, so that a 拟推荐 公示 of 13 November read on 22 December is not
-- taken for newer than the 获奖名单 of 1 December (2026-12-22). The day it was read is the fallback.
-- The return type changed on 2026-12-22: CREATE OR REPLACE cannot change it, so the old one goes first.
DROP FUNCTION IF EXISTS ssap_record_source(bigint);
CREATE OR REPLACE FUNCTION ssap_record_source(ticket bigint) RETURNS TABLE(title text,category text,version_id bigint,
 body text,filename text,original bytea,department text,owner bigint,effective_on date)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT t.material->>'title', t.material->>'category', t.version_id, v.body, w.filename, w.original, t.material->>'department',
        (SELECT a.id FROM accounts a WHERE a.role='admin' ORDER BY a.id LIMIT 1),
        nullif(t.material->>'effective_on','')::date
 FROM material_review_tickets t LEFT JOIN campus_versions v ON v.id=t.version_id
 LEFT JOIN campus_workbooks w ON w.ticket_id=t.id
 WHERE t.id=ticket AND t.status='approved'
$$;
-- Apply rows of a change list to the records. One implementation for both callers: an administrator who
-- confirmed them, and the unattended run, which may only apply what its rules allow (new records, a
-- repeated piece of evidence, an update that is not older than what is there). A teacher holds the highest
-- data permission of the college, so a row of 困难认定, 资助 or 发放 is written like any other (2026-12-19).
-- Every write keeps the old value. A row whose record changed since the list was made is left as a conflict.
CREATE OR REPLACE FUNCTION ssap_apply_records(import uuid, payload jsonb) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
 head_ campus_record_imports%ROWTYPE; r jsonb; w campus_record_rows%ROWTYPE; ids bigint[]; rid bigint;
 cur record;  -- the student's record as it is now (campus_student_records)
 con record;  -- the student's contact detail as it is now (campus_contacts)
 act campus_student_activities%ROWTYPE;
 is_auto boolean := coalesce((payload->>'automatic')::boolean,false);
 actor_login text := coalesce(payload->>'operator','system'); who_id bigint := (payload->>'account_id')::bigint;
 data_day date; new_batch uuid; n_applied integer := 0; n_skipped integer := 0; n_stale integer := 0; write_act text;
 old_val text; old_attrs jsonb;   -- what was there before this row: set by each branch, never read from an unassigned record
BEGIN
 SELECT * INTO head_ FROM campus_record_imports WHERE id=import FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION '资料导入记录不存在'; END IF;
 IF is_auto THEN
   IF NOT head_.automatic OR (who_id IS NOT NULL AND head_.created_by IS DISTINCT FROM who_id) THEN
     RAISE EXCEPTION '只有自动生成的变更清单可以自动处理'; END IF;
 ELSIF ssap_admin() IS NOT TRUE THEN RAISE EXCEPTION '需要管理员确认'; END IF;
 data_day := head_.data_date;
 -- The unattended run holds no session, and row-level security hides the list from it: it names no rows
 -- and this function, which runs as the owner, takes every row of the list. An administrator names rows.
 IF is_auto AND jsonb_typeof(payload->'rows') IS DISTINCT FROM 'array' THEN
   SELECT array_agg(id ORDER BY id) INTO ids FROM campus_record_rows WHERE import_id=import;
 ELSE
   SELECT array_agg((value->>'id')::bigint ORDER BY ordinality) INTO ids
     FROM jsonb_array_elements(payload->'rows') WITH ORDINALITY AS named;
 END IF;
 FOR rid IN SELECT unnest(coalesce(ids, ARRAY[]::bigint[])) LOOP
  SELECT * INTO w FROM campus_record_rows WHERE id=rid AND import_id=import FOR UPDATE;
  IF NOT FOUND OR w.person_id IS NULL OR w.state NOT IN ('new','same','update','conflict')
     OR is_auto AND w.state='conflict' THEN
   n_skipped := n_skipped + 1; CONTINUE;
  END IF;
  write_act := NULL;
  IF w.field='contact' THEN
   SELECT * INTO con FROM campus_contacts WHERE person_id=w.person_id AND channel=w.item FOR UPDATE;
   IF FOUND AND con.value=w.value THEN write_act := NULL;
   ELSIF FOUND AND NOT (data_day>con.source_date OR con.source<>'student' AND data_day>=con.source_date) THEN
    UPDATE campus_record_rows SET state='stale',message='已有更晚登记的联系方式，这份资料没有覆盖' WHERE id=w.id;
    n_stale := n_stale + 1; CONTINUE;
   ELSE
    write_act := CASE WHEN FOUND THEN 'update' ELSE 'insert' END;
    old_val := con.value; old_attrs := NULL;
    INSERT INTO campus_contacts(person_id,channel,value,source,source_date,import_id,updated_at)
     VALUES (w.person_id,w.item,w.value,'roster',data_day,import,now())
     ON CONFLICT (person_id,channel) DO UPDATE SET value=excluded.value,source='roster',source_date=excluded.source_date,
      import_id=excluded.import_id,updated_at=now();
    UPDATE accounts SET info=info||jsonb_build_object(w.item,w.value) WHERE id=w.person_id AND w.item IN ('phone','email');
   END IF;
  ELSIF w.field='activities' THEN
   -- A time-sensitive fact (考场, 重修安排…): one row per student, kind, title and start, archived after the event.
   SELECT * INTO act FROM campus_student_activities WHERE person_id=w.person_id AND kind=coalesce(w.attrs->>'类别','其他')
    AND title=w.item AND event_at IS NOT DISTINCT FROM nullif(w.attrs->>'_start','')::timestamptz FOR UPDATE;
   IF FOUND AND act.detail=(w.attrs-'_start'-'_end') AND act.state='published' THEN write_act := NULL;
   ELSE
    write_act := CASE WHEN FOUND THEN 'update' ELSE 'insert' END;
    old_val := act.title; old_attrs := act.detail;
    INSERT INTO campus_student_activities(person_id,kind,title,detail,event_at,event_end,source)
     VALUES (w.person_id,coalesce(w.attrs->>'类别','其他'),w.item,w.attrs-'_start'-'_end',
             nullif(w.attrs->>'_start','')::timestamptz,nullif(w.attrs->>'_end','')::timestamptz,
             jsonb_build_object('import_id',import,'row_id',w.id,'evidence',w.evidence,'locator',w.locator))
     ON CONFLICT (person_id,kind,title,event_at) DO UPDATE SET detail=EXCLUDED.detail,event_end=EXCLUDED.event_end,
      source=EXCLUDED.source,state='published',archived_on=NULL;
   END IF;
  ELSE
   SELECT * INTO cur FROM campus_student_records WHERE person_id=w.person_id AND field=w.field AND term=w.term AND item=w.item FOR UPDATE;
   IF FOUND AND cur.value=w.value AND cur.attrs=w.attrs THEN write_act := NULL;
   ELSIF FOUND AND w.state<>'conflict' AND cur.data_date IS NOT NULL AND data_day<cur.data_date THEN
    UPDATE campus_record_rows SET state='stale',message='已有更晚的记录（' || cur.data_date || '），这份资料没有覆盖' WHERE id=w.id;
    n_stale := n_stale + 1; CONTINUE;
   ELSE
    write_act := CASE WHEN FOUND THEN 'update' ELSE 'insert' END;
    old_val := cur.value; old_attrs := cur.attrs;
    IF new_batch IS NULL THEN
     new_batch := gen_random_uuid();
     INSERT INTO campus_profile_batches(id,source,operator_login) VALUES (new_batch,left(head_.filename,200),actor_login);
     UPDATE campus_record_imports SET batch=new_batch WHERE id=import;
    END IF;
    INSERT INTO campus_student_records(person_id,term,field,item,value,batch,attrs,data_date,import_id)
     VALUES (w.person_id,w.term,w.field,w.item,w.value,new_batch,w.attrs,CASE WHEN FOUND THEN greatest(data_day,cur.data_date) ELSE data_day END,import)
     ON CONFLICT (person_id,field,term,item) DO UPDATE SET value=excluded.value,batch=excluded.batch,attrs=excluded.attrs,
      data_date=excluded.data_date,import_id=excluded.import_id;
   END IF;
  END IF;
  IF write_act IS NOT NULL THEN
   INSERT INTO campus_record_changes(person_id,field,term,item,action,old_value,new_value,old_attrs,new_attrs,import_id,
                                     data_date,changed_by)
    VALUES (w.person_id,w.field,w.term,w.item,write_act,
            old_val, w.value, old_attrs, CASE WHEN w.field='contact' THEN NULL ELSE w.attrs END,
            import,data_day,head_.created_by);
   IF new_batch IS NOT NULL THEN
    INSERT INTO campus_profile_changes(batch,person_id,fields) VALUES (new_batch,w.person_id,ARRAY[w.field])
     ON CONFLICT (batch,person_id) DO UPDATE SET fields=(SELECT array_agg(DISTINCT f) FROM unnest(campus_profile_changes.fields||EXCLUDED.fields) f);
   END IF;
  END IF;
  INSERT INTO campus_record_evidence(person_id,field,term,item,import_id,row_id,locator,evidence)
   VALUES (w.person_id,w.field,w.term,w.item,import,w.id,w.locator,w.evidence) ON CONFLICT (row_id) DO NOTHING;
  UPDATE campus_record_rows SET state='applied',person_id=w.person_id WHERE id=w.id;
  n_applied := n_applied + 1;
 END LOOP;
  -- The words the information Agent matched paid off: keep them, so the program reads them next time.
  IF n_applied > 0 AND head_.source ? 'header_mapping' AND jsonb_typeof(head_.source->'header_mapping')='object'
     AND head_.source->>'kind' IS NOT NULL THEN
   INSERT INTO campus_record_headers(kind, role, header)
    SELECT head_.source->>'kind', m.key, left(m.value, 80) FROM jsonb_each_text(head_.source->'header_mapping') m
    WHERE coalesce(m.value, '') <> '' AND length(m.key) <= 40
    ON CONFLICT DO NOTHING;
  END IF;
 UPDATE campus_record_imports SET
  status=CASE WHEN EXISTS(SELECT 1 FROM campus_record_rows WHERE import_id=import AND state IN ('new','same','update','conflict'))
              THEN 'pending' ELSE 'applied' END,
  counts=counts || jsonb_build_object('applied',(SELECT count(*) FROM campus_record_rows WHERE import_id=import AND state='applied'),
                                      'stale',(SELECT count(*) FROM campus_record_rows WHERE import_id=import AND state='stale')),
  decided_by=COALESCE((payload->>'account_id')::bigint,decided_by), decided_at=CASE WHEN is_auto THEN decided_at ELSE now() END
 WHERE id=import;
 INSERT INTO campus_audit(action,target,operator) VALUES (CASE WHEN is_auto THEN 'record-import-automatic' ELSE 'record-import-applied' END,
  import::text || ':' || n_applied || '/' || n_skipped || '/' || n_stale, actor_login);
 RETURN jsonb_build_object('applied',n_applied,'skipped',n_skipped,'stale',n_stale,'status',(SELECT status FROM campus_record_imports WHERE id=import));
END $$;
CREATE OR REPLACE FUNCTION ssap_record_headers() RETURNS TABLE(kind text, role text, header text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT kind, role, header FROM campus_record_headers
$$;
REVOKE ALL ON FUNCTION ssap_roster_lookup(text[]),ssap_records_of(bigint[],text[]),ssap_contacts_of(bigint[]),ssap_student_names(bigint[]),
 ssap_record_lists(),ssap_stage_records(jsonb),ssap_apply_records(uuid,jsonb),
 ssap_record_candidates(integer,timestamptz),ssap_record_source(bigint),ssap_record_headers(),
 ssap_record_named(integer,timestamptz,timestamptz),ssap_college_sites(text),ssap_roster_terms(text),
 ssap_roster_find(text,text,text,text,text,integer),ssap_activities_visible(bigint),ssap_activities_expire(date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ssap_roster_lookup(text[]),ssap_records_of(bigint[],text[]),ssap_contacts_of(bigint[]),ssap_student_names(bigint[]),
 ssap_record_lists(),ssap_stage_records(jsonb),ssap_apply_records(uuid,jsonb),
 ssap_record_candidates(integer,timestamptz),ssap_record_source(bigint),ssap_record_headers(),
 ssap_record_named(integer,timestamptz,timestamptz),ssap_college_sites(text),ssap_roster_terms(text),
 ssap_roster_find(text,text,text,text,text,integer),ssap_activities_visible(bigint),ssap_activities_expire(date) TO ssap_app;
GRANT SELECT,INSERT,UPDATE,DELETE ON campus_student_activities TO ssap_app;

-- Batch read for the local analytics engine. The department is taken exclusively
-- from the signed session. No model-generated SQL runs under this role.
CREATE OR REPLACE FUNCTION ssap_college_roster()
RETURNS TABLE(person_id bigint,login text,name text,info jsonb,details jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 WITH actor AS MATERIALIZED (SELECT ssap_principal() p)
 SELECT a.id,a.login,a.name,a.info,coalesce(r.details,'{}'::jsonb)
 FROM actor JOIN campus_access c ON c.department=nullif(p->>'department','')
 JOIN accounts a ON a.id=c.account_id AND a.role='student' AND a.active
 LEFT JOIN campus_roster_profiles r ON r.person_id=a.id
 WHERE p->>'role'='teacher'
$$;
REVOKE ALL ON FUNCTION ssap_college_roster() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ssap_college_roster() TO ssap_app;
DO $$
BEGIN
    -- A roster change list (2026-12-22): its rows say what would change in a student's 年级/专业/班级.
    -- Shown like record rows, applied to the accounts (campus_records.roster_from_material), never written
    -- to the growth records. Runs after the activities widening above, so both stay allowed.
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='campus_record_rows'::regclass
               AND conname='campus_record_rows_field_check' AND strpos(pg_get_constraintdef(oid),'roster')=0) THEN
        ALTER TABLE campus_record_rows DROP CONSTRAINT campus_record_rows_field_check;
        ALTER TABLE campus_record_rows ADD CONSTRAINT campus_record_rows_field_check
            CHECK (field = ANY (ARRAY['credits','courses','grades','awards','discipline','competitions','research',
                                        'student_work','practice','hardship','funding','disbursement','contact','activities','roster']));
    END IF;
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='campus_record_imports'::regclass
               AND conname='campus_record_imports_kind_check' AND strpos(pg_get_constraintdef(oid),'roster')=0) THEN
        ALTER TABLE campus_record_imports DROP CONSTRAINT campus_record_imports_kind_check;
        ALTER TABLE campus_record_imports ADD CONSTRAINT campus_record_imports_kind_check
            CHECK (kind IN ('workbook','document','roster'));
    END IF;
END $$;

-- Write the confirmed rows of a roster change list (campus_records.stage_roster) into the accounts:
-- one row is one field of one student (年级, 专业, 班级). An administrator confirms; the unattended run
-- never calls this (a 班级 change is a person's decision). Runs as the owner like ssap_roster_import:
-- accounts and campus_profile_changes are the administrator's to write. The old value is kept in the
-- row (old_value) and in campus_profile_changes (one line per student, the fields it changed).
CREATE OR REPLACE FUNCTION ssap_roster_apply(import uuid, ids bigint[]) RETURNS integer LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
 head_ campus_record_imports%ROWTYPE; w campus_record_rows%ROWTYPE; key_ text; n integer := 0; new_batch uuid;
 done bigint[] := ARRAY[]::bigint[];
BEGIN
 IF ssap_admin() IS NOT TRUE THEN RAISE EXCEPTION '需要管理员确认'; END IF;
 SELECT * INTO head_ FROM campus_record_imports WHERE id=import FOR UPDATE;
 IF NOT FOUND OR head_.kind<>'roster' THEN RAISE EXCEPTION '不是名册变更清单'; END IF;
 SELECT id INTO new_batch FROM campus_profile_batches WHERE source='roster:'||import::text LIMIT 1;
 IF new_batch IS NULL THEN
   new_batch := gen_random_uuid();
   INSERT INTO campus_profile_batches(id, source, operator_login) VALUES (new_batch, 'roster:'||import::text, coalesce(ssap_principal()->>'login','roster'));
 END IF;
 FOR w IN SELECT * FROM campus_record_rows WHERE import_id=import AND id = ANY(coalesce(ids, ARRAY[]::bigint[]))
           AND field='roster' AND state IN ('new','update','conflict') ORDER BY id LOOP
  key_ := CASE w.item WHEN '年级' THEN 'grade' WHEN '专业' THEN 'major' WHEN '班级' THEN 'class_name' ELSE w.attrs->>'key' END;
  IF key_ IS NULL OR key_ NOT IN ('grade','major','class_name') OR w.person_id IS NULL THEN CONTINUE; END IF;
  UPDATE accounts SET info = info || jsonb_build_object(key_, w.value) WHERE id=w.person_id AND role='student';
  INSERT INTO campus_profile_changes(batch, person_id, fields) VALUES (new_batch, w.person_id, ARRAY[key_])
   ON CONFLICT (batch, person_id) DO UPDATE SET fields=(SELECT array_agg(DISTINCT f) FROM unnest(campus_profile_changes.fields||EXCLUDED.fields) f);
  UPDATE campus_record_rows SET state='applied', old_value=coalesce(w.old_value,'') WHERE id=w.id;
  done := done || w.person_id; n := n + 1;
 END LOOP;
 UPDATE campus_record_imports SET status='applied', decided_by=ssap_uid(), decided_at=now(),
        counts=counts || jsonb_build_object('applied', coalesce((counts->>'applied')::int,0) + n)
  WHERE id=import;
 INSERT INTO campus_audit(action, target, operator) VALUES ('roster-apply', import::text || ':' || n, coalesce(ssap_principal()->>'login','roster'));
 RETURN n;
END $$;
GRANT EXECUTE ON FUNCTION ssap_roster_apply(uuid,bigint[]) TO ssap_app;
REVOKE ALL ON FUNCTION ssap_roster_apply(uuid,bigint[]) FROM PUBLIC;

-- The account fields of given students (年级, 专业, 班级 in ``info``) for the unattended record intake,
-- which holds no session and would otherwise see no row of ``accounts`` (row-level security). Used by
-- campus_records.stage_roster to compare a roster table with what the accounts say.
CREATE OR REPLACE FUNCTION ssap_roster_account_info(ids bigint[]) RETURNS TABLE(person_id bigint, info jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT id, info FROM accounts WHERE id = ANY(ids) AND role='student'
$$;
GRANT EXECUTE ON FUNCTION ssap_roster_account_info(bigint[]) TO ssap_app;
REVOKE ALL ON FUNCTION ssap_roster_account_info(bigint[]) FROM PUBLIC;
