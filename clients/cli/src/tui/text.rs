//! Text that fits: long text in a narrow window, and text that can be edited.

use ratatui::Frame;
use ratatui::crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
use ratatui::layout::{Position, Rect};
use ratatui::style::{Style, Stylize};
use ratatui::text::{Line, Span};
use turul_sdk::text::is_hostile;
use unicode_width::{UnicodeWidthChar, UnicodeWidthStr};

/// Lines for the screen out of what the commands print. The only escape sequences in it
/// are the styles that this program put there, because text from the server has none.
pub fn styled(text: &str) -> Vec<Line<'static>> {
    let mut style = Style::new();
    let mut line = |line: &str| {
        let mut spans = Vec::new();
        for (index, part) in line.split("\u{1b}[").enumerate() {
            let mut text = part;
            if index > 0 {
                let (code, rest) = part.split_once('m').unwrap_or_default();
                style = match code {
                    "1" => style.bold(),
                    "2" => style.dim(),
                    "31" => style.red(),
                    "33" => style.yellow(),
                    "36" => style.cyan(),
                    _ => Style::new(),
                };
                text = rest;
            }
            if !text.is_empty() {
                spans.push(Span::styled(text.to_owned(), style));
            }
        }
        Line::from(spans)
    };
    text.lines().map(&mut line).collect()
}

