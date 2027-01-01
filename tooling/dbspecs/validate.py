"""Schema validation and cross-reference checks."""

from __future__ import annotations

import fnmatch
import re
import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from .ebnf import GrammarError
from .patterns import check_specs as check_patterns
from .specs import KINDS, Specs, in_range, load_yaml, parse_version, statement_for
from .ebnf import BUILTINS
from .grammar_coverage import tested_versions
from .syntax import WRAP_PARAMETERS, examples_for, late_rules, load_grammar, offline_check, operator_problems, own_grammar

BASE = "https://db-specs.invalid/schemas/"
ROLE_AREAS = ("dml", "query")  # areas whose grammars give every name a role (the others: roadmap syntax.identifier-roles)


def _registry(root: Path) -> tuple[Registry, dict[str, dict]]:
    schemas = {}
    resources = []
    for path in sorted((root / "schemas").glob("*.schema.json")):
        schema = json.loads(path.read_text(encoding="utf-8"))
        schemas[path.name.removesuffix(".schema.json")] = schema
        resources.append((schema["$id"], Resource.from_contents(schema)))
    return Registry().with_resources(resources), schemas


def _inventories(specs: Specs) -> dict[str, dict[str, dict]]:
    """engine -> version -> inventory document, from the loaded specs (inventory.stored() would read them again)."""
    out: dict[str, dict[str, dict]] = {}
    for doc in specs.docs["inventory"].values():
        out.setdefault(doc["engine"], {})[doc["version"]] = doc
    return out


def _check_connection(rel, eid: str, prof: dict, proto: dict, series: list[str]) -> list[str]:
    """connection of a protocol profile against the lists of its protocol, at every version series and range start."""
    spec, wire = prof.get("connection"), proto.get("connection")
    if spec is None:
        return [f"{rel}: {prof['id']}: no connection data"] if wire else []
    if wire is None:
        return [f"{rel}: {prof['id']}: connection, but protocols/{prof['id']}.yaml has none"]
    where, errors = f"{rel}: {prof['id']} connection", []
    methods = {a["id"]: a["engines"].get(eid, []) for a in proto.get("authentication", [])}
    known = {p["id"] for p in wire["parameters"]}
    code_type = str if eid == "postgresql" else int
    groups = {"default_authentication": spec.get("default_authentication", []), "tls_offered": spec["tls_offered"],
              "direct_tls": spec.get("direct_tls", [])}
    for p in spec["parameters"]:
        groups.setdefault(f"parameter {p['id']}", []).append(p)
    for r in spec.get("refusals", []):
        groups.setdefault(f"refusal {r['case']} {r['code']}", []).append(r)
    for mid, sts in methods.items():
        groups[f"authentication {mid}"] = sts
    versions = set(series)
    for name, entries in groups.items():
        for e in entries:
            versions |= {e[k] for k in ("since", "until") if k in e}
            if "since" in e and "until" in e and parse_version(e["since"]) >= parse_version(e["until"]):
                errors.append(f"{where}: {name}: until {e['until']} is not after since {e['since']}")
    ordered = sorted(versions, key=parse_version)
    for name, entries in groups.items():
        if name.startswith("authentication "):
            continue  # there a general entry with exceptions after it is the usual form
        for v in ordered:
            if sum(in_range(v, e) for e in entries) > 1:
                errors.append(f"{where}: {name}: several entries for {v}")
                break
    for v in ordered:
        if statement_for(spec["tls_offered"], v) is None:
            errors.append(f"{where}: tls_offered says nothing about {v}")
        default = statement_for(spec.get("default_authentication", []), v)
        if default:
            st = statement_for(methods.get(default["id"], []), v)
            if not st or st["status"] != "supported":
                errors.append(f"{where}: default_authentication {default['id']} is {st['status'] if st else 'unknown'} for {eid} {v} "
                              f"in protocols/{prof['id']}.yaml")
        elif spec.get("default_authentication") and proto["id"] != "mysql":
            errors.append(f"{where}: default_authentication says nothing about {v}")
        for pid in sorted(known):
            if not any(p["id"] == pid and in_range(v, p) for p in spec["parameters"]):
                errors.append(f"{where}: parameter {pid} is missing for {v} (effect used, ignored or refused)")
    for p in spec["parameters"]:
        name = f"{where}: parameter {p['id']}"
        if p["id"] not in known:
            errors.append(f"{name}: not in protocols/{prof['id']}.yaml")
        if "verify" in p and "example" not in p:
            errors.append(f"{name}: verify needs an example")
        if p["effect"] == "used" and not ("verify" in p or p.get("rejects") or p.get("sources")):
            errors.append(f"{name}: effect used needs verify, rejects or sources: nothing shows it")
        if p["effect"] == "ignored":
            if not ("example" in p or p.get("sources")):
                errors.append(f"{name}: effect ignored needs an example or sources: nothing shows it")
            if p.get("rejects"):
                errors.append(f"{name}: effect ignored, but it has rejects")
            if "verify" in p and "returns" not in p["verify"]:
                errors.append(f"{name}: effect ignored: verify needs returns (what the server has instead)")
        if p["effect"] == "refused" and "example" not in p:
            errors.append(f"{name}: effect refused needs an example")
        for r in p.get("rejects", []):
            for code in (r["code"], *r.get("also", [])):
                if not isinstance(code, code_type):
                    errors.append(f"{name}: code {code!r} should be {'a string' if code_type is str else 'a number'}")
    for r in spec.get("refusals", []):
        if r["code"] is not None and not isinstance(r["code"], code_type):
            errors.append(f"{where}: refusal {r['case']}: code {r['code']!r} should be {'a string' if code_type is str else 'a number'}")
    if "direct_tls" in spec and "direct_alpn" not in wire["tls"]:
        errors.append(f"{where}: direct_tls, but the protocol has no direct_alpn")
    return errors


