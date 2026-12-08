"""Foreign-key graph of a schema, used to connect retrieved tables with exact join conditions."""

from __future__ import annotations

from dataclasses import dataclass

import networkx as nx

from app.schema.models import ForeignKey, Schema


@dataclass
class JoinPlan:
    tables: list[str]  # retrieved tables + bridge tables, in a stable order
    bridges: list[str]  # tables added only to connect others
    joins: list[ForeignKey]  # edges of the connecting tree
    disconnected: list[str]  # retrieved tables that cannot be reached from the others
    dialect: str = "sqlite"

    @property
    def conditions(self) -> list[str]:
        return [j.sql(self.dialect) for j in self.joins]


class SchemaGraph:
    def __init__(self, schema: Schema):
        self.schema = schema
        self.g = nx.Graph()
        for t in schema.tables:
            self.g.add_node(t.name)
        for fk in schema.foreign_keys:
            # Declared keys are preferred over inferred ones when several paths exist.
            w = 1.5 if fk.inferred else 1.0
            existing = self.g.get_edge_data(fk.table, fk.ref_table)
            if existing is None or existing["weight"] > w:
                self.g.add_edge(fk.table, fk.ref_table, weight=w, fk=fk)

    def neighbors(self, table: str) -> list[str]:
        return list(self.g.neighbors(table)) if table in self.g else []

    def connect(self, tables: list[str], max_bridge: int = 4) -> JoinPlan:
        """Approximate Steiner tree: grow a tree from the best-ranked table, each step
        attaching the closest remaining table through its shortest weighted path.

        ``tables`` should be ordered by retrieval score; the first is the root.
        """
        tables = [t for t in dict.fromkeys(tables) if t in self.g]
        if not tables:
            return JoinPlan([], [], [], [], self.schema.dialect)
        tree_nodes = {tables[0]}
        edges: list[tuple[str, str]] = []
        remaining = tables[1:]
        disconnected: list[str] = []
        while remaining:
            best = None  # (cost, target, path)
            for target in remaining:
                for src in tree_nodes:
                    try:
                        cost, path = nx.single_source_dijkstra(self.g, src, target, weight="weight")
                    except nx.NetworkXNoPath:
                        continue
                    if best is None or cost < best[0]:
                        best = (cost, target, path)
            if best is None:
                disconnected.extend(remaining)
                break
            _, target, path = best
            if len(path) - 2 > max_bridge:  # path too long to be a sensible join
                disconnected.append(target)
                remaining.remove(target)
                continue
            for a, b in zip(path, path[1:], strict=False):
                if b not in tree_nodes or a not in tree_nodes:
                    edges.append((a, b))
                tree_nodes.update((a, b))
            remaining.remove(target)

        ordered = tables + sorted(tree_nodes - set(tables))
        bridges = [t for t in ordered if t not in tables]
        joins = [self.g.edges[a, b]["fk"] for a, b in edges]
        return JoinPlan(
            tables=[t for t in ordered if t not in disconnected],
            bridges=bridges,
            joins=joins,
            disconnected=disconnected,
            dialect=self.schema.dialect,
        )
