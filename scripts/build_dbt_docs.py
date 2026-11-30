"""Build a readable, offline dbt docs page from dbt's manifest.json and catalog.json.

Run `dbt docs generate` in the Airflow container and copy both files to dbt/target first
(see .claude/docs/walkthrough.md, A8). The page needs no network and opens from file://.

    uv run python scripts/build_dbt_docs.py

Prints every model, source, seed or column without a description, and every column that is
declared in yml but missing in the database, and then exits 1 (CI gates on it).
"""

import argparse
import html
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

LAYERS = {
    "bronze": "Bronze",
    "silver": "Silver",
    "gold": "Gold",
    "seed": "Seeds",
}
NO_DESC = '<span class="warn">no description</span>'
NODE_W, NODE_H, COL_GAP, ROW_GAP, PAD = 226, 28, 44, 10, 12


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def inline_md(text: str) -> str:
    """Escape, then render `code` and **bold**."""
    out = esc(text)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    return re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)


def render_md(text: str) -> str:
    """Small markdown subset: headings, paragraphs, - and 1. lists, inline code and bold."""
    parts: list[str] = []
    para: list[str] = []
    list_tag = ""

    def flush_para() -> None:
        if para:
            parts.append(f"<p>{inline_md(' '.join(para))}</p>")
            para.clear()

    def close_list() -> None:
        nonlocal list_tag
        if list_tag:
            parts.append(f"</{list_tag}>")
            list_tag = ""

    for raw in text.strip().splitlines():
        line = raw.strip()
        heading = re.match(r"(#{1,3})\s+(.*)", line)
        item = re.match(r"(-|\d+\.)\s+(.*)", line)
        if not line:
            flush_para()
            close_list()
        elif heading:
            flush_para()
            close_list()
            level = len(heading.group(1)) + 1  # the page title is the only h1
            parts.append(f"<h{level}>{inline_md(heading.group(2))}</h{level}>")
        elif item:
            flush_para()
            tag = "ul" if item.group(1) == "-" else "ol"
            if list_tag != tag:
                close_list()
                parts.append(f"<{tag}>")
                list_tag = tag
            parts.append(f"<li>{inline_md(item.group(2))}</li>")
        else:
            close_list()
            para.append(line)
    flush_para()
    close_list()
    return "\n".join(parts)


def anchor(uid: str) -> str:
    return "n-" + re.sub(r"[^A-Za-z0-9_-]", "-", uid)


def test_label(meta: dict) -> str:
    name, kwargs = meta["name"], meta.get("kwargs", {})
    if name == "relationships":
        to = re.sub(r"ref\('([^']+)'\)", r"\1", str(kwargs.get("to", "")))
        return f"→ {to}.{kwargs.get('field', '')}"
    if name == "accepted_values":
        return "in (" + ", ".join(str(v) for v in kwargs.get("values", [])) + ")"
    if name == "unique_combination":
        return "unique (" + ", ".join(kwargs.get("columns", [])) + ")"
    args = [f"{k}={v}" for k, v in kwargs.items() if k not in ("model", "column_name")]
    return name + (f" ({', '.join(args)})" if args else "")


