"""nav_tree — the pure tree algebra over module nav nodes (mirror of
`@primebrick/core` nav-tree.ts). Port scope: exactly what the sdk nav
derivation consumes — the kind guards and `upsert_nav_leaf`. The remaining
algebra (filter/sort/flatten/default resolution) is BE/FE territory in the
reference architecture and grows here only when a measured python consumer
needs it — never ahead of a contract surface.

Fidelity rules that are contract, not style:
- inputs are never mutated — new lists/dicts are returned along changed paths
- object key insertion order mirrors the TS object-literal order byte-for-byte
  (the conformance comparison is key-order sensitive)
- error messages are byte-exact the reference text — they are measured
  golden output, em-dashes included
"""


def is_nav_group(node):
    """Discrimination is the `kind` field, never children sniffing."""
    return node.get("kind") == "group"


def is_nav_leaf(node):
    """A leaf is any node that is not a group — absent kind or explicit 'leaf'."""
    return node.get("kind") != "group"


class NavTreeError(Exception):
    """Construction error of the nav tree algebra — carries js_name so the
    conformance testee formats it exactly like the reference `Error:` prefix."""

    js_name = "Error"


def upsert_nav_leaf(nodes, leaf, opts):
    """Mirror of upsertNavLeaf (nav-tree.ts):
    1 — in-place merge anywhere in the tree (depth-first, first href match,
        caller-injected merge policy);
    2 — insert at the fallback group_path, materializing missing groups
        through the caller-owned factory (core never invents label conventions);
    throws loud when a group path segment collides with a leaf, and when a
    group is missing with no factory provided."""
    group_path = opts["group_path"]
    merge = opts.get("merge")
    make_group = opts.get("make_group")

    # 1 — in-place merge anywhere in the tree.
    found = []

    def replace_in(scope):
        out = []
        for node in scope:
            if found:
                out.append(node)
                continue
            if is_nav_group(node):
                children = replace_in(node.get("children", []))
                if children is node.get("children", []):
                    out.append(node)
                else:
                    merged = dict(node)
                    merged["children"] = children
                    out.append(merged)
                continue
            if node.get("href") == leaf.get("href"):
                found.append(True)
                out.append(merge(node, leaf) if merge else leaf)
                continue
            out.append(node)
        return out

    replaced = replace_in(nodes)
    if found:
        return replaced

    # 2 — insert at the fallback path, materializing missing groups.
    def insert_at(scope, depth):
        if depth >= len(group_path):
            return [*scope, leaf]
        gid = group_path[depth]
        idx = next((i for i, n in enumerate(scope) if n.get("id") == gid), -1)
        if idx >= 0:
            node = scope[idx]
            if is_nav_leaf(node):
                raise NavTreeError(
                    f'upsertNavLeaf: group path segment "{gid}" collides with a LEAF — '
                    "a leaf can never become a container"
                )
            next_scope = list(scope)
            merged = dict(node)
            merged["children"] = insert_at(node.get("children", []), depth + 1)
            next_scope[idx] = merged
            return next_scope
        if not make_group:
            raise NavTreeError(
                f'upsertNavLeaf: group "{gid}" missing at path "{"/".join(group_path)}" and no make_group '
                "factory provided — core never invents label conventions, the caller owns them"
            )
        path_slice = list(group_path[: depth + 1])
        materialized = make_group(gid, path_slice)
        with_children = dict(materialized)
        with_children["children"] = insert_at(materialized.get("children", []), depth + 1)
        return [*scope, with_children]

    return insert_at(list(nodes), 0)
