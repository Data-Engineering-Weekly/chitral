import uuid
from datetime import datetime

from sqlalchemy import Column, DateTime, Float, String, Text

from app.models.base import Base


class Metric(Base):
    """Metric model representing calculated measures"""

    __tablename__ = "metrics"

    id = Column(String, primary_key=True, default=lambda: f"metric-{uuid.uuid4()}")
    name = Column(String, nullable=False, index=True)
    description = Column(Text)
    formula = Column(Text, nullable=False)

    # UI State
    position_x = Column(Float, default=0)
    position_y = Column(Float, default=0)

    # Metadata
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        """Convert to dictionary for API responses"""
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "formula": self.formula,
            "position_x": self.position_x,
            "position_y": self.position_y,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
