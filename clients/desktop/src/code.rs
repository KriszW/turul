//! Code with colours, as far as they can be told without a compiler.

use std::sync::Arc;

use eframe::egui;
use egui::cache::{ComputerMut, FrameCache};
use egui::text::{LayoutJob, TextFormat};
use egui::{Align2, Color32, FontId, Label, Rect, Sense, Shape, Ui, pos2, vec2};

use crate::kit::sideways;
use crate::theme::{self, CODE_LINE, Palette, palette};

/// How a language is written, as far as colours need to know.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Language {
    Plain,
    /// C#, TypeScript, Java, Go, Rust and others with `//`.
    Slashes,
    /// Python, shells and others with `#`.
    Hashes,
    /// YAML and the like: names and values.
    Data,
    Json,
    Sql,
    Markup,
    Diff,
}

impl Language {
    /// By the ending of a file, or the name after three backticks.
    pub fn named(name: &str) -> Self {
        match name.to_lowercase().as_str() {
            "cs" | "csharp" | "c#" | "ts" | "tsx" | "typescript" | "js" | "jsx" | "mjs" | "cjs"
            | "javascript" | "java" | "kt" | "kts" | "kotlin" | "go" | "golang" | "rs" | "rust"
            | "c" | "h" | "cpp" | "hpp" | "cc" | "swift" | "scala" | "php" | "dart" | "css"
            | "scss" | "less" | "proto" | "groovy" | "bicep" => Self::Slashes,
            "py" | "python" | "rb" | "ruby" | "sh" | "bash" | "zsh" | "shell" | "ps1" | "psm1"
            | "powershell" | "pl" | "r" | "tf" | "hcl" | "dockerfile" | "makefile" | "graphql"
            | "gql" => Self::Hashes,
            "yml" | "yaml" | "toml" | "ini" | "properties" | "env" | "conf" | "editorconfig" => {
                Self::Data
            }
            "json" | "jsonc" | "json5" => Self::Json,
            "sql" | "psql" | "kql" => Self::Sql,
            "xml" | "html" | "htm" | "cshtml" | "razor" | "vue" | "svg" | "csproj" | "props"
            | "targets" | "config" | "resx" | "xaml" => Self::Markup,
            "diff" | "patch" => Self::Diff,
            _ => Self::Plain,
        }
    }

    pub fn of(path: &str) -> Self {
        let name = path.rsplit(['/', '\\']).next().unwrap_or(path);
        let ending = name.rsplit('.').next().unwrap_or(name);
        Self::named(ending)
    }

    fn comment(self) -> &'static str {
        match self {
            Self::Slashes | Self::Json => "//",
            Self::Hashes | Self::Data => "#",
            Self::Sql => "--",
            Self::Plain | Self::Markup | Self::Diff => "",
        }
    }

    /// How a comment over several lines begins and ends.
    fn long_comment(self) -> Option<(&'static str, &'static str)> {
        match self {
            Self::Slashes | Self::Json | Self::Sql => Some(("/*", "*/")),
            Self::Markup => Some(("<!--", "-->")),
            _ => None,
        }
    }

    fn quotes(self) -> &'static str {
        match self {
            Self::Slashes => "\"'`",
            Self::Json => "\"",
            Self::Hashes | Self::Data | Self::Sql | Self::Markup => "\"'",
            Self::Plain | Self::Diff => "",
        }
    }
}

/// What a piece of code is.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Ink {
    Text,
    Comment,
    String,
    Number,
    Keyword,
    /// A type, or the name of a value.
    Name,
}

impl Ink {
    fn colour(self, palette: &Palette) -> Color32 {
        match self {
            Self::Text => palette.text,
            Self::Comment => palette.comment,
            Self::String => palette.string,
            Self::Number => palette.number,
            Self::Keyword => palette.keyword,
            Self::Name => palette.kind,
        }
    }
}

const KEYWORDS: &str = " abstract and as assert async await base bool boolean break byte case \
    catch char class const constructor continue def default del delete do double elif else enum \
    except export extends extern false final finally float fn for foreach from func function \
    get global go if impl implements import in init int interface internal is lambda let long \
    loop match mod module mut namespace new nil none not null number object of or out override \
    package partial pass private protected pub public raise readonly record ref required return \
    sealed self set short static string struct super switch this throw throws trait true try \
    type typeof undefined unsafe use using var virtual void when where while with yield ";

