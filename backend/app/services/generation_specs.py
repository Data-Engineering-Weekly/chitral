"""Transactional lifecycle service for generation specifications."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.generation.contracts import ENGINE_VERSION
from app.generation.specs.canonical import canonical_bytes, canonical_payload, content_hash
from app.generation.specs.compiler import (
    ColumnPairSnapshot,
    CompilationResult,
    CompilerContext,
    CompilerLimits,
    DatasetSnapshot,
    FieldSnapshot,
    RelationshipSnapshot,
    compile_spec,
)
from app.generation.specs.domain import GenerationSpec
from app.models import AuditLog, Dataset, Relationship
from app.models.generation_spec import GenerationSpecRecord, GenerationSpecVersion
from app.repositories.generation_specs import GenerationSpecRepository


class GenerationSpecServiceError(RuntimeError):
    """Base for expected lifecycle failures."""


class GenerationSpecNotFound(GenerationSpecServiceError):
    pass


class DraftRevisionConflict(GenerationSpecServiceError):
    def __init__(self, current_revision: int) -> None:
        self.current_revision = current_revision
        super().__init__("Draft revision conflict")


class DraftAlreadyPublished(GenerationSpecServiceError):
    pass


class DuplicatePublishedContent(GenerationSpecServiceError):
    pass


class IdempotencyConflict(GenerationSpecServiceError):
    pass


class SpecificationPayloadTooLarge(GenerationSpecServiceError):
    def __init__(self, actual: int, maximum: int) -> None:
        self.actual = actual
        self.maximum = maximum
        super().__init__("Canonical specification payload is too large")


class SpecificationValidationFailed(GenerationSpecServiceError):
    def __init__(self, result: CompilationResult) -> None:
        self.result = result
        super().__init__("Specification validation failed")


@dataclass(frozen=True, slots=True)
class DraftView:
    record: GenerationSpecRecord
    specification: GenerationSpec

    @property
    def etag(self) -> str:
        return f'"draft-{self.record.id}-{self.record.draft_revision}"'


@dataclass(frozen=True, slots=True)
class PublishedView:
    record: GenerationSpecVersion
    specification: GenerationSpec


def compiler_limits_from_settings() -> CompilerLimits:
    return CompilerLimits(
        max_payload_bytes=settings.generation_spec_max_payload_bytes,
        max_string_length=settings.generation_spec_max_string_length,
        max_datasets=settings.generation_spec_max_datasets,
        max_relationships=settings.generation_spec_max_relationships,
        max_event_definitions=settings.generation_spec_max_event_definitions,
        max_temporal_constraints=settings.generation_spec_max_temporal_constraints,
        max_transitions=settings.generation_spec_max_transitions,
        max_outputs=settings.generation_spec_max_outputs,
        max_graph_nodes=settings.generation_spec_max_graph_nodes,
        max_graph_edges=settings.generation_spec_max_graph_edges,
        max_duration_ms=settings.generation_spec_max_duration_ms,
        max_occurrences=settings.generation_spec_max_occurrences,
        temporal_anchor_memory_limit_bytes=settings.temporal_anchor_memory_limit_bytes,
        max_journey_expansion_rows=settings.journey_maximum_expansion_rows,
    )


class GenerationSpecService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._repository = GenerationSpecRepository(session)

    @staticmethod
    def _normalized_payload(specification: GenerationSpec) -> dict[str, object]:
        return dict(canonical_payload(specification))

    @staticmethod
    def _ensure_payload_size(specification: GenerationSpec) -> None:
        actual = len(canonical_bytes(specification))
        maximum = settings.generation_spec_max_payload_bytes
        if actual > maximum:
            raise SpecificationPayloadTooLarge(actual, maximum)

    def _audit(
        self,
        *,
        spec_id: str,
        action: str,
        changes: dict[str, object],
    ) -> AuditLog:
        event = AuditLog(
            entity_type="generation_spec",
            entity_id=spec_id,
            action=action,
            changes=changes,
        )
        self._session.add(event)
        self._session.flush()
        return event

    @staticmethod
    def _idempotent_spec_id(operation: str, idempotency_key: str) -> str:
        stable = uuid.uuid5(
            uuid.NAMESPACE_URL, f"chitral:generation-spec:{operation}:{idempotency_key}"
        )
        return f"genspec-{stable}"

    @staticmethod
    def _view_for_record(record: GenerationSpecRecord) -> DraftView:
        return DraftView(
            record=record,
            specification=GenerationSpec.model_validate(record.normalized_payload),
        )

    def _existing_idempotent_draft(
        self,
        *,
        spec_id: str,
        specification: GenerationSpec,
    ) -> DraftView | None:
        existing = self._repository.get_draft(spec_id)
        if existing is None:
            return None
        if existing.content_hash != content_hash(specification):
            raise IdempotencyConflict("Idempotency key was already used with different content")
        return self._view_for_record(existing)

    def create_draft(
        self,
        specification: GenerationSpec,
        *,
        idempotency_key: str | None = None,
    ) -> DraftView:
        spec_id = (
            self._idempotent_spec_id("create", idempotency_key)
            if idempotency_key is not None
            else None
        )
        if spec_id is not None:
            existing = self._existing_idempotent_draft(
                spec_id=spec_id,
                specification=specification,
            )
            if existing is not None:
                return existing
        try:
            record = self._add_draft(specification, spec_id=spec_id)
            self._audit(
                spec_id=record.id,
                action="create_draft",
                changes={"draft_revision": 1, "content_hash": record.content_hash},
            )
            self._session.commit()
            self._session.refresh(record)
        except IntegrityError:
            self._session.rollback()
            if spec_id is not None:
                existing = self._existing_idempotent_draft(
                    spec_id=spec_id,
                    specification=specification,
                )
                if existing is not None:
                    return existing
            raise
        except Exception:
            self._session.rollback()
            raise
        return self._view_for_record(record)

    def _add_draft(
        self,
        specification: GenerationSpec,
        *,
        spec_id: str | None = None,
    ) -> GenerationSpecRecord:
        """Add a draft without committing so compound lifecycle actions stay atomic."""
        self._ensure_payload_size(specification)
        record = GenerationSpecRecord(
            name=specification.name,
            state="draft",
            draft_revision=1,
            schema_version=specification.schema_version,
            normalized_payload=self._normalized_payload(specification),
            content_hash=content_hash(specification),
            engine_version=ENGINE_VERSION,
        )
        if spec_id is not None:
            record.id = spec_id
        return self._repository.add_draft(record)

    def get_draft(self, spec_id: str) -> DraftView:
        record = self._repository.get_draft(spec_id)
        if record is None:
            raise GenerationSpecNotFound(spec_id)
        return DraftView(
            record=record,
            specification=GenerationSpec.model_validate(record.normalized_payload),
        )

    def list_drafts(self, *, offset: int, limit: int) -> tuple[list[DraftView], int]:
        records, total = self._repository.list_drafts(offset=offset, limit=limit)
        return [
            DraftView(
                record=record,
                specification=GenerationSpec.model_validate(record.normalized_payload),
            )
            for record in records
        ], total

    def replace_draft(
        self,
        spec_id: str,
        *,
        expected_revision: int,
        specification: GenerationSpec,
    ) -> DraftView:
        self._ensure_payload_size(specification)
        existing = self._repository.get_draft(spec_id)
        if existing is None:
            raise GenerationSpecNotFound(spec_id)
        updated = self._repository.replace_draft(
            spec_id=spec_id,
            expected_revision=expected_revision,
            name=specification.name,
            schema_version=specification.schema_version,
            normalized_payload=self._normalized_payload(specification),
            content_hash=content_hash(specification),
            engine_version=ENGINE_VERSION,
            updated_at=datetime.now(UTC),
        )
        if updated is None:
            self._session.rollback()
            current = self._repository.get_draft(spec_id)
            if current is None:
                raise GenerationSpecNotFound(spec_id)
            raise DraftRevisionConflict(current.draft_revision)
        try:
            self._audit(
                spec_id=spec_id,
                action="replace_draft",
                changes={
                    "previous_revision": expected_revision,
                    "draft_revision": updated.draft_revision,
                    "content_hash": updated.content_hash,
                },
            )
            self._session.commit()
            self._session.refresh(updated)
        except Exception:
            self._session.rollback()
            raise
        return self._view_for_record(updated)

    def _compiler_context(self, specification: GenerationSpec) -> CompilerContext:
        selected_ids = {item.dataset_id for item in specification.datasets}
        datasets = list(
            self._session.scalars(
                select(Dataset)
                .where(Dataset.id.in_(selected_ids))
                .options(selectinload(Dataset.fields))
            )
        )
        relationship_ids = {item.id for item in specification.relationships}
        relationships = list(
            self._session.scalars(select(Relationship).where(Relationship.id.in_(relationship_ids)))
        )
        dataset_snapshots = tuple(
            DatasetSnapshot(
                id=dataset.id,
                name=dataset.name,
                fields=tuple(
                    FieldSnapshot(
                        name=field.name,
                        data_type=field.data_type,
                        is_primary_key=bool(field.is_primary_key),
                    )
                    for field in sorted(dataset.fields, key=lambda item: (item.position, item.name))
                ),
            )
            for dataset in sorted(datasets, key=lambda item: item.id)
        )
        relationship_snapshots: list[RelationshipSnapshot] = []
        for relationship in sorted(relationships, key=lambda item: item.id):
            raw_pairs = relationship.column_pairs or []
            if not raw_pairs and relationship.source_column and relationship.target_column:
                raw_pairs = [
                    {
                        "source_column": relationship.source_column,
                        "target_column": relationship.target_column,
                        "role": "join_key",
                    }
                ]
            relationship_snapshots.append(
                RelationshipSnapshot(
                    id=relationship.id,
                    source_dataset_id=relationship.source_id,
                    target_dataset_id=relationship.target_id,
                    column_pairs=tuple(
                        ColumnPairSnapshot(
                            source_column=str(pair.get("source_column", "")),
                            target_column=str(pair.get("target_column", "")),
                            role=str(pair.get("role", "join_key")),
                        )
                        for pair in raw_pairs
                    ),
                )
            )
        return CompilerContext(
            datasets=dataset_snapshots,
            relationships=tuple(relationship_snapshots),
            profile_refs=frozenset({("canvas", "current")}),
        )

    def validate(self, spec_id: str) -> CompilationResult:
        draft = self.get_draft(spec_id)
        return compile_spec(
            draft.specification,
            self._compiler_context(draft.specification),
            compiler_limits_from_settings(),
        )

    def publish(self, spec_id: str, *, expected_revision: int) -> PublishedView:
        draft = self.get_draft(spec_id)
        if draft.record.draft_revision != expected_revision:
            raise DraftRevisionConflict(draft.record.draft_revision)
        if draft.record.last_published_revision == expected_revision:
            raise DraftAlreadyPublished(spec_id)
        result = compile_spec(
            draft.specification,
            self._compiler_context(draft.specification),
            compiler_limits_from_settings(),
        )
        if not result.valid or result.plan is None:
            raise SpecificationValidationFailed(result)

        version_number = self._repository.next_version(spec_id)
        try:
            audit = self._audit(
                spec_id=spec_id,
                action="publish",
                changes={
                    "draft_revision": expected_revision,
                    "version": version_number,
                    "content_hash": draft.record.content_hash,
                },
            )
            version = GenerationSpecVersion(
                spec_id=spec_id,
                version=version_number,
                state="published",
                name=draft.specification.name,
                schema_version=draft.specification.schema_version,
                normalized_payload=self._normalized_payload(draft.specification),
                compiled_plan=result.plan.model_dump(mode="json"),
                content_hash=draft.record.content_hash,
                engine_version=ENGINE_VERSION,
                audit_event_id=audit.id,
            )
            self._repository.add_version(version)
            draft.record.last_published_version = version_number
            draft.record.last_published_revision = expected_revision
            self._session.commit()
            self._session.refresh(version)
        except IntegrityError as exc:
            self._session.rollback()
            raise DuplicatePublishedContent(spec_id) from exc
        except Exception:
            self._session.rollback()
            raise
        return PublishedView(record=version, specification=draft.specification)

    def get_version(self, spec_id: str, version: int) -> PublishedView:
        record = self._repository.get_version(spec_id, version)
        if record is None:
            raise GenerationSpecNotFound(spec_id)
        return PublishedView(
            record=record,
            specification=GenerationSpec.model_validate(record.normalized_payload),
        )

    def clone_version(
        self,
        spec_id: str,
        version: int,
        *,
        name: str | None,
        idempotency_key: str | None = None,
    ) -> DraftView:
        published = self.get_version(spec_id, version)
        specification = published.specification
        if name is not None:
            specification = specification.model_copy(update={"name": name})
        clone_id = (
            self._idempotent_spec_id(f"clone:{spec_id}:{version}", idempotency_key)
            if idempotency_key is not None
            else None
        )
        if clone_id is not None:
            existing = self._existing_idempotent_draft(
                spec_id=clone_id,
                specification=specification,
            )
            if existing is not None:
                return existing
        try:
            record = self._add_draft(specification, spec_id=clone_id)
            self._audit(
                spec_id=record.id,
                action="clone_version",
                changes={"source_spec_id": spec_id, "source_version": version},
            )
            self._session.commit()
            self._session.refresh(record)
        except IntegrityError:
            self._session.rollback()
            if clone_id is not None:
                existing = self._existing_idempotent_draft(
                    spec_id=clone_id,
                    specification=specification,
                )
                if existing is not None:
                    return existing
            raise
        except Exception:
            self._session.rollback()
            raise
        return self._view_for_record(record)
