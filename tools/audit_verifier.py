"""Independent offline verifier. No application or database imports."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


def canonical(obj, ascii=True):
    return json.dumps(obj,sort_keys=True,separators=(',',':'),ensure_ascii=ascii,allow_nan=False).encode('utf-8')

def sha(raw): return hashlib.sha256(raw).hexdigest()

def require(ok,message):
    if not ok: raise ValueError(message)

def entry_hash(entry):
    fields=('id','sequence_number','event_type','actor_id','target_id','outcome','ip_address','previous_hash','created_at')
    data={k:entry[k] for k in fields}
    version=entry.get('hash_version',1)
    if version==2 and isinstance(entry.get('details'),str):
        data.update(hash_version=2,details=entry['details'])
    else: require(version==1 and entry.get('details') is None,'unsupported hash version')
    return sha(canonical(data))

def merkle(entries):
    leaves=[hashlib.sha256(b'election-audit-merkle-v1:leaf\x00'+canonical({'sequence':e['sequence_number'],'entry_hash':e['entry_hash']})).digest() for e in entries]
    require(bool(leaves),'empty checkpoint')
    while len(leaves)>1:
        leaves=[hashlib.sha256(b'election-audit-merkle-v1:node\x00'+leaves[i]+leaves[min(i+1,len(leaves)-1)]).digest() for i in range(0,len(leaves),2)]
    return leaves[0].hex()

def verify_receipt(receipt,entries,trusted):
    m=receipt['manifest']; n=m['last_sequence']
    require(type(n) is int and 1<=n<=len(entries),'checkpoint outside chain')
    require(m=={'version':1,'first_sequence':1,'last_sequence':n,'leaf_count':n,'root_hash':merkle(entries[:n])},'checkpoint manifest mismatch')
    key=base64.b64decode(receipt['public_key'],validate=True)
    require(len(key)==32 and sha(key)==receipt['key_id'] and receipt['key_id'] in trusted,'untrusted signing key')
    require(trusted[receipt['key_id']]==receipt['public_key'],'public key mismatch')
    Ed25519PublicKey.from_public_bytes(key).verify(base64.b64decode(receipt['signature'],validate=True),canonical(m))
    return n

def verify_bundle(bundle,anchors,trusted):
    require(bundle['format']=='eop-audit-export-v1','unsupported export format')
    entries=bundle['entries']; prev=None
    for n,e in enumerate(entries,1):
        require(e['sequence_number']==n and e['previous_hash']==prev,'sequence or predecessor mismatch')
        require(entry_hash(e)==e['entry_hash'],'entry digest mismatch')
        prev=e['entry_hash']
    require(bundle['state']=={'next_sequence':len(entries)+1,'latest_hash':prev},'chain head mismatch')
    require(bool(anchors),'independently retained anchor required')
    covered=max(verify_receipt(a,entries,trusted) for a in anchors)
    checkpoints=bundle['checkpoints']
    for receipt in checkpoints: verify_receipt(receipt,entries,trusted)
    require(all(a in checkpoints for a in anchors),'anchor missing from exported checkpoints')
    seen=set()
    for s in bundle['snapshots']:
        n=s['audit_sequence']; require(type(n) is int and 1<=n<=len(entries),'snapshot audit sequence invalid')
        e=entries[n-1]; data=json.loads(s['snapshot_json']); d=json.loads(e['details'] or '{}')
        require(e['event_type']=='ELECTION_CERTIFIED' and e['outcome']=='success' and e['actor_id']==s['created_by'] and e['target_id']==s['election_id'],'snapshot audit binding mismatch')
        require(sha(s['snapshot_json'].encode('utf-8'))==s['snapshot_sha256']==d.get('snapshot_sha256'),'snapshot digest mismatch')
        require(data['election_id']==s['election_id'] and data['total_votes']==s['total_votes']==d.get('total_votes') and sum(x['votes'] for x in data['candidates'])==s['total_votes'],'snapshot total mismatch')
        require(n not in seen,'duplicate snapshot audit reference');seen.add(n)
    require(seen=={e['sequence_number'] for e in entries if e['event_type']=='ELECTION_CERTIFIED' and e['outcome']=='success'},'missing certified snapshot')
    return {'valid':True,'entries':len(entries),'anchored_through':covered,'unanchored_suffix':len(entries)-covered,'snapshots':len(seen)}

def verify_proof(proof,anchor,entries,trusted):
    n=verify_receipt(anchor,entries,trusted)
    m=anchor['manifest']; seq=proof['sequence']
    require(type(seq) is int and 1<=seq<=n,'proof sequence outside anchor')
    require(proof['version']==1 and proof['leaf_count']==n and proof['root_hash']==m['root_hash'],'proof checkpoint mismatch')
    require(proof['signature']==anchor['signature'] and proof['signing_public_key']==anchor['public_key'],'proof signature mismatch')
    require(proof['entry_hash']==entries[seq-1]['entry_hash'],'proof entry mismatch')
    h=hashlib.sha256(b'election-audit-merkle-v1:leaf\x00'+canonical({'sequence':seq,'entry_hash':proof['entry_hash']})).digest()
    width=n; index=seq-1; steps=iter(proof['proof'])
    while width>1:
        step=next(steps); sibling=bytes.fromhex(step['sibling_hash']); side='left' if index%2 else 'right'
        require(len(sibling)==32 and step['sibling_side']==side,'proof sibling mismatch')
        if not index%2 and index==width-1 and width%2:require(sibling==h,'odd leaf mismatch')
        h=hashlib.sha256(b'election-audit-merkle-v1:node\x00'+(sibling+h if index%2 else h+sibling)).digest()
        width=(width+1)//2;index//=2
    require(next(steps,None) is None and h.hex()==m['root_hash'],'proof root mismatch')
    return True

def read(path): return json.loads(Path(path).read_text(encoding='utf-8'))

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('bundle');p.add_argument('--trusted-keys',required=True);p.add_argument('--anchor',action='append',required=True);p.add_argument('--require-fully-anchored',action='store_true');p.add_argument('--proof',action='append',default=[]);a=p.parse_args()
    try:
        keys=read(a.trusted_keys);bundle=read(a.bundle);anchors=[read(x) for x in a.anchor];result=verify_bundle(bundle,anchors,keys)
        for path in a.proof:
            proof=read(path); matches=[x for x in anchors if x['manifest']['root_hash']==proof['root_hash'] and x['signature']==proof['signature']]
            require(bool(matches),'proof anchor not supplied');verify_proof(proof,matches[0],bundle['entries'],keys)
        require(not a.require_fully_anchored or result['unanchored_suffix']==0,'unanchored suffix')
    except Exception as e:
        print('FAIL:',type(e).__name__);raise SystemExit(1) from None
    print(json.dumps(result,sort_keys=True))
if __name__=='__main__':main()