const SQL: &str = " add all alter and as asc begin between by case check column commit \
    constraint create cross date default delete desc distinct drop else end exists false \
    foreign from full group having if in index inner insert int integer into is join key left \
    like limit not null numeric offset on or order outer primary references returning right \
    rollback select set table text then timestamp true union unique update uuid values varchar \
    view when where with ";

fn is_keyword(word: &str, language: Language) -> bool {
    let list = match language {
        Language::Sql => SQL,
        Language::Data | Language::Json => " true false null yes no on off ",
        _ => KEYWORDS,
    };
    let word = match language {
        Language::Sql => word.to_lowercase(),
        _ => word.to_owned(),
    };
    list.contains(&format!(" {word} "))
}

/// Cuts a text into pieces. Together they are the whole text.
fn pieces(text: &str, language: Language) -> Vec<(&str, Ink)> {
    if matches!(language, Language::Plain | Language::Diff) {
        return vec![(text, Ink::Text)];
    }
    let mut pieces: Vec<(&str, Ink)> = Vec::new();
    let mut plain = 0;
    let mut at = 0;
    while at < text.len() {
        let (length, ink) = piece(&text[..at], &text[at..], language);
        if ink != Ink::Text {
            if plain < at {
                pieces.push((&text[plain..at], Ink::Text));
            }
            pieces.push((&text[at..at + length], ink));
            plain = at + length;
        }
        at += length;
    }
    if plain < text.len() {
        pieces.push((&text[plain..], Ink::Text));
    }
    pieces
}

/// The length of the piece that `rest` starts with, and what it is.
fn piece(before: &str, rest: &str, language: Language) -> (usize, Ink) {
    let last = before.chars().next_back();
    if let Some(length) = comment(rest, last, language) {
        return (length, Ink::Comment);
    }
    let Some(first) = rest.chars().next() else {
        return (1, Ink::Text);
    };
    let is_start = last.is_none_or(|c| !c.is_alphanumeric() && c != '_');
    // An apostrophe in a word does not start a string.
    if language.quotes().contains(first) && (first != '\'' || is_start) {
        let length = string(rest, first);
        let is_name = language == Language::Json && names(&rest[length..]);
        return (length, if is_name { Ink::Name } else { Ink::String });
    }
    if is_start && first.is_ascii_digit() {
        let is_part = |c: char| c.is_ascii_alphanumeric() || c == '_' || c == '.';
        return (span(rest, is_part), Ink::Number);
    }
    if !first.is_alphabetic() && first != '_' {
        return (first.len_utf8(), Ink::Text);
    }
    let has_dashes = matches!(language, Language::Data | Language::Markup);
    let is_part =
        |c: char| c.is_alphanumeric() || c == '_' || (has_dashes && matches!(c, '-' | '.'));
    let length = span(rest, is_part);
    let (word, after) = rest.split_at(length);
    (length, word_ink(word, before, after, language))
}

fn word_ink(word: &str, before: &str, after: &str, language: Language) -> Ink {
    match language {
        Language::Markup if before.ends_with('<') || before.ends_with("</") => Ink::Keyword,
        Language::Markup if after.starts_with('=') => Ink::Name,
        Language::Markup => Ink::Text,
        Language::Data if names(after) || after.trim_start_matches(' ').starts_with('=') => {
            Ink::Name
        }
        _ if is_keyword(word, language) => Ink::Keyword,
        Language::Slashes | Language::Hashes
            if word.starts_with(char::is_uppercase) && word.contains(char::is_lowercase) =>
        {
            Ink::Name
        }
        _ => Ink::Text,
    }
}

/// Whether a colon follows, as after the name of a value.
fn names(after: &str) -> bool {
    after.trim_start_matches(' ').starts_with(':')
}

fn span(text: &str, is_part: impl Fn(char) -> bool) -> usize {
    text.find(|c| !is_part(c)).unwrap_or(text.len())
}

