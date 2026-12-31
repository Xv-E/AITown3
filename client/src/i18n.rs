//! Showing the game in another language.
//!
//! The code builds its text in English as it always did; [`localize_texts`] translates every
//! `Text`, `TextSpan` and `Text2d` just before it is laid out, so no call site has to change.
//! A translation table maps English text to the translation. Keys can have holes, written
//! `{}` ("Trade with {}"); a hole is filled with what stood there, itself looked up in the
//! table, so names and item words listed there show translated wherever they appear. The
//! translation may number its holes (`{1}`, `{0}`) to put them in another order.
//!
//! Tables: `lang/<code>.json` is built into the client; the server adds its own (its
//! messages, the content packs, the loaded world's names and descriptions) when it connects.
//! Text marked [`Verbatim`] (what people say) is never touched.

use std::collections::HashMap;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{LazyLock, RwLock};

use bevy::prelude::*;
use regex::{Regex, RegexSet};

/// Built-in tables, by language code.
const BUILT_IN: &[(&str, &str)] = &[("zh", include_str!("../lang/zh.json"))];

/// Languages the player can pick, in the order Settings lists them.
pub const LANGUAGES: &[(&str, &str)] = &[("en", "English"), ("zh", "中文")];

/// The running number that tells several of one thing apart ("Cash_2", "Bowl1"): an id, not a
/// name. A capital letter starts it, so "F5", "x3" and "Day 1" are not taken for one.
static NUMBERED: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\b([A-Z][A-Za-z_]*[a-z])_?\d+\b").unwrap());

/// `text` with the things in it called by name only: "Give Cash_2 to Bo" -> "Give Cash to Bo".
/// The whole id is in small print in a thing's details (shown as [`Verbatim`]).
pub fn without_ids(text: &str) -> std::borrow::Cow<'_, str> {
    NUMBERED.replace_all(text, "$1")
}

/// Text that is shown as it is, never translated (speech, chat, ids).
#[derive(Component, Default)]
pub struct Verbatim;

struct Template {
    holes: Regex,
    /// Letters and marks outside the holes, then the number of holes: the more, the more
    /// specific the template ("{} will {} {} for {}" over "{} will {} for {}").
    weight: (usize, usize),
    out: String,
}

#[derive(Default)]
struct State {
    lang: String,
    /// English -> translation, built-in entries first, then the server's.
    exact: HashMap<String, String>,
    templates: Vec<Template>,
    matcher: Option<RegexSet>,
    server: HashMap<String, String>,
    cache: HashMap<String, String>,
}

static STATE: LazyLock<RwLock<State>> = LazyLock::new(|| {
    let mut state = State { lang: "en".into(), ..default() };
    state.rebuild();
    RwLock::new(state)
});

/// Bumped whenever what [`tr`] gives changes (language switched, server table arrived).
static GENERATION: AtomicU32 = AtomicU32::new(1);

impl State {
    fn rebuild(&mut self) {
        self.exact.clear();
        self.templates.clear();
        self.cache.clear();
        self.matcher = None;
        if self.lang == "en" {
            return;
        }
        let mut entries: Vec<(String, String)> = Vec::new();
        if let Some((_, raw)) = BUILT_IN.iter().find(|(code, _)| *code == self.lang) {
            if let Ok(map) = serde_json::from_str::<HashMap<String, serde_json::Value>>(raw) {
                for (k, v) in map {
                    if let (false, Some(v)) = (k.starts_with('_'), v.as_str()) {
                        entries.push((k, v.to_string()));
                    }
                }
            }
        }
        entries.extend(self.server.iter().map(|(k, v)| (k.clone(), v.clone())));
        let mut patterns = Vec::new();
        for (key, out) in entries {
            if !key.contains("{}") {
                self.exact.insert(key, out);
                continue;
            }
            let parts: Vec<&str> = key.split("{}").collect();
            let body: Vec<String> = parts.iter().map(|p| regex::escape(p)).collect();
            let pattern = format!("(?s)^{}$", body.join("(.*?)"));
            let Ok(holes) = Regex::new(&pattern) else { continue };
            let letters = parts.iter().map(|p| p.chars().filter(|c| !c.is_whitespace()).count()).sum();
            let weight = (letters, parts.len() - 1);
            patterns.push(pattern);
            self.templates.push(Template { holes, weight, out });
        }
        self.matcher = RegexSet::new(&patterns).ok();
    }

