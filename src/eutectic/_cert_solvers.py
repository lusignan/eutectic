from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from fractions import Fraction
from typing import Any, TypeVar

__all__ = ["solve_affine_floor", "solve_modular_roots", "solve_poly_basis", "verify_affine_floor", "verify_modular_roots", "verify_poly_basis"]
_T = TypeVar("_T")
def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None
def _frac(v: Any) -> Fraction | None:
    try:
        return None if isinstance(v, bool) or not isinstance(v, (int, Fraction, str)) else Fraction(v)
    except ValueError:
        return None
def _seq(v: Any) -> Sequence[Any] | None:
    return v if isinstance(v, Sequence) and not isinstance(v, (str, bytes)) else None
def _fvec(v: Any) -> list[Fraction] | None:
    return None if (s := _seq(v)) is None or len(out := [f for x in s if (f := _frac(x)) is not None]) != len(s) else out
def _pairs(v: Any, fn: Callable[[Any], _T | None], allow_empty: bool = False) -> list[tuple[_T, _T]] | None:
    return None if (s := _seq(v)) is None or (not allow_empty and not s) or len(out := [(a, b) for it in s if (p := _seq(it)) is not None and len(p) == 2 and (a := fn(p[0])) is not None and (b := fn(p[1])) is not None]) != len(s) else out
def _factor(m: int) -> dict[int, int] | None:
    out, d = dict[int, int](), 2
    while d * d <= m and d <= 1_000_000:
        while m % d == 0:
            out[d], m = out.get(d, 0) + 1, m // d
        d += 1 if d == 2 else 2
    return None if m > 1 and d > 1_000_000 and d * d <= m else ({**out, m: out.get(m, 0) + 1} if m > 1 else out)