def validate(specs: Specs) -> list[str]:
    errors: list[str] = []
    registry, schemas = _registry(specs.root)

    # 1. JSON schema
    for directory, kind in KINDS.items():
        validator = Draft202012Validator(schemas[kind], registry=registry, format_checker=FormatChecker())
        for doc_id, doc in specs.docs[kind].items():
            rel = specs.path(kind, doc_id).relative_to(specs.root)
            for err in sorted(validator.iter_errors(doc), key=lambda e: list(e.path)):
                loc = "/".join(str(p) for p in err.path) or "<root>"
                errors.append(f"{rel}: {loc}: {err.message}")

    if errors:
        return errors  # cross refs assume valid structure

    # 2. ids unique per kind and matching the file location
    for kind in ("capability", "operation", "query", "syntax"):
        for doc_id in specs.docs[kind]:
            path = specs.path(kind, doc_id)
            rel = path.relative_to(specs.root)
            if kind in ("query", "syntax"):
                expected = ".".join(rel.parent.parts[1:])
            else:
                expected = ".".join(rel.with_suffix("").parts[1:])
            if doc_id != expected:
                errors.append(f"{rel}: id '{doc_id}' should be '{expected}' (derived from path)")
    for kind in ("engine", "protocol", "lexical"):
        for doc_id in specs.docs[kind]:
            path = specs.path(kind, doc_id)
            if path.stem != doc_id:
                errors.append(f"{path.relative_to(specs.root)}: id '{doc_id}' should match file name")

    engines = specs.docs["engine"]

    def check_engine(rel, eid):
        if eid not in engines:
            errors.append(f"{rel}: unknown engine '{eid}'")

    # 3. cross references
    for eid, eng in engines.items():
        rel = specs.path("engine", eid).relative_to(specs.root)
        for prof in eng["protocols"]:
            proto = specs.docs["protocol"].get(prof["id"])
            if proto is None:
                errors.append(f"{rel}: unknown protocol '{prof['id']}'")
                continue
            errors += _check_connection(rel, eid, prof, proto, [v["series"] for v in eng.get("versions", [])])
            codes = {t["code"] for t in proto.get("type_codes", [])}
            flags = {f["name"] for f in proto.get("column_flags", [])}
            mapped = {m["type"] for m in prof.get("type_mapping", [])}
            for m in prof.get("type_mapping", []):
                if m["code"] not in codes:
                    errors.append(f"{rel}: {prof['id']} type_mapping {m['type']}: code {m['code']} not in protocols/{prof['id']}.yaml")
                for f in m.get("flags", []):
                    if f not in flags:
                        errors.append(f"{rel}: {prof['id']} type_mapping {m['type']}: unknown flag {f}")
            for col, spec in prof.get("type_probe", {}).get("columns", {}).items():
                for t in spec.split("|"):
                    if t in mapped:
                        continue
                    errors.append(f"{rel}: {prof['id']} type_probe column {col}: type {t} has no type_mapping")
        if eng["lexical"] not in specs.docs["lexical"]:
            errors.append(f"{rel}: unknown lexical spec '{eng['lexical']}'")
        if "extends" in eng and eng["extends"].split("@")[0] == eid:
            errors.append(f"{rel}: engine cannot extend itself")

    users: dict[str, set[str]] = {}
    for eid, eng in engines.items():
        for prof in eng["protocols"]:
            users.setdefault(prof["id"], set()).add(eid)
    for pid, proto in specs.docs["protocol"].items():
        rel = specs.path("protocol", pid).relative_to(specs.root)
        order, using = proto.get("detection_order"), users.get(pid, set())
        if order is None:
            if len(using) > 1:
                errors.append(f"{rel}: {len(using)} engines use this protocol ({', '.join(sorted(using))}); "
                              f"detection_order must list them")
        elif set(order) != using:
            extra, missing = sorted(set(order) - using), sorted(using - set(order))
            errors.append(f"{rel}: detection_order must list exactly the engines of this protocol"
                          + (f"; not using it: {', '.join(extra)}" if extra else "")
                          + (f"; missing: {', '.join(missing)}" if missing else ""))

    for lid, lex in specs.docs["lexical"].items():
        for emb in lex.get("embedded_languages", []):
            if emb["syntax"] not in specs.docs["syntax"]:
                errors.append(f"{specs.path('lexical', lid).relative_to(specs.root)}: unknown syntax '{emb['syntax']}'")
        kq = lex.get("keywords", {}).get("query")
        if kq and kq not in specs.docs["query"]:
            errors.append(f"{specs.path('lexical', lid).relative_to(specs.root)}: unknown query '{kq}'")
        if "extends" in eng:
            check_engine(rel, eng["extends"].split("@")[0])

    for kind, key in (("capability", "support"), ("operation", "implementations")):
        for doc_id, doc in specs.docs[kind].items():
            rel = specs.path(kind, doc_id).relative_to(specs.root)
            for eid in doc[key]:
                check_engine(rel, eid)
            for probe in doc.get("probes", []):
                for eid in probe["engines"]:
                    check_engine(rel, eid)
            for r in doc.get("related", []):
                if r not in specs.docs[kind]:
                    errors.append(f"{rel}: related '{r}' not found")

    for doc_id, q in specs.docs["query"].items():
        path = specs.path("query", doc_id)
        rel = path.relative_to(specs.root)
        for var in q["variants"]:
            check_engine(rel, var["engine"])
            if not (path.parent / var["file"]).is_file():
                errors.append(f"{rel}: variant file '{var['file']}' missing")
            pnames = {p["name"] for p in q.get("parameters", [])}
            for name in var.get("inline_parameters", {}):
                if name not in pnames:
                    errors.append(f"{rel}: {var['file']}: inline parameter '{name}' is not a query parameter")
            if "transform" in var:
                cols = [c["name"] for c in q["result"]["columns"]]
                if list(var["transform"]) != cols:
                    errors.append(f"{rel}: {var['file']}: transform must list the contract columns in order {cols}")
                for name, rule in var["transform"].items():
                    if "param" in rule and rule["param"] not in pnames:
                        errors.append(f"{rel}: {var['file']}: transform {name}: unknown parameter '{rule['param']}'")
                    if len({"map", "equals", "contains", "empty_as_null"} & set(rule)) > 1:
                        errors.append(f"{rel}: {var['file']}: transform {name}: map/equals/contains/empty_as_null "
                                      "are exclusive")
                    ctype = {c["name"]: c["type"] for c in q["result"]["columns"]}.get(name)
                    if "column" in rule:
                        fits = ["boolean"] if {"equals", "contains"} & set(rule) else ["string", "integer"]
                        if ctype not in fits:
                            errors.append(f"{rel}: {var['file']}: transform {name}: this rule gives "
                                          f"{' or '.join(fits)}, the column is {ctype}")
                if var.get("pivot") and any("row_number" in r for r in var["transform"].values()):
                    errors.append(f"{rel}: {var['file']}: transform with pivot gives one row: no row_number")
            elif "extra_columns" in var or "pivot" in var:
                errors.append(f"{rel}: {var['file']}: extra_columns / pivot need a transform")

    for doc_id, op in specs.docs["operation"].items():
        rel = specs.path("operation", doc_id).relative_to(specs.root)
        kinds = {p["name"]: p["kind"] for p in op["parameters"]}
        for eid, impls in op["implementations"].items():
            for n, impl in enumerate(impls, 1):
                where = f"{rel}: {eid} #{n}"
                method = impl.get("method", "template")
                if method == "protocol":
                    if "protocol_call" not in impl or {"template", "steps"} & set(impl):
                        errors.append(f"{where}: method protocol takes a protocol_call and no template / steps")
                    continue
                if impl["status"] in ("unsupported", "unknown"):
                    continue
                if ("template" in impl) == ("steps" in impl):
                    errors.append(f"{where}: give either template or steps")
                for name in impl.get("requires", []):
                    if name not in kinds:
                        errors.append(f"{where}: requires '{name}', not a parameter")
                for text in impl.get("steps") or [impl.get("template", "")]:
                    for m in re.finditer(r"\{\{([#^]?)(\w+)\}\}", text):
                        name = m.group(2)
                        if name not in kinds:
                            errors.append(f"{where}: template uses '{name}', not a parameter")
                        elif not m.group(1) and kinds[name] == "boolean":
                            errors.append(f"{where}: boolean '{name}' can only open a section")

    for doc_id, syn in specs.docs["syntax"].items():
        rel = specs.path("syntax", doc_id).relative_to(specs.root)
        parse_ok = True
        for eid, g in syn["grammars"].items():
            check_engine(rel, eid)
            if eid not in engines:
                parse_ok = False
                continue
            try:
                own = own_grammar(specs, doc_id, eid)
            except FileNotFoundError:
                errors.append(f"{rel}: grammar file '{g['file']}' missing")
                parse_ok = False
                continue
            except GrammarError as exc:
                errors.append(f"{rel}: {g['file']}: {exc}")
                parse_ok = False
                continue
            try:
                grammar = load_grammar(specs, doc_id, eid)
            except GrammarError as exc:  # imports: reported here, errors inside a used grammar also in its own spec
                errors.append(f"{rel}: {eid} grammar: {exc}")
                parse_ok = False
                continue
            errors += [f"{rel}: {eid} grammar {p}" for p in late_rules(specs, doc_id, eid)]
            used_rules = {r for u in g.get("uses", []) for r in load_grammar(specs, u, eid).rules}
            for name in g.get("overrides", []):
                if name not in own.rules or name not in used_rules:
                    errors.append(f"{rel}: {eid} grammar overrides '{name}', which this grammar must define and a used grammar must have")
            if g["start"] not in grammar.rules:
                errors.append(f"{rel}: {g['file']}: start rule '{g['start']}' not defined")
                parse_ok = False
            for name in sorted(own.references() - set(grammar.rules) - set(BUILTINS)):
                errors.append(f"{rel}: {g['file']}: rule '{name}' referenced but not defined")
                parse_ok = False
            if doc_id.split(".")[0] in ROLE_AREAS and g["start"] in grammar.rules:
                errors += [f"{rel}: {eid} grammar: rule '{name}' has a name without a role (README, \"Name roles\")"
                           for name in grammar.without_role(g["start"])]
            lex_id = g.get("lexical") or engines[eid].get("lexical")
            if lex_id in specs.docs.get("lexical", {}):
                errors += [f"{rel}: {g['file']}: {p}" for p in operator_problems(own, specs.get("lexical", lex_id))]
            wrap = g.get("wrap")
            if wrap:
                names = re.findall(r"\{\{([#^/]?)(\w+)\}\}", wrap)
                bad = sorted({n for _, n in names if n not in WRAP_PARAMETERS})
                if bad or len(names) != 1:
                    errors.append(f"{rel}: {eid} wrap must use exactly one of {{{{literal}}}} / {{{{sql}}}}"
                                  + (f" (unknown: {', '.join(bad)})" if bad else ""))
        for i, ex in enumerate(syn["examples"]):
            for eid in ex["engines"]:
                if eid not in syn["grammars"]:
                    errors.append(f"{rel}: example {i} names engine '{eid}' without a grammar")
                    parse_ok = False
        if parse_ok:
            errors += [f"{rel}: {p}" for p in offline_check(specs, doc_id)]

    for doc_id, kw in specs.docs["keywords"].items():
        path = specs.path("keywords", doc_id)
        rel = path.relative_to(specs.root)
        check_engine(rel, kw["engine"])
        if path.parent.name != kw["engine"] or path.stem != kw["version"]:
            errors.append(f"{rel}: must be keywords/{kw['engine']}/{kw['version']}.yaml")
        if not kw["complete"] and kw.get("nonreserved"):
            errors.append(f"{rel}: incomplete lists carry reserved words only")

    roadmap = specs.root / "roadmap.yaml"
    if roadmap.is_file():
        rm = load_yaml(roadmap)
        validator = Draft202012Validator(schemas["roadmap"], registry=registry, format_checker=FormatChecker())
        for err in validator.iter_errors(rm):
            errors.append(f"roadmap.yaml: {'/'.join(str(p) for p in err.path) or '<root>'}: {err.message}")
        kinds = {"capability": "capability", "query": "query", "operation": "operation",
                 "syntax": "syntax", "engine": "engine"}
        seen = set()
        for item in rm.get("items", []):
            if item["id"] in seen:
                errors.append(f"roadmap.yaml: {item['id']} listed twice")
            seen.add(item["id"])
            for eid in item.get("engines", []):
                check_engine("roadmap.yaml", eid)
            kind = kinds.get(item["kind"])
            if kind and item["id"] in specs.docs[kind]:
                # a syntax spec that exists for some engines stays planned for the engines the item names
                have = set(specs.docs[kind][item["id"]].get("grammars", {})) if kind == "syntax" else None
                if have is None or not item.get("engines"):
                    errors.append(f"roadmap.yaml: {item['id']} exists now - remove it from the roadmap")
                else:
                    for eid in sorted(set(item["engines"]) & have):
                        errors.append(f"roadmap.yaml: {item['id']} has a {eid} grammar now - remove {eid} from the item's engines")

    for doc_id, q in specs.docs["query"].items():
        for eid in q.get("not_applicable", {}):
            check_engine(specs.path("query", doc_id).relative_to(specs.root), eid)
    for doc_id, syn in specs.docs["syntax"].items():
        for eid, g in syn["grammars"].items():
            if g.get("severity") == "warning" and eid not in ("mysql", "mariadb"):
                errors.append(f"syntax {doc_id}: severity warning for {eid}, but the test runner reads warnings "
                              "only of MySQL and MariaDB (SHOW WARNINGS)")
            if g.get("lexical") and g["lexical"] not in specs.docs["lexical"]:
                errors.append(f"{specs.path('syntax', doc_id).relative_to(specs.root)}: unknown lexical '{g['lexical']}'")
        for eid in syn.get("not_applicable", {}):
            check_engine(specs.path("syntax", doc_id).relative_to(specs.root), eid)
            if eid in syn["grammars"]:
                errors.append(f"{specs.path('syntax', doc_id).relative_to(specs.root)}: {eid} has a grammar and is not_applicable")

    # inventories: every item classified, every reference valid, no stale rules
    from . import inventory as inv
    from .keywords import stored_files
    keyword_files = stored_files()
    scopes = {d["engine"]: d for d in specs.docs["scope"].values()}
    roadmap_items = load_yaml(specs.root / "roadmap.yaml").get("items", [])
    roadmap_ids = {i["id"] for i in roadmap_items}
    roadmap_engines = {i["id"]: set(i.get("engines", [])) for i in roadmap_items}
    used_patterns: dict[str, set[tuple[int, int]]] = {}
    winning_patterns: dict[str, set[tuple[int, int]]] = {}
    compiled_patterns: dict[str, list] = {}
    seen_ids: dict[str, set[str]] = {}
    for doc in specs.docs["inventory"].values():
        engine = doc["engine"]
        rel = f"inventory/{engine}/{doc['version']}.yaml"
        check_engine(rel, engine)
        scope = scopes.get(engine)
        if scope is None:
            errors.append(f"{rel}: no scope/{engine}.yaml classifies this inventory")
            continue
        result = inv.classify(doc, scope, keyword_files.get(engine, {}).get(doc["version"]))
        missing = [i for i, r in result.items() if r is None]
        if missing:
            errors.append(f"scope/{engine}.yaml: {len(missing)} item(s) of {rel} unclassified, e.g. "
                          + "; ".join(missing[:5]))
        used = used_patterns.setdefault(engine, set())
        won = winning_patterns.setdefault(engine, set())
        if engine not in compiled_patterns:  # not setdefault: that would compile again for every inventory file
            compiled_patterns[engine] = [(n, k, re.compile(fnmatch.translate(pat)).match)
                                         for n, rule in enumerate(scope["rules"]) for k, pat in enumerate(rule["match"])]
        compiled = compiled_patterns[engine]
        seen = seen_ids.setdefault(engine, set())  # most items repeat in every version: check each id once
        for item in doc["items"]:
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            first = None
            for n, k, match in compiled:
                if match(item["id"]):
                    used.add((n, k))
                    if first is None or first == n:
                        first = n
                        won.add((n, k))
    for engine, used in used_patterns.items():  # a pattern must match an item of at least one inventory
        for n, rule in enumerate(scopes[engine]["rules"]):
            for k, pat in enumerate(rule["match"]):
                if (n, k) not in used:
                    errors.append(f"scope/{engine}.yaml: rule {n} pattern {pat!r} matches no inventory item")
                elif (n, k) not in winning_patterns[engine]:  # first match wins: the pattern never decides anything
                    errors.append(f"scope/{engine}.yaml: rule {n} pattern {pat!r} is shadowed - every item it matches "
                                  "is classified by an earlier rule")
    for engine, scope in scopes.items():
        for n, rule in enumerate(scope["rules"]):
            for ref in rule.get("specs", []):
                problem = inv.spec_applies(specs, ref, engine)
                if problem:
                    errors.append(f"scope/{engine}.yaml: rule {n}: {problem}")
            if rule.get("roadmap") and rule["roadmap"] not in roadmap_ids:
                errors.append(f"scope/{engine}.yaml: rule {n}: roadmap item '{rule['roadmap']}' not found")
            elif rule.get("roadmap") and roadmap_engines.get(rule["roadmap"]) \
                    and engine not in roadmap_engines[rule["roadmap"]]:
                errors.append(f"scope/{engine}.yaml: rule {n}: roadmap item '{rule['roadmap']}' does not list {engine}")

    for doc_id, t in specs.docs["test"].items():
        rel = specs.path("test", doc_id).relative_to(specs.root)
        for eid in t["engines"]:
            check_engine(rel, eid)
        for step in t["steps"]:
            if "query" in step and step["query"] not in specs.docs["query"]:
                errors.append(f"{rel}: unknown query '{step['query']}'")
            if "operation" in step and step["operation"] not in specs.docs["operation"]:
                errors.append(f"{rel}: unknown operation '{step['operation']}'")
            for op_id, params in ((step.get("operation"), step.get("params", {})),
                                  *((step.get("operation"), p) for p in step.get("params_by_engine", {}).values()),
                                  (step.get("roundtrip", {}).get("operation"), step.get("roundtrip", {}).get("params", {}))):
                op = specs.docs["operation"].get(op_id)
                names = {p["name"] for p in op["parameters"]} if op else set()
                for name in params if op else ():
                    if name not in names:
                        errors.append(f"{rel}: operation {op_id} has no parameter '{name}'")

    # data types: curated entries and generated lists in step
    from .types import spellings as type_spellings, stored_lists

    lists = stored_lists(specs)
    for doc_id, cat in specs.docs["types"].items():
        rel = specs.path("types", doc_id).relative_to(specs.root)
        check_engine(rel, cat["engine"])
        if doc_id != cat["engine"] or rel.name != f"{cat['engine']}.yaml":
            errors.append(f"{rel}: must be types/<engine>.yaml with id = engine")
        seen: dict[str, str] = {}
        for entry in cat["types"]:
            for s in type_spellings(entry):
                if s.lower() in seen:
                    errors.append(f"{rel}: spelling '{s}' in {seen[s.lower()]} and {entry['name']}")
                seen[s.lower()] = entry["name"]
        engine_lists = lists.get(cat["engine"], {})
        if not engine_lists:
            errors.append(f"{rel}: no generated list in type-lists/{cat['engine']}/ - run `dbspecs types`")
            continue
        accepted = {t["name"].lower() for d in engine_lists.values() for t in d["types"]}
        for s, name in seen.items():
            if s not in accepted:
                errors.append(f"{rel}: '{s}' ({name}) is accepted by no tested version")
        for version, d in sorted(engine_lists.items()):
            got = {t["name"].lower(): t for t in d["types"]}
            for t in d["types"]:
                if t["name"].lower() not in seen:
                    errors.append(f"{rel}: type-lists/{cat['engine']}/{version}.yaml lists '{t['name']}', which no entry names")
            for entry in cat["types"]:
                reported = {got[s.lower()]["reported"] for s in type_spellings(entry)
                            if s.lower() in got and got[s.lower()]["column"]}
                if len(reported) > 1:
                    errors.append(f"{rel}: {entry['name']}: its spellings report different types on {version}: {sorted(reported)}")
    from .functions import stored_lists as function_lists

    flists = function_lists(specs)
    for doc_id, cat in specs.docs["functions"].items():
        rel = specs.path("functions", doc_id).relative_to(specs.root)
        check_engine(rel, cat["engine"])
        if doc_id != cat["engine"] or rel.name != f"{cat['engine']}.yaml":
            errors.append(f"{rel}: must be functions/<engine>.yaml with id = engine")
        listed = {f["name"] for d in flists.get(cat["engine"], {}).values() for f in d["functions"]}
        from . import forms as fm

        listed_upper = {n.upper() for n in listed}
        for f in cat["functions"]:
            if f.get("construct"):
                clash = [v for v, d in flists.get(cat["engine"], {}).items() if in_range(v, f)
                         and f["name"].upper() in {x["name"].upper() for x in d["functions"]}]
                if clash:
                    errors.append(f"{rel}: '{f['name']}' is a construct, but the list of {clash[0]} has it")
                missing = [k for k in ("kinds", "docs", "forms") if k not in f]
                if missing:
                    errors.append(f"{rel}: construct '{f['name']}' needs {', '.join(missing)}")
            else:
                if f["name"] not in listed:
                    errors.append(f"{rel}: '{f['name']}' is in no generated list of function-lists/{cat['engine']}/")
                extra = [k for k in ("kinds", "since", "until") if k in f]
                if extra:
                    errors.append(f"{rel}: '{f['name']}': {', '.join(extra)} only for a construct")
            for form in f.get("forms", []):
                try:
                    parsed = fm.parse(form["text"])
                except fm.FormError as exc:
                    errors.append(f"{rel}: {f['name']}: form {form['text']!r}: {exc}")
                    continue
                if parsed["name"].upper() != f["name"].upper():
                    errors.append(f"{rel}: {f['name']}: form {form['text']!r} names another function")
                names = [p["param"] for p in fm.params(parsed)]
                values = form.get("values", {})
                errors += [f"{rel}: {f['name']}: values for '{k}', which is no parameter of {form['text']!r}"
                           for k in values if k not in names]
                errors += [f"{rel}: {f['name']}: keyword parameter '{p['param']}' of {form['text']!r} needs values"
                           for p in fm.params(parsed) if p["slot"] == "keyword" and p["param"] not in values]
                errors += [f"{rel}: {f['name']}: probe for '{k}', which has no values in {form['text']!r}"
                           for k in form.get("probes", {}) if k not in values]
                example = form["example"] if isinstance(form["example"], list) else [form["example"]]
                if cat["engine"] in engines and flists.get(cat["engine"]):
                    from .completion import example_mismatches

                    newest = max(flists[cat["engine"]], key=parse_version)
                    errors += [f"{rel}: {f['name']}: the call in {sql!r} does not fit {form['text']!r}"
                               for sql in example_mismatches(specs, cat["engine"], newest, f["name"], form, example)]
                if not any(re.search(rf"\b{re.escape(f['name'])}\b", e, re.I) for e in example):
                    errors.append(f"{rel}: {f['name']}: the example of {form['text']!r} does not use it")
    for doc_id, d in specs.docs["functionlist"].items():
        path = specs.path("functionlist", doc_id)
        rel = path.relative_to(specs.root)
        if path.parent.name != d["engine"] or path.stem != d["version"]:
            errors.append(f"{rel}: must be function-lists/{d['engine']}/{d['version']}.yaml")
        for f in d["functions"]:
            if not re.fullmatch(r"(@@)?[A-Za-z_][A-Za-z0-9_]*", f["name"]):
                errors.append(f"{rel}: '{f['name']}' is not a callable name")
            low = [s["min_arity"] for s in f["signatures"] if "min_arity" in s]
            if low and len(f["kinds"]) == 1 and any(s.get("arity", -1) >= min(low) for s in f["signatures"]):
                errors.append(f"{rel}: {f['name']}: an arity at or above its min_arity")
    # inventory function items that scope covers by the catalogue must be in some list of the engine
    from . import inventory as inv_mod

    all_invs = _inventories(specs) if flists else {}
    for engine, versions in flists.items():
        listed = {f["name"].upper().lstrip("@") for d in versions.values() for f in d["functions"]}
        invs = all_invs.get(engine, {})
        scope_doc = specs.docs["scope"].get(engine)
        if not invs or not scope_doc:
            continue
        newest = invs[max(invs, key=parse_version)]
        rules = inv_mod.classify(newest, scope_doc, None)
        for item_id, rule in rules.items():
            if (item_id.startswith("func:") and rule and f"functions:{engine}" in rule.get("specs", [])
                    and item_id[5:].upper().lstrip("@") not in listed):
                errors.append(f"scope/{engine}.yaml: {item_id} is covered by functions:{engine} but in no list "
                              f"of function-lists/{engine}/ (classify it otherwise, with a reason)")
    from .objects import key as object_key, stored_lists as object_lists

    for doc_id, d in specs.docs["objectlist"].items():
        path = specs.path("objectlist", doc_id)
        rel = path.relative_to(specs.root)
        if path.parent.name != d["engine"] or path.stem != d["version"]:
            errors.append(f"{rel}: must be object-lists/{d['engine']}/{d['version']}.yaml")
        keys = [object_key(o) for o in d["objects"]]
        if len(set(keys)) != len(keys):
            errors.append(f"{rel}: an object is listed twice")
        for o in d["objects"]:
            if o["kind"] in ("table", "view") and "parameters" in o or o["kind"] == "procedure" and "columns" in o:
                errors.append(f"{rel}: {o['name']}: a {o['kind']} with {'parameters' if 'parameters' in o else 'columns'}")
            if o["kind"] == "function" and "columns" in o:
                errors.append(f"{rel}: {o['name']}: a function with columns")
            if o.get("internal"):
                if "columns" in o or "parameters" in o:
                    errors.append(f"{rel}: {o['name']}: internal, but listed with columns or parameters")
            elif o["kind"] in ("table", "view", "table-function") and not o.get("columns") and d["engine"] != "manticore":
                errors.append(f"{rel}: {o['name']}: a {o['kind']} without columns")
            if ("schema" in o) != (d["engine"] != "sqlite"):
                errors.append(f"{rel}: {o['name']}: {'schema missing' if 'schema' not in o else 'SQLite has no schema here'}")
            pnames = [p["name"].lower() for p in o.get("parameters", [])]
            if len(set(pnames)) != len(pnames):
                errors.append(f"{rel}: {o['name']}: a parameter is listed twice")
        if not d["objects"]:
            errors.append(f"{rel}: no objects")
        folded = [tuple(x.lower() for x in k) for k in keys]
        if len(set(folded)) != len(set(keys)):
            errors.append(f"{rel}: two objects differ only in upper and lower case")
    for engine, versions in object_lists(specs).items():  # a list that shrinks a lot was generated from a broken server
        ordered = sorted(versions, key=parse_version)
        for a, b in zip(ordered, ordered[1:]):
            if len(versions[b]["objects"]) < 0.9 * len(versions[a]["objects"]):
                errors.append(f"object-lists/{engine}/{b}.yaml: {len(versions[b]['objects'])} objects, {a} has "
                              f"{len(versions[a]['objects'])}")
    # inventory items that scope covers by the object lists must be in the newest list of the engine
    for engine, versions in object_lists(specs).items():
        invs, scope_doc = (all_invs or _inventories(specs)).get(engine, {}), specs.docs["scope"].get(engine)
        if not invs or not scope_doc:
            continue
        newest = versions[max(versions, key=parse_version)]
        listed = {".".join(x for x in (o.get("schema"), o["name"]) if x) for o in newest["objects"]}
        listed |= {n for names in newest.get("names", {}).values() for n in names}
        for item_id, rule in inv_mod.classify(invs[max(invs, key=parse_version)], scope_doc, None).items():
            if (item_id.startswith(("object:", "opt:")) and rule and f"objects:{engine}" in rule.get("specs", [])
                    and item_id.split(": ", 1)[1] not in listed):
                errors.append(f"scope/{engine}.yaml: {item_id} is covered by objects:{engine} but not in "
                              f"object-lists/{engine}/{newest['version']}.yaml")
    for doc_id, d in specs.docs["typelist"].items():
        path = specs.path("typelist", doc_id)
        rel = path.relative_to(specs.root)
        if path.parent.name != d["engine"] or path.stem != d["version"]:
            errors.append(f"{rel}: must be type-lists/{d['engine']}/{d['version']}.yaml")
        if d["engine"] not in specs.docs["types"]:
            errors.append(f"{rel}: no types/{d['engine']}.yaml")

    # highlight corpus: the classes at every version with a keyword list, and every lexical entry covered
    from .highlight import check_case, coverage_problems, offline_versions

    for doc_id, case in specs.docs["highlight"].items():
        rel = specs.path("highlight", doc_id).relative_to(specs.root)
        for eid in case["engines"]:
            check_engine(rel, eid)
            if eid not in engines:
                continue
            versions = offline_versions(case, eid)
            if not versions:
                errors.append(f"{rel}: no version with a keyword list in the range of {eid}")
            for version in versions:
                errors += [f"{rel}: {p}" for p in check_case(specs, case, eid, version)[0]]
    by_dialect: dict[str, list[str]] = {}
    for eid, eng in sorted(engines.items()):
        by_dialect.setdefault(eng["lexical"], []).append(eid)

    # context rules: every rule changes a class in the dialect's corpus; every word occurs in a dialect grammar
    from . import keywords as kw
    from .context import operand_words, rule_labels, rule_words
    from .highlight import keyword_lists

    for doc_id, rules in specs.docs["context"].items():
        rel = specs.path("context", doc_id).relative_to(specs.root)
        dialect = rules["dialect"]
        if doc_id != dialect or rel.name != f"{dialect}.yaml" or dialect not in by_dialect:
            errors.append(f"{rel}: must be context/<dialect>.yaml with id = dialect = a lexical id used by an engine")
            continue
        eids = by_dialect[dialect]
        fired: set[str] = set()
        for case in specs.docs["highlight"].values():
            for eid in set(case["engines"]) & set(eids):
                for version in offline_versions(case, eid):
                    check_case(specs, case, eid, version, fired)
        errors += [f"{rel}: rule {label} changes no class in the highlight corpus" for label in rule_labels(rules)
                   if label not in fired]
        grammar_words: set[str] = set()
        for syn_id, syn in specs.docs["syntax"].items():
            for eid in set(syn["grammars"]) & set(eids):
                try:  # own files only (imports add nothing over all grammars); broken ones are reported above
                    grammar_words |= {w.upper() for w in own_grammar(specs, syn_id, eid).keywords()}
                except (GrammarError, FileNotFoundError):
                    pass
        errors += [f"{rel}: '{w}' occurs in no grammar of {', '.join(eids)}" for w in sorted(rule_words(rules) - grammar_words)]
        list_words = {w for eid in eids for v in kw.stored_files().get(eid, {}) for part in keyword_lists(eid, v) for w in part}
        errors += [f"{rel}: '{w}' occurs in no grammar and no keyword list of {', '.join(eids)}"
                   for w in sorted(operand_words(rules) - grammar_words - list_words)]
    for dialect, eids in sorted(by_dialect.items()):
        if any(set(c["engines"]) & set(eids) for c in specs.docs["highlight"].values()):
            errors += [f"lexical/{dialect}.yaml: no highlight case covers the {label}"
                       for label in coverage_problems(specs, dialect, eids)]

    # completion corpus: the reference answers at every version with a keyword list
    from .completion import case_applies, check_case as check_completion

    deciding: dict[str, set[int]] = {}  # dialect -> ids of the clause openers some case was decided by
    for doc_id, test in specs.docs["completion"].items():
        rel = specs.path("completion", doc_id).relative_to(specs.root)
        for eid in test["engines"]:
            check_engine(rel, eid)
            if eid not in engines:
                continue
            used = deciding.setdefault(engines[eid]["lexical"], set())
            for version in offline_versions(test, eid):
                for case in test["cases"]:
                    if case_applies(case, eid, version):
                        errors += [f"{rel}: {p}" for p in check_completion(specs, case, eid, version, used)]
    # every clause opener of a dialect's completion rules decides at least one case
    for dialect, used in deciding.items():
        rules = (specs.docs["context"].get(dialect) or {}).get("completion") or {}
        for rule in rules.get("strings", []):
            if id(rule["after"]) not in used:
                errors.append(f"context/{dialect}.yaml: no completion case is decided by the string rule {' '.join(rule['after'])}")
        for cl in rules.get("clauses", []):
            errors += [f"context/{dialect}.yaml: no completion case is decided by the opener {' '.join(map(str, seq))}"
                       for seq in cl["open"] if id(seq) not in used]

    # name roles: what the grammars say about the recorded names
    from .name_roles import problems as role_problems

    for doc_id, test in specs.docs["name-roles-test"].items():
        rel = specs.path("name-roles-test", doc_id).relative_to(specs.root)
        check_engine(rel, test["engine"])
        errors += [f"{rel}: {p}" for p in role_problems(specs, test)]

    # syntax diagnostics: the corpus at every version, and valid statements cut off are never errors
    from .diagnostics import CODES, check_case as check_diagnosis, prefix_problems

    codes = set()
    for doc_id, test in specs.docs["diagnostics-test"].items():
        rel = specs.path("diagnostics-test", doc_id).relative_to(specs.root)
        for eid in test["engines"]:
            check_engine(rel, eid)
            for case in test["cases"]:
                if eid not in engines or "syntax" in case and eid not in specs.docs["syntax"].get(case["syntax"], {"grammars": {}})["grammars"]:
                    errors.append(f"{rel}: no {case['syntax']} grammar for {eid}")
                    continue
                codes.add(case.get("code"))
                for version in offline_versions(test, eid):
                    if case_applies(case, eid, version):
                        errors += [f"{rel}: {p}" for p in check_diagnosis(specs, case, eid, version)]
    errors += [f"tests/diagnostics: no case has the code {code}" for code in CODES if code not in codes]
    for syn_id, syn in specs.docs["syntax"].items():
        for eid in syn["grammars"]:
            tested = tested_versions(specs, eid)
            for _, ex in examples_for(syn, eid, tested[-1]) if tested else ():
                if ex["expect"] != "invalid" and not ex.get("gap"):
                    errors += prefix_problems(specs, syn_id, eid, tested[-1], ex["sql"])

    # server errors: location rules and the corpus that names each of them (README, "Server errors")
    errors += _check_errors(specs, check_engine)
    errors += _check_error_classes(specs, check_engine)
    errors += _check_statements(specs, check_engine)

    # regexes: the portable subset every consumer can compile alike
    errors += check_patterns(specs)

    # test targets: role: boundary needs a point-release tag and a full-suite target in its series
    from .boundary import check_targets
    errors += check_targets(load_yaml(specs.root / "tests" / "targets.yaml")["targets"])

    return errors


