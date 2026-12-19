"""Fail closed on unfamiliar syntax. Execute only the checked PostgreSQL rendering."""

import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel, SqlglotError
from sqlglot.optimizer.scope import Scope, traverse_scope

from analyst.database.schema import TABLES

# Positive list includes structural syntax AND the only functions we permit.
NODES = frozenset(
    """
select from table tablealias column identifier star alias distinct where join using
group having order ordered limit offset subquery with cte union intersect except
literal null boolean paren tuple and or not is in between like ilike exists
eq neq lte gte gt lt add sub mul div mod neg pow abs ceil floor round sqrt
case if coalesce nullif cast datatype datatypeparam interval var
sum avg min max count filter stddev stddevpop stddevsamp variance corr
window windowspec lag lead rank denserank rownumber ntile percentrank
firstvalue lastvalue extract date datetrunc timestamptrunc timetostr
lower upper trim length substring concat dpipe
""".split()
)
TYPES = frozenset(
    "TEXT VARCHAR CHAR TIMESTAMP TIMESTAMPTZ DATE INT BIGINT SMALLINT FLOAT DOUBLE DECIMAL BOOLEAN INTERVAL".split()
)
SAFE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")


class RejectedSQL(ValueError):
    pass


def _check(source: str):
    statements = sqlglot.parse(source, read="postgres", error_level=ErrorLevel.RAISE)
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise RejectedSQL("One analytical SELECT is required")
    tree = statements[0]
    for i, node in enumerate(tree.walk()):
        if i > 700 or node.key not in NODES or node.comments:
            raise RejectedSQL("Unsupported SQL operation or complexity")
        if isinstance(node, exp.With) and node.args.get("recursive"):
            raise RejectedSQL("Recursive CTEs are disabled")
        if isinstance(node, exp.DataType) and node.this.value not in TYPES:
            raise RejectedSQL("Unsupported type")
        if isinstance(node, (exp.Identifier, exp.Var)) and not SAFE_NAME.fullmatch(node.name):
            raise RejectedSQL("Invalid identifier")
        if isinstance(node, exp.Column) and (node.db or node.catalog):
            raise RejectedSQL("Only table or alias column qualifiers are permitted")
        if isinstance(node, exp.Table) and (
            node.catalog
            or node.db.lower() not in ("", "bi")
            or not isinstance(node.this, exp.Identifier)
        ):
            raise RejectedSQL("Schema or table source is not allowed")
    # A CTE alias must resolve in the current scope, not just occur somewhere in the AST.
    physical = set()
    for scope in traverse_scope(tree):
        for _, (node, resolved) in scope.selected_sources.items():
            if isinstance(resolved, exp.Table):
                if resolved.name.lower() not in TABLES:
                    raise RejectedSQL("Table is not permitted")
                physical.add(id(resolved))
            elif isinstance(resolved, Scope) and isinstance(node, exp.Table):
                physical.add(id(node))
    if not physical or any(id(table) not in physical for table in tree.find_all(exp.Table)):
        raise RejectedSQL("Unresolved or missing table source")
    return tree


def validate(sql: str) -> str:
    if (
        not sql.strip()
        or len(sql) > 8000
        or any(x in sql for x in ("--", "/*", "*/", "\\", "$", "\x00"))
    ):
        raise RejectedSQL("Invalid input or comment")
    try:
        tree = _check(sql)
        rendered = tree.sql(dialect="postgres", unsupported_level=ErrorLevel.RAISE, comments=False)
        if _check(rendered).sql(dialect="postgres", comments=False) != rendered:
            raise RejectedSQL("Unstable SQL rendering")
        return rendered
    except (SqlglotError, RecursionError, AttributeError, TypeError, IndexError) as exc:
        raise RejectedSQL("Invalid or unsupported PostgreSQL syntax") from exc
