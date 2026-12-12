import base64
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence

from cryptography.hazmat.primitives import serialization
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_checkpoint import AuditCheckpoint
from app.models.audit_log import AuditLog
from app.repositories.audit_log_repository import AuditLogRepository
from app.utils.exceptions import AuditLogError

CHECKPOINT_VERSION = 1
_LEAF_PREFIX = b"election-audit-merkle-v1:leaf\x00"
_NODE_PREFIX = b"election-audit-merkle-v1:node\x00"


@dataclass(frozen=True)
class MerkleProofStep:
    sibling_hash: str
    sibling_side: str


@dataclass(frozen=True)
class MerkleCheckpointData:
    version: int
    first_sequence: int
    last_sequence: int
    leaf_count: int
    root_hash: str


class CheckpointSigner(Protocol):
    def sign(self, payload: bytes) -> tuple[bytes, bytes]: ...


class CheckpointAnchor(Protocol):
    def anchor(self, signed_record: bytes) -> str: ...


def canonical_json(payload: dict[str, object]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _leaf_hash(sequence: int, entry_hash: str) -> bytes:
    leaf = canonical_json({"sequence": sequence, "entry_hash": entry_hash})
    return hashlib.sha256(_LEAF_PREFIX + leaf).digest()


def _node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(_NODE_PREFIX + left + right).digest()


def _validated_leaf_hashes(entries: Sequence[AuditLog]) -> list[bytes]:
    if not entries:
        raise ValueError("A checkpoint must contain at least one audit entry")

    leaf_hashes: list[bytes] = []
    previous_hash = None
    for sequence, entry in enumerate(entries, start=1):
        if entry.sequence_number != sequence:
            raise ValueError("Audit sequence must be contiguous and start at one")
        if entry.previous_hash != previous_hash:
            raise ValueError("Audit hash chain predecessor mismatch")
        expected_hash = AuditLogRepository._compute_entry_hash(
            entry_id=entry.id,
            sequence_number=entry.sequence_number,
            event_type=entry.event_type,
            actor_id=entry.actor_id,
            target_id=entry.target_id,
            outcome=entry.outcome,
            ip_address=entry.ip_address,
            previous_hash=entry.previous_hash,
            created_at=entry.created_at,
            hash_version=getattr(entry,"hash_version",1) or 1, details=getattr(entry,"details",None),
        )
        if entry.entry_hash != expected_hash:
            raise ValueError("Audit entry hash mismatch")
        leaf_hashes.append(_leaf_hash(sequence, entry.entry_hash))
        previous_hash = entry.entry_hash
    return leaf_hashes


def _tree_levels(leaves: Sequence[bytes]) -> list[list[bytes]]:
    levels = [list(leaves)]
    while len(levels[-1]) > 1:
        current = levels[-1]
        next_level = []
        for index in range(0, len(current), 2):
            left = current[index]
            right = current[index + 1] if index + 1 < len(current) else left
            next_level.append(_node_hash(left, right))
        levels.append(next_level)
    return levels


def build_merkle_checkpoint(
    entries: Sequence[AuditLog],
) -> MerkleCheckpointData:
    leaves = _validated_leaf_hashes(entries)
    root = _tree_levels(leaves)[-1][0].hex()
    return MerkleCheckpointData(
        version=CHECKPOINT_VERSION,
        first_sequence=1,
        last_sequence=len(entries),
        leaf_count=len(entries),
        root_hash=root,
    )


def generate_inclusion_proof(
    entries: Sequence[AuditLog], sequence: int
) -> tuple[MerkleCheckpointData, list[MerkleProofStep]]:
    leaves = _validated_leaf_hashes(entries)
    if sequence < 1 or sequence > len(leaves):
        raise ValueError("Audit sequence is outside the checkpoint")
    levels = _tree_levels(leaves)
    index = sequence - 1
    proof: list[MerkleProofStep] = []
    for level in levels[:-1]:
        if index % 2:
            sibling_index = index - 1
            side = "left"
        else:
            sibling_index = index + 1
            side = "right"
            if sibling_index >= len(level):
                sibling_index = index
        proof.append(MerkleProofStep(level[sibling_index].hex(), side))
        index //= 2
    checkpoint = MerkleCheckpointData(
        version=CHECKPOINT_VERSION,
        first_sequence=1,
        last_sequence=len(entries),
        leaf_count=len(entries),
        root_hash=levels[-1][0].hex(),
    )
    return checkpoint, proof


def verify_inclusion_proof(
    *,
    sequence: int,
    entry_hash: str,
    proof: Sequence[MerkleProofStep],
    checkpoint: MerkleCheckpointData,
) -> bool:
    if (
        checkpoint.version != CHECKPOINT_VERSION
        or sequence < checkpoint.first_sequence
        or sequence > checkpoint.last_sequence
        or checkpoint.leaf_count != checkpoint.last_sequence - checkpoint.first_sequence + 1
    ):
        return False

    index = sequence - checkpoint.first_sequence
    width = checkpoint.leaf_count
    current = _leaf_hash(sequence, entry_hash)
    proof_index = 0
    while width > 1:
        if proof_index >= len(proof):
            return False
        step = proof[proof_index]
        expected_side = "left" if index % 2 else "right"
        if step.sibling_side != expected_side:
            return False
        try:
            sibling = bytes.fromhex(step.sibling_hash)
        except ValueError:
            return False
        if len(sibling) != hashlib.sha256().digest_size:
            return False
        if index % 2 == 0 and index == width - 1 and width % 2 and sibling != current:
            return False
        if index % 2:
            current = _node_hash(sibling, current)
        else:
            current = _node_hash(current, sibling)
        index //= 2
        width = (width + 1) // 2
        proof_index += 1

    return proof_index == len(proof) and current.hex() == checkpoint.root_hash


def checkpoint_manifest(checkpoint: MerkleCheckpointData) -> bytes:
    return canonical_json(
        {
            "version": checkpoint.version,
            "first_sequence": checkpoint.first_sequence,
            "last_sequence": checkpoint.last_sequence,
            "leaf_count": checkpoint.leaf_count,
            "root_hash": checkpoint.root_hash,
        }
    )


class LocalEd25519Signer:
    """Local development signer; keep the private key outside the database."""

    def __init__(self, signer: Ed25519PrivateKey | None = None):
        self._private_key = signer or Ed25519PrivateKey.generate()

    def sign(self, payload: bytes) -> tuple[bytes, bytes]:
        signature = self._private_key.sign(payload)
        public_key = self._private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return signature, public_key


def verify_checkpoint_signature(payload: bytes, signature: bytes, public_key: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, payload)
    except (ValueError, InvalidSignature):
        return False
    return True


class LocalFileAnchor:
    """Development-only append-only receipt file; it is not an independent anchor."""

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)

    def anchor(self, signed_record: bytes) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("ab") as anchor_file:
            anchor_file.write(signed_record + b"\n")
            anchor_file.flush()
            os.fsync(anchor_file.fileno())
        return str(self.path.resolve())