def _check_errors(specs: Specs, check_engine) -> list[str]:
    from .errors import CLOSE, OPEN
    from .patterns import check_pattern

    errors: list[str] = []
    rules: dict[str, dict[str, dict]] = {}  # engine -> rule id -> rule
    for doc_id, doc in specs.docs["errors"].items():
        path = specs.path("errors", doc_id)
        rel = path.relative_to(specs.root)
        check_engine(rel, doc["engine"])
        if path.stem != doc["engine"] or doc_id != doc["engine"]:
            errors.append(f"{rel}: must be errors/{doc['engine']}.yaml with id {doc['engine']}")
        own = rules.setdefault(doc["engine"], {})
        for r in doc.get("location", []):
            if r["id"] in own:
                errors.append(f"{rel}: rule {r['id']} listed twice")
            own[r["id"]] = r
            groups = {"near-text": 1, "near-token": 1}.get(r["kind"], 0) + (1 if r.get("line") == "group" else 0)
            if r["kind"] in ("near-text", "near-token") and "pattern" not in r:
                errors.append(f"{rel}: rule {r['id']}: a {r['kind']} rule needs a pattern (group 1: the text)")
            if r.get("line") and r["kind"] not in ("near-text", "near-token"):
                errors.append(f"{rel}: rule {r['id']}: `line` applies to near-text / near-token rules only")
            for key, kind in (("ellipsis", "near-text"), ("cut_after_bytes", "near-text"), ("trailing", "near-text"),
                              ("name", "near-token")):
                if key in r and r["kind"] != kind:
                    errors.append(f"{rel}: rule {r['id']}: `{key}` applies to {kind} rules only")
            if r.get("hint") and not r.get("name"):
                errors.append(f"{rel}: rule {r['id']}: `hint` marks a rule that looks for a name (`name`)")
            if "lines_from" in r and "line" not in r:
                errors.append(f"{rel}: rule {r['id']}: `lines_from` needs `line`")
            if "pattern" in r:
                errors += [f"{rel}: rule {r['id']}: regex {r['pattern']!r}: {p}" for p in check_pattern(r["pattern"], groups)]
    named: dict[str, set[str]] = {}
    for doc_id, test in specs.docs["errors-test"].items():
        rel = specs.path("errors-test", doc_id).relative_to(specs.root)
        for eid in test["engines"]:
            check_engine(rel, eid)
            if eid not in rules:
                errors.append(f"{rel}: {eid} has no errors/{eid}.yaml")
        for case in test["cases"]:
            sql = case["sql"]
            marks = (sql.count(OPEN), sql.count(CLOSE))
            if marks not in ((0, 0), (1, 1)) or (marks == (1, 1) and sql.index(OPEN) > sql.index(CLOSE)):
                errors.append(f"{rel}: {sql!r}: mark the range with one {OPEN} and one {CLOSE}")
            if marks == (1, 1) and "rule" not in case:
                errors.append(f"{rel}: {sql!r}: a located case names the rule that gives the range")
            for eid in (case.get("engines") or {e: {} for e in test["engines"]}):
                if "rule" in case:
                    named.setdefault(eid, set()).add(case["rule"])
                    if case["rule"] not in rules.get(eid, {}):
                        errors.append(f"{rel}: {sql!r}: {eid} has no location rule {case['rule']}")
                    elif marks == (1, 1) and rules[eid][case["rule"]]["kind"] == "none":
                        errors.append(f"{rel}: {sql!r}: rule {case['rule']} gives no range")
                    elif marks == (0, 0) and rules[eid][case["rule"]]["kind"] != "none":
                        errors.append(f"{rel}: {sql!r}: rule {case['rule']} gives a range; mark it")
                    elif "code" in case and rules[eid][case["rule"]].get("codes") and \
                            str(case["code"]) not in {str(c) for c in rules[eid][case["rule"]]["codes"]}:
                        errors.append(f"{rel}: {sql!r}: code {case['code']} is not one of rule {case['rule']}'s codes")
    for eid, own in sorted(rules.items()):
        errors += [f"errors/{eid}.yaml: no case of tests/errors names the rule {rid}"
                   for rid in own if rid not in named.get(eid, set())]
    errors += _replay_errors(specs)
    return errors


