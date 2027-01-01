"""`dbspecs show`: resolve specs for one engine/version so consumers don't re-implement range logic.

Every resolver returns plain data (used for --json); render_text() turns it into compact text.
"""

from __future__ import annotations

import re

from .ebnf import Grammar, grammar_to_ebnf, matches
from .specs import Specs, apply_transform, in_range, parse_version, statement_for, variant_for
from .syntax import examples_for, lexical_for, load_grammar

KIND_ALIASES = {
    "keywords": "keywords", "keyword": "keywords",
    "capability": "capability", "capabilities": "capability", "cap": "capability",
    "query": "query", "queries": "query",
    "operation": "operation", "operations": "operation", "op": "operation",
    "syntax": "syntax",
    "engine": "engine", "engines": "engine",
    "lexical": "lexical",
    "protocol": "protocol", "protocols": "protocol",
}


class ShowError(Exception):
    pass


# --- helpers ----------------------------------------------------------------

def _resolve_id(specs: Specs, kind: str, ident: str) -> str:
    ids = specs.docs[kind]
    if ident in ids:
        return ident
    hits = [i for i in ids if i.endswith("." + ident)]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise ShowError(f"'{ident}' is ambiguous: {', '.join(sorted(hits))}")
    raise ShowError(f"unknown {kind} '{ident}'. Known: {', '.join(sorted(ids))}")


def _check_engine(specs: Specs, engine: str | None):
    if engine and engine not in specs.docs["engine"]:
        raise ShowError(f"unknown engine '{engine}'. Known: {', '.join(sorted(specs.docs['engine']))}")


def _check_version(version: str | None):
    if version:
        try:
            parse_version(version)
        except ValueError:
            raise ShowError(f"not a version: '{version}' (use e.g. 8.0.13)")


def _range_text(entry: dict) -> str:
    parts = []
    if "since" in entry:
        parts.append(f">= {entry['since']}")
    if "until" in entry:
        parts.append(f"< {entry['until']}")
    return ", ".join(parts) or "all versions"


def _evidence(entry: dict) -> list[str]:
    return sorted({s["evidence"] for s in entry.get("sources", [])})


# --- resolvers --------------------------------------------------------------

def resolve_list(specs: Specs, kind: str | None) -> dict:
    kinds = [kind] if kind else ["engine", "capability", "query", "operation", "syntax", "lexical", "protocol"]
    out = {}
    for k in kinds:
        out[k] = {i: (d.get("title") or d.get("name") or d.get("description", "")) for i, d in sorted(specs.docs[k].items())}
    return {"kind": "list", "items": out}


def resolve_capability(specs: Specs, cap_id: str, engine: str | None, version: str | None) -> dict:
    cap = specs.get("capability", cap_id)
    res = {"kind": "capability", "id": cap_id, "title": cap["title"], "description": cap.get("description")}
    engines = [engine] if engine else sorted(set(specs.docs["engine"]) | set(cap["support"]))
    res["engines"] = {}
    for e in engines:
        stmts = cap["support"].get(e, [])
        if version and engine:
            st = statement_for(stmts, version)
            res["engines"][e] = {
                "version": version,
                "status": st["status"] if st else "unknown",
                "applies": _range_text(st) if st else None,
                "notes": st.get("notes", []) if st else [],
                "evidence": _evidence(st) if st else [],
            }
        else:
            res["engines"][e] = [{"range": _range_text(s), "status": s["status"], "notes": s.get("notes", [])}
                                 for s in stmts] or [{"range": "all versions", "status": "unknown", "notes": []}]
    return res


def _rule_text(rule: dict) -> str:
    if "column" in rule:
        text = f"column {rule['column']!r}"
        if "null_if" in rule:
            text += f" ({rule['null_if']!r} -> NULL)"
        if "map" in rule:
            text += " mapped " + ", ".join(f"{k!r}->{v!r}" for k, v in rule["map"].items())
        if "equals" in rule:
            text += f" == {rule['equals']!r}"
        if "contains" in rule:
            text += f" contains word {rule['contains']!r}"
        if rule.get("empty_as_null"):
            text += " ('' -> NULL)"
        return text
    if "param" in rule:
        return f"parameter :{rule['param']}"
    if "const" in rule:
        return f"constant {rule['const']!r}"
    return "row number (1-based)"


def _byte(sql: str, i: int) -> int:
    return len(sql[:i].encode())


def _query_params(q: dict, params: dict[str, str]) -> dict:
    types = {p["name"]: p["type"] for p in q.get("parameters", [])}
    out = {}
    for name, value in params.items():
        if name not in types:
            raise ShowError(f"--param {name}: the query has no such parameter")
        if types[name] == "integer":
            value = int(value)
        elif types[name] == "boolean":
            value = value.lower() in ("1", "true", "yes", "on")
        out[name] = value
    return out


def _run_variant(specs: Specs, q: dict, var: dict, sql: str, engine: str, version: str, params: dict | None,
                 rows: list | None, settings: dict[str, str]) -> dict:
    """README, "Queries and templates": the SQL with inline parameters and placeholder positions; transformed rows."""
    from .lexer import lexer_for
    from .specs import QuoteError, placeholders, query_sql

    out: dict = {}
    if params is not None:
        try:
            lexical = specs.get("lexical", specs.get("engine", engine)["lexical"])
            text, bind = query_sql(var, sql, lexical, params, version, settings)
            found = placeholders(lexer_for(specs, engine, version, settings), text)
            out["rendered"] = {"sql": text, "placeholders": [
                {"name": name, "start": _byte(text, a), "end": _byte(text, b)} for a, b, name in found]}
        except (QuoteError, KeyError) as exc:
            out["rendered"] = {"error": str(exc).strip("'\"")}
    if rows is not None:
        try:
            out["rows"] = apply_transform(var, rows, params or {}, q["result"]["columns"])
        except (KeyError, ValueError) as exc:
            out["rows"] = {"error": str(exc).strip("'\"")}
    return out


