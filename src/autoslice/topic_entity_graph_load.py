"""Schema validation and bounded loading of the topic/entity graph asset.

Split out of topic_entity_graph so the lane loads the graph without the chat authority that the resolver half of
that module needs; topic_entity_graph imports the names back."""
from __future__ import annotations

from .knowledge.topic_entity_graph_load import validate_topic_entity_graph as validate_topic_entity_graph, load_topic_entity_graph as load_topic_entity_graph
