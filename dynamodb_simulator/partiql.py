"""PartiQL for DynamoDB: the statements ExecuteStatement accepts, parsed into the same trees the expression
parameters use (see expr.py), so that conditions and updates run through the same code."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .values import ValidationError, clean

TOKEN = re.compile(r"""\s*(?:
    (?P<string>'(?:[^']|'')*')
  | (?P<quoted>"(?:[^"]|"")*")
  | (?P<number>-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
  | (?P<symbol><<|>>|<>|<=|>=|!=|[=<>()\[\]{},.:*?+\-])
  | (?P<word>[A-Za-z_][A-Za-z0-9_]*)
)""", re.X)
FUNCTIONS = ("begins_with", "contains", "attribute_exists", "attribute_not_exists", "attribute_type", "size",
             "list_append", "set_add", "set_delete", "exists", "missing")
MALFORMED = "Statement wasn't well formed, can't be processed: "
RESERVED = ("MISSING", "NULL", "NOTHING", "SELECT", "FROM", "WHERE", "VALUE", "VALUES", "SET", "REMOVE", "INSERT", "UPDATE", "DELETE",
            "AND", "OR", "NOT", "IN", "IS", "BETWEEN", "ORDER", "BY", "RETURNING", "EXISTS", "INTO")


class Bad(Exception):
    """A statement DynamoDB refuses with ValidationException."""


@dataclass
class Statement:
    kind: str                                  # select, insert, update, delete, exists
    table: str = ""
    index: Optional[str] = None
    projection: Optional[list] = None          # None for *
    where: Optional[tuple] = None
    descending: bool = False
    order_by: Optional[str] = None
    shown: Optional[list] = None               # the names the projected paths are returned under
    item: Optional[dict] = None                # insert
    actions: dict = field(default_factory=lambda: {"SET": [], "REMOVE": [], "ADD": [], "DELETE": []})
    returning: Optional[tuple] = None          # ("ALL" | "MODIFIED", "OLD" | "NEW")


class Parser:
    def __init__(self, text: str, parameters: Optional[list]):
        self.text = text
        self.toks = []
        at = 0
        while at < len(text):
            m = TOKEN.match(text, at)
            if not m or m.end() == at:
                if text[at:].strip() == "":
                    break
                raise Bad(MALFORMED + "Unexpected token")
            kind = m.lastgroup
            self.toks.append((kind, m.group(kind), m.start(kind)))
            at = m.end()
        self.i = 0
        self.parameters = list(parameters or [])
        self.used = 0

    # -- tokens
    def peek(self, k: int = 0):
        return self.toks[self.i + k] if self.i + k < len(self.toks) else (None, None, len(self.text))

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def word(self, *words) -> bool:
        kind, text, _ = self.peek()
        return kind == "word" and text.upper() in words

    def symbol(self, *symbols) -> bool:
        kind, text, _ = self.peek()
        return kind == "symbol" and text in symbols

    def expect_word(self, w: str):
        if not self.word(w):
            raise Bad(MALFORMED + "Unexpected keyword")
        self.i += 1

    def expect(self, s: str):
        if not self.symbol(s):
            raise Bad(MALFORMED + "Unexpected token")
        self.i += 1

    # -- statements
    def statement(self) -> Statement:
        if self.word("EXISTS"):
            self.i += 1
            self.expect("(")
            inner = self.statement()
            self.expect(")")
            if inner.kind != "select":
                raise Bad(MALFORMED + "Expected data manipulation")
            inner.kind = "exists"
            return self.done(inner)
        if self.word("SELECT"):
            self.i += 1
            st = Statement("select")
            if self.symbol("*"):
                self.i += 1
            else:
                st.projection = [self.projected()]
                while self.symbol(","):
                    self.i += 1
                    st.projection.append(self.projected())
            self.expect_word("FROM")
            st.table, st.index = self.table()
            if self.word("WHERE"):
                self.i += 1
                st.where = self.condition()
            if self.word("ORDER"):
                self.i += 1
                self.expect_word("BY")
                st.order_by = self.path()[0]
                if self.word("ASC", "DESC"):
                    st.descending = self.take()[1].upper() == "DESC"
            return self.done(st)
        if self.word("INSERT"):
            self.i += 1
            self.expect_word("INTO")
            st = Statement("insert")
            st.table, _ = self.table()
            self.expect_word("VALUE")
            value = self.literal()
            if value is None or "M" not in value:
                raise Bad(MALFORMED + "Unexpected token")
            st.item = value["M"]
            if self.word("RETURNING"):
                raise Bad("RETURNING is not supported in INSERT")
            return self.done(st)
        if self.word("UPDATE"):
            self.i += 1
            st = Statement("update")
            st.table, _ = self.table()
            while self.word("SET", "REMOVE"):
                if self.take()[1].upper() == "REMOVE":
                    st.actions["REMOVE"].append(self.path())
                    continue
                while True:                               # SET a = 1, b = 2
                    path = self.path()
                    self.expect("=")
                    self.assignment(st, path)
                    if not self.symbol(","):
                        break
                    self.i += 1
            if not any(st.actions.values()):
                raise Bad(MALFORMED + "Unexpected keyword")
            self.expect_word("WHERE")
            st.where = self.condition()
            st.returning = self.returning()
            return self.done(st)
        if self.word("DELETE"):
            self.i += 1
            self.expect_word("FROM")
            st = Statement("delete")
            st.table, _ = self.table()
            self.expect_word("WHERE")
            st.where = self.condition()
            st.returning = self.returning()
            if st.returning is not None and st.returning != ("ALL", "OLD"):
                raise Bad(f"Invalid returning clause: RETURNING {st.returning[0]} {st.returning[1]} *. Only RETURNING ALL OLD "
                          "* is allowed in DELETE statements.")
            return self.done(st)
        raise Bad(MALFORMED + "Expected data manipulation")

    def done(self, st: Statement) -> Statement:
        if self.i < len(self.toks) and not self.symbol(")"):
            raise Bad(MALFORMED + "Unexpected keyword")
        return st

    def returning(self) -> Optional[tuple]:
        if not self.word("RETURNING"):
            return None
        self.i += 1
        if not self.word("ALL", "MODIFIED"):
            raise Bad(MALFORMED + "Unexpected keyword")
        scope = self.take()[1].upper()
        if not self.word("OLD", "NEW"):
            raise Bad(MALFORMED + "Unexpected keyword")
        which = self.take()[1].upper()
        self.expect("*")
        return scope, which

    def table(self) -> tuple:
        kind, text, _ = self.take()
        if kind == "quoted":
            name = text[1:-1]
        elif kind == "word":
            name = text
        else:
            raise Bad(MALFORMED + "Unexpected token")
        index = None
        if self.symbol("."):
            self.i += 1
            kind, text, _ = self.take()
            index = text[1:-1] if kind == "quoted" else text
        return name, index

    def projected(self) -> list:
        kind, text, pos = self.peek()
        if kind == "word" and self.peek(1)[1] == "(":
            raise Bad(f"Unexpected path component at 1:{pos + 1}:{len(text)}")
        return self.path()

    def path(self) -> list:
        kind, text, _ = self.take()
        if kind == "quoted":
            parts = [text[1:-1]]
        elif kind == "word":
            if text.upper() in RESERVED:
                raise Bad(MALFORMED + "Expected identifier for simple path")
            parts = [text]
        else:
            raise Bad(MALFORMED + "Unexpected token")
        while True:
            if self.symbol("."):
                self.i += 1
                kind, text, _ = self.take()
                if kind not in ("word", "quoted"):
                    raise Bad(MALFORMED + "Unexpected token")
                parts.append(text[1:-1] if kind == "quoted" else text)
            elif self.symbol("[") and self.peek(1)[0] == "number" and self.peek(2)[1] == "]":
                parts.append(int(self.peek(1)[1]))
                self.i += 3
            else:
                return parts

    # -- values
    def literal(self) -> Optional[dict]:
        """A value written in the statement, as a stored attribute value; None when the next token is not one."""
        kind, text, _ = self.peek()
        if kind == "string":
            self.i += 1
            return {"S": text[1:-1].replace("''", "'")}
        if kind == "number":
            self.i += 1
            return clean({"N": text})
        if kind == "symbol" and text == "-" and self.peek(1)[0] == "number":
            self.i += 2
            return clean({"N": "-" + self.peek(-1)[1]})
        if kind == "word" and text.lower() in ("true", "false"):
            self.i += 1
            return {"BOOL": text.lower() == "true"}
        if kind == "word" and text.lower() == "null":
            self.i += 1
            return {"NULL": True}
        if kind == "symbol" and text == "?":
            self.i += 1
            if self.used >= len(self.parameters):
                raise Bad("Number of parameters in request and statement don't match.")
            self.used += 1
            return clean(self.parameters[self.used - 1])
        if kind == "symbol" and text in ("[", "<<"):
            close = "]" if text == "[" else ">>"
            self.i += 1
            items = []
            while not self.symbol(close):
                value = self.literal()
                if value is None:
                    raise Bad(MALFORMED + "Unexpected token")
                items.append(value)
                if self.symbol(","):
                    self.i += 1
            self.i += 1
            if close == "]":
                return {"L": items}
            if not items:
                raise Bad("Empty bags are not supported")
            kinds = {next(iter(v)) for v in items}
            if len(kinds) != 1 or kinds - {"S", "N", "B"}:
                raise Bad("Set must contain values of one type: strings, numbers or binary")
            kind = kinds.pop()
            return clean({kind + "S": [v[kind] for v in items]})
        if kind == "symbol" and text == "{":
            self.i += 1
            out = {}
            while not self.symbol("}"):
                k, key, _ = self.take()
                if k != "string":
                    raise Bad(MALFORMED + "Unexpected token")
                self.expect(":")
                value = self.literal()
                if value is None:
                    raise Bad(MALFORMED + "Unexpected token")
                out[key[1:-1].replace("''", "'")] = value
                if self.symbol(","):
                    self.i += 1
            self.i += 1
            return {"M": out}
        return None

    def operand(self) -> tuple:
        value = self.literal()
        if value is not None:
            return ("value", value)
        kind, text, pos = self.peek()
        if kind == "word" and self.peek(1)[1] == "(":
            name = text.lower()
            if name not in FUNCTIONS:
                raise Bad(f"Unrecognized function: {text} at 1:{pos + 1}:{len(text)}")
            self.i += 2
            args = []
            while not self.symbol(")"):
                args.append(self.operand())
                if self.symbol(","):
                    self.i += 1
            self.i += 1
            if not args or (name not in ("attribute_exists", "attribute_not_exists", "size", "exists", "missing")
                            and len(args) != 2):
                raise Bad(f"Incorrect number of operands for function: {text} at 1:{pos + 1}:{len(text)}")
            return ("func", name, args)
        if kind in ("word", "quoted"):
            return ("path", self.path())
        raise Bad(MALFORMED + "Unexpected token")

    def assignment(self, st: Statement, path: list):
        value = self.operand()
        if value[0] == "func" and value[1] in ("set_add", "set_delete"):
            target = value[2][0][1] if value[2] and value[2][0][0] == "path" else path
            st.actions["ADD" if value[1] == "set_add" else "DELETE"].append((target, value[2][-1]))
            return
        if self.symbol("+", "-"):
            op = self.take()[1]
            value = ("arith", op, value, self.operand())
        st.actions["SET"].append((path, value))

    # -- conditions
    def condition(self) -> tuple:
        node = self.conjunction()
        while self.word("OR"):
            self.i += 1
            node = ("or", node, self.conjunction())
        return node

    def conjunction(self) -> tuple:
        node = self.negation()
        while self.word("AND"):
            self.i += 1
            node = ("and", node, self.negation())
        return node

    def negation(self) -> tuple:
        if self.word("NOT"):
            self.i += 1
            return ("not", self.negation())
        return self.comparison()

    def comparison(self) -> tuple:
        if self.symbol("("):
            self.i += 1
            node = self.condition()
            self.expect(")")
            return node
        left = self.operand()
        if self.symbol("=", "<>", "!=", "<", "<=", ">", ">="):
            op = self.take()[1]
            return ("cmp", "<>" if op == "!=" else op, left, self.operand())
        if self.word("BETWEEN"):
            self.i += 1
            low = self.operand()
            self.expect_word("AND")
            return ("between", left, low, self.operand())
        if self.word("IN"):
            self.i += 1
            close = "]" if self.symbol("[") else ")"
            if not self.symbol("[", "("):
                raise Bad(MALFORMED + "Unexpected token")
            self.i += 1
            items = []
            while not self.symbol(close):
                items.append(self.operand())
                if self.symbol(","):
                    self.i += 1
            self.i += 1
            return ("in", left, items)
        if self.word("IS"):
            self.i += 1
            negated = self.word("NOT")
            if negated:
                self.i += 1
            if self.word("NULL"):
                self.i += 1
                node = ("call", "attribute_type", [left, ("value", {"S": "NULL"})])
                return ("not", node) if negated else node
            if not self.word("MISSING"):
                raise Bad(MALFORMED + "Unexpected keyword")
            self.i += 1
            node = ("call", "attribute_exists", [left])
            return node if negated else ("not", node)
        if left[0] == "func" and left[1] in ("begins_with", "contains", "attribute_exists", "attribute_not_exists",
                                             "attribute_type"):
            if left[1] == "attribute_not_exists":
                return ("not", ("call", "attribute_exists", left[2]))
            return ("call", left[1], left[2])
        raise Bad(MALFORMED + "Unexpected keyword")


def parse(text: str, parameters: Optional[list] = None) -> Statement:
    try:
        return Parser(text, parameters).statement()
    except ValidationError as e:
        raise Bad(str(e)) from None


def key_equalities(node, names: list) -> tuple:
    """({key name: value} for the `name = value` parts joined by AND at the top, the rest of the condition or None)."""
    found, rest = {}, []

    def walk(n):
        if n[0] == "and":
            walk(n[1])
            walk(n[2])
        elif n[0] == "cmp" and n[1] == "=" and n[2][0] == "path" and len(n[2][1]) == 1 and n[2][1][0] in names \
                and n[3][0] == "value" and n[2][1][0] not in found:
            found[n[2][1][0]] = n[3][1]
        else:
            rest.append(n)

    if node is not None:
        walk(node)
    remaining = None
    for n in rest:
        remaining = n if remaining is None else ("and", remaining, n)
    return found, remaining


def key_in(node, name: str) -> Optional[list]:
    """The values of a top-level `name IN [...]`, in the order written."""
    if node is None:
        return None
    if node[0] == "and":
        return key_in(node[1], name) or key_in(node[2], name)
    if node[0] == "in" and node[1][0] == "path" and node[1][1] == [name] and all(x[0] == "value" for x in node[2]):
        return [x[1] for x in node[2]]
    return None
