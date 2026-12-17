"""M09: runtime append-only audit boundary, preserving M06 hash formats."""
from alembic import op
import sqlalchemy as sa

revision='d0e09a2f3b94'
down_revision='c9d06f1e2a83'
branch_labels=None
depends_on=None

EVENTS = ('ADMIN_BOOTSTRAPPED','USER_CREATED','USER_UPDATED','USER_PASSWORD_RESET','USER_PASSWORD_CHANGED',
          'AUTH_LOGIN_SUCCEEDED','AUTH_LOGIN_FAILED','AUTH_ACCOUNT_LOCKED','AUTH_REFRESH_REUSE','AUTH_LOGOUT','AUTH_LOGOUT_ALL',
          'VOTER_REGISTERED','VOTER_IDENTITY_ATTESTED','VOTER_ACTIVATION_EXPIRED','VOTER_ACTIVATION_APPROVED',
          'VOTER_ACCOUNT_ACTIVATED','VOTER_STATUS_CHANGED','CANDIDATE_REGISTERED','BOOTH_CREATED','BOOTH_STATUS_CHANGED',
          'CONSTITUENCY_CREATED','ELECTION_CREATED','ELECTION_DRAFT','ELECTION_SCHEDULED','ELECTION_OPEN','ELECTION_CLOSED',
          'ELECTION_CERTIFIED','CANDIDACY_REGISTERED','CANDIDACY_WITHDRAWN','OUTBOX_REQUEUED','OUTBOX_REQUEUE_REJECTED')

def upgrade():
    bind=op.get_bind()
    schema=bind.scalar(sa.text('SELECT current_schema()'))
    q=bind.dialect.identifier_preparer.quote_schema(schema)
    allow=','.join("'"+x+"'" for x in EVENTS)
    # Fixed key order, no whitespace, ASCII fields, UTC timestamp identical to Python M06.
    bind.exec_driver_sql(f'''CREATE FUNCTION {q}.eop_audit_append(p_event text,p_actor uuid,p_target uuid,p_outcome text,p_details text)
    RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $audit$
    DECLARE s bigint; prev text; ident uuid; ts timestamptz; iso text; payload text; digest text; d jsonb;
    BEGIN
      IF p_event IS NULL OR NOT (p_event IN ({allow}) OR p_event ~ '^OUTBOX_REQUEUE_BATCH_[0-9]{{1,3}}$') THEN
        RAISE EXCEPTION 'Unsupported audit event' USING ERRCODE='22023';
      END IF;
      IF p_outcome IS NULL OR p_outcome NOT IN ('success','failure') OR p_details IS NULL OR length(p_details)>512 THEN
        RAISE EXCEPTION 'Invalid audit input' USING ERRCODE='22023';
      END IF;
      d := p_details::jsonb;
      IF p_event='ELECTION_CERTIFIED' THEN
        IF jsonb_typeof(d) IS DISTINCT FROM 'object' OR NOT (d ? 'snapshot_sha256' AND d ? 'total_votes') OR
           (d - 'snapshot_sha256' - 'total_votes') <> '{{}}'::jsonb OR
           coalesce(d->>'snapshot_sha256','') !~ '^[0-9a-f]{{64}}$' OR
           jsonb_typeof(d->'total_votes') IS DISTINCT FROM 'number' OR coalesce(d->>'total_votes','') !~ '^[0-9]+$' OR
           p_details <> '{{"snapshot_sha256":"' || (d->>'snapshot_sha256') || '","total_votes":' || (d->>'total_votes') || '}}' THEN
          RAISE EXCEPTION 'Invalid certification audit details' USING ERRCODE='22023';
        END IF;
      ELSIF p_details <> '{{}}' THEN
        RAISE EXCEPTION 'Unsupported audit metadata' USING ERRCODE='22023';
      END IF;
      SELECT next_sequence, latest_hash INTO STRICT s,prev FROM {q}.audit_chain_state WHERE id=1 FOR UPDATE;
      IF s<1 OR (s=1 AND prev IS NOT NULL) OR (s>1 AND coalesce(prev,'') !~ '^[0-9a-f]{{64}}$') THEN
        RAISE EXCEPTION 'Invalid audit chain state';
      END IF;
      ident:=gen_random_uuid(); ts:=clock_timestamp();
      iso:=to_char(ts AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
      payload:='{{"actor_id":'||coalesce(to_json(p_actor::text)::text,'null')||
         ',"created_at":'||to_json(iso)::text||',"details":'||to_json(p_details)::text||
         ',"event_type":'||to_json(p_event)::text||',"hash_version":2,"id":'||to_json(ident::text)::text||
         ',"ip_address":null,"outcome":'||to_json(p_outcome)::text||',"previous_hash":'||coalesce(to_json(prev)::text,'null')||
         ',"sequence_number":'||s::text||',"target_id":'||coalesce(to_json(p_target::text)::text,'null')||'}}';
      digest:=encode(sha256(convert_to(payload,'UTF8')),'hex');
      INSERT INTO {q}.audit_logs(id,event_type,actor_id,target_id,outcome,ip_address,sequence_number,previous_hash,entry_hash,created_at,hash_version,details)
        VALUES(ident,p_event,p_actor,p_target,p_outcome,NULL,s,prev,digest,ts,2,p_details);
      UPDATE {q}.audit_chain_state SET latest_hash=digest,next_sequence=s+1 WHERE id=1;
      RETURN ident;
    END; $audit$''')
    op.execute(sa.text(f'REVOKE ALL ON FUNCTION {q}.eop_audit_append(text,uuid,uuid,text,text) FROM PUBLIC'))
    # Custom-schema migration tests intentionally have no runtime grants.
    if schema=='public':
        op.execute(sa.text('REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON audit_logs, audit_chain_state, audit_checkpoints FROM election_api_role'))
        op.execute(sa.text('GRANT EXECUTE ON FUNCTION public.eop_audit_append(text,uuid,uuid,text,text) TO election_api_role'))

def downgrade():
    # Never reintroduce mutable runtime grants here. Old schema applications need explicit review.
    bind=op.get_bind(); q=bind.dialect.identifier_preparer.quote_schema(bind.scalar(sa.text('SELECT current_schema()')))
    if bind.scalar(sa.text('SELECT count(*) FROM audit_logs WHERE hash_version<>1')):
        raise RuntimeError('Audit downgrade blocked: preserve versioned evidence')
    op.execute(sa.text(f'DROP FUNCTION {q}.eop_audit_append(text,uuid,uuid,text,text)'))
