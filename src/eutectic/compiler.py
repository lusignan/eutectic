"""Tier-2 structural obligation memory and Tier-3 AST closure context compiler."""
from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import math
import os
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol, TypeVar

_T = TypeVar("_T")
_Feat = tuple[float, float, float, float, float, float]
_TOK_RE, _CAMEL_RE, _HUNK_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*"), re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|\d|\b)|\d+"), re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_CONJ: frozenset[tuple[str, str]] = frozenset(p for a, b in (("forwards", "backwards"), ("encode", "decode"), ("load", "dump"), ("loads", "dumps"), ("serialize", "deserialize"), ("enter", "exit"), ("create", "delete"), ("add", "remove"), ("open", "close"), ("acquire", "release"), ("push", "pop"), ("pack", "unpack"), ("read", "write"), ("get", "set"), ("apply", "unapply"), ("register", "unregister")) for p in ((a, b), (b, a)))
_NOISE: frozenset[str] = frozenset({"len", "str", "int", "float", "bool", "list", "dict", "set", "tuple", "bytes", "object", "super", "isinstance", "issubclass", "getattr", "setattr", "hasattr", "delattr", "type", "min", "max", "sum", "any", "all", "range", "enumerate", "zip", "map", "filter", "sorted", "reversed", "print", "repr", "format", "append", "extend", "insert", "pop", "remove", "clear", "copy", "update", "get", "items", "keys", "values", "strip", "split", "join", "replace", "lower", "upper", "startswith", "endswith", "self", "cls", "none", "true", "false"})
_STOP: frozenset[str] = frozenset({"the", "and", "for", "with", "that", "this", "from", "when", "into", "have", "not", "are", "was", "were", "but", "use", "using", "should", "does", "will", "can", "all", "any", "one", "two", "error", "issue", "bug", "fix", "fails", "fail", "failing", "broken", "expected", "actual", "return"})
_TRIVIAL: frozenset[str] = frozenset({"object", "ABC", "Exception", "BaseException", "Protocol"})
_OBLIGATIONS: dict[str, str] = {"delegating_wrapper": "Trace delegating wrappers and inner callees together; verify arguments, defaults, and side effects across the full call chain.", "conjugate_state_pair": "Inspect and update inverse or conjugate methods sharing state together (e.g., forward/reverse, encode/decode, add/remove) for round-trip symmetry.", "multi_edge_relation": "Enumerate all relational helper callees sharing attribute or schema edges before patching; validate invariants across every linked path.", "mro_contract_override": "Inspect the full MRO base and subclass contract before editing an override; preserve parent preconditions, return types, and hooks."}
class _StoreProtocol(Protocol):
    def read_snapshot(self) -> dict[str, Any]: ...
    def transact(self, fn: Callable[[dict[str, Any]], _T]) -> _T: ...
@dataclass(frozen=True)
class CodeBlock:
    path: str; symbol: str; start: int; end: int; text: str  # noqa: E702
    bases: tuple[str, ...] = (); calls: tuple[str, ...] = (); attrs: tuple[str, ...] = (); is_test: bool = False  # noqa: E702
@dataclass(frozen=True)
class CompilerWeights:
    lexical: float = 2.5; symbol: float = 2.5; path: float = 2.5; ast_closure: float = 2.0; conjugate: float = 3.0; brevity: float = 0.25  # noqa: E702
def _rarity(df: int, n: int) -> float:
    return 1.0 if n <= 1 or df <= 1 else max(0.0, min(1.0, math.log((n + 1) / (df + 1)) / math.log((n + 1) / 2.0)))
def _tokens(text: str) -> set[str]:
    return {low for raw in _TOK_RE.findall(text) for part in (raw, *(p for s in raw.split("_") for p in _CAMEL_RE.findall(s))) if len(low := part.lower()) >= 2 and low not in _STOP}
def _is_conjugate(a: str, b: str) -> bool:
    return a != b and len(ta := [t for t in a.lower().strip("_").split("_") if t]) == len(tb := [t for t in b.lower().strip("_").split("_") if t]) and len(d := [(u, v) for u, v in zip(ta, tb) if u != v]) == 1 and d[0] in _CONJ
