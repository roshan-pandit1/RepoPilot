"""Explicitly opted-in local MiniLM development capture; never a normal test.

Run only in a newly marked PostgreSQL database under the reviewed macOS sandbox
profile denying outbound traffic except its disposable localhost database port.
This file must not be used to process other source or model artifacts.
"""
import ctypes
import errno
import hashlib
import json
import math
import os
import platform
import resource
import socket
import time
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select

from app.domain.models import (AuthSession, ChunkEmbedding, CodeChunk, CodeSnapshot, EmbeddingCache, EmbeddingJob,
                               IndexedFile, InvestigationEvidence, InvestigationEvidenceManifest, InvestigationJob,
                               Repository, now)
from app.evaluation.git_source import GitSource
from app.evaluation.issue_report import verify_dataset
from app.evaluation.phase3c_semantic import ModelIdentity, SourceScope, build_variant, retrieve_semantic
from app.evaluation.phase3d_comparison import compare
from app.evaluation.phase3d_report import make_report, write_private_report
from app.modules.ingestion.citations import github_citation
from app.modules.ingestion.code_collect import collect_source
from app.modules.ingestion.code_persistence import publish_snapshot
from app.modules.ingestion.code_snapshot import plan_snapshot
from app.modules.ingestion.embeddings import configured_provider
from app.modules.ingestion.local_embeddings import _artifact
from app.modules.investigation.query_builder import build_queries_for_version
from app.modules.investigation.retrieval import (InvalidEvidence, fingerprint_chunk, load_verified_evidence, readable_snapshot,
                                                  record_evidence_manifest, retrieve_candidates)
from app.workers.tasks import process_embedding
from evaluation.fixtures.phase3a_validate_manifest import MANIFEST, validate
from test_auth_enrollment import csrf, github_auth  # noqa: F401
from test_issue_context import setup_issue
from test_phase3a_capture_pg import DATASET_SHA256, _target_and_output

COMMIT = '30705da4c044192cab4ac207e253ab8e8a1bd100'
TREE = 'beac4e3116133a810f679761e17a7441fa77c2d7'
REVISION = '855bcf54d21334332f75db10bdd48970ff0ef547'
MODEL_HASH = '6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452'
TOKENIZER_HASH = 'be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037'


def verify_network_fence():
    """Reject before source access without a macOS sandbox and denied canaries.

    The externally reviewed launcher is responsible for the exact localhost-only
    sandbox profile. The generic sandbox check and canaries cannot establish the
    full profile's rules by themselves; they are defense-in-depth checks.
    """
    if platform.system() != 'Darwin':
        raise RuntimeError('phase3d_requires_reviewed_macos_sandbox')
    try:
        check = ctypes.CDLL(None).sandbox_check
        check.restype = ctypes.c_int
        if check(os.getpid(), b'network-outbound', 0) != 1:
            raise RuntimeError('phase3d_network_sandbox_unavailable')
        for family, address in ((socket.AF_INET, ('203.0.113.1', 443)),
                                (socket.AF_INET6, ('2001:db8::1', 443))):
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.settimeout(.5)
                if probe.connect_ex(address) not in {errno.EPERM, errno.EACCES}:
                    raise RuntimeError('phase3d_network_sandbox_unverified')
    except (AttributeError, OSError):
        raise RuntimeError('phase3d_network_sandbox_unavailable') from None