def resolve_query(specs: Specs, q_id: str, engine: str | None, version: str | None,
                  params: dict[str, str] | None = None, rows: list | None = None,
                  settings: dict[str, str] | None = None) -> dict:
    q = specs.get("query", q_id)
    base = specs.path("query", q_id).parent
    res = {
        "kind": "query", "id": q_id, "title": q["title"], "description": q.get("description"),
        "parameters": q.get("parameters", []),
        "placeholders": ":name - translate to the driver's style (README, \"Queries and templates\")",
        "result": q["result"],
        "gaps": q.get("gaps", []),
    }
    if engine and version:
        var = variant_for(q, engine, version)
        if var:
            res["variant"] = {"engine": engine, "version": version, "applies": _range_text(var),
                              "file": str((base / var["file"]).relative_to(specs.root)),
                              "notes": var.get("notes", []),
                              "sql": (base / var["file"]).read_text(encoding="utf-8")}
            for key in ("inline_parameters", "pivot", "transform", "extra_columns"):
                if key in var:
                    res["variant"][key] = var[key]
            typed = _query_params(q, params) if params is not None else None
            res["variant"].update(_run_variant(specs, q, var, res["variant"]["sql"], engine, version, typed, rows,
                                               settings or {}))
        else:
            res["variant"] = None
    else:
        res["variants"] = [{"engine": v["engine"], "applies": _range_text(v), "file": v["file"]}
                           for v in q["variants"] if not engine or v["engine"] == engine]
    return res


def resolve_operation(specs: Specs, op_id: str, engine: str | None, version: str | None,
                      params: dict[str, str] | None = None, settings: dict[str, str] | None = None) -> dict:
    from .specs import implementation_for, operation_sql

    op = specs.get("operation", op_id)
    res = {"kind": "operation", "id": op_id, "title": op["title"], "description": op.get("description"),
           "parameters": op["parameters"]}
    if engine and version:
        impl = statement_for(op["implementations"].get(engine, []), version)
        res["implementation"] = None if impl is None else {
            "engine": engine, "version": version, "applies": _range_text(impl), **{
                k: impl[k] for k in ("status", "method", "template", "steps", "protocol_call", "requires",
                                     "result_column", "transactional", "caveats", "notes") if k in impl}}
        if params is not None:
            usable = implementation_for(op, engine, version)
            if usable is None:
                res["rendered"] = {"error": f"operation {op_id} not available for {engine} {version}"}
            else:
                try:
                    lexical = specs.get("lexical", specs.get("engine", engine)["lexical"])
                    res["rendered"] = {"statements": operation_sql(op, usable, lexical, params, version,
                                                                   settings or {})}
                except (KeyError, ValueError) as exc:
                    res["rendered"] = {"error": str(exc).strip("'\"")}
    else:
        res["implementations"] = {e: [{"range": _range_text(i), "status": i["status"],
                                       "template": i.get("template"), "method": i.get("method", "template")}
                                      for i in impls]
                                  for e, impls in op["implementations"].items() if not engine or e == engine}
    return res


def resolve_syntax(specs: Specs, syn_id: str, engine: str | None, version: str | None, sql: str | None,
                   settings: dict[str, str] | None = None) -> dict:
    syn = specs.get("syntax", syn_id)
    res = {"kind": "syntax", "id": syn_id, "title": syn["title"]}
    if not engine:
        res["grammars"] = {e: {"since": g.get("since"), "file": g["file"]} for e, g in syn["grammars"].items()}
        return res
    if engine not in syn["grammars"]:
        raise ShowError(f"no {syn_id} grammar for {engine}; available: {', '.join(syn['grammars'])}")
    g = syn["grammars"][engine]
    if version and not in_range(version, g):
        raise ShowError(f"the {syn_id} grammar for {engine} describes "
                        f"{g.get('since', 'any')} - {g.get('until', 'newest')} (since inclusive, until exclusive), not {version}")
    grammar = load_grammar(specs, syn_id, engine)
    if version:
        grammar = grammar.for_version(version)
    res.update({"engine": engine, "version": version, "start": g["start"], "notes": g.get("notes", []),
                "case_sensitive_keywords": bool(g.get("case_sensitive_keywords")),
                "severity": g.get("severity", "error"), "ebnf": grammar_to_ebnf(grammar),
                "builtins": "identifier (not reserved), unreserved_identifier (no reserved word at all), word (no grammar keyword), label (any word or quoted identifier), operator (one operator token of the lexer), string_literal, text_string (no national / hex / bit / charset prefix), integer, number, expression (loose: balanced tokens), tokens (balanced, with commas), token (one token, no bracket, comma or semicolon); A - B: A except B; name:role (label:table): what the name stands for (README, Name roles); keywords: those of the merged grammar"})
    if g.get("uses"):
        res["uses"] = g["uses"]
        res["overrides"] = g.get("overrides", [])
        by_origin: dict[str, list[str]] = {}
        for name in sorted(grammar.imported):
            by_origin.setdefault(grammar.imported[name].removesuffix(f"-{engine}"), []).append(name)
        res["imported_ebnf"] = {origin: grammar_to_ebnf(Grammar({n: grammar.rules[n] for n in names}, names))
                                for origin, names in by_origin.items()}
    from .grammar_coverage import coverage, coverage_for
    res["coverage"] = coverage_for(specs, syn_id, engine, version) if version else coverage(specs, syn_id, engine)
    if version:
        res["examples"] = [{"sql": ex["sql"], "expect": ex["expect"]} | ({"gap": ex["gap"]} if ex.get("gap") else {})
                           for _, ex in examples_for(syn, engine, version)]
    if sql is not None:
        if not version:
            raise ShowError("--sql needs --version")
        from .diagnostics import diagnose, public
        from .syntax import grammar_accepts  # the entry's own tokenizer lexical (embedded languages)
        ok = grammar_accepts(specs, syn_id, engine, version, sql)
        res["check"] = {"sql": sql, "grammar_accepts": ok,
                        "diagnosis": public(diagnose(specs, syn_id, engine, version, sql, settings), sql),
                        "hint": "grammar only - the server may still reject it (names, types, semantics)"}
        if g.get("severity") == "warning":
            res["check"]["hint"] = ("the statement runs either way: the server reports a mismatch as a warning and "
                                    "ignores the text")
    return res


def resolve_doc(specs: Specs, kind: str, ident: str) -> dict:
    return {"kind": kind, "id": ident, "document": specs.get(kind, ident)}


