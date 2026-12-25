-- Teacher manual editing of a college's student growth records (2026-12-25, the owner's rule):
-- a teacher of the college may add, correct or delete a record of a student of the college directly.
-- Every write is kept in campus_record_changes (import_id NULL, changed_by the teacher) and the
-- portrait trigger on campus_student_records invalidates the cached portrait as for any write.
ALTER TABLE campus_record_changes ALTER COLUMN import_id DROP NOT NULL;
ALTER TABLE campus_record_changes ALTER COLUMN new_value DROP NOT NULL;
ALTER TABLE campus_record_changes ADD COLUMN IF NOT EXISTS old_field text;
ALTER TABLE campus_record_changes ADD COLUMN IF NOT EXISTS old_term text;
ALTER TABLE campus_record_changes ADD COLUMN IF NOT EXISTS old_item text;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='campus_record_changes'::regclass
               AND conname='campus_record_changes_action_check'
               AND strpos(pg_get_constraintdef(oid),'delete')=0) THEN
        ALTER TABLE campus_record_changes DROP CONSTRAINT campus_record_changes_action_check;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='campus_record_changes'::regclass
                   AND conname='campus_record_changes_action_check') THEN
        ALTER TABLE campus_record_changes ADD CONSTRAINT campus_record_changes_action_check
            CHECK (action IN ('insert','update','delete'));
    END IF;
END $$;

