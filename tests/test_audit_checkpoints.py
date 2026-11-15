import base64
import uuid
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.database import Base
from app.models.audit_chain_state import AuditChainState
from app.models.audit_log import AuditLog
from app.services.audit_checkpoints import (
    AuditCheckpointService,
    LocalEd25519Signer,
    LocalFileAnchor,
    MerkleCheckpointData,
    build_merkle_checkpoint,
    checkpoint_manifest,
    generate_inclusion_proof,
    verify_checkpoint_signature,
    verify_inclusion_proof,
)
from app.repositories.audit_log_repository import AuditLogRepository


def _chain_entries(count: int) -> list[AuditLog]:
    entries = []
    previous_hash = None
    for sequence in range(1, count + 1):
        created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        entry_id = uuid.uuid4()
        entry_hash = AuditLogRepository._compute_entry_hash(
            entry_id=entry_id,
            sequence_number=sequence,
            event_type="TEST_EVENT",
            actor_id=None,
            target_id=None,
            outcome="success",
            ip_address=None,
            previous_hash=previous_hash,
            created_at=created_at,
        )
        entry = AuditLog(
            id=entry_id,
            event_type="TEST_EVENT",
            actor_id=None,
            target_id=None,
            outcome="success",
            ip_address=None,
            sequence_number=sequence,
            previous_hash=previous_hash,
            entry_hash=entry_hash,
            created_at=created_at,
        )
        entries.append(entry)
        previous_hash = entry_hash
    return entries


def test_merkle_inclusion_proofs_cover_odd_and_even_tree_sizes():
    for count in (1, 2, 3, 5, 8):
        entries = _chain_entries(count)
        checkpoint = build_merkle_checkpoint(entries)
        for sequence, entry in enumerate(entries, start=1):
            proof_checkpoint, proof = generate_inclusion_proof(entries, sequence)
            assert proof_checkpoint == checkpoint
            assert verify_inclusion_proof(
                sequence=sequence,
                entry_hash=entry.entry_hash,
                proof=proof,
                checkpoint=checkpoint,
            )


def test_merkle_checkpoint_detects_modified_omitted_and_reordered_entries():
    entries = _chain_entries(4)
    checkpoint = build_merkle_checkpoint(entries)
    checkpoint_data, proof = generate_inclusion_proof(entries, 2)

    assert not verify_inclusion_proof(
        sequence=2,
        entry_hash="0" * 64,
        proof=proof,
        checkpoint=checkpoint_data,
    )
    with pytest.raises(ValueError, match="contiguous"):
        build_merkle_checkpoint([entries[0], entries[2], entries[3]])
    with pytest.raises(ValueError, match="contiguous"):
        build_merkle_checkpoint(list(reversed(entries)))

    tampered = _chain_entries(2)
    tampered[0].outcome = "failure"
    with pytest.raises(ValueError, match="entry hash mismatch"):
        build_merkle_checkpoint(tampered)


def test_merkle_proof_rejects_wrong_direction_and_odd_leaf_duplication():
    entries = _chain_entries(3)
    checkpoint, proof = generate_inclusion_proof(entries, 3)
    invalid_direction = [*proof]
    invalid_direction[0] = type(proof[0])(
        sibling_hash=proof[0].sibling_hash,
        sibling_side="left",
    )
    assert not verify_inclusion_proof(
        sequence=3,
        entry_hash=entries[2].entry_hash,
        proof=invalid_direction,
        checkpoint=checkpoint,
    )
    invalid_duplicate = [*proof]
    invalid_duplicate[0] = type(proof[0])(
        sibling_hash="0" * 64,
        sibling_side="right",
    )
    assert not verify_inclusion_proof(
        sequence=3,
        entry_hash=entries[2].entry_hash,
        proof=invalid_duplicate,
        checkpoint=checkpoint,
    )


def test_local_signer_and_file_anchor_are_explicit_development_adapters(tmp_path):
    checkpoint = build_merkle_checkpoint(_chain_entries(1))
    payload = checkpoint_manifest(checkpoint)
    signer = LocalEd25519Signer()
    signature, public_key = signer.sign(payload)
    assert verify_checkpoint_signature(payload, signature, public_key)
    assert not verify_checkpoint_signature(payload + b"altered", signature, public_key)

    anchor_file = tmp_path / "anchors" / "audit.jsonl"
    anchor = LocalFileAnchor(anchor_file)
    receipt = b'{"root_hash":"test-root"}'
    assert anchor.anchor(receipt) == str(anchor_file.resolve())
    assert anchor.anchor(receipt) == str(anchor_file.resolve())
    assert anchor_file.read_bytes() == receipt + b"\n" + receipt + b"\n"


@pytest_asyncio.fixture
async def checkpoint_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_checkpoint_service_persists_signed_root_and_anchor_receipt(checkpoint_session, tmp_path):
    entry = _chain_entries(1)[0]
    checkpoint_session.add_all(
        [
            entry,
            AuditChainState(
                id=1,
                latest_hash=entry.entry_hash,
                next_sequence=2,
            ),
        ]
    )
    await checkpoint_session.commit()
    signer = LocalEd25519Signer()
    anchor_path = tmp_path / "checkpoint-anchors.jsonl"
    service = AuditCheckpointService(
        checkpoint_session,
        signer=signer,
        anchor=LocalFileAnchor(anchor_path),
    )

    checkpoint = await service.create_checkpoint()
    manifest = checkpoint_manifest(
        MerkleCheckpointData(
            version=checkpoint.version,
            first_sequence=checkpoint.first_sequence,
            last_sequence=checkpoint.last_sequence,
            leaf_count=checkpoint.leaf_count,
            root_hash=checkpoint.root_hash,
        )
    )
    assert verify_checkpoint_signature(
        manifest,
        base64.b64decode(checkpoint.signature),
        base64.b64decode(checkpoint.signing_public_key),
    )
    assert checkpoint.anchor_reference == str(anchor_path.resolve())
    assert "TEST_EVENT" not in anchor_path.read_text(encoding="utf-8")
    returned_checkpoint, proof = await service.get_inclusion_proof(1)
    assert returned_checkpoint.root_hash == checkpoint.root_hash
    assert verify_inclusion_proof(
        sequence=1,
        entry_hash=entry.entry_hash,
        proof=proof,
        checkpoint=returned_checkpoint,
    )