def _parse_patch_sites(patch_text: str) -> list[tuple[str, int, int]]:
    sites, cur = list[tuple[str, int, int]](), ""
    for line in patch_text.splitlines():
        if line.startswith(("-" * 3 + " ", "+" * 3 + " ")) and (raw := line[4:].strip().split("\t", 1)[0]) != "/dev/null":
            cur = raw[2:] if raw.startswith(("a/", "b/")) else raw
        elif cur and (m := _HUNK_RE.match(line)):
            sites.append((cur, s := max(1, int(m.group(1))), s + max(1, int(m.group(2) or "1")) - 1))
    return sites
def _scan_refs(nodes: Sequence[ast.AST]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    all_n = [n for root in nodes for n in ast.walk(root)]
    fids = {id(n.func) for n in all_n if isinstance(n, ast.Call)}
    return tuple(sorted({n.func.id if isinstance(n.func, ast.Name) else n.func.attr for n in all_n if isinstance(n, ast.Call) and isinstance(n.func, (ast.Name, ast.Attribute))})), tuple(sorted({n.attr for n in all_n if isinstance(n, ast.Attribute) and id(n) not in fids and len(n.attr) > 1}))
def _base_name(node: ast.expr) -> str | None:
    return _base_name(node.value) if isinstance(node, ast.Subscript) else (node.id if isinstance(node, ast.Name) else (node.attr if isinstance(node, ast.Attribute) else None))
def _class_graph(blocks: Sequence[CodeBlock]) -> tuple[list[str], list[str], dict[str, set[str]], list[set[str]]]:
    classes = {b.symbol.rsplit(".", 1)[0].rsplit(".", 1)[-1] for b in blocks if "." in b.symbol} | {b.symbol for b in blocks if "." not in b.symbol and (b.bases or f"class {b.symbol}" in b.text)}
    owners, leaves = [b.symbol.rsplit(".", 1)[0].rsplit(".", 1)[-1] if "." in b.symbol else (b.symbol if b.symbol in classes else "") for b in blocks], [b.symbol.rsplit(".", 1)[-1] if "." in b.symbol else ("" if b.symbol in classes else b.symbol) for b in blocks]
    mro: defaultdict[str, set[str]] = defaultdict(set)
    for x, y in ((p, q) for o, b in zip(owners, blocks) for base in (b.bases if o else ()) for p, q in ((o, base), (base, o))):
        mro[x].add(y)
    return owners, leaves, dict(mro), [{a for a in b.attrs if f"self.{a}" in b.text or f"cls.{a}" in b.text} if ("self." in b.text or "cls." in b.text) else set(b.attrs) for b in blocks]
class ContextCompiler:
    def __init__(self, weights: CompilerWeights | None = None) -> None:
        self.weights: CompilerWeights = weights or CompilerWeights()
    @staticmethod
    def extract_blocks(files: Mapping[str, str]) -> list[CodeBlock]:
        blocks: list[CodeBlock] = []
        def _visit(body: Sequence[ast.stmt], prefix: str, bases: tuple[str, ...], path: str, lines: list[str], is_test: bool) -> None:
            for nd in body:
                if isinstance(nd, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    s, e, sym = min([nd.lineno, *(d.lineno for d in nd.decorator_list)]), nd.end_lineno or nd.lineno, f"{prefix}.{nd.name}" if prefix else nd.name
                    subs = [ch for ch in nd.body if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))] if isinstance(nd, ast.ClassDef) else []
                    end, cb, rnodes = (max(s, min(min([ch.lineno, *(d.lineno for d in ch.decorator_list)]) for ch in subs) - 1) if subs else e, tuple(dict.fromkeys(bn for bx in nd.bases if (bn := _base_name(bx)))), tuple(ch for ch in nd.body if ch not in subs)) if isinstance(nd, ast.ClassDef) else (e, bases, (nd,))
                    blocks.append(CodeBlock(path, sym, s, end, "\n".join(lines[s - 1 : end]), cb, *_scan_refs(rnodes), is_test))
                    if isinstance(nd, ast.ClassDef):
                        _visit(nd.body, sym, cb, path, lines, is_test)
        for path, src in ((p, s) for p, s in sorted(files.items()) if "." not in Path(p).name or p.endswith((".py", ".pyi"))):
            try:
                tree = ast.parse(src)
            except (SyntaxError, ValueError, TypeError):
                continue
            lines, before, is_test = src.splitlines(), len(blocks), any(p in {"test", "tests", "testing"} or p.startswith("test_") or p.endswith("_test.py") for p in re.split(r"[/\\]", path.lower()) if p)
            _visit(tree.body, "", (), path, lines, is_test)
            if len(blocks) == before and lines:
                blocks.append(CodeBlock(path, "<module>", 1, len(lines), src, (), *_scan_refs(tree.body), is_test))
        return blocks
    @staticmethod
    def build_structural_closure(blocks: Sequence[CodeBlock], anchor_indices: Sequence[int]) -> dict[int, float]:
        n, anchors = len(blocks), list(dict.fromkeys(i for i in anchor_indices if 0 <= i < len(blocks)))
        if not anchors:
            return {}
        owners, leaves, mro, sa = _class_graph(blocks)
        by_o, by_l, by_c, by_s = (defaultdict[str, list[int]](list) for _ in range(4))
        sigs, max_df = [(set(b.calls) | set(b.attrs)) - _NOISE for b in blocks], max(32, n // 3)
        for idx, mp, k in ((i, mp, x) for i, b in enumerate(blocks) for mp, ks in ((by_o, (owners[i],)), (by_l, (leaves[i],)), (by_c, b.calls), (by_s, sigs[i])) for x in ks if x):
            mp[k].append(idx)
        def _nbrs(u: int) -> dict[int, float]:
            ou, lu, pu = owners[u], leaves[u], blocks[u].path
            out, rel = dict[int, float](), mro.get(ou, set()) if ou else set()
            for v, w in (
                *((v, 1.0 if (lu and leaves[v] and _is_conjugate(lu, leaves[v])) else ((1.0 if (lu and leaves[v] == lu) or not leaves[v] else (0.75 if sa[u] & sa[v] else 0.55)) if c != ou else (0.75 if sa[u] & sa[v] else 0.0))) for c in ({ou} | rel if ou else ()) if c == ou or len(by_o[c]) <= 120 for v in by_o[c] if v != u and (c != ou or blocks[v].path == pu)),
                *((v, ws if (ou and owners[v] and ((ou == owners[v] and blocks[v].path == pu) or owners[v] in rel) and (c not in _NOISE or f"self.{c}(" in (blocks[v].text if rev else blocks[u].text))) else (wg if (c not in _NOISE and (pu == blocks[v].path or len(cands) <= 4)) else 0.0)) for c, cands, ws, wg, rev in (*((c, by_l[c], 1.0, 0.85, False) for c in blocks[u].calls), *((lu, by_c[lu], 0.95, 0.8, True) for _ in ((1,) if lu else ()))) for v in cands if v != u),
                *((v, min(0.9, 0.35 + 0.15 * (cnt - 1))) for v, cnt in Counter(v for t in sigs[u] if len(by_s[t]) <= max_df for v in by_s[t] if v != u).items() if cnt >= 2),
            ):
                if w > out.get(v, 0.0):
                    out[v] = w
            return out
        scores, hop1 = {i: 1.0 for i in anchors}, dict[int, float]()
        for v, val in ((v, min(0.95, 0.85 * w)) for u in anchors for v, w in _nbrs(u).items()):
            hop1[v], scores[v] = max(hop1.get(v, 0.0), val), max(scores.get(v, 0.0), val)
        for v, val in ((v, min(0.65, 0.5 * hu * w)) for u, hu in sorted(hop1.items(), key=lambda kv: -kv[1])[:24] for v, w in _nbrs(u).items()):
            scores[v] = max(scores.get(v, 0.0), val)
        return scores
    def _featurize(self, issue_text: str, blocks: Sequence[CodeBlock]) -> tuple[list[_Feat], list[int], dict[int, float]]:
        if not blocks:
            return [], [], {}
        n, itoks, ilow, w, raw_ids = len(blocks), _tokens(issue_text), issue_text.lower(), self.weights, set(_TOK_RE.findall(issue_text))
        btoks, raw_low, (owners, leaves, mro, sa) = [_tokens(b.text) | _tokens(b.symbol) for b in blocks], {t.lower() for t in raw_ids}, _class_graph(blocks)
        df = Counter(t for bt in btoks for t in bt)
        idf = {t: math.log((n + 1) / (df[t] + 1)) + 0.5 for t in itoks}
        rlex = [sum(idf[t] for t in (itoks & bt)) / (1.0 + 0.15 * math.log1p(len(bt))) for bt in btoks]
        mlex, paths = max(rlex, default=0.0), sorted({b.path for b in blocks})
        cls_pairs = {(b.path, o) for b, o in zip(blocks, owners) if o}
        cls_df, leaf_df, n_cls = Counter(o for _, o in cls_pairs), Counter(lf for lf in leaves if lf), max(1, len(cls_pairs))
        stem_df, pt_map = Counter(Path(p).stem.lower() for p in paths), {p: _tokens(Path(p.replace("\\", "/").lower()).with_suffix("").as_posix()) - {"src", "lib", "tests", "test", "init"} for p in paths}
        p_df, n_files = Counter(t for ts in pt_map.values() for t in ts), max(1, len(paths))
        p_idf = {t: math.log((n_files + 1) / (p_df[t] + 1)) + 0.5 for t in p_df}
        p_sc = {p: max(1.0 if (Path(pn).name in ilow or pn in ilow) else (_rarity(stem_df[stm], n_files) * (0.55 if stem_df[stm] >= 5 else 1.0) if (len(stm) >= 3 and stm != "__init__" and stm not in (_STOP | _NOISE) and stm in raw_low) else 0.0), 0.75 * sum(p_idf[t] for t in (pt & itoks)) / max(1e-9, sum(p_idf[t] for t in pt)) if pt else 0.0) for p in paths for pn, pt, stm in ((p.replace("\\", "/").lower(), pt_map[p], Path(p.replace("\\", "/").lower()).stem),)}
        def _sym(i: int, b: CodeBlock) -> float:
            ou, lf, stoks = owners[i], leaves[i], _tokens(b.symbol)
            oh, lh = bool(ou and len(ou) >= 3 and ou in raw_ids and ou.lower() not in (_STOP | _NOISE)), bool(lf and len(lf) >= 3 and lf in raw_ids and lf.lower() not in (_STOP | _NOISE))
            so, sl = (_rarity(cls_df[ou], n_cls) * (0.5 if ou.islower() and "_" not in ou and len(ou) <= 6 and cls_df[ou] >= 3 else 1.0)) if oh else 0.0, (_rarity(leaf_df[lf], n) * (0.45 if lf.islower() and "_" not in lf and len(lf) <= 6 and leaf_df[lf] >= 3 else 1.0)) if lh else 0.0
            ex = min(1.0, 0.55 * so + 0.55 * sl + 0.25) if (oh and lh) else (so if (oh and not lf) else (0.65 * so if oh else ((sl if not ou else 0.72 * sl) if lh else 0.0)))
            return max(ex, 0.55 * sum(idf[t] for t in (stoks & itoks)) / max(1e-9, sum(idf.get(t, 1.0) for t in stoks)) if stoks else 0.0)
        base = [(rlex[i] / mlex if mlex > 0.0 else 0.0, _sym(i, b), p_sc[b.path], 1.0 / (1.0 + len(b.text) / 6000.0)) for i, b in enumerate(blocks)]
        seeds = [(w.lexical * f[0] + w.symbol * f[1] + w.path * f[2], i) for i, f in enumerate(base) if f[0] + f[1] + f[2] > 0.0]
        ranked = sorted([(s, i) for s, i in seeds if not blocks[i].is_test] or seeds, reverse=True)
        anchors = [i for s, i in ranked[:6] if s >= max(0.35, 0.65 * ranked[0][0])] or ([ranked[0][1]] if ranked else [])
        closure = self.build_structural_closure(blocks, anchors)
        return [(f[0], f[1], f[2], closure.get(i, 0.0), max((1.0 if (leaves[i] and leaves[a] and _is_conjugate(leaves[i], leaves[a])) else (0.25 if sa[i] & sa[a] else 0.0) for a in anchors if a != i and owners[i] and owners[a] and ((owners[i] == owners[a] and blocks[i].path == blocks[a].path) or owners[i] in mro.get(owners[a], ()))), default=0.0), f[3]) for i, f in enumerate(base)], anchors, closure
    @staticmethod
    def _pack(blocks: Sequence[CodeBlock], feats: Sequence[_Feat], w: CompilerWeights, max_src: int, max_tst: int) -> tuple[list[CodeBlock], list[CodeBlock], dict[int, float]]:
        scores = {i: w.lexical * f[0] + w.symbol * f[1] + w.path * f[2] + w.ast_closure * f[3] + w.conjugate * f[4] + w.brevity * f[5] for i, f in enumerate(feats)}
        sel, caps, used = (list[CodeBlock](), list[CodeBlock]()), (max_src, max_tst), [0, 0]
        for i in sorted(range(len(blocks)), key=lambda i: (-scores[i], blocks[i].path, blocks[i].start)):
            k, sz = int(blocks[i].is_test), len(blocks[i].text)
            if used[k] + sz <= caps[k]:
                sel[k].append(blocks[i])
                used[k] += sz
        return sel[0], sel[1], scores
    def compile_packet(self, issue_text: str, files: Mapping[str, str], *, max_source_chars: int = 38_000, max_test_chars: int = 4_000) -> dict[str, Any]:
        blocks = self.extract_blocks(files)
        feats, anchors, closure = self._featurize(issue_text, blocks)
        src_sel, tst_sel, scores = self._pack(blocks, feats, self.weights, max_source_chars, max_test_chars)
        sel, sc, tc = src_sel + tst_sel, sum(len(b.text) for b in src_sel), sum(len(b.text) for b in tst_sel)
        return {"blocks": sel, "source_blocks": src_sel, "test_blocks": tst_sel, "anchor_indices": anchors, "closure_scores": closure, "scores": {f"{blocks[i].path}:{blocks[i].symbol}": round(s, 4) for i, s in scores.items()}, "source_chars": sc, "test_chars": tc, "total_chars": sc + tc, "packet_text": "\n\n".join(f"# {b.path}:{b.start}-{b.end} ({b.symbol})\n{b.text}" for b in sel)}
    @staticmethod
    def measure_coverage(blocks: Sequence[CodeBlock], edit_sites: Sequence[Any]) -> dict[str, Any]:
        def _hit(st: Any) -> bool:
            p, sym, s, e = (str(st.get("path", "")), (str(st["symbol"]) if isinstance(st.get("symbol"), str) and st["symbol"] else None), int(st.get("start", st.get("line", 0))), int(st.get("end", st.get("start", st.get("line", 0))))) if isinstance(st, Mapping) else ((str(st[0]), (st[1] if len(st) == 2 and isinstance(st[1], str) else None), 0 if (len(st) == 2 and isinstance(st[1], str)) else int(st[1]), 0 if (len(st) == 2 and isinstance(st[1], str)) else int(st[2] if len(st) >= 3 else st[1])) if isinstance(st, tuple) and len(st) >= 2 else ("", None, -1, -1))
            return bool(p) and any(b.path == p and ((b.symbol == sym or b.symbol.endswith(f".{sym}")) if sym else b.start <= e and b.end >= s) for b in blocks)
        missed, n = [st for st in edit_sites if not _hit(st)], len(edit_sites)
        return {"covered": n - len(missed), "total": n, "recall": (n - len(missed)) / n if n else 1.0, "full_hit": not missed, "missed": missed}
    def fit_leave_one_out(self, examples: Sequence[Mapping[str, Any]], *, store: _StoreProtocol | None = None, max_source_chars: int = 38_000, max_test_chars: int = 4_000) -> dict[str, Any]:
        pre: list[tuple[list[CodeBlock], list[_Feat], Sequence[Any]]] = []
        for ex in examples:
            blks = self.extract_blocks(ex.get("files") or ex.get("before_files") or {})
            ft = self._featurize(str(ex.get("issue_text") or ex.get("problem_text") or ""), blks)[0]
            keep = sorted({j for k in range(5) for _, j in sorted((-ft[j][k], j) for j in range(len(blks)))[:120]}) if len(blks) > 600 else list(range(len(blks)))
            pre.append(([blks[i] for i in keep], [ft[i] for i in keep], ex.get("edit_sites") or _parse_patch_sites(str(ex.get("patch_text") or ex.get("patch") or ""))))
        def _ev(it: tuple[list[CodeBlock], list[_Feat], Sequence[Any]], w: CompilerWeights) -> dict[str, Any]:
            return self.measure_coverage((p := self._pack(it[0], it[1], w, max_source_chars, max_test_chars))[0] + p[1], it[2])
        def _fit(sub: Sequence[tuple[list[CodeBlock], list[_Feat], Sequence[Any]]]) -> CompilerWeights:
            if not sub:
                return self.weights
            cur, best = asdict(self.weights), sum(float(r["recall"]) + 0.5 * float(r["full_hit"]) for it in sub for r in (_ev(it, self.weights),)) / len(sub)
            for k, v in ((k, v) for _ in range(2) for k in ("lexical", "symbol", "path", "ast_closure", "conjugate", "brevity") for v in (0.0, 0.25, 0.5, 1.0, 2.0, 3.0, 4.0, 6.0)):
                cand = {**cur, k: v}
                cw = CompilerWeights(**cand)
                if (sc := sum(float(r["recall"]) + 0.5 * float(r["full_hit"]) for it in sub for r in (_ev(it, cw),)) / len(sub)) > best + 1e-9:
                    best, cur = sc, cand
            return CompilerWeights(**cur)
        folds = [{"index": i, "recall": r["recall"], "full_hit": r["full_hit"], "weights": asdict(fw)} for i, it in enumerate(pre) for fw in (_fit([pre[j] for j in range(len(pre)) if j != i]) if len(pre) > 1 else self.weights,) for r in (_ev(it, fw),)]
        base_r, final_w, n = (sum(float(_ev(it, self.weights)["recall"]) for it in pre) / len(pre) if pre else 0.0), _fit(pre), len(pre)
        self.weights = final_w
        loo_r, loo_f = (sum(float(f["recall"]) for f in folds) / n if n else 0.0), (sum(1.0 for f in folds if f["full_hit"]) / n if n else 0.0)
        if store is not None:
            store.transact(lambda d: d.setdefault("compiler", {}).update({"weights": asdict(final_w), "cv": {"n_examples": n, "loo_recall": loo_r, "loo_full_hit_rate": loo_f}}))
        return {"weights": final_w, "weights_dict": asdict(final_w), "loo_recall": loo_r, "loo_full_hit_rate": loo_f, "baseline_recall": base_r, "n_examples": n, "folds": folds, "persisted": store is not None}
class StructuralObligationMemory:
    def __init__(self) -> None:
        self._seen: dict[tuple[str, str], str] = {}
    @staticmethod
    def detect_ast_signatures(files: Mapping[str, str], target_symbols: Sequence[str]) -> tuple[str, ...]:
        owners, leaves, mro, sa = _class_graph(blocks := ContextCompiler.extract_blocks(files))
        sigs, found = [(set(b.calls) | set(b.attrs)) - _NOISE for b in blocks], set[str]()
        for t, bt in ((t, bt) for t, bt in enumerate(blocks) if not target_symbols or any(bt.symbol == s or bt.symbol.endswith(f".{s}") or owners[t] == s for s in target_symbols)):
            ot, lt = owners[t], leaves[t]
            if "super" in bt.calls:
                found.update(("delegating_wrapper", "mro_contract_override") if any(b not in _TRIVIAL for b in bt.bases) else ("delegating_wrapper",))
            for j, bj in ((j, bj) for j, bj in enumerate(blocks) if j != t):
                same, rel = bool(ot and owners[j] == ot), bool(ot and owners[j] in mro.get(ot, ()))
                found.update(sig for sig, ok in (("mro_contract_override", rel), ("conjugate_state_pair", (same or rel) and bool(lt and leaves[j]) and (_is_conjugate(lt, leaves[j]) or bool(sa[t] & sa[j]))), ("delegating_wrapper", ((same or rel) and ((bool(leaves[j]) and leaves[j] in bt.calls) or (bool(lt) and lt in bj.calls))) or (bool(leaves[j]) and leaves[j] not in _NOISE and leaves[j] in bt.calls and len(bt.text.splitlines()) <= 25) or (bool(lt) and lt not in _NOISE and lt in bj.calls and len(bj.text.splitlines()) <= 25)), ("multi_edge_relation", len(sigs[t] & sigs[j]) >= 2)) if ok)
        return tuple(sorted(found))
    @classmethod
    def distill_from_verified_repair(cls, problem_text: str, before_files: Mapping[str, str], patch_text: str, failed_attempts: Sequence[str] = ()) -> dict[str, Any]:
        sites, blocks = _parse_patch_sites(patch_text), ContextCompiler.extract_blocks(before_files)
        touched = [b.symbol for b in blocks if any(b.path == p and b.start <= e and b.end >= s for p, s, e in sites)] or [b.symbol for b in blocks if b.path in {p for p, _, _ in sites}]
        leaves = [sym.rsplit(".", 1)[-1] for sym in touched]
        ordered = tuple(sorted(s for s in (set(cls.detect_ast_signatures(before_files, touched)) | ({"conjugate_state_pair"} if any(_is_conjugate(a, b) for i, a in enumerate(leaves) for b in leaves[i + 1 :]) else set())) if s in _OBLIGATIONS))
        return {"signatures": ordered, "lessons": {s: _OBLIGATIONS[s] for s in ordered}, "obligations": [{"signature": s, "check": _OBLIGATIONS[s]} for s in ordered], "touched_symbols": tuple(sorted(set(touched))), "failed_attempt_count": len(failed_attempts), "multi_symbol_edit": len(set(touched)) >= 2}
    def project_focus(self, store: _StoreProtocol | None, session_id: str, scope_key: str, active_signatures: Sequence[str]) -> dict[str, Any]:
        sigs = tuple(sorted(dict.fromkeys(s for s in active_signatures if isinstance(s, str) and s)))
        def _resolve(data: dict[str, Any]) -> tuple[bool, bool, list[tuple[str, str]], str]:
            custom = ({k: v.strip() for k, v in data["obligations"].items() if isinstance(k, str) and isinstance(v, str) and v.strip()} if isinstance(data.get("obligations"), dict) else {}) | {r["signature"]: chk.strip() for rows in (data["admitted"].values() if isinstance(data.get("admitted"), dict) else ()) for r in (rows if isinstance(rows, list) else ()) if isinstance(r, dict) and isinstance(r.get("signature"), str) and isinstance(chk := (r.get("check") or r.get("lesson")), str) and chk.strip()}
            pairs = [(s, custom.get(s, _OBLIGATIONS[s])) for s in sigs if s in custom or s in _OBLIGATIONS]
            if not pairs:
                return False, False, [], ""
            dig, seen, key = hashlib.sha256(json.dumps([scope_key, pairs], sort_keys=True).encode()).hexdigest(), data.setdefault("focus_projections", {}), f"{session_id}::{scope_key}"
            if seen.get(key) == dig:
                return False, True, [], dig
            seen[key] = dig
            return True, False, pairs, dig
        emitted, dedup, pairs, dig = store.transact(_resolve) if store is not None else _resolve({"focus_projections": {f"{s}::{k}": v for (s, k), v in self._seen.items()}})
        if store is None and emitted:
            self._seen[(session_id, scope_key)] = dig
        if not emitted:
            return {"emitted": False, "deduplicated": dedup, "text": "", "bytes": 0, "estimated_tokens": 0, "signatures": sigs, "checks": []}
        lines, kept = ["Structural checks:"], []
        for s, chk in pairs:
            if max(len((trial := "\n".join([*lines, cand := f"- [{s}] {chk}"])).split()), (len(trial) + 3) // 4) <= 240:
                lines.append(cand)
                kept.append({"signature": s, "check": chk})
        text = "\n".join(lines) if kept else ""
        return {"emitted": bool(text), "deduplicated": False, "text": text, "bytes": len(text.encode("utf-8")), "estimated_tokens": max(len(text.split()), (len(text) + 3) // 4) if text else 0, "signatures": tuple(k["signature"] for k in kept), "checks": kept, "digest": dig}
extract_blocks, build_structural_closure, measure_coverage = ContextCompiler.extract_blocks, ContextCompiler.build_structural_closure, ContextCompiler.measure_coverage

_PACKET_SKIP: frozenset[str] = frozenset({".git", ".venv", "venv", "__pycache__", "node_modules", ".mypy_cache", ".pytest_cache", ".ruff_cache"})
_LESSON_LIMIT, _LESSON_TOKEN_CAP = 5, 240
def select_prior_lessons(repo_dir: Path, issue: str, *, limit: int = _LESSON_LIMIT, max_tokens: int = _LESSON_TOKEN_CAP) -> list[dict[str, str]]:
    """Pick up to `limit` verified keep/discard lessons overlapping the issue tokens (newest verified outcomes when none overlap), bounded by `max_tokens`."""
    from .store import estimate_tokens, load_lessons, trim_note
    lessons = load_lessons(repo_dir)
    itoks = _tokens(issue)
    scored = [(len(itoks & _tokens(str(x["note"]))), i) for i, x in enumerate(lessons)]
    picked = [i for n, i in sorted(scored, key=lambda t: (-t[0], t[1])) if n > 0] or list(range(len(lessons)))
    out: list[dict[str, str]] = []
    for i in picked[:limit]:
        row = {"status": str(lessons[i]["status"]), "note": trim_note(str(lessons[i]["note"]), 160)}
        if estimate_tokens(json.dumps([*out, row], separators=(",", ":"))) > max_tokens:
            break
        out.append(row)
    return out
def compile_context_packet(repo_dir: Path | str, *, issue: str = "", max_files: int = 500) -> dict[str, Any]:
    """Compile the AST closure packet for `repo_dir`, attaching issue-relevant `prior_lessons` from its CurriculumStore."""
    repo, issue_txt = Path(repo_dir).expanduser().resolve(), str(issue or "")
    if issue_txt:
        with contextlib.suppress(OSError):
            if (ip := Path(issue_txt).expanduser()).is_file():
                issue_txt = ip.read_text(encoding="utf-8", errors="replace")
    files: dict[str, str] = {}
    for root, dirs, names in os.walk(repo):
        dirs[:] = [] if len(files) >= max_files else [d for d in sorted(dirs) if d not in _PACKET_SKIP and not (Path(root) / d).is_symlink()]
        for nm in sorted(names):
            if len(files) < max_files and nm.endswith((".py", ".pyi")) and not (fp := Path(root) / nm).is_symlink():
                with contextlib.suppress(OSError):
                    files[fp.relative_to(repo).as_posix()] = fp.read_text(encoding="utf-8", errors="replace")
    pkt = ContextCompiler().compile_packet(issue_txt, files)
    lessons = select_prior_lessons(repo, issue_txt)
    pkt["prior_lessons"] = lessons
    if lessons:
        pkt["packet_text"] = "# prior_lessons\n" + "\n".join(f"- [{x['status']}] {x['note']}" for x in lessons) + ("\n\n" + pkt["packet_text"] if pkt["packet_text"] else "")
    return pkt