def load_nodes(manifest: dict, catalog: dict) -> dict[str, dict]:
    """Models, seeds and sources with columns, tests, parents and children."""
    nodes: dict[str, dict] = {}
    for uid, n in list(manifest["nodes"].items()) + list(manifest["sources"].items()):
        kind = n["resource_type"]
        if kind not in ("model", "seed", "source"):
            continue
        cat = (catalog["sources"] if kind == "source" else catalog["nodes"]).get(uid, {})
        layer = "seed" if kind == "seed" else n["schema"]
        nodes[uid] = {
            "uid": uid,
            "name": n["name"] if kind != "source" else f"{n['source_name']}.{n['name']}",
            "short": n["name"],
            "kind": kind,
            "layer": layer if layer in LAYERS else "gold",
            "materialized": "source" if kind == "source" else n["config"].get("materialized"),
            "relation": f"{n['schema']}.{n.get('alias') or n.get('identifier') or n['name']}",
            "description": n.get("description", "").strip(),
            "yml_columns": {c.lower(): v for c, v in n.get("columns", {}).items()},
            "db_columns": sorted(cat.get("columns", {}).values(), key=lambda c: c["index"]),
            "in_catalog": bool(cat),
            "raw_code": n.get("raw_code", "") if kind == "model" else "",
            "path": n.get("original_file_path", ""),
            "parents": [p for p in n.get("depends_on", {}).get("nodes", [])],
            "children": [],
            "column_tests": defaultdict(list),
            "model_tests": [],
            "unit_tests": [],
        }

    for uid, n in nodes.items():
        n["parents"] = [p for p in n["parents"] if p in nodes]
        for p in n["parents"]:
            nodes[p]["children"].append(uid)

    for t in manifest["nodes"].values():
        if t["resource_type"] != "test":
            continue
        meta = t.get("test_metadata")
        if not meta:  # singular test: show it on every node it reads
            for dep in t["depends_on"]["nodes"]:
                if dep in nodes:
                    nodes[dep]["model_tests"].append(t["name"])
            continue
        target = nodes.get(t.get("attached_node") or "")
        if target is None:
            continue
        label = test_label(meta)
        column = t.get("column_name")
        if column:
            target["column_tests"][column.lower()].append(label)
        else:
            target["model_tests"].append(label)

    project = manifest["metadata"].get("project_name") or ""
    for u in manifest.get("unit_tests", {}).values():
        uid = f"model.{u.get('package_name', project)}.{u['model']}"
        if uid in nodes:
            nodes[uid]["unit_tests"].append((u["name"], u.get("description", "").strip()))
    return nodes


def check_docs(nodes: dict[str, dict]) -> list[str]:
    problems = []
    for n in sorted(nodes.values(), key=lambda n: n["name"]):
        if not n["description"]:
            problems.append(f"{n['name']}: no description")
        if not n["in_catalog"]:
            problems.append(f"{n['name']}: not in catalog (not built?)")
            continue
        db = {c["name"].lower() for c in n["db_columns"]}
        for c in n["db_columns"]:
            col = n["yml_columns"].get(c["name"].lower())
            if not col or not col.get("description", "").strip():
                problems.append(f"{n['name']}.{c['name']}: no description")
        for name in n["yml_columns"]:
            if name not in db:
                problems.append(f"{n['name']}.{name}: declared in yml, not in database")
    return problems


def layout(nodes: dict[str, dict]) -> dict[str, tuple[float, float]]:
    """Column = longest path from a root; rows ordered by the mean row of the parents."""
    depth: dict[str, int] = {}

    def depth_of(uid: str) -> int:
        if uid not in depth:
            parents = nodes[uid]["parents"]
            depth[uid] = 1 + max(map(depth_of, parents)) if parents else 0
        return depth[uid]

    columns: dict[int, list[str]] = defaultdict(list)
    for uid in nodes:
        columns[depth_of(uid)].append(uid)

    rank: dict[str, float] = {}
    pos: dict[str, tuple[float, float]] = {}
    for d in sorted(columns):
        if d == 0:
            order = sorted(
                columns[d],
                key=lambda u: (nodes[u]["kind"] != "source", not nodes[u]["children"], u),
            )
        else:
            order = sorted(
                columns[d],
                key=lambda u: (
                    sum(rank[p] for p in nodes[u]["parents"]) / len(nodes[u]["parents"]),
                    u,
                ),
            )
        for i, uid in enumerate(order):
            rank[uid] = i
            pos[uid] = (PAD + d * (NODE_W + COL_GAP), PAD + i * (NODE_H + ROW_GAP))
    return pos