def _check_error_classes(specs: Specs, check_engine) -> list[str]:
    """The error lists (file names), the class rules (codes in every list of their range, patterns, ids) and the
    scenarios of tests/error-classes (every rule is provoked by one, or names its sources)."""
    from .errorcodes import CLASSES, _norm, stored_lists
    from .patterns import check_pattern

    errors: list[str] = []
    for doc_id, d in specs.docs.get("errorlist", {}).items():
        path = specs.path("errorlist", doc_id)
        rel = path.relative_to(specs.root)
        check_engine(rel, d["engine"])
        if path.parent.name != d["engine"] or path.stem != d["version"]:
            errors.append(f"{rel}: must be error-lists/{d['engine']}/{d['version']}.yaml")
        seen = set()
        for c in d["codes"]:
            if _norm(c["code"]) in seen:
                errors.append(f"{rel}: code {c['code']} listed twice")
            seen.add(_norm(c["code"]))
    lists = stored_lists(specs)
    rules: dict[str, dict[str, dict]] = {}
    for doc_id, doc in specs.docs["errors"].items():
        rel = specs.path("errors", doc_id).relative_to(specs.root)
        own = rules.setdefault(doc["engine"], {})
        versions = lists.get(doc["engine"], {})
        for r in doc.get("classes", []):
            where = f"{rel}: class rule {r['id']}"
            if r["id"] in own:
                errors.append(f"{where} listed twice")
            own[r["id"]] = r
            if r["class"] == "other":
                errors.append(f"{where}: `other` is the default, not a rule")
            if "codes" not in r and "code_prefixes" not in r and "min_severity" not in r:
                errors.append(f"{where}: needs codes, code_prefixes or min_severity")
            if r.get("extended") and not all(isinstance(c, int) for c in r.get("codes", [])):
                errors.append(f"{where}: `extended` applies to numeric codes (SQLite)")
            if "pattern" in r:
                errors += [f"{where}: regex {r['pattern']!r}: {p}" for p in check_pattern(r["pattern"])]
            for v, lst in sorted(versions.items()):
                if not in_range(v, r):
                    continue
                have = {_norm(c["code"]) for c in lst["codes"]}
                missing = [c for c in r.get("codes", []) if _norm(c) not in have]
                if missing:
                    errors.append(f"{where}: {missing} not in error-lists/{doc['engine']}/{v}.yaml (narrow the range)")
                for pre in r.get("code_prefixes", []):
                    if not any(h.startswith(_norm(pre)) for h in have):
                        errors.append(f"{where}: no code of error-lists/{doc['engine']}/{v}.yaml starts with {pre}")
    provoked: dict[str, set[str]] = {}
    for doc_id, test in specs.docs.get("error-classes-test", {}).items():
        rel = specs.path("error-classes-test", doc_id).relative_to(specs.root)
        ids = set()
        for eid in test["engines"]:
            check_engine(rel, eid)
        for sc in test["scenarios"]:
            if sc["id"] in ids:
                errors.append(f"{rel}: scenario {sc['id']} listed twice")
            ids.add(sc["id"])
            if sc["class"] not in CLASSES or sc["class"] == "other":
                errors.append(f"{rel}: {sc['id']}: class {sc['class']!r} is not a class of a rule")
            codes = sc["code"] if isinstance(sc["code"], list) else [sc["code"]]
            for eid in (sc.get("engines") or {e: {} for e in test["engines"]}):
                hits = [r for r in rules.get(eid, {}).values() if r["class"] == sc["class"] and ("min_severity" in r or any(
                    _norm(c) in {_norm(x) for x in r.get("codes", [])} or
                    any(_norm(c).startswith(_norm(p)) for p in r.get("code_prefixes", [])) or
                    (r.get("extended") and isinstance(c, int) and _norm(c & 0xFF) in {_norm(x) for x in r.get("codes", [])})
                    for c in codes))]
                if not hits:
                    errors.append(f"{rel}: {sc['id']}: no class rule of errors/{eid}.yaml gives {codes} the class {sc['class']}")
                for r in hits:
                    provoked.setdefault(eid, set()).update((r["id"], _norm(c)) for c in codes)
                if sc.get("retry") and not any("expect" in st for st in sc["steps"]):
                    errors.append(f"{rel}: {sc['id']}: a scenario with retry needs a step with `expect` that shows it")
    for eid, own in sorted(rules.items()):
        for rid, r in own.items():
            if r.get("sources"):
                continue
            done = {c for (i, c) in provoked.get(eid, set()) if i == rid}
            missing = [c for c in r.get("codes", []) if _norm(c) not in done]
            if missing or (("code_prefixes" in r or "min_severity" in r) and not done):
                errors.append(f"errors/{eid}.yaml: class rule {rid}: {missing or 'its codes'} provoked by no scenario of "
                              "tests/error-classes, and the rule names no sources")
    return errors