def resolve_keywords(engine: str, version: str, word: str | None) -> dict:
    from . import keywords as kw

    found = kw.resolve(engine, version)
    if found is None:
        raise ShowError(f"no keyword data for {engine} <= {version}; generated versions: "
                        + ", ".join(sorted(kw.stored_files().get(engine, {}), key=parse_version)))
    doc, exact = found
    res = {"kind": "keywords", "engine": engine, "version": version, "data_version": doc["version"], "exact": exact,
           "method": doc["method"], "complete": doc["complete"], "notes": doc.get("notes", []),
           "reserved": doc["reserved"], "nonreserved": doc.get("nonreserved", [])}
    if word:
        w = word.upper()
        res["word"] = {"word": w, "status": "reserved" if w in doc["reserved"]
                       else "nonreserved" if w in res["nonreserved"]
                       else ("not a keyword" if doc["complete"] else "not reserved (nonreserved list unknown)")}
    return res


def resolve_types(specs: Specs, engine: str, version: str, word: str | None) -> dict:
    """The data types of a version (README, "Data types"): the curated entries with the spellings its list has."""
    from .types import resolve_list as resolve_type_list, spellings

    cat = specs.docs["types"].get(engine)
    found = resolve_type_list(specs, engine, version) if cat else None
    if found is None:
        raise ShowError(f"no type list for {engine} <= {version}")
    got = {t["name"].lower(): t for t in found["types"]}
    types = []
    for entry in cat["types"]:
        sp = [{"name": s, **{k: v for k, v in got[s.lower()].items() if k != "name"}}
              for s in spellings(entry) if s.lower() in got]
        if not sp:
            continue
        if word and word.lower() not in {s["name"].lower() for s in sp}:
            continue
        types.append({k: v for k, v in entry.items() if k != "aliases"} | {"spellings": sp})
    return {"kind": "types", "engine": engine, "version": version, "data_version": found["version"],
            "exact": found["version"] == version, "complete": found["complete"], "types": types}


def resolve_functions(specs: Specs, engine: str, version: str, name: str | None) -> dict:
    """The built-in functions of a version (README, "Functions"), with the curated additions."""
    from .functions import resolve_list as resolve_function_list

    found = resolve_function_list(specs, engine, version)
    if found is None:
        raise ShowError(f"no function list for {engine} <= {version}")
    curated = {c["name"]: c for c in specs.docs["functions"].get(engine, {}).get("functions", [])}
    from .functions import forms_for, constructs_for

    funcs = [f | {k: v for k, v in curated.get(f["name"], {}).items() if k not in ("name", "forms")} for f in found["functions"]
             if not name or f["name"].lower() == name.lower()]
    funcs += [{"name": c["name"], "construct": True, "kinds": c["kinds"], "signatures": [],
               **{k: v for k, v in c.items() if k in ("docs", "description", "notes")}}
              for c in constructs_for(specs, engine, version) if not name or c["name"].lower() == name.lower()]
    forms = forms_for(specs, engine, version)
    for f in funcs:  # the forms in force at this version
        if f["name"].upper() in forms:
            f["forms"] = [{k: v for k, v in x.items() if k in ("text", "values", "notes")} for x in forms[f["name"].upper()]]
    funcs.sort(key=lambda f: f["name"].upper())
    return {"kind": "functions", "engine": engine, "version": version, "data_version": found["version"],
            "exact": found["version"] == version, "complete": found["complete"], "functions": funcs}


def resolve_objects(specs: Specs, engine: str, version: str, name: str | None) -> dict:
    """The system objects of a version (README, "System objects"); NAME with or without its schema."""
    from .objects import resolve_list as resolve_object_list

    found = resolve_object_list(specs, engine, version)
    if found is None:
        raise ShowError(f"no object list for {engine} <= {version}")
    want = name.lower() if name else None
    objects = [o for o in found["objects"]
               if not want or want in (o["name"].lower(), f"{o.get('schema', '')}.{o['name']}".lower())]
    if want and not objects:
        raise ShowError(f"no system object {name} in the list of {engine} {found['version']}")
    return {"kind": "objects", "engine": engine, "version": version, "data_version": found["version"],
            "exact": found["version"] == version, "complete": found["complete"], "objects": objects,
            **({"names": found["names"]} if "names" in found and not want else {})}


def resolve_profile(specs: Specs, engine: str, version: str) -> dict:
    """Everything relevant for one engine/version at a glance (also usable as LLM context)."""
    eng = specs.get("engine", engine)
    lex = lexical_for(specs, engine)
    caps = {}
    for cap_id, cap in sorted(specs.docs["capability"].items()):
        st = statement_for(cap["support"].get(engine, []), version)
        caps[cap_id] = {"title": cap["title"], "status": st["status"] if st else "unknown",
                        "note": (st.get("notes") or [None])[0] if st else None}
    queries = {}
    for q_id, q in sorted(specs.docs["query"].items()):
        var = variant_for(q, engine, version)
        queries[q_id] = var["file"] if var else None
    ops = {}
    for op_id, op in sorted(specs.docs["operation"].items()):
        impl = statement_for(op["implementations"].get(engine, []), version)
        ops[op_id] = impl["status"] if impl else "unknown"
    syntax = [s for s, d in sorted(specs.docs["syntax"].items()) if engine in d["grammars"]]
    def _cond(q):
        if "when" not in q:
            return ""
        w = q["when"]
        word = "unless" if w.get("effect") == "disables" else "if"
        return f" ({word} {w['setting']}={w.get('value')})"

    ident_quotes = [f"{q['open']}...{q['close']}{_cond(q)}" for q in lex["identifiers"]["quotes"] if "prefix" not in q]
    return {
        "kind": "profile", "engine": engine, "name": eng["name"], "version": version,
        "protocols": [{**p, "default_port": p.get("default_port", specs.get("protocol", p["id"]).get("default_port"))}
                      for p in eng["protocols"]],
        "lexical": {
            "identifier_quotes": ident_quotes,
            "preferred_quote": lex["identifiers"].get("preferred_quote"),
            "case_folding": lex["identifiers"].get("case_folding"),
            "max_identifier_length": lex["identifiers"].get("max_length"),
            "comments": [c["open"] + (" ... " + c["close"] if "close" in c else "") for c in lex["comments"]],
            "statement_terminator": lex["statements"]["terminator"],
            "client_delimiter_command": lex["statements"].get("client_delimiter_command", {}).get("keyword"),
            "parameter_placeholders": [p["pattern"] for p in lex.get("parameters", []) if "when" not in p],
        },
        "capabilities": caps,
        "queries": queries,
        "operations": ops,
        "syntax": syntax,
    }