    fn translate(&mut self, text: &str) -> String {
        let text = &*without_ids(text);
        if self.lang == "en" || text.trim().is_empty() {
            return text.to_string();
        }
        if let Some(hit) = self.cache.get(text) {
            return hit.clone();
        }
        let out = self.whole(text).unwrap_or_else(|| {
            if text.contains('\n') {
                text.split('\n').map(|line| self.whole(line).unwrap_or_else(|| line.to_string())).collect::<Vec<_>>().join("\n")
            } else {
                text.to_string()
            }
        });
        if self.cache.len() > 20_000 {
            self.cache.clear();
        }
        self.cache.insert(text.to_string(), out.clone());
        out
    }

    /// The whole of `text` as one entry or one template; None if nothing fits.
    fn whole(&self, text: &str) -> Option<String> {
        if let Some(hit) = self.word(text) {
            return Some(hit);
        }
        let matcher = self.matcher.as_ref()?;
        let best = matcher.matches(text).into_iter().max_by_key(|&i| self.templates[i].weight)?;
        let template = &self.templates[best];
        let caps = template.holes.captures(text)?;
        let fills: Vec<String> = (1..caps.len())
            .map(|i| {
                let hole = caps.get(i).map_or("", |m| m.as_str());
                self.hole(hole)
            })
            .collect();
        Some(fill(&template.out, &fills))
    }

    /// What fills a hole: a listed word or phrase; two pieces run together ("Dawn  (paused)",
    /// when two holes sit side by side) each on its own.
    fn hole(&self, text: &str) -> String {
        if let Some(hit) = self.word(text) {
            return hit;
        }
        if text.trim().contains("  ") {
            return text.split("  ").map(|p| self.word(p).unwrap_or_else(|| p.to_string())).collect::<Vec<_>>().join("  ");
        }
        text.to_string()
    }

    /// One name or phrase: as listed, or a listed name with a running number ("Stew3"),
    /// or a list of them ("Bread, Stew"). Surrounding spaces are kept.
    fn word(&self, text: &str) -> Option<String> {
        if let Some(hit) = self.exact.get(text) {
            return Some(hit.clone());
        }
        let inner = text.trim();
        if inner.is_empty() {
            return None;
        }
        if inner.len() != text.len() {
            let start = text.find(inner).unwrap_or(0);
            let inner_out = self.word(inner)?;
            return Some(format!("{}{}{}", &text[..start], inner_out, &text[start + inner.len()..]));
        }
        let base = inner.trim_end_matches(|c: char| c.is_ascii_digit());
        if base.len() < inner.len() && !base.is_empty() {
            let stem = base.trim_end_matches(['_', ' ']);
            if let Some(hit) = self.exact.get(stem) {
                return Some(format!("{hit}{}", &inner[base.len()..]));
            }
        }
        if inner.contains(", ") {
            let parts: Vec<Option<String>> = inner.split(", ").map(|p| self.word(p)).collect();
            if parts.iter().any(Option::is_some) {
                let out: Vec<String> = inner.split(", ").zip(parts).map(|(p, t)| t.unwrap_or_else(|| p.to_string())).collect();
                return Some(out.join("、"));
            }
        }
        None
    }
}

/// `{}` holes in order, `{0}` `{1}` by number.
fn fill(out: &str, fills: &[String]) -> String {
    let mut result = String::with_capacity(out.len() + 16);
    let mut next = 0;
    let mut rest = out;
    while let Some(open) = rest.find('{') {
        result.push_str(&rest[..open]);
        let after = &rest[open + 1..];
        match after.find('}') {
            Some(close) if after[..close].chars().all(|c| c.is_ascii_digit()) => {
                let index = if close == 0 {
                    next += 1;
                    next - 1
                } else {
                    after[..close].parse().unwrap_or(0)
                };
                result.push_str(fills.get(index).map_or("", String::as_str));
                rest = &after[close + 1..];
            }
            _ => {
                result.push('{');
                rest = after;
            }
        }
    }
    result.push_str(rest);
    result
}

/// `text` in the current language.
pub fn tr(text: &str) -> String {
    STATE.write().map(|mut s| s.translate(text)).unwrap_or_else(|_| text.to_string())
}

/// Whether showing `value` means changing `shown` (which may be `value` already translated).
pub fn differs(shown: &str, value: &str) -> bool {
    shown != value && shown != tr(value)
}

pub fn language() -> String {
    STATE.read().map(|s| s.lang.clone()).unwrap_or_else(|_| "en".into())
}

pub fn set_language(lang: &str) {
    if let Ok(mut s) = STATE.write() {
        if s.lang != lang {
            s.lang = lang.to_string();
            s.server.clear();
            s.rebuild();
            GENERATION.fetch_add(1, Ordering::Relaxed);
        }
    }
    save_language(lang);
}