# the statement productions of an inventory: (item id prefix, production names); their alternatives' leading words
# (one level of nonterminals resolved) must start a rule, and classify as some statement
STATEMENT_PRODUCTIONS = {
    "mysql": ("sql", r"[a-z_]*_stmt|binlog_base64_event|change|checksum|commit|create|deallocate|"
                     r"execute|flush|get_diagnostics|grant|group_replication|help|kill|lock|prepare|purge|release|"
                     r"rename|reset|revoke|rollback|savepoint|set|start|uninstall|unlock|use|xa"),
    "mariadb": ("sql", r"[a-z_]*_stmt|alter|analyze|analyze_stmt_command|backup|begin_stmt_mariadb|"
                       r"binlog_base64_event|call|change|check|checksum|commit|create|deallocate|delete|describe|"
                       r"do|drop|execute|flush|get_diagnostics|grant|handler|help|insert|install|keycache|"
                       r"keyword_verb_clause|kill|load|lock|optimize|preload|prepare|purge|release|rename|repair|"
                       r"replace|reset|revoke|rollback|savepoint|select|set|show|shutdown|signal|resignal|slave|"
                       r"start|truncate|uninstall|unlock|update|use|xa|sp_unlabeled_block_not_atomic|"
                       r"sp_unlabeled_control|case_stmt_specification"),
    "postgresql": ("[a-z_]+", r"[A-Za-z]*Stmt"),
    "sqlite": ("sql", r"cmd|create_table|insert_cmd|oneselect|explain"),
}


