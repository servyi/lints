//! `dependson`: a site that depends on an exact dependency pin says so,
//! and the lint holds the manifest to it.
//!
//! `#[servyi::dependson(name = "spec")]` on an item names a dependency — by its
//! package name, or by any part of its source URL — and the exact pin
//! the code there depends on: the `rev` (or `tag`/`branch`) of a git
//! dependency, or the `version` of a registry one. The lint checks that
//! every tag is matched exactly in the crate's manifest: a dependency
//! upgraded to a different pin fails the build until the code that
//! depends on the old one is revisited.
//!
//! A tag requires a comment directly above it, saying what the code
//! depends on and why — the failure an upgrade would cause must be
//! readable where the tag sits. Comment scanning uses `rustc_lexer`, so
//! strings and nested comments cannot fake a comment.

#![feature(rustc_private)]
#![allow(internal_features)]
extern crate rustc_ast;
// The test harness must link rustc_driver first or the rustc_private
// rlibs do not resolve; nothing in this crate names it.
#[cfg(test)]
#[allow(unused_extern_crates)]
extern crate rustc_driver;
extern crate rustc_errors;
extern crate rustc_hir;
extern crate rustc_lexer;
extern crate rustc_lint;
extern crate rustc_span;

use std::path::PathBuf;

use rustc_ast::{LitKind, MetaItem};
use rustc_errors::DiagDecorator;
use rustc_hir as hir;
use rustc_lint::{LateContext, LateLintPass, LintContext, declare_lint, impl_lint_pass};
use rustc_span::Span;

declare_lint! {
    /// `#[servyi::dependson(name = "spec")]` on an item declares that the code
    /// there depends on the dependency `name` being pinned to exactly
    /// `spec` — a git dependency's `rev`/`tag`/`branch`, or a registry
    /// dependency's `version`. The lint holds the manifest to the tag:
    /// an upgraded dependency fails the build until every tag naming it
    /// is revisited. The tag requires a comment directly above it
    /// explaining what the code depends on and why.
    pub DEPENDSON,
    Warn,
    "a #[servyi::dependson] tag must be matched exactly in the manifest and carry a comment above it"
}

pub fn register(store: &mut rustc_lint::LintStore) {
    store.register_lints(&[DEPENDSON]);
    store.register_late_lint_pass(Box::new(|_| Box::new(Pass)));
}

pub struct Pass;

impl_lint_pass!(Pass => [DEPENDSON]);

/// What a tag without a comment says.
const NOTE_NO_COMMENT: &str = "say what the code here depends on and why: \
     the failure an upgrade of the dependency would cause must be readable \
     where the tag sits. The comment sits in the contiguous block of `//` \
     or `/* */` lines above the tag.";
/// What a malformed tag says.
const NOTE_TAG_SHAPE: &str = "write `#[servyi::dependson(kettevm = \"c856ff7\")]`: \
     the name of the dependency, then the exact rev (or version) the code \
     depends on, as a string.";
/// What an unmatched name says.
const NOTE_NO_MATCH: &str = "the name must match a dependency of the \
     manifest — its package name (`vm`), or any part of its source URL \
     (`kettevm` matches github.com/TriedAngle/KetteVM).";
/// What a dependency without a pin says.
const NOTE_UNPINNED: &str = "a dependson tag needs a rev, tag, branch, or \
     version to hold; a dependency pinned by path alone has none.";
/// What an upgraded pin says.
const NOTE_UPGRADED: &str = "upgrading the dependency means revisiting \
     the code here and the comment above the tag: the tag exists so that \
     this change cannot happen silently. Align them — the new pin in the \
     manifest and the tag here, with the comment re-read — or drop what \
     the code depended on.";
/// What an unreadable manifest says.
const NOTE_NO_MANIFEST: &str = "the tag is checked against the crate's \
     Cargo.toml (CARGO_MANIFEST_DIR), or the one \
     SERVYI_DEPENDSON_MANIFEST names; without a manifest the pin cannot \
     be verified.";

