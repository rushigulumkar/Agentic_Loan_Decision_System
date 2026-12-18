"""Durable idempotency reservations with lease fencing for evaluation retries."""
import hashlib
import json
import uuid
from datetime import datetime, timedelta
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from utils.review_models import EvaluationRequest


def payload_hash(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",", ":"),allow_nan=False).encode()).hexdigest()


def reserve(db, tenant, key, payload):
    if not key or not 8 <= len(key) <= 128:
        raise HTTPException(400,"Idempotency-Key must contain 8-128 characters")
    hashed=payload_hash(payload)
    now=datetime.utcnow()
    owner=uuid.uuid4().hex
    entry=EvaluationRequest(id=uuid.uuid4().hex,tenant_id=tenant,request_key=key,request_hash=hashed,
        application_id="LOAN-"+uuid.uuid4().hex[:12].upper(),owner=owner,
        lease_until=now+timedelta(seconds=120),status="PENDING")
    try:
        db.add(entry);db.commit()
        return entry,owner
    except IntegrityError:
        db.rollback()
    entry=db.query(EvaluationRequest).filter_by(tenant_id=tenant,request_key=key).one()
    if entry.request_hash != hashed:
        raise HTTPException(409,"Idempotency key was used for a different request")
    if entry.status=="COMPLETE": return entry,None
    if entry.lease_until > now:
        raise HTTPException(409,"Evaluation is in progress",headers={"Retry-After":"5"})
    count=db.query(EvaluationRequest).filter_by(id=entry.id,owner=entry.owner,status="PENDING").update(
        {"owner":owner,"lease_until":now+timedelta(seconds=120)},synchronize_session=False)
    if count!=1:
        db.rollback();raise HTTPException(409,"Evaluation reservation changed; retry")
    db.commit();db.refresh(entry)
    return entry,owner


def complete(db,entry,owner,response):
    count=db.query(EvaluationRequest).filter_by(id=entry.id,owner=owner,status="PENDING").update(
        {"status":"COMPLETE","response":response},synchronize_session=False)
    if count!=1: raise HTTPException(409,"Evaluation lease was superseded; retry using the same key")
