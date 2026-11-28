"""Portable state for the digital-friction actors at a quiescent workflow boundary.

The runner recreates the same configured agents and service bindings before restoring.
This module covers the custom digital forward path and the family helper; it does not
serialize external service clients or execute code from a checkpoint.
"""
from collections import deque
from copy import deepcopy
import math
import random

import numpy as np

from . import attribution_inference, llm_psychology, uncontrollability_calibrator


FORMAT = "digital-agent-v1"
ROLES = {"DigitalHelplessnessAgent", "FamilyHelperAgent"}
CACHES = {
    "event_appraisal": llm_psychology._EVENT_APPRAISAL_CACHE,
    "task_appraisal": llm_psychology._TASK_APPRAISAL_CACHE,
    "strategy": llm_psychology._STRATEGY_DELIBERATION_CACHE,
    "attribution": attribution_inference._ATTRIBUTION_CACHE,
    "uncontrollability": uncontrollability_calibrator._CALIBRATION_CACHE,
}


def _encode(value):
    # Ordered pairs preserve integer keys and insertion order even if the outer
    # checkpoint writer sorts JSON keys. Both matter to callers of native KV memory.
    if isinstance(value, dict):
        return {"pairs": [[_encode(k), _encode(v)] for k, v in value.items()]}
    if isinstance(value, deque):
        return {"deque": [_encode(x) for x in value], "maxlen": value.maxlen}
    if isinstance(value, tuple):
        return {"tuple": [_encode(x) for x in value]}
    if isinstance(value, list):
        return [_encode(x) for x in value]
    if value is None or type(value) in (str, bool, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return float(value)
    raise ValueError(f"Unsupported actor state value: {type(value).__name__}")


def _decode(value):
    if isinstance(value, list):
        return [_decode(x) for x in value]
    if isinstance(value, dict):
        if set(value) == {"deque", "maxlen"}:
            items, capacity = value["deque"], value["maxlen"]
            if not isinstance(items, list) or (capacity is not None and (type(capacity) is not int or capacity < len(items))):
                raise ValueError("Invalid checkpoint queue")
            return deque((_decode(x) for x in items), maxlen=capacity)
        if set(value) == {"tuple"}:
            return tuple(_decode(x) for x in value["tuple"])
        if set(value) == {"pairs"}:
            pairs = value["pairs"]
            decoded = {_decode(k): _decode(v) for k, v in pairs}
            if len(decoded) == len(pairs):
                return decoded
        raise ValueError("Invalid typed actor state")
    return _encode(value)


def _vector_rows(store):
    from qdrant_client.http.models import PointStruct
    # Local Qdrant has no snapshot API. Scrolling by UUID changes insertion
    # order and can change tied search results. Keep slots, including deletions.
    collection = store._client._client.collections[store._collection_name]
    if collection.persistent:
        raise ValueError("The actor checkpoint requires the native in-memory vector store")
    result = []
    for slot, doc_id in enumerate(collection.ids_inv):
        point = PointStruct(id=doc_id, payload=collection._get_payload(slot),
                            vector=collection._get_vectors(slot, with_vectors=True))
        result.append({"point": point.model_dump(mode="json"), "deleted": bool(collection.deleted[slot])})
    return result


def _new_vector_store(previous, rows):
    from qdrant_client.http.models import PointStruct, PointIdsList

    fresh = type(previous)(previous.embeddings)
    points = [PointStruct.model_validate(r["point"]) for r in rows]
    if len({point.id for point in points}) != len(points):
        raise ValueError("Duplicate vector document in actor checkpoint")
    if points:
        fresh._client.upsert(collection_name=fresh._collection_name, points=points)
        deleted = [p.id for p, r in zip(points, rows) if r["deleted"]]
        if deleted:
            fresh._client.delete(collection_name=fresh._collection_name, points_selector=PointIdsList(points=deleted))
    if _vector_rows(fresh) != rows:
        raise ValueError("Actor vector index failed exact round trip")
    return fresh


def _binding(agent):
    registry = getattr(agent, "_support_helper_registry", {})
    if any(helper is None or helper.id != key for key, helper in registry.items()):
        raise ValueError("Invalid live family helper binding")
    provider = getattr(agent, "paired_random_provider", None)
    return dict(id=agent.id, role=type(agent).__name__, name=agent._name,
                helper_ids=sorted(registry), pair_seed=provider.pair_seed if provider is not None else None)


async def capture_agent(agent):
    binding = _binding(agent)
    if binding["role"] not in ROLES:
        raise ValueError("Unsupported actor class at checkpoint")
    kv, stream = agent.memory.status, agent.memory.stream
    # Include fields added at runtime, including all pending goals and help exchanges.
    status = await kv.export(list(kv._data))
    return dict(version=FORMAT, **binding, status={k: _encode(v) for k, v in status.items()},
                status_order=list(status), kv_documents=deepcopy(kv._key_to_doc_id),
                kv_vectors=_vector_rows(kv._vectorstore), stream_vectors=_vector_rows(stream._vectorstore),
                stream=dict(nodes=await stream.get_all(), next_id=stream._memory_id_counter,
                            capacity=stream._memories.maxlen),
                context=_encode(agent.context),
                counters={k: getattr(agent, k) for k in ("step_count", "cognition_update") if hasattr(agent, k)},
                gather_query={k: v.model_dump(mode="json") for k, v in agent.gather_query.items()},
                gather_results=_encode(agent.gather_results))


async def restore_agent(agent, record):
    from agentsociety.agent.agent_base import GatherQuery
    from agentsociety.memory.memory import MemoryNode

    binding = _binding(agent)
    if (binding["role"] not in ROLES or record["version"] != FORMAT
            or any(record[k] != v for k, v in binding.items())):
        raise ValueError("Actor checkpoint identity, support registry or paired seed mismatch")
    kv, stream = agent.memory.status, agent.memory.stream
    order = record["status_order"]
    if len(set(order)) != len(order) or set(order) != set(record["status"]):
        raise ValueError("Invalid checkpoint status keys")
    status = {k: _decode(record["status"][k]) for k in order}
    if not set(kv._memory_config.attributes) <= set(status):
        raise ValueError("Checkpoint lacks configured status fields")
    stream_data = record["stream"]
    nodes = [MemoryNode(**deepcopy(entry)) for entry in stream_data["nodes"]]
    counter = stream_data["next_id"]
    if (type(counter) is not int or counter < 0 or stream_data["capacity"] != stream._memories.maxlen
            or [n.id for n in nodes] != list(range(max(0, counter - stream_data["capacity"]), counter))):
        raise ValueError("Invalid retained stream or stream counter")
    counters = record["counters"]
    if set(counters) != {k for k in ("step_count", "cognition_update") if hasattr(agent, k)}:
        raise ValueError("Invalid native actor counters")
    context = type(agent.context)(_decode(record["context"]))
    queries = {k: GatherQuery.model_validate(v) for k, v in record["gather_query"].items()}
    results = _decode(record["gather_results"])
    # Construct separate indexes before changing the live agent. No embedding
    # generation, clock advance or stream.add() happens during restoration.
    kv_vectors = _new_vector_store(kv._vectorstore, record["kv_vectors"])
    stream_vectors = _new_vector_store(stream._vectorstore, record["stream_vectors"])
    documents = deepcopy(record["kv_documents"])
    live_docs = {r["point"]["id"] for r in record["kv_vectors"] if not r["deleted"]}
    if not set(documents) <= set(status) or not set(documents.values()) <= live_docs:
        raise ValueError("Status document map refers to an absent record")
    kv._data, kv._key_to_doc_id, kv._vectorstore = status, documents, kv_vectors
    stream._memories = deque(nodes, maxlen=stream_data["capacity"])
    stream._memory_id_counter, stream._vectorstore = counter, stream_vectors
    # Native blocks keep references to the original context object.
    agent.context.clear()
    agent.context.update(context)
    agent.gather_query, agent.gather_results = queries, results
    for key, value in counters.items():
        setattr(agent, key, value)


def capture_worker_state():
    algorithm, keys, pos, has_gauss, cached = np.random.get_state()
    return dict(version=FORMAT, python=_encode(random.getstate()),
                numpy=[algorithm, keys.tolist(), pos, has_gauss, cached],
                model_caches={k: _encode(v) for k, v in CACHES.items()})


def restore_worker_state(record):
    if record["version"] != FORMAT or set(record["model_caches"]) != set(CACHES):
        raise ValueError("Unknown worker checkpoint version or model caches")
    python_state = _decode(record["python"])
    random.Random().setstate(python_state)
    algorithm, keys, pos, has_gauss, cached = record["numpy"]
    numpy_state = (algorithm, np.asarray(keys, dtype="uint32"), pos, has_gauss, cached)
    np.random.RandomState().set_state(numpy_state)
    caches = {k: _decode(v) for k, v in record["model_caches"].items()}
    if any(not isinstance(cache, dict) for cache in caches.values()):
        raise ValueError("Invalid worker cache state")
    for name, target in CACHES.items():
        target.clear()
        target.update(caches[name])
    random.setstate(python_state)
    np.random.set_state(numpy_state)
