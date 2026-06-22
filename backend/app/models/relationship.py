from sqlalchemy import Column, String, DateTime, Float, Boolean, JSON, Text
from datetime import datetime
import uuid

from app.models.base import Base


class Relationship(Base):
    """Relationship model representing edges between datasets/metrics"""
    __tablename__ = 'relationships'

    id = Column(String, primary_key=True)
    source_id = Column(String, nullable=False)
    target_id = Column(String, nullable=False)
    source_handle = Column(String)
    target_handle = Column(String)
    relationship_type = Column(String)  # one_to_one, one_to_many, many_to_many

    # Connector-inferred metadata
    confidence = Column(Float)                   # 0.0–1.0 (count/total_queries), NULL for manual edges
    is_inferred = Column(Boolean, default=False) # True = created by connector inference
    connector_source = Column(String)            # 'snowflake', 'bigquery', etc.
    source_column = Column(String)               # join column on the source table
    target_column = Column(String)               # join column on the target table

    # Structured column pairs: [{source_column, target_column, role}]
    # role is "join_key" (FK sampling) or "constraint" (co-match from sampled parent row)
    column_pairs = Column(JSON, default=list)

    # Profile engine: share per-parent fan-out "hotness" with sibling
    # relationships of the same parent — a hot parent is hot in every
    # opted-in child table (rank-correlated, no extra profiling).
    correlated_fanout = Column(Boolean, default=False)

    # Profile engine: PARENT column whose value buckets condition the child
    # table's column distributions (HMA-style cross-table fidelity). Child
    # rows inherit the group of the parent row their FK sampled.
    conditioning_column = Column(String)

    # Metadata
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        """Convert to dictionary for API responses"""
        return {
            "id": self.id,
            "source_id": self.source_id,
            "target_id": self.target_id,
            "source_handle": self.source_handle,
            "target_handle": self.target_handle,
            "relationship_type": self.relationship_type,
            "confidence": self.confidence,
            "is_inferred": self.is_inferred,
            "connector_source": self.connector_source,
            "source_column": self.source_column,
            "target_column": self.target_column,
            "column_pairs": self.column_pairs or [],
            "correlated_fanout": bool(self.correlated_fanout),
            "conditioning_column": self.conditioning_column,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class AuditLog(Base):
    """Audit log for tracking all changes"""
    __tablename__ = 'audit_log'

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    entity_type = Column(String, nullable=False)  # dataset, metric, relationship
    entity_id = Column(String, nullable=False)
    action = Column(String, nullable=False)  # create, update, delete
    changes = Column(JSON)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)

    def to_dict(self):
        """Convert to dictionary for API responses"""
        return {
            "id": self.id,
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "action": self.action,
            "changes": self.changes,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
        }