fn comment(text: &str, before: Option<char>, language: Language) -> Option<usize> {
    if let Some((start, end)) = language.long_comment()
        && let Some(rest) = text.strip_prefix(start)
    {
        let length = rest.find(end).map(|at| start.len() + at + end.len());
        return Some(length.unwrap_or(text.len()));
    }
    let mark = language.comment();
    // `#` and `//` are parts of addresses and colours, too.
    let is_free = before.is_none_or(|c| c.is_whitespace() || (mark != "#" && c != ':'));
    (!mark.is_empty() && is_free && text.starts_with(mark))
        .then(|| text.find('\n').unwrap_or(text.len()))
}

/// The length of a string with its quotes. One that is never closed ends with its line.
fn string(text: &str, quote: char) -> usize {
    let long = String::from_iter([quote; 3]);
    if quote != '`' && text.starts_with(&long) {
        let end = text[3..].find(&long);
        return end.map_or(text.len(), |end| end + 6);
    }
    let mut is_escaped = false;
    for (at, c) in text.char_indices().skip(1) {
        match c {
            '\n' if quote != '`' => return at,
            _ if is_escaped => is_escaped = false,
            '\\' => is_escaped = true,
            c if c == quote => return at + c.len_utf8(),
            _ => {}
        }
    }
    text.len()
}

#[derive(Default)]
struct Painter;

impl ComputerMut<(&str, Language, bool), Arc<LayoutJob>> for Painter {
    fn compute(&mut self, (text, language, dark): (&str, Language, bool)) -> Arc<LayoutJob> {
        let palette = theme::of(dark);
        let mut job = LayoutJob::default();
        for (piece, ink) in pieces(text, language) {
            let format = TextFormat {
                line_height: Some(CODE_LINE),
                ..TextFormat::simple(FontId::monospace(12.5), ink.colour(palette))
            };
            job.append(piece, 0.0, format);
        }
        job.wrap.max_width = f32::INFINITY;
        Arc::new(job)
    }
}

fn job(ui: &Ui, text: &str, language: Language) -> LayoutJob {
    type Jobs = FrameCache<Arc<LayoutJob>, Painter>;
    let key = (text, language, ui.visuals().dark_mode);
    ui.memory_mut(|memory| LayoutJob::clone(memory.caches.cache::<Jobs>().get(key)))
}

/// Shows lines of code that can be wider than the window. `first` is the number of the
/// first line.
pub fn show(ui: &mut Ui, text: &str, language: Language, first: Option<u64>) {
    let job = job(ui, text, language);
    // Laying it out twice costs nothing: the second time it comes from a cache.
    let galley = ui.painter().layout_job(job.clone());
    ui.horizontal_top(|ui| {
        if let Some(first) = first {
            numbers(ui, first, &galley);
        }
        sideways(ui, "code", |ui| {
            let width = ui.available_width().max(galley.size().x);
            let grounds = ui.painter().add(Shape::Noop);
            let shown = ui.add(Label::new(job).extend());
            if language == Language::Diff {
                let changes = changes(ui, text, &galley, shown.rect.left_top(), width);
                ui.painter().set(grounds, changes);
            }
        });
    });
}

fn numbers(ui: &mut Ui, first: u64, galley: &egui::Galley) {
    let last = first + (galley.rows.len() as u64).saturating_sub(1);
    let digits = u8::try_from(last.to_string().len()).unwrap_or(20);
    let size = vec2(f32::from(digits) * 7.6, galley.size().y);
    let (rect, _) = ui.allocate_exact_size(size, Sense::hover());
    let seen = ui.clip_rect().y_range().expand(CODE_LINE);
    let colour = palette(ui).weak;
    for (number, row) in (first..).zip(&galley.rows) {
        let at = pos2(rect.right(), rect.top() + row.rect().center().y);
        if seen.contains(at.y) {
            let font = FontId::monospace(12.0);
            ui.painter()
                .text(at, Align2::RIGHT_CENTER, number, font, colour);
        }
    }
    ui.add_space(6.0);
}