/// Breaks lines at spaces so that they fit. What follows a break is indented like the
/// start of its line, so that lists stay readable.
pub fn wrap(lines: Vec<Line<'static>>, width: usize) -> Vec<Line<'static>> {
    let width = width.max(4);
    let mut all = Vec::new();
    for line in lines {
        if line.width() <= width {
            all.push(line);
            continue;
        }
        let cells = line.spans.iter().flat_map(|span| {
            let style = span.style;
            span.content.chars().map(move |c| (c, style))
        });
        let cells: Vec<_> = cells.collect();
        let spaces = cells.iter().take_while(|(c, _)| *c == ' ').count();
        let is_item = cells.get(spaces).is_some_and(|(c, _)| *c == '-');
        let indent = (spaces + if is_item { 2 } else { 0 }).min(width / 2);

        let mut rest = &cells[..];
        while !rest.is_empty() {
            let start = if rest.len() == cells.len() { 0 } else { indent };
            let (mut used, mut end, mut space) = (start, 0, None);
            for (index, (c, _)) in rest.iter().enumerate() {
                used += c.width().unwrap_or(0);
                if used > width {
                    break;
                }
                end = index + 1;
                if *c == ' ' && index > spaces {
                    space = Some(index);
                }
            }
            if end < rest.len() && rest[end].0 != ' ' {
                end = space.unwrap_or(end.max(1));
            }
            let mut line = Line::from(" ".repeat(start));
            for (c, style) in &rest[..end] {
                match line.spans.last_mut() {
                    Some(last) if last.style == *style => last.content.to_mut().push(*c),
                    _ => line.push_span(Span::styled(c.to_string(), *style)),
                }
            }
            all.push(line);
            rest = &rest[end..];
            while let Some(((' ', _), after)) = rest.split_first() {
                rest = after;
            }
        }
    }
    all
}

/// The part of a line that is `width` columns wide after `skip` columns, filled up with
/// spaces. An ellipsis stands for what is cut off.
pub fn part(text: &str, skip: usize, width: usize) -> String {
    let (mut at, mut used) = (0, 0);
    let mut kept = String::new();
    let mut cut = false;
    for c in text.chars() {
        let wide = c.width().unwrap_or(0);
        at += wide;
        if at <= skip {
            continue;
        }
        if used + wide > width {
            cut = true;
            break;
        }
        used += wide;
        kept.push(c);
    }
    if cut && width > 0 {
        while used + 1 > width {
            used -= kept.pop().and_then(UnicodeWidthChar::width).unwrap_or(0);
        }
        kept.push('\u{2026}');
        used += 1;
    }
    kept + &" ".repeat(width.saturating_sub(used))
}

pub fn fit(text: &str, width: usize) -> String {
    part(text, 0, width)
}

/// True for a key that types a character. Ctrl and Alt together are AltGr.
pub fn typed(key: &KeyEvent) -> Option<char> {
    let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
    let alt = key.modifiers.contains(KeyModifiers::ALT);
    match key.code {
        KeyCode::Char(c) if ctrl == alt => Some(c),
        _ => None,
    }
}

/// Changes a line of text. `cursor` counts characters. Tells whether the key was for it.
pub fn edit(value: &mut String, cursor: &mut usize, key: &KeyEvent) -> bool {
    let length = value.chars().count();
    *cursor = (*cursor).min(length);
    if let Some(c) = typed(key) {
        insert(value, cursor, &c.to_string(), "");
        return true;
    }
    let place = |cursor: usize| {
        let mut places = value.char_indices().map(|(index, _)| index);
        places.nth(cursor).unwrap_or(value.len())
    };
    match key.code {
        KeyCode::Backspace if *cursor > 0 => {
            *cursor -= 1;
            value.remove(place(*cursor));
        }
        KeyCode::Delete if *cursor < length => {
            value.remove(place(*cursor));
        }
        KeyCode::Left => *cursor = cursor.saturating_sub(1),
        KeyCode::Right => *cursor = (*cursor + 1).min(length),
        KeyCode::Home => *cursor = 0,
        KeyCode::End => *cursor = length,
        KeyCode::Char('u') => {
            value.clear();
            *cursor = 0;
        }
        KeyCode::Backspace | KeyCode::Delete => {}
        _ => return false,
    }
    true
}

/// Puts typed or pasted text where the cursor is. `breaks` takes the place of every line
/// break in it.
pub fn insert(value: &mut String, cursor: &mut usize, text: &str, breaks: &str) {
    let mut chars: Vec<_> = value.chars().collect();
    let at = (*cursor).min(chars.len());
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    let text = match breaks {
        "\n" => &text,
        _ => text.trim_matches('\n'),
    };
    let new: Vec<_> = text
        .replace('\t', " ")
        .replace('\n', breaks)
        .chars()
        .filter(|c| !is_hostile(*c))
        .collect();
    *cursor = at + new.len();
    chars.splice(at..at, new);
    *value = chars.into_iter().collect();
}

/// Text that is being written, broken into rows.
pub struct Written {
    pub rows: Vec<String>,
    /// The row and the column of the cursor.
    pub cursor: (usize, usize),
}

/// What stands in front of a field for a question.
const PROMPT: &str = "> ";

impl Written {
    /// For a field that is `width` columns wide. The cursor may stand behind the last
    /// character, so that needs a column of its own.
    pub fn for_field(text: &str, cursor: usize, width: u16) -> Self {
        let taken = PROMPT.len() + 1;
        Self::new(text, cursor, usize::from(width).saturating_sub(taken))
    }

    /// Draws the rows around the cursor, or what `empty` says when there is no text.
    pub fn draw(&self, frame: &mut Frame, area: Rect, has_focus: bool, empty: &str) {
        if area.is_empty() {
            return;
        }
        let height = usize::from(area.height);
        let (row, column) = self.cursor;
        let first = (row + 1).saturating_sub(height);
        for (index, place) in (first..self.rows.len()).zip(area.rows()) {
            let prompt = Span::from(if index == 0 { PROMPT } else { "  " });
            let text = match self.rows.as_slice() {
                [only] if only.is_empty() => Span::from(empty.to_owned()).dim(),
                rows => Span::from(rows[index].clone()),
            };
            let prompt = if has_focus { prompt.bold() } else { prompt };
            frame.render_widget(Line::from(vec![prompt, text]), place);
        }
        let place = Position::new(
            area.x + (PROMPT.len() + column) as u16,
            area.y + (row - first) as u16,
        );
        if has_focus && area.contains(place) {
            frame.set_cursor_position(place);
        }
    }

    pub fn new(text: &str, cursor: usize, width: usize) -> Self {
        let width = width.max(2);
        let mut rows = vec![String::new()];
        // Which character each row starts with.
        let mut starts = vec![0];
        for (index, c) in text.chars().enumerate() {
            if c == '\n' {
                rows.push(String::new());
                starts.push(index + 1);
                continue;
            }
            let row = rows.last_mut().expect("a row");
            // A space at the end of a row may hang over its edge.
            if c != ' ' && row.width() + c.width().unwrap_or(0) > width {
                let word = row.rfind(' ').map(|space| row.split_off(space + 1));
                let word = word.unwrap_or_default();
                starts.push(index - word.chars().count());
                rows.push(word);
            }
            rows.last_mut()
                .expect("a row")
                .push(if c == '\t' { ' ' } else { c });
        }
        let cursor = cursor.min(text.chars().count());
        let row = starts.iter().rposition(|start| *start <= cursor);
        let row = row.unwrap_or(0);
        let before: String = rows[row].chars().take(cursor - starts[row]).collect();
        Self {
            cursor: (row, before.width().min(width)),
            rows,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn wrapped(text: &str, width: usize) -> Vec<String> {
        let lines = wrap(styled(text), width);
        lines.iter().map(ToString::to_string).collect()
    }

    #[test]
    fn long_lines_break_at_spaces_and_keep_their_indent() {
        assert_eq!(
            wrapped("  - one two three", 10),
            ["  - one", "    two", "    three"]
        );
        assert_eq!(wrapped("one two", 7), ["one two"]);
        assert_eq!(wrapped("one two", 6), ["one", "two"]);
        assert_eq!(wrapped("abcdefghij", 4), ["abcd", "efgh", "ij"]);
        assert_eq!(wrapped("a\n\nb", 4), ["a", "", "b"]);
        // Two columns each, so only two of them fit.
        assert_eq!(
            wrapped("\u{65e5}\u{672c}\u{8a9e}", 5),
            ["\u{65e5}\u{672c}", "\u{8a9e}"]
        );
    }

    #[test]
    fn styles_survive_a_break() {
        let lines = wrap(styled("\u{1b}[1mone two\u{1b}[0m three"), 4);
        let bold = Style::new().bold();
        assert_eq!(lines[1].spans.last().unwrap().style, bold);
        assert_eq!(lines[1].to_string(), "two");
        assert_eq!(lines[2].spans.last().unwrap().style, Style::new());
    }

    #[test]
    fn what_does_not_fit_is_marked() {
        assert_eq!(fit("abc", 5), "abc  ");
        assert_eq!(fit("abcdef", 4), "abc\u{2026}");
        assert_eq!(fit("\u{65e5}\u{672c}\u{8a9e}", 4), "\u{65e5}\u{2026} ");
        assert_eq!(fit("abc", 0), "");
        assert_eq!(part("abcdef", 2, 10), "cdef      ");
        assert_eq!(part("abcdef", 2, 3), "cd\u{2026}");
    }

    #[test]
    fn a_line_is_edited_at_its_cursor() {
        let (mut value, mut cursor) = (String::new(), 0);
        let mut press = |code: KeyCode, modifiers: KeyModifiers| {
            edit(&mut value, &mut cursor, &KeyEvent::new(code, modifiers));
            (value.clone(), cursor)
        };
        let plain = KeyModifiers::NONE;
        press(KeyCode::Char('\u{e4}'), plain);
        press(KeyCode::Char('b'), plain);
        press(KeyCode::Left, plain);
        press(KeyCode::Char('x'), plain);
        assert_eq!(press(KeyCode::Home, plain), ("\u{e4}xb".into(), 0));
        assert_eq!(press(KeyCode::Backspace, plain), ("\u{e4}xb".into(), 0));
        assert_eq!(press(KeyCode::Delete, plain), ("xb".into(), 0));
        let alt_gr = KeyModifiers::CONTROL | KeyModifiers::ALT;
        assert_eq!(press(KeyCode::Char('@'), alt_gr), ("@xb".into(), 1));
        assert_eq!(
            press(KeyCode::Char('u'), KeyModifiers::CONTROL),
            (String::new(), 0)
        );
    }

    #[test]
    fn line_breaks_in_pasted_text_fit_the_field() {
        for (breaks, pasted, whole) in [
            ("", "b\nc\n", "abcd"),
            (" ", "\nb\rc\r\n", "ab cd"),
            ("\n", "\u{1b}b\r\nc\n", "ab\nc\nd"),
        ] {
            let (mut value, mut cursor) = ("ad".to_owned(), 1);
            insert(&mut value, &mut cursor, pasted, breaks);
            assert_eq!(value, whole);
            assert_eq!(cursor, whole.chars().count() - 1);
        }
    }

    #[test]
    fn written_text_is_broken_and_knows_its_cursor() {
        let at = |text: &str, cursor: usize| {
            let written = Written::new(text, cursor, 8);
            (written.rows, written.cursor)
        };
        let rows = |rows: &[&str]| rows.iter().map(ToString::to_string).collect::<Vec<_>>();
        assert_eq!(at("", 9), (rows(&[""]), (0, 0)));
        assert_eq!(at("one two", 7), (rows(&["one two"]), (0, 7)));
        // The word that does not fit moves as a whole, and the cursor with it.
        assert_eq!(
            at("one two three", 9),
            (rows(&["one two ", "three"]), (1, 1))
        );
        assert_eq!(at("one twofer", 10), (rows(&["one ", "twofer"]), (1, 6)));
        assert_eq!(at("abcdefgh ij", 9), (rows(&["abcdefgh ", "ij"]), (1, 0)));
        assert_eq!(at("abcdefghij", 10), (rows(&["abcdefgh", "ij"]), (1, 2)));
        assert_eq!(at("a\n\nb", 2), (rows(&["a", "", "b"]), (1, 0)));
        assert_eq!(at("a\n", 2), (rows(&["a", ""]), (1, 0)));
        assert_eq!(
            at("\u{65e5}\u{672c}x", 2),
            (rows(&["\u{65e5}\u{672c}x"]), (0, 4))
        );
    }
}
