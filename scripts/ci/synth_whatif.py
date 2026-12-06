"""Turn a compiled ARM template and its parameters into a what-if shaped document.

CI cannot call Azure what-if, but the change policy (policies/rego/opsagent/change/whatif.rego)
should still meet our own templates before a deploy does. This walks the compiled template,
nested deployments (AVM modules) and child resources, and writes every resource as a "Create"
change. A small evaluator resolves parameters, variables, and the logical and collection
functions that AVM conditions and loop counts use, so resources switched off by their inputs
drop out, as they would in a real what-if.

Anything it can't evaluate counts as compliant: a location or publicNetworkAccess expression is
left out, and a tags expression counts as carrying every tag. A resource behind a condition or
loop it can't evaluate is marked ``"conditional": true``; check-deploy-paths.sh reports policy
denies on those as warnings. The real what-if at deploy time still checks actual values.

    python3 scripts/ci/synth_whatif.py template.json params.json rg-name [tag,tag] > whatif.json

``params.json`` may be ``-`` (no parameters file).
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

UNKNOWN: Any = object()
_TOKEN = re.compile(r"\s*(?:('(?:[^']|'')*')|(-?\d+)|([A-Za-z_]\w*)|(.))")
_FAKE_SUB = "/subscriptions/00000000-0000-0000-0000-000000000000"


def _unknown_in(args: list[Any]) -> bool:
    return any(a is UNKNOWN for a in args)


def _and(args: list[Any]) -> Any:
    return False if False in args else (UNKNOWN if _unknown_in(args) else True)


def _or(args: list[Any]) -> Any:
    return True if True in args else (UNKNOWN if _unknown_in(args) else False)


def _coalesce(args: list[Any]) -> Any:
    for a in args:
        if a is UNKNOWN or a is not None:
            return a
    return None


def _try_get(args: list[Any]) -> Any:
    value = args[0]
    for key in args[1:]:
        if value is None:
            return None
        if value is UNKNOWN or key is UNKNOWN:
            return UNKNOWN
        if isinstance(value, dict):
            value = value.get(key)  # pyright: ignore[reportUnknownMemberType,reportUnknownVariableType]
        elif isinstance(value, list) and isinstance(key, int):
            value = value[key] if 0 <= key < len(value) else None  # pyright: ignore[reportUnknownVariableType]
        else:
            return None
    return value  # pyright: ignore[reportUnknownVariableType]


def _empty(args: list[Any]) -> Any:
    v = args[0]
    return v is None or (hasattr(v, "__len__") and len(v) == 0)


def _if(args: list[Any]) -> Any:
    if args[0] is True:
        return args[1]
    return args[2] if args[0] is False else UNKNOWN


# Functions that tolerate unknown arguments.
_LAZY: dict[str, Callable[[list[Any]], Any]] = {
    "and": _and,
    "or": _or,
    "coalesce": _coalesce,
    "tryget": _try_get,
}
# Functions that need every argument known.
_STRICT: dict[str, Callable[[list[Any]], Any]] = {
    "true": lambda _: True,
    "false": lambda _: False,
    "null": lambda _: None,
    "not": lambda a: (not a[0]) if isinstance(a[0], bool) else UNKNOWN,
    "equals": lambda a: a[0] == a[1],
    "empty": _empty,
    "length": lambda a: len(a[0]) if hasattr(a[0], "__len__") else UNKNOWN,
    "createobject": lambda a: dict(zip(a[::2], a[1::2], strict=False)),
    "createarray": list,
    "contains": lambda a: a[1] in a[0] if a[0] is not None else False,
    "if": _if,
    "startswith": lambda a: str(a[0]).lower().startswith(str(a[1]).lower()),
}


@dataclass
class Scope:
    params: dict[str, Any]
    variables: dict[str, Any] = field(default_factory=dict[str, Any])

    def eval(self, value: Any) -> Any:
        """Resolve a value; UNKNOWN for expressions this evaluator can't handle."""
        if isinstance(value, str) and value.startswith("[") and not value.startswith("[["):
            try:
                return _Parser(value[1:-1], self).parse()
            except (ValueError, IndexError, TypeError):
                return UNKNOWN
        if isinstance(value, dict):
            return {k: self.eval(v) for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType]
        if isinstance(value, list):
            return [self.eval(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
        return value


class _Parser:
    def __init__(self, text: str, scope: Scope) -> None:
        self.tokens: list[tuple[str, str]] = []
        for m in _TOKEN.finditer(text):
            s, n, ident, ch = m.groups()
            if s is not None:
                self.tokens.append(("str", s[1:-1].replace("''", "'")))
            elif n is not None:
                self.tokens.append(("num", n))
            elif ident is not None:
                self.tokens.append(("id", ident))
            elif ch is not None and not ch.isspace():
                self.tokens.append(("op", ch))
        self.i = 0
        self.scope = scope

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self, value: str | None = None) -> tuple[str, str]:
        tok = self.peek()
        if tok is None or (value is not None and tok[1] != value):
            raise ValueError(f"expected {value!r}")
        self.i += 1
        return tok

    def parse(self) -> Any:
        value = self.expr()
        if self.peek() is not None:
            raise ValueError("trailing tokens")
        return value

    def expr(self) -> Any:
        kind, tok = self.take()
        if kind == "str":
            value: Any = tok
        elif kind == "num":
            value = int(tok)
        elif kind == "id":
            value = self.call(tok.lower(), self.args())
        else:
            raise ValueError(f"unexpected {tok!r}")
        while self.peek() in (("op", "."), ("op", "[")):
            if self.take()[1] == ".":
                key: Any = self.take()[1]
            else:
                key = self.expr()
                self.take("]")
            value = _try_get([value, key]) if value is not None else UNKNOWN
        return value

    def args(self) -> list[Any]:
        args: list[Any] = []
        self.take("(")
        if self.peek() != ("op", ")"):
            args.append(self.expr())
            while self.peek() == ("op", ","):
                self.take(",")
                args.append(self.expr())
        self.take(")")
        return args

    def call(self, name: str, args: list[Any]) -> Any:
        if name in ("parameters", "variables"):
            table = self.scope.params if name == "parameters" else self.scope.variables
            return table.get(args[0], UNKNOWN) if isinstance(args[0], str) else UNKNOWN
        if name in _LAZY:
            return _LAZY[name](args)
        if name not in _STRICT or _unknown_in(args):
            return UNKNOWN
        return _STRICT[name](args)


def template_scope(template: dict[str, Any], supplied: dict[str, Any]) -> Scope:
    scope = Scope({})
    for name, spec in (template.get("parameters") or {}).items():
        if name in supplied:
            scope.params[name] = supplied[name]
        elif "defaultValue" in spec:
            scope.params[name] = scope.eval(spec["defaultValue"])  # may use earlier params
        elif spec.get("nullable"):
            scope.params[name] = None
        else:
            scope.params[name] = UNKNOWN
    for name, value in (template.get("variables") or {}).items():
        if name != "copy":
            scope.variables[name] = scope.eval(value)
    return scope


def resources_of(parent: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """(symbolic name, resource) pairs, skipping `existing` references."""
    res = parent.get("resources") or []
    pairs = list(res.items()) if isinstance(res, dict) else [(str(i), r) for i, r in enumerate(res)]
    return [(sym, r) for sym, r in pairs if isinstance(r, dict) and not r.get("existing")]


def included(r: dict[str, Any], scope: Scope) -> Any:
    """True, False, or UNKNOWN: whether a resource's condition and copy loop let it exist."""
    on: Any = True
    if "condition" in r:
        cond = scope.eval(r["condition"])
        if cond is False:
            return False
        if cond is not True:
            on = UNKNOWN
    copy = r.get("copy")
    if isinstance(copy, dict):
        count = scope.eval(copy.get("count"))  # pyright: ignore[reportUnknownMemberType]
        if count == 0:
            return False
        if not isinstance(count, int):
            on = UNKNOWN
    return on


@dataclass
class Walker:
    required_tags: list[str]
    changes: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    def walk(self, template: dict[str, Any], scope: Scope, rg: str, conditional: bool) -> None:
        for sym, r in resources_of(template):
            self.collect(sym, r, scope, rg, parent_type=None, conditional=conditional)

    def collect(
        self,
        sym: str,
        r: dict[str, Any],
        scope: Scope,
        rg: str,
        *,
        parent_type: str | None,
        conditional: bool,
    ) -> None:
        on = included(r, scope)
        if on is False:
            return
        conditional = conditional or on is UNKNOWN
        rtype = str(r.get("type", ""))
        if parent_type and "/" not in rtype:
            rtype = f"{parent_type}/{rtype}"
        name = scope.eval(r.get("name"))
        label = name if isinstance(name, str) else sym
        self.changes.append(
            {
                "changeType": "Create",
                "resourceId": f"{_FAKE_SUB}/resourceGroups/{rg}/providers/{rtype}/{label}",
                "after": self.after_state(r, rtype, scope),
                "conditional": conditional,
            }
        )
        props = r.get("properties")
        if rtype.lower() == "microsoft.resources/deployments" and isinstance(props, dict):
            self.nested(r, props, scope, rg, conditional)  # pyright: ignore[reportUnknownArgumentType]
        for csym, child in resources_of(r):
            self.collect(csym, child, scope, rg, parent_type=rtype, conditional=conditional)

    def after_state(self, r: dict[str, Any], rtype: str, scope: Scope) -> dict[str, Any]:
        after: dict[str, Any] = {"type": rtype}
        loc = scope.eval(r.get("location"))
        if isinstance(loc, str):
            after["location"] = loc
        if "tags" in r:
            tags = scope.eval(r["tags"])
            if isinstance(tags, dict):
                # A tag whose value we can't evaluate is still there (dumped as null).
                after["tags"] = {k: v for k, v in tags.items() if v is not None}  # pyright: ignore[reportUnknownVariableType]
            else:
                after["tags"] = dict.fromkeys(self.required_tags, "<expr>")
        props = r.get("properties")
        if isinstance(props, dict):
            pna = scope.eval(props.get("publicNetworkAccess"))  # pyright: ignore[reportUnknownMemberType]
            if isinstance(pna, str):
                after["properties"] = {"publicNetworkAccess": pna}
            elif pna is UNKNOWN:
                after["properties"] = {"publicNetworkAccess": "Disabled"}  # assume compliant
        return after

    def nested(
        self, r: dict[str, Any], props: dict[str, Any], scope: Scope, rg: str, conditional: bool
    ) -> None:
        inner = props.get("template")
        if not isinstance(inner, dict):
            return
        options = props.get("expressionEvaluationOptions") or {}
        given = props.get("parameters")
        supplied = {
            k: scope.eval(v.get("value", UNKNOWN)) if isinstance(v, dict) else UNKNOWN
            for k, v in (given.items() if isinstance(given, dict) else [])  # pyright: ignore[reportUnknownVariableType,reportUnknownMemberType]
        }
        inner_scope = options.get("scope") == "inner"
        child = template_scope(inner, supplied) if inner_scope else scope  # pyright: ignore[reportUnknownArgumentType]
        target = scope.eval(r.get("resourceGroup"))
        self.walk(inner, child, target if isinstance(target, str) else rg, conditional)  # pyright: ignore[reportUnknownArgumentType]


def load_params(path: str) -> dict[str, Any]:
    if path == "-":
        return {}
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    # Newer `bicep build-params` writes {"parametersJson": "..."}; older a parameters file.
    if "parametersJson" in doc:
        doc = json.loads(doc["parametersJson"])
    return {k: v.get("value", UNKNOWN) for k, v in (doc.get("parameters") or {}).items()}


def main(argv: list[str]) -> None:
    template_path, params_path, rg, *rest = argv
    with open(template_path, encoding="utf-8") as f:
        template = json.load(f)
    walker = Walker(rest[0].split(",") if rest else [])
    walker.walk(template, template_scope(template, load_params(params_path)), rg, False)
    doc = {"status": "Succeeded", "changes": walker.changes}
    json.dump(doc, sys.stdout, indent=1, default=lambda _: None)


if __name__ == "__main__":
    main(sys.argv[1:])