def verify_provider():
    """Hash artifacts and verify their local graph/tokenizer contract before source."""
    provider = configured_provider()
    if (provider.provider != 'local-onnx' or provider.model != 'sentence-transformers/all-MiniLM-L6-v2'
            or provider.revision != REVISION or provider.tokenizer_revision != REVISION
            or provider.dimensions != 384 or provider.model_sha256 != MODEL_HASH
            or provider.tokenizer_sha256 != TOKENIZER_HASH):
        raise RuntimeError('phase3d_model_identity_mismatch')
    provider.available()
    # Import and initialize only after the network fence and artifact checks.
    os.environ['ORT_DISABLE_TELEMETRY'] = '1'
    import onnxruntime as ort
    from tokenizers import Tokenizer
    ort.disable_telemetry_events()
    graph = ort.InferenceSession(_artifact(provider.root, 'model.onnx', MODEL_HASH, 800_000_000),
                                 providers=['CPUExecutionProvider'])
    inputs, outputs = graph.get_inputs(), graph.get_outputs()
    if ({item.name for item in inputs} != {'input_ids', 'attention_mask', 'token_type_ids'}
            or any(item.type != 'tensor(int64)' or len(item.shape) != 2 for item in inputs)
            or len(outputs) != 1 or outputs[0].name != 'last_hidden_state'
            or outputs[0].type != 'tensor(float)' or len(outputs[0].shape) != 3
            or outputs[0].shape[2] != 384 or graph.get_providers() != ['CPUExecutionProvider']):
        raise RuntimeError('phase3d_model_graph_mismatch')
    tokenizer = Tokenizer.from_str(_artifact(provider.root, 'tokenizer.json', TOKENIZER_HASH, 20_000_000).decode('utf-8'))
    if any(tokenizer.token_to_id(name) != value for name, value in
           (('[PAD]', 0), ('[UNK]', 100), ('[CLS]', 101), ('[SEP]', 102))):
        raise RuntimeError('phase3d_tokenizer_mismatch')
    tokenizer.no_truncation()
    tokenizer.no_padding()
    smoke = provider.embed(['A deliberately synthetic sample.', 'Another synthetic sample.']).vectors
    if len(smoke) != 2 or any(len(vector) != 384 or not math.isclose(math.hypot(*vector), 1, abs_tol=1e-5)
                              for vector in smoke):
        raise RuntimeError('phase3d_model_smoke_failed')
    return provider, tokenizer