def lineage_svg(nodes: dict[str, dict]) -> str:
    pos = layout(nodes)
    width = max(x for x, _ in pos.values()) + NODE_W + PAD
    height = max(y for _, y in pos.values()) + NODE_H + PAD
    edges, boxes = [], []
    for uid, n in nodes.items():
        for p in n["parents"]:
            x1, y1 = pos[p][0] + NODE_W, pos[p][1] + NODE_H / 2
            x2, y2 = pos[uid][0], pos[uid][1] + NODE_H / 2
            mid = (x1 + x2) / 2
            edges.append(
                f'<path class="edge" data-from="{anchor(p)}" data-to="{anchor(uid)}" '
                f'd="M{x1},{y1} C{mid},{y1} {mid},{y2} {x2},{y2}"/>'
            )
        x, y = pos[uid]
        boxes.append(
            f'<a href="#{anchor(uid)}" class="gnode layer-{n["layer"]}" data-id="{anchor(uid)}">'
            f"<title>{esc(n['name'])}</title>"
            f'<rect x="{x}" y="{y}" width="{NODE_W}" height="{NODE_H}" rx="6"/>'
            f'<text x="{x + 10}" y="{y + NODE_H / 2}">{esc(n["short"])}</text></a>'
        )
    return (
        f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" '
        f'aria-label="Lineage graph">{"".join(edges)}{"".join(boxes)}</svg>'
    )


def chips(labels: list[str], cls: str = "chip") -> str:
    return "".join(f'<span class="{cls}">{esc(label)}</span>' for label in labels)


def links(uids: list[str], nodes: dict[str, dict]) -> str:
    if not uids:
        return '<span class="muted">none</span>'
    items = ", ".join(
        f'<a href="#{anchor(u)}">{esc(nodes[u]["name"])}</a>'
        for u in sorted(uids, key=lambda u: nodes[u]["name"])
    )
    return f"<span>{items}</span>"


def card(n: dict, nodes: dict[str, dict]) -> str:
    rows = []
    db_names = set()
    for c in n["db_columns"]:
        key = c["name"].lower()
        db_names.add(key)
        desc = n["yml_columns"].get(key, {}).get("description", "").strip()
        rows.append(
            f'<tr><td><code>{esc(c["name"])}</code></td><td class="type">{esc(c["type"])}</td>'
            f"<td>{inline_md(desc) if desc else NO_DESC}</td>"
            f"<td>{chips(n['column_tests'].get(key, []))}</td></tr>"
        )
    for key, col in n["yml_columns"].items():
        if key not in db_names:
            rows.append(
                f'<tr class="missing"><td><code>{esc(col["name"])}</code></td>'
                f'<td class="type"><span class="warn">not in database</span></td>'
                f"<td>{inline_md(col.get('description', ''))}</td>"
                f"<td>{chips(n['column_tests'].get(key, []))}</td></tr>"
            )
    columns = (
        '<div class="table-wrap"><table><thead><tr><th>Column</th><th>Type</th>'
        f"<th>Description</th><th>Tests</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        if rows
        else '<p class="muted">No columns in the catalog.</p>'
    )
    tests = (
        f'<div class="row"><span class="label">Tests</span>{chips(n["model_tests"])}</div>'
        if n["model_tests"]
        else ""
    )
    unit = (
        '<div class="row"><span class="label">Unit tests</span><ul class="unit">'
        + "".join(
            f"<li><code>{esc(name)}</code> {inline_md(desc)}</li>" for name, desc in n["unit_tests"]
        )
        + "</ul></div>"
        if n["unit_tests"]
        else ""
    )
    sql = (
        f'<details><summary>SQL <span class="muted">{esc(n["path"])}</span></summary>'
        f"<pre><code>{esc(n['raw_code'].strip())}</code></pre></details>"
        if n["raw_code"]
        else ""
    )
    search = " ".join([n["name"], n["description"]] + [c["name"] for c in n["db_columns"]]).lower()
    description = (
        render_md(n["description"]) if n["description"] else '<p class="warn">No description.</p>'
    )
    return f"""
<article class="card" id="{anchor(n["uid"])}" data-layer="{n["layer"]}" data-search="{esc(search)}">
  <header>
    <h3>{esc(n["name"])}</h3>
    <span class="badge layer-{n["layer"]}">{LAYERS[n["layer"]]}</span>
    <span class="badge plain">{esc(n["materialized"])}</span>
    <code class="relation">{esc(n["relation"])}</code>
  </header>
  <div class="desc">{description}</div>
  <div class="row"><span class="label">Upstream</span>{links(n["parents"], nodes)}</div>
  <div class="row"><span class="label">Downstream</span>{links(n["children"], nodes)}</div>
  {tests}{unit}
  {columns}
  {sql}
</article>"""