/// The ground behind the lines that were added or removed.
fn changes(ui: &Ui, text: &str, galley: &egui::Galley, start: egui::Pos2, width: f32) -> Shape {
    let palette = palette(ui);
    let rows = text.lines().zip(&galley.rows).filter_map(|(line, row)| {
        let colour = match line.as_bytes().first()? {
            b'+' => palette.added,
            b'-' => palette.removed,
            b'@' => palette.hover,
            _ => return None,
        };
        let row = row.rect();
        let start = pos2(start.x, start.y + row.top());
        let rect = Rect::from_min_size(start, vec2(width, row.height()));
        Some(Shape::rect_filled(rect.expand2(vec2(4.0, 0.0)), 0, colour))
    });
    Shape::Vec(rows.collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[track_caller]
    fn inks(language: Language, text: &str, expected: &[(&str, Ink)]) {
        let pieces = pieces(text, language);
        let whole: String = pieces.iter().map(|(piece, _)| *piece).collect();
        assert_eq!(whole, text);
        let inks: Vec<_> = pieces
            .into_iter()
            .filter(|(_, ink)| *ink != Ink::Text)
            .collect();
        assert_eq!(inks, expected, "{text}");
    }

    #[test]
    fn code_gets_its_colours() {
        inks(
            Language::Slashes,
            "public Order Find(int id) // it's \"here\"\n=> \"a\\\"b\" + 'c' + 0x1F;",
            &[
                ("public", Ink::Keyword),
                ("Order", Ink::Name),
                ("Find", Ink::Name),
                ("int", Ink::Keyword),
                ("// it's \"here\"", Ink::Comment),
                ("\"a\\\"b\"", Ink::String),
                ("'c'", Ink::String),
                ("0x1F", Ink::Number),
            ],
        );
        inks(
            Language::Hashes,
            "def a1(): # no\n    \"\"\"two\nlines\"\"\"",
            &[
                ("def", Ink::Keyword),
                ("# no", Ink::Comment),
                ("\"\"\"two\nlines\"\"\"", Ink::String),
            ],
        );
        inks(
            Language::Sql,
            "SELECT id FROM orders -- all\n/* x\n */ where a = 'b'",
            &[
                ("SELECT", Ink::Keyword),
                ("FROM", Ink::Keyword),
                ("-- all", Ink::Comment),
                ("/* x\n */", Ink::Comment),
                ("where", Ink::Keyword),
                ("'b'", Ink::String),
            ],
        );
    }

    #[test]
    fn names_and_values_get_their_colours() {
        inks(
            Language::Data,
            "app-name: shop # x\nurl: http://a#b\non: true",
            &[
                ("app-name", Ink::Name),
                ("# x", Ink::Comment),
                ("url", Ink::Name),
                ("http", Ink::Name),
                ("on", Ink::Name),
                ("true", Ink::Keyword),
            ],
        );
        inks(
            Language::Json,
            r#"{"a": "b", "c" : null}"#,
            &[
                (r#""a""#, Ink::Name),
                (r#""b""#, Ink::String),
                (r#""c""#, Ink::Name),
                ("null", Ink::Keyword),
            ],
        );
        inks(
            Language::Markup,
            "<!-- a --><Item id=\"1\">for all</Item>",
            &[
                ("<!-- a -->", Ink::Comment),
                ("Item", Ink::Keyword),
                ("id", Ink::Name),
                ("\"1\"", Ink::String),
                ("Item", Ink::Keyword),
            ],
        );
    }

    #[test]
    fn broken_code_loses_nothing() {
        for language in [
            Language::Plain,
            Language::Slashes,
            Language::Hashes,
            Language::Data,
            Language::Json,
            Language::Sql,
            Language::Markup,
            Language::Diff,
        ] {
            for text in [
                "",
                "\"",
                "\"\\",
                "\"\\\n",
                "'''",
                "/*",
                "<!--",
                "don't",
                "\u{e9}\"\u{e9}\n\"",
                "#",
                "`\n",
                "\u{1f980}//\u{1f980}",
                "--",
                "'\u{e9}'x",
            ] {
                let whole: String = pieces(text, language).iter().map(|one| one.0).collect();
                assert_eq!(whole, text, "{language:?}");
            }
        }
    }

    #[test]
    fn the_name_of_a_file_tells_its_language() {
        for (path, language) in [
            ("src/Orders.CS", Language::Slashes),
            ("a.b/deploy", Language::Plain),
            ("Dockerfile", Language::Hashes),
            (r"x\y.sql", Language::Sql),
            ("docs/cancel.md", Language::Plain),
            (".env", Language::Data),
            ("", Language::Plain),
        ] {
            assert_eq!(Language::of(path), language, "{path}");
        }
    }
}
