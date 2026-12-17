"""Disposable Compose process test. Never uses the project's .env or persistent volumes."""
from __future__ import annotations
import json, os, secrets, subprocess, sys, time, uuid
from pathlib import Path

ROOT = Path.cwd().resolve()
TAG = uuid.uuid4().hex[:12]
PROJECT = 'eop-phase3b-' + TAG
EVIDENCE = ROOT / '.eop-verification' / PROJECT
CHECKS = []
ENV = {k:v for k,v in os.environ.items() if not k.upper().startswith(('COMPOSE_', 'ELECTION_', 'POSTGRES_', 'REDIS_', 'OTEL_', 'EOP_', 'DASHBOARD_', 'JWT_', 'DATABASE_', 'BALLOT_', 'MIGRATION_')) and k.upper() != 'APPLY_RUNTIME_PRIVILEGES'}
# All secrets are independent, disposable and never printed.
ENV.update(POSTGRES_BOOTSTRAP_USER='eop_test_admin', POSTGRES_BOOTSTRAP_PASSWORD=secrets.token_hex(32), JWT_SECRET_KEY=secrets.token_hex(32), APPLY_RUNTIME_PRIVILEGES='YES')
for role in ('API','BALLOT','WORKER','MIGRATOR','DASHBOARD','DISPATCHER'):
    ENV[f'ELECTION_{role}_DB_USER']='eop_test_'+role.lower()
    ENV[f'ELECTION_{role}_DB_PASSWORD']=secrets.token_hex(32)
for role in ('DISPATCHER','WORKER','HEALTHCHECK','RATE_LIMIT'):
    ENV[f'REDIS_{role}_PASSWORD']=secrets.token_hex(32)
ENV['OTEL_TRACE_RATIO']='0.0'
SECRETS = [v for k,v in ENV.items() if ('PASSWORD' in k or k=='JWT_SECRET_KEY') and v]

def redact(s):
    for secret in SECRETS: s=s.replace(secret,'[REDACTED]')
    return s