TRUNCATED = "..."


def _statement_prefixes(items: list[dict], prefix: str, names: str) -> set[tuple[str, ...]]:
    """The leading words (up to 3) of the statement productions' alternatives, nonterminals resolved one level (an
    opt_ nonterminal may also be absent)."""
    import re as _re

    alts: dict[str, list[list[str]]] = {}
    statements = []
    for it in items:
        m = _re.match(rf"^({prefix}):([A-Za-z_]+): (.*)$", it["id"])
        if not m:
            continue
        syms = m.group(3).split()
        alts.setdefault(m.group(2), []).append(syms)
        if _re.fullmatch(names, m.group(2)):
            statements.append(syms)

    def words(syms: list[str], resolved: int) -> set[tuple[str, ...]]:
        out: set[tuple[str, ...]] = set()
        lead: list[str] = []
        for k, sym in enumerate(syms):
            if len(lead) == 3:
                break
            if _re.fullmatch(r"[A-Z][A-Z0-9_]*", sym):
                lead.append(sym)
                continue
            nt = _re.fullmatch(r"<([A-Za-z_]+)>", sym)
            if nt and nt.group(1) in alts and resolved < 2:
                rest = syms[k + 1:]
                for alt in alts[nt.group(1)]:
                    out |= {tuple(lead) + w for w in words(alt + rest, resolved + 1)}
                if nt.group(1).startswith("opt_"):
                    out |= {tuple(lead) + w for w in words(rest, resolved + 1)}
                return {w[:3] if TRUNCATED not in w[:3] else w[:w.index(TRUNCATED) + 1] for w in out}
            if not (nt and nt.group(1).startswith("opt_")):
                lead.append(TRUNCATED)  # a nonterminal not resolved: the words go on
            break
        return out | {tuple(lead)}

    return {w for syms in statements for w in words(syms, 0) if w and w[0] != TRUNCATED}


