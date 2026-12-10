// Copyright 2026 ExtendDB contributors
// SPDX-License-Identifier: Apache-2.0

//! Rules on the document paths of a request that concern key attributes. Amazon
//! `DynamoDB` applies them once the table is known, after each expression's own
//! checks and before anything is evaluated:
//!
//! - a path that dereferences a table or index key attribute (`pk.y`, `c[0]`),
//!   in any expression of the request, is refused: key attributes are scalars;
//! - a Query `FilterExpression` may not name a key attribute of the table or
//!   index being queried; those belong in the `KeyConditionExpression`.

use std::collections::HashSet;

use super::ast::{Expr, PathElement, UpdateAction};
use super::resolver::ExpressionMaps;
use crate::types::{KeySchemaElement, KeyType, TableKeyInfo};

/// The service's refusal of a path into a key attribute, before the attribute
/// is named (`…: Key: pk`, `…: IndexKey: c`).
pub const SCALAR_KEY_REFUSAL: &str =
    "Key attributes must be scalars; list random access '[]' and map lookup '.' are not allowed";

/// The service's refusal of a Query filter on a key attribute of the queried
/// schema, before the attribute is named.
pub const FILTER_KEY_REFUSAL: &str =
    "Filter Expression can only contain non-primary key attributes: Primary key attribute";

/// A table's key attributes, in the order the service names the first one a
/// request breaks the scalar rule on: the table's own keys, then the local
/// secondary indexes' keys, then the global secondary indexes', each schema
/// hash before range. An attribute that keys several schemas has its first
/// place only.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct KeyAttributes {
    table: Vec<String>,
    index: Vec<String>,
}

impl KeyAttributes {
    /// The key attributes of `info`'s base table and of all its secondary
    /// indexes, whichever schema `info` is resolved for.
    #[must_use]
    pub fn of(info: &TableKeyInfo) -> Self {
        let base = if info.base_key_schema.is_empty() {
            &info.key_schema
        } else {
            &info.base_key_schema
        };
        let table = hash_then_range(base).map(str::to_owned).collect::<Vec<_>>();
        let mut index: Vec<String> = Vec::new();
        for idx in info
            .local_secondary_indexes
            .iter()
            .chain(&info.global_secondary_indexes)
        {
            for name in hash_then_range(&idx.key_schema) {
                if !table.iter().any(|k| k == name) && !index.iter().any(|k| k == name) {
                    index.push(name.to_owned());
                }
            }
        }
        Self { table, index }
    }

    /// Whether `name` is a key attribute of the base table.
    #[must_use]
    pub fn is_table_key(&self, name: &str) -> bool {
        self.table.iter().any(|k| k == name)
    }

    /// The service's refusal when one of `paths` dereferences a key attribute,
    /// naming the first such attribute in this order (`…: Key: pk`, or
    /// `…: IndexKey: c` for a key of a secondary index only); `None` when
    /// every path into a key attribute is the attribute itself.
    #[must_use]
    pub fn scalar_fault<'a>(
        &self,
        paths: impl IntoIterator<Item = &'a [PathElement]>,
        maps: &ExpressionMaps,
    ) -> Option<String> {
        let dereferenced: HashSet<String> = paths
            .into_iter()
            .filter(|p| p.len() > 1)
            .filter_map(|p| top_name(p, maps))
            .collect();
        if dereferenced.is_empty() {
            return None;
        }
        if let Some(k) = self.table.iter().find(|k| dereferenced.contains(*k)) {
            return Some(format!("{SCALAR_KEY_REFUSAL}: Key: {k}"));
        }
        self.index
            .iter()
            .find(|k| dereferenced.contains(*k))
            .map(|k| format!("{SCALAR_KEY_REFUSAL}: IndexKey: {k}"))
    }
}

/// The service's refusal of a Query `FilterExpression` that names a key
/// attribute of `key_schema`, the schema being queried (the table's, or the
/// index's on an index query), naming its first such attribute, hash before
/// range; `None` when the filter names none of them.
#[must_use]
pub fn filter_key_fault(
    filter: &Expr,
    key_schema: &[KeySchemaElement],
    maps: &ExpressionMaps,
) -> Option<String> {
    let mut paths = Vec::new();
    expr_paths(filter, &mut paths);
    let named: HashSet<String> = paths.iter().filter_map(|p| top_name(p, maps)).collect();
    hash_then_range(key_schema)
        .find(|k| named.contains(*k))
        .map(|k| format!("{FILTER_KEY_REFUSAL}: {k}"))
}

