"""Strict, source-free metadata for evidence-v2 retrieval provenance."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


# Explicit identifiers for the implemented, opt-in evaluation paths.  A job
# must select its version on insertion; this registry does not enable a writer.
# Each tuple is (item method, allowed contributors, requires model, nonempty).
ALGORITHMS = {
    'symbol-only-v1': ('symbol', frozenset({'symbol'}), False, False),
    'lexical-symbol-rrf-v1': ('fused', frozenset({'keyword', 'symbol'}), False, True),
    'lexical-symbol-context-rrf-v1': ('fused', frozenset({'keyword', 'symbol', 'structural'}), False, True),
    'p3c-semantic-v1': ('semantic', frozenset({'semantic'}), True, True),
    'p3c-lex-sem-rrf-v1': ('fused', frozenset({'keyword', 'semantic'}), True, True),
    'p3c-lex-sym-sem-rrf-v1': ('fused', frozenset({'keyword', 'symbol', 'semantic'}), True, True),
}


def validate_algorithm(value):
    """Refuse unknown versions, including when a result contains no items."""
    if not isinstance(value, str) or value not in ALGORITHMS:
        raise ValueError('invalid_retrieval_algorithm')
    return ALGORITHMS[value]


class Contributor(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    method: Literal['keyword', 'symbol', 'semantic', 'structural']
    query_id: str = Field(min_length=1, max_length=40, pattern=r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
    rank: int = Field(ge=1, le=100)


class EmbeddingIdentity(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    provider: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9][A-Za-z0-9._/-]*$')
    model: str = Field(min_length=1, max_length=150, pattern=r'^[A-Za-z0-9][A-Za-z0-9._/-]*$')
    version: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9][A-Za-z0-9._/:-]*$')
    revision: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9][A-Za-z0-9._/-]*$')
    dimensions: int = Field(ge=1, le=2000)
    normalization: Literal['l2', 'none']
    representation_contract: str = Field(pattern=r'^[0-9a-f]{64}$')


class RetrievalProvenance(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: Literal['retrieval-provenance-v1']
    algorithm: str = Field(min_length=1, max_length=30, pattern=r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
    contributors: list[Contributor] = Field(min_length=1, max_length=8)
    embedding: EmbeddingIdentity | None = None

    @model_validator(mode='after')
    def check_contributors(self):
        identities = [(source.method, source.query_id) for source in self.contributors]
        if len(set(identities)) != len(identities):
            raise ValueError('duplicate retrieval contributor')
        if 'semantic' in {source.method for source in self.contributors} and self.embedding is None:
            raise ValueError('semantic embedding identity mismatch')
        return self


def validated_provenance(value, *, method: str, algorithm: str) -> dict:
    """Validate the method, pinned algorithm and contribution/model claims."""
    try:
        expected_method, allowed, requires_model, _ = validate_algorithm(algorithm)
        parsed = RetrievalProvenance.model_validate(value)
    except (ValidationError, ValueError, TypeError):
        raise ValueError('invalid_retrieval_provenance') from None
    methods = {item.method for item in parsed.contributors}
    if (parsed.algorithm != algorithm or method != expected_method or not methods.issubset(allowed)
            or (method != 'fused' and methods != {method})
            or (parsed.embedding is not None) != requires_model):
        raise ValueError('invalid_retrieval_provenance')
    return parsed.model_dump(mode='json')