def _check_statements(specs: Specs, check_engine) -> list[str]:
    """statements/<engine>.yaml: ids, match sequences, that every syntax spec with a grammar for the engine is a class,
    that the inventory's statement keywords start some rule (or are listed in not_statements); tests/statements: the
    cases classify as they say at every tested version, and every rule is named by a case."""
    import re as _re

    from . import inventory as inv_mod
    from .statements import GAP, NAME, VARIABLE, classify, classify_unit

    errors: list[str] = []
    docs = {}
    for doc_id, doc in specs.docs.get("statements", {}).items():
        path = specs.path("statements", doc_id)
        rel = path.relative_to(specs.root)
        check_engine(rel, doc["engine"])
        if path.stem != doc["engine"] or doc_id != doc["engine"]:
            errors.append(f"{rel}: must be statements/{doc['engine']}.yaml with id {doc['engine']}")
        docs[doc["engine"]] = doc
        seen = set()
        for r in doc["rules"]:
            if r["id"] in seen:
                errors.append(f"{rel}: rule {r['id']} listed twice")
            seen.add(r["id"])
            for seq in r["match"]:
                flat = [w for el in seq for w in (el if isinstance(el, list) else [el])]
                if seq[0] == GAP or seq[-1] == GAP or any(seq[k] == GAP == seq[k + 1] for k in range(len(seq) - 1)):
                    errors.append(f"{rel}: rule {r['id']}: {seq}: a gap stands between two words")
                if any(w not in (GAP, NAME, VARIABLE) and w != w.upper() for w in flat):
                    errors.append(f"{rel}: rule {r['id']}: {seq}: words are upper case")
        classes = {r["class"] for r in doc["rules"]} | {p["id"] for p in doc.get("syntax_parts", [])}
        for sid, syn in specs.docs["syntax"].items():
            if doc["engine"] in syn.get("grammars", {}) and syn["id"] not in classes:
                errors.append(f"{rel}: the syntax spec {syn['id']} has a {doc['engine']} grammar but is no class")
        ids = {r["id"] for r in doc["rules"]}
        errors += [f"{rel}: batch.rest_of_batch: no rule {rid}" for rid in doc.get("batch", {}).get("rest_of_batch", [])
                   if rid not in ids]
        productions = STATEMENT_PRODUCTIONS.get(doc["engine"])
        if productions:
            firsts = {w for r in doc["rules"] for seq in r["match"]
                      for w in (seq[0] if isinstance(seq[0], list) else [seq[0]])}
            skip = {n["word"] for n in doc.get("not_statements", [])}
            missing_first, unclassified = set(), {}
            for version, inv in sorted(_inventories(specs).get(doc["engine"], {}).items()):
                for lead in _statement_prefixes(inv.get("items", []), *productions):
                    if lead[0] in skip or (lead[0] == "WITH" and doc.get("prefix", {}).get("with")):
                        continue
                    if lead[0] not in firsts and NAME not in firsts:
                        missing_first.add(lead[0])
                    elif (lead[-1] != TRUNCATED or len(lead) > 2) and \
                            classify(specs, doc["engine"], version, " ".join(w for w in lead if w != TRUNCATED)) is None:
                        unclassified.setdefault(" ".join(w for w in lead if w != TRUNCATED), version)
            errors += [f"{rel}: the inventory has statements that start with {w}, but no rule does (or list it in "
                       "not_statements)" for w in sorted(missing_first)]
            errors += [f"{rel}: the inventory has statements that start with {w} ({v}), but no rule matches it"
                       for w, v in sorted(unclassified.items())]
    versions: dict[str, list[str]] = {}
    for kw in specs.docs["keywords"].values():
        versions.setdefault(kw["engine"], []).append(kw["version"])
    named: dict[str, set[str]] = {}
    for doc_id, test in specs.docs.get("statements-test", {}).items():
        rel = specs.path("statements-test", doc_id).relative_to(specs.root)
        for eid in test["engines"]:
            check_engine(rel, eid)
            if eid not in docs:
                errors.append(f"{rel}: {eid} has no statements/{eid}.yaml")
                continue
            for case in test["cases"]:
                rng = (case.get("engines") or {}).get(eid, {})
                if case.get("engines") and eid not in case["engines"]:
                    continue
                if case.get("rule"):
                    named.setdefault(eid, set()).add(case["rule"])
                for v in versions.get(eid, []):
                    if not in_range(v, rng):
                        continue
                    got = classify(specs, eid, v, case["sql"])
                    if (got or {}).get("class") != case.get("class") or (got or {}).get("rule") != case.get("rule"):
                        errors.append(f"{rel}: {case['sql']!r} at {eid} {v}: {(got or {}).get('class')} by "
                                      f"{(got or {}).get('rule')}, expected {case.get('class')} by {case.get('rule')}")
                        break
                    if "statements" in case:
                        parts = [u["statement"] for u in classify_unit(specs, eid, v, case["sql"])]
                        if [p and [p["class"], p["rule"]] for p in parts] != \
                                [w and [w["class"], w["rule"]] for w in case["statements"]]:
                            errors.append(f"{rel}: {case['sql']!r} at {eid} {v}: statements "
                                          f"{[p and p['rule'] for p in parts]}, expected "
                                          f"{[w and w['rule'] for w in case['statements']]}")
                            break
                        named.setdefault(eid, set()).update(w["rule"] for w in case["statements"] if w)
    for eid, doc in sorted(docs.items()):
        errors += [f"statements/{eid}.yaml: no case of tests/statements names the rule {r['id']}"
                   for r in doc["rules"] if r["id"] not in named.get(eid, set())]

    errors += _check_classification(specs)
    from .selftest import check as selftest
    errors += selftest(specs)
    return errors