def resolve_lexing(specs: Specs, kind: str, engine: str | None, version: str | None, sql: str | None,
                   settings: dict[str, str], params: dict[str, str] | None = None) -> dict:
    from .lexer import lexer_for, split

    if not (engine and version):
        raise ShowError(f"{kind} needs --engine and --version")
    if sql is None:
        raise ShowError(f"{kind} needs --sql or --file")
    lexer = lexer_for(specs, engine, version, settings)
    res = {"kind": kind, "engine": engine, "version": version, "settings": settings,
           "offsets": "UTF-8 bytes; end exclusive"}
    if kind == "tokens":
        res["tokens"] = [t.to_json(sql) for t in lexer.tokens(sql)]
    elif kind == "highlight":
        from .highlight import classify

        res["tokens"] = [c.to_json(sql) for c in classify(lexer, engine, version, sql, specs)]
    else:
        whole = (params or {}).get("whole_executable_comments", "false")
        if whole not in ("true", "false"):
            raise ShowError("--param whole_executable_comments=true or false")
        res["options"] = {"whole_executable_comments": whole == "true"}
        res["units"] = [u.to_json(sql) for u in split(lexer, sql, whole_executable_comments=whole == "true")]
    return res


def resolve(specs: Specs, kind: str, ident: str | None, engine: str | None, version: str | None,
            sql: str | None = None, settings: dict[str, str] | None = None, params: dict[str, str] | None = None,
            rows: list | None = None) -> dict:
    _check_engine(specs, engine)
    _check_version(version)
    if version and not engine:
        raise ShowError("--version needs --engine")
    if kind == "list":
        return resolve_list(specs, KIND_ALIASES.get(ident) if ident else None)
    if kind == "complete":
        from .completion import CURSOR, complete_marked, grammar_at, public

        marker = (params or {}).get("cursor", CURSOR) if isinstance(params, dict) else CURSOR
        if not (engine and version) or sql is None or marker not in sql:
            raise ShowError(f"complete needs --engine, --version and --sql with the cursor written as {marker} "
                            "(another marker: --param cursor=<text>)")
        plain = sql.replace(marker, "", 1)
        return {"kind": "complete", "engine": engine, "version": version, "sql": plain,
                "offsets": "UTF-8 bytes of the whole input without the cursor marker; end exclusive",
                **public(answer := complete_marked(specs, engine, version, sql, marker), plain),
                "grammar": grammar_at(specs, engine, version, plain, sql.index(marker), answer)}
    if kind in ("diagnose", "diagnostics"):
        from .diagnostics import diagnose_unit, public
        from .lexer import lexer_for, split

        if not (engine and version) or sql is None:
            raise ShowError("diagnose needs --engine, --version and --sql / --file")
        out = []
        for unit in split(lexer_for(specs, engine, version, settings or {}), sql):
            if unit.kind != "client-command":
                before, text = sql[:unit.start], sql[unit.start:unit.end]
                for part in diagnose_unit(specs, engine, version, text, settings or {}):
                    out.append({"start": len((before + text[:part["start"]]).encode()),
                                "end": len((before + text[:part["end"]]).encode()), "class": part["class"],
                                "diagnosis": public(part["diagnosis"], text, before)})
        return {"kind": "diagnose", "engine": engine, "version": version, "offsets": "UTF-8 bytes; end exclusive",
                "statements": out}
    if kind in ("errors", "error"):
        return resolve_errors(specs, engine, version, sql, params or {}, settings or {})
    if kind in ("statement", "statements"):
        from .lexer import split, lexer_for
        from .statements import classify_unit, rules_for

        if not (engine and version):
            raise ShowError("statement needs --engine and --version")
        if sql is None:
            return {"kind": "statement", "engine": engine, "version": version, "rules": rules_for(specs, engine, version)}
        out = []
        for unit in split(lexer_for(specs, engine, version, settings or {}), sql):
            text = sql[unit.start:unit.end]
            entry = {"sql": text, "kind": unit.kind}
            if unit.kind != "client-command":  # a command of the client program (\\c, DELIMITER): no statement
                parts = []
                for part in classify_unit(specs, engine, version, text, settings or {}):
                    got = part["statement"]
                    if got:
                        got = {**got, "start": len(sql[:unit.start + got["start"]].encode())}
                    parts.append({"start": len(sql[:unit.start + part["start"]].encode()),
                                  "end": len(sql[:unit.start + part["end"]].encode()), "statement": got})
                entry["statement"] = parts[0]["statement"] if parts else None
                if len(parts) > 1:
                    entry["statements"] = parts
            if unit.changes_setting:  # later units lex with the new value: read it back from the server
                entry["changes_setting"] = unit.changes_setting
            out.append(entry)
        return {"kind": "statement", "engine": engine, "version": version, "offsets": "UTF-8 bytes", "units": out}
    if kind in ("tokens", "split", "highlight"):
        return resolve_lexing(specs, kind, engine, version, sql, settings or {}, params)
    if kind == "profile":
        if not (engine and version):
            raise ShowError("profile needs --engine and --version")
        return resolve_profile(specs, engine, version)
    if kind in ("keywords", "keyword"):
        if not (engine and version):
            raise ShowError("keywords needs --engine and --version")
        return resolve_keywords(engine, version, ident)
    if kind in ("connection", "connect"):
        if not (engine and version):
            raise ShowError("connection needs --engine and --version")
        return resolve_connection(specs, engine, version)
    if kind in ("objects", "object"):
        if not (engine and version):
            raise ShowError("objects needs --engine and --version")
        return resolve_objects(specs, engine, version, ident)
    if kind in ("functions", "function"):
        if not (engine and version):
            raise ShowError("functions needs --engine and --version")
        return resolve_functions(specs, engine, version, ident)
    if kind in ("types", "type"):
        if not (engine and version):
            raise ShowError("types needs --engine and --version")
        return resolve_types(specs, engine, version, ident)
    if kind not in KIND_ALIASES:
        raise ShowError(f"unknown kind '{kind}'. Use: list, profile, {', '.join(sorted(set(KIND_ALIASES.values())))}")
    kind = KIND_ALIASES[kind]
    if kind in ("lexical", "engine", "protocol") and not ident:
        if kind == "protocol" or not engine:
            raise ShowError(f"{kind} needs an id" + (" or --engine" if kind != "protocol" else ""))
        ident = engine if kind == "engine" else specs.get("engine", engine)["lexical"]
    if not ident:
        return resolve_list(specs, kind)
    ident = _resolve_id(specs, kind, ident)
    if kind == "capability":
        return resolve_capability(specs, ident, engine, version)
    if kind == "query":
        if (params is not None or rows is not None) and not (engine and version):
            raise ShowError("--param / --rows need --engine and --version")
        return resolve_query(specs, ident, engine, version, params, rows, settings)
    if kind == "operation":
        if params is not None and not (engine and version):
            raise ShowError("--param needs --engine and --version")
        return resolve_operation(specs, ident, engine, version, params, settings)
    if kind == "syntax":
        return resolve_syntax(specs, ident, engine, version, sql, settings)
    return resolve_doc(specs, kind, ident)