impl<'tcx> LateLintPass<'tcx> for Pass {
    fn check_item(&mut self, cx: &LateContext<'tcx>, item: &'tcx hir::Item<'tcx>) {
        if !servyi_lint_core::is_active(cx, DEPENDSON) {
            return;
        }
        for attr in cx.tcx.hir_attrs(item.hir_id()) {
            if !attr.path_matches(&[
                rustc_span::Symbol::intern("servyi"),
                rustc_span::Symbol::intern("dependson"),
            ]) {
                continue;
            }
            if !has_comment_above(cx, attr.span()) {
                deny(
                    cx,
                    attr.span(),
                    "a servyi::dependson tag requires a comment directly above it",
                    NOTE_NO_COMMENT,
                );
            }
            match attr.meta_item_list() {
                None => deny(
                    cx,
                    attr.span(),
                    "a servyi::dependson tag is a list of name = \"spec\" pairs",
                    NOTE_TAG_SHAPE,
                ),
                Some(list) => {
                    for inner in list {
                        let Some(pair) = inner.meta_item() else {
                            deny(
                                cx,
                                attr.span(),
                                "a servyi::dependson tag is a list of name = \"spec\" pairs",
                                NOTE_TAG_SHAPE,
                            );
                            continue;
                        };
                        check_pair(cx, attr.span(), pair);
                    }
                }
            }
        }
    }
}

/// Check one `name = "spec"` pair of a tag.
fn check_pair(cx: &LateContext<'_>, tag: Span, pair: &MetaItem) {
    let Some(name) = path_name(pair) else {
        deny(
            cx,
            tag,
            "a servyi::dependson entry must be a plain name",
            NOTE_TAG_SHAPE,
        );
        return;
    };
    let Some(literal) = pair.name_value_literal() else {
        deny(
            cx,
            tag,
            "a servyi::dependson entry must name the pin as a string",
            NOTE_TAG_SHAPE,
        );
        return;
    };
    let LitKind::Str(spec, _) = literal.kind else {
        deny(
            cx,
            tag,
            "a servyi::dependson entry must name the pin as a string",
            NOTE_TAG_SHAPE,
        );
        return;
    };
    let deps = match dependencies() {
        Ok(deps) => deps,
        Err(failure) => {
            deny(
                cx,
                tag,
                &format!("the manifest cannot be read for dependson: {failure}"),
                NOTE_NO_MANIFEST,
            );
            return;
        }
    };
    let name = name.as_str();
    let spec = spec.as_str();
    let matched: Vec<&Dependency> = deps.iter().filter(|dep| dep.matches(name)).collect();
    if matched.is_empty() {
        deny(
            cx,
            tag,
            &format!("no dependency matches `{name}`"),
            NOTE_NO_MATCH,
        );
        return;
    }
    for dep in &matched {
        match &dep.pin {
            None => {
                deny(
                    cx,
                    tag,
                    &format!(
                        "`{name}` is matched by `{}`, which carries no pin to hold",
                        dep.name
                    ),
                    NOTE_UNPINNED,
                );
            }
            Some(pin) if pin != spec => {
                deny(
                    cx,
                    tag,
                    &format!(
                        "`{name}` is `{pin}` in the manifest; this code depends on exactly `{spec}`"
                    ),
                    NOTE_UPGRADED,
                );
            }
            Some(_) => {}
        }
    }
}

/// The single segment of a meta item's path, as written.
fn path_name(meta: &MetaItem) -> Option<rustc_span::Symbol> {
    let segment = meta.path.segments.last()?;
    (meta.path.segments.len() == 1).then_some(segment.ident.name)
}

/// One dependency of the manifest, as the lint needs it.
struct Dependency {
    /// The package name as it sits in the manifest.
    name: String,
    /// Its git source, when it has one.
    git: Option<String>,
    /// What holds it: `rev`, `tag`, or `branch` for a git dependency;
    /// the `version` for a registry one. `None` when nothing holds it.
    pin: Option<String>,
}

impl Dependency {
    /// Whether `key` names this dependency: its package name, or any
    /// part of its source URL.
    fn matches(&self, key: &str) -> bool {
        if self.name == key {
            return true;
        }
        self.git
            .as_deref()
            .map(|url| url.to_lowercase().contains(&key.to_lowercase()))
            .unwrap_or(false)
    }
}

/// The manifest the tags of this compilation are checked against: the
/// one `SERVYI_DEPENDSON_MANIFEST` names, else the crate's own
/// `Cargo.toml`.
fn manifest_path() -> Option<PathBuf> {
    if let Some(named) = std::env::var_os("SERVYI_DEPENDSON_MANIFEST") {
        return Some(PathBuf::from(named));
    }
    let dir = std::env::var_os("CARGO_MANIFEST_DIR")?;
    Some(PathBuf::from(dir).join("Cargo.toml"))
}

/// The dependency tables of the manifest.
const DEPENDENCY_TABLES: &[&str] = &["dependencies", "dev-dependencies", "build-dependencies"];
/// The fields that can hold a dependency to a pin, in the order they are
/// looked for.
const PIN_FIELDS: &[&str] = &["rev", "tag", "branch", "version"];