class AuditCheckpointService:
    def __init__(
        self,
        session: AsyncSession,
        signer: CheckpointSigner | None = None,
        anchor: CheckpointAnchor | None = None,
    ):
        self.session = session
        self.signer = signer
        self.anchor = anchor

    async def create_checkpoint(self) -> AuditCheckpoint:
        verification = await AuditLogRepository(self.session).verify_chain_async()
        if not verification["valid"]:
            raise AuditLogError(f"Cannot checkpoint an invalid audit chain: {verification['error']}")
        result = await self.session.execute(select(AuditLog).order_by(AuditLog.sequence_number))
        entries = result.scalars().all()
        if not entries:
            raise AuditLogError("Cannot create a checkpoint for an empty audit chain")
        checkpoint_data = build_merkle_checkpoint(entries)
        manifest = checkpoint_manifest(checkpoint_data)
        if self.signer is None:
            raise AuditLogError("A checkpoint signer must be configured")
        signature, public_key = self.signer.sign(manifest)
        signed_record = canonical_json(
            {
                "manifest": manifest.decode("utf-8"),
                "signature": base64.b64encode(signature).decode("ascii"),
                "public_key": base64.b64encode(public_key).decode("ascii"),
            }
        )
        checkpoint = AuditCheckpoint(
            version=checkpoint_data.version,
            first_sequence=checkpoint_data.first_sequence,
            last_sequence=checkpoint_data.last_sequence,
            leaf_count=checkpoint_data.leaf_count,
            root_hash=checkpoint_data.root_hash,
            signature=base64.b64encode(signature).decode("ascii"),
            signing_public_key=base64.b64encode(public_key).decode("ascii"),
        )
        self.session.add(checkpoint)
        await self.session.commit()
        if self.anchor is not None:
            checkpoint.anchor_reference = self.anchor.anchor(signed_record)
            await self.session.commit()
        return checkpoint

    async def get_inclusion_proof(
        self, sequence: int, last_sequence: int | None = None
    ) -> tuple[MerkleCheckpointData, list[MerkleProofStep]]:
        verification = await AuditLogRepository(self.session).verify_chain_async()
        if not verification["valid"]:
            raise AuditLogError(f"Cannot prove inclusion for an invalid audit chain: {verification['error']}")
        statement = select(AuditLog).order_by(AuditLog.sequence_number)
        if last_sequence is not None:
            statement = statement.where(AuditLog.sequence_number <= last_sequence)
        result = await self.session.execute(statement)
        entries = result.scalars().all()
        return generate_inclusion_proof(entries, sequence)
