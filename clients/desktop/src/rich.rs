//! Texts that a model wrote, with their emphasis, lists and code.
//!
//! Only what models use is known here. Everything else is shown as it is, and addresses are
//! shown but never opened.

use std::borrow::Cow;

use eframe::egui;
use egui::text::{LayoutJob, TextFormat};
use egui::{Align, Color32, FontFamily, FontId, Label, Ui, vec2};

use crate::code::{self, Language};
use crate::kit::{block, quoted};
use crate::theme::{LINE, palette, semibold};

#[derive(Debug, PartialEq)]
enum Block<'a> {
    Text(&'a str),
    Heading(&'a str),
    /// One line of a list: how deep it is, its mark and its text.
    Entry(usize, Cow<'a, str>, &'a str),
    Quote(&'a str),
    /// The language and the text.
    Code(&'a str, &'a str),
}

fn blocks(text: &str) -> Vec<Block<'_>> {
    let mut blocks = Vec::new();
    // Where the paragraph starts, and the language of code with the place where it starts.
    let mut start: Option<usize> = None;
    let mut fence: Option<(&str, usize)> = None;
    let mut at = 0;
    for line in text.split_inclusive('\n') {
        let (from, to) = (at, at + line.len());
        at = to;
        let bare = line.trim();
        if let Some((language, begin)) = fence {
            if bare == "```" {
                blocks.push(Block::Code(language, text[begin..from].trim_end()));
                fence = None;
            }
            continue;
        }
        let other = if let Some(language) = bare.strip_prefix("```") {
            fence = Some((language.trim(), to));
            None
        } else if bare.is_empty() {
            None
        } else if let Some(block) = marked(line) {
            Some(block)
        } else {
            start.get_or_insert(from);
            continue;
        };
        if let Some(start) = start.take() {
            blocks.push(Block::Text(text[start..from].trim_end()));
        }
        blocks.extend(other);
    }
    if let Some(start) = start {
        blocks.push(Block::Text(text[start..].trim_end()));
    }
    if let Some((language, begin)) = fence {
        blocks.push(Block::Code(language, text[begin..].trim_end()));
    }
    blocks
}

/// A line that is more than a part of a paragraph.
fn marked(line: &str) -> Option<Block<'_>> {
    let depth = (line.len() - line.trim_start().len()) / 2;
    let line = line.trim();
    let title = line.trim_start_matches('#');
    if (1..=6).contains(&(line.len() - title.len())) && title.starts_with(' ') {
        return Some(Block::Heading(title.trim()));
    }
    if let Some(quote) = line.strip_prefix("> ") {
        return Some(Block::Quote(quote.trim()));
    }
    for mark in ["- ", "* ", "+ ", "\u{2022} "] {
        if let Some(text) = line.strip_prefix(mark) {
            return Some(Block::Entry(depth, "\u{2022}".into(), text.trim()));
        }
    }
    let digits = line.bytes().take_while(u8::is_ascii_digit).count();
    let rest = &line[digits..];
    let text = rest
        .strip_prefix(". ")
        .or_else(|| rest.strip_prefix(") "))?;
    let mark = format!("{}.", &line[..digits]);
    (1..=3)
        .contains(&digits)
        .then(|| Block::Entry(depth, mark.into(), text.trim()))
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Style {
    Plain,
    Bold,
    Code,
}

fn spans(text: &str) -> Vec<(Cow<'_, str>, Style)> {
    let mut spans: Vec<(Cow<'_, str>, Style)> = Vec::new();
    let mut plain = 0;
    let mut at = 0;
    while let Some(next) = text[at..].find(['`', '*', '[']) {
        at += next;
        let rest = &text[at..];
        let found = if let Some(rest) = rest.strip_prefix('`') {
            let end = rest.find('`').filter(|end| *end > 0);
            end.map(|end| (end + 2, rest[..end].into(), Style::Code))
        } else if let Some(rest) = rest.strip_prefix("**") {
            let end = rest.find("**").filter(|end| *end > 0);
            let end = end.filter(|_| !rest.starts_with(char::is_whitespace));
            end.map(|end| (end + 4, rest[..end].into(), Style::Bold))
        } else {
            address(rest).map(|(length, text)| (length, text.into(), Style::Plain))
        };
        let Some((length, words, style)) = found else {
            at += 1;
            continue;
        };
        if plain < at {
            spans.push((text[plain..at].into(), Style::Plain));
        }
        spans.push((words, style));
        at += length;
        plain = at;
    }
    if plain < text.len() {
        spans.push((text[plain..].into(), Style::Plain));
    }
    spans
}

/// `[words](address)` as `words (address)`, so that nobody has to guess where it leads.
fn address(text: &str) -> Option<(usize, String)> {
    let middle = text.find("](")?;
    let words = text.get(1..middle)?;
    let rest = &text[middle + 2..];
    let end = rest.find(')')?;
    let address = &rest[..end];
    if words.is_empty() || words.contains(['[', '\n']) || address.contains(char::is_whitespace) {
        return None;
    }
    let shown = if words == address {
        address.to_owned()
    } else {
        format!("{words} ({address})")
    };
    Some((middle + 2 + end + 1, shown))
}

struct Base {
    size: f32,
    family: FontFamily,
    colour: Color32,
}

fn job(ui: &Ui, text: &str, base: &Base) -> LayoutJob {
    let mut job = LayoutJob::default();
    for (words, style) in spans(text) {
        let (font, background) = match style {
            Style::Plain => (FontId::new(base.size, base.family.clone()), None),
            Style::Bold => (FontId::new(base.size, semibold()), None),
            Style::Code => (FontId::monospace(base.size - 1.5), Some(palette(ui).hover)),
        };
        let format = TextFormat {
            line_height: Some(LINE),
            background: background.unwrap_or(Color32::TRANSPARENT),
            valign: Align::Center,
            ..TextFormat::simple(font, base.colour)
        };
        job.append(&words, 0.0, format);
    }
    job
}

/// Shows a text. What `tail` adds comes right after its last word.
pub fn show(ui: &mut Ui, text: &str, tail: impl FnOnce(&mut Ui)) {
    let body = Base {
        size: 14.5,
        family: FontFamily::Proportional,
        colour: palette(ui).text,
    };
    let mut tail = Some(tail);
    let blocks = blocks(text);
    let last = blocks.len().saturating_sub(1);
    ui.scope(|ui| {
        ui.spacing_mut().interact_size.y = LINE;
        for (index, part) in blocks.iter().enumerate() {
            let mut words = |ui: &mut Ui, text: &str| {
                let job = job(ui, text, &body);
                match tail.take_if(|_| index == last) {
                    Some(tail) => in_line(ui, |ui| {
                        ui.add(Label::new(job).wrap());
                        tail(ui);
                    }),
                    None => {
                        ui.add(Label::new(job).wrap());
                    }
                }
            };
            match part {
                Block::Text(text) => words(ui, text),
                Block::Heading(text) => {
                    let base = Base {
                        size: 15.5,
                        family: semibold(),
                        ..body
                    };
                    let job = job(ui, text, &base);
                    ui.add(Label::new(job).wrap());
                }
                Block::Entry(depth, mark, text) => {
                    let mark = job(ui, mark, &body);
                    ui.horizontal_top(|ui| {
                        let deep = u8::try_from(*depth).unwrap_or(u8::MAX).min(6);
                        ui.add_space(6.0 + 18.0 * f32::from(deep));
                        let start = ui.cursor().left();
                        ui.add(Label::new(mark).extend().selectable(false));
                        let used = ui.cursor().left() - start;
                        ui.add_space((18.0 - used).max(0.0));
                        ui.vertical(|ui| words(ui, text));
                    });
                }
                Block::Quote(text) => quoted(ui, |ui| words(ui, text)),
                Block::Code(language, text) => block(ui, ("code", index), |ui| {
                    quoted(ui, |ui| {
                        code::show(ui, text, Language::named(language), None);
                    });
                }),
            }
        }
        if let Some(tail) = tail.take() {
            in_line(ui, tail);
        }
    });
}

fn in_line(ui: &mut Ui, add: impl FnOnce(&mut Ui)) {
    ui.horizontal_wrapped(|ui| {
        ui.spacing_mut().item_spacing = vec2(5.0, 0.0);
        add(ui);
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_text_falls_into_its_parts() {
        let text = "Two\nlines.\n\n# Why\n- one\n  * two\n12) three\n> said\nend\n\
            ```sql\nselect 1\n\n  2\n```";
        assert_eq!(
            blocks(text),
            [
                Block::Text("Two\nlines."),
                Block::Heading("Why"),
                Block::Entry(0, "\u{2022}".into(), "one"),
                Block::Entry(1, "\u{2022}".into(), "two"),
                Block::Entry(0, "12.".into(), "three"),
                Block::Quote("said"),
                Block::Text("end"),
                Block::Code("sql", "select 1\n\n  2"),
            ]
        );
    }

    #[test]
    fn what_only_looks_like_a_mark_is_text() {
        for text in [
            "#hash",
            "####### seven",
            "-5 degrees",
            "2024. was a year",
            "3.5 seconds",
            "*",
            "\u{e9}\u{e9}\u{e9}. x",
        ] {
            assert_eq!(blocks(text), [Block::Text(text)], "{text}");
        }
        assert!(blocks(" \n\n").is_empty());
        assert_eq!(blocks("```\nopen"), [Block::Code("", "open")]);
        assert_eq!(blocks("```"), [Block::Code("", "")]);
    }

    #[track_caller]
    fn read(text: &str, expected: &[(&str, Style)]) {
        let spans = spans(text);
        let spans: Vec<_> = spans
            .iter()
            .map(|(text, style)| (&**text, *style))
            .collect();
        assert_eq!(spans, expected, "{text}");
    }

    #[test]
    fn emphasis_code_and_addresses_are_told_from_text() {
        read(
            "Use `a*b` or **both**.",
            &[
                ("Use ", Style::Plain),
                ("a*b", Style::Code),
                (" or ", Style::Plain),
                ("both", Style::Bold),
                (".", Style::Plain),
            ],
        );
        read(
            "[the page](https://x.test/a)!",
            &[
                ("the page (https://x.test/a)", Style::Plain),
                ("!", Style::Plain),
            ],
        );
        read("[u](u)", &[("u", Style::Plain)]);
    }

    #[test]
    fn unfinished_marks_stay_as_they_are() {
        for text in [
            "a ` b",
            "2 ** 3 ** 4",
            "**",
            "a * b",
            "[x] done",
            "[](x)",
            "[a](b c)",
            "list[0](1",
            "``",
        ] {
            read(text, &[(text, Style::Plain)]);
        }
        read("", &[]);
    }
}