def test_approved_minilm_development_capture(request):
    if os.environ.get('RP_PHASE3D_REAL_CAPTURE') != '1':
        pytest.skip('requires explicit approved local model and isolated real-source capture')
    if os.environ.get('RP_PHASE3D_APPROVED_COMMIT') != COMMIT:
        raise RuntimeError('phase3d_source_approval_mismatch')
    verify_network_fence()
    root, output = _target_and_output()  # Guarded empty disposable DB; before requesting destructive fixtures.
    if output.parent.stat().st_mode & 0o077:
        raise RuntimeError('phase3d_output_directory_not_private')
    raw = (root / 'apps/api/evaluation/issue-report-v1.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != DATASET_SHA256:
        raise RuntimeError('phase3d_dataset_mismatch')
    dataset, frozen = json.loads(raw), validate()
    if dataset['commit_sha'] != COMMIT or dataset['source_tree_sha'] != TREE or len(dataset['cases']) != 19:
        raise RuntimeError('phase3d_dataset_mismatch')
    provider, tokenizer = verify_provider()  # Synthetic smoke only; source not yet accessed.
    provenance = verify_dataset(dataset, root)
    source = GitSource(root, COMMIT, dataset['repository'])
    plan = plan_snapshot(source, '', dataset['repository'])
    collection = collect_source(source, '', dataset['repository'], plan)
    if plan.commit_sha != COMMIT or not collection.files:
        raise RuntimeError('phase3d_source_scope_mismatch')
    files = {item.path: item for item in collection.files}
    skipped = [{'path': item['path'], 'reason': 'not_selected_or_screened'} for item in source.entries
               if item['path'] not in files]
    # Source selection and screening are conservative but not a complete secret detector.
    cases = [{'id': item['issue_id'], 'title': item['title'], 'body': item['body'][:4000]}
             for item in dataset['cases']]
    labels = {row['case_id']: row for row in json.loads(MANIFEST.read_bytes())['cases']}
    if set(labels) != {row['id'] for row in cases}:
        raise RuntimeError('phase3d_case_scope_mismatch')
    client, factory, github = (request.getfixturevalue(name) for name in ('client', 'factory', 'github_auth'))
    github.repositories = lambda token, installation_id: [{'id': 902, 'full_name': dataset['repository'],
                                                            'private': False}]
    setup_issue(client, github)
    with factory.begin() as db:
        repo = db.get(Repository, 902)
        if not repo or repo.full_name != dataset['repository'] or not repo.enabled:
            raise RuntimeError('phase3d_repository_scope_mismatch')
        snapshot = publish_snapshot(db, repo, plan, collection)
        scope = SourceScope(snapshot.id, repo.id, repo.tenant_id, COMMIT, repo.full_name)
    response = client.post('/v1/repositories/902/embeddings', headers=csrf(client))
    if response.status_code != 202:
        raise RuntimeError('phase3d_embedding_job_rejected')
    started = time.perf_counter()
    process_embedding(response.json()['job_id'], factory, github, provider)
    indexing_ms = (time.perf_counter() - started) * 1000
    with factory() as db:
        job = db.get(EmbeddingJob, response.json()['job_id'])
        if (not job or job.status != 'completed' or job.total_chunks != job.completed_chunks
                or job.snapshot_id != scope.snapshot_id):
            raise RuntimeError('phase3d_embedding_job_incomplete')
        chunk_count = job.completed_chunks
        chunk_rows = db.execute(select(CodeChunk, IndexedFile).join(IndexedFile, CodeChunk.file_id == IndexedFile.id)
            .where(IndexedFile.snapshot_id == scope.snapshot_id).order_by(CodeChunk.id)).all()
        eligible = [item.source_text for item, _ in chunk_rows if item.source_text.strip()]
        source_fingerprints = [{'chunk_id': item.id, 'path': file.path, 'start_line': item.start_line,
            'end_line': item.end_line, 'fingerprint': fingerprint_chunk(item, file)}
            for item, file in chunk_rows if item.source_text.strip()]
        if len(eligible) != chunk_count:
            raise RuntimeError('phase3d_embedding_count_mismatch')
        truncated = sum(len(item.ids) > 256 for item in tokenizer.encode_batch(eligible))
        storage = db.execute(select(func.count(EmbeddingCache.id), func.sum(func.pg_column_size(EmbeddingCache.vector)))
                             .where(EmbeddingCache.repository_id == scope.repository_id,
                                    EmbeddingCache.tenant_id == scope.tenant_id)).one()
        linked = db.scalar(select(func.count(ChunkEmbedding.chunk_id)).where(
            ChunkEmbedding.repository_id == scope.repository_id, ChunkEmbedding.tenant_id == scope.tenant_id))
    identity = ModelIdentity(provider.provider, provider.model, provider.version, provider.revision,
                             provider.dimensions, provider.contract, provider.normalization)
    # A second job for the same source and contract must use only the existing
    # cached vectors. A provider call here is a failure, never a fake vector.
    second = client.post('/v1/repositories/902/embeddings', headers=csrf(client))
    if second.status_code != 202 or second.json()['job_id'] == response.json()['job_id']:
        raise RuntimeError('phase3d_cache_reuse_job_rejected')
    original_embed = provider.embed
    def unexpected_embed(_inputs):
        raise RuntimeError('phase3d_cache_reuse_failed')
    provider.embed = unexpected_embed
    try:
        process_embedding(second.json()['job_id'], factory, github, provider)
    finally:
        provider.embed = original_embed
    with factory() as db:
        reuse = db.get(EmbeddingJob, second.json()['job_id'])
        if (not reuse or reuse.status != 'completed' or reuse.completed_chunks != chunk_count
                or db.scalar(select(func.count(EmbeddingCache.id)).where(
                    EmbeddingCache.repository_id == scope.repository_id,
                    EmbeddingCache.tenant_id == scope.tenant_id)) != storage[0]):
            raise RuntimeError('phase3d_cache_reuse_failed')
    queries, query_ms = {}, {}
    for case in cases:
        query = (case['title'] + '\n' + case['body']).strip()
        started = time.perf_counter()
        queries[case['id']] = provider.embed_query(query).vectors[0]
        query_ms[case['id']] = (time.perf_counter() - started) * 1000
    # Record SQL duration per trial, including all application SQL rather than
    # pretending this is only the vector-index operation.
    engine, active, sql_times = factory.kw['bind'], {}, {}
    def before(_conn, _cursor, _statement, _parameters, context, _executemany):
        context._phase3d_started = time.perf_counter()
    def after(_conn, _cursor, _statement, _parameters, context, _executemany):
        if active:
            active['sql_ms'] += (time.perf_counter() - context._phase3d_started) * 1000
    def observe(name, case, function):
        active.update(name=name, case=case['id'], sql_ms=0.0)
        try:
            return function(case)
        finally:
            sql_times.setdefault(name, []).append(active['sql_ms'])
            active.clear()
    event.listen(engine, 'before_cursor_execute', before)
    event.listen(engine, 'after_cursor_execute', after)
    try:
        trials = compare(factory, cases, scope=scope, identity=identity, query_vectors=queries, observer=observe)
    finally:
        event.remove(engine, 'before_cursor_execute', before)
        event.remove(engine, 'after_cursor_execute', after)
    # Repeat the same cases once with local query embedding inside each timed
    # semantic trial. Verify each freshly generated vector matches the vector
    # used by the retrieval call. This measures model plus retrieval together.
    e2e_embedding_ms = {}
    def observe_e2e(name, case, function):
        if name.startswith('p3c-'):
            started = time.perf_counter()
            vector = provider.embed_query((case['title'] + '\n' + case['body']).strip()).vectors[0]
            elapsed = (time.perf_counter() - started) * 1000
            if any(abs(left - right) > 1e-6 for left, right in zip(vector, queries[case['id']], strict=True)):
                raise RuntimeError('phase3d_query_embedding_not_reproducible')
            e2e_embedding_ms.setdefault(name, []).append(elapsed)
        return function(case)
    e2e_trials = compare(factory, cases, scope=scope, identity=identity, query_vectors=queries,
                         repetitions=1, observer=observe_e2e)
    entries = {item['path']: item for item in source.entries}
    blobs = {}
    def materialize(candidate):
        with factory() as db:
            chunk, file = db.get(CodeChunk, candidate.chunk_id), db.get(IndexedFile, candidate.file_id)
            if not chunk or not file or chunk.file_id != file.id or file.snapshot_id != scope.snapshot_id:
                raise RuntimeError('phase3d_candidate_scope_mismatch')
            if (chunk.tenant_id, file.tenant_id, chunk.repository_id, file.repository_id) != (
                    scope.tenant_id, scope.tenant_id, scope.repository_id, scope.repository_id):
                raise RuntimeError('phase3d_candidate_scope_mismatch')
            entry = entries[file.path]
            if file.path not in blobs:
                blobs[file.path] = source.blob('', scope.full_name, entry['sha'], entry['size'])
            blob = blobs[file.path]
            lines = blob.decode('utf-8').splitlines(keepends=True)
            if (hashlib.sha256(blob).hexdigest() != file.content_hash
                    or not 1 <= chunk.start_line <= chunk.end_line <= len(lines)
                    or chunk.source_text != ''.join(lines[chunk.start_line - 1:chunk.end_line])
                    or fingerprint_chunk(chunk, file) != candidate.chunk_fingerprint):
                raise RuntimeError('phase3d_candidate_source_mismatch')
            return {'chunk_id': chunk.id, 'path': file.path, 'symbol': chunk.symbol,
                'start_line': chunk.start_line, 'end_line': chunk.end_line,
                'fingerprint': candidate.chunk_fingerprint, 'commit_sha': COMMIT,
                'url': github_citation(scope.full_name, COMMIT, file.path, chunk.start_line, chunk.end_line),
                'citation_valid': True}
    score_cases = [{'id': case['id'], 'category': labels[case['id']]['category'],
                    'relevance': labels[case['id']]['labels'], 'judgment_complete': False}
                   for case in cases]
    report = make_report(cases=score_cases, trials=trials, repository=scope.full_name,
                         commit=COMMIT, materialize=materialize)
    end_to_end = make_report(cases=score_cases, trials=e2e_trials, repository=scope.full_name,
                             commit=COMMIT, materialize=materialize)
    report['end_to_end_trials'] = end_to_end['trials']
    report['end_to_end_timing'] = end_to_end['direct_retrieval']
    report['configuration'] = {'dataset_sha256': frozen['manifest_sha256'], 'split_sha256': frozen['split_sha256'],
        'tree': provenance['source_tree_sha'], 'model': provider.model, 'revision': provider.revision,
        'contract': provider.contract, 'model_sha256': MODEL_HASH, 'tokenizer_sha256': TOKENIZER_HASH,
        'dimensions': provider.dimensions, 'source_files': len(files), 'source_chunks': chunk_count,
        'screened_files': skipped, 'plan_skipped_count': plan.skipped_files,
        'source_inventory': [{'path': item.path, 'content_sha256': item.content_hash} for item in collection.files],
        'source_fingerprints': source_fingerprints,
        'model_token_limit': 256, 'truncated_chunks': truncated, 'linked_embeddings': linked,
        'unique_cached_vectors': storage[0], 'pg_vector_column_bytes': storage[1],
        'embedding_job_ms': indexing_ms, 'chunk_embeddings_per_second': chunk_count / (indexing_ms / 1000),
        'query_embedding_ms': query_ms, 'end_to_end_query_embedding_ms_by_variant': e2e_embedding_ms,
        'query_truncated_count': sum(len(tokenizer.encode((case['title'] + '\n' + case['body']).strip()).ids) > 256
                                     for case in cases), 'sql_execute_ms_by_variant': sql_times,
        'process_peak_rss': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        'process_peak_rss_unit': 'bytes', 'independent_labels': 0}
    report['limitations'] += ['End-to-end timings use one repeated fresh query embedding per semantic variant and case; '
        'the matching precomputed vector is then used for retrieval after equality verification.',
        'SQL execute timings include all retrieval SQL; they are not solely vector-scan time.',
        'File screening does not guarantee absence of secrets.',
        'Peak RSS includes fixture setup and is not a hard memory limit.']
    # Test-only evidence-v2 path. It records observed source ranks from a real
    # lexical/semantic fusion; it does not enable a production evidence writer.
    case = cases[0]
    lexical = retrieve_candidates(factory, queries=build_queries_for_version('terms-v2', case['title'], case['body'], [], 3),
        snapshot_id=scope.snapshot_id, repository_id=scope.repository_id, tenant_id=scope.tenant_id,
        commit=scope.commit, full_name=scope.full_name, per_query_limit=10, evidence_limit=20,
        ranking_context=(case['title'], case['body']))
    semantic = retrieve_semantic(factory, identity=identity, query_vector=queries[case['id']],
        snapshot_id=scope.snapshot_id, repository_id=scope.repository_id, tenant_id=scope.tenant_id,
        commit=scope.commit, full_name=scope.full_name)
    fused = build_variant(factory, 'p3c-lex-sem-rrf-v1', scope=scope, semantic=semantic, lexical=lexical)
    if not fused.results:
        raise RuntimeError('phase3d_no_fused_evidence')
    lexical_by_id = {candidate.chunk_id: candidate for candidate in lexical}
    embedding = {'provider': identity.provider, 'model': identity.model, 'version': identity.version,
                 'revision': identity.revision, 'dimensions': identity.dimensions,
                 'normalization': identity.normalization, 'representation_contract': identity.contract}
    job_id = str(uuid4())
    with factory.begin() as db:
        session = db.scalar(select(AuthSession).where(AuthSession.tenant_id == scope.tenant_id).limit(1))
        if not session:
            raise RuntimeError('phase3d_session_unavailable')
        job = InvestigationJob(id=job_id, repository_id=scope.repository_id, tenant_id=scope.tenant_id,
            user_id=session.user_id, session_hash=session.id_hash, issue_id=990, issue_number=5,
            operation='code_evidence', snapshot_id=scope.snapshot_id, snapshot_commit_sha=scope.commit,
            source_repository_name=scope.full_name, query_version=fused.version,
            evidence_manifest_version='evidence-v2', query_limit=3, per_query_limit=10,
            evidence_limit=20, query_body_limit=4000, issue_updated_at=now(), context_retrieved_at=now(),
            status='running')
        db.add(job)
        db.flush()
        for rank, result in enumerate(fused.results, 1):
            candidate = result.candidate
            contributors = [{'method': 'keyword' if method == 'lexical' else method,
                'query_id': lexical_by_id[candidate.chunk_id].query_id if method == 'lexical' else 'phase3c_semantic',
                'rank': source_rank} for method, source_rank in result.source_ranks]
            metadata = {'version': 'retrieval-provenance-v1', 'algorithm': fused.version,
                        'contributors': contributors, 'embedding': embedding}
            db.add(InvestigationEvidence(id=str(uuid4()), job_id=job_id, snapshot_id=scope.snapshot_id,
                repository_id=scope.repository_id, tenant_id=scope.tenant_id, chunk_id=candidate.chunk_id,
                rank=rank, query_id=candidate.query_id, query_hash=candidate.query_hash,
                query_rank=candidate.query_rank, chunk_fingerprint=candidate.chunk_fingerprint,
                method='fused', retrieval_provenance=metadata))
        db.flush()
        record_evidence_manifest(db, job, db.get(CodeSnapshot, scope.snapshot_id))
        job.status, job.completed_at = 'completed', now()
    with factory() as db:
        job = db.get(InvestigationJob, job_id)
        rows = load_verified_evidence(db, job, readable_snapshot(db, job, allow_historical=True))
        manifest = db.get(InvestigationEvidenceManifest, job_id)
        if manifest.version != 'evidence-v2' or len(rows) != len(fused.results):
            raise RuntimeError('phase3d_manifest_invalid')
        for rank, ((item, _, _), result) in enumerate(zip(rows, fused.results, strict=True), 1):
            if (item.rank != rank or item.chunk_id != result.candidate.chunk_id
                    or item.retrieval_provenance['embedding'] != embedding):
                raise RuntimeError('phase3d_provenance_invalid')
        manifest_digest = manifest.digest
    # This copy is a disposable test snapshot; never change a historical database.
    with factory.begin() as db:
        db.get(CodeSnapshot, scope.snapshot_id).published = False
    with factory() as db:
        job = db.get(InvestigationJob, job_id)
        if len(load_verified_evidence(db, job, readable_snapshot(db, job, allow_historical=True))) != len(fused.results):
            raise RuntimeError('phase3d_historical_reopening_failed')
    with factory.begin() as db:
        item = db.scalar(select(InvestigationEvidence).where(InvestigationEvidence.job_id == job_id)
                         .order_by(InvestigationEvidence.rank))
        changed = deepcopy(item.retrieval_provenance)
        changed['contributors'][0]['rank'] += 1
        item.retrieval_provenance = changed
        db.flush()
        job = db.get(InvestigationJob, job_id)
        with pytest.raises(InvalidEvidence):
            load_verified_evidence(db, job, db.get(CodeSnapshot, scope.snapshot_id))
    report['evidence_v2_test_only'] = {'case_id': case['id'], 'algorithm': fused.version,
        'evidence_count': len(fused.results), 'manifest_digest': manifest_digest,
        'actual_model_identity': embedding, 'historical_reopening': 'passed',
        'tampered_contributor_rank': 'rejected'}
    write_private_report(output.parent, output.name, report)