# --- text rendering ---------------------------------------------------------

def _bullets(lines, indent="  "):
    return [f"{indent}- {line}" for line in lines]


def _diagnosis_lines(d: dict) -> list[str]:
    out = [d["status"] + (f" ({d['code']})" if "code" in d else "") + (f", {d['reason']}" if "reason" in d else "")]
    if "start" in d:
        out[0] += f" at {d['start']}-{d['end']}" + (f" {d['found']!r}" if d["found"] else "")
        if d["expected"]:
            out.append("expected: " + " ".join(d["expected"]))
    return out


def render_text(res: dict) -> str:
    import yaml

    k = res["kind"]
    out: list[str] = []
    if k == "list":
        for kind, items in res["items"].items():
            out.append(f"{kind}:")
            width = max((len(i) for i in items), default=0)
            out += [f"  {i.ljust(width)}  {t}" for i, t in items.items()]
        return "\n".join(out)

    if k == "statement":
        if "units" not in res:
            for r in res["rules"]:
                words = " | ".join(" ".join(e if isinstance(e, str) else "(" + "|".join(e) + ")" for e in m) for m in r["match"])
                out.append(f"{r['id']:<24} {r['class']:<30} {words}")
            return "\n".join(out)
        def line(st):
            if not st:
                return "unknown statement"
            return (f"class {st['class']} (rule {st['rule']}), rows {st['rows']}, writes {st['writes']}, "
                    f"transaction {st['transaction']}" + (f", changes {', '.join(st['changes'])}" if st.get("changes") else ""))

        for u in res["units"]:
            out.append(repr(u["sql"][:60]))
            if u["kind"] == "client-command":
                out.append("  client command (not sent to the server)")
            elif "statements" in u:
                for part in u["statements"]:
                    out.append(f"  bytes {part['start']}-{part['end']}: {line(part['statement'])}")
            else:
                out.append(f"  {line(u['statement'])}")
            if u.get("changes_setting"):
                out.append(f"  changes {', '.join(u['changes_setting'])}: later units need the new value (--setting)")
        return "\n".join(out)
    if k == "diagnose":
        for s in res["statements"]:
            out.append(f"bytes {s['start']}-{s['end']}, {s['class'] or 'unknown statement'}:")
            out += [f"  {line}" for line in _diagnosis_lines(s["diagnosis"])]
        return "\n".join(out)
    if k == "errors":
        if "error" in res:
            e = res["error"]
            facts = ", ".join(f"{key} {e[key]}" for key in ("name", "sqlstate", "severity", "kind") if key in e)
            out.append(f"code:       {e['code']}" + (f" ({facts})" if facts else " (not in the error list)"))
            out.append(f"class:      {e['class']}" + (f" (rule {e['rule']})" if "rule" in e else "")
                       + (f", retry the {e['retry']}" if "retry" in e else ""))
            if "location" not in res:
                return "\n".join(out)
        if "location" in res:
            loc = res["location"]
            out.append(f"error:      {res['code']} {res['message']!r}" + (f" {res['fields']}" if res["fields"] else ""))
            if loc is None:
                out.append("location:   unknown (no rule gives a range)")
            elif "start" not in loc:
                out.append(f"location:   none (rule {loc['rule']}: the message carries no location)")
            else:
                out.append(f"location:   {loc['start']}-{loc['end']} {loc['text']!r} (rule {loc['rule']}"
                           + (", hint: the only token with the name the message gives" if loc.get("hint") else "") + ")")
            return "\n".join(out)
        for r in res["rules"]:
            what = ", ".join(f"{key}={r[key]}" for key in ("codes", "line", "lines_from", "trailing", "cut_after_bytes",
                                                            "ellipsis", "name", "hint") if key in r)
            out.append(f"{r['id']:<20} {r['kind']:<13} {r.get('pattern', '(any message)')}" + (f"  [{what}]" if what else ""))
        if res.get("classes"):
            out.append("classes:")
            for r in res["classes"]:
                what = " ".join(str(c) for c in r.get("codes", [])) + "".join(f" {p}*" for p in r.get("code_prefixes", []))
                out.append(f"  {r['class']:<17} {what}" + (f"  /{r['pattern']}/" if "pattern" in r else "")
                           + (f"  retry: {r['retry']}" if "retry" in r else ""))
        return "\n".join(out)
    if k == "tokens":
        for t in res["tokens"]:
            extra = " ".join(f"{key}={t[key]}" for key in ("sub", "version", "terminator", "count", "unterminated")
                             if key in t)
            out.append(f"{t['start']:>6}-{t['end']:<6} {t['kind']:<17} {t['text']!r}" + (f"  {extra}" if extra else ""))
        return "\n".join(out)
    if k == "complete":
        out.append(f"slots:      {', '.join(res['slots']) or '(none: inside a string, comment or variable)'}")
        if res["qualifier"]:
            r = res["qualifier"]["relation"]
            out.append(f"qualifier:  {res['qualifier']['text']} -> " + (
                f"{r.get('name') or '(derived)'}" + (f" AS {r['alias']}" if r.get("alias") else "") if r else "unresolved"))
        for r in res["relations"]:
            cols = f" ({', '.join(r['columns'])})" if r.get("columns") else ""
            out.append(f"relation:   {r.get('name') or '(derived)'}" + (f" AS {r['alias']}" if r.get("alias") else "")
                       + f" [{r['kind']}]{cols}")
        out.append(f"replace:    {res['replace']['start']}-{res['replace']['end']} {res['replace']['text']!r}")
        if res["signature"]:
            s = res["signature"]
            outer = " in " + ", ".join(f"{o['function']}#{'?' if o['argument'] is None else o['argument']}" for o in s["outer"]) if s["outer"] else ""
            out.append(f"signature:  {s['function']} argument {'?' if s['argument'] is None else s['argument']}{outer}")
            for p in s.get("params", []):
                out.append(f"parameter:  {p['name']} ({p['slot']}" + (": " + ", ".join(p["values"]) if p.get("values") else "") + ")")
        for c in res.get("ctes", []):
            out.append(f"cte:        {c['name']}" + (f" ({', '.join(c['columns'])})" if c.get("columns") else ""))
        if res["grammar"]:
            out.append(f"grammar:    {' '.join(res['grammar']['expected'])}" + (" (loose: others can fit)" if res["grammar"]["loose"] else ""))
        return "\n".join(out)
    if k == "objects":
        approx = "" if res["exact"] else " - approximate: other patch levels / series can differ"
        out.append(f"{res['engine']} {res['version']}: object list from {res['data_version']}{approx}")
        single = len(res["objects"]) <= 3
        for o in res["objects"]:
            if o.get("internal") and not single:
                continue
            name = f"{o['schema']}.{o['name']}" if "schema" in o else o["name"]
            args = ", ".join(" ".join(x for x in (p["name"], p.get("type"), p.get("mode"), "optional" if p.get("optional") else None) if x) for p in o.get("parameters", []))
            out.append(f"  {o['kind']:<14} {name}" + (f"({args})" if args else "") + (f" -> {o['returns']}" if "returns" in o else "")
                       + (" [internal]" if o.get("internal") else ""))
            if single:
                out += [f"    {c} {t}".rstrip() for c, t in o.get("columns", {}).items()]
                out += [f"    {o['docs']}"] if "docs" in o else []
        for label, names in res.get("names", {}).items():
            out.append(f"  {label}: {', '.join(names)}")
        return "\n".join(out)
    if k == "functions":
        approx = "" if res["exact"] else " - approximate: other patch levels / series can differ"
        out.append(f"{res['engine']} {res['version']}: function list from {res['data_version']}"
                   f" ({'complete' if res['complete'] else 'probed'}){approx}")
        for f in res["functions"]:
            if f.get("internal") and len(res["functions"]) > 1:
                continue
            for s in f["signatures"]:
                if "arity" in s:
                    args = "..." if s["arity"] < 0 else ", ".join(["x"] * s["arity"])
                    out.append(f"  {f['name']}({args})  [{', '.join(f['kinds'])}]")
                else:
                    ps = ", ".join(("VARIADIC " if p.get("variadic") else "") + (p.get("name", "") + " " if p.get("name") else "")
                                   + p["type"] + (" = ..." if p.get("optional") else "") for p in s["params"])
                    out.append(f"  {f['name']}({ps})" + (f" -> {s['returns']}" if "returns" in s else "")
                               + f"  [{', '.join(f['kinds'])}]")
            for form in f.get("forms", []):
                out.append(f"  {form['text']}  [{', '.join(f['kinds'])}" + (", construct" if f.get("construct") else "") + "]")
            if len(res["functions"]) == 1:
                out += [f"    {f[k]}" for k in ("description", "docs") if f.get(k)]
        return "\n".join(out)
    if k == "types":
        approx = "" if res["exact"] else " - approximate: other patch levels / series can differ"
        out.append(f"{res['engine']} {res['version']}: type list from {res['data_version']}"
                   f" ({'complete' if res['complete'] else 'probed spellings'}){approx}")
        for t in res["types"]:
            names = ", ".join(s["name"] + ("" if s["column"] else " (CAST only)") for s in t["spellings"])
            reported = {s.get("reported") for s in t["spellings"] if s.get("reported")}
            out.append(f"  {t['category']:<11} {names}" + (f"  -> {reported.pop()}" if len(reported) == 1 else ""))
        return "\n".join(out)
    if k == "highlight":
        for t in res["tokens"]:
            out.append(f"{t['start']:>6}-{t['end']:<6} {t['class']:<19} {t['text']!r}")
        return "\n".join(out)
    if k == "split":
        for u in res["units"]:
            repeat = f" (x{u['repeat']})" if u.get("repeat") else ""
            out.append(f"-- {u['kind']} {u['start']}-{u['end']}{repeat}\n{u['text']}")
        return "\n".join(out)
    if k == "keywords":
        state = "complete" if res["complete"] else "reserved words only"
        approx = "" if res["exact"] else " - approximate: other patch levels / series can differ"
        out.append(f"{res['engine']} {res['version']}: keyword data from {res['data_version']} ({res['method']}, {state}){approx}")
        out += _bullets(res["notes"])
        if "word" in res:
            out.append(f"{res['word']['word']}: {res['word']['status']}")
            return "\n".join(out)
        out.append(f"reserved ({len(res['reserved'])}, must be quoted as identifiers):")
        out.append("  " + " ".join(res["reserved"]))
        if res["nonreserved"]:
            out.append(f"nonreserved ({len(res['nonreserved'])}):")
            out.append("  " + " ".join(res["nonreserved"]))
        return "\n".join(out)

    if k == "connection":
        out.append(f"{res['engine']} {res['version']}")
        for p in res["protocols"]:
            out.append(f"protocol {p['id']}, default port {p['default_port']}")
            tls = p["tls"]
            out.append(f"  TLS: offered {tls['offered']}, starts {tls['start']}; modes {', '.join(tls['modes'])}")
            out += ["  " + line for line in _bullets(tls["notes"])]
            if "direct" in tls:
                out.append(f"  TLS without a request (ALPN {tls['direct']['alpn']}): {tls['direct']['status']}")
                out += ["  " + line for line in _bullets(tls["direct"]["notes"])]
            if "query" in tls:
                out.append(f"  encrypted? {tls['query']['sql']} -> {tls['query']['column']} matches {tls['query']['encrypted']}")
            out.append("  authentication:")
            for a in p["authentication"]:
                first = " - offered first" if a["default"] else ""
                out.append(f"    {a['status']:<11} {a['id']} (secret: {a['secret']}){first}")
                out += ["      " + line for line in _bullets(a["notes"])]
            if p["refusals"]:
                out.append("  refused connections:")
            for r in p["refusals"]:
                code = "closed without an error" if r["code"] is None else f"error {r['code']}"
                out.append(f"    {r['case']}: {code}" + (f" ({r['when']})" if r["when"] != "login" else ""))
                out += ["      " + line for line in _bullets(r["notes"])]
            out.append("  parameters:")
            for a in p["parameters"]:
                need = ", required" if a["required"] else ""
                out.append(f"    {a['effect']:<8} {a['id']} ({a['type']}{need}): {a['wire']}")
                out += [f"      {r['value']!r} -> error {r['code']}" for r in a["rejects"]]
                out += ["      " + line for line in _bullets(a["notes"])]
            out += ["  " + line for line in _bullets(p["notes"])]
        return "\n".join(out)

    if k == "profile":
        out.append(f"{res['name']} {res['version']}  (engine: {res['engine']})")
        for prof in res["protocols"]:
            port = f", default port {prof['default_port']}" if prof.get("default_port") else ""
            out.append(f"protocol {prof['id']}{port}")
            hs = prof.get("handshake", {})
            if hs.get("server_version"):
                out.append(f"  server_version: {hs['server_version']}")
            if hs.get("capabilities"):
                out.append("  capabilities: " + ", ".join(hs["capabilities"]))
            for m in prof.get("type_mapping", []):
                extra = (f" flags {'+'.join(m['flags'])}" if m.get("flags") else "") + (f" - {m['value']}" if m.get("value") else "")
                out.append(f"  {m['type']} -> code {m['code']}{extra}")
            out += ["  " + line for line in _bullets(prof.get("notes", []) + hs.get("notes", []))]
        out.append("lexical:")
        out += [f"  {key}: {v}" for key, v in res["lexical"].items()]
        out.append("capabilities:")
        for cap_id, c in res["capabilities"].items():
            note = f"  - {c['note']}" if c["note"] else ""
            out.append(f"  {c['status']:<11} {cap_id}{note}")
        out.append("queries (variant file, '-' = no variant):")
        out += [f"  {q}: {f or '-'}" for q, f in res["queries"].items()]
        out.append("operations:")
        out += [f"  {o}: {s}" for o, s in res["operations"].items()]
        out.append("syntax: " + (", ".join(res["syntax"]) or "-"))
        out.append("note: 'unknown' means not researched yet - NOT unsupported.")
        return "\n".join(out)

    if "document" in res:  # engine / lexical / protocol: the document itself
        import yaml
        out.append(f"{res['kind']} {res['id']}")
        out.append(yaml.safe_dump(res["document"], sort_keys=False, width=110, allow_unicode=True).rstrip())
        return "\n".join(out)

    out.append(f"{res['id']} - {res['title']}")
    if res.get("description"):
        out.append(res["description"].strip())

    if k == "capability":
        for e, info in res["engines"].items():
            if isinstance(info, dict):
                ev = f"  [evidence: {', '.join(info['evidence'])}]" if info["evidence"] else ""
                applies = f"  ({info['applies']})" if info["applies"] else ""
                out.append(f"{e} {info['version']}: {info['status']}{applies}{ev}")
                out += _bullets(info["notes"])
            else:
                for st in info:
                    out.append(f"{e} {st['range']}: {st['status']}")
                    out += _bullets(st["notes"])
        if any(isinstance(i, dict) and i["status"] == "unknown" for i in res["engines"].values()):
            out.append("note: 'unknown' means not researched yet - NOT unsupported.")

    elif k == "query":
        if res["parameters"]:
            out.append("parameters: " + ", ".join(f":{p['name']} ({p['type']})" for p in res["parameters"]))
            out.append(f"placeholders: {res['placeholders']}")
        out.append(f"result columns (order: {res['result'].get('order', '-')}):")
        for c in res["result"]["columns"]:
            extra = f" one of {c['enum']}" if "enum" in c else ""
            desc = f" - {c['description']}" if c.get("description") else ""
            out.append(f"  {c['name']}: {c['type']}{'' if c['nullable'] else ' NOT NULL'}{extra}{desc}")
        if "variant" in res:
            v = res["variant"]
            if v is None:
                out.append("NO VARIANT for this engine/version (gap).")
                out += _bullets(res["gaps"])
            else:
                out.append(f"variant: {v['file']} ({v['applies']})")
                out += _bullets(v["notes"])
                out.append("sql:")
                out.append(v["sql"].rstrip())
                if v.get("inline_parameters"):
                    out.append("inline parameters (quote, then replace {{name}} in the SQL): "
                               + ", ".join(f"{n} ({k})" for n, k in v["inline_parameters"].items()))
                if v.get("pivot"):
                    out.append(f"pivot: fold the name/value rows into one raw row (column {v['pivot']['name']!r} = name, "
                               f"{v['pivot']['value']!r} = value; a name not reported is NULL)")
                if v.get("transform"):
                    out.append("transform (the SQL returns engine-native columns; build each contract column per raw row):")
                    for name, rule in v["transform"].items():
                        out.append(f"  {name} <- {_rule_text(rule)}")
                for e in v.get("extra_columns", []):
                    out.append(f"  extra column {e['name']} <- column {e['column']!r}"
                               + (f" - {e['description']}" if e.get("description") else ""))
        else:
            out.append("variants:")
            out += [f"  {v['engine']} {v['applies']}: {v['file']}" for v in res["variants"]]
            if res["gaps"]:
                out.append("gaps:")
                out += _bullets(res["gaps"])

    elif k == "operation":
        out.append("parameters: " + ", ".join(f"{p['name']} ({p['kind']})" for p in res["parameters"]))
        out.append("parameters are quoted per their kind before substitution (README, \"Queries and templates\").")
        if "implementation" in res:
            impl = res["implementation"]
            if impl is None:
                out.append("no implementation for this engine/version (unknown).")
            else:
                out.append(f"{impl['engine']} {impl['version']}: {impl['status']} ({impl['applies']}),"
                           f" method: {impl.get('method', 'template')}")
                for key in ("template", "protocol_call"):
                    if key in impl:
                        out.append(f"{key}: {impl[key]}")
                if "steps" in impl:
                    out.append("steps:")
                    out += _bullets(impl["steps"])
                if "requires" in impl:
                    out.append("requires: " + ", ".join(impl["requires"]))
                if "transactional" in impl:
                    out.append(f"transactional (can be rolled back): {impl['transactional']}")
                for key in ("caveats", "notes"):
                    if impl.get(key):
                        out.append(f"{key}:")
                        out += _bullets(impl[key])
            if "rendered" in res:
                if "error" in res["rendered"]:
                    out.append(f"rendered: error: {res['rendered']['error']}")
                else:
                    out.append("rendered:")
                    out += _bullets(res["rendered"]["statements"])
        else:
            for e, impls in res["implementations"].items():
                for i in impls:
                    out.append(f"{e} {i['range']}: {i['status']} ({i['method']})"
                               + (f"\n  template: {i['template']}" if i["template"] else ""))

    elif k == "syntax":
        if "grammars" in res:
            out += [f"  {e}: {g['file']}" + (f" (describes {g['since']}+)" if g["since"] else "")
                    for e, g in res["grammars"].items()]
            out.append("use --engine (and --version) to see the grammar.")
        else:
            ver = res["version"] or "all versions (annotated)"
            out.append(f"{res['engine']} {ver}, start rule: {res['start']}")
            if res["severity"] == "warning":
                out.append("severity: warning (a mismatch does not fail the statement; the server warns and ignores the text)")
            out += _bullets(res["notes"])
            out.append(f"built-ins: {res['builtins']}")
            cov = res["coverage"]
            if not cov:
                out.append("coverage: unknown (no range is claimed: treat as incomplete)")
            for c in ([cov] if isinstance(cov, dict) else cov):
                rng = f"{c['since']} - {c['until']}: " if "since" in c else ""
                level = c["level"] + (" (no range claims this version: treat as incomplete)" if c["level"] == "unknown" else "")
                out.append(f"coverage: {rng}{level}" + (f" (loose: {', '.join(c['loose'])})" if c.get("loose") else ""))
            out.append("ebnf:")
            out.append(res["ebnf"].rstrip())
            for origin, text in res.get("imported_ebnf", {}).items():
                over = f" (overridden here: {', '.join(res['overrides'])})" if res.get("overrides") else ""
                out.append(f"rules from {origin}{over}:")
                out.append(text.rstrip())
            if res.get("examples"):
                out.append("examples:")
                out += [f"  {ex['expect'] + (' (' + ex['gap'] + ' gap)' if ex.get('gap') else ''):<26} {ex['sql']}"
                        for ex in res["examples"]]
            if "check" in res:
                c = res["check"]
                out.append(f"check: grammar {'ACCEPTS' if c['grammar_accepts'] else 'REJECTS'}: {c['sql']}")
                out += [f"  {line}" for line in _diagnosis_lines(c["diagnosis"])]
                out.append(f"  ({c['hint']})")

    else:  # engine / lexical / protocol: the document itself
        out = [yaml.safe_dump(res["document"], sort_keys=False, allow_unicode=True, width=110).rstrip()]
    return "\n".join(out)


