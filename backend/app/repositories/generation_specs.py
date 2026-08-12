"""Transaction-neutral repository for generation specification persistence."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.generation_spec import GenerationSpecRecord, GenerationSpecVersion


class GenerationSpecRepository:
    """Expose only mutable-draft and append-only-version operations."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add_draft(self, record: GenerationSpecRecord) -> GenerationSpecRecord:
        self._session.add(record)
        self._session.flush()
        return record

    def get_draft(self, spec_id: str) -> GenerationSpecRecord | None:
        return self._session.get(GenerationSpecRecord, spec_id)

    def list_drafts(self, *, offset: int, limit: int) -> tuple[list[GenerationSpecRecord], int]:
        total = self._session.scalar(select(func.count()).select_from(GenerationSpecRecord)) or 0
        records = list(
            self._session.scalars(
                select(GenerationSpecRecord)
                .order_by(GenerationSpecRecord.created_at, GenerationSpecRecord.id)
                .offset(offset)
                .limit(limit)
            )
        )
        return records, int(total)

    def replace_draft(
        self,
        *,
        spec_id: str,
        expected_revision: int,
        name: str,
        schema_version: int,
        normalized_payload: dict[str, object],
        content_hash: str,
        engine_version: str,
        updated_at: datetime,
    ) -> GenerationSpecRecord | None:
        result = self._session.execute(
            update(GenerationSpecRecord)
            .where(
                GenerationSpecRecord.id == spec_id,
                GenerationSpecRecord.draft_revision == expected_revision,
            )
            .values(
                name=name,
                draft_revision=expected_revision + 1,
                schema_version=schema_version,
                normalized_payload=normalized_payload,
                content_hash=content_hash,
                engine_version=engine_version,
                updated_at=updated_at,
            )
        )
        if result.rowcount != 1:
            return None
        self._session.expire_all()
        return self.get_draft(spec_id)

    def next_version(self, spec_id: str) -> int:
        latest = self._session.scalar(
            select(func.max(GenerationSpecVersion.version)).where(
                GenerationSpecVersion.spec_id == spec_id
            )
        )
        return int(latest or 0) + 1

    def add_version(self, version: GenerationSpecVersion) -> GenerationSpecVersion:
        self._session.add(version)
        self._session.flush()
        return version

    def get_version(self, spec_id: str, version: int) -> GenerationSpecVersion | None:
        return self._session.scalar(
            select(GenerationSpecVersion).where(
                GenerationSpecVersion.spec_id == spec_id,
                GenerationSpecVersion.version == version,
            )
        )