/// Push every document path of a condition, filter or update operand.
pub fn expr_paths<'a>(expr: &'a Expr, out: &mut Vec<&'a [PathElement]>) {
    match expr {
        Expr::Path(p) => out.push(p),
        Expr::Placeholder(_) => {}
        Expr::Compare { left, right, .. }
        | Expr::Arithmetic { left, right, .. }
        | Expr::And(left, right)
        | Expr::Or(left, right) => {
            expr_paths(left, out);
            expr_paths(right, out);
        }
        Expr::Not(inner) => expr_paths(inner, out),
        Expr::Function { args, .. } => args.iter().for_each(|a| expr_paths(a, out)),
        Expr::Between { operand, low, high } => {
            for e in [operand, low, high] {
                expr_paths(e, out);
            }
        }
        Expr::In { operand, list } => {
            expr_paths(operand, out);
            for a in list {
                expr_paths(a, out);
            }
        }
    }
}

/// Push the paths of an update expression the scalar rule covers: every
/// operand, and every target except one into a table key, which the service
/// refuses as an update of a key attribute (`SET pk.y = :v`).
pub fn update_paths<'a>(
    actions: &'a [UpdateAction],
    keys: &KeyAttributes,
    maps: &ExpressionMaps,
    out: &mut Vec<&'a [PathElement]>,
) {
    for action in actions {
        let (target, value) = match action {
            UpdateAction::Set { path, value }
            | UpdateAction::Add { path, value }
            | UpdateAction::Delete { path, value } => (path, Some(value)),
            UpdateAction::Remove { path } => (path, None),
        };
        if !top_name(target, maps).is_some_and(|n| keys.is_table_key(&n)) {
            out.push(target);
        }
        if let Some(v) = value {
            expr_paths(v, out);
        }
    }
}

/// The attribute a path starts at, with a `#name` resolved; `None` when it
/// does not start at an attribute or names an undefined `#name` (refused
/// earlier).
fn top_name(path: &[PathElement], maps: &ExpressionMaps) -> Option<String> {
    match path.first()? {
        PathElement::Attribute(a) => match a.strip_prefix('#') {
            Some(n) => maps.names.get(n).cloned(),
            None => Some(a.clone()),
        },
        PathElement::Index(_) => None,
    }
}

