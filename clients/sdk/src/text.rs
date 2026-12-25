//! Text that came from a server and may be shown on a terminal or screen.

use std::borrow::Cow;
use std::fmt;
use std::ops::Deref;

use serde::{Deserialize, Deserializer, Serialize, Serializer};

/// What stands in for a character that could control a terminal or hide text.
pub const REPLACEMENT: char = '\u{fffd}';

/// Characters that steer a terminal, reorder what a person reads or are invisible.
pub fn is_hostile(c: char) -> bool {
    match c {
        '\n' | '\t' => false,
        c if c.is_control() => true,
        // Bidirectional marks, embeddings, overrides and isolates.
        '\u{061c}' | '\u{200e}' | '\u{200f}' | '\u{202a}'..='\u{202e}' => true,
        '\u{2066}'..='\u{206f}' => true,
        // Line separators and characters without any glyph.
        '\u{00ad}' | '\u{115f}' | '\u{1160}' | '\u{180e}' | '\u{200b}' => true,
        '\u{2028}' | '\u{2029}' | '\u{2060}'..='\u{2065}' | '\u{3164}' => true,
        '\u{feff}' | '\u{ffa0}' | '\u{fff9}'..='\u{fffb}' => true,
        '\u{e0000}'..='\u{e0fff}' => true,
        _ => false,
    }
}

/// `text` without anything that could control a terminal or hide what it says.
///
/// Hostile characters are replaced, not dropped, so that hidden characters in reviewed
/// code stay noticeable. Line feeds and tabs are kept.
pub fn clean(text: &str) -> Cow<'_, str> {
    if !text.chars().any(is_hostile) {
        return Cow::Borrowed(text);
    }
    let text = text.replace("\r\n", "\n");
    let text = text.strip_suffix('\r').unwrap_or(&text);
    Cow::Owned(
        text.chars()
            .map(|c| if is_hostile(c) { REPLACEMENT } else { c })
            .collect(),
    )
}

/// `text` cleaned and on one line, for tables, titles and messages.
pub fn clean_line(text: &str) -> String {
    clean(text)
        .split(['\n', '\t'])
        .map(str::trim)
        .filter(|part| !part.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

/// A string from the server. Everything it derefs, displays or serializes to is clean.
#[derive(Clone, Default, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Text {
    shown: String,
    /// The original, when it differs from what is shown.
    raw: Option<Box<str>>,
}

impl Text {
    pub fn as_str(&self) -> &str {
        &self.shown
    }

    /// Exactly what the server sent, only for sending it back as an identifier.
    pub fn raw(&self) -> &str {
        self.raw.as_deref().unwrap_or(&self.shown)
    }

    /// The text on one line.
    pub fn line(&self) -> String {
        clean_line(&self.shown)
    }

    /// The text as one line of code, whose indentation counts.
    pub fn code(&self) -> String {
        self.shown.replace('\t', "    ").replace('\n', " ")
    }
}

impl From<String> for Text {
    fn from(text: String) -> Self {
        match clean(&text) {
            Cow::Borrowed(_) => Self {
                shown: text,
                raw: None,
            },
            Cow::Owned(shown) => Self {
                shown,
                raw: Some(text.into()),
            },
        }
    }
}

impl From<&str> for Text {
    fn from(text: &str) -> Self {
        text.to_owned().into()
    }
}

impl Deref for Text {
    type Target = str;

    fn deref(&self) -> &str {
        &self.shown
    }
}

impl PartialEq<str> for Text {
    fn eq(&self, other: &str) -> bool {
        self.shown == other
    }
}

impl PartialEq<&str> for Text {
    fn eq(&self, other: &&str) -> bool {
        self.shown == *other
    }
}

impl fmt::Display for Text {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.pad(&self.shown)
    }
}

impl fmt::Debug for Text {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Debug::fmt(&self.shown, f)
    }
}

impl Serialize for Text {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&self.shown)
    }
}

impl<'de> Deserialize<'de> for Text {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        String::deserialize(deserializer).map(Into::into)
    }
}

/// A token, password or code. It cannot be displayed and its debug form is empty.
#[derive(Clone, PartialEq, Eq, Deserialize, Serialize)]
#[serde(transparent)]
pub struct Secret(String);

impl Secret {
    pub fn new(value: impl Into<String>) -> Self {
        Self(value.into())
    }

    /// The value itself, for the one place that sends it.
    pub fn expose(&self) -> &str {
        &self.0
    }
}

impl fmt::Debug for Secret {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Secret(hidden)")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn code_keeps_its_indentation() {
        assert_eq!(Text::from("\tif x:\r").code(), "    if x:");
    }

    #[test]
    fn terminal_escapes_and_bidi_never_survive() {
        let hostile = "\u{1b}[2J\u{9b}31m\u{7}a\u{7f}\u{202e}b\u{2066}c\u{200b}\u{feff}\u{e0041}\0";
        let shown = clean(hostile);
        assert!(!shown.chars().any(is_hostile), "{shown:?}");
        assert!(shown.contains("[2J") && shown.contains(REPLACEMENT));
    }

    #[test]
    fn ordinary_text_is_untouched() {
        for text in [
            "",
            "naïve\tcafé\n日本語",
            "می\u{200c}خواهم",
            "👩\u{200d}💻 ok",
        ] {
            assert!(matches!(clean(text), Cow::Borrowed(same) if same == text));
        }
    }

    #[test]
    fn windows_line_endings_are_not_marked_but_lone_returns_are() {
        assert_eq!(clean("a\r\nb\r"), "a\nb");
        assert_eq!(clean("safe\rrm -rf"), "safe\u{fffd}rm -rf");
    }

    #[test]
    fn a_line_cannot_be_broken_out_of() {
        assert_eq!(clean_line("ok\n\n  error: fake\tx "), "ok error: fake x");
    }

    #[test]
    fn serialized_text_is_clean_and_raw_keeps_the_identifier() {
        let text: Text = serde_json::from_str("\"a\\u001b]0;x\\u202eb\"").unwrap();
        assert_eq!(
            serde_json::to_string(&text).unwrap(),
            "\"a\u{fffd}]0;x\u{fffd}b\""
        );
        assert_eq!(text.raw(), "a\u{1b}]0;x\u{202e}b");
        assert!(!format!("{text:?}{text}").contains('\u{1b}'));
    }

    #[test]
    fn secrets_have_no_readable_debug_form() {
        assert_eq!(format!("{:?}", Secret::new("hunter2")), "Secret(hidden)");
    }
}