/// The server's table for `lang` (messages, content, the loaded world).
pub fn set_server_table(lang: &str, table: HashMap<String, String>) {
    if let Ok(mut s) = STATE.write() {
        if s.lang == lang && s.server != table {
            s.server = table;
            s.rebuild();
            GENERATION.fetch_add(1, Ordering::Relaxed);
        }
    }
}

fn settings_path() -> std::path::PathBuf {
    let base = std::env::var_os("APPDATA")
        .or_else(|| std::env::var_os("HOME"))
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| std::path::PathBuf::from("."));
    base.join("AITown3").join("client_settings.json")
}

fn save_language(lang: &str) {
    let path = settings_path();
    let mut settings = std::fs::read_to_string(&path)
        .ok()
        .and_then(|raw| serde_json::from_str::<serde_json::Map<String, serde_json::Value>>(&raw).ok())
        .unwrap_or_default();
    settings.insert("lang".into(), serde_json::Value::String(lang.to_string()));
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let _ = std::fs::write(&path, serde_json::to_string_pretty(&settings).unwrap_or_default());
}

/// The language to start in: `--lang xx`, else `AITOWN_LANG`, else the one picked last time.
pub fn startup_language() -> String {
    let args: Vec<String> = std::env::args().collect();
    let from_args = args.windows(2).find(|w| w[0] == "--lang").map(|w| w[1].clone());
    let saved = || {
        std::fs::read_to_string(settings_path())
            .ok()
            .and_then(|raw| serde_json::from_str::<serde_json::Value>(&raw).ok())
            .and_then(|v| v.get("lang").and_then(|l| l.as_str()).map(str::to_string))
    };
    let lang = from_args.or_else(|| std::env::var("AITOWN_LANG").ok()).or_else(saved).unwrap_or_else(|| "en".into());
    let lang = lang.trim().to_lowercase();
    if LANGUAGES.iter().any(|(code, _)| *code == lang) { lang } else { "en".into() }
}

pub fn setup_language() {
    let lang = startup_language();
    if let Ok(mut s) = STATE.write() {
        s.lang = lang;
        s.rebuild();
    }
    GENERATION.fetch_add(1, Ordering::Relaxed);
}

/// What each text entity shows: (the English it was given, the translation shown).
#[derive(Default)]
pub struct Shown(HashMap<Entity, (String, String)>);

fn localize_one(entity: Entity, text: &mut String, shown: &mut Shown, everything: bool) {
    let source = match shown.0.get(&entity) {
        // Our own write coming back as a change: nothing new, unless the language changed.
        Some((source, out)) if out == text => {
            if !everything {
                return;
            }
            source.clone()
        }
        _ => text.clone(),
    };
    let out = tr(&source);
    if out != source {
        shown.0.insert(entity, (source, out.clone()));
    } else {
        shown.0.remove(&entity);
    }
    if *text != out {
        *text = out;
    }
}

