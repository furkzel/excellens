"""Exact full-population relational verification primitives backed by DuckDBEngine."""
from src.capabilities import CapabilityState
from src.contracts import (
    CancellationToken,
    ForeignKeyCandidate,
    FunctionalDependencyFinding,
    KeyCandidate,
)
from src.exporter import quote_ident
from src.v2.duckdb_engine import DuckDBEngine


class ExactRelationalVerifier:
    """Full-data relational primitives separated from sampled candidate discovery."""

    def __init__(self, engine: DuckDBEngine) -> None:
        self.engine = engine

    def verify_nulls(self, table_name: str, column_name: str) -> dict[str, int]:
        qtbl = quote_ident(table_name)
        qcol = quote_ident(column_name)
        total, nonnull = self.engine.conn.execute(
            f"SELECT COUNT(*), COUNT({qcol}) FROM {qtbl}"
        ).fetchone()
        return {
            "row_count": int(total),
            "nonnull_count": int(nonnull),
            "null_count": int(total) - int(nonnull),
        }

    def verify_single_key(
        self,
        table_name: str,
        column_name: str,
        region_alias: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> KeyCandidate:
        if cancellation is not None:
            cancellation.check()
        qtbl = quote_ident(table_name)
        qcol = quote_ident(column_name)
        total, nonnull, distinct = self.engine.conn.execute(
            f"SELECT COUNT(*), COUNT({qcol}), COUNT(DISTINCT {qcol}) FROM {qtbl}"
        ).fetchone()
        is_key = int(total) > 0 and int(nonnull) == int(total) and int(distinct) == int(total)
        return KeyCandidate(
            region_alias=region_alias or table_name,
            column_aliases=(column_name,),
            row_count=int(total),
            distinct_count=int(distinct),
            capability=CapabilityState.VERIFIED if is_key else CapabilityState.FAILED,
        )

    def verify_composite_key(
        self,
        table_name: str,
        column_names: list[str],
        region_alias: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> KeyCandidate:
        if cancellation is not None:
            cancellation.check()
        qtbl = quote_ident(table_name)
        qcols = [quote_ident(c) for c in column_names]
        not_null_pred = " AND ".join(f"{qc} IS NOT NULL" for qc in qcols)
        col_list = ", ".join(qcols)
        total, nonnull_rows = self.engine.conn.execute(
            f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {not_null_pred}) FROM {qtbl}"
        ).fetchone()
        distinct_tuples = int(
            self.engine.conn.execute(
                f"SELECT COUNT(*) FROM (SELECT DISTINCT {col_list} FROM {qtbl} WHERE {not_null_pred})"
            ).fetchone()[0]
        )
        is_key = int(total) > 0 and int(nonnull_rows) == int(total) and distinct_tuples == int(total)
        return KeyCandidate(
            region_alias=region_alias or table_name,
            column_aliases=tuple(column_names),
            row_count=int(total),
            distinct_count=distinct_tuples,
            capability=CapabilityState.VERIFIED if is_key else CapabilityState.FAILED,
        )

    def verify_inclusion(
        self,
        src_table: str,
        src_col: str,
        tgt_table: str,
        tgt_col: str,
        src_region_alias: str | None = None,
        tgt_region_alias: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> ForeignKeyCandidate:
        if cancellation is not None:
            cancellation.check()
        qsrc = quote_ident(src_table)
        qtgt = quote_ident(tgt_table)
        qsc = quote_ident(src_col)
        qtc = quote_ident(tgt_col)

        sql = f"""
        WITH s AS (
            SELECT {qsc} AS k, COUNT(*) AS s_cnt
            FROM {qsrc}
            WHERE {qsc} IS NOT NULL
            GROUP BY {qsc}
        ),
        t AS (
            SELECT {qtc} AS k, COUNT(*) AS t_cnt
            FROM {qtgt}
            WHERE {qtc} IS NOT NULL
            GROUP BY {qtc}
        ),
        joined AS (
            SELECT
                s.k AS sk,
                s.s_cnt AS s_cnt,
                t.k AS tk,
                t.t_cnt AS t_cnt
            FROM s
            LEFT JOIN t ON s.k = t.k
        )
        SELECT
            COUNT(*) AS src_distinct,
            COUNT(tk) AS matched_distinct,
            COALESCE(SUM(CASE WHEN tk IS NULL THEN s_cnt ELSE 0 END), 0) AS orphan_rows,
            COALESCE(MAX(CASE WHEN tk IS NOT NULL THEN s_cnt ELSE 0 END), 0) AS max_s_mult,
            COALESCE(MAX(CASE WHEN tk IS NOT NULL THEN t_cnt ELSE 0 END), 0) AS max_t_mult
        FROM joined
        """
        src_distinct, matched_distinct, orphan_rows, max_s_mult, max_t_mult = self.engine.conn.execute(sql).fetchone()
        src_distinct = int(src_distinct)
        matched_distinct = int(matched_distinct)
        orphan_rows = int(orphan_rows)
        if src_distinct == 0:
            ratio = None
            multiplicity = "unavailable"
        else:
            ratio = round(matched_distinct / src_distinct, 8)
            if matched_distinct == 0:
                multiplicity = "unmatched"
            else:
                src_many = int(max_s_mult) > 1
                tgt_many = int(max_t_mult) > 1
                multiplicity = (
                    "many_to_many" if src_many and tgt_many
                    else "many_to_one" if src_many
                    else "one_to_many" if tgt_many
                    else "one_to_one"
                )
        return ForeignKeyCandidate(
            source_region=src_region_alias or src_table,
            source_column=src_col,
            target_region=tgt_region_alias or tgt_table,
            target_column=tgt_col,
            inclusion_ratio=ratio,
            unmatched_count=orphan_rows,
            multiplicity=multiplicity,
            capability=CapabilityState.VERIFIED,
        )

    def verify_functional_dependency(
        self,
        table_name: str,
        determinant_cols: list[str],
        dependent_col: str,
        region_alias: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> FunctionalDependencyFinding:
        if cancellation is not None:
            cancellation.check()
        qtbl = quote_ident(table_name)
        qdets = [quote_ident(c) for c in determinant_cols]
        qdep = quote_ident(dependent_col)
        not_null_pred = " AND ".join(f"{qc} IS NOT NULL" for qc in qdets) + f" AND {qdep} IS NOT NULL"
        det_list = ", ".join(qdets)
        sql = f"""
        WITH grp AS (
            SELECT {det_list}, COUNT(DISTINCT {qdep}) AS dep_distinct, COUNT(*) AS row_cnt
            FROM {qtbl}
            WHERE {not_null_pred}
            GROUP BY {det_list}
        )
        SELECT
            COUNT(*) AS total_groups,
            COALESCE(SUM(CASE WHEN dep_distinct > 1 THEN 1 ELSE 0 END), 0) AS violation_groups,
            COALESCE(SUM(CASE WHEN dep_distinct > 1 THEN row_cnt ELSE 0 END), 0) AS violation_rows
        FROM grp
        """
        groups, bad_groups, bad_rows = self.engine.conn.execute(sql).fetchone()
        return FunctionalDependencyFinding(
            region_alias=region_alias or table_name,
            determinant_columns=tuple(determinant_cols),
            dependent_column=dependent_col,
            group_count=int(groups),
            violation_groups=int(bad_groups),
            violation_rows=int(bad_rows),
            capability=CapabilityState.VERIFIED,
        )

    def verify_single_key_detailed(
        self,
        table_name: str,
        column_name: str,
        region_alias: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> dict[str, object]:
        if cancellation is not None:
            cancellation.check()
        qtbl = quote_ident(table_name)
        qcol = quote_ident(column_name)
        total, nonnull, distinct = self.engine.conn.execute(
            f"SELECT COUNT(*), COUNT({qcol}), COUNT(DISTINCT {qcol}) FROM {qtbl}"
        ).fetchone()
        total_i, nonnull_i, distinct_i = int(total), int(nonnull), int(distinct)
        is_key = total_i > 0 and nonnull_i == total_i and distinct_i == total_i
        return {
            "region": region_alias or table_name,
            "columns": [column_name],
            "row_count": total_i,
            "nonnull_count": nonnull_i,
            "null_violations": total_i - nonnull_i,
            "distinct_count": distinct_i,
            "duplicate_rows": nonnull_i - distinct_i,
            "is_unique_key": is_key,
            "verified": is_key,
            "null_semantics": "strict_not_null",
            "capability": CapabilityState.VERIFIED.value,
        }

    def verify_composite_key_detailed(
        self,
        table_name: str,
        column_names: list[str],
        region_alias: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> dict[str, object]:
        if cancellation is not None:
            cancellation.check()
        qtbl = quote_ident(table_name)
        qcols = [quote_ident(c) for c in column_names]
        not_null_pred = " AND ".join(f"{qc} IS NOT NULL" for qc in qcols)
        col_list = ", ".join(qcols)
        total, nonnull_rows = self.engine.conn.execute(
            f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {not_null_pred}) FROM {qtbl}"
        ).fetchone()
        distinct_tuples = int(
            self.engine.conn.execute(
                f"SELECT COUNT(*) FROM (SELECT DISTINCT {col_list} FROM {qtbl} WHERE {not_null_pred})"
            ).fetchone()[0]
        )
        total_i, nonnull_i = int(total), int(nonnull_rows)
        is_key = total_i > 0 and nonnull_i == total_i and distinct_tuples == total_i
        return {
            "region": region_alias or table_name,
            "columns": list(column_names),
            "row_count": total_i,
            "nonnull_count": nonnull_i,
            "null_violations": total_i - nonnull_i,
            "distinct_count": distinct_tuples,
            "duplicate_rows": nonnull_i - distinct_tuples,
            "is_unique_key": is_key,
            "verified": is_key,
            "null_semantics": "all_components_not_null",
            "capability": CapabilityState.VERIFIED.value,
        }

    def verify_inclusion_detailed(
        self,
        src_table: str,
        src_cols: list[str] | str,
        tgt_table: str,
        tgt_cols: list[str] | str,
        *,
        src_region_alias: str | None = None,
        tgt_region_alias: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> dict[str, object]:
        """Full-population single or composite FK inclusion verification with target uniqueness & orphan counts."""
        if cancellation is not None:
            cancellation.check()
        s_list = [src_cols] if isinstance(src_cols, str) else list(src_cols)
        t_list = [tgt_cols] if isinstance(tgt_cols, str) else list(tgt_cols)
        if not s_list or len(s_list) != len(t_list):
            raise ValueError("Source and target column tuples must have equal non-zero length")

        qsrc = quote_ident(src_table)
        qtgt = quote_ident(tgt_table)
        qsc = [quote_ident(c) for c in s_list]
        qtc = [quote_ident(c) for c in t_list]

        s_nn = " AND ".join(f"{qc} IS NOT NULL" for qc in qsc)
        t_nn = " AND ".join(f"{qc} IS NOT NULL" for qc in qtc)
        s_sel = ", ".join(f"{qc} AS k{i}" for i, qc in enumerate(qsc))
        t_sel = ", ".join(f"{qc} AS k{i}" for i, qc in enumerate(qtc))
        grp_k = ", ".join(f"k{i}" for i in range(len(s_list)))
        join_on = " AND ".join(f"s.k{i} = t.k{i}" for i in range(len(s_list)))

        src_rows, src_nn_rows = self.engine.conn.execute(
            f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {s_nn}) FROM {qsrc}"
        ).fetchone()
        tgt_rows, tgt_nn_rows = self.engine.conn.execute(
            f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {t_nn}) FROM {qtgt}"
        ).fetchone()
        tgt_dist = int(
            self.engine.conn.execute(
                f"SELECT COUNT(*) FROM (SELECT DISTINCT {', '.join(qtc)} FROM {qtgt} WHERE {t_nn})"
            ).fetchone()[0]
        )
        target_unique = int(tgt_rows) > 0 and int(tgt_nn_rows) == int(tgt_rows) and tgt_dist == int(tgt_rows)

        sql = f"""
        WITH s AS (
            SELECT {s_sel}, COUNT(*) AS s_cnt
            FROM {qsrc}
            WHERE {s_nn}
            GROUP BY {grp_k}
        ),
        t AS (
            SELECT {t_sel}, COUNT(*) AS t_cnt
            FROM {qtgt}
            WHERE {t_nn}
            GROUP BY {grp_k}
        ),
        joined AS (
            SELECT s.s_cnt AS s_cnt, t.k0 AS tk, t.t_cnt AS t_cnt
            FROM s
            LEFT JOIN t ON {join_on}
        )
        SELECT
            COUNT(*) AS src_distinct,
            COUNT(tk) AS matched_distinct,
            COALESCE(SUM(CASE WHEN tk IS NULL THEN s_cnt ELSE 0 END), 0) AS orphan_rows,
            COALESCE(MAX(CASE WHEN tk IS NOT NULL THEN s_cnt ELSE 0 END), 0) AS max_s_mult,
            COALESCE(MAX(CASE WHEN tk IS NOT NULL THEN t_cnt ELSE 0 END), 0) AS max_t_mult
        FROM joined
        """
        src_dist, matched_dist, orphan_rows, max_s_mult, max_t_mult = self.engine.conn.execute(sql).fetchone()
        src_rows_i = int(src_rows)
        src_nn_i = int(src_nn_rows)
        src_dist_i = int(src_dist)
        matched_dist_i = int(matched_dist)
        orphan_rows_i = int(orphan_rows)
        orphan_dist_i = src_dist_i - matched_dist_i
        max_t_i = int(max_t_mult)
        max_s_i = int(max_s_mult)

        if src_dist_i == 0:
            ratio_dist = None
            ratio_rows = None
            multiplicity = "unavailable"
        else:
            ratio_dist = round(matched_dist_i / src_dist_i, 8)
            ratio_rows = round((src_nn_i - orphan_rows_i) / src_nn_i, 8) if src_nn_i else None
            if matched_dist_i == 0:
                multiplicity = "unmatched"
            else:
                src_many = max_s_i > 1
                tgt_many = max_t_i > 1
                multiplicity = (
                    "many_to_many" if src_many and tgt_many
                    else "many_to_one" if src_many
                    else "one_to_many" if tgt_many
                    else "one_to_one"
                )
        join_expansion_risk = "high" if max_t_i > 1 else ("unmatched" if matched_dist_i == 0 else "none")
        valid_fk = bool(
            orphan_rows_i == 0
            and target_unique
            and matched_dist_i > 0
            and src_rows_i > 0
        )
        return {
            "source_region": src_region_alias or src_table,
            "source_columns": s_list,
            "target_region": tgt_region_alias or tgt_table,
            "target_columns": t_list,
            "source_rows": src_rows_i,
            "source_nonnull_rows": src_nn_i,
            "source_null_rows": src_rows_i - src_nn_i,
            "source_distinct": src_dist_i,
            "matched_distinct": matched_dist_i,
            "orphan_distinct": orphan_dist_i,
            "orphan_rows": orphan_rows_i,
            "referential_coverage_distinct": ratio_dist,
            "referential_coverage_rows": ratio_rows,
            "multiplicity": multiplicity,
            "max_target_multiplicity": max_t_i,
            "join_expansion_risk": join_expansion_risk,
            "target_is_unique": target_unique,
            "valid_fk_candidate": valid_fk,
            "business_approved": False,
            "null_semantics": "match_simple_ignore_null_fk",
            "capability": CapabilityState.VERIFIED.value,
        }

    def verify_functional_dependency_detailed(
        self,
        table_name: str,
        determinant_cols: list[str],
        dependent_col: str,
        region_alias: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> dict[str, object]:
        if cancellation is not None:
            cancellation.check()
        qtbl = quote_ident(table_name)
        qdets = [quote_ident(c) for c in determinant_cols]
        qdep = quote_ident(dependent_col)
        det_nn = " AND ".join(f"{qc} IS NOT NULL" for qc in qdets)
        not_null_pred = f"{det_nn} AND {qdep} IS NOT NULL"
        det_list = ", ".join(qdets)
        total_rows, eval_rows, det_nn_rows, dep_nn_rows = self.engine.conn.execute(
            f"SELECT COUNT(*), "
            f"COUNT(*) FILTER (WHERE {not_null_pred}), "
            f"COUNT(*) FILTER (WHERE {det_nn}), "
            f"COUNT(*) FILTER (WHERE {qdep} IS NOT NULL) "
            f"FROM {qtbl}"
        ).fetchone()
        sql = f"""
        WITH grp AS (
            SELECT {det_list}, COUNT(DISTINCT {qdep}) AS dep_distinct, COUNT(*) AS row_cnt
            FROM {qtbl}
            WHERE {not_null_pred}
            GROUP BY {det_list}
        )
        SELECT
            COUNT(*) AS total_groups,
            COALESCE(SUM(CASE WHEN dep_distinct > 1 THEN 1 ELSE 0 END), 0) AS violation_groups,
            COALESCE(SUM(CASE WHEN dep_distinct > 1 THEN row_cnt ELSE 0 END), 0) AS violation_rows
        FROM grp
        """
        groups, bad_groups, bad_rows = self.engine.conn.execute(sql).fetchone()
        groups_i, bad_g_i, bad_r_i = int(groups), int(bad_groups), int(bad_rows)
        return {
            "region": region_alias or table_name,
            "determinant": list(determinant_cols),
            "dependent": dependent_col,
            "total_rows": int(total_rows),
            "evaluated_rows": int(eval_rows),
            "null_determinant_rows": int(total_rows) - int(det_nn_rows),
            "null_dependent_rows": int(total_rows) - int(dep_nn_rows),
            "group_count": groups_i,
            "violation_groups": bad_g_i,
            "violation_rows": bad_r_i,
            "holds_exact": groups_i >= 1 and bad_g_i == 0,
            "null_semantics": "complete_nonnull_pairs",
            "capability": CapabilityState.VERIFIED.value,
        }