-- The single write path for manual edits. A teacher may only write between records of a student of
-- the teacher's own college (a grant for another college is read-only); an administrator may write
-- any active student. Everything is validated here, as the owner, because the caller's role holds
-- no write policy on campus_student_records.
CREATE OR REPLACE FUNCTION ssap_teacher_record_edit(payload jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  actor jsonb := ssap_principal();
  act text := coalesce(payload->>'action','');
  is_admin boolean := ssap_admin();
  who_id bigint;
  target_dep text;
  dep text := coalesce(actor->>'department','');
  f text; t text; i text; v text; a jsonb;
  of_ text; ot text; oi text;
  cur record;
  batch_ uuid;
  day date := (statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date;
BEGIN
  IF actor IS NULL OR ssap_uid() IS NULL THEN
    RAISE EXCEPTION '请重新登录' USING ERRCODE='42501';
  END IF;
  IF act NOT IN ('insert','update','delete') THEN
    RAISE EXCEPTION '操作类型无效' USING ERRCODE='22023';
  END IF;
  IF NOT is_admin AND (actor->>'role' <> 'teacher' OR dep = '') THEN
    RAISE EXCEPTION '只有所属学院的教师可以编辑学生成长档案' USING ERRCODE='42501';
  END IF;
  SELECT a.id,coalesce(c.department,'') INTO who_id,target_dep
    FROM accounts a LEFT JOIN campus_access c ON c.account_id=a.id
    WHERE a.login=coalesce(payload->>'login','') AND a.role='student';
  IF NOT FOUND OR who_id IS NULL THEN
    RAISE EXCEPTION '学生账号不存在' USING ERRCODE='P0002';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM accounts WHERE id=who_id AND active) THEN
    RAISE EXCEPTION '学生账号已停用' USING ERRCODE='42501';
  END IF;
  IF NOT is_admin AND target_dep <> dep THEN
    RAISE EXCEPTION '只能编辑本学院学生的成长档案' USING ERRCODE='42501';
  END IF;

  f := btrim(coalesce(payload->>'field',''));
  t := btrim(coalesce(payload->>'term',''));
  i := btrim(coalesce(payload->>'item',''));
  IF act <> 'delete' THEN
    v := btrim(coalesce(payload->>'value',''));
    a := coalesce(payload->'attrs','{}'::jsonb);
    IF jsonb_typeof(a) <> 'object' THEN
      RAISE EXCEPTION '属性应为键值对象' USING ERRCODE='22023';
    END IF;
    IF f NOT IN ('credits','courses','grades','awards','discipline','competitions','research',
                 'student_work','practice','hardship','funding','disbursement') THEN
      RAISE EXCEPTION '记录类别不在可编辑范围内' USING ERRCODE='22023';
    END IF;
    IF t !~ '^[0-9]{4}-[12]$' THEN
      RAISE EXCEPTION '学期应为 YYYY-1 或 YYYY-2' USING ERRCODE='22023';
    END IF;
    IF i = '' OR char_length(i) > 500 THEN
      RAISE EXCEPTION '请填写项目名称（不超过 500 字）' USING ERRCODE='22023';
    END IF;
    IF char_length(v) > 1000 THEN
      RAISE EXCEPTION '结果不超过 1000 字' USING ERRCODE='22023';
    END IF;
    IF (SELECT count(*) FROM jsonb_each_text(a)) > 30 THEN
      RAISE EXCEPTION '属性最多 30 项' USING ERRCODE='22023';
    END IF;
    IF EXISTS (SELECT 1 FROM jsonb_each_text(a) e
               WHERE btrim(e.key) = '' OR char_length(e.key) > 40 OR char_length(e.value) > 500) THEN
      RAISE EXCEPTION '属性名称不能为空且不超过 40 字、取值不超过 500 字' USING ERRCODE='22023';
    END IF;
  ELSE
    IF f = '' OR t = '' OR i = '' THEN
      RAISE EXCEPTION '缺少要删除的记录标识' USING ERRCODE='22023';
    END IF;
  END IF;

  IF act = 'insert' THEN
    IF EXISTS (SELECT 1 FROM campus_student_records WHERE person_id=who_id AND field=f AND term=t AND item=i) THEN
      RAISE EXCEPTION '该学生已有相同学期、类别和项目的记录' USING ERRCODE='23505';
    END IF;
    batch_ := gen_random_uuid();
    INSERT INTO campus_profile_batches(id,source,operator_login) VALUES (batch_,'教师手动编辑',actor->>'login');
    INSERT INTO campus_student_records(person_id,term,field,item,value,batch,attrs,data_date,import_id)
      VALUES (who_id,t,f,i,v,batch_,a,day,NULL);
    INSERT INTO campus_profile_changes(batch,person_id,fields) VALUES (batch_,who_id,ARRAY[f]);
    INSERT INTO campus_record_changes(person_id,field,term,item,action,old_value,new_value,old_attrs,new_attrs,
        import_id,data_date,changed_by)
      VALUES (who_id,f,t,i,'insert',NULL,v,NULL,a,NULL,day,ssap_uid());
    INSERT INTO campus_audit(action,target,operator) VALUES ('record-edit-insert',
      who_id||':'||f||':'||t||':'||left(i,120),actor->>'login');
    RETURN jsonb_build_object('changed',true,'action','insert','person_id',who_id);
  ELSIF act = 'update' THEN
    of_ := btrim(coalesce(payload->'original'->>'field',f));
    ot := btrim(coalesce(payload->'original'->>'term',t));
    oi := btrim(coalesce(payload->'original'->>'item',i));
    SELECT * INTO cur FROM campus_student_records
      WHERE person_id=who_id AND field=of_ AND term=ot AND item=oi FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION '记录不存在或已被删除' USING ERRCODE='P0002';
    END IF;
    IF of_ = f AND ot = t AND oi = i THEN
      IF cur.value = v AND cur.attrs = a THEN
        RETURN jsonb_build_object('changed',false,'action','update','person_id',who_id);
      END IF;
    ELSE
      IF EXISTS (SELECT 1 FROM campus_student_records WHERE person_id=who_id AND field=f AND term=t AND item=i) THEN
        RAISE EXCEPTION '该学生已有相同学期、类别和项目的记录' USING ERRCODE='23505';
      END IF;
    END IF;
    batch_ := gen_random_uuid();
    INSERT INTO campus_profile_batches(id,source,operator_login) VALUES (batch_,'教师手动编辑',actor->>'login');
    UPDATE campus_student_records SET field=f,term=t,item=i,value=v,attrs=a,batch=batch_,data_date=day
      WHERE person_id=who_id AND field=of_ AND term=ot AND item=oi;
    INSERT INTO campus_profile_changes(batch,person_id,fields) VALUES (batch_,who_id,ARRAY[f]);
    INSERT INTO campus_record_changes(person_id,field,term,item,action,old_value,new_value,old_attrs,new_attrs,
        import_id,data_date,changed_by,old_field,old_term,old_item)
      VALUES (who_id,f,t,i,'update',cur.value,v,cur.attrs,a,NULL,day,ssap_uid(),
              CASE WHEN of_<>f OR ot<>t OR oi<>i THEN of_ END,
              CASE WHEN of_<>f OR ot<>t OR oi<>i THEN ot END,
              CASE WHEN of_<>f OR ot<>t OR oi<>i THEN oi END);
    INSERT INTO campus_audit(action,target,operator) VALUES ('record-edit-update',
      who_id||':'||f||':'||t||':'||left(i,120),actor->>'login');
    RETURN jsonb_build_object('changed',true,'action','update','person_id',who_id);
  ELSE
    SELECT * INTO cur FROM campus_student_records
      WHERE person_id=who_id AND field=f AND term=t AND item=i FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION '记录不存在或已被删除' USING ERRCODE='P0002';
    END IF;
    DELETE FROM campus_student_records WHERE person_id=who_id AND field=f AND term=t AND item=i;
    INSERT INTO campus_record_changes(person_id,field,term,item,action,old_value,new_value,old_attrs,new_attrs,
        import_id,data_date,changed_by)
      VALUES (who_id,f,t,i,'delete',cur.value,NULL,cur.attrs,NULL,NULL,day,ssap_uid());
    INSERT INTO campus_audit(action,target,operator) VALUES ('record-edit-delete',
      who_id||':'||f||':'||t||':'||left(i,120),actor->>'login');
    RETURN jsonb_build_object('changed',true,'action','delete','person_id',who_id);
  END IF;
END $$;
REVOKE ALL ON FUNCTION ssap_teacher_record_edit(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ssap_teacher_record_edit(jsonb) TO ssap_app;

-- Change history of one student for the teacher-side editor (and anyone else who may read the
-- student's records already). Imported changes keep their source file name; manual edits say so.
CREATE OR REPLACE FUNCTION ssap_record_history(person bigint) RETURNS TABLE(
    id bigint,field text,term text,item text,action text,old_value text,new_value text,
    old_attrs jsonb,new_attrs jsonb,old_field text,old_term text,old_item text,
    data_date date,changed_at timestamptz,source text,changed_by_login text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT c.id,c.field,c.term,c.item,c.action,c.old_value,c.new_value,c.old_attrs,c.new_attrs,
        c.old_field,c.old_term,c.old_item,c.data_date,c.changed_at,
        coalesce(i.filename,'教师手动编辑') AS source,
        coalesce(a.login,'') AS changed_by_login
 FROM campus_record_changes c
 LEFT JOIN campus_record_imports i ON i.id=c.import_id
 LEFT JOIN accounts a ON a.id=c.changed_by
 WHERE c.person_id=person
   AND (ssap_admin() OR person=ssap_uid()
        OR (SELECT ssap_principal()->>'role'='teacher'
            AND EXISTS (SELECT 1 FROM ssap_students(NULL,NULL) s WHERE s.person_id=person AND s.field='roster')))
 ORDER BY c.id DESC LIMIT 200
$$;
REVOKE ALL ON FUNCTION ssap_record_history(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ssap_record_history(bigint) TO ssap_app;