def _check_classification(specs: Specs) -> list[str]:
    """A consumer checks a statement against the grammar of its class (statements/<engine>.yaml). Every valid /
    semantic-error example of a syntax spec must pass that check too, at every version series in its range: when the
    classification sends it to another spec whose grammar claims coverage (complete / partial) and rejects it, either
    the classification or that grammar is wrong. The class grammar sees the unit, or the main statement from the
    classification's start (after a prefix such as MariaDB SET STATEMENT ... FOR)."""
    from .grammar_coverage import coverage_for
    from .specs import in_range
    from .statements import classify
    from .syntax import grammar_accepts

    errors, seen = [], set()
    for sid, syn in sorted(specs.docs.get("syntax", {}).items()):
        for ex in syn.get("examples", []):
            if ex.get("expect") not in ("valid", "semantic-error") or ex.get("gap"):
                continue
            for eng, rng in ex["engines"].items():
                entry = syn["grammars"].get(eng)
                if entry is None or entry.get("wrap") or entry.get("lexical") or eng not in specs.docs.get("statements", {}):
                    continue
                for v in [s["series"] for s in specs.get("engine", eng)["versions"]]:
                    if not in_range(v, rng) or parse_version(v) < parse_version(entry.get("since", "0")):
                        continue
                    try:
                        c = classify(specs, eng, v, ex["sql"])
                    except Exception:
                        continue
                    if not c or c["class"] == sid or (sid, eng, ex["sql"]) in seen:
                        continue
                    cls = c["class"]
                    if eng not in specs.docs.get("syntax", {}).get(cls, {}).get("grammars", {}):
                        continue
                    level = coverage_for(specs, cls, eng, v)["level"]
                    if level not in ("complete", "partial"):
                        continue
                    main = ex["sql"].encode()[c.get("start", 0):].decode(errors="replace")
                    if grammar_accepts(specs, cls, eng, v, ex["sql"]) or grammar_accepts(specs, cls, eng, v, main):
                        continue
                    seen.add((sid, eng, ex["sql"]))
                    errors.append(f"{specs.path('syntax', sid).relative_to(specs.root)}: {ex['sql']!r} at {eng} {v}: "
                                  f"classified as {cls} (rule {c['rule']}), whose grammar ({level}) rejects it")
    return errors


def _replay_errors(specs: Specs) -> list[str]:
    """The errors the servers sent in the last test run (dist/verification.json, when present), replayed offline: rule
    edits are checked without servers. Cases whose statement changed since are skipped."""
    import json

    from .errors import case_applies, locate, mark, parse_case

    path = specs.root / "dist" / "verification.json"
    if not path.is_file():
        return []
    errors = []
    cases = {}
    for doc_id, test in specs.docs["errors-test"].items():
        for case in test["cases"]:
            cases.setdefault((doc_id, parse_case(case["sql"])[0]), []).append(case)
    engines = {t["id"]: t["engine"] for t in load_yaml(specs.root / "tests" / "targets.yaml")["targets"]}
    for r in json.loads(path.read_text(encoding="utf-8")).get("results", []):
        if r.get("kind") != "errors" or r.get("target") not in engines:
            continue
        for t in r.get("texts") or []:
            case = next((c for c in cases.get((r["id"], t["sql"]), [])
                         if case_applies(c, engines[r["target"]], r["version"])), None)
            if case is None:
                continue
            sql, want = parse_case(case["sql"])
            got = locate(specs, engines[r["target"]], r["version"], sql, t["code"], t["message"], t.get("fields"))
            rng = (got["start"], got["end"]) if got and "start" in got else None
            if rng != want or (got or {}).get("rule") != case.get("rule"):
                errors.append(f"tests/errors/{r['id']}.yaml: {case['sql']!r}: the error {r['target']} sent last "
                              f"({t['code']} {t['message']!r}) now gives {mark(sql, rng)!r} by {(got or {}).get('rule')}")
    return errors
