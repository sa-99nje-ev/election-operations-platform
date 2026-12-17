"""Operator-only checkpoint/export job for the local synthetic demonstration.
No key material or database credentials in API, Redis, or Docker environments.
"""
import argparse
import base64
import getpass
import hashlib
import json
import os
from pathlib import Path
import time
from datetime import timezone
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import psycopg
from psycopg.rows import dict_row
from tools.audit_verifier import canonical, entry_hash, merkle, sha, verify_receipt


def exclusive(path,data,private=False):
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists():
        if not private and path.read_bytes()==data: return
        raise RuntimeError('Refusing to overwrite existing evidence/key')
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:
        f.write(data);f.flush();os.fsync(f.fileno())


def key_info(key):
    raw=key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)
    return sha(raw),base64.b64encode(raw).decode('ascii')


def generate(path):
    secret=getpass.getpass('Key passphrase (16+ characters): ')
    if len(secret)<16 or secret!=getpass.getpass('Repeat passphrase: '): raise RuntimeError('Invalid passphrase')
    key=Ed25519PrivateKey.generate();kid,pub=key_info(key)
    data=key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.BestAvailableEncryption(secret.encode()))
    exclusive(path,data,True)
    exclusive(path.with_suffix('.public.json'),canonical({kid:pub})+b'\n')
    print('Key created. Retain encrypted key and independently pin public key ID:',kid)


def iso(t): return t.astimezone(timezone.utc).isoformat(timespec='microseconds')
def stringify(row,ids):
    for k in ids:
        if row[k] is not None: row[k]=str(row[k])
    return row


def receipt(row):
    pub=row['signing_public_key'];kid=sha(base64.b64decode(pub,validate=True))
    if row['key_id'] is not None and row['key_id']!=kid: raise RuntimeError('Checkpoint key ID mismatch')
    return {'manifest':{k:row[k] for k in ('version','first_sequence','last_sequence','leaf_count','root_hash')},'signature':row['signature'],'public_key':pub,'key_id':kid}


def checkpoint(conn,key,out, *, expected_database="election_db"):
    kid,pub=key_info(key)
    with conn.transaction():
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        ident=conn.execute("SELECT current_user AS usr, current_database() AS db, pg_has_role(current_user,'election_checkpoint_role','MEMBER') AS permitted, rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()
        if not ident['permitted'] or ident['rolsuper'] or ident['db']!=expected_database: raise RuntimeError('Dedicated local checkpoint identity required')
        entries=conn.execute('SELECT id,sequence_number,event_type,actor_id,target_id,outcome,ip_address,previous_hash,entry_hash,created_at,hash_version,details FROM public.audit_logs ORDER BY sequence_number').fetchall()
        for e in entries:
            stringify(e,('id','actor_id','target_id'));e['created_at']=iso(e['created_at'])
        state=conn.execute('SELECT next_sequence,latest_hash FROM public.audit_chain_state WHERE id=1').fetchone()
        prev=None
        for n,e in enumerate(entries,1):
            if e['sequence_number']!=n or e['previous_hash']!=prev or entry_hash(e)!=e['entry_hash']: raise RuntimeError('Audit chain invalid')
            prev=e['entry_hash']
        if state!={'next_sequence':len(entries)+1,'latest_hash':prev}: raise RuntimeError('Audit head mismatch')
        if not entries:
            print('No entries to checkpoint');return
        n=len(entries);m={'version':1,'first_sequence':1,'last_sequence':n,'leaf_count':n,'root_hash':merkle(entries)}
        signed={'manifest':m,'signature':base64.b64encode(key.sign(canonical(m))).decode('ascii'),'public_key':pub,'key_id':kid}
        conn.execute('''INSERT INTO public.audit_checkpoints(id,version,first_sequence,last_sequence,leaf_count,root_hash,signature,signing_public_key,key_id)
          VALUES (gen_random_uuid(),1,1,%s,%s,%s,%s,%s,%s) ON CONFLICT (key_id,last_sequence) WHERE key_id IS NOT NULL DO NOTHING''',(n,n,m['root_hash'],signed['signature'],pub,kid))
        checkpoints=[receipt(r) for r in conn.execute('SELECT version,first_sequence,last_sequence,leaf_count,root_hash,signature,signing_public_key,key_id FROM public.audit_checkpoints ORDER BY last_sequence,id').fetchall()]
        if signed not in checkpoints: raise RuntimeError('Checkpoint conflict')
        snapshots=conn.execute('SELECT election_id,snapshot_json,snapshot_sha256,total_votes,created_by,audit_sequence FROM public.result_snapshots ORDER BY election_id').fetchall()
        for r in snapshots: stringify(r,('election_id','created_by'))
        bundle={'format':'eop-audit-export-v1','entries':entries,'state':state,'checkpoints':checkpoints,'snapshots':snapshots}
    # Database transaction commits first. Repeated runs publish the same receipt after a file-write failure.
    exclusive(out/f'anchor-{n}-{kid}.json',canonical(signed)+b'\n')
    raw=canonical(bundle)+b'\n';exclusive(out/f'export-{n}-{sha(raw)[:16]}.json',raw)
    print('Checkpoint published:',n,'entries; key ID',kid)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('mode',choices=['keygen','once','loop']);p.add_argument('--key',required=True,type=Path);p.add_argument('--out',type=Path);p.add_argument('--port',type=int,default=15432);a=p.parse_args()
    if a.mode=='keygen':generate(a.key);return
    if a.out is None: p.error('--out required')
    key=serialization.load_pem_private_key(a.key.read_bytes(),password=getpass.getpass('Key passphrase: ').encode())
    if not isinstance(key,Ed25519PrivateKey):raise RuntimeError('Ed25519 key required')
    pw=getpass.getpass('Dedicated checkpoint database password: ')
    while True:
        try:
            with psycopg.connect(host='127.0.0.1',port=a.port,dbname='election_db',user='election_checkpoint',password=pw,connect_timeout=5,row_factory=dict_row,autocommit=True) as conn:
                checkpoint(conn,key,a.out)
        except Exception as exc:
            print('Checkpoint failed:',type(exc).__name__)
            if a.mode=='once':raise SystemExit(1) from None
        if a.mode=='once':return
        time.sleep(3600)
if __name__=='__main__':main()
