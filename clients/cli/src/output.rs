//! Printing for people and for programs.

use std::fmt::Write as _;
use std::io::{ErrorKind, IsTerminal, Write as _};
use std::time::Instant;

use anstyle::{AnsiColor, Style};
use serde::Serialize;
use turul_sdk::describe::Remedy;
use turul_sdk::error::Result;
use turul_sdk::models::Severity;
use turul_sdk::{Error, Kind};
use unicode_width::UnicodeWidthStr;

pub const BOLD: Style = Style::new().bold();
pub const DIM: Style = Style::new().dimmed();

/// Writes text to standard output. Styles are left out when it is not a terminal.
pub fn print(text: &str) -> Result<()> {
    let mut out = anstream::stdout().lock();
    match out.write_all(text.as_bytes()).and_then(|()| out.flush()) {
        // Whoever read this has seen enough, such as `head`.
        Err(error) if error.kind() == ErrorKind::BrokenPipe => Ok(()),
        Err(error) => Err(Error::local(format!(
            "the output cannot be written: {error}"
        ))),
        Ok(()) => Ok(()),
    }
}

pub fn print_json(value: &impl Serialize) -> Result<()> {
    let text = serde_json::to_string_pretty(value)
        .map_err(|_| Error::local("the answer cannot be written as JSON"))?;
    print(&(text + "\n"))
}

/// Tells the person something that is not the result.
pub fn note(text: &str) {
    let _ = writeln!(anstream::stderr(), "{text}");
}

/// What is being done, on one line that changes. Without a terminal, every change is a note.
pub struct Progress {
    json: bool,
    live: bool,
    start: Instant,
    shown: Option<String>,
}

impl Progress {
    const WIDTH: usize = 70;

    pub fn new(json: bool) -> Self {
        Self {
            json,
            live: !json && std::io::stderr().is_terminal(),
            start: Instant::now(),
            shown: None,
        }
    }

    pub fn tell(&mut self, now: &str) {
        if self.live {
            let line = format!("{now} ({} s)", self.start.elapsed().as_secs());
            self.write(&line);
        } else if !self.json && self.shown.as_deref() != Some(now) {
            note(now);
        }
        self.shown = Some(now.to_owned());
    }

    /// Something that takes a moment and that only somebody who is watching has to know.
    pub fn hint(&mut self, now: &str) {
        if self.live {
            self.write(now);
            self.shown = Some(now.to_owned());
        }
    }

    fn write(&self, line: &str) {
        let line: String = line.chars().take(Self::WIDTH).collect();
        let _ = write!(std::io::stderr(), "\r{line:<width$}", width = Self::WIDTH);
    }
}

impl Drop for Progress {
    fn drop(&mut self) {
        if self.live && self.shown.is_some() {
            let _ = write!(std::io::stderr(), "\r{:width$}\r", "", width = Self::WIDTH);
        }
    }
}

pub fn failure(error: &Error, json: bool) {
    let hint = match error.remedy() {
        Some(Remedy::SignIn) => Some("run \"turul login\""),
        Some(Remedy::LinkAccounts) => Some("run \"turul accounts link\""),
        Some(Remedy::LinkAgain) => Some("run \"turul accounts link NAME\""),
        None if error.code == "still_running" => {
            Some("\"turul answer --wait\" or \"turul show --wait\" goes on waiting")
        }
        None => None,
    };
    if json {
        let kind = match error.kind {
            Kind::Invalid => "invalid",
            Kind::NotSignedIn => "not_signed_in",
            Kind::Denied => "denied",
            Kind::NotFound => "not_found",
            Kind::Conflict => "conflict",
            Kind::Expired => "expired",
            Kind::Unavailable => "unavailable",
            Kind::Protocol => "protocol",
            Kind::Stopped => "stopped",
            Kind::Local => "local",
        };
        let mut body = serde_json::json!({
            "kind": kind, "code": error.code, "message": error.message,
        });
        if let Some(hint) = hint {
            body["hint"] = hint.into();
        }
        note(&serde_json::json!({ "error": body }).to_string());
        return;
    }
    let red = AnsiColor::Red.on_default().bold();
    note(&format!("{red}error:{red:#} {}", error.message));
    if let Some(hint) = hint {
        note(&format!("{BOLD}hint:{BOLD:#} {hint}"));
    }
}

pub fn severity(severity: Severity) -> String {
    let style = match severity {
        Severity::Critical => AnsiColor::Red.on_default().bold(),
        Severity::High => AnsiColor::Red.on_default(),
        Severity::Medium => AnsiColor::Yellow.on_default(),
        Severity::Low => AnsiColor::Cyan.on_default(),
    };
    format!("{style}{}{style:#}", severity.as_str().to_uppercase())
}

/// Wider cells push the rest of their row aside, instead of moving every other row.
const WIDEST: usize = 60;

/// Columns as wide as their content. The last one is not padded.
pub fn table(headers: &[&str], rows: &[Vec<String>]) -> String {
    let mut widths: Vec<_> = headers.iter().map(|header| header.width()).collect();
    for row in rows {
        for (width, cell) in widths.iter_mut().zip(row) {
            *width = (*width).max(cell.width().min(WIDEST));
        }
    }
    let line = |cells: &mut dyn Iterator<Item = &str>| {
        let mut line = String::new();
        for (cell, width) in cells.zip(&widths) {
            let _ = write!(
                line,
                "{cell}{}  ",
                " ".repeat(width.saturating_sub(cell.width()))
            );
        }
        line.trim_end().to_owned()
    };
    let mut text = format!("{BOLD}{}{BOLD:#}\n", line(&mut headers.iter().copied()));
    for row in rows {
        text += &line(&mut row.iter().map(String::as_str));
        text.push('\n');
    }
    text
}

/// Lines with the same start, for text that has line breaks of its own.
pub fn indented(text: &str, start: &str) -> String {
    let mut lines = String::new();
    for line in text.trim_end().lines() {
        let _ = writeln!(lines, "{}", format!("{start}{line}").trim_end());
    }
    lines
}

/// A titled list, or nothing when there are no items.
pub fn section(title: &str, items: &[String]) -> String {
    if items.is_empty() {
        return String::new();
    }
    let mut text = format!("\n{BOLD}{title}{BOLD:#}\n");
    for item in items {
        let _ = writeln!(text, "  - {item}");
    }
    text
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn columns_line_up_with_wide_characters() {
        let rows = [
            vec!["日本".to_owned(), "x".to_owned()],
            vec!["a".to_owned(), "y".to_owned()],
        ];
        let table = anstream::adapter::strip_str(&table(&["N", "V"], &rows)).to_string();
        assert_eq!(table, "N     V\n日本  x\na     y\n");
    }

    #[test]
    fn one_long_cell_does_not_move_all_the_others() {
        let long = "x".repeat(300);
        let rows = [
            vec![long.clone(), "y".to_owned()],
            vec!["a".to_owned(), "b".to_owned()],
        ];
        let table = anstream::adapter::strip_str(&table(&["N", "V"], &rows)).to_string();
        let lines: Vec<_> = table.lines().collect();
        assert_eq!(lines[1], format!("{long}  y"));
        assert_eq!(lines[2], format!("a{}b", " ".repeat(WIDEST + 1)));
    }
}
