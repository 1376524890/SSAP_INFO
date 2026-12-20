-- Include one student's activity records (exam participation and other dated facts) in the cached
-- portrait input, beside the growth records. Class/college scoped activities have no person_id and are
-- deliberately not attributed to an individual's portrait.
CREATE OR REPLACE FUNCTION ssap_portrait_input(who bigint, ticket uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT jsonb_build_object('name',a.name,'info',jsonb_build_object('grade',a.info->>'grade','major',a.info->>'major'),
   'records',coalesce((SELECT jsonb_agg(jsonb_build_array(r.term,r.field,r.item,r.value,r.attrs,b.source,b.id)
                            ORDER BY r.term,r.field,r.item)
      FROM campus_student_records r JOIN campus_profile_batches b ON b.id=r.batch
      WHERE r.person_id=who AND r.field IN ('credits','grades','courses','competitions','research','awards','student_work','practice')),
      '[]'::jsonb),
   'activities',coalesce((SELECT jsonb_agg(jsonb_build_array(a.kind,a.title,a.detail,a.event_at,a.event_end)
                            ORDER BY a.event_at NULLS LAST,a.id)
      FROM campus_student_activities a WHERE a.person_id=who AND a.state='published'),'[]'::jsonb))
 FROM campus_student_data_state s JOIN accounts a ON a.id=s.person_id
 WHERE ssap_claim('portrait-worker')='refresh' AND s.person_id=who AND s.lease=ticket
   AND s.lease_until>statement_timestamp() AND a.active AND a.role='student'
$$;
REVOKE ALL ON FUNCTION ssap_portrait_input(bigint,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ssap_portrait_input(bigint,uuid) TO ssap_app;