def resolve_connection(specs: Specs, engine: str, version: str) -> dict:
    """What an engine version offers and takes while a client connects (README, "Connecting"): the protocol's lists
    with the entries of the engine's profile that apply. Nothing said about a parameter: effect `unknown`."""
    protocols = []
    for prof in specs.get("engine", engine)["protocols"]:
        proto, spec = specs.get("protocol", prof["id"]), prof.get("connection")
        if not spec:
            continue
        wire, offered = proto["connection"], statement_for(spec["tls_offered"], version) or {}
        default = statement_for(spec.get("default_authentication", []), version) or {}
        methods = []
        for a in proto.get("authentication", []):
            st = statement_for(a["engines"].get(engine, []), version)
            if st:
                methods.append({"id": a["id"], "status": st["status"], "secret": a["secret"], "default": a["id"] == default.get("id"),
                                "notes": a.get("notes", []) + st.get("notes", [])})
        params = []
        for p in wire["parameters"]:
            st = statement_for([e for e in spec["parameters"] if e["id"] == p["id"]], version) or {}
            params.append({"id": p["id"], "title": p["title"], "type": p["type"], "required": p.get("required", False), "wire_values": p.get("wire_values", []),
                           "secret": p.get("secret", False), "wire": p["wire"], "max_length": p.get("max_length"),
                           "effect": st.get("effect", "unknown"), "verify": st.get("verify"),
                           "rejects": [r for r in st.get("rejects", []) if in_range(version, r)],
                           "notes": p.get("notes", []) + st.get("notes", [])})
        tls = {"offered": offered.get("offered", "unknown"), "start": wire["tls"]["start"], "modes": wire["tls"]["modes"],
               "notes": wire["tls"].get("notes", []) + offered.get("notes", [])}
        if "direct_alpn" in wire["tls"]:
            direct = statement_for(spec.get("direct_tls", []), version) or {}
            tls["direct"] = {"alpn": wire["tls"]["direct_alpn"], "status": direct.get("status", "unknown"), "notes": direct.get("notes", [])}
        tls["client_certificate"] = wire["tls"].get("client_certificate", False)
        if "tls_query" in spec:
            tls["query"] = spec["tls_query"]
        protocols.append({"id": prof["id"], "default_port": prof.get("default_port", proto.get("default_port")), "tls": tls,
                          "authentication": methods, "parameters": params,
                          "refusals": [{"when": "login", "notes": [], **r} for r in spec.get("refusals", []) if in_range(version, r)],
                          "notes": wire.get("notes", []) + spec.get("notes", [])})
    if not protocols:
        raise ShowError(f"no connection data for {engine} (an embedded engine has no connection)")
    return {"kind": "connection", "engine": engine, "version": version, "protocols": protocols}