/// Translates the text that changed (all of it after a language switch) before layout.
/// Reading through `Mut` does not mark the text changed; only a real write does.
pub fn localize_texts(
    mut texts: Query<(Entity, Mut<Text>), Without<Verbatim>>,
    mut spans: Query<(Entity, Mut<TextSpan>), Without<Verbatim>>,
    mut texts2d: Query<(Entity, Mut<Text2d>), Without<Verbatim>>,
    mut removed: (RemovedComponents<Text>, RemovedComponents<TextSpan>, RemovedComponents<Text2d>),
    mut shown: Local<Shown>,
    mut seen_generation: Local<u32>,
) {
    for entity in removed.0.read().chain(removed.1.read()).chain(removed.2.read()) {
        shown.0.remove(&entity);
    }
    let generation = GENERATION.load(Ordering::Relaxed);
    let everything = *seen_generation != generation;
    *seen_generation = generation;

    let mut apply = |entity: Entity, text: &mut Mut<String>| {
        let mut value = (**text).clone();
        localize_one(entity, &mut value, &mut shown, everything);
        if value != **text {
            **text = value;
        }
    };
    for (entity, mut text) in &mut texts {
        if everything || text.is_changed() {
            let mut inner = text.reborrow().map_unchanged(|t| &mut t.0);
            apply(entity, &mut inner);
        }
    }
    for (entity, mut text) in &mut spans {
        if everything || text.is_changed() {
            let mut inner = text.reborrow().map_unchanged(|t| &mut t.0);
            apply(entity, &mut inner);
        }
    }
    for (entity, mut text) in &mut texts2d {
        if everything || text.is_changed() {
            let mut inner = text.reborrow().map_unchanged(|t| &mut t.0);
            apply(entity, &mut inner);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn state(extra: &[(&str, &str)]) -> State {
        let mut s = State { lang: "zh".into(), ..default() };
        s.server = extra.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
        s.rebuild();
        s
    }

    #[test]
    fn exact_and_template_lines_translate() {
        let mut s = state(&[("Marta", "玛尔塔"), ("Stew", "炖菜")]);
        assert_eq!(s.translate("Close"), "关闭");
        assert_eq!(s.translate("Trade with Marta"), "和玛尔塔交易");
        assert_eq!(s.translate("Use Stew3 on Marta"), "把炖菜用在玛尔塔上");
        assert_eq!(s.translate("Something nobody listed"), "Something nobody listed");
    }

    #[test]
    fn numbered_holes_reorder() {
        let mut s = state(&[("Bo", "波")]);
        assert_eq!(s.translate("You have 3 coins  ·  Bo has 8"), "你有 3 钱  ·  波有 8");
    }

    #[test]
    fn multi_line_text_goes_line_by_line() {
        let mut s = state(&[]);
        assert_eq!(s.translate("Food\nWater\nnot a key"), "食物\n水\nnot a key");
    }

    #[test]
    fn lists_and_padding_keep_their_shape() {
        let s = state(&[("Bread", "面包"), ("Stew", "炖菜")]);
        assert_eq!(s.word("Bread, Stew").as_deref(), Some("面包、炖菜"));
        assert_eq!(s.word("  Bread ").as_deref(), Some("  面包 "));
        assert_eq!(s.hole("Bread  (paused)"), "面包  （暂停）");
    }

    #[test]
    fn side_by_side_holes_and_whole_lines() {
        let mut s = state(&[("Dawn", "黎明"), ("Square", "广场")]);
        assert_eq!(s.translate("Day 1  06:00\nDawn  (paused)"), "第 1 天  06:00\n黎明  （暂停）");
        assert_eq!(s.translate("Traveller  ·  Square  ·  HP 100  ·  10 coins   ·   NPCs paused").contains("10 钱"), true);
    }

    #[test]
    fn quest_steps_translate() {
        let raw: HashMap<String, serde_json::Value> = serde_json::from_str(include_str!("../../lang/zh/server.json")).unwrap();
        let mut table: Vec<(String, String)> = raw
            .into_iter()
            .filter(|(k, _)| !k.starts_with('_'))
            .filter_map(|(k, v)| v.as_str().map(|v| (k, v.to_string())))
            .collect();
        table.extend([("Ada", "艾达"), ("Bo", "波"), ("Cabin", "小屋"), ("read", "读"), ("Letter", "信")].map(|(a, b)| (a.to_string(), b.to_string())));
        let mut s = State { lang: "zh".into(), ..default() };
        s.server = table.into_iter().collect();
        s.rebuild();
        assert_eq!(s.translate("Ada will read Letter for Bo"), "艾达替波读信");
        assert_eq!(s.translate("Ada will go to Cabin for Bo"), "艾达替波去小屋");
        assert_eq!(s.translate("Ada will tell Bo what the letter says"), "艾达去告诉波：what the letter says");
        assert_eq!(s.translate("Ada will tell Bo about the ruin"), "艾达去告诉波关于the ruin的事");
        assert_eq!(s.translate("Bo pays Ada 3 cash"), "波付给艾达 3 块钱");
        assert_eq!(s.translate("Ada will see that Bo has 2 bean"), "艾达会让波拿到 2 个bean");
        assert_eq!(s.translate("New commission"), "新委托");
        assert_eq!(s.translate("Ada will meet Bo at Cabin"), "艾达去小屋见波");
        assert_eq!(s.translate("at Day 1 23:00"), "第 1 天 23:00");
    }

    #[test]
    fn running_numbers_are_not_shown() {
        for (text, shown) in [
            ("Cash_2", "Cash"),
            ("Bowl1", "Bowl"),
            ("BowlOfStew_2 (food)", "BowlOfStew (food)"),
            ("Bo gives Produce_12 to Oskar.", "Bo gives Produce to Oskar."),
            ("Day 1 06:00  x3  F5  HP 100  Bowl x4", "Day 1 06:00  x3  F5  HP 100  Bowl x4"),
        ] {
            assert_eq!(without_ids(text), shown);
        }
        let mut s = state(&[("Cash", "现金")]);
        assert_eq!(s.translate("Cash_2"), "现金");
    }

    #[test]
    fn english_is_left_alone() {
        let mut s = State { lang: "en".into(), ..default() };
        s.rebuild();
        assert_eq!(s.translate("Close"), "Close");
    }

    #[test]
    fn every_built_in_template_compiles() {
        let s = state(&[]);
        let raw: HashMap<String, serde_json::Value> = serde_json::from_str(BUILT_IN[0].1).unwrap();
        let templates = raw.keys().filter(|k| k.contains("{}")).count();
        assert_eq!(s.templates.len(), templates);
    }
}