def build_page(manifest: dict, catalog: dict) -> tuple[str, list[str]]:
    nodes = load_nodes(manifest, catalog)
    meta = manifest["metadata"]
    project = meta.get("project_name") or "dbt project"
    docs = manifest.get("docs", {})
    overview_doc = next(
        (d for k, d in docs.items() if k.endswith("__overview__") and d["package_name"] != "dbt"),
        None,
    )
    overview = render_md(overview_doc["block_contents"]) if overview_doc else ""
    n_tests = sum(1 for n in manifest["nodes"].values() if n["resource_type"] == "test")
    counts = defaultdict(int)
    for n in nodes.values():
        counts[n["kind"]] += 1
    order = ["bronze", "silver", "gold", "seed"]
    by_layer = {
        layer: sorted((n for n in nodes.values() if n["layer"] == layer), key=lambda n: n["name"])
        for layer in order
    }
    nav = "".join(
        f"<h4>{LAYERS[layer]}</h4><ul>"
        + "".join(f'<li><a href="#{anchor(n["uid"])}">{esc(n["name"])}</a></li>' for n in items)
        + "</ul>"
        for layer, items in by_layer.items()
        if items
    )
    sections = "".join(
        f'<section class="layer" data-layer="{layer}"><h2>{LAYERS[layer]}</h2>'
        + "".join(card(n, nodes) for n in items)
        + "</section>"
        for layer, items in by_layer.items()
        if items
    )
    filters = "".join(
        f'<button type="button" data-filter="{key}">{label}</button>'
        for key, label in [("all", "All")] + [(k, LAYERS[k]) for k in order]
    )
    legend = "".join(
        f'<span class="legend-item"><i class="swatch layer-{k}"></i>{LAYERS[k]}</span>'
        for k in order
    )
    edges = [[anchor(p), anchor(u)] for u, n in nodes.items() for p in n["parents"]]
    template = Path(__file__).with_name("dbt_docs_template.html").read_text(encoding="utf-8")
    page = (
        template.replace("%TITLE%", esc(f"{project} dbt docs"))
        .replace("%PROJECT%", esc(project))
        .replace(
            "%STATS%",
            f"{counts['model']} models · {counts['source']} sources · {counts['seed']} seeds · "
            f"{n_tests} data tests · {len(manifest.get('unit_tests', {}))} unit tests · "
            f"dbt {esc(meta.get('dbt_version', ''))} · "
            f"generated {esc(meta.get('generated_at', '')[:16].replace('T', ' '))} UTC",
        )
        .replace("%OVERVIEW%", overview)
        .replace("%LEGEND%", legend)
        .replace("%SVG%", lineage_svg(nodes))
        .replace("%FILTERS%", filters)
        .replace("%NAV%", nav)
        .replace("%SECTIONS%", sections)
        .replace("%EDGES%", json.dumps(edges).replace("</", "<\\/"))
    )
    return page, check_docs(nodes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target", type=Path, default=Path("dbt/target"))
    parser.add_argument("--out", type=Path, default=Path("dbt-docs.html"))
    args = parser.parse_args()

    manifest = json.loads((args.target / "manifest.json").read_text(encoding="utf-8"))
    catalog = json.loads((args.target / "catalog.json").read_text(encoding="utf-8"))
    page, problems = build_page(manifest, catalog)
    args.out.write_text(page, encoding="utf-8")
    print(f"wrote {args.out} ({len(page) // 1024} KB)")
    if problems:
        print(f"{len(problems)} documentation gap(s):")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("every model, source, seed and column is documented")
    return 0


if __name__ == "__main__":
    sys.exit(main())