def resolve_errors(specs: Specs, engine: str | None, version: str | None, sql: str | None, params: dict,
                   settings: dict[str, str]) -> dict:
    """The location and class rules of an engine version; with --param code= (message=): the error's name and class;
    with --sql as well (position=, line=): the range of the statement the location rules give (README, "Server
    errors")."""
    from .errorcodes import class_rules, classify
    from .errors import locate, rules_for, to_bytes

    if not (engine and version):
        raise ShowError("errors needs --engine and --version")
    res = {"kind": "errors", "engine": engine, "version": version, "rules": rules_for(specs, engine, version),
           "classes": class_rules(specs, engine, version)}
    if "code" in params:
        code = params["code"]
        code = int(code) if re.fullmatch(r"-?[0-9]+", code) and engine != "postgresql" else code
        res["error"] = classify(specs, engine, version, code, params.get("message"))
    if sql is None:
        return res
    code = params.get("code")
    fields = {k: int(params[k]) for k in ("position", "line") if k in params}
    loc = locate(specs, engine, version, sql, code, params.get("message", ""), fields, settings)
    if loc and "start" in loc:
        loc = {"start": to_bytes(sql, loc["start"]), "end": to_bytes(sql, loc["end"]),
               "text": sql[loc["start"]:loc["end"]], "rule": loc["rule"], **({"hint": True} if loc.get("hint") else {})}
    return {**res, "sql": sql, "code": code, "message": params.get("message", ""), "fields": fields,
            "offsets": "UTF-8 bytes; end exclusive", "location": loc}