def _pv(a: int, p: int) -> tuple[int, int]:
    return ((v := (a & -a).bit_length() - 1), a >> v) if p == 2 else ((0, a) if a % p else ((r := _pv(a // p, p))[0] + 1, r[1]))
def _mod_card(a: int, n: int, p: int, e: int) -> int:
    if (a := a % (pe := int(p**e))) == 0:
        return int(p ** (e - (e + n - 1) // n))
    if (vb := _pv(a, p))[0]:
        return 0 if vb[0] % n else int(p ** (vb[0] - vb[0] // n)) * _mod_card(vb[1], n, p, e - vb[0])
    return (1 if e == 1 or (n & 1) else ((2 * g if e >= 3 else 2) if a % 4 == 1 and pow(a, (m2 := 1 << max(0, e - 2)) // (g := math.gcd(n, m2)), pe) == 1 else 0)) if p == 2 else (g if pow(a, (phi := (pe // p) * (p - 1)) // (g := math.gcd(n, phi)), pe) == 1 else 0)
def _roots_pp(a: int, n: int, p: int, e: int) -> list[int] | None:
    if (a := a % int(p**e)) == 0:
        return [int(k * (p ** ((e + n - 1) // n))) for k in range(int(p ** (e - (e + n - 1) // n)))]
    if (vb := _pv(a, p))[0]:
        return None if (sub := [] if vb[0] % n else _roots_pp(vb[1], n, p, e - vb[0])) is None else [int((p ** (vb[0] // n)) * y + t * (p ** (e - vb[0] + vb[0] // n))) for y in sub for t in range(int(p ** (vb[0] - vb[0] // n)))]
    if p == 2 or (g := math.gcd(n, p - 1)) == 1:
        roots = [1] if p == 2 else [pow(a % p, pow(n, -1, p - 1), p)]
    elif (pf := _factor(p - 1)) is None or (st := math.isqrt(p - 1) + 1) > 200_000:
        return None
    else:
        r0 = next(c for c in range(2, p) if all(pow(c, (p - 1) // q, p) != 1 for q in pf))
        tbl, inv, q = {pow(r0, j, p): j for j in range(st)}, pow(r0, -st, p), (p - 1) // g
        tl = next(i * st + tbl[c] for i in range(st + 1) if (c := (a * pow(inv, i, p)) % p) in tbl)
        roots = [(pow(r0, ((tl // g) * pow(n // g, -1, q)) % q, p) * pow(pow(r0, q, p), j, p)) % p for j in range(g)]
    for k in range(1, e):
        pk, pk1 = int(p**k), int(p ** (k + 1))
        roots = [r + t * pk for r in roots if pow(r, n, pk1) == a % pk1 for t in range(p)] if n % p == 0 else [r + ((-(((pow(r, n, pk1) - a) % pk1) // pk) * pow((n * pow(r, n - 1, p)) % p, -1, p)) % p) * pk for r in roots]
    return roots
def solve_modular_roots(payload: Mapping[str, Any]) -> tuple[int, ...] | None:
    if (a := _int(payload.get("a"))) is None or (n := _int(payload.get("n"))) is None or (m := _int(payload.get("m"))) is None or (cap := _int(payload.get("cap", payload.get("max_roots", 4096)))) is None or n < 1 or m < 1 or cap < 1 or (fac := _factor(m)) is None:
        return None
    if (tot := math.prod(_mod_card(a, n, p, e) for p, e in fac.items())) == 0 or tot > cap:
        return () if tot == 0 else None
    cur, mod = [0], 1
    for p, e in fac.items():
        if (sub := _roots_pp(a, n, p, e)) is None:
            return None
        pe = int(p**e)
        inv = pow(mod, -1, pe)
        cur, mod = [r1 + mod * (((r2 - r1) * inv) % pe) for r1 in cur for r2 in sub], mod * pe
    return tuple(sorted(cur))
def verify_modular_roots(payload: Mapping[str, Any], result: Any) -> bool:
    if (a := _int(payload.get("a"))) is None or (n := _int(payload.get("n"))) is None or (m := _int(payload.get("m"))) is None or n < 1 or m < 1 or not isinstance(result, tuple) or (fac := _factor(m)) is None:
        return False
    return all(isinstance(r, int) and not isinstance(r, bool) and 0 <= r < m and pow(r, n, m) == a % m for r in result) and all(result[i] < result[i + 1] for i in range(len(result) - 1)) and len(result) == math.prod(_mod_card(a, n, p, e) for p, e in fac.items())
def _floor_sum(n: int, m: int, a: int, b: int) -> int:
    ans = 0
    while n > 0:
        qa, a, qb, b = *divmod(a, m), *divmod(b, m)
        ans += qa * n * (n - 1) // 2 + qb * n
        n, m, a, b = (y, a, m, a * n + b - y * m) if (y := (a * n + b) // m) else (0, m, a, b)
    return ans
def _sdiff(lo: int, hi: int, k: int, a: int, b: int, d: int) -> int:
    return 0 if lo > hi else _floor_sum(hi - lo + 1, d, k, k * lo) - _floor_sum(hi - lo + 1, d, a, a * lo + b)
def _split_cmp(lo: int, hi: int, k: int, a: int, b: int, d: int) -> tuple[bool, bool]:
    if lo > hi or k == a:
        return (_sdiff(lo, hi, k, a, b, d) < 0, False) if b > 0 else (False, _sdiff(lo, hi, k, a, b, d) > 0)
    return (_sdiff(lo, min(hi, xc := b // (k - a)), k, a, b, d) < 0, _sdiff(max(lo, xc + 1), hi, k, a, b, d) > 0) if k > a else (_sdiff(max(lo, (xc := (-b) // (a - k)) + 1), hi, k, a, b, d) < 0, _sdiff(lo, min(hi, xc), k, a, b, d) > 0)
def _affine_excl(k: int, a: int, b: int, d: int, lo: int, hi: int) -> int | None:
    for l_i, r_i in (((lo, hi),) if k == a else ((lo, min(hi, xc := b // (k - a) if k > a else (-b) // (a - k))), (max(lo, xc + 1), hi))):
        if l_i <= r_i and _sdiff(l_i, r_i, k, a, b, d) != 0:
            while l_i < r_i:
                l_i, r_i = (l_i, m) if _sdiff(l_i, m := (l_i + r_i) // 2, k, a, b, d) != 0 else (m + 1, r_i)
            return l_i
    return None
def _bs(lo: int, hi: int, pred: Callable[[int], bool]) -> int:
    while lo < hi:
        lo, hi = (m + 1, hi) if pred(m := (lo + hi) // 2) else (lo, m)
    return lo
def _affine_spec(p: Mapping[str, Any]) -> tuple[int, bool, int, int, Callable[[int], tuple[bool, bool]], tuple[int, int, int, int, int] | None] | None:
    if (d := _int(p.get("scale"))) is None or (cap := _int(p.get("cap", 4096))) is None or d < 1 or cap < 1:
        return None
    if "samples" in p:
        if not (pts := _pairs(p["samples"], _int)):
            return None
        emp, nz = any(x == 0 and y != 0 for x, y in pts), [(x, y) for x, y in pts if x != 0]
        x0, y0 = (1, 0) if emp else (max(nz, key=lambda q: abs(q[0])) if nz else (0, 0))
        return None if not emp and not nz else (cap, emp, *((1, 0) if emp else (((d * y0 + x0 - 1) // x0, (d * (y0 + 1) - 1) // x0) if x0 > 0 else ((-x0 - d * (y0 + 1)) // (-x0), (-d * y0) // (-x0)))), lambda k: (any((k * x) // d < y if x > 0 else (k * x) // d > y for x, y in nz), any((k * x) // d > y if x > 0 else (k * x) // d < y for x, y in nz)), None)
    if (a := _int(p.get("slope"))) is None or (b := _int(p.get("bias"))) is None or (lo := _int(p.get("lo"))) is None or (hi := _int(p.get("hi"))) is None or lo > hi or (not (emp := lo <= 0 <= hi and b // d != 0) and (hi if abs(hi) >= abs(lo) else lo) == 0):
        return None
    x0, y0 = (1, 0) if emp else (x1 := hi if abs(hi) >= abs(lo) else lo, (a * x1 + b) // d)
    return cap, emp, *((1, 0) if emp else (((d * y0 + x0 - 1) // x0, (d * (y0 + 1) - 1) // x0) if x0 > 0 else ((-x0 - d * (y0 + 1)) // (-x0), (-d * y0) // (-x0)))), lambda k: ((p0 := _split_cmp(max(lo, 1), hi, k, a, b, d))[0] | (n0 := _split_cmp(lo, min(hi, -1), k, a, b, d))[1], p0[1] | n0[0]), (a, b, d, lo, hi)
def solve_affine_floor(payload: Mapping[str, Any]) -> tuple[int, ...] | None:
    if (sp := _affine_spec(payload)) is None:
        return None
    return () if (ks := (1, 0) if sp[1] or sp[2] > sp[3] else (_bs(sp[2], sp[3] + 1, lambda k: sp[4](k)[0]), _bs(sp[2], sp[3] + 1, lambda k: not sp[4](k)[1]) - 1))[0] > ks[1] else (None if ks[1] - ks[0] + 1 > sp[0] else tuple(range(ks[0], ks[1] + 1)))
def verify_affine_floor(payload: Mapping[str, Any], result: Any) -> bool:
    if (sp := _affine_spec(payload)) is None or not isinstance(result, tuple) or len(result) > sp[0]:
        return False
    return (sp[1] or sp[2] > sp[3] or _bs(sp[2], sp[3] + 1, lambda k: sp[4](k)[0]) > _bs(sp[2], sp[3] + 1, lambda k: not sp[4](k)[1]) - 1) if not result else (not sp[1] and all(isinstance(r, int) and not isinstance(r, bool) for r in result) and result == tuple(range(result[0], result[-1] + 1)) and sp[4](result[0]) == (False, False) and sp[4](result[-1]) == (False, False) and sp[4](result[0] - 1)[0] and sp[4](result[-1] + 1)[1] and (sp[5] is None or (_affine_excl(result[0] - 1, *sp[5]) is not None and _affine_excl(result[-1] + 1, *sp[5]) is not None)))
def _rref(mat: list[list[Fraction]], nc: int) -> tuple[list[list[Fraction]], list[int], bool]:
    m, pivs = [row[:] for row in mat], list[int]()
    for c in range(nc):
        if (piv := next((i for i in range(len(pivs), len(m)) if m[i][c]), -1)) >= 0:
            m[len(pivs)], m[piv] = m[piv], m[len(pivs)]
            pr = [v / m[len(pivs)][c] for v in m[len(pivs)]]
            m = [pr if i == len(pivs) else [m[i][j] - m[i][c] * pr[j] for j in range(len(pr))] for i in range(len(m))]
            pivs.append(c)
    return m, pivs, bool(m and len(m[0]) > nc and any(row[nc] for row in m[len(pivs):]))
def _epoly(cs: Sequence[Fraction], x: Fraction) -> Fraction:
    return sum((c * (x**i) for i, c in enumerate(cs)), Fraction(0))
def _cpoly(bs: Sequence[tuple[Fraction, ...]], ws: Sequence[Fraction]) -> tuple[Fraction, ...]:
    return tuple((out := [sum((ws[j] * bs[j][t] for j in range(len(bs)) if t < len(bs[j])), Fraction(0)) for t in range(max((len(b) for b in bs), default=0))])[: next((i + 1 for i in range(len(out) - 1, -1, -1) if out[i]), 1)] or [Fraction(0)])
def _poly_ctx(p: Mapping[str, Any]) -> tuple[list[tuple[Fraction, Fraction]], list[tuple[Fraction, ...]], list[list[Fraction]], list[int], bool, list[Fraction] | None] | None:
    deg, cands = (_int(p.get("degree")) if "degree" in p else None), (_fvec(p["candidates"]) if "candidates" in p else None)
    if (pts := _pairs(p.get("samples"), _frac, True)) is None or ("degree" in p and (deg is None or deg < 0)) or ("candidates" in p and cands is None):
        return None
    mono = [tuple(Fraction(1 if j == i else 0) for j in range(i + 1)) for i in range(deg + 1)] if deg is not None else None
    basis: list[tuple[Fraction, ...]] | None = None
    if p.get("basis"):
        if (rb := _seq(p["basis"])) is None or len(rows := [fs for r in rb if (fs := _fvec(r)) is not None]) != len(rb) or not (nzs := [fs[:nz] for fs in rows if (nz := next((i + 1 for i in range(len(fs) - 1, -1, -1) if fs[i]), 0))]):
            return None
        cand = [(Fraction(1),), *dict.fromkeys((Fraction(0), *(v / next(u for u in fs[1:] if u) for v in fs[1:])) for fs in nzs if len(fs) > 1)]
        basis = [cand[j] for j in _rref([[cand[j][t] if t < len(cand[j]) else Fraction(0) for j in range(len(cand))] for t in range(max(len(b) for b in cand))], len(cand))[1]]
    if not (active := basis or mono):
        return None
    rm, pivs, bad = _rref([[_epoly(b, x) for b in active] + [y] for x, y in pts], len(active))
    return (pts, mono, *_rref([[_epoly(b, x) for b in mono] + [y] for x, y in pts], len(mono)), cands) if bad and basis is not None and mono is not None else (pts, active, rm, pivs, bad, cands)
def solve_poly_basis(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    if (ctx := _poly_ctx(payload)) is None:
        return None
    _, active, rm, pivs, bad, cands = ctx
    if bad or len(pivs) == (k := len(active)):
        return {"status": "inconsistent"} if bad else {"status": "solved", "coefficients": _cpoly(active, ws := tuple(rm[i][k] for i in range(k))), "weights": ws}
    for fc in (c for c in range(k) if c not in pivs):
        dl = _cpoly(active, nv := tuple(Fraction(1 if j == fc else (-rm[pivs.index(j)][fc] if j in pivs else 0)) for j in range(k)))
        if (q := next((c for c in cands if _epoly(dl, c) != 0), None) if cands is not None else next(v for i in range(len(dl) + 2) if _epoly(dl, v := Fraction(0 if i == 0 else ((i + 1) // 2 if i & 1 else -(i // 2)))) != 0)) is not None:
            return {"status": "query", "query": q, "nullspace": nv}
    return None
def verify_poly_basis(payload: Mapping[str, Any], result: Any) -> bool:
    if (ctx := _poly_ctx(payload)) is None or not isinstance(result, Mapping):
        return False
    pts, active, rm, pivs, bad, cands = ctx
    if (st := result.get("status")) in ("inconsistent", "solved"):
        return bad if st == "inconsistent" else (not bad and len(pivs) == len(active) and (got := _fvec(result.get("coefficients"))) is not None and tuple(got[: next((i + 1 for i in range(len(got) - 1, -1, -1) if got[i]), 1)] or [Fraction(0)]) == _cpoly(active, [rm[i][len(active)] for i in range(len(active))]) and all(_epoly(got, x) == y for x, y in pts))
    return st == "query" and not bad and len(pivs) < len(active) and (q := _frac(result.get("query"))) is not None and not any(x == q for x, _ in pts) and (cands is None or q in cands) and (((nv := _fvec(result["nullspace"])) is not None and len(nv) == len(active) and any(nv) and bool(dl := _cpoly(active, nv)) and all(_epoly(dl, x) == 0 for x, _ in pts) and _epoly(dl, q) != 0) if "nullspace" in result else any(_epoly(_cpoly(active, [Fraction(1 if j == fc else (-rm[pivs.index(j)][fc] if j in pivs else 0)) for j in range(len(active))]), q) != 0 for fc in range(len(active)) if fc not in pivs))
