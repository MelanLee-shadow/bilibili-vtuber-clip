"""Field-level checks and limits of the topic/entity graph asset: identities, atoms, dates and sources.

Split out of topic_entity_graph (with topic_entity_graph_load) so the lane validates and loads the graph without the
chat authority that the resolver half of that module needs; topic_entity_graph imports the names back."""
from __future__ import annotations

from .knowledge.topic_entity_graph_fields import MAX_TOPICS as MAX_TOPICS, TopicEntityGraphError as TopicEntityGraphError, dedupe_key as dedupe_key  # noqa: F401