/// Every dependency the manifest names.
fn dependencies() -> Result<Vec<Dependency>, String> {
    let path = manifest_path().ok_or("no manifest is named and CARGO_MANIFEST_DIR is unset")?;
    let text = std::fs::read_to_string(&path).map_err(|e| e.to_string())?;
    let manifest: toml::Table = text.parse().map_err(|e: toml::de::Error| e.to_string())?;
    let mut deps = Vec::new();
    for table in DEPENDENCY_TABLES {
        let Some(entries) = manifest.get(*table).and_then(|value| value.as_table()) else {
            continue;
        };
        for (name, value) in entries {
            match value {
                toml::Value::String(version) => deps.push(Dependency {
                    name: name.clone(),
                    git: None,
                    pin: Some(version.clone()),
                }),
                toml::Value::Table(fields) => {
                    let git = fields
                        .get("git")
                        .and_then(|value| value.as_str())
                        .map(str::to_string);
                    let pin = PIN_FIELDS.iter().find_map(|field| {
                        fields
                            .get(*field)
                            .and_then(|value| value.as_str())
                            .map(str::to_string)
                    });
                    deps.push(Dependency {
                        name: name.clone(),
                        git,
                        pin,
                    });
                }
                _ => {}
            }
        }
    }
    Ok(deps)
}

/// True when a comment with content sits in the contiguous block
/// directly above `span` (attribute chains between it and the span are
/// skipped). Comment extraction uses `rustc_lexer` — the compiler's own
/// lexer — so strings, chars, and nested comments cannot produce false
/// positives.
fn has_comment_above(cx: &LateContext<'_>, span: Span) -> bool {
    let sm = cx.tcx.sess.source_map();
    let Ok(prefix) = sm.span_to_prev_source(span) else {
        return false;
    };
    // Only tokens on EARLIER LINES count: when the span starts mid-line,
    // the tokens of its own line would break the backward walk before it
    // can reach the comment block above. The cut comes from the source
    // map's own positions — the bytes of the span's own line before the
    // span are excluded.
    let same_line_before_span = sm
        .lookup_line(span.lo())
        .ok()
        .and_then(|sl| {
            let line_start = sl.sf.line_bounds(sl.line).start;
            (span.lo() >= line_start).then(|| (span.lo() - line_start).0 as usize)
        })
        .unwrap_or(0);
    let cut = prefix.len().saturating_sub(same_line_before_span);
    let mut tokens: Vec<(std::ops::Range<usize>, rustc_lexer::TokenKind)> = Vec::new();
    let mut pos = 0usize;
    for t in rustc_lexer::tokenize(&prefix, rustc_lexer::FrontmatterAllowed::No) {
        let start = pos;
        pos += t.len as usize;
        if pos <= cut {
            tokens.push((start..pos, t.kind));
        }
    }
    let mut seen_comment = false;
    let mut iter = tokens.into_iter().rev().peekable();
    while let Some((range, kind)) = iter.next() {
        match kind {
            rustc_lexer::TokenKind::Whitespace => continue,
            rustc_lexer::TokenKind::LineComment { doc_style: _ }
            | rustc_lexer::TokenKind::BlockComment {
                doc_style: _,
                terminated: _,
            } => {
                seen_comment |= prefix[range]
                    .chars()
                    .any(|c| !c.is_whitespace() && c != '/');
            }
            // An attribute chain between the comment and the span is
            // fine: skip backwards through the balanced brackets.
            rustc_lexer::TokenKind::CloseBracket => {
                let mut depth = 1usize;
                for (r2, k2) in iter.by_ref() {
                    match k2 {
                        rustc_lexer::TokenKind::CloseBracket => depth += 1,
                        rustc_lexer::TokenKind::OpenBracket => {
                            depth -= 1;
                            if depth == 0 {
                                // also skip the `#` (and `!`) of the attribute
                                while let Some((_, k3)) = iter.peek() {
                                    match k3 {
                                        rustc_lexer::TokenKind::Pound
                                        | rustc_lexer::TokenKind::Bang
                                        | rustc_lexer::TokenKind::Whitespace => {
                                            let _ = r2;
                                            let _ = iter.next();
                                        }
                                        _ => break,
                                    }
                                }
                                break;
                            }
                        }
                        _ => {}
                    }
                }
            }
            _ => break,
        }
    }
    seen_comment
}

/// Deny at `span`, the message on the tag and the note spelled out.
fn deny(cx: &LateContext<'_>, span: Span, message: &str, note: &str) {
    cx.opt_span_lint(
        DEPENDSON,
        Some(span),
        DiagDecorator(move |diag| {
            let _ = diag.span_label(span, message.to_string());
            let _ = diag.note(note.to_string());
        }),
    );
}