def run(args, *, input=None, timeout=180, check=True):
    r=subprocess.run(args, cwd=ROOT, env=ENV, input=input, text=True, capture_output=True, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError(f'Command failed ({r.returncode}): '+redact((r.stdout+'\n'+r.stderr)[-4000:]))
    return r.stdout.strip()

def passed(name):
    CHECKS.append(name); print('PASS:',name,flush=True)

def until(fn, description, timeout=90):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if fn(): return
        time.sleep(1)
    raise RuntimeError('Timeout: '+description)

def main():
    if not (ROOT/'.git').exists() or not (ROOT/'app/dispatcher.py').is_file():
        raise RuntimeError('Run from the Phase 3B repository root')
    manifest=ROOT/'.eop-verification/phase3b-install.json'
    if not manifest.is_file(): raise RuntimeError('Phase 3B installation manifest missing')
    if run(['git','check-ignore','.eop-verification/phase3b-test-secret']) == '':
        raise RuntimeError('Verification directory must be ignored')
    EVIDENCE.mkdir(parents=True)
    blank=EVIDENCE/'empty.env'; blank.write_text('',encoding='utf-8')
    cfgfile=EVIDENCE/'compose.json'; acl=EVIDENCE/'users.acl'
    sys.path.insert(0,str(ROOT))
    from app.core.redis_security import render_acl, rate_limit_acl
    acl.write_text(render_acl({'eop_dispatcher':ENV['REDIS_DISPATCHER_PASSWORD'],'eop_worker':ENV['REDIS_WORKER_PASSWORD'],'eop_health':ENV['REDIS_HEALTHCHECK_PASSWORD']})+rate_limit_acl(ENV['REDIS_RATE_LIMIT_PASSWORD']),encoding='utf-8',newline='\n')
    base=['docker','compose','--project-directory',str(ROOT),'--env-file',str(blank),'-p',PROJECT]
    cfg=json.loads(run(base+['-f',str(ROOT/'docker-compose.yml'),'--profile','migration','config','--format','json']))
    names=('postgres','redis','api','dispatcher','worker','migration')
    services={name:cfg['services'][name] for name in names}
    image=PROJECT+':local'
    for name,s in services.items():
        s.pop('container_name',None); s.pop('ports',None); s.pop('profiles',None)
        s['restart']='no'
        if name in ('api','dispatcher','worker','migration'):
            s['image']=image
            if name!='api': s.pop('build',None)
            if s.get('volumes'): raise RuntimeError('Unexpected application mount: '+name)
        if name=='postgres':
            s['volumes']=[v for v in s.get('volumes',[]) if v.get('type')=='bind' and v.get('target')=='/docker-entrypoint-initdb.d']
            if len(s['volumes'])!=1 or Path(s['volumes'][0]['source']).resolve()!=(ROOT/'scripts/postgres/docker-entrypoint').resolve():
                raise RuntimeError('Unexpected bootstrap mount')
            s['tmpfs']=['/var/lib/postgresql/data']
        if name=='redis':
            s['volumes']=[{'type':'bind','source':str(acl),'target':'/etc/redis/eop-users.acl','read_only':True}]
            s['tmpfs']=['/data']
        if 'depends_on' in s and set(s['depends_on'])-set(names): raise RuntimeError('Unexpected external dependency')
    if 'redis' in services['api'].get('depends_on',{}) or 'queue' in services['api'].get('networks',{}):
        raise RuntimeError('API retains Redis dependency')
    if any(k.startswith('REDIS_') and not k.startswith('REDIS_RATE_LIMIT_') for k in services['api'].get('environment',{})): raise RuntimeError('API has queue Redis credentials')
    # No explicit network names, host IP bindings, external networks or named volumes.
    networks={n:{'internal':bool(d.get('internal',False))} for n,d in cfg.get('networks',{}).items() if any(n in s.get('networks',{}) for s in services.values())}
    cfgfile.write_text(json.dumps({'services':services,'networks':networks},indent=2),encoding='utf-8')
    compose=base+['-f',str(cfgfile)]
    def dc(*args,**kwargs): return run(compose+list(args),**kwargs)
    def sql(statement):
        return dc('exec','-T','postgres','psql','-X','-qAt','-v','ON_ERROR_STOP=1','-U',ENV['POSTGRES_BOOTSTRAP_USER'],'-d','election_db',input=statement)
    def cid(name):
        out=dc('ps','-q',name)
        if not out or '\n' in out: raise RuntimeError('Expected one active container: '+name)
        label=run(['docker','inspect','--format','{{index .Config.Labels "com.docker.compose.project"}}',out])
        if label!=PROJECT: raise RuntimeError('Container outside disposable project')
        return out
    def status(vote):
        return sql(f"SELECT status FROM outbox_events WHERE aggregate_id='{uuid.UUID(vote)}';")
    def seed(n):
        ids={k:str(uuid.uuid4()) for k in ('user','voter','district','candidate','booth','election')}
        q=ids
        sql(f"""BEGIN;
INSERT INTO constituencies(id,name,region) VALUES ('{q['district']}','Synthetic-{n}','Test');
INSERT INTO users(id,username,role,is_active,constituency_id) VALUES ('{q['user']}','synthetic-{n}','Voter',true,'{q['district']}');
INSERT INTO voters(id,national_id,full_name,dob,constituency_id,user_id,status) VALUES ('{q['voter']}','synthetic-{n}','Synthetic','1990-01-01','{q['district']}','{q['user']}','active');
INSERT INTO candidates(id,national_id,full_name,party,constituency_id) VALUES ('{q['candidate']}','candidate-{n}','Synthetic','Synthetic','{q['district']}');
INSERT INTO polling_booths(id,booth_code,location,capacity,constituency_id,status) VALUES ('{q['booth']}','SYN-{n}','Synthetic',100,'{q['district']}','OPEN');
INSERT INTO elections(id,name,status) VALUES ('{q['election']}','Synthetic-{n}','OPEN');
INSERT INTO election_candidates(election_id,candidate_id,constituency_id,status) VALUES ('{q['election']}','{q['candidate']}','{q['district']}','REGISTERED');
COMMIT;""")
        return ids
    def vote(ids):
        code='''import json,sys,urllib.request,uuid
from app.core.security import create_access_token
q=json.loads(sys.argv[1]); token=create_access_token({'sub':q['user']})
payload={k+'_id':q[k] for k in ('voter','candidate','booth','election')};payload['idempotency_key']=uuid.uuid4().hex
req=urllib.request.Request('http://localhost:8000/vote/cast',data=json.dumps(payload).encode(),headers={'Content-Type':'application/json','Authorization':'Bearer '+token})
with urllib.request.urlopen(req,timeout=15) as r:
    x=json.load(r); assert r.status==200 and x['status']=='COMMITTED' and not x['replayed']; print(x['transaction_id'])
'''
        v=str(uuid.UUID(dc('exec','-T','api','python','-c',code,json.dumps(ids))))
        assert sql(f"SELECT count(*) FROM voting_records WHERE id='{v}' AND status='COMMITTED';")=='1'
        assert sql(f"SELECT count(*) FROM ballot_selections WHERE voting_record_id='{v}';")=='1'
        assert sql(f"SELECT count(*) FROM outbox_events WHERE aggregate_id='{v}';")=='1'
        return v
    locker=None
    try:
        dc('config','--quiet'); print('Building isolated application image...',flush=True)
        dc('build','api',timeout=1200)
        dc('up','-d','--wait','--wait-timeout','120','postgres',timeout=150)
        until(lambda:dc('exec','-T','postgres','sh','-c','pg_isready -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1 && echo ready || true')=='ready','PostgreSQL TCP ready after bootstrap',60)
        dc('run','--rm','--no-deps','migration',timeout=240)
        assert sql('SELECT version_num FROM alembic_version;')in ('d4e07f6a8b32', 'e5f08a7b9c43', 'f6a07b8c9d54', 'a7b04d9c8e65', 'b8c05e9d1f72', 'c9d06f1e2a83', 'd0e09a2f3b94', 'e1f10b3c4d85')
        passed('Fresh database migrated to supported M04/M08/M07/auth-security schema with runtime grants')
        # Redis has never started. Real Gunicorn/FastAPI starts and commits a synthetic vote.
        dc('up','-d','--wait','--wait-timeout','120','api',timeout=150)
        assert not dc('ps','-q','redis')
        first=vote(seed(1)); assert status(first)=='PENDING'
        passed('Real API starts and commits vote, selection and outbox while Redis absent')
        dc('stop','api'); assert not dc('ps','-q','api')
        dc('up','-d','--wait','--wait-timeout','120','redis','dispatcher','worker',timeout=150)
        until(lambda:status(first)=='PROCESSED','first outbox acknowledgment')
        passed('Dispatcher and real ARQ worker process committed event with API stopped')
        dc('up','-d','--wait','--wait-timeout','120','api',timeout=150)
        dc('stop','redis')
        second=vote(seed(2)); assert status(second) in ('PENDING','RETRY','PROCESSING')
        passed('Running API accepts another atomic vote during Redis outage')
        dc('up','-d','--wait','--wait-timeout','120','redis',timeout=150)
        dc('up','-d','--wait','--wait-timeout','120','dispatcher','worker',timeout=150)
        until(lambda:status(second)=='PROCESSED','outage recovery')
        passed('Redis restart drains durable backlog without a duplicate vote')
        # Force an actual dispatcher cycle to block at reconciliation. The real
        # process receives SIGTERM while it is waiting on PostgreSQL.
        dispatcher_id=cid('dispatcher')
        locker=subprocess.Popen(compose+['exec','-T','-e','PGAPPNAME=eop_phase3b_locker','postgres','psql','-X','-qAt','-v','ON_ERROR_STOP=1','-U',ENV['POSTGRES_BOOTSTRAP_USER'],'-d','election_db','-c','BEGIN; LOCK TABLE outbox_events IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(30); COMMIT;'],cwd=ROOT,env=ENV,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        until(lambda:sql("SELECT count(*) FROM pg_stat_activity WHERE usename='eop_test_dispatcher' AND wait_event_type='Lock' AND query LIKE '%outbox_events%';") not in ('','0'),'dispatcher blocked in active DB cycle',15)
        start=time.monotonic()
        run(['docker','kill','--signal=TERM',dispatcher_id],timeout=5)
        exit_code=run(['docker','wait',dispatcher_id],timeout=10)
        elapsed=time.monotonic()-start
        assert exit_code=='0' and elapsed<=10, f'Dispatcher shutdown: exit={exit_code}, seconds={elapsed:.2f}'
        passed(f'Real SIGTERM during blocked active cycle: exit 0 in {elapsed:.2f}s')
        sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name='eop_phase3b_locker';")
        locker.wait(timeout=10); locker=None
        third=vote(seed(3)); assert status(third)=='PENDING'
        dc('up','-d','--wait','--wait-timeout','120','dispatcher',timeout=150)
        until(lambda:status(third)=='PROCESSED','post-SIGTERM recovery')
        assert sql("SELECT count(*) FROM voting_records;")=='3'
        assert sql("SELECT count(*) FROM ballot_selections;")=='3'
        assert sql("SELECT count(*) FROM outbox_events WHERE status='PROCESSED';")=='3'
        assert sql("SELECT count(*) FROM outbox_events;")=='3'
        passed('Dispatcher restarts; exactly three committed votes, selections and acknowledged events')
        (EVIDENCE/'result.json').write_text(json.dumps({'status':'PASS','project':PROJECT,'checks':CHECKS,'sigterm_seconds':round(elapsed,3),'scope':'disposable synthetic Compose; SIGTERM during blocked reconciliation, not injected mid-enqueue'},indent=2)+'\n',encoding='utf-8')
        print('PHASE 3B PROCESS VERIFICATION PASSED:',EVIDENCE/'result.json',flush=True)
    finally:
        if locker is not None:
            try: sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name='eop_phase3b_locker';")
            except Exception: pass
            locker.terminate()
        try:
            # Exact unique project only. No named volumes, no persistent services.
            dc('down','--remove-orphans',timeout=120)
        except Exception:
            print('CLEANUP FAILED: inspect only disposable project '+PROJECT,flush=True)
            raise
        finally:
            cfgfile.unlink(missing_ok=True); acl.unlink(missing_ok=True); blank.unlink(missing_ok=True)

if __name__=='__main__':
    try: main()
    except Exception as exc:
        print('VERIFICATION STOPPED:',redact(str(exc)),file=sys.stderr)
        sys.exit(1)