/// A schema's attribute names, hash elements before range elements.
fn hash_then_range(schema: &[KeySchemaElement]) -> impl Iterator<Item = &str> {
    let of = |t: KeyType| {
        schema
            .iter()
            .filter(move |e| e.key_type == t)
            .map(|e| e.attribute_name.as_str())
    };
    of(KeyType::Hash).chain(of(KeyType::Range))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::expression::{parse_condition, parse_projection, parse_update, tokenize};
    use crate::types::{IndexInfo, IndexType};
    use std::collections::HashMap;

    fn el(name: &str, key_type: KeyType) -> KeySchemaElement {
        KeySchemaElement {
            attribute_name: name.to_owned(),
            key_type,
        }
    }

    fn index(name: &str, index_type: IndexType, keys: Vec<KeySchemaElement>) -> IndexInfo {
        IndexInfo {
            index_name: name.to_owned(),
            index_id: name.to_owned(),
            index_type,
            key_schema: keys,
            projection: crate::types::Projection {
                projection_type: crate::types::ProjectionType::All,
                non_key_attributes: None,
            },
        }
    }

    /// `pk` S + `sk` N; LSI `lsi_c` (`pk`, `c`); GSI `gsi_b` (`b`, `g`) and
    /// GSI `gsi_k` (`k`).
    fn info() -> TableKeyInfo {
        let base = vec![el("pk", KeyType::Hash), el("sk", KeyType::Range)];
        TableKeyInfo {
            key_schema: base.clone(),
            base_key_schema: base,
            local_secondary_indexes: vec![index(
                "lsi_c",
                IndexType::Lsi,
                vec![el("pk", KeyType::Hash), el("c", KeyType::Range)],
            )],
            global_secondary_indexes: vec![
                index(
                    "gsi_b",
                    IndexType::Gsi,
                    vec![el("g", KeyType::Range), el("b", KeyType::Hash)],
                ),
                index("gsi_k", IndexType::Gsi, vec![el("k", KeyType::Hash)]),
            ],
            ..TableKeyInfo::default()
        }
    }

    fn maps() -> ExpressionMaps {
        ExpressionMaps::new(
            HashMap::from([
                ("k".to_owned(), "pk".to_owned()),
                ("d".to_owned(), "pk.y".to_owned()),
            ]),
            HashMap::new(),
        )
    }

    fn cond(s: &str) -> Expr {
        parse_condition(&tokenize(s).unwrap()).unwrap()
    }

    fn filter_fault(s: &str) -> Option<String> {
        let e = cond(s);
        let mut paths = Vec::new();
        expr_paths(&e, &mut paths);
        KeyAttributes::of(&info()).scalar_fault(paths, &maps())
    }

    fn named(fault: Option<String>) -> Option<String> {
        fault.map(|m| {
            m.rsplit(": ")
                .take(2)
                .collect::<Vec<_>>()
                .into_iter()
                .rev()
                .collect::<Vec<_>>()
                .join(": ")
        })
    }

    #[test]
    fn key_attributes_are_in_naming_order() {
        let keys = KeyAttributes::of(&info());
        assert_eq!(keys.table, ["pk", "sk"]);
        assert_eq!(keys.index, ["c", "b", "g", "k"]);
    }

    #[test]
    fn a_path_into_a_key_attribute_is_refused() {
        for (f, want) in [
            ("pk.y <> :v", "Key: pk"),
            ("attribute_exists(sk[1])", "Key: sk"),
            ("c[0] <> :v", "IndexKey: c"),
            ("size(g.y) > :n", "IndexKey: g"),
            ("#k.y <> :v", "Key: pk"),
            ("x = :v OR NOT contains(b.y, :v)", "IndexKey: b"),
            ("k[2] IN (:v, :w)", "IndexKey: k"),
        ] {
            assert_eq!(named(filter_fault(f)).as_deref(), Some(want), "{f}");
        }
        let full = filter_fault("pk.y <> :v").unwrap();
        assert_eq!(
            full,
            "Key attributes must be scalars; list random access '[]' and map lookup '.' are not allowed: Key: pk"
        );
    }

    #[test]
    fn the_key_itself_and_other_attributes_are_not_refused() {
        for f in [
            "pk <> :v",
            "size(c) > :n",
            "x.pk.y <> :v",
            "#d <> :v",
            "x[0].b <> :v",
        ] {
            assert_eq!(filter_fault(f), None, "{f}");
        }
    }

    #[test]
    fn the_first_key_in_naming_order_is_named() {
        for (f, want) in [
            ("c[0] <> :v AND pk.y <> :v", "Key: pk"),
            ("sk.y <> :v AND pk.y <> :v", "Key: pk"),
            ("g.y <> :v AND c[0] <> :v", "IndexKey: c"),
            ("g.y <> :v AND b.y <> :v", "IndexKey: b"),
            ("k.y <> :v AND g.y <> :v", "IndexKey: g"),
        ] {
            assert_eq!(named(filter_fault(f)).as_deref(), Some(want), "{f}");
        }
    }

    #[test]
    fn paths_of_all_expressions_count_together() {
        let proj = parse_projection(&tokenize("c[0], x").unwrap()).unwrap();
        let f = cond("pk.y <> :v");
        let mut paths: Vec<&[PathElement]> = proj.iter().map(Vec::as_slice).collect();
        expr_paths(&f, &mut paths);
        assert_eq!(
            named(KeyAttributes::of(&info()).scalar_fault(paths, &maps())).as_deref(),
            Some("Key: pk")
        );
    }

    #[test]
    fn update_targets_into_table_keys_are_left_to_the_key_update_check() {
        let keys = KeyAttributes::of(&info());
        let fault = |u: &str| {
            let actions = parse_update(&tokenize(u).unwrap()).unwrap();
            let mut paths = Vec::new();
            update_paths(&actions, &keys, &maps(), &mut paths);
            named(keys.scalar_fault(paths, &maps()))
        };
        assert_eq!(fault("SET pk.y = :v"), None);
        assert_eq!(fault("SET #k.y = :v"), None);
        assert_eq!(fault("SET c.y = :v").as_deref(), Some("IndexKey: c"));
        assert_eq!(fault("REMOVE g[0]").as_deref(), Some("IndexKey: g"));
        assert_eq!(fault("ADD b.y :n").as_deref(), Some("IndexKey: b"));
        assert_eq!(
            fault("SET x = if_not_exists(sk.y, :v)").as_deref(),
            Some("Key: sk")
        );
        assert_eq!(
            fault("SET x = list_append(c.y, :l)").as_deref(),
            Some("IndexKey: c")
        );
        assert_eq!(fault("SET x = :v, y = x.z REMOVE w[1]"), None);
    }

    #[test]
    fn a_query_filter_on_a_queried_key_is_refused_hash_first() {
        let base = info().key_schema;
        let gsi = info().global_secondary_indexes[0].key_schema.clone();
        let fault =
            |s: &str, schema: &[KeySchemaElement]| filter_key_fault(&cond(s), schema, &maps());
        assert_eq!(
            fault("pk <> :v", &base).as_deref(),
            Some(
                "Filter Expression can only contain non-primary key attributes: Primary key attribute: pk"
            )
        );
        assert_eq!(
            named(fault("x = :v OR NOT attribute_exists(sk)", &base)).as_deref(),
            Some("Primary key attribute: sk")
        );
        assert_eq!(
            named(fault("sk > :n AND #k <> :v", &base)).as_deref(),
            Some("Primary key attribute: pk")
        );
        assert_eq!(
            named(fault("g <> :v AND b <> :v", &gsi)).as_deref(),
            Some("Primary key attribute: b")
        );
        assert_eq!(fault("pk <> :v AND sk > :n", &gsi), None);
        assert_eq!(fault("c <> :v AND x = :v", &base), None);
    }
}
