from sqlalchemy import Column, String, Float, Boolean, JSON, DateTime, ForeignKey, Text, Integer
from sqlalchemy.orm import relationship
from datetime import datetime
import uuid

from app.models.base import Base


class Dataset(Base):
    """Dataset model representing dimension/fact tables"""
    __tablename__ = 'datasets'

    id = Column(String, primary_key=True, default=lambda: f"dataset-{uuid.uuid4()}")
    name = Column(String, nullable=False, index=True)
    type = Column(String, nullable=False)  # dimension, fact, view
    description = Column(Text)
    owner = Column(String)

    # AI Context (OSI-compliant)
    ai_instructions = Column(Text)
    ai_synonyms = Column(JSON)  # ["customers", "users"]

    # UI State (separate from semantic data)
    position_x = Column(Float, default=0)
    position_y = Column(Float, default=0)

    # Synthesis fidelity config (profile engine). Columns referenced BY NAME —
    # re-validated against current fields at generation time. Shape:
    # {"discriminator_column": str|None,
    #  "ordering_rules": [{"lower": col, "higher": col}],
    #  "composite_unique_keys": [[col, col, ...]]}
    synthesis_config = Column(JSON, nullable=True)

    # Metadata
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    fields = relationship("Field", back_populates="dataset", cascade="all, delete-orphan")

    def to_dict(self):
        """Convert to dictionary for API responses"""
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "description": self.description,
            "owner": self.owner,
            "ai_instructions": self.ai_instructions,
            "ai_synonyms": self.ai_synonyms or [],
            "position_x": self.position_x,
            "position_y": self.position_y,
            "synthesis_config": self.synthesis_config,
            "fields": [field.to_dict() for field in self.fields],
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class Field(Base):
    """Field model representing dataset columns"""
    __tablename__ = 'fields'

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    dataset_id = Column(String, ForeignKey('datasets.id', ondelete='CASCADE'), nullable=False)
    name = Column(String, nullable=False)
    data_type = Column(String, nullable=False)
    is_primary_key = Column(Boolean, default=False)
    ai_synonyms = Column(JSON)
    position = Column(Integer, default=0)

    # Relationship
    dataset = relationship("Dataset", back_populates="fields")

    def to_dict(self):
        """Convert to dictionary for API responses"""
        return {
            "id": self.id,
            "name": self.name,
            "data_type": self.data_type,
            "is_primary_key": self.is_primary_key,
            "ai_synonyms": self.ai_synonyms or [],
            "position": self.position,
        }
